"""Finding a selection of bars in older snapshots, and telling versions apart.

Terms:
- A *selection* is a range of bars (0-based, inclusive) and a range of staves
  in one snapshot.
- Bar IDs (`<eid>` of `<Measure>`) exist only on the first staff, so a bar's
  other staves are found by position within the same snapshot.

Finding the selection in an older snapshot (`locate`), in order:
1. **exact**: all selected bar IDs are found; take the span from first to last.
2. **bounded**: some are missing (bars were split or joined), but the nearest
   bars around the selection that kept their IDs are found; take everything
   between them.
3. **approximate**: compare notes, within those surrounding bars if there are
   any, else in the whole score.
4. **missing**: nothing matches.

Snapshots are matched one step at a time, newest to oldest, each against the
next newer one, so IDs lost in one edit don't break matching further back.
An older match is never rated better than a newer link in the chain.

Telling versions apart (`excerpt_key`): the selected bars and staves are
reduced to a normal form that keeps the music (pitch, spelling, rhythm,
voices, ties, slurs, articulations, dynamics, chord symbols, lyrics, text)
and drops IDs, position offsets, stem directions, beaming, spacing and layout
breaks. The clef, key and time signature in force at the first bar are
included, since they may be set earlier in the score.
"""

from __future__ import annotations

import hashlib
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from . import mscz

# Dropped when normalising: identity, layout and appearance, not music.
IGNORED_TAGS = frozenset({
    "eid", "linkedMain",
    "offset", "off2", "pos", "userOff", "userOff2", "minDistance", "leadingSpace",
    "autoplace", "placement", "color",
    "StemDirection", "Stem", "Beam", "BeamMode", "noStem",
    "LayoutBreak", "vspacerUp", "vspacerDown", "vspacerFixed", "stretch", "Spacer",
    "noOffset", "MeasureNumber", "MMRestRange",
    "Segment",  # spacing properties of a time position
})

CONTEXT_TAGS = ("Clef", "KeySig", "TimeSig")

QUALITY_ORDER = ["exact", "bounded", "approximate", "missing"]

# Why a match that was exact by itself is rated lower: a newer link in the
# chain of saves was found less surely.
CHAIN_NOTE = {
    "bounded": "found through a later save that was matched by its surrounding bars",
    "approximate": "found through a later save that was matched by comparing notes",
}

# A note match below this similarity counts as "not found".
MIN_SIMILARITY = 0.5


def worse(a: str, b: str) -> str:
    return max(a, b, key=QUALITY_ORDER.index)


class ScoreDoc:
    """The bars of one snapshot, by staff."""

    def __init__(self, xml: bytes):
        score = ET.fromstring(xml).find("Score")
        if score is None:
            raise ValueError("no <Score> element")
        self.staves: list[list[ET.Element]] = [
            st.findall("Measure") for st in score.findall("Staff")
        ]
        if not self.staves or not self.staves[0]:
            raise ValueError("score has no bars")
        self.bar_ids: list[str | None] = [m.findtext("eid") for m in self.staves[0]]
        self.position: dict[str, int] = {}
        for i, eid in enumerate(self.bar_ids):
            if eid and eid not in self.position:
                self.position[eid] = i

    @classmethod
    def from_mscz(cls, data_or_path) -> "ScoreDoc":
        with zipfile.ZipFile(data_or_path) as zf:
            return cls(zf.read(mscz._score_entry(zf)))

    @property
    def bar_count(self) -> int:
        return len(self.staves[0])

    def staff_bars(self, staff: int, start: int, end: int) -> list[ET.Element]:
        return self.staves[staff][start:end + 1]


@dataclass(frozen=True)
class Selection:
    start: int  # first bar, 0-based
    end: int    # last bar, inclusive
    staves: tuple[int, int]  # first and last staff, 0-based, inclusive

    @property
    def staff_range(self) -> range:
        return range(self.staves[0], self.staves[1] + 1)

    @property
    def bars(self) -> int:
        return self.end - self.start + 1


@dataclass
class Match:
    quality: str                  # exact | bounded | approximate | missing
    start: int | None = None
    end: int | None = None
    note: str = ""
    similarity: float | None = None  # for approximate matches


# Normal form

def canonical(el: ET.Element) -> str:
    """A string form of `el` without the IGNORED_TAGS, for hashing."""
    parts = [el.tag]
    if el.attrib:
        parts.append("[" + ",".join(f"{k}={v}" for k, v in sorted(el.attrib.items())) + "]")
    text = (el.text or "").strip()
    if text:
        parts.append(repr(text))
    kids = [canonical(c) for c in el if c.tag not in IGNORED_TAGS]
    if kids:
        parts.append("(" + " ".join(kids) + ")")
    return "".join(parts)


