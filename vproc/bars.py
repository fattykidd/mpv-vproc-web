"""Black bars: finding the picture inside the frame, and filling the screen with a windowboxed one.

mpv runs ffmpeg's cropdetect on every frame (YCbCr sources), and vproc reads the result
a few times a second. One frame's answer can't be trusted: a dark scene, a fade or a
title on black all look like bars. So the picture is taken to be everything lit over the
last WINDOW seconds, and nothing is decided until that much has been seen.

On a 16:9 screen, letterboxed (scope) and pillarboxed (4:3) pictures already fill as
much of the screen as they can, so they're left alone: cropping them would gain nothing
and could cut off subtitles in the bars. Only a windowboxed picture, with bars on all
four sides (a 2.39 film inside a 4:3 frame, say), gains from cropping: mpv then scales
the picture itself to fill the screen. That happens only with "Fill windowboxed
pictures" on, and only for a box with even bars and a usual film or TV shape.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from typing import Any

LABEL = "bars"
# limit: anything brighter than 10 % of the signal range is picture (black is 6.25 % in
# limited range); round=2 keeps 4:2:2 chroma aligned; reset_count=1 judges each frame alone.
FILTER = f"@{LABEL}:lavfi=[cropdetect=limit=0.1:round=2:reset_count=1]"

WINDOW = 30.0  # seconds of picture that decide where it is
MIN_AREA = 0.1  # a lit box smaller than this (fraction of the frame) is a dark frame, not a picture
MIN_BAR = 0.03  # a bar narrower than this (fraction of the side) is no bar
EVEN = 0.015  # opposite bars may differ by this much (fraction of the side)
SHAPES = (1.33, 1.37, 1.66, 1.78, 1.85, 2.0, 2.2, 2.35, 2.39, 2.4, 2.76)  # usual picture aspect ratios
SHAPE_TOLERANCE = 0.03
MOVE = 0.005  # a crop isn't adjusted for changes smaller than this (fraction of the side)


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
        self._samples: deque[tuple[float, Box]] = deque()

    def add(self, box: Box | None) -> None:
        now = self.clock()
        if box is not None:
            self._samples.append((now, box))
        while self._samples and now - self._samples[0][0] > WINDOW:
            self._samples.popleft()

    def picture(self) -> Box | None:
        """Everything lit over the window; None until a full window has been seen."""
        if self.clock() - self.started < WINDOW or not self._samples:
            return None
        found = self._samples[0][1]
        for _, box in self._samples:
            found = found.union(box)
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

    def crop_for(self, picture: Box | None, current: Box | None) -> Box | None:
        """The crop to use now: the picture when it's windowboxed, else none.

        A crop never stays smaller than the picture by more than MOVE, so nothing is cut off
        for long, and it isn't moved for smaller changes, which would only make mpv reconfigure.
        """
        target = picture if picture is not None and self.windowboxed(picture) else None
        if target is None or current is None:
            return target
        close = (abs(target.x - current.x) <= MOVE * self.width and abs(target.w - current.w) <= MOVE * self.width
                 and abs(target.y - current.y) <= MOVE * self.height and abs(target.h - current.h) <= MOVE * self.height)
        return current if close else target
