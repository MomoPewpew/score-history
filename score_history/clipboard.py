"""Building MuseScore's clipboard format for some bars of a snapshot.

When bars are copied, MuseScore puts `application/musescore/stafflist` on the
clipboard: a `<StaffList>` with one `<Staff>` per staff. The format, worked
out from real copies (experiments/clipboard/reference/):

- Each staff's bars are flattened into one stream, voice by voice: no
  `<Measure>` or `<voice>` wrappers, no bar IDs (`<eid>`).
- A cursor (position in whole notes, and voice) starts at 0 and carries on
  from one staff to the next; the voice goes back to 0 at each staff.
  Whenever an element is somewhere else, a `<location>` moves the cursor:
  `<voices>` (relative voice change) and `<fractions>` (relative time).
  Chords and rests move it on by their duration. Positions are those of the
  full score, so the first staff starts with a jump to the selection.
- `<voiceOffset>` lists each voice used, with where its first element is,
  in ticks (480 per quarter) from the start of the selection.
- Spanner ends (ties, slurs...) are plain time distances (`<fractions>`),
  not bars plus fractions as in the score file. The start of a spanner also
  states its length as `<ticks_f>` inside the Tie/Slur/... element.
- Spanners attached to the voice (octave lines, hairpins...) that started
  before the selection are left out; their start isn't copied. Ties and slurs
  on notes and chords keep both ends.
- `len` and `ticks_f` are written in quarters, unreduced ("6/4", "2/4");
  other fractions are reduced ("1/2").
- Key and time signatures and clefs at the very start of the selection are
  left out; later ones are kept. Bar-level settings (repeats, irregular bar
  lengths, layout) are not part of it.

Pasting this with Ctrl+V lets MuseScore make the change, so it can be undone.
"""

from __future__ import annotations

import shutil
import subprocess
import xml.etree.ElementTree as ET
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction

from .excerpt import ScoreDoc
from .timing import (bar_lengths, bar_starts, fmt, frac, spanner_target,
                     walk_voice_durations)

MIME = "application/musescore/stafflist"
TICKS_PER_WHOLE = 1920
START_ONLY = ("KeySig", "TimeSig", "Clef")


def quarters(f: Fraction) -> str:
    """MuseScore's form for lengths: in quarters when whole ("6/4"), else reduced."""
    q = f * 4
    return f"{q.numerator}/4" if q.denominator == 1 else fmt(f)


def _starts_before(el: ET.Element, bar: int, rpos: Fraction, tick0: Fraction,
                   starts: list[Fraction]) -> bool:
    """A voice-level spanner end whose start lies before the selection."""
    loc = el.find("prev/location")
    return el.tag == "Spanner" and loc is not None and \
        spanner_target(loc, bar, rpos, starts) < tick0


def _convert(el: ET.Element, bar: int, rpos: Fraction, abs_pos: Fraction,
             starts: list[Fraction]) -> ET.Element:
    """Copy an element for the clipboard: no IDs, spanner ends as distances."""
    out = ET.fromstring(ET.tostring(el))
    for parent in out.iter():
        for child in list(parent):
            if child.tag in ("eid", "linkedMain"):
                parent.remove(child)
    for sp in out.iter("Spanner"):
        for side in ("next", "prev"):
            loc = sp.find(f"{side}/location")
            if loc is None:
                continue
            delta = spanner_target(loc, bar, rpos, starts) - abs_pos
            for child in list(loc):
                loc.remove(child)
            if delta:
                ET.SubElement(loc, "fractions").text = fmt(delta)
            if side == "next":
                body = sp.find(sp.get("type", ""))
                if body is not None and body.find("ticks_f") is None:
                    ET.SubElement(body, "ticks_f").text = quarters(delta)
    return out


def staff_list(doc: ScoreDoc, start: int, end: int, staves: tuple[int, int],
               version: str = "4.70") -> bytes:
    """The clipboard XML for bars start..end (0-based, inclusive) of staves
    staves[0]..staves[1]."""
    starts = bar_starts(bar_lengths(doc.staves[0]))
    lengths = [starts[i + 1] - starts[i] for i in range(len(starts) - 1)]
    tick0, tick1 = starts[start], starts[end + 1]
    root = ET.Element("StaffList", {
        "version": version, "tick": fmt(tick0), "len": quarters(tick1 - tick0),
        "staff": "0", "staves": str(staves[1] - staves[0] + 1)})
    cursor = Fraction(0)
    for n, k in enumerate(range(staves[0], staves[1] + 1)):
        staff_el = ET.SubElement(root, "Staff", {"id": str(n)})
        voices: dict[int, list] = {}
        for bar in range(start, end + 1):
            measure = doc.staves[k][bar]
            for v, voice in enumerate(measure.findall("voice")):
                for el, rpos, step in walk_voice_durations(voice, lengths[bar]):
                    if el.tag == "location":
                        continue  # gaps are rewritten as cursor moves
                    abs_pos = starts[bar] + rpos
                    if el.tag in START_ONLY and abs_pos == tick0:
                        continue
                    if _starts_before(el, bar, rpos, tick0, starts):
                        continue
                    voices.setdefault(v, []).append((abs_pos, bar, rpos, step, el))
        offsets = ET.SubElement(staff_el, "voiceOffset")
        for v in sorted(voices):
            first = voices[v][0][0] - tick0
            ET.SubElement(offsets, "voice", {"id": str(v)}).text = \
                str(int(first * TICKS_PER_WHOLE))
        current_voice = 0
        for v in sorted(voices):
            for abs_pos, bar, rpos, step, el in voices[v]:
                if v != current_voice or abs_pos != cursor:
                    loc = ET.SubElement(staff_el, "location")
                    if v != current_voice:
                        ET.SubElement(loc, "voices").text = str(v - current_voice)
                    if abs_pos != cursor:
                        ET.SubElement(loc, "fractions").text = fmt(abs_pos - cursor)
                    current_voice, cursor = v, abs_pos
                staff_el.append(_convert(el, bar, rpos, abs_pos, starts))
                cursor += step
    ET.indent(root, "  ")
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8") + b"\n"


