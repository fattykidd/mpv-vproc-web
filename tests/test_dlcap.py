"""End-to-end tests for dlcap against the simulated card in tests/mock_sdk.

Build first (see tests/README.md); the tests are skipped when DLCAP_BIN is unset.
"""

from __future__ import annotations

import json
import os
import queue
import struct
import subprocess
import threading
import time
from pathlib import Path

import pytest

DLCAP_BIN = os.environ.get("DLCAP_BIN")
pytestmark = pytest.mark.skipif(not DLCAP_BIN, reason="DLCAP_BIN not set")


class Dlcap:
    def __init__(self, tmp_path: Path, script: str, interval_ms: int = 2, extra_env: dict | None = None,
                 args: list[str] | None = None):
        env = dict(os.environ, MOCK_DECKLINK_SCRIPT=script, MOCK_FRAME_INTERVAL_MS=str(interval_ms))
        env.update(extra_env or {})
        self.stderr = ""
        self.proc = subprocess.Popen(
            [DLCAP_BIN, "--fifo-dir", str(tmp_path / "fifo"), "--queue-depth", "2", *(args or [])],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            text=True,
        )
        self.events: queue.Queue[dict] = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        for line in self.proc.stdout:
            self.events.put(json.loads(line))

    def wait_for(self, name: str, timeout: float = 10.0, **match) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                event = self.events.get(timeout=0.1)
            except queue.Empty:
                continue
            if event["event"] == name and all(event.get(k) == v for k, v in match.items()):
                return event
        raise AssertionError(f"no {name} event within {timeout}s")

    def send(self, cmd: str):
        self.proc.stdin.write(json.dumps({"cmd": cmd}) + "\n")
        self.proc.stdin.flush()

    def close(self) -> int:
        if self.proc.poll() is None:
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                raise
        self.stderr = stderr = self.proc.stderr.read()
        assert "ERROR: AddressSanitizer" not in stderr, stderr
        assert "runtime error" not in stderr, stderr
        return self.proc.returncode


def read_frames(path: str, frame_bytes: int, limit: int) -> list[tuple[int, int, int]]:
    """Reads whole frames from a segment FIFO and returns their mock headers."""
    headers = []
    with open(path, "rb", buffering=0) as fifo:
        while len(headers) < limit:
            buf = bytearray()
            while len(buf) < frame_bytes:
                chunk = fifo.read(frame_bytes - len(buf))
                if not chunk:
                    return headers
                buf += chunk
            magic, step, n, pixfmt, _width = struct.unpack_from("<8sQQII", buf)
            assert magic == b"DLCMOCK1", "frame boundary lost"
            headers.append((step, n, pixfmt))
    return headers


@pytest.fixture
def run(tmp_path):
    started = []

    def start(script: str, **kw) -> Dlcap:
        d = Dlcap(tmp_path, script, **kw)
        started.append(d)
        return d

    yield start
    for d in started:
        d.close()


def test_reports_devices_and_hello(run):
    d = run("1080p60:yuv10:sdr:5", extra_env={"MOCK_DEVICES": "DeckLink Quad HDMI Recorder (1),DeckLink Quad HDMI Recorder (2)"})
    hello = d.wait_for("hello")
    assert hello["driver"] == "mock-driver"
    devices = d.wait_for("devices")["devices"]
    assert [x["name"] for x in devices] == ["DeckLink Quad HDMI Recorder (1)", "DeckLink Quad HDMI Recorder (2)"]
    assert d.wait_for("device")["device"]["index"] == 0


def test_missing_driver_is_a_clear_error(tmp_path):
    d = Dlcap(tmp_path, "1080p60:yuv10:sdr:5", extra_env={"MOCK_NO_DRIVER": "1"})
    err = d.wait_for("error")
    assert err["code"] == "driver"
    assert d.close() == 2


def test_selects_device_by_name(tmp_path):
    env = dict(os.environ, MOCK_DEVICES="Mini Recorder,Quad HDMI Recorder (3)")
    out = subprocess.run([DLCAP_BIN, "--list"], env=env, capture_output=True, text=True, timeout=10)
    assert out.returncode == 0
    p = subprocess.run(
        [DLCAP_BIN, "--device", "nope", "--fifo-dir", str(tmp_path)], env=env, capture_output=True, text=True,
        timeout=10, input="",
    )
    assert p.returncode == 3
    assert '"code":"no_device"' in p.stdout


