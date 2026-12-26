"""What the remote sees: entity definitions and how vproc's status maps onto them.

Everything here is plain data, so it can be tested without a remote.
"""

from __future__ import annotations

from typing import Any

from ..inputs import spec_for

# Entity identifiers. Keep them stable: the remote stores them in its activities.
PRESET = "preset"
INPUT = "input_signal"
OUTPUT = "output_mode"
AUTO_SWITCH = "auto_preset"
SHOW_INFO = "show_info"
STATS = "stats_overlay"
RESTART_OUTPUT = "restart_output"
CAPTURE_INPUT = "capture_input"
DROPPED = "dropped_frames"
LATENCY = "processing_latency"
LIPSYNC = "lipsync_offset"
LIPSYNC_UP = "lipsync_offset_up"
LIPSYNC_DOWN = "lipsync_offset_down"
GAME_MODE = "game_mode"
GAME_STATUS = "game_mode_status"
GAME_SETTING = "game_mode_setting"
DIMMING = "dimming_setting"
COMPARE_LIVE = "compare_live"
COMPARE_SPLIT = "compare_split"
PATTERN = "test_pattern"
PICTURE_SIZE = "picture_size"
MENU = "osd_menu"

PATTERN_OFF = "Off"

LIPSYNC_STEP = 10  # ms per button press
GAME_SETTINGS: dict[str, str] = {"Off": "off", "On": "on", "Auto": "auto"}  # the select's options: the mode each sets
# Dim for dark scenes: off, or on at a strength. The select's options, and the strength each sets (None: off).
DIMMING_SETTINGS: dict[str, str | None] = {"Off": None, "Gentle": "gentle", "Normal": "normal", "Strong": "strong"}

NAMES: dict[str, str] = {
    PRESET: "Picture preset",
    INPUT: "Input signal",
    OUTPUT: "Output mode",
    AUTO_SWITCH: "Auto preset by signal",
    SHOW_INFO: "Show signal info",
    STATS: "Stats overlay",
    RESTART_OUTPUT: "Restart video output",
    CAPTURE_INPUT: "Capture input",
    DROPPED: "Dropped frames",
    LATENCY: "Processing latency",
    LIPSYNC: "Lip-sync offset",
    LIPSYNC_UP: f"Lip-sync offset +{LIPSYNC_STEP} ms",
    LIPSYNC_DOWN: f"Lip-sync offset −{LIPSYNC_STEP} ms",
    GAME_MODE: "Game mode",
    GAME_STATUS: "Game mode status",
    GAME_SETTING: "Game mode setting",
    DIMMING: "Dimming",
    COMPARE_LIVE: "Compare live",
    COMPARE_SPLIT: "Freeze & split",
    PATTERN: "Test pattern",
    PICTURE_SIZE: "Picture size",
    MENU: "Picture menu",
}

# The on-screen menu's keys: the remote's simple commands, and the key vproc's API takes for each.
MENU_KEYS: dict[str, str] = {
    "MENU": "menu", "UP": "up", "DOWN": "down", "LEFT": "left", "RIGHT": "right", "OK": "ok", "BACK": "back",
}


def menu_page() -> dict[str, Any]:
    """The menu's page on the remote's screen: Menu at the top, arrows round OK, Back under."""
    def item(kind: str, x: int, y: int, command: str, w: int = 1, text: str = "", icon: str = "") -> dict[str, Any]:
        found: dict[str, Any] = {"type": kind, "location": {"x": x, "y": y}, "size": {"width": w, "height": 1},
                                 "command": {"cmd_id": command}}
        if text:
            found["text"] = text
        if icon:
            found["icon"] = icon
        return found

    return {
        "page_id": "picture_menu",
        "name": "Picture menu",
        "grid": {"width": 4, "height": 6},
        "items": [
            item("text", 0, 0, "MENU", w=4, text="Picture menu"),
            item("icon", 1, 2, "UP", w=2, icon="uc:up-arrow-bold"),
            item("icon", 0, 3, "LEFT", icon="uc:left-arrow"),
            item("text", 1, 3, "OK", w=2, text="OK"),
            item("icon", 3, 3, "RIGHT", icon="uc:right-arrow"),
            item("icon", 1, 4, "DOWN", w=2, icon="uc:down-arrow-bold"),
            item("text", 0, 5, "BACK", w=4, text="Back"),
        ],
    }


