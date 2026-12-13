"""The on-screen menu: picture settings changed from the seat, with the remote's arrows.

Menu opens and closes it; Up and Down pick a row; Left and Right change it at once; OK or
Back closes it. It closes by itself after a while without a key. The rows are the picture
preset, the Simple controls (Brightness, Highlights, Shadows, Punch, Colour, Adaptation), the
picture size, the projector's light output (with a projector set), and Picture alignment (moving
the picture across and up or down, and growing or shrinking it, a couple of display pixels a press). Its last row opens a second page, Geometry:
one of eight points (see geometry.py) is picked, then moved across and up or down, with markers
on screen showing where all eight are; Back returns to the first page. It's drawn like On-screen
info: an mpv OSD overlay in ASS, in the same panel style, at the left of the picture.

The menu reads and changes things through a Backend, so it knows nothing of mpv or presets'
storage, and can be tested on its own. It also describes itself (describe(), GET /api/menu)
and takes a change to any row by its id (step()), so another remote or app can show the
same rows its own way without the on-screen menu.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from .alignment import LIMIT
from .geometry import LIMIT as GEOMETRY_LIMIT
from .geometry import POINTS
from .osd_info import (
    ACCENT,
    BLUE,
    DIM,
    HEIGHT,
    PANEL,
    SOFT,
    TEXT,
    WHOLE_SCREEN,
    WIDTH,
    Area,
    _box,
    _words,
)
from .settings import Value
from .simple import Control, position

MENU_ID = 5  # mpv overlay id, above On-screen info's
CLOSE_AFTER = 20.0  # seconds without a key
ALIGN_STEP = 2  # display pixels a press
LIGHT_STEP = 5  # of the projector's Output a press
KEYS = ("menu", "up", "down", "left", "right", "ok", "back")

ROW_HEIGHT, TITLE_HEIGHT, FOOT_HEIGHT = 34, 44, 34
PANEL_WIDTH, PAD = 440, 20
MENU_ALPHA = "&H38&"
HIGHLIGHT = "&H3A2E28&"  # the chosen row, a step lighter than the panel


class Backend(Protocol):
    def presets(self) -> tuple[list[str], str]: ...  # names, the active one
    def controls(self) -> list[Control]: ...
    def values(self) -> dict[str, Value]: ...  # the active preset's own values
    def defaults(self) -> dict[str, Any]: ...  # mpv's, for what the preset leaves unset
    def sizes(self) -> tuple[list[str], str]: ...  # names, the current one
    async def activate_preset(self, name: str) -> None: ...
    async def update_settings(self, values: dict[str, Value]) -> None: ...
    async def set_size(self, name: str) -> None: ...
    def alignment(self) -> dict[str, int]: ...  # x, y and size in display pixels
    async def set_alignment(self, name: str, value: int) -> None: ...
    def geometry(self) -> dict[str, tuple[int, int]]: ...  # each point's move across and down, display pixels
    async def set_geometry(self, point: str, x: int, y: int) -> None: ...
    async def reset_geometry(self) -> None: ...
    def screen_size(self) -> tuple[int, int]: ...  # the display's pixels
    def light(self) -> tuple[int | None, str | None]: ...  # the projector's Output, or why it can't be set
    async def nudge_light(self, by: int) -> None: ...


@dataclass(frozen=True)
class Row:
    label: str
    value: str
    kind: str  # preset | control | size | light | align | page | point | geometry | reset
    control: Control | None = None
    name: str = ""  # which alignment (x, y or size) or geometry axis (x or y), or the page a page row opens
    id: str = ""  # stable, for other remotes and apps: preset, a Simple control's name, picture_size, shift_x...
    position: int | None = None  # where a Simple control stands, 0 the recommended start
    minimum: int | None = None
    maximum: int | None = None
    options: tuple[str, ...] = ()  # a preset or picture size row's choices, in order


def _step(options: list[str], current: str, by: int) -> str | None:
    """The option by steps along from current, stopping at the ends; None if it can't move."""
    if not options:
        return None
    index = options.index(current) if current in options else 0
    target = max(0, min(len(options) - 1, index + by))
    return options[target] if target != index or current not in options else None


