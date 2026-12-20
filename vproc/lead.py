"""How far ahead of the picture vproc knows each frame's peak.

dlcap measures every frame as it goes into the FIFO and reports it straight away (its "frame"
event), while mpv still holds the frame for a while before showing it. Whatever vproc wants to do
about a frame before it's on screen, such as resetting the tone mapping ahead of a highlight that
would otherwise clip, has to fit in that gap, so this measures it.

Each frame's report is kept with when it reached vproc. Now and then mpv is asked which frame it's
showing (the rawvideo demuxer numbers frames from 0, 1/fps apart). The lead is the time between
that frame's report arriving and it being on show. mpv was asked at some point during the frame's
time on screen, half a frame after it started on average, so half a frame comes off each reading.
"""

from __future__ import annotations

from collections import OrderedDict, deque
from typing import Any

KEPT_FRAMES = 600  # reports kept to match with what mpv shows: 10 s at 60 fps
LEAD_READINGS = 15  # leads kept, one per capture stats event (every 2 s): half a minute


class PeakLead:
    def __init__(self) -> None:
        self._segment: int | None = None
        self._arrived: OrderedDict[int, float] = OrderedDict()  # frame number: when its report came
        self._leads: deque[float] = deque(maxlen=LEAD_READINGS)  # seconds
        self._transits: deque[float] = deque(maxlen=KEPT_FRAMES)  # seconds from dlcap writing to vproc

    def reset(self, segment: int | None) -> None:
        """Starts again for a newly loaded segment."""
        self._segment = segment
        self._arrived.clear()
        self._leads.clear()
        self._transits.clear()

    def add(self, segment: Any, frame: Any, written_at: Any, arrived: float) -> None:
        """A frame's report from dlcap: its segment, the frame (with its number "n" in the segment),
        when dlcap wrote it (its clock is the same monotonic clock as ours) and when it got here."""
        if segment != self._segment or not isinstance(frame, dict) or not isinstance(frame.get("n"), int):
            return
        self._arrived[frame["n"]] = arrived
        while len(self._arrived) > KEPT_FRAMES:
            self._arrived.popitem(last=False)
        if isinstance(written_at, (int, float)) and 0 <= arrived - written_at < 10:
            self._transits.append(arrived - written_at)

    def shown(self, segment: int, number: int, at: float, frame_seconds: float) -> None:
        """mpv was showing frame `number` of `segment` at `at`."""
        arrived = self._arrived.get(number) if segment == self._segment else None
        if arrived is not None:
            self._leads.append(at - arrived - frame_seconds / 2)

    def seconds(self) -> float | None:
        """How long a frame's report comes before the frame is on show (the median reading), or None
        before mpv has been asked."""
        if not self._leads:
            return None
        return sorted(self._leads)[len(self._leads) // 2]

    def to_dict(self) -> dict[str, Any] | None:
        if not self._leads:
            return None
        leads = sorted(self._leads)
        transits = sorted(self._transits)
        return {
            "lead_ms": round(1000 * leads[len(leads) // 2]),  # the median, so one odd reading can't sway it
            "lowest_ms": round(1000 * leads[0]),
            "transit_ms": round(1000 * transits[len(transits) // 2], 1) if transits else None,
            "readings": len(leads),
        }
