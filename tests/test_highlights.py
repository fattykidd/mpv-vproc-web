"""The highlight check: frames brighter than the tone mapping was set for, lined up frame by frame."""

from __future__ import annotations

import math

import pytest

from vproc.highlights import MARGIN, HighlightWatch
from vproc.live import pq_to_nits

# PQ code values (10-bit, limited range) for a few brightnesses.
_M1, _M2, _C1, _C2, _C3 = 2610 / 16384, 2523 / 4096 * 128, 3424 / 4096, 2413 / 4096 * 32, 2392 / 4096 * 32


def level(nits: float) -> int:
    y = (nits / 10000) ** _M1
    return round(64 + 876 * ((_C1 + _C2 * y) / (1 + _C3 * y)) ** _M2)


def frame(n: int, nits: float, stray: float | None = None, samples: int = 100_000) -> dict:
    """dlcap's report of one frame: its brightest samples, with a few stray brighter ones on top."""
    top = [level(stray)] * 3 if stray else []
    top += [level(nits)] * (64 - len(top))
    return {"n": n, "samples": samples, "top": top}


def watch_with(peaks: list[float], curve: list[float], percentile: float = 99.995, **frames) -> HighlightWatch:
    """Frames 0.. with these peaks (nits), each shown with the curve's peak for it."""
    w = HighlightWatch(24.0)
    w.add_frames([frame(n, p, **frames) for n, p in enumerate(peaks)], percentile)
    for n, c in enumerate(curve):
        w.add_curve(n, c)
    return w


def test_levels_read_back_as_nits():
    w = HighlightWatch(24.0)
    for nits in (100, 1000, 4000):
        assert w.nits(level(nits)) == pytest.approx(nits, rel=0.01)
    assert HighlightWatch(24.0, full_range=True).nits(1023) == pytest.approx(10000)


def test_frames_the_curve_covers_dont_count():
    w = watch_with([800] * 10, [800] * 10)
    assert w.status() == {"checked": 10, "clipped": 0, "episodes": 0, "longest": 0, "rolled": 0, "recent": [],
                          "frame_peak": pytest.approx(800, rel=0.02)}


def test_a_brightening_the_curve_lags_behind_counts_once():
    # Frames 3 to 7 brighten to 1600 nits while the curve climbs from 800 behind them.
    peaks = [800] * 3 + [1600] * 5 + [800] * 2
    curve = [800] * 3 + [900, 1100, 1300, 1500, 1600, 1600, 1600]
    w = watch_with(peaks, curve)
    s = w.status()
    assert (s["clipped"], s["episodes"], s["longest"]) == (3, 1, 3)  # 1600 is within 10 % of 1500 from frame 6
    (episode,) = s["recent"]
    assert (episode["at"], episode["frames"], episode["curve_peak"]) == (round(3 / 24, 1), 3, 900)
    assert episode["frame_peak"] == pytest.approx(1600, rel=0.01)  # 10-bit PQ steps


def test_stray_pixels_beyond_the_percentile_dont_count():
    # Three samples in 100 000 at 4000 nits: past Peak percentile's 99.995 % (five samples), as in mpv.
    w = watch_with([800] * 5, [800] * 5, stray=4000)
    assert w.status()["clipped"] == 0
    # At 100 %, the brightest sample is the peak, and they do.
    w = watch_with([800] * 5, [800] * 5, percentile=100, stray=4000)
    assert w.status()["clipped"] == 5


def test_frames_wait_for_mpv_to_show_them_and_are_checked_once():
    w = HighlightWatch(24.0)
    w.add_frames([frame(n, 2000) for n in range(6)], 99.995)
    assert w.add_curve(2, 1000) == []  # frames 0 to 2 checked
    assert w.status()["checked"] == 3
    w.add_curve(2, 3000)  # the same frame again: nothing new
    assert w.status()["checked"] == 3
    ended = w.add_curve(5, 3000)  # frames 3 to 5 are covered: the run of three ended
    assert [(e.first, e.frames) for e in ended] == [(0, 3)]


def test_the_margin():
    assert watch_with([800 * MARGIN * 0.99], [800]).status()["clipped"] == 0
    assert watch_with([800 * MARGIN * 1.02], [800]).status()["clipped"] == 1
    assert math.isclose(pq_to_nits(1.0), 10000)


def test_frames_from_before_the_first_reading_are_not_checked():
    w = HighlightWatch(24.0)
    w.add_frames([frame(n, 1000) for n in range(240)], 99.995)  # ten seconds before mpv showed anything
    assert w.add_curve(239, 200) == []
    assert w.checked == round(24 * 0.25) + 1  # only the frames this reading covers
    assert w.status()["frame_peak"] == pytest.approx(1000, rel=0.02)


def test_nothing_clips_below_the_displays_own_peak():
    w = HighlightWatch(24.0)
    w.add_frames([frame(0, 90), frame(1, 300)], 99.995)
    w.add_curve(0, 20, display_peak=100)  # a dim scene: 90 nits fits on a 100-nit display
    assert w.clipped == 0
    w.add_curve(1, 20, display_peak=100)
    assert w.clipped == 1


def test_a_frame_the_guard_rolled_off_is_checked_at_the_peak_it_was_given():
    from vproc.highlights import HighlightWatch, level_nits

    watch = HighlightWatch(24.0)
    bright = next(level for level in range(64, 941) if level_nits(level) >= 900)
    watch.add_frames([{"n": n, "samples": 100, "top": [bright] * 64} for n in range(3)], 100.0)
    watch.mark_rolled(1, 300.0)  # brought down to the 300-nit curve it met
    watch.add_curve(2, 300.0)
    assert (watch.checked, watch.clipped, watch.rolled) == (3, 2, 1)  # frames 0 and 2 clipped; 1 didn't
    assert watch.status()["rolled"] == 1
