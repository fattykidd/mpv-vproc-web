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


BOTTOM = {"top": None, "bottom": (1950, TEXT_BOTTOM)}  # a line of subtitle in the bottom bar
TOP = {"top": (210, TEXT_TOP), "bottom": None}  # a sign in the top bar


def test_nothing_moves_without_text_or_a_picture():
    assert subtitles.moves(filled(), SCOPE, {"top": None, "bottom": None}, W, H) == subtitles.NONE
    assert subtitles.moves(None, SCOPE, BOTTOM, W, H) == subtitles.NONE
    assert subtitles.moves(filled(), None, BOTTOM, W, H) == subtitles.NONE


def test_text_already_on_screen_stays_where_it_is():
    as_is = Framing(SCOPE)  # a scope film at its own size: the bars, and the text in them, all in view
    assert subtitles.moves(as_is, SCOPE, BOTTOM | {"top": TOP["top"]}, W, H) == subtitles.NONE


def test_a_subtitle_off_the_bottom_moves_just_inside_the_picture_on_screen():
    framing = filled()
    first, last = rows_on_screen(framing)
    assert last < TEXT_BOTTOM  # Fill pushes it off the screen
    start, end, shift = subtitles.moves(framing, SCOPE, BOTTOM, W, H)["bottom"]
    margin = round(bars.TEXT_MARGIN * H)
    assert (start, end) == (1950 - margin, TEXT_BOTTOM + margin)  # the text's rows, a little either side
    assert end - shift == pytest.approx(last - subtitles.INSET * (last - first), abs=1)  # lands just inside
    assert first < start - shift  # all of it on screen
    assert subtitles.moves(framing, SCOPE, BOTTOM, W, H)["top"] == [0, 0, 0]


def test_a_sign_off_the_top_moves_down_into_the_picture():
    framing = filled()
    first, last = rows_on_screen(framing)
    start, end, shift = subtitles.moves(framing, SCOPE, TOP, W, H)["top"]
    assert end == 210 + round(bars.TEXT_MARGIN * H)
    assert start + shift == pytest.approx(first + subtitles.INSET * (last - first), abs=1)
    assert subtitles.moves(framing, SCOPE, TOP, W, H)["bottom"] == [0, 0, 0]


def test_on_a_scope_screen_subtitles_move_up_onto_it():
    screen = bars.screen_for("2.39:1", "none")
    framing = Framing(SCOPE)  # fitted: the bars fall above and below the screen
    first, last = rows_on_screen(framing, screen)
    _, end, shift = subtitles.moves(framing, SCOPE, BOTTOM, W, H, screen)["bottom"]
    assert shift > 0 and first < end - shift < last


def test_a_band_never_reaches_into_the_picture():
    close = {"top": None, "bottom": (SCOPE.y + SCOPE.h + 4, TEXT_BOTTOM)}
    assert subtitles.moves(filled(), SCOPE, close, W, H)["bottom"][0] == SCOPE.y + SCOPE.h


BANDS = 216  # dlcap's bands, 10 rows each at 2160 lines


def report(text_rows=(), line_rows=(), picture=SCOPE):
    """A dlcap report: the picture lit right across, text in strokes, and a player's progress line."""
    lit, left, right, bright = [], [], [], []
    for i in range(BANDS):
        top = i * 10

        def inside(rows, top=top):
            return any(a <= top < b for a, b in rows)

        if picture.y <= top and top + 10 <= picture.y + picture.h or inside(line_rows):
            lit.append(1000), left.append(0), right.append(999), bright.append(500)
        elif inside(text_rows):
            lit.append(120), left.append(300), right.append(700), bright.append(120)
        else:
            lit.append(0), left.append(-1), right.append(-1), bright.append(0)
    return lit, left, right, bright


def watched(*reports, seconds=2.0):
    clock = Clock()
    d = BarDetector(W, H, clock=clock)
    for _ in range(int(seconds / 0.25)):
        clock.now += 0.25
        for r in reports:
            d.add_rows(*r)
        d.add(SCOPE)
    return d, clock


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_text_in_a_bar_is_moved_by_the_rows_it_takes_up():
    d, _ = watched(report(text_rows=[(1950, 2050)]))
    assert d.moving_text() == {"top": None, "bottom": (1950, 2050)}


def test_a_second_line_reaching_over_the_picture_stays_and_is_kept_in_view():
    d, _ = watched(report(text_rows=[(1880, 2050)]))  # from the picture's very edge
    assert d.moving_text()["bottom"] is None
    d.move_subtitles = True
    framing = d.framing_for(SCOPE, None, False, SIZES["Fill"])
    assert rows_on_screen(framing)[1] >= 2050  # kept on screen the old way, in order


def test_the_players_own_display_isnt_taken_for_subtitles():
    d, _ = watched(report(text_rows=[(1950, 2050), (40, 120)], line_rows=[(2100, 2110)]))
    assert d.moving_text() == {"top": None, "bottom": None} and d.subtitles() == (None, None)
    assert d.picture_rows() == (280, 1880)  # its progress line isn't picture either


def test_moving_subtitles_leaves_the_picture_its_full_size():
    d, _ = watched(report(text_rows=[(1950, 2050)]))
    kept = d.framing_for(SCOPE, None, False, SIZES["Fill"])
    d.move_subtitles = True
    moved = d.framing_for(SCOPE, None, False, SIZES["Fill"])
    assert moved.scale(W, H)[1] > kept.scale(W, H)[1]  # no shrinking to keep the text
    assert moved.center == 0.5  # nor moving up


def test_text_is_forgotten_for_moving_after_a_while():
    d, clock = watched(report(text_rows=[(1950, 2050)]))
    clock.now += bars.MOVE_MEMORY + 1
    d.add_rows(*report())
    assert d.moving_text()["bottom"] is None


def test_a_subtitle_dlcap_found_over_the_picture_is_kept_in_view_for_a_while():
    d, clock = watched(report(text_rows=[(1950, 2050)]))
    d.add_rows(*report(text_rows=[(1950, 2050)]), held=["bottom"])  # its first line over the picture
    assert d.moving_text()["bottom"] is None
    d.move_subtitles = True
    assert rows_on_screen(d.framing_for(SCOPE, None, False, SIZES["Fill"]))[1] >= 2050  # both lines in view
    clock.now += bars.TEXT_HOLD + 1
    d.add_rows(*report(text_rows=[(1950, 2050)]))
    assert d.moving_text()["bottom"] == (1950, 2050)  # one-line subtitles move again
