"""The pattern generator: reading calibration software's patches, and staying connected to it."""

import asyncio

import pytest

from vproc import pgen
from vproc.pgen import PatternClient, parse

XML = ('<?xml version="1.0" encoding="utf-8"?><calibration><color red="{r}" green="{g}" blue="{b}" bits="{bits}"/>'
       '<background red="0" green="0" blue="0" bits="{bits}"/>'
       '<geometry x="{x}" y="{y}" cx="{cx}" cy="{cy}"/></calibration>')


def message(r=512, g=512, b=512, bits=10, x=0.45, y=0.45, cx=0.1, cy=0.1, framed=True) -> bytes:
    xml = XML.format(r=r, g=g, b=b, bits=bits, x=x, y=y, cx=cx, cy=cy).encode()
    return (len(xml).to_bytes(4, "big") + xml) if framed else xml


def test_a_patch_is_read_from_its_xml():
    patch = parse(message(1023, 512, 0, x=0.45, y=0.45, cx=0.1, cy=0.1)[4:])
    assert patch.colour == pytest.approx((1.0, 512 / 1023, 0.0)) and patch.bits == 10
    assert patch.window == pytest.approx((0.45, 0.45, 0.1, 0.1))
    assert patch.to_dict() == {"rgb": [1023, 512, 0], "bits": 10, "background": [0, 0, 0],
                               "window": [0.45, 0.45, 0.1, 0.1]}


def test_missing_parts_fall_back_to_a_full_field_on_black():
    patch = parse(b"<calibration><color red='255' green='128' blue='0'/></calibration>")
    assert patch.bits == 8 and patch.window == (0.0, 0.0, 1.0, 1.0) and patch.background == (0.0, 0.0, 0.0)
    # The background takes the patch's bit depth when it doesn't give its own.
    grey = parse(b'<calibration><color red="1023" green="1023" blue="1023" bits="10"/>'
                 b'<background red="512" green="512" blue="512"/></calibration>')
    assert grey.background == pytest.approx((512 / 1023,) * 3)


def test_nonsense_is_kept_in_bounds_or_skipped():
    assert parse(b"<calibration/>") is None and parse(b"hello") is None
    patch = parse(message(5000, -3, "x", x=0.95, cx=0.5, y=-1, cy=2)[4:])
    assert patch.colour == (1.0, 0.0, 0.0)  # clamped, and an unreadable value as 0
    assert patch.window == pytest.approx((0.95, 0.0, 0.05, 1.0))  # kept on the screen


class FakeSoftware:
    """Calibration software listening for a generator, sending what it's told to."""

    def __init__(self) -> None:
        self.server: asyncio.Server | None = None
        self.writers: list[asyncio.StreamWriter] = []

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.writers.append(writer)

    async def send(self, data: bytes) -> None:
        self.writers[-1].write(data)
        await self.writers[-1].drain()

    def let_go(self) -> None:
        self.writers[-1].close()

    async def stop(self) -> None:
        for writer in self.writers:
            writer.close()
        self.server.close()
        await self.server.wait_closed()


async def until(condition, timeout=3.0):
    for _ in range(int(timeout / 0.02)):
        if condition():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("timed out")


def test_it_connects_takes_patches_and_keeps_waiting_after_the_software_lets_go(monkeypatch):
    monkeypatch.setattr(pgen, "RETRY", 0.05)

    async def scenario():
        software = FakeSoftware()
        port = await software.start()
        patches, changes = [], []
        client = PatternClient(patches.append, lambda: changes.append(client.connected))
        client.start("127.0.0.1", port)
        try:
            await until(lambda: client.connected)
            await software.send(message(100, 200, 300) + message(1, 2, 3, framed=False) + message(4, 5, 6))
            await until(lambda: len(patches) == 3)
            assert patches[0].to_dict()["rgb"] == [100, 200, 300] and patches[1].to_dict()["rgb"] == [1, 2, 3]
            assert client.status()["state"] == "connected" and client.status()["patches"] == 3
            software.let_go()  # a measurement run finished
            await until(lambda: not client.connected)
            assert client.status()["state"] == "connecting"  # and it waits for the next run
            await until(lambda: client.connected)  # which it joins by itself
            assert changes[:3] == [True, False, True]
        finally:
            await client.stop()
            await software.stop()
        assert client.status()["state"] == "off"

    asyncio.run(scenario())


def test_a_runaway_length_ends_the_connection_with_a_reason(monkeypatch):
    monkeypatch.setattr(pgen, "RETRY", 5.0)

    async def scenario():
        software = FakeSoftware()
        port = await software.start()
        client = PatternClient(lambda patch: None, lambda: None)
        client.start("127.0.0.1", port)
        try:
            await until(lambda: client.connected)
            await software.send((10**9).to_bytes(4, "big"))
            await until(lambda: not client.connected)
            assert "unreadable" in client.status()["error"]
        finally:
            await client.stop()
            await software.stop()

    asyncio.run(scenario())


def test_nobody_listening_is_waited_for(monkeypatch):
    monkeypatch.setattr(pgen, "RETRY", 0.05)

    async def scenario():
        client = PatternClient(lambda patch: None, lambda: None)
        client.start("127.0.0.1", 1)  # nothing there
        await asyncio.sleep(0.2)
        assert client.status()["state"] == "connecting" and "waiting for" in client.status()["error"]
        await client.stop()

    asyncio.run(scenario())
