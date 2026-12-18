"""The highlight guard: seeing a frame coming that would clip, and stepping back once it fits."""

import pytest

from vproc.guard import HighlightGuard
from vproc.recorder import _nits_to_pq


def frame(n: int, nits: float, avg: float = 0.2, lit: float = 1.0) -> dict:
    """dlcap's report of a frame whose brightest sample is `nits` (limited range)."""
    level = round(_nits_to_pq(nits) * 876 + 64)
    return {"n": n, "samples": 1000, "top": [level] * 64, "avg": round(avg * 10000), "lit": round(lit * 1000)}


def guard(**kw) -> HighlightGuard:
    g = HighlightGuard()
    g.configure(kw.get("decay", 20.0), kw.get("low", 1.0), kw.get("high", 3.0), 100.0, kw.get("display", 100.0))
    return g


def test_a_frame_brighter_than_the_curve_turns_it_on_and_it_steps_back_once_frames_fit():
    g = guard()
    decisions = [g.add(frame(n, 300)) for n in range(40)]
    assert not any(decisions) and g.curve() == pytest.approx(300, rel=0.02)
    on = g.add(frame(40, 900))  # a flash in the same shot: the average hardly moves
    assert on and on.on and on.n == 40 and g.on and g.times == 1
    assert g.curve() == pytest.approx(900, rel=0.02)  # the curve meets it
    assert g.add(frame(41, 1300)) is None  # still on while frames keep climbing past the margin
    off = g.add(frame(42, 320))  # under what the preset's curve would be from here
    assert off and not off.on and off.n == 42 and not g.on
    assert 1100 < g.curve() < 1300  # easing down from the flash, as after any bright scene


def test_frames_under_the_display_peak_never_count():
    g = guard(display=500.0)
    for n in range(30):
        g.add(frame(n, 50))
    assert g.add(frame(30, 400)) is None  # far over the curve, but under what the display shows anyway
    assert g.add(frame(31, 700)).on


def test_the_first_frame_and_a_gap_start_the_model_afresh():
    g = guard()
    assert g.add(frame(0, 900)) is None  # nothing before it to clip against
    for n in range(1, 10):
        g.add(frame(n, 200))
    assert g.add(frame(20, 900)) is None  # frames 10 to 19 never came: no curve to compare with


def test_mpvs_own_curve_corrects_the_model():
    g = guard()
    for n in range(30):
        g.add(frame(n, 300))
    # mpv measured more than dlcap's samples do: its curve was at 400 for frame 28.
    g.anchor(28, 400)
    assert g.curve() == pytest.approx(400, rel=0.03)
    assert g.add(frame(30, 420)) is None  # within the margin of mpv's real curve
    g.anchor(999, 50)  # a frame it no longer holds: nothing changes
    assert g.curve() == pytest.approx(400, rel=0.05)


def test_reset_forgets_everything_but_the_count():
    g = guard()
    for n in range(20):
        g.add(frame(n, 200))
    g.add(frame(20, 900))
    g.reset()
    assert not g.on and g.curve() is None and g.times == 1
