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
rather than every pixel's brightest colour, so the model is an approximation: replaying with the
recorded settings shows how closely it follows what mpv really did, which says how far to trust
a replay with other settings.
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

    def _model(self, settings: dict[str, float]) -> tuple[list[float], list[float]]:
        """Each frame's own peak and the curve's peak for it (both nits), with these settings."""
        percentile = settings["hdr-peak-percentile"]
        inputs = [(self._frame_peak(f, percentile), (f.get("avg") or 0) / 10000, (f.get("lit") or 0) / 1000)
                  for f in self.frames]
        curve = detect_peaks(inputs, settings)
        return [pq_to_nits(p) for p, _, _ in inputs], [pq_to_nits(p) for p in curve]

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

    def replay(self, settings: dict[str, float]) -> dict[str, Any]:
        """The recording with other settings, beside what mpv did with the recorded ones."""
        if not self.frames:
            raise ValueError("nothing recorded yet")
        settings = {**PEAK_SETTINGS, **{k: float(v) for k, v in settings.items() if k in PEAK_SETTINGS}}
        recorded = self._recorded_curve()
        peaks_then, model_then = self._model(self.settings)
        peaks_now, model_now = self._model(settings)

        # How closely the model, with the recorded settings, follows what mpv really did.
        errors = [abs(_nits_to_pq(m) - _nits_to_pq(r)) for m, r in zip(model_then, recorded) if r]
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
            "clipped": {
                # What mpv did; the model with the recorded settings; the model with these settings.
                "recorded": self._clipped(peaks_then, recorded),
                "model": self._clipped(peaks_then, list(model_then)),
                "replayed": self._clipped(peaks_now, list(model_now)),
            },
            "series": series,
        }
