from vproc.cuts import CutCount


def frames(cuts_at: set[int], count: int, start: int = 0) -> list[dict]:
    return [{"n": n, "cut": n in cuts_at} for n in range(start, start + count)]


def test_counts_cuts_and_the_average_shot():
    c = CutCount(24.0)
    assert c.status() == {"cuts": 0, "seconds": 0.0, "average_shot": None, "last_at": None}
    c.add_frames(frames({48, 120}, 200))
    assert c.status()["average_shot"] is None  # two cuts are too few to average
    c.add_frames(frames({239}, 40, start=200))
    assert c.status() == {"cuts": 3, "seconds": 10.0, "average_shot": 3.3, "last_at": 10.0}


def test_frames_without_cut_marks_count_as_no_cut():
    c = CutCount(0)  # no frame rate known: 24 is assumed
    c.add_frames([{"n": 0}, {"n": 1, "cut": False}])
    assert c.status()["cuts"] == 0 and c.status()["seconds"] == 0.1
