/** Controller: catalog -> controls -> run -> views. No state the server owns. */
import { ProjectionView } from "./view2d.js";
import { DepthView } from "./view3d.js";
import { css, pairColour } from "./palette.js";

const $ = (selector) => document.querySelector(selector);
const state = { catalog: [], settings: {}, scene: null, result: null,
                busy: false, semUrl: null, tunedParams: null,
                untunedMetrics: null, autoTimer: null,
                pick: null, instance: null, pinned: false };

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
    wireCollapse(section);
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

/** Make a panel's heading fold it. Used by both the catalog-generated panels
 *  and the ones written directly into index.html, so a panel does not lose the
 *  ability to fold just because it was not generated from CATALOG. Idempotent:
 *  a section is only wired once however many times this is called. */
function wireCollapse(section) {
  if (!section || section.dataset.collapseWired) return;
  const heading = section.querySelector("h2");
  if (!heading) return;
  section.dataset.collapseWired = "1";
  heading.addEventListener("click", () => {
    section.classList.toggle("collapsed");
    rememberCollapse();
  });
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
    refreshPresets();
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
  // every crossing a filament takes part in, so its inspector counts what it
  // is on top of without walking all 400 crossings on every pointer move
  const byInstance = new Map();
  for (const crossing of result.crossings) {
    for (const id of [crossing.i, crossing.j]) {
      if (!byInstance.has(id)) byInstance.set(id, []);
      byInstance.get(id).push(crossing);
    }
  }
  result._crossingsOf = byInstance;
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

/* -- inspector ------------------------------------------------------------ */

/** What the pointer picks follows what is on screen: crossing markers while
 *  they are drawn, whole filaments when they are not. Picking something
 *  invisible would be a trap, and picking both at once an ambiguity. */
function pickMode() {
  if ($("#show-crossings").checked || $("#show-grazing").checked) return "crossing";
  if ($("#show-instances").checked) return "instance";
  return "none";
}

function applyPickMode() {
  const mode = pickMode();
  const node = $("#pick-mode");
  node.textContent = mode === "crossing" ? "hover: crossings"
    : mode === "instance" ? "hover: filaments" : "hover: nothing drawn";
  node.title = mode === "crossing"
    ? "untick crossings and grazing to inspect whole filaments instead"
    : mode === "instance"
      ? "tick crossings to go back to inspecting crossings"
      : "nothing is drawn to pick";
  // a selection of the kind that just stopped being pickable has to go, or it
  // stays lit with nothing left to release it
  if ((state.pick && mode !== "crossing")
      || (state.instance !== null && mode !== "instance")) clearSelection();
}

/** Hovering explores, clicking pins. Both views share one selection, so a
 *  crossing picked in the projection lights up in the depth view too. */
function setHighlight(crossing, pinned = false) {
  state.pick = crossing;
  state.instance = null;
  state.pinned = pinned && Boolean(crossing);
  const patch = { highlight: crossing, instance: null };
  projection.setOptions(patch);
  resem.setOptions(patch);
  depth.setOptions(patch);
}

/** The same selection, for one whole filament rather than one crossing. */
function setInstance(record, pinned = false) {
  state.pick = null;
  state.instance = record ? record.id : null;
  state.pinned = pinned && Boolean(record);
  const patch = { highlight: null, instance: state.instance };
  projection.setOptions(patch);
  resem.setOptions(patch);
  depth.setOptions(patch);
}

function clearSelection() {
  setHighlight(null);
  showInspector(null);
}

function relatedCount(crossing) {
  if (!state.result || crossing.cycle === null || crossing.cycle === undefined) return 0;
  return state.result.crossings.filter((c) => c.cycle === crossing.cycle).length - 1;
}

/** A rod number written in the colour its rod is drawn in, so "rod 100 is on
 *  top of rod 150" can be read straight off the picture. */
function rodNumber(crossing, id) {
  const colour = pairColour(crossing, id);
  return colour === null ? `${id}`
    : `<span class="rod" style="color:${css(colour)}">${id}</span>`;
}

/** Put a panel beside the pointer without letting it fall off the window. */
function placeInspector(node, x, y) {
  const box = node.getBoundingClientRect();
  const left = Math.min(x + 16, window.innerWidth - box.width - 12);
  const top = Math.min(y + 16, window.innerHeight - box.height - 12);
  node.style.left = `${Math.max(8, left)}px`;
  node.style.top = `${Math.max(8, top)}px`;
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
    // the score is what decided and what weighted the ordering; p is a
    // monotone relabelling of it, uncalibrated (held-out ECE ~0.21) and
    // kept only for the export schema
    const threshold = state.result && state.result.report
      ? state.result.report.abstain_threshold : null;
    line("evidence score s",
         crossing.score === null || crossing.score === undefined
           ? "—"
           : crossing.score.toFixed(3)
             + (threshold === null || threshold === undefined
                  ? "" : ` (threshold ${threshold})`));
    line("evidence", crossing.abstain ? "abstained" : "decided",
         crossing.abstain ? "abstain" : "");
  }
  if (crossing.over !== null) {
    line("on top", `rod ${rodNumber(crossing, crossing.over)}`);
    line("underneath", `rod ${rodNumber(crossing,
         crossing.over === crossing.i ? crossing.j : crossing.i)}`);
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
    verdict = `<div class="verdict abstain">The evidence margin |s| fell
      below the decision threshold, so no side was claimed. The two rods
      are still separated in z.</div>`;
  } else if (grazing) {
    verdict = `<div class="verdict">These two overlap in projection without
      their centrelines crossing, so there is no occlusion to read.</div>`;
  }

  node.innerHTML = `<h4>rods ${rodNumber(crossing, crossing.i)} × `
    + `${rodNumber(crossing, crossing.j)}</h4>`
    + rows.join("")
    + verdict
    + `<div class="hint">the two rods are drawn in these colours &middot; `
    + `${pinned ? "click again to release" : "click to keep this open"}</div>`;
  node.classList.remove("hidden");
  node.classList.toggle("pinned", pinned);
  placeInspector(node, x, y);
}

