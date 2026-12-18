"""The highlight guard: seeing a frame coming that would clip, and rolling off only its highlights."""

import pytest

from vproc.guard import IDENTITY, KNEE, HighlightGuard
from vproc.live import pq_to_nits
from vproc.recorder import _nits_to_pq


def frame(n: int, nits: float, avg: float = 0.2, lit: float = 1.0) -> dict:
    """dlcap's report of a frame whose brightest sample is `nits` (limited range)."""
    level = round(_nits_to_pq(nits) * 876 + 64)
    return {"n": n, "samples": 1000, "top": [level] * 64, "avg": round(avg * 10000), "lit": round(lit * 1000)}


def guard(**kw) -> HighlightGuard:
    g = HighlightGuard()
    g.configure(kw.get("decay", 20.0), kw.get("low", 1.0), kw.get("high", 3.0), 100.0, kw.get("display", 100.0))
    return g


def test_a_frame_over_the_curve_is_rolled_off_to_it_and_the_curve_stays():
    g = guard()
    assert not any(g.add(frame(n, 300)) for n in range(40))
    curve = g.curve()
    assert curve == pytest.approx(300, rel=0.02)

    flash = g.add(frame(40, 900))  # a flash in the same shot: the average hardly moves
    assert flash.on and flash.n == 40 and g.on and g.times == 1
    top, knee, peak = (pq_to_nits(flash.values[k]) for k in ("hl_top", "hl_knee", "hl_peak"))
    assert top == pytest.approx(curve, rel=0.02)  # its peak lands on the curve it was going to meet
    assert knee == pytest.approx(curve * KNEE, rel=0.02)  # and nothing under half that light is touched
    assert peak == pytest.approx(900, rel=0.02)
    assert g.curve() == pytest.approx(curve, rel=0.02)  # mpv measures it rolled off: no jump

    again = g.add(frame(41, 1300))  # each frame gets its own roll-off, in the same run
    assert again.on and pq_to_nits(again.values["hl_peak"]) == pytest.approx(1300, rel=0.02) and g.times == 1
    back = g.add(frame(42, 310))
    assert back.values == IDENTITY and not g.on
    assert g.add(frame(43, 300)) is None  # nothing to change while frames fit


def test_frames_under_the_display_peak_never_count_and_the_roll_off_lands_on_the_display():
    g = guard(display=500.0)
    for n in range(30):
        g.add(frame(n, 50))
    assert g.add(frame(30, 400)) is None  # far over the curve, but under what the display shows anyway
    flash = g.add(frame(31, 700))
    assert pq_to_nits(flash.values["hl_top"]) == pytest.approx(500, rel=0.02)


def test_a_cut_to_a_bright_shot_is_left_to_the_curve():
    g = guard()
    for n in range(30):
        g.add(frame(n, 100, avg=0.1))
    assert g.add(frame(30, 900, avg=0.5)) is None  # the average jumps: the curve resets by itself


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
    g.anchor(28, 400)  # mpv measured more than dlcap's samples do: its curve was at 400 for frame 28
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


def test_a_scene_that_stays_bright_gets_half_a_second_then_the_curve_catches_up():
    g = guard()
    for n in range(40):
        g.add(frame(n, 300))
    rolled = [g.add(frame(n, 900)) for n in range(40, 52)]
    assert all(d and d.on for d in rolled) and g.times == 1  # 12 frames: half a second at 24 fps
    back = g.add(frame(52, 900))
    assert back.values == IDENTITY and not g.on  # mpv sees the scene as it is from here
    later = [g.add(frame(n, 900)) for n in range(53, 200)]
    assert not any(later) and g.curve() == pytest.approx(900, rel=0.05)  # its curve rose; no second run
    flash = g.add(frame(200, 2500))  # once frames fit again, a new highlight is guarded as before
    assert flash and flash.on and g.times == 2
