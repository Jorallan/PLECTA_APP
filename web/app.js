/** Controller: catalog -> controls -> run -> views. No state the server owns. */
import { ProjectionView } from "./view2d.js";
import { DepthView } from "./view3d.js";

const $ = (selector) => document.querySelector(selector);
const state = { catalog: [], settings: {}, scene: null, result: null,
                busy: false, semUrl: null, tunedParams: null,
                untunedMetrics: null, autoTimer: null,
                pick: null, pinned: false };

const projection = new ProjectionView($("#canvas2d"));
const depth = new DepthView($("#canvas3d"));
// the re-rendered SEM is the same 2-D viewer with the overlays switched off,
// so the two images are always shown at the same place and magnification
const resem = new ProjectionView($("#canvasSem"));
resem.setOptions({ showInstances: false, showCrossings: false, showGrazing: false });
let syncing = false;
const link = (from, to) => (view) => {
  if (syncing) return;
  syncing = true;
  to.syncView(view);
  syncing = false;
};
projection.onView = link(projection, resem);
resem.onView = link(resem, projection);

const NM_PER = { px: 1, nm: 1, um: 1000 };
const UNIT_LABEL = { px: "px", nm: "nm", um: "\u00b5m" };

/** Pixels are what the app solves in; this is presentation only. */
function inUnit(px) {
  const scale = state.result?.scale;
  const unit = scale?.unit || "px";
  if (unit === "px" || !scale?.nm_per_px) return { value: px, unit: "px" };
  return { value: (px * scale.nm_per_px) / NM_PER[unit], unit };
}

/** Precision follows magnitude: "0.1 µm" throws away what "134.9 px" said. */
function formatLength(px) {
  const { value, unit } = inUnit(px);
  const magnitude = Math.abs(value);
  const digits = magnitude >= 100 ? 0 : magnitude >= 10 ? 1 : magnitude >= 1 ? 2 : 4;
  return `${value.toFixed(digits)} ${UNIT_LABEL[unit]}`;
}

function setStatus(text, kind = "") {
  const node = $("#status");
  node.textContent = text;
  node.className = kind;
}

async function api(path, options) {
  const response = await fetch(path, options);
  const payload = response.headers.get("Content-Type")?.includes("json")
    ? await response.json() : null;
  if (!response.ok) throw new Error(payload?.error || `${response.status} ${response.statusText}`);
  return payload;
}

