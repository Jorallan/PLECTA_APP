"""The complete parameter set, in one place.

Deliberately small. A parameter earns a place here only if it is (a) a real
choice a user has to make and (b) independent -- nothing derived from another
value is exposed. Things that are NOT parameters, and why:

  * the logistic weights `w_intensity` / `w_sharpness` are a calibration, not a
    preference: changing them invalidates the probability scale.
  * the evidence window and core half-size are derived from the rod radii
    (`core = max(6, 1.1 * (r_i + r_j) / 2 + 2)`, `window = max(22, 3 * core)`),
    so exposing them would let the UI contradict the geometry.
  * the densify step and candidate radius are internal discretisation of the
    exact segment-intersection test.
  * layer count K is INFERRED (longest path in the order DAG). There is no
    layer budget to set, so there is no way to set an infeasible one.

The UI is generated from CATALOG, so adding a field here is the only edit a new
parameter needs.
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
    radius_source: str = "annotation_width"   # or "fixed"
    fixed_radius_px: float = 5.0
    crossing_merge_px: float = 8.0
    use_image_evidence: bool = True
    abstain_band: float = 0.15
    contact_gap_px: float = 0.0
    clear_grazing_overlaps: bool = False
    undecided_order: str = "compact"
    pixel_size_nm: float = 0.0        # 0 = unknown; lengths stay in pixels
    length_unit: str = "px"

    def depth_params(self) -> DepthParams:
        return DepthParams(merge_px=float(self.crossing_merge_px),
                           abstain_band=float(self.abstain_band),
                           default_radius_px=float(self.fixed_radius_px),
                           z_gap_px=float(self.contact_gap_px))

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
     "help": "Overrides the image found beside the instances — use it when "
             "a mask and its SEM live apart. It must be the same size as the "
             "instances, or evidence is switched off."},
    {"name": "radius_source", "kind": "choice", "group": "Geometry",
     "label": "Filament radius",
     "choices": [["annotation_width", "Half the annotated width"],
                 ["fixed", "One fixed radius"]],
     "help": "Radius sets both the evidence sampling scale and the contact "
             "separation r_i + r_j used for metric z."},
    {"name": "fixed_radius_px", "kind": "number", "group": "Geometry",
     "label": "Radius (px)", "min": 0.5, "max": 40.0, "step": 0.5,
     "visible_when": {"radius_source": "fixed"},
     "help": "Also the fallback for any instance with no annotated width."},
    {"name": "crossing_merge_px", "kind": "number", "group": "Geometry",
     "label": "Crossing merge distance (px)", "min": 1.0, "max": 40.0, "step": 0.5,
     "help": "Intersection hits closer than this are one crossing. A shallow "
             "crossing yields several segment hits along the same contact."},
    {"name": "use_image_evidence", "kind": "toggle", "group": "Over / under",
     "label": "Decide over/under from the image",
     "help": "Occlusion continuity through the crossing core. Off, or with no "
             "registered grayscale, every crossing abstains and the order is a "
             "deterministic tie-break."},
    {"name": "abstain_band", "kind": "number", "group": "Over / under",
     "label": "Abstention band", "min": 0.0, "max": 0.45, "step": 0.01,
     "visible_when": {"use_image_evidence": True},
     "help": "|p - 0.5| below this is called unidentifiable. Abstained "
             "crossings still get clearance, just no preferred side."},
    {"name": "contact_gap_px", "kind": "number", "group": "Depth",
     "label": "Extra contact gap (px)", "min": 0.0, "max": 20.0, "step": 0.25,
     "help": "Added to r_i + r_j. 0 means touching rods under the compact-stack "
             "prior."},
    {"name": "clear_grazing_overlaps", "kind": "toggle", "group": "Depth",
     "label": "Clear grazing overlaps too",
     "help": "PLECTA's depth stage constrains centreline CROSSINGS only, and "
             "that is the default. Two rods can overlap in projection without their axes ever "
             "crossing, and off those pairs stay free — the gate then REPORTS "
             "the interpenetration that leaves (149 pairs on the reference "
             "scene). On, they are cleared too, as abstained pairs: clearance, "
             "no opinion about which is on top."},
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
    {"name": "pixel_size_nm", "kind": "number", "group": "Scale",
     "label": "Pixel size (nm)", "min": 0.0, "max": 1000.0, "step": 0.0001,
     "help": "0 keeps everything in pixels. Read from the image's own "
             "microscope metadata when there is any, otherwise guessed from "
             "the file name — check the note under Loaded before quoting it. "
             "Display and export only: the geometry is always solved in "
             "pixels."},
    {"name": "length_unit", "kind": "choice", "group": "Scale",
     "label": "Show lengths in",
     "choices": [["px", "pixels"], ["nm", "nanometres"], ["um", "micrometres"]],
     "visible_when": {},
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
