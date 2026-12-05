"use strict";

// The first-run setup: a few short steps that fill in the System settings that matter most.
// It's offered until it's finished or closed, and can be run again from System settings.
// Every value it sets is an ordinary setting, changeable later. Uses app.js's helpers.

const FILM_RATES = [23.976, 24];

// One step: a title, a body built from the current settings, and what Next saves.
// `fields` maps a System settings key to its field (value, running, ...); `inputs` collects
// the step's controls so save() can read them back.
const SETUP_STEPS = [
  {
    title: "Welcome",
    body: () => [
      el("p", { textContent: "A few questions to set vproc up for your display and system. Each step "
        + "can be skipped, and everything here can be changed later under System settings." }),
    ],
  },
  {
    title: "Your display",
    body: ({ fields, modes }, inputs) => {
      const sizes = Object.keys(modes);  // largest first
      const current = fields.OUTPUT_SIZE.value || fields.OUTPUT_SIZE.running;
      const hasFilmRate = (s) => (modes[s] || []).some((r) => FILM_RATES.some((f) => Math.abs(r - f) < 0.01));
      const rates = el("p", { className: "hint" });
      let size;
      if (sizes.length) {
        size = el("select", {},
          el("option", { value: "", textContent: "Leave the display's own resolution" }),
          ...sizes.map((s) => el("option", { value: s, textContent: s.replace("x", " × ") })));
        // The size in use; failing that, the largest that can show films at their own rate.
        size.value = sizes.includes(current) ? current : sizes.find(hasFilmRate) ?? sizes[0];
        const describe = () => {
          const offered = modes[size.value] || [];
          const films = hasFilmRate(size.value);
          rates.textContent = !size.value ? "Refresh-rate matching needs a size."
            : `At this size the display offers ${offered.map((r) => fmt(r)).join(", ")} Hz.`
              + (films ? "" : " It has no film rate (23.976 or 24 Hz), so films will play at a higher rate "
                + "with uneven motion.");
        };
        size.addEventListener("change", describe);
        describe();
      } else {
        size = el("input", { type: "text", value: current, placeholder: "3840x2160" });
        rates.textContent = "The display's mode list isn't available yet; type the resolution it runs at.";
      }
      const match = el("input", { type: "checkbox", checked: fields.MATCH_REFRESH.value === "true" });
      inputs.OUTPUT_SIZE = size;
      inputs.MATCH_REFRESH = match;
      return [
        el("p", { textContent: "vproc switches the display to suit each source: 23.976 Hz for films, 50 Hz "
          + "for European TV, and so on. Choose the resolution your display runs at." }),
        setupRow("Output size", size), rates,
        setupRow("Match refresh rate", switchFor(match)),
      ];
    },
    save: (inputs) => ({
      OUTPUT_SIZE: inputs.OUTPUT_SIZE.value.trim(),
      MATCH_REFRESH: inputs.MATCH_REFRESH.checked ? "true" : "false",
    }),
  },
  {
    title: "Your screen",
    body: ({ fields }, inputs) => {
      inputs.SCREEN_PEAK = el("input", { type: "number", min: 10, max: 10000, step: "any",
        value: fields.SCREEN_PEAK.value });
      inputs.SCREEN_CONTRAST = el("input", { type: "number", min: 10, max: 1000000, step: 1,
        value: fields.SCREEN_CONTRAST.value });
      return [
        el("p", { textContent: "How bright your screen gets, and its contrast, in the picture mode you watch "
          + "in. HDR is tone-mapped to fit the peak, and the Simple controls' Brightness and Shadows start "
          + "from these." }),
        setupRow("Peak (nits)", inputs.SCREEN_PEAK),
        el("p", { className: "hint", textContent: "Measured with a meter on a full-white window is best. "
          + "Projectors often measure 50–150 nits; TVs several hundred. Unsure? 100 is a safe start." }),
        setupRow("Native contrast (:1)", inputs.SCREEN_CONTRAST),
        el("p", { className: "hint", textContent: "The on/off contrast without a dynamic iris or local "
          + "dimming, e.g. 8700 for 8700:1. Unsure? Leave 1000." }),
      ];
    },
    save: (inputs) => ({ SCREEN_PEAK: inputs.SCREEN_PEAK.value, SCREEN_CONTRAST: inputs.SCREEN_CONTRAST.value }),
  },
  {
    title: "Gamma on the display",
    body: () => {
      const values = state.status?.presets?.presets?.[state.status.presets.active] || {};
      const trc = values["target-trc"] || "auto";
      return [
        el("p", { textContent: "vproc sends the picture for a display set to gamma 2.4, as films are "
          + "mastered (Display transfer: BT.1886). Set your display's gamma to 2.4 to match." }),
        el("p", { className: "hint", textContent: "Many picture modes ship with gamma correction off, which "
          + "leaves the panel's own response, often nearer 2.2: faces and mid-tones then look too bright and "
          + `flat. The active preset's Display transfer is ${trc}.` }),
      ];
    },
  },
  {
    title: "Lip sync",
    body: ({ fields }, inputs) => {
      inputs.LIPSYNC_URLS = el("input", { type: "text", value: fields.LIPSYNC_URLS.value,
        placeholder: fields.LIPSYNC_URLS.placeholder });
      inputs.LIPSYNC_METHOD = el("select", {},
        ...fields.LIPSYNC_METHOD.choices.map((c) => el("option", { value: c, textContent: c })));
      inputs.LIPSYNC_METHOD.value = fields.LIPSYNC_METHOD.value;
      inputs.LIPSYNC_OFFSET = el("input", { type: "number", step: 1, value: fields.LIPSYNC_OFFSET.value });
      return [
        el("p", { textContent: "vproc delays the picture. It can tell your audio processor to delay the sound "
          + "by the same amount, so lips stay in sync at every frame rate. Leave the URL empty to skip this." }),
        setupRow("URL", inputs.LIPSYNC_URLS),
        el("p", { className: "hint", textContent: "Your audio processor's lip-sync address, with {delay_ms} "
          + "where the number goes. Several can be separated by commas." }),
        setupRow("HTTP method", inputs.LIPSYNC_METHOD),
        setupRow("Offset (ms)", inputs.LIPSYNC_OFFSET),
        el("p", { className: "hint", textContent: "Added for the display's own processing. Start at 0 and "
          + "adjust with an A/V sync test video; the Output panel shows the delay sent and any error." }),
      ];
    },
    save: (inputs) => ({
      LIPSYNC_URLS: inputs.LIPSYNC_URLS.value.trim(),
      LIPSYNC_METHOD: inputs.LIPSYNC_METHOD.value,
      LIPSYNC_OFFSET: inputs.LIPSYNC_OFFSET.value,
    }),
  },
  {
    title: "Unfolded Circle Remote",
    body: (_, inputs) => {
      inputs.remote = el("input", { type: "checkbox",
        checked: Boolean(state.status?.integrations?.uc_remote?.enabled) });
      return [
        el("p", { textContent: "vproc can appear on an Unfolded Circle Remote Two or Remote 3: presets, game "
          + "mode, lip sync and signal info. While off, nothing is announced on your network." }),
        setupRow("Turn on the integration", switchFor(inputs.remote)),
      ];
    },
    apply: async (inputs) => {
      const enabled = inputs.remote.checked;
      if (enabled !== Boolean(state.status?.integrations?.uc_remote?.enabled)) {
        await api("PUT", "/api/integrations/uc-remote", { enabled });
      }
    },
  },
  {
    title: "All set",
    body: ({ service }) => [
      el("p", { textContent: service.restart_needed
        ? "Some of these settings take effect when vproc restarts, which takes a few seconds."
        : "Everything is in effect. Fine-tune the picture with the Simple controls." }),
      el("p", { className: "hint", textContent: "Run this again any time from System settings." }),
    ],
  },
];

