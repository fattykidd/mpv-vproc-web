"""The on-screen menu: picture settings changed from the seat, with the remote's arrows.

Menu opens and closes it; Up and Down pick a row; Left and Right change it at once; OK or
Back closes it. It closes by itself after a while without a key. The rows are the picture
preset, the Simple controls (Brightness, Highlights, Shadows, Punch, Colour, Adaptation), the
picture size and Picture alignment (moving the picture across and up or down, and growing or
shrinking it, a couple of display pixels a press). It's drawn like On-screen info: an mpv OSD overlay in ASS, in the same
panel style, at the left of the picture.

The menu reads and changes things through a Backend, so it knows nothing of mpv or presets'
storage, and can be tested on its own.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from .alignment import LIMIT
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


@dataclass(frozen=True)
class Row:
    label: str
    value: str
    kind: str  # preset | control | size | align
    control: Control | None = None
    name: str = ""  # which alignment: x, y or size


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
        self._closer: asyncio.Task | None = None

    # ------------------------------------------------------------------ rows

    def rows(self) -> list[Row]:
        _, active = self._backend.presets()
        values, defaults = self._backend.values(), self._backend.defaults()
        rows = [Row("Picture preset", active or "—", "preset")]
        for control in self._backend.controls():
            index, exact = position(control, values, defaults)
            at = index - control.zero
            first = next(iter(control.steps[0]))
            decided = values.get(first, defaults.get(first))
            if exact:
                text = ("+" if at > 0 else "") + str(at)
            else:  # between steps, or left to mpv ("auto"), as the web page says it
                text = "auto" if isinstance(decided, str) else "custom"
            rows.append(Row(control.label, text, "control", control))
        _, size = self._backend.sizes()
        rows.append(Row("Picture size", size or "—", "size"))
        align = self._backend.alignment()
        x, y, grow = align.get("x", 0), align.get("y", 0), align.get("size", 0)
        rows += [
            Row("Shift across", f"{abs(x)} px {'right' if x > 0 else 'left'}" if x else "centred", "align", name="x"),
            Row("Shift up / down", f"{abs(y)} px {'down' if y > 0 else 'up'}" if y else "centred", "align", name="y"),
            Row("Grow / shrink", f"{grow:+d} px".replace("-", "−") if grow else "as is", "align", name="size"),
        ]
        return rows

    # ------------------------------------------------------------------ keys

    async def key(self, key: str) -> None:
        """One press of the remote's Menu, arrows, OK or Back."""
        if key not in KEYS:
            raise ValueError(f"unknown key {key!r}; expected one of {', '.join(KEYS)}")
        if not self.open:
            if key == "menu":
                self.open, self.selected = True, 0
                await self._draw()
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

    async def close(self) -> None:
        if self._closer and not self._closer.done() and self._closer is not asyncio.current_task():
            self._closer.cancel()
        self.open = False
        await self._send(MENU_ID, None)

    async def _change(self, row: Row, by: int) -> None:
        if row.kind == "preset":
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
        await self._send(MENU_ID, menu_ass(rows, self.selected, self._area()))
        if self._closer and not self._closer.done():
            self._closer.cancel()
        self._closer = asyncio.get_running_loop().create_task(self._close_later(), name="osd menu")

    async def _close_later(self) -> None:
        await asyncio.sleep(CLOSE_AFTER)
        await self.close()


def menu_ass(rows: list[Row], selected: int, area: Area = WHOLE_SCREEN) -> str:
    """The menu: a title, a row for each setting with the chosen one picked out, and a key hint."""
    left, top, _, bottom = area
    h = TITLE_HEIGHT + len(rows) * ROW_HEIGHT + FOOT_HEIGHT
    x = left * WIDTH + 40
    y = max(0.0, (top + bottom) / 2 * HEIGHT - h / 2)
    events = [_box(x, y, PANEL_WIDTH, h, PANEL, MENU_ALPHA),
              _words(x + PAD, y + TITLE_HEIGHT / 2 + 2, 4, 20, BLUE, "Picture")]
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
