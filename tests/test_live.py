"""Live view's reading of mpv's measurements."""

import pytest

from vproc.live import pq_to_nits, scene_sample


@pytest.mark.parametrize(("pq", "nits"), [(0.0, 0.0), (0.5081, 100.0), (0.7518, 1000.0), (1.0, 10000.0)])
def test_pq_to_nits(pq, nits):
    assert pq_to_nits(pq) == pytest.approx(nits, rel=2e-3, abs=1e-6)


def test_scene_sample():
    assert scene_sample({"max-pq-y": 0.7518, "avg-pq-y": 0.5081}) == {"peak": pytest.approx(1000, rel=2e-3),
                                                                      "average": pytest.approx(100, rel=2e-3)}
    # SDR, or peak detection off: nothing measured.
    assert scene_sample({"max-luma": 203.0}) is None
    assert scene_sample(None) is None
    assert scene_sample({"max-pq-y": 0, "avg-pq-y": 0}) is None