/* -- one filament --------------------------------------------------------- */

/** Everything worth knowing about one instance, read off the result -- no
 *  request, and nothing the reconstruction did not already decide. */
function instanceFacts(record) {
  const related = state.result._crossingsOf.get(record.id) || [];
  let over = 0, under = 0, undecided = 0, grazing = 0;
  const neighbours = new Set();
  for (const crossing of related) {
    neighbours.add(crossing.i === record.id ? crossing.j : crossing.i);
    if (crossing.kind === "grazing") { grazing++; continue; }
    if (crossing.abstain || crossing.over === null) undecided++;
    else if (crossing.over === record.id) over++;
    else under++;
  }
  const points = record.xy;
  const last = points[points.length - 1];
  const span = points.length > 1
    ? Math.hypot(last[0] - points[0][0], last[1] - points[0][1]) : 0;
  return { over, under, undecided, grazing, neighbours: neighbours.size,
           crossings: over + under + undecided, span,
           // how far from straight it runs: 1.00 is a ruler, 1.30 a curl
           tortuosity: span > 1e-6 ? record.length / span : null };
}

function showInstanceInspector(record, x, y, pinned) {
  const node = $("#inspector");
  if (!record) { node.classList.add("hidden"); return; }
  const facts = instanceFacts(record);
  const extent = state.result._extent;
  const fixed = state.settings.radius_source === "fixed";
  const noWidth = record.width === null || record.width === undefined;
  const rows = [];
  const line = (label, value, cls = "") =>
    rows.push(`<div class="row"><span>${label}</span><b class="${cls}">${value}</b></div>`);

  line("skeleton length", formatLength(record.length));
  line("end to end", formatLength(facts.span));
  line("tortuosity", facts.tortuosity === null ? "—"
       : facts.tortuosity.toFixed(3));
  line("centreline points", record.n_points);
  // the measured width and the radius the run used are different numbers the
  // moment a fixed radius is chosen, and quoting only one would mislead
  line("mean width", noWidth ? "not annotated" : formatLength(record.width),
       noWidth ? "abstain" : "");
  line(`radius used${fixed ? " (fixed)" : ""}`, formatLength(record.radius));
  line("height z", formatLength(record.z));
  line("stack level", `${record.level} of 0–${extent.levelMax}`);
  line("K layer", `${record.layer} of 0–${extent.layerMax}`);
  line("crossings", `${facts.crossings}`);
  line("on top / under", `${facts.over} / ${facts.under}`);
  if (facts.undecided) line("undecided", `${facts.undecided}`, "abstain");
  if (facts.grazing) line("grazing overlaps", `${facts.grazing}`);
  line("touches", `${facts.neighbours} filament${facts.neighbours === 1 ? "" : "s"}`);

  // stack level and K get confused constantly; say which is which right where
  // the two numbers are sitting side by side
  const verdict = record.level === record.layer
    ? `<div class="verdict">Stack level is the depth the solved film actually
       has; K is PLECTA's layer count from evidence-decided relations only.
       They agree here.</div>`
    : `<div class="verdict">Stack level ${record.level} is the depth the solved
       film actually has. K layer ${record.layer} counts only the relations the
       evidence decided &mdash; the two differ wherever crossings abstained.</div>`;

  node.innerHTML = `<h4>filament ${record.id}</h4>` + rows.join("") + verdict
    + `<div class="hint">${pinned ? "click again to release"
        : "click to keep this open"}</div>`;
  node.classList.remove("hidden");
  node.classList.toggle("pinned", pinned);
  placeInspector(node, x, y);
}

