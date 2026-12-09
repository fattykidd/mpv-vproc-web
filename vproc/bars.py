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
a few times a second how much of each band of rows is lit (`add_rows`). Outside the picture, a
band lit across only part of its width is text; one lit across most of it is picture. Text
does two things. It isn't taken for picture: cropdetect's box grows into a bar only once dlcap
has seen that bar lit right across, within TEXT_MEMORY seconds. And the rows it was seen in are kept on screen
for TEXT_HOLD seconds: a picture is enlarged only as far as keeps them in view, and moved up
or down if that's what fits them. Text in one bar only usually costs nothing, as the picture
moves into the other bar's space.

The same reports keep a dim picture from looking narrower than it is. cropdetect reads a column
as bar when it's dark on average, so a shot with dim left and right edges looks pillarboxed, and
with Reframe every shot on the picture would stop being enlarged. A real bar is black throughout;
a dim edge nearly always has a few lit pixels, which dlcap sees. So the picture is taken to reach
as far as dlcap has seen anything lit within it in the last TEXT_MEMORY seconds, left, right, up
and down.
"""

from __future__ import annotations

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
MOVE = 0.005  # a crop isn't adjusted for changes smaller than this (fraction of the side)
SETTLE = 1.5  # shot by shot: seconds a smaller picture must hold before it's taken as the new shot
TEXT_WIDE = 500  # a band lit across more of its width than this (per thousand) is picture, not text
TEXT_MEMORY = 2.0  # seconds that dlcap seeing picture in a bar lets cropdetect grow the picture into it
TEXT_HOLD = 600.0  # seconds the rows text was seen in stay on screen after the last of it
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


@dataclass(frozen=True)
class Framing:
    """How the picture is shown: the part of the frame that fills the screen, and how much taller it's stretched."""

    crop: Box
    stretch: float = 1.0
    center: float = 0.5  # which row of the frame sits in the middle of the screen, as a fraction of its height

    def scale(self, width: int, height: int) -> tuple[float, float]:
        """mpv's video-scale-x and -y that show this on a screen the frame's shape.

        Scaling the whole frame up, rather than cropping it, lets a change ease from one size
        to the next. The bars it pushes off the screen are black anyway, and those still in view
        (around a picture too wide to fill) keep anything in them, such as subtitles.
        """
        zoom = min(width / self.crop.w, height / self.crop.h)
        return round(zoom, 4), round(zoom * self.stretch, 4)

    def align(self, width: int, height: int) -> float:
        """mpv's video-align-y that puts the row at `center` in the middle of the screen.

        mpv places a picture taller than the screen with its top at (screen - picture) × (1 + align) / 2,
        so -1 shows its top, 0 its middle and 1 its bottom.
        """
        zoom = self.scale(width, height)[1]
        if zoom <= 1:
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


