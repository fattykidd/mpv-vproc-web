"""Pattern generator: calibration software shows its patches through vproc.

Calibration software (DisplayCAL, Calman, ColourSpace and others) can drive an outside
pattern generator over the XML calibration protocol that DaVinci Resolve also speaks. The
software listens, on port 20002 by default, and the generator connects to it. Each message
is a 4-byte big-endian length and then a small XML document naming one patch:

    <calibration>
      <color red="512" green="512" blue="512" bits="10"/>
      <background red="0" green="0" blue="0" bits="10"/>
      <geometry x="0.45" y="0.45" cx="0.1" cy="0.1"/>
    </calibration>

Colours are RGB code values at the given bit depth (8 or 10), full range: 0 is black and
the top code white, so any video-level scaling is the software's own. The geometry is the
patch's top-left corner and size as fractions of the screen. Anything missing falls back
to a full-screen patch on black, and messages that can't be read are skipped. Software that
leaves the length out is understood too: the document is then read up to </calibration>.

The generator keeps trying to connect until it's turned off, since calibration software
only listens while it's measuring, and goes back to the source whenever the software lets
go of it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("vproc.pgen")

PORT = 20002
CONNECT_TIMEOUT = 3.0  # seconds to reach the software
RETRY = 2.0  # seconds between tries while it isn't listening
MAX_MESSAGE = 64 * 1024  # bytes; a patch is a few hundred
END = b"</calibration>"

Colour = tuple[float, float, float]  # 0 to 1 per R, G, B
_ELEMENT = re.compile(rb"<\s*(color|background|geometry)\b([^>]*)>", re.IGNORECASE)
_ATTRIBUTE = re.compile(rb"([A-Za-z]+)\s*=\s*[\"']([^\"']*)[\"']")


@dataclass(frozen=True)
class Patch:
    colour: Colour
    background: Colour
    window: tuple[float, float, float, float]  # left, top, width, height: fractions of the screen
    bits: int

    def to_dict(self) -> dict[str, Any]:
        top = (1 << self.bits) - 1
        return {"rgb": [round(c * top) for c in self.colour], "bits": self.bits,
                "background": [round(c * top) for c in self.background],
                "window": [round(v, 4) for v in self.window]}


def _number(attributes: dict[str, str], name: str, default: float) -> float:
    try:
        return float(attributes.get(name, default))
    except ValueError:
        return default


def parse(message: bytes) -> Patch | None:
    """A patch from one message, or None if it names none."""
    found: dict[str, dict[str, str]] = {}
    for tag, rest in _ELEMENT.findall(message):
        found[tag.decode().lower()] = {k.decode().lower(): v.decode() for k, v in _ATTRIBUTE.findall(rest)}
    if "color" not in found:
        return None

    def colour(attributes: dict[str, str], default_bits: int = 8) -> tuple[Colour, int]:
        bits = int(_number(attributes, "bits", default_bits))
        bits = bits if 1 <= bits <= 16 else default_bits
        top = (1 << bits) - 1
        return tuple(min(1.0, max(0.0, _number(attributes, c, 0) / top)) for c in ("red", "green", "blue")), bits

    patch_colour, bits = colour(found["color"])
    background, _ = colour(found.get("background", {}), bits)
    geometry = found.get("geometry", {})
    x, y = (min(1.0, max(0.0, _number(geometry, k, 0.0))) for k in ("x", "y"))
    width = min(1.0 - x, max(0.0, _number(geometry, "cx", 1.0)))
    height = min(1.0 - y, max(0.0, _number(geometry, "cy", 1.0)))
    return Patch(patch_colour, background, (x, y, width, height), bits)


async def read_message(reader: asyncio.StreamReader) -> bytes:
    """One message: a length and the XML after it, or (without a length) XML up to its end."""
    head = await reader.readexactly(4)
    if head.lstrip().startswith(b"<"):
        rest = await reader.readuntil(END)
        return head + rest
    length = int.from_bytes(head, "big")
    if not 0 < length <= MAX_MESSAGE:
        raise ValueError(f"a message of {length} bytes")
    return await reader.readexactly(length)


class PatternClient:
    """Connects to calibration software and passes on each patch it asks for. on_patch gets each
    patch; on_change is called whenever the connection comes or goes."""

    def __init__(self, on_patch: Callable[[Patch], None], on_change: Callable[[], None]):
        self.on_patch = on_patch
        self.on_change = on_change
        self.host = ""
        self.port = PORT
        self.connected = False
        self.patches = 0  # received since connecting
        self.last: Patch | None = None
        self.error: str | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self, host: str, port: int = PORT) -> None:
        self.host, self.port = host.strip(), port
        if self.host and not self.running:
            self._task = asyncio.create_task(self._run(), name="pattern generator")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if self.connected:
            self.connected = False
            self.on_change()

    def status(self) -> dict[str, Any]:
        state = "connected" if self.connected else "connecting" if self.running else "off"
        return {"state": state, "host": self.host, "port": self.port, "patches": self.patches,
                "last": self.last.to_dict() if self.last else None, "error": self.error}

    async def _run(self) -> None:
        while True:
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port),
                                                        CONNECT_TIMEOUT)
            except (OSError, TimeoutError) as exc:
                self.error = f"waiting for the calibration software at {self.host}:{self.port} ({exc})"
                await asyncio.sleep(RETRY)
                continue
            log.info("connected to calibration software at %s:%d", self.host, self.port)
            self.connected, self.patches, self.error = True, 0, None
            self.on_change()
            try:
                await self._follow(reader)
            finally:
                writer.close()
                with contextlib.suppress(OSError):
                    await writer.wait_closed()
                self.connected = False
                log.info("calibration software at %s:%d let go", self.host, self.port)
                self.on_change()
            await asyncio.sleep(RETRY)

    async def _follow(self, reader: asyncio.StreamReader) -> None:
        while True:
            try:
                message = await read_message(reader)
            except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
                return  # the software closed the connection
            except ValueError as exc:
                self.error = f"the calibration software sent something unreadable: {exc}"
                return
            patch = parse(message)
            if patch is None:
                continue
            self.patches += 1
            self.last = patch
            self.on_patch(patch)
