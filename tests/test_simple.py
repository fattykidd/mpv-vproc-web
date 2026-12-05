"""The Simple picture controls: every step is a valid setting, 0 is the recommended start,
and each slider moves its settings the way its name says."""

import pytest

from vproc.settings import validate_values
from vproc.simple import controls


@pytest.fixture
def found():
    return {c.name: c for c in controls(screen_peak=120, screen_contrast=8700)}


def zero(control):
    return control.steps[control.zero]


def test_six_controls_with_valid_steps(found):
    assert list(found) == ["brightness", "highlights", "shadows", "punch", "colour", "adaptation"]
    for control in found.values():
        d = control.to_dict()
        assert d["minimum"] == -control.zero and d["maximum"] == len(control.steps) - 1 - control.zero
        for step in control.steps:
            assert validate_values(step) == step
        # The hover text names every setting the control moves.
        assert all(name in control.about for name in control.steps[0])


def test_zero_is_the_screen_and_the_recommended_values(found):
    assert zero(found["brightness"]) == {"target-peak": 120}
    assert zero(found["shadows"]) == {"target-contrast": 8700}
    assert zero(found["highlights"]) == {"hdr-peak-percentile": 99.995}
    assert zero(found["punch"]) == {"hdr-contrast-recovery": 0.3}
    assert zero(found["colour"]) == {"saturation": 0}
    assert zero(found["adaptation"]) == {"hdr-peak-decay-rate": 20.0, "hdr-scene-threshold-low": 1.0,
                                         "hdr-scene-threshold-high": 3.0}
    assert "120 nits" in found["brightness"].about and "8,700:1" in found["shadows"].about


def values(control, name):
    return [step[name] for step in control.steps]


def test_each_slider_moves_the_way_its_name_says(found):
    # Brighter = a lower assumed peak; deeper shadows = a lower assumed contrast (BT.1886 then
    # sends darker near-black levels).
    peaks = values(found["brightness"], "target-peak")
    assert peaks == sorted(peaks, reverse=True)
    contrasts = values(found["shadows"], "target-contrast")
    assert contrasts == sorted(contrasts, reverse=True)
    # More highlight detail = counting more of the brightest pixels.
    percentiles = values(found["highlights"], "hdr-peak-percentile")
    assert percentiles == sorted(percentiles) and percentiles[-1] == 100.0
    recovery = values(found["punch"], "hdr-contrast-recovery")
    assert recovery == sorted(recovery) and recovery[0] == 0.0
    assert values(found["colour"], "saturation") == list(range(-25, 30, 5))
    # Quicker = fewer frames of smoothing and smaller changes counted as a new scene.
    adaptation = found["adaptation"]
    for name in ("hdr-peak-decay-rate", "hdr-scene-threshold-low", "hdr-scene-threshold-high"):
        steps = values(adaptation, name)
        assert steps == sorted(steps, reverse=True), name


def test_brightness_and_shadows_stay_in_range_for_extreme_screens():
    for peak, contrast in ((10, 10), (10000, 1_000_000)):
        for control in controls(screen_peak=peak, screen_contrast=contrast):
            for step in control.steps:
                validate_values(step)
