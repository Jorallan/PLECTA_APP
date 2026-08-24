"""The depth physics, taken from PLECTA rather than reimplemented here.

This module used to be a port of `plecta/depth.py`. It is now an adapter: the
crossings, the evidence, the ordering, the layers and the heights all come from
PLECTA itself, so there is one implementation of the physics and changing it
means changing one repository.

What stays on this side is the shape the UI wants — a small wrapper that scores
every crossing in one call, and the convenience of importing everything the
pipeline needs from a single name. Anything that decides geometry lives in
PLECTA.

Finding PLECTA: an installed `plecta` package wins; otherwise a checkout named
by `PLECTA_SOURCE`, or one sitting beside this repository. Only `numpy` and
`scipy` are needed to import it — the heavier extras (`networkx`,
`scikit-image`, `PyYAML`) are for grouping a raw mask, which is a separate
path in `scene.py`.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np


def _import_plecta_depth():
    """`plecta.depth`, from an install or from a checkout on this machine."""
    try:
        from plecta import depth as module
        return module
    except ImportError:
        pass
    candidates = [os.environ.get("PLECTA_SOURCE")]
    beside = Path(__file__).resolve().parent.parent.parent
    candidates += [beside / name for name in ("stubmatch", "PLECTA", "plecta")]
    for candidate in candidates:
        if not candidate:
            continue
        source = Path(candidate)
        if not (source / "plecta" / "depth.py").is_file():
            continue
        if str(source) not in sys.path:
            sys.path.insert(0, str(source))
        try:
            from plecta import depth as module
            return module
        except ImportError:
            continue
    raise ImportError(
        "PLECTA App gets its depth physics from the PLECTA package, which was "
        "not found. Install it (pip install <path to the PLECTA repo>), set "
        "PLECTA_SOURCE to a checkout, or clone it beside this repository as "
        "'stubmatch' or 'PLECTA'.")


_plecta = _import_plecta_depth()

# ── everything the pipeline uses, straight from PLECTA ────────────────────

DepthParams = _plecta.DepthParams
Crossing = _plecta.PredCrossing

densify = _plecta._densify
identify_crossings = _plecta.identify_crossings
identify_contacts = _plecta.identify_contacts
crossing_evidence = _plecta.crossing_evidence
apply_abstention = _plecta.apply_abstention
# The |score| below which THIS scoring rule abstains. Re-exported so the
# pipeline can stamp it into the report without reaching into `_plecta`.
decision_threshold = _plecta.decision_threshold
abstain_threshold = _plecta.abstain_threshold
resolve_global_order = _plecta.resolve_global_order
compact_order = _plecta.compact_order
assign_layers = _plecta.assign_layers
stack_levels = _plecta.stack_levels
raw_cycle_groups = _plecta.raw_cycle_groups
solve_metric_z = _plecta.solve_metric_z
clearance_violations = _plecta.clearance_violations
film_thickness = _plecta.film_thickness
gradient_magnitude = _plecta.gradient_magnitude
tube_mesh = _plecta.tube_mesh
scene_tubes = _plecta.scene_tubes
write_ply = _plecta.export_ply
write_obj = _plecta.export_obj

__all__ = [
    "DepthParams", "Crossing", "densify", "identify_crossings",
    "identify_contacts", "crossing_evidence", "apply_abstention",
    "decision_threshold", "abstain_threshold",
    "resolve_global_order", "compact_order", "assign_layers", "stack_levels",
    "raw_cycle_groups", "solve_metric_z", "clearance_violations",
    "film_thickness", "gradient_magnitude", "tube_mesh", "scene_tubes",
    "write_ply", "write_obj", "score_crossings", "source",
]


def source() -> str:
    """Where the physics is being imported from, for the report."""
    return getattr(_plecta, "__file__", "unknown")


# ── the one thing this side adds ──────────────────────────────────────────


def score_crossings(image: Optional[np.ndarray], dense: Dict[int, np.ndarray],
                    crossings: List, params, radii: Optional[Dict] = None) -> None:
    """Evidence for every crossing at once; with no image, every one abstains.

    PLECTA scores a crossing at a time (`crossing_evidence`) and drives it from
    `run_scene`. The app scores in one call because it caches the result
    separately from the abstention threshold, and because it has to handle "no
    image at all" — which is a supported input here, not there.

    The gradient image is built only for the two legacy scoring rules, exactly
    as `run_scene` does it: it has one consumer, the sharpness channel, and the
    shipped `noise_floored` rule has no sharpness channel. Building it anyway
    would be a Gaussian plus two Sobels over the whole frame, per evidence
    cache miss, thrown away unread. `crossing_evidence` raises a clear
    ValueError if a legacy rule is ever handed None, so the gate cannot go
    quietly wrong.
    """
    if image is None:
        for c in crossings:
            c.abstain = True
            c.raw_over = -1
            c.features["reason"] = 2.0      # no image evidence available
        return
    image = np.asarray(image, dtype=np.float32)
    grad = (None if params.scoring == "noise_floored"
            else gradient_magnitude(image))   # PLECTA's, so the edges match
    for c in crossings:
        crossing_evidence(image, grad, dense, c, params, radii)
