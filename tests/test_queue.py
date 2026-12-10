"""dlcap's frame queue against a display a little slower than the source, in simulated time.

Compiles tests/queue_test.cpp with the system C++ compiler; skipped when there is none.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CXX = shutil.which("g++") or shutil.which("c++")


@pytest.fixture(scope="module")
def play(tmp_path_factory):
    if CXX is None:
        pytest.skip("no C++ compiler")
    binary = tmp_path_factory.mktemp("queue") / "queue_test"
    subprocess.run([CXX, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-pthread", "-I", str(ROOT / "capture" / "src"),
                    "-o", str(binary), str(ROOT / "tests" / "queue_test.cpp")], check=True)

    def run(source_fps: float, display_hz: float, seconds: float, shot_frames: int) -> tuple[int, int, int]:
        out = subprocess.run([str(binary), str(source_fps), str(display_hz), str(seconds), str(shot_frames)],
                             check=True, capture_output=True, text=True).stdout.split()
        full, at_cut, mid_shot = (int(v) for v in out)
        return full, at_cut, mid_shot

    return run


def test_a_fast_source_without_cuts_stutters_mid_shot(play):
    # 24.000 fps into 23.976 Hz: one frame too many every 42 s, 14 in ten minutes.
    _, at_cut, mid_shot = play(24, 23.976, 600, 0)
    assert at_cut == 0
    assert 13 <= mid_shot <= 15


def test_cuts_take_the_drops_out_of_the_shots(play):
    # A cut every 3 s: the queue lets the frame before a cut go instead.
    _, at_cut, mid_shot = play(24, 23.976, 600, 72)
    assert 13 <= at_cut <= 15
    assert mid_shot <= 1  # the first overflow, which tells the queue the source is ahead


def test_long_shots_still_wait_for_a_cut(play):
    # A cut every 10 s, still more often than a drop is due.
    _, at_cut, mid_shot = play(24, 23.976, 1200, 240)
    assert at_cut >= 27 and mid_shot <= 1


def test_a_matched_source_never_drops_early(play):
    # The start-up overflows don't count as the source being ahead.
    _, at_cut, mid_shot = play(23.976, 23.976, 600, 72)
    assert at_cut == 0 and mid_shot == 0
    _, at_cut, mid_shot = play(23.976, 24, 600, 72)  # a slower source: repeats, never drops
    assert at_cut == 0 and mid_shot == 0


def test_works_at_sixty(play):
    _, at_cut, mid_shot = play(60, 59.94, 600, 150)
    assert 33 <= at_cut <= 37 and mid_shot <= 2
