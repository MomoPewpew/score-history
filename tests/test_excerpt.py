"""Phase 3: finding a selection in older snapshots and telling versions apart.

Scores are built from short specs: a bar is (bar ID, [pitches]) on the first
staff, and the other staves get the same bars by position.
"""

import unittest

from score_history.excerpt import (
    ScoreDoc, Selection, excerpt_key, group, locate, trace,
)

_eid = 0


def uid(prefix="e"):
    global _eid
    _eid += 1
    return f"{prefix}{_eid}"


def chord(pitch, extra=""):
    return (f"<Chord><eid>{uid()}</eid><durationType>quarter</durationType>{extra}"
            f"<Note><eid>{uid()}</eid><pitch>{pitch}</pitch><tpc>14</tpc></Note></Chord>")


def bar(content, bar_id=None, before=""):
    eid = f"<eid>{bar_id}</eid>" if bar_id else ""
    return f"<Measure>{eid}<voice>{before}{content}</voice></Measure>"


def score(staff1, staff2=None):
    """staff1: [(bar ID, [pitch, ...] or raw XML str)]. staff2: same length,
    lists of pitches or raw XML; default a rest in each bar."""
    def body(item):
        return item if isinstance(item, str) else "".join(chord(p) for p in item)
    s1 = "".join(bar(body(c), bid) for bid, c in staff1)
    staff2 = staff2 or ["<Rest><durationType>measure</durationType></Rest>"] * len(staff1)
    s2 = "".join(bar(body(c)) for c in staff2)
    xml = (f'<museScore version="4.70"><Score><Staff id="1">{s1}</Staff>'
           f'<Staff id="2">{s2}</Staff></Score></museScore>')
    return ScoreDoc(xml.encode())


# A plain 8-bar score; bar i has ID "b<i>" and pitches 60+i, 62+i.
def base(n=8, ids=None):
    ids = ids or [f"b{i}" for i in range(1, n + 1)]
    return [(bid, [60 + i, 62 + i]) for i, bid in enumerate(ids)]


def versions_of(docs, sel):
    return group(trace([(i, float(i), d) for i, d in enumerate(docs)], sel))


SEL_3_4 = Selection(2, 3, (0, 1))  # bars 3-4, both staves


class LocateTests(unittest.TestCase):
    def test_exact(self):
        a = score(base())
        m = locate(a, a, SEL_3_4)
        self.assertEqual((m.quality, m.start, m.end), ("exact", 2, 3))

    def test_bars_inserted_before_selection(self):
        old = score(base())
        new = score([("x1", [50]), ("x2", [51])] + base())
        m = locate(old, new, Selection(4, 5, (0, 1)))
        self.assertEqual((m.quality, m.start, m.end), ("exact", 2, 3))

    def test_split_two_bars_into_three(self):
        old = score(base())
        b = base()
        new = score(b[:2] + [("n1", [62]), ("n2", [64]), ("n3", [65])] + b[4:])
        m = locate(old, new, Selection(2, 4, (0, 1)))
        self.assertEqual((m.quality, m.start, m.end), ("bounded", 2, 3))

    def test_join_three_bars_into_two(self):
        old = score(base())
        b = base()
        new = score(b[:2] + [("j1", [62, 64]), ("j2", [63, 65])] + b[5:])
        m = locate(old, new, Selection(2, 3, (0, 1)))
        self.assertEqual((m.quality, m.start, m.end), ("bounded", 2, 4))

    def test_new_bars_didnt_exist(self):
        old = score(base())
        b = base()
        new = score(b[:3] + [("n1", [90]), ("n2", [91])] + b[3:])
        m = locate(old, new, Selection(3, 4, (0, 1)))
        self.assertEqual(m.quality, "missing")

    def test_rebuilt_run_found_by_notes(self):
        # Bars 3-14 rebuilt with new IDs (as a time signature change does).
        old = score([(f"b{i}", [40 + 2 * i, 41 + 2 * i]) for i in range(1, 17)])
        rebuilt = [(f"r{i}", [40 + 2 * i, 41 + 2 * i]) for i in range(3, 15)]
        new = score([("b1", [42, 43]), ("b2", [44, 45])] + rebuilt + [("b15", [70, 71]), ("b16", [72, 73])])
        m = locate(old, new, Selection(6, 7, (0, 1)))  # r7-r8
        self.assertEqual((m.quality, m.start, m.end), ("approximate", 6, 7))

    def test_unrelated_notes_are_not_matched(self):
        old = score([(f"b{i}", [40 + i]) for i in range(1, 17)])
        rebuilt = [(f"r{i}", [90 - i, 20 + i]) for i in range(3, 15)]
        new = score([("b1", [41]), ("b2", [42])] + rebuilt + [("b15", [55]), ("b16", [56])])
        self.assertEqual(locate(old, new, Selection(6, 7, (0, 1))).quality, "missing")


