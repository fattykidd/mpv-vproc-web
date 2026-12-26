"""The whole service against dlcap (on the simulated card) and a fake mpv."""

import asyncio
import dataclasses
import json
import os
import signal
import time
from pathlib import Path

import pytest

from vproc.config import Config
from vproc.processor import WHOLE_FRAME, Processor
from vproc.settings import PresetStore

DLCAP_BIN = os.environ.get("DLCAP_BIN")
FAKE_MPV = str(Path(__file__).with_name("fake_mpv.py"))
pytestmark = pytest.mark.skipif(not DLCAP_BIN, reason="DLCAP_BIN not set")


class Harness:
    def __init__(self, tmp_path: Path, script: str, monkeypatch, bad_modes: str = "",
                 output_size_override: str = "3840x2160", **config):
        self.log = tmp_path / "mpv.log"
        monkeypatch.setenv("MOCK_DECKLINK_SCRIPT", script)
        monkeypatch.setenv("MOCK_FRAME_INTERVAL_MS", "4")
        monkeypatch.setenv("FAKE_MPV_LOG", str(self.log))
        monkeypatch.setenv("FAKE_MPV_BAD_MODES", bad_modes)
        self.config = Config(
            data_dir=tmp_path / "data", run_dir=tmp_path / "run", dlcap_bin=DLCAP_BIN, mpv_bin=FAKE_MPV,
            output_size=output_size_override, **config,
        )
        self.processor = Processor(self.config, PresetStore(self.config.data_dir / "presets.json"))

    def entries(self, **match):
        if not self.log.exists():
            return []
        rows = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [r for r in rows if all(r.get(k) == v for k, v in match.items())]

    async def until(self, predicate, timeout=15.0, what="condition"):
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            result = predicate()
            if result:
                return result
            await asyncio.sleep(0.05)
        raise AssertionError(f"timed out waiting for {what}; mpv log: {self.entries()[-15:]}")


def run(coro):
    asyncio.run(asyncio.wait_for(coro, 90))


def test_sdr_then_hdr_switches_mode_preset_and_tagging(tmp_path, monkeypatch):
    h = Harness(tmp_path, "nosignal:500;1080p60:yuv10:sdr:150;2160p23976:yuv10:pq:100000:1000", monkeypatch)

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="overlay", data="{\\an5}{\\fs42}{\\bord2}No signal"), what="no-signal overlay")

            sdr = await h.until(lambda: [e for e in h.entries(event="loadfile") if "bt.709" in e["options"]["vf"]], what="SDR load")
            assert sdr[0]["options"]["demuxer-rawvideo-w"] == "1920"
            assert h.entries(event="start")[-1]["mode"] == "3840x2160@60"

            hdr = await h.until(lambda: [e for e in h.entries(event="loadfile") if "gamma=pq" in e["options"]["vf"]], what="HDR load")
            assert "max-luma=1000" in hdr[0]["options"]["vf"]
            starts = h.entries(event="start")
            assert starts[-1]["mode"] == "3840x2160@23.976"
            assert len({s["pid"] for s in starts}) >= 2  # mpv restarted for the new refresh rate

            await h.until(lambda: h.entries(event="frames", path=hdr[0]["url"], frames=50), what="HDR frames")
            assert not h.entries(event="misaligned")

            status = h.processor.status()
            assert status["presets"]["active"] == "HDR to SDR"
            assert status["signal"]["colorimetry"]["kind"] == "hdr10"
            assert status["signal"]["label"].startswith("2160p23.976 · HDR10")
            assert status["output"]["playing"]
        finally:
            await h.processor.stop()

    run(scenario())


def test_mode_the_display_lacks_falls_back(tmp_path, monkeypatch):
    # Like a PC monitor: no 23.976 Hz mode in the list, so mpv isn't even tried in it.
    monkeypatch.setenv("FAKE_MPV_MODES", "3840x2160@60,3840x2160@50,1920x1080@60")
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch)

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames", frames=10), what="playback")
            status = h.processor.status()
            assert status["output"]["unsupported_modes"] == ["3840x2160@23.976"]
            assert any("has no 3840x2160@23.976 mode" in e["message"] for e in status["errors"])
            # Falls back to the output size at its highest rate, not the display's own preference.
            assert [e["mode"] for e in h.entries(event="start")] == ["3840x2160@60"]
        finally:
            await h.processor.stop()

    run(scenario())


def test_nearest_rate_stands_in(tmp_path, monkeypatch):
    # Like a projector with 3840x2160 at 23.976 Hz but not at 24.000: a 24 fps source plays at
    # 23.976 Hz, not at 59.94 (which would make motion uneven all the time).
    monkeypatch.setenv("FAKE_MPV_MODES", "4096x2160@24,3840x2160@23.976,3840x2160@59.94")
    h = Harness(tmp_path, "2160p24:yuv10:sdr:100000", monkeypatch)

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames", frames=10), what="playback")
            status = h.processor.status()
            assert [e["mode"] for e in h.entries(event="start")][-1] == "3840x2160@23.976"
            assert status["output"]["unsupported_modes"] == []
            notes = [e["message"] for e in status["errors"] if "nearest" in e["message"]]
            assert notes == ["the display has no 3840x2160@24 mode; using the nearest, 3840x2160@23.976 "
                             "(one frame repeats or skips about every 42 s)"]
        finally:
            await h.processor.stop()

    run(scenario())


def test_a_wider_mode_with_the_exact_rate_is_used_with_the_picture_stretched_across_it(tmp_path, monkeypatch):
    # The same projector, set to fill its panel with a 4096x2160 signal: 24 fps plays at 24.000 Hz in
    # 4096x2160, the picture stretched 4096/3840 wide for the projector to squeeze back.
    monkeypatch.setenv("FAKE_MPV_MODES", "4096x2160@24,3840x2160@23.976,3840x2160@59.94")
    h = Harness(tmp_path, "2160p24:yuv10:sdr:600;2160p23976:yuv10:sdr:100000", monkeypatch, wide_modes=True)
    scale_x = lambda: h.entries(event="set", name="video-scale-x")[-1]["value"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: any(e["mode"] == "4096x2160@24" for e in h.entries(event="start")),
                          what="the 4096x2160 mode at 24 Hz")
            await h.until(lambda: h.processor.status()["output"]["playing"], what="playback")
            status = h.processor.status()["output"]
            assert status["display_mode"] == "4096x2160@24" and status["stretch"] == pytest.approx(4096 / 3840, abs=1e-4)
            assert scale_x() == pytest.approx(4096 / 3840, abs=1e-6)
            assert not [e for e in h.processor.status()["errors"] if "nearest" in e["message"]]
            assert h.processor._output_pixels() == (3840, 2160)  # what reaches the screen, for alignment

            # A test pattern is drawn at the size that reaches the screen, and stretched like the picture.
            await h.processor.show_pattern("bars")
            await h.until(lambda: "bars-3840x2160" in h.entries(event="loadfile")[-1]["url"], what="the pattern")
            await h.processor.show_pattern(None)

            # A 23.976 source goes back to 3840x2160, unstretched.
            await h.until(lambda: h.entries(event="start")[-1]["mode"] == "3840x2160@23.976", what="23.976",
                          timeout=40)
            await h.until(lambda: h.processor.status()["output"]["playing"], what="playback at 23.976")
            assert h.processor.status()["output"]["stretch"] == 1.0
            pid = h.entries(event="start")[-1]["pid"]  # the new mpv starts unstretched, and is left so
            assert all(e["value"] == 1.0 for e in h.entries(event="set", name="video-scale-x", pid=pid))
        finally:
            await h.processor.stop()

    run(scenario())


def test_drm_mode_that_fails_falls_back(tmp_path, monkeypatch):
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch, bad_modes="3840x2160@23.976",
                gpu_api="opengl", gpu_context="drm")

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames", frames=10), what="playback")
            assert h.processor.status()["output"]["unsupported_modes"] == ["3840x2160@23.976"]
            assert h.entries(event="start")[-1]["mode"] == "3840x2160"
        finally:
            await h.processor.stop()

    run(scenario())


def test_recovers_from_mpv_crash(tmp_path, monkeypatch):
    h = Harness(tmp_path, "1080p60:yuv10:sdr:100000", monkeypatch)

    async def scenario():
        await h.processor.start()
        try:
            first = await h.until(lambda: h.entries(event="frames", frames=10), what="first playback")
            os.kill(first[0]["pid"], signal.SIGKILL)
            again = await h.until(
                lambda: [e for e in h.entries(event="frames", frames=10) if e["pid"] != first[0]["pid"]],
                timeout=20, what="playback after crash",
            )
            assert again[0]["path"] != first[0]["path"]  # fresh segment FIFO
            assert any("exited unexpectedly" in e["message"] for e in h.processor.status()["errors"])
        finally:
            await h.processor.stop()

    run(scenario())


