"""How vproc's status maps onto the remote's entities (no ucapi needed)."""

from vproc.ucremote import entities as e

STATUS = {
    "signal": {"present": True, "label": "2160p23.976 · HDR10 · BT.2020 · 4:2:2 10-bit"},
    "output": {"running": True, "display_mode": "3840x2160@23.976", "display_fps": 23.976,
               "dropped_frames": 2, "decoder_dropped_frames": 0, "latency_ms": 125},
    "presets": {"presets": {"SDR": {}, "HDR to SDR": {}, "Night": {}}, "active": "HDR to SDR", "auto_switch": True},
    "capture": {
        "devices": [{"index": n - 1, "name": f"DeckLink Quad HDMI Recorder ({n})", "persistent_id": 3255474415 + n,
                     "can_capture": True} for n in range(1, 5)],
        "device": {"index": 0, "name": "DeckLink Quad HDMI Recorder (1)"},
        "selected": "id:3255474416",
        "stats": {"captured": 1000, "written": 997, "dropped_queue": 3, "dropped_no_reader": 110, "queue": 1},
        "skipped": {"startup": 110, "playback": 3},
        "missed": 1,
    },
}


def test_attributes_for_status():
    attrs = e.attributes_for(STATUS)
    assert attrs[e.PRESET] == {"state": "ON", "options": ["SDR", "HDR to SDR", "Night"], "current_option": "HDR to SDR"}
    assert attrs[e.INPUT]["value"].startswith("2160p23.976 · HDR10")
    assert attrs[e.OUTPUT]["value"] == "3840x2160 @ 23.976 Hz"
    assert attrs[e.AUTO_SWITCH] == {"state": "ON"}
    assert attrs[e.GAME_MODE] == {"state": "OFF"}
    framed = {**STATUS, "output": {**STATUS["output"], "picture": {"aspect": 2.39}}}
    assert e.attributes_for(framed)[e.INPUT]["value"].endswith("· picture 2.39:1")
    assert e.attributes_for({**STATUS, "game": {"on": True}})[e.GAME_MODE] == {"state": "ON"}


def test_attributes_when_idle_or_unreachable():
    idle = {"signal": {"present": False}, "output": {"running": True, "display_mode": "preferred", "display_fps": 60.0},
            "presets": {"presets": {"SDR": {}}, "active": "SDR", "auto_switch": False}}
    attrs = e.attributes_for(idle)
    assert attrs[e.INPUT]["value"] == "No signal"
    assert attrs[e.OUTPUT]["value"] == "Display default @ 60 Hz"
    assert attrs[e.AUTO_SWITCH]["state"] == "OFF"
    assert all(a == {"state": "UNAVAILABLE"} for a in e.attributes_for(None).values())
    # Every entity the driver builds with a state has a starting value, or the driver can't start.
    assert set(e.attributes_for(None)) == set(e.attributes_for(STATUS)) >= {e.GAME_STATUS, e.GAME_SETTING, e.DIMMING}


def test_changed_and_stepping():
    assert e.changed(None, {"a": 1}) == {"a": 1}
    assert e.changed({"a": 1, "b": 2}, {"a": 1, "b": 3}) == {"b": 3}
    opts = ["SDR", "HDR to SDR", "Night"]
    assert e.step_option(opts, "Night", "select_next") == "SDR"
    assert e.step_option(opts, "SDR", "select_previous") == "Night"
    assert e.step_option(opts, "?", "select_first") == "SDR"
    assert e.step_option(opts, "SDR", "select_last") == "Night"
    assert e.step_option([], "SDR", "select_next") is None
    # Stepping goes round at either end, so one button can cycle through all the picture sizes.
    sizes = ["Off", "Small", "Medium", "Large", "Fill"]
    assert e.step_option(sizes, "Fill", "select_next") == "Off"
    assert e.step_option(sizes, "Off", "select_previous") == "Fill"


