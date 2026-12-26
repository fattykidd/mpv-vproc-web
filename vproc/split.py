"""Freeze & split: one frame, without tone mapping on the left and with it on the right.

vproc grabs the frame twice as mpv renders it for the display (a "window" screenshot), once
each way, and joins the two halves here into one picture, shown in place of the source until
the comparison ends. The image has no image library, so this reads and writes PNG itself: mpv
is asked for its screenshots unfiltered (PNG filter 0), so each row is plain pixels and the
halves are joined by slicing rows, quickly even at 4K.
"""

from __future__ import annotations

import struct
import zlib

SIGNATURE = b"\x89PNG\r\n\x1a\n"
CHANNELS = {2: 3, 6: 4}  # PNG colour types this reads: RGB and RGBA


class SplitError(ValueError):
    pass


def _read(png: bytes) -> tuple[int, int, int, int, bytes]:
    """(width, height, bit depth, bytes per pixel, rows with their filter bytes) of an unfiltered PNG."""
    if not png.startswith(SIGNATURE):
        raise SplitError("not a PNG")
    pos, header, data = len(SIGNATURE), None, bytearray()
    while pos + 8 <= len(png):
        length, kind = struct.unpack(">I4s", png[pos:pos + 8])
        body = png[pos + 8:pos + 8 + length]
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            data += body
        elif kind == b"IEND":
            break
        pos += 12 + length
    if header is None:
        raise SplitError("a PNG without a header")
    width, height, depth, colour, _, _, interlace = header
    if colour not in CHANNELS or depth not in (8, 16) or interlace:
        raise SplitError(f"a PNG this can't join (colour type {colour}, {depth}-bit, interlace {interlace})")
    pixel = CHANNELS[colour] * depth // 8
    rows = zlib.decompress(bytes(data))
    if len(rows) != height * (1 + width * pixel):
        raise SplitError("a PNG whose size doesn't match its header")
    return width, height, depth, pixel, rows


def join_halves(left: bytes, right: bytes, at: float = 0.5) -> bytes:
    """One PNG: `left`'s picture up to `at` of the width, `right`'s after it. Both must be the same
    size and kind, and unfiltered."""
    lw, lh, ld, lp, lrows = _read(left)
    rw, rh, rd, rp, rrows = _read(right)
    if (lw, lh, ld, lp) != (rw, rh, rd, rp):
        raise SplitError("the two grabs differ in size or kind")
    stride = 1 + lw * lp
    cut = 1 + round(min(1.0, max(0.0, at)) * lw) * lp
    joined = bytearray(len(lrows))
    for start in range(0, len(lrows), stride):
        if lrows[start] or rrows[start]:
            raise SplitError("a filtered PNG: mpv's screenshot-png-filter must be 0")
        joined[start:start + cut] = lrows[start:start + cut]
        joined[start + cut:start + stride] = rrows[start + cut:start + stride]
    colour = 6 if lp * 8 // ld == 4 else 2
    header = struct.pack(">IIBBBBB", lw, lh, ld, colour, 0, 0, 0)

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    # Level 1: it's read back once, straight away, so speed matters more than size.
    return SIGNATURE + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(joined), 1)) + chunk(b"IEND", b"")