def test_sdr_segment_frames_are_aligned(run):
    d = run("nosignal:5;1080p60:yuv10:sdr:200")
    assert d.wait_for("signal", present=False)
    seg = d.wait_for("segment")
    assert (seg["width"], seg["height"], seg["pixel_format"], seg["field"]) == (1920, 1080, "v210", "progressive")
    assert seg["row_bytes"] == 5120 and seg["frame_bytes"] == 5120 * 1080
    assert (seg["fps_num"], seg["fps_den"]) == (60000, 1000)
    assert seg["colorimetry"]["transfer"] == "sdr"
    frames = read_frames(seg["path"], seg["frame_bytes"], 50)
    assert len(frames) == 50
    assert all(step == 1 for step, _, _ in frames)


def test_hdr_metadata_and_format_change(run):
    d = run("1080p60:yuv8:sdr:30;2160p23976:yuv12:pq:400:1000")
    first = d.wait_for("segment")
    assert first["pixel_format"] == "2vuy" and first["bit_depth"] == 8
    second = d.wait_for("segment", timeout=15)
    assert second["segment"] > first["segment"]
    assert (second["width"], second["height"]) == (3840, 2160)
    assert (second["fps_num"], second["fps_den"]) == (24000, 1001)
    assert second["pixel_format"] == "v210" and second["bit_depth"] == 12
    c = second["colorimetry"]
    assert (c["matrix"], c["transfer"], c["max_cll"]) == ("bt2020", "pq", 1000)
    assert c["mastering"]["max_luminance"] == 1000
    frames = read_frames(second["path"], second["frame_bytes"], 10)
    assert len(frames) == 10 and all(step == 1 for step, _, _ in frames)


def test_colorimetry_change_within_segment(run):
    d = run("2160p23976:yuv10:pq:60:1000;2160p23976:yuv10:pq:400:4000")
    seg = d.wait_for("segment")
    reader = threading.Thread(target=read_frames, args=(seg["path"], seg["frame_bytes"], 10_000), daemon=True)
    reader.start()
    change = d.wait_for("colorimetry", timeout=15)
    assert change["segment"] == seg["segment"]
    assert change["colorimetry"]["max_cll"] == 4000


def test_signal_loss_ends_segment_with_eof(run):
    d = run("1080p60:rgb10:sdr:100;nosignal:100;1080p60:rgb10:sdr:400")
    seg = d.wait_for("segment")
    assert seg["pixel_format"] == "r210" and seg["signal"] == "rgb444"
    frames = read_frames(seg["path"], seg["frame_bytes"], 10_000)  # returns at EOF
    assert 0 < len(frames) <= 100
    assert d.wait_for("signal", present=False)
    assert d.wait_for("signal", present=True)
    nxt = d.wait_for("segment")
    assert nxt["segment"] > seg["segment"]
    assert read_frames(nxt["path"], nxt["frame_bytes"], 5)


def test_reader_gone_and_new_segment(run):
    d = run("1080p60:yuv10:sdr:100000")
    seg = d.wait_for("segment")
    assert len(read_frames(seg["path"], seg["frame_bytes"], 3)) == 3  # then close mid-stream
    gone = d.wait_for("reader_gone")
    assert gone["segment"] == seg["segment"]
    d.send("new_segment")
    nxt = d.wait_for("segment")
    assert nxt["segment"] > seg["segment"]
    assert not Path(seg["path"]).exists()
    assert len(read_frames(nxt["path"], nxt["frame_bytes"], 20)) == 20
    d.send("stats")
    stats = d.wait_for("stats")
    assert stats["written"] >= 21  # the last frames may still be in flight


def test_slow_reader_drops_instead_of_stalling(run):
    d = run("1080p60:yuv10:sdr:100000", interval_ms=1)
    seg = d.wait_for("segment")
    with open(seg["path"], "rb", buffering=0) as fifo:
        time.sleep(1.0)  # don't read: the queue must stay bounded
        fifo.read(16)
    d.send("stats")
    stats = d.wait_for("stats")
    assert stats["queue"] <= 2
    assert stats["dropped_queue"] > 0
    assert stats["dropped_at_cut"] == 0  # the same picture throughout: no cuts to drop at
    assert stats["ahead_rate"] is None  # not learned in a second


