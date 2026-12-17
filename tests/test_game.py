"""Game mode: what it lays over the preset, and that it's remembered."""

import json

import pytest

from vproc.game import (
    AS_IT_COMES,
    CHANGES,
    LASER_ALONE,
    NO_OWN_SHADERS,
    RENDER_AHEAD,
    GameMode,
)
from vproc.settings import validate_values


def test_off_changes_nothing(tmp_path):
    game = GameMode(tmp_path / "game.json")
    assert not game.on and game.overrides() == {}
    assert game.swapchain_depth(2) == 2


def test_on_lays_the_chosen_changes_over_the_preset(tmp_path):
    game = GameMode(tmp_path / "game.json")
    game.update(on=True)
    overrides = game.overrides()
    assert overrides["glsl-shaders"] == "off" and overrides["deband"] is False
    assert overrides["hdr-peak-decay-rate"] == 5.0
    assert validate_values(overrides) == overrides  # every override is a valid setting
    assert game.swapchain_depth(2) == 1 and game.swapchain_depth(1) == 1

    game.update(changes={"no_deband": False, RENDER_AHEAD: False})
    assert "deband" not in game.overrides()
    assert game.swapchain_depth(2) == 2


def test_remembered_and_validated(tmp_path):
    path = tmp_path / "game.json"
    GameMode(path).update(on=True, changes={"quick_adaptation": False})
    again = GameMode(path)
    assert again.on and not again.enabled["quick_adaptation"]
    assert [c["key"] for c in again.to_dict()["changes"]] == [c.key for c in CHANGES]
    with pytest.raises(ValueError, match="unknown"):
        again.update(changes={"turbo": True})

    path.write_text("not json")
    assert not GameMode(path).on  # a damaged file starts game mode off
    path.write_text(json.dumps({"on": True, "changes": {"turbo": True}}))
    assert GameMode(path).on


def test_the_passthrough_changes_start_as_chosen_and_say_what_the_processor_skips(tmp_path):
    game = GameMode(tmp_path / "game.json")
    assert game.enabled[AS_IT_COMES] and game.enabled[NO_OWN_SHADERS] and game.enabled[LASER_ALONE]
    assert not game.enabled["fastest_scaling"] and not game.enabled["fixed_tone_mapping"]  # left to choose
    assert not game.skips(AS_IT_COMES)  # only while game mode is on
    game.update(on=True)
    assert game.skips(AS_IT_COMES) and game.skips(LASER_ALONE)
    assert "hdr-compute-peak" not in game.overrides() and game.overrides()["scale"] == "spline36"

    game.update(changes={"fastest_scaling": True, "fixed_tone_mapping": True, LASER_ALONE: False})
    overrides = game.overrides()
    assert overrides["scale"] == overrides["cscale"] == overrides["dscale"] == "bilinear"  # over Lighter scaling
    assert overrides["hdr-compute-peak"] == "no"
    assert validate_values(overrides) == overrides
    assert not game.skips(LASER_ALONE)
