"""Highlight guard: lets the tone curve jump to a frame that would otherwise clip.

Dynamic tone mapping smooths the measured peak over Peak decay rate frames, so when a scene
brightens without a cut the brightest frames arrive before the curve has caught up, and their
highlights clip (see highlights.py). With look-ahead, vproc has each frame's peak before mpv shows
it, so it can see such a frame coming and, just for those frames, set the decay rate to 0: the
curve then follows each frame's own peak and meets the bright frame where it is. Once frames no
longer outrun the curve, the preset's decay rate comes back and the curve eases down from there,
as it would after any bright scene.

To know whether a frame would clip, the guard keeps a model of mpv's peak detection (the one the
Recorder replays, see recorder.detect_peaks), fed every frame in order. dlcap's samples read a
little lower than mpv's own measurement and the model is only a model, so whenever mpv reports the
peak (and average) its curve used for a frame, the model is set to that and run forward again from
there over the frames since.

A frame would clip when its own peak is more than MARGIN above the curve's peak for it and above
the display's peak, as the highlight check counts it.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Any

from .highlights import MARGIN, level_nits
from .live import pq_to_nits
from .recorder import _nits_to_pq, _smoothstep

KEPT = 48  # frames of model history kept for re-anchoring: 2 s at 24 fps


@dataclass
class Step:
    """One frame through the model."""

    n: int
    peak: float  # the frame's own peak, PQ scale
    average: float  # its average, leaving out what's black, PQ scale
    lit: float  # how much of it is lit, 0 to 1
    guarded: bool  # whether it went through with the decay rate at 0
    smooth_avg: float = 0.0  # the model's state after it
    smooth_max: float = 0.0


@dataclass
class Decision:
    """The guard turning on (from frame n) or off (from frame n)."""

    on: bool
    n: int


class HighlightGuard:
    def __init__(self, full_range: bool = False) -> None:
        self.full_range = full_range
        self.decay = 20.0
        self.low, self.high = 1.0, 3.0
        self.percentile = 100.0
        self.display_peak = 0.0  # nits
        self.on = False  # the decay rate is at 0 for the frames now coming in
        self.times = 0  # how often it has stepped in
        self._steps: deque[Step] = deque(maxlen=KEPT)

    def configure(self, decay: float, low: float, high: float, percentile: float, display_peak: float) -> None:
        self.decay, self.low, self.high = decay, low, high
        self.percentile, self.display_peak = percentile, display_peak

    def _measure(self, frame: dict[str, Any]) -> tuple[int, float, float, float] | None:
        n, samples, top = frame.get("n"), frame.get("samples"), frame.get("top")
        if not isinstance(n, int) or not isinstance(samples, int) or not top:
            return None
        rank = min(len(top) - 1, max(0, math.ceil(samples * max(0.0, 1 - self.percentile / 100)) - 1))
        peak = _nits_to_pq(level_nits(int(top[rank]), self.full_range))
        return n, peak, (frame.get("avg") or 0) / 10000, (frame.get("lit") or 0) / 1000

    def _step(self, before: Step | None, step: Step) -> None:
        """Runs one frame through the model (as recorder.detect_peaks does), after `before`."""
        peak, average = (step.peak, step.average) if step.lit > 0 else (0.0, 0.0)
        if before is None or step.guarded or self.decay <= 0:
            step.smooth_avg, step.smooth_max = average, peak
            return
        coeff = 1.0 - math.exp(-1.0 / self.decay)
        smooth_avg = before.smooth_avg + coeff * (average - before.smooth_avg)
        smooth_max = before.smooth_max + coeff * (peak - before.smooth_max)
        if self.low > 0 and self.high > 0:
            mix = _smoothstep(self.low / 100, self.high / 100, step.lit * abs(average - smooth_avg))
            smooth_avg += mix * (average - smooth_avg)
            smooth_max += mix * (peak - smooth_max)
        step.smooth_avg, step.smooth_max = smooth_avg, smooth_max

    def _clips(self, step: Step) -> bool:
        """Whether the frame's peak is over its curve (and the display) by the highlight check's margin."""
        curve = max(pq_to_nits(step.smooth_max), self.display_peak)
        return pq_to_nits(step.peak) > curve * MARGIN

    def add(self, frame: dict[str, Any]) -> Decision | None:
        """A frame as dlcap measured it, in order. Returns a change of mind, if this frame makes one."""
        measured = self._measure(frame)
        if measured is None:
            return None
        n, peak, average, lit = measured
        before = self._steps[-1] if self._steps and self._steps[-1].n == n - 1 else None
        plain = Step(n, peak, average, lit, guarded=False)  # the frame as the preset would take it
        self._step(before, plain)
        decision = None
        if not self.on and before is not None and self._clips(plain):
            self.on, self.times = True, self.times + 1
            decision = Decision(True, n)
        elif self.on and not self._clips(plain):
            self.on = False  # it fits under the curve the preset would give it from here
            decision = Decision(False, n)
        step = plain
        if self.on:
            step = Step(n, peak, average, lit, guarded=True)
            self._step(before, step)
        self._steps.append(step)
        return decision

    def anchor(self, n: int, curve_nits: float, average_pq: float | None = None) -> None:
        """mpv's curve was made for `curve_nits` (and the scene average `average_pq`) at frame n:
        the model takes that and runs on from there."""
        steps = list(self._steps)
        at = next((i for i, s in enumerate(steps) if s.n == n), None)
        if at is None:
            return
        steps[at].smooth_max = _nits_to_pq(curve_nits)
        if average_pq is not None:
            steps[at].smooth_avg = average_pq
        for i in range(at + 1, len(steps)):
            self._step(steps[i - 1], steps[i])

    def reset(self) -> None:
        self.on = False
        self._steps.clear()

    def curve(self) -> float | None:
        """The model's curve peak (nits) for the latest frame."""
        return pq_to_nits(self._steps[-1].smooth_max) if self._steps else None
