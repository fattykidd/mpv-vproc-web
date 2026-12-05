"""The Simple picture controls: six plain sliders over the detailed settings.

Each slider is a list of steps. A step is a set of ordinary picture settings, so
moving a slider writes the same values Advanced shows, and the two can never
disagree. Position 0 is the recommended starting point; the web page works out
where each slider stands by finding the step that matches the active preset.

Brightness and Shadows are relative to the screen itself (its measured peak and
contrast, from System settings), so 0 always means "as the screen really is".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .settings import Value, validate_values

STEPS = 5  # each side of 0, unless a control says otherwise


@dataclass(frozen=True)
class Control:
    name: str
    label: str
    help: str  # one line under the name
    about: str  # what it changes underneath, shown on hover or tap
    lower: str  # what moving left does, a few words
    higher: str  # what moving right does
    steps: tuple[dict[str, Value], ...]
    zero: int  # index of the step at position 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "label": self.label, "help": self.help, "about": self.about,
            "lower": self.lower, "higher": self.higher, "steps": [dict(s) for s in self.steps],
            "zero": self.zero, "minimum": -self.zero, "maximum": len(self.steps) - 1 - self.zero,
        }


def _scaled(base: float, n: int, per_step: float) -> float:
    return base * 2 ** (n * per_step)


def _clamp(value: float, low: int, high: int) -> int:
    return max(low, min(high, round(value)))


def controls(screen_peak: float, screen_contrast: int) -> list[Control]:
    """The six controls, with Brightness and Shadows built around this screen."""
    span = range(-STEPS, STEPS + 1)

    brightness = tuple({"target-peak": _clamp(_scaled(screen_peak, -n, 0.15), 10, 10000)} for n in span)
    # A higher assumed contrast lifts the shadows: BT.1886 then expects a deeper black and sends
    # brighter near-black levels. So "deeper" (right) means a lower assumed contrast.
    shadows = tuple({"target-contrast": _clamp(_scaled(screen_contrast, -n, 0.4), 10, 1_000_000)} for n in span)
    percentiles = (99.0, 99.5, 99.8, 99.9, 99.95, 99.995, 100.0)
    recovery = (0.0, 0.05, 0.1, 0.15, 0.2, 0.3, 0.45, 0.6, 0.8, 1.0, 1.2)
    decay = (100.0, 70.0, 50.0, 35.0, 25.0, 20.0, 15.0, 10.0, 7.0, 5.0, 3.0)
    low = (2.0, 1.8, 1.6, 1.4, 1.2, 1.0, 0.9, 0.8, 0.7, 0.6, 0.5)
    high = (6.0, 5.4, 4.8, 4.2, 3.6, 3.0, 2.7, 2.4, 2.1, 1.8, 1.5)

    found = [
        Control(
            "brightness", "Brightness", "Makes HDR films brighter or darker overall.",
            (f"Sets Display peak (target-peak), the brightness the tone mapping assumes the screen has. "
             f"At 0 it is your Screen peak ({screen_peak:g} nits, in System settings); each step right "
             f"lowers it about 10 %, so the tone mapping places everything higher and the picture looks "
             f"brighter, and each step left raises it. HDR sources only."),
            "darker", "brighter", brightness, STEPS),
        Control(
            "highlights", "Highlights", "Trades the brightest detail for a brighter picture.",
            ("Sets Peak percentile (hdr-peak-percentile): how much of each frame's brightest light the peak "
             "measurement may ignore. At 0 it skips only the brightest 0.005 %, tiny specks like sun glints. "
             "Left ignores more (down to 1 %), so the picture is brighter but those highlights clip to white; "
             "right (+1) counts every pixel. HDR sources only."),
            "brighter, clips more", "every highlight",
            tuple({"hdr-peak-percentile": p} for p in percentiles), 5),
        Control(
            "shadows", "Shadows", "Opens up or deepens the darkest parts.",
            (f"Sets Display contrast (target-contrast), which tells the gamma curve where the screen's "
             f"black sits. At 0 it is your Screen contrast ({screen_contrast:,}:1, in System settings). "
             f"Left assumes a deeper black, so near-black detail is sent brighter and shadows open up; "
             f"right assumes a greyer black, so shadows are sent darker and look deeper. Each step is "
             f"about a third more or less contrast."),
            "more open", "deeper", shadows, STEPS),
        Control(
            "punch", "Punch", "Adds or removes fine local contrast.",
            ("Sets Contrast recovery (hdr-contrast-recovery), which puts back the fine detail and contrast "
             "that compressing highlights takes out. At 0 it is 0.3, a subtle amount; left down to 0 (none, "
             "the softest look), right up to 1.2. High values can add halos round bright edges. HDR sources "
             "only."),
            "softer", "punchier", tuple({"hdr-contrast-recovery": r} for r in recovery), STEPS),
        Control(
            "colour", "Colour", "Softer or richer colour.",
            ("Sets Saturation (saturation), applied after tone mapping: each step is 5 points on its −100 to "
             "+100 scale. 0 leaves colour exactly as mastered."),
            "softer", "richer", tuple({"saturation": n * 5} for n in span), STEPS),
        Control(
            "adaptation", "Adaptation", "How quickly brightness follows the scene.",
            ("Sets three peak-detection settings together: Peak decay rate (hdr-peak-decay-rate, how many "
             "frames the measured peak is smoothed over) and the two Scene thresholds "
             "(hdr-scene-threshold-low and hdr-scene-threshold-high, how big a change counts as a new scene). At 0 they are 20 "
             "frames, 1.0 and 3.0. Left is smoother and slower, so brightness rarely 'breathes' but takes "
             "longer after a cut; right follows quickly. HDR sources only."),
            "smoother", "quicker",
            tuple({"hdr-peak-decay-rate": d, "hdr-scene-threshold-low": lo, "hdr-scene-threshold-high": hi}
                  for d, lo, hi in zip(decay, low, high, strict=True)), STEPS),
    ]
    for control in found:  # every step must be a value the settings accept
        for step in control.steps:
            validate_values(step)
    return found
