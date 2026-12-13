"""8-point geometry: each point's move, how the picture between them follows, and keeping it."""

import pytest

from vproc.geometry import LIMIT, POINTS, Geometry


def test_points_move_and_are_kept(tmp_path):
    g = Geometry(tmp_path / "geometry.json")
    assert not g.active and g.moved() == 0
    g.set("tl", 10, 6)
    g.set("b", y=-20)
    assert g.active and g.moved() == 2 and g.points["b"] == (0, -20)
    again = Geometry(tmp_path / "geometry.json")
    assert again.points == g.points
    again.step("tl", "x", -4)
    assert again.points["tl"] == (6, 6)
    again.reset()
    assert not again.active and not Geometry(tmp_path / "geometry.json").active


def test_moves_are_whole_pixels_within_the_limit(tmp_path):
    g = Geometry(tmp_path / "geometry.json")
    for bad in ({"x": LIMIT + 1}, {"y": 1.5}, {"x": True}):
        with pytest.raises(ValueError):
            g.set("tl", **bad)
    with pytest.raises(ValueError):
        g.set("middle", 1, 1)
    g.step("r", "x", 999)
    assert g.points["r"] == (LIMIT, 0)


def test_a_bad_file_leaves_the_picture_as_it_is(tmp_path):
    (tmp_path / "geometry.json").write_text('{"tl": [5, 5], "tr": [9999, 0], "bl": "x"')
    assert not Geometry(tmp_path / "geometry.json").active


def test_each_point_moves_only_itself_and_the_picture_follows_smoothly(tmp_path):
    g = Geometry(tmp_path / "geometry.json")
    g.set("tl", 10, 6)
    g.set("r", -8, 0)
    for name, (_, u, v) in POINTS.items():
        assert g.move_at(u, v) == pytest.approx(g.points[name])  # every point exactly where it was put
    # Along the top edge, the left corner's move fades out by the middle.
    assert g.move_at(-0.5, -1)[0] == pytest.approx(10 * 0.5 * 1.5 / 2 * 1.0, abs=0.01)
    assert g.move_at(0, -1) == pytest.approx((0, 0))
    # The right edge bows in, most at its middle.
    assert g.move_at(1, 0.5)[0] == pytest.approx(-8 * 0.75)


def test_the_shaders_values_are_each_points_move(tmp_path):
    g = Geometry(tmp_path / "geometry.json")
    g.set("br", -3, 4)
    params = g.params()
    assert len(params) == 16 and params["geo_br_x"] == -3 and params["geo_br_y"] == 4 and params["geo_tl_x"] == 0
