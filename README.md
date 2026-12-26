<img src="docs/assets/logo.svg" alt="" width="88" align="right">

# mpv-vproc-web

A headless HDR video processor built from a DeckLink capture card (Blackmagic Design), mpv and libplacebo.
It takes HDMI in, tone-maps HDR10/HLG with dynamic per-frame peak detection, scales
with libplacebo's high-quality filters and drives the display directly through Vulkan. No desktop is needed.
You control it from a web page, its HTTP API, or an Unfolded Circle remote.

> **Project page:** [fattykidd.github.io/mpv-vproc-web](https://fattykidd.github.io/mpv-vproc-web/), with a
> tour of the web page and what you need.
>
> **New here?** Follow **[docs/INSTALL.md](docs/INSTALL.md)**: a step-by-step guide from a fresh Linux
> install to a picture on your screen, no programming knowledge needed. Then read
> **[docs/SETTINGS.md](docs/SETTINGS.md)**, which explains every picture setting in plain language: what tone
> mapping is, how the curves differ, which scaler to pick, and the three settings that matter most.

```
 source ─HDMI─▶ DeckLink ──▶ dlcap ──FIFO──▶ mpv (gpu-next / libplacebo) ──Vulkan──▶ HDMI ─▶ projector
                                │                     ▲
                                └── JSON events ──▶ vproc (Python) ──JSON IPC┘
                                                       ▲
                                              web UI / HTTP API
```

* **dlcap** (`capture/`): a small C++ program that captures one DeckLink input with automatic format
  detection. It reads the HDR metadata that arrives with each frame (EOTF, colorspace, mastering display,
  MaxCLL/MaxFALL), which FFmpeg's DeckLink input drops. It streams frames into a fresh FIFO for each
  *segment* (an unbroken run of signal in one format).
* **mpv** reads each segment with its rawvideo demuxer. vproc tags the frames with the source's real
  colorimetry, so libplacebo knows when to tone-map.
* **vproc** (`vproc/`): supervises both processes. It reacts to format changes, signal loss, HDR metadata
  changes and crashes, matches the display refresh rate to the source, switches presets by signal type,
  and serves the UI and API.

## Host setup (once)

The short version for experienced users; [docs/INSTALL.md](docs/INSTALL.md) has every step with commands.

1. **NVIDIA driver** with kernel modesetting enabled: add `nvidia-drm.modeset=1` to the kernel command line.
   Don't run a desktop on the GPU that feeds the display; vproc needs to own that output.
2. **[NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/)** for Docker.
3. **Blackmagic Desktop Video** (the driver). Check that the card appears: `ls /dev/blackmagic`.
   The container uses the host's own `libDeckLinkAPI.so` through a read-only mount.

## Run

```sh
bash scripts/setup-env.sh   # writes .env: VIDEO_GID, RENDER_GID, VPROC_OUTPUT_SIZE, DECKLINK_LIB
docker compose pull
docker compose up -d
docker compose exec vproc python3 -m vproc.doctor
```

This downloads the ready-built image from `ghcr.io/fattykidd/mpv-vproc-web`. To stay on a particular
release instead of the newest, set `VPROC_VERSION` (for example `0.1.0`) in `.env`. To update later:
`docker compose pull && docker compose up -d`. What changed in each release is in `CHANGELOG.md`, and
what's planned is in `ROADMAP.md`.

Then open `http://<host>:8000`. The container uses the host's network directly (so an Unfolded Circle
Remote can find it); if port 8000 is taken on your server, set `VPROC_PORT` in `.env`.

### Building the image yourself

Building needs your own download of the DeckLink SDK from Blackmagic's developer site: set
`DECKLINK_SDK_INCLUDE` in `.env` to its `Linux/include` folder, then add `compose.build.yml`:

```sh
docker compose -f compose.yml -f compose.build.yml up -d --build
```

The first build compiles FFmpeg, libplacebo and mpv from their pinned release tags (`FFMPEG_VERSION`,
`LIBPLACEBO_VERSION`, `MPV_VERSION`), which takes a while. To upgrade one, change its version in `.env` and
rebuild.

