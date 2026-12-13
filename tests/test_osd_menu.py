import asyncio
import re

import pytest

from vproc import osd_menu
from vproc.osd_menu import MENU_ID, OsdMenu, menu_ass
from vproc.simple import controls, position


class Backend:
    """Presets, settings and picture sizes as the processor would keep them."""

    def __init__(self):
        self.names, self.active = ["SDR", "HDR Film", "Night"], "HDR Film"
        self.preset_values = {"HDR Film": {}, "SDR": {}, "Night": {"saturation": 10}}
        self.size_names, self.size = ["Off", "Small", "Medium", "Large", "Fill"], "Medium"
        self.align = {"x": 0, "y": 0, "size": 0}
        self.points = {name: (0, 0) for name in ("tl", "t", "tr", "r", "br", "b", "bl", "l")}
        self.mpv_defaults = {"target-peak": "auto", "hdr-peak-percentile": 99.995, "target-contrast": "auto",
                             "hdr-contrast-recovery": 0.3, "saturation": 0, "hdr-peak-decay-rate": 20.0,
                             "hdr-scene-threshold-low": 1.0, "hdr-scene-threshold-high": 3.0}

    def presets(self):
        return self.names, self.active

    def controls(self):
        return controls(100.0, 8700)

    def values(self):
        return dict(self.preset_values[self.active])

    def defaults(self):
        return self.mpv_defaults

    def sizes(self):
        return self.size_names, self.size

    async def activate_preset(self, name):
        self.active = name

    async def update_settings(self, values):
        self.preset_values[self.active].update(values)

    async def set_size(self, name):
        self.size = name

    def alignment(self):
        return dict(self.align)

    async def set_alignment(self, name, value):
        self.align[name] = value

    def geometry(self):
        return dict(self.points)

    async def set_geometry(self, point, x, y):
        self.points[point] = (x, y)

    async def reset_geometry(self):
        self.points = {name: (0, 0) for name in self.points}

    def screen_size(self):
        return 3840, 2160

    def light(self):
        return None, "no projector"

    async def nudge_light(self, by):
        pass


def test_position_finds_the_step_or_the_nearest():
    colour = {c.name: c for c in controls(100.0, 8700)}["colour"]
    assert position(colour, {"saturation": 10}, {}) == (colour.zero + 2, True)
    assert position(colour, {}, {"saturation": 0}) == (colour.zero, True)
    assert position(colour, {"saturation": 12}, {}) == (colour.zero + 2, False)
    brightness = {c.name: c for c in controls(100.0, 8700)}["brightness"]
    assert position(brightness, {}, {"target-peak": "auto"}) == (brightness.zero, False)


def test_menu_keys_open_choose_change_and_close(monkeypatch):
    monkeypatch.setattr(osd_menu, "CLOSE_AFTER", 0.05)

    async def scenario():
        backend = Backend()
        sent: list[tuple[int, str | None]] = []

        async def send(overlay, ass):
            sent.append((overlay, ass))

        menu = OsdMenu(backend, send)
        await menu.key("up")  # nothing while it's closed
        assert sent == [] and not menu.open
        await menu.key("menu")
        assert menu.open and sent[-1][0] == MENU_ID and "Picture preset" in sent[-1][1]

        await menu.key("right")  # the preset row comes first
        assert backend.active == "Night"
        await menu.key("right")  # at the end it stays put
        assert backend.active == "Night"

        rows = [row.label for row in menu.rows()]
        await menu.key("down")
        await menu.key("down")
        await menu.key("down")
        await menu.key("down")
        await menu.key("down")
        assert rows[menu.selected] == "Colour"
        await menu.key("left")  # Night's colour is +2: one step softer
        assert backend.preset_values["Night"]["saturation"] == 5
        assert "+1" in sent[-1][1]

        await menu.key("up")
        await menu.key("up")
        await menu.key("up")
        await menu.key("up")
        await menu.key("up")
        await menu.key("up")  # wraps round to the last row
        assert rows[menu.selected] == "Geometry"
        for _ in range(4):
            await menu.key("up")
        assert rows[menu.selected] == "Picture size"
        await menu.key("right")
        assert backend.size == "Large"

        # Alignment: across, then up (right moves the picture up), then grow.
        await menu.key("down")
        await menu.key("right")
        await menu.key("down")
        await menu.key("right")
        await menu.key("down")
        await menu.key("left")
        assert backend.align == {"x": 2, "y": -2, "size": -2}
        assert "2 px up" in sent[-2][1] or "2 px up" in sent[-1][1]

        await menu.key("ok")
        assert not menu.open and sent[-1] == (MENU_ID, None)

        await menu.key("menu")
        await asyncio.sleep(0.1)  # left alone, it closes by itself
        assert not menu.open and sent[-1] == (MENU_ID, None)

        with pytest.raises(ValueError):
            await menu.key("jump")
    asyncio.run(scenario())


