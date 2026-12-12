"""Follows an AudioControl Hyperion's volume and audio signal, for On-screen info.

The Hyperion tells every listener about each change: a WebSocket on its web port at
/ws/state, sent {"request": "audio"}, answers with the complete audio state (power, volume,
mute, audio mode, format, sample rate, bit depth) and again whenever any of it changes,
with a heartbeat every 15 seconds or so. vproc only listens; it never changes anything.

The first state after connecting is what was already there, so it is only noted. After
that, a new volume or mute shows at once, and a new audio format once it has held for a
moment, since a stream starting up passes through "no signal" and partial readings first.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

log = logging.getLogger("vproc.hyperion")

PORT = 80
PATH = "/ws/state"
CONNECT_TIMEOUT = 10.0  # seconds to open the WebSocket
SILENCE = 30.0  # seconds without a message (heartbeats included) before the connection counts as dead
RETRY_MIN = 1.0  # seconds before reconnecting, doubled after each failure
RETRY_MAX = 30.0
STABLE_AFTER = 30.0  # a connection that lasted this long starts the next retry at RETRY_MIN
SIGNAL_SETTLE = 1.0  # seconds a new audio signal must hold before it's shown

# The Hyperion's volume is a percentage; its dB values, measured on the unit. 0-19 % has
# uneven steps; from there it's two straight lines, 20-95 % and 95-100 %.
LOW_DB = (-127.5, -121.5, -115.0, -108.5, -102.5, -96.0, -89.5, -83.5, -77.0, -70.5,
          -64.0, -63.5, -63.0, -62.0, -61.5, -60.5, -60.0, -59.0, -58.0, -57.5)


def volume_db(percent: float) -> float:
    """The Hyperion's volume in dB for its percentage."""
    pct = max(0.0, min(100.0, percent))
    if pct < len(LOW_DB):
        return LOW_DB[int(pct)]
    if pct <= 95:
        return -57.0 + (pct - 20) / 75 * 53.0
    return -4.0 + (pct - 95) / 5 * 4.0


@dataclass(frozen=True)
class AudioSignal:
    codec: str
    sample_rate: int  # Hz; 0 with no signal
    bit_depth: int

    @property
    def present(self) -> bool:
        return bool(self.codec) and self.sample_rate > 0 and self.codec.lower() not in {"unknown", "none", "no signal"}

    def describe(self) -> str:
        """e.g. "Dolby TrueHD Atmos · 48 kHz · 24-bit"."""
        parts = [self.codec, f"{self.sample_rate / 1000:g} kHz"]
        if self.bit_depth > 0:
            parts.append(f"{self.bit_depth}-bit")
        return " · ".join(parts)


class Listener(Protocol):
    def volume(self, percent: int, db: float, muted: bool) -> None: ...
    def audio(self, signal: AudioSignal, mode: str) -> None: ...


class Socket(Protocol):
    async def send(self, text: str) -> None: ...
    async def recv(self) -> str | bytes: ...
    async def close(self) -> None: ...


Connector = Callable[[str], Awaitable[Socket]]


async def _websocket(url: str) -> Socket:
    import websockets  # installed with uvicorn[standard]

    return await websockets.connect(url, open_timeout=CONNECT_TIMEOUT, ping_interval=None)


def _number(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(value)


class HyperionWatch:
    """Listens to one Hyperion and tells the listener what changed."""

    def __init__(self, host: str, listener: Listener, connect: Connector = _websocket):
        self.host = host.strip()
        self._listener = listener
        self._connect = connect
        self._task: asyncio.Task | None = None
        self._settling: asyncio.Task | None = None
        self.connected = False
        self.error: str | None = None
        self._state: dict[str, Any] | None = None  # the last state, None until one arrives on this connection
        self._shown: tuple[AudioSignal, str] | None = None  # the audio signal and mode last shown, or there at the start

    @property
    def url(self) -> str:
        return f"ws://{self.host}:{PORT}{PATH}" if ":" not in self.host else f"ws://{self.host}{PATH}"

    def start(self) -> None:
        if self.host and (self._task is None or self._task.done()):
            self._task = asyncio.create_task(self._run(), name="hyperion")

    async def stop(self) -> None:
        for task in (self._task, self._settling):
            if task and not task.done():
                task.cancel()
        await asyncio.gather(*(t for t in (self._task, self._settling) if t), return_exceptions=True)
        self._task = self._settling = None
        self.connected = False

    def status(self) -> dict[str, Any]:
        return {"host": self.host, "connected": self.connected, "error": self.error}

    # ------------------------------------------------------------------ connection

    async def _run(self) -> None:
        delay = RETRY_MIN
        while True:
            started = time.monotonic()
            try:
                await self._follow()
                reason = "the Hyperion closed the connection"
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - unreachable, refused, timed out, closed: all mean try again
                reason = str(exc) or type(exc).__name__
            self.connected = False
            if time.monotonic() - started >= STABLE_AFTER:
                delay = RETRY_MIN
            if reason != self.error:
                log.warning("Hyperion at %s: %s; trying again", self.host, reason)
            self.error = reason
            await asyncio.sleep(delay)
            delay = min(delay * 2, RETRY_MAX)

    async def _follow(self) -> None:
        async with asyncio.timeout(CONNECT_TIMEOUT):
            socket = await self._connect(self.url)
        try:
            await socket.send(json.dumps({"request": "audio"}))
            self._state = None
            self.connected = True
            if self.error:
                log.info("Hyperion at %s: listening again", self.host)
            self.error = None
            while True:
                async with asyncio.timeout(SILENCE):
                    message = await socket.recv()
                self.handle(message)
        finally:
            await socket.close()

    # ------------------------------------------------------------------ changes

    def handle(self, message: str | bytes) -> None:
        """One message from the Hyperion: a state, or a heartbeat."""
        try:
            data = json.loads(message)
            state = data.get("state") if isinstance(data, dict) else None
            if isinstance(state, str):
                state = json.loads(state)
        except ValueError:
            return
        if not isinstance(state, dict):
            return  # a heartbeat
        state.pop("timestamp", None)  # it changes every second on its own
        before, self._state = self._state, state
        if before is None:
            self._shown = (self._signal(state), self._mode(state))  # already on before vproc was listening
            return
        if state == before or state.get("power") is False:
            return

        volume, muted = _number(state.get("volume")), state.get("mute") is True
        if volume is not None and (volume != _number(before.get("volume")) or muted != (before.get("mute") is True)):
            self._listener.volume(volume, volume_db(volume), muted)

        signal = self._signal(state)
        if signal != self._signal(before) or self._mode(state) != self._mode(before):
            if self._settling and not self._settling.done():
                self._settling.cancel()
            self._settling = asyncio.get_running_loop().create_task(self._settle(), name="hyperion audio")

    async def _settle(self) -> None:
        """Shows the audio signal and mode once they have held for SIGNAL_SETTLE, if they're new."""
        await asyncio.sleep(SIGNAL_SETTLE)
        state = self._state or {}
        shown = (self._signal(state), self._mode(state))
        if shown[0].present and shown != self._shown:
            self._shown = shown
            self._listener.audio(*shown)

    @staticmethod
    def _mode(state: dict[str, Any]) -> str:
        mode = state.get("audio_mode")
        return mode.strip() if isinstance(mode, str) else ""

    @staticmethod
    def _signal(state: dict[str, Any]) -> AudioSignal:
        codec = state.get("audio_format")
        return AudioSignal(codec.strip() if isinstance(codec, str) else "",
                           _number(state.get("sample_rate")) or 0, _number(state.get("bit_depth")) or 0)
