"""Test patterns, shown through the same processing as a source.

Each pattern is drawn as a 16-bit PNG at the output size and played by mpv in place of
the capture stream, tagged as SDR BT.709 / BT.1886 video. So a pattern looks exactly as
the same pattern from a test disc would through vproc: the display, its gamma and the
Picture and Simple controls all show in it. Levels are given in percent of the video
range (0 % = black, 100 % = white); values below black or above white don't survive to
an RGB output, so the patterns don't use them.

The PNGs are written once per size to the run directory and reused.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

Colour = tuple[float, float, float]  # percent of the video range, per R, G, B
Box = tuple[float, float, float, float, Colour]  # left, top, right, bottom (fractions of the frame), colour

# How mpv should read the PNGs: as SDR video, so they're processed like a source.
FILTER = "format=primaries=bt.709:gamma=bt.1886"

# Per-file options for showing one. mpv runs untimed for the live capture stream, and an
# untimed still image ends as soon as it's shown, leaving mpv idle on a black screen; so a
# pattern is timed, and held open on its one frame until something replaces it.
LOAD_OPTIONS = {"vf": FILTER, "untimed": "no", "keep-open": "always", "image-display-duration": "inf",
                "video-crop": ""}
# The pattern generator's HDR10 patches: read as PQ in BT.2020, so they're tone-mapped like an HDR source.
HDR_FILTER = "format=primaries=bt.2020:gamma=pq"
HDR_LOAD_OPTIONS = {**LOAD_OPTIONS, "vf": HDR_FILTER}


@dataclass(frozen=True)
class Pattern:
    name: str
    label: str
    hint: str  # what to look for; also shown on screen
    background: Colour
    boxes: tuple[Box, ...]


def _grey(percent: float) -> Colour:
    return (percent, percent, percent)


def _row_of_patches(levels: tuple[float, ...], top: float, bottom: float, left: float = 0.1,
                    right: float = 0.9) -> tuple[Box, ...]:
    """Equal patches side by side, with gaps between them."""
    width = (right - left) / len(levels)
    return tuple((left + i * width + width * 0.1, top, left + (i + 1) * width - width * 0.1, bottom, _grey(level))
                 for i, level in enumerate(levels))


_BLACK_LEVELS = (1.0, 2.0, 3.0, 4.0, 6.0, 10.0)
_WHITE_LEVELS = (90.0, 92.0, 94.0, 96.0, 98.0, 99.0)
_RAMP_STEPS = 21
_BARS: tuple[Colour, ...] = (
    (75, 75, 75), (75, 75, 0), (0, 75, 75), (0, 75, 0), (75, 0, 75), (75, 0, 0), (0, 0, 75),
)

PATTERNS: tuple[Pattern, ...] = (
    Pattern("black", "Black level",
            "Patches at 1, 2, 3, 4, 6 and 10 % above black. 2 % should be just visible and 1 % barely: "
            "if 2 % is lost, open the shadows (projector brightness, or Shadows left); if 1 % stands out "
            "clearly, black is raised.",
            _grey(0), _row_of_patches(_BLACK_LEVELS, 0.4, 0.6)),
    Pattern("white", "White level",
            "Patches at 90 to 99 % on 100 % white. Each should be distinguishable from the white around "
            "it; if the top ones vanish, the display is clipping (lower its contrast setting).",
            _grey(100), _row_of_patches(_WHITE_LEVELS, 0.4, 0.6)),
    Pattern("ramp", "Grey ramp",
            "Black to white in 5 % steps. Each step should be distinct, evenly spaced in brightness and "
            "free of colour tint.",
            _grey(0), tuple((i / _RAMP_STEPS, 0.3, (i + 1) / _RAMP_STEPS, 0.7, _grey(100 * i / (_RAMP_STEPS - 1)))
                            for i in range(_RAMP_STEPS))),
    Pattern("bars", "Colour bars",
            "75 % bars: grey, yellow, cyan, green, magenta, red, blue. Each should look clean and "
            "saturated, without one colour overpowering the rest.",
            _grey(0), tuple((i / len(_BARS), 0, (i + 1) / len(_BARS), 1, colour) for i, colour in enumerate(_BARS))),
    Pattern("white-field", "Full white",
            "100 % white over the whole screen: measure your screen's peak brightness here with a meter, "
            "then enter it as Screen peak in System settings.",
            _grey(100), ()),
)
BY_NAME = {p.name: p for p in PATTERNS}


def _sample(percent: float) -> int:
    """A level as a full-range 16-bit sample."""
    return round(max(0.0, min(100.0, percent)) / 100 * 65535)


def render(pattern: Pattern, width: int, height: int) -> bytes:
    """The pattern as a 16-bit RGB PNG."""
    def pixel(colour: Colour) -> bytes:
        return struct.pack(">HHH", *(_sample(c) for c in colour))

    def columns(fraction: float) -> int:
        return min(width, max(0, round(fraction * width)))

    def rows(fraction: float) -> int:
        return min(height, max(0, round(fraction * height)))

    # Rows only change at a box's top or bottom edge, so each band between edges is one row repeated.
    edges = sorted({0, height, *(rows(b[1]) for b in pattern.boxes), *(rows(b[3]) for b in pattern.boxes)})
    background = pixel(pattern.background)
    raw = bytearray()
    for top, bottom in pairwise(edges):
        row = bytearray(background * width)
        for left, box_top, right, box_bottom, colour in pattern.boxes:
            if rows(box_top) <= top and bottom <= rows(box_bottom):
                x0, x1 = columns(left), columns(right)
                row[x0 * 6:x1 * 6] = pixel(colour) * (x1 - x0)
        raw += (b"\x00" + row) * (bottom - top)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, height, 16, 2, 0, 0, 0)  # 16-bit RGB
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
            + chunk(b"IEND", b""))


def pattern_file(name: str, width: int, height: int, directory: Path) -> Path:
    """The pattern's PNG at this size, written on first use."""
    pattern = BY_NAME[name]
    path = directory / "patterns" / f"{name}-{width}x{height}.png"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(render(pattern, width, height))
        tmp.replace(path)
    return path


def patch_file(colour: Colour, background: Colour, window: tuple[float, float, float, float], width: int,
               height: int, directory: Path, number: int) -> Path:
    """A pattern generator's patch (colours 0 to 1, window as left, top, width, height) as a PNG at
    this size. Each gets its own name, so mpv never reads one while the next is written; the one
    before last is removed."""
    left, top, box_width, box_height = window
    pattern = Pattern(f"patch-{number}", "", "", tuple(c * 100 for c in background),
                      ((left, top, left + box_width, top + box_height, tuple(c * 100 for c in colour)),))
    folder = directory / "patches"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"patch-{number}.png"
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(render(pattern, width, height))
    tmp.replace(path)
    (folder / f"patch-{number - 2}.png").unlink(missing_ok=True)
    return path
