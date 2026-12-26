"""The video processor: keeps dlcap and mpv running and in step with the input.

Flow: dlcap announces a segment (a FIFO plus the signal's format and HDR
metadata) -> we make sure mpv runs at a matching refresh rate -> mpv loads the
FIFO with options that describe the signal -> libplacebo tone-maps and scales.
Signal loss, format changes, HDR metadata changes and crashes of either
process are all handled here.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import re
import time
from collections import deque
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

from .capture import CaptureProcess
from . import __version__
from .alignment import Alignment
from .geometry import Geometry
from .announce import Announcer
from .bars import DARK_NITS
from .bars import LABEL as BARS_LABEL
from .bars import SIZES, BarDetector, Box, Enlarge, Framing, Screen, describe_size, nearest_size, preview_overlay
from .bars import screen_for
from .bars import parse as parse_bars
from .config import Config
from .mpv import MpvError, MpvProcess, build_args
from .split import SplitError, join_halves
from .settings import LIBPLACEBO_OPTIONS, OPTIONS, PresetStore, Value, libplacebo_opts, to_mpv
from .displays import DisplayMode, find_mode, probe_vulkan_modes, wider_mode
from .ddc import DdcBus, is_real_device, link_locked
from .diagnostics import GRAB_KINDS, grab_path, prune_grabs
from .game import AS_IT_COMES, LASER_ALONE, NO_OWN_SHADERS, GameMode
from .game_auto import InputWatch
from .inputs import InputChoice, check_spec, matches
from .lipsync import LipSync
from .luts import LutStore
from .cuts import CutCount
from .recorder import PEAK_SETTINGS, Recorder
from .guard import HIGHLIGHT_SHADER, IDENTITY, HighlightGuard
from .highlights import HighlightWatch
from .lead import PeakLead
from .hyperion import HyperionWatch
from .osd_info import OsdInfo
from .projector import Projector
from .dimming import STEP_EVERY, Dimming
from .highlights import frame_peak
from . import geometry, nls, subtitles
from .osd_menu import OsdMenu
from .simple import Control
from .simple import controls as simple_controls
from .live import pq_to_nits, scene_sample
from .patterns import BY_NAME as PATTERNS_BY_NAME
from .patterns import HDR_LOAD_OPTIONS
from .patterns import LOAD_OPTIONS as PATTERN_OPTIONS
from .patterns import PATTERNS, patch_file, pattern_file
from .pgen import Patch, PatternClient
from .integrations import RemoteIntegration
from .source import Colorimetry, Segment, UnsupportedSignal, describe, display_mode_for, load_options, video_filter
from .timing import STARTUP_GRACE, FrameAccount, QueueAverage, source_clock

log = logging.getLogger("vproc.processor")

OVERLAY_ID = 1
PREVIEW_OVERLAY_ID = 2  # the border showing what a picture size keeps
PREVIEW_SECONDS = 4.0  # how long it shows, after the last change of size, before the picture is resized
SCENE_INTERVAL = 0.25  # seconds between Live view samples
HIGHLIGHT_INTERVAL = 0.05  # seconds between readings of the tone mapping's peak for the highlight check
# VPROC_LLDV=auto: a frame whose LLDV_SAMPLES+1-th brightest sample is over LLDV_HEADROOM times
# the LLDV peak can't be LLDV; LLDV_FRAMES_OVER such frames in a signal show it's SDR.
LLDV_SAMPLES = 15
LLDV_HEADROOM = 2.0
LLDV_FRAMES_OVER = 12
PEAK_PERCENTILE = 99.995  # mpv's Peak percentile when no preset sets it
REFRAME_SECONDS = 0.5  # how long the picture takes to ease to a new size
REFRAME_STEP = 1 / 30  # seconds between steps while it eases
# Where the picture is placed: mpv's video-scale-x, video-scale-y and video-align-y, in that order.
Placement = tuple[float, float, float]
PLACEMENT_OPTIONS = ("video-scale-x", "video-scale-y", "video-align-y")
WHOLE_FRAME: Placement = (1.0, 1.0, 0.0)

OBSERVED = (
    "video-out-params",
    "video-target-params",
    "display-fps",
    "estimated-vf-fps",
    "frame-drop-count",
    "decoder-frame-drop-count",
    "vo-delayed-frame-count",
)
# A frozen output: frames keep arriving but mpv hasn't taken one for this long. Seen when a
# projector switches to another input: the NVIDIA driver stops completing frames on that
# output ("Flip event timeout") without any hotplug event, and mpv waits forever.
STALL_AFTER = 4.0
# The display keeps pace with the source (or falls behind it) within this fraction:
# 23.976 Hz for 23.976 or 24 fps, but not 59.94 Hz for 24 fps.
RATE_MATCH = 0.002
STALL_RETRY = 10.0  # minimum time between restarts while it stays frozen
# HDMI link watch (see ddc.py): how often to read the display's lock state, how long a
# freshly started output gets to lock, and how many unlocked readings in a row count.
LINK_POLL = 2.0
LINK_GRACE = 6.0
LINK_UNLOCKED_READINGS = 2
# What each screen colour space puts over every preset (bt709: nothing, the presets decide).
SCREEN_TARGETS: dict[str, dict[str, Value]] = {
    "bt709": {},
    "bt2020-p3": {"target-prim": "bt.2020", "target-gamut": "display-p3"},
    "bt2020": {"target-prim": "bt.2020", "target-gamut": "auto"},
}
WAITING_READINGS = 5  # frames-waiting measurements kept, one per capture stats event (every 2 s)
COMPARE_FOR = 60.0  # seconds the live comparison shows the picture without tone mapping before going back
# The picture without tone mapping: everything up to the screen's peak as mastered, anything brighter cut off.
# Contrast recovery and boost are part of the curve's work, so they go too. Only options mpv takes live:
# changing libplacebo's own would restart the output.
UNMAPPED = {"tone-mapping": "clip", "hdr-contrast-recovery": 0.0, "tone-mapping-max-boost": 1.0}
VIDEO_INFO_AFTER = 3.0  # seconds after a new signal starts before On-screen info shows it, so the display has synced

# Lip sync: how long a new signal plays before its delay counts as settled, and how many
# latency readings (one per capture stats event, every 2 s) are averaged into the delay.
LIPSYNC_SETTLE = 10.0
HIGHLIGHT_SHADER_PATH = str(HIGHLIGHT_SHADER)
GENERATOR = "generator"  # the test pattern that is the pattern generator's latest patch
FROZEN = "frozen-split"  # the test pattern that is Freeze & split's joined frame
SPLIT_OVERLAY_ID = 3  # Freeze & split's labels and dividing line
SPLIT_SETTLE = 0.25  # seconds for mpv to draw the paused frame again after a change, before it's grabbed
# The joined frame is already the finished picture, as grabbed: shown again, nothing may change it a second time.
AS_GRABBED = {"target-lut": "", "deband": False, "brightness": 0, "contrast": 0, "saturation": 0, "gamma": 0,
              "hue": 0, "tone-mapping-visualize": False}
GUARD_EARLY = 0.005  # seconds of slack on top of the guard's half frame early (for mpv to take the change)
LIPSYNC_READINGS = 5
# dlcap exit codes that mean "fix the setup", not "try again right away".
SETUP_ERRORS = {2: "Desktop Video driver not available", 3: "capture device not found", 4: "device can't capture"}


class Backoff:
    def __init__(self, first: float = 1.0, maximum: float = 30.0, stable_after: float = 60.0):
        self.first, self.maximum, self.stable_after = first, maximum, stable_after
        self.delay = first
        self.started = time.monotonic()

    def mark_started(self) -> None:
        self.started = time.monotonic()

    async def sleep(self) -> None:
        if time.monotonic() - self.started > self.stable_after:
            self.delay = self.first
        await asyncio.sleep(self.delay)
        self.delay = min(self.delay * 2, self.maximum)


class Processor:
    def __init__(self, config: Config, store: PresetStore):
        self.config = config
        self.store = store

        self._mpv: MpvProcess | None = None
        self._capture: CaptureProcess | None = None
        self._output_lock = asyncio.Lock()
        self._tasks: list[asyncio.Task] = []
        self._stopping = False
        self._restart_output = False
        self._output_ready = False  # mpv is up, its display is on and it's been configured
        self._started_at = time.time()

        # Input state, as reported by dlcap.
        self._signal: bool | None = None
        self._segment: Segment | None = None
        self._colorimetry: Colorimetry | None = None
        self._capture_info: dict[str, Any] = {}
        self._capture_stats: dict[str, Any] = {}
        self._frames = FrameAccount()
        self._queue_avg = QueueAverage()
        # Frames mpv has read from the FIFO but not yet shown: a few recent measurements.
        self._waiting: deque[float] = deque(maxlen=WAITING_READINGS)
        self._lead = PeakLead()  # how far ahead of mpv each frame's peak arrives
        self._lookahead = config.lookahead  # frames dlcap holds back after measuring, outside game mode
        self._hold_sent = 0  # the look-ahead dlcap was last given
        self._guard_enabled = config.highlight_guard  # let the curve jump to frames that would clip (guard.py)
        self._guard: HighlightGuard | None = None  # for the playing PQ segment
        self._guard_queue: asyncio.Queue[tuple[float, dict[str, float]]] = asyncio.Queue()  # (when, roll-off)
        self._roll_off = dict(IDENTITY)  # the highlight shader's values now
        self._guard_last_at = 0.0
        self._dim_wake = asyncio.Event()  # set when a frame on its way needs more light than the laser gives
        self._compare_until: float | None = None  # showing the picture without tone mapping until then
        self._compare_task: asyncio.Task | None = None
        self._unmapped_grab = False  # grabbing Freeze & split's left half, without tone mapping
        self._split_path: Path | None = None  # Freeze & split's joined frame
        self._split_number = 0
        self._split_shown = False  # its labels are on screen and its settings in mpv
        self._dim_due: float | None = None  # when to bring the laser up: as that frame reaches the screen
        self._stall_since: float | None = None
        self._last_stall_restart = 0.0
        self._output_since = 0.0
        self._ddc = DdcBus(config.ddc_device) if is_real_device(config.ddc_device) else None
        self._link: dict[str, Any] = {"watched": self._ddc is not None, "locked": None}
        self.lipsync = LipSync(config.lipsync_urls, config.lipsync_offset, config.lipsync_method)
        self._lipsync_segment: int | None = None  # segment the readings below belong to
        self._lipsync_readings: list[int] = []
        self._lipsync_since = 0.0
        self._lipsync_done = False
        self.osd_info = OsdInfo(self._send_overlay, config.osd_volume, config.osd_audio, config.osd_video,
                                area=self._picture_on_screen, corner=config.osd_corner,
                                bounds=self._screen_on_output)
        self.hyperion = HyperionWatch(config.hyperion_host, self.osd_info)
        self.game_watch = InputWatch(config.hyperion_host, self._on_game_auto)  # for game mode's Auto
        self._background: set[asyncio.Task[None]] = set()  # short tasks started from callbacks
        self.projector = Projector(config.projector_host, config.projector_password, config.light_sdr,
                                   config.light_hdr)
        self._dim_enabled = config.light_dimming  # dim the laser for dark HDR scenes (see dimming.py)
        self.dimming = Dimming(strength=config.dimming_strength)
        self._dim_strength = config.dimming_strength
        self._dim_output: int | None = None  # the Output dimming has set, while it runs
        self._dim_share = 1.0  # the display's peak now, as a share of its peak at full Output
        self._dimming_task: asyncio.Task | None = None
        self._video_shown: str | None = None  # the signal On-screen info last showed
        self.osd_menu = OsdMenu(_MenuBackend(self), self._send_overlay, area=self._picture_on_screen)
        self.screen = (config.screen_peak, config.screen_contrast)  # for the Simple controls; kept live by the API
        self.inputs = InputChoice(config.data_dir / "input.json", config.device)
        self.game = GameMode(config.data_dir / "game.json")
        self.alignment = Alignment(config.data_dir / "alignment.json")
        self.geometry = Geometry(config.data_dir / "geometry.json")
        self._nls = config.nls  # NLS: off, gentle or full (see nls.py)
        self._widen = config.widen  # narrower pictures widened: off, partly or fully (see nls.py)
        self._screen_choice = (config.screen_shape, config.anamorphic_lens)
        self._screen: Screen = screen_for(*self._screen_choice)  # what the picture lands on
        self._subtitles = config.subtitles  # subtitles in the bars: kept in view, or moved (see subtitles.py)
        self._moves_sent: dict[str, list[int]] | None = None  # the subtitle moves dlcap has now
        self._unmoving: asyncio.Task | None = None  # telling dlcap to stop moving them
        self._shader_opts: str | None = None  # vproc's shaders' values mpv has now
        self.announcer = Announcer(config.port, __version__, bool(config.api_token))
        self._aligned: dict[str, float] | None = None  # the pan and zoom mpv has now
        self.luts = LutStore(config.data_dir / "luts")
        self._capture_wake = asyncio.Event()  # cuts a retry wait short when the input changes

        # Output state.
        self._loaded_at = 0.0
        self._vulkan_modes: list[DisplayMode] = []
        self._bad_modes: set[str] = set()
        self._near_modes: set[str] = set()  # modes stood in for by a nearby rate (reported once each)
        self._display_mode = self._home_mode
        self._swapchain_depth = config.swapchain_depth  # what the running mpv was started with
        self._message_after_restart: str | None = None
        self._libplacebo_running = ""  # the libplacebo-opts mpv was started with
        self._signalled: Colorimetry | None = None  # the segment's colours as signalled, before reading LLDV
        self._lldv_ruled_out: int | None = None  # the segment whose picture showed it isn't LLDV
        self._lldv_over = 0  # frames of this segment brighter than LLDV can be
        self._given_upto = 0  # highest segment id handed to an mpv reader
        self._loaded_segment: int | None = None
        self._loaded_entry: int | None = None
        self._new_segment_asked: int | None = None
        self._reload_times: deque[float] = deque(maxlen=6)
        self._defaults: dict[str, Any] = {}
        self._applied: dict[str, Value] = {}
        self._props: dict[str, Any] = {}
        self._overlay: str | None = None
        self._scene: dict[str, float] | None = None  # the latest measured peak and average, for Live view
        self._fill_windowbox = config.fill_windowbox
        self._screen_colour = config.screen_colour
        self._reframe_shots = config.reframe_shots
        self._enlarge = _enlarge_limits(config)
        self._size: str | None = None  # a picture size chosen for the signal now playing, over the settings
        self._bars: BarDetector | None = None  # finds the picture in the playing segment's frame
        self._highlights: HighlightWatch | None = None  # counts clipped highlights in the playing PQ segment
        self.recorder = Recorder()  # keeps an HDR film's measurements, to replay with other settings
        self._cuts: CutCount | None = None  # counts the cuts between shots in the playing segment
        self._percentile = PEAK_PERCENTILE  # mpv's Peak percentile, as last read
        self._picture: Box | None = None  # where it is, once known
        self._framing: Framing | None = None  # how it's being shown: enlarged, and maybe stretched
        self._placement = WHOLE_FRAME  # mpv's video-scale-x, video-scale-y and video-align-y right now
        self._sent_stretch = 1.0  # how much wider than the placement says video-scale-x went to mpv
        self._reframing: asyncio.Task | None = None  # easing the picture to a new size
        self._previewing: asyncio.Task | None = None  # showing the whole picture with what a new size keeps
        self._pattern: str | None = None  # the test pattern asked for (GENERATOR: the pattern generator's patch)
        self.pgen = PatternClient(self._on_patch, self._on_pgen_change)  # calibration software's patches
        self._pgen_hdr = False  # patches as HDR10 (PQ, BT.2020) rather than SDR
        self._pgen_skip_lut = True  # leave the preset's calibration LUT out while measuring
        self._patch: Patch | None = None  # the latest patch asked for
        self._patch_number = 0  # patches drawn, so each new one has its own file
        self._patch_wake = asyncio.Event()
        self._pattern_shown: str | None = None  # the one mpv is showing

        self._errors: deque[dict[str, Any]] = deque(maxlen=20)
        self.remote = RemoteIntegration(config, on_change=self._notify)
        self._subscribers: set[asyncio.Queue] = set()
        self._dirty = asyncio.Event()
        self._save_task: asyncio.Task | None = None

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        self.config.run_dir.mkdir(parents=True, exist_ok=True)
        self._tasks = [
            asyncio.create_task(self._supervise_output(), name="output"),
            asyncio.create_task(self._supervise_capture(), name="capture"),
            asyncio.create_task(self._broadcast(), name="broadcast"),
            asyncio.create_task(self._sample_picture(), name="picture"),
            asyncio.create_task(self._watch_highlights(), name="highlights"),
            asyncio.create_task(self._run_guard(), name="highlight guard"),
            asyncio.create_task(self._show_patches(), name="patches"),
        ]
        if self._ddc:
            self._tasks.append(asyncio.create_task(self._watch_hdmi_link(), name="hdmi-link"))
        self.hyperion.start()
        self._watch_for_games()
        await self.announcer.set(self.config.announce)
        await self.remote.start()

    async def stop(self) -> None:
        self._stopping = True
        dimmed, full = self._dim_output, self.projector.hdr
        await self._stop_dimming()
        if self._compare_task:
            self._compare_task.cancel()
        if dimmed is not None and full is not None and dimmed != full:
            await self.projector.set_output(full)  # not left dimmed with nothing to follow the picture
        await self.hyperion.stop()
        await self.game_watch.stop()
        await self.pgen.stop()
        await self.announcer.stop()
        await self.remote.stop()
        if self._capture:
            await self._capture.stop()
        if self._mpv:
            await self._mpv.stop()
        self._stop_reframing()
        if self._previewing:
            self._previewing.cancel()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._save_task and not self._save_task.done():
            self._save_task.cancel()
            try:
                self.store.save()
            except OSError as exc:
                log.error("could not save presets: %s", exc)

    # ------------------------------------------------------------------ public API

    def status(self) -> dict[str, Any]:
        seg = self._segment if self._signal else None
        colorimetry = self._colorimetry if seg else None
        mpv_up = bool(self._mpv and self._mpv.client.connected)
        return {
            "uptime": round(time.time() - self._started_at),
            "signal": {
                "present": self._signal,
                "segment": seg.to_dict() if seg else None,
                "colorimetry": colorimetry.to_dict() if colorimetry else None,
                "label": describe(seg, colorimetry) if seg else None,
            },
            "output": {
                "running": mpv_up,
                "playing": mpv_up and self._loaded_segment is not None,
                "display_mode": self._display_mode if self._switches_modes else None,
                "stretch": round(self._stretch(), 4),
                "unsupported_modes": sorted(self._bad_modes),
                "display_fps": self._props.get("display-fps"),
                "estimated_fps": self._props.get("estimated-vf-fps"),
                "dropped_frames": self._props.get("frame-drop-count"),
                "decoder_dropped_frames": self._props.get("decoder-frame-drop-count"),
                "delayed_frames": self._props.get("vo-delayed-frame-count"),
                "video_params": self._props.get("video-out-params"),
                "target_params": self._props.get("video-target-params"),
                "hdmi_link": dict(self._link),
                "latency_ms": self._processing_latency_ms(),
                "pipeline": self._pipeline_status(),
                "scene": self._scene,
                "picture": self._picture_status(),
                "highlights": self._highlights.status() if self._highlights else None,
                "guard": self._guard_status(),
                "recorder": self.recorder.status(),
                "cuts": self._cuts.status() if self._cuts else None,
            },
            "lipsync": self.lipsync.status(),
            "hyperion": self.hyperion.status() if self.hyperion.host else None,
            "capture": {
                "running": bool(self._capture and self._capture.running),
                "device": self._capture_info.get("device"),
                "devices": self._capture_info.get("devices", []),
                "selected": self.inputs.device,
                "selected_in": "web" if self.inputs.chosen else "env",
                "driver": self._capture_info.get("driver"),
                "dlcap": self._capture_info.get("version"),
                "stats": self._capture_stats,
                "skipped": self._frames.to_dict(),
                "missed": self._capture_stats.get("missed", 0),
                "source_clock": self._source_clock(),
            },
            "presets": self.store.state.to_dict(),
            "pattern": {
                "active": None if self._pattern in (GENERATOR, FROZEN) else self._pattern,
                "generator": {**self.pgen.status(), "hdr": self._pgen_hdr, "skip_lut": self._pgen_skip_lut,
                              "showing": self._pattern == GENERATOR},
                "available": [{"name": p.name, "label": p.label, "hint": p.hint} for p in PATTERNS],
            },
            "alignment": self.alignment.to_dict(),
            "geometry": self.geometry.to_dict(),
            "projector": self._projector_status(),
            "network": self.announcer.status(),
            "size": {"current": self._current_size(), "chosen": self._size is not None, "options": list(SIZES),
                     "nls": self._nls, "widen": self._widen,
                     "screen": {"shape": self._screen_choice[0], "lens": self._screen_choice[1]},
                     "subtitles": self._subtitles},
            "compare": {"live": self._comparing(), "seconds_left": self._compare_left(), "split": self._pattern == FROZEN,
                        "available": bool(self._hdr_signal()), "curve": self.store.values().get("tone-mapping")},
            "game": {**self.game.to_dict(), "overrides": self.game.overrides(),
                     "render_ahead": self._swapchain_depth, "auto": self._game_auto_status()},
            "integrations": {"uc_remote": self.remote.status()},
            "errors": list(self._errors),
        }

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=4)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    async def activate_preset(self, name: str) -> None:
        if name not in self.store.state.presets:
            raise KeyError(name)
        self.store.state.active = name
        await self._apply_settings()
        self._persist()

    async def update_settings(self, values: dict[str, Any], preset: str | None = None) -> dict[str, Value]:
        """Changes values in a preset (the active one by default) and applies them live."""
        target = preset or self.store.state.active
        clean = self.store.update(target, values)
        if target == self.store.state.active:
            await self._apply_settings()
        self._persist()
        return clean

    async def reset_setting(self, option: str, preset: str | None = None) -> None:
        if option not in OPTIONS:
            raise KeyError(option)
        target = preset or self.store.state.active
        self.store.reset_option(target, option)
        if target == self.store.state.active:
            await self._apply_settings()
        self._persist()

    async def presets_changed(self) -> None:
        """Call after creating/renaming/deleting presets through the store."""
        await self._apply_settings()
        self._persist()

    async def set_framing(self, config: Config) -> None:
        """Puts changed framing settings into effect; the next picture sample reframes to them."""
        self._fill_windowbox, self._reframe_shots = config.fill_windowbox, config.reframe_shots
        self._enlarge = _enlarge_limits(config)
        await self._reframe_now()
        self._notify()

    async def set_size(self, name: str | None) -> None:
        """Chooses a picture size for the signal now playing (None: back to the settings' limits).

        A new signal starts again from the settings, since the right size depends on what's on.
        """
        if name is not None and name not in SIZES:
            raise KeyError(name)
        self._size = name
        self._notify()
        bars, label = self._bars, describe_size(self._current_size(), self._limits(), self._nls)
        framing = self._framing_for(None)
        if framing is None or not (self._mpv and self._mpv.client.connected):
            await self._end_preview()
            await self._reframe_now()
            with contextlib.suppress(MpvError):
                await self.show_message(label, 2500)
            return
        if self._previewing and not self._previewing.done():
            self._previewing.cancel()
        self._previewing = asyncio.create_task(self._preview(framing, bars, label), name="size preview")

    async def _preview(self, framing: Framing, bars: BarDetector, label: str) -> None:
        """Shows the whole picture with a border around what the new size keeps, then resizes to it.

        Another change of size in the meantime starts a new preview in place of this one.
        """
        self._stop_reframing()
        self._reframing = asyncio.create_task(self._ease_placement(self._whole_frame()), name="reframe")
        try:
            await self._mpv.client.command_named(
                "osd-overlay", id=PREVIEW_OVERLAY_ID, format="ass-events",
                data=preview_overlay(framing, bars.width, bars.height, label, self._screen),
                res_x=bars.width, res_y=bars.height)
        except MpvError as exc:
            log.warning("could not show the picture size preview: %s", exc)
        await asyncio.sleep(PREVIEW_SECONDS)
        self._previewing = None
        await self._clear_preview()
        self._framing = None  # the picture is at full frame now, so ease from there
        await self._reframe_now()

    async def _end_preview(self) -> None:
        """Stops a size preview, if one is showing, without resizing."""
        if self._previewing and not self._previewing.done():
            self._previewing.cancel()
            self._previewing = None
            await self._clear_preview()

    async def _clear_preview(self) -> None:
        if self._mpv and self._mpv.client.connected:
            with contextlib.suppress(MpvError):
                await self._mpv.client.command_named("osd-overlay", id=PREVIEW_OVERLAY_ID, format="none", data="")

    def _limits(self) -> Enlarge | None:
        return SIZES[self._size] if self._size is not None else self._enlarge

    def _current_size(self) -> str:
        return self._size if self._size is not None else nearest_size(self._enlarge)

    async def _reframe_now(self) -> None:
        """Reframes the picture to changed settings straight away, rather than at the next sample."""
        framing = self._framing_for(None)
        await self._set_framing(framing)

    async def set_game_mode(self, on: bool | None = None, changes: dict[str, bool] | None = None,
                            mode: str | None = None, inputs: list[int] | None = None,
                            auto: bool | None = None) -> None:
        """Turns game mode on or off, sets it to Auto or chooses its game inputs, or changes what it
        does, and applies it straight away. auto is what Auto found on the Hyperion."""
        was_on = self.game.on
        if auto is not None:
            self.game.follow(auto)
        else:
            self.game.update(on, changes, mode, inputs)
            if self.game.mode == "auto":
                self.game.follow(self._game_wanted(self.game.on))
        self._watch_for_games()
        if self.game.on == was_on and not changes:
            self._notify()
            return  # nothing to apply: only Auto's choices changed, or it found what was already so
        await self._stop_dimming()
        await self._apply_settings()
        await self._load_own_shaders()  # vproc's shaders and the framing, with game mode's changes
        await self.projector.signal(self._hdr_signal())  # back to the signal's light, if it was dimmed
        self._start_dimming()
        message = ("Game mode on" if self.game.on else "Game mode off") if self.game.on != was_on else None
        if message and auto is not None and self.game_watch.input is not None:
            message += f" · {self.game_watch.name(self.game_watch.input)}"
        restart = bool(self._mpv and self.game.swapchain_depth(self.config.swapchain_depth) != self._swapchain_depth)
        await self._apply_hold(new_segment=not restart)  # no look-ahead in game mode; a restart starts a segment
        if restart:
            self._message_after_restart = message  # shown once the new output is up
            await self.restart_output()  # render-ahead is fixed when mpv starts
        elif message:
            with contextlib.suppress(MpvError):
                await self.show_message(message, 2000)

    def _watch_for_games(self) -> None:
        """Game mode's Auto watches the Hyperion only while it's chosen."""
        if self.game.mode == "auto":
            self.game_watch.start()
        elif self.game_watch.running:
            self._in_background(self.game_watch.stop())

    def _game_wanted(self, otherwise: bool) -> bool:
        """Whether Auto wants game mode on: the Hyperion is on a game input, or its source asks for
        low latency. While the Hyperion can't be reached, game mode stays as it is (otherwise)."""
        watch = self.game_watch
        if not watch.reachable:
            return otherwise
        return watch.input in self.game.inputs or watch.allm

    def _on_game_auto(self) -> None:
        """The Hyperion's input or its source's request changed."""
        self._notify()
        if self.game.mode == "auto" and self._game_wanted(self.game.on) != self.game.on:
            self._in_background(self.set_game_mode(auto=self._game_wanted(self.game.on)))

    def _in_background(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _game_auto_status(self) -> dict[str, Any]:
        watch = self.game_watch
        return {**watch.status(), "hyperion": bool(watch.host), "watching": watch.running,
                "input_name": watch.name(watch.input)}

    async def set_highlight_guard(self, enabled: bool) -> None:
        """Turns the highlight guard on or off (see guard.py): loads or drops its shader."""
        if enabled == self._guard_enabled:
            return
        self._guard_enabled = enabled
        if self._guard:
            self._guard.on = False
        self._roll_off = dict(IDENTITY)
        await self._load_own_shaders()

    def _guarding(self) -> bool:
        """Whether the guard watches the frames now: asked for, its shader loaded (not in game mode),
        and an HDR10 curve that follows the picture."""
        if not (self._guard_enabled and self._guard and HIGHLIGHT_SHADER_PATH in self._own_shaders()):
            return False
        return str(self._target_values().get("hdr-compute-peak", "auto")) in ("yes", "auto")

    def _guard_frame(self, frame: Any, arrived: float) -> None:
        """Runs a frame dlcap just measured through the guard, and times its roll-off for when mpv
        gets to that frame: a little early, since rolling off the frame before too is harmless and
        missing this one clips it, and back to nothing a little late, for the same reason."""
        guard = self._guard
        if guard is None or not isinstance(frame, dict):
            return
        if not self._guarding():
            if guard.on:
                guard.on = False
                self._queue_guard(time.monotonic(), dict(IDENTITY))
            return
        values = self._target_values()
        target = self._props.get("video-target-params") or {}
        display = target.get("max-luma") if isinstance(target, dict) else None
        decay = values.get("hdr-peak-decay-rate", PEAK_SETTINGS["hdr-peak-decay-rate"])
        guard.configure(float(decay) if isinstance(decay, (int, float)) else PEAK_SETTINGS["hdr-peak-decay-rate"],
                        float(values.get("hdr-scene-threshold-low", PEAK_SETTINGS["hdr-scene-threshold-low"])),
                        float(values.get("hdr-scene-threshold-high", PEAK_SETTINGS["hdr-scene-threshold-high"])),
                        self._percentile, float(display) if isinstance(display, (int, float)) else 0.0)
        was_on = guard.on
        decision = guard.add(frame)
        if decision is None:
            return
        lead, segment = self._lead.to_dict(), self._segment
        half = segment.fps_den / segment.fps_num / 2 if segment and segment.fps_num else 0.0
        if decision.on:
            at = arrived + (lead["lowest_ms"] / 1000 - half - GUARD_EARLY if lead else 0.0)
            if self._highlights:
                self._highlights.mark_rolled(decision.n, pq_to_nits(decision.values["hl_top"]))
        else:
            at = arrived + (lead["lead_ms"] / 1000 + half if lead else 0.0)
        self._queue_guard(at, decision.values)
        if decision.on != was_on:
            self._notify()

    def _queue_guard(self, at: float, values: dict[str, float]) -> None:
        at = max(at, self._guard_last_at)  # in the order decided
        self._guard_last_at = at
        self._guard_queue.put_nowait((at, values))

    def _drop_guard(self) -> None:
        if self._guard and self._guard.on:
            self._queue_guard(time.monotonic(), dict(IDENTITY))
        self._guard = None

    async def _run_guard(self) -> None:
        """Gives the highlight shader each frame's roll-off, at its time."""
        while True:
            at, values = await self._guard_queue.get()
            if (wait := at - time.monotonic()) > 0:
                await asyncio.sleep(wait)
            self._roll_off = values
            with contextlib.suppress(MpvError):
                await self._apply_shader_opts()

    def _guard_status(self) -> dict[str, Any]:
        guard = self._guard
        return {"enabled": self._guard_enabled, "watching": self._guarding(),
                "on": bool(guard and guard.on), "times": guard.times if guard else 0}

    async def set_lookahead(self, frames: int) -> None:
        """Changes how many frames dlcap holds back after measuring them (see config.lookahead)."""
        self._lookahead = frames
        await self._apply_hold()

    def _hold(self) -> int:
        """The look-ahead for now: none in game mode, where every frame of delay counts."""
        return 0 if self.game.on else self._lookahead

    async def _apply_hold(self, new_segment: bool = True) -> None:
        """Gives dlcap a changed look-ahead. It takes it up with a new segment, so one is asked for
        while a signal plays (unless the output is about to restart, which asks for one itself): a
        moment's black, and the lip-sync delay follows the new latency."""
        hold = self._hold()
        if hold == self._hold_sent or not (self._capture and self._capture.running):
            return
        self._hold_sent = hold
        log.info("look-ahead: %d frame%s", hold, "" if hold == 1 else "s")
        await self._capture.send("hold", frames=hold)
        if new_segment and self._signal:
            await self._capture.send("new_segment")

    async def show_pattern(self, name: str | None) -> None:
        """Shows a test pattern in place of the source, or (None) goes back to the source."""
        if name is not None and name not in PATTERNS_BY_NAME:
            raise KeyError(name)
        self._pattern = name
        await self._sync_output()
        self._notify()

    async def show_message(self, text: str, duration_ms: int = 3000) -> None:
        client = self._client()
        await client.command("show-text", text, duration_ms)

    def display_modes(self) -> dict[str, list[float]]:
        """The display's modes as last read, by size: {"3840x2160": [23.976, 24.0, ...]}.

        Empty when the output doesn't list modes (DRM output) or none have been read yet.
        """
        sizes: dict[str, list[float]] = {}
        for mode in sorted(self._vulkan_modes, key=lambda m: (-m.width * m.height, m.refresh)):
            rates = sizes.setdefault(f"{mode.width}x{mode.height}", [])
            if not rates or abs(rates[-1] - mode.refresh) > 0.001:
                rates.append(round(mode.refresh, 3))
        return sizes

    def option_defaults(self, names: set[str]) -> dict[str, Any]:
        """mpv's own defaults for these settings, as far as mpv has reported them."""
        return {name: self._defaults[name] for name in sorted(names) if name in self._defaults}

    async def grab_frame(self, kind: str = "display") -> Path:
        """Saves the current picture as a PNG in the data volume and returns its path.

        "display" is the picture as sent to the display (scaled and tone-mapped);
        "source" is the captured frame at its own resolution.
        """
        client = self._client()
        if self._loaded_segment is None:
            raise MpvError("nothing is playing")
        path = grab_path(self.config.data_dir, kind)
        await client.command("screenshot-to-file", str(path), GRAB_KINDS[kind], timeout=20.0)
        log.info("frame grab saved: %s", path.name)
        prune_grabs(self.config.data_dir)
        return path

    async def toggle_stats(self, page: int | None = None) -> None:
        client = self._client()
        if page is None:
            await client.command("script-binding", "stats/display-stats-toggle")
        else:
            await client.command("script-binding", f"stats/display-page-{page}")

    async def select_input(self, spec: str | None) -> None:
        """Captures from another input (None: back to VPROC_DEVICE). The choice is kept across restarts."""
        check_spec(spec)
        devices = self._capture_info.get("devices", [])
        if spec is not None and devices and not any(matches(spec, d) for d in devices):
            raise KeyError(spec)
        before = self.inputs.device
        self.inputs.set(spec)
        if self.inputs.device != before:
            log.info("switching capture input to %s", self.inputs.device)
            self._capture_wake.set()
            if self._capture:
                await self._capture.stop()  # the supervisor starts dlcap again on the new input
        self._notify()

    async def restart_capture(self) -> None:
        if self._capture:
            await self._capture.stop()  # the supervisor starts a fresh one

    async def restart_output(self) -> None:
        if self._mpv:
            self._restart_output = True
            await self._mpv.stop()

    # ------------------------------------------------------------------ output (mpv)

    def _client(self):
        if not self._mpv or not self._mpv.client.connected:
            raise MpvError("the video output is not running")
        return self._mpv.client

    @property
    def _switches_modes(self) -> bool:
        """Whether vproc picks the display mode (direct-to-display outputs only)."""
        return self.config.gpu_context in {"displayvk", "drm"}

    @property
    def _home_mode(self) -> str:
        """The mode to use when the source doesn't decide one.

        VPROC_DISPLAY_MODE if set; otherwise the output size at its highest refresh rate, because a display's
        own "preferred" mode can be lower (many 4K projectors prefer 1080p); "preferred" as the last resort.
        """
        if self.config.display_mode != "preferred":
            return self.config.display_mode
        if self.config.output_size and self.config.output_size not in self._bad_modes:
            return self.config.output_size
        return "preferred"

    def _desired_mode(self) -> str:
        if not (self._switches_modes and self.config.match_refresh):
            return self._home_mode
        if not (self._signal and self._segment):
            # Keep whatever is showing, to avoid needless mode switches; unless it turned out not to work.
            return self._home_mode if self._display_mode in self._bad_modes else self._display_mode
        mode = display_mode_for(self._segment, self.config.output_size, self.config.refresh_map, self._home_mode)
        if self.config.wide_modes and self.config.gpu_context == "displayvk" and self._vulkan_modes:
            wider = wider_mode(self._vulkan_modes, mode)
            if wider and wider.label not in self._bad_modes:
                mode = wider.label
        return self._home_mode if mode in self._bad_modes else mode

    def _stretch(self) -> float:
        """How much wider than the output size the display mode is, when that's a wider mode chosen for its
        rate: the picture is stretched across it by that much, and the projector squeezes it back."""
        if not self.config.wide_modes or self._pattern == FROZEN:  # the joined frame is the whole mode, as grabbed
            return 1.0
        mode = re.fullmatch(r"(\d+)x(\d+)", self._display_mode.partition("@")[0])
        size = re.fullmatch(r"(\d+)x(\d+)", self.config.output_size or "")
        if not (mode and size) or mode[2] != size[2] or int(mode[1]) <= int(size[1]):
            return 1.0
        return int(mode[1]) / int(size[1])

    async def _vulkan_mode_index(self, mode: str) -> int | None:
        """Index of a mode in the display's list; None means mpv's default.

        Raises LookupError when the display doesn't offer the mode.
        """
        # Re-read the list on every start: the display may have been swapped.
        self._vulkan_modes = await probe_vulkan_modes(self.config.mpv_bin, self.config.gpu_api, self.config.vulkan_display)
        if mode == "preferred" or not self._vulkan_modes:
            return None
        found = find_mode(self._vulkan_modes, mode, near=True)
        if found is None:
            raise LookupError(mode)
        if find_mode(self._vulkan_modes, mode) is None and mode not in self._near_modes:
            self._near_modes.add(mode)
            rate = float(mode.partition("@")[2])
            every = 1 / abs(found.refresh - rate)
            self._error("output", f"the display has no {mode} mode; using the nearest, {found.label} "
                                  f"(one frame repeats or skips about every {every:.0f} s)")
        return found.index

    def _display_lacks(self, mode: str) -> bool:
        """True when the last mode list shows the display can't do `mode`."""
        return (
            self.config.gpu_context == "displayvk"
            and mode != "preferred"
            and bool(self._vulkan_modes)
            and find_mode(self._vulkan_modes, mode, near=True) is None
        )

    def _reject_mode(self, mode: str) -> None:
        self._bad_modes.add(mode)
        self._error("output", f"the display has no {mode} mode; using {self._home_mode} instead")

    async def _supervise_output(self) -> None:
        backoff = Backoff()
        while not self._stopping:
            mode = self._desired_mode()
            vulkan_index = None
            if self.config.gpu_context == "displayvk":
                try:
                    vulkan_index = await self._vulkan_mode_index(mode)
                except LookupError:
                    if mode != self.config.display_mode:
                        self._reject_mode(mode)
                        continue
                    self._error("output", f"the display has no {mode} mode (VPROC_DISPLAY_MODE); using its default")
            depth = self.game.swapchain_depth(self.config.swapchain_depth)
            self._mpv = MpvProcess(
                build_args(
                    mpv_bin=self.config.mpv_bin,
                    socket_path=self.config.mpv_socket,
                    gpu_api=self.config.gpu_api,
                    gpu_context=self.config.gpu_context,
                    display_mode=mode,
                    vulkan_display=self.config.vulkan_display,
                    vulkan_mode_index=vulkan_index,
                    drm_format=self.config.drm_format,
                    drm_device=self.config.drm_device,
                    drm_connector=self.config.drm_connector,
                    log_level=self.config.mpv_log_level,
                    swapchain_depth=depth,
                    options=self._mpv_options(self._target_values()),
                    extra_args=self.config.mpv_extra_args,
                ),
                self.config.mpv_socket,
                self._on_mpv_event,
            )
            self._output_ready = False
            self._loaded_segment = None
            self._loaded_entry = None
            self._pattern_shown = None
            self._forget_picture()  # a new mpv starts at full frame
            self._framing = None
            self._stop_reframing()
            if self._previewing:
                self._previewing.cancel()
                self._previewing = None
            self._placement = WHOLE_FRAME
            self._sent_stretch = 1.0
            self._aligned = None
            self._shader_opts = None
            try:
                await self._mpv.start()
                await self._prepare_mpv()
                await self._apply_alignment()
                await self._apply_shader_opts()
            except MpvError as exc:
                await self._mpv.stop()
                if self._stopping:
                    return
                if mode != self.config.display_mode:
                    self._bad_modes.add(mode)
                    self._error("output", f"display mode {mode} failed; using {self._home_mode} instead")
                    continue
                self._error("output", f"mpv failed to start: {exc}")
                await backoff.sleep()
                continue

            self._display_mode = mode
            await self._apply_placement(self._placement)  # stretched across a wider mode, if this is one
            self._swapchain_depth = depth
            self._output_ready = True
            self._output_since = time.monotonic()
            backoff.mark_started()
            self._notify()
            await self._sync_output()
            if self._message_after_restart:
                with contextlib.suppress(MpvError):
                    await self.show_message(self._message_after_restart, 2000)
                self._message_after_restart = None

            code = await self._mpv.wait()
            self._output_ready = False
            await self._mpv.stop()
            self._props.clear()
            self._notify()
            if self._stopping:
                return
            if self._restart_output:
                self._restart_output = False
                continue
            self._error("output", f"mpv exited unexpectedly (status {code}); restarting")
            await backoff.sleep()

    async def _prepare_mpv(self) -> None:
        client = self._mpv.client
        if self._switches_modes:
            # A display mode that won't come up leaves mpv idle without a video output.
            for _ in range(30):
                if await client.get("current-vo"):
                    break
                await asyncio.sleep(0.1)
            else:
                raise MpvError("no video output came up")
        for prop in OBSERVED:
            await client.observe(prop)
        if not self._defaults:
            defaults: dict[str, Any] = {}
            for name, option in OPTIONS.items():
                if option.libplacebo:
                    defaults[name] = option.default
                    continue
                try:
                    defaults[name] = await client.command("get_property", f"option-info/{name}/default-value")
                except MpvError:
                    if not client.connected:
                        raise
                    log.warning("this mpv has no %s option; it can't be reset to a default", name)
            self._defaults = defaults
        self._applied = self._target_values()
        self._overlay = None

    def _mpv_value(self, name: str, value: Value) -> Any:
        """A setting as mpv takes it. A 3D LUT name becomes its file; a missing one is left out,
        so the picture still comes up."""
        if name == "glsl-shaders":
            shaders = to_mpv(name, value)
            shaders = [shaders] if isinstance(shaders, str) and shaders else list(shaders or [])
            return shaders + self._own_shaders()
        if name != "target-lut":
            return to_mpv(name, value)
        if not value:
            return ""
        path = self.luts.path(str(value))
        if path is None:
            self._error("settings", f"the 3D LUT {value} isn't uploaded; showing the picture without it")
            return ""
        return str(path)

    def _mpv_options(self, values: dict[str, Value]) -> dict[str, Any]:
        """Settings as mpv's options, with the libplacebo-only ones gathered into libplacebo-opts."""
        options = {name: self._mpv_value(name, value) for name, value in values.items()
                   if not (name in OPTIONS and OPTIONS[name].libplacebo)}
        self._libplacebo_running = libplacebo_opts(values)
        if self._libplacebo_running:
            options["libplacebo-opts"] = self._libplacebo_running
        return options

    async def lut_changed(self, name: str) -> None:
        """Reloads a LUT that was just replaced, if the picture is using it."""
        if self._applied.get("target-lut") == name and self._mpv and self._mpv.client.connected:
            with contextlib.suppress(MpvError):
                await self._mpv.client.set("target-lut", "")
                await self._mpv.client.set("target-lut", self._mpv_value("target-lut", name))

    def _target_values(self) -> dict[str, Value]:
        """The active preset's values, with the screen's colour space over them, and game mode's
        changes over those while it's on."""
        values = {**self.store.values(), **SCREEN_TARGETS.get(self._screen_colour, {}), **self.game.overrides()}
        if self._dim_share < 1.0:  # the laser is dimmed: the display's peak is that much lower
            # In whole nits: mpv's target-peak only takes those, and refuses 97.3 or even 97.0.
            values["target-peak"] = max(10, round(self._full_peak() * self._dim_share))
        if self._own_shaders():
            values.setdefault("glsl-shaders", "off")  # so vproc's shaders are loaded with or without another
        if self._comparing() or self._unmapped_grab:
            values.update(UNMAPPED)
        if self._pattern == FROZEN:
            values.update(AS_GRABBED)
        if self._pattern == GENERATOR and self._pgen_skip_lut and values.get("target-lut"):
            values["target-lut"] = ""  # calibration software measuring for a new LUT: the preset's left out
        return values

    # ------------------------------------------------------------------ live comparison

    def _comparing(self) -> bool:
        """Whether the picture is shown without tone mapping now (the live comparison)."""
        return self._compare_until is not None

    def _compare_left(self) -> int | None:
        if self._compare_until is None:
            return None
        return max(0, round(self._compare_until - time.monotonic()))

    async def set_compare(self, on: bool) -> None:
        """Shows the picture without tone mapping, to compare with the curve, or goes back to the curve.
        It goes back by itself after COMPARE_FOR seconds, and when the signal stops being HDR.
        Raises ValueError for an SDR signal, which has nothing tone mapped to compare."""
        if on and not self._hdr_signal():
            await self._say_needs_hdr()
            raise ValueError("the signal isn't HDR, so nothing is tone mapped to compare")
        if self._compare_task:
            self._compare_task.cancel()
            self._compare_task = None
        if on == self._comparing():
            if on:  # pressed again while on: the minute starts over
                self._compare_until = time.monotonic() + COMPARE_FOR
                self._compare_task = asyncio.create_task(self._end_compare_later(), name="compare")
            return
        self._compare_until = time.monotonic() + COMPARE_FOR if on else None
        await self._apply_settings()
        await self._load_own_shaders()  # the highlight guard's shader out while comparing, back after
        if on:
            self._compare_task = asyncio.create_task(self._end_compare_later(), name="compare")
        curve = self.store.values().get("tone-mapping") or "the curve"
        text = (f"Without tone mapping · cut off above {round(self._full_peak())} nits" if on
                else f"Tone mapped · {curve}")
        with contextlib.suppress(Exception):  # no output to show it on: the comparison still changed
            await self.show_message(text, int(COMPARE_FOR * 1000) if on else 2500)
        self._notify()

    # ------------------------------------------------------------------ freeze & split (see split.py)

    async def set_split(self, on: bool) -> None:
        """Freezes the HDR picture and shows it split: without tone mapping on the left, with the curve on
        the right; or goes back to the source. Raises ValueError when there's no HDR picture to freeze."""
        if not on:
            if self._pattern == FROZEN:
                self._pattern = None
                await self._sync_output()
                self._notify()
            return
        if self._pattern == FROZEN:
            return
        if not self._hdr_signal() or self._loaded_segment is None or self._pattern:
            await self._say_needs_hdr()
            raise ValueError("Freeze & split needs an HDR picture playing")
        client = self._client()
        if self._compare_task:
            self._compare_task.cancel()
            self._compare_task = None
        self._compare_until = None  # the right half is the curve, whatever Compare live was showing
        # On the data volume, as frame grabs are: two 4K grabs and the joined frame don't fit the run folder.
        directory = self.config.data_dir / "split"
        directory.mkdir(parents=True, exist_ok=True)
        grabs = (directory / "curve.png", directory / "unmapped.png")
        # mpv's own screenshot settings, put back after (as vproc starts it, if mpv doesn't say).
        before = {name: await client.get(name, default)
                  for name, default in (("screenshot-png-filter", 5), ("screenshot-png-compression", 3))}
        try:
            await client.set("pause", True)
            await client.set("screenshot-png-filter", 0)  # plain rows, to join quickly (split.py)
            await client.set("screenshot-png-compression", 1)
            with contextlib.suppress(MpvError):
                await client.command("show-text", "", 1)  # nothing of vproc's own on the grabs
            await self._set_overlay(None)
            for path, unmapped in ((grabs[0], False), (grabs[1], True)):
                self._unmapped_grab = unmapped
                await self._apply_settings()
                await self._load_own_shaders()
                await asyncio.sleep(SPLIT_SETTLE)
                await client.command("screenshot-to-file", str(path), "window", timeout=20.0)
            await client.set("pause", False)  # grabbed: the source runs on while they're joined, skipping less
            self._split_number += 1
            joined = directory / f"split-{self._split_number}.png"
            await asyncio.to_thread(_write_split, grabs, joined, directory / f"split-{self._split_number - 1}.png")
        except (MpvError, OSError, SplitError) as exc:
            with contextlib.suppress(MpvError):
                await client.set("pause", False)
            raise ValueError(f"couldn't freeze the picture: {exc}") from None
        finally:
            self._unmapped_grab = False
            for name, value in before.items():
                if value is not None:
                    with contextlib.suppress(MpvError):
                        await client.set(name, value)
            await self._apply_settings()
            await self._load_own_shaders()
        self._split_path = joined
        self._pattern = FROZEN
        await self._sync_output()
        self._notify()

    async def _say_needs_hdr(self) -> None:
        """On screen, for a press from the remote, where a refusal would otherwise go unseen."""
        with contextlib.suppress(Exception):
            await self.show_message("Compare needs an HDR signal", 2500)

    async def _load_split(self, client) -> None:
        """Puts Freeze & split's joined frame on screen, shown as it was grabbed."""
        shown = f"{FROZEN}-{self._split_number}"
        if self._split_path is None or self._pattern_shown == shown:
            return
        await self._end_preview()
        await self._set_framing(None, ease=False)
        self._forget_picture()
        self._split_shown = True
        await self._apply_settings()  # nothing done to it twice: no LUT, picture controls or shaders
        await self._load_own_shaders()
        target = self._target_values()
        prim, trc = target.get("target-prim"), target.get("target-trc")
        prim = prim if prim and prim != "auto" else "bt.709"
        trc = trc if trc and trc != "auto" else "bt.1886"
        options = {**PATTERN_OPTIONS, "vf": f"format=primaries={prim}:gamma={trc}"}  # tagged as the display is
        try:
            await client.command_named("loadfile", url=str(self._split_path), flags="replace", options=options)
            await client.set("pause", False)
        except MpvError as exc:
            self._error("output", f"could not show the frozen frame: {exc}")
            return
        self._loaded_segment = None
        self._loaded_entry = None
        self._pattern_shown = shown
        await self._split_labels(True)

    async def _split_labels(self, on: bool) -> None:
        """Freeze & split's labels and dividing line, over the joined frame."""
        if not (self._mpv and self._mpv.client.connected):
            return
        width, height = self._output_pixels()
        res_x = round(720 * width / height)
        curve = self.store.values().get("tone-mapping") or "the curve"
        label = "{\\bord2}{\\shad0}{\\fs26}"
        peak = round(self._full_peak())
        line = f"{{\\an7}}{{\\pos({res_x // 2 - 1},0)}}{{\\bord0}}{{\\shad0}}{{\\1c&HFFFFFF&}}"
        events = [
            f"{{\\an7}}{{\\pos(24,24)}}{label}Without tone mapping\\N{{\\fs20}}cut off above {peak} nits",
            f"{{\\an9}}{{\\pos({res_x - 24},24)}}{label}Tone mapped\\N{{\\fs20}}{curve}",
            f"{{\\an2}}{{\\pos({res_x // 2},700)}}{label}{{\\fs20}}Frozen frame · press Freeze & split again",
            line + "{\\p1}m 0 0 l 2 0 l 2 720 l 0 720{\\p0}",  # the dividing line, 2 px wide
        ]
        with contextlib.suppress(MpvError):
            if on:
                await self._mpv.client.command_named("osd-overlay", id=SPLIT_OVERLAY_ID, format="ass-events",
                                                     data="\n".join(events), res_x=res_x, res_y=720)
            else:
                await self._mpv.client.command_named("osd-overlay", id=SPLIT_OVERLAY_ID, format="none", data="")

    async def _end_compare_later(self) -> None:
        while self._compare_until is not None:
            await asyncio.sleep(min(1.0, max(0.0, self._compare_until - time.monotonic())))
            if not self._hdr_signal() or time.monotonic() >= self._compare_until:
                self._compare_task = None
                await self.set_compare(False)
                return
            self._notify()  # the countdown

    async def set_screen_colour(self, colour: str) -> None:
        """The screen has been set to another colour space: every preset's output follows."""
        self._screen_colour = colour
        await self._apply_settings()

    async def _apply_settings(self) -> None:
        """Brings mpv's options in line with the active preset (and game mode)."""
        target = self._target_values()
        changes: dict[str, Any] = {}
        for name in set(target) | set(self._applied):
            value = target.get(name, self._defaults.get(name))
            if value is None:
                continue
            if self._applied.get(name) != value or name not in target:
                changes[name] = value
        self._notify()
        if not (self._mpv and self._mpv.client.connected):
            return
        if await self._update_libplacebo(target):
            self._applied = target
            return
        for option in LIBPLACEBO_OPTIONS:
            changes.pop(option.name, None)
        failed = []
        for name, value in changes.items():
            try:
                await self._mpv.client.set(name, self._mpv_value(name, value))
            except MpvError as exc:
                failed.append(f"{name}: {exc}")
        self._applied = target
        if failed:
            self._error("settings", "mpv rejected " + "; ".join(failed))

    async def _update_libplacebo(self, target: dict[str, Value]) -> bool:
        """mpv reads libplacebo-opts only as its video output starts, so a change to the settings it
        carries means starting mpv again: a couple of seconds without a picture. Only HDR is tone-mapped,
        so while SDR plays the change waits for the next HDR signal. True if mpv is restarting."""
        wanted = libplacebo_opts(target)
        if wanted == self._libplacebo_running or not (self._colorimetry and self._colorimetry.kind != "sdr"):
            return False
        if not (self._mpv and self._mpv.client.connected) or self._restart_output:
            return self._restart_output
        log.info("restarting the output to change libplacebo-opts to %r", wanted)
        self._message_after_restart = "Tone curve updated"
        await self.restart_output()
        return True

    async def _maybe_auto_switch(self) -> None:
        state = self.store.state
        if not (state.auto_switch and self._colorimetry):
            return
        preset = state.auto.get(self._colorimetry.kind)
        if preset and preset != state.active and preset in state.presets:
            log.info("signal is %s; switching to preset %r", self._colorimetry.kind, preset)
            state.active = preset
            await self._apply_settings()
            self._persist()

    async def _sync_output(self) -> None:
        """Makes mpv show the current segment, or the no-signal screen."""
        if self._split_shown and self._pattern != FROZEN:  # Freeze & split replaced or ended: its changes go
            self._split_shown = False
            await self._split_labels(False)
            await self._apply_settings()
            await self._load_own_shaders()
        async with self._output_lock:
            # While mpv is still starting, leave it alone; the output supervisor
            # calls this again as soon as the display is up.
            if not (self._output_ready and self._mpv and self._mpv.client.connected):
                return
            client = self._mpv.client
            seg = self._segment

            if self._pattern:
                await self._load_pattern(client)
                return
            if self._pattern_shown:
                self._pattern_shown = None
                with contextlib.suppress(MpvError):
                    await client.command("stop")  # the source comes back below, from a fresh segment

            if self._signal is False or seg is None:
                await self._set_overlay("No signal" if self._signal is False else "Waiting for input")
                return

            if self._display_lacks(self._desired_mode()):
                self._reject_mode(self._desired_mode())  # no restart needed to find that out
            if self._desired_mode() != self._display_mode:
                log.info("switching display mode %s -> %s", self._display_mode, self._desired_mode())
                self._restart_output = True
                await self._mpv.stop()  # the output supervisor restarts mpv in the new mode
                return

            if self._loaded_segment == seg.id:
                return
            if seg.id <= self._given_upto:
                # This FIFO already had a reader; a FIFO can't be rejoined mid-stream.
                if self._new_segment_asked != seg.id and self._capture:
                    self._new_segment_asked = seg.id
                    await self._capture.send("new_segment")
                return

            await self._maybe_auto_switch()
            if self._restart_output or await self._update_libplacebo(self._target_values()):
                return  # mpv is starting again; this runs again once it's up
            try:
                options = load_options(seg, self._colorimetry, self.config.rgb_range)
            except UnsupportedSignal as exc:
                self._error("input", str(exc))
                await self._set_overlay("Unsupported input format")
                return

            self._given_upto = seg.id
            await self._end_preview()
            await self._set_framing(None, ease=False)  # a new signal's picture is found afresh
            self._size = None  # and its size starts again from the settings
            try:
                result = await client.command_named("loadfile", url=seg.path, flags="replace", options=options)
            except MpvError as exc:
                self._error("output", f"could not load the capture stream: {exc}")
                return
            self._loaded_segment = seg.id
            self._loaded_at = time.monotonic()
            self._queue_avg.reset()
            self._waiting.clear()
            self._lead.reset(seg.id)
            self._loaded_entry = (result or {}).get("playlist_entry_id")
            self._forget_picture()
            if not seg.is_rgb:
                self._bars = BarDetector(seg.width, seg.height, screen=self._screen)
                self._bars.move_subtitles = subtitles.moving(self._subtitles)
            if seg.fps_num:
                self._cuts = CutCount(seg.fps_num / seg.fps_den)
            if self._colorimetry and self._colorimetry.transfer == "pq" and seg.fps_num:
                self._highlights = HighlightWatch(seg.fps_num / seg.fps_den,
                                                  full_range=seg.is_rgb and self.config.rgb_range == "full")
                self._drop_guard()
                self._guard = HighlightGuard(full_range=self._highlights.full_range, fps=seg.fps_num / seg.fps_den)
            await self._set_overlay(None)
            asyncio.create_task(self._show_video_info(seg.id), name="video info")
            log.info("playing segment %d: %s", seg.id, describe(seg, self._colorimetry))
            self._notify()

    def _pattern_size(self) -> tuple[int, int]:
        """The size patterns are drawn at: the display mode's (as the screen gets it, across a wider mode)."""
        return self._output_pixels()

    async def _load_pattern(self, client) -> None:
        """Puts the asked-for test pattern on screen, at the display mode's size."""
        if self._pattern == GENERATOR:
            await self._load_patch(client)
            return
        if self._pattern == FROZEN:
            await self._load_split(client)
            return
        if self._pattern_shown == self._pattern:
            return
        width, height = self._pattern_size()
        size = f"{width}x{height}"
        path = await asyncio.to_thread(pattern_file, self._pattern, width, height, self.config.run_dir)
        await self._end_preview()
        await self._set_framing(None, ease=False)
        self._forget_picture()
        try:
            await client.command_named("loadfile", url=str(path), flags="replace", options=PATTERN_OPTIONS)
        except MpvError as exc:
            self._error("output", f"could not show the test pattern: {exc}")
            return
        self._loaded_segment = None
        self._loaded_entry = None
        self._pattern_shown = self._pattern
        await self._set_overlay(None)
        with contextlib.suppress(MpvError):
            pattern = PATTERNS_BY_NAME[self._pattern]
            await client.command("show-text", f"{pattern.label}: {pattern.hint}", 8000)
        log.info("showing test pattern %s at %s", self._pattern, size)

    async def _load_patch(self, client) -> None:
        """Puts the pattern generator's latest patch on screen."""
        patch, number = self._patch, self._patch_number
        shown = f"{GENERATOR}-{number}"
        if patch is None or self._pattern_shown == shown:
            return
        width, height = self._pattern_size()
        path = await asyncio.to_thread(patch_file, patch.colour, patch.background, patch.window, width, height,
                                       self.config.run_dir, number)
        if not (self._pattern_shown or "").startswith(GENERATOR):  # from the source: as for a test pattern
            await self._end_preview()
            await self._set_framing(None, ease=False)
            self._forget_picture()
        try:
            await client.command_named("loadfile", url=str(path), flags="replace",
                                       options=HDR_LOAD_OPTIONS if self._pgen_hdr else PATTERN_OPTIONS)
        except MpvError as exc:
            self._error("output", f"could not show the calibration software's patch: {exc}")
            return
        self._loaded_segment = None
        self._loaded_entry = None
        self._pattern_shown = shown
        await self._set_overlay(None)

    async def set_pattern_generator(self, host: str, port: int, connect: bool, hdr: bool, skip_lut: bool) -> None:
        """Connects to calibration software (or stops), and how its patches are shown."""
        redraw = (hdr != self._pgen_hdr or skip_lut != self._pgen_skip_lut) and self._pattern == GENERATOR
        self._pgen_hdr, self._pgen_skip_lut = hdr, skip_lut
        if not connect:
            await self.pgen.stop()
            await self._end_generator()
        elif (host.strip(), port) != (self.pgen.host, self.pgen.port) or not self.pgen.running:
            await self.pgen.stop()
            self.pgen.start(host, port)
        if redraw:
            await self._apply_settings()  # the LUT in or out
            self._patch_number += 1  # drawn again, tagged anew
            await self._sync_output()
        self._notify()

    def _on_patch(self, patch: Patch) -> None:
        self._patch = patch
        self._patch_wake.set()

    def _on_pgen_change(self) -> None:
        """The calibration software connected or let go: when it lets go, back to the source."""
        self._notify()
        if not self.pgen.connected and self._pattern == GENERATOR:
            self._in_background(self._end_generator())

    async def _end_generator(self) -> None:
        if self._pattern == GENERATOR:
            self._pattern = None
            await self._apply_settings()  # the LUT back
            await self._sync_output()
            self._notify()

    async def _show_patches(self) -> None:
        """Shows each patch the calibration software asks for; while one is being drawn, only the
        latest of those asked for meanwhile is shown next."""
        while True:
            await self._patch_wake.wait()
            self._patch_wake.clear()
            if not self.pgen.connected or self._patch is None:
                continue
            starting = self._pattern != GENERATOR
            self._pattern = GENERATOR
            self._patch_number += 1
            if starting:
                await self._apply_settings()  # the LUT out, if asked
                self._notify()
            await self._sync_output()

    async def _show_video_info(self, segment: int) -> None:
        """Shows a new signal in On-screen info once the display has had time to sync to it."""
        await asyncio.sleep(VIDEO_INFO_AFTER)
        if self._loaded_segment != segment or not self._segment or self._segment.id != segment:
            return
        label = describe(self._segment, self._colorimetry)
        if label != self._video_shown:  # mpv restarting on the same signal isn't news
            self._video_shown = label
            self.osd_info.video(label)
            await self._stop_dimming()
            await self.projector.signal(self._hdr_signal())
            self._start_dimming()
            self._notify()

    def _hdr_signal(self) -> bool:
        """Whether what's playing is HDR (HDR10, HLG or LLDV), for the projector's light."""
        colorimetry = self._colorimetry
        return bool(colorimetry and (colorimetry.transfer in ("pq", "hlg") or colorimetry.lldv))

    async def set_projector(self, host: str, password: str, sdr: int | None, hdr: int | None,
                            dimming: bool | None = None, strength: str | None = None) -> None:
        """Changes the projector's address, the light outputs or dimming, and sets the light for what's
        playing now."""
        await self._stop_dimming()
        self.projector.configure(host, password, sdr, hdr)
        if dimming is not None:
            self._dim_enabled = dimming
        if strength is not None:
            self.dimming.set_strength(strength)
            self._dim_strength = strength
        await self.projector.signal(self._hdr_signal())
        self._start_dimming()
        self._notify()

    # ------------------------------------------------------------------ dimming (see dimming.py)

    def _dimmable(self) -> bool:
        """Whether dimming can run now: on, PQ HDR playing (HDR10 or LLDV), and a projector that's on with
        a Light output for HDR to dim from."""
        p = self.projector
        return bool(self._dim_enabled and not self.game.skips(LASER_ALONE) and self._highlights
                    and self._hdr_signal() and p.adcp
                    and p.hdr is not None and p.power == "on")

    def _full_peak(self) -> float:
        """The display's peak at full Output: the preset's Display peak, or Screen peak when that's left to mpv."""
        values = {**self.store.values(), **self.game.overrides()}
        peak = values.get("target-peak")
        return float(peak) if isinstance(peak, (int, float)) else float(self.screen[0])

    def _start_dimming(self) -> None:
        if self._dimmable() and not (self._dimming_task and not self._dimming_task.done()):
            self.dimming.reset()
            self._dim_wake.clear()
            self._dim_due = None
            self._dim_output = self.projector.hdr
            self._dimming_task = asyncio.create_task(self._dim(), name="dimming")

    async def _stop_dimming(self) -> None:
        """Stops dimming and gives the tone mapping back the display's full peak. The Output is left for the
        caller: the next signal's light, or the full one."""
        if self._dimming_task and not self._dimming_task.done():
            self._dimming_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._dimming_task
        self._dimming_task = None
        self._dim_output = None
        if self._dim_share != 1.0:
            self._dim_share = 1.0
            await self._apply_settings()

    def _dim_frame(self, frame: Any) -> None:
        """A frame dlcap just measured, ahead of the picture: dimming takes its peak, and if it needs more
        light than the laser gives now, wakes at once to bring it up before the frame is on screen."""
        if not (self._dimming_task and self._highlights and isinstance(frame, dict)):
            return
        full_range = bool(self._segment and self._segment.is_rgb and self.config.rgb_range == "full")
        if (found := frame_peak(frame, self._percentile, full_range)) is None:
            return
        self.dimming.add_peak(found[1])
        full, current = self.projector.hdr, self._dim_output
        if full is not None and current is not None and self.dimming.wanted(full, self._full_peak()) > current:
            # Up as the frame reaches the screen, not before: while it's on its way, the frames before it
            # (often a dark scene before a cut) are still showing, and brighter light on them is seen.
            # The command goes out the projector's answer time ahead, so the light changes with the frame.
            now = time.monotonic()
            lead, answer = self._lead.seconds(), (self.projector.answer_ms() or 0) / 1000
            due = now + max(0.0, (lead or 0.0) - answer)
            self._dim_due = due if self._dim_due is None else min(self._dim_due, due)
            self._dim_wake.set()

    async def _dim(self) -> None:
        """Follows the scene's peak: the laser up as soon as a frame needs it, or down a step at a time
        every STEP_EVERY seconds, target-peak with it."""
        while True:
            try:
                await asyncio.wait_for(self._dim_wake.wait(), STEP_EVERY)
                early = True  # a frame on its way needs more light
            except TimeoutError:
                early = False
            self._dim_wake.clear()
            full, current = self.projector.hdr, self._dim_output
            if full is None or current is None or not self._dimmable() or self._pattern == FROZEN:
                continue  # (frozen: the laser stays as it was for the grabbed frame)
            target = self.dimming.next_output(current, self.dimming.wanted(full, self._full_peak()))
            if target == current or (early and target < current):
                continue  # woken early only to go up; down keeps its steady pace
            if target > current and self._dim_due is not None:
                if (wait := self._dim_due - time.monotonic()) > 0:
                    await asyncio.sleep(wait)  # until the bright frame is about to be on screen
                self._dim_due = None
                target = self.dimming.next_output(current, self.dimming.wanted(full, self._full_peak()))
            if not await self.projector.set_output(target):
                continue  # not reached this time; the next step tries again
            self._dim_output = target
            self._dim_share = Dimming.peak_share(target, full)
            await self._apply_settings()
            self._notify()

    def _projector_status(self) -> dict[str, Any] | None:
        status = self.projector.status()
        if status is not None:
            peak = self.dimming.scene_peak()
            status["dimming"] = {"enabled": self._dim_enabled, "strength": self._dim_strength,
                                 "active": self._dim_output is not None,
                                 "full_peak": round(self._full_peak(), 1),
                                 "output": self._dim_output, "share": round(self._dim_share, 3),
                                 "scene_peak": round(peak, 1) if peak is not None else None}
        return status

    def _whole_frame(self) -> Placement:
        """Where the whole frame goes: as it is on a 16:9 screen, else fitted to the screen."""
        sx, sy = Framing(Box(0, 0, 1920, 1080)).scale(1920, 1080, self._screen)
        return (sx, sy, 0.0)

    def _screen_on_output(self) -> tuple[float, float, float, float]:
        """Where the screen is on the output (left, top, right, bottom, 0 to 1): a scope screen with
        no lens takes only a band across its middle."""
        return self._screen.bounds()

    def _picture_on_screen(self) -> tuple[float, float, float, float]:
        """Where the picture is on the output (left, top, right, bottom, 0 to 1), its black bars left
        out, however it's enlarged or moved, and only as far as the screen reaches: the whole screen
        until the picture is found."""
        seg = self._segment
        screen = self._screen.bounds()
        if not (seg and self._picture and self._loaded_segment == seg.id and seg.width and seg.height):
            return screen
        sx, sy, align_y = self._placement
        # mpv fits the frame to the screen, scales it about the middle, then places it between
        # the screen's edges by the alignment (-1 top, 0 middle, 1 bottom).
        left_edge, top_edge = (1 - sx) / 2, (1 - sy) * (align_y + 1) / 2
        p = self._picture

        def clamp(v: float, low: float, high: float) -> float:
            return min(high, max(low, v))

        left, top, right, bottom = screen
        return (clamp(left_edge + p.x / seg.width * sx, left, right),
                clamp(top_edge + p.y / seg.height * sy, top, bottom),
                clamp(left_edge + (p.x + p.w) / seg.width * sx, left, right),
                clamp(top_edge + (p.y + p.h) / seg.height * sy, top, bottom))

    async def _send_overlay(self, overlay: int, ass: str | None) -> None:
        """Puts an ASS overlay on screen, or (None) takes it off."""
        if not (self._mpv and self._mpv.client.connected):
            return
        with contextlib.suppress(MpvError):
            if ass is None:
                await self._mpv.client.command_named("osd-overlay", id=overlay, format="none", data="")
            else:
                await self._mpv.client.command_named(
                    "osd-overlay", id=overlay, format="ass-events", data=ass, res_x=0, res_y=720)

    def _output_pixels(self) -> tuple[int, int]:
        """The display's size in pixels: from its mode, else the output size, else 1080p. A wider mode the
        picture is stretched across counts as the output size, which is what reaches the screen."""
        for text in (self._display_mode.partition("@")[0], self.config.output_size):
            if m := re.fullmatch(r"(\d+)x(\d+)", text or ""):
                return round(int(m[1]) / self._stretch()), int(m[2])
        return 1920, 1080

    async def _apply_alignment(self) -> None:
        """Puts Picture alignment's pan and zoom into mpv, for the picture's framing now."""
        if not (self._mpv and self._mpv.client.connected):
            return
        values = self.alignment.mpv_values(*self._output_pixels(), self._placement[0], self._placement[1])
        try:
            for name, value in values.items():
                if self._aligned is None or self._aligned.get(name) != value:
                    await self._mpv.client.set(name, value)
        except MpvError as exc:
            self._error("output", f"could not align the picture: {exc}")
            return
        self._aligned = values

    def _framing_for(self, previous: Framing | None) -> Framing | None:
        """How to frame the picture now (see BarDetector.framing_for), with game mode's changes: the
        picture as it comes has no enlarging, filling or widening, and with vproc's shaders off NLS
        doesn't widen what fits either."""
        bars = self._bars
        if not bars:
            return None
        if self.game.skips(AS_IT_COMES):
            return bars.framing_for(self._picture, previous, False, None)
        shaping = not self.game.skips(NO_OWN_SHADERS)
        return bars.framing_for(self._picture, previous, self._fill_windowbox, self._limits(),
                                nls.reach(self._nls) if shaping else 1.0, self._widening() if shaping else None)

    def _own_shaders(self) -> list[str]:
        """vproc's own shaders to load after the preset's: NLS on the picture, then geometry on the
        finished output. None while game mode skips them."""
        if self.game.skips(NO_OWN_SHADERS):
            return []
        # Never in game mode, whatever it keeps; nor while comparing, which shows the picture untouched.
        if self._pattern == FROZEN:
            return []  # the joined frame has been through them already
        guard = self._guard_enabled and not self.game.on and not self._comparing() and not self._unmapped_grab
        own = [HIGHLIGHT_SHADER_PATH] if guard else []  # before NLS: it reads the frame as it came
        own += [str(nls.SHADER)] if nls.needs_shader(self._nls, self._widen) else []
        return own + ([str(geometry.SHADER)] if self.geometry.active else [])

    async def _apply_shader_opts(self) -> None:
        """Puts vproc's shaders' values into mpv, for the picture's framing now."""
        if not self._own_shaders() or not (self._mpv and self._mpv.client.connected):
            return
        seg = self._segment
        values = dict(self._roll_off) if HIGHLIGHT_SHADER_PATH in self._own_shaders() else {}
        if nls.needs_shader(self._nls, self._widen):
            values |= nls.params(self._nls, self._framing, seg.width if seg else 0)
        if self.geometry.active:
            values |= self.geometry.params()
        opts = nls.shader_opts(values)
        if opts == self._shader_opts:
            return
        try:
            await self._mpv.client.set("glsl-shader-opts", opts)
        except MpvError as exc:
            self._error("output", f"could not apply vproc's shaders: {exc}")
            return
        self._shader_opts = opts

    def _widening(self) -> tuple[float, float, float] | None:
        return nls.WIDEN.get(self._widen)

    async def set_nls(self, mode: str) -> None:
        """Turns NLS off, gentle or full: loads or drops its shader, and reframes to the new limits."""
        if mode not in nls.MODES:
            raise ValueError(f"NLS must be one of {', '.join(nls.MODES)}")
        await self._set_shaping(mode, self._widen)

    async def set_widen(self, choice: str) -> None:
        """Widens narrower pictures partly, fully or not at all, with the NLS shader."""
        if choice not in nls.WIDEN_CHOICES:
            raise ValueError(f"Widen narrower pictures must be one of {', '.join(nls.WIDEN_CHOICES)}")
        await self._set_shaping(self._nls, choice)

    async def set_subtitles(self, mode: str) -> None:
        """Keeps subtitles in the bars in view by framing, or moves them into the picture."""
        if mode not in subtitles.MODES:
            raise ValueError(f"Subtitles in the bars must be one of {', '.join(subtitles.MODES)}")
        if mode == self._subtitles:
            return
        self._subtitles = mode
        if self._bars:
            self._bars.move_subtitles = subtitles.moving(mode)
        await self._reframe_now()
        await self._move_subtitles()
        self._notify()

    async def _move_subtitles(self) -> None:
        """Tells dlcap which rows of the bars to move into the picture, for the framing now (see
        subtitles.py), when that's changed."""
        bars = self._bars
        if subtitles.moving(self._subtitles) and bars:
            moves = subtitles.moves(self._framing, self._picture, bars.moving_text(), bars.width, bars.height,
                                    self._screen)
        else:
            moves = subtitles.NONE
        if moves == self._moves_sent or not (self._capture and self._capture.running):
            return
        await self._capture.send("subtitles", **moves)
        if moves != subtitles.NONE or self._moves_sent not in (None, subtitles.NONE):
            log.info("subtitles moved into the picture: %s", moves)
        self._moves_sent = moves

    async def set_screen_shape(self, shape: str, lens: str) -> None:
        """Changes what the picture lands on, and refits it straight away."""
        if (shape, lens) == self._screen_choice:
            return
        self._screen_choice = (shape, lens)
        self._screen = screen_for(shape, lens)
        if self._bars:
            self._bars.screen = self._screen
        log.info("screen: %s, anamorphic lens %s", shape, lens)
        await self._end_preview()
        await self._reframe_now()
        self._notify()

    async def _set_shaping(self, mode: str, widen: str) -> None:
        if (mode, widen) == (self._nls, self._widen):
            return
        self._nls, self._widen = mode, widen
        await self._load_own_shaders()

    async def _load_own_shaders(self) -> None:
        """Loads or drops vproc's own shaders for the settings now, and reframes to them."""
        self._shader_opts = None
        target = self._target_values()
        if self._mpv and self._mpv.client.connected:
            value = target.get("glsl-shaders", "off")
            try:
                await self._mpv.client.set("glsl-shaders", self._mpv_value("glsl-shaders", value))
            except MpvError as exc:
                self._error("output", f"could not load vproc's shaders: {exc}")
            self._applied = {**self._applied, "glsl-shaders": value}
        await self._reframe_now()
        await self._apply_shader_opts()
        self._notify()

    async def set_geometry(self, point: str | None = None, x: int | None = None, y: int | None = None,
                           reset: bool = False) -> None:
        """Moves one of geometry's eight points (see geometry.py), or puts them all back, and applies it
        at once: the shader is loaded with the first point moved and dropped with the last put back."""
        was = self.geometry.active
        if reset:
            self.geometry.reset()
        elif point is not None:
            self.geometry.set(point, x, y)
        if self.geometry.active != was:
            await self._load_own_shaders()
        else:
            await self._apply_shader_opts()
        if self.osd_menu.open:
            await self.osd_menu.redraw()
        self._notify()

    async def set_alignment(self, **changes: int) -> None:
        """Moves or resizes the picture by display pixels (see alignment.py) and applies it at once."""
        self.alignment.set(**changes)
        await self._apply_alignment()
        self._notify()

    async def menu_key(self, key: str) -> None:
        """A key for the on-screen menu, from the remote: menu, up, down, left, right, ok or back."""
        await self.osd_menu.key(key)

    async def set_on_screen_info(self, host: str, volume: bool, audio: bool, video: bool,
                                 corner: str | None = None) -> None:
        """Takes new On-screen info settings: what to show, where, and the Hyperion to follow."""
        self.osd_info.configure(volume, audio, video, corner)
        if host.strip() != self.hyperion.host:
            await self.hyperion.stop()
            self.hyperion = HyperionWatch(host, self.osd_info)
            self.hyperion.start()
            await self.game_watch.stop()
            self.game_watch = InputWatch(host, self._on_game_auto)
            self._watch_for_games()
        self._notify()

    async def _set_overlay(self, text: str | None) -> None:
        if text == self._overlay or not (self._mpv and self._mpv.client.connected):
            return
        try:
            if text is None:
                await self._mpv.client.command_named("osd-overlay", id=OVERLAY_ID, format="none", data="")
            else:
                ass = "{\\an5}{\\fs42}{\\bord2}" + text.replace("{", "(").replace("}", ")")
                await self._mpv.client.command_named(
                    "osd-overlay", id=OVERLAY_ID, format="ass-events", data=ass, res_x=0, res_y=720
                )
            self._overlay = text
        except MpvError as exc:
            log.warning("could not update the overlay: %s", exc)

    async def _on_mpv_event(self, event: dict[str, Any]) -> None:
        name = event.get("event")
        if name == "property-change":
            self._props[event.get("name")] = event.get("data")
            self._notify()
        elif name == "end-file":
            if event.get("playlist_entry_id") == self._loaded_entry and self._loaded_entry is not None:
                reason = event.get("reason")
                self._loaded_segment = None
                self._loaded_entry = None
                if reason == "error":
                    self._error("output", f"mpv stopped playing: {event.get('file_error', 'unknown error')}")
                    asyncio.create_task(self._retry_after_error())
                self._notify()

    async def _retry_after_error(self) -> None:
        now = time.monotonic()
        self._reload_times.append(now)
        if len(self._reload_times) == self._reload_times.maxlen and now - self._reload_times[0] < 30:
            self._error("output", "playback keeps failing for this input; waiting for the signal to change")
            return
        await asyncio.sleep(0.5)
        await self._sync_output()

    # ------------------------------------------------------------------ capture (dlcap)

    async def _supervise_capture(self) -> None:
        backoff = Backoff()
        while not self._stopping:
            self._capture_wake.clear()
            self._moves_sent = None  # a new dlcap moves nothing until told
            self._capture = CaptureProcess(
                self.config.dlcap_bin,
                self.inputs.device,
                self.config.fifo_dir,
                self.config.queue_depth,
                self._on_capture_event,
                edid_hlg=self.config.edid_hlg,
                hold=self._hold(),
            )
            self._hold_sent = self._hold()
            try:
                await self._capture.start()
            except OSError as exc:
                self._error("capture", f"could not run dlcap: {exc}")
                await backoff.sleep()
                continue
            backoff.mark_started()
            self._notify()
            code = await self._capture.wait()
            if self._stopping:
                return

            self._signal = None
            self._segment = None
            self._colorimetry = None
            self._capture_stats = {}
            self._notify()
            await self._sync_output()
            if code in SETUP_ERRORS:
                self._error("capture", f"{SETUP_ERRORS[code]}; retrying in 30 s")
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._capture_wake.wait(), 30)
            elif code != 0:
                self._error("capture", f"dlcap exited with status {code}; restarting")
                await backoff.sleep()

    async def _watch_hdmi_link(self) -> None:
        """Restarts the output when the display reports it has lost the signal lock.

        Acts only once the display has been seen locked, so a display that reports its
        state oddly can't cause a restart loop. While the display stays away (on another
        input), it retries every STALL_RETRY seconds and reports the problem only once.
        """
        assert self._ddc
        seen_locked = False
        unlocked = 0
        reported = False
        while not self._stopping:
            await asyncio.sleep(LINK_POLL)
            if not self._output_ready or time.monotonic() - self._output_since < LINK_GRACE:
                unlocked = 0
                continue
            try:
                flags = await asyncio.to_thread(self._ddc.status_flags)
            except OSError:
                # Off, in standby or not answering: nothing to judge.
                unlocked = 0
                self._set_link(None)
                continue
            if link_locked(flags):
                seen_locked, unlocked, reported = True, 0, False
                self._set_link(True)
                continue
            self._set_link(False)
            unlocked += 1
            clock = time.monotonic()
            if not seen_locked or unlocked < LINK_UNLOCKED_READINGS or clock - self._last_stall_restart < STALL_RETRY:
                continue
            unlocked = 0
            self._last_stall_restart = clock
            if reported:
                log.info("the display is still not locked onto the signal; restarting the output again")
            else:
                self._error("output", "the display lost the HDMI signal (did it switch inputs?); restarting the output")
                reported = True
            await self.restart_output()

    def _set_link(self, locked: bool | None) -> None:
        if self._link["locked"] != locked:
            self._link["locked"] = locked
            self._notify()

    def _processing_latency_ms(self) -> int | None:
        """vproc's own delay from the capture card to the display, estimated.

        One source frame to arrive whole before the card hands it over, the frames
        waiting in dlcap's queue and any it holds back for look-ahead, then mpv rendering and presenting at the next
        display refresh. When the display runs no faster than the source, the GPU's
        render-ahead queue never drains, so its frames count too. It can't include
        the source's or the display's own processing; measuring the whole chain
        needs a light sensor at the screen.
        """
        segment = self._segment
        if not (self._signal and segment and self._loaded_segment is not None and segment.fps_num):
            return None
        frame_ms = 1000 * segment.fps_den / segment.fps_num
        display_fps = self._props.get("display-fps") or 0
        refresh_ms = 1000 / display_fps if display_fps > 0 else frame_ms
        queued = self._queue_avg.value()
        if queued is None:
            queued = self._capture_stats.get("queue", 0)
        queued += self._capture_stats.get("held", 0)  # held back for look-ahead
        latency = frame_ms * (1 + queued) + refresh_ms
        if display_fps and display_fps <= segment.output_rate * (1 + RATE_MATCH):
            latency += refresh_ms * self._swapchain_depth
        return round(latency)

    async def _measure_waiting(self, stats: dict[str, Any]) -> None:
        """Measures how many frames mpv holds between reading them from the FIFO and showing them.

        dlcap reports how many frames it has written into the segment's FIFO, and when;
        mpv reports the timestamp of the frame it's showing, and the rawvideo demuxer numbers
        frames from 0 at 1/fps apart. The difference, brought up to now at the source's frame
        rate, is the frames waiting inside mpv. The estimate leaves these out, so this is how
        far it falls short.
        """
        segment, mpv = self._segment, self._mpv
        if not (segment and segment.fps_num and mpv and mpv.client.connected):
            return
        written, at = stats.get("segment_written"), stats.get("at")
        if not isinstance(written, int) or not isinstance(at, (int, float)) or stats.get("segment") != segment.id:
            return
        try:
            position = await mpv.client.get("time-pos")
        except MpvError:
            return
        if not isinstance(position, (int, float)) or self._loaded_segment != segment.id:
            return
        now = time.monotonic()
        fps = segment.fps_num / segment.fps_den
        shown = math.floor(position * fps + 0.5) + 1
        waiting = written + (now - at) * fps - shown
        self._waiting.append(max(0.0, waiting))
        self._lead.shown(segment.id, shown - 1, now, 1 / fps)

    def _pipeline_status(self) -> dict[str, Any] | None:
        """vproc's measured delay, frame by frame: the estimate plus the frames waiting in mpv."""
        estimate, segment = self._processing_latency_ms(), self._segment
        if estimate is None or not self._waiting or not segment or not segment.fps_num:
            return None
        waiting = sorted(self._waiting)[len(self._waiting) // 2]  # the median, so one odd reading can't sway it
        frame_ms = 1000 * segment.fps_den / segment.fps_num
        return {
            "waiting_frames": round(waiting, 1),
            "capture_queue": self._capture_stats.get("queue", 0),
            "held": self._capture_stats.get("held", 0),
            "render_ahead": self._swapchain_depth,
            "latency_ms": round(estimate + waiting * frame_ms),
            "peak_lead": self._lead.to_dict(),
        }

    def _playback_settled(self) -> bool:
        """A segment has been playing long enough that any skip would show on screen."""
        return (
            self._loaded_segment is not None
            and self._segment is not None
            and self._loaded_segment == self._segment.id
            and time.monotonic() - self._loaded_at >= STARTUP_GRACE
        )

    def _source_clock(self) -> dict[str, Any] | None:
        segment = self._segment
        if not (self._signal and segment):
            return None
        clock = source_clock(self._capture_stats, segment.fps_num, segment.fps_den)
        return clock.to_dict() if clock else None

    def _track_lipsync(self) -> None:
        """Collects latency readings for the playing signal; once settled, sends the delay once.

        Each reading is the measured delay where there is one: the estimate leaves out the frames
        mpv holds before showing them, which are as much a part of the delay as the others.
        """
        if not self.lipsync.enabled:
            return
        measured = self._pipeline_status()
        latency = measured["latency_ms"] if measured else self._processing_latency_ms()
        if latency is None:
            return
        if self._loaded_segment != self._lipsync_segment:
            self._lipsync_segment = self._loaded_segment
            self._lipsync_readings, self._lipsync_since, self._lipsync_done = [], time.monotonic(), False
        if self._lipsync_done:
            return
        if not (self._props.get("display-fps") or 0) > 0:
            # Right after a start or mode switch the display rate is unknown, and the
            # estimate would fall back to a source frame instead of a display refresh.
            return
        if not self._playback_settled():
            return  # the queue is still filling as mpv opens the stream
        self._lipsync_readings.append(latency)
        if len(self._lipsync_readings) < LIPSYNC_READINGS or time.monotonic() - self._lipsync_since < LIPSYNC_SETTLE:
            return
        self._lipsync_done = True
        settled = round(sum(self._lipsync_readings) / len(self._lipsync_readings))
        asyncio.create_task(self._apply_lipsync(settled), name="lipsync")

    async def update_lipsync(self, urls: tuple[str, ...], offset_ms: int, method: str) -> None:
        """Takes new lip-sync settings and, if the playing signal's delay is already known, resends it."""
        self.lipsync.configure(urls, offset_ms, method)
        if self._lipsync_done and self.lipsync.enabled and self.lipsync.video_ms is not None:
            await self._apply_lipsync(self.lipsync.video_ms)
        else:
            self._notify()

    async def _apply_lipsync(self, latency_ms: float) -> None:
        if await self.lipsync.apply(latency_ms) and self.lipsync.error:
            self._error("lipsync", f"could not set the audio delay: {self.lipsync.error}")
        self._notify()

    def _check_output_stall(self, before: dict[str, Any], now: dict[str, Any]) -> None:
        """Restarts the output when frames keep arriving but mpv has stopped taking them."""
        playing = self._output_ready and self._signal and self._loaded_segment is not None
        arriving = now.get("captured", 0) > before.get("captured", 0)
        taken = now.get("written", 0) > before.get("written", 0)
        if not playing or not arriving or taken:
            self._stall_since = None
            return
        clock = time.monotonic()
        if self._stall_since is None:
            self._stall_since = clock
            return
        if clock - self._stall_since < STALL_AFTER or clock - self._last_stall_restart < STALL_RETRY:
            return
        self._stall_since = None
        self._last_stall_restart = clock
        self._error("output", "the display stopped taking frames (did it switch inputs?); restarting the output")
        asyncio.create_task(self.restart_output(), name="stall-restart")

    async def _on_capture_event(self, event: dict[str, Any]) -> None:
        name = event.get("event")
        if name == "segment":
            self._segment = Segment.from_event(event)
            self._lldv_over = 0
            self._colorimetry = self._interpret(self._segment.colorimetry)
            self._signal = True
            self._notify()
            await self._sync_output()
        elif name == "colorimetry":
            await self._on_colorimetry(event)
        elif name == "signal":
            self._signal = bool(event.get("present"))
            if not self._signal:
                self._segment = None
                self._colorimetry = None
            self._notify()
            await self._sync_output()
        elif name == "reader_gone":
            if event.get("segment") == self._loaded_segment:
                self._loaded_segment = None
            self._notify()
        elif name == "stats":
            previous = self._capture_stats
            self._capture_stats = {k: v for k, v in event.items() if k != "event"}
            settled = self._playback_settled()
            self._frames.update(self._capture_stats, settled=settled)
            if settled:
                # Not before: while mpv opens the stream, frames back up and the queue reads full.
                self._queue_avg.add(self._capture_stats)
            self._check_output_stall(previous, self._capture_stats)
            if settled:
                asyncio.create_task(self._measure_waiting(self._capture_stats), name="measure waiting")
            self._track_lipsync()
            self._notify()
        elif name == "frame":
            arrived = time.monotonic()
            self._lead.add(event.get("segment"), event.get("frame"), event.get("at"), arrived)
            if event.get("segment") == self._loaded_segment:
                self._guard_frame(event.get("frame"), arrived)
                self._dim_frame(event.get("frame"))
        elif name == "rows":
            if event.get("segment") != self._loaded_segment:
                return
            bars = self._bars
            if bars and event.get("height") == bars.height:
                bars.add_rows(*(event.get(key) or [] for key in ("lit", "left", "right", "bright")),
                              held=event.get("held") or [])
            if self._highlights:
                self._highlights.add_frames(event.get("frames") or [], self._percentile)
                self.recorder.add_frames(event.get("frames") or [])
            if self._cuts:
                self._cuts.add_frames(event.get("frames") or [])
            await self._check_lldv(event.get("frames") or [])
        elif name == "hello":
            self._capture_info.update(version=event.get("version"), driver=event.get("driver"))
        elif name == "devices":
            self._capture_info["devices"] = event.get("devices", [])
        elif name == "device":
            self._capture_info["device"] = event.get("device")
            self._notify()
        elif name == "error":
            self._error("capture", event.get("message", "unknown dlcap error"))
        elif name == "log":
            level = logging.WARNING if event.get("level") == "warning" else logging.INFO
            log.log(level, "dlcap: %s", event.get("message"))

    def _interpret(self, colorimetry: Colorimetry) -> Colorimetry:
        """Applies VPROC_LLDV: SDR-flagged BT.2020 input is LLDV that nothing relabelled as HDR10,
        unless (auto) this segment's picture has already shown it's SDR."""
        self._signalled = colorimetry
        mode = self.config.lldv
        ruled_out = mode == "auto" and self._segment is not None and self._lldv_ruled_out == self._segment.id
        if colorimetry.looks_like_lldv and mode != "no" and not ruled_out:
            return colorimetry.as_lldv(self.config.lldv_peak, self.config.lldv_primaries)
        return colorimetry

    async def _check_lldv(self, frames: list[dict[str, Any]]) -> None:
        """With VPROC_LLDV=auto, SDR-flagged BT.2020 is read as LLDV, which the player maps to the
        LLDV peak. A picture that keeps going well past that peak can't be LLDV: it's SDR (some
        players send SDR as BT.2020), so it's read as SDR from then on, until the next signal."""
        seg, colorimetry, signalled = self._segment, self._colorimetry, self._signalled
        if not (self.config.lldv == "auto" and seg and colorimetry and colorimetry.lldv and signalled):
            return
        full_range = seg.is_rgb and self.config.rgb_range == "full"
        ceiling = LLDV_HEADROOM * self.config.lldv_peak
        for frame in frames:
            top = frame.get("top") or []
            if len(top) > LLDV_SAMPLES:
                level = int(top[LLDV_SAMPLES])
                signal = level / 1023 if full_range else (level - 64) / 876
                if pq_to_nits(signal) > ceiling:
                    self._lldv_over += 1
        if self._lldv_over < LLDV_FRAMES_OVER:
            return
        log.warning("this BT.2020 signal flagged as SDR got brighter than LLDV mapped to %g nits can, so it is "
                    "SDR: showing it as SDR. If it really is Dolby Vision, set LLDV peak to the peak in your "
                    "EDID's Dolby Vision block, or Recognise LLDV to yes.", self.config.lldv_peak)
        self._lldv_ruled_out = seg.id
        self._highlights = None
        self._drop_guard()
        await self._use_colorimetry(self._interpret(signalled))

    async def _on_colorimetry(self, event: dict[str, Any]) -> None:
        if not self._segment or event.get("segment") != self._segment.id:
            return
        await self._use_colorimetry(self._interpret(Colorimetry.from_event(event.get("colorimetry") or {})))

    async def _use_colorimetry(self, colorimetry: Colorimetry) -> None:
        """The playing segment's colours are now understood as colorimetry."""
        previous_kind = self._colorimetry.kind if self._colorimetry else None
        self._colorimetry = colorimetry
        self._notify()
        if colorimetry.kind != previous_kind:
            await self._maybe_auto_switch()
            if await self._update_libplacebo(self._target_values()):
                return
        if self._loaded_segment == self._segment.id and self._mpv and self._mpv.client.connected:
            try:
                await self._mpv.client.set("vf", video_filter(self._segment, colorimetry, self.config.rgb_range))
            except MpvError as exc:
                self._error("output", f"could not apply new HDR metadata: {exc}")

    # ------------------------------------------------------------------ plumbing

    def report(self, source: str, message: str) -> None:
        """Adds a problem to the web page's list, for parts of vproc outside the processor."""
        self._error(source, message)

    def _error(self, source: str, message: str) -> None:
        log.error("%s: %s", source, message)
        self._errors.appendleft({"time": time.time(), "source": source, "message": message})
        self._notify()

    def _notify(self) -> None:
        self._dirty.set()

    async def _broadcast(self) -> None:
        while True:
            await self._dirty.wait()
            self._dirty.clear()
            snapshot = self.status()
            for queue in list(self._subscribers):
                if queue.full():
                    with contextlib.suppress(asyncio.QueueEmpty):
                        queue.get_nowait()  # slow client: keep only the newest state
                queue.put_nowait(snapshot)
            await asyncio.sleep(0.25)

    async def _sample_picture(self) -> None:
        """Reads what mpv measures of the picture a few times a second: the tone mapping's scene
        brightness (for Live view) and where the picture sits in the frame (black bars).

        mpv doesn't announce these changes (they change every frame), so they're read rather than observed.
        """
        while True:
            sample = None
            if self._output_ready and self._loaded_segment is not None and self._mpv and self._mpv.client.connected:
                with contextlib.suppress(MpvError):
                    sample = scene_sample(await self._mpv.client.get("video-out-params"))
                    await self._track_bars(dark=sample is not None and sample["average"] < DARK_NITS)
            if sample != self._scene:
                self._scene = sample
                self._notify()
            await asyncio.sleep(SCENE_INTERVAL)

    async def peak_settings(self) -> dict[str, float]:
        """The tone mapping's peak detection settings as mpv has them now, its defaults included."""
        values: dict[str, float] = {}
        if self._mpv and self._mpv.client.connected:
            for name in PEAK_SETTINGS:
                with contextlib.suppress(MpvError):
                    value = await self._mpv.client.get(name)
                    if isinstance(value, (int, float)):
                        values[name] = float(value)
        return values

    def _display_peak(self) -> float:
        target = self._props.get("video-target-params") or {}
        peak = target.get("max-luma") if isinstance(target, dict) else None
        return float(peak) if isinstance(peak, (int, float)) else 0.0

    async def start_recording(self) -> None:
        """Starts recording the HDR film playing (see recorder.py)."""
        segment = self._segment
        if not (self._highlights and segment and segment.fps_num):
            raise ValueError("the recorder needs an HDR film playing")
        self.recorder.start(segment.fps_num / segment.fps_den, self._highlights.full_range,
                            await self.peak_settings(), self._display_peak())
        self._notify()

    def stop_recording(self) -> None:
        self.recorder.stop()
        self._notify()

    async def _watch_highlights(self) -> None:
        """Reads, 20 times a second while a PQ segment plays, which frame mpv is showing and the peak
        its tone mapping used, for the highlight check (see highlights.py)."""
        readings = 0
        while True:
            watch, segment, mpv = self._highlights, self._segment, self._mpv
            if (watch and segment and segment.fps_num and self._output_ready and mpv and mpv.client.connected
                    and self._loaded_segment == segment.id):
                with contextlib.suppress(MpvError):
                    if readings % 40 == 0:  # every 2 s: the setting rarely changes
                        percentile = await mpv.client.get("hdr-peak-percentile")
                        if isinstance(percentile, (int, float)):
                            self._percentile = float(percentile)
                    readings += 1
                    position = await mpv.client.get("time-pos")
                    params = await mpv.client.get("video-out-params") or {}
                    peak = params.get("max-pq-y")
                    if (isinstance(position, (int, float)) and isinstance(peak, (int, float)) and peak > 0
                            and self._highlights is watch):
                        shown = math.floor(position * segment.fps_num / segment.fps_den + 0.5)
                        target = self._props.get("video-target-params") or {}
                        display = target.get("max-luma") if isinstance(target, dict) else None
                        display = float(display) if isinstance(display, (int, float)) else 0.0
                        self.recorder.add_curve(shown, pq_to_nits(peak))
                        if self._guard:
                            average = params.get("avg-pq-y")
                            self._guard.anchor(shown, pq_to_nits(peak),
                                               float(average) if isinstance(average, (int, float)) else None)
                        for episode in watch.add_curve(shown, pq_to_nits(peak), display):
                            log.info("highlights clipped for %d frame%s at %s into the signal: "
                                     "frame peak %.0f nits, curve %.0f nits", episode.frames, "" if episode.frames == 1 else "s",
                                     _clock(episode.first * segment.fps_den / segment.fps_num),
                                     episode.frame_peak, episode.curve_peak)
            await asyncio.sleep(HIGHLIGHT_INTERVAL)

    async def _track_bars(self, dark: bool) -> None:
        """Takes this moment's lit box (dark: the scene is too dark to show bars) and reframes to match."""
        bars = self._bars
        if bars is None:
            return
        box = parse_bars(await self._mpv.client.get(f"vf-metadata/{BARS_LABEL}"), bars.width, bars.height)
        bars.add(box, dark)
        picture = bars.shot() if self._reframe_shots else bars.picture()
        if picture != self._picture:
            self._picture = picture
            self._notify()
        if not (self._previewing and not self._previewing.done()):  # a preview holds the whole picture on screen
            await self._set_framing(self._framing_for(self._framing))
        await self._move_subtitles()

    async def _set_framing(self, framing: Framing | None, ease: bool = True) -> None:
        """Shows the picture framed this way (None: the whole frame), easing to it unless told not to."""
        bars = self._bars
        target = self._whole_frame()
        if framing and bars:
            target = (*framing.scale(bars.width, bars.height, self._screen),
                      framing.align(bars.width, bars.height, self._screen))
        easing = self._reframing is not None and not self._reframing.done()
        if framing == self._framing and (framing is not None or self._placement == target or easing):
            return
        self._stop_reframing()
        if ease and REFRAME_SECONDS > 0:
            self._reframing = asyncio.create_task(self._ease_placement(target), name="reframe")
        else:
            await self._apply_placement(target)
        if framing:
            log.info("framing the picture: %s, stretch %.3f, centre row %.3f, squeeze %.3f", framing.crop.to_mpv(),
                     framing.stretch, framing.center, framing.squeeze)
        elif self._framing:
            log.info("showing the whole frame again")
        self._framing = framing
        await self._apply_shader_opts()
        self._notify()

    async def _ease_placement(self, target: Placement) -> None:
        """Moves the picture's size and position to target over REFRAME_SECONDS, slow at both ends."""
        start, began = self._placement, time.monotonic()
        while True:
            done = min(1.0, (time.monotonic() - began) / REFRAME_SECONDS)
            eased = done * done * (3 - 2 * done)
            step = tuple(round(a + (b - a) * eased, 4) for a, b in zip(start, target))
            if not await self._apply_placement(step) or done >= 1:
                return
            await asyncio.sleep(REFRAME_STEP)

    async def _apply_placement(self, placement: Placement) -> bool:
        """Sends the picture's size and position to mpv. Across a wider mode chosen for its rate, mpv fits
        the picture to the height and the width is stretched by as much as the mode is wider: everything
        else works as on the output size, which is what the projector squeezes it back to."""
        stretch = self._stretch()
        if placement == self._placement and stretch == self._sent_stretch:
            return True
        if not (self._mpv and self._mpv.client.connected):
            self._placement, self._sent_stretch = WHOLE_FRAME, 1.0  # a new mpv starts at full frame
            return False
        try:
            for name, value, current in zip(PLACEMENT_OPTIONS, placement, self._placement):
                if name == "video-scale-x":
                    value, current = round(value * stretch, 6), round(current * self._sent_stretch, 6)
                if value != current:
                    await self._mpv.client.set(name, value)
        except MpvError as exc:
            self._error("output", f"could not resize the picture: {exc}")
            return False
        self._placement, self._sent_stretch = placement, stretch
        await self._apply_alignment()  # pan counts in parts of the picture, so it follows its size
        await self._apply_shader_opts()
        return True

    def _stop_reframing(self) -> None:
        if self._reframing and not self._reframing.done():
            self._reframing.cancel()
        self._reframing = None

    def _forget_picture(self) -> None:
        self._bars = None
        self._picture = None
        self._highlights = None
        self._drop_guard()
        self.recorder.stop("the signal changed")
        self._cuts = None
        if self._moves_sent not in (None, subtitles.NONE):  # the new signal's text is found afresh
            self._unmoving = asyncio.create_task(self._move_subtitles(), name="subtitles back")

    def _picture_status(self) -> dict[str, Any] | None:
        """Where the picture is in the frame, once known: its shape, and whether it's cropped to fill."""
        bars, picture = self._bars, self._picture
        if bars is None or picture is None:
            return None
        framing = self._framing
        enlarged = framing is not None and (framing.crop.w < picture.w or framing.stretch > 1)
        return {"aspect": round(bars.aspect(picture), 2), "windowboxed": bars.windowboxed(picture),
                "letterboxed": bars.letterboxed(picture), "filled": framing is not None and bars.windowboxed(picture),
                "enlarged": enlarged, "fill": self._fill_windowbox, "shots": self._reframe_shots,
                "subtitles": [side for side, row in zip(("top", "bottom"), bars.subtitles()) if row is not None]}

    def _persist(self) -> None:
        """Saves presets shortly after the last change (slider drags send many)."""
        if self._save_task and not self._save_task.done():
            self._save_task.cancel()

        async def save_later() -> None:
            await asyncio.sleep(1.0)
            try:
                self.store.save()
            except OSError as exc:
                self._error("settings", f"could not save presets: {exc}")

        self._save_task = asyncio.create_task(save_later())


def _enlarge_limits(config: Config) -> Enlarge | None:
    if not config.enlarge_letterbox:
        return None
    return Enlarge(cut=config.letterbox_cut / 100, stretch=config.letterbox_stretch / 100)


def _clock(seconds: float) -> str:
    """Seconds as h:mm:ss, or m:ss under an hour."""
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60}:{rest % 60:02d}"


class _MenuBackend:
    """What the on-screen menu reads and changes, from the processor."""

    def __init__(self, processor: Processor):
        self._p = processor

    def presets(self) -> tuple[list[str], str]:
        state = self._p.store.state
        return list(state.presets), state.active

    def controls(self) -> list[Control]:
        return simple_controls(*self._p.screen)

    def values(self) -> dict[str, Value]:
        return self._p.store.values()

    def defaults(self) -> dict[str, Any]:
        names = {name for control in self.controls() for step in control.steps for name in step}
        return self._p.option_defaults(names)

    def sizes(self) -> tuple[list[str], str]:
        return list(SIZES), self._p._current_size()

    async def activate_preset(self, name: str) -> None:
        await self._p.activate_preset(name)

    async def update_settings(self, values: dict[str, Value]) -> None:
        await self._p.update_settings(values)

    async def set_size(self, name: str) -> None:
        await self._p.set_size(name)

    def alignment(self) -> dict[str, int]:
        return self._p.alignment.to_dict()

    async def set_alignment(self, name: str, value: int) -> None:
        await self._p.set_alignment(**{name: value})

    def geometry(self) -> dict[str, tuple[int, int]]:
        return dict(self._p.geometry.points)

    async def set_geometry(self, point: str, x: int, y: int) -> None:
        await self._p.set_geometry(point, x, y)

    async def reset_geometry(self) -> None:
        await self._p.set_geometry(reset=True)

    def screen_size(self) -> tuple[int, int]:
        return self._p._output_pixels()

    def light(self) -> tuple[int | None, str | None]:
        """The projector's laser Output as last heard, and why it can't be set (None: it can)."""
        projector = self._p.projector
        if not projector.adcp:
            return None, "no projector"
        if projector.error:
            return None, "not reached"
        if projector.power != "on":
            return None, "projector off" if projector.power else "—"
        return projector.light, None

    async def nudge_light(self, by: int) -> None:
        await self._p.projector.nudge(by)
        self._p._notify()


def _write_split(grabs: tuple[Path, Path], joined: Path, previous: Path) -> None:
    """Joins Freeze & split's two grabs, the one without tone mapping on the left, into `joined`."""
    curve, unmapped = (path.read_bytes() for path in grabs)
    temporary = joined.with_suffix(".tmp")
    temporary.write_bytes(join_halves(unmapped, curve))
    temporary.replace(joined)
    previous.unlink(missing_ok=True)
    for path in grabs:
        path.unlink(missing_ok=True)
