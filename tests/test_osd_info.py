import asyncio
import re

from vproc import osd_info
from vproc.hyperion import AudioSignal
from vproc.osd_info import CARD_ID, VOLUME_ID, OsdInfo, audio_line, card_ass, volume_ass


def bar_widths(ass: str) -> list[int]:
    """The widths of the drawn rectangles, in drawing order."""
    return [int(w) for w in re.findall(r"m 0 0 l (\d+) 0", ass)]


def test_volume_bar_shows_db_and_fills_to_the_percentage():
    ass = volume_ass(50, -32.3, False)
    assert "−32.3 dB" in ass and "Volume" in ass
    _panel, track, fill = bar_widths(ass)
    assert fill == round(track / 2)
    muted = volume_ass(50, -32.3, True)
    assert "Muted" in muted and "dB" not in muted
    assert len(bar_widths(volume_ass(0, -127.5, False))) == 2  # nothing filled at 0 %


def test_cards_stack_and_their_words_cant_break_out():
    ass = card_ass([("Video", "2160p23.976 · HDR10 · BT.2020"), ("Audio", "PCM {\\an5}")])
    lines = ass.split("\n")
    assert len(lines) == 6
    tops = [int(y) for y in re.findall(r"\\pos\(40,(\d+)\)\\bord0", ass)]
    assert tops[1] > tops[0]  # the second card under the first
    assert "PCM (/an5)" in ass


def test_audio_line_names_the_mode():
    signal = AudioSignal("Dolby TrueHD Atmos", 48000, 24)
    assert audio_line(signal, "dolby surround") == "Dolby TrueHD Atmos · 48 kHz · 24-bit · Dolby Surround"
    assert audio_line(signal, "") == "Dolby TrueHD Atmos · 48 kHz · 24-bit"


def test_osd_shows_for_a_few_seconds_and_respects_the_switches(monkeypatch):
    monkeypatch.setattr(osd_info, "VOLUME_SECONDS", 0.05)
    monkeypatch.setattr(osd_info, "CARD_SECONDS", 0.05)

    async def scenario():
        sent: list[tuple[int, str | None]] = []

        async def send(overlay, ass):
            sent.append((overlay, ass))

        osd = OsdInfo(send)
        osd.volume(40, -30.0, False)
        await asyncio.sleep(0.01)
        osd.volume(41, -29.3, False)  # a second press keeps the bar up
        await asyncio.sleep(0.01)
        assert [o for o, a in sent] == [VOLUME_ID, VOLUME_ID] and all(a for _, a in sent)
        await asyncio.sleep(0.08)
        assert sent[-1] == (VOLUME_ID, None)

        sent.clear()
        osd.video("2160p23.976 · HDR10")
        osd.audio(AudioSignal("PCM", 48000, 24), "")
        await asyncio.sleep(0.01)
        assert sent[-1][0] == CARD_ID and "HDR10" in sent[-1][1] and "PCM" in sent[-1][1]
        await asyncio.sleep(0.08)
        assert sent[-1] == (CARD_ID, None)

        sent.clear()
        osd.configure(volume=False, audio=False, video=True)
        osd.volume(42, -28.6, False)
        osd.audio(AudioSignal("PCM", 48000, 24), "")
        await asyncio.sleep(0.01)
        assert sent == []
        await osd.clear()
    asyncio.run(scenario())


def test_osd_goes_in_a_black_bar_that_fits_it_else_inside_the_picture():
    def card_tops(ass):
        return [int(y) for y in re.findall(r"\\pos\(40,(\d+)\)\\bord0", ass)]

    def volume_top(ass):
        return int(re.findall(r"\\pos\(\d+,(\d+)\)\\bord0", ass)[0])

    scope = (0.0, 0.128, 1.0, 0.872)  # a 2.39:1 film letterboxed on a 16:9 screen: 92-line bars
    one = card_tops(card_ass([("Video", "1080p24")], scope))
    assert one[0] + 64 < 0.128 * 720  # one card fits the top bar
    two = card_tops(card_ass([("Video", "1080p24"), ("Audio", "PCM")], scope))
    assert two[0] > 0.128 * 720  # two don't: just inside the picture
    assert volume_top(volume_ass(50, -32.0, False, scope)) > 0.872 * 720  # the volume bar fits the bottom bar
    flat = (0.0, 0.04, 1.0, 0.96)  # 1.85:1, thin bars
    assert volume_top(volume_ass(50, -32.0, False, flat)) + 72 < 0.96 * 720
    # A picture moved off centre takes the bar with it.
    left_x = int(re.findall(r"\\pos\((\d+),", volume_ass(50, -32.0, False, (0.0, 0.0, 0.5, 1.0)))[0])
    assert left_x == 320 - 260


def test_cards_can_go_in_the_top_right_corner():
    cards = [("Video", "2160p23.976 · HDR10 · BT.2020"), ("Audio", "PCM · 48 kHz")]
    lefts = [int(x) for x in re.findall(r"\\pos\((\d+),\d+\)\\bord0\\shad0\\1c&H241A16&", card_ass(cards, corner="top-right"))]
    widths = [int(w) for w in re.findall(r"m 0 0 l (\d+) 0", card_ass(cards, corner="top-right"))]
    assert [x + w for x, w in zip(lefts, widths)] == [1280 - 40] * 2  # right edges lined up, 40 in from the edge
    # Inside a picture moved off centre, they follow its right edge.
    moved = card_ass(cards[:1], (0.0, 0.0, 0.8, 1.0), "top-right")
    x = int(re.findall(r"\\pos\((\d+),", moved)[0])
    assert x + int(re.findall(r"m 0 0 l (\d+) 0", moved)[0]) == round(0.8 * 1280) - 40


def test_on_a_scope_screen_everything_stays_on_its_band():
    band = (0.0, 0.128, 1.0, 0.872)  # a scope screen with no lens: the output's middle
    film = band  # a scope film fills it, its bars off the screen
    tops = [float(y) for y in re.findall(r"\\pos\(\d+,([\d.]+)\)", card_ass([("Video", "x")], film, bounds=band))]
    assert min(tops) >= 0.128 * 720  # just inside the picture, not up on the wall
    ys = [float(y) for y in re.findall(r"\\pos\(\d+,([\d.]+)\)", volume_ass(50, -20.0, False, film, band))]
    assert max(ys) <= 0.872 * 720
    narrow = (0.13, 0.128, 0.87, 0.872)  # a 16:9 picture: room at the sides, none above and below
    assert min(float(y) for y in re.findall(r"\\pos\(\d+,([\d.]+)\)", card_ass([("Video", "x")], narrow,
                                                                                 bounds=band))) >= 0.128 * 720