def test_live_settings_and_hdr_metadata_updates(tmp_path, monkeypatch):
    h = Harness(tmp_path, "2160p23976:yuv10:pq:150:1000;2160p23976:yuv10:pq:100000:4000", monkeypatch)

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames", frames=10), what="playback")
            await h.processor.update_settings({"target-peak": 140, "tone-mapping": "bt.2390"})
            assert h.entries(event="set", name="target-peak", value=140)
            assert h.entries(event="set", name="tone-mapping", value="bt.2390")

            # A shader choice reaches mpv as the shader files it loads.
            await h.processor.update_settings({"glsl-shaders": "cfl"})
            shaders = h.entries(event="set", name="glsl-shaders")[-1]["value"]
            assert len(shaders) == 1 and shaders[0].endswith("/shaders/cfl/CfL_Prediction.glsl")
            assert Path(shaders[0]).is_file()
            await h.processor.update_settings({"glsl-shaders": "off"})
            assert h.entries(event="set", name="glsl-shaders")[-1]["value"] == []
            with pytest.raises(ValueError):
                await h.processor.update_settings({"input-ipc-server": "/tmp/evil"})

            # A libplacebo-only setting reaches mpv through libplacebo-opts, which mpv reads only as its
            # output starts: so mpv starts again with it.
            starts = len(h.entries(event="start"))
            await h.processor.update_settings({"knee-adaptation": 0.25})
            started = await h.until(lambda: h.entries(event="start")[starts:], what="output restarted")
            assert started[0]["options"]["libplacebo-opts"] == "knee_adaptation=0.25"
            assert not h.entries(event="set", name="knee-adaptation")
            await h.until(lambda: h.entries(event="show-text"), what="the restart's message")
            await h.processor.update_settings({"knee-adaptation": 0.25})  # unchanged: no restart
            assert len(h.entries(event="start")) == starts + 1
            await h.processor.update_settings({"knee-adaptation": 0.4})  # libplacebo's default: none sent
            await h.until(lambda: len(h.entries(event="start")) == starts + 2, what="second restart")
            assert "libplacebo-opts" not in h.entries(event="start")[-1]["options"]
            await h.until(lambda: h.entries(event="frames", frames=10)[-1]["pid"] != started[0].get("pid"),
                          what="playback after the restarts")

            vf = await h.until(lambda: h.entries(event="set", name="vf"), what="live vf update")
            assert "max-luma=4000" in vf[-1]["value"]

            await h.processor.activate_preset("SDR")
            # Options the SDR preset doesn't set go back to mpv's default.
            assert h.entries(event="set", name="tone-mapping", value="default")
            await h.processor.show_message("hello", 1000)
            assert h.entries(event="show-text")
        finally:
            await h.processor.stop()
        saved = json.loads((h.config.data_dir / "presets.json").read_text())
        assert saved["presets"]["HDR to SDR"]["target-peak"] == 140

    run(scenario())


def test_signal_loss_and_return(tmp_path, monkeypatch):
    h = Harness(tmp_path, "1080p60:yuv10:sdr:150;nosignal:150;1080p60:yuv10:sdr:100000", monkeypatch)

    async def scenario():
        await h.processor.start()
        try:
            first = await h.until(lambda: h.entries(event="frames", frames=10), what="first playback")
            await h.until(lambda: h.entries(event="overlay", data="{\\an5}{\\fs42}{\\bord2}No signal"), what="overlay")
            await h.until(lambda: h.entries(event="end-file", reason="eof"), what="EOF on signal loss")
            await h.until(lambda: [e for e in h.entries(event="frames", frames=10) if e["path"] != first[0]["path"]],
                          what="playback after signal returns")
            assert h.entries(event="overlay", format="none")
            # Same format when the signal returns, so mpv keeps running in the same mode.
            assert {e["pid"] for e in h.entries(event="frames")} == {first[0]["pid"]}
        finally:
            await h.processor.stop()

    run(scenario())


def test_mode_switch_waits_for_mpv_to_finish_starting(tmp_path, monkeypatch):
    # Real mpv needs a moment to bring up the display; a segment that arrives
    # meanwhile must not tear mpv down halfway through its start-up.
    monkeypatch.setenv("FAKE_MPV_VO_DELAY", "0.6")
    monkeypatch.setenv("FAKE_MPV_MODES", "1920x1080@60,1920x1080@23.976")
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch, output_size_override="1920x1080")

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames", frames=10), what="playback")
            modes = [e["mode"] for e in h.entries(event="start")]
            assert modes == ["1920x1080@60", "1920x1080@23.976"]
            assert h.processor.status()["errors"] == []
        finally:
            await h.processor.stop()

    run(scenario())


def test_choosing_an_input_restarts_capture_on_it_and_is_remembered(tmp_path, monkeypatch):
    monkeypatch.setenv("MOCK_DEVICES", ",".join(f"DeckLink Quad HDMI Recorder ({n})" for n in range(1, 5)))
    h = Harness(tmp_path, "1080p60:yuv10:sdr:100000", monkeypatch)
    capture = lambda: h.processor.status()["capture"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: (capture()["device"] or {}).get("index") == 0, what="the first input")
            assert len(capture()["devices"]) == 4
            assert (capture()["selected"], capture()["selected_in"]) == ("0", "env")

            with pytest.raises(KeyError):
                await h.processor.select_input("id:9999")
            with pytest.raises(ValueError):
                await h.processor.select_input("Quad")

            await h.processor.select_input("id:1002")
            await h.until(lambda: (capture()["device"] or {}).get("index") == 2, what="the third input")
            assert (capture()["selected"], capture()["selected_in"]) == ("id:1002", "web")
        finally:
            await h.processor.stop()

        # A new processor (as after a restart of the container) starts on the chosen input.
        again = Processor(h.config, PresetStore(h.config.data_dir / "presets.json"))
        assert again.inputs.device == "id:1002"

    run(scenario())


def test_choosing_an_input_ends_the_wait_after_a_missing_device(tmp_path, monkeypatch):
    monkeypatch.setenv("MOCK_DEVICES", "DeckLink Quad HDMI Recorder (1),DeckLink Quad HDMI Recorder (2)")
    h = Harness(tmp_path, "1080p60:yuv10:sdr:100000", monkeypatch, device="id:4242")
    capture = lambda: h.processor.status()["capture"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: any("capture device not found" in e["message"] for e in h.processor.status()["errors"]),
                          what="the missing-device error")
            await h.processor.select_input("id:1001")
            # Well within the 30 s retry wait.
            await h.until(lambda: (capture()["device"] or {}).get("index") == 1, timeout=5, what="the chosen input")
        finally:
            await h.processor.stop()

    run(scenario())


def test_starts_at_the_output_size_when_the_display_prefers_less(tmp_path, monkeypatch):
    # Like many 4K projectors: 1080p is first ("preferred") in the mode list.
    monkeypatch.setenv("FAKE_MPV_MODES", "1920x1080@60,3840x2160@60,3840x2160@23.976,1920x1080@23.976")
    h = Harness(tmp_path, "nosignal:100000", monkeypatch)

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="start"), what="mpv start")
            assert h.entries(event="start")[0]["mode"] == "3840x2160@60"
        finally:
            await h.processor.stop()

    run(scenario())


def test_output_size_the_display_lacks_falls_back_to_preferred(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MPV_MODES", "1920x1080@60,1920x1080@50")
    h = Harness(tmp_path, "nosignal:100000", monkeypatch)  # VPROC_OUTPUT_SIZE says 3840x2160

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="start"), what="mpv start")
            assert [e["mode"] for e in h.entries(event="start")] == ["preferred"]
            assert any("has no 3840x2160 mode" in e["message"] for e in h.processor.status()["errors"])
        finally:
            await h.processor.stop()

    run(scenario())


def test_restarts_an_output_that_stops_taking_frames(tmp_path, monkeypatch):
    # The first mpv freezes after 20 frames, like real mpv when the projector switches inputs.
    monkeypatch.setenv("FAKE_MPV_FREEZE", str(tmp_path / "froze"))
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch)

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frozen"), what="the frozen output")
            first_pid = h.entries(event="frozen")[0]["pid"]
            await h.until(lambda: [e for e in h.entries(event="frames", frames=10) if e["pid"] != first_pid],
                          timeout=20, what="playback on a restarted mpv")
            assert any("stopped taking frames" in e["message"] for e in h.processor.status()["errors"])
            # Same mode as before: only the output was restarted.
            assert [e["mode"] for e in h.entries(event="start")][-2:] == ["3840x2160@23.976"] * 2
        finally:
            await h.processor.stop()

    run(scenario())


class FakeDdc:
    """The display's SCDC status: locked, until `lost` is set; never answering while `off`."""

    def __init__(self):
        self.lost = False
        self.off = False
        self.reads = 0

    def status_flags(self) -> int:
        self.reads += 1
        if self.off:
            raise OSError("no answer")
        return 0x01 if self.lost else 0x0F


def test_restarts_the_output_when_the_display_loses_the_hdmi_lock(tmp_path, monkeypatch):
    import vproc.processor as processor_module

    monkeypatch.setattr(processor_module, "LINK_POLL", 0.1)
    monkeypatch.setattr(processor_module, "LINK_GRACE", 0.3)
    monkeypatch.setattr(processor_module, "STALL_RETRY", 1.0)
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch)
    ddc = FakeDdc()
    h.processor._ddc = ddc
    starts = lambda: len(h.entries(event="start"))  # noqa: E731
    link = lambda: h.processor.status()["output"]["hdmi_link"]["locked"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames", frames=10), what="playback")
            await h.until(lambda: link() is True, what="a locked link")
            before = starts()

            # Switched off or in standby: no answer, so no action.
            ddc.off = True
            await h.until(lambda: link() is None, what="the display not answering")
            await asyncio.sleep(1.5)
            assert starts() == before
            ddc.off = False

            # The projector switched inputs and came back without its lock.
            ddc.lost = True
            await h.until(lambda: starts() > before, what="the output restart")
            assert any("lost the HDMI signal" in e["message"] for e in h.processor.status()["errors"])
            ddc.lost = False
            await h.until(lambda: link() is True, what="the link locked again")
        finally:
            await h.processor.stop()

    run(scenario())


def test_a_display_never_seen_locked_is_left_alone(tmp_path, monkeypatch):
    import vproc.processor as processor_module

    monkeypatch.setattr(processor_module, "LINK_POLL", 0.1)
    monkeypatch.setattr(processor_module, "LINK_GRACE", 0.3)
    monkeypatch.setattr(processor_module, "STALL_RETRY", 0.5)
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch)
    ddc = FakeDdc()
    ddc.lost = True  # reports "not locked" even while the picture is fine
    h.processor._ddc = ddc

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames", frames=10), what="playback")
            started = len(h.entries(event="start"))
            reads = ddc.reads
            await h.until(lambda: ddc.reads > reads + 10, what="several readings")
            assert len(h.entries(event="start")) == started
        finally:
            await h.processor.stop()

    run(scenario())


