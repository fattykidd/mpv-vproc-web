"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const el = (tag, props = {}, ...children) => {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null) continue;
    if (key.includes("-")) node.setAttribute(key, value);
    else node[key] = value;
  }
  for (const child of children) if (child != null) node.append(child);
  return node;
};

// Gives a label a description that shows on hover, or on a tap on touch screens
// (a tapped label takes focus, and the description shows while it has it).
const tip = (node, text) => {
  if (!text) return node;
  node.classList.add("tip");
  node.dataset.tip = text;
  node.tabIndex = 0;
  node.setAttribute("aria-description", text);
  return node;
};

// What each status row means, shown on hover or tap.
const STATUS_TIPS = {
  "Format": "The resolution and scan type of the signal arriving at the capture card.",
  "Frame rate": "The frame rate the source says it is sending.",
  "Encoding": "How the signal carries colour (RGB or YCbCr 4:2:2) and its bit depth.",
  "MaxCLL / FALL": "From the HDR metadata: the brightest pixel in the film, and its brightest frame on average.",
  "Picture": "The shape of the picture inside the frame, found from the black bars over the last 15 seconds, "
    + "or for the current shot with Reframe every shot on. With Fill windowboxed pictures on (System settings), "
    + "a picture with bars on all four sides is cropped to fill the screen; with Enlarge letterboxed pictures on, "
    + "one with bars above and below is made bigger within your limits. Subtitles found in the bars are kept "
    + "in view: the picture moves up or down, or is enlarged less, so they stay on screen.",
  "Mastering": "The brightness range of the display the film was graded on.",
  "State": "Playing: the picture is on screen. Ready: the output is up and waiting for a signal.",
  "Mode": "The resolution and refresh rate the display is driven at. With Wider mode for an exact rate on, a "
    + "source's rate the output size lacks can play in a wider mode, the picture stretched across it.",
  "Refresh": "The display's refresh rate.",
  "Rendering": "The rate frames are handed to the renderer.",
  "Target": "What the picture is prepared for: the display's gamut, gamma and peak brightness.",
  "Dropped": "Frames the renderer threw away because it fell behind. Each one is a visible stutter; it should stay at 0.",
  "Measured": "vproc's delay as measured while it plays: the frames mpv has read but not yet shown, on top of "
    + "the estimate above. More than a frame or so waiting means frames are queuing, and the picture is late "
    + "by that much.",
  "Peak lead": "How long before mpv shows a frame vproc has that frame's peak, as measured: the time it has to act "
    + "on a coming highlight. The lowest reading is the one that counts; dlcap → vproc is the part spent getting "
    + "the measurement to vproc. Look-ahead (System settings → Input) adds a frame's time for each frame it holds.",
  "Latency": "vproc's own delay from the capture card to the display, averaged over half a minute. "
    + "The display's own processing comes on top.",
  "Audio delay": "The delay last sent to the AV processor: vproc's latency plus your lip-sync offset.",
  "Alignment": "Picture alignment, set from the on-screen Picture menu: how far the picture is moved or resized "
    + "on the display, in its own pixels.",
  "Geometry": "8-point geometry, set from the on-screen Picture menu's Geometry page: how many of the picture's "
    + "corners and edge middles are moved to fit the screen.",
  "Network": "Whether vproc is announcing itself on the local network (System settings → Network), so remotes "
    + "and apps can find it by name.",
  "Projector": "The projector set under System settings → Projector: whether vproc reaches it over ADCP, whether "
    + "it's on, and its laser Output now, with the levels set for SDR and HDR.",
  "Hyperion": "Whether vproc is hearing the Hyperion set under On-screen info, for its volume and audio format.",
  "HDMI link": "Whether the display reports a locked HDMI signal. vproc restarts the output if it's lost.",
  "Device": "The capture input in use.",
  "Driver": "The Blackmagic Desktop Video driver version.",
  "Frames": "Frames handed to the renderer, out of everything the card captured.",
  "Skipped": "Frames skipped during playback because the renderer fell behind. Each one is a visible stutter.",
  "Skipped at start": "Frames that arrived while the output was still starting up. Expected, and never seen.",
  "Dropped at cuts": "The source sends frames a little faster than the display shows them, so now and then one has to go. Capture sees it coming, as frames start waiting for the display to make room, and lets one go at the next cut between shots, where nobody can see it, instead of in the middle of a shot.",
  "Missed by card": "Frames the source sent that the card never delivered. Each one is a visible stutter.",
  "Source clock": "How far the source's real frame rate is from its nominal rate, in parts per million, "
    + "measured against the server's clock. Shown after a minute of playback.",
};

const KIND_LABEL = { sdr: "SDR", hdr10: "HDR10", hlg: "HLG" };
const state = {
  token: localStorage.getItem("vproc-token") || "",
  schema: [],
  status: null,
  controls: new Map(),   // option name -> { row, set(value) }
  simple: null,          // the Simple controls and mpv's defaults, from /api/simple
  simpleRows: [],        // { row, group, set(values) }
  luts: [],              // uploaded display LUTs
  lutControls: [],       // refreshers for the LUT menus, after an upload or delete
  tab: localStorage.getItem("vproc-tab") || null,
  presetsKey: "",
  gameKey: "",           // so the game-mode markers are redrawn after the settings are rebuilt
  inputsKey: "",
  generator: null,       // the pattern generator's last status, for its controls
};

// ------------------------------------------------------------------ helpers

function toast(message, isError = false) {
  const node = el("div", { className: "toast" + (isError ? " error" : ""), textContent: message });
  $("#toasts").append(node);
  setTimeout(() => node.remove(), isError ? 6000 : 2500);
}

function ask(label, { value = "", input = true, ok = "OK" } = {}) {
  const dialog = $("#prompt");
  const field = $("#prompt-input");
  $("#prompt-label").textContent = label;
  $("#prompt-ok").textContent = ok;
  field.hidden = !input;
  field.value = value;
  dialog.showModal();
  if (input) field.select();
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => {
      resolve(dialog.returnValue === "ok" ? (input ? field.value.trim() : true) : null);
    }, { once: true });
  });
}

async function api(method, path, body) {
  const headers = { "Content-Type": "application/json" };
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  const res = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  if (res.status === 401) {
    const token = await ask("This processor needs an API token.", { ok: "Unlock" });
    if (token) {
      state.token = token;
      localStorage.setItem("vproc-token", token);
      connect();
      return api(method, path, body);
    }
    throw new Error("API token required");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map((d) => d.msg).join("; ") : data.detail;
    throw new Error(detail || `${res.status} ${res.statusText}`);
  }
  return data;
}

// Fetches a file from the API (with the token) and hands it to the browser as a download.
async function download(path) {
  const headers = state.token ? { Authorization: `Bearer ${state.token}` } : {};
  const res = await fetch(path, { headers });
  if (res.status === 401) {
    await api("GET", "/api/status");  // asks for the token, then try again
    return download(path);
  }
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw new Error(data.detail || `${res.status} ${res.statusText}`);
  }
  const name = /filename="?([^";]+)"?/.exec(res.headers.get("Content-Disposition") || "")?.[1] || path.split("/").pop();
  const url = URL.createObjectURL(await res.blob());
  const link = el("a", { href: url, download: name });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

async function run(action, success) {
  try {
    await action();
    if (success) toast(success);
  } catch (err) {
    toast(err.message, true);
  }
}

function debounce(fn, ms) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

function fmt(value, digits = 3) {
  if (value == null) return "—";
  if (typeof value !== "number") return String(value);
  const text = value.toFixed(digits);
  return text.includes(".") ? text.replace(/\.?0+$/, "") : text;  // 2.50 -> 2.5, but 10 stays 10
}

