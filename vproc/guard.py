"""Highlight guard: brings a coming highlight down to the tone curve, and nothing else.

Dynamic tone mapping smooths the measured peak over Peak decay rate frames, so when a scene
brightens without a cut the brightest frames arrive before the curve has caught up, and their
highlights clip (see highlights.py). With look-ahead, vproc has each frame's peak before mpv shows
it, so it can see such a frame coming. For that frame, vproc's highlight shader
(shaders/vproc/highlights.glsl) rolls off only what's above a knee, so the frame's brightest part
ends at the curve's peak and the tone mapping can show it whole. Everything below the knee, which
is nearly all of the picture, stays exactly as it is, and since mpv measures the frame after the
roll-off, its curve doesn't jump either.

To know whether a frame would clip, the guard keeps a model of mpv's peak detection (the one the
Recorder replays, see recorder.detect_peaks), fed every frame in order, as mpv will measure it.
dlcap's samples read a little lower than mpv's own measurement and the model is only a model, so
whenever mpv reports the peak (and average) its curve used for a frame, the model is set to that
and run forward again from there over the frames since.

A frame would clip when its own peak is more than MARGIN above the curve's peak for it and above
the display's peak, as the highlight check counts it.

The roll-off is for brief highlights: a flash, a glint, a lamp swinging into view. Since mpv measures
the frame after it, a run of rolled-off frames also keeps mpv's curve where it was, which is the
point for a flash but wrong for a scene that has really got brighter: there the curve should rise.
So a run lasts at most MAX_RUN seconds. Past that the guard steps back, mpv sees the scene as it is
and the curve catches up as it always did, and the guard waits for frames to fit under it again
before it steps in once more.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Any

from .highlights import MARGIN, level_nits
from .live import pq_to_nits
from .recorder import _nits_to_pq, _smoothstep
from .settings import SHADER_DIR

HIGHLIGHT_SHADER = SHADER_DIR / "vproc" / "highlights.glsl"

KEPT = 48  # frames of model history kept for re-anchoring: 2 s at 24 fps
KNEE = 0.5  # the roll-off starts at this share of its target's light: the rest is left alone
MAX_RUN = 0.5  # seconds a run of rolled-off frames may last before the curve is left to catch up
IDENTITY = {"hl_knee": 1.0, "hl_top": 1.0, "hl_peak": 1.0}  # the shader's values that change nothing


@dataclass
class Step:
    """One frame through the model."""

    n: int
    peak: float  # the frame's own peak, PQ scale
    average: float  # its average, leaving out what's black, PQ scale
    lit: float  # how much of it is lit, 0 to 1
    smooth_avg: float = 0.0  # the model's state after it
    smooth_max: float = 0.0


@dataclass
class Decision:
    """The shader's values from frame n on: a roll-off for a frame that would clip, or IDENTITY."""

    n: int
    values: dict[str, float]

    @property
    def on(self) -> bool:
        return self.values != IDENTITY


class HighlightGuard:
    def __init__(self, full_range: bool = False, fps: float = 24.0) -> None:
        self.full_range = full_range
        self.most = max(1, round(fps * MAX_RUN))  # frames a run may last
        self._run = 0  # frames rolled off in the run now
        self._waiting = False  # stepped back from a long run, until frames fit again
        self.decay = 20.0
        self.low, self.high = 1.0, 3.0
        self.percentile = 100.0
        self.display_peak = 0.0  # nits
        self.on = False  # the frames now coming in are being rolled off
        self.times = 0  # how often it has stepped in (runs of frames, not frames)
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
        if before is None or self.decay <= 0:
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
        """A frame as dlcap measured it, in order. Returns the shader's values from this frame on, when
        they change: a roll-off for a frame that would clip, IDENTITY for the first that fits again."""
        measured = self._measure(frame)
        if measured is None:
            return None
        n, peak, average, lit = measured
        before = self._steps[-1] if self._steps and self._steps[-1].n == n - 1 else None
        step = Step(n, peak, average, lit)
        self._step(before, step)
        decision = None
        clips = before is not None and self._clips(step)
        if clips and not self._waiting and self._run >= self.most:
            # A scene that has really got brighter: mpv sees it as it is from here, so its curve rises.
            self.on, self._waiting, self._run = False, True, 0
            decision = Decision(n, dict(IDENTITY))
        elif clips and not self._waiting:
            # Land the frame's peak on the curve it would have had without it (or the display's peak,
            # if that's higher), rolling off from half that light.
            top = max(pq_to_nits(before.smooth_max), self.display_peak)
            values = {"hl_knee": round(_nits_to_pq(top * KNEE), 5), "hl_top": round(_nits_to_pq(top), 5),
                      "hl_peak": round(peak, 5)}
            if not self.on:
                self.on, self.times = True, self.times + 1
            self._run += 1
            decision = Decision(n, values)
            step = Step(n, values["hl_top"], average, lit)  # mpv measures the frame rolled off
            self._step(before, step)
        elif not clips:
            self._waiting, self._run = False, 0
            if self.on:
                self.on = False
                decision = Decision(n, dict(IDENTITY))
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
        self.on, self._waiting, self._run = False, False, 0
        self._steps.clear()

    def curve(self) -> float | None:
        """The model's curve peak (nits) for the latest frame."""
        return pq_to_nits(self._steps[-1].smooth_max) if self._steps else None
