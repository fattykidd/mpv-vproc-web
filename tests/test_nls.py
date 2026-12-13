import itertools
import math

import pytest

from vproc import nls
from vproc.bars import SIZES, BarDetector, Box, Framing

SCOPE = Box(0, 276, 3840, 1608)  # a 2.39:1 film on a 16:9 frame


def shader(values: dict[str, float], x: float) -> float:
    """Where nls.glsl samples, from the middle, for a texel x of the way to the screen's edge."""
    a, k, v = values["nls_a"], values["nls_k"], values["nls_v"]
    f = x if x < a else a - math.log(1 - k * (x - a)) / k
    return v * f


def test_reach_is_what_the_sides_give():
    assert nls.reach("off") == 1.0
    assert 1.04 < nls.reach("gentle") < nls.reach("full") < 1.1


def test_off_or_no_squeeze_changes_nothing():
    framing = Framing(SCOPE, squeeze=1.09)
    assert nls.params("off", framing, 3840) == nls.IDENTITY
    assert nls.params("full", Framing(SCOPE), 3840) == nls.IDENTITY
    assert nls.params("full", None, 3840) == nls.IDENTITY


@pytest.mark.parametrize("mode", ["gentle", "full"])
def test_the_middle_is_untouched_and_the_edges_meet(mode):
    framing = BarDetector(3840, 2160).enlarged(SCOPE, SIZES["Fill"], nls.reach(mode))
    values = nls.params(mode, framing, 3840)
    span = framing.crop.w / 2 / 3840
    # The middle shows the picture at its own scale: a texel there samples as far out as it sits.
    assert shader(values, 0.3) == pytest.approx(values["nls_v"] * 0.3)
    # The screen's edge shows the edge of what's kept: nothing jumps, nothing is lost.
    assert shader(values, 1.0) == pytest.approx(span, rel=1e-4)
    samples = [shader(values, i / 200) for i in range(201)]
    assert all(b > a for a, b in itertools.pairwise(samples))  # in order: nothing folds
    # Nothing is narrowed by more than the mode allows: the scale at the edge.
    edge = (shader(values, 1.0) - shader(values, 0.999)) / 0.001 / values["nls_v"]
    assert 1 / edge >= nls.PROFILE[mode][1] - 0.01


def test_with_nls_fill_keeps_a_scope_film_its_true_shape():
    bars = BarDetector(3840, 2160)
    plain = bars.enlarged(SCOPE, SIZES["Fill"])
    full = bars.enlarged(SCOPE, SIZES["Fill"], nls.reach("full"))
    assert plain.stretch > 1 and full.stretch == 1.0  # no stretch: fills the height evenly
    assert full.crop.w > plain.crop.w  # and keeps more of the width
    assert full.scale(3840, 2160)[1] * SCOPE.h == pytest.approx(2160, rel=0.01)
    # A smaller size, with NLS, is bigger for the same cut.
    medium, medium_nls = bars.enlarged(SCOPE, SIZES["Medium"]), bars.enlarged(SCOPE, SIZES["Medium"], nls.reach("full"))
    assert medium_nls.crop.w == pytest.approx(medium.crop.w, abs=4)
    assert medium_nls.scale(3840, 2160)[1] > medium.scale(3840, 2160)[1]
    assert nls.shader_opts({"nls_a": 0.5, "nls_k": 0.6}) == "nls_a=0.5,nls_k=0.6"


PILLARBOX = Box(480, 0, 2880, 2160)  # a 4:3 picture on a 16:9 frame


@pytest.mark.parametrize("choice", ["partly", "fully"])
def test_widening_a_4_3_picture(choice):
    bars = BarDetector(3840, 2160)
    assert bars.pillarboxed(PILLARBOX) and not bars.letterboxed(PILLARBOX)
    fill, _, middle = nls.WIDEN[choice]
    framing = bars.framing_for(PILLARBOX, None, False, None, widen=nls.WIDEN[choice])
    sx, sy = framing.scale(3840, 2160)
    assert sy == 1.0 and sx * 2880 == pytest.approx(3840 * fill, rel=1e-3)  # as wide as asked, no taller
    values = nls.params("off", framing, 3840)  # widening works whatever NLS is set to
    assert values["nls_k"] < 0  # the scale rises towards the edges
    span = framing.crop.w / 2 / 3840
    assert shader(values, 1.0) == pytest.approx(span, rel=1e-4)  # the picture's edges reach the screen's
    # The middle is stretched evenly by `middle`: screen per picture there is sx * span / v.
    assert sx * span / values["nls_v"] == pytest.approx(middle, rel=1e-3)
    samples = [shader(values, i / 200) for i in range(201)]
    assert all(b > a for a, b in itertools.pairwise(samples))


def test_widening_leaves_other_shapes_alone():
    bars = BarDetector(3840, 2160)
    assert not bars.pillarboxed(Box(0, 276, 3840, 1608))  # scope: bars above and below
    assert not bars.pillarboxed(Box(480, 100, 2880, 1960))  # windowboxed
    assert bars.framing_for(Box(0, 0, 3840, 2160), None, False, None, widen=nls.WIDEN["fully"]) is None
