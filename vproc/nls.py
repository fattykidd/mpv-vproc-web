"""NLS (non-linear stretch): more of an enlarged picture's width, by squeezing in its sides.

Enlarging a scope film to fill a 16:9 screen's height costs some of its width, cut off left
and right, or stretching it taller, which makes faces look long. With NLS, vproc's own shader
(shaders/vproc/nls.glsl) leaves the middle of the picture exactly as it is and squeezes in only
its outer left and right parts, so more of the width fits on screen. The picture can then be
enlarged evenly, keeping its true shape top to bottom, and stretched only if that isn't enough.

Across the screen, x runs from 0 in the middle to 1 at an edge. The middle (x below `a`) is shown
at the picture's own scale; from there the scale falls steadily to `edge` at the screen's edge,
so nothing is ever narrowed by more than that. Gentle squeezes the outer 40 % of each side to at
most 80 %; Full the outer 50 % to at most 70 %. Up to reach(mode) times as much of the width
then fits; a picture that needs less is squeezed less, by the same shape, gentler.

The same shader widens a picture about a third narrower than the screen (4:3 on a 16:9 screen,
16:9 or 1.85:1 on a scope screen) to fill more of it, the other way round: the middle is stretched a little and evenly, and the stretch grows steadily
towards the edges. Keeping the middle quite as it is would need the edges stretched far too much,
so WIDEN gives each choice the middle's stretch with how much of the screen it fills.
"""

from __future__ import annotations

import math

from .bars import Framing
from .settings import SHADER_DIR

SHADER = SHADER_DIR / "vproc" / "nls.glsl"
MODES = ("off", "gentle", "full")
PROFILE = {"gentle": (0.6, 0.8), "full": (0.5, 0.7)}  # mode: (untouched share a, narrowest at the edge)
IDENTITY = {"nls_cx": 0.5, "nls_v": 0.5, "nls_a": 1.0, "nls_k": 0.0}
WIDEN_CHOICES = ("off", "partly", "fully")
WIDEN = {  # choice: (share of the screen's width filled, share of the middle stretched evenly, its stretch)
    "partly": (0.9, 0.4, 1.08),
    "fully": (1.0, 0.3, 1.15),
}


def _shown(a: float, k: float) -> float:
    """How much of the width fits on screen, as a share of what fits at the picture's own scale, for
    the middle `a` untouched and the scale falling by k per unit of x after it (k = 0: none)."""
    if abs(k) < 1e-9:
        return 1.0
    return a - math.log(1 - k * (1 - a)) / k  # k below 0: the scale rises instead, widening


def needs_shader(mode: str, widen: str) -> bool:
    return mode in PROFILE or widen in WIDEN


def reach(mode: str) -> float:
    """The most of the width NLS fits on screen, as a share of what fits without it."""
    if mode not in PROFILE:
        return 1.0
    a, edge = PROFILE[mode]
    return _shown(a, (1 - edge) / (1 - a))


def _k_for(a: float, shown: float) -> float:
    """The change in scale per unit of x, after the even middle `a`, that fits `shown` times the width
    (above 1: squeezed in; below 1: stretched out)."""
    low, high = -50.0, 0.999 / (1 - a)
    for _ in range(60):  # _shown rises with k: halve the gap until it's exact enough
        middle = (low + high) / 2
        low, high = (middle, high) if _shown(a, middle) < shown else (low, middle)
    return round((low + high) / 2, 6)


def params(mode: str, framing: Framing | None, width: int) -> dict[str, float]:
    """The shader's values for a framing on a frame `width` pixels wide."""
    if framing is None or width <= 0 or abs(framing.squeeze - 1.0) < 1e-4:
        return dict(IDENTITY)
    if framing.bend:  # widened: the middle evenly stretched, and more towards the edges
        a, middle = framing.bend
    elif mode in PROFILE and framing.squeeze > 1.0:  # squeezed in: the middle as it is
        a, middle = PROFILE[mode][0], 1.0
    else:
        return dict(IDENTITY)
    shown = framing.squeeze * middle  # the width shown, as a share of what the middle's scale would show
    span = framing.crop.w / 2 / width  # half the width that fills the screen, as a share of the frame's
    return {
        "nls_cx": round((framing.crop.x + framing.crop.w / 2) / width, 6),
        "nls_v": round(span / shown, 6),
        "nls_a": a,
        "nls_k": _k_for(a, shown),
    }


def shader_opts(values: dict[str, float]) -> str:
    """mpv's glsl-shader-opts for the shader's values."""
    return ",".join(f"{name}={value:g}" for name, value in values.items())
