# Roadmap

What's planned for mpv-vproc-web, roughly in the order it's expected to arrive. Plans change: this is a
direction, not a promise. What has already shipped is in `CHANGELOG.md`.

## Next: picture quality

- **Highlight protection for dimming projectors**: projectors that dim their light source in dark scenes can
  crush highlights that the tone mapping placed for full brightness. vproc would leave headroom for them.
- **Subtitle-aware peak detection**: bright subtitles burned in by the player raise the measured peak and dim
  the film around them. vproc would leave the subtitle area out of the measurement.
- **Tone-curve controls**: expose the tone curve's shape parameters, each with an explanation.

## Calibration

The calibration LUT per preset, test patterns and the screen's measured peak and contrast arrived in 0.3.0.

- **Test-pattern generator**: let calibration software show its patterns through vproc, so the whole chain is
  measured, not just the display.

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
  Vulkan on NVIDIA.

## Output

- **HDR10 output**: for HDR TVs and projectors, send HDR with metadata describing the processed picture, so the
  display's own HDR mode can take over where it does a good job.

## Picture shape

vproc finds the picture's shape and fills the screen with windowboxed pictures (0.3.0). Still to come:

- **Shot-by-shot framing**: for videos whose picture changes shape from shot to shot inside the frame (online
  videos, trailers, TV with windowboxed inserts), crop and enlarge each shot to fill the screen, re-deciding
  shortly after every cut instead of over 30 seconds. A mode you choose, since deciding fast risks a wrong zoom
  on dark shots; it keeps the current framing when unsure. Two options with it:
  - **Keep subtitles**: captions that sit in a black bar stay in view under the enlarged picture instead of
    being cropped off.
  - **Stretch to fill**: stretch the picture slightly out of shape to fill the screen completely, with a limit
    so faces don't look wide. Off by default.
- **Scope screens**: presets for 2.35:1 and 2.40:1 screens (zoom, shift and masking), switched automatically from
  the detected shape, and lens memory for projectors that have it.

## Geometry correction

Small corrections done on the graphics card, for setups the projector's own adjustments can't fully fix.

- **8-point geometry correction**: move the picture's four corners and the middle of each edge, to correct
  keystone (a trapezoid picture from a tilted projector) and bowed edges (pincushion or barrel, as on curved
  screens), lined up against a grid pattern. Digital correction softens fine detail slightly, so it's for what
  physical alignment and lens shift leave over.
- **Colour fringe correction**: shift the red and blue images by fractions of a pixel to cancel a projector's
  convergence error, for cleaner edges on text and fine detail.

## Automation

- **Home Assistant**: vproc's status and controls (presets, game mode, test patterns, the picture's shape) as
  Home Assistant entities.
- **Automatic game mode**: switch it from the AV processor's selected input, where the processor can say.

## Security and platforms

- **Signed images**: sign the container images published on GitHub, so you can check an image was built from
  this repository before running it.
- **Unraid**: a guide to running vproc in a virtual machine with the graphics card and capture card passed
  through.

## Ideas welcome

Have a feature in mind? Open an issue on GitHub describing what you'd like it to do and why.
