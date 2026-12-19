"""The projector's light output, set over the network with Sony's ADCP.

Sony's recent projectors (the XW series among them) take text commands on TCP port 53595.
On connecting, the projector greets the controller with "NOKEY" when ADCP needs no password;
otherwise it sends a random string, and the controller answers with the SHA-256 of that string
followed by the projector's web administrator password, in hex. Then each command is a line
("light_output_val 70", "power_status ?") and each answer is a line too: "ok", a value
("on" in quotes, or a number), or an error ("err_cmd", "err_val", "err_inactive"...).

The XW series answers light_output_val in tenths of its menu's Output (the menu's 80 is 800), so
vproc turns one into the other both ways: its settings and the Picture menu use the menu's 0-100.

vproc sets the laser's Output (light_output_val) to the level chosen for what's playing: one
for SDR and one for HDR (LLDV counts as HDR), each left alone when not set. It's set once a new
signal has settled, and only with the projector on, so the projector's own menu stays in charge
the rest of the time. The Picture menu's Light output row changes it from the seat too, until
the next signal. A connection is opened for each exchange and closed after it: the projector
closes an idle one itself after a while anyway.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import time
from collections import deque
from typing import Any

log = logging.getLogger("vproc.projector")

PORT = 53595
TIMEOUT = 3.0  # seconds for connecting and for each answer
LIGHT = "light_output_val"
LIGHT_MIN, LIGHT_MAX = 0, 100  # the XW series' Output, as its menu shows it
LIGHT_SCALE = 10  # ADCP's light_output_val per step of the menu's Output


class AdcpError(Exception):
    """The projector couldn't be reached, refused the password, or refused a command."""


def answer(password: str, challenge: str) -> str:
    """The reply to the projector's challenge: SHA-256 of the challenge and then the password, in hex."""
    return hashlib.sha256((challenge + password).encode()).hexdigest()


def parse(reply: str) -> Any:
    """An answer as a value: a quoted string without its quotes, a number as one, else the text."""
    reply = reply.strip()
    if len(reply) >= 2 and reply[0] == reply[-1] == '"':
        return reply[1:-1]
    try:
        return int(reply)
    except ValueError:
        try:
            return float(reply)
        except ValueError:
            return reply


class Adcp:
    """One projector's ADCP: each call opens a connection, signs in, sends its commands and closes."""

    def __init__(self, host: str, password: str = "", port: int = PORT):
        self.host, self.password, self.port = host, password, port
        self._lock = asyncio.Lock()

    async def run(self, *commands: str) -> list[Any]:
        """Sends the commands in turn and returns their answers; raises AdcpError on any error."""
        async with self._lock:
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), TIMEOUT)
            except (OSError, asyncio.TimeoutError) as exc:
                raise AdcpError(f"can't reach {self.host}:{self.port} ({exc or 'timed out'})") from None
            try:
                greeting = await self._line(reader)
                if greeting != "NOKEY":
                    if not self.password:
                        raise AdcpError("the projector asks for a password (ADCP's Requires Authentication)")
                    await self._send(writer, answer(self.password, greeting))
                    if (await self._line(reader)).lower() != "ok":
                        raise AdcpError("the projector refused the password")
                answers = []
                for command in commands:
                    await self._send(writer, command)
                    reply = await self._line(reader)
                    if reply.startswith("err_"):
                        raise AdcpError(f"{command!r}: {reply}")
                    answers.append(parse(reply))
                return answers
            finally:
                writer.close()
                with contextlib.suppress(OSError, asyncio.TimeoutError):
                    await asyncio.wait_for(writer.wait_closed(), TIMEOUT)

    @staticmethod
    async def _send(writer: asyncio.StreamWriter, line: str) -> None:
        writer.write(line.encode() + b"\r\n")
        await writer.drain()

    @staticmethod
    async def _line(reader: asyncio.StreamReader) -> str:
        try:
            raw = await asyncio.wait_for(reader.readline(), TIMEOUT)
        except (OSError, asyncio.TimeoutError):
            raise AdcpError("the projector stopped answering") from None
        if not raw:
            raise AdcpError("the projector closed the connection")
        return raw.decode(errors="replace").strip()


ANSWERS_KEPT = 20  # Output commands timed, for how quickly the projector takes one


