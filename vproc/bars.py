"""Black bars: finding the picture inside the frame, and filling the screen with a windowboxed one.

mpv runs ffmpeg's cropdetect on every frame (YCbCr sources), and vproc reads the result
a few times a second. One frame's answer can't be trusted: a dark scene, a fade or a
title on black all look like bars. So the picture is taken to be everything lit over the
last WINDOW seconds, and nothing is decided until that much has been seen.

Darkness is no evidence of bars: a night scene's dark edges look just like them, and can
last far longer than any window. So a dark frame (one whose average brightness, as the tone
mapping measures it, is under DARK_NITS) can only show the picture is bigger, never that
it's smaller. While only dark frames have been seen, the picture holds where it was. SDR
sources aren't measured, so all their frames count.

(Everything here is for a 16:9 screen; Screen below fits it all to a scope screen or an anamorphic lens.)

On a 16:9 screen, letterboxed (scope) and pillarboxed (4:3) pictures already fill as
much of the screen as they can, so they're left alone: cropping them would gain nothing
and could cut off subtitles in the bars. Only a windowboxed picture, with bars on all
four sides (a 2.39 film inside a 4:3 frame, say), gains from cropping: mpv then scales
the picture itself to fill the screen. That happens only with "Fill windowboxed
pictures" on, and only for a box with even bars and a usual film or TV shape.

Some videos change shape from shot to shot (trailers, online videos, TV with windowboxed
inserts), and a 15-second window is far too slow for them. With "Reframe every shot" on, the
picture is followed shot by shot instead. It still never hides picture for long: a frame lit
beyond the current picture grows it at once. Only a smaller picture has to wait, for SETTLE
seconds of frames that agree on it, and only frames that aren't dark count towards it.

A letterboxed picture (a scope film on a 16:9 screen) can only be made bigger by losing a
little of its sides or stretching it a little taller. With "Enlarge letterboxed pictures" on,
it gets both, each up to its own limit: half the enlargement from each, and when one reaches
its limit the other makes up the rest, up to its own. A picture wider than both allow is
enlarged as far as they go and keeps thinner bars.

Subtitles often sit in the bars, and enlarging would push them off the screen. dlcap reports
a few times a second how much of each band of rows is lit, and how much is bright (`add_rows`).
The picture is the rows lit right across, over the last ROWS_MEMORY seconds; cropdetect's box
is kept within them, so text never makes the picture look taller. Outside them, a band lit only
in strokes, mostly bright ones, is text (a dark picture's dim edge has hardly anything bright).
The rows text was seen in are kept on screen for TEXT_HOLD seconds: a picture is enlarged only
as far as keeps them in view, and moved up or down if that's what fits them. Text in one bar
only usually costs nothing, as the picture moves into the other bar's space.

The same reports keep a dim picture from looking smaller than it is. cropdetect reads a row or
column as bar when it's dark on average, so a shot with dim edges looks boxed in, and with
Reframe every shot on the picture would stop being enlarged. A real bar is black throughout; a
dim edge nearly always has a few lit pixels, which dlcap sees. So the picture is taken to reach
as far as dlcap has seen anything lit within its rows in the last TEXT_MEMORY seconds.
"""

from __future__ import annotations

import dataclasses
import math
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

LABEL = "bars"
# limit: anything brighter than 10 % of the signal range is picture (black is 6.25 % in
# limited range); round=2 keeps 4:2:2 chroma aligned; reset_count=1 judges each frame alone.
FILTER = f"@{LABEL}:lavfi=[cropdetect=limit=0.1:round=2:reset_count=1]"

