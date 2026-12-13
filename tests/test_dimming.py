"""Dimming for dark scenes: the measured light curve, and the Output and display peak a scene gets."""

import pytest

from vproc import dimming
from vproc.dimming import DOWN_STEP, LIGHT_CURVE, STRENGTHS, Dimming, light


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def test_the_light_curve_is_the_measured_one_joined_by_straight_lines():
    for output, share in LIGHT_CURVE:
        assert light(output) == pytest.approx(share)
    assert light(12.5) == pytest.approx((0.677 + 0.757) / 2)
    assert light(-10) == light(0) and light(150) == light(100)


def test_a_bright_scene_keeps_full_light_and_a_dark_one_dims_as_far_as_it_fits():
    clock = Clock()
    d = Dimming(clock)
    assert d.wanted(100, 100.0) == 100  # nothing seen yet
    d.add_peak(90.0)
    assert d.wanted(100, 100.0) == 100  # near the screen's peak: full light
    clock.now += dimming.SCENE + 0.1
    d.add_peak(5.0)  # a dark scene
    assert d.wanted(100, 100.0) == 0  # as far down as the projector goes
    d.add_peak(55.0)  # needs 55 × 1.25 = 68.75 % of the light (Normal)
    wanted = d.wanted(100, 100.0)
    assert light(wanted) >= 0.6875 and light(wanted - DOWN_STEP) < 0.6875
    assert d.wanted(75, 100.0) <= 75  # never above the Output the screen's peak was set at


def test_the_laser_goes_up_at_once_and_down_a_step_at_a_time():
    d = Dimming()
    assert d.next_output(40, 100) == 100
    assert d.next_output(100, 0) == 100 - DOWN_STEP
    assert d.next_output(3, 0) == 0
    d.set_strength("strong")
    assert d.next_output(100, 0) == 100 - STRENGTHS["strong"][1]


def test_stronger_dims_further_for_the_same_scene():
    clock = Clock()
    outputs = []
    for strength in ("gentle", "normal", "strong"):
        d = Dimming(clock, strength)
        d.add_peak(60.0)
        outputs.append(d.wanted(100, 100.0))
    assert outputs[0] > outputs[1] > outputs[2]


def test_the_display_peak_falls_with_the_light():
    assert Dimming.peak_share(100, 100) == 1.0
    assert Dimming.peak_share(0, 100) == pytest.approx(0.677)
    assert Dimming.peak_share(50, 75) == pytest.approx(0.842 / 0.936)