def test_capture_input_selector():
    attrs = e.attributes_for(STATUS)[e.CAPTURE_INPUT]
    assert attrs["options"] == [f"DeckLink Quad HDMI Recorder ({n})" for n in range(1, 5)]
    assert attrs["current_option"] == "DeckLink Quad HDMI Recorder (1)"
    assert e.input_selector(STATUS, "DeckLink Quad HDMI Recorder (3)") == "id:3255474418"
    assert e.input_selector(STATUS, "Nope") is None

    # The chosen input is missing (not open): still shown as the current one.
    missing = {**STATUS, "capture": {**STATUS["capture"], "device": None, "selected": "id:3255474419"}}
    assert e.attributes_for(missing)[e.CAPTURE_INPUT]["current_option"] == "DeckLink Quad HDMI Recorder (4)"

    # No card information yet: an empty selector, not an error.
    assert e.attributes_for({})[e.CAPTURE_INPUT] == {"state": "ON", "options": [], "current_option": ""}


def test_frame_and_latency_sensors():
    attrs = e.attributes_for(STATUS)
    # Start-up skips (110 here) are left out: nothing was on screen yet.
    assert attrs[e.DROPPED] == {"state": "ON", "value": "2 dropped · 3 skipped · 1 missed"}
    assert attrs[e.LATENCY] == {"state": "ON", "value": "≈ 125 ms"}
    idle = e.attributes_for({"output": {"running": True, "latency_ms": None}})
    assert idle[e.DROPPED]["value"] == "0 dropped · 0 skipped · 0 missed"
    assert idle[e.LATENCY]["value"] == "Not playing"


def test_lipsync_sensor():
    on = {"lipsync": {"enabled": True, "delay_ms": 430, "offset_ms": 325}}
    assert e.attributes_for(on)[e.LIPSYNC] == {"state": "ON", "value": "+325 ms · audio 430 ms"}
    assert e.lipsync_text({"lipsync": {"enabled": True, "delay_ms": None, "offset_ms": -20}}) == "-20 ms"
    assert e.lipsync_text({"lipsync": {"enabled": False, "offset_ms": 0}}) == "+0 ms · not sending"
    assert e.lipsync_text({}) == "+0 ms · not sending"


def test_game_mode_status_and_setting():
    def attrs(game):
        a = e.attributes_for({**STATUS, "game": game})
        return a[e.GAME_STATUS]["value"], a[e.GAME_SETTING]["current_option"], a[e.GAME_MODE]["state"]

    hyperion = {"hyperion": True, "reachable": True, "input_name": "HDMI 3 · PS5"}
    assert attrs({"mode": "off", "on": False}) == ("Off", "Off", "OFF")
    assert attrs({"mode": "on", "on": True}) == ("On", "On", "ON")
    assert attrs({"mode": "auto", "on": True, "auto": hyperion}) == ("Auto · on · HDMI 3 · PS5", "Auto", "ON")
    assert attrs({"mode": "auto", "on": False, "auto": hyperion})[0] == "Auto · off"
    assert attrs({"mode": "auto", "on": True, "auto": {**hyperion, "reachable": False}})[0] == \
        "Auto · on · Hyperion out of reach"
    assert attrs({"mode": "auto", "on": False, "auto": {"hyperion": False}})[0] == "Auto · no Hyperion set"
    assert attrs({"on": True})[:2] == ("On", "")  # an older vproc, with only the switch
    assert e.attributes_for(STATUS)[e.GAME_SETTING]["options"] == ["Off", "On", "Auto"]


def test_dimming_setting():
    def current(dimming):
        return e.attributes_for({**STATUS, "projector": {"dimming": dimming}})[e.DIMMING]["current_option"]

    assert current({"enabled": False, "strength": "strong"}) == "Off"
    assert current({"enabled": True, "strength": "gentle"}) == "Gentle"
    assert current({"enabled": True}) == ""  # an older vproc, which doesn't say its strength
    assert e.attributes_for({**STATUS, "projector": None})[e.DIMMING]["current_option"] == ""  # no projector
    assert e.attributes_for(STATUS)[e.DIMMING]["options"] == ["Off", "Gentle", "Normal", "Strong"]
    assert e.dimming_changes("Off") == {"LIGHT_DIMMING": "false"}
    assert e.dimming_changes("Strong") == {"LIGHT_DIMMING": "true", "DIMMING_STRENGTH": "strong"}
    assert e.dimming_changes("Max") is None