def test_quit_command_cleans_up(run, tmp_path):
    d = run("1080p60:yuv10:sdr:100000")
    d.wait_for("segment")
    d.send("quit")
    assert d.wait_for("exit")["status"] == 0
    assert d.close() == 0
    assert not list((tmp_path / "fifo").glob("*.fifo"))


def stats_after(d: Dlcap, seconds: float) -> dict:
    """The first stats event emitted once the capture has run for the given time."""
    deadline = time.monotonic() + seconds
    while True:
        stats = d.wait_for("stats", timeout=seconds + 5)
        if time.monotonic() >= deadline:
            return stats


def test_measures_the_source_frame_rate(run):
    d = run("1080p60:yuv10:sdr:100000", interval_ms=5)
    d.wait_for("segment")
    first = stats_after(d, 2.0)
    t0 = time.monotonic()
    last = stats_after(d, 4.0)
    observed = (last["captured"] - first["captured"]) / (time.monotonic() - t0)
    # The mock paces frames loosely, so compare with what the test saw over the same stretch.
    assert last["source_fps"] == pytest.approx(observed, rel=0.15)
    assert last["source_span"] >= 4
    assert last["missed"] == 0


def test_rate_is_unknown_without_a_signal(run):
    d = run("nosignal:100000")
    stats = stats_after(d, 2.5)
    assert stats["source_fps"] is None
    assert stats["source_span"] == 0


def test_counts_frames_the_card_never_delivered(run):
    # Every 10th frame is lost before dlcap sees it: the stream time jumps over it.
    d = run("1080p60:yuv10:sdr:100000", interval_ms=5, extra_env={"MOCK_SKIP_EVERY": "10"})
    d.wait_for("segment")
    stats = stats_after(d, 4.5)
    arrived = stats["captured"]
    assert arrived / 10 - 3 <= stats["missed"] <= arrived / 10 + 3
    # The rate counts the source's frames, the missed ones included.
    assert stats["source_fps"] > 1.05 * (arrived / (stats["source_span"] + 0.5))


def test_reports_the_average_queue(run, tmp_path):
    d = run("1080p60:yuv10:sdr:100000", interval_ms=5)
    d.wait_for("segment")
    stats = stats_after(d, 2.5)
    # Nobody reads the segment, so frames are always waiting in the full queue.
    assert stats["queue_avg"] is not None and 0 <= stats["queue_avg"] <= 2


def test_reports_where_frames_are_lit(run):
    d = run("1080p60:yuv10:sdr:100000", interval_ms=17, extra_env={"MOCK_PICTURE": "letterbox"})
    seg = d.wait_for("segment")
    threading.Thread(target=read_frames, args=(seg["path"], seg["frame_bytes"], 60), daemon=True).start()
    rows = d.wait_for("rows", segment=seg["segment"])
    assert (rows["width"], rows["height"]) == (1920, 1080)
    lit, left, right, bright = rows["lit"], rows["left"], rows["right"], rows["bright"]
    assert len(lit) == len(left) == len(right) == len(bright) == 216
    # 216 bands of 5 rows: black bars, the picture from 13 % to 87 %, text from 90 % to 93 %.
    assert lit[:25] == [0] * 25 and lit[188:194] == [0] * 6 and lit[202:] == [0] * 14
    assert all(v == 1000 for v in lit[29:188])
    text = [i for i, v in enumerate(lit) if 0 < v < 500]
    assert text == list(range(194, 201))
    assert all(290 <= left[i] <= 310 and 600 <= right[i] <= 700 for i in text)
    assert all(bright[i] == lit[i] for i in text)  # white text
    # Every frame's peak since the last report, numbered within the segment: the text's white.
    frames = rows["frames"]
    assert frames and [f["n"] for f in frames] == list(range(frames[0]["n"], frames[0]["n"] + len(frames)))
    assert all(f["samples"] == 540 * 320 and len(f["top"]) == 64 and f["top"][0] == 940 for f in frames)
    # The simulated picture never changes: no frame differs from the last, so none is a cut.
    assert all(f["change"] == 0 and f["cut"] is False for f in frames)


