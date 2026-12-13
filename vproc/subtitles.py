"""Subtitles in the bars: kept in view by the framing, or moved into the picture.

Some players put subtitles (and a film's own signs and captions) in the black bars, where an
enlarged picture pushes them off the screen. With "keep", the framing keeps them in view (see
bars.py): the picture moves up or down, or is enlarged less. With "move", the picture keeps its
full size, and dlcap copies the text out of the bar onto the edge of the picture that's on screen,
a little inside it, with the letters' dark outline (see capture/src/subs.hpp). It has to be dlcap:
mpv only ever reads the part of a frame that's on screen, so text pushed off it is gone by then.

dlcap reports the rows text has been seen in, in each bar; the band moved is from the picture's
edge to the outermost of those rows. It moves only as far as it has to: a band already on screen
stays where it is.
"""

from __future__ import annotations

from .bars import PLAIN, TEXT_MARGIN, Box, Framing, Screen

MODES = ("keep", "move")
INSET = 0.03  # how far inside the picture's shown edge moved text ends, as a share of the rows on screen
NONE = {"bottom": [0, 0, 0], "top": [0, 0, 0]}  # nothing moved


def moving(mode: str) -> bool:
    return mode == "move"


def moves(framing: Framing | None, picture: Box | None, text: tuple[int | None, int | None],
          width: int, height: int, screen: Screen = PLAIN,
          rows: tuple[int, int] | None = None) -> dict[str, list[int]]:
    """dlcap's moves, in the frame's rows: for each bar, [first row, row after the last, how far]
    (the bottom band up, the top band down; 0: it stays).

    `text` is the outermost rows text has been seen in, above and below the picture (None: none), and
    `rows` the rows dlcap sees lit right across: a band starts beyond both them and the picture, so
    none of the picture's own edge is ever moved with the text.
    """
    values = {"bottom": [0, 0, 0], "top": [0, 0, 0]}
    if framing is None or picture is None or width <= 0 or height <= 0:
        return values
    zoom = framing.scale(width, height, screen)[1]
    half = screen.area(width, height)[1] / zoom / 2  # half the rows on screen
    first, last = framing.center * height - half, framing.center * height + half
    inset, margin = INSET * 2 * half, TEXT_MARGIN * height
    top_text, bottom_text = text

    if bottom_text is not None:
        start = max(picture.y + picture.h, rows[1] if rows else 0)
        end = min(float(height), bottom_text + margin)
        if end > last and end > start:
            shift = min(end - (last - inset), end - first - inset)  # never above the screen's top
            if round(shift) > 0:
                values["bottom"] = [round(start), round(end), round(shift)]
    if top_text is not None:
        start = max(0.0, top_text - margin)
        end = float(min(picture.y, rows[0] if rows else height))
        if start < first and end > start:
            shift = min((first + inset) - start, last - inset - start)
            if round(shift) > 0:
                values["top"] = [round(start), round(end), round(shift)]
    return values