class OsdMenu:
    def __init__(self, backend: Backend, send: Callable[[int, str | None], Awaitable[None]],
                 area: Callable[[], Area] = lambda: WHOLE_SCREEN):
        self._backend = backend
        self._send = send
        self._area = area
        self.open = False
        self.selected = 0
        self.page = "picture"  # or "geometry"
        self.point = 0  # the geometry point being moved: its place in POINTS
        self._closer: asyncio.Task | None = None

    # ------------------------------------------------------------------ rows

    def rows(self, page: str | None = None) -> list[Row]:
        """The rows of a page: the one showing, unless asked for another."""
        return self._geometry_rows() if (page or self.page) == "geometry" else self._picture_rows()

    def _geometry_rows(self) -> list[Row]:
        points = self._backend.geometry()
        name = list(POINTS)[self.point]
        x, y = points.get(name, (0, 0))
        moved = sum(1 for p in points.values() if p != (0, 0))
        return [
            Row("Back", "Picture", "page", name="picture", id="geometry_back"),
            Row("Point", POINTS[name][0], "point", id="geometry_point",
                options=tuple(label for label, _, _ in POINTS.values())),
            Row("Move across", f"{abs(x)} px {'right' if x > 0 else 'left'}" if x else "as is", "geometry", name="x",
                id="geometry_x", position=x, minimum=-GEOMETRY_LIMIT, maximum=GEOMETRY_LIMIT),
            Row("Move up / down", f"{abs(y)} px {'down' if y > 0 else 'up'}" if y else "as is", "geometry", name="y",
                id="geometry_y", position=-y, minimum=-GEOMETRY_LIMIT, maximum=GEOMETRY_LIMIT),
            Row("Reset all points", f"{moved} moved" if moved else "none moved", "reset", id="geometry_reset"),
        ]

    def _picture_rows(self) -> list[Row]:
        names, active = self._backend.presets()
        values, defaults = self._backend.values(), self._backend.defaults()
        rows = [Row("Picture preset", active or "—", "preset", id="preset", options=tuple(names))]
        for control in self._backend.controls():
            index, exact = position(control, values, defaults)
            at = index - control.zero
            first = next(iter(control.steps[0]))
            decided = values.get(first, defaults.get(first))
            if exact:
                text = ("+" if at > 0 else "") + str(at)
            else:  # between steps, or left to mpv ("auto"), as the web page says it
                text = "auto" if isinstance(decided, str) else "custom"
            rows.append(Row(control.label, text, "control", control, id=control.name, position=at if exact else None,
                            minimum=-control.zero, maximum=len(control.steps) - 1 - control.zero))
        sizes, size = self._backend.sizes()
        rows.append(Row("Picture size", size or "—", "size", id="picture_size", options=tuple(sizes)))
        light, why = self._backend.light()
        if why != "no projector":
            rows.append(Row("Light output", str(light) if light is not None else why or "—", "light",
                            id="light_output", position=light, minimum=0, maximum=100))
        align = self._backend.alignment()
        x, y, grow = align.get("x", 0), align.get("y", 0), align.get("size", 0)
        rows += [
            Row("Shift across", f"{abs(x)} px {'right' if x > 0 else 'left'}" if x else "centred", "align", name="x",
                id="shift_x", position=x, minimum=-LIMIT, maximum=LIMIT),
            Row("Shift up / down", f"{abs(y)} px {'down' if y > 0 else 'up'}" if y else "centred", "align", name="y",
                id="shift_y", position=-y, minimum=-LIMIT, maximum=LIMIT),
            Row("Grow / shrink", f"{grow:+d} px".replace("-", "−") if grow else "as is", "align", name="size",
                id="grow", position=grow, minimum=-LIMIT, maximum=LIMIT),
        ]
        moved = sum(1 for p in self._backend.geometry().values() if p != (0, 0))
        rows.append(Row("Geometry", f"{moved} points moved" if moved else "as is", "page", name="geometry",
                        id="geometry"))
        return rows

    # ------------------------------------------------------------------ keys

    async def key(self, key: str) -> None:
        """One press of the remote's Menu, arrows, OK or Back."""
        if key not in KEYS:
            raise ValueError(f"unknown key {key!r}; expected one of {', '.join(KEYS)}")
        if not self.open:
            if key == "menu":
                self.open, self.selected, self.page = True, 0, "picture"
                await self._draw()
            return
        if key == "back" and self.page == "geometry":
            await self._open_page("picture")
            return
        if key in ("menu", "ok", "back"):
            await self.close()
            return
        rows = self.rows()
        if key in ("up", "down"):
            self.selected = (self.selected + (1 if key == "down" else -1)) % len(rows)
        else:
            await self._change(rows[min(self.selected, len(rows) - 1)], 1 if key == "right" else -1)
        await self._draw()

    def describe(self) -> dict[str, Any]:
        """The menu as data: its rows, what each holds and how it moves, for another remote or app.
        Both pages' rows are listed, with the page each is on; rows that only turn the page are left out."""
        rows = []
        for page in ("picture", "geometry"):
            for row in self.rows(page):
                if row.kind == "page":
                    continue
                rows.append(self._describe_row(row) | {"page": page})
        return {"open": self.open, "page": self.page if self.open else None,
                "selected": self.selected if self.open else None, "rows": rows, "keys": list(KEYS)}

    @staticmethod
    def _describe_row(row: Row) -> dict[str, Any]:
        found: dict[str, Any] = {"id": row.id, "label": row.label, "value": row.value, "kind": row.kind}
        if row.options:
            found["options"] = list(row.options)
        if row.minimum is not None:
            found.update(position=row.position, minimum=row.minimum, maximum=row.maximum)
        if row.kind in ("align", "geometry"):
            found["step"] = ALIGN_STEP
            found["unit"] = "display pixels"
        if row.kind == "light":
            found["step"] = LIGHT_STEP
        return found

    async def step(self, row_id: str, by: int) -> None:
        """Moves a row by steps (right is +), as Left and Right do in the menu, without opening it."""
        def find() -> Row | None:
            return next((row for page in ("picture", "geometry") for row in self.rows(page)
                         if row.id == row_id and row.kind != "page"), None)

        if find() is None:
            raise KeyError(row_id)
        for _ in range(abs(by)):  # each step reads the row afresh, as a key press would
            await self._change(find(), 1 if by > 0 else -1)
        await self.redraw()

    async def close(self) -> None:
        if self._closer and not self._closer.done() and self._closer is not asyncio.current_task():
            self._closer.cancel()
        self.open, self.page = False, "picture"
        await self._send(MENU_ID, None)

    async def _open_page(self, page: str) -> None:
        """Turns to a page, on its first row going in and on the row that opened it coming back."""
        came_from = self.page
        self.page = page
        rows = self.rows()
        self.selected = next((i for i, row in enumerate(rows) if row.kind == "page" and row.name == came_from), 0)
        if page == "geometry":
            self.selected = 1  # the point to move
        await self._draw()

    async def _change(self, row: Row, by: int) -> None:
        if row.kind == "page":
            await self._open_page(row.name)
        elif row.kind == "point":
            self.point = (self.point + by) % len(POINTS)
        elif row.kind == "geometry":
            name = list(POINTS)[self.point]
            x, y = self._backend.geometry().get(name, (0, 0))
            if row.name == "x":
                x = max(-GEOMETRY_LIMIT, min(GEOMETRY_LIMIT, x + by * ALIGN_STEP))
            else:  # right moves the point up
                y = max(-GEOMETRY_LIMIT, min(GEOMETRY_LIMIT, y - by * ALIGN_STEP))
            await self._backend.set_geometry(name, x, y)
        elif row.kind == "reset":
            await self._backend.reset_geometry()
        elif row.kind == "light":
            await self._backend.nudge_light(by * LIGHT_STEP)
        elif row.kind == "preset":
            names, active = self._backend.presets()
            if (name := _step(names, active, by)) is not None:
                await self._backend.activate_preset(name)
        elif row.kind == "size":
            names, current = self._backend.sizes()
            if (name := _step(names, current, by)) is not None:
                await self._backend.set_size(name)
        elif row.kind == "align":
            step = -by if row.name == "y" else by  # right moves the picture up: higher on screen
            current = self._backend.alignment().get(row.name, 0)
            await self._backend.set_alignment(row.name, max(-LIMIT, min(LIMIT, current + step * ALIGN_STEP)))
        elif row.control:
            control = row.control
            index, _ = position(control, self._backend.values(), self._backend.defaults())
            target = max(0, min(len(control.steps) - 1, index + by))
            await self._backend.update_settings(dict(control.steps[target]))

    # ------------------------------------------------------------------ drawing

    async def redraw(self) -> None:
        """Draws the menu again if it's open, e.g. after the picture moved or a setting changed elsewhere."""
        if self.open:
            await self._draw()

    async def _draw(self) -> None:
        rows = self.rows()
        self.selected = min(self.selected, len(rows) - 1)
        ass = menu_ass(rows, self.selected, self._area(), "Geometry" if self.page == "geometry" else "Picture")
        if self.page == "geometry":
            ass += "\n" + markers_ass(self._backend.geometry(), list(POINTS)[self.point], self._backend.screen_size())
        await self._send(MENU_ID, ass)
        if self._closer and not self._closer.done():
            self._closer.cancel()
        self._closer = asyncio.get_running_loop().create_task(self._close_later(), name="osd menu")

    async def _close_later(self) -> None:
        await asyncio.sleep(CLOSE_AFTER)
        await self.close()


