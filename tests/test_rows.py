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
def output(tmp_path_factory) -> dict[str, list[tuple[int, int, int, int]]]:
    if CXX is None:
        pytest.skip("no C++ compiler")
    binary = tmp_path_factory.mktemp("rows") / "rows_test"
    subprocess.run([CXX, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT / "capture" / "src"),
                    "-o", str(binary), str(ROOT / "tests" / "rows_test.cpp")], check=True)
    lines = subprocess.run([str(binary)], check=True, capture_output=True, text=True).stdout.split("\n")
    result = {}
    for line in filter(None, lines):
        name, *bands = line.split()
        result[name] = [tuple(int(v) for v in band.split("/")) for band in bands]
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