const post = (path, body) => api(path, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

/* -- controls ------------------------------------------------------------- */

function buildControls() {
  const host = $("#parameter-groups");
  host.innerHTML = "";
  const groups = new Map();
  for (const entry of state.catalog) {
    if (!groups.has(entry.group)) groups.set(entry.group, []);
    groups.get(entry.group).push(entry);
  }
  for (const [group, entries] of groups) {
    const section = document.createElement("section");
    section.className = "block";
    section.dataset.group = group;
    section.innerHTML = `<h2><span class="chevron">\u25bc</span>${group}`
      + `<span class="count">${entries.length}</span></h2>`;
    const body = document.createElement("div");
    body.className = "block-body";
    for (const entry of entries) body.appendChild(buildField(entry));
    section.appendChild(body);
    section.querySelector("h2").addEventListener("click", () => {
      section.classList.toggle("collapsed");
      rememberCollapse();
    });
    host.appendChild(section);
  }
  restoreCollapse();
  applyVisibility();
}

function buildField(entry) {
  const field = document.createElement("div");
  field.className = "field";
  field.dataset.name = entry.name;
  const value = state.settings[entry.name];

  if (entry.kind === "path") {
    const buttons = (entry.pickers || []).map(([kind, label]) =>
      `<button data-pick="${kind}">${label}</button>`).join("");
    field.innerHTML = `<label for="p-${entry.name}">${entry.label}</label>
      <input type="text" id="p-${entry.name}" spellcheck="false">
      <div class="row">${buttons}</div>
      <div class="help">${entry.help}</div>`;
    const input = field.querySelector("input");
    input.value = value || "";
    const commit = async (path) => {
      state.settings[entry.name] = path;
      input.value = path;
      if (state.settings.scene_path) await loadScene();
    };
    input.addEventListener("change", () => commit(input.value.trim()));
    for (const button of field.querySelectorAll("button[data-pick]")) {
      button.addEventListener("click", async () => {
        // the dialog is native and modal on the server side; block the button
        // rather than let a second one be opened behind the first
        button.disabled = true;
        try {
          const picked = await post("/api/pick", {
            kind: button.dataset.pick, start: input.value || state.settings.scene_path,
          });
          if (picked.path) await commit(picked.path);
        } catch (error) {
          setStatus(error.message, "error");
        } finally {
          button.disabled = false;
        }
      });
    }
    return field;
  }

  if (entry.kind === "toggle") {
    field.innerHTML = `<div class="toggle"><input type="checkbox" id="p-${entry.name}">
      <label for="p-${entry.name}">${entry.label}</label></div>
      <div class="help">${entry.help}</div>`;
    const input = field.querySelector("input");
    input.checked = Boolean(value);
    input.addEventListener("change", () => {
      state.settings[entry.name] = input.checked;
      applyVisibility();
      maybeRun();
    });
    return field;
  }

  if (entry.kind === "choice") {
    const options = entry.choices.map(([key, label]) =>
      `<option value="${key}">${label}</option>`).join("");
    field.innerHTML = `<label for="p-${entry.name}">${entry.label}</label>
      <select id="p-${entry.name}">${options}</select>
      <div class="help">${entry.help}</div>`;
    const select = field.querySelector("select");
    select.value = value;
    select.addEventListener("change", () => {
      state.settings[entry.name] = select.value;
      applyVisibility();
      maybeRun();
    });
    return field;
  }

  // number: slider and box are two views of one value (the user's preference)
  field.innerHTML = `<label for="p-${entry.name}">${entry.label}</label>
    <div class="numeric">
      <input type="range" id="p-${entry.name}" min="${entry.min}" max="${entry.max}" step="${entry.step}">
      <input type="number" min="${entry.min}" max="${entry.max}" step="${entry.step}">
    </div>
    <div class="help">${entry.help}</div>`;
  const [slider, box] = field.querySelectorAll("input");
  slider.value = value;
  box.value = value;
  const commit = (source, mirror) => {
    const number = Number(source.value);
    if (!Number.isFinite(number)) return;
    const clamped = Math.min(entry.max, Math.max(entry.min, number));
    state.settings[entry.name] = clamped;
    mirror.value = clamped;
    if (source !== box) box.value = clamped;
  };
  // live while dragging, but only re-run when the slider is let go
  slider.addEventListener("input", () => commit(slider, box));
  slider.addEventListener("change", () => maybeRun());
  box.addEventListener("change", () => { commit(box, slider); maybeRun(); });
  return field;
}

/* Which panels are folded away is a per-user habit, so it outlives a reload. */
const COLLAPSE_KEY = "plecta-app.collapsed";

function rememberCollapse() {
  const folded = [...document.querySelectorAll("section.block.collapsed")]
    .map((section) => section.dataset.group)
    .filter(Boolean);
  try {
    localStorage.setItem(COLLAPSE_KEY, JSON.stringify(folded));
  } catch (error) { /* private mode: the panels just do not persist */ }
}

function restoreCollapse() {
  let folded = [];
  try {
    folded = JSON.parse(localStorage.getItem(COLLAPSE_KEY) || "[]");
  } catch (error) { return; }
  for (const section of document.querySelectorAll("section.block[data-group]")) {
    section.classList.toggle("collapsed", folded.includes(section.dataset.group));
  }
}

/** `visible_when` hides parameters that the current mode makes meaningless,
 *  which is the only reason a control ever disappears. */
function applyVisibility() {
  for (const entry of state.catalog) {
    const field = document.querySelector(`.field[data-name="${entry.name}"]`);
    if (!field || !entry.visible_when) continue;
    const shown = Object.entries(entry.visible_when)
      .every(([key, want]) => state.settings[key] === want);
    field.classList.toggle("hidden", !shown);
  }
}

/* -- scene ---------------------------------------------------------------- */

async function loadScene() {
  const path = state.settings.scene_path;
  if (!path) return null;
  setStatus("loading instances…", "busy");
  try {
    const query = `path=${encodeURIComponent(path)}`
      + `&image=${encodeURIComponent(state.settings.image_path || "")}`;
    const scene = await api(`/api/scene?${query}`);
    state.scene = scene;
    $("#scene-info").textContent =
      `${scene.name} — ${scene.n_instances} instances, ${scene.n_points} points, `
      + `${scene.width}×${scene.height} px, from ${scene.source_kind}`
      + `${scene.has_image ? ", grayscale found" : ", no grayscale"}`;
    $("#scene-notes").textContent = (scene.notes || []).join(" · ");
    // offer the detected scale, but never overwrite a value already typed
    const field = $("#p-pixel_size_nm");
    if (field && scene.pixel_size_nm && !Number(state.settings.pixel_size_nm)) {
      state.settings.pixel_size_nm = scene.pixel_size_nm;
      for (const input of field.parentElement.querySelectorAll("input")) {
        input.value = scene.pixel_size_nm;
      }
    }
    projection.setScene({ width: scene.width, height: scene.height },
                        scene.has_image ? `/api/image?${query}` : null);
    setStatus(`${scene.n_instances} instances loaded`);
    return scene;
  } catch (error) {
    state.scene = null;
    $("#scene-info").textContent = "";
    setStatus(error.message, "error");
    return null;
  }
}

/* -- run ------------------------------------------------------------------ */

function annotate(result) {
  let zMin = Infinity, zMax = -Infinity, layerMax = 0, levelMax = 0;
  const levelOf = new Map();
  for (const record of result.instances) {
    if (record.z < zMin) zMin = record.z;
    if (record.z > zMax) zMax = record.z;
    if (record.layer > layerMax) layerMax = record.layer;
    if (record.level > levelMax) levelMax = record.level;
    levelOf.set(record.id, record.level);
  }
  result._extent = { zMin: Number.isFinite(zMin) ? zMin : 0,
                     zMax: Number.isFinite(zMax) ? zMax : 1,
                     layerMax: Math.max(1, layerMax),
                     levelMax: Math.max(1, levelMax) };
  // the slider slices by stack LEVEL, not by PLECTA's K: with no image evidence
  // K collapses to 1 for a film that is still hundreds of pixels thick
  result._layerOf = levelOf;
  result._layerMax = levelMax;
  return result;
}

/** The layer bar spans both views, so its range lives here, not in a view. */
function syncLayerBar(result) {
  const max = result ? result._layerMax : 0;
  for (const id of ["#layer-from", "#layer-to"]) {
    const slider = $(id);
    slider.max = max;
    slider.value = id === "#layer-from" ? 0 : max;
  }
  applyLayerFocus();
}

function applyLayerFocus() {
  const from = Number($("#layer-from").value);
  const to = Number($("#layer-to").value);
  const range = [Math.min(from, to), Math.max(from, to)];
  const mode = $("#layer-mode").value;
  const total = Number($("#layer-to").max) + 1;
  $("#layer-readout").textContent = mode === "all"
    ? `all ${total}` : `${range[0]} – ${range[1]} of ${total}`;
  projection.setOptions({ layerMode: mode, layerRange: range });
  depth.setOptions({ layerMode: mode, layerRange: range });
}

/** Re-run only if the user asked for that, and never on top of a running job. */
function maybeRun() {
  if (!$("#auto-run").checked || !state.result) return;
  clearTimeout(state.autoTimer);
  state.autoTimer = setTimeout(() => run(), 120);
}

async function run() {
  if (state.busy || !state.settings.scene_path) return;
  state.busy = true;
  $("#run").disabled = true;
  setStatus("reconstructing…", "busy");
  const started = performance.now();
  try {
    const result = annotate(await post("/api/run", { settings: state.settings }));
    state.result = result;
    state.tunedParams = null;
    state.untunedMetrics = null;
    setHighlight(null);
    showInspector(null);
    projection.setResult(result);
    projection.setOptions({ scale: result.scale });
    resem.setOptions({ scale: result.scale });
    depth.setResult(result);
    syncLayerBar(result);
    renderReport(result);
    const wall = ((performance.now() - started) / 1000).toFixed(2);
    $("#timing").textContent =
      `${result.report.total_s.toFixed(2)} s compute, ${wall} s round trip`;
    setStatus("done");
  } catch (error) {
    setStatus(error.message, "error");
  } finally {
    state.busy = false;
    $("#run").disabled = false;
  }
}

function renderReport(result) {
  const r = result.report;
  const violations = r.clearance_violations.length;
  const stats = [
    ["instances", r.n_instances, ""],
    ["crossings", r.n_crossings, ""],
    ["decided", r.n_decided, ""],
    ["abstained", r.n_abstained, r.n_abstained ? "warn" : ""],
    ["flipped", r.n_relations_flipped, r.n_relations_flipped ? "warn" : ""],
    ["raw cycles", r.n_precedence_cycles_raw, r.n_precedence_cycles_raw ? "warn" : ""],
    ["grazing", `${r.n_grazing_overlaps}${r.grazing_constrained ? "" : " (free)"}`,
      r.grazing_constrained ? "" : "warn"],
    ["K decided", r.n_layers, ""],
    ["stack levels", r.n_stack_levels, ""],
    ["thickness", formatLength(r.film_thickness_px), ""],
    ["interpenetrating", violations, violations ? "bad" : ""],
  ];
  $("#report").innerHTML = stats
    .map(([label, value, kind]) => `<span class="stat ${kind}">${label} <b>${value}</b></span>`)
    .join("");
}

/* -- crossing inspector --------------------------------------------------- */

/** Hovering explores, clicking pins. Both views share one selection, so a
 *  crossing picked in the projection lights up in the depth view too. */
function setHighlight(crossing, pinned = false) {
  state.pick = crossing;
  state.pinned = pinned && Boolean(crossing);
  projection.setOptions({ highlight: crossing });
  resem.setOptions({ highlight: crossing });
  depth.setOptions({ highlight: crossing });
}

function relatedCount(crossing) {
  if (!state.result || crossing.cycle === null || crossing.cycle === undefined) return 0;
  return state.result.crossings.filter((c) => c.cycle === crossing.cycle).length - 1;
}

function showInspector(crossing, x, y, pinned) {
  const node = $("#inspector");
  if (!crossing) { node.classList.add("hidden"); return; }
  const grazing = crossing.kind === "grazing";
  const rows = [];
  const line = (label, value, cls = "") =>
    rows.push(`<div class="row"><span>${label}</span><b class="${cls}">${value}</b></div>`);

  if (grazing) {
    line("kind", "grazing overlap");
    line("evidence", "none possible", "abstain");
  } else {
    line("p(i over j)", crossing.p_over === null ? "\u2014" : crossing.p_over.toFixed(3));
    line("evidence", crossing.abstain ? "abstained" : "decided",
         crossing.abstain ? "abstain" : "");
  }
  if (crossing.over !== null) {
    line("on top", `rod ${crossing.over}`);
  } else {
    line("on top", "not claimed", "abstain");
  }
  if (crossing.flipped) line("global order", "OVERRULED the evidence", "flip");

  let verdict = "";
  if (crossing.flipped) {
    const kin = relatedCount(crossing);
    verdict = kin
      ? `<div class="verdict flip">Flipped. The local reading contradicts
         ${kin} other relation${kin === 1 ? "" : "s"} it is tangled with —
         they cannot all be true with one height per filament, so the
         cheapest set was reversed. The others are ringed in violet.</div>`
      : `<div class="verdict flip">Flipped. No single cycle contains it: the
         linear order for its component could not satisfy this relation
         alongside the stronger ones around it.</div>`;
  } else if (crossing.abstain && !grazing) {
    verdict = `<div class="verdict abstain">Inside the abstention band, so no
      side was claimed. The two rods are still separated in z.</div>`;
  } else if (grazing) {
    verdict = `<div class="verdict">These two overlap in projection without
      their centrelines crossing, so there is no occlusion to read.</div>`;
  }

  node.innerHTML = `<h4>rods ${crossing.i} \u00d7 ${crossing.j}</h4>`
    + rows.join("")
    + verdict
    + `<div class="hint">${pinned ? "click again to release"
        : "click to keep this open"}</div>`;
  node.classList.remove("hidden");
  node.classList.toggle("pinned", pinned);
  const box = node.getBoundingClientRect();
  const left = Math.min(x + 16, window.innerWidth - box.width - 12);
  const top = Math.min(y + 16, window.innerHeight - box.height - 12);
  node.style.left = `${Math.max(8, left)}px`;
  node.style.top = `${Math.max(8, top)}px`;
}

/** Wire one view's canvas to the shared selection. */
function makeInspectable(view, canvas) {
  canvas.addEventListener("pointermove", (event) => {
    if (event.buttons) return;                 // do not fight a drag
    if (state.pinned) return;
    const hit = view.pick(event.clientX, event.clientY);
    if (hit !== state.pick) setHighlight(hit, false);
    showInspector(hit, event.clientX, event.clientY, false);
  });
  canvas.addEventListener("pointerleave", () => {
    if (state.pinned) return;
    setHighlight(null);
    showInspector(null);
  });
  canvas.addEventListener("click", (event) => {
    const hit = view.pick(event.clientX, event.clientY);
    if (!hit) { setHighlight(null); showInspector(null); return; }
    const same = state.pick && hit.i === state.pick.i && hit.j === state.pick.j
      && hit.x === state.pick.x && hit.y === state.pick.y;
    if (same && state.pinned) { setHighlight(null); showInspector(null); return; }
    setHighlight(hit, true);
    showInspector(hit, event.clientX, event.clientY, true);
  });
}

/* -- re-rendered SEM ------------------------------------------------------ */

/** Slider values on top of anything a tune left behind (detector bias, yield
 *  exponent and background have no sliders), so moving one slider overrides
 *  just that one and keeps the rest of the fit. */
function renderParams() {
  return {
    ...(state.tunedParams || {}),
    focus_depth: Number($("#sem-focus").value),
    defocus: Number($("#sem-defocus").value),
    shadow_depth: Number($("#sem-shadow").value),
    noise: Number($("#sem-noise").value),
    match_input: $("#sem-match").checked,
  };
}

async function tuneSem() {
  if (!state.result) { setStatus("run a reconstruction first", "error"); return; }
  const button = $("#sem-tune");
  button.disabled = true;
  setStatus("fitting the appearance model to the input…", "busy");
  try {
    const fit = await post("/api/tune", { settings: state.settings, render: renderParams() });
    state.tunedParams = fit.params;
    // reflect the fit in the sliders that exist
    $("#sem-focus").value = fit.params.focus_depth;
    $("#sem-defocus").value = fit.params.defocus;
    $("#sem-shadow").value = fit.params.shadow_depth;
    state.untunedMetrics = fit.before;
    await renderSem();
    setStatus(`tuned: r ${fit.before.pearson_r} → ${fit.after.pearson_r}`);
  } catch (error) {
    setStatus(error.message, "error");
  } finally {
    button.disabled = false;
  }
}

async function renderSem() {
  if (!state.result) { setStatus("run a reconstruction first", "error"); return; }
  const button = $("#sem-render");
  button.disabled = true;
  setStatus("re-rendering…", "busy");
  try {
    const response = await fetch("/api/render", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ settings: state.settings, render: renderParams() }),
    });
    if (!response.ok) throw new Error((await response.json()).error || response.statusText);
    const metrics = JSON.parse(response.headers.get("X-Resem-Metrics") || "{}");
    const blob = await response.blob();
    if (state.semUrl) URL.revokeObjectURL(state.semUrl);
    state.semUrl = URL.createObjectURL(blob);
    const scene = state.result.scene;
    resem.setScene({ width: scene.width, height: scene.height }, state.semUrl);
    resem.syncView(projection.view);
    // after a tune, r is an in-sample fit: show the untuned score beside it
    const untuned = state.untunedMetrics;
    $("#sem-metrics").textContent = metrics.pearson_r === undefined ? ""
      : `vs input:  r ${metrics.pearson_r}   RMSE ${metrics.rmse}   MAE ${metrics.mae}`
        + (untuned ? `    (untuned r ${untuned.pearson_r} — tuned r is an in-sample fit)` : "");
    setStatus("re-rendered");
  } catch (error) {
    setStatus(error.message, "error");
  } finally {
    button.disabled = false;
  }
}

