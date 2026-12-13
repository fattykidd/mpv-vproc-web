"""HTTP API tests. Need FastAPI + httpx (requirements-dev.txt) and DLCAP_BIN."""

import json
import os
import time
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from vproc.api import create_app  # noqa: E402
from vproc.config import Config  # noqa: E402

DLCAP_BIN = os.environ.get("DLCAP_BIN")
pytestmark = pytest.mark.skipif(not DLCAP_BIN, reason="DLCAP_BIN not set")
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MOCK_DECKLINK_SCRIPT", "2160p23976:yuv10:pq:100000:1000")
    monkeypatch.setenv("FAKE_MPV_LOG", str(tmp_path / "mpv.log"))
    config = Config(
        data_dir=tmp_path / "data", run_dir=tmp_path / "run", web_dir=ROOT / "web",
        dlcap_bin=DLCAP_BIN, mpv_bin=str(ROOT / "tests" / "fake_mpv.py"), output_size="3840x2160",
        api_token="s3cret",
    )
    with TestClient(create_app(config)) as c:
        c.headers["Authorization"] = "Bearer s3cret"
        yield c


def wait_for_playing(client, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        s = client.get("/api/status").json()
        if s["output"]["playing"]:
            return s
        time.sleep(0.1)
    raise AssertionError("never started playing")


def test_ui_and_health_need_no_token(client):
    anon = TestClient(client.app)
    assert anon.get("/").status_code == 200
    assets = anon.get("/assets/app.js")
    assert assets.status_code == 200
    assert assets.headers["cache-control"] == "no-cache"  # so an update reaches the browser
    assert anon.get("/healthz").json()["ok"] is True
    assert anon.get("/api/status").status_code == 401


def test_status_and_settings(client):
    s = wait_for_playing(client)
    assert s["signal"]["colorimetry"]["kind"] == "hdr10"
    assert s["presets"]["active"] == "HDR to SDR"

    r = client.patch("/api/settings", json={"values": {"target-peak": 120}})
    assert r.status_code == 200 and r.json()["applied"] == {"target-peak": 120}
    assert client.patch("/api/settings", json={"values": {"input-ipc-server": "x"}}).status_code == 422
    assert client.patch("/api/settings", json={"values": {}, "extra": 1}).status_code == 422
    assert client.delete("/api/settings/target-peak").status_code == 200
    assert client.delete("/api/settings/nope").status_code == 404


def test_preset_lifecycle(client):
    assert client.post("/api/presets", json={"name": "Night", "copy_from": "HDR to SDR"}).status_code == 201
    assert client.post("/api/presets", json={"name": "Night"}).status_code == 422
    assert client.post("/api/presets/Night/activate").json() == {"active": "Night"}
    assert client.patch("/api/presets/Night", json={"name": "Late"}).status_code == 200
    assert client.put("/api/auto-switch", json={"auto": {"hdr10": "Late"}, "enabled": True}).status_code == 200
    assert client.get("/api/presets").json()["auto"]["hdr10"] == "Late"
    assert client.delete("/api/presets/Late").status_code == 200
    assert client.post("/api/presets/Late/activate").status_code == 404


def test_osd_and_websocket(client):
    wait_for_playing(client)
    assert client.post("/api/osd", json={"message": "hi"}).status_code == 200
    with client.websocket_connect("/api/ws?token=s3cret") as ws:
        assert "signal" in ws.receive_json()


def test_remote_integration_toggle(client):
    assert client.get("/api/status").json()["integrations"]["uc_remote"]["enabled"] is False
    on = client.put("/api/integrations/uc-remote", json={"enabled": True})
    assert on.status_code == 200 and on.json()["enabled"] is True
    off = client.put("/api/integrations/uc-remote", json={"enabled": False}).json()
    assert off == {"enabled": False, "running": False, "port": 9095, "error": None}
    assert client.put("/api/integrations/uc-remote", json={"enabled": "maybe"}).status_code == 422


def test_service_settings_page(tmp_path, monkeypatch):
    from vproc.service_settings import ServiceSettings

    monkeypatch.setenv("MOCK_DECKLINK_SCRIPT", "nosignal:100000")
    monkeypatch.setenv("FAKE_MPV_LOG", str(tmp_path / "mpv.log"))
    env = {
        "VPROC_DATA_DIR": str(tmp_path / "data"), "VPROC_RUN_DIR": str(tmp_path / "run"),
        "VPROC_WEB_DIR": str(ROOT / "web"), "VPROC_DLCAP_BIN": DLCAP_BIN,
        "VPROC_MPV_BIN": str(ROOT / "tests" / "fake_mpv.py"), "VPROC_OUTPUT_SIZE": "3840x2160",
    }
    settings = ServiceSettings(tmp_path / "data", env=env)
    config, _ = settings.config()  # as __main__ builds it
    restarts = []

    with TestClient(create_app(config, settings=settings, request_restart=lambda: restarts.append(1))) as client:
        page = client.get("/api/service-settings").json()
        assert page["can_restart"] and not page["restart_needed"]
        fields = {f["key"]: f for f in page["fields"]}
        assert fields["OUTPUT_SIZE"]["source"] == "env" and fields["OUTPUT_SIZE"]["value"] == "3840x2160"

        r = client.put("/api/service-settings", json={"changes": {"LLDV": "true", "LLDV_PEAK": "1390"}})
        assert r.status_code == 200, r.text
        fields = {f["key"]: f for f in r.json()["fields"]}
        # true, from before LLDV had auto, is saved as yes.
        assert (fields["LLDV"]["value"], fields["LLDV"]["source"], fields["LLDV"]["running"]) == ("yes", "saved", "auto")
        assert r.json()["restart_needed"]

        bad = client.put("/api/service-settings", json={"changes": {"LLDV_PEAK": "50"}})
        assert bad.status_code == 400 and "VPROC_LLDV_PEAK" in bad.json()["detail"]
        assert client.put("/api/service-settings", json={"changes": {"API_TOKEN": "x"}}).status_code == 400

        # Lip-sync settings take effect when saved: nothing waits for a restart.
        r = client.put("/api/service-settings", json={"changes": {"LLDV": None, "LLDV_PEAK": None, "LIPSYNC_OFFSET": "325"}})
        fields = {f["key"]: f for f in r.json()["fields"]}
        assert fields["LIPSYNC_OFFSET"]["live"] and fields["LIPSYNC_OFFSET"]["running"] == "325"
        assert not r.json()["restart_needed"]
        assert client.get("/api/status").json()["lipsync"]["offset_ms"] == 325

        # Stepping the offset (the remote's buttons) saves it too, within its range.
        assert client.post("/api/lipsync/offset", json={"step_ms": 10}).json()["offset_ms"] == 335
        assert client.post("/api/lipsync/offset", json={"step_ms": -100}).json()["offset_ms"] == 235
        assert client.post("/api/lipsync/offset", json={"step_ms": 500}).status_code == 422
        fields = {f["key"]: f for f in client.get("/api/service-settings").json()["fields"]}
        assert (fields["LIPSYNC_OFFSET"]["value"], fields["LIPSYNC_OFFSET"]["source"]) == ("235", "saved")
        client.put("/api/service-settings", json={"changes": {"LIPSYNC_OFFSET": "995"}})
        assert client.post("/api/lipsync/offset", json={"step_ms": 10}).json()["offset_ms"] == 1000

        assert client.post("/api/service-settings/apply").json() == {"restarting": True}
        deadline = time.monotonic() + 3
        while not restarts and time.monotonic() < deadline:
            time.sleep(0.05)
        assert restarts == [1]

    # Without a way to restart (e.g. run directly), the page still works but can't apply.
    with TestClient(create_app(config, settings=settings)) as client:
        assert not client.get("/api/service-settings").json()["can_restart"]
        assert client.post("/api/service-settings/apply").status_code == 409


def test_frame_grabs_and_diagnostics(client, caplog):
    import io
    import logging
    import zipfile

    caplog.set_level(logging.INFO)  # vproc's own default level, so the grab is logged
    wait_for_playing(client)
    grab = client.post("/api/frame-grab", json={"kind": "display"})
    assert grab.status_code == 200, grab.text
    name = grab.json()["name"]
    assert name.startswith("grab-") and name.endswith("-display.png")
    assert client.post("/api/frame-grab", json={"kind": "source"}).json()["name"].endswith("-source.png")
    assert client.post("/api/frame-grab", json={"kind": "window"}).status_code == 422

    assert name in client.get("/api/frame-grabs").json()["grabs"]
    image = client.get(f"/api/frame-grabs/{name}")
    assert image.status_code == 200 and image.content.startswith(b"\x89PNG")
    assert image.headers["content-type"] == "image/png"
    assert client.get("/api/frame-grabs/presets.json").status_code == 404
    assert client.get("/api/frame-grabs/..%2Fpresets.json").status_code == 404

    bundle = client.get("/api/diagnostics")
    assert bundle.status_code == 200 and bundle.headers["content-type"] == "application/zip"
    assert "vproc-diagnostics-" in bundle.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as zf:
        assert "summary.txt" in zf.namelist() and "log.txt" in zf.namelist()
        assert b"s3cret" not in b"".join(zf.read(n) for n in zf.namelist())
        assert b"HDR10" in zf.read("summary.txt")
        assert b"frame grab saved" in zf.read("log.txt")


def test_simple_controls_follow_the_screen(client):
    data = client.get("/api/simple").json()
    by_name = {c["name"]: c for c in data["controls"]}
    assert list(by_name) == ["brightness", "highlights", "shadows", "punch", "colour", "adaptation"]
    assert by_name["brightness"]["steps"][by_name["brightness"]["zero"]] == {"target-peak": 100}
    assert isinstance(data["defaults"], dict)

    # Saving the screen's real peak rebuilds Brightness around it, with no restart.
    r = client.put("/api/service-settings", json={"changes": {"SCREEN_PEAK": "150", "SCREEN_CONTRAST": "8700"}})
    assert r.status_code == 200, r.text
    fields = {f["key"]: f for f in r.json()["fields"]}
    assert fields["SCREEN_PEAK"]["live"] and fields["SCREEN_PEAK"]["running"] == "150"
    by_name = {c["name"]: c for c in client.get("/api/simple").json()["controls"]}
    assert by_name["brightness"]["steps"][5] == {"target-peak": 150}
    assert by_name["shadows"]["steps"][5] == {"target-contrast": 8700}
    assert by_name["shadows"]["steps"][0]["target-contrast"] < 8700  # left (more open) assumes a greyer black

    # A slider position is an ordinary settings change.
    step = by_name["punch"]["steps"][7]
    assert client.patch("/api/settings", json={"values": step}).status_code == 200
    preset = client.get("/api/presets").json()
    assert preset["presets"][preset["active"]]["hdr-contrast-recovery"] == step["hdr-contrast-recovery"]


def test_screen_colour_space_applies_without_a_restart(client):
    r = client.put("/api/service-settings", json={"changes": {"SCREEN_COLOUR": "bt2020-p3"}})
    assert r.status_code == 200, r.text
    field = {f["key"]: f for f in r.json()["fields"]}["SCREEN_COLOUR"]
    assert field["live"] and field["running"] == "bt2020-p3"
    assert client.put("/api/service-settings", json={"changes": {"SCREEN_COLOUR": "p3"}}).status_code == 400


def test_nls_applies_without_a_restart(client):
    r = client.put("/api/service-settings", json={"changes": {"NLS": "gentle"}})
    assert r.status_code == 200, r.text
    assert client.get("/api/status").json()["size"]["nls"] == "gentle"
    assert client.put("/api/service-settings", json={"changes": {"WIDEN": "partly"}}).status_code == 200
    assert client.get("/api/status").json()["size"]["widen"] == "partly"
    assert client.put("/api/service-settings", json={"changes": {"NLS": "wobbly"}}).status_code == 400


def test_on_screen_info_applies_without_a_restart(client):
    r = client.put("/api/service-settings", json={"changes": {"OSD_VOLUME": "false", "OSD_VIDEO": "false",
                                                              "OSD_CORNER": "top-right"}})
    assert r.status_code == 200, r.text
    fields = {f["key"]: f for f in r.json()["fields"]}
    assert fields["OSD_VOLUME"]["live"] and fields["HYPERION_HOST"]["live"]
    status = client.get("/api/status").json()
    assert status["hyperion"] is None  # no Hyperion set


def test_alignment(client):
    r = client.put("/api/alignment", json={"x": 4, "size": -2})
    assert r.status_code == 200, r.text
    assert r.json()["x"] == 4 and r.json()["size"] == -2
    assert client.put("/api/alignment", json={"y": 100_000}).status_code == 400
    assert client.get("/api/status").json()["alignment"]["x"] == 4


def test_geometry(client):
    r = client.put("/api/geometry", json={"point": "tl", "x": 6, "y": 4})
    assert r.status_code == 200, r.text
    assert r.json()["points"]["tl"] == {"label": "Top left", "x": 6, "y": 4} and r.json()["moved"] == 1
    assert client.put("/api/geometry", json={"point": "middle", "x": 1}).status_code == 400
    assert client.put("/api/geometry", json={"point": "tl", "x": 500}).status_code == 400
    assert client.get("/api/status").json()["geometry"]["moved"] == 1
    assert client.delete("/api/geometry").json()["moved"] == 0


def test_describe_and_menu_rows(client):
    described = client.get("/api/describe").json()
    assert described["name"] == "vproc" and described["menu"]["rows"][0]["id"] == "preset"
    paths = {(e["method"], e["path"]) for e in described["endpoints"]}
    assert ("GET", "/api/describe") in paths and ("PUT", "/api/menu/rows/{row_id}") in paths
    assert any(s["name"] == "tone-mapping" for s in described["settings"])
    r = client.put("/api/menu/rows/shift_x", json={"by": 2})
    assert r.status_code == 200, r.text
    assert {row["id"]: row for row in r.json()["rows"]}["shift_x"]["position"] == 4
    assert client.put("/api/menu/rows/tilt", json={"by": 1}).status_code == 404
    assert client.get("/api/status").json()["network"]["announcing"] is False


def test_menu_keys(client):
    assert client.post("/api/menu", json={"key": "menu"}).json() == {"open": True}
    assert client.post("/api/menu", json={"key": "down"}).status_code == 200
    assert client.post("/api/menu", json={"key": "jump"}).status_code == 400
    assert client.post("/api/menu", json={"key": "back"}).json() == {"open": False}


def test_recorder(client):
    assert client.get("/api/recorder").json()["frames"] == 0
    assert client.post("/api/recorder/replay", json={}).status_code == 409  # nothing recorded
    assert client.get("/api/recorder/download").status_code == 404

    # A downloaded recording can be loaded and replayed with other settings.
    level = 64 + round(876 * 0.6)
    frames = [{"n": n, "samples": 1000, "top": [level] * 64, "avg": 3000, "lit": 1000, "cut": False}
              for n in range(48)]
    recording = {"format": 1, "fps": 24.0, "full_range": False, "display_peak": 100.0,
                 "settings": {"hdr-peak-decay-rate": 20.0}, "frames": frames, "curve": [[0, 400.0], [24, 400.0]]}
    r = client.put("/api/recorder/recording", content=json.dumps(recording))
    assert r.status_code == 200, r.text
    assert r.json()["frames"] == 48 and r.json()["ended"] == "loaded"
    r = client.post("/api/recorder/replay", json={"settings": {"hdr-peak-decay-rate": 5}})
    assert r.status_code == 200, r.text
    assert r.json()["settings"]["hdr-peak-decay-rate"] == 5 and r.json()["series"]
    download = client.get("/api/recorder/download")
    assert download.status_code == 200 and json.loads(download.content)["frames"] == frames

    assert client.put("/api/recorder/recording", content=b"{}").status_code == 400


def test_game_mode(client):
    game = client.get("/api/status").json()["game"]
    assert not game["on"] and game["overrides"] == {}
    r = client.put("/api/game-mode", json={"on": True, "changes": {"no_deband": False}})
    assert r.status_code == 200, r.text
    assert r.json()["on"] and "deband" not in r.json()["overrides"]
    assert r.json()["overrides"]["glsl-shaders"] == "off"
    assert client.put("/api/game-mode", json={"changes": {"turbo": True}}).status_code == 400
    assert client.put("/api/game-mode", json={"on": False}).json()["overrides"] == {}


def test_setup_is_offered_until_done(client, tmp_path):
    first = client.get("/api/setup").json()
    assert first["done"] is False and isinstance(first["display_modes"], dict)
    assert client.put("/api/setup", json={"done": True}).json() == {"done": True}
    assert client.get("/api/setup").json()["done"] is True
    assert json.loads((tmp_path / "data" / "setup.json").read_text()) == {"done": True}


def test_luts_upload_use_and_delete(client):
    from test_luts import cube

    assert client.get("/api/luts").json() == {"luts": []}
    r = client.put("/api/luts/Projector%20SDR.cube", content=cube(3))
    assert r.status_code == 200, r.text
    assert r.json()["size"] == 3 and r.json()["luts"] == ["Projector SDR.cube"]
    assert client.put("/api/luts/bad.cube", content=b"not a lut").status_code == 400
    assert client.put("/api/luts/evil.txt", content=cube(2)).status_code == 400

    # A preset uses it; it can't be deleted while it does.
    assert client.patch("/api/settings", json={"values": {"target-lut": "Projector SDR.cube"}}).status_code == 200
    assert client.delete("/api/luts/Projector%20SDR.cube").status_code == 409
    assert client.patch("/api/settings", json={"values": {"target-lut": ""}}).status_code == 200
    assert client.delete("/api/luts/Projector%20SDR.cube").json() == {"luts": []}
    assert client.delete("/api/luts/Projector%20SDR.cube").status_code == 404