def context(doc: ScoreDoc, staff: int, bar: int) -> list[str]:
    """Clef, key and time signature in force at the start of `bar`.

    The last of each set in an earlier bar of the same staff. A clef never
    set in the bars is the staff's default, which doesn't change between
    versions of the same score, so "default" stands for it.
    """
    found: dict[str, str] = {}
    for measure in reversed(doc.staves[staff][:bar]):
        for tag in CONTEXT_TAGS:
            if tag not in found:
                hits = measure.findall(f".//{tag}")
                if hits:
                    found[tag] = canonical(hits[-1])
        if len(found) == len(CONTEXT_TAGS):
            break
    return [found.get(tag, f"{tag}:default") for tag in CONTEXT_TAGS]


def clip_spanners(measure: ET.Element, bar: int, start: int, end: int) -> ET.Element:
    """A copy of `measure` where slur, tie and other spanner ends outside bars
    start..end are replaced by <outside/>.

    A spanner records where its other end is (`<next>` or `<prev>` with a
    `<location>` counted in bars). Deleting bars that a slur runs into changes
    that count, but not what the selected bars look like, so it must not make
    a new version. Ends inside the selection are kept exactly.
    """
    copy = None
    for sp in measure.iter("Spanner"):
        for side in ("next", "prev"):
            loc = sp.find(f"{side}/location")
            if loc is None:
                continue
            try:
                target = bar + int(loc.findtext("measures") or 0)
            except ValueError:
                continue
            if not start <= target <= end:
                copy = copy if copy is not None else _copy(measure)
                break
    if copy is None:
        return measure
    for sp in copy.iter("Spanner"):
        for side in ("next", "prev"):
            el = sp.find(side)
            loc = el.find("location") if el is not None else None
            if loc is None:
                continue
            try:
                target = bar + int(loc.findtext("measures") or 0)
            except ValueError:
                continue
            if not start <= target <= end:
                for child in list(el):
                    el.remove(child)
                ET.SubElement(el, "outside")
    return copy


def _copy(el: ET.Element) -> ET.Element:
    return ET.fromstring(ET.tostring(el))


def excerpt_key(doc: ScoreDoc, start: int, end: int, staves: range) -> str:
    h = hashlib.sha256()
    for staff in staves:
        h.update(f"staff {staff - staves.start}\n".encode())
        for c in context(doc, staff, start):
            h.update(c.encode() + b"\n")
        for bar, measure in enumerate(doc.staff_bars(staff, start, end), start):
            h.update(canonical(clip_spanners(measure, bar, start, end)).encode() + b"\n")
    return h.hexdigest()


# Locating a selection in an older snapshot

def _pitch_events(doc: ScoreDoc, staff: int, start: int, end: int) -> list[tuple[tuple, int]]:
    """(pitches of each chord, bar index) for bars start..end of a staff.

    Pitch only, no durations: re-barring after a time signature change splits
    notes into tied pieces, which would make durations misleading.
    """
    out = []
    for i, measure in enumerate(doc.staff_bars(staff, start, end), start):
        for chord in measure.iter("Chord"):
            pitches = tuple(sorted(n.findtext("pitch", "") for n in chord.findall("Note")))
            if pitches:
                out.append((pitches, i))
    return out


def _match_notes(older: ScoreDoc, newer: ScoreDoc, sel: Selection,
                 lo: int, hi: int) -> Match:
    """Find the notes of `sel` (in `newer`) among bars lo..hi of `older`."""
    best = Match("missing", note="no similar notes found")
    # Lead with the selected staff that has the most notes.
    lead = max(sel.staff_range,
               key=lambda s: len(_pitch_events(newer, s, sel.start, sel.end)))
    target = [p for p, _ in _pitch_events(newer, lead, sel.start, sel.end)]
    if not target:
        return Match("missing", note="the selection has no notes to compare")
    events = _pitch_events(older, lead, lo, hi)
    if not events:
        return best
    sm = SequenceMatcher(None, [p for p, _ in events], target, autojunk=False)
    blocks = [b for b in sm.get_matching_blocks() if b.size]
    if not blocks:
        return best
    # Keep the blocks near the longest one, so stray matches far away don't
    # stretch the span.
    longest = max(blocks, key=lambda b: b.size)
    reach = len(target)
    blocks = [b for b in blocks if longest.a - reach <= b.a <= longest.a + longest.size + reach]
    first, last = blocks[0].a, blocks[-1].a + blocks[-1].size - 1
    matched = sum(b.size for b in blocks)
    similarity = 2 * matched / (len(target) + (last - first + 1))
    if similarity < MIN_SIMILARITY:
        return Match("missing", note=f"best note match only {similarity:.0%} similar",
                     similarity=similarity)
    return Match("approximate", events[first][1], events[last][1],
                 note=f"matched by notes, {similarity:.0%} similar", similarity=similarity)


