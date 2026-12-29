import io
import json
import os
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path

from score_history import mscz
from score_history.cli import main
from score_history.store import Store
from score_history.watcher import Watcher

CONTAINER = """<?xml version="1.0" encoding="UTF-8"?>
<container><rootfiles>
<rootfile full-path="score_style.mss"/>
<rootfile full-path="{name}.mscx"/>
<rootfile full-path="Thumbnails/thumbnail.png"/>
</rootfiles></container>"""


def track(part, instrument, volume=0):
    return {"instrumentId": instrument, "partId": part,
            "out": {"auxSends": [{"signalAmount": 0.15}, {"signalAmount": 0.3}], "volumeDb": volume}}


DEFAULT_TRACKS = [track("1", "piano"), track("1", "chord_symbols"), track("999", "metronome")]


def make_mscz(name="test", music="<Chord/>", thumbnail=b"png", date=(2026, 1, 1, 0, 0, 0),
              tracks=DEFAULT_TRACKS) -> bytes:
    xml = f'<?xml version="1.0"?><museScore version="4.70"><Score>{music}</Score></museScore>'
    audio = json.dumps({"master": {}, "tracks": tracks}, indent=4).encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for entry, body in [
            ("score_style.mss", b"<style/>"),
            ("audiosettings.json", audio),
            (f"{name}.mscx", xml.encode()),
            ("Thumbnails/thumbnail.png", thumbnail),
            ("META-INF/container.xml", CONTAINER.format(name=name).encode()),
        ]:
            zf.writestr(zipfile.ZipInfo(entry, date_time=date), body)
    return buf.getvalue()


