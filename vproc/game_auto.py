"""Game mode's Auto: follows an AudioControl Hyperion's input and its source's ALLM flag.

A console asks for low latency with ALLM, a flag in a packet it sends with its picture, but
the capture card doesn't pass that on, and the source may not be plugged into vproc at all
but into the AV processor in front of it. A Hyperion, though, can say which input it has
switched to (GET /api/atlas/input/active), and decodes the packets on that input, ALLM
included (GET /v1/hdmi/<n>/infoframes). So while game mode is on Auto, vproc asks it every
POLL seconds and turns game mode on while the input is one chosen as a game input, or
while the source on it asks for low latency.

A console only sends ALLM when the EDID it's given says the screen understands it, and a
Hyperion's own EDID may not, so choosing game inputs is what works everywhere; ALLM is a
bonus where it gets through. Input names come from the Hyperion's own labels, for the web
page. vproc only reads from the Hyperion; it never changes anything.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from .game import INPUTS

log = logging.getLogger("vproc.game_auto")

POLL = 2.0  # seconds between looks at the active input
ALLM_EVERY = 2  # look at its packets every this many polls (the Hyperion asks its HDMI chip for them)
NAMES_EVERY = 300.0  # seconds between re-reading the inputs' names
TIMEOUT = 3.0  # seconds for each request
MISSES = 3  # failed polls in a row before the Hyperion counts as out of reach

Fetch = Callable[[str], Any]


def _get_json(url: str) -> Any:
    with urllib.request.urlopen(url, timeout=TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8", "replace"))


def allm_requested(infoframes: Any) -> bool:
    """Whether the packets the Hyperion read on an input include an ALLM request: its HDMI Forum
    vendor-specific packet (VSHF), decoded, with ALLM enabled."""
    packets = infoframes.get("packets") if isinstance(infoframes, dict) else None
    for packet in packets if isinstance(packets, list) else []:
        if not isinstance(packet, dict) or packet.get("packetType") != "VSHF" or not packet.get("valid"):
            continue
        decoded = packet.get("decoded")
        if isinstance(decoded, dict) and str(decoded.get("ALLM", "")).strip().lower() in ("enabled", "on", "1"):
            return True
    return False


class InputWatch:
    """Asks a Hyperion which input it's on and whether its source wants low latency. on_change is
    called whenever either changes, or it goes in or out of reach."""

    def __init__(self, host: str, on_change: Callable[[], None], fetch: Fetch = _get_json):
        self.host = host.strip()
        self.on_change = on_change
        self.fetch = fetch
        self.input: int | None = None  # the input it's switched to, by number
        self.allm = False  # whether the source on it asks for low latency
        self.names: dict[int, str] = {}  # the inputs' own labels, where they have one
        self.reachable = False
        self._misses = 0
        self._polls = 0
        self._names_at = 0.0
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if self.host and not self.running:
            self._task = asyncio.create_task(self._run(), name="game auto")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def status(self) -> dict[str, Any]:
        return {
            "reachable": self.reachable,
            "input": self.input,
            "allm": self.allm,
            "names": {str(n): name for n, name in self.names.items()},
        }

    def name(self, number: int | None) -> str:
        """An input as the page shows it: "HDMI 3 · PS5", or just "HDMI 3"."""
        if number is None:
            return ""
        label = self.names.get(number, "")
        return f"HDMI {number} · {label}" if label else f"HDMI {number}"

    async def _get(self, path: str) -> Any:
        return await asyncio.to_thread(self.fetch, f"http://{self.host}{path}")

    async def _run(self) -> None:
        while True:
            await self.poll()
            await asyncio.sleep(POLL)

    async def poll(self) -> None:
        """One look at the Hyperion."""
        before = (self.input, self.allm, self.reachable)
        try:
            if time.monotonic() - self._names_at > NAMES_EVERY or not self._names_at:
                await self._read_names()
            active = await self._get("/api/atlas/input/active")
            number = active.get("activeVideoId") if isinstance(active, dict) else None
            self.input = number if isinstance(number, int) else None
            if self.input != before[0]:
                self._polls = 0  # a new input: look at its packets straight away
            if self.input in INPUTS and self._polls % ALLM_EVERY == 0:
                self.allm = allm_requested(await self._get(f"/v1/hdmi/{self.input}/infoframes"))
            elif self.input not in INPUTS:
                self.allm = False
            self._polls += 1
            self._misses = 0
            self.reachable = True
        except (OSError, urllib.error.URLError, ValueError) as exc:
            self._misses += 1
            if self._misses == MISSES:
                log.warning("game mode's Auto can't reach the Hyperion at %s (%s)", self.host, exc)
            if self._misses >= MISSES:
                self.reachable = False
        if (self.input, self.allm, self.reachable) != before:
            self.on_change()

    async def _read_names(self) -> None:
        names: dict[int, str] = {}
        for number in INPUTS:
            try:
                answer = await self._get(f"/api/atlas/input/name?inputId={number}")
            except (OSError, urllib.error.URLError, ValueError):
                continue
            name = answer.get("name") if isinstance(answer, dict) else None
            if isinstance(name, str) and name.strip() and name.strip().lower() != f"hdmi {number}":
                names[number] = name.strip()
        self.names = names
        self._names_at = time.monotonic()
