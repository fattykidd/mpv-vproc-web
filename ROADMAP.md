# Roadmap

What's planned for mpv-vproc-web, roughly in the order it's expected to arrive. Plans change: this is a
direction, not a promise. What has already shipped is in `CHANGELOG.md`.

## Next: picture quality

Dimming a Sony projector's laser for dark scenes, with the tone mapping told how much light is gone, arrived in
0.7.1. Look-ahead (holding a few frames so each frame's peak is known before it's shown) and Guard highlights
(rolling off only the highlights of a frame the tone curve hasn't caught up to) arrived in 0.8.0, and the next
release brings the laser up as soon as a bright frame is measured, ahead of it with a Look-ahead.

- **Tuning the highlight guard**: where its roll-off starts, and whether a large bright area wants different
  handling from a small hot spot, from what it does on real films.
- **Subtitle-aware peak detection**: bright subtitles burned in by the player raise the measured peak and dim
  the film around them. vproc would leave the subtitle area out of the measurement.
- **Tone-curve controls**: Knee adaptation arrived in 0.5.0; expose the tone curve's other shape parameters,
  each with an explanation.

## Calibration

The calibration LUT per preset, test patterns and the screen's measured peak and contrast arrived in 0.3.0. The
next release lets calibration software show its patches through vproc (DisplayCAL, Calman, ColourSpace and others
that drive a Resolve display).

- **HCFR as a pattern source**: the same for HCFR, which drives its patterns another way.
- **Calibration sets**: measurements and the LUT made from them kept together per projector mode, to choose from
  rather than re-upload.

## Smoother playback

The source and the display each run on their own clock. vproc now measures the source's (the **Source clock**
reading); these close the remaining gap on the display side.

- **True 24 fps on more projectors**: some projectors offer 24.000 Hz only at 4096×2160. vproc would use that
  mode for 24 fps films, scaled to the 16:9 area, instead of the nearest 23.976 Hz.
- **Frame-queue tuning**: expose libplacebo's frame-queue settings that absorb small timing differences.
- **Frame blending for repeats**: when the clocks drift a frame apart, blend neighbouring frames instead of
  showing one twice, so the correction can't be seen.
- **Output refresh trimming**: run the display at a custom refresh rate that matches the source's measured rate
  exactly, so the clocks never drift apart. The most involved item: it depends on custom display modes through
  Vulkan on NVIDIA. The display probe (`python3 -m vproc.displayprobe`, in the next release) asks the driver for
  such a mode: NVIDIA's driver refuses (tested with a Sony VPL-XW5000ES), so this waits on a driver that allows it.
  Meanwhile the probe measures the display's real rate, so the repeats and skips can be predicted and hidden.

## Output

- **HDR10 output**: for HDR TVs and projectors, send HDR with metadata describing the processed picture, so the
  display's own HDR mode can take over where it does a good job.

## Picture shape

vproc finds the picture's shape and fills the screen with windowboxed pictures (0.3.0), and enlarges letterboxed
ones within limits you set (0.4.0). Scope screens and anamorphic lenses, NLS, widening narrower pictures, and
moving subtitles from the bars onto the picture arrived in 0.7.0. Still to come:

- **Lens memory**: for projectors that have it, switch the projector's lens memory (zoom, shift and focus) from
  the detected shape, for a scope screen without an anamorphic lens.

## Geometry correction

Small corrections done on the graphics card, for setups the projector's own adjustments can't fully fix.
8-point geometry correction arrived in 0.7.0.

- **Colour fringe correction**: shift the red and blue images by fractions of a pixel to cancel a projector's
  convergence error, for cleaner edges on text and fine detail. For projectors without their own panel
  alignment; those that have it do this better in the projector.

## Automation

Game mode following an AudioControl Hyperion's input (and a source asking for low latency) is in the next release.

- **Home Assistant**: vproc's status and controls (presets, game mode, test patterns, the picture's shape) as
  Home Assistant entities.
- **Automatic game mode for other AV processors**: the same from other processors that can say which input is on.

## Security and platforms

- **Signed images**: sign the container images published on GitHub, so you can check an image was built from
  this repository before running it.
- **Unraid**: a guide to running vproc in a virtual machine with the graphics card and capture card passed
  through.

## Ideas welcome

Have a feature in mind? Open an issue on GitHub describing what you'd like it to do and why.
