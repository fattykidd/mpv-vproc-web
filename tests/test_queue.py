"""dlcap's frame queue against a display a little slower or faster than the source, in simulated time.

Compiles tests/queue_test.cpp with the system C++ compiler; skipped when there is none.
Each run is an hour of playback. A stutter is a frame dropped mid-shot or a repeated frame.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CXX = shutil.which("g++") or shutil.which("c++")
HOUR = 3600


@pytest.fixture(scope="module")
def play(tmp_path_factory):
    if CXX is None:
        pytest.skip("no C++ compiler")
    binary = tmp_path_factory.mktemp("queue") / "queue_test"
    subprocess.run([CXX, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-pthread",
                    "-I", str(ROOT / "capture" / "src"), "-o", str(binary), str(ROOT / "tests" / "queue_test.cpp")],
                   check=True)

    def run(source_fps: float, display_hz: float, mean_shot: float, hiccup_every: float = 0,
            segment_every: float = 0, later_fps: float | None = None) -> dict[str, int]:
        later = source_fps if later_fps is None else later_fps
        args = [str(binary), str(source_fps), str(display_hz), str(HOUR), str(mean_shot), str(hiccup_every),
                str(segment_every), str(later)]
        out = subprocess.run(args, check=True, capture_output=True, text=True).stdout.split()
        return dict(zip(("overflows", "at_cuts", "mid_shot", "repeats"), (int(v) for v in out)))

    return run


def test_a_fast_source_without_cuts_stutters_mid_shot(play):
    # 24.000 fps into 23.976 Hz: one frame too many every 42 s, 86 an hour.
    result = play(24, 23.976, 0)
    assert result["at_cuts"] == 0
    assert 84 <= result["mid_shot"] <= 88


@pytest.mark.parametrize("mean_shot", [6, 12])
def test_cuts_take_most_drops_out_of_the_shots(play, mean_shot):
    result = play(24, 23.976, mean_shot)
    assert result["at_cuts"] >= 70
    assert result["mid_shot"] <= 15  # learning the rate, then one now and then to keep it honest
    assert result["repeats"] == 0


def test_long_shots_still_help(play):
    result = play(24, 23.976, 30)
    assert result["at_cuts"] >= 35 and result["repeats"] == 0


def test_works_at_sixty(play):
    result = play(60, 59.94, 6)  # one too many every 17 s
    assert result["at_cuts"] >= 150 and result["mid_shot"] <= 50 and result["repeats"] == 0


def test_a_matched_source_never_drops(play):
    assert play(23.976, 23.976, 6) == {"overflows": 0, "at_cuts": 0, "mid_shot": 0, "repeats": 0}


def test_a_slower_source_is_left_alone(play):
    # Repeats, which dropping can't help: the queue must not make them worse.
    result = play(23.976, 24, 6)
    assert result["at_cuts"] == 0 and result["overflows"] == 0


@pytest.mark.parametrize("hiccup_every", [30, 97])
def test_random_hiccups_are_not_mistaken_for_a_fast_source(play, hiccup_every):
    # The renderer missing a refresh now and then overflows the queue at random: no steady
    # rate, so nothing is dropped early.
    result = play(23.976, 23.976, 6, hiccup_every)
    assert result["at_cuts"] == 0 and result["repeats"] == 0


@pytest.mark.parametrize("hiccup_every", [97, 300])
def test_hiccups_on_a_fast_source_never_starve_the_display(play, hiccup_every):
    # Hiccups make some measured rates too fast; dropping at that rate would leave the display
    # with nothing to show.
    result = play(24, 23.976, 6, hiccup_every)
    assert result["repeats"] == 0
    assert result["at_cuts"] >= 70


def test_the_next_film_starts_from_the_rate_already_learned(play):
    # A new film every 10 minutes, same player and format: only the first has to learn the pace.
    # Without carrying it over, each film costs three or four more mid-shot drops (24 an hour).
    result = play(24, 23.976, 6, segment_every=600)
    assert result["mid_shot"] <= 16 and result["repeats"] == 0


@pytest.mark.parametrize("later_fps", [24.012, 23.976, 23.988])
def test_another_player_in_the_same_format_never_starves_the_display(play, later_fps):
    # The carried-over rate is wrong for it: the new one gets ahead faster, or not at all, or half as
    # fast. A few drops at most before an overflow shows it, then it learns again.
    result = play(24, 23.976, 6, segment_every=600, later_fps=later_fps)
    assert result["repeats"] == 0
