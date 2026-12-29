"""Compare our StaffList for some bars with a real MuseScore copy of them.

Usage: python3 tools/compare_stafflist.py CAPTURE.xml SCORE BARS [--snapshot ID] [--staves 1-2]
Prints the differing lines of both, normalised (whitespace ignored), or OK.
"""
import argparse
import difflib
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from score_history.cli import _find_scores  # noqa: E402
from score_history.clipboard import staff_list  # noqa: E402
from score_history.history import DocCache, parse_range  # noqa: E402
from score_history.store import Store  # noqa: E402


def lines(xml: bytes) -> list[str]:
    out = []

    def walk(el, depth):
        attrs = " ".join(f'{k}="{v}"' for k, v in sorted(el.attrib.items()))
        text = (el.text or "").strip()
        out.append("  " * depth + el.tag + (f" [{attrs}]" if attrs else "") + (f" = {text}" if text else ""))
        for c in el:
            walk(c, depth + 1)
    walk(ET.fromstring(xml), 0)
    return out


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("capture"); p.add_argument("score"); p.add_argument("bars")
    p.add_argument("--snapshot", type=int); p.add_argument("--staves")
    a = p.parse_args()
    st = Store()
    [score] = _find_scores(st, a.score)
    snaps = st.snapshots(score.id)
    snap = next(s for s in snaps if s.id == a.snapshot) if a.snapshot else snaps[-1]
    doc = DocCache(st).get(snap.content_hash)
    start, end = parse_range(a.bars)
    staves = parse_range(a.staves) if a.staves else (0, len(doc.staves) - 1)
    ours, theirs = lines(staff_list(doc, start, end, staves)), lines(Path(a.capture).read_bytes())
    diff = [l for l in difflib.unified_diff(theirs, ours, "musescore", "ours", n=2, lineterm="")]
    print(f"{Path(a.capture).name} vs #{snap.id} bars {a.bars}: "
          + ("OK, identical" if not diff else f"{len(theirs)} vs {len(ours)} lines"))
    print("\n".join(diff[:60]))
    return 1 if diff else 0


if __name__ == "__main__":
    sys.exit(main())
