"""NLS (non-linear stretch): more of an enlarged picture's width, by squeezing in its sides.

Enlarging a scope film to fill a 16:9 screen's height costs some of its width, cut off left
and right, or stretching it taller, which makes faces look long. With NLS, vproc's own shader
(shaders/vproc/nls.glsl) leaves the middle of the picture exactly as it is and squeezes in only
its outer left and right parts, so more of the width fits on screen. The picture can then be
enlarged evenly, keeping its true shape top to bottom, and stretched only if that isn't enough.

Across the screen, x runs from 0 in the middle to 1 at an edge. The middle (x below `a`) is shown
at the picture's own scale; from there the scale falls steadily to `edge` at the screen's edge,
so nothing is ever narrowed by more than that. Gentle squeezes the outer 40 % of each side to at
most 80 %; Full the outer 50 % to at most 70 %. Up to REACH[mode] times as much of the width
then fits; a picture that needs less is squeezed less, by the same shape, gentler.
"""

from __future__ import annotations

import math

from .bars import Framing
from .settings import SHADER_DIR

SHADER = SHADER_DIR / "vproc" / "nls.glsl"
MODES = ("off", "gentle", "full")
PROFILE = {"gentle": (0.6, 0.8), "full": (0.5, 0.7)}  # mode: (untouched share a, narrowest at the edge)
IDENTITY = {"nls_cx": 0.5, "nls_v": 0.5, "nls_a": 1.0, "nls_k": 0.0}


def _shown(a: float, k: float) -> float:
    """How much of the width fits on screen, as a share of what fits at the picture's own scale, for
    the middle `a` untouched and the scale falling by k per unit of x after it (k = 0: none)."""
    if k <= 0:
        return 1.0
    return a - math.log(1 - k * (1 - a)) / k


def reach(mode: str) -> float:
    """The most of the width NLS fits on screen, as a share of what fits without it."""
    if mode not in PROFILE:
        return 1.0
    a, edge = PROFILE[mode]
    return _shown(a, (1 - edge) / (1 - a))


def _k_for(mode: str, squeeze: float) -> float:
    """The fall in scale that fits `squeeze` times the width, for this mode's untouched middle."""
    a, edge = PROFILE[mode]
    low, high = 0.0, (1 - edge) / (1 - a)
    for _ in range(40):  # _shown rises with k: halve the gap until it's exact enough
        middle = (low + high) / 2
        low, high = (middle, high) if _shown(a, middle) < squeeze else (low, middle)
    return round((low + high) / 2, 6)


def params(mode: str, framing: Framing | None, width: int) -> dict[str, float]:
    """The shader's values for a framing on a frame `width` pixels wide."""
    if mode not in PROFILE or framing is None or framing.squeeze <= 1.0 or width <= 0:
        return dict(IDENTITY)
    span = framing.crop.w / 2 / width  # half the width that fills the screen, as a share of the frame's
    a, _ = PROFILE[mode]
    return {
        "nls_cx": round((framing.crop.x + framing.crop.w / 2) / width, 6),
        "nls_v": round(span / framing.squeeze, 6),  # half of what would fit without NLS
        "nls_a": a,
        "nls_k": _k_for(mode, framing.squeeze),
    }


def shader_opts(values: dict[str, float]) -> str:
    """mpv's glsl-shader-opts for the shader's values."""
    return ",".join(f"{name}={value:g}" for name, value in values.items())
