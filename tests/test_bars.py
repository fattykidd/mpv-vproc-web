"""Black bars: what counts as the picture, and when a windowboxed one is cropped to fill."""

import pytest

from vproc import bars
from vproc.bars import SIZES, BarDetector, Box, Enlarge, Framing, describe_size, nearest_size, parse, preview_overlay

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


def feed(detector, clock, box, seconds, step=0.25, dark=False):
    for _ in range(int(seconds / step)):
        clock.now += step
        detector.add(box, dark)


def windowbox(aspect=2.39, inner_width=2880):
    """A picture of this shape inside a centred 4:3 frame."""
    h = round(inner_width / aspect / 2) * 2
    return Box((W - inner_width) // 2, (H - h) // 2, inner_width, h)


def crop(d, picture, current):
    """The crop for a windowboxed-filling setup (no enlarging), or None for the whole frame."""
    framing = d.framing_for(picture, Framing(current) if current else None, True, None)
    return framing.crop if framing else None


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
    assert crop(d, FULL, None) is None
    assert crop(d, SCOPE, None) is None  # letterbox: already as big as it can be on 16:9
    assert crop(d, PILLAR, None) is None  # pillarbox: likewise
    assert crop(d, windowbox(2.39), None) == windowbox(2.39)
    assert crop(d, windowbox(1.78, 2600), None) == windowbox(1.78, 2600)
    # Uneven bars, or an odd shape, are a picture's own darkness, not bars.
    lopsided = Box(300, 520, 2880, 1120)
    assert crop(d, lopsided, None) is None
    assert crop(d, windowbox(1.55), None) is None


def test_the_picture_is_everything_lit_over_the_window():
    d, clock = detector()
    feed(d, clock, windowbox(), bars.WINDOW + 1)
    # A dark scene lights less of the frame; the picture doesn't shrink with it.
    feed(d, clock, Box(1400, 800, 1000, 500), 10)
    assert d.picture() == windowbox()
    # One frame lighting more of it (the picture was bigger all along) grows it at once.
    feed(d, clock, FULL, 0.25)
    assert d.picture() == FULL
    assert crop(d, d.picture(), windowbox()) is None  # so the crop comes off straight away


def test_small_changes_dont_move_the_crop():
    d, _ = detector()
    current = windowbox()
    nudged = Box(current.x - 4, current.y, current.w + 8, current.h)
    assert crop(d, nudged, current) == current
    assert crop(d, windowbox(1.85), current) == windowbox(1.85)


def test_a_shot_is_decided_after_it_settles():
    d, clock = detector()
    feed(d, clock, windowbox(), bars.SETTLE - 0.5)
    assert d.shot() is None
    feed(d, clock, windowbox(), 1)
    assert d.shot() == windowbox()


def test_a_smaller_shot_takes_over_once_it_holds():
    d, clock = detector()
    feed(d, clock, FULL, 3)
    feed(d, clock, windowbox(), bars.SETTLE - 0.5)
    assert d.shot() == FULL  # not yet: this could be a dark frame
    feed(d, clock, windowbox(), 1)
    assert d.shot() == windowbox()


def test_dark_frames_dont_shrink_the_shot():
    d, clock = detector()
    feed(d, clock, windowbox(), 3)
    # A dark scene lights a different, smaller part of the frame every moment.
    for size in (1000, 1400, 1200, 1600, 1100, 1500, 1300, 1700, 1000, 1400):
        feed(d, clock, Box((W - size) // 2, 700, size, 600), 0.25)
    assert d.shot() == windowbox()


def test_a_bigger_shot_is_shown_at_once():
    d, clock = detector()
    feed(d, clock, windowbox(2.39), 3)
    feed(d, clock, windowbox(1.78, 2600), 0.25)  # taller: lit beyond the current picture
    assert d.shot() == windowbox(2.39).union(windowbox(1.78, 2600))
    assert crop(d, d.shot(), windowbox(2.39)) != windowbox(2.39)  # the crop opens straight away
    feed(d, clock, windowbox(1.78, 2600), bars.SETTLE + 0.5)
    assert d.shot() == windowbox(1.78, 2600)


def test_shots_dont_wait_for_the_long_window():
    d, clock = detector()
    feed(d, clock, windowbox(), 2)
    assert d.picture() is None and d.shot() == windowbox()


USUAL = Enlarge(cut=0.08, stretch=0.05)


def letterbox(aspect):
    h = round(W / aspect / 2) * 2
    return Box(0, (H - h) // 2, W, h)


def shown(d, framing):
    """The shape it's shown at on a 16:9 screen, and how much of the screen's height it fills."""
    aspect = framing.crop.w / framing.crop.h / framing.stretch
    return aspect, min(1.0, (W / H) / aspect)


def test_letterboxes_are_enlarged_only_when_asked():
    d, _ = detector()
    assert d.framing_for(SCOPE, None, True, None) is None
    assert d.framing_for(SCOPE, None, False, USUAL) is not None
    assert d.framing_for(PILLAR, None, True, USUAL) is None  # only bars above and below
    assert d.framing_for(Box(0, 300, W, 1500), None, True, USUAL) is None  # uneven: a dark picture, not bars


def test_a_2_to_1_picture_fills_the_screen_within_the_limits():
    d, _ = detector()
    framing = d.framing_for(letterbox(2.0), None, False, USUAL)
    assert shown(d, framing)[1] == pytest.approx(1, abs=0.005)
    assert 1 - framing.crop.w / W <= 0.08 + 0.001 and framing.stretch <= 1.05
    assert framing.crop.x == (W - framing.crop.w) // 2 and framing.crop.x % 2 == 0  # centred, 4:2:2 aligned


def test_a_scope_film_is_enlarged_as_far_as_the_limits_go():
    d, _ = detector()
    framing = d.framing_for(SCOPE, None, False, USUAL)
    assert framing.stretch == 1.05 and 1 - framing.crop.w / W == pytest.approx(0.08, abs=0.001)
    height = shown(d, framing)[1]
    assert 0.84 < height < 0.86  # bigger than 0.74, with thinner bars


def test_limits_of_zero_stretch_or_cut_use_only_the_other():
    d, _ = detector()
    cut_only = d.framing_for(letterbox(1.85), None, False, Enlarge(cut=0.1, stretch=0))
    assert cut_only.stretch == 1 and shown(d, cut_only)[1] == pytest.approx(1, abs=0.005)
    stretch_only = d.framing_for(letterbox(1.85), None, False, Enlarge(cut=0, stretch=0.1))
    assert stretch_only.crop.w == W and shown(d, stretch_only)[1] == pytest.approx(1, abs=0.005)


def test_a_windowboxed_scope_picture_is_filled_then_enlarged():
    d, _ = detector()
    framing = d.framing_for(windowbox(2.39), None, True, USUAL)
    assert framing.crop.y == windowbox(2.39).y and framing.crop.w < windowbox(2.39).w and framing.stretch == 1.05


def test_framing_scales_the_frame_to_fill():
    d, _ = detector()
    assert d.framing_for(windowbox(2.39), None, True, None).scale(W, H) == (1.3333, 1.3333)
    assert Framing(Box(0, 120, 3584, 1920), 1.05).scale(W, H) == (1.0714, 1.125)
    assert Framing(SCOPE).scale(W, H) == (1.0, 1.0)  # a letterbox not enlarged keeps its size


@pytest.mark.parametrize("box", [SCOPE, windowbox()])
def test_to_mpv(box):
    assert box.to_mpv() == f"{box.w}x{box.h}+{box.x}+{box.y}"


def test_picture_sizes_go_from_off_to_fill_in_order():
    most = [SIZES[name].most if SIZES[name] else 1.0 for name in SIZES]
    assert most == sorted(most) and list(SIZES)[0] == "Off" and list(SIZES)[-1] == "Fill"
    d, _ = detector()
    assert shown(d, d.enlarged(SCOPE, SIZES["Fill"]))[1] == pytest.approx(1, abs=0.005)  # Fill fills a scope film


def test_the_settings_show_as_the_nearest_size():
    assert nearest_size(None) == "Off"
    assert nearest_size(Enlarge(cut=0.08, stretch=0.05)) == "Medium"
    assert nearest_size(Enlarge(cut=0.2, stretch=0.1)) == "Fill"
    assert describe_size("Large") == "Picture size: Large  ▮▮▮▯  up to 12 % off the sides · 6 % taller"


def test_the_preview_borders_what_a_size_keeps():
    framing = Framing(Box(128, 120, 3584, 1920), 1.05)  # Medium on a 2:1 picture
    events = preview_overlay(framing, W, H, "Picture size: Medium").split("\n")
    # What goes is darkened: the sides, and the bars above and below. The border is the picture that stays.
    assert len(events) == 4 + 2
    border = next(e for e in events if "\\3c" in e)
    assert "m 128 120 l 3712 120 l 3712 2040 l 128 2040" in border
    assert events[-1].endswith("Picture size: Medium")


def test_a_long_dark_scene_cant_shrink_the_picture():
    # A 2.39 film; then a night scene (It Chapter Two's house) whose dark edges read as bars on
    # every side, for longer than the window. Before, the picture shrank to 2.17 windowboxed.
    d, clock = detector()
    feed(d, clock, SCOPE, bars.WINDOW + 1)
    assert d.picture() == SCOPE
    night = Box(320, SCOPE.y + 40, W - 640, SCOPE.h - 80)
    feed(d, clock, night, bars.WINDOW * 3, dark=True)
    assert d.picture() == SCOPE


def test_dark_frames_still_show_a_bigger_picture():
    d, clock = detector()
    feed(d, clock, SCOPE, bars.WINDOW + 1)
    feed(d, clock, FULL, 1, dark=True)  # dim, but lit right to the top and bottom
    assert d.picture() == FULL


def test_a_bright_scene_can_shrink_the_picture():
    d, clock = detector()
    feed(d, clock, FULL, bars.WINDOW + 1)
    feed(d, clock, SCOPE, bars.WINDOW + 1)  # an ad break gives way to a letterboxed film
    assert d.picture() == SCOPE


def test_shot_by_shot_ignores_dark_frames_for_a_smaller_picture():
    d, clock = detector()
    feed(d, clock, FULL, 3)
    feed(d, clock, windowbox(), bars.SETTLE * 4, dark=True)
    assert d.shot() == FULL  # a long dark shot doesn't zoom in
    feed(d, clock, windowbox(), bars.SETTLE + 0.5)  # the same shape, bright: a real windowboxed shot
    assert d.shot() == windowbox()


def test_shot_by_shot_doesnt_start_from_a_dark_frame():
    d, clock = detector()
    feed(d, clock, windowbox(), 3, dark=True)
    assert d.shot() is None
