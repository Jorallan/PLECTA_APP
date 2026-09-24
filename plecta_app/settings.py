"""The complete parameter set, in one place.

Deliberately small. A parameter earns a place here only if it is (a) a real
choice a user has to make and (b) independent -- nothing derived from another
value is exposed. Things that are NOT parameters, and why:

  * `w_intensity` is the single channel's weight and IS the score scale
    (`s = w_intensity * F_inf`); the measurement pinned it at 2, and moving it
    would move the meaning of `abstain_score` with it. `w_sharpness` is inert
    under the shipped rule and exists only for the two legacy scoring rules.
  * the evidence core is a flat 7.5 px constant (`core_mode="flat"`), measured
    against oracle per-rod radii on the clean held-out set, and the window
    `max(22, 3 * core)` follows it. Neither is a preference. The historical
    radius-scaled core is retained in PLECTA for reproduction only.
  * `scoring` is a reproduction switch, not a preference, and exposing it alone
    would be a trap: the legacy behaviour is bit-identical only as the whole set
    `scoring="winsorized_linear"` + `core_mode="radius_scaled"` + `core_px=6.0`
    + `abstain_band=0.15`. Any single-field exposure matches no record. Reach
    for it in PLECTA, not here.
  * the densify step and candidate radius are internal discretisation of the
    exact segment-intersection test.
  * layer count K is INFERRED (longest path in the order DAG). There is no
    layer budget to set, so there is no way to set an infeasible one.

The UI is generated from CATALOG, so adding a field here is the only edit a new
parameter needs. `"advanced": True` folds one away behind a disclosure in its
group -- for a parameter that is real but rarely set, so the panel shows the
common case first.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, fields
from typing import Any, Dict, List

from .depth import DepthParams


@dataclass(frozen=True)
class Settings:
    scene_path: str = ""
    image_path: str = ""
    grouping_config_path: str = ""    # a `plecta-tune` config, applied to grouping
    radius_source: str = "sem_fwhm"           # or annotation_width/fixed
    fixed_radius_px: float = 5.0
    crossing_merge_px: float = 8.0
    use_image_evidence: bool = True
    abstain_score: float = 0.40
    contact_gap_px: float = 0.0
    clear_grazing_overlaps: bool = False
    undecided_order: str = "compact"
    ordering: str = "hybrid"          # or "exact" -- see DepthParams.ordering
    # -- bending option -- (PLECTA's plecta/bending.py; C:/Repos/reports/plecta/bending.html); the
    # two numbers are inert unless height_model is "bending"
    height_model: str = "compact_stack"   # or "bending"
    bend_rho: float = 8.09                # (10,10) rope value; PLECTA's default
    bend_sample_px: float = 6.0           # height-chain spacing; PLECTA's default
    # -- end bending option --
    pixel_size_nm: float = 0.0        # 0 = unknown; lengths stay in pixels
    length_unit: str = "px"

    def depth_params(self) -> DepthParams:
        return DepthParams(merge_px=float(self.crossing_merge_px),
                           abstain_score=float(self.abstain_score),
                           default_radius_px=float(self.fixed_radius_px),
                           z_gap_px=float(self.contact_gap_px),
                           ordering=str(self.ordering),
                           # -- bending option --
                           height_model=str(self.height_model),
                           bend_rho=float(self.bend_rho),
                           bend_sample_px=float(self.bend_sample_px))
                           # -- end bending option --

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def digest(self, *keys: str) -> str:
        """Stable hash of the named fields; the pipeline's cache keys."""
        payload = {key: getattr(self, key) for key in sorted(keys)}
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