def test_reports_each_frame_as_it_is_written(run):
    d = run("1080p60:yuv10:sdr:100000", interval_ms=17, extra_env={"MOCK_PICTURE": "letterbox"})
    seg = d.wait_for("segment")
    threading.Thread(target=read_frames, args=(seg["path"], seg["frame_bytes"], 60), daemon=True).start()
    first = d.wait_for("frame", segment=seg["segment"])
    rows = d.wait_for("rows", segment=seg["segment"])
    # Each frame on its own, straight away and stamped with dlcap's clock, the same report the next
    # rows event gathers.
    assert first["frame"]["n"] == 0 and first["frame"]["top"][0] == 940
    assert isinstance(first["at"], float) and abs(first["at"] - time.monotonic()) < 5
    assert first["frame"] in rows["frames"]


def test_holds_frames_back_after_measuring_them(run):
    d = run("1080p60:yuv10:sdr:100000", interval_ms=17)
    first = d.wait_for("segment")
    d.proc.stdin.write(json.dumps({"cmd": "hold", "frames": 3}) + "\n")
    d.send("new_segment")  # the hold starts with the next segment
    seg = d.wait_for("segment")
    assert seg["segment"] > first["segment"]
    read = read_frames(seg["path"], seg["frame_bytes"], 20)
    time.sleep(0.5)  # the writer is now stuck on the 21st frame, which nobody reads
    measured = []
    while not d.events.empty():
        event = d.events.get()
        if event["event"] == "frame" and event["segment"] == seg["segment"]:
            measured.append(event["frame"]["n"])
    # Every frame is still written, in order; three more than were written have been measured.
    assert len(read) == 20 and [n for _, n, _ in read] == list(range(read[0][1], read[0][1] + 20))
    assert max(measured) == 20 + 3
    d.send("stats")
    assert d.wait_for("stats")["held"] == 3


def test_edid_offers_hlg_by_default(run):
    d = run("1080p60:yuv10:sdr:5")
    log = d.wait_for("log", level="info")
    assert log["message"] == "the card's HDMI EDID offers SDR, HDR10 (PQ) and HLG"
    d.close()
    assert "mock-edid: dynamic range 1610612736" in d.stderr  # PQ | HLG; SDR is 0


def test_edid_ranges_can_be_chosen(run):
    d = run("1080p60:yuv10:sdr:5", args=["--hdmi-dynamic-range", "sdr,pq"])
    assert d.wait_for("log", level="info")["message"] == "the card's HDMI EDID offers SDR and HDR10 (PQ)"
    d.close()
    assert "mock-edid: dynamic range 536870912" in d.stderr


def test_edid_can_be_left_alone(run):
    d = run("1080p60:yuv10:sdr:5", args=["--hdmi-dynamic-range", "default"])
    d.wait_for("segment")
    d.close()
    assert "mock-edid" not in d.stderr


def test_card_without_edid_control_still_captures(run):
    d = run("1080p60:yuv10:sdr:5", extra_env={"MOCK_NO_EDID": "1"})
    assert "can't be changed" in d.wait_for("log", level="info")["message"]
    d.wait_for("segment")


def test_failed_edid_write_is_a_warning(run):
    d = run("1080p60:yuv10:sdr:5", extra_env={"MOCK_EDID_FAIL": "1"})
    assert "could not update" in d.wait_for("log", level="warning")["message"]
    d.wait_for("segment")


def test_rejects_unknown_dynamic_range(tmp_path):
    out = subprocess.run([DLCAP_BIN, "--hdmi-dynamic-range", "sdr,dolby"], capture_output=True, text=True,
                         timeout=10)
    assert out.returncode == 64
    assert "--hdmi-dynamic-range" in out.stderr


