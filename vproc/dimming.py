"""Dimming the projector's laser for dark scenes, with the tone mapping told exactly how much.

A projector's black is its light times what its panels let through, so less light means a deeper
black. In a dark HDR scene, nothing needs the screen's full light: if the scene's brightest part is
well under the screen's peak, the laser can be turned down, and the tone mapping told the screen's
peak is now that much lower (mpv's target-peak). HDR is mapped in absolute nits, so everything
below the new peak looks exactly as before, and only the black gets deeper.

How much light each step of the projector's Output gives isn't even, so it comes from a measured
curve (LIGHT_CURVE, measured on a VPL-XW5000ES with a colorimeter on a full white window). There,
Output 0 still gives about two thirds of Output 100's light, so the deepest a black can go is about
a third deeper.

The scene's peak is the brightest of the last SCENE seconds of frames, each frame's peak taken as the
tone mapping's own peak percentile would (see highlights.py). So a brighter frame raises it at once,
and it only falls after the bright frames have gone. The laser follows it: up at once to what's
needed, down only gradually, a few steps of Output at a time (STRENGTHS), so the tone mapping and the light never
differ by more than a few percent while they change, and no change lands hard on a cut. A highlight
arriving while the laser is down is tone-mapped down for a moment, never clipped.

Only HDR is dimmed (HDR10, HLG and LLDV, mapped in nits); SDR is left at its Light output for SDR.
"""

from __future__ import annotations

import bisect
import time
from collections import deque

SCENE = 1.5  # seconds of frames whose brightest decides the scene's peak
STEP_EVERY = 0.4  # seconds between steps
# How far and how fast it dims: the room kept above the scene's peak for the tone curve's knee (the
# peak times this must fit under the dimmed peak), and the Output a step down. The laser goes up at once.
STRENGTHS: dict[str, tuple[float, int]] = {
    "gentle": (1.5, 5),
    "normal": (1.25, 5),
    "strong": (1.05, 10),
}
HEADROOM, DOWN_STEP = STRENGTHS["normal"]
# (Output, its light as a share of Output 100's), measured on a VPL-XW5000ES.
LIGHT_CURVE: tuple[tuple[int, float], ...] = ((0, 0.677), (25, 0.757), (50, 0.842), (75, 0.936), (100, 1.0))


def light(output: float) -> float:
    """The light an Output gives, as a share of Output 100's: the measured curve, joined by straight lines."""
    points = [o for o, _ in LIGHT_CURVE]
    output = max(points[0], min(points[-1], output))
    i = max(1, bisect.bisect_left(points, output))
    (o0, l0), (o1, l1) = LIGHT_CURVE[i - 1], LIGHT_CURVE[i]
    return l0 + (l1 - l0) * (output - o0) / (o1 - o0)


class Dimming:
    """The scene's peak, and the Output and display peak that suit it."""

    def __init__(self, clock=time.monotonic, strength: str = "normal"):
        self.clock = clock
        self.headroom, self.step = STRENGTHS.get(strength, STRENGTHS["normal"])
        self._peaks: deque[tuple[float, float]] = deque()  # (when, a frame's peak in nits)

    def reset(self) -> None:
        self._peaks.clear()

    def add_peak(self, nits: float) -> None:
        now = self.clock()
        self._peaks.append((now, nits))
        while self._peaks and now - self._peaks[0][0] > SCENE:
            self._peaks.popleft()

    def scene_peak(self) -> float | None:
        """The brightest frame of the last SCENE seconds, in nits; None with none seen."""
        now = self.clock()
        recent = [nits for when, nits in self._peaks if now - when <= SCENE]
        return max(recent) if recent else None

    def set_strength(self, strength: str) -> None:
        self.headroom, self.step = STRENGTHS[strength]

    def wanted(self, full: int, screen_peak: float) -> int:
        """The lowest Output, at or under `full` (the Output the screen's peak was set at), whose light
        still fits the scene's peak with the strength's room to spare, in its steps. Without frames, `full`."""
        peak = self.scene_peak()
        if peak is None or screen_peak <= 0:
            return full
        need = peak * self.headroom / screen_peak  # the share of full's light the scene needs
        for output in range(0, full + 1, self.step):
            if light(output) / light(full) >= need:
                return output
        return full

    def next_output(self, current: int, wanted: int) -> int:
        """Where the laser goes next: straight up to what's wanted, or a step down towards it."""
        return wanted if wanted >= current else max(wanted, current - self.step)

    @staticmethod
    def peak_share(output: int, full: int) -> float:
        """The display's peak at this Output, as a share of its peak at full: what target-peak is scaled by."""
        return light(output) / light(full)
