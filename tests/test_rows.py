"""The band analysis dlcap uses to find subtitles, run on synthetic frames in every capture layout.

Compiles tests/rows_test.cpp with the system C++ compiler; skipped when there is none.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CXX = shutil.which("g++") or shutil.which("c++")


@pytest.fixture(scope="module")
def output(tmp_path_factory) -> dict[str, list[tuple[int, ...]]]:
    if CXX is None:
        pytest.skip("no C++ compiler")
    binary = tmp_path_factory.mktemp("rows") / "rows_test"
    subprocess.run([CXX, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT / "capture" / "src"),
                    "-o", str(binary), str(ROOT / "tests" / "rows_test.cpp")], check=True)
    lines = subprocess.run([str(binary)], check=True, capture_output=True, text=True).stdout.split("\n")
    result = {}
    for line in filter(None, lines):
        name, *fields = line.split()
        if name == "level":
            result["level"] = [tuple(int(v) for v in f.split("/")) for f in fields]
            continue
        if name in ("cuts", "night"):
            result[name] = [(int(f.rstrip("*")), f.endswith("*")) for f in fields]
            continue
        bands, peak = fields[:fields.index("peak")], fields[-1]
        result[name] = [tuple(int(v) for v in band.split("/")) for band in bands]
        result[name + " peak"] = [tuple(int(v) for v in peak.split("/"))]
    return result


@pytest.mark.parametrize("layout", ["v210", "2vuy", "r210", "bgra"])
def test_bands_tell_picture_from_text(output, layout):
    black, picture, _, text = output[layout]
    assert black == (0, -1, -1, 0)  # a black bar
    assert picture[0] == 1000 and picture[1] == 0 and picture[2] > 900  # lit edge to edge
    assert picture[3] == 1000  # and bright (500 of 1023)
    lit, left, right, bright = text
    assert 150 <= lit <= 350 and bright == lit  # only the middle quarter, and all of it bright
    assert 240 <= left <= 260 and 430 <= right <= 500


@pytest.mark.parametrize("layout", ["v210", "2vuy", "r210", "bgra"])
def test_a_frames_peak_is_its_brightest_samples(output, layout):
    ((samples, brightest, last),) = output[layout + " peak"]
    step = 6 if layout == "v210" else 4
    assert samples == 20 * (96 // step)  # every 2nd of 40 rows
    assert 880 <= brightest <= 900  # the text (900, or 8 bits' nearest)
    assert 490 <= last <= 500  # fewer than 64 text samples, so the 64th brightest is picture (500)


def test_cuts_are_sudden_changes_not_motion_or_fades(output):
    cuts = output["cuts"]
    assert [i for i, (_, cut) in enumerate(cuts) if cut] == [3, 5]  # the cut to a brighter shot, then to motion
    assert cuts[0][0] == 0 and cuts[1][0] == cuts[2][0] == 0  # nothing to compare the first with; a still shot
    assert all(change >= 60 for change, _ in cuts[5:9])  # fast motion changes a lot every frame...
    assert not any(cut for _, cut in cuts[6:])  # ...but only its first frame is a cut, and a fade never is



def test_cuts_between_dim_shots_in_a_letterboxed_picture(output):
    # The bars never change and the shots are dim, so the cut is a small change in absolute
    # terms; film grain must still never count as one.
    night = output["night"]
    assert [i for i, (_, cut) in enumerate(night) if cut] == [5]


def test_frame_level_leaves_out_what_is_black(output):
    # Grey at 500 of 1023 in limited range is (500 - 64) / 876 of the PQ scale. Letterboxed,
    # the bars count neither towards the average nor as lit: a quarter less of the frame is lit.
    (grey_avg, grey_lit), (boxed_avg, boxed_lit) = output["level"]
    assert abs(grey_avg - 4977) <= 10
    assert abs(boxed_avg - grey_avg) <= 300  # edge cells mix picture and bar
    assert 0.65 <= boxed_lit / grey_lit <= 0.85
