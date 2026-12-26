"""Freeze & split: joining two grabs of the same frame, half each."""

import struct
import time
import zlib

import pytest

from vproc.split import SplitError, _read, join_halves


def png(width: int, height: int, colour: bytes, kind: int = 2, row_filter: int = 0) -> bytes:
    rows = (bytes([row_filter]) + colour * width) * height

    def chunk(name: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))

    header = struct.pack(">IIBBBBB", width, height, 8, kind, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows, 1)) + chunk(b"IEND", b"")


def test_the_left_half_of_one_and_the_right_half_of_the_other():
    joined = join_halves(png(8, 2, b"\xff\x00\x00"), png(8, 2, b"\x00\x00\xff"))
    width, height, _, pixel, rows = _read(joined)
    assert (width, height, pixel) == (8, 2, 3)
    row = rows[1:1 + 8 * 3]
    assert row == b"\xff\x00\x00" * 4 + b"\x00\x00\xff" * 4
    assert rows[0] == 0 and rows[1 + 24] == 0  # each row unfiltered


def test_rgba_grabs_join_too_and_the_cut_can_move():
    joined = join_halves(png(4, 1, b"\x01\x02\x03\xff", kind=6), png(4, 1, b"\x09\x09\x09\xff", kind=6), at=0.25)
    _, _, _, pixel, rows = _read(joined)
    assert pixel == 4 and rows[1:] == b"\x01\x02\x03\xff" + b"\x09\x09\x09\xff" * 3


def test_grabs_that_cant_be_joined_say_why():
    with pytest.raises(SplitError, match="differ"):
        join_halves(png(8, 2, b"\x00\x00\x00"), png(4, 2, b"\x00\x00\x00"))
    with pytest.raises(SplitError, match="filter"):
        join_halves(png(8, 2, b"\x00\x00\x00", row_filter=1), png(8, 2, b"\x00\x00\x00"))
    with pytest.raises(SplitError, match="not a PNG"):
        join_halves(b"nope", b"nope")


def test_a_4k_frame_is_joined_quickly():
    a, b = png(3840, 2160, b"\x10\x20\x30"), png(3840, 2160, b"\x30\x20\x10")
    started = time.monotonic()
    join_halves(a, b)
    assert time.monotonic() - started < 3  # on this workspace's slow cores; faster on the server