class VersionTests(unittest.TestCase):
    def test_change_one_note(self):
        b = base()
        changed = b[:2] + [("b3", [99, 64])] + b[3:]
        vs = versions_of([score(b), score(changed)], SEL_3_4)
        self.assertEqual(len(vs), 2)

    def test_insert_bars_before_is_same_version(self):
        b = base()
        vs = versions_of([score(b), score([("x1", [50])] + b)], Selection(3, 4, (0, 1)))
        self.assertEqual(len(vs), 1)

    def test_a_b_a_gives_three_versions(self):
        b = base()
        changed = b[:2] + [("b3", [99, 64])] + b[3:]
        vs = versions_of([score(b), score(changed), score(b)], SEL_3_4)
        self.assertEqual(len(vs), 3)
        self.assertEqual(vs[0].key, vs[2].key)

    def test_unselected_staff_change_is_ignored(self):
        b = base()
        other = ["<Rest><durationType>measure</durationType></Rest>"] * 8
        other2 = list(other)
        other2[2] = [30]
        top_only = Selection(2, 3, (0, 0))
        self.assertEqual(len(versions_of([score(b, other), score(b, other2)], top_only)), 1)
        both = Selection(2, 3, (0, 1))
        self.assertEqual(len(versions_of([score(b, other), score(b, other2)], both)), 2)

    def test_layout_only_change_is_ignored(self):
        b = base()
        layout = list(b)
        layout[2] = ("b3", chord(62, "<StemDirection>up</StemDirection><offset x='1' y='2'/>")
                     + chord(64, "<BeamMode>no</BeamMode>") + "<LayoutBreak><subtype>line</subtype></LayoutBreak>")
        self.assertEqual(len(versions_of([score(b), score(layout)], SEL_3_4)), 1)

    def test_deleted_then_restored(self):
        b = base()
        without = b[:2] + b[4:]
        vs = versions_of([score(b), score(without), score(b)], SEL_3_4)
        self.assertEqual([v.key is None for v in vs], [False, True, False])
        self.assertEqual(vs[0].key, vs[2].key)

    def test_didnt_exist_yet(self):
        b = base()
        new = b[:2] + [("n1", [90]), ("n2", [91])] + b[2:]
        vs = versions_of([score(b), score(new)], SEL_3_4)
        self.assertIsNone(vs[0].key)
        self.assertEqual(len(vs), 2)

    def test_key_set_earlier_is_part_of_the_version(self):
        b = base()
        key = "<KeySig><concertKey>{}</concertKey></KeySig>"
        docs = []
        for k in (0, 2):
            bars = "".join(bar(("".join(chord(p) for p in pitches)), bid,
                               before=key.format(k) if i == 0 else "")
                           for i, (bid, pitches) in enumerate(b))
            xml = f'<museScore><Score><Staff id="1">{bars}</Staff></Score></museScore>'
            docs.append(ScoreDoc(xml.encode()))
        self.assertEqual(len(versions_of(docs, Selection(2, 3, (0, 0)))), 2)

    def test_slur_into_deleted_bars_is_same_version(self):
        def slur(measures):
            return (f'<Spanner type="Slur"><Slur><eid>{uid()}</eid></Slur>'
                    f'<next><location><measures>{measures}</measures></location></next></Spanner>')
        b = base()
        long = list(b)
        long[3] = ("b4", chord(63, slur(3)))   # from bar 4 to bar 7
        short = list(long[:4]) + long[6:]       # bars 5-6 deleted: now to bar 5
        short[3] = ("b4", chord(63, slur(1)))
        self.assertEqual(len(versions_of([score(long), score(short)], SEL_3_4)), 1)
        # Inside the selection, a slur's length still counts.
        inner = list(b)
        inner[2] = ("b3", chord(62, slur(1)))  # bar 3 to bar 4
        self.assertEqual(len(versions_of([score(b), score(inner)], SEL_3_4)), 2)

    def test_approximate_chain_never_rated_better(self):
        old = score([(f"b{i}", [40 + 2 * i, 41 + 2 * i]) for i in range(1, 17)])
        rebuilt = [(f"r{i}", [40 + 2 * i, 41 + 2 * i]) for i in range(3, 15)]
        mid = score([("b1", [42, 43]), ("b2", [44, 45])] + rebuilt + [("b15", [70, 71]), ("b16", [72, 73])])
        vs = versions_of([old, mid, mid], Selection(6, 7, (0, 1)))
        points = [p for v in vs for p in v.points]
        self.assertEqual([p.match.quality for p in points], ["approximate", "exact", "exact"])

    def test_excerpt_key_ignores_ids(self):
        a, b = score(base()), score(base())  # same music, fresh element IDs
        self.assertEqual(excerpt_key(a, 2, 3, range(0, 2)), excerpt_key(b, 2, 3, range(0, 2)))