WINDOW = 15.0  # seconds of picture that decide where it is
DARK_NITS = 1.0  # a frame darker than this on average (nits) can't show the picture is smaller
MIN_AREA = 0.1  # a lit box smaller than this (fraction of the frame) is a dark frame, not a picture
MIN_BAR = 0.03  # a bar narrower than this (fraction of the side) is no bar
MIN_LETTERBOX = 0.015  # the same for bars above and below only: thin enough for a 1.85:1 film on 16:9
EVEN = 0.015  # opposite bars may differ by this much (fraction of the side)
SHAPES = (1.33, 1.37, 1.66, 1.78, 1.85, 2.0, 2.2, 2.35, 2.39, 2.4, 2.76)  # usual picture aspect ratios
SHAPE_TOLERANCE = 0.03
WIDEN_LEAST, WIDEN_MOST = 1.2, 1.4  # how much narrower than the screen a picture is, to be widened
MOVE = 0.005  # a crop isn't adjusted for changes smaller than this (fraction of the side)
SETTLE = 1.5  # shot by shot: seconds a smaller picture must hold before it's taken as the new shot
TEXT_WIDE = 500  # a band lit across more of its width than this (per thousand) is picture, not text
TEXT_MEMORY = 2.0  # seconds dlcap's sight of a dim picture's lit edges keeps them counted as picture
ROWS_MEMORY = 60.0  # seconds of dlcap's reports that say which rows the picture takes up (the last is kept)
TEXT_HOLD = 600.0  # seconds the rows text was seen in stay on screen after the last of it
MOVE_MEMORY = 30.0  # seconds of text that decide which rows are moved into the picture (subtitles.py)
LINE_BANDS = 3  # a run of bands lit right across no taller than this, apart from the picture, is a line
TEXT_MARGIN = 0.01  # room kept beyond the text, as a fraction of the frame's height


@dataclass(frozen=True)
class Box:
    x: int
    y: int
    w: int
    h: int

    def union(self, other: Box) -> Box:
        x, y = min(self.x, other.x), min(self.y, other.y)
        right, bottom = max(self.x + self.w, other.x + other.w), max(self.y + self.h, other.y + other.h)
        return Box(x, y, right - x, bottom - y)

    def to_mpv(self) -> str:
        return f"{self.w}x{self.h}+{self.x}+{self.y}"


FRAME_ASPECT = 16 / 9  # the output's shape


@dataclass(frozen=True)
class Screen:
    """What the picture lands on: the screen's shape, and how much an anamorphic lens widens the
    output on its way there (1: no lens).

    The output is always 16:9. Without a lens, a scope screen takes only a band across its middle:
    the projector is zoomed so a scope film's picture fills the screen, and the bars above and below
    it fall off the screen, out of sight. With a lens, the whole output is widened to the screen's
    shape (a 1.33× lens makes 16:9 into 2.37:1), so the picture has to be made that much narrower
    first; the lens stays in place for everything.
    """

    aspect: float = FRAME_ASPECT
    lens: float = 1.0

    @property
    def plain(self) -> bool:
        """A 16:9 screen with no lens: the output lands on it as it is."""
        return abs(self.aspect - FRAME_ASPECT) < 0.01 and abs(self.lens - 1.0) < 1e-6

    def area(self, width: float, height: float) -> tuple[float, float]:
        """How much of a width × height output lands on the screen, in its pixels, across and down."""
        widened = width / height * self.lens
        return width * min(1.0, self.aspect / widened), height * min(1.0, widened / self.aspect)

    def bounds(self) -> tuple[float, float, float, float]:
        """Where the screen is on the output: left, top, right, bottom, 0 to 1."""
        w, h = self.area(FRAME_ASPECT, 1.0)
        w /= FRAME_ASPECT
        return ((1 - w) / 2, (1 - h) / 2, (1 + w) / 2, (1 + h) / 2)


PLAIN = Screen()
SCREEN_SHAPES = {"16:9": FRAME_ASPECT, "2.35:1": 2.35, "2.37:1": 2.37, "2.39:1": 2.39, "2.40:1": 2.40}
LENSES = {"none": 1.0, "1.25x": 1.25, "1.33x": 4 / 3}


def screen_for(shape: str, lens: str) -> Screen:
    """The screen for the settings' Screen shape and Anamorphic lens choices.

    With a lens the screen is the lens's shape (16:9 widened by it): the projector is set up so the
    lens fills the screen, whatever shape was chosen.
    """
    factor = LENSES.get(lens, 1.0)
    if factor > 1.0:
        return Screen(FRAME_ASPECT * factor, factor)
    return Screen(SCREEN_SHAPES.get(shape, FRAME_ASPECT))


