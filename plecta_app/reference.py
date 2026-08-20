"""Descriptions of everything the app reports, for the generated reference.

The settings already describe themselves in `settings.CATALOG`; this is the
other half — what each number in a result MEANS, and which of the fixed
constants are deliberately not parameters. Kept next to the code rather than in
the document, so `docs/generate_parameter_reference.py` cannot drift from what
the pipeline actually emits (`tests/test_reference.py` enforces both).
"""
from __future__ import annotations

from typing import Dict, List, Tuple

# ── what a result reports ─────────────────────────────────────────────────

REPORT_FIELDS: List[Tuple[str, str, str]] = [
    ("n_instances", "counts",
     "Filaments in the scene. From the annotation, or from thinning each page "
     "of a raster input, or from PLECTA's grouping of a mask."),
    ("n_crossings", "counts",
     "Projected centreline intersections between two different filaments. "
     "Several segment hits along one shallow contact are merged into one "
     "crossing (see `crossing_merge_px`)."),
    ("n_decided", "evidence",
     "Crossings where the image evidence produced a call: |p - 0.5| is at or "
     "above the abstention band. This is about evidence only — a decided "
     "crossing may still be overruled later."),
    ("n_abstained", "evidence",
     "Crossings the evidence could not call: |p - 0.5| inside the band, or too "
     "few clean flank samples, or no image at all. They are still separated in "
     "z; they simply claim no side."),
    ("n_relations_flipped", "evidence",
     "Decided crossings whose local call the single consistent order could NOT "
     "satisfy, so it was reversed. Resolving a contradiction requires "
     "reversing at least one relation in it; the solver reverses the set with "
     "the least total confidence. The raw probability is kept either way, so "
     "the original reading is always visible."),
    ("n_precedence_cycles_raw", "evidence",
     "Groups of filaments whose RAW local calls cannot all be true at once — "
     "A over B, B over C, C over A — counted before the global order corrects "
     "anything. Each instance carries one height, so 'above' has to be a "
     "consistent ordering. Cycles are expected from noisy evidence; they are "
     "counted rather than hidden, and `crossings[].cycle` says which group a "
     "crossing belongs to."),
    ("n_components", "structure",
     "Connected components of the graph of DECIDED relations. Filaments in "
     "different components have no evidence tying them together, so their "
     "relative height is a tie-break."),
    ("n_components_exact", "structure",
     "How many of those components were small enough (<= 14 instances) for the "
     "exact maximum-weight ordering rather than the greedy one."),
    ("n_grazing_overlaps", "geometry",
     "Pairs whose STROKES overlap in projection without their centrelines "
     "crossing — abutting ends, side-by-side runs, shallow grazes. They carry "
     "no occlusion to read, so they can only ever abstain."),
    ("grazing_constrained", "geometry",
     "Whether those pairs were required to clear each other. False is "
     "PLECTA's own constraint set (crossings only) and leaves them free to "
     "interpenetrate."),
    ("n_layers", "depth",
     "K: the fewest layers the DECIDED over/unders force, i.e. the longest "
     "chain in the corrected relation graph. With no image evidence nothing is "
     "decided and K is 1 — which says the evidence forces one layer, NOT that "
     "the film is flat."),
    ("n_stack_levels", "depth",
     "The depth the solved film actually has: the longest chain over every "
     "constraint, decided and abstained alike. Always at least K, and the "
     "number the viewer slices and colours by."),
    ("film_thickness_px", "depth",
     "Top surface of the highest filament to the bottom surface of the lowest, "
     "in pixels. Shown in the chosen unit when a pixel size is known."),
    ("metric_z_status", "depth",
     "How the heights were obtained. `compact_stack` is one bottom-up sweep — "
     "the lowest point of the feasible set; `no_edges` means nothing "
     "overlapped at all."),
    ("undecided_order", "depth",
     "Which rule was asked for when stacking pairs the evidence could not "
     "decide: `compact` or `id_based`."),
    ("undecided_placement", "depth",
     "Which arrangement was actually used. `compact` costs both and keeps the "
     "thinner film, so this reads `coloured` or `id_rank` and tells you which "
     "one won."),
    ("clearance_violations", "gate",
     "Pairs whose SOLVED tubes still pass through each other: their height "
     "difference is less than r_i + r_j + gap. Measured on the output, over "
     "BOTH crossings and grazing pairs whatever was constrained, and reported "
     "rather than repaired. Non-zero is expected while grazing overlaps are "
     "left free; it should be empty once they are cleared."),
    ("image_evidence", "provenance",
     "Whether over/under came from the image at all. False means every "
     "crossing abstained and the vertical order is a deterministic tie-break "
     "on instance id, not a measurement."),
    ("timings_s", "provenance",
     "Seconds per stage. Stages are cached on exactly what changes them, so "
     "moving a threshold re-runs the decision, not the measurement."),
    ("physics", "provenance",
     "Which copy of the depth physics ran. The app does not implement it: "
     "crossings, evidence, ordering, layers and heights all come from the "
     "PLECTA package, so this is the path that was imported."),
    ("notes", "provenance",
     "Anything the loader had to decide or could not do: pages too small to "
     "thin, a guessed pixel size, a grayscale refused for the wrong size."),
]

# ── constants that are deliberately NOT parameters ────────────────────────

FIXED_CONSTANTS: List[Tuple[str, str, str]] = [
    ("w_intensity / w_sharpness", "2.446 / 1.576",
     "The calibrated logistic weights, fitted by PLECTA on a 12-scene "
     "development nucleus (830 matched crossings). A calibration, not a "
     "preference: refitting them outside that set would invalidate the "
     "probability scale that the abstention band is expressed in."),
    ("window_px / core_px", "22 / 6 px floors",
     "The evidence sampling geometry, DERIVED from the radii: "
     "core = max(6, 1.1*(r_i+r_j)/2 + 2) and window = max(22, 3*core). "
     "Exposing them would let the UI contradict the geometry it samples."),
    ("min_flank_px", "6",
     "Fewer clean flank samples than this and the crossing abstains for want "
     "of support rather than being measured badly."),
    ("centreline densify step", "2 px",
     "Internal discretisation of the exact segment-intersection test, applied "
     "inside PLECTA rather than exposed."),
    ("exact_max_nodes", "14",
     "Components up to this size get the exact maximum-weight ordering; larger "
     "ones get greedy insertion with adjacent-swap improvement."),
]

# ── the re-render's own knobs ─────────────────────────────────────────────

RENDER_FIELDS: Dict[str, str] = {
    "supersample": "Render at this factor and box-average down. Presentation, "
                   "not fit — a tuner hands it back untouched.",
    "focus_depth": "Where the focal plane sits: 0 at the bottom of the film, "
                   "1 at the top.",
    "defocus": "Blur sigma in pixels per 10 px away from the focal plane.",
    "shadow_depth": "Depth-darkening length, as a fraction of the film "
                    "thickness: how fast a buried filament loses signal.",
    "detector_bias": "Side-lit component, for a detector mounted off to one "
                     "side. 0 is pure topographic contrast.",
    "noise": "Additive Gaussian sigma on the final image. Fixed seed, so a "
             "figure is reproducible.",
    "background": "Substrate level where nothing was drawn.",
    "yield_exponent": "Exponent on the 1/cos(theta) secondary-electron yield.",
    "match_input": "Match the render's mean and spread to the input image, so "
                   "the two panels are comparable without reshaping the "
                   "render's histogram.",
}
