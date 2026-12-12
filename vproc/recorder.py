"""Recorder: keeps what vproc measures of an HDR film, frame by frame, and replays it with other settings.

While it records, every frame's measurements from dlcap are kept (its brightest samples, its
average level and how much of it is lit, and whether it starts a new shot), with the peak mpv's
tone mapping used for it and the settings that made that peak, for up to five minutes.

Replay runs those frames through a model of the tone mapping's peak detection with any settings,
so Peak decay rate, the Scene thresholds and Peak percentile can be tried on the same frames
instead of on memory. The model follows how the detection works: each frame's peak (at the Peak
percentile) and average (leaving out what's black) are smoothed by a low-pass filter Peak decay
rate frames long, and a jump in the average between the Scene thresholds lets the new frame
through, partly or fully, so the curve resets at a cut. dlcap samples the frame's brightness
rather than every pixel's brightest colour, which reads a little lower on coloured highlights, so
each replay first finds the lift that brings the model closest to what mpv really did with the
recorded settings and uses it for both. How closely the model then follows mpv says how far to
trust a replay with other settings.

Besides how often highlights would go over the curve, a replay measures how much the curve moves
within shots. That is the other side of a faster Peak decay rate: the picture's brightness
following each frame, which shows as pumping.
"""

from __future__ import annotations

import math
import time
from statistics import median
from typing import Any

from .highlights import MARGIN
from .live import pq_to_nits

MAX_SECONDS = 300  # a recording stops by itself after this long
SERIES_POINTS = 1200  # points sent for the replay chart, at most
FORMAT = 1  # version of the downloaded recording

# The tone mapping settings a replay changes, with mpv's defaults.
PEAK_SETTINGS: dict[str, float] = {
    "hdr-peak-decay-rate": 20.0,
    "hdr-scene-threshold-low": 1.0,
    "hdr-scene-threshold-high": 3.0,
    "hdr-peak-percentile": 100.0,
}
BLACK = 0.01  # below this (PQ scale), a frame is black
MOST_LIFT = 0.03  # the most the model's frame peaks are lifted to match mpv (PQ scale)
LIFT_STEP = 0.0005


def _smoothstep(low: float, high: float, x: float) -> float:
    if high <= low:
        return 1.0 if x >= high else 0.0
    t = min(1.0, max(0.0, (x - low) / (high - low)))
    return t * t * (3 - 2 * t)


def detect_peaks(frames: list[tuple[float, float, float]], settings: dict[str, float]) -> list[float]:
    """The peak (PQ scale) the tone curve is made for at each frame, given each frame's own peak,
    average and lit share (peak and average on the PQ scale, lit 0 to 1)."""
    period = settings["hdr-peak-decay-rate"]
    low, high = settings["hdr-scene-threshold-low"], settings["hdr-scene-threshold-high"]
    coeff = 1.0 - math.exp(-1.0 / period) if period > 0 else 1.0
    out: list[float] = []
    smooth_avg = smooth_max = None
    for peak, average, lit in frames:
        if lit <= 0:
            peak = average = 0.0  # a black frame
        if smooth_avg is None or smooth_max is None:
            smooth_avg, smooth_max = average, peak
        else:
            smooth_avg += coeff * (average - smooth_avg)
            smooth_max += coeff * (peak - smooth_max)
            if low > 0 and high > 0:
                # A jump in brightness from what the filter holds lets the new frame through.
                mix = _smoothstep(low / 100, high / 100, lit * abs(average - smooth_avg))
                smooth_avg += mix * (average - smooth_avg)
                smooth_max += mix * (peak - smooth_max)
        out.append(smooth_max)
    return out


def _nits_to_pq(nits: float) -> float:
    """The PQ signal value (0-1) for a luminance in nits."""
    m1, m2 = 2610 / 16384, 2523 / 4096 * 128
    c1, c2, c3 = 3424 / 4096, 2413 / 4096 * 32, 2392 / 4096 * 32
    y = (max(0.0, nits) / 10000) ** m1
    return ((c1 + c2 * y) / (1 + c3 * y)) ** m2