function facts(target, rows, tips = {}) {
  target.replaceChildren(...rows.filter(Boolean).flatMap(([k, v, bad]) => [
    tip(el("dt", { textContent: k }), tips[k]),
    el("dd", { textContent: v ?? "—", className: bad ? "bad" : "" }),
  ]));
}

// ------------------------------------------------------------------ status

function renderStatus(s) {
  state.status = s;
  const sig = s.signal;
  const pill = $("#signal-pill");
  if (sig.segment) {
    const kind = sig.colorimetry?.kind ?? "sdr";
    pill.dataset.kind = kind;
    pill.textContent = sig.colorimetry?.lldv ? "DOLBY VISION" : KIND_LABEL[kind];
    $("#signal-label").textContent = sig.label;
  } else {
    pill.dataset.kind = "none";
    pill.textContent = sig.present === false ? "NO SIGNAL" : "IDLE";
    $("#signal-label").textContent = s.capture.running ? "Waiting for a source" : "Capture is not running";
  }

  const seg = sig.segment;
  const c = sig.colorimetry;
  facts($("#signal-facts"), seg ? [
    ["Format", `${seg.width}×${seg.height} ${seg.field === "progressive" ? "progressive" : seg.field}`],
    ["Frame rate", `${fmt(seg.fps)} fps`],
    ["Encoding", `${seg.signal === "rgb444" ? "RGB 4:4:4" : "YCbCr 4:2:2"}, ${seg.bit_depth}-bit (${seg.pixel_format})`],
    c && c.kind !== "sdr" && ["MaxCLL / FALL", `${fmt(c.max_cll)} / ${fmt(c.max_fall)} nits`],
    c?.mastering && ["Mastering", `${fmt(c.mastering.min_luminance, 4)}–${fmt(c.mastering.max_luminance)} nits`],
    s.output.picture && ["Picture", pictureText(s.output.picture, s.size)],
  ] : [], STATUS_TIPS);

  const o = s.output;
  const target = o.target_params || {};
  const drops = (o.dropped_frames ?? 0) + (o.decoder_dropped_frames ?? 0);
  facts($("#output-facts"), [
    ["State", o.playing ? "Playing" : o.running ? "Ready" : "Stopped", !o.running],
    o.display_mode && ["Mode", o.stretch > 1
      ? `${o.display_mode} · picture stretched ${((o.stretch - 1) * 100).toFixed(1)} % wide, for the projector to squeeze back`
      : o.display_mode],
    ["Refresh", o.display_fps ? `${fmt(o.display_fps)} Hz` : null],
    ["Rendering", o.estimated_fps ? `${fmt(o.estimated_fps, 2)} fps` : null],
    ["Target", target.primaries ? `${target.primaries} · ${target.gamma}${target["max-luma"] ? ` · ${fmt(target["max-luma"], 0)} nits` : ""}` : null],
    ["Dropped", String(drops), drops > 0],
    o.latency_ms != null && ["Latency", `≈ ${o.latency_ms} ms (vproc only)`],
    o.pipeline && ["Measured", `${o.pipeline.latency_ms} ms · ${fmt(o.pipeline.waiting_frames, 1)} frames waiting in mpv`
      + (o.pipeline.held ? ` · ${o.pipeline.held} held for look-ahead` : ""),
      o.pipeline.waiting_frames >= 2],
    o.pipeline?.peak_lead && ["Peak lead", peakLeadText(o.pipeline.peak_lead)],
    s.lipsync?.enabled && ["Audio delay", s.lipsync.error ? "Failed (see problems)"
      : s.lipsync.delay_ms != null ? `${s.lipsync.delay_ms} ms` : "Waiting for a signal", Boolean(s.lipsync.error)],
    s.alignment && (s.alignment.x || s.alignment.y || s.alignment.size) && ["Alignment", alignmentText(s.alignment)],
    s.geometry?.moved && ["Geometry", `${s.geometry.moved} of 8 points moved`],
    s.network && (s.network.announcing || s.network.error) && ["Network",
      s.network.announcing ? "Announced as _vproc._tcp" : `Not announced: ${s.network.error}`, !s.network.announcing],
    s.projector && ["Projector", projectorText(s.projector), Boolean(s.projector.error)],
    s.hyperion && ["Hyperion", s.hyperion.connected ? "Listening" : s.hyperion.error ? `Not reached: ${s.hyperion.error}`
      : "Connecting…", !s.hyperion.connected && Boolean(s.hyperion.error)],
    o.hdmi_link?.watched && ["HDMI link",
      o.hdmi_link.locked == null ? "No answer" : o.hdmi_link.locked ? "Locked" : "Not locked", o.hdmi_link.locked === false],
  ], STATUS_TIPS);

  const cap = s.capture;
  const st = cap.stats || {};
  const skipped = cap.skipped || {};
  const missed = cap.missed ?? 0;
  const counting = st.captured != null;
  facts($("#capture-facts"), [
    ["Device", cap.device?.name ?? (cap.running ? "…" : "Not running"), !cap.running],
    ["Driver", cap.driver],
    ["Frames", counting ? `${st.written} shown of ${st.captured}` : null],
    ["Skipped", counting ? String(skipped.playback ?? 0) : null, skipped.playback > 0],
    counting && skipped.startup > 0 && ["Skipped at start", String(skipped.startup)],
    counting && (skipped.at_cuts > 0 || st.ahead_rate > 0) && ["Dropped at cuts", droppedAtCutsText(skipped.at_cuts ?? 0, st.ahead_rate)],
    ["Missed by card", counting ? String(missed) : null, missed > 0],
    cap.source_clock && ["Source clock", sourceClockText(cap.source_clock)],
  ], STATUS_TIPS);

  const errors = s.errors || [];
  $("#errors").hidden = errors.length === 0;
  $("#error-list").replaceChildren(...errors.slice(0, 6).map((e) => el("li", {},
    el("time", { textContent: new Date(e.time * 1000).toLocaleTimeString() }),
    el("span", { className: "src", textContent: e.source }),
    el("span", { textContent: e.message }),
  )));

  renderInputs(cap);
  renderPresets(s.presets);
  renderLive(s);
  if (s.pattern) { renderPattern(s.pattern); renderGenerator(s.pattern.generator); }
  if (s.game) renderGame(s.game);
  renderIntegrations(s.integrations || {});
}

// ------------------------------------------------------------------ live view

const LIVE_SECONDS = 60;
const LIVE_RANGE = [0.5, 10000];  // nits, on a log scale

function renderLive(s) {
  const o = s.output;
  const scene = o.scene;
  const now = Date.now();
  state.live = (state.live || []).filter((p) => now - p.t <= LIVE_SECONDS * 1000);
  // A cut since the last reading is marked on the graph at this reading.
  const cuts = o.cuts?.cuts ?? null;
  const cut = cuts != null && state.liveCuts != null && cuts > state.liveCuts;
  state.liveCuts = cuts;
  state.live.push({ t: now, peak: scene?.peak ?? null, average: scene?.average ?? null,
    frame: o.highlights?.frame_peak ?? null, cut });

  const c = s.signal.colorimetry;
  const displayPeak = (o.target_params || {})["max-luma"] ?? null;
  const sourcePeak = c && c.kind !== "sdr" ? (c.max_cll || c.mastering?.max_luminance || null) : null;
  const nits = (v, digits = 0) => v == null ? "—" : `${fmt(v, digits)} nits`;
  facts($("#live-facts"), [
    ["Scene peak", nits(scene?.peak)],
    ...(o.highlights ? [["Frame peak", nits(o.highlights.frame_peak)]] : []),
    ["Scene average", nits(scene?.average, scene?.average < 10 ? 1 : 0)],
    ["Display peak", nits(displayPeak)],
    ["Source peak", nits(sourcePeak)],
  ], LIVE_TIPS);
  $("#live-hint").hidden = Boolean(scene);

  const curve = $("#live-curve");
  const preset = s.presets.presets[s.presets.active] || {};
  curve.hidden = !o.playing;
  curve.dataset.on = preset["tone-mapping-visualize"] ? "1" : "";
  curve.textContent = preset["tone-mapping-visualize"] ? "Hide curve on screen" : "Show curve on screen";

  renderCompare(s.compare, o.playing);
  drawLive($("#live-graph"), state.live, now, displayPeak, sourcePeak);
  renderClips($("#live-clips"), o.highlights, o.guard);
  renderCuts($("#live-cuts"), o.cuts);
  renderRecorder(o.recorder, Boolean(o.highlights));
}

