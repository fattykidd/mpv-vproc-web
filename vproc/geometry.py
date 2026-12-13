"""8-point geometry: the picture's corners and the middles of its edges moved by display pixels.

For a projector that can't sit square to its screen (shelf-mounted, off to one side), or a
screen that isn't quite flat: each of eight points (the four corners and the four edges'
middles) moves across and up or down, and the picture between them follows smoothly, so its
edges can be laid along the screen's frame, bowed edges included. Like Picture alignment it
belongs to the display and screen, not to a preset, so it's kept by itself and applies to
everything shown, test patterns included.

vproc's own shader (shaders/vproc/geometry.glsl) does the work on the finished picture, after
scaling, so a point moves the same number of display pixels however the picture is framed.
Every pixel is resampled, which softens the picture very slightly: with every point at 0 the
shader isn't loaded at all.

Between the points the picture follows the usual eight-point (serendipity) quadratic: along an
edge a curve through its three points, and inside a blend of the edges, so moving an edge's
middle bows that edge and moving a corner tilts the two edges that meet there.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from .settings import SHADER_DIR

log = logging.getLogger("vproc.geometry")

SHADER = SHADER_DIR / "vproc" / "geometry.glsl"
LIMIT = 200  # display pixels each way
# The points clockwise from the top left, with where each sits across and down the picture (-1 to 1).
POINTS: dict[str, tuple[str, int, int]] = {
    "tl": ("Top left", -1, -1),
    "t": ("Top", 0, -1),
    "tr": ("Top right", 1, -1),
    "r": ("Right", 1, 0),
    "br": ("Bottom right", 1, 1),
    "b": ("Bottom", 0, 1),
    "bl": ("Bottom left", -1, 1),
    "l": ("Left", -1, 0),
}


class Geometry:
    def __init__(self, path: Path):
        self.path = path
        self.points: dict[str, tuple[int, int]] = {name: (0, 0) for name in POINTS}
        self._load()

    @property
    def active(self) -> bool:
        return any(point != (0, 0) for point in self.points.values())

    def set(self, name: str, x: int | None = None, y: int | None = None) -> None:
        """Moves a point to x across (right +) and y down (down +), in display pixels."""
        if name not in POINTS:
            raise ValueError(f"unknown point {name!r}; expected one of {', '.join(POINTS)}")
        old_x, old_y = self.points[name]
        new = (old_x if x is None else x, old_y if y is None else y)
        for axis, value in zip("xy", new):
            if not isinstance(value, int) or isinstance(value, bool) or abs(value) > LIMIT:
                raise ValueError(f"{axis} must be a whole number of pixels from -{LIMIT} to {LIMIT}")
        self.points[name] = new
        self._save()

    def step(self, name: str, axis: str, by: int) -> None:
        x, y = self.points[name]
        if axis == "x":
            self.set(name, x=max(-LIMIT, min(LIMIT, x + by)))
        else:
            self.set(name, y=max(-LIMIT, min(LIMIT, y + by)))

    def reset(self) -> None:
        self.points = {name: (0, 0) for name in POINTS}
        self._save()

    def moved(self) -> int:
        """How many points are moved."""
        return sum(1 for p in self.points.values() if p != (0, 0))

    def params(self) -> dict[str, float]:
        """The shader's values: each point's move, in display pixels."""
        values: dict[str, float] = {}
        for name, (x, y) in self.points.items():
            values[f"geo_{name}_x"], values[f"geo_{name}_y"] = float(x), float(y)
        return values

    def move_at(self, u: float, v: float) -> tuple[float, float]:
        """How far the picture at (u, v) moves, in display pixels: across the picture u and v run from
        -1 to 1, left to right and top to bottom. The shader works it out the same way."""
        x = y = 0.0
        for name, (dx, dy) in self.points.items():
            pu, pv = POINTS[name][1:]
            if pu and pv:  # a corner
                share = (1 + u * pu) * (1 + v * pv) * (u * pu + v * pv - 1) / 4
            elif pu:  # the middle of a side edge
                share = (1 + u * pu) * (1 - v * v) / 2
            else:  # the middle of the top or bottom
                share = (1 - u * u) * (1 + v * pv) / 2
            x, y = x + dx * share, y + dy * share
        return x, y

    def to_dict(self) -> dict[str, Any]:
        return {"points": {name: {"label": POINTS[name][0], "x": x, "y": y} for name, (x, y) in self.points.items()},
                "moved": self.moved(), "limit": LIMIT}

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text())
            for name in POINTS:
                point = data.get(name, [0, 0])
                if (isinstance(point, list) and len(point) == 2
                        and all(isinstance(v, int) and not isinstance(v, bool) and abs(v) <= LIMIT for v in point)):
                    self.points[name] = (point[0], point[1])
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as exc:
            log.error("could not read %s (%s); the picture keeps its own shape", self.path, exc)

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({name: list(point) for name, point in self.points.items()}, indent=2))
        os.replace(tmp, self.path)
