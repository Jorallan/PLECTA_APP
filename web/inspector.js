/** What the pointer picks, and the panel that explains it.
 *
 * Two things are inspectable and never both at once: a crossing while its
 * markers are drawn, a whole filament when they are not. Everything shown is
 * read off the result already in hand -- no request, and nothing the
 * reconstruction did not already decide.
 */
import { css, pairColour } from "./palette.js";
import { $, state, formatLength } from "./core.js";
import { setAll } from "./views.js";

/** One row of a panel: a label, a value, and how alarmed to be about it. */
const row = (label, value, cls = "") =>
  `<div class="row"><span>${label}</span><b class="${cls}">${value}</b></div>`;

/** Show a finished panel beside the pointer. Both inspectors end this way. */
function present(node, html, x, y, pinned) {
  node.innerHTML = html;
  node.classList.remove("hidden");
  node.classList.toggle("pinned", pinned);
  placeInspector(node, x, y);
}

/** What the pointer picks follows what is on screen: crossing markers while
 *  they are drawn, whole filaments when they are not. Picking something
 *  invisible would be a trap, and picking both at once an ambiguity. */
function pickMode() {
  if ($("#show-crossings").checked || $("#show-grazing").checked) return "crossing";
  if ($("#show-instances").checked) return "instance";
  return "none";
}

export function applyPickMode() {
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
export function setHighlight(crossing, pinned = false) {
  state.pick = crossing;
  state.instance = null;
  state.pinned = pinned && Boolean(crossing);
  setAll({ highlight: crossing, instance: null });
}

/** The same selection, for one whole filament rather than one crossing. */
function setInstance(record, pinned = false) {
  state.pick = null;
  state.instance = record ? record.id : null;
  state.pinned = pinned && Boolean(record);
  setAll({ highlight: null, instance: state.instance });
}

export function clearSelection() {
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

export function showInspector(crossing, x, y, pinned) {
  const node = $("#inspector");
  if (!crossing) { node.classList.add("hidden"); return; }
  const grazing = crossing.kind === "grazing";
  const rows = [];
  const line = (label, value, cls = "") => rows.push(row(label, value, cls));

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

  present(node, `<h4>rods ${rodNumber(crossing, crossing.i)} × `
    + `${rodNumber(crossing, crossing.j)}</h4>`
    + rows.join("")
    + verdict
    + `<div class="hint">the two rods are drawn in these colours &middot; `
    + `${pinned ? "click again to release" : "click to keep this open"}</div>`,
    x, y, pinned);
}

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
  const line = (label, value, cls = "") => rows.push(row(label, value, cls));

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
  if (record.z_profile) {
    // the bending height model: a filament spans a range of heights, and
    // its one number is the mean of them
    line("height z (mean)", formatLength(record.z));
    line("height range",
         `${formatLength(Math.min(...record.z_profile))} \u2013 `
         + `${formatLength(Math.max(...record.z_profile))}`);
  } else {
    line("height z", formatLength(record.z));
  }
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

  present(node, `<h4>filament ${record.id}</h4>` + rows.join("") + verdict
    + `<div class="hint">${pinned ? "click again to release"
        : "click to keep this open"}</div>`, x, y, pinned);
}

/** Wire one view's canvas to the shared selection. */
export function makeInspectable(view, canvas) {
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