class Projector:
    """The laser's Output for what's playing, and what vproc last heard from the projector."""

    def __init__(self, host: str = "", password: str = "", sdr: int | None = None, hdr: int | None = None):
        self.adcp: Adcp | None = None
        self.sdr = self.hdr = None
        self.power: str | None = None
        self.light: int | None = None
        self.error: str | None = None
        self._answers: deque[float] = deque(maxlen=ANSWERS_KEPT)  # seconds each Output command took
        self.hdr_signal = False  # what's playing, as last told
        self.configure(host, password, sdr, hdr)

    def configure(self, host: str, password: str, sdr: int | None, hdr: int | None) -> None:
        host, _, port = host.strip().partition(":")  # "192.168.1.30", or with ADCP's port if it was changed
        port_number = int(port) if port.isdigit() else PORT
        if not self.adcp or (self.adcp.host, self.adcp.port, self.adcp.password) != (host, port_number, password):
            self.adcp = Adcp(host, password, port_number) if host else None
            self.power = self.light = self.error = None
        self.sdr, self.hdr = sdr, hdr

    @property
    def level(self) -> int | None:
        """The Output chosen for what's playing; None leaves the projector's own."""
        return self.hdr if self.hdr_signal else self.sdr

    async def signal(self, hdr: bool) -> None:
        """A new signal has settled: sets the Output chosen for it, if one is and the projector is on."""
        self.hdr_signal = hdr
        if self.adcp and self.level is not None:
            await self.set_light(self.level)

    async def set_light(self, value: int) -> None:
        """Sets the laser's Output, if the projector is on; what it reports back is kept for status()."""
        value = max(LIGHT_MIN, min(LIGHT_MAX, int(value)))
        if not await self.refresh() or self.light == value:
            return
        try:
            await self.adcp.run(f"{LIGHT} {value * LIGHT_SCALE}")
        except AdcpError as exc:
            self._failed(exc)
            return
        self.light = value
        log.info("projector light output set to %d (%s)", value, "HDR" if self.hdr_signal else "SDR")

    async def set_output(self, value: int) -> bool:
        """Sets the Output straight away, without first asking whether the projector is on: for dimming,
        which only runs with it on and changes it often. True if the projector took it."""
        if not self.adcp:
            return False
        value = max(LIGHT_MIN, min(LIGHT_MAX, int(value)))
        started = time.monotonic()
        try:
            await self.adcp.run(f"{LIGHT} {value * LIGHT_SCALE}")
        except AdcpError as exc:
            self._failed(exc)
            return False
        self._answers.append(time.monotonic() - started)
        self.light, self.error = value, None
        return True

    def answer_ms(self) -> int | None:
        """How long the projector usually takes to answer an Output command (the median of the last
        few), from sending it to its "ok": how much sooner than a bright frame the laser must be asked."""
        if not self._answers:
            return None
        answers = sorted(self._answers)
        return round(1000 * answers[len(answers) // 2])

    async def nudge(self, by: int) -> None:
        """Moves the Output by steps from where it is now (the Picture menu)."""
        if await self.refresh() and self.light is not None:
            await self.set_light(self.light + by)

    async def refresh(self) -> bool:
        """Asks the projector whether it's on and, if it is, its Output. True when it's on and answered."""
        if not self.adcp:
            return False
        try:
            (power,) = await self.adcp.run("power_status ?")
            self.power = str(power)
            if self.power != "on":  # in standby it doesn't answer for the laser
                self.light, self.error = None, None
                return False
            (light,) = await self.adcp.run(f"{LIGHT} ?")
            self.light = round(light / LIGHT_SCALE) if isinstance(light, (int, float)) else None
            self.error = None
            return True
        except AdcpError as exc:
            self._failed(exc)
            return False

    def _failed(self, exc: AdcpError) -> None:
        if str(exc) != self.error:
            log.warning("projector: %s", exc)
        self.error = str(exc)

    def status(self) -> dict[str, Any] | None:
        if not self.adcp:
            return None
        return {"host": self.adcp.host, "power": self.power, "light": self.light, "error": self.error,
                "sdr": self.sdr, "hdr": self.hdr, "playing": "hdr" if self.hdr_signal else "sdr",
                "range": [LIGHT_MIN, LIGHT_MAX], "answer_ms": self.answer_ms()}
