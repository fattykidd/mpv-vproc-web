"""Black bars: what counts as the picture, and when a windowboxed one is cropped to fill."""

import pytest

from vproc import bars
from vproc.bars import BarDetector, Box, parse

W, H = 3840, 2160
FULL = Box(0, 0, W, H)
SCOPE = Box(0, 278, W, 1604)  # 2.39:1 letterboxed
PILLAR = Box(480, 0, 2880, H)  # 4:3 pillarboxed


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def detector():
    clock = Clock()
    return BarDetector(W, H, clock=clock), clock


def feed(detector, clock, box, seconds, step=0.25):
    for _ in range(int(seconds / step)):
        clock.now += step
        detector.add(box)


def windowbox(aspect=2.39, inner_width=2880):
    """A picture of this shape inside a centred 4:3 frame."""
    h = round(inner_width / aspect / 2) * 2
    return Box((W - inner_width) // 2, (H - h) // 2, inner_width, h)


def meta(box):
    return {f"lavfi.cropdetect.{k}": str(getattr(box, k)) for k in ("x", "y", "w", "h")}


def test_parse():
    assert parse(meta(SCOPE), W, H) == SCOPE
    assert parse({}, W, H) is None and parse(None, W, H) is None
    assert parse(meta(Box(1800, 1000, 100, 100)), W, H) is None  # a dark frame with a speck lit
    assert parse(meta(Box(0, 0, W + 10, H)), W, H) is None


def test_nothing_is_decided_before_a_full_window():
    d, clock = detector()
    feed(d, clock, windowbox(), bars.WINDOW - 1)
    assert d.picture() is None
    feed(d, clock, windowbox(), 2)
    assert d.picture() == windowbox()


def test_only_a_windowboxed_picture_is_cropped():
    d, _ = detector()
    assert d.crop_for(FULL, None) is None
    assert d.crop_for(SCOPE, None) is None  # letterbox: already as big as it can be on 16:9
    assert d.crop_for(PILLAR, None) is None  # pillarbox: likewise
    assert d.crop_for(windowbox(2.39), None) == windowbox(2.39)
    assert d.crop_for(windowbox(1.78, 2600), None) == windowbox(1.78, 2600)
    # Uneven bars, or an odd shape, are a picture's own darkness, not bars.
    lopsided = Box(300, 520, 2880, 1120)
    assert d.crop_for(lopsided, None) is None
    assert d.crop_for(windowbox(1.55), None) is None


def test_the_picture_is_everything_lit_over_the_window():
    d, clock = detector()
    feed(d, clock, windowbox(), bars.WINDOW + 1)
    # A dark scene lights less of the frame; the picture doesn't shrink with it.
    feed(d, clock, Box(1400, 800, 1000, 500), 10)
    assert d.picture() == windowbox()
    # One frame lighting more of it (the picture was bigger all along) grows it at once.
    feed(d, clock, FULL, 0.25)
    assert d.picture() == FULL
    assert d.crop_for(d.picture(), windowbox()) is None  # so the crop comes off straight away


def test_small_changes_dont_move_the_crop():
    d, _ = detector()
    current = windowbox()
    nudged = Box(current.x - 4, current.y, current.w + 8, current.h)
    assert d.crop_for(nudged, current) == current
    assert d.crop_for(windowbox(1.85), current) == windowbox(1.85)


@pytest.mark.parametrize("box", [SCOPE, windowbox()])
def test_to_mpv(box):
    assert box.to_mpv() == f"{box.w}x{box.h}+{box.x}+{box.y}"