def test_processing_latency_estimate(tmp_path, monkeypatch):
    h = Harness(tmp_path, "nosignal:2;2160p23976:yuv10:sdr:100000", monkeypatch)
    latency = lambda: h.processor.status()["output"]["latency_ms"]  # noqa: E731

    async def scenario():
        assert latency() is None  # not playing yet
        await h.processor.start()
        try:
            await h.until(lambda: latency() is not None, what="a latency estimate")
            frame, refresh = 1000 / 23.976, 1000 / 60  # the fake mpv reports a 60 Hz display
            # The frame arriving plus one refresh, and up to a full queue (depth 2) of frames on top.
            assert frame + refresh - 1 <= latency() <= 3 * frame + refresh + 1
        finally:
            await h.processor.stop()

    run(scenario())


def test_latency_counts_the_render_ahead_queue_when_rates_match(tmp_path, monkeypatch):
    # At 23.976 Hz for a 23.976 source the GPU's render-ahead queue never drains: it's part of the delay.
    monkeypatch.setenv("FAKE_MPV_DISPLAY_FPS", "23.976")
    h = Harness(tmp_path, "nosignal:2;2160p23976:yuv10:sdr:100000", monkeypatch, swapchain_depth=1)
    latency = lambda: h.processor.status()["output"]["latency_ms"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: latency() is not None, what="a latency estimate")
            assert h.entries(event="start")[-1]["options"]["swapchain-depth"] == "1"
            frame = 1000 / 23.976
            # The frame arriving, one refresh and one queued frame; up to a full capture queue on top.
            assert 3 * frame - 1 <= latency() <= 5 * frame + 1
        finally:
            await h.processor.stop()

    run(scenario())


def test_reports_frame_accounting_and_the_source_clock(tmp_path, monkeypatch):
    h = Harness(tmp_path, "nosignal:2;2160p23976:yuv10:sdr:100000", monkeypatch)
    capture = lambda: h.processor.status()["capture"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: capture()["source_clock"] is not None, what="a source clock reading")
            clock = capture()["source_clock"]
            assert clock["nominal"] == pytest.approx(24000 / 1001, abs=1e-6)
            assert clock["fps"] > 0
            assert clock["ppm"] is None  # far too early to trust
            assert set(capture()["skipped"]) == {"startup", "playback", "at_cuts"}
            assert capture()["missed"] == 0
        finally:
            await h.processor.stop()

    run(scenario())


def test_lldv_is_read_as_hdr10_when_enabled(tmp_path, monkeypatch):
    # LLDV without an HDR InfoFrame: SDR-flagged, BT.2020.
    h = Harness(tmp_path, "nosignal:100;2160p23976:yuv10:lldv:100000", monkeypatch, lldv="yes", lldv_peak=1390.0,
                lldv_primaries="p3")
    signal = lambda: h.processor.status()["signal"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            hdr = await h.until(lambda: [e for e in h.entries(event="loadfile") if "gamma=pq" in e["options"]["vf"]],
                                what="LLDV loaded as PQ")
            vf = hdr[0]["options"]["vf"]
            assert "primaries=display-p3" in vf and "max-luma=1390" in vf
            assert signal()["colorimetry"]["kind"] == "hdr10" and signal()["colorimetry"]["lldv"] is True
            assert signal()["colorimetry"]["primaries"] == "p3"
            assert "Dolby Vision (LLDV) · P3" in signal()["label"]
            # It counts as HDR for automatic preset switching.
            await h.until(lambda: h.processor.status()["presets"]["active"] == "HDR to SDR", what="HDR preset")
        finally:
            await h.processor.stop()

    run(scenario())


def test_lldv_is_left_alone_when_disabled(tmp_path, monkeypatch):
    h = Harness(tmp_path, "nosignal:100;2160p23976:yuv10:lldv:100000", monkeypatch, lldv="no")

    async def scenario():
        await h.processor.start()
        try:
            loads = await h.until(lambda: h.entries(event="loadfile"), what="a load")
            assert "gamma=pq" not in loads[0]["options"]["vf"]
            assert h.processor.status()["signal"]["colorimetry"]["kind"] == "sdr"
        finally:
            await h.processor.stop()

    run(scenario())


def test_sends_the_settled_delay_once_per_signal(tmp_path, monkeypatch):
    import vproc.processor as processor_module
    from test_lipsync import FakeProcessor

    monkeypatch.setattr(processor_module, "LIPSYNC_SETTLE", 0.5)
    avp = FakeProcessor()
    try:
        h = Harness(tmp_path, "nosignal:100;2160p23976:yuv10:sdr:100000", monkeypatch,
                    lipsync_urls=(avp.url("/api/atlas/input/1/lipsync/{delay_ms}"),), lipsync_offset=40)

        async def scenario():
            await h.processor.start()
            try:
                await h.until(lambda: avp.requests, timeout=20, what="the lip-sync request")
                await asyncio.sleep(4.5)  # two more stats events: nothing new to send
                assert len(avp.requests) == 1
                method, path = avp.requests[0]
                delay = int(path.rsplit("/", 1)[1])
                frame, refresh = 1000 / 23.976, 1000 / 60
                assert method == "POST" and delay % 5 == 0
                assert frame + refresh + 40 - 5 <= delay <= 3 * frame + refresh + 40 + 5
                assert h.processor.status()["lipsync"]["delay_ms"] == delay

                # A new offset is sent at once for the signal already playing.
                await h.processor.update_lipsync(h.processor.lipsync.urls, 300, "POST")
                assert avp.requests[1] == ("POST", path.rsplit("/", 1)[0] + f"/{delay - 40 + 300}")
                assert h.processor.status()["lipsync"]["offset_ms"] == 300
            finally:
                await h.processor.stop()

        run(scenario())
    finally:
        avp.close()


def test_the_delay_sent_counts_the_frames_waiting_in_mpv(tmp_path, monkeypatch):
    import vproc.processor as processor_module
    from test_lipsync import FakeProcessor

    monkeypatch.setattr(processor_module, "LIPSYNC_SETTLE", 0.5)
    monkeypatch.setattr(processor_module, "STARTUP_GRACE", 0.5)
    monkeypatch.setenv("FAKE_MPV_WAITING", "3")  # mpv shows each frame three frames after reading it
    avp = FakeProcessor()
    try:
        h = Harness(tmp_path, "1080p60:yuv10:sdr:100000", monkeypatch,
                    lipsync_urls=(avp.url("/api/atlas/input/1/lipsync/{delay_ms}"),), lipsync_offset=20)
        monkeypatch.setenv("MOCK_FRAME_INTERVAL_MS", "17")  # the signal's own rate, for the measurement

        async def scenario():
            await h.processor.start()
            try:
                await h.until(lambda: avp.requests, timeout=25, what="the lip-sync request")
                delay = int(avp.requests[0][1].rsplit("/", 1)[1])
                estimate = h.processor.status()["output"]["latency_ms"]
                # About three frames of 16.7 ms more than the estimate alone, to the nearest 5 ms.
                assert estimate + 20 + 2 * 1000 / 60 - 5 <= delay <= estimate + 20 + 4 * 1000 / 60 + 5
            finally:
                await h.processor.stop()

        run(scenario())
    finally:
        avp.close()


def test_game_mode_auto_follows_the_hyperion(tmp_path, monkeypatch):
    from test_game_auto import FakeHyperion

    from vproc import game_auto
    from vproc.game_auto import InputWatch

    monkeypatch.setattr(game_auto, "POLL", 0.05)
    h = Harness(tmp_path, "1080p60:yuv10:sdr:100000", monkeypatch)
    hyperion = FakeHyperion()
    hyperion.allm = {}  # no console asking: only the game input counts
    game = lambda: h.processor.status()["game"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        h.processor.game_watch = InputWatch("192.168.1.9", h.processor._on_game_auto, fetch=hyperion)
        try:
            await h.until(lambda: h.entries(event="loadfile"), what="playing")
            await h.processor.set_game_mode(mode="auto", inputs=[3])
            await h.until(lambda: game()["auto"]["input"] == 1, what="the Hyperion read")
            assert game()["on"] is False and game()["auto"]["input_name"] == "HDMI 1 · CoreELEC"

            hyperion.active = 3  # the PS5
            await h.until(lambda: game()["on"], what="game mode on with the game input")
            assert game()["overrides"]["deband"] is False
            await h.until(lambda: game()["render_ahead"] == 1, what="render-ahead 1 after the restart")

            hyperion.down = True  # out of reach: it stays as it is
            await h.until(lambda: not game()["auto"]["reachable"], what="the Hyperion out of reach")
            assert game()["on"] is True
            hyperion.down = False

            hyperion.active, hyperion.allm = 2, {2: "Enabled"}  # not a game input, but asking for low latency
            await h.until(lambda: game()["auto"]["allm"], what="the ALLM request read")
            assert game()["on"] is True
            hyperion.allm = {}
            await h.until(lambda: not game()["on"], what="game mode off once nothing asks")

            await h.processor.set_game_mode(on=True)  # the remote's switch: On, and Auto stops looking
            await asyncio.sleep(0.2)
            assert game()["mode"] == "on" and not h.processor.game_watch.running
        finally:
            await h.processor.stop()

    run(scenario())


def test_game_mode_lays_over_the_preset_and_restarts_for_render_ahead(tmp_path, monkeypatch):
    h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch)
    starts = lambda: h.entries(event="start")  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames", frames=10), what="playback")
            assert starts()[-1]["options"]["swapchain-depth"] == "2"
            # Frame-threaded decoding would hold a frame per CPU thread; slice threads hold none.
            assert starts()[-1]["options"]["vd-lavc-o"] == "thread_type=slice"
            preset = h.processor.store.values()
            before = len(starts())  # mpv has already restarted once, into the source's refresh rate

            await h.processor.set_game_mode(on=True)
            assert h.entries(event="set", name="deband", value=False)
            assert h.entries(event="set", name="hdr-peak-decay-rate", value=5.0)
            # Render-ahead is fixed when mpv starts, so the output restarts with 1, then says so.
            await h.until(lambda: len(starts()) == before + 1, what="the output restart")
            await h.until(lambda: h.entries(event="show-text"), what="the game mode message")
            assert starts()[-1]["options"]["swapchain-depth"] == "1"
            await h.until(lambda: h.processor.status()["game"]["render_ahead"] == 1, what="render-ahead 1")
            assert h.processor.store.values() == preset  # the preset itself is untouched

            # A change that leaves render-ahead alone applies live, without a restart.
            await h.processor.set_game_mode(changes={"no_deband": False})
            assert len(starts()) == before + 1

            await h.processor.set_game_mode(on=False)
            await h.until(lambda: len(starts()) == before + 2, what="the restart back to 2")
            assert starts()[-1]["options"]["swapchain-depth"] == "2"
            assert h.processor.status()["game"]["overrides"] == {}
        finally:
            await h.processor.stop()

    run(scenario())


def test_screen_colour_space_lays_over_every_preset(tmp_path, monkeypatch):
    h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch)

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames", frames=10), what="playback")
            preset = h.processor.store.values()
            assert preset["target-prim"] == "bt.709"

            # A projector set to BT.2020 that shows about P3: BT.2020 out, fitted into P3.
            await h.processor.set_screen_colour("bt2020-p3")
            assert h.entries(event="set", name="target-prim", value="bt.2020")
            assert h.entries(event="set", name="target-gamut", value="display-p3")
            assert h.processor.store.values() == preset  # the presets themselves are untouched

            # Back to BT.709: the preset's own values again.
            await h.processor.set_screen_colour("bt709")
            assert h.entries(event="set", name="target-prim", value="bt.709")
            assert h.entries(event="set", name="target-gamut", value="auto")  # mpv's default
        finally:
            await h.processor.stop()

    run(scenario())


