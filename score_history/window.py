"""The history window: browse the versions of some bars.

Opened by the MuseScore plugin (`score-history window --score-name ... --bar-ids
... --staves ...`) or from the command line (`score-history window SCORE
--bars 5-6`). GTK 3 through the system's PyGObject.

Layout: versions listed on the left, newest at the bottom like the history
reads; the selected version's preview on the right, optionally above the
current version for comparison. Previews are drawn in a background thread,
the selected one first, then the rest newest first.
"""

from __future__ import annotations

import logging
import os
import queue
import subprocess
import threading
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, GLib, Gtk, Pango  # noqa: E402

try:
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst  # noqa: E402
    Gst.init(None)
except (ValueError, ImportError):  # no GStreamer: no playback
    Gst = None

from . import audio, render  # noqa: E402
from .excerpt import Version  # noqa: E402
from .history import Result  # noqa: E402
from .store import Store  # noqa: E402

log = logging.getLogger("score_history.window")

QUALITY_TEXT = {
    "exact": "",
    "bounded": "found by the surrounding bars",
    "approximate": "found by comparing notes (approximate)",
}


def when(ts: float) -> str:
    t = datetime.fromtimestamp(ts)
    today = datetime.now().date()
    if t.date() == today:
        day = "Today"
    elif t.date() == today - timedelta(days=1):
        day = "Yesterday"
    elif t.year == today.year:
        day = t.strftime("%b %-d")
    else:
        day = t.strftime("%b %-d %Y")
    return f"{day}, {t:%H:%M:%S}"


def bars_text(start: int, end: int) -> str:
    return f"bar {start + 1}" if start == end else f"bars {start + 1}–{end + 1}"


class Entry:
    """One version as the window shows it."""

    def __init__(self, number: int | None, version: Version, same_as: int | None):
        self.number = number          # None for "not in these saves"
        self.version = version
        self.same_as = same_as
        self.png: Path | None = None
        self.dropped = None
        self.error: str | None = None
        self.sound: Path | None = None
        self.sound_error: str | None = None


class Renderer(threading.Thread):
    """Draws all previews when the window opens.

    Starting MuseScore is nearly all of a render's cost, so versions are drawn
    in batches in one MuseScore run each: the current version and the newest
    others first. Cached previews come back at once.
    """

    BATCH = 25  # versions per MuseScore run; the first batch shows ~4 s after opening

    def __init__(self, store: Store, staves, on_done):
        super().__init__(daemon=True)
        self.objects = {}  # snapshot id -> object path, filled by the main thread
        self.staves = staves
        self.on_done = on_done
        self.queue: queue.Queue = queue.Queue()
        self.scheduled: set[int] = set()

    def request(self, entry: Entry, urgent: bool = False) -> None:
        self.request_all([entry])

    def request_all(self, entries: list[Entry]) -> None:
        todo = [e for e in entries if id(e) not in self.scheduled]
        self.scheduled.update(id(e) for e in todo)
        for i in range(0, len(todo), self.BATCH):
            self.queue.put(todo[i:i + self.BATCH])

    def run(self) -> None:
        while True:
            batch = self.queue.get()
            requests, ready = [], []
            for e in batch:
                p = e.version.first
                try:
                    src = Path(self.objects[p.snapshot_id]).read_bytes()
                except OSError as err:
                    e.error = str(err)
                    continue
                requests.append(render.PreviewRequest(
                    src, p.match.start, p.match.end, self.staves, e.version.key))
                ready.append(e)
            try:
                results = render.preview_many(requests)
            except Exception as err:  # shown in the window
                log.exception("previews failed")
                results = [render.PreviewResult(None, None, str(err))] * len(ready)
            for e, r in zip(ready, results):
                e.png, e.dropped, e.error = r.png, r.dropped, r.error
            for e in batch:
                GLib.idle_add(self.on_done, e)


