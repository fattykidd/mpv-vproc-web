import pytest

from vproc.alignment import LIMIT, Alignment


def test_alignment_is_kept_and_checked(tmp_path):
    a = Alignment(tmp_path / "alignment.json")
    assert a.to_dict() == {"x": 0, "y": 0, "size": 0, "limit": LIMIT}
    a.set(x=4, y=-2)
    a.step("size", 6)
    again = Alignment(tmp_path / "alignment.json")
    assert (again.x, again.y, again.size) == (4, -2, 6)
    with pytest.raises(ValueError):
        a.set(x=LIMIT + 1)
    with pytest.raises(ValueError):
        a.set(tilt=1)
    a.step("x", 10 * LIMIT)  # steps stop at the limit
    assert a.x == LIMIT


def test_pixels_become_mpv_pan_and_zoom(tmp_path):
    a = Alignment(tmp_path / "alignment.json")
    assert a.mpv_values(3840, 2160) == {"video-pan-x": 0.0, "video-pan-y": 0.0, "video-zoom": 0.0}
    a.set(x=4, y=-2, size=8)
    values = a.mpv_values(3840, 2160)
    zoom = 2 ** values["video-zoom"]
    assert 3840 * zoom == pytest.approx(3848)  # 8 pixels wider
    assert values["video-pan-x"] * 3840 * zoom == pytest.approx(4, abs=0.01)
    assert values["video-pan-y"] * 2160 * zoom == pytest.approx(-2, abs=0.01)
    # On an enlarged picture the same pixels are a smaller part of it.
    enlarged = a.mpv_values(3840, 2160, 1.1, 1.2)
    assert enlarged["video-pan-x"] < values["video-pan-x"]
    assert 2 ** enlarged["video-zoom"] * 3840 * 1.1 == pytest.approx(3840 * 1.1 + 8, abs=0.05)
