# Changelog

What changed in each release of mpv-vproc-web. The newest release is at the top.

New changes go under **Unreleased** as they're made. `scripts/release.sh` turns that heading into the release's
version and date, and the release on GitHub shows the same notes.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.9.0] - 2026-12-26

### Added
- **Compare live**: on the Live view and as a remote button, shows the HDR picture without tone mapping, as
  mastered up to the screen's peak and cut off above it, to see what the curve does. It goes back by itself after a
  minute, with a countdown on the page and a label on screen.
- **Freeze & split**: on the Live view and as a remote button, freezes the HDR frame and shows it split down the
  middle, without tone mapping on the left and tone mapped on the right, rendered from the same frame with the same
  settings and labelled on screen, until pressed again.
- **Dimming on the remote**: a *Dimming* select (Off, Gentle, Normal, Strong) for the Unfolded Circle remote, to
  change *Dim for dark scenes* from the couch, saved as on the Settings page. The projector's status now says the
  strength too.

### Fixed
- **Dim for dark scenes no longer brightens the end of a dark scene**: with a Look-ahead, the laser came back up as
  soon as a bright frame was measured, up to a few frames before it was on screen, so the last dark frames before a
  cut got brighter. It now comes up as the bright frame reaches the screen, asked just ahead of it by the projector's
  answer time.

## [0.8.1] - 2026-12-19