def menu_buttons() -> list[dict[str, Any]]:
    """The physical buttons, for an activity that gives them to the menu."""
    pairs = {"MENU": "MENU", "DPAD_UP": "UP", "DPAD_DOWN": "DOWN", "DPAD_LEFT": "LEFT", "DPAD_RIGHT": "RIGHT",
             "DPAD_MIDDLE": "OK", "BACK": "BACK"}
    return [{"button": button, "short_press": {"cmd_id": "send_cmd", "params": {"command": command}}}
            for button, command in pairs.items()]

# Attribute keys and state values, as the Integration API spells them.
STATE, VALUE, OPTIONS, CURRENT_OPTION = "state", "value", "options", "current_option"
ON, OFF, UNAVAILABLE = "ON", "OFF", "UNAVAILABLE"


def input_text(status: dict[str, Any]) -> str:
    signal = status.get("signal") or {}
    if signal.get("label"):
        picture = (status.get("output") or {}).get("picture")
        return signal["label"] + (f" · picture {picture['aspect']:.2f}:1" if picture else "")
    if signal.get("present") is False:
        return "No signal"
    return "Waiting for input"


def capture_inputs(status: dict[str, Any]) -> list[dict[str, Any]]:
    """The card's inputs that can capture, as dlcap lists them."""
    devices = (status.get("capture") or {}).get("devices") or []
    return [d for d in devices if d.get("can_capture", True) and d.get("name")]


def current_input(status: dict[str, Any]) -> str:
    """Name of the input in use: the open one, or else the one asked for (it may be missing)."""
    capture = status.get("capture") or {}
    inputs = capture_inputs(status)
    open_index = (capture.get("device") or {}).get("index")
    selected = capture.get("selected")
    for device in inputs:
        if device.get("index") == open_index:
            return device["name"]
    for device in inputs:
        if selected in (spec_for(device), str(device.get("index"))):
            return device["name"]
    return ""


def input_selector(status: dict[str, Any], name: str) -> str | None:
    """The selector vproc's API takes for the input with this name."""
    for device in capture_inputs(status):
        if device["name"] == name:
            return spec_for(device)
    return None


def pattern_labels(status: dict[str, Any]) -> list[str]:
    return [p["label"] for p in (status.get("pattern") or {}).get("available", [])]


def current_pattern(status: dict[str, Any]) -> str:
    pattern = status.get("pattern") or {}
    for p in pattern.get("available", []):
        if p["name"] == pattern.get("active"):
            return p["label"]
    return PATTERN_OFF


def pattern_name(status: dict[str, Any], label: str) -> str | None:
    """The API name for a pattern label; None for Off."""
    for p in (status.get("pattern") or {}).get("available", []):
        if p["label"] == label:
            return p["name"]
    return None


def frames_text(status: dict[str, Any]) -> str:
    """Frames lost where they would show: dropped by mpv, skipped during playback, missed by the card.

    Frames skipped while the output was starting up are left out; nothing was on screen.
    """
    output = status.get("output") or {}
    capture = status.get("capture") or {}
    dropped = (output.get("dropped_frames") or 0) + (output.get("decoder_dropped_frames") or 0)
    skipped = (capture.get("skipped") or {}).get("playback") or 0
    missed = capture.get("missed") or 0
    return f"{dropped} dropped · {skipped} skipped · {missed} missed"


def game_text(status: dict[str, Any]) -> str:
    """Game mode as it is, and with Auto, why: "Auto · on · HDMI 3 · PS5"."""
    game = status.get("game") or {}
    mode = game.get("mode") or ("on" if game.get("on") else "off")
    if mode != "auto":
        return "On" if mode == "on" else "Off"
    auto = game.get("auto") or {}
    now = "on" if game.get("on") else "off"
    if not auto.get("hyperion"):
        return "Auto · no Hyperion set"
    if not auto.get("reachable"):
        return f"Auto · {now} · Hyperion out of reach"
    return f"Auto · on · {auto.get('input_name') or 'game input'}" if game.get("on") else "Auto · off"


def game_setting(status: dict[str, Any]) -> str:
    """The select's option for game mode's mode."""
    mode = (status.get("game") or {}).get("mode", "")
    return next((label for label, value in GAME_SETTINGS.items() if value == mode), "")