CATALOG: List[Dict[str, Any]] = [
    {"name": "scene_path", "kind": "path", "group": "Scene",
     "label": "Instances", "pickers": [["scene", "File…"],
                                       ["folder", "Folder…"]],
     "help": "Centrelines JSON, multilabel NPZ, label image, multi-page TIFF, "
             "or a binary mask (grouped by PLECTA). A folder is searched for "
             "one of those."},
    {"name": "image_path", "kind": "path", "group": "Scene",
     "label": "Grayscale image (optional)", "pickers": [["image", "Image…"]],
     "advanced": True,
     "help": "Overrides the image found beside the instances — use it when "
             "a mask and its SEM live apart. It must be the same size as the "
             "instances, or evidence is switched off."},
    {"name": "grouping_config_path", "kind": "path", "group": "Scene",
     "label": "Tuned grouping config (optional)",
     "pickers": [["config", "Config…"]], "advanced": True,
     "help": "A configuration from `plecta-tune`, adapting PLECTA's grouping "
             "to your domain. Only affects inputs that are grouped here (a "
             "binary mask); instances that arrive already separated are "
             "unchanged. The frozen release parameters are never modified — "
             "this is applied on top at run time."},
    {"name": "radius_source", "kind": "choice", "group": "Geometry",
     "label": "Filament radius",
     "choices": [["sem_fwhm", "Measured from the image (FWHM)"],
                 ["annotation_width", "Half the annotated width"],
                 ["fixed", "One fixed radius"]],
     "help": "Radius sets the contact separation r_i + r_j used for metric z, "
             "the grazing-overlap test and the exported tube geometry. It no "
             "longer affects the over/under evidence: the shipped rule samples "
             "a flat core and reads no radius. `Measured from the image` "
             "takes the FWHM of each perpendicular profile and needs the "
             "greyscale. The measured width is the diameter: PLECTA's fitted "
             "width calibration was synthetic-domain and has been removed."},
    {"name": "ordering", "kind": "choice", "group": "Depth",
     "label": "Over/under solver",
     "choices": [["hybrid", "Hybrid — as PLECTA ships"],
                 ["exact", "Exact — reverse only real contradictions"]],
     "help": "Both maximise the evidence a consistent order can satisfy. "
             "`hybrid` re-orders each connected component as a whole, so it can "
             "reverse a relation nothing contradicts. `exact` orders the "
             "strongly connected components, so only relations on a genuine "
             "cycle are reversed: it keeps more evidence and builds a deeper, "
             "thicker stack. Every published number used `hybrid`."},
    # -- bending option --
    {"name": "height_model", "kind": "choice", "group": "Depth",
     "label": "Height model",
     "choices": [["compact_stack", "Flat filaments \u2014 as PLECTA ships"],
                 ["bending", "Let filaments bend"]],
     "help": "`Flat` gives each filament one height, so a filament that goes "
             "over one neighbour and under the next can only be drawn as a "
             "taller stack, and the film grows with the crossing graph. "
             "`Bend` solves a height every few pixels along each filament "
             "under a minimum bend radius set by the bundle's stiffness and "
             "adhesion (146 nm for a 13.4 nm bundle). The over/under order, "
             "the crossings, the evidence and everything 2-D are identical "
             "either way; only the heights change, and the gate then reads "
             "each filament where it meets its neighbour. On the reference "
             "annotation, at the default radius, the film reads 79 nm bent "
             "against 133 nm flat. Every published number used `Flat`."},
    {"name": "bend_rho", "kind": "number", "group": "Depth",
     "label": "Stiffness rho (diameters per diameter risen)",
     "min": 0.0, "max": 1000.0, "step": 0.5,
     "visible_when": {"height_model": "bending"},
     "help": "How many filament DIAMETERS of arclength a filament needs in "
             "order to rise by one diameter. The bend radius it allows is "
             "rho\u00b2 d / 6, which equals the peel radius sqrt(EI / 2 w_a) at "
             "which bending energy per unit length equals the adhesion given "
             "up, so it scales with each filament's own diameter. 8.09 is "
             "what a rope of (10,10) tubes free to shear gives, and it does "
             "not depend on the bundle diameter: the tube count grows as "
             "d\u00b2 and cancels the d\u00b2 in rho\u2074 = 18 EI / (w_a d\u00b2). Other "
             "literature values for the adhesion give 6.5 to 7.9. Small is "
             "floppy and weaves tightly; large is stiff and must stay flat "
             "over long runs; very large is the flat model again, exactly. "
             "0 asks PLECTA to derive it at run time."},
    {"name": "bend_sample_px", "kind": "number", "group": "Depth",
     "label": "Height-chain spacing (px)",
     "min": 1.0, "max": 20.0, "step": 0.5,
     "visible_when": {"height_model": "bending"},
     "help": "How far apart along a filament the heights are solved. A "
             "discretisation, not a physical quantity: a coarser chain cannot "
             "realise the tightest allowed ramp, so the film converges from "
             "above -- on the reference annotation, at the default radius, "
             "76.2 nm at 1.5 px, 76.8 at 3, 79.4 at 6 and 82.5 at 12, taking "
             "32, 6.2, 1.4 and 0.5 s. 6 is the interactive compromise; 3 is "
             "within 1 % of the 1.5 px value."},
    # -- end bending option --
    {"name": "fixed_radius_px", "kind": "number", "group": "Geometry",
     "label": "Radius (px)", "min": 0.5, "max": 40.0, "step": 0.5,
     "visible_when": {"radius_source": "fixed"},
     "help": "Also the fallback for any instance with no annotated width."},
    {"name": "crossing_merge_px", "kind": "number", "group": "Geometry",
     "label": "Crossing merge distance (px)", "min": 1.0, "max": 40.0, "step": 0.5,
     "help": "Intersection hits closer than this are one crossing. A shallow "
             "crossing yields several segment hits along the same contact."},
    {"name": "use_image_evidence", "kind": "toggle", "group": "Depth",
     "label": "Decide over/under from the image",
     "help": "Occlusion continuity through the crossing core. Off, or with no "
             "registered grayscale, every crossing abstains and the order is a "
             "deterministic tie-break."},
    {"name": "abstain_score", "kind": "number", "group": "Depth",
     "label": "Abstention threshold (score units)",
     "min": 0.0, "max": 2.0, "step": 0.05,
     "visible_when": {"use_image_evidence": True},
     "help": "The evidence score |s| = |2 * F_inf| below which a crossing is "
             "called unidentifiable. s is a noise-normalised margin, not a "
             "probability: |s| <= 2 by construction, and 0.40 is PLECTA's "
             "calibrated operating point (82.5% pooled decision rate). "
             "Abstained crossings still get clearance, just no preferred "
             "side."},
    {"name": "contact_gap_px", "kind": "number", "group": "Depth",
     "label": "Extra contact gap (px)", "min": 0.0, "max": 20.0, "step": 0.25,
     "help": "Added to r_i + r_j. 0 means touching rods under the compact-stack "
             "prior."},
    {"name": "clear_grazing_overlaps", "kind": "toggle", "group": "Depth",
     "label": "Clear grazing overlaps too",
     "help": "PLECTA's depth stage constrains centreline CROSSINGS only, and "
             "that is the default. Two rods can overlap in projection without their axes ever "
             "crossing, and off those pairs stay free — the gate then REPORTS "
             "the interpenetration that leaves (189 pairs on the reference "
             "scene at the defaults, measured 2026-09-24). On, "
             "they are cleared too, as abstained pairs: clearance, no opinion "
             "about which is on top."},
    {"name": "undecided_order", "kind": "choice", "group": "Depth",
     "label": "Stacking of undecided pairs",
     "choices": [["compact", "Compact \u2014 as thin as the geometry allows"],
                 ["id_based", "By instance id \u2014 PLECTA's original rule"]],
     "help": "Only affects pairs the evidence could NOT decide; every decided "
             "over/under is obeyed either way. BY INSTANCE ID is PLECTA's "
             "original rule and stacks filaments that could have shared a "
             "level. COMPACT colours the overlap graph so non-overlapping "
             "filaments share one, and keeps whichever of the two gives the "
             "thinner film."},
    {"name": "pixel_size_nm", "kind": "number", "group": "Geometry",
     "label": "Pixel size (nm)", "min": 0.0, "max": 1000.0, "step": 0.0001,
     "help": "0 keeps everything in pixels. Read from the image's own "
             "microscope metadata when there is any, otherwise guessed from "
             "the file name — check the note under Loaded before quoting it. "
             "Display and export only: the geometry is always solved in "
             "pixels."},
    {"name": "length_unit", "kind": "choice", "group": "Geometry",
     "label": "Show lengths in",
     "choices": [["px", "pixels"], ["nm", "nanometres"], ["um", "micrometres"]],
     "help": "Needs a pixel size. Changes how numbers are written, never what "
             "they are."},
]