def test_recorder_keeps_an_hdr_film_and_replays_it(tmp_path, monkeypatch):
    h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch)
    recorder = lambda: h.processor.recorder  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.processor.status()["output"]["highlights"], what="the highlight check")
            await h.processor.start_recording()
            await h.until(lambda: len(recorder().frames) >= 24 and recorder().curve, what="recorded frames")
            h.processor.stop_recording()
            status = h.processor.status()["output"]["recorder"]
            assert not status["recording"] and status["frames"] >= 24
            frame = recorder().frames[0]
            assert {"n", "samples", "top", "avg", "lit", "cut"} <= set(frame)

            settings = await h.processor.peak_settings()
            out = recorder().replay({**settings, "hdr-peak-decay-rate": 5})
            assert out["settings"]["hdr-peak-decay-rate"] == 5
            assert out["series"] and {"t", "frame", "recorded", "replayed", "cut"} <= set(out["series"][0])
        finally:
            await h.processor.stop()

    run(scenario())


def test_recorder_needs_hdr(tmp_path, monkeypatch):
    h = Harness(tmp_path, "1080p60:yuv10:sdr:100000", monkeypatch)

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames", frames=10), what="playback")
            with pytest.raises(ValueError):
                await h.processor.start_recording()
        finally:
            await h.processor.stop()

    run(scenario())


def test_live_view_samples_the_measured_scene(tmp_path, monkeypatch):
    h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch)
    scene = lambda: h.processor.status()["output"]["scene"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(scene, what="a scene sample")
            assert 100 < scene()["peak"] < 1000 and 0 < scene()["average"] < scene()["peak"]
        finally:
            await h.processor.stop()

    run(scenario())


def test_display_modes_are_grouped_by_size(tmp_path, monkeypatch):
    from vproc.displays import DisplayMode

    h = Harness(tmp_path, "nosignal:1", monkeypatch)
    h.processor._vulkan_modes = [
        DisplayMode(0, 1920, 1080, 60.0), DisplayMode(1, 3840, 2160, 59.94), DisplayMode(2, 3840, 2160, 23.976),
        DisplayMode(3, 3840, 2160, 23.976), DisplayMode(4, 4096, 2160, 24.0),
    ]
    assert h.processor.display_modes() == {
        "4096x2160": [24.0], "3840x2160": [23.976, 59.94], "1920x1080": [60.0],
    }


def test_test_pattern_replaces_the_source_and_gives_it_back(tmp_path, monkeypatch):
    h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch)
    loads = lambda: h.entries(event="loadfile")  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames", frames=10), what="playback")
            await h.processor.show_pattern("black")
            shown = loads()[-1]
            assert shown["url"].endswith("patterns/black-3840x2160.png")
            assert shown["options"]["vf"] == "format=primaries=bt.709:gamma=bt.1886"
            # A still image only stays up when timed and held open (mpv runs untimed for capture).
            assert shown["options"]["untimed"] == "no" and shown["options"]["keep-open"] == "always"
            assert h.processor.status()["pattern"]["active"] == "black"
            assert not h.processor.status()["output"]["playing"]
            assert h.entries(event="show-text")

            # New frames from the source don't take the screen back while the pattern is up.
            count = len(loads())
            await asyncio.sleep(0.5)
            assert len(loads()) == count

            await h.processor.show_pattern(None)
            await h.until(lambda: h.processor.status()["output"]["playing"], what="the source back")
            assert "rawvideo" in str(loads()[-1]["options"])
            with pytest.raises(KeyError):
                await h.processor.show_pattern("nope")
        finally:
            await h.processor.stop()

    run(scenario())


def test_a_preset_lut_reaches_mpv_as_its_file(tmp_path, monkeypatch):
    from test_luts import cube

    h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch)

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames", frames=10), what="playback")
            h.processor.luts.save("cal.cube", cube(2))
            await h.processor.update_settings({"target-lut": "cal.cube"})
            sent = h.entries(event="set", name="target-lut")[-1]["value"]
            assert sent == str(tmp_path / "data" / "luts" / "cal.cube")

            # A LUT that isn't there is left out, with a problem reported, rather than breaking the picture.
            await h.processor.update_settings({"target-lut": "gone.cube"})
            assert h.entries(event="set", name="target-lut")[-1]["value"] == ""
            assert any("gone.cube" in e["message"] for e in h.processor.status()["errors"])
        finally:
            await h.processor.stop()

    run(scenario())


def test_calibration_software_shows_its_patches_and_gives_the_source_back(tmp_path, monkeypatch):
    from test_luts import cube
    from test_pgen import FakeSoftware, message

    from vproc import pgen

    monkeypatch.setattr(pgen, "RETRY", 0.05)
    h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch)
    loads = lambda: h.entries(event="loadfile")  # noqa: E731
    lut = lambda: h.entries(event="set", name="target-lut")[-1]["value"]  # noqa: E731

    async def scenario():
        software = FakeSoftware()
        port = await software.start()
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames", frames=10), what="playback")
            h.processor.luts.save("cal.cube", cube(2))
            await h.processor.update_settings({"target-lut": "cal.cube"})
            assert lut().endswith("cal.cube")

            await h.processor.set_pattern_generator("127.0.0.1", port, True, False, True)
            await h.until(lambda: h.processor.pgen.connected, what="the software connected")
            assert h.processor.status()["output"]["playing"]  # nothing changes until a patch comes

            await software.send(message(1023, 1023, 1023, cx=0.1, cy=0.1))
            await h.until(lambda: "patch-" in loads()[-1]["url"], what="a patch on screen")
            await h.until(lambda: not h.processor.status()["output"]["playing"], what="the source set aside")
            shown = loads()[-1]
            assert shown["options"]["vf"] == "format=primaries=bt.709:gamma=bt.1886"
            assert lut() == ""  # measuring for a new LUT: the preset's is left out
            generator = h.processor.status()["pattern"]["generator"]
            assert generator["showing"] and generator["last"]["rgb"] == [1023, 1023, 1023]
            assert h.processor.status()["pattern"]["active"] is None

            # Each patch gets its own file; HDR patches go out as PQ, BT.2020.
            await h.processor.set_pattern_generator("127.0.0.1", port, True, True, False)
            await h.until(lambda: loads()[-1]["options"]["vf"] == "format=primaries=bt.2020:gamma=pq",
                          what="the patch again as HDR")
            assert lut().endswith("cal.cube")  # measuring through the LUT, to check it
            before = loads()[-1]["url"]
            await software.send(message(0, 512, 0, bits=10))
            await h.until(lambda: loads()[-1]["url"] != before, what="the next patch")

            # The software finishing its run gives the source back, and the LUT with it.
            software.let_go()
            await h.until(lambda: h.processor.status()["output"]["playing"], what="the source back")
            assert "rawvideo" in str(loads()[-1]["options"])
            assert not h.processor.status()["pattern"]["generator"]["showing"]

            # Disconnecting stops it trying again.
            await h.processor.set_pattern_generator("127.0.0.1", port, False, True, True)
            assert h.processor.status()["pattern"]["generator"]["state"] == "off"
        finally:
            await h.processor.stop()
            await software.stop()

    run(scenario())


def scale(h):
    """mpv's video-scale-x and -y as last set."""
    last = lambda name: (h.entries(event="set", name=name) or [{"value": 1.0}])[-1]["value"]  # noqa: E731
    return last("video-scale-x"), last("video-scale-y")


def test_a_windowboxed_picture_is_cropped_to_fill(tmp_path, monkeypatch):
    from vproc import bars

    monkeypatch.setattr(bars, "WINDOW", 0.6)
    monkeypatch.setenv("FAKE_MPV_BARS", "480,476,2880,1208")  # 2.39:1 inside a 4:3 frame
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch, fill_windowbox=True)
    picture = lambda: h.processor.status()["output"]["picture"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: picture() and picture()["filled"], what="the crop")
            assert picture()["aspect"] == 2.38 and picture()["windowboxed"]
            await h.until(lambda: scale(h) == (1.3333, 1.3333), what="the picture scaled to fill")
            # It eased there in steps rather than jumping.
            assert len(h.entries(event="set", name="video-scale-x")) > 3

            await h.processor.set_framing(dataclasses.replace(h.config, fill_windowbox=False))
            await h.until(lambda: scale(h) == (1.0, 1.0), what="the whole frame")
            assert not picture()["filled"]
        finally:
            await h.processor.stop()

    run(scenario())


