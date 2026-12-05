"""Test patterns: valid PNGs with the right levels in the right places."""

import struct
import zlib

import pytest

from vproc.patterns import BY_NAME, PATTERNS, pattern_file, render


def decode(png: bytes) -> tuple[int, int, list[list[tuple[int, int, int]]]]:
    """Width, height and 16-bit RGB pixels of a PNG written by render() (filter 0 throughout)."""
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    pos, idat, width, height = 8, b"", 0, 0
    while pos < len(png):
        length, kind = struct.unpack(">I4s", png[pos:pos + 8])
        data = png[pos + 8:pos + 8 + length]
        assert struct.unpack(">I", png[pos + 8 + length:pos + 12 + length])[0] == zlib.crc32(kind + data)
        if kind == b"IHDR":
            width, height, depth, colour = struct.unpack(">IIBB", data[:10])
            assert (depth, colour) == (16, 2)
        elif kind == b"IDAT":
            idat += data
        pos += 12 + length
    raw = zlib.decompress(idat)
    stride = 1 + width * 6
    rows = []
    for y in range(height):
        row = raw[y * stride + 1:(y + 1) * stride]
        rows.append([struct.unpack(">HHH", row[x * 6:x * 6 + 6]) for x in range(width)])
    return width, height, rows


def percent(sample: tuple[int, int, int]) -> float:
    return round(sample[0] / 65535 * 100, 1)


@pytest.mark.parametrize("pattern", PATTERNS, ids=lambda p: p.name)
def test_every_pattern_renders(pattern):
    width, height, rows = decode(render(pattern, 64, 36))
    assert (width, height, len(rows)) == (64, 36, 36)
    assert pattern.label and pattern.hint


def test_black_level_patches():
    _, _, rows = decode(render(BY_NAME["black"], 200, 100))
    middle = rows[50]
    assert percent(rows[5][100]) == 0.0  # background
    levels = sorted({percent(p) for p in middle} - {0.0})
    assert levels == [1.0, 2.0, 3.0, 4.0, 6.0, 10.0]


def test_ramp_runs_black_to_white():
    _, _, rows = decode(render(BY_NAME["ramp"], 210, 50))
    middle = [percent(p) for p in rows[25]]
    assert middle[0] == 0.0 and middle[-1] == 100.0
    assert middle == sorted(middle)


def test_files_are_written_once(tmp_path):
    path = pattern_file("bars", 32, 18, tmp_path)
    written = path.stat().st_mtime_ns
    assert pattern_file("bars", 32, 18, tmp_path) == path and path.stat().st_mtime_ns == written
