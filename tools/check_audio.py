"""Check audio excerpts against the full score, by MIDI.

For random selections in the latest snapshots of some scores: export the
full score and each audio excerpt (build_excerpt(audio=True)) to MIDI, line
the excerpt up with the place in the full score that matches best, and count
notes (time, pitch, velocity) that agree. Notes tied in from before the
selection sound again in an excerpt; those are reported apart.

Usage: python3 tools/check_audio.py [--scores N] [--per-score N] [--seed N]
"""

from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from midi_notes import read  # noqa: E402
from score_history.excerpt import ScoreDoc  # noqa: E402
from score_history.render import MUSESCORE, build_excerpt  # noqa: E402
from score_history.store import Store  # noqa: E402


def align(ex, full):
    if not ex:
        return None
    end = ex[-1][0]
    want = {(round(t, 2), p, v) for t, _, p, v in ex}
    best = None
    for anchor in ex:
        for f in full:
            if f[2] != anchor[2]:
                continue
            t0 = f[0] - anchor[0]
            got = {(round(t - t0, 2), p, v) for t, _, p, v in full if t0 - 0.01 <= t <= t0 + end + 0.01}
            s = len(got & want) - len(got - want)
            if not best or s > best[0]:
                best = (s, t0, got)
    _, t0, got = best
    return t0, want - got, got - want


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scores", type=int, default=6)
    ap.add_argument("--per-score", type=int, default=4)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    rnd = random.Random(args.seed)
    store = Store()
    scores = [s for s in store.scores() if store.snapshots(s.id)]
    rnd.shuffle(scores)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        jobs, cases = [], []
        for n, score in enumerate(scores[:args.scores]):
            snap = store.snapshots(score.id)[-1]
            src = store.object_path(snap.content_hash).read_bytes()
            doc = ScoreDoc.from_mscz(store.object_path(snap.content_hash))
            (tmp / f"full{n}.mscz").write_bytes(src)
            jobs.append({"in": str(tmp / f"full{n}.mscz"), "out": str(tmp / f"full{n}.mid")})
            bars, staves = doc.bar_count, len(doc.staves)
            for c in range(args.per_score):
                length = rnd.randint(2, 6)
                start = rnd.randint(0, max(0, bars - length))
                end = min(bars - 1, start + length - 1)
                st = (0, staves - 1) if rnd.random() < 0.6 else (s := rnd.randrange(staves), s)
                name = f"ex{n}-{c}"
                ex = build_excerpt(src, start, end, st, audio=True)
                (tmp / f"{name}.mscz").write_bytes(ex.data)
                jobs.append({"in": str(tmp / f"{name}.mscz"), "out": str(tmp / f"{name}.mid")})
                cases.append((n, name, Path(score.path).name, start, end, st))
        (tmp / "jobs.json").write_text(json.dumps(jobs))
        subprocess.run([MUSESCORE, "-j", str(tmp / "jobs.json")], capture_output=True,
                       env=dict(os.environ, QT_QPA_PLATFORM="offscreen"), timeout=900)
        total = good = 0
        for n, name, title, start, end, st in cases:
            label = f"{title} bars {start + 1}-{end + 1} staves {st[0] + 1}-{st[1] + 1}"
            if not (tmp / f"{name}.mid").exists() or not (tmp / f"full{n}.mid").exists():
                print(f"NO MIDI  {label}")
                continue
            ex, full = read(str(tmp / f"{name}.mid")), read(str(tmp / f"full{n}.mid"))
            # Only the selected staves of the full score: MIDI tracks are per staff.
            full = [x for x in full if st[0] <= x[1] <= st[1]]
            # The excerpt may hold more staves (silenced); compare notes only.
            ex = [(t, 0, p, v) for t, _, p, v in ex]
            if not ex:
                print(f"silent   {label}")
                continue
            t0, extra, missing = align(ex, full)
            at_start = {x for x in extra if x[0] == 0}
            ok = not (extra - at_start) and not missing
            total += 1
            good += ok
            print(f"{'ok  ' if ok else 'DIFF'}     {label}: {len(ex)} notes"
                  + (f", {len(at_start)} struck again at the start" if at_start else "")
                  + ("" if ok else f"\n           only in excerpt {sorted(extra - at_start)[:6]}"
                     f"\n           only in full    {sorted(missing)[:6]}"))
        print(f"\n{good}/{total} excerpts play as in the full score")


if __name__ == "__main__":
    main()
