"""Sound for a few bars of a snapshot.

The excerpt built for previews (render.build_excerpt) is exported to audio
with MuseScore's command line, which uses the score's own sounds (Muse
Sounds, if the score uses them). For listening, the excerpt needs more than
for looking at it (`prepare_audio`, called by build_excerpt(audio=True)):

- the tempo and the dynamic in force at the first bar, which may be set
  earlier in the score (a hairpin without an end dynamic counts as one
  level up or down, as MuseScore plays it);
- octave lines, hairpins, pedal lines and other lines that run into or out
  of the bars are cut at the edges instead of dropped: an 8va line changes
  the pitch;
- repeats, voltas and jumps are removed, so each bar plays once;
- repeat-bar signs (%) are replaced by the notes they repeat, since those
  bars may not be in the excerpt;
- a part's other staves stay, silenced: a piano's dynamics and hairpins are
  often written on one staff and apply to both.

Seen in testing: an end repeat in the first bar played it twice, and a
dropped 8va line put a note an octave low. Tempo changes are kept only when
the top staff of the score is part of the selection (MuseScore keeps them
there). Ties into the first bar are cut, so a tied note sounds again there.

Exports take about 4 seconds, mostly MuseScore starting, so a batch of
versions is exported in one run and the result cached by content.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from bisect import bisect_right
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from .timing import (bar_lengths, bar_starts, fmt, spanner_target,
                     walk_voice_durations)

# Raise when the audio excerpt or the export changes, to refresh the cache.
AUDIO_VERSION = 1
FORMAT = "ogg"

# Spanners that join notes; the rest are lines over a stretch of time.
NOTE_SPANNERS = {"Tie", "Slur", "Glissando", "GuitarBend", "NoteLine"}
REPEAT_TAGS = ("startRepeat", "endRepeat")
JUMP_TAGS = ("Jump", "Marker")


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base) / "score-history" / "audio"


# Preparing the excerpt

def _location(measures: int, fractions: Fraction) -> ET.Element:
    loc = ET.Element("location")
    if measures:
        ET.SubElement(loc, "measures").text = str(measures)
    if fractions:
        ET.SubElement(loc, "fractions").text = fmt(fractions)
    return loc


def _point(sp: ET.Element, side: str, frm: tuple[int, Fraction], to: tuple[int, Fraction]) -> None:
    """Make the `side` (next/prev) of spanner element `sp`, at bar position
    `frm`, point at bar position `to`."""
    el = sp.find(side)
    if el is None:
        el = ET.SubElement(sp, side)
    for old in el.findall("location"):
        el.remove(old)
    el.insert(0, _location(to[0] - frm[0], to[1] - frm[1]))


def _voice(measure: ET.Element, index: int) -> ET.Element:
    voices = measure.findall("voice")
    while len(voices) <= index:
        v = ET.Element("voice")
        # After the last voice, or before anything that isn't a voice's sibling.
        pos = list(measure).index(voices[-1]) + 1 if voices else len(measure)
        measure.insert(pos, v)
        voices.append(v)
    return voices[index]


def _clip_lines(bars: list[ET.Element], lengths: list[Fraction], starts: list[Fraction],
                start: int, end: int) -> None:
    """Cut lines (octave lines, hairpins...) of one staff at bars start..end:
    a line starting earlier gets a new start at the first bar, one ending
    later a new end at the end of the last bar."""
    lo, hi = starts[start], starts[end + 1]
    actions = []
    for b in range(0, min(end, len(bars) - 1) + 1):
        for v, voice in enumerate(bars[b].findall("voice")):
            for el, rpos, _ in walk_voice_durations(voice, lengths[b]):
                if el.tag != "Spanner" or el.get("type") in NOTE_SPANNERS | {"Volta"}:
                    continue
                loc = el.find("next/location")
                if loc is None:
                    continue
                s = starts[b] + rpos
                e = spanner_target(loc, b, rpos, starts)
                # A line ending at the last bar line keeps its end mark in the
                # next bar, which is cut away: it needs a new end too.
                if e <= lo or s >= hi or (s >= lo and e < hi):
                    continue  # outside the bars, or wholly inside
                actions.append((el, b, rpos, v, voice, e))
    for el, b, rpos, v, voice, e in actions:
        kind = el.get("type")
        end_el, end_at = _find_end(bars, lengths, starts, kind, starts[b] + rpos, e)
        # The start.
        if starts[b] + rpos >= lo:
            start_el, start_at = el, (b, rpos)
        else:
            start_el = ET.fromstring(ET.tostring(el))
            for child in start_el.findall("eid"):
                start_el.remove(child)
            _voice(bars[start], v).insert(0, start_el)
            start_at = (start, Fraction(0))
        # The end.
        if e < hi and end_el is None:
            continue  # its end can't be found: leave it to be dropped
        if e >= hi:  # the old end is in a bar that will be cut away
            end_el = ET.Element("Spanner", type=kind)
            ET.SubElement(end_el, "prev")
            last = _voice(bars[end], v)
            cursor = Fraction(0)
            for _, pos, step in walk_voice_durations(last, lengths[end]):
                cursor = pos + step
            if cursor != lengths[end]:
                last.append(_location(0, lengths[end] - cursor))
            last.append(end_el)
            end_at = (end, lengths[end])
        _point(start_el, "next", start_at, end_at)
        _point(end_el, "prev", end_at, start_at)


def _find_end(bars, lengths, starts, kind, s, e):
    """The end element, and its bar position, of a line of type `kind` from
    position s to e."""
    eb = max(0, bisect_right(starts, e) - 1)
    for b in (eb, eb - 1):
        if not 0 <= b < len(bars):
            continue
        for voice in bars[b].findall("voice"):
            for el, rpos, _ in walk_voice_durations(voice, lengths[b]):
                loc = el.find("prev/location") if el.tag == "Spanner" else None
                if loc is None or el.get("type") != kind:
                    continue
                if spanner_target(loc, b, rpos, starts) == s and starts[b] + rpos == e:
                    return el, (b, rpos)
    return None, None


def _last_before(bars: list[ET.Element], bar: int, tag: str) -> ET.Element | None:
    for m in reversed(bars[:bar]):
        hits = m.findall(f".//{tag}")
        if hits:
            return hits[-1]
    return None


def _lead(measure: ET.Element, el: ET.Element) -> None:
    """Put `el` at the very start of the bar's first voice, unless an element
    of its kind is already there before the first note or rest."""
    voice = _voice(measure, 0)
    for child in voice:
        if child.tag in ("Chord", "Rest", "location"):
            break
        if child.tag == el.tag:
            return
    copy = ET.fromstring(ET.tostring(el))
    for child in copy.findall("eid"):
        copy.remove(child)
    voice.insert(0, copy)


LEVELS = [("ppp", 16), ("pp", 33), ("p", 49), ("mp", 64), ("mf", 80),
          ("f", 96), ("ff", 112), ("fff", 126)]
DEFAULT_LEVEL = 4  # mf: MuseScore's velocity 80 before any dynamic


def _dynamic_in_force(staff_bars: list[list[ET.Element]], lengths: list[Fraction],
                      starts: list[Fraction], bar: int) -> ET.Element | None:
    """The dynamic in force at the start of `bar` for one part (its staves).

    The latest Dynamic before it, moved one level by each hairpin that
    started after it and ended by `bar` without a dynamic of its own: that is
    how MuseScore plays a hairpin with no dynamic at its end. None if there
    is nothing to say (no dynamic and no hairpin).
    """
    last, last_at = None, Fraction(-1)
    hairpins = []  # (start, end, +1/-1)
    for b in range(bar):
        for bars in staff_bars:
            for voice in bars[b].findall("voice"):
                for el, pos, _ in walk_voice_durations(voice, lengths[b]):
                    at = starts[b] + pos
                    if el.tag == "Dynamic" and at >= last_at:
                        last, last_at = el, at
                    elif el.tag == "Spanner" and el.get("type") == "HairPin":
                        loc = el.find("next/location")
                        if loc is not None:
                            kind = el.findtext("HairPin/subtype", "0")
                            hairpins.append((at, spanner_target(loc, b, pos, starts),
                                             -1 if kind in ("1", "3") else 1))
    steps = sum(d for s, e, d in hairpins if s >= last_at and e <= starts[bar])
    if not steps:
        return last
    level = DEFAULT_LEVEL
    if last is not None:
        names = [n for n, _ in LEVELS]
        sub = last.findtext("subtype")
        if sub not in names:
            return last  # sfz, fp...: leave as is
        level = names.index(sub)
    name, velocity = LEVELS[max(0, min(len(LEVELS) - 1, level + steps))]
    dyn = ET.Element("Dynamic")
    ET.SubElement(dyn, "subtype").text = name
    ET.SubElement(dyn, "velocity").text = str(velocity)
    return dyn


def _mute(bars: list[ET.Element]) -> None:
    for m in bars:
        for note in m.iter("Note"):
            for old in note.findall("play"):
                note.remove(old)
            ET.SubElement(note, "play").text = "0"


def _source_bar(bars: list[ET.Element], b: int) -> int:
    """The bar whose notes bar `b` plays: itself, or for a bar in a repeat-bar
    group (the % sign, `measureRepeatCount`), the bar it repeats, followed
    back through repeats of repeats."""
    seen = set()
    while b not in seen and 0 <= b < len(bars):
        seen.add(b)
        count = bars[b].findtext("measureRepeatCount")
        if not count:
            return b
        first = b - (int(count) - 1)
        size = None
        for j in range(max(0, first), min(len(bars), first + 4)):
            sign = bars[j].find("voice/MeasureRepeat")
            if sign is not None:
                size = int(sign.findtext("subtype", "1") or 1)
                break
        if not size:
            return b
        b -= size
    return b


def _unroll_repeat_bars(bars: list[ET.Element], start: int, end: int) -> None:
    """Replace repeat-bar signs in bars start..end with the notes they stand
    for: the bars they repeat may not be in the excerpt."""
    # All sources first: replacing a bar removes the sign the rest of its
    # group needs.
    sources = {b: _source_bar(bars, b) for b in range(start, end + 1)}
    for b, src in sources.items():
        if src == b:
            continue
        m = bars[b]
        for el in list(m):
            if el.tag in ("voice", "measureRepeatCount"):
                m.remove(el)
        for voice in bars[src].findall("voice"):
            copy = ET.fromstring(ET.tostring(voice))
            for parent in list(copy.iter()):
                for child in list(parent):
                    if child.tag in ("eid", "Clef", "KeySig", "TimeSig"):
                        parent.remove(child)
            m.append(copy)


def prepare_audio(score: ET.Element, start: int, end: int, selected: range) -> range:
    """Change the full score in place so that, cut to bars start..end, it
    plays as those bars of the `selected` staves do in the score. Run before
    cutting; cut to the staves returned.

    Those are all staves of the instruments selected: a piano's dynamics and
    hairpins are usually written on one staff and apply to both, so the
    other staff stays, with its notes silenced.
    """
    staves = score.findall("Staff")
    all_bars = [st.findall("Measure") for st in staves]
    lengths = bar_lengths(all_bars[0])
    starts = bar_starts(lengths)

    parts: list[range] = []
    first = 0
    for part in score.findall("Part"):
        n = len(part.findall("Staff"))
        parts.append(range(first, first + n))
        first += n
    touched = [r for r in parts if set(r) & set(selected)] or [selected]
    keep = range(touched[0].start, touched[-1].stop)

    for k in keep:  # first: it replaces whole bars
        _unroll_repeat_bars(all_bars[k], start, end)
    for part in touched:
        dyn = _dynamic_in_force([all_bars[k] for k in part], lengths, starts, start)
        if dyn is not None:
            _lead(all_bars[part.start][start], dyn)
    for k in keep:
        bars = all_bars[k]
        _clip_lines(bars, lengths, starts, start, end)
        if k not in selected:
            _mute(bars[start:end + 1])
        for m in bars[start:end + 1]:
            for tag in REPEAT_TAGS:
                for el in m.findall(tag):
                    m.remove(el)
            for voice in m.findall("voice"):
                for el in list(voice):
                    if el.tag in JUMP_TAGS or (el.tag == "Spanner" and el.get("type") == "Volta"):
                        voice.remove(el)
            for el in list(m):
                if el.tag in JUMP_TAGS:
                    m.remove(el)

    tempo = _last_before(all_bars[0], start, "Tempo")
    if tempo is not None:
        _lead(all_bars[keep.start][start], tempo)
    if keep.start > 0:
        # Tempo marks sit on the top staff, which isn't part of the excerpt:
        # copy those in the bars to the first kept staff, at the same place.
        for b in range(start, end + 1):
            marks = [(el, pos) for el, pos, _ in walk_voice_durations(
                _voice(all_bars[0][b], 0), lengths[b]) if el.tag == "Tempo"]
            for el, pos in marks:
                _insert_at(all_bars[keep.start][b], lengths[b], pos, el)
    return keep


def _insert_at(measure: ET.Element, length: Fraction, pos: Fraction, el: ET.Element) -> None:
    """Put a copy of `el` in the bar's first voice at `pos`: before the note
    or rest that starts there, or the last one starting before it."""
    copy = ET.fromstring(ET.tostring(el))
    for child in copy.findall("eid"):
        copy.remove(child)
    voice = _voice(measure, 0)
    index = 0
    for i, (child, at, _) in enumerate(walk_voice_durations(voice, length)):
        if child.tag in ("Chord", "Rest") and at <= pos:
            index = i
    voice.insert(index, copy)


# Exporting

@dataclass
class AudioRequest:
    src: bytes
    start: int
    end: int
    staves: tuple[int, int]


def export_batch(jobs: list[tuple[bytes, Path]], *, timeout: int = 600) -> dict[Path, str | None]:
    """Export several .mscz files to audio in one MuseScore run.
    Returns {output path: None if written, else an error message}."""
    from .render import MUSESCORE
    if not jobs:
        return {}
    if not os.path.exists(MUSESCORE):
        return {Path(out): f"MuseScore not found at {MUSESCORE}" for _, out in jobs}
    results: dict[Path, str | None] = {}
    with tempfile.TemporaryDirectory(prefix="score-history-audio-") as tmp:
        spec = []
        for i, (data, _) in enumerate(jobs):
            src = Path(tmp) / f"excerpt{i}.mscz"
            src.write_bytes(data)
            spec.append({"in": str(src), "out": str(Path(tmp) / f"sound{i}.{FORMAT}")})
        job_file = Path(tmp) / "jobs.json"
        job_file.write_text(json.dumps(spec))
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        try:
            proc = subprocess.run([MUSESCORE, "-j", str(job_file)], env=env,
                                  capture_output=True, timeout=timeout)
            failure = (f"MuseScore wrote no sound (exit {proc.returncode}): "
                       + (proc.stderr or b"").decode(errors="replace")[-300:])
        except subprocess.TimeoutExpired:
            failure = f"MuseScore took longer than {timeout}s"
        for i, (_, out) in enumerate(jobs):
            out = Path(out)
            made = Path(tmp) / f"sound{i}.{FORMAT}"
            if not made.exists() or made.stat().st_size == 0:
                results[out] = failure
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp_out = out.with_name(f".{out.name}.{os.getpid()}.tmp")
            tmp_out.write_bytes(made.read_bytes())
            os.replace(tmp_out, out)
            results[out] = None
    return results


@dataclass
class AudioResult:
    path: Path | None
    error: str | None = None


def audio_many(requests: list[AudioRequest], *, cache: Path | None = None) -> list[AudioResult]:
    """Cached sound for each request; the missing ones in one MuseScore run.

    Cached by the excerpt's score itself, since the sound depends on more
    than the selected bars (tempo, dynamics and lines set earlier).
    """
    from .render import build_excerpt
    results: list[AudioResult] = []
    jobs: dict[Path, bytes] = {}
    for r in requests:
        try:
            ex = build_excerpt(r.src, r.start, r.end, r.staves, audio=True)
        except Exception as e:
            results.append(AudioResult(None, f"can't cut out the bars: {e}"))
            continue
        name = hashlib.sha256(f"{AUDIO_VERSION}:".encode() + ex.score_xml).hexdigest()
        path = (cache or cache_dir()) / f"{name}.{FORMAT}"
        results.append(AudioResult(path))
        if not path.exists():
            jobs.setdefault(path, ex.data)
    errors = export_batch([(data, p) for p, data in jobs.items()])
    for r in results:
        if r.path is not None and errors.get(r.path):
            r.error, r.path = errors[r.path], None
    return results