// ------------------------------------------------------------------ recorder

const PEAK_NAMES = {
  "hdr-peak-decay-rate": "Peak decay rate", "hdr-scene-threshold-low": "Scene threshold low",
  "hdr-scene-threshold-high": "Scene threshold high", "hdr-peak-percentile": "Peak percentile",
};

function renderRecorder(r, hdr) {
  if (!r) return;
  const record = $("#recorder-record");
  record.textContent = r.recording ? "Stop" : "Record";
  record.disabled = !r.recording && !hdr;
  $("#recorder-replay").disabled = r.recording || !r.frames;
  $("#recorder-download").disabled = r.recording || !r.frames;
  $("#recorder-load").disabled = r.recording;
  const ended = { full: "it reached five minutes", "the signal changed": "the signal changed", loaded: "" }[r.ended];
  $("#recorder-status").textContent = r.recording
    ? `Recording: ${clock(r.seconds)} of ${clock(r.most_seconds)}. Stop it when you have the scenes you want.`
    : r.frames
      ? `${r.ended === "loaded" ? "Loaded" : "Recorded"} ${clock(r.seconds)} (${r.frames.toLocaleString()} frames)`
        + `${ended ? `, stopped as ${ended}` : ""}. Change ${Object.values(PEAK_NAMES).join(", ")} under Tone `
        + "mapping, then Replay to see what they'd have done with the same frames."
      : "Records up to five minutes of an HDR film's measurements, frame by frame, to try the tone mapping's "
        + `peak detection settings on the same frames.${hdr ? "" : " Start an HDR film to record."}`;
}

function renderReplay(data) {
  const canvas = $("#recorder-graph");
  canvas.hidden = false;
  drawSeries(canvas, data.series, 0, data.seconds, ["0:00", clock(data.seconds)],
    [[data.display_peak || null, "--ok", "Display peak"]],
    [["frame", "--warn", 1], ["recorded", "--muted", 1.5], ["replayed", "--accent", 2]]);
  const changed = Object.keys(PEAK_NAMES).filter((k) => data.settings[k] !== data.recorded_settings[k]);
  const settings = changed.length
    ? changed.map((k) => `${PEAK_NAMES[k]} ${fmt(data.recorded_settings[k])} → ${fmt(data.settings[k])}`).join(", ")
    : "the recorded settings";
  const times = (c) => `${c.frames.toLocaleString()} frame${c.frames === 1 ? "" : "s"} (${c.episodes} time${c.episodes === 1 ? "" : "s"})`;
  const { recorded, model, replayed } = data.clipped;
  let text = `Replayed with ${settings}: highlights over the curve in ${times(replayed)}, against ${times(model)} with `
    + `the recorded settings (mpv: ${times(recorded)}).`;
  const moved = data.movement && data.movement.model ? data.movement.replayed / data.movement.model : null;
  if (moved != null && Math.abs(moved - 1) >= 0.05) {
    text += ` Within shots the curve moves ${fmt(moved, 1)}× as much as with the recorded settings`
      + (moved > 1 ? ", so brightness pumps more." : ", so brightness is steadier.");
  }
  text += " Purple: the curve's peak replayed; grey: as recorded; amber: each frame's own peak.";
  if (data.match_pq_percent != null) {
    text += ` The model follows what mpv did to within ${fmt(data.match_pq_percent, 1)} % of the PQ scale`
      + (data.match_pq_percent > 2 ? ", so take the replay as a rough guide." : ".");
  }
  const result = $("#recorder-result");
  result.hidden = false;
  result.textContent = text;
}

function bindRecorder() {
  $("#recorder-record").addEventListener("click", () => run(async () => {
    const recording = $("#recorder-record").textContent === "Record";
    renderRecorder(await api("PUT", "/api/recorder", { recording }), true);
  }));
  $("#recorder-replay").addEventListener("click", () => run(async () => {
    renderReplay(await api("POST", "/api/recorder/replay", {}));
  }));
  $("#recorder-download").addEventListener("click", () => run(() => download("/api/recorder/download")));
  $("#recorder-load").addEventListener("click", () => $("#recorder-file").click());
  $("#recorder-file").addEventListener("change", (event) => run(async () => {
    const file = event.target.files[0];
    event.target.value = "";
    if (!file) return;
    let data;
    try {
      data = JSON.parse(await file.text());
    } catch {
      throw new Error("that file isn't a vproc recording");
    }
    renderRecorder(await api("PUT", "/api/recorder/recording", data), false);
    renderReplay(await api("POST", "/api/recorder/replay", {}));
  }));
}

function renderClips(target, h, guard) {
  target.hidden = !h || !h.checked;
  if (target.hidden) return;
  const frames = (n) => `${n.toLocaleString()} frame${n === 1 ? "" : "s"}`;
  let text = `Highlights over the curve: none in ${frames(h.checked)}.`;
  if (h.clipped) {
    const share = fmt(100 * h.clipped / h.checked, h.clipped * 1000 < h.checked ? 2 : 1);
    text = `Highlights over the curve: ${h.episodes.toLocaleString()} time${h.episodes === 1 ? "" : "s"} in `
      + `${frames(h.checked)} (${frames(h.clipped)}, ${share} %), longest ${frames(h.longest)}.`;
    const last = (h.recent || [])[0];
    if (last) {
      text += ` Last: ${clock(last.at)} into this signal, ${frames(last.frames)}, a ${last.frame_peak.toLocaleString()}-nit frame `
        + `on a ${last.curve_peak.toLocaleString()}-nit curve.`;
    }
  }
  if (guard?.watching) {
    text += ` The guard stepped in ${guard.times.toLocaleString()} time${guard.times === 1 ? "" : "s"}`
      + `${h.rolled ? `, rolling off ${frames(h.rolled)} (counted at the peak it gave them)` : ""}`
      + `${guard.on ? ", and is in now" : ""}.`;
  }
  target.textContent = text;
}

// Picture alignment in words: "4 px right · 2 px up · 6 px wider".
function alignmentText(a) {
  const parts = [];
  if (a.x) parts.push(`${Math.abs(a.x)} px ${a.x > 0 ? "right" : "left"}`);
  if (a.y) parts.push(`${Math.abs(a.y)} px ${a.y > 0 ? "down" : "up"}`);
  if (a.size) parts.push(`${Math.abs(a.size)} px ${a.size > 0 ? "wider" : "narrower"}`);
  return parts.join(" · ");
}