def luma_rows(frame: bytes, row_bytes: int, rows: range) -> list[list[int]]:
    """The first luma sample of each v210 group, for each row asked for."""
    out = []
    for y in rows:
        row = frame[row_bytes * y:row_bytes * (y + 1)]
        out.append([(struct.unpack_from("<I", row, g * 16)[0] >> 10) & 0x3FF for g in range(1920 // 6)])
    return out


def test_moves_subtitles_from_the_bar_into_the_picture(run):
    d = run("1080p60:yuv10:sdr:100000", interval_ms=17, extra_env={"MOCK_PICTURE": "letterbox"})
    seg = d.wait_for("segment")
    frame_bytes, row_bytes = seg["frame_bytes"], seg["frame_bytes"] // 1080
    frames: queue.Queue[bytes] = queue.Queue()

    def read():
        with open(seg["path"], "rb", buffering=0) as fifo:
            buf = bytearray()
            while True:
                chunk = fifo.read(frame_bytes - len(buf))
                if not chunk:
                    return
                buf += chunk
                if len(buf) == frame_bytes:
                    frames.put(bytes(buf))
                    buf = bytearray()

    threading.Thread(target=read, daemon=True).start()
    before = frames.get(timeout=10)
    # The mock's text is in rows 972-1004 (90 % to 93 %), 30 % to 70 % across; the picture ends at 939.
    d.proc.stdin.write(json.dumps({"cmd": "subtitles", "bottom": [940, 1015, 100]}) + "\n")
    d.proc.stdin.flush()
    deadline = time.monotonic() + 10
    after = before
    while after[row_bytes * 940:row_bytes * 1015] == before[row_bytes * 940:row_bytes * 1015]:
        assert time.monotonic() < deadline, "the subtitles never moved"
        after = frames.get(timeout=10)

    assert after[row_bytes:row_bytes * 840] == before[row_bytes:row_bytes * 840]  # the rest as it came (row 0
    # holds the mock's frame number)
    assert after[row_bytes * 1015:] == before[row_bytes * 1015:]
    old = luma_rows(after, row_bytes, range(940, 1015))
    assert all(v == 64 for row in old for v in row)  # where the text was: black
    text_before = luma_rows(before, row_bytes, range(972, 1005))
    text_after = luma_rows(after, row_bytes, range(872, 905))
    lit = [(y, g) for y, row in enumerate(text_before) for g, v in enumerate(row) if v > 102]
    assert lit and all(text_after[y][g] == text_before[y][g] for y, g in lit)  # the text, 100 rows up
    picture = luma_rows(before, row_bytes, range(870, 871))[0]
    moved = luma_rows(after, row_bytes, range(870, 871))[0]  # two rows above the text: its dark outline
    first = min(g for _, g in lit)
    assert moved[first] == 64 and moved[first] != picture[first]
    assert moved[:first - 1] == picture[:first - 1]  # and the picture beyond the outline untouched

    # A band lit right across (here the picture itself; over the bars, a player's progress bar) stays.
    d.proc.stdin.write(json.dumps({"cmd": "subtitles", "bottom": [500, 600, 100]}) + "\n")
    d.proc.stdin.flush()
    for _ in range(5):
        after = frames.get(timeout=10)
    assert after[row_bytes:] == before[row_bytes:]

    d.send("stats")
    d.proc.stdin.write(json.dumps({"cmd": "subtitles", "bottom": [0, 0, 0]}) + "\n")  # stop moving
    d.proc.stdin.flush()
    deadline = time.monotonic() + 10
    while after[row_bytes * 840:row_bytes * 1015] != before[row_bytes * 840:row_bytes * 1015]:
        assert time.monotonic() < deadline, "the subtitles never went back"
        after = frames.get(timeout=10)


def test_a_subtitle_reaching_over_the_picture_isnt_moved(run):
    # Its first line is over the picture at 83 % to 86 %, just above the second in the bar.
    d = run("1080p60:yuv10:sdr:100000", interval_ms=17, extra_env={"MOCK_PICTURE": "two-lines"})
    seg = d.wait_for("segment")
    frame_bytes, row_bytes = seg["frame_bytes"], seg["frame_bytes"] // 1080
    frames: queue.Queue[bytes] = queue.Queue()

    def read():
        with open(seg["path"], "rb", buffering=0) as fifo:
            buf = bytearray()
            while chunk := fifo.read(frame_bytes - len(buf)):
                buf += chunk
                if len(buf) == frame_bytes:
                    frames.put(bytes(buf))
                    buf = bytearray()

    threading.Thread(target=read, daemon=True).start()
    before = frames.get(timeout=10)
    d.proc.stdin.write(json.dumps({"cmd": "subtitles", "bottom": [960, 1015, 100]}) + "\n")
    d.proc.stdin.flush()
    held = d.wait_for("rows", segment=seg["segment"])
    while held["held"] != ["bottom"]:
        held = d.wait_for("rows", segment=seg["segment"])  # the first report may predate the command
    for _ in range(5):
        after = frames.get(timeout=10)
    assert after[row_bytes:] == before[row_bytes:]  # left as it came, so the lines stay in order
