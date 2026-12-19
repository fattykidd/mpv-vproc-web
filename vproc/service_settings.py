"""vproc's own settings, changeable from the web UI.

The .env file stays the starting point. A value saved in the UI is kept in
/data/service.json and takes over from .env when vproc (re)starts; resetting it
returns to the .env value. Settings marked live (the screen and picture shape,
look-ahead and the highlight guard, lip sync, on-screen info, the projector,
announcing) take effect as soon as they are saved; the rest when vproc restarts. Settings
Docker needs before the container starts
(group ids, device paths, ports, the image version) can only live in .env, and
the UI lists them as such.

Values are stored as the same text .env would hold, and checked by building a
Config from them, so the UI and .env accept exactly the same things.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .bars import LENSES, SCREEN_SHAPES
from .config import Config, ConfigError

log = logging.getLogger("vproc.service_settings")

FILE_NAME = "service.json"


@dataclass(frozen=True)
class Field:
    key: str  # without the VPROC_ prefix
    attr: str  # Config attribute it sets
    label: str
    group: str
    help: str
    kind: str = "text"  # text | number | toggle | choice
    choices: tuple[str, ...] = ()
    placeholder: str = ""
    caution: str = ""  # shown before applying a change that can take the picture away
    live: bool = False  # takes effect when saved, without a restart


FIELDS: tuple[Field, ...] = (
    Field("OUTPUT_SIZE", "output_size", "Output size", "Display",
          "The resolution your display runs at; needed to match its refresh rate to the source.",
          placeholder="3840x2160", caution="A size the display doesn't offer can leave the screen black."),
    Field("MATCH_REFRESH", "match_refresh", "Match refresh rate", "Display",
          "Switch the display's refresh rate to suit the source (e.g. 23.976 Hz for films).", kind="toggle"),
    Field("WIDE_MODES", "wide_modes", "Wider mode for an exact rate", "Display",
          "When the display has a source's rate only in a wider mode (e.g. 24.000 Hz only at 4096x2160), use "
          "that mode and stretch the picture across it, instead of the nearest rate (23.976 Hz, a frame repeated "
          "every 42 s). For a projector that fills its panel with that mode, squeezing it back: on a Sony, "
          "Aspect › Full 2 for the 4096x2160 signal.", kind="toggle",
          caution="With the projector keeping that mode's shape instead, the picture looks 6 % too narrow."),
    Field("REFRESH_MAP", "refresh_map", "Refresh-rate map", "Display",
          "Which display rate each source rate uses, e.g. 25=50 shows 25 fps at 50 Hz.",
          placeholder="23.976=23.976,24=24,25=50,29.97=59.94,30=60,50=50,59.94=59.94,60=60"),
    Field("DISPLAY_MODE", "display_mode", "Fallback display mode", "Display",
          "Mode used when the source doesn't decide one. \"preferred\" means the output size at its highest rate.",
          placeholder="preferred", caution="A mode the display doesn't offer can leave the screen black."),
    Field("SCREEN_PEAK", "screen_peak", "Screen peak (nits)", "Display",
          "Your screen's measured peak brightness. The Simple controls' Brightness starts here.",
          kind="number", placeholder="100", live=True),
    Field("SCREEN_CONTRAST", "screen_contrast", "Screen contrast", "Display",
          "Your screen's native contrast ratio, e.g. 8700 for 8700:1. The Simple controls' Shadows starts here.",
          kind="number", placeholder="1000", live=True),
    Field("SCREEN_COLOUR", "screen_colour", "Screen colour space", "Display",
          "The colour space your screen is set to, for every preset. bt709: the usual SDR one. bt2020-p3: set "
          "to BT.2020 but showing about P3, as most projectors do; colours beyond P3 are fitted in by Gamut "
          "mapping instead of clipped. bt2020: a screen that shows all of BT.2020. Set the screen to match.",
          kind="choice", choices=("bt709", "bt2020-p3", "bt2020"), live=True,
          caution="The screen has to be set to the same colour space, or colours look washed out or oversaturated."),
    Field("FILL_WINDOWBOX", "fill_windowbox", "Fill windowboxed pictures", "Display",
          "When a picture has black bars on all four sides (a widescreen film inside a 4:3 frame), crop them so "
          "it fills the screen. Letterboxed and pillarboxed pictures are left as they are.",
          kind="toggle", live=True),
    Field("REFRAME_SHOTS", "reframe_shots", "Reframe every shot", "Display",
          "For videos whose picture changes shape from shot to shot (trailers, online videos). With Fill "
          "windowboxed pictures on, the crop follows each shot within a couple of seconds instead of 15. A "
          "bigger picture is shown at once; a smaller one waits until 1.5 seconds of frames agree on it, and in "
          "HDR only frames that aren't dark count, so a night scene can't zoom the picture in.",
          kind="toggle", live=True),
    Field("ENLARGE_LETTERBOX", "enlarge_letterbox", "Enlarge letterboxed pictures", "Display",
          "Makes a picture with bars above and below (a scope film on a 16:9 screen) bigger, by cutting a little "
          "off its sides and stretching it a little taller, each up to the limits below. A 2:1 picture fills the "
          "screen at the usual limits; a wider one gets as big as they allow and keeps thinner bars. Subtitles "
          "found in the bars are kept in view: the picture moves up or down, or is enlarged less, to fit them.",
          kind="toggle", live=True),
    Field("LETTERBOX_CUT", "letterbox_cut", "Most cut from the sides (%)", "Display",
          "The most of the picture's width that enlarging may cut off, left and right together. 0 to 25.",
          kind="number", placeholder="8", live=True),
    Field("LETTERBOX_STRETCH", "letterbox_stretch", "Most stretch (%)", "Display",
          "The most enlarging may stretch the picture taller. Past about 5 % faces start to look narrow. 0 to 15.",
          kind="number", placeholder="5", live=True),
    Field("NLS", "nls", "NLS (non-linear stretch)", "Display",
          "Squeezes in the outer left and right parts of an enlarged picture, leaving the middle as it is, so more "
          "of its width fits: the picture is then enlarged evenly, keeping its true shape, and stretched only if "
          "that isn't enough. Gentle squeezes the outer 40 % of each side to at most 80 %; Full the outer half to "
          "at most 70 %. The bars and subtitles in them are left as they are.", kind="choice", choices=("off", "gentle", "full"), live=True),
    Field("WIDEN", "widen", "Widen narrower pictures", "Display",
          "Stretches a picture about a third narrower than the screen out sideways, a little in the middle and "
          "more towards the edges, so people in the middle keep close to their true shape: a 4:3 picture (old TV, "
          "older films) on a 16:9 screen, or a 16:9 or 1.85:1 one on a scope screen. Partly: the middle 8 % "
          "wider, filling 90 % of the width; Fully: the middle 15 % wider, filling it all.", kind="choice",
          choices=("off", "partly", "fully"), live=True),
    Field("SUBTITLES", "subtitles", "Subtitles in the bars", "Display",
          "What happens to subtitles a player puts in the black bars, when the picture is enlarged or on a scope "
          "screen. Keep: the picture moves up or down, or is enlarged less, to keep them in view. Move: the picture "
          "keeps its full size, and the subtitles are moved onto the bottom of the picture (a film's signs in the "
          "top bar onto its top), with their dark outline so they stay readable.", kind="choice",
          choices=("keep", "move"), live=True),
    Field("SCREEN_SHAPE", "screen_shape", "Screen shape", "Display",
          "Your screen's shape. On a scope screen with no lens, set the projector's zoom so a scope film fills the "
          "screen: vproc then fits everything else into it, 16:9 pictures at the screen's full height with room "
          "at the sides (Widen narrower pictures can fill it). The black bars above and below fall off the screen.",
          kind="choice", choices=tuple(SCREEN_SHAPES), live=True),
    Field("ANAMORPHIC_LENS", "anamorphic_lens", "Anamorphic lens", "Display",
          "A lens in front of the projector that widens its picture, left in place for everything. vproc stretches "
          "scope films taller to fill the whole picture, and makes everything else narrower by as much as the lens "
          "widens it, so it all keeps its true shape. Set the projector to show the picture as it is, with no "
          "stretch of its own. With a lens, the screen is taken to be the lens's shape.",
          kind="choice", choices=tuple(LENSES), live=True,
          caution="Without the lens in place, pictures look squeezed; with it in place and this off, stretched."),
    Field("SWAPCHAIN_DEPTH", "swapchain_depth", "Render-ahead (frames)", "Display",
          "Frames the graphics card may prepare ahead of the display. Fewer means less delay; raise it if "
          "Dropped frames appear.", kind="number"),
    Field("VULKAN_DISPLAY", "vulkan_display", "Display number", "Display",
          "Which display to use when the graphics card has several connected (0, 1, ...).", kind="number",
          caution="Choosing another display moves the picture there."),
    Field("RGB_RANGE", "rgb_range", "RGB input range", "Input",
          "How RGB sources (PCs, consoles) are treated. Use limited if their blacks look grey.",
          kind="choice", choices=("full", "limited")),
    Field("QUEUE_DEPTH", "queue_depth", "Capture buffer (frames)", "Input",
          "Frames held between capture and display. 2 keeps latency low; more can help an overloaded system.",
          kind="number"),
    Field("LOOKAHEAD", "lookahead", "Look-ahead (frames)", "Input",
          "Frames held back after their brightest part is measured, so vproc knows each frame's peak that much "
          "before it's shown (the Output panel's Peak lead). Each frame adds a frame of delay, which the lip-sync "
          "delay follows. Never used in game mode. Changing it restarts the picture for a moment.",
          kind="choice", choices=("0", "1", "2", "4"), live=True),
    Field("HIGHLIGHT_GUARD", "highlight_guard", "Guard highlights", "Input",
          "In HDR10, when a frame is coming that's brighter than the tone curve will have caught up to, only its "
          "brightest part is rolled off to the curve's peak, so those highlights keep their detail instead of "
          "clipping; the rest of the picture, and the curve, stay as they are. For brief highlights: after half a "
          "second the curve is left to catch up with a scene that has got brighter. Needs Look-ahead 2 or more to see "
          "them coming in time; Highlights over the curve shows how often frames still clip. Never in game mode.",
          kind="toggle", live=True),
    Field("EDID_HLG", "edid_hlg", "Offer HLG to sources", "Input",
          "Have the capture card tell sources it accepts HLG, so HLG arrives as HLG. Off leaves the card's EDID as it is.",
          kind="toggle"),
    Field("LLDV", "lldv", "Recognise LLDV (Dolby Vision)", "Input",
          "Read SDR-flagged BT.2020 input as player-led Dolby Vision and tone-map it as HDR. auto does unless "
          "the picture gets brighter than LLDV can, which shows it's SDR after all; yes always; no never.",
          kind="choice", choices=("auto", "yes", "no")),
    Field("LLDV_PEAK", "lldv_peak", "LLDV peak (nits)", "Input",
          "The brightness players map Dolby Vision to: the target in your EDID's Dolby Vision block.",
          kind="number", placeholder="1000"),
    Field("LLDV_PRIMARIES", "lldv_primaries", "LLDV colour primaries", "Input",
          "The gamut players send LLDV colours in. Most use BT.2020; if LLDV colours look oversaturated, "
          "try P3.", kind="choice", choices=("bt2020", "p3", "bt709")),
    Field("LIPSYNC_URLS", "lipsync_urls", "Lip-sync URLs", "Lip sync",
          "Where to send the audio delay, comma-separated, with {delay_ms} where the number goes.",
          placeholder="http://192.168.1.20:8080/api/atlas/input/1/lipsync/{delay_ms}", live=True),
    Field("LIPSYNC_OFFSET", "lipsync_offset", "Lip-sync offset (ms)", "Lip sync",
          "Added to vproc's own delay for the display's processing. Find it with an A/V sync test video.",
          kind="number", live=True),
    Field("LIPSYNC_METHOD", "lipsync_method", "Lip-sync HTTP method", "Lip sync",
          "How the URLs are called.", kind="choice", choices=("POST", "PUT", "GET"), live=True),
    Field("OSD_VIDEO", "osd_video", "Show a new video signal", "On-screen info",
          "For a few seconds when the signal changes: its resolution, frame rate, HDR format and colours.",
          kind="toggle", live=True),
    Field("OSD_CORNER", "osd_corner", "Where the cards go", "On-screen info",
          "The top corner the video and audio cards show in. Top right keeps them clear of a player's own "
          "information in the top left.", kind="choice", choices=("top-left", "top-right"), live=True),
    Field("HYPERION_HOST", "hyperion_host", "Hyperion address", "On-screen info",
          "An AudioControl Hyperion's IP address or host name, to show its volume and audio format when they "
          "change. vproc only listens; it changes nothing on the Hyperion. Empty: none.",
          placeholder="192.168.1.20", live=True),
    Field("OSD_VOLUME", "osd_volume", "Show the volume", "On-screen info",
          "A bar at the bottom of the screen while the Hyperion's volume or mute changes.", kind="toggle", live=True),
    Field("OSD_AUDIO", "osd_audio", "Show a new audio format", "On-screen info",
          "For a few seconds when the Hyperion's audio format or mode changes, e.g. "
          "Dolby TrueHD Atmos · 48 kHz · 24-bit · Dolby Surround.", kind="toggle", live=True),
    Field("PROJECTOR_HOST", "projector_host", "Projector address", "Projector",
          "A Sony projector's IP address or host name (the XW series and others that speak ADCP, with "
          "Start ADCP Service on in its web page), so vproc can set its laser Output. If ADCP's Requires "
          "Authentication is on, put the projector's web administrator password in VPROC_PROJECTOR_PASSWORD in "
          ".env. Empty: none.", placeholder="192.168.1.30", live=True),
    Field("LIGHT_SDR", "light_sdr", "Light output for SDR", "Projector",
          "The laser's Output (0 to 100) vproc sets once an SDR signal has settled. Empty: the projector's own "
          "setting is left alone. The Picture menu's Light output row changes it until the next signal.",
          kind="number", placeholder="", live=True),
    Field("LIGHT_HDR", "light_hdr", "Light output for HDR", "Projector",
          "The same for HDR10, HLG and LLDV signals; usually higher than SDR's. Empty: left alone.",
          kind="number", placeholder="", live=True),
    Field("LIGHT_DIMMING", "light_dimming", "Dim for dark scenes", "Projector",
          "In HDR10 and LLDV, turns the laser down for dark scenes, as far as the scene's brightest part still "
          "fits, and tells the tone mapping exactly how much light is gone, so the picture looks the same with a "
          "deeper black. It works from Light output for HDR, which must be set, and from the Output curve "
          "measured on a VPL-XW5000ES: there Output 0 still gives about two thirds of the light, so blacks go "
          "up to a third deeper. Turn the projector's own Dynamic Control off.", kind="toggle", live=True),
    Field("DIMMING_STRENGTH", "dimming_strength", "Dimming strength", "Projector",
          "How far and how fast Dim for dark scenes dims. Gentle keeps half again the scene's peak in hand, so "
          "it dims least often; Normal a quarter; Strong almost none, and steps down twice as fast, so a "
          "highlight right at the top of a scene may be squeezed a little by the tone curve. The Output panel "
          "shows the scene's peak, to see why it is or isn't dimming.", kind="choice",
          choices=("gentle", "normal", "strong"), live=True),
    Field("ANNOUNCE", "announce", "Announce on the network", "Network",
          "Publish vproc on the local network (mDNS, as _vproc._tcp) so remotes and apps can find it by name, "
          "without being given its address. Off: nothing is announced.", kind="toggle", live=True),
    Field("LOG_LEVEL", "log_level", "Log level", "Logging",
          "How much vproc writes to its log.", kind="choice", choices=("debug", "info", "warning", "error")),
    Field("MPV_LOG_LEVEL", "mpv_log_level", "mpv log level", "Logging",
          "How much mpv writes to vproc's log.", kind="choice", choices=("trace", "debug", "v", "info", "warn", "error", "fatal")),
    Field("MPV_EXTRA_ARGS", "mpv_extra_args", "Extra mpv options", "Advanced",
          "Extra command-line options for mpv, for experiments.", placeholder="--option=value",
          caution="A wrong option can stop the picture from starting."),
)
BY_KEY = {f.key: f for f in FIELDS}
LIVE = tuple(f for f in FIELDS if f.live)

# Only .env can set these: Docker uses them before the container starts.
HOST_ONLY = (
    ("VIDEO_GID / RENDER_GID", "Group ids that give the container the graphics card"),
    ("DECKLINK_LIB", "Where the capture card's library is on the host"),
    ("VPROC_DDC_DEVICE", "The display's DDC bus for the HDMI link watch"),
    ("VPROC_PORT / VPROC_UC_PORT", "Network ports"),
    ("VPROC_VERSION", "Which release runs"),
    ("VPROC_API_TOKEN", "The password for this page and the API"),
    ("VPROC_PROJECTOR_PASSWORD", "The projector's web administrator password, if its ADCP asks for one"),
)


def _modern(key: str, value: str) -> str:
    """A value as it's written now: LLDV was true or false before it had auto, and those still mean yes
    and no, whether saved earlier or sent by something written for the old setting."""
    if key == "LLDV" and value.lower() in {"true", "false"}:
        return "yes" if value.lower() == "true" else "no"
    return value


def text_of(value: Any) -> str:
    """A Config value written the way .env would hold it."""
    if value is None:  # not set: left to the device's own
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:g}"
    if isinstance(value, dict):
        return ",".join(f"{k:g}={v:g}" for k, v in value.items())
    if isinstance(value, tuple):
        return ",".join(str(v) for v in value) if value and "://" in str(value[0]) else " ".join(map(str, value))
    return str(value)


class ServiceSettings:
    def __init__(self, data_dir: Path, env: Mapping[str, str] | None = None):
        self.path = data_dir / FILE_NAME
        self.env = dict(os.environ if env is None else env)
        self.saved: dict[str, str] = self._load()

    def config(self) -> tuple[Config, str | None]:
        """The Config to run with: .env plus saved values, or .env alone if those don't validate."""
        try:
            return Config.from_env(self.merged(self.saved)), None
        except ConfigError as exc:
            return Config.from_env(self.env), f"saved settings were ignored: {exc}"

    def merged(self, saved: Mapping[str, str]) -> dict[str, str]:
        return {**self.env, **{f"VPROC_{k}": v for k, v in saved.items()}}

    def update(self, changes: Mapping[str, str | None]) -> None:
        """Saves changes (None resets a setting to .env). Raises ConfigError, saving nothing, if any is invalid."""
        unknown = [k for k in changes if k not in BY_KEY]
        if unknown:
            raise ConfigError(f"not a setting that can be changed here: {', '.join(unknown)}")
        saved = dict(self.saved)
        for key, value in changes.items():
            if value is None:
                saved.pop(key, None)
                continue
            value = _modern(key, value.strip())
            field = BY_KEY[key]
            if field.kind == "choice" and value not in field.choices:
                raise ConfigError(f"{field.label} must be one of: {', '.join(field.choices)}")
            saved[key] = value
        Config.from_env(self.merged(saved))  # raises ConfigError with the reason
        self.saved = saved
        self._save()

    def describe(self, running: Config) -> dict[str, Any]:
        """Everything the settings page shows."""
        defaults = Config()
        fields = []
        for f in FIELDS:
            env_value = self.env.get(f"VPROC_{f.key}")
            saved = self.saved.get(f.key)
            fields.append({
                "key": f.key, "label": f.label, "group": f.group, "help": f.help, "kind": f.kind,
                "choices": list(f.choices), "placeholder": f.placeholder, "caution": f.caution, "live": f.live,
                "value": saved if saved is not None else env_value if env_value is not None else text_of(getattr(defaults, f.attr)),
                "source": "saved" if saved is not None else "env" if env_value is not None else "default",
                "env_value": env_value,
                "running": text_of(getattr(running, f.attr)),
            })
        pending = self._effective(running) != self._effective(self.config()[0])
        return {"fields": fields, "restart_needed": pending,
                "host_only": [{"name": n, "help": h} for n, h in HOST_ONLY]}

    @staticmethod
    def _effective(config: Config) -> dict[str, str]:
        """The values that need a restart to change."""
        return {f.key: text_of(getattr(config, f.attr)) for f in FIELDS if not f.live}

    def _load(self) -> dict[str, str]:
        try:
            data = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            log.error("could not read %s (%s); using .env only", self.path, exc)
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: _modern(k, str(v)) for k, v in data.items()
                if k in BY_KEY and isinstance(v, (str, int, float, bool))}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.saved, indent=2, sort_keys=True))
        os.replace(tmp, self.path)