_FIELD_TYPES = {f.name: type(getattr(Settings(), f.name)) for f in fields(Settings)}
_CHOICES = {entry["name"]: {c[0] for c in entry["choices"]}
            for entry in CATALOG if entry["kind"] == "choice"}
_BOUNDS = {entry["name"]: (entry.get("min"), entry.get("max"))
           for entry in CATALOG if entry["kind"] == "number"}


def coerce(payload: Dict[str, Any] | None) -> Settings:
    """Build Settings from an untrusted dict, clamping instead of failing.

    Unknown keys are ignored and out-of-range numbers are clamped, so a stale
    browser tab can never wedge the server.
    """
    values: Dict[str, Any] = {}
    for name, kind in _FIELD_TYPES.items():
        if not payload or name not in payload:
            continue
        raw = payload[name]
        if kind is bool:
            values[name] = bool(raw)
        elif kind is float:
            try:
                number = float(raw)
            except (TypeError, ValueError):
                continue
            low, high = _BOUNDS.get(name, (None, None))
            if low is not None:
                number = max(low, number)
            if high is not None:
                number = min(high, number)
            values[name] = number
        else:
            text = str(raw)
            allowed = _CHOICES.get(name)
            if allowed and text not in allowed:
                continue
            values[name] = text
    return Settings(**values)
