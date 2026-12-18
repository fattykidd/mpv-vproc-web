"""Highlight check: how often a frame is brighter than the tone mapping was set for.

Dynamic tone mapping maps each scene's measured peak to the display's peak, and anything brighter
than that peak clips. The measurement is smoothed over a few frames, so when a scene brightens
without a cut, the brightest frames can come before the peak catches up, and their highlights
clip until it does. This counts how often that happens, to show whether it's worth fixing.

Two measurements are lined up frame by frame:

- dlcap measures every frame it captures: its brightest samples (see capture/src/rows.hpp), from
  which the level the tone mapping's peak percentile would pick is taken, so a few stray bright
  pixels don't count, as they don't there. Each frame is numbered within its segment.
- mpv reports the peak the tone mapping used (video-out-params' max-pq-y) and which frame it is
  showing (time-pos), read 20 times a second.

A frame clipped when its own peak is more than MARGIN above the peak the curve used for it, and
above the display's peak: a curve set for a scene dimmer than the display has nothing to compress,
so it doesn't cut off what's brighter until the display's own peak.

Frames between two readings of mpv take the later reading's peak: right at a cut to a brighter
scene the curve resets at once, so this never counts a cut, and it can only miss a clip by a
reading's interval. Frames more than STALE seconds older than the reading (from before playback
started, or while readings stalled) are dropped unchecked, since that reading isn't theirs.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Any

from .live import pq_to_nits

MARGIN = 1.10  # a frame this much brighter than the curve's peak clipped
FRAMES_KEPT = 600  # measured frames held while waiting for mpv to show them
RECENT = 5  # clip episodes listed in the status
STALE = 0.25  # seconds: frames this much older than mpv's reading aren't checked against it
SHOWN_PEAK = 0.25  # seconds of checked frames the status's frame peak covers


def level_nits(level: int, full_range: bool = False) -> float:
    """A sample level (0-1023, as dlcap reports it) in nits, on the PQ scale."""
    signal = level / 1023 if full_range else (level - 64) / 876
    return pq_to_nits(signal)


def frame_peak(frame: dict[str, Any], percentile: float, full_range: bool = False) -> tuple[int, float] | None:
    """A frame's number and its peak in nits, from dlcap's report of it: of its brightest samples, the
    one the tone mapping's Peak percentile would pick. None for a report that doesn't hold one."""
    n, samples, top = frame.get("n"), frame.get("samples"), frame.get("top")
    if not isinstance(n, int) or not isinstance(samples, int) or not top:
        return None
    rank = min(len(top) - 1, max(0, math.ceil(samples * max(0.0, 1 - percentile / 100)) - 1))
    return n, level_nits(int(top[rank]), full_range)


@dataclass
class Episode:
    """A run of clipped frames."""

    first: int  # the first frame's number in the segment
    frames: int = 0
    frame_peak: float = 0.0  # the brightest frame's peak, nits
    curve_peak: float = 0.0  # the curve's peak for that frame, nits

    def to_dict(self, fps: float) -> dict[str, Any]:
        return {
            "at": round(self.first / fps, 1) if fps else None,  # seconds into the segment
            "frames": self.frames,
            "frame_peak": round(self.frame_peak),
            "curve_peak": round(self.curve_peak),
        }


class HighlightWatch:
    """Counts frames of one PQ segment whose peak was over the tone mapping's."""

    def __init__(self, fps: float, full_range: bool = False) -> None:
        self.fps = fps
        self.full_range = full_range
        self._frames: deque[tuple[int, float]] = deque(maxlen=FRAMES_KEPT)  # (number, peak nits)
        self._next = 0  # the first frame number not yet checked
        self.checked = 0
        self.clipped = 0
        self.episodes = 0
        self.longest = 0
        self.recent: deque[Episode] = deque(maxlen=RECENT)
        self._run: Episode | None = None
        self._latest: deque[tuple[int, float]] = deque()  # recently checked frames, for frame_peak
        self._rolled: dict[int, float] = {}  # frames the highlight guard rolled off: the peak it gave them
        self.rolled = 0  # checked frames the guard rolled off

    def nits(self, level: int) -> float:
        """A sample level (0-1023, as dlcap reports it) in nits, on the PQ scale."""
        return level_nits(level, self.full_range)

    def add_frames(self, frames: list[dict[str, Any]], percentile: float) -> None:
        """Frames' peaks from dlcap. percentile is the tone mapping's Peak percentile: of each
        frame's brightest samples, the one it would pick."""
        for frame in frames:
            if (found := frame_peak(frame, percentile, self.full_range)) is not None:
                self._frames.append(found)

    def mark_rolled(self, n: int, peak: float) -> None:
        """The highlight guard rolled frame n off so that its peak is `peak` nits: that's the peak mpv
        tone-maps, so it's the one checked."""
        self._rolled[n] = peak
        if len(self._rolled) > FRAMES_KEPT:
            del self._rolled[next(iter(self._rolled))]

    def add_curve(self, shown: int, curve_peak: float, display_peak: float = 0.0) -> list[Episode]:
        """mpv is showing frame number shown, tone-mapped for a peak of curve_peak nits on a display
        of display_peak nits: every measured frame up to it is checked against that peak. Returns
        the clip episodes that ended."""
        ended: list[Episode] = []
        oldest = shown - max(1, round(self.fps * STALE))
        while self._frames and self._frames[0][0] <= shown:
            n, peak = self._frames.popleft()
            if n < self._next:
                continue
            self._next = n + 1
            if n < oldest:
                continue
            self._latest.append((n, peak))
            if (rolled := self._rolled.pop(n, None)) is not None:
                self.rolled += 1
                peak = min(peak, rolled)
            if (done := self._check(n, peak, max(curve_peak, display_peak))) is not None:
                ended.append(done)
        while self._latest and self._latest[0][0] < shown - self.fps * SHOWN_PEAK:
            self._latest.popleft()
        return ended

    def _check(self, n: int, peak: float, curve: float) -> Episode | None:
        """curve is the peak above which the tone mapping clips."""
        self.checked += 1
        if peak <= curve * MARGIN:
            done, self._run = self._run, None
            return done
        self.clipped += 1
        run = self._run  # a run goes on until a checked frame is covered, across any left unchecked
        if run is None:
            run = self._run = Episode(n)
            self.episodes += 1
            self.recent.append(run)
        run.frames += 1
        if peak / curve > run.frame_peak / max(run.curve_peak, 1e-9):
            run.frame_peak, run.curve_peak = peak, curve
        self.longest = max(self.longest, run.frames)
        return None

    def status(self) -> dict[str, Any]:
        return {
            "checked": self.checked,
            "clipped": self.clipped,
            "episodes": self.episodes,
            "longest": self.longest,
            "rolled": self.rolled,
            "frame_peak": round(max(p for _, p in self._latest), 1) if self._latest else None,
            "recent": [e.to_dict(self.fps) for e in reversed(self.recent)],
        }