def test_reframing_shots_doesnt_wait_for_the_long_window(tmp_path, monkeypatch):
    from vproc import bars

    monkeypatch.setattr(bars, "SETTLE", 0.5)  # bars.WINDOW stays at 30 s: far longer than this test waits
    monkeypatch.setenv("FAKE_MPV_BARS", "480,476,2880,1208")
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch, fill_windowbox=True, reframe_shots=True)
    picture = lambda: h.processor.status()["output"]["picture"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: picture() and picture()["filled"], what="the crop")
            assert picture()["shots"]
            await h.until(lambda: scale(h) == (1.3333, 1.3333), what="the picture scaled to fill")
        finally:
            await h.processor.stop()

    run(scenario())


def test_a_letterboxed_picture_is_enlarged(tmp_path, monkeypatch):
    from vproc import bars

    monkeypatch.setattr(bars, "WINDOW", 0.6)
    monkeypatch.setenv("FAKE_MPV_BARS", "0,120,3840,1920")  # 2:1 letterboxed
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch, enlarge_letterbox=True)
    picture = lambda: h.processor.status()["output"]["picture"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: picture() and picture()["enlarged"], what="the enlarged picture")
            assert picture()["letterboxed"] and not picture()["filled"]
            # 8 % off the sides (a 1.0714 zoom), and 5 % taller on top of that.
            await h.until(lambda: scale(h) == (1.0714, 1.125), what="the enlarged picture")

            await h.processor.set_framing(dataclasses.replace(h.config, enlarge_letterbox=False))
            await h.until(lambda: scale(h) == (1.0, 1.0), what="the whole frame")
            assert not picture()["enlarged"]
        finally:
            await h.processor.stop()

    run(scenario())


def align(h):
    """mpv's video-align-y as last set."""
    return (h.entries(event="set", name="video-align-y") or [{"value": 0.0}])[-1]["value"]


def test_subtitles_in_the_bottom_bar_stay_in_view(tmp_path, monkeypatch):
    from vproc import bars

    monkeypatch.setattr(bars, "WINDOW", 0.6)
    # The simulated card's letterbox picture: a 2.4:1 picture from row 140 to 940, and a line of
    # text in the bottom bar from 972 to 1004 that dlcap finds.
    monkeypatch.setenv("MOCK_PICTURE", "letterbox")
    monkeypatch.setenv("FAKE_MPV_BARS", "0,140,1920,800")
    h = Harness(tmp_path, "1080p60:yuv10:sdr:100000", monkeypatch, enlarge_letterbox=True, letterbox_cut=12,
                letterbox_stretch=6)
    picture = lambda: h.processor.status()["output"]["picture"]  # noqa: E731
    large = bars.BarDetector(1920, 1080).enlarged(bars.Box(0, 140, 1920, 800), bars.SIZES["Large"]).scale(1920, 1080)

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: picture() and picture()["subtitles"] == ["bottom"], what="the subtitles found")
            # Large's full size (which would push the text off), moved up so the text stays on screen.
            await h.until(lambda: scale(h) == large and align(h) > 0, what="the picture moved up")
            zoom = large[1]
            top = 1080 * (1 - zoom) * (1 + align(h)) / 2  # where mpv puts the frame's top on screen
            assert (1080 - top) / zoom >= 1004  # the last row on screen is below the text
        finally:
            await h.processor.stop()

    run(scenario())


def test_highlights_over_the_curve_are_counted(tmp_path, monkeypatch):
    # The simulated card's letterbox picture has white text at full PQ (10 000 nits); the fake mpv's
    # tone mapping peaks at a few hundred, so every frame it shows clipped.
    monkeypatch.setenv("MOCK_PICTURE", "letterbox")
    h = Harness(tmp_path, "1080p60:yuv10:pq:100000:1000", monkeypatch)
    highlights = lambda: h.processor.status()["output"]["highlights"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: highlights() and highlights()["checked"] >= 20, what="frames checked")
            status = highlights()
            assert status["clipped"] == status["checked"] and status["episodes"] == 1
            assert status["recent"][0]["frame_peak"] == 10000
            cuts = h.processor.status()["output"]["cuts"]  # a still picture: no cuts, but counted
            assert cuts["cuts"] == 0 and cuts["seconds"] > 0
        finally:
            await h.processor.stop()

    run(scenario())


def test_sdr_has_no_highlight_check(tmp_path, monkeypatch):
    h = Harness(tmp_path, "1080p60:yuv10:sdr:100000", monkeypatch)

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.processor.status()["output"]["playing"], what="playing")
            await asyncio.sleep(0.5)
            assert h.processor.status()["output"]["highlights"] is None
        finally:
            await h.processor.stop()

    run(scenario())


def test_a_picture_size_lasts_until_the_signal_changes(tmp_path, monkeypatch):
    from vproc import bars

    monkeypatch.setattr(bars, "WINDOW", 0.6)
    monkeypatch.setenv("FAKE_MPV_BARS", "0,120,3840,1920")  # 2:1 letterboxed
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch, enlarge_letterbox=True)
    size = lambda: h.processor.status()["size"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: scale(h) == (1.0714, 1.125), what="the settings' size (Medium)")
            assert size() == {"current": "Medium", "chosen": False, "options": list(bars.SIZES), "nls": "off", "widen": "off",
                      "screen": {"shape": "16:9", "lens": "none"}, "subtitles": "keep"}

            await h.processor.set_size("Off")
            await h.until(lambda: scale(h) == (1.0, 1.0), what="the picture as it is")
            assert size()["current"] == "Off" and size()["chosen"]
            assert h.entries(event="show-text")[-1]["args"][0].startswith("Picture size: Off")

            await h.processor.set_size(None)  # back to the settings
            await h.until(lambda: scale(h) == (1.0714, 1.125), what="Medium again")
            with pytest.raises(KeyError):
                await h.processor.set_size("Huge")
        finally:
            await h.processor.stop()

    run(scenario())


def test_a_new_picture_size_is_previewed_on_the_whole_picture(tmp_path, monkeypatch):
    from vproc import bars, processor

    monkeypatch.setattr(bars, "WINDOW", 0.6)
    monkeypatch.setattr(processor, "PREVIEW_SECONDS", 0.6)
    monkeypatch.setenv("FAKE_MPV_BARS", "0,120,3840,1920")  # 2:1 letterboxed
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch, enlarge_letterbox=True)
    large = bars.BarDetector(3840, 2160).enlarged(bars.Box(0, 120, 3840, 1920), bars.SIZES["Large"]).scale(3840, 2160)

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: scale(h) == (1.0714, 1.125), what="Medium, from the settings")
            await h.processor.set_size("Large")
            # The whole picture, with the border showing what Large keeps...
            await h.until(lambda: scale(h) == (1.0, 1.0), what="the whole picture")
            overlay = h.entries(event="overlay")[-1]
            assert overlay["format"] == "ass-events" and "Picture size: Large" in overlay["data"]
            # ...then, once the preview is over, Large itself.
            await h.until(lambda: scale(h) == large, what="Large")
            assert h.entries(event="overlay")[-1]["format"] == "none"
        finally:
            await h.processor.stop()

    run(scenario())


def test_frames_waiting_in_mpv_are_measured(tmp_path, monkeypatch):
    from vproc import processor

    monkeypatch.setattr(processor, "STARTUP_GRACE", 0.5)
    monkeypatch.setenv("FAKE_MPV_WAITING", "6")  # mpv shows each frame six frames after reading it
    h = Harness(tmp_path, "1080p60:yuv10:sdr:100000", monkeypatch)
    # Frames at the signal's own rate (60 fps), not the harness's quick default: the measurement
    # brings dlcap's count up to the moment mpv is asked at the signal's frame rate.
    monkeypatch.setenv("MOCK_FRAME_INTERVAL_MS", "17")
    pipeline = lambda: h.processor.status()["output"]["pipeline"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: pipeline() is not None, what="a measurement", timeout=15)
            measured = pipeline()
            assert 4.5 <= measured["waiting_frames"] <= 7.5
            # The measured delay is the estimate plus those frames, 16.7 ms each at 60 fps.
            estimate = h.processor.status()["output"]["latency_ms"]
            assert measured["latency_ms"] == pytest.approx(estimate + 1000 / 60 * measured["waiting_frames"], abs=2)
            # Each frame's peak came from dlcap as it was written, so it was here those six frames,
            # about 100 ms, before mpv showed the frame (less half a frame for when mpv was asked).
            lead = measured["peak_lead"]
            assert 50 <= lead["lowest_ms"] <= lead["lead_ms"] <= 150 and lead["readings"] >= 1
            assert 0 <= lead["transit_ms"] < 50  # dlcap to vproc
        finally:
            await h.processor.stop()

    run(scenario())


