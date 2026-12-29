"""Minimal Linux inotify binding with ctypes, so the watcher needs no packages.

Tested on the /mnt/files fuseblk (ntfs-3g) mount: changes made through the
mount, such as MuseScore saving, produce events, including one IN_MOVED_TO per
save when saves are only 50 ms apart.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import select
import struct

IN_CLOSE_WRITE = 0x00000008
IN_MOVED_FROM = 0x00000040
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_Q_OVERFLOW = 0x00004000
IN_IGNORED = 0x00008000
IN_ONLYDIR = 0x01000000
IN_ISDIR = 0x40000000

DIR_MASK = (IN_CLOSE_WRITE | IN_MOVED_FROM | IN_MOVED_TO | IN_CREATE | IN_DELETE
            | IN_DELETE_SELF | IN_MOVE_SELF | IN_ONLYDIR)

_HEADER = struct.Struct("iIII")


class InotifyUnavailable(OSError):
    pass


class Inotify:
    def __init__(self) -> None:
        name = ctypes.util.find_library("c") or "libc.so.6"
        try:
            self._libc = ctypes.CDLL(name, use_errno=True)
            fd = self._libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        except (OSError, AttributeError) as e:
            raise InotifyUnavailable(str(e)) from e
        if fd < 0:
            raise InotifyUnavailable(ctypes.get_errno(), "inotify_init1 failed")
        self.fd = fd

    def add_watch(self, path: str, mask: int = DIR_MASK) -> int:
        wd = self._libc.inotify_add_watch(self.fd, os.fsencode(path), mask)
        if wd < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), path)
        return wd

    def rm_watch(self, wd: int) -> None:
        self._libc.inotify_rm_watch(self.fd, wd)  # fails harmlessly if already gone

    def read(self, timeout: float | None) -> list[tuple[int, int, str]]:
        """Wait up to `timeout` seconds; return [(wd, mask, name)]."""
        ready, _, _ = select.select([self.fd], [], [], timeout)
        if not ready:
            return []
        events = []
        while True:
            try:
                buf = os.read(self.fd, 64 * 1024)
            except BlockingIOError:
                break
            i = 0
            while i < len(buf):
                wd, mask, _cookie, length = _HEADER.unpack_from(buf, i)
                i += _HEADER.size
                name = os.fsdecode(buf[i:i + length].rstrip(b"\0"))
                i += length
                events.append((wd, mask, name))
        return events

    def close(self) -> None:
        os.close(self.fd)
