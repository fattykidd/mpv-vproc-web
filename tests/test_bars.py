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


# Subtitles in the bars. dlcap's bands are 10 rows each here (216 bands of a 2160-row frame).
BANDS = 216
SCOPE_TEXT_BOTTOM = (1950, 2050)  # a line of text in the bottom bar (1882 to 2160)
SCOPE_TEXT_TOP = (110, 210)  # and one in the top bar (0 to 278), as a film's signs and captions sometimes are


def report(*text, picture=SCOPE, dim=(), across=(0, 999)):
    """A dlcap report (lit, left, right, bright): the picture lit edge to edge (or from across[0] to
    across[1], per thousand), text (row ranges) lit in white strokes, and dim (row ranges) lit only
    faintly, as a dark picture's edge is."""
    lit, left, right, bright = [], [], [], []
    for i in range(BANDS):
        top = i * 10
        if picture is not None and picture.y <= top and top + 10 <= picture.y + picture.h:
            share, shine, span = 1000, 600, across
        elif any(a <= top < b for a, b in text):
            share, shine, span = 220, 200, (300, 700)
        elif any(a <= top < b for a, b in dim):
            share, shine, span = 300, 0, (0, 999)
        else:
            share, shine, span = 0, 0, (-1, -1)
        lit.append(share)
        bright.append(shine)
        left.append(span[0])
        right.append(span[1])
    return lit, left, right, bright


def watch(d, clock, seconds, box=SCOPE, *text, **kw):
    """Plays seconds of frames: cropdetect's box, and dlcap's report of the picture and any text."""
    for _ in range(int(seconds / 0.25)):
        clock.now += 0.25
        d.add_rows(*report(*text, **kw))
        d.add(box)


def with_subtitles(*text, seconds=1.0, box=SCOPE):
    """A detector that has seen SCOPE for a full window, then text in its bars for a while."""
    d, clock = detector()
    watch(d, clock, bars.WINDOW + 1)
    watch(d, clock, seconds, box, *text)
    return d, clock


def on_screen(d, framing):
    """The first and last rows of the frame on screen."""
    half = H / framing.scale(W, H)[1] / 2
    return framing.center * H - half, framing.center * H + half


def test_dlcap_finds_the_picture_rows_and_text_in_the_bars():
    d, _ = with_subtitles(SCOPE_TEXT_BOTTOM)
    assert d.picture_rows() == (280, 1880)  # whole bands lit right across
    assert d.subtitles() == (None, 2050)
    d, _ = with_subtitles()
    assert d.subtitles() == (None, None)


def test_a_dark_picture_edge_isnt_text():
    d, clock = with_subtitles()
    watch(d, clock, 1, SCOPE, dim=[(1900, 2000)])  # lit, but hardly anything bright
    assert d.subtitles() == (None, None)


def test_subtitles_from_the_start_dont_make_the_picture_taller():
    # Without Reframe every shot the picture is decided over the first window, and subtitles came
    # in it: cropdetect's box took them in, the picture looked taller, and was never enlarged.
    d, clock = detector()
    with_text = Box(0, SCOPE.y, W, SCOPE_TEXT_BOTTOM[1] - SCOPE.y)
    for second in range(int(bars.WINDOW) + 2):
        text = (SCOPE_TEXT_BOTTOM,) if second % 3 else ()
        watch(d, clock, 1, with_text if text else SCOPE, *text)
    assert d.picture() == SCOPE
    assert d.letterboxed(d.picture())
    assert d.framing_for(d.picture(), None, False, USUAL) is not None


def test_a_subtitle_reaching_cropdetect_before_dlcap_doesnt_grow_the_picture():
    # Shot by shot, one frame lit beyond the picture grows it at once. A subtitle cropdetect sees
    # before dlcap has reported it mustn't.
    d, clock = with_subtitles()
    for _ in range(8):
        clock.now += 0.25
        d.add(Box(0, SCOPE.y, W, SCOPE_TEXT_BOTTOM[1] - SCOPE.y))
    assert d.shot() == SCOPE and d.picture() == SCOPE


def test_picture_opening_into_the_bars_still_grows_it_at_once():
    d, clock = with_subtitles()
    clock.now += 0.25
    d.add_rows(*report(picture=FULL))  # an IMAX scene: lit right across, top to bottom
    d.add(FULL)
    assert d.shot() == FULL


def test_text_only_in_the_bottom_bar_moves_the_picture_up_and_costs_no_size():
    d, _ = with_subtitles(SCOPE_TEXT_BOTTOM)
    plain = detector()[0].framing_for(SCOPE, None, False, USUAL)
    framing = d.framing_for(SCOPE, None, False, USUAL)
    assert framing.scale(W, H) == plain.scale(W, H)  # Medium's full size
    first, last = on_screen(d, framing)
    assert first <= SCOPE.y and last >= SCOPE_TEXT_BOTTOM[1]  # picture and subtitles all in view
    assert framing.center > 0.5 and framing.align(W, H) > 0


