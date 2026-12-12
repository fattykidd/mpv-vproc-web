import math

import pytest

from vproc.live import pq_to_nits
from vproc.recorder import MAX_SECONDS, PEAK_SETTINGS, Recorder, _nits_to_pq, detect_peaks

SETTINGS = dict(PEAK_SETTINGS)


def level(nits: float) -> int:
    """The limited-range sample level for a luminance, as dlcap reports it."""
    return round(64 + 876 * _nits_to_pq(nits))


def frame(n: int, peak_nits: float, avg_nits: float, lit: float = 1.0, cut: bool = False) -> dict:
    return {"n": n, "samples": 1000, "top": [level(peak_nits)] * 64, "avg": round(10000 * _nits_to_pq(avg_nits)),
            "lit": round(1000 * lit), "cut": cut}


def test_the_peak_is_smoothed_over_the_decay_rate():
    # A steady scene, then its brightest frames jump without a cut (the average hardly moves).
    frames = [(0.5, 0.3, 1.0)] * 10 + [(0.6, 0.3, 1.0)] * 40
    peaks = detect_peaks(frames, SETTINGS)
    assert peaks[9] == pytest.approx(0.5)
    # After one decay period it has come about 63 % of the way.
    assert peaks[10 + 19] == pytest.approx(0.5 + 0.1 * (1 - math.exp(-1)), abs=0.003)
    # With no smoothing it follows at once.
    assert detect_peaks(frames, {**SETTINGS, "hdr-peak-decay-rate": 0})[10] == pytest.approx(0.6)


def test_a_cut_resets_the_peak_at_once():
    # The average jumps by far more than the high threshold (3 % of the PQ scale).
    frames = [(0.4, 0.2, 1.0)] * 30 + [(0.7, 0.4, 1.0)] * 5
    assert detect_peaks(frames, SETTINGS)[30] == pytest.approx(0.7, abs=1e-6)
    # With the scene thresholds off, the same cut is smoothed like any change.
    off = {**SETTINGS, "hdr-scene-threshold-low": 0}
    assert detect_peaks(frames, off)[30] < 0.42


def test_black_bars_and_black_frames():
    # A jump in the average counts for less when little of the frame is lit: the same jump that
    # resets a full frame's peak only partly resets a letterboxed sliver's.
    def jump(lit):
        return detect_peaks([(0.4, 0.2, lit)] * 30 + [(0.7, 0.3, lit)] * 5, SETTINGS)[30]
    assert jump(1.0) == pytest.approx(0.7, abs=1e-6)
    assert 0.41 < jump(0.2) < 0.69
    # A black frame measures as black.
    assert detect_peaks([(0.5, 0.3, 0.0)], SETTINGS) == [0.0]


def recording(peaks: list[float], fps: float = 24.0, average: float | None = None) -> Recorder:
    r = Recorder()
    r.start(fps, False, SETTINGS, 100.0)
    r.add_frames([frame(n, p, average if average is not None else p / 10) for n, p in enumerate(peaks)])
    return r


def test_replay_matches_a_recording_made_by_the_same_model():
    peaks = [300.0] * 48 + [1000.0] * 48 + [200.0] * 48
    r = recording(peaks)
    # Readings from mpv, one a frame, of exactly what the model makes of these frames.
    _, curve = r._model(r.settings)
    for n in range(len(peaks)):
        r.add_curve(n, curve[n])
    r.stop()
    out = r.replay(SETTINGS)
    assert out["match_pq_percent"] == pytest.approx(0.0, abs=0.1)
    assert out["clipped"]["recorded"] == out["clipped"]["model"] == out["clipped"]["replayed"]
    assert out["series"][0]["t"] == 0 and len(out["series"]) == len(peaks)
    assert sum(p["cut"] for p in out["series"]) == 0


def test_slower_smoothing_clips_more_highlights():
    # A highlight that brightens while the scene's average stays put: slower smoothing leaves the
    # curve further behind.
    peaks = [200.0] * 24 + [200.0 + 3 * i for i in range(96)]
    r = recording(peaks, average=20.0)
    r.stop()
    quick = r.replay({**SETTINGS, "hdr-peak-decay-rate": 5})["clipped"]["replayed"]["frames"]
    slow = r.replay({**SETTINGS, "hdr-peak-decay-rate": 100})["clipped"]["replayed"]["frames"]
    assert slow > quick


def test_replay_lifts_the_model_to_meet_mpv():
    # mpv measures each pixel's brightest colour, so its curve sits a little above what dlcap's
    # samples make of the same frames: the replay finds that lift and uses it.
    peaks = [300.0] * 48 + [300.0 + 10 * i for i in range(48)] + [200.0] * 48
    r = recording(peaks, average=30.0)
    _, curve = r._model(r.settings, 0.005)
    for n in range(len(peaks)):
        r.add_curve(n, curve[n])
    r.stop()
    out = r.replay(SETTINGS)
    assert out["lift_pq_percent"] == pytest.approx(0.5)
    assert out["match_pq_percent"] == pytest.approx(0.0, abs=0.1)
    assert out["clipped"]["recorded"] == out["clipped"]["model"]
    # With nothing from mpv to match, nothing is lifted.
    assert recording(peaks).replay(SETTINGS)["lift_pq_percent"] == 0


def test_faster_smoothing_moves_the_curve_more_within_shots():
    # One shot whose highlights flicker: a quick curve follows them up and down (pumping); a slow
    # one holds steady. A cut moving the curve doesn't count.
    peaks = [600.0 + (150 if (i // 6) % 2 else 0) for i in range(240)]
    r = recording(peaks, average=40.0)
    r.stop()
    quick = r.replay({**SETTINGS, "hdr-peak-decay-rate": 5})["movement"]
    slow = r.replay({**SETTINGS, "hdr-peak-decay-rate": 100})["movement"]
    assert quick["replayed"] > quick["model"] > slow["replayed"] > 0
    assert quick["model"] == slow["model"]


def test_a_recording_stops_when_full_and_survives_a_download():
    r = Recorder()
    r.start(1.0, False, SETTINGS, 100.0)
    r.add_frames([frame(n, 500, 50) for n in range(MAX_SECONDS + 5)])
    assert not r.recording and r.ended == "full"
    r.add_curve(3, 450.0)  # ignored once stopped

    copy = Recorder()
    copy.load(r.export())
    assert copy.frames == r.frames and copy.fps == 1.0 and copy.settings == r.settings
    assert copy.replay(SETTINGS)["seconds"] == pytest.approx(r.seconds())
    with pytest.raises(ValueError):
        copy.load({"format": 99})


def test_nothing_to_replay():
    with pytest.raises(ValueError):
        Recorder().replay(SETTINGS)


def test_levels_round_trip():
    assert pq_to_nits(_nits_to_pq(1000)) == pytest.approx(1000, rel=1e-6)
