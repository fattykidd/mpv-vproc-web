"""Game mode's Auto: reading a Hyperion's active input, its names and its source's ALLM flag."""

import asyncio
import urllib.error

from vproc.game_auto import MISSES, InputWatch, allm_requested


def infoframes(allm: str | None) -> dict:
    """What the Hyperion's /v1/hdmi/<n>/infoframes holds, trimmed to what matters here."""
    packets = [{"packetType": "AVI", "valid": True, "decoded": {"VIC": "97"}}]
    if allm is not None:
        packets.append({"packetType": "VSHF", "valid": True, "decoded": {"ALLM": allm, "Version": "1"}})
    else:  # no HDMI Forum packet: the Hyperion still lists one, empty and not valid
        packets.append({"packetType": "VSHF", "valid": False, "decoded": {"ALLM": "Disabled"}})
    return {"port": "3", "success": True, "packets": packets}


class FakeHyperion:
    def __init__(self) -> None:
        self.active = 1
        self.allm = {3: "Enabled"}
        self.names = {1: "CoreELEC", 3: "PS5", 4: "HDMI 4"}
        self.down = False
        self.asked: list[str] = []

    def __call__(self, url: str):
        path = url.split("192.168.1.9", 1)[1]
        self.asked.append(path)
        if self.down:
            raise urllib.error.URLError("no route to host")
        if path == "/api/atlas/input/active":
            return {"input": f"HDMI {self.active}", "activeVideoId": self.active}
        if path.startswith("/api/atlas/input/name?inputId="):
            number = int(path.rsplit("=", 1)[1])
            return {"inputId": number, "name": self.names.get(number, "")}
        if path.startswith("/v1/hdmi/"):
            return infoframes(self.allm.get(int(path.split("/")[3])))
        raise AssertionError(path)


def test_allm_is_read_from_the_decoded_hdmi_forum_packet():
    assert allm_requested(infoframes("Enabled"))
    assert not allm_requested(infoframes("Disabled"))
    assert not allm_requested(infoframes(None))  # the empty one the Hyperion lists without a packet
    assert not allm_requested({"packets": "nonsense"}) and not allm_requested(None)


def test_it_follows_the_input_and_its_source_and_says_when_either_changes():
    hyperion, changes = FakeHyperion(), []
    watch = InputWatch(" 192.168.1.9 ", lambda: changes.append((watch.input, watch.allm)), fetch=hyperion)

    async def scenario():
        await watch.poll()
        assert (watch.input, watch.allm, watch.reachable) == (1, False, True)
        assert watch.names == {1: "CoreELEC", 3: "PS5"}  # an input's default label isn't a name
        assert watch.name(3) == "HDMI 3 · PS5" and watch.name(2) == "HDMI 2"
        hyperion.active = 3
        await watch.poll()
        assert (watch.input, watch.allm) == (3, True)  # a new input's packets are read straight away
        await watch.poll()
        await watch.poll()
        assert changes == [(1, False), (3, True)]  # only when something changed
        assert sum(p.startswith("/api/atlas/input/name") for p in hyperion.asked) == 7  # names read once

    asyncio.run(scenario())


def test_out_of_reach_after_a_few_misses_and_back():
    hyperion, changes = FakeHyperion(), []
    watch = InputWatch("192.168.1.9", lambda: changes.append(watch.reachable), fetch=hyperion)

    async def scenario():
        await watch.poll()
        hyperion.down = True
        for _ in range(MISSES - 1):
            await watch.poll()
        assert watch.reachable  # a missed answer or two isn't the Hyperion gone
        await watch.poll()
        assert not watch.reachable and watch.input == 1  # what it last said is kept
        hyperion.down = False
        await watch.poll()
        assert watch.reachable and changes == [True, False, True]

    asyncio.run(scenario())


def test_it_runs_only_with_an_address_and_stops_cleanly():
    async def scenario():
        idle = InputWatch("", lambda: None, fetch=FakeHyperion())
        idle.start()
        assert not idle.running
        watch = InputWatch("192.168.1.9", lambda: None, fetch=FakeHyperion())
        watch.start()
        assert watch.running
        await asyncio.sleep(0.05)
        await watch.stop()
        assert not watch.running and watch.input == 1

    asyncio.run(scenario())
