"""Phase 4: cutting a snapshot down to an excerpt, and rendering it."""

import io
import os
import tempfile
import unittest
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from score_history import render
from score_history.render import build_excerpt

PART = """<Part id="1"><Staff><StaffType group="pitched"><name>stdNormal</name></StaffType>
<bracket type="1" span="2" col="0" visible="1"/><barLineSpan>1</barLineSpan></Staff>
<Staff><StaffType group="pitched"><name>stdNormal</name></StaffType><defaultClef>F</defaultClef></Staff>
<trackName>Piano</trackName><Instrument id="piano"><longName>Piano</longName>
<clef staff="2">F</clef></Instrument></Part>"""


def chord(p, extra=""):
    return (f"<Chord><durationType>quarter</durationType>{extra}"
            f"<Note><pitch>{p}</pitch><tpc>14</tpc></Note></Chord>")


def slur(measures):
    return (f'<Spanner type="Slur"><Slur/><next><location><measures>{measures}</measures>'
            f'</location></next></Spanner>')


def slur_end(measures):
    return (f'<Spanner type="Slur"><prev><location><measures>{measures}</measures>'
            f'</location></prev></Spanner>')


def make(bars1, bars2=None):
    """bars: list of voice contents (XML strings)."""
    bars2 = bars2 or [chord(40)] * len(bars1)
    s1 = "".join(f"<Measure><eid>m{i}</eid><voice>{b}</voice></Measure>" for i, b in enumerate(bars1))
    s2 = "".join(f"<Measure><voice>{b}</voice></Measure>" for b in bars2)
    xml = (f'<?xml version="1.0"?><museScore version="4.70"><Score><layoutMode>line</layoutMode>'
           f'<Order id="x"/>{PART}<Staff id="1"><VBox><Text><text>Title</text></Text></VBox>{s1}</Staff>'
           f'<Staff id="2">{s2}</Staff></Score></museScore>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("score_style.mss", "<museScore/>")
        zf.writestr("s.mscx", xml)
        zf.writestr("Excerpts/Part/Part.mscx", xml)
        zf.writestr("Thumbnails/thumbnail.png", b"png")
        zf.writestr("META-INF/container.xml",
                    '<container><rootfiles><rootfile full-path="s.mscx"/>'
                    '<rootfile full-path="Thumbnails/thumbnail.png"/></rootfiles></container>')
    return buf.getvalue()


def parse(data):
    zf = zipfile.ZipFile(io.BytesIO(data))
    return zf, ET.fromstring(zf.read("s.mscx")).find("Score")


KEY = "<KeySig><concertKey>-1</concertKey></KeySig>"
TIME = "<TimeSig><sigN>4</sigN><sigD>4</sigD></TimeSig>"
CLEF = "<Clef><concertClefType>G8vb</concertClefType><isHeader>0</isHeader></Clef>"


class BuildExcerptTests(unittest.TestCase):
    def test_keeps_only_the_selected_bars_and_drops_frames(self):
        zf, score = parse(build_excerpt(make([chord(60 + i) for i in range(6)]), 2, 3, (0, 1)).data)
        staff1 = score.findall("Staff")[0]
        self.assertEqual([m.findtext("eid") for m in staff1.findall("Measure")], ["m2", "m3"])
        self.assertIsNone(staff1.find("VBox"))
        self.assertEqual(len(score.findall("Staff")[1].findall("Measure")), 2)

    def test_context_set_earlier_is_added_to_first_bar(self):
        bars = [KEY + TIME + chord(60), CLEF + chord(61), chord(62), chord(63)]
        _, score = parse(build_excerpt(make(bars), 2, 3, (0, 1)).data)
        voice = score.findall("Staff")[0].find("Measure/voice")
        self.assertEqual([e.tag for e in voice][:3], ["Clef", "KeySig", "TimeSig"])
        self.assertEqual(voice.find("KeySig/concertKey").text, "-1")
        self.assertEqual(voice.findtext("Clef/isHeader"), "1")  # opening clef, not a change
        # Not on the lower staff, where nothing was set.
        lower = score.findall("Staff")[1].find("Measure/voice")
        self.assertIsNone(lower.find("KeySig"))

    def test_context_not_duplicated_when_bar_sets_it(self):
        bars = [KEY + chord(60), "<KeySig><concertKey>2</concertKey></KeySig>" + chord(61)]
        _, score = parse(build_excerpt(make(bars), 1, 1, (0, 1)).data)
        keys = score.findall("Staff")[0].findall(".//KeySig")
        self.assertEqual([k.findtext("concertKey") for k in keys], ["2"])

    def test_spanners_crossing_edges_are_dropped_and_counted(self):
        bars = [chord(60, slur(2)), chord(61), chord(62, slur_end(-2)) + chord(64, slur(1)),
                chord(63, slur_end(-1))]
        ex = build_excerpt(make(bars), 2, 3, (0, 1))
        _, score = parse(ex.data)
        spanners = score.findall("Staff")[0].findall(".//Spanner")
        self.assertEqual(len(spanners), 2)  # the inner slur, both ends
        self.assertEqual(ex.dropped["Slur"], 1)

    def test_one_staff_of_a_piano(self):
        _, score = parse(build_excerpt(make([chord(60)] * 3), 0, 1, (1, 1)).data)
        staves = score.findall("Staff")
        self.assertEqual([s.get("id") for s in staves], ["1"])
        self.assertEqual(staves[0].find("Measure/voice/Chord/Note/pitch").text, "40")
        part_staves = score.find("Part").findall("Staff")
        self.assertEqual(len(part_staves), 1)
        self.assertEqual(part_staves[0].findtext("defaultClef"), "F")
        self.assertIsNone(part_staves[0].find("bracket"))
        self.assertEqual(score.find("Part/Instrument/clef").get("staff"), "1")

    def test_bar_numbers_and_page_view(self):
        _, score = parse(build_excerpt(make([chord(60)] * 5), 3, 4, (0, 1)).data)
        self.assertEqual(score.findall("Staff")[0].find("Measure").findtext("noOffset"), "3")
        self.assertIsNone(score.find("layoutMode"))
        self.assertIsNone(score.find("Order"))

    def test_drops_parts_and_thumbnail(self):
        zf, _ = parse(build_excerpt(make([chord(60)] * 2), 0, 0, (0, 1)).data)
        self.assertEqual(sorted(zf.namelist()), ["META-INF/container.xml", "s.mscx", "score_style.mss"])
        self.assertNotIn(b"Thumbnails", zf.read("META-INF/container.xml"))


@unittest.skipUnless(os.path.exists(render.MUSESCORE), "MuseScore not installed")
class RenderTests(unittest.TestCase):
    def test_render_and_cache(self):
        bars = [KEY + TIME + chord(60), chord(62), chord(64), chord(65)]
        src = make(bars)
        with tempfile.TemporaryDirectory() as tmp:
            png, _ = render.preview(src, 2, 3, (0, 1), "k", cache=Path(tmp))
            self.assertEqual(png.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
            mtime = png.stat().st_mtime_ns
            again, _ = render.preview(src, 2, 3, (0, 1), "k", cache=Path(tmp))
            self.assertEqual((again, again.stat().st_mtime_ns), (png, mtime))


if __name__ == "__main__":
    unittest.main()


class PreviewManyTests(unittest.TestCase):
    def test_one_run_for_all_and_identical_versions_drawn_once(self):
        calls = []

        def fake_batch(jobs, **kw):
            calls.append(len(jobs))
            for _, out in jobs:
                Path(out).write_bytes(b"png")
            return {Path(out): None for _, out in jobs}

        src = make([KEY + TIME + chord(60), chord(62), chord(64), chord(65)])
        reqs = [render.PreviewRequest(src, 1, 2, (0, 1), k) for k in ("a", "b", "a")]
        original = render.render_batch
        render.render_batch = fake_batch
        try:
            with tempfile.TemporaryDirectory() as tmp:
                res = render.preview_many(reqs, cache=Path(tmp))
                self.assertEqual(calls, [2])             # one run, two distinct images
                self.assertEqual(res[0].png, res[2].png)
                render.preview_many(reqs, cache=Path(tmp))
                self.assertEqual(calls, [2, 0])          # all cached the second time
        finally:
            render.render_batch = original

    def test_failure_is_reported_per_preview(self):
        original = render.render_batch
        render.render_batch = lambda jobs, **kw: {Path(o): "boom" for _, o in jobs}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                [r] = render.preview_many(
                    [render.PreviewRequest(make([chord(60)] * 2), 0, 0, (0, 1), "k")],
                    cache=Path(tmp))
                self.assertEqual((r.png, r.error), (None, "boom"))
        finally:
            render.render_batch = original