def menu_ass(rows: list[Row], selected: int, area: Area = WHOLE_SCREEN, title: str = "Picture") -> str:
    """The menu: a title, a row for each setting with the chosen one picked out, and a key hint."""
    left, top, _, bottom = area
    h = TITLE_HEIGHT + len(rows) * ROW_HEIGHT + FOOT_HEIGHT
    x = left * WIDTH + 40
    y = max(0.0, (top + bottom) / 2 * HEIGHT - h / 2)
    events = [_box(x, y, PANEL_WIDTH, h, PANEL, MENU_ALPHA),
              _words(x + PAD, y + TITLE_HEIGHT / 2 + 2, 4, 20, BLUE, title)]
    for i, row in enumerate(rows):
        ry = y + TITLE_HEIGHT + i * ROW_HEIGHT
        middle = ry + ROW_HEIGHT / 2
        chosen = i == selected
        if chosen:
            events += [_box(x, ry, PANEL_WIDTH, ROW_HEIGHT, HIGHLIGHT, "&H20&"),
                       _box(x, ry, 4, ROW_HEIGHT, ACCENT)]
        value = f"‹  {row.value}  ›" if chosen else row.value
        events += [_words(x + PAD, middle, 4, 20, TEXT if chosen else SOFT, row.label),
                   _words(x + PANEL_WIDTH - PAD, middle, 6, 20, TEXT if chosen else SOFT, value, bold=chosen)]
    hint_y = y + h - FOOT_HEIGHT / 2
    events.append(_words(x + PAD, hint_y, 4, 15, DIM, "▲▼ choose   ◀▶ change   OK done"))
    return "\n".join(events)