def test_text_in_both_bars_shrinks_the_picture_just_enough():
    d, _ = with_subtitles(SCOPE_TEXT_TOP, SCOPE_TEXT_BOTTOM)
    framing = d.framing_for(SCOPE, None, False, SIZES["Fill"])
    first, last = on_screen(d, framing)
    assert first <= SCOPE_TEXT_TOP[0] and last >= SCOPE_TEXT_BOTTOM[1]
    assert framing.stretch >= 1 and framing.crop.w <= W
    kept = SCOPE_TEXT_BOTTOM[1] - SCOPE_TEXT_TOP[0] + 2 * bars.TEXT_MARGIN * H
    assert framing.scale(W, H)[1] == pytest.approx(H / kept, abs=0.01)  # as big as still fits them: 1.09


def test_subtitles_are_kept_in_view_for_a_while_after_the_last():
    d, clock = with_subtitles(SCOPE_TEXT_BOTTOM)
    clock.now += bars.TEXT_HOLD - 1
    assert d.subtitles() == (None, 2050)
    clock.now += 2
    assert d.subtitles() == (None, None)
    assert d.framing_for(SCOPE, None, False, USUAL).center == 0.5


def test_a_picture_without_subtitles_stays_centred():
    d, _ = detector()
    framing = d.framing_for(SCOPE, None, False, USUAL)
    assert framing.center == 0.5 and framing.align(W, H) == 0


def test_align_puts_the_centre_row_in_the_middle_of_the_screen():
    framing = Framing(Box(0, 278, 3534, 1604), 1.05, center=0.55)
    zoom = framing.scale(W, H)[1]
    top = H * (1 - zoom) * (1 + framing.align(W, H)) / 2  # where mpv puts the picture's top
    middle_row = (H / 2 - top) / zoom
    assert middle_row == pytest.approx(0.55 * H, abs=1)


def test_the_preview_follows_a_moved_picture():
    framing = Framing(Box(128, 120, 3584, 1920), 1.05, center=0.52)
    border = next(e for e in preview_overlay(framing, W, H, "x").split("\n") if "\\3c" in e)
    sy = framing.scale(W, H)[1]
    top = round(0.52 * H - H / sy / 2)
    assert f"m 128 {top} " in border


def test_a_dim_shot_with_dark_edges_isnt_taken_for_side_bars():
    # Shot by shot in SDR, a dim shot whose edges average below cropdetect's line looks boxed in, and
    # the picture would stop being enlarged. dlcap still sees lit pixels out to its edges.
    d, clock = with_subtitles()
    watch(d, clock, bars.SETTLE + 1, Box(300, SCOPE.y + 120, W - 600, SCOPE.h - 240))
    assert d.shot() == SCOPE
    assert d.framing_for(d.shot(), None, False, USUAL) is not None


def test_real_side_bars_still_count():
    d, clock = with_subtitles()
    watch(d, clock, bars.SETTLE + 1, Box(480, SCOPE.y, 2880, SCOPE.h), across=(125, 874))
    assert d.shot().x == 480 and d.shot().w == 2880


def test_a_long_dim_scene_doesnt_forget_where_the_picture_is():
    # Over a minute with no row lit right across, then subtitles that cropdetect takes in.
    d, clock = with_subtitles()
    watch(d, clock, bars.ROWS_MEMORY + 10, SCOPE, picture=None, dim=[(600, 1400)])
    assert d.picture_rows() == (280, 1880)
    tall = Box(0, SCOPE_TEXT_TOP[0], W, SCOPE_TEXT_BOTTOM[1] - SCOPE_TEXT_TOP[0])
    watch(d, clock, 2, tall, SCOPE_TEXT_TOP, SCOPE_TEXT_BOTTOM, picture=None, dim=[(600, 1400)])
    assert d.picture() == SCOPE and d.shot() == SCOPE


# Scope screens and anamorphic lenses.
SCOPE_SCREEN = bars.screen_for("2.39:1", "none")
LENS = bars.screen_for("16:9", "1.33x")


def on_the_screen(framing, picture, screen):
    """The picture's width and height on the screen, as shares of the screen's, after any lens."""
    sx, sy = framing.scale(W, H, screen)
    area_w, area_h = screen.area(W, H)
    return min(picture.w, framing.crop.w) * sx / area_w, picture.h * sy / area_h


