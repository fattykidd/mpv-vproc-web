"""Runtime configuration, read once from VPROC_* environment variables."""

from __future__ import annotations

import os
import shlex
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .bars import LENSES, SCREEN_SHAPES

# Source frame rate -> display refresh rate. Rates most displays can't show
# natively (25, 30) are doubled so every frame is repeated evenly.
DEFAULT_REFRESH_MAP: dict[float, float] = {
    23.976: 23.976,
    24.0: 24.0,
    25.0: 50.0,
    29.97: 59.94,
    30.0: 60.0,
    50.0: 50.0,
    59.94: 59.94,
    60.0: 60.0,
}

OFFSET_MIN, OFFSET_MAX = -1000, 1000  # ms, the lip-sync offset's range
LLDV_PRIMARIES = ("bt2020", "p3", "bt709")
LLDV_MODES = ("auto", "yes", "no")
# The colour space the screen is set to: BT.709, BT.2020 that shows about P3, or all of BT.2020.
SCREEN_COLOURS = ("bt709", "bt2020-p3", "bt2020")


class ConfigError(ValueError):
    """An environment variable holds a value we can't use."""


def _bool(value: str, name: str) -> bool:
    v = value.strip().lower()
    if v in {"1", "true", "yes", "on"}:
        return True
    if v in {"0", "false", "no", "off", ""}:
        return False
    raise ConfigError(f"{name} must be true or false, got {value!r}")


def _lldv_mode(value: str) -> str:
    """VPROC_LLDV: auto, yes or no. true and false, from before auto, still mean yes and no."""
    v = value.strip().lower()
    if v in LLDV_MODES:
        return v
    if not v:
        return "auto"
    try:
        return "yes" if _bool(v, "VPROC_LLDV") else "no"
    except ConfigError:
        raise ConfigError(f"VPROC_LLDV must be auto, yes or no, got {value!r}") from None