`vproc.doctor` ([explained here](docs/INSTALL.md#the-doctor)) checks everything the container depends on: GPU and DRM access, the NVIDIA GBM/Vulkan
pieces, connected displays and their modes, the DeckLink library, devices and driver version, and the mpv
build. For each problem it tells you what to fix on the host.

## Using it

**First-run setup.** The first time the web page opens, a short setup walks through the settings that matter
most: the output size (with the refresh rates your display really offers), your screen's peak and contrast,
the display's gamma, lip sync and the remote. Every step can be skipped, and *Run setup again* in System
settings brings it back.

**Black bars.** vproc finds the picture inside the frame from the black bars over the last 15 seconds (YCbCr
sources) and shows its shape under *Input*, e.g. `Picture 2.39:1`. On a 16:9 screen a letterboxed or
pillarboxed picture already fills as much as it can, so it's left alone. A *windowboxed* picture, with bars on
all four sides, is cropped to fill the screen when *Fill windowboxed pictures* is on (System settings → Display).
It waits for 15 seconds of evidence before cropping, so a title on black isn't mistaken for bars, and uncrops at
once if the picture turns out bigger. In HDR, a dark scene's dark edges never count as bars, however long the
scene lasts: only a reasonably bright frame (over 1 nit on average) can show that the picture is smaller. For videos that change shape from shot to shot (trailers,
online videos), turn on *Reframe every shot* as well: the crop then follows each shot within a couple of
seconds. A bigger picture still shows at once; a smaller one is taken only after 1.5 seconds of frames agree on
it. In HDR, dark frames don't count towards a smaller picture, so a night scene can't zoom the picture in. In
SDR, which isn't measured, a dim shot's edges still don't read as bars: the picture is taken to reach as far as
the capture program has just seen anything lit in it, and a real bar is black throughout.

**Enlarging letterboxed pictures.** A letterboxed picture (bars above and below, like a scope film on a 16:9
screen) can only get bigger by losing a little of its sides or being stretched a little taller. *Enlarge
letterboxed pictures* (System settings → Display) does both, half and half, each up to its own limit: by default
8 % of the width cut off and 5 % of stretch. That fills the screen with a 1.85:1 or 2:1 picture, and takes a
2.39:1 film from 74 % to 85 % of the screen's height. Every change of size eases over half a second. On a scope
screen it does the same for pictures wider than the screen, such as 2.76:1.

**NLS (non-linear stretch).** Enlarging a scope film costs some of its width, cut off left and right, or
stretching it taller, which makes faces look long. With *NLS* (System settings → Display) set to *Gentle* or
*Full*, vproc's own shader leaves the middle of the picture exactly as it is and squeezes in only its outer left
and right parts, so more of the width fits: the picture is then enlarged evenly, keeping its true shape top to
bottom, and stretched only if that isn't enough. *Gentle* squeezes the outer 40 % of each side to at most 80 %
of its width; *Full* the outer half to at most 70 %. On *Fill*, a 2.39:1 film fills a 16:9 screen with no
stretch at all; at the other sizes, the picture is bigger for the same cut. Rows are never touched, so the bars
and subtitles in them stay as they are.

**Widening narrower pictures.** *Widen narrower pictures* (System settings → Display) stretches a picture about
a third narrower than the screen out sideways with the same shader: a 4:3 picture (old TV, older films) on a 16:9
screen, or a 16:9 or 1.85:1 one on a scope screen. It's stretched a little and evenly in the middle and more
towards the edges, so people in the middle keep close to their true shape. *Partly* makes the middle 8 % wider
and fills 90 % of the width; *Fully* makes it 15 % wider and fills it all, with the outermost edges stretched
about 1.75 times. It works whatever NLS is set to, and leaves other shapes alone.

**Scope screens and anamorphic lenses.** *Screen shape* and *Anamorphic lens* (System settings → Display) tell
vproc what the picture lands on; every size, NLS and widening setting then works to that screen.
- *A scope screen with no lens*: set the projector's zoom so a scope film's picture fills the screen, its black
  bars falling above and below it, off the screen. vproc fits everything else into the screen: a 16:9 picture
  at the screen's full height with room at the sides, a 1.85:1 one likewise. Subtitles in a scope film's bottom
  bar would land below the screen, so while there are any the whole picture is shown a little smaller to keep
  them on it. On-screen info and the Picture menu stay on the screen too.
- *An anamorphic lens* left in place for everything: vproc stretches a scope film taller to fill the whole
  picture, for the lens to widen back to its shape, and makes everything else narrower by as much as the lens
  widens it. Set the projector to show the picture as it is, with no stretch or anamorphic mode of its own. The
  screen is taken to be the lens's shape (2.37:1 for a 1.33× lens on a 16:9 projector). On-screen info's text is
  widened by the lens too, for now.

**Subtitles in the bars.** Some players put subtitles in the black bars, where enlarging would push them off the
screen. vproc finds them (the capture program reports, a few times a second, which rows of the frame are lit
right across and which only in scattered strokes, as text is) and keeps them in view. With text in one bar only,
the picture moves a little the other way and keeps its full size; with text in both, it's enlarged only as far as
still fits them. The rows stay kept for 10 minutes after the last subtitle, so the picture doesn't resize with
every line, and a new signal starts afresh. Subtitles aren't mistaken for picture either, so they no longer
make the black-bar detector think the picture got taller. The *Picture* row says when it's keeping subtitles.

*Subtitles in the bars* (System settings → Display) can move them instead. On *Move*, the picture keeps its full
size, and the capture program copies the subtitles out of the bottom bar onto the bottom of the picture that's on
screen, a little inside it (a film's signs in the top bar onto its top), before the frame reaches mpv. Each letter
brings its dark outline, so it reads on a bright picture, and the bar's black is left behind. Text moves only when
it would be off the screen, so a picture at its own size shows its subtitles where the player put them. It suits a
scope screen best, where the bars are off the screen altogether.

Two things are never moved. A subtitle too tall for the bar has its first line over the picture: the capture
program spots that line (the subtitle's own white against its black outline, letter after letter) and leaves the
frame alone, and vproc keeps that bar's subtitles in view the old way for the next 10 minutes, so the lines stay in
order and the picture doesn't change size from one subtitle to the next. And a player's own on-screen display over
the bars (its progress line lit right across) is never taken for subtitles.

One thing to know with *Move*: vproc learns which rows to move from the text it sees, and forgets them after 30
seconds without any. Dialogue subtitles follow one another closely enough that it never forgets. But subtitles far
apart, such as forced ones for a few lines of another language, each start in the bar, off the screen, for a
fraction of a second (a fifth to half of one) before they're moved up.

The remote's *Picture size* select changes this while you watch: *Off*, *Small* (4 % cut, 2.5 % stretch),
*Medium* (8 %, 5 %), *Large* (12 %, 6 %) or *Fill* (up to 25 %, 8 %: a scope film fills the screen). At each step
the picture goes back to its whole, unenlarged self for a few seconds, with what would be cut off darkened and a
border around what stays, so you can see what you'd lose before it resizes. It's for the programme in front of you: a new signal (another input,
lost signal, or a change of format) goes back to System settings. Map *select next* and *select previous* to two
buttons in an activity to step it up and down, or just *select next* to one button to cycle through the sizes.

**Calibration LUTs.** If you calibrate your display with a meter, upload the 3D LUT (`.cube`) your
calibration software makes under *Display → Display 3D LUT*, and choose it for the preset. It's applied as the
very last step, so make it for the same primaries and gamma as the preset's *Display* settings. Each preset can
have its own: an SDR and an HDR preset, or one per projector mode. LUTs are kept in the data volume's `luts`
folder; a file is checked before it's kept, and one that goes missing is skipped rather than blanking the picture.

**Test patterns.** *Test pattern* under Tools (or the remote's *Test pattern* select) shows a pattern in place
of the source: black level, white level, a grey ramp, colour bars and a full white field to measure peak
brightness. They pass through the same processing as a source, like a test disc would, and a note on screen says
what to look for. Choose *Off* to go back to the source. They work without a source connected too.

**Pattern generator.** Calibration software can show its own patches through vproc, the way it would through a
source, so a meter reads the projector exactly as vproc drives it. vproc connects to the software on port 20002:
in the software, choose *Resolve* as the display (DisplayCAL), *DaVinci Resolve* as the source (Calman) or
*Network Server* (ColourSpace) and start it listening, then enter that computer's address under Tools ›
*Pattern generator* and press *Connect*. vproc keeps waiting until the software is ready, shows each patch as it
arrives (any colour, window size and background), and goes back to the source when the software finishes. Patches
go out as *SDR · BT.709* or *HDR10 · PQ* (BT.2020), through the active preset's settings. *Leave out the preset's
calibration LUT* (on to start with) measures the projector without it, to make a new LUT; turn it off to measure
through the LUT and check it. To try it without a meter, run `python3 scripts/pattern-test.py` on any computer
and connect to it: it shows a greyscale, the primaries and secondaries, and a white field.

**Presets.** Three presets are created to start with:
* **SDR** for SDR sources.
* **HDR to SDR** for HDR10 and HLG: `spline` tone mapping, dynamic peak detection (99.995th percentile),
  contrast recovery, perceptual gamut mapping, and output in BT.709 / BT.1886 at **100 nits**.
* **HDR Film**, the same with more contrast through the mid-tones (Curve parameter 0.7) and the mid-tones scaled
  down with the highlights (Knee adaptation 0.75): a calmer picture, closer to how films are graded. Choose it
  for HDR10 under *Switch preset by signal type* if you prefer it.

**Game mode.** *Off*, *On* or *Auto*, from the web page; a remote activity's switch sets *On* or *Off*. It lays a
few changes over the active preset (render one frame ahead, lighter scaling, no chroma shader or debanding, quick
HDR adaptation) and never edits the preset itself. Choose which changes it makes under *What game mode changes*;
settings it is overriding are marked *game mode*. Render-ahead is fixed when the output starts, so switching game
mode restarts the output, about a second of black.

A console's own "game" flag (ALLM) doesn't reach the capture card, but an AudioControl Hyperion in front of vproc
knows which input it's on and reads that flag on it. With *Auto*, vproc asks the Hyperion every two seconds (it
needs its address under System settings → On-screen info) and turns game mode on while it's on one of the inputs
you tick as *Game inputs*, or while the source on it asks for low latency, and off again when it switches away.
Ticking the console's input is what works everywhere: a console only sends ALLM when the screen's EDID says it
understands it, and the one a Hyperion gives its inputs may not. If the Hyperion can't be reached, game mode stays
as it is.

By default game mode also shows the picture as it comes (no enlarging, filling, widening or subtitle moving), turns
off vproc's own shaders (NLS, widening, 8-point geometry) and leaves the laser alone (no dimming), so nothing is
added on top of capture, mpv and the graphics card. Two more choices start off: *Fastest scaling* (bilinear
everywhere, softer) and *Fixed tone mapping* (HDR from the game's metadata instead of measuring each frame, which
many games get wrong). That's as close to passthrough as vproc gets; the capture and output delay itself stays, so
for none at all, send the console around vproc, for example from a second output of your HDMI splitter.

**Simple controls.** The **Simple** tab has six sliders: *Brightness*, *Highlights*, *Shadows*, *Punch*,
*Colour* and *Adaptation*. Each moves one or more of the detailed settings under the other tabs (hover over a
name to see exactly which), so Simple and the detailed settings always agree. 0 is the recommended starting
point; a slider shows *custom* when the detailed settings sit between its steps. *Brightness* and *Shadows*
start from your screen's real peak and contrast (*Screen peak* and *Screen contrast* in System settings).

With *Switch preset by signal type* on, vproc picks the right preset as soon as the input changes. Every
change in the UI applies live and is saved to the active preset.

**Tune for your screen first.** Set *Display peak (nits)* to your projector's measured peak in its
calibrated mode. Set *Display primaries* / *Display transfer* to the gamut and gamma it's calibrated to
(for example `bt.2020` + `gamma2.4` in a wide-gamut mode). Those three settings matter more than anything
else. *Visualize curve* draws the tone curve and the measured peak over the picture.

**Live view** graphs what the tone mapping measures over the last minute while an HDR source plays: each
scene's peak (what it maps down to your display) and average, against your display's peak and the source's
brightest pixel. It shows how a film's brightness moves and what Brightness, Highlights and Adaptation do to it.
*Show curve on screen* turns on *Visualize curve* for the active preset. *Compare live* (HDR only, also a button on
the remote) shows the picture without tone mapping, to see what the curve is doing: everything up to the screen's
peak as mastered, anything brighter cut off, with contrast recovery and highlight protection off too. The light
output and dimming stay as they are, so only the curve changes. It goes back to the curve when pressed again, after
a minute, or when the signal stops being HDR; the page counts down, and a label on screen says which you're seeing.
*Freeze & split* (also a remote button) freezes the frame and shows it split down the middle: without tone mapping
on the left, tone mapped on the right, both rendered from the same frame with your settings, LUT and light, and
labelled on screen. The laser holds still while it's frozen. Press it again to go back to the source. With an SDR
signal, both say on screen that they need HDR.

Under the graph, **Highlights over the curve** counts frames whose own peak was more than 10 % over the peak the
tone mapping used for them, so their brightest highlights clipped. The measurement is smoothed over a few frames,
so a scene that brightens without a cut can get ahead of it. The capture program measures every frame's peak (at
the same Peak percentile as the tone mapping), and vproc lines that up, frame by frame, with the peak mpv used to
show it. Each run of clipped frames is also logged, with when it happened into the signal. That
measurement is the thin amber line on the graph and the *Frame peak* figure: where it runs well above *Scene peak*,
the curve was behind. A frame only counts when it's also brighter than the display's own peak, since a curve set
for a dimmer scene has nothing to compress below that.

**Peak lead** (in the Output panel) is how long before mpv shows a frame vproc already has that frame's peak: the
time there is to act on a highlight before it's on screen. Without help it's about a frame. **Look-ahead**
(System settings → Input, or `VPROC_LOOKAHEAD`: 0, 1, 2 or 4 frames) has the capture program hold that many
frames back after measuring them, adding a frame of lead and a frame of delay for each; the lip-sync delay follows.
Game mode never uses it. The held frames stay in the capture card's own memory, so if *Missed by card* starts to
count with a longer look-ahead, the card has run short and a shorter one is the fix.

**Guard highlights** (System settings → Input, or `VPROC_HIGHLIGHT_GUARD`) uses that lead. In HDR10, each frame's
peak goes through a model of the tone mapping's peak detection, kept in step with what mpv reports 20 times a
second. When a frame is coming that the smoothed curve won't have caught up to (more than 10 % over it, and over
the display's peak), vproc's highlight shader rolls off just that frame's brightest part, from half the curve's
light up, so its peak lands on the curve's peak instead of past it. Everything below that is left exactly as it
is, so a lamp or an explosion keeps its detail without the rest of the picture dimming, and since mpv measures the
frame after the roll-off, its curve doesn't jump either. That's right for a brief highlight, a flash or a glint,
but a scene that has really got brighter should raise the curve, so a run lasts at most half a second: after
that mpv sees the scene as it is and the curve catches up as usual. It needs a Look-ahead of 2 or more to act in
time. *Highlights over the curve* checks rolled-off frames at the peak the guard gave them, so it counts only real
clipping, and says how often the guard stepped in. Never in game mode.

**Cuts between shots** counts the cuts the capture program finds by comparing each frame, as it arrives, with the
one before, on a 32 × 18 grid that leaves out the black bars: a cut is a sudden change of at least 3.5 %, and at
least twice the change the frame before had, so fast motion and fades don't count. That's low enough for a cut
between two dim night shots, and well above film grain. Each cut is a short tick in the strip under the graph.

**Recorder.** Under Live view, *Record* keeps up to five minutes of an HDR film's measurements, frame by frame:
each frame's peak, average and cuts, with the peak the tone curve used for it and the settings that made it. Change
*Peak decay rate*, the *Scene thresholds* or *Peak percentile*, then *Replay* to see on the same frames what the
curve would have done: how often highlights would have gone over it, and how much it would have moved within shots,
which shows as brightness pumping. Replay runs a model of the tone mapping's peak detection. It first fits the model
to the recording with its own settings (mpv measures each pixel's brightest colour, which reads a little higher than
the capture's samples) and says how closely it then follows what mpv really did, so you know how far to trust it. *Download* saves a recording (attach it to a bug report) and *Load…*
replays one.

Set the display's own gamma to match. With the default *Display transfer* of `bt.1886`, set the projector or
TV to gamma **2.4**. Many picture modes ship with gamma correction **off**, which leaves the panel's native
response (often nearer 2.2): faces and mid-tones then look too bright and flat.

**Refresh-rate matching.** With `VPROC_OUTPUT_SIZE` set, the display mode follows the source: 23.976 → 23.976 Hz,
25 → 50 Hz, and so on (`VPROC_REFRESH_MAP`). Without a signal, or if the display rejects a mode, vproc
uses the output size at its highest refresh rate (or `VPROC_DISPLAY_MODE` if set), not the display's own
"preferred" mode, which on many 4K projectors is 1080p. Rejected modes are remembered and reported in the UI. vproc reads the display's mode list, so a
mode the display doesn't offer (PC monitors rarely do 23.976 Hz) is skipped without a restart. Changing modes restarts mpv, which takes
about a second of black.

When the display's rate is a touch slower than the source's (a 24.000 fps source on a display that only offers
23.976 Hz, or 60 on 59.94), one frame too many arrives every 42 s (or every 17 s at 60) and has to go. The
capture program sees it coming: for some seconds before, the display has no room for the next frame yet, so each
frame waits a little longer in the capture queue than the last. Once frames wait, it lets the next cut's first
frame go, where nobody can see it, instead of one in the middle of a shot. It only ever drops a frame that would
have waited, so the display never runs short and repeats one. A drop still lands mid-shot in a single shot longer
than the gap between drops (or the time frames wait before it). Where frames never wait first, it falls back on
the pace of the drops, learned from the first few. The Capture panel counts these as **Dropped at cuts**, apart
from **Skipped**. A source slower than the display (repeats, not drops) isn't helped.

**True 24 Hz in a wider mode.** Some projectors offer 24.000 Hz only at 4096×2160 (the Sony VPL-XW5000ES
does), so a 24.000 fps source would otherwise play at 23.976 Hz with a frame dropped every 42 s. Turn on
*Wider mode for an exact rate* (Settings › Display, `VPROC_WIDE_MODES=true`) and vproc uses the wider mode
instead, with the picture stretched 6.7 % wider to fill it. Set the projector to fill its panel with that signal,
squeezing it back to the right shape: on a Sony, choose *Aspect › Full 2* while the 4096×2160 signal is showing
(the projector remembers it for that signal). Picture alignment, framing, geometry, test patterns and the pattern
generator all work as they do at 3840×2160. vproc's own on-screen text is drawn at the wider mode's size, so it
looks a little narrower. The Output panel's Mode row says when the picture is stretched.

**Inputs.** 8-, 10- and 12-bit YCbCr 4:2:2 and RGB 4:4:4 are supported, progressive and interlaced (bwdif
deinterlacing). With a card that has several inputs, such as the Quad HDMI Recorder, pick the
input in the web UI (the menu next to **Input**); the choice is kept across restarts. `VPROC_DEVICE` sets the
default: an index, part of the name or `id:<persistent id>` (the doctor lists them). One container processes one
input at a time.

**On-screen info.** For a few seconds when it changes, vproc shows what's playing over the picture: a new video
signal (resolution, frame rate, HDR format and colours) as a card in the top left corner, three seconds after it
starts so the display has synced. With an AudioControl Hyperion's address set under **System settings → On-screen
info** (`VPROC_HYPERION_HOST`), it also shows the Hyperion's volume as a bar at the bottom of the screen while it
changes, in dB, and a new audio format and mode as a card ("Dolby TrueHD Atmos · 48 kHz · 24-bit · Dolby
Surround"). vproc only listens to the Hyperion, as its own web page does, so a change made from anywhere (the
remote, the app or the front panel) shows. Each can be switched off; the Output panel says whether vproc is
hearing the Hyperion. *Where the cards go* puts the cards in the top right instead, clear of a player's own
information in the top left. On a scope film the volume bar and a lone card sit in the black bars, off the picture;
where a bar is too thin to hold them, they sit just inside the picture's edge, wherever it is on screen.

## Unfolded Circle Remote

vproc includes an optional integration driver for the Unfolded Circle Remote Two and Remote 3. It's **off
by default**: while off, nothing is announced on your network and no port is open.

1. In vproc's web page, under **Integrations**, switch **Unfolded Circle Remote** on. It shows
   `On · port 9095` once the driver is running.
2. In the remote's web configurator, open **Integrations → Add new**. *mpv-vproc-web* appears in the list
   of discovered integrations. Select it and finish the setup; there's nothing to enter.
3. Choose the entities you want:

| Entity | Type | What it does |
|---|---|---|
| Picture preset | Select | Pick a preset, or step through them |
| Capture input | Select | Pick the card's input (e.g. one of a Quad HDMI Recorder's four), or step through them |
| Dropped frames | Sensor | Frames lost where they would show: dropped by mpv, skipped during playback, missed by the card ("0 dropped · 0 skipped · 0 missed"). Frames skipped while the output starts up are left out |
| Processing latency | Sensor | vproc's own delay, averaged over half a minute ("≈ 104 ms"); the source's and display's processing come on top |
| Lip-sync offset | Sensor | The offset and the audio delay last sent with it, e.g. `+325 ms · audio 430 ms` |
| Lip-sync offset +10 ms / −10 ms | Buttons | Move the offset 10 ms and send the new audio delay at once; the new value shows on screen for 2 seconds. Saved like a change in **System settings** |
| Input signal | Sensor | e.g. `2160p23.976 · HDR10 · BT.2020 · 4:2:2 10-bit`, or `No signal` |
| Output mode | Sensor | e.g. `3840x2160 @ 23.976 Hz` |
| Auto preset by signal | Switch | Turns automatic SDR/HDR preset switching on or off |
| Test pattern | Select | Shows a test pattern, or *Off* for the source |
| Picture size | Select | How much a letterboxed picture is enlarged: *Off*, *Small*, *Medium*, *Large* or *Fill*, shown on screen as it changes. Stepping goes round from *Fill* back to *Off*. It lasts until the signal changes, then goes back to System settings |
| Game mode | Switch | Turns game mode on or off (sets it to *On* or *Off*). Put *on* in your game activities' start sequence and *off* in the others, or leave it on *Auto* to follow the Hyperion. Its state is game mode's, so it lights up when *Auto* turns it on |
| Game mode setting | Select | *Off*, *On* or *Auto*, for an activity that should put game mode back on *Auto* |
| Dimming | Select | *Dim for dark scenes*: *Off*, *Gentle*, *Normal* or *Strong*, saved as on the Settings page |
| Game mode status | Sensor | What game mode is doing, and with *Auto*, why: *Auto · on · HDMI 3 · PS5* |
| Show signal info | Button | Shows the input signal on screen for 5 seconds |
| Stats overlay | Button | Toggles mpv's statistics overlay |
| Restart video output | Button | Restarts mpv |
| Compare live | Button | Flips the HDR picture between its tone curve and none (back by itself after a minute) |
| Freeze & split | Button | Freezes the frame split, without tone mapping on the left and with it on the right; again to go back |
| Picture menu | Remote | The on-screen picture menu (below), with its own page on the remote's screen |

**Picture menu.** Add the *Picture menu* entity to your watching activity and open its page on the remote's
screen: *Picture menu* at the top opens and closes the menu over the picture, the arrows choose a row and change
it, and *OK* or *Back* closes it. The rows are the picture preset, the Simple controls (Brightness, Highlights,
Shadows, Punch, Colour, Adaptation), the picture size, Picture alignment and Geometry. A change applies at once and is
saved to the active preset, as it would be in the web page. The menu closes by itself after 20 seconds without a key. The physical
buttons keep driving your player; an activity of its own can give them to the menu instead (the entity maps
Menu, the d-pad and Back for that).

**Picture alignment.** Three rows of the Picture menu move the picture across and up or down, and grow
or shrink it, two of the display's pixels a press, for a projector whose picture lands a little off the screen's
frame. On *Shift up / down*, right moves the picture up. It belongs to the display, not a preset, so it applies to
everything shown, test patterns included, and stays the same number of pixels however the picture is enlarged.
The Output panel shows it when it isn't centred; `PUT /api/alignment` sets it directly.

**Projector light.** With a Sony projector's address under System settings → Projector (the XW series and
others that speak Sony's ADCP, with *Start ADCP Service* on in the projector's web page), vproc sets the laser's
*Output* for what's playing: *Light output for SDR* once an SDR signal has settled, and *Light output for HDR* for
HDR10, HLG and LLDV. Either left empty leaves the projector's own setting alone, and nothing is sent while the
projector is off. With a projector set, the Picture menu gains a *Light output* row that changes it five steps a
press, until the next signal. If ADCP's *Requires Authentication* is on, put the projector's web administrator
password in `VPROC_PROJECTOR_PASSWORD` in `.env`. The Output panel shows the projector, its power and its Output.

*Dim for dark scenes* goes further in HDR10 and LLDV. A projector's black is its light times what its panels let
through, so in a dark scene, whose brightest part is well under the screen's peak, vproc turns the laser down and
tells the tone mapping the screen's peak is that much lower. HDR is mapped in nits, so everything in the scene looks
as it did, and only the black gets deeper. The laser goes down gradually once a scene has stayed dark, a few steps
of Output at a time, and back up for a brighter frame as that frame reaches the screen. With a *Look-ahead*
(System settings → Input) a frame is measured before it's shown, so vproc asks the projector just ahead of it, by
the projector's answer time (the Output panel shows it), and the light rises with the frame rather than over the
darker frames before it, such as the end of a dark scene before a cut. A highlight that still arrives first is tone-mapped down for a moment, never clipped. How much light each Output gives comes from a curve measured on a VPL-XW5000ES
with a colorimeter: there Output 0 still gives about two thirds of Output 100's light, so blacks go up to a third
deeper, no more. *Dimming strength* sets how far and fast: *Gentle* keeps half again the scene's peak in hand,
*Normal* a quarter, *Strong* almost none and steps down twice as fast, so a highlight right at the top of a scene
may be squeezed a little by the tone curve; the Output panel shows the scene's peak beside the light. It dims from
*Light output for HDR*, which must be set, and from the preset's Display peak as the
screen's peak at that Output. Turn the projector's own Dynamic Control off: it would dim behind the tone mapping's
back.

**Geometry.** For a projector that can't sit square to its screen, or a screen that isn't quite flat, the Picture
menu's last row opens a second page that moves eight points of the picture: its four corners and the middles of
its four edges. Pick a point, then move it across and up or down, two display pixels a press (right moves it up);
rings on screen show where all eight are, the one being moved in purple, and the picture between them follows
smoothly, so moving an edge's middle bows that edge. Back returns to the first page, and *Reset all points* puts
them all back. Like alignment it belongs to the display, applies to everything shown, and is set in display
pixels. Every pixel is resampled, which softens the picture very slightly, so with no point moved vproc's
geometry shader isn't loaded at all. The Output panel shows how many points are moved; `PUT /api/geometry` and
`DELETE /api/geometry` set and reset them directly.

If the remote doesn't list the integration, check that the remote and the server are on the same network
(mDNS doesn't cross VLANs or most guest networks) and that port 9095 isn't blocked by the server's firewall.
The port can be changed with `VPROC_UC_PORT`.

## HTTP API

Everything the UI does goes through the API. Interactive docs are at `/api/docs`. If `VPROC_API_TOKEN` is
set, send `Authorization: Bearer <token>`; for the WebSocket, use `?token=`.

**Finding vproc.** With **Announce on the network** on (System settings → Network, or `VPROC_ANNOUNCE=true`),
vproc publishes itself over mDNS as a `_vproc._tcp` service. Its TXT record gives the version, the API's path,
where its self-description is (`/api/describe`) and whether the API needs a token. A remote or app can then
find it by browsing for `_vproc._tcp`, read `/api/describe`, and build its screens from what vproc says it has,
the menu's rows included. Off by default: nothing is announced.

| Method | Path | Body / purpose |
|---|---|---|
| GET | `/api/status` | Signal, output, capture, presets and recent errors |
| WS | `/api/ws` | The same status, pushed on every change |
| GET | `/api/schema` | Every adjustable setting with its type and range |
| GET | `/api/simple` | The Simple controls: each slider's steps (the settings each position sets) and mpv's defaults for them |
| PATCH | `/api/settings` | `{"values": {"target-peak": 120}, "preset": null}` |
| DELETE | `/api/settings/{option}` | Back to mpv's default |
| GET / POST | `/api/presets` | List / `{"name": "Night", "copy_from": "HDR to SDR"}` |
| POST | `/api/presets/{name}/activate` | |
| PATCH / DELETE | `/api/presets/{name}` | Rename (`{"name": ...}`) / delete |
| PUT | `/api/auto-switch` | `{"auto": {"hdr10": "Night"}, "enabled": true}` |
| GET | `/api/setup` | Whether the first-run setup is done, and the display's modes by size |
| PUT | `/api/setup` | `{"done": true}` |
| GET | `/api/luts` | The uploaded 3D LUTs |
| PUT | `/api/luts/{name}` | Uploads a `.cube` 3D LUT; the request body is the file |
| DELETE | `/api/luts/{name}` | Deletes a LUT no preset uses |
| PUT | `/api/pattern` | `{"name": "black"}` shows a test pattern (`black`, `white`, `ramp`, `bars`, `white-field`); `{"name": null}` goes back to the source |
| PUT | `/api/pattern-generator` | `{"connect": true, "host": "192.168.1.20", "port": 20002, "hdr": false, "skip_lut": true}` connects to calibration software and shows its patches; `{"connect": false}` stops and goes back to the source |
| PUT | `/api/compare` | `{"live": true}` shows the HDR picture without tone mapping for a minute; `{"live": false}` goes back to the curve. `{"split": true}` freezes the frame split, without tone mapping on the left and with it on the right; `{"split": false}` goes back to the source |
| PUT | `/api/game-mode` | `{"on": true}`, and/or `{"changes": {"no_deband": false}}` to choose what it changes |
| GET | `/api/describe` | What vproc is and what it can be asked: its version, every endpoint, the picture settings with their ranges, the Simple controls and the menu's rows |
| GET | `/api/menu` | The on-screen menu's rows: id, label, value, and options or position with its range |
| PUT | `/api/menu/rows/{id}` | `{"by": 1}`: moves a row by steps (right is +; for `shift_y`, up is +) without opening the menu |
| PUT | `/api/alignment` | `{"x": 4, "y": -2, "size": 0}`: Picture alignment in display pixels (right, down and wider are +), each up to 200 |
| PUT | `/api/geometry` | `{"point": "tl", "x": 6, "y": -4}`: moves one of Geometry's points (`tl`, `t`, `tr`, `r`, `br`, `b`, `bl`, `l`) in display pixels (right and down are +), up to 200 |
| DELETE | `/api/geometry` | Puts all eight of Geometry's points back |
| POST | `/api/menu` | `{"key": "menu"}`: the on-screen picture menu; `menu` opens and closes it, `up`, `down`, `left`, `right`, `ok`, `back` |
| POST | `/api/osd` | `{"message": "...", "duration_ms": 3000}` |
| POST | `/api/stats-overlay` | `{"page": null}` toggles mpv's stats overlay |
| POST | `/api/restart/{capture\|output}` | Restart dlcap or mpv |
| POST | `/api/frame-grab` | `{"kind": "display"}` saves the picture as shown (`"source"`: as captured) and returns its name |
| GET | `/api/frame-grabs` / `/api/frame-grabs/{name}` | List the saved grabs / download one as PNG |
| GET | `/api/diagnostics` | A zip of the status, settings, versions and recent log, for bug reports |
| GET / PUT | `/api/recorder` | The recorder's state / `{"recording": true}` starts recording the HDR film playing, `false` stops |
| POST | `/api/recorder/replay` | Replays the recording with the current peak detection settings, or `{"settings": {...}}` |
| GET / PUT | `/api/recorder/download` / `/api/recorder/recording` | Download the recording as JSON / load one to replay |
| POST | `/api/lipsync/offset` | `{"step_ms": 10}` moves the lip-sync offset (−100 to 100 per call), saves it and sends the new audio delay |
| GET | `/api/service-settings` | The settings the web page can change, where each value comes from, and whether a restart is pending |
| PUT | `/api/service-settings` | `{"changes": {"LLDV": "yes", "OUTPUT_SIZE": null}}` saves values (as `.env` would hold them; `null` returns to `.env`); invalid values are refused |
| POST | `/api/service-settings/apply` | Restarts vproc with the saved settings |
| PUT | `/api/input` | `{"device": "id:1234"}` (or an index) captures from another input and remembers it; `null` returns to `VPROC_DEVICE` |
| PUT | `/api/integrations/uc-remote` | `{"enabled": true}` switches the remote integration on or off |
| GET | `/healthz` | Liveness, no token needed |

Only the options listed in `vproc/settings.py` can be changed, and each value is validated before it
reaches mpv.

## Configuration

All settings are environment variables in `.env`; `.env.example` documents each one. Most of vproc's own
settings (display, input, lip sync, on-screen info, projector, network, logging) can also be changed in the web
page under **System settings**: a value set there is saved in vproc's data volume and used instead of `.env`, and
**Reset** goes back to `.env`. Most take effect as soon as they're saved: the screen and the picture's shape, Look-ahead
and Guard highlights, lip sync, on-screen info, the projector and announcing. The rest (output size and refresh
rates, render-ahead, the display number, the capture card's input settings, logging and extra mpv options) need
**Apply**, which restarts vproc inside the container in a few seconds. Settings Docker needs before the container
starts (group ids, device paths, ports, the image version, the API token) can only be set in `.env`.

The ones you're most likely to touch:

| Variable | Default | |
|---|---|---|
| `VPROC_OUTPUT_SIZE` | – | Display resolution; enables refresh-rate matching |
| `VPROC_DEVICE` | `0` | Which DeckLink input |
| `VPROC_LLDV` | `auto` | Read SDR-flagged BT.2020 input as LLDV (player-led Dolby Vision) and tone-map it as HDR10. `auto` does unless the picture gets brighter than LLDV can, which shows it's SDR; `yes` always; `no` never |
| `VPROC_LLDV_PEAK` | `1000` | The nits LLDV is mapped to: the target in the Dolby Vision block of your sources' EDID |
| `VPROC_LLDV_PRIMARIES` | `bt2020` | The gamut players send LLDV colours in: `bt2020`, `p3` or `bt709`. Try `p3` if LLDV looks oversaturated |
| `VPROC_EDID_HLG` | `true` | The capture card's EDID offers HLG as well as SDR and HDR10 (the card's own EDID leaves HLG out). `false` leaves the EDID untouched |
| `VPROC_LIPSYNC_URLS` | – | URLs (comma-separated, with `{delay_ms}`) that receive the audio delay matching vproc's video delay, e.g. an AV processor's lip-sync setting |
| `VPROC_LIPSYNC_OFFSET` | `0` | Milliseconds added to that delay for the display's own processing (may be negative) |
| `VPROC_LIPSYNC_METHOD` | `POST` | HTTP method for those URLs: `POST`, `PUT` or `GET` |
| `VPROC_ANNOUNCE` | `false` | Announce vproc on the local network (mDNS, `_vproc._tcp`) so remotes and apps find it by name |
| `VPROC_OSD_VIDEO` | `true` | On-screen info: show a new video signal for a few seconds |
| `VPROC_OSD_CORNER` | `top-left` | On-screen info: which top corner the video and audio cards go in, `top-left` or `top-right` |
| `VPROC_HYPERION_HOST` | – | An AudioControl Hyperion's IP address or host name, for On-screen info's volume and audio format |
| `VPROC_OSD_VOLUME` | `true` | On-screen info: show the Hyperion's volume while it changes |
| `VPROC_OSD_AUDIO` | `true` | On-screen info: show a new audio format or mode for a few seconds |
| `VPROC_DDC_DEVICE` | – | Host path of the display's DDC bus (`/dev/vproc-ddc`, set up by `scripts/enable-ddc.sh`): restarts the output when the display loses the HDMI lock |
| `VPROC_DISPLAY_MODE` | `preferred` | Mode used when refresh matching doesn't apply; `preferred` means the output size at its highest rate, or the display's own preference without `VPROC_OUTPUT_SIZE` |
| `VPROC_SCREEN_PEAK` | `100` | Your screen's measured peak in nits: where the Simple controls' *Brightness* starts |
| `VPROC_SCREEN_CONTRAST` | `1000` | Your screen's native contrast (`8700` for 8700:1): where the Simple controls' *Shadows* starts |
| `VPROC_SCREEN_COLOUR` | `bt709` | The colour space your screen is set to, for every preset: `bt709`; `bt2020-p3`, set to BT.2020 but showing about P3, as most projectors do (colours beyond P3 are fitted in, not clipped); or `bt2020` |
| `VPROC_FILL_WINDOWBOX` | `false` | Crop a picture with black bars on all four sides so it fills the screen |
| `VPROC_REFRAME_SHOTS` | `false` | With `VPROC_FILL_WINDOWBOX`, follow the picture's shape shot by shot instead of over 15 seconds |
| `VPROC_ENLARGE_LETTERBOX` | `false` | Make a letterboxed picture bigger by cutting a little off its sides and stretching it a little taller |
| `VPROC_LETTERBOX_CUT` | `8` | The most of the picture's width enlarging may cut off, in percent (0–25) |
| `VPROC_LETTERBOX_STRETCH` | `5` | The most enlarging may stretch the picture taller, in percent (0–15) |
| `VPROC_WIDEN` | `off` | Widen pictures a third or so narrower than the screen (4:3 on 16:9; 16:9 or 1.85:1 on scope): `off`, `partly` (90 % of the width) or `fully` |
| `VPROC_SCREEN_SHAPE` | `16:9` | Your screen's shape: `16:9`, `2.35:1`, `2.37:1`, `2.39:1` or `2.40:1` |
| `VPROC_ANAMORPHIC_LENS` | `none` | An anamorphic lens left in place for everything: `none`, `1.25x` or `1.33x` |
| `VPROC_SUBTITLES` | `keep` | Subtitles in the bars: `keep` them in view by moving or shrinking the picture, or `move` them into the picture |
| `VPROC_PROJECTOR_HOST` | – | A Sony projector's address for its light output over ADCP (`192.168.1.30`, or `host:port` if ADCP's port was changed) |
| `VPROC_PROJECTOR_PASSWORD` | – | The projector's web administrator password, if its ADCP asks for one (`.env` only) |
| `VPROC_LIGHT_DIMMING` | `false` | Dim the laser for dark HDR scenes, the tone mapping told how much (needs `VPROC_LIGHT_HDR`) |
| `VPROC_DIMMING_STRENGTH` | `normal` | How far and fast it dims: `gentle`, `normal` or `strong` |
| `VPROC_LOOKAHEAD` | `0` | Frames held back after each frame's peak is measured, so vproc knows it that much before it's shown: `0`, `1`, `2` or `4`. Each adds a frame of delay, which lip sync follows; never in game mode |
| `VPROC_HIGHLIGHT_GUARD` | `false` | In HDR10, roll off only the highlights of a coming frame that the tone curve hasn't caught up to, so they keep their detail (needs `VPROC_LOOKAHEAD` of `2` or more) |
| `VPROC_LIGHT_SDR` / `VPROC_LIGHT_HDR` | – | The laser Output (0–100) set for SDR and for HDR signals; empty leaves the projector's own |
| `VPROC_NLS` | `off` | NLS for enlarged pictures: `off`, `gentle` or `full`; the sides are squeezed in so more of the width fits |
| `VPROC_SWAPCHAIN_DEPTH` | `2` | Frames the graphics card may render ahead of the display. Each is a frame of delay once the display runs at the source's rate (42 ms for films); `1` is fine when *Dropped* stays at 0 |
| `VPROC_VULKAN_DISPLAY` | `0` | Which display, if the GPU has several connected |
| `VPROC_GPU_API` / `VPROC_GPU_CONTEXT` | `vulkan` / `displayvk` | `opengl` / `drm` as an alternative |
| `VPROC_API_TOKEN` | – | Protects the API |

## Troubleshooting

**Reporting a problem?** In the web page under **Tools**, press **Download diagnostics** and attach the file to
your GitHub issue. It holds a readable summary, the full status, your settings and presets, the software
versions and the recent log, and never your API token. **Grab frame** saves the current picture as a PNG, which
helps when the problem is something you can see (taking one may skip a frame or two). Grabs are kept in the `grabs` folder of vproc's data volume;
the newest 20 are kept.

* **Black screen; the log shows "no video output came up"**: run the doctor. On NVIDIA, check that
  `nvidia-drm.modeset=1` is set on the host and that nothing else (a desktop, another mpv) holds the
  display. To see the modes the display offers, stop vproc and run
  `docker compose run --rm --entrypoint mpv vproc --no-config --vo=gpu-next --gpu-api=vulkan --gpu-context=displayvk --vulkan-display-mode=help`.
* **Black screen after the projector or TV switched inputs, or was turned off and on**: at 4K 50/60 Hz some
  displays forget the HDMI 2.0 link setup without telling the graphics card. Set up the HDMI link watch
  (`sudo bash scripts/enable-ddc.sh`, see [docs/INSTALL.md](docs/INSTALL.md#hdmi-link-watch-optional)) and vproc
  restores the picture by itself; until then, **Restart output** brings it back.
* **Picture freezes**: if mpv stops taking frames for a few seconds while the source keeps sending, vproc restarts
  the output by itself (`the display stopped taking frames` in the log). If it keeps happening, report it.
* **"Desktop Video driver not available"**: `DECKLINK_LIB` doesn't point at the host's `libDeckLinkAPI.so`,
  or the driver isn't loaded (`lsmod | grep blackmagic`).
* **"could not enable video input"**: another program (Media Express, OBS, a second container) has the input open.
* **HDR shows as SDR**: check that the source actually outputs HDR, and that the card is on a firmware
  version that reports HDR metadata (BlackmagicFirmwareUpdater).
* **Dropped frames**: the stats overlay (Tools → Toggle stats overlay) shows render times. Try cheaper
  scalers (`spline36`) or turn off `sigmoid-upscaling`.
* **Occasional stutters**: the Capture panel separates the causes. **Skipped** counts frames lost because the
  renderer fell behind during playback; **Missed by card** counts frames the source sent that never arrived.
  **Dropped at cuts** are frames let go on purpose at a cut, and aren't seen.
  **Source clock** shows how far the source runs from its nominal frame rate, measured against the server's
  clock. Hover over (or tap) any row for an explanation.
* **How often a frame repeats or skips**: the source and the display each run on their own clock, so even at the
  same nominal rate one gains on the other, and a frame repeats or is skipped every so often. The display probe
  times the display against the server's clock, to compare with the Source clock row:
  ```
  docker compose stop vproc
  docker compose run --rm --name vproc-probe vproc python3 -m vproc.displayprobe 3840x2160@23.976
  docker compose start vproc
  ```
  It lists the display's modes, shows black for two minutes while it times the display, and gives its real
  rate. When the display doesn't list that exact rate, it asks the driver to make the mode, which also tells
  whether the display could be run at a rate chosen to follow the source. `--list` only lists the modes.

## Development

dlcap and the service are tested without hardware. `tests/mock_sdk` is a small stand-in for the DeckLink SDK
(not Blackmagic code) that simulates a card from a script. The script covers format changes, HDR
metadata, signal loss and 8/10/12-bit YCbCr and RGB. `tests/fake_mpv.py` speaks mpv's IPC protocol and
checks that frames stay aligned.

```sh
make -C capture DECKLINK_SDK_INCLUDE=../tests/mock_sdk/include \
  CXXFLAGS="-O1 -g -fsanitize=address,undefined" LDLIBS="-ldl -pthread -fsanitize=address,undefined"
pip install -r requirements-dev.txt
DLCAP_BIN=capture/dlcap pytest
```

Build with `-DMOCK_DECKLINK_API_VERSION=0x0e030000` to test the SDK 14.3+ frame API as well; CI runs both.

### Releasing

The version lives in `vproc/__init__.py` (the example in `.env.example` follows it). Pushing a tag `vX.Y.Z` builds
the image and creates the GitHub release; the build refuses a tag that doesn't match the version.

Note each change under `## [Unreleased]` in `CHANGELOG.md` as you make it. `scripts/release.sh` won't release
without notes there; it turns them into the new version's section, and the GitHub release shows them.

```sh
git config core.hooksPath git-hooks   # once per clone: checks the version before a tag is pushed
scripts/release.sh 0.3.0              # sets the version and changelog, commits "Version 0.3.0", tags v0.3.0
git push origin main && git push origin v0.3.0
```

A version with a suffix (`0.3.0-rc1`) is published as a pre-release.

## License and credits

The code in this repository is released under the MIT License (see `LICENSE`). The container image also
contains mpv, libplacebo, FFmpeg and other third-party software under their own licenses. See
`THIRD_PARTY_NOTICES.md` for the full list, with credits and links to their source code.

This project is compatible with Blackmagic Design DeckLink capture cards and Unfolded Circle remotes. It is not
affiliated with or endorsed by Blackmagic Design or Unfolded Circle.
