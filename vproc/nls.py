"""NLS (non-linear stretch): an enlarged picture's stretch taken up towards its edges.

Enlarging a scope film on a 16:9 screen stretches it taller, and past a few per cent faces
start to look narrow. With NLS on, vproc's own shader (shaders/vproc/nls.glsl) bends the
picture so its middle keeps its true shape and the stretch goes where it shows least, near
the top and bottom. That makes more stretch acceptable, so with NLS each picture size may
stretch NLS_ROOM times as far, and cuts less from the sides for the same size.

Gentle gives the middle back half the stretch (in proportion: the square root); Full gives
it all back, up to what the shader can do without folding the picture (1.5).
"""

from __future__ import annotations

from .bars import Enlarge
from .settings import SHADER_DIR

SHADER = SHADER_DIR / "vproc" / "nls.glsl"
MODES = ("off", "gentle", "full")
SHARE = {"gentle": 0.5, "full": 1.0}  # how much of the stretch the middle gives back, as a power
NLS_ROOM = 2.5  # how much further each size may stretch with NLS
MOST = 1.5  # the shader's limit before the picture would fold
IDENTITY = {"nls_cy": 0.5, "nls_hy": 0.5, "nls_y": 1.0, "nls_cx": 0.5, "nls_hx": 0.5, "nls_x": 1.0}


def limits(enlarge: Enlarge | None, mode: str) -> Enlarge | None:
    """A picture size's limits with NLS: the same cut, NLS_ROOM times the stretch."""
    if enlarge is None or mode not in SHARE:
        return enlarge
    return Enlarge(cut=enlarge.cut, stretch=round(enlarge.stretch * NLS_ROOM, 4))


def params(mode: str, stretch: float, rows: tuple[int, int] | None, height: int) -> dict[str, float]:
    """The shader's values for a picture stretched taller by `stretch` (mpv's video-scale-y over -x),
    whose rows run from rows[0] to rows[1] of a frame `height` rows tall."""
    if mode not in SHARE or stretch <= 1.0 or not rows or height <= 0 or rows[1] <= rows[0]:
        return dict(IDENTITY)
    top, bottom = rows
    return {
        **IDENTITY,
        "nls_cy": round((top + bottom) / 2 / height, 5),
        "nls_hy": round((bottom - top) / 2 / height, 5),
        "nls_y": round(min(MOST, stretch ** SHARE[mode]), 4),
    }


def shader_opts(values: dict[str, float]) -> str:
    """mpv's glsl-shader-opts for the shader's values."""
    return ",".join(f"{name}={value:g}" for name, value in values.items())
