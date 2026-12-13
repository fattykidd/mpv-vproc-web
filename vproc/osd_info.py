"""On-screen info: a few seconds of what just changed, drawn over the picture.

Volume shows as a bar at the bottom while it changes. A new video signal and a new audio
format show as a card in the top left corner (or the top right, CORNERS), one under the other when both change
together (as they do when the source changes). Where a black bar is tall enough to hold
them, as under and over a scope film, they sit in the middle of it, off the picture;
otherwise they sit just inside the picture's edge, wherever it is on screen. Each is an
mpv OSD overlay in ASS, laid out on a 720-line canvas that mpv scales to the display.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from .hyperion import AudioSignal

VOLUME_ID = 3  # mpv overlay ids; 1 and 2 are the processor's own
CARD_ID = 4
VOLUME_SECONDS = 2.5  # after the last change
CARD_SECONDS = 6.0

# mpv's ASS canvas is 720 lines high and as wide as the display's shape (1280 at 16:9).
WIDTH, HEIGHT = 1280, 720
PANEL = "&H241A16&"  # the web page's dark panel, in ASS's blue-green-red order
PANEL_ALPHA = "&H50&"  # the volume bar's panel: about a third see-through
CARD_ALPHA = "&H78&"  # the cards': nearer half, so they sit back
TEXT, SOFT, DIM = "&HFFFFFF&", "&HDCDCDC&", "&HB4A8A0&"
BLUE = "&HE9B583&"  # a soft blue, as in JellyELEC's own on-screen display
ACCENT, TRACK = "&HF65C8B&", "&H4A3E38&"  # vproc's purple, and the bar's empty part
FONT = "\\fnSans"

# The Hyperion's audio modes, as it names them, and as people know them.
MODE_NAMES = {
    "dspdirectmode": "Direct Mode", "dts-nx": "DTS Neural:X", "2ch": "Stereo",
    "multich": "All Channel Stereo", "dolby mode": "Dolby Mode", "native": "Native",
    "dolby surround": "Dolby Surround",
}

Send = Callable[[int, str | None], Awaitable[None]]
Area = tuple[float, float, float, float]  # a part of the output: left, top, right, bottom, 0 to 1
WHOLE_SCREEN: Area = (0.0, 0.0, 1.0, 1.0)
BAR_ROOM = 16  # canvas lines a black bar needs beyond what it holds, so nothing touches the picture
CARD_HEIGHT, CARD_GAP = 64, 10
CORNERS = ("top-left", "top-right")  # where the cards go


def _text(value: str) -> str:
    """Words made safe for ASS: no override blocks or escapes of their own."""
    return value.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ")


def _box(x: float, y: float, w: float, h: float, colour: str, alpha: str = "&H00&") -> str:
    return (f"{{\\an7\\pos({x:.0f},{y:.0f})\\bord0\\shad0\\1c{colour}\\1a{alpha}\\p1}}"
            f"m 0 0 l {w:.0f} 0 {w:.0f} {h:.0f} 0 {h:.0f}{{\\p0}}")


def _words(x: float, y: float, align: int, size: int, colour: str, words: str, bold: bool = False) -> str:
    weight = "\\b1" if bold else "\\b0"
    return (f"{{\\an{align}\\pos({x:.0f},{y:.0f}){FONT}\\fs{size}{weight}\\bord0\\shad0\\1c{colour}}}"
            f"{_text(words)}")


def _width(words: str, size: int) -> float:
    """Roughly how wide words are in a sans font: about half the size a letter."""
    return len(words) * size * 0.5


def volume_ass(percent: int, db: float, muted: bool, area: Area = WHOLE_SCREEN, bounds: Area = WHOLE_SCREEN) -> str:
    """The volume bar: the level in dB over a bar filled to the Hyperion's percentage. In the
    bottom black bar if it fits there, else at the bottom of the picture. `area` is the picture,
    `bounds` the part of the output that lands on the screen."""
    w, h, pad = 520, 72, 22
    left, _, right, bottom = area
    x = (left + right) / 2 * WIDTH - w / 2
    bar = (bounds[3] - bottom) * HEIGHT
    y = bottom * HEIGHT + (bar - h) / 2 if bar >= h + BAR_ROOM else max(bounds[1] * HEIGHT, bottom * HEIGHT - h - 36)
    value = "Muted" if muted else f"{db:.1f} dB".replace("-", "−")
    fill = (w - 2 * pad) * max(0, min(100, percent)) / 100
    events = [
        _box(x, y, w, h, PANEL, PANEL_ALPHA),
        _words(x + pad, y + 24, 4, 22, BLUE, "Volume"),
        _words(x + w - pad, y + 24, 6, 24, TEXT, value, bold=True),
        _box(x + pad, y + 46, w - 2 * pad, 8, TRACK),
    ]
    if fill >= 1:
        events.append(_box(x + pad, y + 46, fill, 8, TRACK if muted else ACCENT))
    return "\n".join(events)


def card_ass(entries: list[tuple[str, str]], area: Area = WHOLE_SCREEN, corner: str = "top-left",
             bounds: Area = WHOLE_SCREEN) -> str:
    """Cards in a top corner, one under the other: each a small title over a line. In the top black
    bar if they all fit there, else just inside the picture. In the right corner they line up on
    their right edges; their words stay left-aligned inside them. `area` is the picture, `bounds`
    the part of the output that lands on the screen."""
    pad, gap = 16, CARD_GAP
    stack = len(entries) * (CARD_HEIGHT + gap) - gap
    bar = (area[1] - bounds[1]) * HEIGHT
    y = bounds[1] * HEIGHT + (bar - stack) / 2 if bar >= stack + BAR_ROOM else area[1] * HEIGHT + 28
    events = []
    for title, line in entries:
        w = max(_width(line, 21), _width(title, 16)) + 2 * pad
        x = area[2] * WIDTH - 40 - w if corner == "top-right" else area[0] * WIDTH + 40
        h = CARD_HEIGHT
        events += [
            _box(x, y, w, h, PANEL, CARD_ALPHA),
            _words(x + pad, y + 20, 4, 16, DIM, title),
            _words(x + pad, y + 44, 4, 21, SOFT, line),
        ]
        y += h + gap
    return "\n".join(events)


def audio_line(signal: AudioSignal, mode: str) -> str:
    line = signal.describe()
    name = MODE_NAMES.get(mode.lower(), mode)
    return f"{line} · {name}" if name else line


class OsdInfo:
    """Keeps the volume bar and the info cards on screen for their few seconds."""

    def __init__(self, send: Send, volume: bool = True, audio: bool = True, video: bool = True,
                 area: Callable[[], Area] = lambda: WHOLE_SCREEN, corner: str = "top-left",
                 bounds: Callable[[], Area] = lambda: WHOLE_SCREEN):
        self._send = send
        self.corner = corner
        self._area = area  # where the picture is on the output right now
        self._bounds = bounds  # where the screen is on the output
        self.show_volume, self.show_audio, self.show_video = volume, audio, video
        self._cards: dict[str, tuple[str, str, float]] = {}  # kind -> (title, line, until)
        self._volume_task: asyncio.Task | None = None
        self._card_task: asyncio.Task | None = None

    def configure(self, volume: bool, audio: bool, video: bool, corner: str | None = None) -> None:
        self.show_volume, self.show_audio, self.show_video = volume, audio, video
        self.corner = corner or self.corner

    # ------------------------------------------------------------------ what changed

    def volume(self, percent: int, db: float, muted: bool) -> None:
        if not self.show_volume:
            return
        self._restart(self._volume_task)
        self._volume_task = asyncio.get_running_loop().create_task(
            self._hold(VOLUME_ID, volume_ass(percent, db, muted, self._area(), self._bounds()), VOLUME_SECONDS), name="osd volume")

    def audio(self, signal: AudioSignal, mode: str) -> None:
        if self.show_audio:
            self._card("audio", "Audio", audio_line(signal, mode))

    def video(self, label: str) -> None:
        if self.show_video:
            self._card("video", "Video", label)

    async def clear(self) -> None:
        for task in (self._volume_task, self._card_task):
            self._restart(task)
        self._cards.clear()
        await self._send(VOLUME_ID, None)
        await self._send(CARD_ID, None)

    # ------------------------------------------------------------------ drawing

    @staticmethod
    def _restart(task: asyncio.Task | None) -> None:
        if task and not task.done():
            task.cancel()

    async def _hold(self, overlay: int, ass: str, seconds: float) -> None:
        await self._send(overlay, ass)
        await asyncio.sleep(seconds)
        await self._send(overlay, None)

    def _card(self, kind: str, title: str, line: str) -> None:
        self._cards.pop(kind, None)  # a newer one goes to the bottom of the stack
        self._cards[kind] = (title, line, time.monotonic() + CARD_SECONDS)
        self._restart(self._card_task)
        self._card_task = asyncio.get_running_loop().create_task(self._show_cards(), name="osd cards")

    async def _show_cards(self) -> None:
        while self._cards:
            now = time.monotonic()
            self._cards = {k: v for k, v in self._cards.items() if v[2] > now}
            if not self._cards:
                break
            entries = [(title, line) for title, line, _ in self._cards.values()]
            await self._send(CARD_ID, card_ass(entries, self._area(), self.corner, self._bounds()))
            await asyncio.sleep(min(until for _, _, until in self._cards.values()) - now)
        await self._send(CARD_ID, None)
