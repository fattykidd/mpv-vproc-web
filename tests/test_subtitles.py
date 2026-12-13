"""Subtitles in the bars moved into the picture: which rows dlcap moves, and how far."""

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
    assert subtitles.moves(filled(), SCOPE, (None, None), W, H) == subtitles.NONE
    assert subtitles.moves(None, SCOPE, (None, TEXT_BOTTOM), W, H) == subtitles.NONE
    assert subtitles.moves(filled(), None, (None, TEXT_BOTTOM), W, H) == subtitles.NONE


def test_text_already_on_screen_stays_where_it_is():
    as_is = Framing(SCOPE)  # a scope film at its own size: the bars, and the text in them, all in view
    assert subtitles.moves(as_is, SCOPE, (TEXT_TOP, TEXT_BOTTOM), W, H) == subtitles.NONE


def test_a_subtitle_off_the_bottom_moves_just_inside_the_picture_on_screen():
    framing = filled()
    first, last = rows_on_screen(framing)
    assert last < TEXT_BOTTOM  # Fill pushes it off the screen
    start, end, shift = subtitles.moves(framing, SCOPE, (None, TEXT_BOTTOM), W, H)["bottom"]
    assert start == SCOPE.y + SCOPE.h and end == TEXT_BOTTOM + round(bars.TEXT_MARGIN * H)  # the bar's text
    assert end - shift == pytest.approx(last - subtitles.INSET * (last - first), abs=1)  # lands just inside
    assert first < start - shift  # all of it on screen
    assert subtitles.moves(framing, SCOPE, (None, TEXT_BOTTOM), W, H)["top"] == [0, 0, 0]


def test_a_sign_off_the_top_moves_down_into_the_picture():
    framing = filled()
    first, last = rows_on_screen(framing)
    start, end, shift = subtitles.moves(framing, SCOPE, (TEXT_TOP, None), W, H)["top"]
    assert end == SCOPE.y
    assert start + shift == pytest.approx(first + subtitles.INSET * (last - first), abs=1)
    assert subtitles.moves(framing, SCOPE, (TEXT_TOP, None), W, H)["bottom"] == [0, 0, 0]


def test_on_a_scope_screen_subtitles_move_up_onto_it():
    screen = bars.screen_for("2.39:1", "none")
    framing = Framing(SCOPE)  # fitted: the bars fall above and below the screen
    first, last = rows_on_screen(framing, screen)
    _, end, shift = subtitles.moves(framing, SCOPE, (None, TEXT_BOTTOM), W, H, screen)["bottom"]
    assert shift > 0 and first < end - shift < last


def test_a_band_never_takes_in_the_pictures_own_edge():
    rows = (SCOPE.y - 4, SCOPE.y + SCOPE.h + 6)  # dlcap's bands lit right across reach a little further
    moved = subtitles.moves(filled(), SCOPE, (TEXT_TOP, TEXT_BOTTOM), W, H, rows=rows)
    assert moved["bottom"][0] == rows[1] and moved["top"][1] == rows[0]


def test_moving_subtitles_leaves_the_picture_its_full_size():
    d = BarDetector(W, H, clock=lambda: 1000.0)
    d._text_edge["bottom"], d._text_seen["bottom"] = TEXT_BOTTOM, 1000.0  # text seen just now
    kept = d.framing_for(SCOPE, None, False, SIZES["Fill"])
    d.move_subtitles = True
    moved = d.framing_for(SCOPE, None, False, SIZES["Fill"])
    assert moved.scale(W, H)[1] > kept.scale(W, H)[1]  # no shrinking to keep the text
    assert moved.center == 0.5  # nor moving up