// The projector in words: "Light output 40 (SDR: 40 · HDR: 90)", or why it can't be set.
function projectorText(p) {
  if (p.error) return `Not reached: ${p.error}`;
  if (!p.power) return "Connecting…";
  if (p.power !== "on") return `Projector ${p.power}`;
  const level = (v) => (v == null ? "its own" : v);
  const d = p.dimming;
  let dim = "";
  if (d?.active) {
    const scene = d.scene_peak != null ? ` · scene peak ${Math.round(d.scene_peak)} of ${Math.round(d.full_peak)} nits` : "";
    dim = (d.output !== p.hdr ? ` · dimmed, ${Math.round((1 - d.share) * 100)} % less light` : " · not dimmed") + scene;
  }
  const answer = p.answer_ms != null ? ` · answers in ${p.answer_ms} ms` : "";
  return `Light output ${p.light ?? "—"} (SDR: ${level(p.sdr)} · HDR: ${level(p.hdr)})${dim}${answer}`;
}

function clock(seconds) {
  if (seconds == null) return "—";
  const s = Math.floor(seconds), h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
  const pad = (n) => String(n).padStart(2, "0");
  return h ? `${h}:${pad(m)}:${pad(s % 60)}` : `${m}:${pad(s % 60)}`;
}

const LIVE_TIPS = {
  "Scene peak": "The brightest part of the picture, as the tone mapping measures it after Peak percentile. "
    + "This is what it maps down to your display's peak.",
  "Frame peak": "The capture's own measurement of each frame's peak, at the same Peak percentile: the thin amber "
    + "line. Where it runs well above Scene peak, the frame's highlights were over the curve.",
  "Scene average": "The picture's average brightness. Dark scenes sit low; a cut to daylight jumps.",
  "Display peak": "The brightness the tone mapping aims at (Display peak, or Brightness under Simple).",
  "Source peak": "The source's brightest pixel (MaxCLL), or its mastering display's peak when MaxCLL isn't sent.",
};

function renderCuts(target, c) {
  if (!target) return;
  target.hidden = !c;
  if (!c) return;
  let text = `Cuts between shots: ${c.cuts.toLocaleString()} in ${clock(c.seconds)}`;
  if (c.average_shot != null) text += `, a new shot every ${c.average_shot} s on average`;
  text += ".";
  if (c.last_at != null) text += ` Last: ${clock(c.last_at)} into this signal.`;
  target.textContent = text;
}

function drawLive(canvas, points, now, displayPeak, sourcePeak) {
  drawSeries(canvas, points, now - LIVE_SECONDS * 1000, now, ["−60 s", "now"],
    [[sourcePeak, "--hdr", "Source peak"], [displayPeak, "--ok", "Display peak"]],
    [["average", "--muted", 1.5], ["frame", "--warn", 1], ["peak", "--accent", 2]]);
}

// Brightness over time on a log scale: points' t runs from t0 to t1 across the plot, edges labels
// its two ends, levels are dashed lines across it ([nits, colour, name]) and lines are the points'
// values drawn ([key, colour, width]). A point with cut set gets a tick in a strip under the plot.
function drawSeries(canvas, points, t0, t1, edges, levels, lines) {
  const ratio = window.devicePixelRatio || 1;
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width) return;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const g = canvas.getContext("2d");
  g.scale(ratio, ratio);

  const css = getComputedStyle(document.documentElement);
  const color = (name) => css.getPropertyValue(name).trim();
  // Below the plot: a strip for the cut ticks, then the time labels.
  const left = 46, right = 8, top = 8, cutStrip = 14, bottom = 18 + cutStrip;
  const plotW = width - left - right, plotH = height - top - bottom;
  const [lo, hi] = LIVE_RANGE.map(Math.log10);
  const y = (v) => top + plotH * (1 - (Math.log10(Math.max(v, LIVE_RANGE[0])) - lo) / (hi - lo));
  const x = (t) => left + plotW * (t1 > t0 ? (t - t0) / (t1 - t0) : 1);

  g.font = "11px " + getComputedStyle(document.body).fontFamily;
  g.textBaseline = "middle";
  g.lineWidth = 1;
  for (const v of [1, 10, 100, 1000, 10000]) {
    g.strokeStyle = color("--line");
    g.beginPath(); g.moveTo(left, y(v)); g.lineTo(width - right, y(v)); g.stroke();
    g.fillStyle = color("--muted");
    g.textAlign = "right";
    g.fillText(v >= 1000 ? `${v / 1000}k` : String(v), left - 8, y(v));
  }
  g.textAlign = "left";
  g.textBaseline = "alphabetic";
  g.fillText(edges[0], left, height - 4);
  g.textAlign = "right";
  g.fillText(edges[1], width - right, height - 4);

  const level = (v, name, label) => {
    if (v == null) return;
    g.setLineDash([4, 4]);
    g.strokeStyle = color(name);
    g.beginPath(); g.moveTo(left, y(v)); g.lineTo(width - right, y(v)); g.stroke();
    g.setLineDash([]);
    g.fillStyle = color(name);
    g.textAlign = "left";
    g.fillText(label, left + 6, y(v) - 4);
  };
  for (const [v, name, label] of levels) level(v, name, label);

  // Cuts between shots: a short tick in the strip under the plot, clear of the lines.
  g.strokeStyle = color("--muted");
  g.lineWidth = 1;
  const strip = top + plotH + 4;
  for (const p of points) {
    if (!p.cut) continue;
    g.beginPath(); g.moveTo(x(p.t), strip); g.lineTo(x(p.t), strip + cutStrip - 6); g.stroke();
  }

  const line = (key, name, width_) => {
    g.strokeStyle = color(name);
    g.lineWidth = width_;
    g.beginPath();
    let drawing = false;
    for (const p of points) {
      if (p[key] == null) { drawing = false; continue; }
      if (drawing) g.lineTo(x(p.t), y(p[key])); else g.moveTo(x(p.t), y(p[key]));
      drawing = true;
    }
    g.stroke();
  };
  for (const [key, name, w] of lines) line(key, name, w);
}

// ------------------------------------------------------------------ test patterns

const PATTERN_INTRO = "Shows a pattern in place of the source, through the same processing, to set up your "
  + "display: black and white level, gamma, colour, and a white field to measure peak brightness.";

function renderPattern(pattern) {
  const select = $("#pattern-select");
  if (select.options.length !== pattern.available.length + 1) {
    select.replaceChildren(el("option", { value: "", textContent: "Off" }),
      ...pattern.available.map((p) => el("option", { value: p.name, textContent: p.label })));
  }
  if (document.activeElement !== select) select.value = pattern.active ?? "";
  const active = pattern.available.find((p) => p.name === pattern.active);
  $("#pattern-hint").textContent = active ? active.hint : PATTERN_INTRO;
}

// The pattern generator: connected to calibration software or waiting for it, and the patch it's showing.
function renderGenerator(g) {
  if (!g) return;
  state.generator = g;
  const on = g.state !== "off";
  $("#pgen-connect").textContent = on ? "Disconnect" : "Connect";
  const host = $("#pgen-host"), port = $("#pgen-port");
  if (g.host && document.activeElement !== host && !host.value) host.value = g.host;
  if (on && document.activeElement !== port) port.value = g.port;
  for (const chip of document.querySelectorAll(".pgen [data-hdr]")) {
    chip.setAttribute("aria-pressed", String(chip.dataset.hdr === String(g.hdr)));
  }
  $("#pgen-skip-lut").checked = g.skip_lut;
  const status = $("#pgen-status");
  status.hidden = !on;
  status.className = `pgen-status ${g.state === "connected" ? "on" : ""}`;
  if (g.state === "connecting") {
    status.textContent = `Waiting for the calibration software at ${g.host}:${g.port}. Start measuring in it.`;
  } else if (g.state === "connected") {
    const last = g.last;
    const [, , w, h] = last ? last.window : [0, 0, 1, 1];
    const field = w >= 0.999 && h >= 0.999 ? "full field" : `${Math.round(w * h * 100)} % window`;
    status.textContent = `Connected to ${g.host}:${g.port}` + (last
      ? ` · patch ${g.patches} · RGB ${last.rgb.join(" ")} (${last.bits}-bit) · ${field}`
      : " · waiting for its first patch");
  }
}