class Sounder(threading.Thread):
    """Exports versions to audio, in batches (one MuseScore run each), when
    playback is first asked for. Cached sound comes back at once."""

    def __init__(self, objects: dict, staves, on_done):
        super().__init__(daemon=True)
        self.objects = objects
        self.staves = staves
        self.on_done = on_done
        self.queue: queue.Queue = queue.Queue()
        self.scheduled: set[int] = set()

    def request_all(self, entries: list[Entry]) -> None:
        todo = [e for e in entries if id(e) not in self.scheduled]
        self.scheduled.update(id(e) for e in todo)
        if todo:
            self.queue.put(todo)

    def run(self) -> None:
        while True:
            batch = self.queue.get()
            requests, ready = [], []
            for e in batch:
                p = e.version.points[-1]
                try:
                    src = Path(self.objects[p.snapshot_id]).read_bytes()
                except OSError as err:
                    e.sound_error = str(err)
                    continue
                requests.append(audio.AudioRequest(src, p.match.start, p.match.end, self.staves))
                ready.append(e)
            try:
                results = audio.audio_many(requests)
            except Exception as err:
                log.exception("sound failed")
                results = [audio.AudioResult(None, str(err))] * len(ready)
            for e, r in zip(ready, results):
                e.sound, e.sound_error = r.path, r.error
            for e in batch:
                GLib.idle_add(self.on_done, e)


