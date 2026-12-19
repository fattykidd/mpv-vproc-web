"""Game mode: less delay for games, laid over whichever preset is active.

Together, the changes take vproc as close to passing a game through untouched as it can get: a game
still goes through capture, mpv and the graphics card, whose own delay stays, but nothing is added on
top of it. Some changes are settings laid over the preset; the rest (render-ahead, the picture as it
comes, vproc's own shaders, the laser) are things the processor skips while they're on.

Game mode is Off, On or Auto. Off and On are a switch, flipped from the web page or by a
remote's activities. Auto follows the AV processor: the capture card doesn't pass on a
console's "this is a game" flag (ALLM), but an AudioControl Hyperion knows which input it
has switched to and what that input is sending, so with Auto game mode is on while the
Hyperion is on one of the inputs chosen as game inputs, or while its source asks for low
latency (see game_auto.py). It never edits a preset: while it's on, the changes chosen
below override the active preset's values, and turning it off puts the preset back
exactly. The mode, the game inputs and the chosen changes are kept in /data/game.json.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .settings import Value

log = logging.getLogger("vproc.game")

RENDER_AHEAD = "render_ahead"
AS_IT_COMES = "as_it_comes"
NO_OWN_SHADERS = "no_own_shaders"
LASER_ALONE = "laser_alone"
MODES = ("off", "on", "auto")
INPUTS = range(1, 8)  # a Hyperion's HDMI inputs, by number


@dataclass(frozen=True)
class Change:
    key: str
    label: str
    help: str
    values: dict[str, Value]  # settings it overrides; empty for those the processor skips itself
    default: bool = True  # on until changed


CHANGES: tuple[Change, ...] = (
    Change(RENDER_AHEAD, "Render one frame ahead",
           "The graphics card prepares 1 frame ahead instead of the Render-ahead setting: one or two frames "
           "less delay (17–33 ms at 60 Hz). Turning game mode on or off then restarts the output, about a "
           "second of black.", {}),
    Change("light_scaling", "Lighter scaling",
           "Spline36 instead of the preset's scalers. Keeps rendering well inside a frame at 60 Hz and above, "
           "so frames aren't dropped with only one frame of render-ahead.",
           {"scale": "spline36", "cscale": "spline36", "dscale": "mitchell"}),
    Change("no_chroma_shader", "Chroma shader off",
           "Skips the chroma shader, the heaviest single step.", {"glsl-shaders": "off"}),
    Change("no_deband", "Debanding off", "Skips debanding.", {"deband": False}),
    Change("quick_adaptation", "Quick adaptation",
           "HDR brightness follows the picture within a few frames (Adaptation +4), so it keeps up with fast "
           "camera moves instead of easing in.",
           {"hdr-peak-decay-rate": 5.0, "hdr-scene-threshold-low": 0.6, "hdr-scene-threshold-high": 1.8}),
    Change("fastest_scaling", "Fastest scaling",
           "Bilinear for every scaler: the least time on the graphics card, and softer than Lighter scaling, "
           "which it takes the place of.",
           {"scale": "bilinear", "cscale": "bilinear", "dscale": "bilinear"}, default=False),
    Change(AS_IT_COMES, "Picture as it comes",
           "No enlarging, filling or widening, and no moving the picture for subtitles: the whole frame as it "
           "arrives, so a HUD at the edges stays and nothing eases in mid-game.", {}),
    Change(NO_OWN_SHADERS, "vproc's shaders off",
           "No NLS, widening or 8-point geometry, so the picture isn't resampled again after scaling.", {}),
    Change(LASER_ALONE, "Laser left alone",
           "No dimming for dark scenes: the projector stays at its Light output for the signal.", {}),
    Change("fixed_tone_mapping", "Fixed tone mapping",
           "HDR is tone-mapped from the game's own metadata instead of measuring every frame. Many games send "
           "unreliable metadata, so it may look too dim or too bright.", {"hdr-compute-peak": "no"}, default=False),
)
BY_KEY = {c.key: c for c in CHANGES}


class GameMode:
    def __init__(self, path: Path):
        self.path = path
        self.mode = "off"
        self.inputs: list[int] = []  # inputs that turn it on in Auto
        self.on = False  # whether it's on now: On, or Auto with a game on the AV processor
        self._auto = False  # what Auto last found
        self.enabled: dict[str, bool] = {c.key: c.default for c in CHANGES}
        self._load()

    def overrides(self) -> dict[str, Value]:
        """The settings game mode puts over the active preset (none while it's off)."""
        values: dict[str, Value] = {}
        if self.on:
            for change in CHANGES:
                if self.enabled[change.key]:
                    values.update(change.values)
        return values

    def skips(self, key: str) -> bool:
        """Whether game mode is on with this change chosen."""
        return self.on and self.enabled[key]

    def swapchain_depth(self, normal: int) -> int:
        return min(normal, 1) if self.on and self.enabled[RENDER_AHEAD] else normal

    def update(self, on: bool | None = None, changes: dict[str, bool] | None = None, mode: str | None = None,
               inputs: list[int] | None = None) -> None:
        """on is the switch (the remote's, or an older client's): it sets the mode to On or Off."""
        unknown = set(changes or {}) - set(BY_KEY)
        if unknown:
            raise ValueError(f"unknown game mode change: {', '.join(sorted(unknown))}")
        if mode is not None and mode not in MODES:
            raise ValueError(f"game mode is one of {', '.join(MODES)}, not {mode!r}")
        if inputs is not None and not set(inputs) <= set(INPUTS):
            raise ValueError(f"game inputs are numbered {INPUTS.start} to {INPUTS.stop - 1}")
        if on is not None:
            mode = "on" if on else "off"
        if mode is not None:
            self.mode = mode
        if inputs is not None:
            self.inputs = sorted(set(inputs))
        self.enabled.update(changes or {})
        self._settle()
        self._save()

    def follow(self, wanted: bool) -> bool:
        """What Auto found on the AV processor. Returns whether game mode is now on."""
        self._auto = wanted
        self._settle()
        return self.on

    def _settle(self) -> None:
        self.on = self.mode == "on" or (self.mode == "auto" and self._auto)

    def to_dict(self) -> dict[str, Any]:
        return {
            "on": self.on,
            "mode": self.mode,
            "inputs": self.inputs,
            "changes": [{"key": c.key, "label": c.label, "help": c.help, "enabled": self.enabled[c.key]}
                        for c in CHANGES],
        }

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text())
            mode = data.get("mode")
            self.mode = mode if mode in MODES else "on" if data.get("on") else "off"  # older files kept only on
            self.inputs = sorted({i for i in data.get("inputs", []) if isinstance(i, int) and i in INPUTS})
            self._settle()
            saved = data.get("changes", {})
            self.enabled.update({k: bool(v) for k, v in saved.items() if k in BY_KEY})
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as exc:
            log.error("could not read %s (%s); game mode starts off", self.path, exc)

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"mode": self.mode, "inputs": self.inputs, "changes": self.enabled}, indent=2))
        os.replace(tmp, self.path)