function sendGenerator(changes) {
  const g = state.generator || {};
  const body = { connect: (g.state || "off") !== "off", host: $("#pgen-host").value.trim(),
    port: Number($("#pgen-port").value) || 20002, hdr: Boolean(g.hdr), skip_lut: g.skip_lut ?? true, ...changes };
  return run(() => api("PUT", "/api/pattern-generator", body));
}

// The live comparison: the HDR picture without tone mapping for a minute, against the curve.
// Freeze & split: the frame frozen, without tone mapping on the left and tone mapped on the right.
// Both stay in view while something plays; with SDR, a press says there's nothing tone mapped to compare.
function renderCompare(c, playing) {
  const button = $("#live-compare"), split = $("#live-split"), note = $("#live-compare-note");
  const live = Boolean(c && c.live), frozen = Boolean(c && c.split);
  button.hidden = !(c && (playing || live));
  split.hidden = !(c && (playing || frozen));
  button.setAttribute("aria-pressed", String(live));
  split.setAttribute("aria-pressed", String(frozen));
  note.hidden = !(live || frozen);
  if (frozen) {
    note.textContent = "Frozen and split: without tone mapping on the left, tone mapped on the right";
  } else if (live) {
    note.textContent = `Comparing live: showing without tone mapping · back to ${c.curve || "the curve"} in ${c.seconds_left} s`;
  }
}

// ------------------------------------------------------------------ game mode

function renderGame(game) {
  const key = JSON.stringify(game);
  if (key === state.gameKey) return;
  state.gameKey = key;

  for (const chip of $("#game-mode").querySelectorAll("button")) {
    chip.setAttribute("aria-pressed", String(chip.dataset.mode === game.mode));
  }
  const status = $("#game-state");
  const [text, tone] = gameStateText(game);
  status.textContent = text;
  status.className = `game-state ${tone}`;

  const auto = game.auto || {};
  $("#game-auto").hidden = game.mode !== "auto";
  $("#game-inputs").replaceChildren(...[1, 2, 3, 4, 5, 6, 7].map((number) => {
    const box = el("input", { type: "checkbox", checked: game.inputs.includes(number) });
    box.addEventListener("change", () => {
      const inputs = new Set(game.inputs);
      if (box.checked) inputs.add(number); else inputs.delete(number);
      run(() => api("PUT", "/api/game-mode", { inputs: [...inputs] }));
    });
    const name = (auto.names || {})[number];
    return el("label", {}, box, el("span", { textContent: name ? `HDMI ${number} · ${name}` : `HDMI ${number}` }));
  }));

  $("#game-changes").replaceChildren(...game.changes.map((change) => {
    const box = el("input", { type: "checkbox", checked: change.enabled });
    box.addEventListener("change", () =>
      run(() => api("PUT", "/api/game-mode", { changes: { [change.key]: box.checked } })));
    return el("label", { className: "game-change" }, box,
      el("span", {}, el("span", { className: "name", textContent: change.label }),
        el("span", { className: "help", textContent: change.help })));
  }));

  // Settings game mode is overriding are marked, so a value that doesn't seem to apply makes sense.
  for (const [name, { row }] of state.controls) {
    const value = game.overrides[name];
    row.classList.toggle("game-override", value !== undefined);
    row.title = value !== undefined ? `Game mode is using ${value === false ? "off" : value} for this` : "";
  }
}

// What game mode is doing, and with Auto, why; and a tone for the line: "on", "warn" or "".
function gameStateText(game) {
  const ahead = `render-ahead ${game.render_ahead} frame${game.render_ahead === 1 ? "" : "s"}`;
  if (game.mode === "on") return [`On · ${ahead}`, "on"];
  if (game.mode === "off") return ["Off", ""];
  const auto = game.auto || {};
  if (!auto.hyperion) return ["Auto needs the Hyperion's address, under System settings → On-screen info.", "warn"];
  if (!auto.reachable) {
    return [auto.input == null ? "Auto: looking for the Hyperion…"
      : `Auto: can't reach the Hyperion, so game mode stays ${game.on ? "on" : "off"}.`, "warn"];
  }
  const where = auto.input_name || "no input";
  if (!game.on) return [`Auto: off, the Hyperion is on ${where}.`, ""];
  return [auto.allm && !game.inputs.includes(auto.input)
    ? `On now: ${where} is asking for low latency · ${ahead}`
    : `On now: the Hyperion is on ${where}, a game input · ${ahead}`, "on"];
}

function peakLeadText(lead) {
  const transit = lead.transit_ms != null ? ` · dlcap → vproc ${fmt(lead.transit_ms, 1)} ms` : "";
  return `${lead.lead_ms} ms ahead of the picture (lowest ${lead.lowest_ms} ms)${transit}`;
}

function pictureText(p, size) {
  const shape = `${p.aspect.toFixed(2)}:1`;
  const box = p.windowboxed ? " · windowboxed" : p.letterboxed ? " · letterboxed" : "";
  const shown = p.enlarged ? ", enlarged" : p.filled ? ", filled to the screen" : "";
  const chosen = size && size.chosen ? ` · size ${size.current} for this signal` : "";
  const subtitles = subtitlesText(p.subtitles || []);
  return `${shape}${box}${shown}${chosen}${subtitles}${p.shots ? " · this shot" : ""}`;
}

function subtitlesText(sides) {
  if (!sides.length) return "";
  const where = sides.length === 2 ? "both bars" : `the ${sides[0]} bar`;
  return ` · subtitles in ${where} kept in view`;
}

function droppedAtCutsText(count, rate) {
  return rate > 0 ? `${count} · one due every ${Math.round(1 / rate)} s` : String(count);
}

function sourceClockText(clock) {
  if (clock.ppm == null) return `Measuring… (${clock.measured_for} s)`;
  const sign = clock.ppm > 0 ? "+" : clock.ppm < 0 ? "−" : "±";
  return `${sign}${Math.abs(clock.ppm).toFixed(1)} ppm · ${clock.fps.toFixed(4)} fps`;
}

// ------------------------------------------------------------------ integrations

function renderIntegrations(integrations) {
  const uc = integrations.uc_remote;
  if (!uc) return;
  const toggle = $("#uc-remote-enabled");
  if (!toggle.disabled) toggle.checked = uc.enabled;
  $("#uc-remote-state").textContent = !uc.enabled ? "Off" : uc.running ? `On · port ${uc.port}` : "Starting…";
  const error = $("#uc-remote-error");
  error.hidden = !uc.error;
  error.textContent = uc.error || "";
}

// The value sent back for an input: its persistent id where the card has one, else its position.
const inputSpec = (d) => (d.persistent_id >= 0 ? `id:${d.persistent_id}` : String(d.index));

function renderInputs(cap) {
  const select = $("#input-select");
  const inputs = (cap.devices || []).filter((d) => d.can_capture);
  select.hidden = inputs.length < 2;
  if (document.activeElement === select) return;
  const key = JSON.stringify([inputs, cap.selected, cap.device?.index]);
  if (key === state.inputsKey) return;
  state.inputsKey = key;

  // What's open now; failing that (e.g. the chosen input is missing), what was asked for.
  const current = inputs.find((d) => d.index === cap.device?.index)
    ?? inputs.find((d) => inputSpec(d) === cap.selected || String(d.index) === cap.selected);
  select.replaceChildren(
    ...(current ? [] : [el("option", { value: "", textContent: "Choose an input", disabled: true })]),
    ...inputs.map((d) => el("option", { value: inputSpec(d), textContent: d.name })),
  );
  select.value = current ? inputSpec(current) : "";
}