def _int(value: str, name: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise ConfigError(f"{name} must be an integer, got {value!r}") from None


def _float(value: str, name: str) -> float:
    try:
        return float(value)
    except ValueError:
        raise ConfigError(f"{name} must be a number, got {value!r}") from None


def _refresh_map(value: str, name: str) -> dict[float, float]:
    """Parses "23.976=23.976,25=50,..." into a source->display rate map."""
    result: dict[float, float] = {}
    for item in filter(None, (p.strip() for p in value.split(","))):
        try:
            src, dst = item.split("=", 1)
            result[float(src)] = float(dst)
        except ValueError:
            raise ConfigError(f"{name}: expected source=display pairs, got {item!r}") from None
    return result


LOOKAHEADS = (0, 1, 2, 4)  # the look-ahead frames offered

@dataclass(frozen=True)
class Config:
    # Web/API
    host: str = "0.0.0.0"
    port: int = 8000
    api_token: str = ""

    # Paths
    data_dir: Path = Path("/data")
    run_dir: Path = Path("/run/vproc")
    web_dir: Path = Path(__file__).resolve().parent.parent / "web"

    # Capture
    dlcap_bin: str = "dlcap"
    device: str = "0"
    queue_depth: int = 2
    # Frames dlcap holds back after measuring them, so each frame's peak reaches vproc that much
    # before mpv shows it (look-ahead for tone mapping). Each one adds a frame of delay; never in game mode.
    lookahead: int = 0
    # Roll off only the brightest part of a coming frame that would clip, down to the tone curve's
    # peak (guard.py). Needs look-ahead to see them coming in time.
    highlight_guard: bool = False
    # Frames mpv may render ahead of the display. Each one adds a frame of delay (42 ms at 24 Hz);
    # fewer leave the GPU less slack. 1 is fine when rendering takes well under a frame.
    swapchain_depth: int = 2
    # The screen's measured peak (nits) and native contrast: where the Simple controls'
    # Brightness and Shadows start.
    screen_peak: float = 100.0
    screen_contrast: int = 1000
    # The colour space the screen is set to (SCREEN_COLOURS): every preset's output follows it.
    screen_colour: str = "bt709"
    # Crop a picture with black bars on all four sides, so it fills the screen.
    fill_windowbox: bool = False
    # Follow the picture's shape shot by shot instead of over 15 seconds (with fill_windowbox).
    reframe_shots: bool = False
    # Enlarge a letterboxed picture by cutting a little off its sides and stretching it a
    # little taller, each up to its limit (percent).
    enlarge_letterbox: bool = False
    letterbox_cut: float = 8.0
    letterbox_stretch: float = 5.0
    nls: str = "off"  # non-linear stretch for enlarged pictures: off, gentle or full (see nls.py)
    widen: str = "off"  # narrower pictures widened with the same shader: off, partly or fully
    # What the picture lands on (see bars.Screen): the screen's shape, and an anamorphic lens.
    screen_shape: str = "16:9"
    subtitles: str = "keep"  # subtitles in the bars: kept in view by framing, or moved into the picture
    anamorphic_lens: str = "none"

    # Output (mpv). Vulkan direct display by default; OpenGL over DRM/GBM is the alternative.
    mpv_bin: str = "mpv"
    gpu_api: str = "vulkan"
    gpu_context: str = "displayvk"
    display_mode: str = "preferred"  # "preferred", WIDTHxHEIGHT or WIDTHxHEIGHT@RATE
    vulkan_display: int = 0
    drm_device: str = ""
    drm_connector: str = ""
    drm_format: str = "xrgb8888"
    output_size: str = ""  # e.g. 3840x2160; required for refresh-rate matching
    match_refresh: bool = True
    wide_modes: bool = False  # a wider mode for a rate the output size lacks, the picture stretched across it
    refresh_map: dict[float, float] = field(default_factory=lambda: dict(DEFAULT_REFRESH_MAP))
    rgb_range: str = "full"  # how to treat RGB input: full | limited
    # Treat SDR-flagged BT.2020 input as LLDV (player-led Dolby Vision without an HDR
    # InfoFrame) mapped to lldv_peak nits: the Dolby Vision block in the source's EDID.
    # auto: unless the picture shows it's SDR after all (see Processor._check_lldv); yes: always; no: never.
    lldv: str = "auto"
    lldv_peak: float = 1000.0
    lldv_primaries: str = "bt2020"  # the gamut the player's LLDV output is in: bt2020 | p3 | bt709
    # Have the capture card's HDMI EDID offer HLG as well as SDR and HDR10. Off leaves
    # the card's own EDID untouched (which leaves HLG out).
    edid_hlg: bool = True
    # Keep an AV processor's audio delay matched to vproc's video delay (see lipsync.py).
    lipsync_urls: tuple[str, ...] = ()
    lipsync_offset: int = 0  # ms added for the display's own processing; may be negative
    lipsync_method: str = "POST"
    # On-screen info: what to show for a few seconds when it changes, and the AudioControl
    # Hyperion to follow for volume and audio format (see hyperion.py; empty: none).
    hyperion_host: str = ""
    # The projector, for its light output over Sony's ADCP (see projector.py): its address, its ADCP
    # password if it asks for one, and the laser Output (0-100) for SDR and HDR; None leaves it alone.
    projector_host: str = ""
    projector_password: str = ""
    light_sdr: int | None = None
    light_hdr: int | None = None
    light_dimming: bool = False  # dim the laser for dark HDR scenes, the tone mapping told how much (dimming.py)
    dimming_strength: str = "normal"  # gentle, normal or strong: how far and fast it dims
    # Announce vproc on the local network (mDNS, _vproc._tcp) so remotes and apps find it by name.
    announce: bool = False
    osd_volume: bool = True
    osd_audio: bool = True
    osd_video: bool = True
    osd_corner: str = "top-left"  # where On-screen info's cards go: top-left or top-right
    ddc_device: Path = Path("/dev/vproc-ddc")  # display's DDC bus, for the HDMI link watch
    mpv_log_level: str = "warn"
    mpv_extra_args: tuple[str, ...] = ()

    # Unfolded Circle Remote integration (switched on and off in the web UI)
    uc_port: int = 9095

    log_level: str = "info"

    @property
    def mpv_socket(self) -> Path:
        return self.run_dir / "mpv.sock"

    @property
    def fifo_dir(self) -> Path:
        return self.run_dir / "fifo"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        env = os.environ if env is None else env

        def get(key: str) -> str | None:
            return env.get(f"VPROC_{key}")

        kw: dict = {}
        strings = {
            "HOST": "host", "API_TOKEN": "api_token", "DLCAP_BIN": "dlcap_bin", "DEVICE": "device",
            "MPV_BIN": "mpv_bin", "GPU_API": "gpu_api", "GPU_CONTEXT": "gpu_context",
            "DRM_DEVICE": "drm_device", "DRM_CONNECTOR": "drm_connector", "DRM_FORMAT": "drm_format",
            "OUTPUT_SIZE": "output_size", "RGB_RANGE": "rgb_range",
            "MPV_LOG_LEVEL": "mpv_log_level", "LOG_LEVEL": "log_level",
            "PROJECTOR_HOST": "projector_host", "PROJECTOR_PASSWORD": "projector_password",
        }
        for key, attr in strings.items():
            if (v := get(key)) is not None:
                kw[attr] = v.strip()
        for key, attr in {"DATA_DIR": "data_dir", "RUN_DIR": "run_dir", "WEB_DIR": "web_dir"}.items():
            if (v := get(key)) is not None:
                kw[attr] = Path(v)
        # VPROC_DRM_MODE is the older name for VPROC_DISPLAY_MODE.
        if (v := get("DISPLAY_MODE") or get("DRM_MODE")) is not None:
            kw["display_mode"] = v.strip()
        integers = {"PORT": "port", "QUEUE_DEPTH": "queue_depth", "LOOKAHEAD": "lookahead",
                    "SWAPCHAIN_DEPTH": "swapchain_depth",
                    "SCREEN_CONTRAST": "screen_contrast", "VULKAN_DISPLAY": "vulkan_display", "UC_PORT": "uc_port"}
        for key, attr in integers.items():
            if (v := get(key)) is not None:
                kw[attr] = _int(v, f"VPROC_{key}")
        if (v := get("LLDV")) is not None:
            kw["lldv"] = _lldv_mode(v)
        if (v := get("EDID_HLG")) is not None:
            kw["edid_hlg"] = _bool(v, "VPROC_EDID_HLG")
        if (v := get("LLDV_PEAK")) is not None:
            kw["lldv_peak"] = _float(v, "VPROC_LLDV_PEAK")
        if (v := get("SCREEN_PEAK")) is not None:
            kw["screen_peak"] = _float(v, "VPROC_SCREEN_PEAK")
        if (v := get("LLDV_PRIMARIES")) is not None:
            kw["lldv_primaries"] = v.strip().lower()
        if (v := get("SCREEN_COLOUR")) is not None:
            kw["screen_colour"] = v.strip().lower() or "bt709"
        if (v := get("LIPSYNC_URLS")) is not None:
            kw["lipsync_urls"] = tuple(u.strip() for u in v.split(",") if u.strip())
        if (v := get("LIPSYNC_OFFSET")) is not None:
            kw["lipsync_offset"] = _int(v, "VPROC_LIPSYNC_OFFSET")
        if (v := get("LIPSYNC_METHOD")) is not None:
            kw["lipsync_method"] = v.strip().upper()
        if (v := get("ANNOUNCE")) is not None:
            kw["announce"] = _bool(v, "VPROC_ANNOUNCE")
        if (v := get("NLS")) is not None:
            kw["nls"] = v.strip().lower()
        if (v := get("WIDEN")) is not None:
            kw["widen"] = v.strip().lower()
        if (v := get("HIGHLIGHT_GUARD")) is not None:
            kw["highlight_guard"] = _bool(v, "VPROC_HIGHLIGHT_GUARD")
        if (v := get("LIGHT_DIMMING")) is not None:
            kw["light_dimming"] = _bool(v, "VPROC_LIGHT_DIMMING")
        if (v := get("DIMMING_STRENGTH")) is not None:
            kw["dimming_strength"] = v.strip().lower()
        for key, attr in {"LIGHT_SDR": "light_sdr", "LIGHT_HDR": "light_hdr"}.items():
            if (v := get(key)) is not None:
                kw[attr] = _int(v, f"VPROC_{key}") if v.strip() else None
        if (v := get("SUBTITLES")) is not None:
            kw["subtitles"] = v.strip().lower()
        if (v := get("SCREEN_SHAPE")) is not None:
            kw["screen_shape"] = v.strip().lower()
        if (v := get("ANAMORPHIC_LENS")) is not None:
            kw["anamorphic_lens"] = v.strip().lower()
        if (v := get("HYPERION_HOST")) is not None:
            kw["hyperion_host"] = v.strip()
        if (v := get("OSD_CORNER")) is not None:
            kw["osd_corner"] = v.strip().lower()
        for key, attr in {"OSD_VOLUME": "osd_volume", "OSD_AUDIO": "osd_audio", "OSD_VIDEO": "osd_video"}.items():
            if (v := get(key)) is not None:
                kw[attr] = _bool(v, f"VPROC_{key}")
        if (v := get("MATCH_REFRESH")) is not None:
            kw["match_refresh"] = _bool(v, "VPROC_MATCH_REFRESH")
        if (v := get("WIDE_MODES")) is not None:
            kw["wide_modes"] = _bool(v, "VPROC_WIDE_MODES")
        if (v := get("FILL_WINDOWBOX")) is not None:
            kw["fill_windowbox"] = _bool(v, "VPROC_FILL_WINDOWBOX")
        if (v := get("REFRAME_SHOTS")) is not None:
            kw["reframe_shots"] = _bool(v, "VPROC_REFRAME_SHOTS")
        if (v := get("ENLARGE_LETTERBOX")) is not None:
            kw["enlarge_letterbox"] = _bool(v, "VPROC_ENLARGE_LETTERBOX")
        if (v := get("LETTERBOX_CUT")) is not None:
            kw["letterbox_cut"] = _float(v, "VPROC_LETTERBOX_CUT")
        if (v := get("LETTERBOX_STRETCH")) is not None:
            kw["letterbox_stretch"] = _float(v, "VPROC_LETTERBOX_STRETCH")
        if (v := get("REFRESH_MAP")) is not None:
            kw["refresh_map"] = _refresh_map(v, "VPROC_REFRESH_MAP")
        if (v := get("MPV_EXTRA_ARGS")) is not None:
            kw["mpv_extra_args"] = tuple(shlex.split(v))

        config = cls(**kw)
        config.validate()
        return config

    def validate(self) -> None:
        if self.rgb_range not in {"full", "limited"}:
            raise ConfigError("VPROC_RGB_RANGE must be full or limited")
        if self.output_size and not _is_size(self.output_size):
            raise ConfigError("VPROC_OUTPUT_SIZE must look like 3840x2160")
        if self.gpu_context == "displayvk" and self.gpu_api != "vulkan":
            raise ConfigError("VPROC_GPU_CONTEXT=displayvk needs VPROC_GPU_API=vulkan")
        if not 100 <= self.lldv_peak <= 10000:
            raise ConfigError("VPROC_LLDV_PEAK must be between 100 and 10000 (nits)")
        if self.lldv not in LLDV_MODES:
            raise ConfigError(f"VPROC_LLDV must be one of: {', '.join(LLDV_MODES)}")
        if self.lldv_primaries not in LLDV_PRIMARIES:
            raise ConfigError(f"VPROC_LLDV_PRIMARIES must be one of: {', '.join(LLDV_PRIMARIES)}")
        if self.screen_colour not in SCREEN_COLOURS:
            raise ConfigError(f"VPROC_SCREEN_COLOUR must be one of: {', '.join(SCREEN_COLOURS)}")
        for url in self.lipsync_urls:
            if not url.startswith(("http://", "https://")) or "{delay_ms}" not in url:
                raise ConfigError(f"VPROC_LIPSYNC_URLS: {url!r} must be an http(s) URL containing {{delay_ms}}")
        if self.lipsync_method not in {"POST", "PUT", "GET"}:
            raise ConfigError("VPROC_LIPSYNC_METHOD must be POST, PUT or GET")
        if not OFFSET_MIN <= self.lipsync_offset <= OFFSET_MAX:
            raise ConfigError(f"VPROC_LIPSYNC_OFFSET must be between {OFFSET_MIN} and {OFFSET_MAX} (ms)")
        if not 1 <= self.queue_depth <= 16:
            raise ConfigError("VPROC_QUEUE_DEPTH must be between 1 and 16")
        if self.lookahead not in LOOKAHEADS:
            raise ConfigError(f"VPROC_LOOKAHEAD must be one of {', '.join(map(str, LOOKAHEADS))} (frames)")
        if not 1 <= self.swapchain_depth <= 8:
            raise ConfigError("VPROC_SWAPCHAIN_DEPTH must be between 1 and 8")
        if not 10 <= self.screen_peak <= 10000:
            raise ConfigError("VPROC_SCREEN_PEAK must be between 10 and 10000 (nits)")
        if not 0 <= self.letterbox_cut <= 25:
            raise ConfigError("VPROC_LETTERBOX_CUT must be between 0 and 25 (percent)")
        if self.nls not in ("off", "gentle", "full"):
            raise ConfigError(f"VPROC_NLS must be off, gentle or full, not {self.nls!r}")
        if self.osd_corner not in ("top-left", "top-right"):
            raise ConfigError(f"VPROC_OSD_CORNER must be top-left or top-right, not {self.osd_corner!r}")
        if self.widen not in ("off", "partly", "fully"):
            raise ConfigError(f"VPROC_WIDEN must be off, partly or fully, not {self.widen!r}")
        if self.dimming_strength not in ("gentle", "normal", "strong"):
            raise ConfigError(f"VPROC_DIMMING_STRENGTH must be gentle, normal or strong, not {self.dimming_strength!r}")
        for name, level in (("LIGHT_SDR", self.light_sdr), ("LIGHT_HDR", self.light_hdr)):
            if level is not None and not 0 <= level <= 100:
                raise ConfigError(f"VPROC_{name} must be from 0 to 100, or empty to leave the projector's own")
        if self.subtitles not in ("keep", "move"):
            raise ConfigError(f"VPROC_SUBTITLES must be keep or move, not {self.subtitles!r}")
        if self.screen_shape not in SCREEN_SHAPES:
            raise ConfigError(f"VPROC_SCREEN_SHAPE must be one of {', '.join(SCREEN_SHAPES)}, not {self.screen_shape!r}")
        if self.anamorphic_lens not in LENSES:
            raise ConfigError(f"VPROC_ANAMORPHIC_LENS must be one of {', '.join(LENSES)}, not {self.anamorphic_lens!r}")
        if not 0 <= self.letterbox_stretch <= 15:
            raise ConfigError("VPROC_LETTERBOX_STRETCH must be between 0 and 15 (percent)")
        if not 10 <= self.screen_contrast <= 1_000_000:
            raise ConfigError("VPROC_SCREEN_CONTRAST must be between 10 and 1000000")


def _is_size(value: str) -> bool:
    w, _, h = value.partition("x")
    return w.isdigit() and h.isdigit()