const setupRow = (label, control) => el("label", { className: "setup-row" }, el("span", { textContent: label }), control);
const switchFor = (box) => el("span", { className: "switch" }, box, el("span", { className: "track", "aria-hidden": "true" }));

const setup = { step: 0, inputs: {}, context: null };

async function offerSetup() {
  try {
    const { done } = await api("GET", "/api/setup");
    if (!done) await openSetup();
  } catch (err) {
    toast(err.message, true);
  }
}

async function openSetup() {
  const [info, service] = await Promise.all([api("GET", "/api/setup"), api("GET", "/api/service-settings")]);
  setup.context = { modes: info.display_modes, service, fields: Object.fromEntries(service.fields.map((f) => [f.key, f])) };
  setup.step = 0;
  showSetupStep();
  $("#setup").showModal();
}

function showSetupStep() {
  const step = SETUP_STEPS[setup.step];
  const last = setup.step === SETUP_STEPS.length - 1;
  setup.inputs = {};
  $("#setup-progress").textContent = `Step ${setup.step + 1} of ${SETUP_STEPS.length}`;
  $("#setup-title").textContent = step.title;
  $("#setup-body").replaceChildren(...step.body(setup.context, setup.inputs));
  $("#setup-back").hidden = setup.step === 0;
  $("#setup-skip").hidden = !(step.save || step.apply);
  const restart = last && setup.context.service.restart_needed && setup.context.service.can_restart;
  $("#setup-next").textContent = !last ? (setup.step === 0 ? "Start" : "Next") : restart ? "Restart vproc" : "Done";
}

// Saves the step's values that differ from what's saved, and moves on.
async function nextSetupStep() {
  const step = SETUP_STEPS[setup.step];
  if (setup.step === SETUP_STEPS.length - 1) return finishSetup(true);
  const values = step.save?.(setup.inputs) || {};
  const changes = Object.fromEntries(Object.entries(values)
    .filter(([key, value]) => value !== setup.context.fields[key].value)
    .map(([key, value]) => [key, value === "" ? null : value]));
  try {
    if (Object.keys(changes).length) {
      const service = await api("PUT", "/api/service-settings", { changes });
      setup.context.service = service;
      setup.context.fields = Object.fromEntries(service.fields.map((f) => [f.key, f]));
      if (state.service) renderService(service);
      if (Object.keys(changes).some((k) => k.startsWith("SCREEN_"))) await refreshSimple();
    }
    await step.apply?.(setup.inputs);
  } catch (err) {
    toast(err.message, true);
    return;  // stay on the step so the value can be corrected
  }
  setup.step += 1;
  showSetupStep();
}

// Closing at any point counts as done: the setup isn't offered again, but stays in System settings.
async function finishSetup(fromLastStep = false) {
  $("#setup").close();
  await run(() => api("PUT", "/api/setup", { done: true }));
  const service = setup.context?.service;
  if (fromLastStep && service?.restart_needed && service.can_restart) {
    await run(() => api("POST", "/api/service-settings/apply"), "Restarting vproc…");
    state.reloadService = true;
  }
}

function bindSetup() {
  $("#setup-next").addEventListener("click", nextSetupStep);
  $("#setup-skip").addEventListener("click", () => { setup.step += 1; showSetupStep(); });
  $("#setup-back").addEventListener("click", () => { setup.step -= 1; showSetupStep(); });
  $("#setup-close").addEventListener("click", () => finishSetup());
  $("#setup").addEventListener("cancel", (e) => { e.preventDefault(); finishSetup(); });
  $("#setup-open").addEventListener("click", () => run(openSetup));
}

bindSetup();