class HistoryWindow(Gtk.Window):
    def __init__(self, store: Store, result: Result):
        super().__init__(title=f"Score History: {Path(result.score.path).stem}")
        self.store = store
        self.result = result
        self.set_default_size(1150, 640)
        self.connect("key-press-event", self.on_key)

        sel = result.selection
        ref_snap, _ = store.snapshot(result.reference_id)

        header = Gtk.HeaderBar(show_close_button=True)
        header.props.title = f"{Path(result.score.path).stem}: {bars_text(sel.start, sel.end)}"
        staves = (f"staff {sel.staves[0] + 1}" if sel.staves[0] == sel.staves[1]
                  else f"staves {sel.staves[0] + 1}–{sel.staves[1] + 1}")
        header.props.subtitle = f"{staves} · “now” is the last save, {when(ref_snap.saved_at)}"
        self.set_titlebar(header)

        # Entries, numbered as the CLI numbers them.
        self.entries: list[Entry] = []
        first_number: dict[str, int] = {}
        n = 0
        for v in result.versions:
            if v.key is None:
                self.entries.append(Entry(None, v, None))
                continue
            n += 1
            self.entries.append(Entry(n, v, first_number.get(v.key)))
            first_number.setdefault(v.key, n)
        self.current = next(e for e in reversed(self.entries) if e.number)

        self.renderer = Renderer(store, sel.staves, self.on_rendered)
        for e in self.entries:
            for p in e.version.points:
                snap, _ = store.snapshot(p.snapshot_id)
                self.renderer.objects[p.snapshot_id] = store.object_path(snap.content_hash)

        self.sounder = Sounder(self.renderer.objects, sel.staves, self.on_sound)
        self.player = None
        self.playing: Entry | None = None
        self.playing_slot: str | None = None  # "version" or "now": which button
        if Gst is not None:
            self.player = Gst.ElementFactory.make("playbin", "player")
        if self.player is not None:
            bus = self.player.get_bus()
            bus.add_signal_watch()
            bus.connect("message::eos", self.on_played)
            bus.connect("message::error", self.on_play_error)
            self.sounder.start()
            self.connect("destroy", lambda *_: self.player.set_state(Gst.State.NULL))

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, position=330)
        self.add(paned)

        # Left: version list.
        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.BROWSE)
        self.listbox.connect("row-selected", self.on_row_selected)
        self.rows: dict[int, Gtk.ListBoxRow] = {}
        for e in self.entries:
            row = self.make_row(e)
            self.rows[id(e)] = row
            self.listbox.add(row)
        left = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        left.add(self.listbox)
        paned.pack1(left, resize=False, shrink=False)

        # Right: details, preview(s), actions.
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=12)
        # The version header, with playback on the right of its first line.
        top = Gtk.Box(spacing=6)
        self.details = Gtk.Label(xalign=0, wrap=True, selectable=True)
        top.pack_start(self.details, True, True, 0)
        self.play_controls: dict[str, tuple[Gtk.Button, Gtk.Label]] = {}
        self.add_play_control(top, "version", "Play this version (Space)")
        right.pack_start(top, False, False, 0)

        pics = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.picture = self.make_picture()
        pics.pack_start(self.picture[0], False, False, 0)
        self.now_row = Gtk.Box(spacing=6)
        self.now_label = Gtk.Label(xalign=0, valign=Gtk.Align.CENTER)
        self.now_label.set_markup(f"<b>Now</b> (version {self.current.number}, last save)")
        self.now_row.pack_start(self.now_label, True, True, 0)
        self.add_play_control(self.now_row, "now", "Play the bars as they are now")
        self.now_picture = self.make_picture()
        pics.pack_start(self.now_row, False, False, 6)
        pics.pack_start(self.now_picture[0], False, False, 0)
        scroller = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroller.add(pics)
        self.fit_width = 0
        scroller.connect("size-allocate", self.on_resize)
        right.pack_start(scroller, True, True, 0)

        actions = Gtk.Box(spacing=6)
        self.star = Gtk.ToggleButton(label="☆ Star")
        self.star.connect("toggled", self.on_star)
        actions.pack_start(self.star, False, False, 0)
        self.name = Gtk.Entry(placeholder_text="Name this version", width_chars=24)
        self.name.connect("activate", self.on_name)
        self.name.connect("focus-out-event", lambda *_: self.on_name(self.name) or False)
        actions.pack_start(self.name, False, False, 0)
        self.compare = Gtk.CheckButton(label="Compare with now", active=True)
        self.compare.connect("toggled", self.on_compare)
        actions.pack_start(self.compare, False, False, 12)
        copy = Gtk.Button(label="Copy this version")
        copy.set_tooltip_text("Put these bars on the clipboard; paste them in MuseScore with Ctrl+V")
        copy.get_style_context().add_class("suggested-action")
        copy.connect("clicked", self.on_copy)
        actions.pack_end(copy, False, False, 0)
        # Confirmation after a copy with nothing to warn about (no dialog then).
        self.copied = Gtk.Label(xalign=1)
        self.copied.get_style_context().add_class("dim-label")
        actions.pack_end(self.copied, False, False, 6)
        self._copied_timer = None
        self.open_button = Gtk.Button(label="Open full save")
        self.open_button.set_tooltip_text(
            "Open the whole score as it was in this save, as a separate copy")
        self.open_button.connect("clicked", self.on_open)
        actions.pack_end(self.open_button, False, False, 0)
        right.pack_start(actions, False, False, 0)
        paned.pack2(right, resize=True, shrink=False)

        self.selected = self.current
        self.renderer.start()
        newest_first = [e for e in reversed(self.entries) if e.number and e is not self.current]
        self.renderer.request_all([self.current] + newest_first)
        self.listbox.select_row(self.rows[id(self.current)])
        GLib.idle_add(self.scroll_to_selected)

    # Building blocks

    def make_row(self, e: Entry) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.entry = e
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin=8, spacing=2)
        top = Gtk.Label(xalign=0)
        sub = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        sub.get_style_context().add_class("dim-label")
        row.top, row.sub = top, sub
        box.pack_start(top, False, False, 0)
        box.pack_start(sub, False, False, 0)
        row.add(box)
        if e.number is None:
            row.set_sensitive(False)
        self.update_row(row)
        return row

    def update_row(self, row: Gtk.ListBoxRow) -> None:
        e: Entry = row.entry
        v = e.version
        saves = len(v.points)
        if e.number is None:
            first = self.entries[0] is e
            row.top.set_markup(f"<i>{'Didn’t exist yet' if first else 'Not in these saves'}</i>")
            row.sub.set_text(f"{when(v.first.saved_at)} · {saves} save{'s' * (saves > 1)}")
            return
        label, starred = self.version_label(e)
        star = "★ " if starred else ""
        mark = {"bounded": " ~", "approximate": " ?"}.get(v.quality, "")
        name = f" · {GLib.markup_escape_text(label)}" if label else ""
        now = " (now)" if e is self.current else ""
        row.top.set_markup(f"{star}<b>{e.number}</b>{mark}{now}{name}")
        bits = [when(v.first.saved_at), f"{saves} save{'s' * (saves > 1)}"]
        if e.same_as:
            bits.append(f"same as {e.same_as}")
        row.sub.set_text(" · ".join(bits))

    def make_picture(self):
        stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, halign=Gtk.Align.START)
        image = Gtk.Image(halign=Gtk.Align.START)
        waiting = Gtk.Box(spacing=8, halign=Gtk.Align.START)
        spinner = Gtk.Spinner(active=True)
        waiting.pack_start(spinner, False, False, 0)
        waiting.pack_start(Gtk.Label(label="Drawing the previews (about 4 seconds for all of them)…"), False, False, 0)
        error = Gtk.Label(xalign=0, wrap=True)
        stack.add_named(image, "image")
        stack.add_named(waiting, "waiting")
        stack.add_named(error, "error")
        return stack, image, error

    def set_picture(self, picture, e: Entry) -> None:
        stack, image, error = picture
        if e.png:
            if getattr(image, "source", None) != e.png:
                image.source = e.png
                image.original = GdkPixbuf.Pixbuf.new_from_file(str(e.png))
                image.shown_width = None
            self.fit(image)
            stack.set_visible_child_name("image")
        elif e.error:
            error.set_text(f"Couldn’t draw this version: {e.error}")
            stack.set_visible_child_name("error")
        else:
            stack.set_visible_child_name("waiting")

    def fit(self, image) -> None:
        """Scale a preview down to the available width (never up)."""
        original = getattr(image, "original", None)
        if original is None:
            return
        width = original.get_width()
        if self.fit_width and width > self.fit_width:
            width = self.fit_width
        if image.shown_width == width:
            return
        image.shown_width = width
        if width == original.get_width():
            image.set_from_pixbuf(original)
        else:
            height = round(original.get_height() * width / original.get_width())
            image.set_from_pixbuf(original.scale_simple(width, height, GdkPixbuf.InterpType.BILINEAR))

    def on_resize(self, _scroller, allocation) -> None:
        width = max(200, allocation.width - 8)
        if width != self.fit_width:
            self.fit_width = width
            GLib.idle_add(lambda: [self.fit(p[1]) for p in (self.picture, self.now_picture)] and False)

    # Data

    def version_label(self, e: Entry) -> tuple[str, bool]:
        label, starred = "", False
        for p in e.version.points:
            snap, _ = self.store.snapshot(p.snapshot_id)
            label = label or (snap.label or "")
            starred = starred or snap.starred
        return label, starred

    # Events

    def on_row_selected(self, _listbox, row) -> None:
        if row is not None and row.entry.number:
            if row.entry is not self.selected:
                self.stop_playing()
            self.show_entry(row.entry)

    def on_compare(self, button) -> None:
        if not button.get_active() and self.playing_slot == "now":
            self.stop_playing()
        self.show_entry(self.selected)

    # Playback

    def add_play_control(self, box: Gtk.Box, slot: str, tip: str) -> None:
        """A play button with a status label to its left, at the end of `box`."""
        button = Gtk.Button(label="▶ Play", valign=Gtk.Align.START)
        button.set_tooltip_text(tip)
        button.connect("clicked", lambda _b: self.on_play(slot))
        button.set_sensitive(self.player is not None)
        box.pack_end(button, False, False, 0)
        status = Gtk.Label(xalign=1, valign=Gtk.Align.CENTER)
        status.get_style_context().add_class("dim-label")
        box.pack_end(status, False, False, 6)
        self.play_controls[slot] = (button, status)

    def on_play(self, slot: str = "version") -> None:
        """Play the selected version ("version") or the current bars ("now");
        the same button again stops, the other switches."""
        was = self.playing_slot
        self.stop_playing()
        if was == slot:
            return
        self.playing_slot = slot
        self.playing = self.selected if slot == "version" else self.current
        self.play_controls[slot][0].set_label("■ Stop")
        # This one first, then every other version, for stepping through.
        self.sounder.request_all([self.playing])
        self.sounder.request_all([x for x in reversed(self.entries) if x.number])
        self.start_playing()

    def start_playing(self) -> None:
        e = self.playing
        _, status = self.play_controls[self.playing_slot]
        if e.sound_error:
            self.stop_playing()
            status.set_text("Couldn’t make the sound")
            status.set_tooltip_text(e.sound_error)
            return
        if e.sound is None:
            status.set_text("Preparing sound…")
            return  # on_sound calls again
        self.player.set_state(Gst.State.NULL)
        self.player.set_property("uri", e.sound.as_uri())
        self.player.set_state(Gst.State.PLAYING)
        status.set_text("Playing…")
        status.set_tooltip_text(None)

    def on_sound(self, e: Entry) -> bool:
        if e is self.playing:
            self.start_playing()
        return False

    def on_played(self, _bus, _message) -> None:
        self.stop_playing()

    def on_play_error(self, _bus, message) -> None:
        err, _ = message.parse_error()
        log.error("playback failed: %s", err)
        slot = self.playing_slot or "version"
        self.stop_playing()
        self.play_controls[slot][1].set_text(f"Playback failed: {err.message}")

    def stop_playing(self) -> None:
        self.playing = None
        self.playing_slot = None
        if self.player is not None:
            self.player.set_state(Gst.State.NULL)
        for button, status in self.play_controls.values():
            button.set_label("▶ Play")
            status.set_text("")

    def show_entry(self, e: Entry) -> None:
        self.selected = e
        v = e.version
        m = v.first.match
        lines = [f"<b>Version {e.number}</b>{' (now)' if e is self.current else ''}: "
                 f"saved {when(v.first.saved_at)}, {bars_text(m.start, m.end)} in that save"]
        if len(v.points) > 1:
            lines.append(f"Unchanged through {len(v.points)} saves, until "
                         f"{when(v.points[-1].saved_at)}")
        if e.same_as:
            lines.append(f"Same music as version {e.same_as}.")
        if QUALITY_TEXT.get(v.quality):
            # The match notes, minus the one that only repeats the quality.
            notes = sorted({p.match.note for p in v.points if p.match.note
                            and p.match.note != "matched by the surrounding bars"})
            lines.append(f"<i>{QUALITY_TEXT[v.quality].capitalize()}</i>"
                         + (f": {GLib.markup_escape_text('; '.join(notes))}" if notes else "")
                         + ". Bars were split, joined or rebuilt in between.")
        if e.dropped:
            what = ", ".join(f"{c} {t.lower()}{'s' * (c > 1)}" for t, c in e.dropped.items())
            lines.append(f"Not drawn, continues past the edge: {what}.")
        self.details.set_markup("\n".join(lines))
        self.set_picture(self.picture, e)
        comparing = self.compare.get_active() and e is not self.current
        self.now_row.set_visible(comparing)
        self.now_picture[0].set_visible(comparing)
        if comparing:
            self.set_picture(self.now_picture, self.current)
        label, starred = self.version_label(e)
        self.star.handler_block_by_func(self.on_star)
        self.star.set_active(starred)
        self.star.set_label("★ Starred" if starred else "☆ Star")
        self.star.handler_unblock_by_func(self.on_star)
        self.name.set_text(label)
        self.renderer.request(e, urgent=True)

    def on_rendered(self, e: Entry) -> bool:
        if e is self.selected:
            self.show_entry(e)
        elif e is self.current and self.compare.get_active():
            self.set_picture(self.now_picture, e)
        return False

    def on_star(self, button) -> None:
        e = self.selected
        on = button.get_active()
        ids = [p.snapshot_id for p in e.version.points]
        self.store.set_starred(ids[:1] if on else ids, on)
        button.set_label("★ Starred" if on else "☆ Star")
        self.update_row(self.rows[id(e)])

    def on_name(self, entry) -> None:
        e = self.selected
        if e is None or e.number is None:
            return
        text = entry.get_text().strip()
        if text == self.version_label(e)[0]:
            return
        self.store.set_label([p.snapshot_id for p in e.version.points], text or None)
        self.update_row(self.rows[id(e)])

    def on_copy(self, _button) -> None:
        from .clipboard import crossings, staff_list, to_clipboard
        from .timing import bar_lengths, bar_starts
        e = self.selected
        # The newest save of this version: the same music as the first, with
        # bar numbers closest to today's.
        p = e.version.points[-1]
        try:
            snap, _ = self.store.snapshot(p.snapshot_id)
            doc = self.renderer_doc(snap.content_hash)
            to_clipboard(staff_list(doc, p.match.start, p.match.end, self.result.selection.staves))
        except Exception as err:
            log.exception("copy failed")
            self.message(f"Couldn’t copy this version: {err}")
            return
        sel = self.result.selection
        old_starts = bar_starts(bar_lengths(doc.staves[0]))
        now_doc = self.renderer_doc(self.store.snapshot(self.result.reference_id)[0].content_hash)
        now_starts = bar_starts(bar_lengths(now_doc.staves[0]))
        old_len = old_starts[p.match.end + 1] - old_starts[p.match.start]
        now_len = now_starts[sel.end + 1] - now_starts[sel.start]
        how = (f"In MuseScore, click bar {sel.start + 1} (staff {sel.staves[0] + 1}) "
               f"and press Ctrl+V. Ctrl+Z undoes it.")
        text = self.crossing_text(
            crossings(now_doc, sel.start, sel.end, sel.staves),
            crossings(doc, p.match.start, p.match.end, sel.staves),
            shift=sel.start - p.match.start, start=sel.start)
        if old_len != now_len:
            more = old_len > now_len
            diff = abs(old_len - now_len) * 4
            amount = f"{diff.numerator}" if diff.denominator == 1 else f"{float(diff):g}"
            text += (f"\n\nNote: this version is {amount} quarter note"
                     f"{'s' * (diff != 1)} {'longer' if more else 'shorter'} than the bars "
                     f"now. Pasting replaces music by duration, so "
                     + ("it will also overwrite the start of the bars after the selection. "
                        "Insert bars first if you want to keep them."
                        if more else "the end of the current bars will stay as it is. "
                        "Remove or adjust those bars afterwards if needed."))
        if text:  # something to warn about: worth stopping for
            self.message(f"Version {e.number} is on the clipboard.\n\n{how}{text}")
        else:
            self.show_copied(f"✓ Version {e.number} copied: Ctrl+V at bar {sel.start + 1}")

    def show_copied(self, text: str) -> None:
        """A short confirmation beside the button, gone after 8 seconds."""
        self.copied.set_text(text)
        if self._copied_timer:
            GLib.source_remove(self._copied_timer)

        def clear():
            self.copied.set_text("")
            self._copied_timer = None
            return False
        self._copied_timer = GLib.timeout_add_seconds(8, clear)

    @staticmethod
    def crossing_text(now, old, shift: int, start: int) -> str:
        """Explain what a paste at bar `start` (0-based) cuts or leaves behind.

        MuseScore pastes a spanner only when both its ends are pasted. `now`
        and `old` count crossings (see clipboard.crossings) in the current
        bars and in the version; `shift` maps the version's bar numbers to
        today's. Seen in MuseScore 4.7: ties and slurs running into the
        pasted bars are removed, and an octave line running into them stops
        where the paste starts. Other cases are untested, so they get a
        "check it" line.
        """
        def where(c):
            staff = f" (staff {c.staff + 1})" if c.staff is not None else ""
            if c.kind == "Tie":
                note = f" on {c.note}" if c.note else ""
                return f"tie{note}{staff}, bar {c.from_bar + 1} to {c.to_bar + 1}"
            kind = {"Slur": "slur", "HairPin": "hairpin", "Ottava": "octave line",
                    "Pedal": "pedal line", "TextLine": "text line"}.get(c.kind, c.kind.lower())
            return f"{kind}{staff} from bar {c.from_bar + 1} to bar {c.to_bar + 1}"

        def times(n):
            return f" ({n}×)" if n > 1 else ""

        def fix(c, cut_now=True):
            if c.kind == "Tie":
                note = f"the {c.note}" if c.note else "that note"
                return f"to re-tie: click {note} in bar {c.from_bar + 1}, press T"
            if c.kind == "Slur":
                return "to redo: select its first to last note, press S"
            if c.from_bar < start:
                stop = f"it will stop at the end of bar {start}; " if cut_now else ""
                return (f"{stop}to lengthen it, double-click it and press Shift+→ "
                        f"until it reaches the end of bar {c.to_bar + 1}")
            return "check it after pasting"

        def cut_only(c):
            if c.kind not in ("Tie", "Slur") and c.from_bar < start:
                return f"it will stop at the end of bar {start}"
            return ""

        def lines(items, how):
            out = []
            for c, n in sorted(items.items(), key=lambda x: (x[0].from_bar, x[0].staff or 0)):
                hint = how(c)
                out.append(f"• {where(c)}{times(n)}" + (f": {hint}" if hint else ""))
            return "\n".join(out)

        moved = {replace(c, from_bar=c.from_bar + shift, to_bar=c.to_bar + shift): n
                 for c, n in old.items()}
        both = {c: n for c, n in now.items() if c in moved}
        only_now = {c: n for c, n in now.items() if c not in moved}
        only_old = {c: n for c, n in moved.items() if c not in now}
        out = ""
        if both:
            out += ("\n\nPasting cuts these, because their other end isn’t pasted. "
                    "This version had them too, so redo them after pasting:\n" + lines(both, fix))
        if only_now:
            out += ("\n\nPasting also cuts these, which this version didn’t have:\n"
                    + lines(only_now, cut_only))
        if only_old:
            out += ("\n\nThis version also had these, which won’t be pasted:\n"
                    + lines(only_old, lambda c: fix(c, cut_now=False)))
        return out

    def renderer_doc(self, content_hash: str):
        from .history import DocCache
        if not hasattr(self, "_docs"):
            self._docs = DocCache(self.store)
        return self._docs.get(content_hash)

    def on_open(self, _button) -> None:
        e = self.selected
        p = e.version.first
        try:
            path = open_copy(self.store, p.snapshot_id)
            subprocess.Popen([render.MUSESCORE, str(path)], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env=clean_env())
        except Exception as err:
            self.message(f"Couldn’t open the save: {err}")

    def on_key(self, _w, event) -> bool:
        from gi.repository import Gdk
        if self.name.has_focus():
            return False
        rows = [r for r in self.listbox.get_children() if r.entry.number]
        cur = self.listbox.get_selected_row()
        i = rows.index(cur) if cur in rows else len(rows) - 1
        if event.keyval in (Gdk.KEY_Up, Gdk.KEY_Left):
            i = max(0, i - 1)
        elif event.keyval in (Gdk.KEY_Down, Gdk.KEY_Right):
            i = min(len(rows) - 1, i + 1)
        elif event.keyval == Gdk.KEY_Escape:
            self.close()
            return True
        elif event.keyval == Gdk.KEY_space:
            if self.playing is not None:
                self.stop_playing()
            elif self.player is not None:
                self.on_play("version")
            return True
        else:
            return False
        self.listbox.select_row(rows[i])
        rows[i].grab_focus()
        return True

    def scroll_to_selected(self) -> bool:
        row = self.listbox.get_selected_row()
        if row:
            row.grab_focus()
        return False

    def message(self, text: str) -> None:
        d = Gtk.MessageDialog(transient_for=self, modal=True, text=text,
                              buttons=Gtk.ButtonsType.OK)
        d.run()
        d.destroy()


