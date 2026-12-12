"""Picture alignment: the picture moved or resized by a few of the display's pixels.

For a projector whose picture lands a little off the screen's frame, or a screen whose
masking sits a few pixels in: the picture moves across and up or down, and grows or
shrinks, by whole display pixels. It belongs to the display and screen, not to a preset,
so it's kept by itself and applies to everything shown, test patterns included.

mpv does the work with video-pan-x, video-pan-y and video-zoom, on top of the size and
place vproc's picture framing gives the picture; both are worked out again whenever
either changes, so a nudge stays the same number of pixels however the picture is framed.
"""

from __future__ import annotations

import json
import logging
import math
import os
from pathlib import Path
from typing import Any

log = logging.getLogger("vproc.alignment")

LIMIT = 200  # display pixels each way
NAMES = ("x", "y", "size")  # across (right is +), up/down (down is +), size (wider is +)


class Alignment:
    def __init__(self, path: Path):
        self.path = path
        self.x = self.y = self.size = 0
        self._load()

    def set(self, **changes: int) -> None:
        unknown = set(changes) - set(NAMES)
        if unknown:
            raise ValueError(f"unknown alignment: {', '.join(sorted(unknown))}")
        for name, value in changes.items():
            if not isinstance(value, int) or isinstance(value, bool) or abs(value) > LIMIT:
                raise ValueError(f"{name} must be a whole number of pixels from -{LIMIT} to {LIMIT}")
            setattr(self, name, value)
        self._save()

    def step(self, name: str, by: int) -> None:
        self.set(**{name: max(-LIMIT, min(LIMIT, getattr(self, name) + by))})

    def mpv_values(self, width: int, height: int, scale_x: float = 1.0, scale_y: float = 1.0) -> dict[str, float]:
        """mpv's pan and zoom for this display (its size in pixels) and the picture's framing (mpv's
        video-scale-x and -y). Pan counts in parts of the picture as shown, so the pixels are turned
        into those; zoom is a power of two, so a size in pixels becomes its log."""
        shown_w, shown_h = max(1.0, width * scale_x), max(1.0, height * scale_y)
        zoom = max(1.0, shown_w + self.size) / shown_w
        return {  # pan counts in parts of the picture once zoomed
            "video-pan-x": round(self.x / (shown_w * zoom), 6),
            "video-pan-y": round(self.y / (shown_h * zoom), 6),
            "video-zoom": round(math.log2(zoom), 6),
        }

    def to_dict(self) -> dict[str, Any]:
        return {"x": self.x, "y": self.y, "size": self.size, "limit": LIMIT}

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text())
            for name in NAMES:
                value = data.get(name, 0)
                if isinstance(value, int) and not isinstance(value, bool) and abs(value) <= LIMIT:
                    setattr(self, name, value)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as exc:
            log.error("could not read %s (%s); the picture stays where it is", self.path, exc)

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({name: getattr(self, name) for name in NAMES}, indent=2))
        os.replace(tmp, self.path)
