"""Phase 5: finding the open score from what the plugin knows, starring and
naming versions, and building the window (without showing it)."""

import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from score_history import mscz
from score_history.history import find_score, versions
from score_history.store import Store
from tests.test_excerpt import bar, base, chord


def save(store, path, staff1, at):
    s1 = "".join(bar("".join(chord(p) for p in c), bid) for bid, c in staff1)
    xml = f'<museScore version="4.70"><Score><Staff id="1">{s1}</Staff></Score></museScore>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(Path(path).stem + ".mscx", xml)
    data = buf.getvalue()
    store.add_snapshot(path, at, mscz.content_hash(data), data)


class FindScoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name))
        b = base()
        save(self.store, "/s/a/Piece.mscz", b, 1)
        save(self.store, "/s/b/Piece.mscz", b, 2)           # same name, same bars
        save(self.store, "/s/a/Piece copy.mscz", b, 3)      # Save As copy: same bars
        save(self.store, "/s/c/Other.mscz", [("z1", [1])], 4)

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def paths(self, *args, **kw):
        return [s.path for s in find_score(self.store, *args, **kw)]

    def test_name_and_bars_must_match(self):
        self.assertEqual(self.paths("Piece copy", ["b1"], recent=[]), ["/s/a/Piece copy.mscz"])
        self.assertEqual(self.paths("Piece", ["nope"], recent=[]), [])
        self.assertEqual(self.paths("Other", ["b1"], recent=[]), [])

    def test_recent_files_first_then_latest_save(self):
        self.assertEqual(self.paths("Piece", ["b1"], recent=[]),
                         ["/s/b/Piece.mscz", "/s/a/Piece.mscz"])
        self.assertEqual(self.paths("Piece", ["b1"], recent=["/x.mscz", "/s/a/Piece.mscz"]),
                         ["/s/a/Piece.mscz", "/s/b/Piece.mscz"])


class StarAndNameTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name))
        b = base()
        for i, first in enumerate([[60, 62], [60, 62, 1], [60, 62, 2]]):
            save(self.store, "/s/P.mscz", [("b1", first)] + b[1:], i)

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_label_goes_on_first_snapshot_only(self):
        self.store.set_label([2, 3], "old")
        self.store.set_label([1, 2, 3], "draft")
        labels = [self.store.snapshot(i)[0].label for i in (1, 2, 3)]
        self.assertEqual(labels, ["draft", None, None])

    def test_star_and_unstar(self):
        self.store.set_starred([1], True)
        self.assertTrue(self.store.snapshot(1)[0].starred)
        self.store.set_starred([1, 2], False)
        self.assertFalse(self.store.snapshot(1)[0].starred)


@unittest.skipUnless(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "no display")
class WindowTests(unittest.TestCase):
    def test_window_builds_and_numbers_versions(self):
        from score_history.window import HistoryWindow
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            b = base()
            save(store, "/s/P.mscz", b, 1)
            save(store, "/s/P.mscz", b[:2] + [("b3", [99])] + b[3:], 2)
            save(store, "/s/P.mscz", b, 3)
            result = versions(store, store.scores()[0], bars="3-4")
            win = HistoryWindow(store, result)
            self.assertEqual([e.number for e in win.entries], [1, 2, 3])
            self.assertEqual(win.entries[2].same_as, 1)
            self.assertIs(win.current, win.entries[2])
            win.destroy()
            store.close()


if __name__ == "__main__":
    unittest.main()