function bindInputs() {
  const select = $("#input-select");
  select.addEventListener("change", () => {
    const name = select.selectedOptions[0]?.textContent;
    run(() => api("PUT", "/api/input", { device: select.value }), `Switching to ${name}`);
    select.blur();
  });
}

function bindIntegrations() {
  const pattern = $("#pattern-select");
  pattern.addEventListener("change", () =>
    run(() => api("PUT", "/api/pattern", { name: pattern.value || null })));

  const compare = $("#live-compare");
  compare.addEventListener("click", () => run(() =>
    api("PUT", "/api/compare", { live: compare.getAttribute("aria-pressed") !== "true" })));
  const split = $("#live-split");
  split.addEventListener("click", () => run(() =>
    api("PUT", "/api/compare", { split: split.getAttribute("aria-pressed") !== "true" })));

  const curve = $("#live-curve");
  curve.addEventListener("click", () => run(() =>
    api("PATCH", "/api/settings", { values: { "tone-mapping-visualize": !curve.dataset.on } })));

  $("#pgen-form").addEventListener("submit", (event) => {
    event.preventDefault();
    sendGenerator({ connect: ((state.generator || {}).state || "off") === "off" });
  });
  for (const chip of document.querySelectorAll(".pgen [data-hdr]")) {
    chip.addEventListener("click", () => sendGenerator({ hdr: chip.dataset.hdr === "true" }));
  }
  $("#pgen-skip-lut").addEventListener("change", (event) => sendGenerator({ skip_lut: event.target.checked }));

  for (const chip of $("#game-mode").querySelectorAll("button")) {
    chip.addEventListener("click", () => run(() => api("PUT", "/api/game-mode", { mode: chip.dataset.mode }),
      { off: "Game mode off", on: "Game mode on", auto: "Game mode follows the Hyperion" }[chip.dataset.mode]));
  }

  const toggle = $("#uc-remote-enabled");
  toggle.addEventListener("change", async () => {
    const enabled = toggle.checked;
    toggle.disabled = true;
    try {
      await api("PUT", "/api/integrations/uc-remote", { enabled });
      toast(enabled ? "Remote integration on" : "Remote integration off");
    } catch (err) {
      toggle.checked = !enabled;
      toast(err.message, true);
    } finally {
      toggle.disabled = false;
    }
  });
}

// ------------------------------------------------------------------ presets

function renderPresets(p) {
  const key = JSON.stringify(p);
  if (key === state.presetsKey) return;
  state.presetsKey = key;
  const names = Object.keys(p.presets);

  const select = $("#preset-select");
  if (document.activeElement !== select) {
    select.replaceChildren(...names.map((n) => el("option", { value: n, textContent: n })));
    select.value = p.active;
  }
  $("#auto-enabled").checked = p.auto_switch;

  const map = $("#auto-map");
  map.replaceChildren(...["sdr", "hdr10", "hlg"].map((kind) => {
    const s = el("select", { "aria-label": `Preset for ${KIND_LABEL[kind]}` },
      el("option", { value: "", textContent: "Keep current" }),
      ...names.map((n) => el("option", { value: n, textContent: n })));
    s.value = p.auto[kind] ?? "";
    s.disabled = !p.auto_switch;
    s.addEventListener("change", () => run(() => api("PUT", "/api/auto-switch", { auto: { [kind]: s.value || null } })));
    return el("label", {}, KIND_LABEL[kind], s);
  }));

  const values = p.presets[p.active] || {};
  for (const [name, control] of state.controls) control.set(values[name]);
  for (const simple of state.simpleRows) simple.set(values);
  if (state.simple && !state.simpleDefaultsAsked && !Object.keys(state.simple.defaults).length
      && state.status?.output?.running) {
    // mpv's defaults arrive once it has started: read them (once) so unset settings place the sliders right.
    state.simpleDefaultsAsked = true;
    loadSimple().then(() => { state.presetsKey = ""; if (state.status) renderPresets(state.status.presets); });
  }
}

function bindPresetControls() {
  $("#preset-select").addEventListener("change", (e) =>
    run(() => api("POST", `/api/presets/${encodeURIComponent(e.target.value)}/activate`), `Preset “${e.target.value}”`));

  $("#auto-enabled").addEventListener("change", (e) =>
    run(() => api("PUT", "/api/auto-switch", { enabled: e.target.checked })));

  $("#preset-new").addEventListener("click", async () => {
    const active = state.status?.presets.active;
    const name = await ask(`New preset (starts as a copy of “${active}”)`, { ok: "Create" });
    if (!name) return;
    run(async () => {
      await api("POST", "/api/presets", { name, copy_from: active });
      await api("POST", `/api/presets/${encodeURIComponent(name)}/activate`);
    }, `Created “${name}”`);
  });

  $("#preset-rename").addEventListener("click", async () => {
    const active = state.status?.presets.active;
    const name = await ask("Rename preset", { value: active, ok: "Rename" });
    if (!name || name === active) return;
    run(() => api("PATCH", `/api/presets/${encodeURIComponent(active)}`, { name }), "Renamed");
  });

  $("#preset-delete").addEventListener("click", async () => {
    const active = state.status?.presets.active;
    if (!(await ask(`Delete the preset “${active}”?`, { input: false, ok: "Delete" }))) return;
    run(() => api("DELETE", `/api/presets/${encodeURIComponent(active)}`), "Deleted");
  });
}

// ------------------------------------------------------------------ settings

function sendSetting(name, value) {
  return run(() => api("PATCH", "/api/settings", { values: { [name]: value } }));
}

function numberControl(opt, row) {
  const wrap = el("div", { className: "control" });
  const number = el("input", { type: "number", min: opt.minimum, max: opt.maximum, step: opt.step ?? "any", placeholder: "default" });
  const span = (opt.maximum - opt.minimum) / (opt.step || 1);
  const range = span <= 5000 ? el("input", { type: "range", min: opt.minimum, max: opt.maximum, step: opt.step ?? "any" }) : null;
  if (range) range.value = (opt.minimum + opt.maximum) / 2;  // neutral until a value is set
  const chips = (opt.keywords || []).map((k) => el("button", { type: "button", className: "chip", textContent: k }));
  number.setAttribute("aria-label", opt.label);
  range?.setAttribute("aria-label", opt.label);

  const push = debounce((v) => sendSetting(opt.name, v), 150);
  const fromInput = (raw) => {
    if (raw === "") return;
    const v = Number(raw);
    if (Number.isNaN(v)) return;
    number.value = raw;
    if (range) range.value = raw;
    chips.forEach((c) => c.setAttribute("aria-pressed", "false"));
    row.classList.add("overridden");
    push(v);
  };
  range?.addEventListener("input", () => fromInput(range.value));
  number.addEventListener("change", () => fromInput(number.value));
  for (const chip of chips) {
    chip.addEventListener("click", () => {
      chips.forEach((c) => c.setAttribute("aria-pressed", String(c === chip)));
      number.value = "";
      row.classList.add("overridden");
      sendSetting(opt.name, chip.textContent);
    });
  }
  if (range) wrap.append(range);
  wrap.append(number, ...chips);

  return {
    node: wrap,
    set(value) {
      const isKeyword = typeof value === "string" && (opt.keywords || []).includes(value);
      chips.forEach((c) => c.setAttribute("aria-pressed", String(isKeyword && c.textContent === value)));
      if (document.activeElement === number || document.activeElement === range) return;
      number.value = typeof value === "number" ? value : "";
      if (range && typeof value === "number") range.value = value;
    },
  };
}

