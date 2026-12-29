"""Command line: score-history watch | list | versions | preview | window | copy | restore-file."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

from .store import Store, default_data_dir
from .watcher import DEFAULT_SCORES_DIR, Watcher


def _when(ts: float | None) -> str:
    if ts is None:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _size(n: int) -> str:
    return f"{n / 1024:.0f} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB"


def cmd_watch(args, store: Store) -> int:
    watcher = Watcher(store, args.scores_dir)
    if not watcher.scores_dir.is_dir():
        print(f"Scores folder not found: {watcher.scores_dir}", file=sys.stderr)
        return 1
    if args.once:
        stored = watcher.poll()
        print(f"Stored {len(stored)} snapshot(s).")
        return 0
    try:
        watcher.run(args.interval, args.rescan, notifications=not args.poll)
    except KeyboardInterrupt:
        pass
    return 0


def _find_scores(store: Store, query: str):
    scores = store.scores()
    resolved = os.path.abspath(os.path.expanduser(query))
    exact = [s for s in scores if s.path == resolved]
    if exact:
        return exact
    q = query.lower()
    return [s for s in scores if q in s.path.lower()]


def cmd_list(args, store: Store) -> int:
    if not args.score:
        scores = store.scores()
        if not scores:
            print("No scores recorded yet.")
            return 0
        for s in scores:
            print(f"{s.snapshot_count:4d}  {_when(s.last_saved)}  {s.path}")
        print(f"\n{len(scores)} score(s). Snapshot count, last save, path.")
        return 0

    matches = _find_scores(store, args.score)
    if not matches:
        print(f"No recorded score matches {args.score!r}.", file=sys.stderr)
        return 1
    if len(matches) > 1:
        print(f"{len(matches)} scores match {args.score!r}; be more specific:", file=sys.stderr)
        for s in matches:
            print(f"  {s.path}", file=sys.stderr)
        return 1
    score = matches[0]
    print(score.path)
    for snap in store.snapshots(score.id):
        star = "*" if snap.starred else " "
        label = f"  {snap.label}" if snap.label else ""
        print(f"  #{snap.id:<6d}{star} {_when(snap.saved_at)}  {_size(snap.size):>8}  "
              f"{snap.content_hash[:10]}{label}")
    return 0


def _one_score(store: Store, query: str):
    matches = _find_scores(store, query)
    if not matches:
        print(f"No recorded score matches {query!r}.", file=sys.stderr)
        return None
    if len(matches) > 1:
        print(f"{len(matches)} scores match {query!r}; be more specific:", file=sys.stderr)
        for s in matches:
            print(f"  {s.path}", file=sys.stderr)
        return None
    return matches[0]


def _span(start, end) -> str:
    return f"bar {start + 1}" if start == end else f"bars {start + 1}-{end + 1}"


_QUALITY_MARK = {"exact": " ", "bounded": "~", "approximate": "?", "missing": "-"}


def cmd_versions(args, store: Store) -> int:
    from .history import SelectionError, versions

    score = _one_score(store, args.score)
    if score is None:
        return 1
    try:
        result = versions(store, score, bars=args.bars,
                          bar_ids=args.bar_ids.split(",") if args.bar_ids else None,
                          staves=args.staves, reference=args.at)
    except SelectionError as e:
        print(e, file=sys.stderr)
        return 1
    sel = result.selection
    if args.json:
        print(json.dumps({
            "score": score.path,
            "reference": result.reference_id,
            "selection": {"start": sel.start, "end": sel.end,
                          "staves": list(sel.staves)},
            "versions": [{
                "key": v.key,
                "quality": v.quality,
                "first_saved_at": v.first.saved_at,
                "snapshots": [{
                    "id": p.snapshot_id, "saved_at": p.saved_at,
                    "quality": p.match.quality, "start": p.match.start,
                    "end": p.match.end, "note": p.match.note,
                } for p in v.points],
            } for v in result.versions],
        }, indent=2))
        return 0

    present = [v for v in result.versions if v.key is not None]
    print(f"{score.path}\n{_span(sel.start, sel.end)}, staves {sel.staves[0] + 1}-"
          f"{sel.staves[1] + 1}, as of #{result.reference_id}: "
          f"{len(present)} version(s)\n")
    n = 0
    number: dict[str, int] = {}  # excerpt key -> first version number
    for i, v in enumerate(result.versions):
        ids = [p.snapshot_id for p in v.points]
        snaps = f"#{ids[0]}" if len(ids) == 1 else f"#{ids[0]}-#{ids[-1]} ({len(ids)} saves)"
        if v.key is None:
            what = "didn't exist yet" if i == 0 else "not in these saves"
            print(f"   -  {_when(v.first.saved_at)}  {snaps:<22} {what}")
            continue
        n += 1
        m = v.first.match
        notes = sorted({p.match.note for p in v.points if p.match.note})
        if v.key in number:
            notes.insert(0, f"same as {number[v.key]}")
        number.setdefault(v.key, n)
        print(f"  {_QUALITY_MARK[v.quality]}{n:<3d}{_when(v.first.saved_at)}  {snaps:<22} "
              f"{_span(m.start, m.end)}" + (f"  ({'; '.join(notes)})" if notes else ""))
    if any(v.quality in ("bounded", "approximate") for v in present):
        print("\n  ~ matched by the surrounding bars   ? matched by notes (approximate)")
    return 0


def cmd_preview(args, store: Store) -> int:
    """Render each version of a selection, newest first."""
    from .history import SelectionError, versions
    from .render import RenderError, preview

    score = _one_score(store, args.score)
    if score is None:
        return 1
    try:
        result = versions(store, score, bars=args.bars,
                          bar_ids=args.bar_ids.split(",") if args.bar_ids else None,
                          staves=args.staves, reference=args.at)
    except SelectionError as e:
        print(e, file=sys.stderr)
        return 1
    staves = result.selection.staves
    present = [(n, v) for n, v in enumerate(
        (v for v in result.versions if v.key is not None), 1)]
    if args.version:
        present = [(n, v) for n, v in present if n == args.version]
        if not present:
            print(f"No version {args.version}.", file=sys.stderr)
            return 1
    failed = 0
    for n, v in reversed(present):  # newest first: the one most likely wanted
        p = v.first
        snap, _ = store.snapshot(p.snapshot_id)
        src = store.object_path(snap.content_hash).read_bytes()
        try:
            png, dropped = preview(src, p.match.start, p.match.end, staves, v.key)
        except RenderError as e:
            print(f"{n:3d}  failed: {e}", file=sys.stderr)
            failed += 1
            continue
        note = ""
        if dropped:
            note = "  (not drawn, continues past the edge: " + ", ".join(
                f"{c} {t.lower()}{'s' if c > 1 else ''}" for t, c in dropped.items()) + ")"
        print(f"{n:3d}  {_when(p.saved_at)}  #{p.snapshot_id:<5d} {png}{note}")
    return 1 if failed else 0


def cmd_window(args, store: Store) -> int:
    """The history window. From the plugin: --score-name, --bar-ids, --staves.
    From a terminal: SCORE and --bars."""
    from .history import SelectionError, find_score, versions
    from . import window

    log = logging.getLogger("score_history.window")
    log.info("window: %s", vars(args))
    if args.error == "no-selection":
        window.show_message("Select some bars first.",
                            "Select a range of bars (click the first bar, Shift+click the last), "
                            "then run Score History again.")
        return 1
    if args.score_name:
        ids = [i for i in (args.bar_ids or "").split(",") if i]
        if not ids:
            window.show_message("Select some bars first.")
            return 1
        matches = find_score(store, args.score_name, ids)
        if not matches:
            named = [s for s in store.scores()
                     if Path(s.path).stem == args.score_name]
            if named:
                window.show_message(
                    "These bars aren’t in the last save.",
                    "Score History only knows saved versions. Save the score (Ctrl+S), "
                    "then try again.")
            else:
                window.show_message(
                    f"No history for “{args.score_name}” yet.",
                    "History is recorded when a score in the Scores folder is saved. "
                    "Save the score, then try again.")
            return 1
        if len(matches) > 1:
            log.info("several scores match; using %s", matches[0].path)
        score, bar_ids, bars = matches[0], ids, None
    else:
        if not args.score or not args.bars:
            print("Give SCORE and --bars, or --score-name and --bar-ids.", file=sys.stderr)
            return 1
        score = _one_score(store, args.score)
        if score is None:
            return 1
        bar_ids, bars = None, args.bars
    try:
        result = versions(store, score, bars=bars, bar_ids=bar_ids, staves=args.staves)
    except SelectionError as e:
        window.show_message("Can’t show the history of these bars.", str(e))
        return 1
    window.run(store, result)
    return 0


def cmd_copy(args, store: Store) -> int:
    """Put one version of some bars on the clipboard, for pasting in MuseScore."""
    from .clipboard import staff_list, to_clipboard
    from .history import DocCache, SelectionError, versions

    score = _one_score(store, args.score)
    if score is None:
        return 1
    try:
        result = versions(store, score, bars=args.bars, staves=args.staves)
    except SelectionError as e:
        print(e, file=sys.stderr)
        return 1
    present = [v for v in result.versions if v.key is not None]
    if not 1 <= args.version <= len(present):
        print(f"There are {len(present)} versions.", file=sys.stderr)
        return 1
    p = present[args.version - 1].first
    snap, _ = store.snapshot(p.snapshot_id)
    data = staff_list(DocCache(store).get(snap.content_hash), p.match.start, p.match.end,
                      result.selection.staves)
    if args.output:
        Path(args.output).write_bytes(data)
        print(args.output)
    else:
        to_clipboard(data)
        print(f"Version {args.version} ({_span(p.match.start, p.match.end)} of #{p.snapshot_id}) "
              f"is on the clipboard. Paste it in MuseScore with Ctrl+V.")
    return 0


def cmd_restore_file(args, store: Store) -> int:
    found = store.snapshot(args.snapshot_id)
    if not found:
        print(f"No snapshot #{args.snapshot_id}.", file=sys.stderr)
        return 1
    snap, score_path = found
    src = store.object_path(snap.content_hash)
    if args.output:
        out = Path(args.output).expanduser()
        if out.is_dir():
            out = out / _restore_name(score_path, snap.saved_at)
    else:
        out = Path.cwd() / _restore_name(score_path, snap.saved_at)
    if out.resolve() == Path(score_path).resolve():
        print("Refusing to write over the score itself. Choose another file name.",
              file=sys.stderr)
        return 1
    data = src.read_bytes()
    try:
        # "x" mode: never overwrite an existing file.
        with open(out, "xb") as f:
            f.write(data)
    except FileExistsError:
        print(f"{out} already exists; not overwriting.", file=sys.stderr)
        return 1
    print(out)
    return 0


def _restore_name(score_path: str, saved_at: float) -> str:
    stem = Path(score_path).stem
    stamp = datetime.fromtimestamp(saved_at).strftime("%Y-%m-%d %H%M%S")
    return f"{stem} (version {stamp}).mscz"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="score-history",
                                description="Automatic version history for MuseScore scores.")
    p.add_argument("--data-dir", type=Path, default=None,
                   help=f"where snapshots are stored (default {default_data_dir()})")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    w = sub.add_parser("watch", help="record a snapshot of every save")
    w.add_argument("--scores-dir", type=Path, default=DEFAULT_SCORES_DIR)
    w.add_argument("--poll", action="store_true",
                   help="poll instead of using file-change notifications")
    w.add_argument("--interval", type=float, default=2.0,
                   help="seconds between scans when polling (default 2)")
    w.add_argument("--rescan", type=float, default=60.0,
                   help="seconds between safety-net full scans with notifications (default 60)")
    w.add_argument("--once", action="store_true", help="store what has changed, then exit")
    w.set_defaults(func=cmd_watch)

    ls = sub.add_parser("list", help="list scores, or the snapshots of one score")
    ls.add_argument("score", nargs="?", help="score path, or part of it")
    ls.set_defaults(func=cmd_list)

    v = sub.add_parser("versions", help="the distinct versions of some bars")
    v.add_argument("score", help="score path, or part of it")
    g = v.add_mutually_exclusive_group(required=True)
    g.add_argument("--bars", help="bar positions in the last save, e.g. 10 or 10-12")
    g.add_argument("--bar-ids", help="comma-separated bar IDs (as the plugin passes them)")
    v.add_argument("--staves", help="e.g. 1 or 1-2 (default: all)")
    v.add_argument("--at", type=int, metavar="SNAPSHOT",
                   help="treat this snapshot as now (default: the latest)")
    v.add_argument("--json", action="store_true")
    v.set_defaults(func=cmd_versions)

    pv = sub.add_parser("preview", help="draw the versions of some bars as images")
    pv.add_argument("score", help="score path, or part of it")
    g = pv.add_mutually_exclusive_group(required=True)
    g.add_argument("--bars", help="bar positions in the last save, e.g. 10 or 10-12")
    g.add_argument("--bar-ids", help="comma-separated bar IDs")
    pv.add_argument("--staves", help="e.g. 1 or 1-2 (default: all)")
    pv.add_argument("--version", type=int, help="only this version number")
    pv.add_argument("--at", type=int, metavar="SNAPSHOT",
                    help="treat this snapshot as now (default: the latest)")
    pv.set_defaults(func=cmd_preview)

    wn = sub.add_parser("window", help="browse the versions of some bars in a window")
    wn.add_argument("score", nargs="?", help="score path, or part of it")
    wn.add_argument("--bars", help="bar positions in the last save, e.g. 10-12")
    wn.add_argument("--score-name", help="(plugin) the open score's name")
    wn.add_argument("--bar-ids", help="(plugin) comma-separated bar IDs")
    wn.add_argument("--staves", help="e.g. 1 or 1-2 (default: all)")
    wn.add_argument("--error", help=argparse.SUPPRESS)
    wn.set_defaults(func=cmd_window)

    cp = sub.add_parser("copy", help="put a version of some bars on the clipboard")
    cp.add_argument("score", help="score path, or part of it")
    cp.add_argument("--bars", required=True, help="bar positions in the last save")
    cp.add_argument("--staves", help="e.g. 1-2 (default: all)")
    cp.add_argument("--version", type=int, required=True, help="version number, as listed")
    cp.add_argument("-o", "--output", help="write the clipboard XML to a file instead")
    cp.set_defaults(func=cmd_copy)

    r = sub.add_parser("restore-file", help="write a snapshot out as a new .mscz")
    r.add_argument("snapshot_id", type=int)
    r.add_argument("-o", "--output",
                   help="file or folder to write to (default: current folder). "
                        "Existing files are never overwritten.")
    r.set_defaults(func=cmd_restore_file)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )
    store = Store(args.data_dir)
    try:
        return args.func(args, store)
    finally:
        store.close()
