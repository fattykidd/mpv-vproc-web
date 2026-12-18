"""The peak lead: how far ahead of mpv showing a frame its peak reached vproc."""

import pytest

from vproc.lead import KEPT_FRAMES, PeakLead

FRAME = 1 / 24


def test_nothing_until_mpv_shows_a_reported_frame():
    lead = PeakLead()
    assert lead.to_dict() is None
    lead.reset(3)
    lead.add(3, {"n": 0}, 10.0, 10.001)
    lead.shown(3, 5, 10.5, FRAME)  # a frame that was never reported
    lead.shown(4, 0, 10.5, FRAME)  # another segment's
    assert lead.to_dict() is None


def test_lead_is_from_arriving_to_on_show_less_half_a_frame():
    lead = PeakLead()
    lead.reset(1)
    for n in range(10):
        lead.add(1, {"n": n, "top": [500]}, 100 + n * FRAME, 100.002 + n * FRAME)
    lead.shown(1, 2, 100.002 + 2 * FRAME + 0.120, FRAME)
    lead.shown(1, 7, 100.002 + 7 * FRAME + 0.100, FRAME)
    lead.shown(1, 8, 100.002 + 8 * FRAME + 0.130, FRAME)
    assert lead.to_dict() == {"lead_ms": round(120 - 1000 * FRAME / 2), "lowest_ms": round(100 - 1000 * FRAME / 2),
                              "transit_ms": 2.0, "readings": 3}


def test_a_new_segment_starts_again_and_old_reports_are_let_go():
    lead = PeakLead()
    lead.reset(1)
    lead.add(1, {"n": 0}, None, 5.0)
    lead.shown(1, 0, 5.1, FRAME)
    assert lead.to_dict()["transit_ms"] is None  # no stamp from dlcap, so nothing to time the trip by
    lead.reset(2)
    assert lead.to_dict() is None
    lead.add(1, {"n": 1}, 5.0, 5.0)  # the old segment's, arriving late
    lead.shown(1, 1, 5.1, FRAME)
    assert lead.to_dict() is None

    for n in range(KEPT_FRAMES + 1):
        lead.add(2, {"n": n}, 6.0, 6.0)
    lead.shown(2, 0, 7.0, FRAME)  # long gone
    assert lead.to_dict() is None
    lead.shown(2, KEPT_FRAMES, 6.1, FRAME)
    assert lead.to_dict()["lead_ms"] == pytest.approx(100 - 1000 * FRAME / 2, abs=1)


def test_damaged_reports_are_ignored():
    lead = PeakLead()
    lead.reset(1)
    for frame in (None, {}, {"n": "3"}, [3]):
        lead.add(1, frame, 1.0, 1.0)
    assert lead.to_dict() is None
