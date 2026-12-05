# Roadmap

What's planned for mpv-vproc-web, roughly in the order it's expected to arrive. Plans change: this is a
direction, not a promise. What has already shipped is in `CHANGELOG.md`.

## Next: display calibration

The calibration LUT per preset, test patterns, the screen's measured contrast (*Screen contrast*) and the Simple
controls arrived in 0.3.0. Still to come:

- **Test-pattern generator**: let calibration software show its patterns through vproc, so the whole chain is
  measured, not just the display.
- **Tone-curve controls**: expose the tone curve's shape parameters, each with an explanation.

## Smoother playback

The source and the display each run on their own clock. vproc now measures the source's (the **Source clock**
reading); these close the remaining gap on the display side.

- **Frame-queue tuning**: expose libplacebo's frame-queue settings that absorb small timing differences.
- **Frame blending for repeats**: when the clocks drift a frame apart, blend neighbouring frames instead of
  showing one twice, so the correction can't be seen.
- **Output refresh trimming**: run the display at a custom refresh rate that matches the source's measured rate
  exactly, so the clocks never drift apart. The most involved item: it depends on custom display modes through
  Vulkan on NVIDIA.

## Scope screens

vproc now finds the picture's shape and fills the screen with windowboxed pictures (0.3.0). Still to come:

- Presets for 2.35:1 and 2.40:1 screens (zoom, shift and masking), switched automatically from the detected shape,
  and lens memory for projectors that have it.

## Automation

- **Home Assistant**: vproc's status and controls (presets, game mode, test patterns, the picture's shape) as
  Home Assistant entities.
- **Automatic game mode**: switch it from the AV processor's selected input, where the processor can say.

## Platforms and documentation

- **Unraid**: a guide to running vproc in a virtual machine with the graphics card and capture card passed
  through.

## Ideas welcome

Have a feature in mind? Open an issue on GitHub describing what you'd like it to do and why.