class Recorder:
    def __init__(self) -> None:
        self.recording = False
        self.started: float | None = None
        self.fps = 0.0
        self.full_range = False
        self.settings: dict[str, float] = dict(PEAK_SETTINGS)
        self.display_peak = 0.0
        self.frames: list[dict[str, Any]] = []
        self.curve: dict[int, float] = {}  # frame shown -> the peak (nits) its curve was made for
        self.ended = ""  # why the last recording stopped

    # --- Recording

    def start(self, fps: float, full_range: bool, settings: dict[str, float], display_peak: float) -> None:
        self.recording, self.started, self.ended = True, time.monotonic(), ""
        self.fps, self.full_range = fps, full_range
        self.settings = {**PEAK_SETTINGS, **settings}
        self.display_peak = display_peak
        self.frames, self.curve = [], {}

    def stop(self, why: str = "stopped") -> None:
        if self.recording:
            self.recording, self.ended = False, why

    def add_frames(self, frames: list[dict[str, Any]]) -> None:
        """Frames as dlcap reports them in its rows events."""
        if not self.recording:
            return
        for frame in frames:
            if not isinstance(frame.get("n"), int) or not frame.get("top") or not isinstance(frame.get("avg"), int):
                continue
            self.frames.append({key: frame.get(key) for key in ("n", "samples", "top", "avg", "lit", "cut")})
        if self.fps and len(self.frames) >= self.fps * MAX_SECONDS:
            self.stop("full")

    def add_curve(self, shown: int, peak_nits: float) -> None:
        """mpv is showing frame shown, tone-mapped for a peak of peak_nits."""
        if self.recording:
            self.curve[shown] = peak_nits

    # --- Reading

    def seconds(self) -> float:
        return len(self.frames) / self.fps if self.fps else 0.0

    def status(self) -> dict[str, Any]:
        return {
            "recording": self.recording,
            "seconds": round(self.seconds(), 1),
            "most_seconds": MAX_SECONDS,
            "frames": len(self.frames),
            "ended": self.ended,
            "settings": self.settings,
            "display_peak": self.display_peak,
        }

    def export(self) -> dict[str, Any]:
        """The whole recording, to download (and attach to a bug report)."""
        return {
            "format": FORMAT,
            "fps": self.fps,
            "full_range": self.full_range,
            "settings": self.settings,
            "display_peak": self.display_peak,
            "frames": self.frames,
            "curve": sorted(self.curve.items()),
        }

    def load(self, data: dict[str, Any]) -> None:
        """A downloaded recording, to replay here."""
        if data.get("format") != FORMAT or not isinstance(data.get("frames"), list):
            raise ValueError("not a vproc recording")
        self.recording, self.ended = False, "loaded"
        self.fps = float(data.get("fps") or 0)
        self.full_range = bool(data.get("full_range"))
        self.settings = {**PEAK_SETTINGS, **(data.get("settings") or {})}
        self.display_peak = float(data.get("display_peak") or 0)
        self.frames = [f for f in data["frames"] if isinstance(f, dict)]
        self.curve = {int(n): float(p) for n, p in data.get("curve") or []}

    # --- Replay

    def _level_pq(self, level: int) -> float:
        return level / 1023 if self.full_range else (level - 64) / 876

    def _frame_peak(self, frame: dict[str, Any], percentile: float) -> float:
        """The frame's peak (PQ scale) at the Peak percentile: of its brightest samples, the one
        the tone mapping would pick."""
        top, samples = frame["top"], frame.get("samples") or len(frame["top"])
        share = max(0.0, 1 - percentile / 100)
        rank = min(len(top) - 1, max(0, math.ceil(samples * share) - 1))
        return min(1.0, max(0.0, self._level_pq(int(top[rank]))))

    def _inputs(self, settings: dict[str, float]) -> list[tuple[float, float, float]]:
        """Each frame's own peak (at the Peak percentile) and average, on the PQ scale, and lit share."""
        percentile = settings["hdr-peak-percentile"]
        return [(self._frame_peak(f, percentile), (f.get("avg") or 0) / 10000, (f.get("lit") or 0) / 1000)
                for f in self.frames]

    def _model(self, settings: dict[str, float], lift: float = 0.0) -> tuple[list[float], list[float]]:
        """Each frame's own peak and the curve's peak for it (both nits), with these settings and the
        frame peaks lifted by lift (PQ scale) for the curve."""
        inputs = self._inputs(settings)
        curve = detect_peaks([(min(1.0, p + lift) if p > 0 else p, a, lit) for p, a, lit in inputs], settings)
        return [pq_to_nits(p) for p, _, _ in inputs], [pq_to_nits(p) for p in curve]

    @staticmethod
    def _errors(model: list[float], recorded: list[float | None]) -> list[float]:
        return [abs(_nits_to_pq(m) - _nits_to_pq(r)) for m, r in zip(model, recorded) if r]

    def _lift(self, recorded: list[float | None]) -> float:
        """The lift (PQ scale) that brings the model, with the recorded settings, closest to mpv's
        curve. mpv measures each pixel's brightest colour; dlcap's samples read a little lower."""
        if not any(recorded):
            return 0.0
        inputs = self._inputs(self.settings)
        best, best_error = 0.0, math.inf
        for step in range(round(MOST_LIFT / LIFT_STEP) + 1):
            lift = step * LIFT_STEP
            curve = detect_peaks([(min(1.0, p + lift) if p > 0 else p, a, lit) for p, a, lit in inputs],
                                 self.settings)
            error = median(self._errors([pq_to_nits(p) for p in curve], recorded))
            if error < best_error - 1e-9:
                best, best_error = lift, error
        return best

    def _recorded_curve(self) -> list[float | None]:
        """The peak mpv's curve was made for at each frame, from the readings: a frame takes the next
        reading's peak, as the highlight check does."""
        readings = sorted(self.curve.items())
        out: list[float | None] = []
        i = 0
        for frame in self.frames:
            while i < len(readings) and readings[i][0] < frame["n"]:
                i += 1
            out.append(readings[i][1] if i < len(readings) and readings[i][0] - frame["n"] < self.fps / 4 else None)
        return out

    def _clipped(self, frame_peaks: list[float], curve: list[float | None]) -> dict[str, int]:
        """Frames brighter than their curve (and the display) by the highlight check's margin."""
        frames = episodes = 0
        run = False
        for peak, at in zip(frame_peaks, curve):
            if at is None:
                continue
            over = peak > max(at, self.display_peak) * MARGIN
            frames += over
            episodes += over and not run
            run = over
        return {"frames": frames, "episodes": episodes}

    def _movement(self, curve: list[float | None]) -> float:
        """How much the curve moves within shots: its ups and downs above the display's peak, added
        up on the PQ scale, in % a second. Cuts are left out, since a new shot should move it."""
        display = _nits_to_pq(self.display_peak)
        total, last = 0.0, None
        for frame, peak in zip(self.frames, curve):
            if peak is None:
                last = None
                continue
            at = max(_nits_to_pq(peak), display)
            if last is not None and not frame.get("cut"):
                total += abs(at - last)
            last = at
        return 100 * total / self.seconds() if self.seconds() else 0.0

    def replay(self, settings: dict[str, float]) -> dict[str, Any]:
        """The recording with other settings, beside what mpv did with the recorded ones."""
        if not self.frames:
            raise ValueError("nothing recorded yet")
        settings = {**PEAK_SETTINGS, **{k: float(v) for k, v in settings.items() if k in PEAK_SETTINGS}}
        recorded = self._recorded_curve()
        lift = self._lift(recorded)
        peaks_then, model_then = self._model(self.settings, lift)
        peaks_now, model_now = self._model(settings, lift)

        # How closely the model, with the recorded settings, follows what mpv really did.
        errors = self._errors(model_then, recorded)
        match = round(100 * median(errors), 1) if errors else None  # in % of the PQ scale

        step = max(1, math.ceil(len(self.frames) / SERIES_POINTS))
        series = []
        for start in range(0, len(self.frames), step):
            chunk = range(start, min(start + step, len(self.frames)))
            rec = [recorded[i] for i in chunk if recorded[i]]
            series.append({
                "t": round(start / self.fps, 2) if self.fps else start,
                "frame": round(max(peaks_now[i] for i in chunk), 1),
                "recorded": round(rec[-1], 1) if rec else None,
                "replayed": round(model_now[chunk[-1]], 1),
                "cut": any(self.frames[i].get("cut") for i in chunk),
            })
        return {
            "settings": settings,
            "recorded_settings": self.settings,
            "display_peak": self.display_peak,
            "seconds": round(self.seconds(), 1),
            "match_pq_percent": match,
            "lift_pq_percent": round(100 * lift, 2),
            "clipped": {
                # What mpv did; the model with the recorded settings; the model with these settings.
                "recorded": self._clipped(peaks_then, recorded),
                "model": self._clipped(peaks_then, list(model_then)),
                "replayed": self._clipped(peaks_now, list(model_now)),
            },
            "movement": {
                # How much the curve moves within shots, in % of the PQ scale a second: as above.
                "recorded": round(self._movement(recorded), 2),
                "model": round(self._movement(list(model_then)), 2),
                "replayed": round(self._movement(list(model_now)), 2),
            },
            "series": series,
        }