function choiceControl(opt) {
  const select = el("select", { "aria-label": opt.label },
    el("option", { value: "", textContent: "default", disabled: true }),
    ...opt.choices.map((c) => el("option", { value: c, textContent: c })));
  select.addEventListener("change", () => sendSetting(opt.name, select.value));
  return {
    node: el("div", { className: "control" }, select),
    set(value) { if (document.activeElement !== select) select.value = value ?? ""; },
  };
}

function toggleControl(opt) {
  const input = el("input", { type: "checkbox" });
  input.addEventListener("change", () => sendSetting(opt.name, input.checked));
  const label = el("label", { className: "switch" }, input, el("span", { className: "track" }));
  input.setAttribute("aria-label", opt.label);
  return { node: el("div", { className: "control" }, label), set(value) { input.checked = value === true; } };
}

// A preset's display LUT: one of the uploaded .cube files, or none; with upload and delete.
function lutControl(opt) {
  const select = el("select", { "aria-label": opt.label });
  const file = el("input", { type: "file", accept: ".cube", hidden: true });
  const upload = el("button", { type: "button", className: "ghost small", textContent: "Upload…" });
  const remove = el("button", { type: "button", className: "ghost small danger", textContent: "Delete" });
  let current = "";

  const fill = () => {
    select.replaceChildren(el("option", { value: "", textContent: "None" }),
      ...state.luts.map((name) => el("option", { value: name, textContent: name })));
    if (current && !state.luts.includes(current)) {
      select.append(el("option", { value: current, textContent: `${current} (missing)` }));
    }
    select.value = current;
    remove.disabled = !current || !state.luts.includes(current);
  };
  state.lutControls.push(fill);

  select.addEventListener("change", () => {
    current = select.value;
    remove.disabled = !current;
    sendSetting(opt.name, current);
  });
  upload.addEventListener("click", () => file.click());
  file.addEventListener("change", () => run(async () => {
    const chosen = file.files[0];
    file.value = "";
    if (!chosen) return;
    const result = await sendFile("PUT", `/api/luts/${encodeURIComponent(chosen.name)}`, chosen);
    setLuts(result.luts);
    await sendSetting(opt.name, chosen.name);
    toast(`Uploaded ${chosen.name} (${result.size}-point LUT)`);
  }));
  // Deletes the LUT shown, taking it off this preset first (another preset still using it keeps it).
  remove.addEventListener("click", async () => {
    const name = current;
    if (!name || !(await ask(`Delete the LUT ${name}?`, { input: false, ok: "Delete" }))) return;
    run(async () => {
      await api("PATCH", "/api/settings", { values: { [opt.name]: "" } });
      current = "";
      setLuts((await api("DELETE", `/api/luts/${encodeURIComponent(name)}`)).luts);
    }, "LUT deleted");
  });

  return {
    node: el("div", { className: "control" }, select, upload, remove, file),
    set(value) {
      current = value ?? "";
      if (document.activeElement !== select) fill();
      remove.disabled = !current || !state.luts.includes(current);
    },
  };
}

function setLuts(names) {
  state.luts = names;
  for (const fill of state.lutControls) fill();
}

// Sends a file as the request body, e.g. an uploaded LUT.
async function sendFile(method, path, file) {
  const headers = { "Content-Type": "application/octet-stream" };
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  const res = await fetch(path, { method, headers, body: file });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `${res.status} ${res.statusText}`);
  return data;
}

// ------------------------------------------------------------------ simple controls

const SIMPLE_TAB = "Simple";

// Where a Simple control stands for these values: the step they match exactly, or else
// the nearest step (then marked custom), judged by the first setting the control moves.
function simplePosition(control, values) {
  const current = (name) => values[name] ?? state.simple.defaults[name];
  const same = (a, b) => typeof a === "number" && typeof b === "number"
    ? Math.abs(a - b) <= Math.max(1e-6, Math.abs(b) * 1e-4) : a === b;
  const exact = control.steps.findIndex((step) => Object.entries(step).every(([k, v]) => same(current(k), v)));
  if (exact >= 0) return { index: exact, exact: true };
  const key = Object.keys(control.steps[0])[0];
  const value = current(key);
  // "auto" (or not yet known): mpv decides, so the slider rests at 0 and says so.
  if (typeof value !== "number") return { index: control.zero, exact: false, label: value === "auto" ? "auto" : "—" };
  const logScale = control.steps.every((s) => s[key] > 0) && value > 0;
  const distance = (v) => logScale ? Math.abs(Math.log(v) - Math.log(value)) : Math.abs(v - value);
  let index = 0;
  control.steps.forEach((s, i) => { if (distance(s[key]) < distance(control.steps[index][key])) index = i; });
  return { index, exact: false };
}

function simpleRow(control) {
  const row = el("div", { className: "setting simple" });
  const range = el("input", { type: "range", min: control.minimum, max: control.maximum, step: 1, value: 0,
    "aria-label": control.label });
  const readout = el("output", { className: "readout", textContent: "0" });
  const show = (position, exact, label) => {
    readout.textContent = label ?? (!exact ? "custom" : position > 0 ? `+${position}` : String(position));
    row.classList.toggle("overridden", !label && (!exact || position !== 0));
  };
  const send = debounce((position) => run(() =>
    api("PATCH", "/api/settings", { values: control.steps[position + control.zero] })), 150);
  range.addEventListener("input", () => {
    const position = Number(range.value);
    show(position, true);
    send(position);
  });
  const reset = el("button", { type: "button", className: "ghost small reset", textContent: "Reset", title: "Back to 0" });
  reset.addEventListener("click", () => {
    range.value = 0;
    show(0, true);
    run(() => api("PATCH", "/api/settings", { values: control.steps[control.zero] }));
  });
  row.append(
    el("div", {},
      tip(el("div", { className: "name", textContent: control.label }), control.about),
      el("div", { className: "help", textContent: control.help })),
    el("div", { className: "control" },
      el("span", { className: "end", textContent: control.lower }), range,
      el("span", { className: "end", textContent: control.higher }), readout),
    reset,
  );
  return {
    row,
    group: SIMPLE_TAB,
    set(values) {
      if (document.activeElement === range) return;
      const { index, exact, label } = simplePosition(control, values);
      range.value = index - control.zero;
      show(index - control.zero, exact, label);
    },
  };
}

async function loadSimple() {
  try {
    state.simple = await api("GET", "/api/simple");
  } catch {
    state.simple = null;  // an older server, or not ready: the Simple tab is left out
  }
}