def to_clipboard(data: bytes) -> None:
    """Offer `data` on the X11 clipboard as copied MuseScore bars.

    xclip forks and keeps serving the clipboard until something else is copied.
    """
    if not shutil.which("xclip"):
        raise RuntimeError("xclip is not installed")
    subprocess.run(["xclip", "-selection", "clipboard", "-t", MIME, "-i"],
                   input=data, check=True, timeout=10)


# Spanners that join notes or chords. Every other kind (octave lines,
# hairpins, pedal lines...) runs over a stretch of time whose end is the
# position just after the last thing it covers.
NOTE_SPANNERS = {"Tie", "Slur", "Glissando", "GuitarBend", "NoteLine"}


@dataclass(frozen=True)
class Crossing:
    """A tie, slur or other spanner with one end outside some bars."""
    kind: str      # Tie, Slur, Ottava, HairPin...
    from_bar: int  # 0-based, where it starts
    to_bar: int    # 0-based, the last bar it reaches
    staff: int | None = None  # 0-based
    note: str | None = None   # for ties: the tied note, e.g. "D5"


def note_name(note: ET.Element) -> str:
    """Spelled pitch with octave ("D5", "F#3", "Bb2") from <pitch> and <tpc>."""
    pitch = int(note.findtext("pitch", "60"))
    tpc = int(note.findtext("tpc", "14"))
    letter = "FCGDAEB"[(tpc + 1) % 7]
    alter = (tpc + 1) // 7 - 2  # -2..2
    octave = (pitch - alter) // 12 - 1
    return letter + {-2: "bb", -1: "b", 0: "", 1: "#", 2: "##"}.get(alter, "") + str(octave)


def crossings(doc: ScoreDoc, start: int, end: int, staves: tuple[int, int]) -> Counter:
    """Spanners in bars start..end of the staves with their other end outside
    them, counted by Crossing (kind, bars, staff, and the note for ties).

    MuseScore pastes a spanner only when both of its ends are pasted, so these
    are the ones a paste over these bars cuts (in the score now), or leaves
    behind (in the version being pasted). Seen in MuseScore 4.7: ties and
    slurs into the pasted bars are removed; an octave line running into them
    is shortened to end where the paste starts.

    A line ending exactly at a bar line reaches only the bar before it, so an
    octave line ending where the selection starts doesn't count.
    """
    starts = bar_starts(bar_lengths(doc.staves[0]))
    lengths = [starts[i + 1] - starts[i] for i in range(len(starts) - 1)]

    def last_bar(position: Fraction, kind: str) -> int:
        bar = max(0, bisect_right(starts, position) - 1)
        if kind not in NOTE_SPANNERS and bar > 0 and starts[bar] == position:
            bar -= 1  # ends at the bar line: covers up to the bar before
        return bar

    found: Counter = Counter()
    for k in range(staves[0], staves[1] + 1):
        for bar in range(start, end + 1):
            for voice in doc.staves[k][bar].findall("voice"):
                for el, rpos, _ in walk_voice_durations(voice, lengths[bar]):
                    # (owner, spanner) pairs: the element itself may be one
                    # (octave lines, hairpins), or carry them (ties on notes).
                    pairs = [(None, el)] if el.tag == "Spanner" else []
                    pairs += [(o, sp) for o in el.iter() for sp in o.findall("Spanner")]
                    for owner, sp in pairs:
                        kind = sp.get("type", "Spanner")
                        on_note = owner is not None and owner.tag == "Note"
                        note = note_name(owner) if kind == "Tie" and on_note else None
                        here = starts[bar] + rpos
                        for side in ("next", "prev"):
                            loc = sp.find(f"{side}/location")
                            if loc is None:
                                continue
                            target = spanner_target(loc, bar, rpos, starts)
                            if side == "next":
                                ends = (bar, last_bar(target, kind))
                                other = ends[1]
                            else:
                                ends = (max(0, bisect_right(starts, target) - 1),
                                        last_bar(here, kind))
                                other = ends[0]
                                if ends[1] < start:
                                    continue  # ends at the selection's first bar line
                            if start <= other <= end:
                                continue
                            found[Crossing(kind, *ends, staff=k, note=note)] += 1
    return found