/** Which panes are on, and how the grid splits between them. */
function applyPanes() {
  const boxes = [...document.querySelectorAll(".pane-toggle")];
  const on = boxes.filter((box) => box.checked);
  if (!on.length) { boxes[0].checked = true; return applyPanes(); }
  for (const box of boxes) $(`#${box.value}`).classList.toggle("hidden", !box.checked);
  $("#panes").dataset.count = String(on.length);
  projection.invalidate();
  resem.invalidate();
  depth.invalidate();
}

/* -- export --------------------------------------------------------------- */

async function exportFiles() {
  const formats = [...document.querySelectorAll(".export-format:checked")].map((i) => i.value);
  if (!formats.length || !state.result) {
    setStatus("nothing to export", "error");
    return;
  }
  setStatus("writing…", "busy");
  try {
    const info = await post("/api/export", {
      settings: state.settings,
      formats,
      out_dir: $("#export-dir").value.trim() || null,
      tube_sides: Number($("#tube-sides").value),
      render: renderParams(),
    });
    $("#export-info").textContent = `${info.files.length} file(s) → ${info.out_dir}`;
    setStatus("exported");
  } catch (error) {
    setStatus(error.message, "error");
  }
}

/* -- wiring --------------------------------------------------------------- */

$("#run").addEventListener("click", run);
$("#sem-render").addEventListener("click", renderSem);
$("#sem-tune").addEventListener("click", tuneSem);
for (const box of document.querySelectorAll(".pane-toggle")) {
  box.addEventListener("change", () => {
    applyPanes();
    if (box.value === "paneSem" && box.checked && !state.semUrl) renderSem();
  });
}
$("#export").addEventListener("click", exportFiles);

