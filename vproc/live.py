"""Live view: the brightness the tone mapping is measuring, scene by scene.

With dynamic peak detection on, mpv reports its measurement of every frame in
video-out-params: max-pq-y (the peak it tone-maps against, after Peak percentile)
and avg-pq-y (the frame's average), both on the PQ scale. This turns them into nits.
"""

from __future__ import annotations

from typing import Any

# SMPTE ST 2084 (PQ) constants.
_M1 = 2610 / 16384
_M2 = 2523 / 4096 * 128
_C1 = 3424 / 4096
_C2 = 2413 / 4096 * 32
_C3 = 2392 / 4096 * 32


def pq_to_nits(value: float) -> float:
    """A PQ signal value (0–1) as absolute luminance in nits."""
    e = max(0.0, min(1.0, value)) ** (1 / _M2)
    return 10000 * (max(e - _C1, 0.0) / (_C2 - _C3 * e)) ** (1 / _M1)


def scene_sample(params: dict[str, Any] | None) -> dict[str, float] | None:
    """The measured peak and average (nits) from video-out-params, or None without a measurement."""
    if not params:
        return None
    peak, average = params.get("max-pq-y"), params.get("avg-pq-y")
    if not isinstance(peak, (int, float)) or not isinstance(average, (int, float)) or peak <= 0:
        return None
    return {"peak": round(pq_to_nits(peak), 1), "average": round(pq_to_nits(average), 2)}