MARKER = 9  # half a geometry marker's width, in canvas lines


def markers_ass(points: dict[str, tuple[int, int]], chosen: str, screen: tuple[int, int]) -> str:
    """A ring at each geometry point, where it's moved to now: the one being moved in purple, the
    others soft. Kept inside the screen's edges, so a corner's ring shows whole."""
    width, height = screen
    events = []
    for name, (_, u, v) in POINTS.items():
        dx, dy = points.get(name, (0, 0))
        x = (u + 1) / 2 * WIDTH + dx * WIDTH / max(1, width)
        y = (v + 1) / 2 * HEIGHT + dy * HEIGHT / max(1, height)
        x, y = min(max(x, MARKER + 3), WIDTH - MARKER - 3), min(max(y, MARKER + 3), HEIGHT - MARKER - 3)
        colour, ring = (ACCENT, 3) if name == chosen else (SOFT, 2)
        events.append(f"{{\\an7\\pos({x - MARKER:.0f},{y - MARKER:.0f})\\bord{ring}\\shad0\\3c{colour}\\1a&HFF&\\p1}}"
                      f"m {MARKER} 0 b {MARKER * 1.55:.1f} 0 {MARKER * 2} {MARKER * 0.45:.1f} {MARKER * 2} {MARKER} "
                      f"b {MARKER * 2} {MARKER * 1.55:.1f} {MARKER * 1.55:.1f} {MARKER * 2} {MARKER} {MARKER * 2} "
                      f"b {MARKER * 0.45:.1f} {MARKER * 2} 0 {MARKER * 1.55:.1f} 0 {MARKER} "
                      f"b 0 {MARKER * 0.45:.1f} {MARKER * 0.45:.1f} 0 {MARKER} 0{{\\p0}}")
    return "\n".join(events)
