"""Subtitles in the bars moved into the picture: which rows move, and how far."""

import pytest

from vproc import bars, subtitles
from vproc.bars import SIZES, BarDetector, Box, Framing

W, H = 3840, 2160
SCOPE = Box(0, 278, W, 1604)  # 2.39:1 letterboxed: bars 0-278 and 1882-2160
TEXT_BOTTOM = 2050  # the last row of a subtitle in the bottom bar
TEXT_TOP = 110  # the first row of a sign in the top bar


def rows_on_screen(framing, screen=bars.PLAIN):
    half = screen.area(W, H)[1] / framing.scale(W, H, screen)[1] / 2
    return framing.center * H - half, framing.center * H + half


def filled():
    framing = BarDetector(W, H).enlarged(SCOPE, SIZES["Fill"])
    return bars.dataclasses.replace(framing, center=0.5)


def test_nothing_moves_without_text_or_a_picture():
    assert subtitles.params(filled(), SCOPE, (None, None), W, H) == subtitles.IDENTITY
    assert subtitles.params(None, SCOPE, (None, TEXT_BOTTOM), W, H) == subtitles.IDENTITY
    assert subtitles.params(filled(), None, (None, TEXT_BOTTOM), W, H) == subtitles.IDENTITY


def test_text_already_on_screen_stays_where_it_is():
    as_is = Framing(SCOPE)  # a scope film at its own size: the bars, and the text in them, all in view
    assert subtitles.params(as_is, SCOPE, (TEXT_TOP, TEXT_BOTTOM), W, H) == subtitles.IDENTITY


def test_a_subtitle_off_the_bottom_moves_just_inside_the_picture_on_screen():
    framing = filled()
    first, last = rows_on_screen(framing)
    assert last < TEXT_BOTTOM  # Fill pushes it off the screen
    values = subtitles.params(framing, SCOPE, (None, TEXT_BOTTOM), W, H)
    assert values["sub_b0"] * H == pytest.approx(SCOPE.y + SCOPE.h, abs=1)  # from the picture's edge
    end = values["sub_b1"] * H - values["sub_bd"] * H  # where the band's last row lands
    assert end == pytest.approx(last - subtitles.INSET * (last - first), abs=1)
    assert first < values["sub_b0"] * H - values["sub_bd"] * H  # all of it on screen
    assert values["sub_td"] == 0


def test_a_sign_off_the_top_moves_down_into_the_picture():
    framing = filled()
    first, last = rows_on_screen(framing)
    values = subtitles.params(framing, SCOPE, (TEXT_TOP, None), W, H)
    assert values["sub_t1"] == pytest.approx(SCOPE.y / H, abs=1e-5)
    start = values["sub_t0"] * H + values["sub_td"] * H
    assert start == pytest.approx(first + subtitles.INSET * (last - first), abs=1)
    assert values["sub_bd"] == 0


def test_on_a_scope_screen_subtitles_move_up_onto_it():
    screen = bars.screen_for("2.39:1", "none")
    framing = Framing(SCOPE)  # fitted: the bars fall above and below the screen
    first, last = rows_on_screen(framing, screen)
    values = subtitles.params(framing, SCOPE, (None, TEXT_BOTTOM), W, H, screen)
    assert values["sub_bd"] > 0 and first < values["sub_b1"] * H - values["sub_bd"] * H < last


def test_moving_subtitles_leaves_the_picture_its_full_size():
    d = BarDetector(W, H, clock=lambda: 1000.0)
    d._text_edge["bottom"], d._text_seen["bottom"] = TEXT_BOTTOM, 1000.0  # text seen just now
    kept = d.framing_for(SCOPE, None, False, SIZES["Fill"])
    d.move_subtitles = True
    moved = d.framing_for(SCOPE, None, False, SIZES["Fill"])
    assert moved.scale(W, H)[1] > kept.scale(W, H)[1]  # no shrinking to keep the text
    assert moved.center == 0.5  # nor moving up
