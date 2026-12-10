"""Counts the cuts between shots that dlcap finds, for Live view.

dlcap compares each frame with the one before as it arrives and marks the frames that start a
new shot (see capture/src/rows.hpp). This only keeps count, so the detector can be checked
against what's on screen before anything relies on it, such as holding the occasional dropped
frame until a cut, where it can't be seen.
"""

from __future__ import annotations

from collections import deque
from typing import Any

RECENT = 20  # cuts remembered, for the time since the last ones


class CutCount:
    """The cuts in one segment."""

    def __init__(self, fps: float) -> None:
        self.fps = fps if fps > 0 else 24.0
        self.cuts = 0
        self.frames = 0
        self._recent: deque[int] = deque(maxlen=RECENT)  # frame numbers of the latest cuts

    def add_frames(self, frames: list[dict[str, Any]]) -> None:
        """Takes the frames listed in one of dlcap's rows events."""
        for frame in frames:
            self.frames += 1
            if frame.get("cut"):
                self.cuts += 1
                self._recent.append(int(frame.get("n") or 0))

    def status(self) -> dict[str, Any]:
        seconds = self.frames / self.fps
        return {
            "cuts": self.cuts,
            "seconds": round(seconds, 1),
            # The average shot, once there have been a few cuts to average.
            "average_shot": round(seconds / self.cuts, 1) if self.cuts >= 3 else None,
            "last_at": round(self._recent[-1] / self.fps, 1) if self._recent else None,
        }
