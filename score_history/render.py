"""Preview images of a few bars of a snapshot.

`build_excerpt` cuts a snapshot down to the selected bars and staves:
- removes every other bar, the other staves, title frames and parts;
- puts the clef, key and time signature in force into the first bar, since
  they may be set earlier in the score;
- removes slurs, ties and other spanners that cross the excerpt's edges
  (keeping half of one would confuse MuseScore), and reports how many;
- numbers the bars as in the full score;
- uses page view, so previews look the same whichever view (page or
  continuous) the score was saved in, and long selections wrap.

`render` draws it with MuseScore's command line, which takes about 4 seconds,
so images are cached by content.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import mscz

MUSESCORE = os.environ.get(
    "SCORE_HISTORY_MUSESCORE",
    os.path.expanduser("~/.local/bin/MuseScore-Studio.AppImage"))

# Raise when build_excerpt or render output changes, to refresh cached images.
RENDER_VERSION = 2

FRAMES = ("VBox", "HBox", "TBox", "FBox")


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base) / "score-history" / "previews"


@dataclass
class Excerpt:
    data: bytes                                     # the cut-down .mscz
    score_xml: bytes = b""                          # its score, for caching by content
    dropped: Counter = field(default_factory=Counter)  # spanners cut at the edges


class RenderError(RuntimeError):
    pass


def _spanner_target(sp: ET.Element, side: str, bar: int) -> int | None:
    loc = sp.find(f"{side}/location")
    if loc is None:
        return None
    try:
        return bar + int(loc.findtext("measures") or 0)
    except ValueError:
        return None


def _drop_crossing_spanners(measure: ET.Element, bar: int, start: int, end: int,
                            dropped: Counter) -> None:
    parents = {c: p for p in measure.iter() for c in p}
    for sp in list(measure.iter("Spanner")):
        for side in ("next", "prev"):
            target = _spanner_target(sp, side, bar)
            if target is not None and not start <= target <= end:
                parents[sp].remove(sp)
                dropped[sp.get("type", "Spanner")] += 1
                break


def _context(staff_bars: list[ET.Element], bar: int) -> dict[str, ET.Element]:
    """The last Clef, KeySig and TimeSig set before `bar`."""
    found: dict[str, ET.Element] = {}
    for measure in reversed(staff_bars[:bar]):
        for tag in ("Clef", "KeySig", "TimeSig"):
            if tag not in found:
                hits = measure.findall(f".//{tag}")
                if hits:
                    found[tag] = hits[-1]
        if len(found) == 3:
            break
    return found


def _add_context(first: ET.Element, ctx: dict[str, ET.Element]) -> None:
    """Insert the context elements at the start of the bar's first voice,
    unless the bar sets them itself before its first note or rest."""
    voice = first.find("voice")
    if voice is None:
        voice = ET.SubElement(first, "voice")
    leading = set()
    for el in voice:
        if el.tag in ("Chord", "Rest"):
            break
        leading.add(el.tag)
    insert_at = 0
    for tag in ("Clef", "KeySig", "TimeSig"):
        if tag in ctx and tag not in leading:
            el = ET.fromstring(ET.tostring(ctx[tag]))
            for child in list(el):
                if child.tag in ("eid", "isHeader", "showCourtesyClef", "showCourtesySig"):
                    el.remove(child)
            if tag == "Clef":
                # At the start of the first bar it is the opening clef; without
                # this MuseScore draws the staff's default clef, then a change.
                ET.SubElement(el, "isHeader").text = "1"
            voice.insert(insert_at, el)
            insert_at += 1


def build_excerpt(src: bytes, start: int, end: int, staves: tuple[int, int],
                  *, audio: bool = False) -> Excerpt:
    """Cut a .mscz down to bars start..end (0-based, inclusive) and staves
    staves[0]..staves[1] (0-based, inclusive). With `audio`, also make it
    play as those bars do in the full score (see audio.prepare_audio)."""
    dropped: Counter = Counter()
    zin = zipfile.ZipFile(io.BytesIO(src))
    entry = mscz._score_entry(zin)
    root = ET.fromstring(zin.read(entry))
    score = root.find("Score")
    staff_els = score.findall("Staff")
    keep = range(staves[0], staves[1] + 1)
    if audio:
        from .audio import prepare_audio
        keep = prepare_audio(score, start, end, keep)

    # Bars and context, per kept staff.
    for k in keep:
        st = staff_els[k]
        bars = st.findall("Measure")
        ctx = _context(bars, start)
        for child in list(st):
            if child.tag in FRAMES:
                st.remove(child)
        for i, m in enumerate(bars):
            if not start <= i <= end:
                st.remove(m)
        kept = bars[start:end + 1]
        for i, m in enumerate(kept, start):
            _drop_crossing_spanners(m, i, start, end, dropped)
        if kept:
            _add_context(kept[0], ctx)
            # Number bars as in the full score.
            for old in kept[0].findall("noOffset"):
                kept[0].remove(old)
            if start:
                ET.SubElement(kept[0], "noOffset").text = str(start)

    # Staves: drop the others, in the score and in the parts that define them.
    defs = [(part, sd) for part in score.findall("Part") for sd in part.findall("Staff")]
    for k, st in enumerate(staff_els):
        if k not in keep:
            score.remove(st)
            if k < len(defs):
                defs[k][0].remove(defs[k][1])
    for part in score.findall("Part"):
        remaining = part.findall("Staff")
        if not remaining:
            score.remove(part)
            continue
        for sd in remaining:  # brackets and bar lines may span removed staves
            for br in sd.findall("bracket"):
                span = min(int(br.get("span", "1")), len(remaining))
                if span < 2:
                    sd.remove(br)  # a brace around one staff looks broken
                else:
                    br.set("span", str(span))
            bls = sd.find("barLineSpan")
            if bls is not None:
                bls.text = str(min(int(bls.text or "1"), len(remaining)))
        # Per-staff clefs in the instrument are numbered within the part.
        first_kept = next((k for k, (p, _) in enumerate(defs) if p is part and k in keep), None)
        part_first = next(k for k, (p, _) in enumerate(defs) if p is part)
        offset = (first_kept or part_first) - part_first
        for inst in part.findall("Instrument"):
            for clef in inst.findall("clef"):
                n = int(clef.get("staff", "1")) - offset
                if 1 <= n <= len(remaining):
                    clef.set("staff", str(n))
                else:
                    inst.remove(clef)
    for n, st in enumerate(score.findall("Staff"), 1):
        st.set("id", str(n))
    for el in list(score):
        if el.tag in ("Order", "layoutMode"):  # instrument order lists staves that may be gone
            score.remove(el)

    score_xml = ET.tostring(root, encoding="UTF-8", xml_declaration=True)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            name = info.filename
            if name.startswith(("Excerpts/", "Thumbnails/")):
                continue
            if name == entry:
                zout.writestr(name, score_xml)
            elif name == "META-INF/container.xml":
                c = ET.fromstring(zin.read(name))
                for rfs in c.iter("rootfiles"):
                    for rf in list(rfs):
                        if rf.get("full-path", "").startswith(("Excerpts/", "Thumbnails/")):
                            rfs.remove(rf)
                zout.writestr(name, ET.tostring(c, encoding="UTF-8", xml_declaration=True))
            else:
                zout.writestr(info, zin.read(name))
    return Excerpt(out.getvalue(), score_xml, dropped)


def render_batch(jobs: list[tuple[bytes, Path]], *, dpi: int = 120,
                 timeout: int = 300) -> dict[Path, str | None]:
    """Render several .mscz excerpts to cropped PNGs in one MuseScore run.

    Starting MuseScore is nearly all of the ~4 seconds a render takes, so a
    batch (MuseScore's `-j` job file) costs about the same as one image.
    Returns {output path: None if written, else an error message}.
    """
    if not jobs:
        return {}
    if not os.path.exists(MUSESCORE):
        return {Path(out): f"MuseScore not found at {MUSESCORE}" for _, out in jobs}
    results: dict[Path, str | None] = {}
    with tempfile.TemporaryDirectory(prefix="score-history-") as tmp:
        spec = []
        for i, (excerpt, _) in enumerate(jobs):
            src = Path(tmp) / f"excerpt{i}.mscz"
            src.write_bytes(excerpt)
            spec.append({"in": str(src), "out": str(Path(tmp) / f"page{i}.png")})
        job_file = Path(tmp) / "jobs.json"
        job_file.write_text(json.dumps(spec))
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        try:
            proc = subprocess.run(
                [MUSESCORE, "-T", "20", "-r", str(dpi), "-j", str(job_file)],
                env=env, capture_output=True, timeout=timeout)
            failure = (f"MuseScore wrote no image (exit {proc.returncode}): "
                       + (proc.stderr or b"").decode(errors="replace")[-300:])
        except subprocess.TimeoutExpired:
            failure = f"MuseScore took longer than {timeout}s"
        for i, (_, out) in enumerate(jobs):
            out = Path(out)
            pages = sorted(Path(tmp).glob(f"page{i}-*.png"),
                           key=lambda p: int(p.stem.rsplit("-", 1)[1]))
            if not pages:
                results[out] = failure
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp_out = out.with_name(f".{out.name}.{os.getpid()}.tmp")
            if len(pages) == 1:
                shutil.copyfile(pages[0], tmp_out)
            else:
                _stack(pages, tmp_out)
            os.replace(tmp_out, out)
            results[out] = None
    return results


def render(excerpt: bytes, out_png: Path, *, dpi: int = 120, timeout: int = 120) -> Path:
    """Render one .mscz to a cropped PNG (pages stacked if there are several)."""
    error = render_batch([(excerpt, Path(out_png))], dpi=dpi, timeout=timeout)[Path(out_png)]
    if error:
        raise RenderError(error)
    return Path(out_png)


def _stack(pages: list[Path], out: Path) -> None:
    from PIL import Image
    images = [Image.open(p).convert("RGBA") for p in pages]
    width = max(i.width for i in images)
    sheet = Image.new("RGBA", (width, sum(i.height for i in images)), (255, 255, 255, 0))
    y = 0
    for i in images:
        sheet.paste(i, (0, y))
        y += i.height
    sheet.save(out, format="PNG")


def cached_png(key: str, start: int, staves: tuple[int, int],
               cache: Path | None = None) -> Path:
    """Where the preview of an excerpt is cached. The name covers the excerpt
    key, the bar numbers shown, and RENDER_VERSION."""
    name = hashlib.sha256(f"{RENDER_VERSION}:{key}:{start}:{staves}".encode()).hexdigest()
    return (cache or cache_dir()) / f"{name}.png"


@dataclass
class PreviewRequest:
    src: bytes
    start: int
    end: int
    staves: tuple[int, int]
    key: str


@dataclass
class PreviewResult:
    png: Path | None
    dropped: Counter
    error: str | None = None


def preview_many(requests: list[PreviewRequest], *, cache: Path | None = None,
                 ) -> list[PreviewResult]:
    """Cached previews; everything not cached yet is drawn in one MuseScore run."""
    results: list[PreviewResult] = []
    jobs: dict[Path, bytes] = {}
    for r in requests:
        png = cached_png(r.key, r.start, r.staves, cache)
        try:
            ex = build_excerpt(r.src, r.start, r.end, r.staves)
        except Exception as e:  # a snapshot MuseScore wrote but we can't cut
            results.append(PreviewResult(None, Counter(), f"can't cut out the bars: {e}"))
            continue
        results.append(PreviewResult(png, ex.dropped))
        if not png.exists():
            jobs.setdefault(png, ex.data)  # identical versions share one image
    errors = render_batch(list((data, png) for png, data in jobs.items()))
    for r in results:
        if r.png is not None and errors.get(r.png):
            r.error, r.png = errors[r.png], None
    return results


def preview(src: bytes, start: int, end: int, staves: tuple[int, int],
            key: str, *, cache: Path | None = None) -> tuple[Path, Counter]:
    """Cached preview of bars start..end of a snapshot."""
    [r] = preview_many([PreviewRequest(src, start, end, staves, key)], cache=cache)
    if r.error:
        raise RenderError(r.error)
    return r.png, r.dropped
