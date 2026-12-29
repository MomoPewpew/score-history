"""The versions of a selection across a score's snapshots."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from .excerpt import ScoreDoc, Selection, Version, group, trace
from .store import Score, Store

RECENT_FILES = Path(os.path.expanduser(
    "~/.local/share/MuseScore/MuseScore4/recent_files.json"))


class SelectionError(ValueError):
    pass


@dataclass
class Result:
    score: Score
    selection: Selection     # in the reference snapshot
    reference_id: int        # the snapshot the selection was made in ("now")
    versions: list[Version]


class DocCache:
    """Parsed snapshots by content hash; A -> B -> A histories reuse docs."""

    def __init__(self, store: Store):
        self.store = store
        self._docs: dict[str, ScoreDoc] = {}

    def get(self, content_hash: str) -> ScoreDoc:
        doc = self._docs.get(content_hash)
        if doc is None:
            doc = ScoreDoc.from_mscz(self.store.object_path(content_hash))
            self._docs[content_hash] = doc
        return doc


def parse_range(text: str) -> tuple[int, int]:
    """'10' or '10-12' (1-based, inclusive) -> 0-based inclusive pair."""
    try:
        a, _, b = text.partition("-")
        lo, hi = int(a), int(b or a)
    except ValueError:
        raise SelectionError(f"not a range: {text!r} (use e.g. 10 or 10-12)") from None
    if lo < 1 or hi < lo:
        raise SelectionError(f"bad range: {text!r}")
    return lo - 1, hi - 1


def versions(store: Store, score: Score, *, bars: str | None = None,
             bar_ids: list[str] | None = None, staves: str | None = None,
             reference: int | None = None, cache: DocCache | None = None) -> Result:
    """Versions of a selection, oldest first.

    The selection is given in the reference snapshot (default: the latest)
    either as bar positions (`bars`, '10-12') or as bar IDs, which is how the
    plugin passes it. `staves` is '1-2' (default: all staves).
    """
    cache = cache or DocCache(store)
    snaps = store.snapshots(score.id)
    if reference is not None:
        snaps = [s for s in snaps if s.id <= reference]
    if not snaps:
        raise SelectionError("no snapshots of this score" +
                             (f" up to #{reference}" if reference is not None else ""))
    ref = snaps[-1]
    ref_doc = cache.get(ref.content_hash)

    if bar_ids:
        missing = [i for i in bar_ids if i not in ref_doc.position]
        if missing:
            raise SelectionError(
                f"{len(missing)} selected bar(s) are not in the last save. "
                "Save the score, then try again.")
        positions = [ref_doc.position[i] for i in bar_ids]
        start, end = min(positions), max(positions)
    elif bars:
        start, end = parse_range(bars)
    else:
        raise SelectionError("give bars or bar IDs")
    if end >= ref_doc.bar_count:
        raise SelectionError(f"the score has {ref_doc.bar_count} bars")

    staff_count = len(ref_doc.staves)
    first_staff, last_staff = parse_range(staves) if staves else (0, staff_count - 1)
    if last_staff >= staff_count:
        raise SelectionError(f"the score has {staff_count} staves")

    sel = Selection(start, end, (first_staff, last_staff))
    docs = []
    for s in snaps:
        try:
            docs.append((s.id, s.saved_at, cache.get(s.content_hash)))
        except (ValueError, KeyError, OSError):
            continue  # unreadable snapshot: leave it out
    return Result(score, sel, ref.id, group(trace(docs, sel)))


def recent_files(path: Path = RECENT_FILES) -> list[str]:
    """MuseScore's recently opened files, newest first (empty if unreadable)."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    return [p for p in data if isinstance(p, str)] if isinstance(data, list) else []


def find_score(store: Store, name: str, bar_ids: list[str],
               recent: list[str] | None = None) -> list[Score]:
    """Recorded scores that could be the open score, most likely first.

    The plugin API gives the score's name but not its file path. A score
    matches if its file name (without .mscz) equals `name` and its last save
    holds all of `bar_ids`. Bar IDs alone are not enough: a "Save As" copy
    keeps them. Ties are ordered by MuseScore's recent files list, then by
    the most recent save.
    """
    recent = recent_files() if recent is None else recent
    cache = DocCache(store)
    found = []
    for score in store.scores():
        if Path(score.path).stem != name or not score.snapshot_count:
            continue
        last = store.snapshots(score.id)[-1]
        try:
            doc = cache.get(last.content_hash)
        except (ValueError, KeyError, OSError):
            continue
        if all(i in doc.position for i in bar_ids):
            found.append(score)
    rank = {p: i for i, p in enumerate(recent)}
    found.sort(key=lambda s: (rank.get(s.path, len(rank)), -(s.last_saved or 0)))
    return found
