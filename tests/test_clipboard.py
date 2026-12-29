"""Phase 6: our clipboard XML must match what MuseScore 4.7.8 itself puts on
the clipboard when the same bars are copied (fixtures: real copies, and the
saves they were copied from)."""

import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from score_history.clipboard import quarters, staff_list
from score_history.excerpt import ScoreDoc
from score_history.timing import Fraction

FIXTURES = Path(__file__).parent / "fixtures" / "clipboard"

CASES = [
    # save, bars (1-based), MuseScore's copy, what it covers
    ("id-test-145.mscz", (1, 2), "copy-id-test-145-bars-1-2.xml", "one voice, slur past the end"),
    ("id-test-149.mscz", (41, 44), "copy-id-test-149-bars-41-44.xml",
     "two voices on both staves, key and time change, ties both ways, octave line before"),
    ("id-test-149.mscz", (69, 72), "copy-id-test-149-bars-69-72.xml", "irregular bars, slurs"),
    ("exe12-2-2-89.mscz", (4, 5), "copy-exe12-2-2-89-bars-4-5.xml", "triplet, ties"),
]


def normal(xml: bytes) -> list[str]:
    out = []

    def walk(el, depth):
        out.append((depth, el.tag, tuple(sorted(el.attrib.items())), (el.text or "").strip()))
        for c in el:
            walk(c, depth + 1)
    walk(ET.fromstring(xml), 0)
    return out


class MatchesMuseScore(unittest.TestCase):
    def test_cases(self):
        for save, (first, last), copy, what in CASES:
            with self.subTest(what):
                doc = ScoreDoc.from_mscz(FIXTURES / save)
                ours = staff_list(doc, first - 1, last - 1, (0, len(doc.staves) - 1))
                self.assertEqual(normal(ours), normal((FIXTURES / copy).read_bytes()))

    def test_one_staff(self):
        doc = ScoreDoc.from_mscz(FIXTURES / "id-test-149.mscz")
        root = ET.fromstring(staff_list(doc, 40, 43, (1, 1)))
        self.assertEqual(root.get("staves"), "1")
        self.assertEqual([s.get("id") for s in root.findall("Staff")], ["0"])
        # The lower staff's music, starting with the jump to the selection.
        self.assertEqual(root.find("Staff/location/fractions").text, "30/1")


class QuartersTests(unittest.TestCase):
    def test_format(self):
        self.assertEqual(quarters(Fraction(3, 2)), "6/4")
        self.assertEqual(quarters(Fraction(1, 2)), "2/4")
        self.assertEqual(quarters(Fraction(1, 8)), "1/8")


if __name__ == "__main__":
    unittest.main()


class CrossingTests(unittest.TestCase):
    """What a paste cuts or leaves behind (the user saw both in MuseScore)."""

    def names(self, save, first, last):
        from score_history.clipboard import crossings
        doc = ScoreDoc.from_mscz(FIXTURES / save)
        return {(c.kind, c.from_bar + 1, c.to_bar + 1): n
                for c, n in crossings(doc, first - 1, last - 1, (0, 1)).items()}

    def crossings(self, save, first, last):
        from score_history.clipboard import crossings
        doc = ScoreDoc.from_mscz(FIXTURES / save)
        out = {}
        for c in crossings(doc, first - 1, last - 1, (0, 1)):
            out.setdefault(c.kind, set()).add(
                (c.from_bar + 1, c.to_bar + 1, c.staff + 1, c.note))
        return out

    def test_ties_into_the_bars_name_their_notes(self):
        self.assertEqual(self.crossings("id-test-149.mscz", 41, 44)["Tie"],
                         {(40, 41, 1, "D5"), (40, 41, 2, "B3")})

    def test_octave_line_into_the_bars(self):
        # Ends at the bar line before bar 42, so it reaches bar 41 only.
        self.assertEqual(self.crossings("id-test-149.mscz", 41, 44)["Ottava"], {(36, 41, 1, None)})
        self.assertNotIn("Ottava", self.crossings("id-test-149.mscz", 42, 44))

    def test_slur_out_of_the_bars(self):
        self.assertEqual(self.names("id-test-145.mscz", 5, 6), {("Slur", 5, 8): 1})

    def test_message(self):
        from score_history.clipboard import Crossing as C
        from score_history.window import HistoryWindow
        d5, b3, e2 = C("Tie", 39, 40, 0, "D5"), C("Tie", 39, 40, 1, "B3"), C("Tie", 39, 40, 1, "E2")
        line = C("Ottava", 35, 40, 0)
        # Now: both ties, an extra one and the octave line. The version (two
        # bars later in its save) had the two ties and the octave line.
        text = HistoryWindow.crossing_text(
            {d5: 1, b3: 1, e2: 1, line: 1},
            {C("Tie", 41, 42, 0, "D5"): 1, C("Tie", 41, 42, 1, "B3"): 1}, -2, start=40)
        redo, extra = text.split("didn’t have")
        self.assertIn("• tie on D5 (staff 1), bar 40 to 41: to re-tie: click the D5 in bar 40, press T", redo)
        self.assertIn("• tie on B3 (staff 2), bar 40 to 41", redo)
        self.assertTrue(extra.rstrip().endswith("• tie on E2 (staff 2), bar 40 to 41"))
        self.assertIn("• octave line (staff 1) from bar 36 to bar 41: it will stop at the end of bar 40", extra)
        self.assertNotIn("won’t be pasted", text)
        # The version had an octave line through bar 41; now it stops before.
        text = HistoryWindow.crossing_text({}, {line: 1, C("Slur", 4, 7, 0): 1}, 0, start=40)
        self.assertIn("won’t be pasted:\n• slur (staff 1) from bar 5 to bar 8", text)
        self.assertIn("octave line (staff 1) from bar 36 to bar 41: to lengthen it, double-click it "
                      "and press Shift+→ until it reaches the end of bar 41", text)

    def test_note_names(self):
        from score_history.clipboard import note_name
        def note(pitch, tpc):
            return ET.fromstring(f"<Note><pitch>{pitch}</pitch><tpc>{tpc}</tpc></Note>")
        self.assertEqual(note_name(note(60, 14)), "C4")
        self.assertEqual(note_name(note(61, 21)), "C#4")
        self.assertEqual(note_name(note(70, 12)), "Bb4")
        self.assertEqual(note_name(note(60, 26)), "B#3")
        self.assertEqual(note_name(note(59, 7)), "Cb4")