@dataclass(frozen=True)
class Framing:
    """How the picture is shown: the part of the frame that fills the screen, how much taller it's
    stretched, and how much its sides are squeezed in (NLS: the crop is `squeeze` times wider than the
    screen shows at the picture's own scale, and the NLS shader fits it, leaving the middle as it is)."""

    crop: Box
    stretch: float = 1.0
    center: float = 0.5  # which row of the frame sits in the middle of the screen, as a fraction of its height
    squeeze: float = 1.0  # below 1, the sides are stretched out instead (a 4:3 picture widened)
    bend: tuple[float, float] | None = None  # for widening: (share of the middle kept even, its stretch)

    def scale(self, width: int, height: int, screen: Screen = PLAIN) -> tuple[float, float]:
        """mpv's video-scale-x and -y that show this on the screen, for a frame the output's shape.

        Scaling the whole frame up, rather than cropping it, lets a change ease from one size
        to the next. The bars it pushes off the screen are black anyway, and those still in view
        (around a picture too wide to fill) keep anything in them, such as subtitles. With a lens,
        the picture is made narrower by as much as the lens will widen it.
        """
        area_w, area_h = screen.area(width, height)
        zoom = min(area_w * screen.lens * self.squeeze / self.crop.w, area_h / self.crop.h)
        return round(zoom / self.squeeze / screen.lens, 4), round(zoom * self.stretch, 4)

    def align(self, width: int, height: int, screen: Screen = PLAIN) -> float:
        """mpv's video-align-y that puts the row at `center` in the middle of the screen.

        mpv places the picture with its top at (output - picture) × (1 + align) / 2, so for one taller
        than the output -1 shows its top, 0 its middle and 1 its bottom. The screen is always in the
        output's middle, a scope screen's band included.
        """
        zoom = self.scale(width, height, screen)[1]
        if abs(zoom - 1) < 1e-4:
            return 0.0
        return round(min(1.0, max(-1.0, 2 * (0.5 - self.center * zoom) / (1 - zoom) - 1)), 4)


@dataclass(frozen=True)
class Enlarge:
    """Limits for enlarging a letterboxed picture, as fractions: of its width cut off, and of stretch."""

    cut: float
    stretch: float

    @property
    def most(self) -> float:
        """How much bigger these limits can make a picture, at most."""
        return (1 + self.stretch) / (1 - self.cut)


# Picture sizes to step through from the remote, smallest first. Medium matches the settings' defaults.
SIZES: dict[str, Enlarge | None] = {
    "Off": None,
    "Small": Enlarge(cut=0.04, stretch=0.025),
    "Medium": Enlarge(cut=0.08, stretch=0.05),
    "Large": Enlarge(cut=0.12, stretch=0.06),
    "Fill": Enlarge(cut=0.25, stretch=0.08),
}


def nearest_size(enlarge: Enlarge | None) -> str:
    """The picture size closest to these limits, by how much bigger they can make a picture."""
    most = enlarge.most if enlarge else 1.0
    return min(SIZES, key=lambda name: abs(math.log((SIZES[name].most if SIZES[name] else 1.0) / most)))


def describe_size(name: str, limits: Enlarge | None = None, nls: str = "off") -> str:
    """A size for the on-screen message: its name, a bar, and what it does (with these limits,
    if NLS has widened the size's own)."""
    steps = list(SIZES)
    bar = "▮" * steps.index(name) + "▯" * (len(steps) - 1 - steps.index(name))
    limits = limits or SIZES[name]
    if limits is None:
        return f"Picture size: Off  {bar}  letterboxed pictures as they are"
    shape = f" · NLS {nls}" if nls != "off" else ""
    return (f"Picture size: {name}  {bar}  up to {limits.cut * 100:g} % off the sides · "
            f"{limits.stretch * 100:g} % taller{shape}")


def parse(metadata: Any, width: int, height: int) -> Box | None:
    """One frame's lit area from cropdetect's metadata, or None for a dark or unreadable frame."""
    if not isinstance(metadata, dict):
        return None
    try:
        box = Box(*(int(metadata[f"lavfi.cropdetect.{k}"]) for k in ("x", "y", "w", "h")))
    except (KeyError, TypeError, ValueError):
        return None
    if box.w <= 0 or box.h <= 0 or box.x < 0 or box.y < 0 or box.x + box.w > width or box.y + box.h > height:
        return None
    if box.w * box.h < MIN_AREA * width * height:
        return None
    return box