def test_look_ahead_holds_frames_back_outside_game_mode(tmp_path, monkeypatch):
    from vproc import processor

    monkeypatch.setattr(processor, "STARTUP_GRACE", 0.5)
    monkeypatch.setenv("FAKE_MPV_WAITING", "1")  # mpv shows each frame a frame after reading it
    h = Harness(tmp_path, "1080p60:yuv10:sdr:100000", monkeypatch, lookahead=4)
    monkeypatch.setenv("MOCK_FRAME_INTERVAL_MS", "17")
    pipeline = lambda: h.processor.status()["output"]["pipeline"]  # noqa: E731
    segment = lambda: h.processor.status()["signal"]["segment"]["id"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: (pipeline() or {}).get("peak_lead"), what="a lead", timeout=15)
            held = pipeline()
            # Four frames held after measuring, a frame in mpv: about 5 frames, less half a frame.
            # (The mock card runs a little under 60 fps with the sanitizers, so frames come nearer 20 ms.)
            assert held["held"] == 4 and 60 <= held["peak_lead"]["lowest_ms"] <= 140
            estimate = h.processor.status()["output"]["latency_ms"]

            first = segment()
            await h.processor.set_game_mode(on=True)  # none in game mode: a new segment without it
            await h.until(lambda: segment() != first and (pipeline() or {}).get("peak_lead"), what="game mode's lead",
                          timeout=15)
            await h.until(lambda: pipeline()["held"] == 0, what="nothing held")
            assert pipeline()["peak_lead"]["lowest_ms"] < 40
            assert h.processor.status()["output"]["latency_ms"] <= estimate - 4 * 1000 / 60 + 2

            await h.processor.set_game_mode(on=False)
            await h.processor.set_lookahead(1)
            await h.until(lambda: (pipeline() or {}).get("held") == 1, what="one frame held", timeout=15)
            assert not h.entries(event="misaligned")  # every new segment read from its first frame
        finally:
            await h.processor.stop()

    run(scenario())


def test_the_guard_rolls_off_a_coming_highlight_and_then_nothing(tmp_path, monkeypatch):
    from test_guard import frame

    h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch, highlight_guard=True)
    opts = lambda: [e["value"] for e in h.entries(event="set", name="glsl-shader-opts")]  # noqa: E731
    shaders = lambda: [e["value"] for e in h.entries(event="set", name="glsl-shaders")]  # noqa: E731
    rolled = lambda o: "hl_top=1," not in o + ","  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.processor.status()["output"]["guard"]["watching"], what="the guard watching")
            assert "highlights.glsl" in str(h.processor._mpv_value("glsl-shaders", "off"))  # loaded with mpv
            # A steady scene, then a flash far over its curve: all handed over at once, as dlcap would
            # in a burst, so nothing else gets between them.
            for n in range(1_000_000, 1_000_030):
                h.processor._guard_frame(frame(n, 300), time.monotonic())
            h.processor._guard_frame(frame(1_000_030, 950), time.monotonic())
            assert h.processor.status()["output"]["guard"] == {"enabled": True, "watching": True, "on": True,
                                                                "times": 1}
            await h.until(lambda: any(rolled(o) for o in opts()), what="the roll-off")
            first = next(o for o in opts() if rolled(o))
            assert "hl_knee=" in first and "hl_peak=" in first
            # The card's own frames carry on from there: they fit, so the shader changes nothing again.
            await h.until(lambda: not rolled(opts()[-1]), what="the roll-off undone")
            assert h.processor.status()["output"]["guard"]["on"] is False

            await h.processor.set_game_mode(on=True)  # never in game mode
            assert not h.processor.status()["output"]["guard"]["watching"]
            assert "highlights.glsl" not in str(shaders()[-1])
            await h.processor.set_game_mode(on=False)
            await h.processor.set_highlight_guard(False)  # and dropped when turned off
            assert "highlights.glsl" not in str(shaders()[-1])
            assert h.processor.status()["output"]["guard"]["enabled"] is False
        finally:
            await h.processor.stop()

    run(scenario())


def test_a_tone_curve_change_waits_while_sdr_plays(tmp_path, monkeypatch):
    # Only HDR is tone-mapped, so changing a libplacebo-only setting during SDR doesn't restart mpv.
    h = Harness(tmp_path, "1080p60:yuv10:sdr:100000", monkeypatch)

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames", frames=10), what="playback")
            starts = len(h.entries(event="start"))
            await h.processor.update_settings({"knee-adaptation": 0.25})
            await asyncio.sleep(0.5)
            assert len(h.entries(event="start")) == starts
        finally:
            await h.processor.stop()

    run(scenario())


def test_lldv_is_recognised_by_itself(tmp_path, monkeypatch):
    # The default, auto: SDR-flagged BT.2020 is read as LLDV while the picture stays within the LLDV peak.
    h = Harness(tmp_path, "nosignal:100;2160p23976:yuv10:lldv:100000", monkeypatch)

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: [e for e in h.entries(event="loadfile") if "gamma=pq" in e["options"]["vf"]],
                          what="LLDV loaded as PQ")
            await h.until(lambda: h.entries(event="frames", frames=50), what="a couple of seconds of frames")
            assert h.processor.status()["signal"]["colorimetry"]["lldv"] is True
            assert not h.entries(event="set", name="vf")
        finally:
            await h.processor.stop()

    run(scenario())


def test_sdr_sent_as_bt2020_is_found_out(tmp_path, monkeypatch):
    # Full-white blocks are far brighter than LLDV mapped to 1000 nits can be: it's SDR after all.
    monkeypatch.setenv("MOCK_PICTURE", "letterbox")
    h = Harness(tmp_path, "nosignal:100;2160p23976:yuv10:lldv:100000", monkeypatch)
    colorimetry = lambda: h.processor.status()["signal"]["colorimetry"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: [e for e in h.entries(event="loadfile") if "gamma=pq" in e["options"]["vf"]],
                          what="read as LLDV at first")
            vf = await h.until(lambda: h.entries(event="set", name="vf"), what="read again as SDR")
            assert "gamma=pq" not in vf[-1]["value"]
            assert colorimetry()["kind"] == "sdr" and colorimetry()["lldv"] is False
            assert h.processor.status()["output"]["highlights"] is None
        finally:
            await h.processor.stop()

    run(scenario())


def test_on_screen_info_shows_a_new_signal_once(tmp_path, monkeypatch):
    from vproc import processor as processor_module

    monkeypatch.setattr(processor_module, "VIDEO_INFO_AFTER", 0.2)
    h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch)
    cards = lambda: [e for e in h.entries(event="overlay") if "Video" in e.get("data", "")]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(cards, what="the video card")
            assert "2160p23.976 · HDR10" in cards()[0]["data"]
            assert h.processor.status()["hyperion"] is None  # no Hyperion set
            # Turned off, a restart of the output on the same signal shows nothing either way.
            await h.processor.set_on_screen_info("", volume=True, audio=True, video=False)
            assert not h.processor.osd_info.show_video
        finally:
            await h.processor.stop()

    run(scenario())


def test_picture_on_screen_follows_the_bars_and_the_placement(tmp_path, monkeypatch):
    from vproc.bars import Box
    from vproc.source import Segment

    h = Harness(tmp_path, "nosignal:1", monkeypatch)
    p = h.processor
    assert p._picture_on_screen() == (0.0, 0.0, 1.0, 1.0)  # nothing playing: the whole screen
    p._segment = Segment.from_event({"segment": 1, "path": "x", "width": 3840, "height": 2160, "row_bytes": 1,
                                     "frame_bytes": 1, "fps_num": 24000, "fps_den": 1001, "pixel_format": "v210"})
    p._loaded_segment = 1
    p._picture = Box(0, 276, 3840, 1608)  # 2.39:1 inside the frame
    left, top, right, bottom = p._picture_on_screen()
    assert (left, right) == (0.0, 1.0) and abs(top - 276 / 2160) < 1e-6 and abs(bottom - 1884 / 2160) < 1e-6
    p._placement = (1.0, 2160 / 1608, 0.0)  # enlarged to fill the screen's height
    left, top, right, bottom = p._picture_on_screen()
    assert abs(top) < 1e-6 and abs(bottom - 1) < 1e-6


def test_menu_changes_the_active_preset_from_the_remote(tmp_path, monkeypatch):
    h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch)
    menus = lambda: [e for e in h.entries(event="overlay") if "Picture preset" in e.get("data", "")]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames", frames=10), what="playback")
            names = list(h.processor.store.state.presets)
            before = h.processor.store.state.active
            await h.processor.menu_key("menu")
            await h.until(menus, what="the menu")
            await h.processor.menu_key("right" if before != names[-1] else "left")
            assert h.processor.store.state.active != before
            await h.processor.menu_key("back")
            assert not h.processor.osd_menu.open
        finally:
            await h.processor.stop()

    run(scenario())


def test_alignment_moves_the_picture_and_survives_an_output_restart(tmp_path, monkeypatch):
    h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch)

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames", frames=10), what="playback")
            await h.processor.set_alignment(x=8)
            pans = lambda: [e["value"] for e in h.entries(event="set", name="video-pan-x")]  # noqa: E731
            assert pans() and pans()[-1] > 0
            assert h.processor.status()["alignment"]["x"] == 8
            with pytest.raises(ValueError):
                await h.processor.set_alignment(x=10_000)
            count = len(pans())
            await h.processor.restart_output()
            await h.until(lambda: len(pans()) > count, what="the pan set again on the new mpv")
        finally:
            await h.processor.stop()

    run(scenario())


def test_nls_loads_its_shader_and_squeezes_the_sides_of_an_enlarged_picture(tmp_path, monkeypatch):
    from vproc import bars

    monkeypatch.setattr(bars, "WINDOW", 0.6)
    monkeypatch.setenv("FAKE_MPV_BARS", "0,120,3840,1920")  # 2:1 letterboxed
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch, enlarge_letterbox=True, nls="full")
    shaders = lambda: [e["value"] for e in h.entries(event="set", name="glsl-shaders")]  # noqa: E731
    opts = lambda: [e["value"] for e in h.entries(event="set", name="glsl-shader-opts")]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            # A 2:1 picture needs to be 1.125 bigger. With NLS Medium may cut 8 % and squeeze in the
            # sides, so it's enlarged evenly, with no stretch, and the sides squeezed to fit.
            await h.until(lambda: opts() and "nls_k=0," not in opts()[-1] + ",", what="the sides squeezed")
            assert "nls_a=0.5" in opts()[-1]
            await h.until(lambda: abs(scale(h)[1] - 1.125) < 0.001, what="the picture eased to its size")
            sx, sy = scale(h)
            assert sx < sy  # evenly to the height, and more of the width than that scale would show
            assert "nls.glsl" in str(h.processor._mpv_value("glsl-shaders", "off"))  # loaded with mpv
            assert h.processor.status()["size"]["nls"] == "full"

            await h.processor.set_nls("off")  # dropped, and back, without restarting mpv
            assert shaders() and "nls.glsl" not in str(shaders()[-1])
            await h.processor.set_nls("gentle")
            assert "nls.glsl" in str(shaders()[-1])
            with pytest.raises(ValueError):
                await h.processor.set_nls("wobbly")
        finally:
            await h.processor.stop()

    run(scenario())


