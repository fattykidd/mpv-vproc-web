"""Announces vproc on the local network (mDNS), so remotes and apps find it by name.

With Announce on the network switched on, vproc publishes a _vproc._tcp service: its web
page and API's port, with a few facts in the service's TXT record (vproc's version, where
the API and its self-description are, and whether the API needs a token). Anything that
browses for _vproc._tcp then finds it without being given an address. Switched off, which is
the default, nothing is announced.
"""

from __future__ import annotations

import logging
import socket
from typing import Any

log = logging.getLogger("vproc.announce")

SERVICE = "_vproc._tcp.local."


def local_address() -> str | None:
    """This machine's address on the local network: the one it would reach the network from.
    Opening a UDP socket sends nothing; it only picks the route."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))  # a documentation address: never answered, never needed
            return probe.getsockname()[0]
    except OSError:
        return None


def txt_record(version: str, token_required: bool) -> dict[str, str]:
    return {"version": version, "api": "/api", "describe": "/api/describe", "token": "yes" if token_required else "no"}


class Announcer:
    def __init__(self, port: int, version: str, token_required: bool, zeroconf_factory: Any = None):
        self.port = port
        self.version = version
        self.token_required = token_required
        self._factory = zeroconf_factory
        self._zeroconf: Any = None
        self._info: Any = None
        self.error: str | None = None

    @property
    def announcing(self) -> bool:
        return self._info is not None

    async def set(self, on: bool) -> None:
        if on and not self.announcing:
            await self._start()
        elif not on and self.announcing:
            await self.stop()

    async def _start(self) -> None:
        address = local_address()
        if address is None:
            self.error = "no network address found"
            log.warning("not announcing vproc: %s", self.error)
            return
        try:
            # zeroconf comes with the remote integration's library.
            from zeroconf import ServiceInfo
            from zeroconf.asyncio import AsyncZeroconf

            host = socket.gethostname().split(".")[0] or "vproc"
            self._zeroconf = (self._factory or AsyncZeroconf)()
            info = ServiceInfo(SERVICE, f"vproc on {host}.{SERVICE}", port=self.port,
                               properties=txt_record(self.version, self.token_required),
                               server=f"{host}.local.", parsed_addresses=[address])
            await self._zeroconf.async_register_service(info)
        except Exception as exc:  # noqa: BLE001 - no library, a name clash, no multicast: say so and carry on
            self.error = str(exc) or type(exc).__name__
            log.warning("could not announce vproc on the network: %s", self.error)
            await self._close()
            return
        self._info, self.error = info, None
        log.info("announcing vproc on the network as %s (%s:%d)", info.name, address, self.port)

    async def stop(self) -> None:
        if self._info is not None and self._zeroconf is not None:
            try:
                await self._zeroconf.async_unregister_service(self._info)
            except Exception as exc:  # noqa: BLE001 - going away regardless
                log.debug("unannouncing: %s", exc)
        self._info = None
        await self._close()

    async def _close(self) -> None:
        if self._zeroconf is not None:
            try:
                await self._zeroconf.async_close()
            except Exception as exc:  # noqa: BLE001
                log.debug("closing zeroconf: %s", exc)
        self._zeroconf = None

    def status(self) -> dict[str, Any]:
        return {"announcing": self.announcing, "service": SERVICE, "error": self.error}
