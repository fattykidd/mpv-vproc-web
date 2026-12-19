"""Display modes for mpv's Vulkan direct-display output (--gpu-context=displayvk).

mpv selects Vulkan display modes by their index in the driver's list, not by
resolution and refresh rate, so vproc asks mpv for the list and looks up the
index of the mode it wants.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

log = logging.getLogger("vproc.displays")

_DISPLAY = re.compile(r"^\s*Display\s+(\d+)\b")
_MODE = re.compile(r"^\s*Mode\s+(\d+):\s*(\d+)x(\d+)\s*\(([\d.]+)\s*Hz\)")
_SPEC = re.compile(r"^(\d+)x(\d+)(?:@([\d.]+))?$")

# Two rates closer than this are the same mode (23.976 vs 23.9760239...).
RATE_TOLERANCE = 0.02
# A rate this close (as a fraction) is an acceptable stand-in when the display lacks the
# exact one: 24 -> 23.976, 60 -> 59.94 (0.1 % apart). Far better than a different rate
# altogether, which makes motion uneven all the time.
NEAR_RATE = 0.0015


@dataclass(frozen=True)
class DisplayMode:
    index: int
    width: int
    height: int
    refresh: float

    @property
    def label(self) -> str:
        return f"{self.width}x{self.height}@{self.refresh:.3f}".rstrip("0").rstrip(".")


def parse_vulkan_modes(text: str, display: int = 0) -> list[DisplayMode]:
    """Reads the output of `mpv --vulkan-display-mode=help` for one display."""
    modes: list[DisplayMode] = []
    current = 0
    for line in text.splitlines():
        if m := _DISPLAY.match(line):
            current = int(m.group(1))
        elif (m := _MODE.match(line)) and current == display:
            modes.append(DisplayMode(int(m.group(1)), int(m.group(2)), int(m.group(3)), float(m.group(4))))
    return modes


def find_mode(modes: list[DisplayMode], spec: str, near: bool = False) -> DisplayMode | None:
    """The first mode matching "WIDTHxHEIGHT" or "WIDTHxHEIGHT@RATE".

    With near=True and no exact match, the closest rate within NEAR_RATE stands in.
    """
    m = _SPEC.match(spec.strip())
    if not m:
        return None
    width, height = int(m.group(1)), int(m.group(2))
    rate = float(m.group(3)) if m.group(3) else None
    candidates = [d for d in modes if d.width == width and d.height == height]
    if rate is None:
        return max(candidates, key=lambda d: d.refresh, default=None)
    exact = next((d for d in candidates if abs(d.refresh - rate) < RATE_TOLERANCE), None)
    if exact or not near:
        return exact
    close = [d for d in candidates if abs(d.refresh - rate) <= rate * NEAR_RATE]
    return min(close, key=lambda d: abs(d.refresh - rate), default=None)


def wider_mode(modes: list[DisplayMode], spec: str) -> DisplayMode | None:
    """A wider mode of the same height with exactly the rate in "WIDTHxHEIGHT@RATE", for when the display
    lacks that rate at that size: a projector may offer 24.000 Hz only at 4096x2160, not 3840x2160."""
    m = _SPEC.match(spec.strip())
    if not (m and m.group(3)) or find_mode(modes, spec):
        return None
    width, height, rate = int(m.group(1)), int(m.group(2)), float(m.group(3))
    wider = [d for d in modes if d.height == height and d.width > width and abs(d.refresh - rate) < RATE_TOLERANCE]
    return min(wider, key=lambda d: d.width, default=None)


async def probe_vulkan_modes(mpv_bin: str, gpu_api: str, display: int = 0, timeout: float = 15.0) -> list[DisplayMode]:
    """Asks mpv which modes the display offers. Needs the display to be free."""
    args = [
        mpv_bin, "--no-config", "--vo=gpu-next", f"--gpu-api={gpu_api}", "--gpu-context=displayvk",
        "--vulkan-display-mode=help",
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except (OSError, asyncio.TimeoutError) as exc:
        log.warning("could not list the display's modes: %s", exc)
        return []
    modes = parse_vulkan_modes(out.decode(errors="replace"), display)
    if not modes:
        log.warning("mpv listed no display modes for display %d", display)
    return modes