def describe_size(name: str) -> str:
    """A size for the on-screen message: its name, a bar, and what it does."""
    steps = list(SIZES)
    bar = "▮" * steps.index(name) + "▯" * (len(steps) - 1 - steps.index(name))
    limits = SIZES[name]
    if limits is None:
        return f"Picture size: Off  {bar}  letterboxed pictures as they are"
    return (f"Picture size: {name}  {bar}  up to {limits.cut * 100:g} % off the sides · "
            f"{limits.stretch * 100:g} % taller")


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

    def __init__(self, width: int, height: int, clock=time.monotonic):
        self.width, self.height = width, height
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
        # Subtitles in the bars, per bar ("top", "bottom"): the picture they were found around,
        # the rows furthest from it that held text, and when text, or picture, was last seen there.
        self._text_around: Box | None = None
        self._text_edge: dict[str, int] = {}
        self._text_seen: dict[str, float] = {}
        self._wide_seen: dict[str, float] = {}
        # The box dlcap last saw anything lit in within the picture, and when.
        self._lit_within: tuple[Box, float] | None = None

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

    def add_rows(self, lit: list[int], picture: Box | None, left: list[int] | None = None,
                 right: list[int] | None = None) -> None:
        """One frame's lit bands from dlcap, top to bottom: how much of each is lit and its first and last
        lit sample (all per thousand of the width; -1 when none is lit), and the picture as it stands.
        Notes any text in the bars around the picture, and how far across it anything is lit."""
        if picture is None or not lit:
            return
        now, band = self.clock(), self.height / len(lit)
        self._text_around = picture
        self._note_lit_within(lit, left, right, picture, band, now)
        for i, share in enumerate(lit):
            top, bottom = round(i * band), round((i + 1) * band)
            if share <= 0:
                continue
            if bottom <= picture.y:
                side, edge = "top", top
            elif top >= picture.y + picture.h:
                side, edge = "bottom", bottom
            else:
                continue
            if share >= TEXT_WIDE:
                self._wide_seen[side] = now
                continue
            fresh = now - self._text_seen.get(side, -math.inf) > TEXT_HOLD
            known = self._text_edge.get(side)
            further = known is None or (edge < known if side == "top" else edge > known)
            if fresh or further:
                self._text_edge[side] = edge
            self._text_seen[side] = now

    def _note_lit_within(self, lit: list[int], left: list[int] | None, right: list[int] | None, picture: Box,
                         band: float, now: float) -> None:
        if not left or not right or len(left) != len(lit) or len(right) != len(lit):
            return
        inside = [i for i in range(len(lit)) if lit[i] > 0 and left[i] >= 0
                  and round(i * band) >= picture.y and round((i + 1) * band) <= picture.y + picture.h]
        if inside:
            x = min(left[i] for i in inside) * self.width // 1000 // 2 * 2  # even, like cropdetect's
            end = min(self.width, (max(right[i] for i in inside) + 1) * self.width // 1000)
            y, bottom = round(inside[0] * band), round((inside[-1] + 1) * band)
            self._lit_within = (Box(x, y, end - x, bottom - y), now)

    def subtitles(self) -> tuple[int | None, int | None]:
        """The rows above and below the picture that text has been seen in lately, to keep in view."""
        now = self.clock()
        return tuple(self._text_edge.get(side) if now - self._text_seen.get(side, -math.inf) <= TEXT_HOLD else None
                     for side in ("top", "bottom"))

    def _without_text(self, box: Box, now: float) -> Box:
        """The box kept out of any bar dlcap hasn't just seen picture in: subtitles aren't picture.

        cropdetect can't tell text from picture, and a subtitle can reach it before dlcap's next report,
        so growing into a bar waits for dlcap to see that bar lit right across. Until dlcap has reported
        at all, cropdetect is taken as it is.
        """
        picture = self._text_around
        if picture is None:
            return box

        def confirmed(side: str) -> bool:
            return now - self._wide_seen.get(side, -math.inf) <= TEXT_MEMORY

        top, bottom = box.y, box.y + box.h
        if top < picture.y - MOVE * self.height and not confirmed("top"):
            top = min(picture.y, bottom)
        if bottom > picture.y + picture.h + MOVE * self.height and not confirmed("bottom"):
            bottom = max(picture.y + picture.h, top)
        box = box if (top, bottom) == (box.y, box.y + box.h) else Box(box.x, top, box.w, bottom - top)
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

    def letterboxed(self, box: Box) -> bool:
        """Even bars above and below only, around a picture of a usual shape."""
        left, right = box.x / self.width, (self.width - box.x - box.w) / self.width
        top, bottom = box.y / self.height, (self.height - box.y - box.h) / self.height
        if max(left, right) >= MIN_BAR or min(top, bottom) < MIN_LETTERBOX or abs(top - bottom) > EVEN:
            return False
        return any(abs(self.aspect(box) - shape) <= SHAPE_TOLERANCE for shape in SHAPES)

    def enlarged(self, picture: Box, limits: Enlarge) -> Framing:
        """The picture made as big as the limits allow: its sides cut and it stretched taller, half and half."""
        needed = self.aspect(picture) / (self.width / self.height)  # how much bigger it would have to be to fill
        if needed <= 1:
            return Framing(picture)
        most_zoom, most_stretch = 1 / (1 - limits.cut), 1 + limits.stretch
        zoom = min(math.sqrt(needed), most_zoom)
        stretch = min(needed / zoom, most_stretch)
        zoom = min(needed / stretch, most_zoom)
        keep = round(picture.w / zoom / 2) * 2  # even, for 4:2:2
        x = picture.x + (picture.w - keep) // 4 * 2
        return Framing(Box(x, picture.y, keep, picture.h), round(stretch, 3))

    def framing_for(self, picture: Box | None, current: Framing | None, fill_windowbox: bool,
                    enlarge: Enlarge | None) -> Framing | None:
        """How to show the picture now, or None to show the whole frame as it is.

        A windowboxed picture is cropped to fill the screen (with fill_windowbox), and then, like a
        letterboxed one, enlarged within the limits (with enlarge). A crop never stays smaller than
        the picture by more than MOVE, so nothing is cut off for long, and it isn't moved for smaller
        changes, which would only make mpv reconfigure.
        """
        target = None
        if picture is not None:
            boxed = fill_windowbox and self.windowboxed(picture)
            if enlarge is not None and (boxed or self.letterboxed(picture)):
                target = self.enlarged(picture, enlarge)
            elif boxed:
                target = Framing(picture)
        if target is not None:
            target = self._keeping_subtitles(target, picture)
        if target is None or current is None:
            return target
        steady = (self._close(target.crop, current.crop) and abs(target.stretch - current.stretch) < MOVE
                  and abs(target.center - current.center) < MOVE)
        return current if steady else target

    def _keeping_subtitles(self, framing: Framing, picture: Box) -> Framing:
        """The framing made small enough, and moved up or down, to keep the picture and any subtitles
        seen in its bars on screen. Shrinking takes back stretch and cut half and half."""
        top_text, bottom_text = self.subtitles()
        margin = TEXT_MARGIN * self.height
        top = max(0.0, top_text - margin) if top_text is not None else float(picture.y)
        bottom = min(float(self.height), bottom_text + margin) if bottom_text is not None else picture.y + picture.h
        top, bottom = min(top, picture.y), max(bottom, picture.y + picture.h)

        zoom_x, zoom_y = framing.scale(self.width, self.height)
        if bottom - top > self.height / zoom_y:  # too big to keep it all: shrink until it fits
            shrink = (self.height / (bottom - top)) / zoom_y
            stretch = max(1.0, framing.stretch * math.sqrt(shrink))
            zoom = max(1.0, zoom_y * shrink / stretch)
            stretch = max(1.0, zoom_y * shrink / zoom)
            keep = min(self.width, round(self.width / zoom / 2) * 2)
            middle = framing.crop.x + framing.crop.w / 2
            x = int(min(max(0, round((middle - keep / 2) / 2) * 2), self.width - keep))
            framing = Framing(Box(x, framing.crop.y, keep, framing.crop.h), round(stretch, 3))
            zoom_y = framing.scale(self.width, self.height)[1]

        half = self.height / zoom_y / 2  # half the rows on screen
        center = min(max(self.height / 2, bottom - half), top + half)
        center = min(max(center, half), self.height - half)
        return Framing(framing.crop, framing.stretch, round(center / self.height, 4))


def preview_overlay(framing: Framing, width: int, height: int, label: str) -> str:
    """An overlay for the whole frame showing what this framing keeps: what goes is darkened,
    and what stays has a border, with the label along its top. ASS events in frame coordinates."""
    sx, sy = framing.scale(width, height)
    left, top = round((width - width / sx) / 2), round(framing.center * height - height / sy / 2)
    right, bottom = width - left, round(framing.center * height + height / sy / 2)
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
