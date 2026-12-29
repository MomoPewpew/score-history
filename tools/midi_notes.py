"""Print the notes in a MIDI file: start time in seconds, pitch, velocity.

For checking audio excerpts without listening: tempo, octave lines (pitch),
dynamics (velocity) and repeats (notes played twice) all show here.

Usage: python3 tools/midi_notes.py FILE.mid
"""

from __future__ import annotations

import struct
import sys

NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]


def _varlen(data: bytes, i: int) -> tuple[int, int]:
    value = 0
    while True:
        b = data[i]
        i += 1
        value = (value << 7) | (b & 0x7F)
        if not b & 0x80:
            return value, i


def read(path: str) -> list[tuple[float, int, int, int]]:
    """(seconds, track, pitch, velocity) of every note-on, in time order."""
    data = open(path, "rb").read()
    _, ntracks, division = struct.unpack(">HHH", data[8:14])
    i = 14
    events = []  # (tick, track, kind, value...)
    for track in range(ntracks):
        assert data[i:i + 4] == b"MTrk"
        length = struct.unpack(">I", data[i + 4:i + 8])[0]
        j, end, tick, status = i + 8, i + 8 + length, 0, 0
        while j < end:
            delta, j = _varlen(data, j)
            tick += delta
            if data[j] & 0x80:
                status = data[j]
                j += 1
            if status == 0xFF:
                kind = data[j]
                size, j = _varlen(data, j + 1)
                if kind == 0x51:
                    events.append((tick, track, "tempo", int.from_bytes(data[j:j + size], "big")))
                j += size
            elif status in (0xF0, 0xF7):
                size, j = _varlen(data, j)
                j += size
            else:
                kind = status & 0xF0
                n = 1 if kind in (0xC0, 0xD0) else 2
                args = data[j:j + n]
                j += n
                if kind == 0x90 and args[1] > 0:
                    events.append((tick, track, "note", args[0], args[1]))
        i = end
    events.sort(key=lambda e: (e[0], e[2] != "tempo"))
    out, tempo, last_tick, seconds = [], 500000, 0, 0.0
    for e in events:
        seconds += (e[0] - last_tick) * tempo / division / 1e6
        last_tick = e[0]
        if e[2] == "tempo":
            tempo = e[3]
        else:
            out.append((seconds, e[1], e[3], e[4]))
    return out


if __name__ == "__main__":
    for t, track, pitch, vel in read(sys.argv[1]):
        print(f"{t:7.3f}s  track {track}  {NAMES[pitch % 12]}{pitch // 12 - 1:<3} ({pitch})  vel {vel}")