/** Wire one view's canvas to the shared selection. */
function makeInspectable(view, canvas) {
  // both 2-D and 3-D can pick a filament; the re-SEM pane draws no overlays,
  // so its pick finds nothing, which is the right answer there
  const probe = (event) => (pickMode() === "instance"
    ? (view.pickInstance ? view.pickInstance(event.clientX, event.clientY) : null)
    : view.pick(event.clientX, event.clientY));
  const select = (hit, pinned) => (pickMode() === "instance"
    ? setInstance(hit, pinned) : setHighlight(hit, pinned));
  const show = (hit, event, pinned) => {
    if (pickMode() === "instance") {
      showInstanceInspector(hit, event.clientX, event.clientY, pinned);
    } else {
      showInspector(hit, event.clientX, event.clientY, pinned);
    }
  };
  const unchanged = (hit) => (pickMode() === "instance"
    ? (hit ? hit.id : null) === state.instance
    : hit === state.pick);

  canvas.addEventListener("pointermove", (event) => {
    if (event.buttons) return;                 // do not fight a drag
    if (state.pinned) return;
    const hit = probe(event);
    if (!unchanged(hit)) select(hit, false);
    show(hit, event, false);
  });
  canvas.addEventListener("pointerleave", () => {
    if (state.pinned) return;
    select(null, false);
    showInspector(null);
  });
  canvas.addEventListener("click", (event) => {
    const hit = probe(event);
    if (!hit) { clearSelection(); return; }
    const pinnedSame = pickMode() === "instance"
      ? hit.id === state.instance
      : state.pick && hit.i === state.pick.i && hit.j === state.pick.j
        && hit.x === state.pick.x && hit.y === state.pick.y;
    if (pinnedSame && state.pinned) { clearSelection(); return; }
    select(hit, true);
    show(hit, event, true);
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

/* -- saved parameter sets --------------------------------------------------
   A set is parameters plus, where a tune produced one, PLECTA's tuned grouping
   configuration -- saved INSIDE the dataset folder so it travels with the
   images it was tuned on rather than living in an application folder the next
   machine will not have. Loading one restores parameters and never repoints
   the app at somebody else's data: which images are open stays the user's. */

const presetState = { extra: [], items: [] };

const escapeHtml = (text) => String(text).replace(/[&<>"']/g, (ch) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));

/** A filename stem from a display name; mirrors `presets.slug` on the server
 *  so the tuner writes its YAML where the set will look for it. */
const slugify = (name) => String(name).replace(/[^a-zA-Z0-9]+/g, "-")
  .replace(/^-+|-+$/g, "").toLowerCase() || "set";

async function refreshPresets() {
  const query = new URLSearchParams();
  query.set("scene", state.settings.scene_path || "");
  query.set("image", state.settings.image_path || "");
  for (const folder of presetState.extra) query.append("extra", folder);
  try {
    const info = await api(`/api/presets?${query}`);
    presetState.items = info.presets;
    $("#preset-where").textContent = info.folders.length
      ? `looked in: ${info.folders.join("  ·  ")}`
      : "no folder to look in yet — load a scene, or use “Look in…”";
    renderPresets();
  } catch (error) {
    setStatus(error.message, "error");
  }
}

function renderPresets() {
  const host = $("#preset-list");
  if (!presetState.items.length) {
    host.innerHTML = `<div class="help">No saved sets here yet. Tune, or save
      the parameters you have now.</div>`;
    return;
  }
  host.innerHTML = presetState.items.map((entry, index) => {
    const when = String(entry.created || "").replace("T", " ").slice(0, 16);
    const parts = [];
    if (entry.n_settings) parts.push(`${entry.n_settings} parameters`);
    if (entry.grouping_config_path) {
      parts.push(entry.grouping_config_missing
        ? "<b class='bad'>grouping config missing</b>" : "tuned grouping");
    }
    const validation = entry.tuning ? entry.tuning.tuned_validation : undefined;
    if (validation !== undefined && validation !== null) {
      parts.push(`validation ${validation}`);
    }
    // a loose YAML the tuner left behind is offered too, and says so: it
    // carries a grouping configuration and no parameters
    if (entry.source === "config") parts.push("from the tuner, unnamed");
    return `<div class="preset">
      <div class="preset-head"><b>${escapeHtml(entry.name)}</b>
        <span>${escapeHtml(when)}</span></div>
      <div class="help">${parts.join(" · ") || "configuration only"}</div>
      <div class="row">
        <button data-preset-load="${index}">Load</button>
        ${entry.source === "set"
          ? `<button data-preset-delete="${index}">Delete</button>` : ""}
      </div>
    </div>`;
  }).join("");
  for (const button of host.querySelectorAll("[data-preset-load]")) {
    button.addEventListener("click",
      () => loadPreset(presetState.items[Number(button.dataset.presetLoad)]));
  }
  for (const button of host.querySelectorAll("[data-preset-delete]")) {
    button.addEventListener("click",
      () => deletePreset(presetState.items[Number(button.dataset.presetDelete)]));
  }
}

/** Push settings back into the controls after something else moved them. The
 *  controls read their value once, at build time, so a set that changed the
 *  numbers without this would be invisible until the next reload. */
function reflectSettings() {
  for (const entry of state.catalog) {
    const field = document.querySelector(`.field[data-name="${entry.name}"]`);
    if (!field) continue;
    const value = state.settings[entry.name];
    if (entry.kind === "toggle") field.querySelector("input").checked = Boolean(value);
    else if (entry.kind === "choice") field.querySelector("select").value = value;
    else for (const input of field.querySelectorAll("input")) input.value = value ?? "";
  }
}

function loadPreset(entry) {
  if (!entry) return;
  Object.assign(state.settings, entry.settings || {});
  if (entry.grouping_config_path && !entry.grouping_config_missing) {
    state.settings.grouping_config_path = entry.grouping_config_path;
  }
  reflectSettings();
  applyVisibility();
  if (entry.grouping_config_missing) {
    setStatus(`“${entry.name}”: parameters loaded, but its grouping `
              + "configuration is no longer in the set folder", "error");
  } else {
    const n = Object.keys(entry.settings || {}).length;
    setStatus(`loaded “${entry.name}” — ${n} parameter${n === 1 ? "" : "s"}`
              + `${entry.grouping_config_path ? " and a tuned grouping config" : ""}`
              + ", reconstruct to use it");
  }
  maybeRun();
}

async function savePreset(name, extras = {}) {
  const label = String(name || "").trim();
  if (!label) {
    setStatus("give the parameter set a name first", "error");
    return null;
  }
  const dir = extras.dir || (state.settings.scene_path ? null : presetState.extra[0]);
  if (!dir && !state.settings.scene_path) {
    setStatus("no folder to save into — load a scene, or use “Look in…”", "error");
    return null;
  }
  try {
    const saved = await post("/api/presets/save", {
      dir: dir || null,
      scene: state.settings.scene_path || "",
      name: label,
      settings: state.settings,
      config_path: extras.config_path || state.settings.grouping_config_path || null,
      tuning: extras.tuning || null,
    });
    await refreshPresets();
    setStatus(`saved “${label}” → ${saved.preset.path}`);
    return saved.preset;
  } catch (error) {
    setStatus(error.message, "error");
    return null;
  }
}

async function deletePreset(entry) {
  if (!entry) return;
  if (!window.confirm(`Delete the parameter set “${entry.name}”?\n\n`
                      + `${entry.path}\n\nThe images are not touched.`)) return;
  try {
    await post("/api/presets/delete", { path: entry.path });
    await refreshPresets();
    setStatus(`deleted “${entry.name}”`);
  } catch (error) {
    setStatus(error.message, "error");
  }
}

$("#preset-save").addEventListener("click", () => savePreset($("#preset-name").value));
$("#preset-refresh").addEventListener("click", refreshPresets);
$("#preset-browse").addEventListener("click", async () => {
  const button = $("#preset-browse");
  button.disabled = true;
  try {
    const picked = await post("/api/pick", {
      kind: "preset_dir", start: state.settings.scene_path,
    });
    if (picked.path && !presetState.extra.includes(picked.path)) {
      presetState.extra.push(picked.path);
    }
    await refreshPresets();
  } catch (error) {
    setStatus(error.message, "error");
  } finally {
    button.disabled = false;
  }
});

/* -- wiring --------------------------------------------------------------- */

/* -- grouping tuning ------------------------------------------------------
   Distinct from "tune to input", which fits the RENDER to a grayscale image.
   This adapts PLECTA's grouping parameters to a domain and takes minutes, so
   it runs as a job the page polls rather than a request it waits on. */

const tuneState = { scenes: [], timer: null };

// this panel lives in index.html rather than coming from CATALOG, so it needs
// the fold behaviour attached explicitly; restoreCollapse() already covers any
// section carrying a data-group, so it is remembered across reloads like the rest
wireCollapse(document.querySelector('section.block[data-group="Tune grouping"]'));
wireCollapse(document.querySelector('section.block[data-group="Parameter sets"]'));

const leaf = (p) => String(p).split(/[\\/]/).pop();

function tuneScenesLabel() {
  // an entry is either a folder path or an explicit [mask, ground truth] pair
  $("#tune-scenes").textContent = tuneState.scenes.length
    ? tuneState.scenes
        .map((s) => (Array.isArray(s) ? `${leaf(s[0])} + ${leaf(s[1])}` : leaf(s)))
        .join(", ")
    : "none chosen";
}

$("#tune-add").addEventListener("click", async () => {
  try {
    const picked = await post("/api/pick", { kind: "folder" });
    if (picked.path && !tuneState.scenes.includes(picked.path)) {
      tuneState.scenes.push(picked.path);
      tuneScenesLabel();
    }
  } catch (error) { setStatus(error.message, "error"); }
});

$("#tune-add-pair").addEventListener("click", async () => {
  try {
    const mask = await post("/api/pick", { kind: "mask" });
    if (!mask.path) return;
    const gt = await post("/api/pick", { kind: "gt", start: mask.path });
    if (!gt.path) return;
    tuneState.scenes.push([mask.path, gt.path]);
    tuneScenesLabel();
  } catch (error) { setStatus(error.message, "error"); }
});

$("#tune-clear").addEventListener("click", () => {
  tuneState.scenes = [];
  tuneScenesLabel();
  $("#tune-result").innerHTML = "";
  $("#tune-log").textContent = "";
  $("#tune-status").textContent = "";
});

$("#tune-run").addEventListener("click", async () => {
  if (!tuneState.scenes.length) {
    $("#tune-status").textContent = "choose at least one annotated scene folder";
    return;
  }
  // write the config beside the first input, whichever form it took, under the
  // name the set will be saved as -- otherwise a second tune of one folder
  // silently overwrites the first
  const first = tuneState.scenes[0];
  const folder = Array.isArray(first)
    ? String(first[0]).replace(/[\\/][^\\/]*$/, "")
    : String(first).replace(/[\\/]+$/, "");
  const wanted = $("#tune-preset-name").value.trim();
  const out = wanted ? `${folder}/plecta_tuned_${slugify(wanted)}.yaml`
                     : `${folder}/plecta_tuned.yaml`;
  tuneState.folder = folder;
  tuneState.name = wanted;
  $("#tune-run").disabled = true;
  $("#tune-result").innerHTML = "";
  $("#tune-status").textContent = "starting…";
  try {
    await post("/api/tune-grouping", {
      scenes: tuneState.scenes, out,
      budget: Number($("#tune-budget").value) || 300,
    });
    pollTune();
  } catch (error) {
    $("#tune-status").textContent = error.message;
    $("#tune-run").disabled = false;
  }
});

function pollTune() {
  clearInterval(tuneState.timer);
  tuneState.timer = setInterval(async () => {
    let job;
    try { job = await api("/api/tune-grouping-status"); } catch { return; }
    $("#tune-log").textContent = (job.log || []).join("\n");
    $("#tune-log").scrollTop = $("#tune-log").scrollHeight;
    if (job.state === "running") {
      const secs = job.started ? Math.round(Date.now() / 1000 - job.started) : 0;
      $("#tune-status").textContent = `tuning… ${secs}s`;
      return;
    }
    clearInterval(tuneState.timer);
    $("#tune-run").disabled = false;
    if (job.state === "error") {
      $("#tune-status").textContent = job.error || "tuning failed";
      return;
    }
    showTuneResult(job.result);
  }, 1000);
}

function showTuneResult(result) {
  if (!result) return;
  const host = $("#tune-result");
  if (!result.accept) {
    $("#tune-status").textContent = "no improvement on held-out folds";
    host.innerHTML = `<div class="help">Tuning did not beat the release
      parameters on the held-out folds, so no configuration was written.
      More annotated images usually fixes this.</div>`;
    return;
  }
  $("#tune-status").textContent =
    `validation ${result.frozen_validation} → ${result.tuned_validation}`;
  const rows = Object.entries(result.changed || {})
    .map(([k, [a, b]]) => `<div><code>${k}</code> ${fmt(a)} → ${fmt(b)}</div>`)
    .join("");
  // A tiled validation score ranks candidates; it is NOT an estimate of
  // performance -- measured against real held-out images it has been wrong in
  // both directions. Saying so here stops the number being read as accuracy.
  const caveat = result.tiled
    ? `<div class="help">Validation came from tiles of a single image: use it
       to compare configurations, not as an expected score. Two or more
       annotated images give a trustworthy number.</div>` : "";
  const thin = result.selection_trusted ? "" :
    `<div class="help">Only ${result.validation_pairs} validation pairs —
     weakly evidenced. More annotated images would firm this up.</div>`;
  host.innerHTML = `<div class="help">${Object.keys(result.changed || {}).length}
    parameters moved, ${result.evaluations} evaluations on ${result.workers}
    workers.</div>${rows}${caveat}${thin}
    <button id="tune-apply">Use this configuration</button>`;
  $("#tune-apply").addEventListener("click", () => {
    state.settings.grouping_config_path = result.config_path;
    const field = document.querySelector('[data-name="grouping_config_path"] input');
    if (field) field.value = result.config_path;
    setStatus("tuned grouping configuration applied — reconstruct to use it");
  });
  // Saving is not left to be remembered: a tune costs minutes, and a
  // configuration nobody named is one nobody finds again. The set goes into
  // the folder that was tuned, beside the images it was tuned on.
  const name = tuneState.name
    || `tuned ${new Date().toISOString().slice(0, 10)}`;
  savePreset(name, {
    dir: tuneState.folder,
    config_path: result.config_path,
    tuning: {
      frozen_validation: result.frozen_validation,
      tuned_validation: result.tuned_validation,
      validation_pairs: result.validation_pairs,
      selection_trusted: result.selection_trusted,
      tiled: result.tiled,
      evaluations: result.evaluations,
      changed: result.changed,
    },
  });
}

const fmt = (v) => (typeof v === "number" && !Number.isInteger(v)
  ? v.toFixed(4) : String(v));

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
$("#show-instances").addEventListener("change", (e) => {
  projection.setOptions({ showInstances: e.target.checked });
  applyPickMode();
});
$("#show-crossings").addEventListener("change", (e) => {
  projection.setOptions({ showCrossings: e.target.checked });
  depth.setOptions({ showCrossings: e.target.checked });
  applyPickMode();
});
$("#show-grazing").addEventListener("change", (e) => {
  projection.setOptions({ showGrazing: e.target.checked });
  depth.setOptions({ showGrazing: e.target.checked });
  applyPickMode();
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
      if (event.key === "Escape") clearSelection();
    });
    applyPickMode();
    refreshPresets();
    if (!depth.ready) setStatus("WebGL2 unavailable: the depth view is disabled", "error");
    else setStatus("pick a scene");
  } catch (error) {
    setStatus(error.message, "error");
  }
})();
