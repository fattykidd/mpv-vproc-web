"""Subtitles in the bars: kept in view by the framing, or moved into the picture.

Some players put subtitles (and a film's own signs and captions) in the black bars, where an
enlarged picture pushes them off the screen. With "keep", the framing keeps them in view (see
bars.py): the picture moves up or down, or is enlarged less. With "move", the picture keeps its
full size, and vproc's own shader (shaders/vproc/subs.glsl) copies the text out of the bar onto
the edge of the picture that's on screen, a little inside it, with the letters' dark outline.

dlcap reports the rows text has been seen in, in each bar; the band moved is from the picture's
edge to the outermost of those rows. It moves only as far as it has to: a band already on screen
stays where it is.
"""

from __future__ import annotations

from .bars import PLAIN, TEXT_MARGIN, Box, Framing, Screen
from .settings import SHADER_DIR

SHADER = SHADER_DIR / "vproc" / "subs.glsl"
MODES = ("keep", "move")
INSET = 0.03  # how far inside the picture's shown edge moved text ends, as a share of the rows on screen
IDENTITY = {"sub_b0": 1.0, "sub_b1": 1.0, "sub_bd": 0.0, "sub_t0": 0.0, "sub_t1": 0.0, "sub_td": 0.0}


def needs_shader(mode: str) -> bool:
    return mode == "move"


def params(framing: Framing | None, picture: Box | None, text: tuple[int | None, int | None],
           width: int, height: int, screen: Screen = PLAIN) -> dict[str, float]:
    """The shader's values: which rows of each bar hold text, and how far to move them to be on screen.

    `text` is the outermost rows text has been seen in, above and below the picture (None: none).
    """
    values = dict(IDENTITY)
    if framing is None or picture is None or width <= 0 or height <= 0:
        return values
    zoom = framing.scale(width, height, screen)[1]
    half = screen.area(width, height)[1] / zoom / 2  # half the rows on screen
    first, last = framing.center * height - half, framing.center * height + half
    inset, margin = INSET * 2 * half, TEXT_MARGIN * height
    top_text, bottom_text = text

    if bottom_text is not None:
        start, end = picture.y + picture.h, min(float(height), bottom_text + margin)
        if end > last and end > start:
            shift = min(end - (last - inset), end - first - inset)  # never above the screen's top
            if shift > 0:
                values.update(sub_b0=start / height, sub_b1=end / height, sub_bd=shift / height)
    if top_text is not None:
        start, end = max(0.0, top_text - margin), float(picture.y)
        if start < first and end > start:
            shift = min((first + inset) - start, last - inset - start)
            if shift > 0:
                values.update(sub_t0=start / height, sub_t1=end / height, sub_td=shift / height)
    return {name: round(value, 6) for name, value in values.items()}
