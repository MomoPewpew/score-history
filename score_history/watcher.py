"""Watches the Scores folder and stores a snapshot of every save.

Two ways to notice saves:

- **Notifications** (inotify, the default). Every save is handled as soon as
  MuseScore finishes writing it, so quick saves in a row are each stored.
  A full scan runs at start and every `rescan` seconds as a safety net.
- **Polling**, used when notifications are unavailable: a full scan every
  `interval` seconds. Saves closer together than that merge into the last one.

MuseScore 4.7.8 writes a save to a new file and renames it into place, so a
score is never seen half-written. A file is stored only if it reads the same
before and after reading, the zip opens, and its score XML parses; a file
that fails is looked at again once it changes.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path

from . import inotify, mscz
from .store import Store

log = logging.getLogger("score_history.watcher")

DEFAULT_SCORES_DIR = Path("/mnt/files/Documents/MuseScore4/Scores")

Stat = tuple[int, int]  # (mtime_ns, size)


def _stat(path: str) -> Stat | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


class Watcher:
    def __init__(self, store: Store, scores_dir: Path | str = DEFAULT_SCORES_DIR):
        self.store = store
        self.scores_dir = Path(scores_dir).resolve()
        # Stat of each file when last stored, found unchanged, or rejected.
        self.handled: dict[str, Stat] = {}
        self._ino: inotify.Inotify | None = None
        self._watches: dict[int, str] = {}  # wd -> directory

    # Finding and handling files

    def _dirs(self):
        for dirpath, dirnames, filenames in os.walk(self.scores_dir):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            yield dirpath, filenames

    def _is_score(self, path: str) -> bool:
        return mscz.is_score_path(os.path.relpath(path, self.scores_dir))

    def scan(self) -> dict[str, Stat]:
        """Every tracked score under the folder, with its stat."""
        found: dict[str, Stat] = {}
        for dirpath, filenames in self._dirs():
            for name in filenames:
                full = os.path.join(dirpath, name)
                if self._is_score(full):
                    st = _stat(full)
                    if st:
                        found[full] = st
        return found

    def poll(self) -> list[int]:
        """Full scan. Returns ids of snapshots stored."""
        current = self.scan()
        for path in self.handled.keys() - current.keys():
            del self.handled[path]
        stored = []
        for path, st in current.items():
            sid = self.check(path, st)
            if sid is not None:
                stored.append(sid)
        return stored

    def check(self, path: str, st: Stat | None = None) -> int | None:
        """Store `path` if it changed since it was last handled."""
        st = st or _stat(path)
        if st is None or self.handled.get(path) == st:
            return None
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            log.warning("cannot read %s: %s", path, e)
            return None
        if _stat(path) != st or len(data) != st[1]:
            # Changed while we read it; the change brings another event or poll.
            log.info("changed while reading, will retry: %s", path)
            return None
        # From here on the outcome is final for this stat, even a rejection,
        # so a broken file isn't re-read until it changes.
        self.handled[path] = st
        try:
            mscz.validate(data)
        except mscz.InvalidScore as e:
            log.warning("not stored, invalid score %s: %s", path, e)
            return None
        sid = self.store.add_snapshot(path, st[0] / 1e9, mscz.content_hash(data), data)
        if sid is None:
            log.debug("unchanged: %s", path)
        else:
            log.info("snapshot %d: %s", sid, path)
        return sid

    # Notifications

    def start_notifications(self) -> None:
        self._ino = inotify.Inotify()
        self._rewatch()

    def _rewatch(self) -> None:
        """Watch every folder that can hold scores; drop watches for the rest.

        Re-adding a watch to a folder returns its existing id with the folder's
        current path, which keeps the map right after folders are renamed.
        """
        assert self._ino is not None
        watches: dict[int, str] = {}
        for dirpath, _ in self._dirs():
            try:
                watches[self._ino.add_watch(dirpath)] = dirpath
            except OSError as e:
                log.warning("cannot watch %s: %s", dirpath, e)
        for wd in self._watches.keys() - watches.keys():
            self._ino.rm_watch(wd)
        self._watches = watches

    def wait(self, timeout: float | None) -> tuple[list[int], bool]:
        """Handle notifications arriving within `timeout` seconds.

        Returns (snapshot ids stored, whether a full rescan is needed).
        """
        assert self._ino is not None
        stored: list[int] = []
        rescan = False
        for wd, mask, name in self._ino.read(timeout):
            if mask & inotify.IN_Q_OVERFLOW:
                rescan = True
                continue
            if mask & inotify.IN_IGNORED:
                self._watches.pop(wd, None)
                continue
            if mask & (inotify.IN_MOVE_SELF | inotify.IN_DELETE_SELF):
                rescan = True
                continue
            folder = self._watches.get(wd)
            if folder is None or not name:
                continue
            if mask & inotify.IN_ISDIR:
                # A folder was added, removed or renamed.
                rescan = True
                continue
            if mask & (inotify.IN_CLOSE_WRITE | inotify.IN_MOVED_TO):
                path = os.path.join(folder, name)
                if self._is_score(path):
                    sid = self.check(path)
                    if sid is not None:
                        stored.append(sid)
        return stored, rescan

    # Main loops

    def run(self, interval: float = 2.0, rescan: float = 60.0, notifications: bool = True) -> None:
        if notifications:
            try:
                self.start_notifications()
            except OSError as e:
                log.warning("notifications unavailable (%s); polling every %.1fs", e, interval)
                notifications = False
        if notifications:
            log.info("watching %s (%d folders) with notifications, full scan every %.0fs; "
                     "storing in %s", self.scores_dir, len(self._watches), rescan,
                     self.store.data_dir)
            self._run_notifications(rescan)
        else:
            log.info("polling %s every %.1fs; storing in %s",
                     self.scores_dir, interval, self.store.data_dir)
            self._run_polling(interval)

    def _run_notifications(self, rescan: float) -> None:
        next_scan = 0.0
        while True:
            try:
                if time.monotonic() >= next_scan:
                    self._rewatch()
                    self.poll()
                    next_scan = time.monotonic() + rescan
                _, need = self.wait(max(0.0, next_scan - time.monotonic()))
                if need:
                    next_scan = 0.0
            except Exception:
                log.exception("watch step failed")
                time.sleep(5)

    def _run_polling(self, interval: float) -> None:
        while True:
            started = time.monotonic()
            try:
                self.poll()
            except Exception:
                log.exception("poll failed")
            time.sleep(max(0.0, interval - (time.monotonic() - started)))
