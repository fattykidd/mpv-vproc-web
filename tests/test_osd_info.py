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