if __name__ == "__main__":
    unittest.main()


class HistoryTests(unittest.TestCase):
    """history.versions() through a real store, as the CLI and plugin use it."""

    def setUp(self):
        import io, tempfile, zipfile
        from pathlib import Path
        from score_history.store import Store
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name))
        self.path = "/scores/piece.mscz"

        def save(staff1, at):
            s1 = "".join(bar("".join(chord(p) for p in c), bid) for bid, c in staff1)
            xml = f'<museScore version="4.70"><Score><Staff id="1">{s1}</Staff></Score></museScore>'
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("piece.mscx", xml)
            data = buf.getvalue()
            from score_history import mscz
            self.store.add_snapshot(self.path, at, mscz.content_hash(data), data)

        b = base()
        save(b, 1)
        save(b[:2] + [("b3", [99, 64])] + b[3:], 2)
        save(b, 3)
        self.score = self.store.scores()[0]

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_by_positions_and_by_ids_agree(self):
        from score_history.history import versions
        a = versions(self.store, self.score, bars="3-4")
        b = versions(self.store, self.score, bar_ids=["b3", "b4"])
        self.assertEqual([v.key for v in a.versions], [v.key for v in b.versions])
        self.assertEqual(len(a.versions), 3)

    def test_unsaved_bars_ask_to_save(self):
        from score_history.history import SelectionError, versions
        with self.assertRaisesRegex(SelectionError, "Save the score"):
            versions(self.store, self.score, bar_ids=["b3", "not-saved-yet"])

    def test_reference_snapshot(self):
        from score_history.history import versions
        r = versions(self.store, self.score, bars="3", reference=2)
        self.assertEqual(r.reference_id, 2)
        self.assertEqual(len(r.versions), 2)

    def test_out_of_range(self):
        from score_history.history import SelectionError, versions
        with self.assertRaises(SelectionError):
            versions(self.store, self.score, bars="8-9")
        with self.assertRaises(SelectionError):
            versions(self.store, self.score, bars="1", staves="1-2")
