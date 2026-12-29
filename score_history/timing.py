"""Where things are in time, for a MuseScore 4 score file.

Positions are Fractions of a whole note, as MuseScore writes them ("3/4").

- Bar lengths come from the time signature in force, or a bar's own `len`
  attribute (irregular bars, e.g. after splitting a bar).
- Within a voice, each Chord or Rest advances the position by its duration:
  durationType, times 1.5, 1.75... for dots, times normalNotes/actualNotes
  inside a Tuplet (nested tuplets multiply). Grace notes take no time.
  A `<location>` directly in a voice moves the position (used for gaps).
- A spanner end (`<next>`/`<prev>` with `<location>`) is written in bars and
  fractions relative to the element: `measures` bars on, at the element's
  position within its bar plus `fractions`.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from fractions import Fraction

BASE = {
    "longa": Fraction(4), "breve": Fraction(2), "whole": Fraction(1),
    "half": Fraction(1, 2), "quarter": Fraction(1, 4), "eighth": Fraction(1, 8),
    "16th": Fraction(1, 16), "32nd": Fraction(1, 32), "64th": Fraction(1, 64),
    "128th": Fraction(1, 128), "256th": Fraction(1, 256), "512th": Fraction(1, 512),
    "1024th": Fraction(1, 1024),
}

GRACE_TAGS = ("acciaccatura", "appoggiatura", "grace4", "grace16", "grace32",
              "grace8after", "grace16after", "grace32after")


def frac(text: str | None) -> Fraction:
    if not text:
        return Fraction(0)
    return Fraction(text.strip())


def fmt(f: Fraction) -> str:
    """MuseScore's fraction format: always n/d, zero as 0/1."""
    return f"{f.numerator}/{f.denominator}"


def bar_lengths(measures: list[ET.Element]) -> list[Fraction]:
    """Nominal length of each bar of a staff."""
    sig = Fraction(4, 4)
    out = []
    for m in measures:
        ts = m.find(".//TimeSig")
        if ts is not None:
            sig = Fraction(int(ts.findtext("sigN", "4")), int(ts.findtext("sigD", "4")))
        out.append(Fraction(m.get("len")) if m.get("len") else sig)
    return out


def bar_starts(lengths: list[Fraction]) -> list[Fraction]:
    starts, t = [], Fraction(0)
    for n in lengths:
        starts.append(t)
        t += n
    starts.append(t)  # end of the last bar
    return starts


def duration(el: ET.Element, bar_length: Fraction, ratio: Fraction) -> Fraction:
    """How long a Chord or Rest takes."""
    if any(el.find(t) is not None for t in GRACE_TAGS):
        return Fraction(0)
    dtype = el.findtext("durationType", "quarter")
    if dtype == "measure":
        given = el.findtext("duration")
        return frac(given) if given else bar_length
    d = BASE.get(dtype, Fraction(1, 4))
    dots = int(el.findtext("dots", "0") or 0)
    d = d * (2 - Fraction(1, 2 ** dots))
    return d * ratio


def walk_voice(voice: ET.Element, bar_length: Fraction):
    """Yield (element, position within the bar) for the direct children of a
    voice, keeping track of time."""
    for el, pos, _ in walk_voice_durations(voice, bar_length):
        yield el, pos


def walk_voice_durations(voice: ET.Element, bar_length: Fraction):
    """Like walk_voice, with how far each element moves the position on."""
    pos = Fraction(0)
    ratios: list[Fraction] = []
    for el in voice:
        tag = el.tag
        if tag == "location":
            pos += frac(el.findtext("fractions"))
            yield el, pos, Fraction(0)
            continue
        if tag == "Tuplet":
            ratios.append(Fraction(int(el.findtext("normalNotes", "1")),
                                   int(el.findtext("actualNotes", "1"))))
            yield el, pos, Fraction(0)
            continue
        if tag == "endTuplet":
            if ratios:
                ratios.pop()
            yield el, pos, Fraction(0)
            continue
        step = Fraction(0)
        if tag in ("Chord", "Rest", "MeasureRepeat"):
            ratio = Fraction(1)
            for r in ratios:
                ratio *= r
            step = duration(el, bar_length, ratio)
        yield el, pos, step
        pos += step


def spanner_target(loc: ET.Element, bar: int, rpos: Fraction, starts: list[Fraction]) -> Fraction:
    """Absolute position of a spanner end given in the file's bar-relative form."""
    m = int(loc.findtext("measures", "0") or 0)
    target_bar = bar + m
    target_bar = max(0, min(target_bar, len(starts) - 1))
    return starts[target_bar] + rpos + frac(loc.findtext("fractions"))