// display-only controls: they touch the views and nothing else
$("#show-image").addEventListener("change", (e) => projection.setOptions({ showImage: e.target.checked }));
$("#show-instances").addEventListener("change", (e) => projection.setOptions({ showInstances: e.target.checked }));
$("#show-crossings").addEventListener("change", (e) => {
  projection.setOptions({ showCrossings: e.target.checked });
  depth.setOptions({ showCrossings: e.target.checked });
});
$("#show-grazing").addEventListener("change", (e) => {
  projection.setOptions({ showGrazing: e.target.checked });
  depth.setOptions({ showGrazing: e.target.checked });
});
$("#colour-mode").addEventListener("change", (e) => {
  depth.setOptions({ colourMode: e.target.value });
  projection.setOptions({ colourMode: e.target.value });
});
$("#z-scale").addEventListener("input", (e) => depth.setOptions({ zScale: Number(e.target.value) }));
$("#tube-sides").addEventListener("change", (e) => depth.setOptions({ sides: Number(e.target.value) }));
$("#reset-view").addEventListener("click", () => depth.resetView());
$("#layer-mode").addEventListener("change", applyLayerFocus);
$("#layer-from").addEventListener("input", applyLayerFocus);
$("#layer-to").addEventListener("input", applyLayerFocus);
window.addEventListener("keydown", (event) => {
  if (event.key === "f" && document.activeElement.tagName !== "INPUT") projection.fit();
});

(async function boot() {
  try {
    const info = await api("/api/catalog");
    state.catalog = info.catalog;
    state.settings = { ...info.defaults };
    buildControls();
    applyPanes();
    makeInspectable(projection, $("#canvas2d"));
    makeInspectable(depth, $("#canvas3d"));
    makeInspectable(resem, $("#canvasSem"));
    window.addEventListener("keydown", (event) => {
      if (event.key === "Escape") { setHighlight(null); showInspector(null); }
    });
    if (!depth.ready) setStatus("WebGL2 unavailable: the depth view is disabled", "error");
    else setStatus("pick a scene");
  } catch (error) {
    setStatus(error.message, "error");
  }
})();