### Added
- **Game mode Auto**: game mode is now *Off*, *On* or *Auto*. With *Auto*, vproc follows an AudioControl Hyperion:
  game mode is on while it's on an input ticked as a *Game input* (names come from the Hyperion), or while the
  source on it asks for low latency (ALLM, which the Hyperion reads and the capture card can't), and off when it
  switches away. The panel says what it's doing and why. The remote's switch still sets *On* or *Off*, and lights
  up when *Auto* turns game mode on; a new *Game mode setting* select chooses *Off*, *On* or *Auto*, and a *Game mode
  status* sensor shows what it's doing and why.
- **True 24 Hz in a wider mode**: with *Wider mode for an exact rate* on (Settings › Display), a source whose
  rate the output size lacks plays in a wider mode that has it, such as 24.000 fps at 4096×2160, 24 Hz, on a
  projector that offers 24.000 Hz only there. The picture is stretched across the mode for the projector to squeeze
  back (on a Sony, Aspect › Full 2), instead of playing at 23.976 Hz with a frame dropped every 42 s.
- **Display probe** (`python3 -m vproc.displayprobe`): times the display's real refresh rate against the server's
  clock (the one the source's rate is measured with), and asks the driver whether it will make a mode to order,
  such as 23.976 Hz exactly. Its answers decide how vproc can keep the output in step with the source.
- **Pattern generator**: calibration software (DisplayCAL, Calman, ColourSpace and others that drive a Resolve
  display) can show its patches through vproc, so a meter measures the projector as vproc drives it. Set it up under
  Tools: the software's address, patches as SDR (BT.709) or HDR10 (PQ, BT.2020), and whether to leave out the
  preset's calibration LUT while measuring for a new one. vproc waits for the software, follows it patch by patch,
  and goes back to the source when it's done. `scripts/pattern-test.py` plays the software's part, to try it
  without a meter.

### Changed
- **Dim for dark scenes brings the laser up sooner**: it now takes each frame's peak the moment dlcap measures it,
  rather than from the batch a few times a second, and raises the laser as soon as a frame needs more light instead
  of on its next step. With a Look-ahead, that's before the frame is on screen. The Output panel's Projector line
  shows how long the projector takes to answer an Output command.

### Fixed
- The Test pattern row under Tools appeared twice; the second copy did nothing.

## [0.8.0] - 2026-12-17

### Added
- **Game mode goes nearly to passthrough.** New choices under *What game mode changes*: *Picture as it comes*
  (the whole frame, no enlarging, filling, widening or subtitle moving), *vproc's shaders off* (no NLS, widening
  or 8-point geometry) and *Laser left alone* (no dimming for dark scenes), all on by default, plus *Fastest
  scaling* (bilinear everywhere) and *Fixed tone mapping* (no per-frame peak measuring), off by default. Switching
  game mode now reapplies the framing, shaders and projector light straight away.
- **Peak lead** on the status page: dlcap now reports each frame's peak the moment the frame goes into mpv's FIFO,
  and vproc measures how long before mpv shows that frame the report arrives. That gap is the time there is to act
  on a highlight before it's on screen, the first step towards keeping tone mapping from clipping one.
- **Look-ahead** (System settings → Input, or `VPROC_LOOKAHEAD`: 0, 1, 2 or 4 frames): the capture program holds
  frames back after measuring them, for a frame more Peak lead each, at a frame of delay each, which the lip-sync
  delay and the latency estimate include. Off in game mode. A change starts a new segment, a moment's black.
- **Guard highlights** (System settings → Input, or `VPROC_HIGHLIGHT_GUARD`): in HDR10, when a frame is coming that
  the tone curve won't have caught up to, a shader rolls off only its brightest part to the curve's peak, so the
  highlight keeps its detail and the rest of the picture is left as it is. It's for brief highlights: a run lasts
  at most half a second, so a scene that has really got brighter still raises the curve. A model of the peak
  detection, kept in step with mpv's own readings, sees them coming; it needs a Look-ahead of 2 or more.
  *Highlights over the curve* counts rolled-off frames at the peak they were given and says how often the guard
  stepped in. Off by default, and never in game mode.

### Changed
- **Documentation brought up to date** with 0.6.0 to 0.8.0: the project website's features, the install guide's
  optional setup (screen shape, Sony projector light, on-screen info with a Hyperion, the highlight guard), the
  picture settings guide, the configuration table and the roadmap.

### Fixed
- **Dim for dark scenes** now tells mpv the lower peak in whole nits. mpv refused the fractions it was sent
  ("mpv rejected target-peak … error accessing property"), so while the laser was dimmed the tone mapping still
  assumed full light and the picture came out a little darker than it should have.
- **Lip sync** now sends the measured delay (the Output panel's *Measured*) rather than the estimate, which left out
  the frames mpv holds before showing them. With nothing held for look-ahead that was a frame, so the sound ran
  about 40 ms ahead of the picture at 24p.

## [0.7.1] - 2026-12-13

### Added
- **Dim for dark scenes** (System settings → Projector, or `VPROC_LIGHT_DIMMING`): in HDR10 and LLDV, vproc turns
  the laser down for a dark scene, as far as its brightest part still fits, and tells the tone mapping exactly how
  much light is gone (target-peak), so the scene looks the same with a deeper black. Down gradually, up at once.
  How much light each Output gives comes from a curve measured on a VPL-XW5000ES, where Output 0 still gives about
  two thirds of the light: blacks go up to a third deeper. It dims from Light output for HDR. Dimming strength
  (gentle, normal, strong) sets how far and fast, and the Output panel shows the scene's peak beside the light.

## [0.7.0] - 2026-12-13

### Added
- **NLS (non-linear stretch)** for enlarged pictures (System settings → Display, or `VPROC_NLS`): vproc's own
  shader leaves the middle of the picture as it is and squeezes in its outer left and right parts, so more of the
  width fits. The picture is then enlarged evenly, keeping its true shape, and stretched only if that isn't
  enough: on Fill, a 2.39:1 film fills a 16:9 screen with no stretch at all. Gentle squeezes the outer 40 % of
  each side to at most 80 %; Full the outer half to at most 70 %. Rows are never touched, so the bars and
  subtitles in them stay as they are. Changes apply live.
- **Widen narrower pictures** (System settings → Display, or `VPROC_WIDEN`): the NLS shader stretches a picture
  about a third narrower than the screen (4:3 on a 16:9 screen; 16:9 or 1.85:1 on a scope screen) out sideways, a
  little and evenly in the middle and more towards the edges. Partly fills 90 % of the width with the middle 8 %
  wider; Fully fills it all with the middle 15 % wider. Changes apply live.
- **Scope screens and anamorphic lenses** (System settings → Display, or `VPROC_SCREEN_SHAPE` and
  `VPROC_ANAMORPHIC_LENS`): on a scope screen with no lens, vproc fits 16:9 and other narrower pictures into the
  screen's height, keeps subtitles from a scope film's bottom bar on the screen, and keeps On-screen info and the
  Picture menu there too. With a 1.25× or 1.33× lens left in place, scope films are stretched taller to fill the
  picture and everything else is made narrower, so the lens shows all of it at its true shape. Picture sizes, NLS
  and widening all work to the screen. Changes apply live.
- **Subtitles in the bars** (System settings → Display, or `VPROC_SUBTITLES`): on Move, an enlarged picture keeps
  its full size and dlcap moves subtitles from the bottom bar onto the bottom of the picture on screen (a film's
  signs in the top bar onto its top), each letter with its dark outline. Text moves only when it would otherwise
  be off the screen. A subtitle too tall for the bar, its first line over the picture, is kept in view instead, so
  its lines stay in order: dlcap spots that line and leaves the frame alone. Keep, the default, works as before.
- **Geometry** (the Picture menu's second page, or `PUT /api/geometry`): moves the picture's four corners and the
  middles of its four edges by display pixels, with rings on screen showing all eight points, for a projector that
  can't sit square to its screen or a screen that isn't quite flat. The picture between them follows smoothly.
  Like Picture alignment, it belongs to the display and applies to everything shown.
- **Projector light** (System settings → Projector): with a Sony projector's address (ADCP, as the XW series
  has), vproc sets its laser Output for what's playing, one level for SDR and one for HDR, once a new signal has
  settled and only while the projector is on. The Picture menu gains a Light output row, and the Output panel
  shows the projector's power and Output.
- **Where the cards go** (System settings → On-screen info, or `VPROC_OSD_CORNER`): On-screen info's video and
  audio cards can go in the top right corner, clear of a player's own information in the top left.

### Fixed
- A player's on-screen display over the black bars (a progress line lit right across) is no longer taken for
  subtitles or for part of the picture.

## [0.6.0] - 2026-12-12

### Added
- **On-screen info**: for a few seconds when it changes, a card in the top left corner shows a new video signal
  (resolution, frame rate, HDR format, colours), three seconds after it starts so the display has synced. With an
  AudioControl Hyperion's address set (System settings → On-screen info, or `VPROC_HYPERION_HOST`), a bar at the
  bottom shows its volume in dB while it changes, and a card shows a new audio format and mode once it settles.
  vproc only listens to the Hyperion, so changes made from the remote, the app or the front panel all show. Each
  can be switched off; the Output panel says whether the Hyperion is being heard. On a scope film they sit in the
  black bars, off the picture; where a bar is too thin, just inside the picture.
- **Picture menu** on screen, from the Unfolded Circle Remote: a new *Picture menu* entity brings a page to the
  remote's screen with Menu, arrows, OK and Back. The menu shows the picture preset, the Simple controls
  (Brightness, Highlights, Shadows, Punch, Colour, Adaptation), the picture size and Picture alignment; the arrows
  choose a row and change it at once, saved to the active preset as in the web page. It sits at the left of the
  picture in the On-screen info style and closes after 20 seconds without a key. `POST /api/menu` takes its keys.
- **Picture alignment**, in the Picture menu: move the picture across and up or down, and grow or shrink it, two
  display pixels a press, for a projector whose picture lands a little off the screen. It belongs to the display,
  not a preset, applies to test patterns too, and stays the same number of pixels however the picture is framed
  (mpv's pan and zoom, worked out again with the framing). The Output panel shows it; `PUT /api/alignment` sets
  it.
- **vproc describes itself**: `GET /api/describe` lists its version, every endpoint, the picture settings with
  their ranges, the Simple controls and the on-screen menu's rows; `GET /api/menu` and `PUT /api/menu/rows/{id}`
  read and move any row without opening the menu, so another remote or app can show the same rows its own way.
  With **Announce on the network** on (System settings → Network, or `VPROC_ANNOUNCE`), vproc publishes itself
  over mDNS as `_vproc._tcp`, so those find it without an address. Off by default.

## [0.5.0] - 2026-12-11

### Added
- **Recorder** under Live view: keeps up to five minutes of an HDR film's measurements, frame by frame, then
  replays them with other peak detection settings (Peak decay rate, Scene thresholds, Peak percentile) to show on
  the same frames what the curve would have done, how often highlights would have clipped and how much more or less
  the curve would have pumped within shots. Its model fits itself to what mpv really did and says how closely. Recordings can be downloaded and loaded again.
- **Screen colour space** in System settings, for every preset: `bt709`; `bt2020-p3`, for a screen set to BT.2020
  that shows about P3, as most projectors do, with colours beyond P3 fitted in by Gamut mapping instead of clipped
  by the screen; or `bt2020`. A new **Display gamut** setting (`target-gamut`) does the same per preset.
- **Cuts between shots** under Live view: the capture program compares each frame with the one before as it
  arrives, on a 32 × 18 grid that leaves out the black bars, and marks a cut where the picture changes suddenly
  (at least 3.5 %, and at least twice the frame before's change, so fast motion and fades don't count; low enough
  for cuts between dim night shots). Live view counts them and ticks each in a strip under the graph.
- **Drops at cuts**: when the source runs a touch faster than the display (24.000 fps on a display that only offers
  23.976 Hz), the extra frame that has to go every 42 s is let go at a cut between shots, where it can't be seen,
  instead of as a stutter in the middle of a shot. The capture program sees each one coming, as frames start
  waiting in its queue for the display to make room, and only drops a frame that would have waited, so the display
  never runs short and repeats one; where frames never wait first, it falls back on the pace of the drops. In an
  hour's simulation at 24 into 23.976, mid-shot drops fall from 86 to about 1. The Capture panel counts these as
  **Dropped at cuts**, apart from **Skipped**.
- An **HDR Film** starting preset: HDR to SDR with Curve parameter 0.7 and Knee adaptation 0.75, for a calmer
  picture closer to the grade. Created for new installs; existing presets are left as they are.
- **Knee adaptation** under Tone mapping: how far mid-tones are scaled down along with the highlights (0.4 by
  default). Higher looks darker and calmer; lower keeps mid-tones brighter. Changing it while HDR
  plays restarts the output for a couple of seconds, since mpv only reads it as it starts. The curve parameter's
  help now says that for spline it is the contrast.
- Live view counts **highlights over the curve**: frames whose own peak was more than 10 % over the peak the tone
  mapping used for them, because the scene brightened faster than the smoothed measurement followed. The capture
  program measures every frame's peak; vproc lines each frame up with the peak mpv showed it with, and logs each
  run of clipped frames. This measures whether highlight protection is worth building. The graph draws each
  frame's peak as a thin amber line, with a *Frame peak* figure beside *Scene peak*.
- Subtitles in the black bars stay on screen when a letterboxed picture is enlarged. The capture program now
  reports, five times a second, how much of each band of rows is lit; outside the picture, a band lit only in
  scattered strokes is text. With text in one bar, the picture moves a little the other way (mpv's
  `video-align-y`) and keeps its full size; with text in both, it's enlarged only as far as still fits them. The
  rows are kept for 10 minutes after the last subtitle, and a new signal starts afresh. The Input panel's
  *Picture* row says "subtitles in the bottom bar kept in view", and the size preview shows the moved picture.

### Changed
- **A refreshed logo**: the same beam-as-curve, with a glowing lens, light spreading inside the beam in colours of
  its own, and a soft edge on the tile. The social preview is redrawn from it, with its SVG source kept beside it, Linux at the
  head of its tech line, and a penguin of vproc's own peeking over the logo.
- **LLDV is recognised by itself.** Recognise LLDV is now auto, yes or no, and auto by default: SDR-flagged BT.2020
  is read as player-led Dolby Vision unless the picture keeps getting brighter than LLDV can (twice the LLDV
  peak), which shows it's SDR sent in BT.2020; it's then read as SDR until the next signal, and the log says why.
  A saved `true` or `false` reads as yes or no.

### Fixed
- Subtitles in the bars no longer count as picture. They made the picture look taller than it is, which could
  stop a letterboxed picture being enlarged, or change its size as lines came and went. The picture is now the
  rows the capture program sees lit right across, so subtitles can't make it taller, from the first seconds on.
- With *Reframe every shot* on, a dim shot no longer reads as a smaller picture. Its dark edges averaged below
  the black-bar line, so in SDR the picture looked pillarboxed and stopped being enlarged, coming back with the
  next brighter shot. The picture is now taken to reach as far as the capture program has just seen anything lit
  in it. A dim edge also isn't taken for subtitles: those are mostly bright strokes, which the capture program
  now counts too.

## [0.4.0] - 2026-12-07

### Added
- *Measured* on the Output panel: vproc's delay measured while it plays, with the number of frames mpv has read
  but not yet shown. The capture program now reports how many frames it has written into the current stream, and
  when, and vproc lines that up with the frame mpv is showing. It's for finding where frames queue; lip sync still
  uses the estimate for now.
- *Reframe every shot* (System settings → Display, or `VPROC_REFRAME_SHOTS`): for trailers and online videos
  whose picture changes shape from shot to shot, the black-bar crop follows each shot within a couple of seconds
  instead of deciding over 30. It works with *Fill windowboxed pictures*. A bigger picture is shown at once, and
  a smaller one only once 1.5 seconds of frames agree on it. The Input panel's *Picture* row adds "this shot"
  while it's on.
- *Enlarge letterboxed pictures* (System settings → Display, or `VPROC_ENLARGE_LETTERBOX`): makes a picture with
  bars above and below bigger on a 16:9 screen, by cutting a little off its sides and stretching it a little
  taller, half and half. Each has a limit you can set, by default 8 % cut and 5 % stretch: a 1.85:1 or 2:1 picture
  then fills the screen, and a 2.39:1 film grows from 74 % to 85 % of the screen's height. A windowboxed
  picture, once filled, is enlarged the same way.
- *Picture size* on the remote (a select entity, and `PUT /api/picture-size`): steps a letterboxed picture's
  enlargement through *Off*, *Small*, *Medium*, *Large* and *Fill* while you watch. At each step a preview shows
  the whole picture for four seconds, with what would be cut off darkened and a border around what stays, then
  the picture eases to the new size. It holds until the signal changes, then goes back to the System settings limits.
- Filling and enlarging ease the picture to its new size over half a second instead of snapping, so shape
  changes between shots and ads are gentle. The picture is scaled up rather than cropped, so anything in the
  bars still in view, such as subtitles under a wide film, stays visible.
- `docs/assets/social-preview.png`, a 1280×640 image for the GitHub repository's social preview.

### Changed
- The picture's shape is decided over 15 seconds instead of 30, so it follows the change at an ad break sooner.
- A new look: vproc has a logo (a projector's beam drawn as a tone-mapping curve) and a purple and blue colour
  scheme. The web page shows the logo in its header and as its browser tab icon, and the project page has
  been restyled to match.

### Fixed
- A long dark scene no longer changes the picture's shape. In HDR, a frame darker than 1 nit on average can show
  that the picture is bigger but never that it's smaller, since a night scene's dark edges look just like bars
  (a 2.39 film read as 2.17 windowboxed in one). That makes *Reframe every shot* safe for films too, and it no
  longer starts from a dark frame.
- vproc's delay is far lower: mpv decoded with one frame per CPU thread, so it held about a dozen frames (half a
  second at 24 fps) before showing any of them. It now splits each frame between its threads instead, and holds
  none. On a 23.976 film the audio delay needed went from 490 ms to 75 ms. Lower your lip-sync offset to match.

## [0.3.0] - 2026-12-05

### Added

- **Simple controls**: a new first tab with six sliders, *Brightness*, *Highlights*, *Shadows*, *Punch*, *Colour*
  and *Adaptation*, for tuning without knowing the tone-mapping settings. Each slider position sets one or more
  of the detailed settings (hovering over a slider's name shows which, and what the steps do), so the two
  views never disagree; 0 is the recommended starting point.
- **Screen peak** and **Screen contrast** (`VPROC_SCREEN_PEAK`, `VPROC_SCREEN_CONTRAST`, System settings →
  Display): your screen's measured peak and native contrast, where *Brightness* and *Shadows* start. They apply
  as soon as they're saved.
- `GET /api/simple`: the Simple controls, their steps and mpv's defaults for the settings they move.
- **Game mode**: a switch, in the web page and as a switch on the Unfolded Circle Remote, for less delay in games.
  It renders one frame ahead, uses lighter scaling, skips the chroma shader and debanding, and makes HDR
  brightness follow the picture quickly; each of these can be turned off. It lays its changes over the active
  preset without editing it, and is remembered across restarts. Switching it restarts the output (about a second
  of black), since render-ahead is fixed when the output starts. `PUT /api/game-mode`.
- **Live view**: a graph of what the tone mapping measures over the last minute (each scene's peak and
  average, in nits) against the display's and the source's peak, with the current values, and a button to show
  the tone curve on screen. It needs an HDR source with dynamic peak detection on. The status gains
  `output.scene`.
- **First-run setup**: a short guided setup the first time the web page opens: output size (showing the refresh
  rates the display offers at each size, and warning when it has no film rate), screen peak and contrast, display
  gamma, lip sync and the Unfolded Circle Remote. Steps can be skipped; it can be run again from System settings,
  and restarts vproc at the end when a setting needs it. `GET`/`PUT /api/setup`.
- **Test patterns** (Tools, and a *Test pattern* select on the Unfolded Circle Remote): black level, white
  level, grey ramp, 75 % colour bars and a full white field, shown in place of the source and processed like
  one, with a note on screen saying what to look for. They work with no source connected. `PUT /api/pattern`.
- **Display 3D LUT per preset** (Display tab): upload calibration LUTs (`.cube`, 3D) from the web page and choose
  one for each preset; mpv applies it as the last step. Uploads are checked before they're kept, a preset's LUT
  can't be deleted while it's in use, and a missing one is skipped with a warning instead of blanking the
  picture. `GET /api/luts`, `PUT`/`DELETE /api/luts/{name}`.
- **Black bars**: vproc finds the picture inside the frame (YCbCr sources) and shows its shape under Input and on
  the remote's *Input signal* sensor, e.g. "picture 2.39:1". **Fill windowboxed pictures**
  (`VPROC_FILL_WINDOWBOX`, System settings → Display, off by default) crops a picture with bars on all four sides
  so it fills the screen; letterboxed and pillarboxed pictures are left alone. It decides from 30 seconds of
  picture, so dark scenes aren't taken for bars, and uncrops at once when the picture grows. The status gains
  `output.picture`.

### Fixed

- Readings the web page rounds to whole numbers could lose their trailing zeros, e.g. a target of 99.8 nits
  showed as "1 nits" instead of "100 nits".

### Documentation

- A project page (`docs/index.html`, published with GitHub Pages): what vproc does, a tour of the web page, and
  what you need.

## [0.2.6] - 2026-11-28

### Added

- **Grab frame** (Tools): saves the current picture as a PNG, either as displayed (scaled and tone-mapped) or as
  captured, and downloads it. The newest 20 are kept in the data volume's `grabs` folder. Taking one
  may skip a frame or two.
- **Download diagnostics** (Tools): one zip with a readable summary, the full status, settings, presets,
  software versions and the recent log, to attach to a bug report. The API token is never included.
- `POST /api/frame-grab`, `GET /api/frame-grabs`, `GET /api/frame-grabs/{name}` and `GET /api/diagnostics`.

### Changed

- **Render-ahead (frames)** (`VPROC_SWAPCHAIN_DEPTH`, System settings → Display): how many frames the graphics
  card may prepare ahead of the display, now 2 instead of mpv's 3. Once the display runs at the source's rate
  this queue stays full, so each frame in it is a frame of delay (42 ms for films). 1 suits systems whose
  rendering takes well under a frame.
- The processing latency estimate, and the lip-sync delay worked out from it, now include that queue when the
  display runs at the source's rate.

### Fixed

- When the display lacks the source's exact refresh rate (a 24.000 fps source on a projector with only
  23.976 Hz at 4K), vproc uses the nearest rate instead of falling back to 60 Hz, which made motion uneven all
  the time. Recent problems notes it, with how often a frame will repeat or skip.

### Documentation

- Set the display's gamma to 2.4 to match `bt.1886`; gamma correction left off makes the picture too bright.
- `ROADMAP.md` lists what's planned next.
- Credits for outside projects are gathered in `THIRD_PARTY_NOTICES.md`.

## [0.2.5] - 2026-11-22

### Added

- **Lip-sync settings take effect straight away.** Saving the offset, URLs or HTTP method under System settings
  sends the new audio delay at once; no **Apply** or restart is needed.
- **Lip-sync buttons on the Unfolded Circle remote.** *Lip-sync offset +10 ms* and *−10 ms* move the offset,
  send the new audio delay and show the new value on screen for 2 seconds. A *Lip-sync offset* sensor shows the
  offset and the delay last sent, e.g. `+325 ms · audio 430 ms`.
- `POST /api/lipsync/offset` moves the lip-sync offset by a step (`{"step_ms": 10}`) and saves it.
- **LLDV colour primaries** setting (`VPROC_LLDV_PRIMARIES`: `bt2020`, `p3` or `bt709`) for players that send
  LLDV colours in a smaller gamut than BT.2020. The default, `bt2020`, is unchanged. When set, the input label
  shows it, e.g. `Dolby Vision (LLDV) · P3`.
- **Chroma shader** picture setting: Chroma from Luma (CfL) prediction rebuilds the colour detail of 4:2:2
  sources from their brightness detail, for sharper colour edges than any chroma upscaler. Choose `cfl` or the
  lighter `cfl-lite`. The shaders are open source (MIT), ship in `shaders/` and are credited in
  `THIRD_PARTY_NOTICES.md`.

## [0.2.4] - 2026-11-22

### Added

- **Source clock**: the capture panel shows how far the source's frame rate is from nominal, in parts per
  million, once a signal has played for a minute. It shows how often the source's clock and the display's will
  drift a frame apart.
- **Skipped** and **Missed by card** counters. Skipped frames are split into those lost while the output was
  starting (nothing on screen yet) and those lost during playback, which can show as a stutter. Missed frames
  are ones the capture card never delivered.
- The remote's *Dropped frames* sensor now reads `0 dropped · 0 skipped · 0 missed`, leaving out start-up
  skips.
- **Offer HLG to sources** (`VPROC_EDID_HLG`, on by default): the capture card's EDID tells sources it accepts
  HLG, so HLG arrives as HLG instead of SDR.
- Every setting explains itself: hover over (or tap) a setting's name for a fuller description. System settings
  also show their `.env` name.

### Changed

- Processing latency is averaged over half a minute of settled playback, so the reading no longer flips between
  values.
- The lip-sync delay is worked out only once playback has settled, and from the average of several readings,
  so the queue filling at start-up no longer inflates it.

### Fixed

- The web page no longer runs wider than a phone's screen.

## [0.2.3] - 2026-11-19

### Added

- **LLDV (player-led Dolby Vision)** without an HDFury in the chain: with `VPROC_LLDV=true`, SDR-flagged BT.2020
  input is read as HDR at `VPROC_LLDV_PEAK` nits and tone-mapped like HDR10.
- **Lip sync with an AV processor**: vproc sends its own video delay, plus `VPROC_LIPSYNC_OFFSET`, to the URLs
  in `VPROC_LIPSYNC_URLS` (for example an AudioControl Hyperion's per-input lip-sync setting) whenever a new
  signal settles.
- **System settings** panel in the web page: display, input, lip-sync and logging settings can be changed
  there instead of in `.env`, and applied with a quick restart inside the container.
- The log records vproc's reading of each new signal.

### Fixed

- Lip-sync readings are only taken once the display's refresh rate is known, so the first estimate is no longer
  too low.

## [0.2.2] - 2026-11-18

### Added

- Choose the capture input from the Unfolded Circle remote (*Capture input*).
- *Dropped frames* and *Processing latency* sensors for the remote.

## [0.2.1] - 2026-11-17

### Fixed

- The HDMI link watch reads the display's SCDC status with SMBus byte reads, which work with more graphics
  drivers.

### Documentation

- How to recover from a black screen after switching inputs or power-cycling the display.

## [0.2.0] - 2026-11-17

### Added

- Choose the capture input (for example one of a Quad HDMI Recorder's four) in the web page; the choice is
  kept across restarts.
- The output restarts by itself when the display stops taking frames while the source keeps sending.
- **HDMI link watch** (`VPROC_DDC_DEVICE`): when the display loses the HDMI lock, vproc restores the picture.
- Beginner install and settings guides (`docs/INSTALL.md`, `docs/SETTINGS.md`), and a setup helper that also
  checks the capture card's firmware.
- Each version tag creates a GitHub release.

### Changed

- With no mode set, vproc picks the display's largest 16:9 mode instead of its "preferred" mode.
- Browsers always fetch the newest web page script and stylesheet after an update.

## [0.1.0] - 2026-11-16

The first public release.

- Captures from a Blackmagic DeckLink card and processes the picture with mpv and libplacebo: HDR10 and HLG
  tone mapping, gamut mapping, scaling and debanding.
- Outputs through Vulkan direct display, choosing modes from the display's own list and matching its refresh
  rate to the source.
- A web page and HTTP API for picture settings and presets, with automatic preset switching by signal type.
- An optional Unfolded Circle Remote integration, off by default.
- A hardware-free simulation (`compose.sim.yml`) for trying it without a capture card.
- Container images built and published on GitHub.

[Unreleased]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.9.0...HEAD
[0.9.0]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.8.1...v0.9.0
[0.8.1]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.7.1...v0.8.0
[0.7.1]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.2.6...v0.3.0
[0.2.6]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.2.5...v0.2.6
[0.2.5]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.2.4...v0.2.5
[0.2.4]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.2.3...v0.2.4
[0.2.3]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/fattykidd/mpv-vproc-web/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/fattykidd/mpv-vproc-web/releases/tag/v0.1.0