def test_a_4_3_picture_is_widened(tmp_path, monkeypatch):
    from vproc import bars

    monkeypatch.setattr(bars, "WINDOW", 0.6)
    monkeypatch.setenv("FAKE_MPV_BARS", "480,0,2880,2160")  # 4:3 between bars left and right
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch, widen="fully")
    opts = lambda: [e["value"] for e in h.entries(event="set", name="glsl-shader-opts")]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: scale(h) == (1.3333, 1.0), what="the picture widened to the screen's width")
            await h.until(lambda: opts() and "nls_k=-" in opts()[-1], what="the edges stretched out")
            assert h.processor.status()["size"]["widen"] == "fully"
            await h.processor.set_widen("off")
            await h.until(lambda: scale(h) == (1.0, 1.0), what="the whole frame again")
            with pytest.raises(ValueError):
                await h.processor.set_widen("wide")
        finally:
            await h.processor.stop()

    run(scenario())


def test_a_scope_screen_gets_16_9_pictures_fitted_into_it(tmp_path, monkeypatch):
    from vproc import bars

    monkeypatch.setattr(bars, "WINDOW", 0.6)
    monkeypatch.setenv("FAKE_MPV_BARS", "0,0,3840,2160")  # a 16:9 picture, no bars
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch, screen_shape="2.39:1")

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: scale(h) == (0.7438, 0.7438), what="the frame fitted to the scope screen's height")
            assert h.processor.status()["size"]["screen"] == {"shape": "2.39:1", "lens": "none"}
            await h.processor.set_screen_shape("16:9", "1.33x")
            await h.until(lambda: scale(h) == (0.75, 1.0), what="the frame made narrower for the lens")
            await h.processor.set_screen_shape("16:9", "none")
            await h.until(lambda: scale(h) == (1.0, 1.0), what="the whole frame as it is again")
        finally:
            await h.processor.stop()

    run(scenario())


def test_subtitles_can_be_moved_into_the_picture(tmp_path, monkeypatch):
    from vproc import bars
    from vproc.capture import CaptureProcess

    monkeypatch.setattr(bars, "WINDOW", 0.6)
    monkeypatch.setenv("MOCK_PICTURE", "letterbox")  # picture 13 % to 87 % of the height, text at 90 % to 93 %
    monkeypatch.setenv("FAKE_MPV_BARS", "0,282,3840,1596")
    sent = []
    send = CaptureProcess.send

    async def recording(self, cmd, **fields):
        sent.append((cmd, fields))
        await send(self, cmd, **fields)

    monkeypatch.setattr(CaptureProcess, "send", recording)
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch, subtitles="move", enlarge_letterbox=True,
                letterbox_cut=25, letterbox_stretch=8)
    moves = lambda: [f for cmd, f in sent if cmd == "subtitles"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: moves() and moves()[-1]["bottom"][2] > 0, what="the subtitles moved up")
            start, end, _ = moves()[-1]["bottom"]
            assert 1870 <= start <= 1944 and end >= 2009  # from below the picture to past the text (1944-2009)
            assert h.processor._bars.move_subtitles and h.processor.status()["size"]["subtitles"] == "move"
            await h.until(lambda: scale(h)[1] > 1.3, what="Fill, not shrunk to keep the text")
            await h.processor.set_subtitles("keep")
            assert moves()[-1] == {"bottom": [0, 0, 0], "top": [0, 0, 0]}  # dlcap stops moving them
            assert not h.processor._bars.move_subtitles
            with pytest.raises(ValueError):
                await h.processor.set_subtitles("hide")
        finally:
            await h.processor.stop()

    run(scenario())


def test_a_two_line_subtitle_is_kept_in_view_rather_than_moved(tmp_path, monkeypatch):
    from vproc import bars
    from vproc.capture import CaptureProcess

    monkeypatch.setattr(bars, "WINDOW", 0.6)
    monkeypatch.setenv("MOCK_PICTURE", "two-lines")  # the first line over the picture, the second in the bar
    monkeypatch.setenv("FAKE_MPV_BARS", "0,282,3840,1596")
    sent = []
    send = CaptureProcess.send

    async def recording(self, cmd, **fields):
        sent.append((cmd, fields))
        await send(self, cmd, **fields)

    monkeypatch.setattr(CaptureProcess, "send", recording)
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch, subtitles="move", enlarge_letterbox=True,
                letterbox_cut=25, letterbox_stretch=8)
    moves = lambda: [f for cmd, f in sent if cmd == "subtitles"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.processor._bars and h.processor._bars.unmovable("bottom"),
                          what="dlcap finding the first line over the picture")
            await h.until(lambda: moves() and moves()[-1]["bottom"] == [0, 0, 0], what="the bar left alone")
            await h.until(lambda: scale(h)[1] < 1.3, what="the picture kept smaller, so both lines show")
        finally:
            await h.processor.stop()

    run(scenario())


def test_geometry_loads_its_shader_with_the_first_point_moved(tmp_path, monkeypatch):
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch)
    shaders = lambda: [e["value"] for e in h.entries(event="set", name="glsl-shaders")]  # noqa: E731
    opts = lambda: [e["value"] for e in h.entries(event="set", name="glsl-shader-opts")]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.entries(event="frames"), what="the picture playing")  # mpv settled
            assert "geometry.glsl" not in str(h.processor._mpv_value("glsl-shaders", "off"))  # nothing moved
            await h.processor.set_geometry("tr", -6, 4)
            await h.until(lambda: shaders() and "geometry.glsl" in str(shaders()[-1]), what="the shader loaded")
            started_with = h.processor._mpv_options(h.processor._target_values())["glsl-shaders"]
            assert "geometry.glsl" in str(started_with)  # and a new mpv starts with it
            await h.until(lambda: opts() and "geo_tr_x=-6" in opts()[-1] and "geo_tr_y=4" in opts()[-1],
                          what="the point's move")
            await h.processor.set_geometry("tr", -8)  # a second move only changes the values
            await h.until(lambda: "geo_tr_x=-8" in opts()[-1] and "geo_tr_y=4" in opts()[-1], what="the new move")
            assert h.processor.status()["geometry"]["moved"] == 1
            await h.processor.set_geometry(reset=True)
            await h.until(lambda: "geometry.glsl" not in str(shaders()[-1]), what="the shader dropped")
            with pytest.raises(ValueError):
                await h.processor.set_geometry("middle", 1, 1)
        finally:
            await h.processor.stop()

    run(scenario())


def test_the_projectors_light_is_set_for_each_settled_signal(tmp_path, monkeypatch):
    from test_projector import FakeProjector

    from vproc import processor as processor_module

    monkeypatch.setattr(processor_module, "VIDEO_INFO_AFTER", 0.2)

    async def scenario():
        fake = FakeProjector(light=50)
        port = await fake.start()
        h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch, projector_host=f"127.0.0.1:{port}",
                    light_sdr=40, light_hdr=90)
        await h.processor.start()
        try:
            await h.until(lambda: fake.light == 40, what="SDR's light output")
            # vproc takes the new light once the projector answers, a moment after the projector has it.
            await h.until(lambda: h.processor.status()["projector"]["light"] == 40, what="vproc told the light")
            backend = h.processor.osd_menu._backend
            assert backend.light() == (40, None)
            await h.processor.osd_menu.step("light_output", 1)  # the Picture menu's row, a press right
            assert fake.light == 45
            await h.processor.set_projector(f"127.0.0.1:{port}", "", 30, 90)  # System settings changed
            assert fake.light == 30
        finally:
            await h.processor.stop()
            await fake.stop()

    run(scenario())


def test_a_dark_hdr_scene_dims_the_laser_and_the_tone_mappings_peak_with_it(tmp_path, monkeypatch):
    from test_projector import FakeProjector

    from vproc import dimming
    from vproc import processor as processor_module

    monkeypatch.setattr(processor_module, "VIDEO_INFO_AFTER", 0.2)
    monkeypatch.setattr(dimming, "STEP_EVERY", 0.02)
    monkeypatch.setattr(processor_module, "STEP_EVERY", 0.02)
    peaks = lambda: [e["value"] for e in h.entries(event="set", name="target-peak")]  # noqa: E731

    async def scenario():
        nonlocal h
        fake = FakeProjector(light=100)
        port = await fake.start()
        h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch, projector_host=f"127.0.0.1:{port}",
                    light_sdr=40, light_hdr=100, light_dimming=True)
        await h.processor.start()
        try:
            # The simulated picture is black: the laser eases down to Output 0, a step at a time.
            await h.until(lambda: fake.light == 0, what="the laser dimmed for the dark scene")
            steps = [c for c in fake.commands if c.startswith("light_output_val ") and "?" not in c]
            assert len(steps) >= 100 // dimming.STRENGTHS["normal"][1]  # never more than a step at a time
            await h.until(lambda: peaks() and peaks()[-1] == 68, what="the peak told, in whole nits")
            assert all(isinstance(p, int) for p in peaks()) and not h.processor.status()["errors"]
            status = h.processor.status()["projector"]["dimming"]
            assert status["active"] and status["output"] == 0 and status["share"] == pytest.approx(0.677)

            await h.processor.set_projector(f"127.0.0.1:{port}", "", 40, 100, False)  # turned off
            assert fake.light == 100 and peaks()[-1] == 100  # full light, full peak
        finally:
            await h.processor.stop()
            await fake.stop()

    h = None
    run(scenario())


