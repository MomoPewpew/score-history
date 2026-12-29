"""The excerpt built for sound (build_excerpt(audio=True)).

Checked against MuseScore's own MIDI export of full scores with
tools/check_audio.py; these tests pin down the pieces.
"""

import io
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from score_history.audio import _source_bar
from score_history.render import build_excerpt
from score_history.timing import bar_lengths, spanner_target, bar_starts, walk_voice_durations

FIXTURES = Path(__file__).parent / "fixtures" / "clipboard"


def score_of(data: bytes) -> ET.Element:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        name = next(n for n in z.namelist() if n.endswith(".mscx") and "/" not in n)
        return ET.fromstring(z.read(name)).find("Score")


class IdTestBars41to44(unittest.TestCase):
    """Bars 41-44 of the ID test score: Andante and p set in bar 37, an 8va
    line from bar 37 to the end of bar 41, an end repeat in bar 41."""

    @classmethod
    def setUpClass(cls):
        src = (FIXTURES / "id-test-149.mscz").read_bytes()
        cls.score = score_of(build_excerpt(src, 40, 43, (0, 1), audio=True).data)
        cls.plain = score_of(build_excerpt(src, 40, 43, (0, 1)).data)
        cls.staves = cls.score.findall("Staff")

    def leading(self, staff):
        first = self.staves[staff].find("Measure/voice")
        out = []
        for el in first:
            if el.tag in ("Chord", "Rest"):
                break
            out.append(el.tag)
        return out

    def test_tempo_and_dynamic_in_force(self):
        lead = self.leading(0)
        self.assertIn("Tempo", lead)
        self.assertIn("Dynamic", lead)
        first = self.staves[0].find("Measure/voice")
        self.assertEqual(first.find("Dynamic/subtype").text, "p")
        self.assertNotIn("Tempo", [e.tag for e in self.plain.find("Staff/Measure/voice")])

    def test_each_bar_plays_once(self):
        for st in self.staves:
            for m in st.findall("Measure"):
                self.assertIsNone(m.find("endRepeat"))
                self.assertIsNone(m.find("startRepeat"))

    def test_octave_line_is_cut_at_the_first_bar(self):
        bars = self.staves[0].findall("Measure")
        lengths = bar_lengths(bars)
        starts = bar_starts(lengths)
        found = []
        for b, m in enumerate(bars):
            for voice in m.findall("voice"):
                for el, rpos, _ in walk_voice_durations(voice, lengths[b]):
                    if el.tag == "Spanner" and el.get("type") == "Ottava":
                        side = "next" if el.find("next") is not None else "prev"
                        target = spanner_target(el.find(f"{side}/location"), b, rpos, starts)
                        found.append((side, starts[b] + rpos, target))
        # Starts at the excerpt's start, ends at the start of its second bar.
        self.assertIn(("next", starts[0], starts[1]), found)
        self.assertIn(("prev", starts[1], starts[0]), found)
        # The drawn preview leaves it out instead.
        self.assertFalse([sp for sp in self.plain.iter("Spanner") if sp.get("type") == "Ottava"])


class LowerStaffOnly(unittest.TestCase):
    """Only the bass staff selected: the treble staff of the same piano
    stays, silenced, so marks written there still apply."""

    def test_other_staff_of_the_instrument_is_kept_silent(self):
        src = (FIXTURES / "id-test-149.mscz").read_bytes()
        score = score_of(build_excerpt(src, 40, 43, (1, 1), audio=True).data)
        staves = score.findall("Staff")
        self.assertEqual(len(staves), 2)
        treble = [n.findtext("play") for n in staves[0].iter("Note")]
        bass = [n.findtext("play") for n in staves[1].iter("Note")]
        self.assertTrue(treble and all(p == "0" for p in treble))
        self.assertTrue(bass and all(p is None for p in bass))
        plain = score_of(build_excerpt(src, 40, 43, (1, 1)).data)
        self.assertEqual(len(plain.findall("Staff")), 1)


class RepeatBars(unittest.TestCase):
    def test_source_through_repeats_of_repeats(self):
        def bar(count=None, sign=None):
            m = ET.Element("Measure")
            if count:
                ET.SubElement(m, "measureRepeatCount").text = str(count)
            v = ET.SubElement(m, "voice")
            if sign:
                ET.SubElement(ET.SubElement(v, "MeasureRepeat"), "subtype").text = str(sign)
            else:
                ET.SubElement(v, "Chord")
            return m
        # Bars 1-2 played, 3-4 repeat 1-2, 5-8 repeat 1-4 (sign in bar 6).
        bars = [bar(), bar(), bar(1, 2), bar(2), bar(1), bar(2, 4), bar(3), bar(4)]
        self.assertEqual([_source_bar(bars, b) for b in range(8)], [0, 1, 0, 1, 0, 1, 0, 1])


if __name__ == "__main__":
    unittest.main()