def locate(older: ScoreDoc, newer: ScoreDoc, sel: Selection) -> Match:
    """Where the bars of `sel` in `newer` are in `older`."""
    ids = newer.bar_ids[sel.start:sel.end + 1]
    found = [older.position[i] for i in ids if i in older.position]

    if ids and len(found) == len(ids):
        start, end = min(found), max(found)
        if end - start + 1 == len(ids) and found == sorted(found):
            return Match("exact", start, end)
        return Match("exact", start, end, note="other bars lay between these bars")

    # Nearest bars outside the selection that kept their IDs.
    left = next((older.position[newer.bar_ids[i]] for i in range(sel.start - 1, -1, -1)
                 if newer.bar_ids[i] in older.position), None)
    right = next((older.position[newer.bar_ids[i]]
                  for i in range(sel.end + 1, newer.bar_count)
                  if newer.bar_ids[i] in older.position), None)

    if left is not None and right is not None:
        lo, hi = left + 1, right - 1
        if lo > hi:
            return Match("missing", note="no bars between the surrounding bars")
        if hi - lo + 1 <= max(2 * sel.bars, sel.bars + 2):
            return Match("bounded", lo, hi, note="matched by the surrounding bars")
        notes = _match_notes(older, newer, sel, lo, hi)
        if notes.quality == "missing" and found:
            # Fall back to the bars that did keep their IDs.
            return Match("approximate", min(found), max(found),
                         note="only some bars kept their IDs")
        return notes

    # At most one surrounding bar: search beside it, or everywhere.
    if left is not None:
        lo, hi = left + 1, min(older.bar_count - 1, left + 4 * sel.bars + 8)
    elif right is not None:
        lo, hi = max(0, right - 4 * sel.bars - 8), right - 1
    else:
        lo, hi = 0, older.bar_count - 1
    if lo > hi:
        return Match("missing", note="no bars on that side of the surrounding bar")
    if found:
        return Match("approximate", min(found), max(found), note="only some bars kept their IDs")
    return _match_notes(older, newer, sel, lo, hi)


# Versions

@dataclass
class Point:
    """The selection in one snapshot."""
    snapshot_id: int
    saved_at: float
    match: Match
    key: str | None  # excerpt key; None when missing


@dataclass
class Version:
    key: str | None
    points: list[Point] = field(default_factory=list)

    @property
    def first(self) -> Point:
        return self.points[0]

    @property
    def quality(self) -> str:
        q = "exact"
        for p in self.points:
            q = worse(q, p.match.quality)
        return q


def trace(docs: list[tuple[int, float, ScoreDoc]], sel: Selection) -> list[Point]:
    """The selection (given in the last doc) in every doc, oldest first.

    `docs` is [(snapshot id, saved_at, doc)] in save order.
    """
    *older, (last_id, last_at, last_doc) = docs
    points = [Point(last_id, last_at, Match("exact", sel.start, sel.end),
                    excerpt_key(last_doc, sel.start, sel.end, sel.staff_range))]
    newer_doc, newer_sel, chain = last_doc, sel, "exact"
    for sid, at, doc in reversed(older):
        m = locate(doc, newer_doc, newer_sel)
        if m.quality == "missing":
            points.append(Point(sid, at, m, None))
            continue  # keep matching against the last version that had it
        chain = worse(chain, m.quality)
        if chain != m.quality:
            m.note = CHAIN_NOTE[chain]  # this step was exact, a newer one wasn't
            m.quality = chain
        points.append(Point(sid, at, m, excerpt_key(doc, m.start, m.end, sel.staff_range)))
        newer_doc, newer_sel = doc, Selection(m.start, m.end, sel.staves)
    points.reverse()
    return points


def group(points: list[Point]) -> list[Version]:
    """Merge consecutive points with the same excerpt into versions."""
    versions: list[Version] = []
    for p in points:
        if versions and versions[-1].key == p.key:
            versions[-1].points.append(p)
        else:
            versions.append(Version(p.key, [p]))
    return versions