function buildSettings() {
  const groups = [...(state.simple ? [SIMPLE_TAB] : []), ...new Set(state.schema.map((o) => o.group))];
  if (!groups.includes(state.tab)) state.tab = groups[0];
  const panel = $("#settings");
  const tabs = $("#tabs");

  const show = (group) => {
    state.tab = group;
    localStorage.setItem("vproc-tab", group);
    for (const b of tabs.children) b.setAttribute("aria-selected", String(b.textContent === group));
    for (const { row, group: g } of [...state.controls.values(), ...state.simpleRows]) row.hidden = g !== group;
  };

  tabs.replaceChildren(...groups.map((g) => {
    const b = el("button", { type: "button", textContent: g, role: "tab" });
    b.addEventListener("click", () => show(g));
    return b;
  }));

  panel.replaceChildren();
  state.gameKey = "";
  state.lutControls = [];
  state.simpleRows = (state.simple?.controls || []).map(simpleRow);
  if (state.simpleRows.length) {
    panel.append(...state.simpleRows.map((r) => r.row));
    state.simpleRows[0].row.before(el("p", { className: "hint simple-hint", textContent:
      "Six plain controls over the detailed settings. Each moves the settings shown under the other tabs; "
      + "hover over a name to see exactly which. 0 is the recommended starting point." }));
    state.simpleRows.push({ row: panel.firstChild, group: SIMPLE_TAB, set() {} });
  }
  for (const opt of state.schema) {
    const row = el("div", { className: "setting" });
    const control = opt.kind === "number" ? numberControl(opt, row)
      : opt.kind === "toggle" ? toggleControl(opt)
        : opt.kind === "lut" ? lutControl(opt) : choiceControl(opt);
    const reset = el("button", { type: "button", className: "ghost small reset", textContent: "Reset", title: "Use mpv's default" });
    reset.addEventListener("click", () => run(() => api("DELETE", `/api/settings/${encodeURIComponent(opt.name)}`)));
    row.append(
      el("div", {},
        tip(el("div", { className: "name", textContent: opt.label }), opt.about),
        opt.help ? el("div", { className: "help", textContent: opt.help }) : null),
      control.node,
      reset,
    );
    panel.append(row);
    state.controls.set(opt.name, {
      row,
      group: opt.group,
      set(value) {
        row.classList.toggle("overridden", value !== undefined);
        control.set(value);
      },
    });
  }
  show(state.tab);
}

// ------------------------------------------------------------------ system settings

const SOURCE_LABEL = { saved: "Set here", env: "From .env", default: "Default" };

function serviceControl(field, save) {
  if (field.kind === "toggle") {
    const box = el("input", { type: "checkbox", checked: field.value === "true" });
    box.addEventListener("change", () => save(box.checked ? "true" : "false"));
    return el("label", { className: "switch" }, box, el("span", { className: "track", "aria-hidden": "true" }));
  }
  if (field.kind === "choice") {
    const select = el("select", {}, ...field.choices.map((c) => el("option", { value: c, textContent: c })));
    select.value = field.value;
    select.addEventListener("change", () => save(select.value));
    return select;
  }
  const input = el("input", {
    type: field.kind === "number" ? "number" : "text",
    value: field.value, placeholder: field.placeholder || "", step: field.kind === "number" ? "any" : undefined,
  });
  input.addEventListener("change", () => save(input.value));
  return input;
}

async function refreshSimple() {
  await loadSimple();
  buildSettings();
  state.presetsKey = "";
  if (state.status) renderPresets(state.status.presets);
}

function renderService(data) {
  state.service = data;
  const box = $("#service-fields");
  const groups = [...new Set(data.fields.map((f) => f.group))];
  box.replaceChildren(...groups.flatMap((group) => [
    el("h3", { textContent: group }),
    ...data.fields.filter((f) => f.group === group).map((field) => {
      const save = (value) => run(async () => {
        renderService(await api("PUT", "/api/service-settings", { changes: { [field.key]: value } }));
        if (field.key.startsWith("SCREEN_")) await refreshSimple();  // the sliders are built around the screen
      }, field.live ? "Saved and applied" : "Saved")
        .then(() => renderService(state.service));  // on error, put the field back
      const reset = el("button", { type: "button", className: "ghost small reset", textContent: "Reset",
        title: field.env_value != null ? `Back to .env: ${field.env_value}` : "Back to the default" });
      reset.addEventListener("click", () => save(null));
      return el("div", { className: "setting" + (field.source === "saved" ? " overridden" : "") },
        el("div", {},
          tip(el("div", { className: "name", textContent: field.label }), `In .env: VPROC_${field.key}`),
          el("div", { className: "help", textContent: field.help }),
          el("div", { className: "source", textContent: SOURCE_LABEL[field.source]
            + (field.value !== field.running ? ` · running with ${field.running || "(empty)"}` : "") })),
        serviceControl(field, save),
        reset);
    }),
  ]));
  facts($("#service-host"), data.host_only.map((h) => [h.name, h.help]));

  const apply = $("#service-apply");
  apply.disabled = !data.restart_needed || !data.can_restart;
  $("#service-status").textContent = !data.can_restart ? "Apply is unavailable when vproc runs outside its service."
    : data.restart_needed ? "Saved. Press Apply to use the new settings." : "";
}

function bindService() {
  $("#service").addEventListener("toggle", (e) => {
    if (e.target.open) run(async () => renderService(await api("GET", "/api/service-settings")));
  }, { once: false });
  $("#service-apply").addEventListener("click", async () => {
    const cautions = state.service.fields.filter((f) => f.caution && f.value !== f.running).map((f) => `${f.label}: ${f.caution}`);
    if (cautions.length && !(await ask(`${cautions.join("\n")}\n\nApply anyway?`, { input: false, ok: "Apply" }))) return;
    await run(() => api("POST", "/api/service-settings/apply"), "Restarting vproc…");
    state.reloadService = true;  // read the settings again once the connection is back
  });
}

// ------------------------------------------------------------------ tools

function bindTools() {
  $("#osd-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const message = $("#osd-text").value.trim();
    if (message) run(() => api("POST", "/api/osd", { message, duration_ms: 4000 }), "Message shown");
  });
  const actions = {
    stats: () => run(() => api("POST", "/api/stats-overlay", {})),
    "restart-output": () => run(() => api("POST", "/api/restart/output"), "Restarting output"),
    "restart-capture": () => run(() => api("POST", "/api/restart/capture"), "Restarting capture"),
    grab: () => run(async () => {
      const grab = await api("POST", "/api/frame-grab", { kind: $("#grab-kind").value });
      await download(`/api/frame-grabs/${encodeURIComponent(grab.name)}`);
    }, "Frame grabbed"),
    diagnostics: () => run(() => download("/api/diagnostics"), "Diagnostics downloaded"),
  };
  for (const b of document.querySelectorAll("[data-action]")) b.addEventListener("click", actions[b.dataset.action]);
}

// ------------------------------------------------------------------ live updates

let socket;
let retry = 1000;

function connect() {
  socket?.close();
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const query = state.token ? `?token=${encodeURIComponent(state.token)}` : "";
  const ws = new WebSocket(`${proto}://${location.host}/api/ws${query}`);
  socket = ws;
  const conn = $("#conn");
  ws.onopen = () => {
    retry = 1000; conn.dataset.state = "live"; conn.textContent = "Live";
    if (state.reloadService) {
      state.reloadService = false;
      run(async () => renderService(await api("GET", "/api/service-settings")), "vproc restarted with the new settings");
    }
  };
  ws.onmessage = (e) => renderStatus(JSON.parse(e.data));
  ws.onclose = (e) => {
    if (socket !== ws) return;
    conn.dataset.state = "down";
    if (e.code === 4401) {
      conn.textContent = "Locked";
      api("GET", "/api/status").catch(() => {});  // triggers the token prompt
      return;
    }
    conn.textContent = "Reconnecting…";
    setTimeout(connect, retry);
    retry = Math.min(retry * 2, 10000);
  };
}

async function init() {
  bindPresetControls();
  bindInputs();
  bindIntegrations();
  bindRecorder();
  bindService();
  bindTools();
  try {
    state.schema = await api("GET", "/api/schema");
    await loadSimple();
    state.luts = (await api("GET", "/api/luts").catch(() => ({ luts: [] }))).luts;
    buildSettings();
    renderStatus(await api("GET", "/api/status"));
  } catch (err) {
    toast(err.message, true);
  }
  connect();
  if (typeof offerSetup === "function") offerSetup();  // setup.js: the first-run setup, until it's done
}

init();