def open_copy(store: Store, snapshot_id: int) -> Path:
    """Write a snapshot to a clearly named copy outside the Scores folder, so
    the watcher doesn't record it and the real score is never touched."""
    snap, score_path = store.snapshot(snapshot_id)
    folder = store.data_dir / "opened"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromtimestamp(snap.saved_at).strftime("%Y-%m-%d %H%M%S")
    path = folder / f"{Path(score_path).stem} (version {stamp}).mscz"
    if not path.exists():
        path.write_bytes(store.object_path(snap.content_hash).read_bytes())
    return path


def clean_env() -> dict:
    """The environment without what MuseScore's AppImage adds for itself."""
    env = dict(os.environ)
    for k in ("LD_LIBRARY_PATH", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "QML_IMPORT_PATH",
              "APPDIR", "APPIMAGE", "ARGV0", "OWD", "PYTHONPATH", "PYTHONHOME"):
        env.pop(k, None)
    return env


def show_message(text: str, secondary: str = "") -> None:
    """A message on its own, for when there is nothing to browse."""
    d = Gtk.MessageDialog(text=text, secondary_text=secondary or None,
                          buttons=Gtk.ButtonsType.OK, title="Score History")
    d.run()
    d.destroy()


def run(store: Store, result: Result) -> None:
    win = HistoryWindow(store, result)
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    win.show_entry(win.current)  # hides the comparison until asked for
    Gtk.main()
