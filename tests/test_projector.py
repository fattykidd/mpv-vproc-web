"""The projector's light output over ADCP, against a simulated projector."""

import asyncio
import hashlib

import pytest

from vproc.projector import Adcp, AdcpError, Projector, answer, parse


class FakeProjector:
    """Speaks ADCP: greets with NOKEY or a challenge, then answers power_status and light_output_val, which
    is in tenths of the menu's Output, as on the XW series. `light` is the menu's Output."""

    def __init__(self, password="", power="on", light=50):
        self.password, self.power, self.raw = password, power, light * 10
        self.commands: list[str] = []
        self.server = None

    @property
    def light(self):
        return self.raw / 10

    async def start(self):
        self.server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def stop(self):
        self.server.close()
        await self.server.wait_closed()

    async def _client(self, reader, writer):
        async def say(line):
            writer.write(line.encode() + b"\r\n")
            await writer.drain()

        if self.password:
            await say("a1b2c3d4")
            reply = (await reader.readline()).decode().strip()
            if reply != hashlib.sha256(("a1b2c3d4" + self.password).encode()).hexdigest():
                await say("err_auth")
                writer.close()
                return
            await say("OK")
        else:
            await say("NOKEY")
        while line := (await reader.readline()).decode().strip():
            self.commands.append(line)
            if line == "power_status ?":
                await say(f'"{self.power}"')
            elif line == "light_output_val ?":
                await say(str(self.raw) if self.power == "on" else "err_inactive")
            elif line.startswith("light_output_val "):
                value = int(line.split()[1])
                if not 0 <= value <= 1000:
                    await say("err_val")
                else:
                    self.raw = value
                    await say("ok")
            else:
                await say("err_cmd")
        writer.close()


def run(coro):
    return asyncio.run(coro)


def test_answers_are_parsed_and_the_challenge_answered_as_sony_says():
    assert parse('"on"') == "on" and parse("70") == 70 and parse("ok") == "ok"
    assert answer("Projector", "abc") == hashlib.sha256(b"abcProjector").hexdigest()


@pytest.mark.parametrize("password", ["", "secret123"])
def test_commands_are_sent_after_signing_in(password):
    async def scenario():
        fake = FakeProjector(password=password)
        port = await fake.start()
        try:
            adcp = Adcp("127.0.0.1", password, port)
            assert await adcp.run("power_status ?", "light_output_val ?") == ["on", 500]
            with pytest.raises(AdcpError, match="err_cmd"):
                await adcp.run("lens_focus 3")
        finally:
            await fake.stop()
    run(scenario())


def test_a_wrong_or_missing_password_is_a_clear_error():
    async def scenario():
        fake = FakeProjector(password="secret123")
        port = await fake.start()
        try:
            with pytest.raises(AdcpError, match="asks for a password"):
                await Adcp("127.0.0.1", "", port).run("power_status ?")
            with pytest.raises(AdcpError, match="refused the password"):
                await Adcp("127.0.0.1", "wrong", port).run("power_status ?")
        finally:
            await fake.stop()
    run(scenario())


def test_the_light_for_whats_playing_is_set_only_with_the_projector_on():
    async def scenario():
        fake = FakeProjector(light=50)
        port = await fake.start()
        try:
            projector = Projector(f"127.0.0.1:{port}", sdr=60, hdr=100)
            await projector.signal(hdr=True)
            assert fake.raw == 1000 and projector.status()["light"] == 100  # sent in tenths, shown as the menu's
            fake.raw = 755  # the menu's 75.5, say from Home Assistant
            await projector.refresh()
            assert projector.status()["light"] == 76
            await projector.signal(hdr=False)
            assert fake.light == 60 and projector.status()["playing"] == "sdr"
            await projector.nudge(-5)
            assert fake.light == 55
            await projector.nudge(100)
            assert fake.light == 100  # no further than the projector goes

            fake.power = "standby"
            await projector.signal(hdr=False)
            assert fake.light == 100 and projector.status()["power"] == "standby"  # left alone while off
            assert projector.status()["error"] is None

            fake.power = "on"
            fake.commands.clear()
            projector.configure(f"127.0.0.1:{port}", "", None, 100)  # SDR: the projector's own
            await projector.signal(hdr=False)
            assert fake.commands == []  # not even asked
        finally:
            await fake.stop()
    run(scenario())


def test_an_unreachable_projector_is_reported_not_raised():
    async def scenario():
        projector = Projector("127.0.0.1:9", sdr=60)  # nothing listens there
        await projector.signal(hdr=False)
        assert "can't reach" in projector.status()["error"]
        assert Projector().status() is None  # none set
    run(scenario())