def test_a_bright_frame_on_its_way_brings_the_laser_up_at_once(tmp_path, monkeypatch):
    from test_guard import frame
    from test_projector import FakeProjector

    from vproc import dimming
    from vproc import processor as processor_module

    monkeypatch.setattr(processor_module, "VIDEO_INFO_AFTER", 0.2)
    monkeypatch.setattr(dimming, "STEP_EVERY", 0.02)
    monkeypatch.setattr(processor_module, "STEP_EVERY", 0.02)

    async def scenario():
        fake = FakeProjector(light=100)
        port = await fake.start()
        h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch, projector_host=f"127.0.0.1:{port}",
                    light_hdr=100, light_dimming=True, dimming_strength="strong")
        await h.processor.start()
        try:
            await h.until(lambda: fake.light == 0, what="the laser dimmed for the black picture")
            monkeypatch.setattr(processor_module, "STEP_EVERY", 5.0)  # its regular steps, far apart now
            await asyncio.sleep(0.1)
            started = time.monotonic()
            h.processor._dim_frame(frame(10**6, 1000))  # a bright frame, measured ahead of the picture
            await h.until(lambda: fake.light == 100, what="the laser straight back up", timeout=4)
            assert time.monotonic() - started < 1.0  # not on its next 5-second step
            assert h.processor.status()["projector"]["answer_ms"] is not None
        finally:
            await h.processor.stop()
            await fake.stop()

    run(scenario())


def test_the_laser_comes_up_as_the_bright_frame_reaches_the_screen_not_before(tmp_path, monkeypatch):
    # A bright frame measured 300 ms before it's shown, a projector that answers in about 20 ms: the
    # laser comes up about 280 ms later, with the frame, not over the darker frames still showing.
    from test_guard import frame
    from test_projector import FakeProjector

    from vproc import dimming
    from vproc import processor as processor_module

    monkeypatch.setattr(processor_module, "VIDEO_INFO_AFTER", 0.2)
    monkeypatch.setattr(dimming, "STEP_EVERY", 0.02)
    monkeypatch.setattr(processor_module, "STEP_EVERY", 0.02)

    async def scenario():
        fake = FakeProjector(light=100)
        port = await fake.start()
        h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch, projector_host=f"127.0.0.1:{port}",
                    light_hdr=100, light_dimming=True, dimming_strength="strong")
        await h.processor.start()
        try:
            await h.until(lambda: fake.light == 0, what="the laser dimmed for the black picture")
            monkeypatch.setattr(processor_module, "STEP_EVERY", 5.0)
            monkeypatch.setattr(h.processor._lead, "seconds", lambda: 0.3)
            monkeypatch.setattr(h.processor.projector, "answer_ms", lambda: 20)
            await asyncio.sleep(0.1)
            started = time.monotonic()
            h.processor._dim_frame(frame(10**6, 1000))
            await asyncio.sleep(0.15)
            assert fake.light == 0  # the frame is still on its way: the dark frames keep their light
            await h.until(lambda: fake.light == 100, what="the laser up with the frame", timeout=2)
            assert 0.25 < time.monotonic() - started < 0.6
        finally:
            await h.processor.stop()
            await fake.stop()

    run(scenario())


def test_compare_shows_the_hdr_picture_without_tone_mapping_for_a_while(tmp_path, monkeypatch):
    from vproc import processor as processor_module

    monkeypatch.setattr(processor_module, "COMPARE_FOR", 1.0)
    h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch)
    last = lambda name: h.entries(event="set", name=name)[-1]["value"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.processor.status()["output"]["playing"], what="HDR playing")
            await h.until(lambda: h.processor.status()["compare"]["available"], what="the HDR signal settled")
            curve = h.processor.store.values()["tone-mapping"]
            await h.processor.set_compare(True)
            assert last("tone-mapping") == "clip" and float(last("hdr-contrast-recovery")) == 0
            assert processor_module.HIGHLIGHT_SHADER_PATH not in h.processor._own_shaders()
            status = h.processor.status()["compare"]
            assert status["live"] and 0 < status["seconds_left"] <= 1 and status["curve"] == curve
            assert any("Without tone mapping" in str(e) for e in h.entries(event="show-text"))
            # It goes back to the curve by itself.
            await h.until(lambda: not h.processor.status()["compare"]["live"], what="back to the curve", timeout=5)
            assert last("tone-mapping") == curve
        finally:
            await h.processor.stop()

    run(scenario())


def test_freeze_and_split_shows_the_frame_without_and_with_tone_mapping(tmp_path, monkeypatch):
    from vproc import processor as processor_module
    from vproc.split import _read

    monkeypatch.setattr(processor_module, "SPLIT_SETTLE", 0.01)
    h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch)
    last = lambda name: h.entries(event="set", name=name)[-1]["value"]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.processor.status()["output"]["playing"], what="HDR playing")
            await h.until(lambda: h.processor.status()["compare"]["available"], what="the HDR signal settled")
            curve = h.processor.store.values()["tone-mapping"]
            await h.processor.set_split(True)
            grabs = h.entries(event="screenshot")
            assert [g["tone_mapping"] for g in grabs] == [curve, "clip"] and all(g["paused"] for g in grabs)
            assert all(g["mode"] == "window" for g in grabs)
            # The joined frame: the grab without tone mapping (red) on the left, the curve's (blue) on the right.
            shown = h.entries(event="loadfile")[-1]
            assert "split-1.png" in shown["url"] and "gamma=" in shown["options"]["vf"]
            assert Path(shown["url"]).parent == tmp_path / "data" / "split"  # not the small run folder
            _, _, _, _, rows = _read(Path(shown["url"]).read_bytes())
            assert rows[1:1 + 24] == b"\xff\x00\x00" * 4 + b"\x00\x00\xff" * 4
            # Shown as grabbed: the curve back, nothing applied twice, labels on screen, the laser held.
            assert last("tone-mapping") == curve and last("target-lut") == "" and last("pause") is False
            assert processor_module.HIGHLIGHT_SHADER_PATH not in h.processor._own_shaders()
            assert "Without tone mapping" in h.entries(event="overlay")[-1]["data"]
            assert h.processor.status()["compare"]["split"] and h.processor.status()["pattern"]["active"] is None
            assert str(last("screenshot-png-filter")) != "0"  # mpv's own setting back
            # Pressed again: the source again, the labels gone.
            await h.processor.set_split(False)
            await h.until(lambda: h.processor.status()["output"]["playing"], what="the source back")
            assert h.entries(event="overlay")[-1]["format"] == "none"
            assert not h.processor.status()["compare"]["split"]
        finally:
            await h.processor.stop()

    run(scenario())


def test_compare_refuses_an_sdr_signal(tmp_path, monkeypatch):
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch)

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: h.processor.status()["output"]["playing"], what="SDR playing")
            with pytest.raises(ValueError, match="isn't HDR"):
                await h.processor.set_compare(True)
            with pytest.raises(ValueError, match="needs an HDR picture"):
                await h.processor.set_split(True)
            assert any("needs an HDR signal" in str(e) for e in h.entries(event="show-text"))
            assert not h.processor.status()["compare"]["available"]
        finally:
            await h.processor.stop()

    run(scenario())


def test_game_mode_shows_the_picture_as_it_comes_without_vprocs_shaders(tmp_path, monkeypatch):
    from vproc import bars

    monkeypatch.setattr(bars, "WINDOW", 0.6)
    monkeypatch.setenv("FAKE_MPV_BARS", "0,120,3840,1920")  # 2:1 letterboxed: Fill would enlarge it
    h = Harness(tmp_path, "2160p23976:yuv10:sdr:100000", monkeypatch, enlarge_letterbox=True, nls="full")
    shaders = lambda: [e["value"] for e in h.entries(event="set", name="glsl-shaders")]  # noqa: E731

    async def scenario():
        await h.processor.start()
        try:
            await h.until(lambda: abs(scale(h)[1] - 1.125) < 0.001, what="the picture enlarged")
            await h.processor.set_game_mode(on=True)
            whole = lambda: h.processor._framing is None and h.processor._placement == WHOLE_FRAME  # noqa: E731
            await h.until(whole, what="the whole frame, as it comes")  # a restarted mpv starts there
            await asyncio.sleep(0.5)
            assert whole()  # and stays there as the bars are sampled
            assert shaders() and "nls.glsl" not in str(shaders()[-1])  # NLS dropped
            assert "nls.glsl" not in str(h.processor._mpv_value("glsl-shaders", "off"))  # and not restarted with

            await h.processor.set_game_mode(changes={"as_it_comes": False})  # enlarged again, still no NLS
            await h.until(lambda: h.processor._framing is not None, what="enlarged again")
            assert h.processor._framing.squeeze == 1.0  # with no NLS squeeze
            assert "nls.glsl" not in str(shaders()[-1])

            await h.processor.set_game_mode(on=False)
            await h.until(lambda: "nls.glsl" in str(shaders()[-1]), what="NLS back with game mode off")
        finally:
            await h.processor.stop()

    run(scenario())


def test_game_mode_leaves_the_laser_alone(tmp_path, monkeypatch):
    from test_projector import FakeProjector

    from vproc import processor as processor_module

    monkeypatch.setattr(processor_module, "VIDEO_INFO_AFTER", 0.2)
    monkeypatch.setattr(processor_module, "STEP_EVERY", 0.02)

    async def scenario():
        fake = FakeProjector(light=100)
        port = await fake.start()
        h = Harness(tmp_path, "2160p23976:yuv10:pq:100000:1000", monkeypatch, projector_host=f"127.0.0.1:{port}",
                    light_hdr=100, light_dimming=True)
        await h.processor.start()
        try:
            await h.until(lambda: fake.light < 100, what="dimming for the dark picture")
            await h.processor.set_game_mode(on=True)
            await h.until(lambda: fake.light == 100, what="back to the HDR light")
            await asyncio.sleep(0.2)
            assert fake.light == 100 and not h.processor.status()["projector"]["dimming"]["active"]
        finally:
            await h.processor.stop()
            await fake.stop()

    run(scenario())
