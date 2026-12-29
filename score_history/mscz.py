"""Reading and checking .mscz files.

A .mscz is a zip. The score itself is the .mscx XML file inside it, listed in
META-INF/container.xml. Everything here works on bytes already read into
memory, so a file being rewritten while we look at it can't give mixed results.
"""

from __future__ import annotations

import hashlib
import io
import json
import posixpath
import zipfile
import xml.etree.ElementTree as ET

# Entries left out of the content hash. The thumbnail is drawn from the score,
# so it carries no information of its own and may differ between saves of the
# same music.
_HASH_IGNORED_PREFIXES = ("Thumbnails/",)


# Raise whenever content_hash() changes, so stored hashes are recomputed.
HASH_VERSION = 2


class InvalidScore(Exception):
    """The bytes are not a complete, readable .mscz."""


def _score_entry(zf: zipfile.ZipFile) -> str:
    names = zf.namelist()
    if "META-INF/container.xml" in names:
        try:
            root = ET.fromstring(zf.read("META-INF/container.xml"))
        except ET.ParseError as e:
            raise InvalidScore(f"container.xml does not parse: {e}") from e
        for rf in root.iter("rootfile"):
            path = rf.get("full-path", "")
            if path.endswith(".mscx") and path in names:
                return path
    top_level = [n for n in names if n.endswith(".mscx") and "/" not in n]
    if len(top_level) == 1:
        return top_level[0]
    raise InvalidScore("no .mscx score found in the zip")


def validate(data: bytes) -> str:
    """Check that `data` is a complete .mscz whose score XML parses.

    Returns the name of the .mscx entry. Raises InvalidScore otherwise.
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise InvalidScore(f"not a zip: {e}") from e
    with zf:
        try:
            bad = zf.testzip()
        except Exception as e:  # truncated data can raise several types
            raise InvalidScore(f"zip is damaged: {e}") from e
        if bad is not None:
            raise InvalidScore(f"zip entry {bad!r} is damaged")
        entry = _score_entry(zf)
        try:
            root = ET.fromstring(zf.read(entry))
        except ET.ParseError as e:
            raise InvalidScore(f"{entry} does not parse: {e}") from e
        if root.tag != "museScore":
            raise InvalidScore(f"{entry} has root <{root.tag}>, expected <museScore>")
        return entry


def content_hash(data: bytes) -> str:
    """Hash of the zip's contents, independent of zip metadata and file name.

    Zip timestamps change on every save, so hashing the file bytes would make
    every save look new. This hashes each entry's name and uncompressed bytes,
    in name order, skipping entries in _HASH_IGNORED_PREFIXES.

    MuseScore names the score entry after the .mscz file (`Foo.mscz` holds
    `Foo.mscx`) and lists it in META-INF/container.xml. The score entry is
    hashed under a fixed name and container.xml is skipped, so the same music
    under another file name (a "Save As" copy) gives the same hash.
    """
    h = hashlib.sha256()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        score = _score_entry(zf)
        entries = {
            ("<score>.mscx" if n == score else n): n
            for n in zf.namelist()
            if not n.endswith("/")
            and not n.startswith(_HASH_IGNORED_PREFIXES)
            and n != "META-INF/container.xml"
        }
        for key in sorted(entries):
            body = zf.read(entries[key])
            if key == "audiosettings.json":
                body = _canonical_audiosettings(body)
            h.update(key.encode("utf-8"))
            h.update(b"\0")
            h.update(len(body).to_bytes(8, "big"))
            h.update(body)
    return h.hexdigest()


def _canonical_audiosettings(body: bytes) -> bytes:
    """audiosettings.json with MuseScore's unordered parts put in a fixed order.

    MuseScore writes the `tracks` list in no fixed order: saving an unchanged
    score can swap two tracks of the same part (seen with a piano and its
    chord symbols). Each track is identified by partId and instrumentId, so
    sort by those. Other lists, such as auxSends, are ordered and kept as is.
    Unreadable JSON is hashed as it is.
    """
    try:
        settings = json.loads(body)
        tracks = settings["tracks"]
        tracks.sort(key=lambda t: (str(t.get("partId")), str(t.get("instrumentId")),
                                   json.dumps(t, sort_keys=True)))
    except (ValueError, TypeError, KeyError, AttributeError):
        return body
    return json.dumps(settings, sort_keys=True, separators=(",", ":")).encode()


def is_score_path(path: str) -> bool:
    """Whether the watcher should track this file.

    Only .mscz files, and nothing hidden: that skips MuseScore's .mscbackup
    folders, its `.name.mscz~` backups, and hidden temporary files.
    """
    parts = path.replace("\\", "/").split("/")
    if any(p.startswith(".") for p in parts if p not in ("", ".", "..")):
        return False
    name = posixpath.basename(path)
    return name.lower().endswith(".mscz")