def test_menu_sits_at_the_left_of_the_picture_with_the_chosen_row_picked_out():
    backend = Backend()

    async def noop(*_):
        pass

    rows = OsdMenu(backend, noop).rows()
    ass = menu_ass(rows, 2, (0.0, 0.128, 1.0, 0.872))
    top = int(re.findall(r"\\pos\(40,(\d+)\)\\bord0", ass)[0])
    assert 0.128 * 720 <= top  # inside the picture
    assert ass.count("‹") == 1 and "‹  0  ›" in ass  # only the chosen row shows its arrows
    assert [r.label for r in rows][:2] == ["Picture preset", "Brightness"]
    assert rows[0].value == "HDR Film" and rows[7].value == "Medium"
    assert [r.value for r in rows[8:]] == ["centred", "centred", "as is", "as is"]  # alignment, then geometry
    assert rows[1].value == "auto"  # Brightness left to mpv, as the web page shows it


def test_menu_describes_itself_and_moves_a_row_by_id():
    async def scenario():
        backend = Backend()
        sent = []

        async def send(overlay, ass):
            sent.append((overlay, ass))

        menu = OsdMenu(backend, send)
        described = menu.describe()
        rows = {r["id"]: r for r in described["rows"]}
        assert list(rows)[:2] == ["preset", "brightness"] and "picture_size" in rows and "shift_y" in rows
        assert rows["preset"]["options"] == ["SDR", "HDR Film", "Night"]
        assert rows["colour"]["position"] == 0 and rows["colour"]["minimum"] == -5
        assert rows["shift_x"]["step"] == 2 and described["open"] is False

        await menu.step("colour", 3)
        assert backend.preset_values["HDR Film"]["saturation"] == 15
        await menu.step("shift_y", 1)  # up is +
        assert backend.align["y"] == -2
        assert sent == []  # closed: nothing drawn
        with pytest.raises(KeyError):
            await menu.step("tilt", 1)
    asyncio.run(scenario())


def test_the_geometry_page_moves_a_point_with_markers_on_screen():
    async def scenario():
        backend = Backend()
        sent = []

        async def send(overlay, ass):
            sent.append((overlay, ass))

        menu = OsdMenu(backend, send)
        await menu.key("menu")
        await menu.key("up")  # the last row: Geometry
        await menu.key("right")
        assert menu.page == "geometry" and "Geometry" in sent[-1][1]
        assert [r.label for r in menu.rows()][menu.selected] == "Point"
        assert sent[-1][1].count("m 9 0 b ") == 8  # a ring at each point
        await menu.key("right")  # the next point clockwise: Top
        await menu.key("down")
        await menu.key("right")  # across: right
        await menu.key("down")
        await menu.key("right")  # up / down: right moves it up
        assert backend.points["t"] == (2, -2)
        assert [r.value for r in menu.rows()][2:5] == ["2 px right", "2 px up", "1 moved"]

        await menu.key("back")  # back to the first page, on the Geometry row
        assert menu.open and menu.page == "picture" and menu.rows()[menu.selected].label == "Geometry"
        assert menu.rows()[menu.selected].value == "1 points moved"
        await menu.step("geometry_reset", 1)
        assert backend.points["t"] == (0, 0)
        ids = [r["id"] for r in menu.describe()["rows"]]
        assert "geometry_x" in ids and "geometry" not in ids and "geometry_back" not in ids  # pages aren't settings
        await menu.close()
    asyncio.run(scenario())
