import asyncio
import json

import pytest

from vproc import hyperion
from vproc.hyperion import AudioSignal, HyperionWatch, volume_db


class Listener:
    def __init__(self):
        self.volumes: list[tuple[int, float, bool]] = []
        self.signals: list[tuple[AudioSignal, str]] = []

    def volume(self, percent, db, muted):
        self.volumes.append((percent, db, muted))

    def audio(self, signal, mode):
        self.signals.append((signal, mode))


def message(**state) -> str:
    """A state as the Hyperion sends it: JSON inside a string, with a timestamp."""
    base = {"power": True, "volume": 40, "mute": False, "audio_mode": "dolby surround",
            "audio_format": "Dolby TrueHD Atmos", "sample_rate": 48000, "bit_depth": 24, "timestamp": 1}
    return json.dumps({"request": "audio", "state": json.dumps({**base, **state})})


def test_volume_in_db_follows_the_measured_scale():
    assert volume_db(0) == -127.5
    assert volume_db(19) == -57.5
    assert volume_db(20) == pytest.approx(-57.0)
    assert volume_db(95) == pytest.approx(-4.0)
    assert volume_db(100) == pytest.approx(0.0)
    assert volume_db(57.5) == pytest.approx(-30.5)


def test_audio_signal_reads_as_people_say_it():
    assert AudioSignal("Dolby TrueHD Atmos", 48000, 24).describe() == "Dolby TrueHD Atmos · 48 kHz · 24-bit"
    assert AudioSignal("PCM", 44100, 0).describe() == "PCM · 44.1 kHz"
    assert not AudioSignal("Unknown", 48000, 24).present
    assert not AudioSignal("PCM", 0, 0).present


def test_volume_and_mute_changes_are_heard_but_not_the_first_state():
    async def scenario():
        heard = Listener()
        watch = HyperionWatch("hyperion.local", heard)
        watch.handle(message())  # what was already there when vproc started listening
        watch.handle(message(timestamp=2))  # the once-a-second repeat
        watch.handle(json.dumps({"heartbeat": True}))
        assert heard.volumes == []
        watch.handle(message(volume=41))
        watch.handle(message(volume=41, mute=True))
        watch.handle(message(volume=41, mute=True, power=False))  # switching off isn't news
        assert heard.volumes == [(41, pytest.approx(volume_db(41)), False), (41, pytest.approx(volume_db(41)), True)]
        assert heard.signals == []
        await watch.stop()
    asyncio.run(scenario())


def test_a_new_audio_format_shows_once_it_settles(monkeypatch):
    monkeypatch.setattr(hyperion, "SIGNAL_SETTLE", 0.02)

    async def scenario():
        heard = Listener()
        watch = HyperionWatch("hyperion.local", heard)
        watch.handle(message())
        # A new stream passes through no signal and a partial reading before it settles.
        watch.handle(message(audio_format="Unknown", sample_rate=0, bit_depth=0))
        watch.handle(message(audio_format="PCM", sample_rate=48000, bit_depth=0))
        watch.handle(message(audio_format="DTS:X", sample_rate=48000, bit_depth=24, audio_mode="native"))
        await asyncio.sleep(0.05)
        assert heard.signals == [(AudioSignal("DTS:X", 48000, 24), "native")]
        # Dropping out and coming back to the same format isn't shown again.
        watch.handle(message(audio_format="Unknown", sample_rate=0, bit_depth=0, audio_mode="native"))
        await asyncio.sleep(0.05)
        watch.handle(message(audio_format="DTS:X", sample_rate=48000, bit_depth=24, audio_mode="native"))
        await asyncio.sleep(0.05)
        assert len(heard.signals) == 1
        # A new mode on the same format is.
        watch.handle(message(audio_format="DTS:X", sample_rate=48000, bit_depth=24, audio_mode="dts-nx"))
        await asyncio.sleep(0.05)
        assert heard.signals[-1] == (AudioSignal("DTS:X", 48000, 24), "dts-nx")
        await watch.stop()
    asyncio.run(scenario())


class FakeSocket:
    def __init__(self, messages):
        self.sent: list[str] = []
        self._messages = list(messages)
        self.closed = False

    async def send(self, text):
        self.sent.append(text)

    async def recv(self):
        if self._messages:
            return self._messages.pop(0)
        await asyncio.sleep(3600)

    async def close(self):
        self.closed = True


def test_listens_asks_for_the_audio_state_and_reconnects(monkeypatch):
    monkeypatch.setattr(hyperion, "RETRY_MIN", 0.01)
    monkeypatch.setattr(hyperion, "SILENCE", 0.05)

    async def scenario():
        heard = Listener()
        sockets: list[FakeSocket] = []
        urls: list[str] = []

        async def connect(url):
            urls.append(url)
            if len(urls) == 1:
                raise OSError("Connection refused")
            # The first connection hears a change; after a reconnect, the same volume is only noted.
            sockets.append(FakeSocket([message(), message(volume=50)] if not sockets else [message(volume=50)]))
            return sockets[-1]

        watch = HyperionWatch("192.168.1.20", heard, connect=connect)
        watch.start()
        await asyncio.sleep(0.04)
        assert watch.connected and watch.error is None
        assert urls[0] == "ws://192.168.1.20:80/ws/state"
        assert json.loads(sockets[0].sent[0]) == {"request": "audio"}
        assert heard.volumes == [(50, pytest.approx(volume_db(50)), False)]
        await asyncio.sleep(0.1)  # silence: the connection is replaced, and its first state is only noted
        assert len(sockets) >= 2 and sockets[0].closed
        assert len(heard.volumes) == 1
        await watch.stop()
        assert not watch.connected
    asyncio.run(scenario())


def test_no_host_means_no_listening():
    async def scenario():
        watch = HyperionWatch("", Listener())
        watch.start()
        assert watch._task is None
        await watch.stop()
    asyncio.run(scenario())
