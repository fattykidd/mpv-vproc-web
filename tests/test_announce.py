import asyncio
import sys
import types
from typing import ClassVar

from vproc import announce
from vproc.announce import SERVICE, Announcer, txt_record


class FakeZeroconf:
    registered: ClassVar[list] = []
    fail = False

    async def async_register_service(self, info):
        if FakeZeroconf.fail:
            raise OSError("no multicast here")
        FakeZeroconf.registered.append(info)

    async def async_unregister_service(self, info):
        FakeZeroconf.registered.remove(info)

    async def async_close(self):
        pass


class FakeInfo:
    def __init__(self, type_, name, *, port, properties, server, parsed_addresses):
        self.type, self.name, self.port = type_, name, port
        self.properties, self.server, self.addresses = properties, server, parsed_addresses


def fake_zeroconf(monkeypatch):
    zeroconf = types.ModuleType("zeroconf")
    zeroconf.ServiceInfo = FakeInfo
    zc_asyncio = types.ModuleType("zeroconf.asyncio")
    zc_asyncio.AsyncZeroconf = FakeZeroconf
    monkeypatch.setitem(sys.modules, "zeroconf", zeroconf)
    monkeypatch.setitem(sys.modules, "zeroconf.asyncio", zc_asyncio)
    monkeypatch.setattr(announce, "local_address", lambda: "192.168.1.50")
    FakeZeroconf.registered, FakeZeroconf.fail = [], False


def test_txt_record_says_where_the_api_is():
    assert txt_record("0.6.0", True) == {"version": "0.6.0", "api": "/api", "describe": "/api/describe", "token": "yes"}


def test_announces_and_takes_it_back(monkeypatch):
    fake_zeroconf(monkeypatch)

    async def scenario():
        a = Announcer(8000, "0.6.0", token_required=False)
        await a.set(False)
        assert FakeZeroconf.registered == [] and not a.announcing
        await a.set(True)
        info = FakeZeroconf.registered[0]
        assert info.type == SERVICE and info.name.endswith("." + SERVICE) and info.name.startswith("vproc on ")
        assert info.port == 8000 and info.addresses == ["192.168.1.50"] and info.properties["token"] == "no"
        assert a.status() == {"announcing": True, "service": SERVICE, "error": None}
        await a.set(True)  # already on: nothing more
        assert len(FakeZeroconf.registered) == 1
        await a.set(False)
        assert FakeZeroconf.registered == [] and not a.announcing
    asyncio.run(scenario())


def test_a_failed_announcement_is_reported_not_fatal(monkeypatch):
    fake_zeroconf(monkeypatch)
    FakeZeroconf.fail = True

    async def scenario():
        a = Announcer(8000, "0.6.0", token_required=True)
        await a.set(True)
        assert not a.announcing and a.status()["error"] == "no multicast here"
    asyncio.run(scenario())
