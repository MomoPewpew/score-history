"""Phase 2, experiment A: do element IDs (eids) survive edits?

Compares consecutive snapshots of one score and reports, for each step:
- how the bars of the first staff (the only staff whose bars carry IDs) map
  from the earlier version to the later one, as runs;
- how many element IDs of each kind were kept, added or removed;
- any ID that appears more than once in one version.

Usage: python3 tools/compare_ids.py SCORE [--from SNAPSHOT_ID] [--to SNAPSHOT_ID]
SCORE is a path or part of one, as for `score-history list`.
"""

from __future__ import annotations

import argparse
import sys
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from score_history import mscz  # noqa: E402
from score_history.cli import _find_scores  # noqa: E402
from score_history.store import Store  # noqa: E402


class Version:
    def __init__(self, store: Store, snap):
        self.snap = snap
        with zipfile.ZipFile(store.object_path(snap.content_hash)) as zf:
            score = ET.fromstring(zf.read(mscz._score_entry(zf))).find("Score")
        staves = score.findall("Staff")
        self.bar_counts = [len(s.findall("Measure")) for s in staves]
        self.bars = [m.findtext("eid") for m in staves[0].findall("Measure")]
        # Every element with an eid, by kind (parent tag), across all staves.
        self.elements: dict[str, str] = {}
        self.duplicates: Counter = Counter()
        for parent in score.iter():
            eid = parent.find("eid")
            if eid is not None and eid.text:
                if eid.text in self.elements:
                    self.duplicates[parent.tag] += 1
                self.elements[eid.text] = parent.tag

    def label(self) -> str:
        return f"#{self.snap.id} ({datetime.fromtimestamp(self.snap.saved_at):%H:%M:%S})"


def bar_runs(a: Version, b: Version) -> list[str]:
    """Describe each bar of b as a run: 'b5-9 = a3-7', 'b10-11 NEW'."""
    where = {eid: i for i, eid in enumerate(a.bars) if eid}
    runs: list[list] = []  # [b_start, b_end, a_start or None]
    for j, eid in enumerate(b.bars):
        i = where.get(eid)
        last = runs[-1] if runs else None
        if last and (
            (i is None and last[2] is None)
            or (i is not None and last[2] is not None and i == last[2] + (j - last[0]))
        ):
            last[1] = j
        else:
            runs.append([j, j, i])
    out = []
    for s, e, i in runs:
        rng = f"b{s + 1}" if s == e else f"b{s + 1}-{e + 1}"
        if i is None:
            out.append(f"{rng} NEW")
        else:
            src = f"a{i + 1}" if s == e else f"a{i + 1}-{i + 1 + e - s}"
            out.append(f"{rng} = {src}")
    kept = {eid for eid in b.bars if eid in where}
    gone = [i + 1 for i, eid in enumerate(a.bars) if eid and eid not in kept]
    if gone:
        out.append(f"gone from a: {compress(gone)}")
    return out


def compress(nums: list[int]) -> str:
    parts, start, prev = [], None, None
    for n in nums + [None]:
        if start is not None and n == prev + 1:
            prev = n
            continue
        if start is not None:
            parts.append(str(start) if start == prev else f"{start}-{prev}")
        start = prev = n
    return ", ".join(parts)


def element_changes(a: Version, b: Version) -> str:
    kept = Counter(tag for eid, tag in b.elements.items() if eid in a.elements)
    new = Counter(tag for eid, tag in b.elements.items() if eid not in a.elements)
    gone = Counter(tag for eid, tag in a.elements.items() if eid not in b.elements)
    retagged = sum(1 for eid, tag in b.elements.items()
                   if eid in a.elements and a.elements[eid] != tag)
    fmt = lambda c: ", ".join(f"{t} {n}" for t, n in c.most_common()) or "none"
    lines = [f"kept {sum(kept.values())}", f"new: {fmt(new)}", f"gone: {fmt(gone)}"]
    if retagged:
        lines.append(f"same ID on a different kind of element: {retagged}")
    return "; ".join(lines)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("score")
    p.add_argument("--from", dest="first", type=int)
    p.add_argument("--to", dest="last", type=int)
    args = p.parse_args()
    store = Store()
    matches = _find_scores(store, args.score)
    if len(matches) != 1:
        print(f"{len(matches)} scores match; be more specific.", file=sys.stderr)
        return 1
    snaps = [s for s in store.snapshots(matches[0].id)
             if (args.first is None or s.id >= args.first)
             and (args.last is None or s.id <= args.last)]
    print(matches[0].path)
    versions = [Version(store, s) for s in snaps]
    for v in versions:
        if v.duplicates:
            print(f"!! {v.label()} has duplicate IDs: {dict(v.duplicates)}")
    for a, b in zip(versions, versions[1:]):
        print(f"\n{a.label()} -> {b.label()}   bars per staff {a.bar_counts} -> {b.bar_counts}")
        if len(set(b.bar_counts)) > 1:
            print("   !! staves have different bar counts")
        if a.snap.content_hash == b.snap.content_hash:
            print("   identical contents")
            continue
        print("   bars: " + "; ".join(bar_runs(a, b)))
        print("   elements: " + element_changes(a, b))
    return 0


if __name__ == "__main__":
    sys.exit(main())