def dimming_setting(status: dict[str, Any]) -> str:
    """The select's option for Dim for dark scenes: Off, or its strength. Empty without a projector set."""
    dimming = (status.get("projector") or {}).get("dimming")
    if not dimming:
        return ""
    if not dimming.get("enabled"):
        return "Off"
    strength = dimming.get("strength")  # missing from an older vproc: on, at a strength it doesn't say
    return next((label for label, value in DIMMING_SETTINGS.items() if value and value == strength), "")


def dimming_changes(label: str) -> dict[str, str] | None:
    """The saved settings an option of the select changes, or None for one that isn't an option."""
    if label not in DIMMING_SETTINGS:
        return None
    strength = DIMMING_SETTINGS[label]
    return {"LIGHT_DIMMING": "false"} if strength is None else {"LIGHT_DIMMING": "true", "DIMMING_STRENGTH": strength}


def latency_text(status: dict[str, Any]) -> str:
    latency = (status.get("output") or {}).get("latency_ms")
    return f"≈ {latency} ms" if latency is not None else "Not playing"


def lipsync_text(status: dict[str, Any]) -> str:
    """The offset, and the audio delay last sent with it: "+325 ms · audio 430 ms"."""
    lipsync = status.get("lipsync") or {}
    offset = lipsync.get("offset_ms") or 0
    if not lipsync.get("enabled"):
        return f"{offset:+d} ms · not sending"
    delay = lipsync.get("delay_ms")
    return f"{offset:+d} ms · audio {delay} ms" if delay is not None else f"{offset:+d} ms"


def output_text(status: dict[str, Any]) -> str:
    output = status.get("output") or {}
    if not output.get("running"):
        return "Not running"
    mode = output.get("display_mode")
    refresh = output.get("display_fps")
    if mode and mode != "preferred":
        return mode.replace("@", " @ ") + " Hz"
    if refresh:
        return f"Display default @ {refresh:g} Hz"
    return "Display default"


def attributes_for(status: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Entity attributes for a vproc status snapshot (None = vproc unreachable)."""
    if status is None:  # every entity with a state, unavailable: the same ones as below, so none is missed
        return {key: {STATE: UNAVAILABLE} for key in attributes_for({})}
    presets = status.get("presets") or {}
    size = status.get("size") or {}
    return {
        PRESET: {
            STATE: ON,
            OPTIONS: list((presets.get("presets") or {}).keys()),
            CURRENT_OPTION: presets.get("active", ""),
        },
        INPUT: {STATE: ON, VALUE: input_text(status)},
        OUTPUT: {STATE: ON, VALUE: output_text(status)},
        AUTO_SWITCH: {STATE: ON if presets.get("auto_switch") else OFF},
        CAPTURE_INPUT: {
            STATE: ON,
            OPTIONS: [d["name"] for d in capture_inputs(status)],
            CURRENT_OPTION: current_input(status),
        },
        DROPPED: {STATE: ON, VALUE: frames_text(status)},
        LATENCY: {STATE: ON, VALUE: latency_text(status)},
        LIPSYNC: {STATE: ON, VALUE: lipsync_text(status)},
        GAME_MODE: {STATE: ON if (status.get("game") or {}).get("on") else OFF},
        GAME_STATUS: {STATE: ON, VALUE: game_text(status)},
        GAME_SETTING: {STATE: ON, OPTIONS: list(GAME_SETTINGS), CURRENT_OPTION: game_setting(status)},
        DIMMING: {STATE: ON, OPTIONS: list(DIMMING_SETTINGS), CURRENT_OPTION: dimming_setting(status)},
        PATTERN: {STATE: ON, OPTIONS: [PATTERN_OFF, *pattern_labels(status)], CURRENT_OPTION: current_pattern(status)},
        PICTURE_SIZE: {STATE: ON, OPTIONS: list(size.get("options") or []), CURRENT_OPTION: size.get("current", "")},
        MENU: {STATE: ON},
    }


def changed(previous: dict[str, Any] | None, current: dict[str, Any]) -> dict[str, Any]:
    """The attributes in `current` that differ from `previous`."""
    if previous is None:
        return dict(current)
    return {k: v for k, v in current.items() if previous.get(k) != v}


def step_option(options: list[str], current: str, command: str) -> str | None:
    """Resolves select_next/previous/first/last to an option name."""
    if not options:
        return None
    if command == "select_first":
        return options[0]
    if command == "select_last":
        return options[-1]
    index = options.index(current) if current in options else -1
    if command == "select_next":
        return options[(index + 1) % len(options)]
    if command == "select_previous":
        return options[(index - 1) % len(options)]
    return None