def save(path: Path, data: bytes, mtime_s: int) -> None:
    """Write like a save, with an explicit mtime so tests don't depend on
    the clock's resolution."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, ns=(mtime_s * 10**9, mtime_s * 10**9))


class MsczTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(mscz.validate(make_mscz("a")), "a.mscx")

    def test_truncated_is_invalid(self):
        data = make_mscz()
        with self.assertRaises(mscz.InvalidScore):
            mscz.validate(data[: len(data) // 2])

    def test_bad_xml_is_invalid(self):
        with self.assertRaises(mscz.InvalidScore):
            mscz.validate(make_mscz(music="<Chord>"))

    def test_hash_ignores_zip_dates_and_thumbnail(self):
        a = make_mscz(date=(2026, 1, 1, 0, 0, 0), thumbnail=b"one")
        b = make_mscz(date=(2026, 5, 5, 5, 5, 6), thumbnail=b"two")
        self.assertNotEqual(a, b)
        self.assertEqual(mscz.content_hash(a), mscz.content_hash(b))

    def test_hash_ignores_file_name(self):
        # MuseScore names the score entry after the file, so a "Save As" copy
        # has the same music under another entry name.
        self.assertEqual(mscz.content_hash(make_mscz("one")), mscz.content_hash(make_mscz("two")))

    def test_hash_ignores_track_order(self):
        # Seen in a real save of an unchanged score: two tracks of part 1 swapped.
        swapped = [DEFAULT_TRACKS[1], DEFAULT_TRACKS[0], DEFAULT_TRACKS[2]]
        self.assertEqual(mscz.content_hash(make_mscz()), mscz.content_hash(make_mscz(tracks=swapped)))

    def test_hash_sees_mixer_changes(self):
        louder = [track("1", "piano", volume=-6), DEFAULT_TRACKS[1], DEFAULT_TRACKS[2]]
        self.assertNotEqual(mscz.content_hash(make_mscz()), mscz.content_hash(make_mscz(tracks=louder)))

    def test_hash_sees_aux_send_order(self):
        t = track("1", "piano")
        t["out"]["auxSends"].reverse()
        self.assertNotEqual(mscz.content_hash(make_mscz()),
                            mscz.content_hash(make_mscz(tracks=[t, *DEFAULT_TRACKS[1:]])))

    def test_hash_sees_music(self):
        self.assertNotEqual(mscz.content_hash(make_mscz(music="<Chord/>")),
                            mscz.content_hash(make_mscz(music="<Rest/>")))

    def test_is_score_path(self):
        self.assertTrue(mscz.is_score_path("a.mscz"))
        self.assertTrue(mscz.is_score_path("dir/b.MSCZ"))
        self.assertFalse(mscz.is_score_path(".mscbackup/.a.mscz~"))
        self.assertFalse(mscz.is_score_path("dir/.mscbackup/a.mscz"))
        self.assertFalse(mscz.is_score_path(".a.mscz"))
        self.assertFalse(mscz.is_score_path("a.mscz~"))
        self.assertFalse(mscz.is_score_path("a.mscx"))
        self.assertFalse(mscz.is_score_path("a.mscz.tmp"))


class WatcherTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.scores = tmp / "Scores"
        self.scores.mkdir()
        self.store = Store(tmp / "data")
        self.watcher = Watcher(self.store, self.scores)
        self.score = self.scores / "sub" / "piece.mscz"

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def settle(self):
        """Poll until nothing changes; return all snapshot ids stored."""
        return self.watcher.poll() + self.watcher.poll()

    def snaps(self):
        sid = self.store.score_id(str(self.score))
        return self.store.snapshots(sid) if sid else []

    def test_three_saves_give_three_snapshots_and_no_change_adds_none(self):
        for i, music in enumerate(["<A/>", "<B/>", "<C/>"]):
            save(self.score, make_mscz("piece", music), 1000 + i)
            self.assertEqual(len(self.settle()), 1)
        # Save again with the same music but new zip dates and thumbnail.
        save(self.score, make_mscz("piece", "<C/>", thumbnail=b"x", date=(2027, 1, 1, 0, 0, 0)), 2000)
        self.assertEqual(self.settle(), [])
        snaps = self.snaps()
        self.assertEqual(len(snaps), 3)
        for s in snaps:
            mscz.validate(self.store.object_path(s.content_hash).read_bytes())
        self.assertEqual([s.saved_at for s in snaps], [1000, 1001, 1002])

    def test_a_b_a_keeps_all_three(self):
        for i, music in enumerate(["<A/>", "<B/>", "<A/>"]):
            save(self.score, make_mscz("piece", music), 1000 + i)
            self.settle()
        snaps = self.snaps()
        self.assertEqual(len(snaps), 3)
        self.assertEqual(snaps[0].content_hash, snaps[2].content_hash)

    def test_poll_stores_new_file_at_once(self):
        save(self.score, make_mscz("piece", "<B/>"), 1000)
        self.assertEqual(len(self.watcher.poll()), 1)
        self.assertIn("<B/>", self._stored_xml(self.snaps()[-1]))

    def test_invalid_file_is_skipped_then_picked_up_when_fixed(self):
        good = make_mscz("piece")
        save(self.score, good[:100], 1000)
        self.assertEqual(self.settle(), [])
        self.assertEqual(self.watcher.poll(), [])  # not retried every poll
        save(self.score, good, 1001)
        self.assertEqual(len(self.settle()), 1)

    def test_ignores_backups_and_hidden(self):
        save(self.scores / ".mscbackup" / ".piece.mscz~", make_mscz(), 1000)
        save(self.scores / ".hidden.mscz", make_mscz(), 1000)
        save(self.scores / "notes.txt", b"hi", 1000)
        self.assertEqual(self.settle(), [])
        self.assertEqual(self.store.scores(), [])

    def test_hash_upgrade_rehashes_store_without_duplicates(self):
        data = make_mscz("piece")
        save(self.score, data, 1000)
        # A store written by an older hash method: same object, other name.
        self.store.add_snapshot(str(self.score), 1000, "0" * 64, data)
        self.store.db.execute("PRAGMA user_version = 1")
        self.store.close()
        self.store = Store(self.store.data_dir)
        [snap] = self.snaps()
        self.assertEqual(snap.content_hash, mscz.content_hash(data))
        self.assertTrue(self.store.object_path(snap.content_hash).exists())
        self.assertFalse(self.store.object_path("0" * 64).exists())
        self.watcher = Watcher(self.store, self.scores)
        self.assertEqual(self.settle(), [])

    def test_restart_does_not_duplicate(self):
        save(self.score, make_mscz("piece"), 1000)
        self.settle()
        self.watcher = Watcher(self.store, self.scores)  # fresh process
        self.assertEqual(self.settle(), [])
        self.assertEqual(len(self.snaps()), 1)

    def test_never_writes_to_scores(self):
        save(self.score, make_mscz("piece"), 1000)
        before = self.score.read_bytes(), os.stat(self.score).st_mtime_ns
        self.settle()
        self.assertEqual((self.score.read_bytes(), os.stat(self.score).st_mtime_ns), before)
        self.assertEqual(sorted(p.name for p in self.scores.rglob("*")), ["piece.mscz", "sub"])

    def _stored_xml(self, snap):
        with zipfile.ZipFile(self.store.object_path(snap.content_hash)) as zf:
            return zf.read("piece.mscx").decode()


def save_like_musescore(path: Path, data: bytes) -> None:
    """Write to a temporary file, then rename it over the score."""
    tmp = path.with_name(path.name + ".temp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.scores = tmp / "Scores"
        (self.scores / "sub").mkdir(parents=True)
        self.store = Store(tmp / "data")
        self.watcher = Watcher(self.store, self.scores)
        self.watcher.start_notifications()
        self.score = self.scores / "sub" / "piece.mscz"

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def pump(self, seconds):
        """Handle notifications for `seconds`, rescanning when asked to."""
        stored = []
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            ids, rescan = self.watcher.wait(min(left, 0.05))
            stored += ids
            if rescan:
                self.watcher._rewatch()
                stored += self.watcher.poll()
        return stored

    def test_quick_saves_are_each_stored(self):
        def saves():
            for music in ["<A/>", "<B/>", "<C/>"]:
                save_like_musescore(self.score, make_mscz("piece", music))
                time.sleep(0.2)
        t = threading.Thread(target=saves)
        t.start()
        stored = self.pump(1.0)
        t.join()
        self.assertEqual(len(stored), 3)

    def test_in_place_write_is_stored(self):
        self.score.write_bytes(make_mscz("piece", "<A/>"))
        self.assertEqual(len(self.pump(0.3)), 1)

    def test_no_change_save_adds_none(self):
        save_like_musescore(self.score, make_mscz("piece", "<A/>"))
        self.pump(0.3)
        save_like_musescore(self.score, make_mscz("piece", "<A/>", thumbnail=b"new"))
        self.assertEqual(self.pump(0.3), [])

    def test_new_folder_is_watched(self):
        new = self.scores / "new" / "deeper" / "song.mscz"
        new.parent.mkdir(parents=True)
        self.pump(0.2)
        save_like_musescore(new, make_mscz("song", "<A/>"))
        self.assertEqual(len(self.pump(0.3)), 1)

    def test_renamed_folder_keeps_working(self):
        save_like_musescore(self.score, make_mscz("piece", "<A/>"))
        self.pump(0.2)
        os.rename(self.scores / "sub", self.scores / "renamed")
        self.pump(0.2)
        moved = self.scores / "renamed" / "piece.mscz"
        save_like_musescore(moved, make_mscz("piece", "<B/>"))
        self.pump(0.3)
        self.assertEqual(len(self.store.snapshots(self.store.score_id(str(moved)))), 2)

    def test_ignores_backups(self):
        backup = self.scores / "sub" / ".mscbackup" / ".piece.mscz~"
        backup.parent.mkdir()
        self.pump(0.1)
        save_like_musescore(backup, make_mscz("piece"))
        self.assertEqual(self.pump(0.3), [])


class CliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.scores = self.tmp / "Scores"
        self.data = self.tmp / "data"
        self.score = self.scores / "piece.mscz"
        save(self.score, make_mscz("piece", "<A/>"), 1000)
        self.run_cli("watch", "--once", "--scores-dir", str(self.scores))

    def tearDown(self):
        self._tmp.cleanup()

    def run_cli(self, *args):
        return main(["--data-dir", str(self.data), *args])

    def test_restore_file_writes_copy_and_never_overwrites(self):
        out = self.tmp / "restored.mscz"
        self.assertEqual(self.run_cli("restore-file", "1", "-o", str(out)), 0)
        self.assertIn(b"piece.mscx", out.read_bytes())
        mscz.validate(out.read_bytes())
        out.write_bytes(b"mine")
        self.assertEqual(self.run_cli("restore-file", "1", "-o", str(out)), 1)
        self.assertEqual(out.read_bytes(), b"mine")

    def test_restore_file_refuses_score_itself(self):
        before = self.score.read_bytes()
        self.assertEqual(self.run_cli("restore-file", "1", "-o", str(self.score)), 1)
        self.assertEqual(self.score.read_bytes(), before)

    def test_restore_into_folder(self):
        outdir = self.tmp / "out"
        outdir.mkdir()
        self.assertEqual(self.run_cli("restore-file", "1", "-o", str(outdir)), 0)
        [f] = list(outdir.iterdir())
        self.assertTrue(f.name.startswith("piece (version "))

    def test_list(self):
        self.assertEqual(self.run_cli("list"), 0)
        self.assertEqual(self.run_cli("list", "piece"), 0)
        self.assertEqual(self.run_cli("list", "nothing-like-this"), 1)


if __name__ == "__main__":
    unittest.main()
