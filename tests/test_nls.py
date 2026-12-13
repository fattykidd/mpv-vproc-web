import itertools

import pytest

from vproc import nls
from vproc.bars import Enlarge


def warp(c: float, t: float) -> float:
    """Where the shader samples for t (as nls.glsl does)."""
    return t * (c + (1 - c) * t * t)


def test_off_or_no_stretch_changes_nothing():
    assert nls.params("off", 1.2, (276, 1884), 2160) == nls.IDENTITY
    assert nls.params("full", 1.0, (276, 1884), 2160) == nls.IDENTITY
    assert nls.params("full", 1.2, None, 2160) == nls.IDENTITY


def test_the_middle_gives_back_the_stretch():
    full = nls.params("full", 1.2, (276, 1884), 2160)
    assert full["nls_y"] == pytest.approx(1.2)
    assert full["nls_cy"] == pytest.approx(1080 / 2160) and full["nls_hy"] == pytest.approx(804 / 2160, abs=1e-5)
    assert nls.params("gentle", 1.21, (276, 1884), 2160)["nls_y"] == pytest.approx(1.1)
    assert nls.params("full", 1.8, (276, 1884), 2160)["nls_y"] == nls.MOST  # never enough to fold the picture


@pytest.mark.parametrize("c", [1.1, 1.2, 1.5])
def test_the_shaders_bend_keeps_the_edges_and_never_folds(c):
    assert warp(c, 1.0) == pytest.approx(1.0) and warp(c, -1.0) == pytest.approx(-1.0)
    samples = [warp(c, i / 100) for i in range(-100, 101)]
    assert all(b >= a for a, b in itertools.pairwise(samples))  # still in order: nothing folds
    # Stretched evenly by s afterwards, the middle shows the picture at s / c: its true shape when c = s.
    slope = (warp(c, 0.001) - warp(c, -0.001)) / 0.002
    assert slope == pytest.approx(c, rel=1e-3)


def test_nls_lets_each_size_stretch_further():
    medium = Enlarge(cut=0.08, stretch=0.05)
    assert nls.limits(medium, "gentle") == Enlarge(cut=0.08, stretch=0.125)
    assert nls.limits(medium, "off") == medium and nls.limits(None, "full") is None
    assert nls.shader_opts({"nls_y": 1.2, "nls_cy": 0.5}) == "nls_y=1.2,nls_cy=0.5"
