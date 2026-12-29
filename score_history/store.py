"""Snapshot storage: full .mscz copies named by content hash, plus a SQLite index.

Layout of the data folder:

    index.sqlite
    objects/ab/abcdef....mscz     one file per distinct content hash

Objects are written once and never changed. Nothing is deleted automatically.
"""

from __future__ import annotations

import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from . import mscz

SCHEMA = """
CREATE TABLE IF NOT EXISTS scores (
    id          INTEGER PRIMARY KEY,
    path        TEXT NOT NULL UNIQUE,
    first_seen  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    id            INTEGER PRIMARY KEY,
    score_id      INTEGER NOT NULL REFERENCES scores(id),
    saved_at      REAL NOT NULL,      -- file modification time of the save
    recorded_at   REAL NOT NULL,      -- when the watcher stored it
    content_hash  TEXT NOT NULL,
    size          INTEGER NOT NULL,   -- bytes of the stored .mscz
    label         TEXT,
    starred       INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS snapshots_by_score ON snapshots(score_id, saved_at);
"""


def default_data_dir() -> Path:
    env = os.environ.get("SCORE_HISTORY_DATA")
    if env:
        return Path(env)
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return Path(base) / "score-history"


@dataclass
class Score:
    id: int
    path: str
    first_seen: float
    snapshot_count: int = 0
    last_saved: float | None = None


@dataclass
class Snapshot:
    id: int
    score_id: int
    saved_at: float
    recorded_at: float
    content_hash: str
    size: int
    label: str | None
    starred: bool


class Store:
    def __init__(self, data_dir: Path | str | None = None):
        self.data_dir = Path(data_dir) if data_dir else default_data_dir()
        self.objects_dir = self.data_dir / "objects"
        self.objects_dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.data_dir / "index.sqlite", timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        self._rehash_if_needed()

    def _rehash_if_needed(self) -> None:
        """Recompute stored content hashes after content_hash() changed.

        Objects are named by hash, so each is moved to its new name. Without
        this, the first save after an upgrade of every score would compare
        a new-style hash with an old one and be stored again.
        """
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version == mscz.HASH_VERSION:
            return
        rows = self.db.execute("SELECT DISTINCT content_hash FROM snapshots").fetchall()
        renamed: dict[str, str] = {}
        for (old,) in rows:
            data = self.object_path(old).read_bytes()
            new = mscz.content_hash(data)
            if new != old:
                self._write_object(new, data)
                renamed[old] = new
        with self.db:
            for old, new in renamed.items():
                self.db.execute("UPDATE snapshots SET content_hash = ? WHERE content_hash = ?",
                                (new, old))
            self.db.execute(f"PRAGMA user_version = {mscz.HASH_VERSION}")
        # Only after the index points at the new names.
        for old in renamed:
            if old not in renamed.values():
                self.object_path(old).unlink(missing_ok=True)

    def close(self) -> None:
        self.db.close()

    # Objects

    def object_path(self, content_hash: str) -> Path:
        return self.objects_dir / content_hash[:2] / f"{content_hash}.mscz"

    def _write_object(self, content_hash: str, data: bytes) -> None:
        dest = self.object_path(content_hash)
        if dest.exists():
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dest)

    # Scores and snapshots

    def score_id(self, path: str, *, create: bool = False) -> int | None:
        row = self.db.execute("SELECT id FROM scores WHERE path = ?", (path,)).fetchone()
        if row:
            return row["id"]
        if not create:
            return None
        cur = self.db.execute(
            "INSERT INTO scores(path, first_seen) VALUES (?, ?)", (path, time.time())
        )
        return cur.lastrowid

    def latest_hash(self, path: str) -> str | None:
        row = self.db.execute(
            """SELECT s.content_hash FROM snapshots s JOIN scores c ON c.id = s.score_id
               WHERE c.path = ? ORDER BY s.saved_at DESC, s.id DESC LIMIT 1""",
            (path,),
        ).fetchone()
        return row["content_hash"] if row else None

    def add_snapshot(self, path: str, saved_at: float, content_hash: str, data: bytes) -> int | None:
        """Store a save of `path`. Returns the new snapshot id, or None when its
        contents match the score's latest snapshot."""
        if self.latest_hash(path) == content_hash:
            return None
        self._write_object(content_hash, data)
        with self.db:
            sid = self.score_id(path, create=True)
            cur = self.db.execute(
                """INSERT INTO snapshots(score_id, saved_at, recorded_at, content_hash, size)
                   VALUES (?, ?, ?, ?, ?)""",
                (sid, saved_at, time.time(), content_hash, len(data)),
            )
        return cur.lastrowid

    def scores(self) -> list[Score]:
        rows = self.db.execute(
            """SELECT c.id, c.path, c.first_seen, COUNT(s.id) AS n, MAX(s.saved_at) AS last
               FROM scores c LEFT JOIN snapshots s ON s.score_id = c.id
               GROUP BY c.id ORDER BY c.path"""
        ).fetchall()
        return [Score(r["id"], r["path"], r["first_seen"], r["n"], r["last"]) for r in rows]

    def snapshots(self, score_id: int) -> list[Snapshot]:
        rows = self.db.execute(
            "SELECT * FROM snapshots WHERE score_id = ? ORDER BY saved_at, id", (score_id,)
        ).fetchall()
        return [self._snap(r) for r in rows]

    def snapshot(self, snapshot_id: int) -> tuple[Snapshot, str] | None:
        """A snapshot and the path of its score."""
        r = self.db.execute(
            """SELECT s.*, c.path FROM snapshots s JOIN scores c ON c.id = s.score_id
               WHERE s.id = ?""",
            (snapshot_id,),
        ).fetchone()
        return (self._snap(r), r["path"]) if r else None

    def set_starred(self, snapshot_ids: list[int], starred: bool) -> None:
        with self.db:
            self.db.executemany("UPDATE snapshots SET starred = ? WHERE id = ?",
                                [(int(starred), i) for i in snapshot_ids])

    def set_label(self, snapshot_ids: list[int], label: str | None) -> None:
        """Name a version: the label goes on its first snapshot; the others'
        labels are cleared so the version has one name."""
        if not snapshot_ids:
            return
        with self.db:
            self.db.executemany("UPDATE snapshots SET label = NULL WHERE id = ?",
                                [(i,) for i in snapshot_ids[1:]])
            self.db.execute("UPDATE snapshots SET label = ? WHERE id = ?",
                            (label, snapshot_ids[0]))

    @staticmethod
    def _snap(r: sqlite3.Row) -> Snapshot:
        return Snapshot(
            r["id"], r["score_id"], r["saved_at"], r["recorded_at"],
            r["content_hash"], r["size"], r["label"], bool(r["starred"]),
        )