def test_the_screen_settings():
    assert bars.screen_for("16:9", "none").plain
    assert bars.screen_for("2.39:1", "none") == bars.Screen(2.39)
    assert LENS.aspect == pytest.approx(2.37, abs=0.01) and LENS.lens == pytest.approx(4 / 3)
    assert bars.screen_for("2.40:1", "1.25x").aspect == pytest.approx(16 / 9 * 1.25)  # the lens decides the shape
    assert SCOPE_SCREEN.area(W, H) == (W, pytest.approx(W / 2.39))  # a band across the output's middle
    top, bottom = SCOPE_SCREEN.bounds()[1::2]
    assert top == pytest.approx((1 - 16 / 9 / 2.39) / 2) and bottom == pytest.approx(1 - top)
    assert LENS.area(W, H) == (W, H) and LENS.bounds() == (0.0, 0.0, 1.0, 1.0)


def test_a_scope_screen_fits_16_9_pictures_into_its_height():
    d = BarDetector(W, H, screen=SCOPE_SCREEN)
    for picture in (FULL, None, PILLAR):
        framing = d.framing_for(picture, None, False, None)
        assert framing.scale(W, H, SCOPE_SCREEN) == (0.7438, 0.7438)  # the whole frame, as tall as the screen
        assert framing.align(W, H, SCOPE_SCREEN) == 0.0


def test_a_scope_screen_shows_a_scope_film_as_it_is():
    d = BarDetector(W, H, screen=SCOPE_SCREEN)
    film = letterbox(2.39)
    framing = d.framing_for(film, None, False, None)
    assert on_the_screen(framing, film, SCOPE_SCREEN) == (pytest.approx(1.0, abs=0.003), pytest.approx(1.0, abs=0.003))
    wider = letterbox(2.76)
    assert on_the_screen(d.framing_for(wider, None, False, None), wider, SCOPE_SCREEN)[1] < 0.9  # bars of its own
    big = d.framing_for(wider, None, False, SIZES["Fill"])  # enlarged, as a scope film is on 16:9
    assert on_the_screen(big, wider, SCOPE_SCREEN)[1] > 0.95


@pytest.mark.parametrize("picture", [FULL, letterbox(1.85)])
def test_a_scope_screen_widens_16_9_and_1_85_pictures(picture):
    d = BarDetector(W, H, screen=SCOPE_SCREEN)
    assert d.narrower(picture) and not d.narrower(letterbox(2.39)) and not d.narrower(PILLAR)  # 4:3: too far
    framing = d.framing_for(picture, None, False, None, widen=(1.0, 0.3, 1.15))
    width, height = on_the_screen(framing, picture, SCOPE_SCREEN)
    assert width == pytest.approx(1.0, abs=0.003) and height == pytest.approx(1.0, abs=0.003)
    assert framing.squeeze < 1 and framing.bend == (0.3, 1.15)


def test_a_lens_gets_a_scope_film_stretched_taller_and_everything_else_narrower():
    d = BarDetector(W, H, screen=LENS)
    film = letterbox(2.37)
    sx, sy = d.framing_for(film, None, False, None).scale(W, H, LENS)
    assert (sx, sy) == (1.0, pytest.approx(4 / 3, abs=0.002))  # the lens widens it back to its shape
    assert d.framing_for(FULL, None, False, None).scale(W, H, LENS) == (0.75, 1.0)  # 16:9 at its true shape
    widened = d.framing_for(FULL, None, False, None, widen=(1.0, 0.3, 1.15))
    assert widened.scale(W, H, LENS) == (1.0, 1.0)  # fills the lens's width, the NLS shader shaping it


def test_a_scope_screen_shows_the_whole_width_smaller_to_keep_subtitles_in_its_band():
    clock = Clock()
    d = BarDetector(W, H, clock=clock, screen=SCOPE_SCREEN)
    watch(d, clock, bars.WINDOW + 1)
    watch(d, clock, 1.0, SCOPE, SCOPE_TEXT_BOTTOM)
    framing = d.framing_for(SCOPE, None, False, None)
    sy = framing.scale(W, H, SCOPE_SCREEN)[1]
    half = SCOPE_SCREEN.area(W, H)[1] / sy / 2
    first, last = framing.center * H - half, framing.center * H + half
    assert first <= SCOPE.y and last >= SCOPE_TEXT_BOTTOM[1]  # the film and its subtitles both on the screen
    assert sy < 1 and framing.scale(W, H, SCOPE_SCREEN)[0] == sy  # smaller, at its true shape


def test_the_preview_frames_what_lands_on_a_scope_screen():
    d = BarDetector(W, H, screen=SCOPE_SCREEN)
    framing = d.framing_for(FULL, None, False, None)
    border = next(e for e in preview_overlay(framing, W, H, "x", SCOPE_SCREEN).split("\n") if "\\3c" in e)
    assert f"m 0 0 l {W} 0 l {W} {H} l 0 {H}" in border  # the whole frame is on the screen