class BarDetector:
    """Where the picture sits in a width × height frame, from the last WINDOW seconds of frames."""

    def __init__(self, width: int, height: int, clock=time.monotonic, screen: Screen = PLAIN):
        self.width, self.height = width, height
        self.screen = screen
        self.move_subtitles = False  # subtitles moved into the picture (subtitles.py), not kept in view by framing
        self.clock = clock
        self.started = clock()
        self._samples: deque[tuple[float, Box, bool]] = deque()  # when, the lit box, and whether it was dark
        self._held: Box | None = None  # the picture last decided
        # Shot by shot: the current shot's picture and when it began, and a smaller picture
        # that might be the next shot, with when it was first seen.
        self._shot: Box | None = None
        self._shot_since = 0.0
        self._next: Box | None = None
        self._next_since = 0.0
        # From dlcap's reports: the rows lit right across in each (when, first, end), so where the
        # picture is; the box anything was lit in within those rows last time, and when; and, per
        # bar ("top", "bottom"), the row furthest from the picture that held text, and when.
        self._wide: deque[tuple[float, int, int]] = deque()
        self._band = 0.0  # rows per band in dlcap's reports
        self._lit_within: tuple[Box, float] | None = None
        self._text_edge: dict[str, int] = {}
        self._text_seen: dict[str, float] = {}
        # For moving text: each side's text lately, as (when, nearest row to the picture, farthest row,
        # whether it reached the picture's edge).
        self._moving: dict[str, deque[tuple[float, int, int, bool]]] = {"top": deque(), "bottom": deque()}
        self._held_text: dict[str, float] = {}  # when dlcap last left a bar's subtitle alone, as it reached the picture

    def add(self, box: Box | None, dark: bool = False) -> None:
        """One frame's lit box; dark when the frame is too dark to show where bars are."""
        now = self.clock()
        if box is not None:
            box = self._without_text(box, now)
            self._samples.append((now, box, dark))
            self._follow_shot(box, now, dark)
        while self._samples and now - self._samples[0][0] > WINDOW:
            self._samples.popleft()

    def _follow_shot(self, box: Box, now: float, dark: bool) -> None:
        shot = self._shot
        if shot is None:
            if not dark:  # a dark first frame could make any picture look small
                self._shot, self._shot_since = box, now
        elif not self._inside(box, shot):
            self._shot, self._next = shot.union(box), None  # lit beyond the picture: it's bigger
        elif dark:
            pass  # inside the picture and too dark to say whether it's smaller
        elif self._close(box, shot):
            self._next = None  # the same picture
        elif self._next is not None and self._close(box, self._next):
            self._next = self._next.union(box)
            if now - self._next_since >= SETTLE:
                self._shot, self._shot_since, self._next = self._next, self._next_since, None
        else:
            self._next, self._next_since = box, now  # smaller: a new shot, or just a dark frame

    def add_rows(self, lit: list[int], left: list[int], right: list[int], bright: list[int],
                 held: list[str] = ()) -> None:
        """One frame's bands from dlcap, top to bottom: how much of each is lit, its first and last lit
        sample, and how much is bright (all per thousand of the width; left and right -1 when none is lit).
        `held`: the bars whose subtitles dlcap didn't move, as a line of them was over the picture."""
        n = len(lit)
        if not n or not (len(left) == len(right) == len(bright) == n):
            return
        now, band = self.clock(), self.height / n
        for side in held:
            self._held_text[side] = now
        self._band = band
        rows = lambda i: (round(i * band), round((i + 1) * band))  # noqa: E731

        wide = [i for i in range(n) if lit[i] >= TEXT_WIDE]
        # A thin line lit right across, apart from the rest (a player's progress bar over the bars),
        # isn't picture, and a frame that has one is showing the player's own display: its words
        # aren't subtitles.
        runs: list[list[int]] = []
        for i in wide:
            if runs and i == runs[-1][-1] + 1:
                runs[-1].append(i)
            else:
                runs.append([i])
        main = max(runs, key=len) if runs else []
        lines = [r for r in runs if len(r) <= LINE_BANDS and r is not main and (r[-1] < main[0] or r[0] > main[-1])]
        wide = [i for r in runs if r not in lines for i in r]
        if wide:
            self._wide.append((now, rows(wide[0])[0], rows(wide[-1])[1]))
        while len(self._wide) > 1 and now - self._wide[0][0] > ROWS_MEMORY:
            self._wide.popleft()  # the latest stays, however old: a long dim scene doesn't forget the picture
        picture = self.picture_rows()
        if picture is None:
            return
        first, end = picture

        inside = [i for i in range(n) if lit[i] > 0 and left[i] >= 0 and rows(i)[0] >= first and rows(i)[1] <= end]
        if inside:
            x = min(left[i] for i in inside) * self.width // 1000 // 2 * 2  # even, like cropdetect's
            x_end = min(self.width, (max(right[i] for i in inside) + 1) * self.width // 1000)
            y, y_end = rows(inside[0])[0], rows(inside[-1])[1]
            self._lit_within = (Box(x, y, x_end - x, y_end - y), now)

        if lines:
            return  # the player's own display is up
        seen: dict[str, list[int]] = {"top": [], "bottom": []}
        for i in range(n):
            top, bottom = rows(i)
            if not (0 < lit[i] < TEXT_WIDE and bright[i] * 3 >= lit[i]):
                continue  # black, picture, or a dim part of the picture: not text
            if bottom <= first:
                side, edge = "top", top
            elif top >= end:
                side, edge = "bottom", bottom
            else:
                continue
            seen[side].append(i)
            fresh = now - self._text_seen.get(side, -math.inf) > TEXT_HOLD
            known = self._text_edge.get(side)
            if fresh or known is None or (edge < known if side == "top" else edge > known):
                self._text_edge[side] = edge
            self._text_seen[side] = now
        for side, found in seen.items():
            if not found:
                continue
            near, far = (rows(found[-1])[1], rows(found[0])[0]) if side == "top" else (rows(found[0])[0],
                                                                                        rows(found[-1])[1])
            touching = (first - near if side == "top" else near - end) <= band  # no gap to the picture
            self._moving[side].append((now, near, far, touching))
        for kept in self._moving.values():
            while kept and now - kept[0][0] > MOVE_MEMORY:
                kept.popleft()

    def picture_rows(self) -> tuple[int, int] | None:
        """The first row and the row after the last that dlcap has seen lit right across, over the
        last ROWS_MEMORY seconds (or the last time it saw any, if longer ago): where the picture is,
        whatever cropdetect makes of the bars."""
        if not self._wide:
            return None
        return min(first for _, first, _ in self._wide), max(end for _, _, end in self._wide)

    def moving_text(self) -> dict[str, tuple[int, int] | None]:
        """For each bar, the rows its text took up over the last MOVE_MEMORY seconds (nearest the
        picture first), to move into the picture; None with no text, or with subtitles that reach over
        the picture (see unmovable), which have to stay where they are."""
        out: dict[str, tuple[int, int] | None] = {}
        for side, kept in self._moving.items():
            if not kept or self.unmovable(side):
                out[side] = None
            elif side == "top":
                out[side] = (max(near for _, near, _, _ in kept), min(far for _, _, far, _ in kept))
            else:
                out[side] = (min(near for _, near, _, _ in kept), max(far for _, _, far, _ in kept))
        return out

    def unmovable(self, side: str) -> bool:
        """Whether a bar's subtitles have reached over the picture lately: text in it ran into the
        picture's edge, or dlcap found a line of subtitle just beyond it over the picture. Moving the
        rest would put the lines out of order, so for TEXT_HOLD seconds they're kept in view instead,
        as without moving, and the picture doesn't change size from one subtitle to the next."""
        now = self.clock()
        return (now - self._held_text.get(side, -math.inf) <= TEXT_HOLD
                or any(touching for *_, touching in self._moving[side]))

    def subtitles(self) -> tuple[int | None, int | None]:
        """The rows above and below the picture that text has been seen in lately, to keep in view."""
        now = self.clock()
        return tuple(self._text_edge.get(side) if now - self._text_seen.get(side, -math.inf) <= TEXT_HOLD else None
                     for side in ("top", "bottom"))

    def _without_text(self, box: Box, now: float) -> Box:
        """cropdetect's box made to agree with dlcap: no taller than the rows dlcap has seen lit right
        across, so subtitles in the bars aren't picture, and reaching as far as dlcap has just seen
        anything lit within those rows, so a dim picture's dark edges aren't bars. A box within a band
        of dlcap's rows is left alone, as cropdetect finds the edge more finely. Until dlcap has seen a
        picture, cropdetect is taken as it is."""
        rows = self.picture_rows()
        if rows is None:
            return box
        slack = math.ceil(self._band)
        top = rows[0] if box.y < rows[0] - slack else box.y
        bottom = rows[1] if box.y + box.h > rows[1] + slack else box.y + box.h
        if bottom > top:
            box = Box(box.x, top, box.w, bottom - top)
        if self._lit_within and now - self._lit_within[1] <= TEXT_MEMORY:
            box = box.union(self._lit_within[0])
        return box

    def shot(self) -> Box | None:
        """The current shot's picture; None until it has held for SETTLE seconds."""
        if self._shot is None or self.clock() - self._shot_since < SETTLE:
            return None
        return self._shot

    def _close(self, a: Box, b: Box) -> bool:
        """Every edge of a within MOVE of b's."""
        dx, dy = MOVE * self.width, MOVE * self.height
        return (abs(a.x - b.x) <= dx and abs(a.x + a.w - b.x - b.w) <= dx
                and abs(a.y - b.y) <= dy and abs(a.y + a.h - b.y - b.h) <= dy)

    def _inside(self, a: Box, b: Box) -> bool:
        """a lies within b, give or take MOVE."""
        dx, dy = MOVE * self.width, MOVE * self.height
        return (a.x >= b.x - dx and a.x + a.w <= b.x + b.w + dx
                and a.y >= b.y - dy and a.y + a.h <= b.y + b.h + dy)

    def picture(self) -> Box | None:
        """Everything lit over the window; None until a full window has been seen.

        With only dark frames in the window, the picture can grow but not shrink.
        """
        if self.clock() - self.started < WINDOW or not self._samples:
            return self._held
        found = self._samples[0][1]
        for _, box, _ in self._samples:
            found = found.union(box)
        if self._held is not None and all(dark for _, _, dark in self._samples):
            found = self._held.union(found)
        self._held = found
        return found

    def aspect(self, box: Box) -> float:
        return box.w / box.h

    def windowboxed(self, box: Box) -> bool:
        """Bars on all four sides, even on opposite sides, around a picture of a usual shape."""
        left, right = box.x / self.width, (self.width - box.x - box.w) / self.width
        top, bottom = box.y / self.height, (self.height - box.y - box.h) / self.height
        if min(left, right, top, bottom) < MIN_BAR:
            return False
        if abs(left - right) > EVEN or abs(top - bottom) > EVEN:
            return False
        return any(abs(self.aspect(box) - shape) <= SHAPE_TOLERANCE for shape in SHAPES)

    def narrower(self, box: Box, boxed: bool = False) -> bool:
        """A picture that leaves bars at the screen's sides, about a third narrower than it: 4:3 on a
        16:9 screen, 16:9 or 1.85:1 on a scope one. It has to be of a usual shape and evenly placed, and
        reach two opposite edges of the frame unless it's windowboxed and being filled (`boxed`)."""
        left, right = box.x / self.width, (self.width - box.x - box.w) / self.width
        top, bottom = box.y / self.height, (self.height - box.y - box.h) / self.height
        if abs(left - right) > EVEN or abs(top - bottom) > EVEN:
            return False
        if min(left, right) >= MIN_BAR and min(top, bottom) >= MIN_BAR and not boxed:
            return False
        shape = next((s for s in (*SHAPES, FRAME_ASPECT) if abs(self.aspect(box) - s) <= SHAPE_TOLERANCE), None)
        return shape is not None and WIDEN_LEAST <= self.screen.aspect / shape <= WIDEN_MOST

    def widened(self, picture: Box, widen: tuple[float, float, float]) -> Framing:
        """A narrower picture stretched out sideways: `widen` is (its width on screen as a share of the
        screen's, the share of the middle kept even, the middle's stretch)."""
        fill, even, middle = widen
        own = self.aspect(picture) / self.screen.aspect  # its width on screen at its true shape
        width = min(1.0, max(own, fill))
        squeeze = own / width
        return Framing(picture, squeeze=round(squeeze, 4), bend=(even, min(middle, 1 / squeeze)))

    def letterboxed(self, box: Box) -> bool:
        """Even bars above and below only, around a picture of a usual shape."""
        left, right = box.x / self.width, (self.width - box.x - box.w) / self.width
        top, bottom = box.y / self.height, (self.height - box.y - box.h) / self.height
        if max(left, right) >= MIN_BAR or min(top, bottom) < MIN_LETTERBOX or abs(top - bottom) > EVEN:
            return False
        return any(abs(self.aspect(box) - shape) <= SHAPE_TOLERANCE for shape in SHAPES)

    def enlarged(self, picture: Box, limits: Enlarge, reach: float = 1.0) -> Framing:
        """The picture made as big as the limits allow: its sides cut and it stretched taller, half and half.

        With NLS (reach above 1), the sides can also be squeezed in, so up to `reach` times as much of the
        width fits for the same cut: then the picture is enlarged evenly first, keeping its true shape, and
        stretched only if that isn't enough.
        """
        needed = self.aspect(picture) / self.screen.aspect  # how much bigger it would have to be to fill
        if needed <= 1:
            return Framing(picture)
        most_zoom, most_stretch = reach / (1 - limits.cut), 1 + limits.stretch
        zoom = min(needed if reach > 1 else math.sqrt(needed), most_zoom)
        stretch = min(needed / zoom, most_stretch)
        zoom = min(needed / stretch, most_zoom)
        squeeze = min(reach, zoom)  # no more than shows the whole width
        keep = min(picture.w, round(picture.w * squeeze / zoom / 2) * 2)  # even, for 4:2:2
        x = picture.x + (picture.w - keep) // 4 * 2
        return Framing(Box(x, picture.y, keep, picture.h), round(stretch, 3), squeeze=round(squeeze, 4))

    def framing_for(self, picture: Box | None, current: Framing | None, fill_windowbox: bool,
                    enlarge: Enlarge | None, reach: float = 1.0,
                    widen: tuple[float, float, float] | None = None) -> Framing | None:
        """How to show the picture now, or None to show the whole frame as it is.

        A windowboxed picture is cropped to fill the screen (with fill_windowbox), and then, like a
        letterboxed one, enlarged within the limits (with enlarge). One a third or so narrower than the
        screen is widened instead (with widen). On a screen other than 16:9 with no lens, a letterboxed
        picture is always fitted to it, and anything else is shown whole. A crop never stays smaller than
        the picture by more than MOVE, so nothing is cut off for long, and it isn't moved for smaller
        changes, which would only make mpv reconfigure.
        """
        target = None
        if picture is not None:
            boxed = fill_windowbox and self.windowboxed(picture)
            if widen is not None and self.narrower(picture, boxed):
                target = self.widened(picture, widen)
            elif enlarge is not None and (boxed or self.letterboxed(picture)):
                target = self.enlarged(picture, enlarge, reach)
            elif boxed or (not self.screen.plain and self.letterboxed(picture)):
                target = Framing(picture)
        if target is None and not self.screen.plain:
            target = Framing(Box(0, 0, self.width, self.height))  # the whole frame, fitted to the screen
        if target is not None and picture is not None:
            target = self._keeping_subtitles(target, picture)
        if target is None or current is None:
            return target
        steady = (self._close(target.crop, current.crop) and abs(target.stretch - current.stretch) < MOVE
                  and abs(target.center - current.center) < MOVE and abs(target.squeeze - current.squeeze) < MOVE)
        return current if steady else target

    def _keeping_subtitles(self, framing: Framing, picture: Box) -> Framing:
        """The framing made small enough, and moved up or down, to keep the picture and any subtitles
        seen in its bars on screen. Shrinking takes back stretch and cut half and half, and then, if
        that isn't enough (a scope screen with no lens), shows the whole width smaller. Subtitles being
        moved into the picture need none of this, unless they reach the picture's edge and so can't be."""
        top_text, bottom_text = self.subtitles()
        if self.move_subtitles:  # what can be moved needn't be kept in view; what reaches the picture must be
            top_text = top_text if self.unmovable("top") else None
            bottom_text = bottom_text if self.unmovable("bottom") else None
        margin = TEXT_MARGIN * self.height
        top = max(0.0, top_text - margin) if top_text is not None else float(picture.y)
        bottom = min(float(self.height), bottom_text + margin) if bottom_text is not None else picture.y + picture.h
        top, bottom = min(top, picture.y), max(bottom, picture.y + picture.h)

        screen = self.screen
        area_w, area_h = screen.area(self.width, self.height)
        zoom_y = framing.scale(self.width, self.height, screen)[1]
        if bottom - top > area_h / zoom_y:  # too big to keep it all: shrink until it fits
            shrink = (area_h / (bottom - top)) / zoom_y
            whole = area_w * screen.lens / self.width  # the zoom that shows the frame's whole width
            stretch = max(1.0, framing.stretch * math.sqrt(shrink))
            zoom = max(whole, zoom_y * shrink / stretch)
            stretch = max(1.0, zoom_y * shrink / zoom)
            squeeze = min(framing.squeeze, zoom / whole)
            keep = min(self.width, round(area_w * screen.lens * squeeze / zoom / 2) * 2)
            middle = framing.crop.x + framing.crop.w / 2
            x = int(min(max(0, round((middle - keep / 2) / 2) * 2), self.width - keep))
            crop = Box(x, framing.crop.y, keep, framing.crop.h)
            if zoom * stretch > area_h / (bottom - top):  # still too big: fit the rows, the width follows
                crop = Box(x, round(top), keep, round(bottom - top))
            framing = Framing(crop, round(stretch, 3), squeeze=round(squeeze, 4), bend=framing.bend)
            zoom_y = framing.scale(self.width, self.height, screen)[1]

        half = area_h / zoom_y / 2  # half the rows on screen
        if half >= self.height / 2:  # the whole frame's height fits: keep it in the middle
            return dataclasses.replace(framing, center=0.5)
        center = min(max(self.height / 2, bottom - half), top + half)
        center = min(max(center, half), self.height - half)
        return dataclasses.replace(framing, center=round(center / self.height, 4))

def preview_overlay(framing: Framing, width: int, height: int, label: str, screen: Screen = PLAIN) -> str:
    """An overlay for the whole frame showing what this framing keeps: what goes is darkened,
    and what stays has a border, with the label along its top. ASS events in frame coordinates."""
    sx, sy = framing.scale(width, height, screen)
    area_w, area_h = screen.area(width, height)
    left = max(0, round((width - area_w / sx) / 2))
    top = max(0, round(framing.center * height - area_h / sy / 2))
    right, bottom = width - left, min(height, round(framing.center * height + area_h / sy / 2))
    line = max(2, height // 270)

    def shape(style: str, points: list[tuple[int, int]]) -> str:
        path = "m {} {} ".format(*points[0]) + " ".join("l {} {}".format(*p) for p in points[1:])
        return "{\\an7\\pos(0,0)\\shad0" + style + "\\p1}" + path + "{\\p0}"

    shade = "\\bord0\\1c&H000000&\\1a&H70&"
    darkened = [shape(shade, box) for box in (
        [(0, 0), (width, 0), (width, top), (0, top)],  # above
        [(0, bottom), (width, bottom), (width, height), (0, height)],  # below
        [(0, top), (left, top), (left, bottom), (0, bottom)],  # left
        [(right, top), (width, top), (width, bottom), (right, bottom)],  # right
    ) if box[0][0] != box[2][0] and box[0][1] != box[2][1]]  # skip empty strips
    border = shape(f"\\bord{line}\\3c&HC35CAA&\\1a&HFF&", [(left, top), (right, top), (right, bottom), (left, bottom)])
    text = label.replace("{", "(").replace("}", ")")
    caption = f"{{\\an8\\pos({width // 2},{top + line * 4})\\fs{height // 24}\\bord2\\shad0}}{text}"
    return "\n".join([*darkened, border, caption])
