"""Six stages, cached on what each one actually depends on.

    scene -> densify -> crossings -> radii -> evidence -> decision (order,
    layers, metric z)

Only the first five are expensive; they are memoised on a digest of exactly the
inputs that change them, so moving the abstention band or the contact gap
re-runs milliseconds of work rather than the whole scene. The decision stage is
always recomputed from cached probabilities, which keeps it impossible for the
displayed order to be stale with respect to the displayed evidence.
"""
from __future__ import annotations

import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

from . import depth as D
from . import scene as scene_io
from .settings import Settings

_CACHE_ENTRIES = 6


class _Cache:
    """Tiny LRU keyed by a stage digest; bounded so long sessions stay flat."""

    def __init__(self, limit: int = _CACHE_ENTRIES) -> None:
        self._items: "OrderedDict[str, Any]" = OrderedDict()
        self._limit = limit
        self.hits = 0
        self.misses = 0

    def get(self, key: str, build: Callable[[], Any]) -> Any:
        if key in self._items:
            self._items.move_to_end(key)
            self.hits += 1
            return self._items[key]
        self.misses += 1
        value = build()
        self._items[key] = value
        self._items.move_to_end(key)
        while len(self._items) > self._limit:
            self._items.popitem(last=False)
        return value

    def clear(self) -> None:
        self._items.clear()


class Engine:
    """Holds the stage caches for one server process."""

    def __init__(self) -> None:
        self._scene = _Cache()
        self._dense = _Cache()
        self._crossings = _Cache()
        self._evidence = _Cache()
        self._contacts = _Cache()

    def clear(self) -> None:
        for cache in (self._scene, self._dense, self._crossings, self._evidence,
                      self._contacts):
            cache.clear()

    # -- stages ------------------------------------------------------------

    def load_scene(self, path: str, image_path: str = "") -> scene_io.Scene:
        resolved = scene_io.discover(path)
        stamp = f"{resolved}|{resolved.stat().st_mtime_ns}|{image_path}"
        return self._scene.get(
            stamp, lambda: scene_io.load(resolved, image_path or None))

    def _densified(self, scene: scene_io.Scene, params: D.DepthParams
                   ) -> Dict[int, np.ndarray]:
        # only the evidence sampler needs these; PLECTA densifies its own
        key = f"{scene.path}|dense"
        return self._dense.get(key, lambda: {
            i: D.densify(np.asarray(points))
            for i, points in scene.centrelines.items()})

    def _crossing_geometry(self, scene: scene_io.Scene, dense, params
                           ) -> List[Tuple[int, int, float, float]]:
        del dense                       # PLECTA densifies inside its own call
        key = f"{scene.path}|{params.merge_px}"
        return self._crossings.get(key, lambda: [
            (c.i, c.j, c.x, c.y)
            for c in D.identify_crossings(scene.centrelines, params)])

    def _contact_geometry(self, scene: scene_io.Scene, dense, geometry, radii,
                          params: D.DepthParams
                          ) -> List[Tuple[int, int, float, float, float]]:
        """Grazing pairs: projected stroke overlap with no centreline crossing."""
        del dense                       # PLECTA densifies inside its own call
        radius_key = _radius_key(scene, radii)
        key = (f"{scene.path}|{params.merge_px}|{params.z_gap_px}|{radius_key}")

        def build():
            exclude = {(min(i, j), max(i, j)) for i, j, _x, _y in geometry}
            return [(c.i, c.j, c.x, c.y, c.features.get("min_separation", 0.0))
                    for c in D.identify_contacts(scene.centrelines, radii,
                                                 params, exclude)]

        return self._contacts.get(key, build)

    def _probabilities(self, scene: scene_io.Scene, dense, geometry, radii,
                       params: D.DepthParams, use_image: bool):
        """P(i over j) per crossing plus its features; the expensive stage.

        Cached separately from the abstention band: the band is a decision
        threshold on these numbers, never a reason to re-measure the image.
        """
        key = (f"{scene.path}|{params.merge_px}|"
               f"{use_image}|{scene.image_path}|{_radius_key(scene, radii)}")

        def build():
            crossings = [D.Crossing(i=i, j=j, x=x, y=y) for i, j, x, y in geometry]
            image = None
            if use_image and scene.image_path is not None:
                image = scene_io.read_gray(scene.image_path)
            D.score_crossings(image, dense, crossings, params, radii)
            return ([c.p_over for c in crossings],
                    [dict(c.features) for c in crossings])

        return self._evidence.get(key, build)

    # -- full run ----------------------------------------------------------

    def run(self, settings: Settings) -> dict:
        if not settings.scene_path:
            raise ValueError("no scene selected")
        params = settings.depth_params()
        timings: Dict[str, float] = {}

        def timed(name, fn):
            start = time.perf_counter()
            value = fn()
            timings[name] = round(time.perf_counter() - start, 4)
            return value

        scene = timed("scene", lambda: self.load_scene(settings.scene_path,
                                                       settings.image_path))
        ids = sorted(scene.centrelines)
        dense = timed("densify", lambda: self._densified(scene, params))
        radii = resolve_radii(scene, settings)
        geometry = timed("crossings",
                         lambda: self._crossing_geometry(scene, dense, params))
        use_image = bool(settings.use_image_evidence) and scene.image_path is not None
        probabilities, features = timed(
            "evidence",
            lambda: self._probabilities(scene, dense, geometry, radii, params,
                                        use_image))

        contact_geometry = timed(
            "contacts",
            lambda: self._contact_geometry(scene, dense, geometry, radii, params))

        crossings = [D.Crossing(i=i, j=j, x=x, y=y)
                     for i, j, x, y in geometry]
        for c, p, feature in zip(crossings, probabilities, features):
            c.p_over = p
            c.features = dict(feature)
        D.apply_abstention(crossings, params.abstain_band)
        # Grazing pairs never carry evidence, so they enter as abstained: they
        # buy clearance and no opinion. Keeping them in the same list is what
        # makes them constrain metric z through the ordinary abstained path.
        contacts = []
        for i, j, x, y, sep in contact_geometry:
            contact = D.Crossing(i=i, j=j, x=x, y=y)
            contact.abstain = True          # grazing pairs have no evidence
            contact.features = {"reason": 3.0, "min_separation": sep}
            contacts.append(contact)
        constrained = crossings + (contacts if settings.clear_grazing_overlaps
                                   else [])

        report = timed("order",
                       lambda: D.resolve_global_order(ids, constrained, params))
        # which instances took part in a contradiction, so a flipped crossing
        # can point at the relations that forced it
        cycle_of = D.raw_cycle_groups(ids, constrained)
        # Every decided relation is already fixed in `constrained`; what
        # follows only re-places the pairs that abstained.
        #
        # Colouring minimises the LEVEL COUNT, but the number that matters is
        # the film thickness, and thickness is the longest WEIGHTED chain. With
        # radii spanning 3-12 px an arrangement with fewer levels can still be
        # thicker, and on one real scene it was (113.5 px against 111.8 px at
        # the same 8 levels). So `compact` solves both arrangements and keeps
        # the thinner film: it is then never worse than `id_based`, on the number
        # that is actually reported.
        report["undecided_order"] = settings.undecided_order
        report["undecided_placement"] = "id_rank"
        layers, n_layers = timed("layers",
                                 lambda: D.assign_layers(ids, constrained))
        if settings.undecided_order == "compact":
            coloured = timed("compact", lambda: D.compact_order(ids, constrained)[0])
            here = _thickness(ids, constrained, radii, layers, params,
                              report["position"])
            there = _thickness(ids, constrained, radii, layers, params, coloured)
            if there < here - 1e-9:
                report["position"] = coloured
                report["undecided_placement"] = "coloured"
        levels, n_levels = timed(
            "levels",
            lambda: D.stack_levels(ids, constrained,
                                   order_position=report.get("position")))
        z, z_status = timed(
            "metric_z",
            lambda: D.solve_metric_z(ids, constrained, radii, layers, params,
                                     order_position=report.get("position")))
        # The gate always measures BOTH sets, whatever was constrained, so
        # turning the grazing option off reports the interpenetration it causes
        # instead of hiding it.
        violations = D.clearance_violations(crossings + contacts, z, radii, params)

        n_abstained = sum(1 for c in crossings if c.abstain)
        thickness = 0.0
        if z:
            tops = [z[i] + radii.get(i, params.default_radius_px) for i in ids]
            bottoms = [z[i] - radii.get(i, params.default_radius_px) for i in ids]
            thickness = float(max(tops) - min(bottoms))

        # A scale the user did not set falls back to whatever the scene knows;
        # it is carried in the result so exports and the UI agree on it, and
        # nothing above this line has read it.
        by_hand = float(settings.pixel_size_nm) > 0
        nm_per_px = (float(settings.pixel_size_nm) if by_hand
                     else (scene.pixel_size.nm_per_px if scene.pixel_size else 0.0))
        return {
            "scene": scene.summary(),
            "settings": settings.to_dict(),
            "scale": {"nm_per_px": round(nm_per_px, 6),
                      "source": ("set by hand" if by_hand
                                 else (scene.pixel_size.source
                                       if scene.pixel_size else None)),
                      "measured": (True if by_hand
                                   else bool(scene.pixel_size.measured
                                             if scene.pixel_size else False)),
                      "unit": settings.length_unit},
            "assumptions": {
                "planar_instances": "dz/ds = 0 (one constant z per instance)",
                "cross_section": "circular, radius r_i",
                "metric_z_prior": "compact stack: above-relations pulled to "
                                  "touching, subject to non-interpenetration",
                "evidence": ("occlusion continuity (intensity + edge sharpness)"
                             if use_image else "none: every crossing abstains"),
            },
            "instances": [
                {"id": int(i),
                 "z": round(float(z.get(i, 0.0)), 4),
                 "layer": int(layers.get(i, 0)),
                 "level": int(levels.get(i, 0)),
                 "radius": round(float(radii.get(i, params.default_radius_px)), 4),
                 "length": round(float(_polyline_length(scene.centrelines[i])), 2),
                 "n_points": int(len(scene.centrelines[i])),
                 "xy": np.round(scene.centrelines[i], 2).tolist()}
                for i in ids
            ],
            "crossings": [
                {"i": int(c.i), "j": int(c.j),
                 "x": round(float(c.x), 2), "y": round(float(c.y), 2),
                 "p_over": (None if not np.isfinite(c.p_over)
                            else round(float(c.p_over), 4)),
                 "abstain": bool(c.abstain),
                 "over": (None if c.over < 0 else int(c.over)),
                 "flipped": bool(c.flipped),
                 "cycle": (cycle_of[c.i] if cycle_of.get(c.i) is not None
                           and cycle_of.get(c.i) == cycle_of.get(c.j) else None),
                 "kind": "crossing"}
                for c in crossings
            ] + [
                {"i": int(c.i), "j": int(c.j),
                 "x": round(float(c.x), 2), "y": round(float(c.y), 2),
                 "p_over": None, "abstain": True,
                 "over": (None if c.over < 0 else int(c.over)),
                 "flipped": False, "cycle": None, "kind": "grazing"}
                for c in contacts
            ],
            "report": {
                "n_instances": len(ids),
                "n_crossings": len(crossings),
                "n_abstained": int(n_abstained),
                "n_decided": len(crossings) - int(n_abstained),
                "n_grazing_overlaps": len(contacts),
                "undecided_order": report.get("undecided_order"),
                "undecided_placement": report.get("undecided_placement"),
                "grazing_constrained": bool(settings.clear_grazing_overlaps),
                "n_relations_flipped": int(report["n_relations_flipped"]),
                "n_precedence_cycles_raw": int(report["n_precedence_cycles_raw"]),
                "n_components": int(report["n_components"]),
                "n_components_exact": int(report["n_components_exact"]),
                "n_layers": int(n_layers),
                "n_stack_levels": int(n_levels),
                "film_thickness_px": round(thickness, 3),
                "metric_z_status": z_status,
                "clearance_violations": violations,
                "image_evidence": use_image,
                "timings_s": timings,
                "total_s": round(sum(timings.values()), 4),
                "physics": D.source(),
                "notes": list(scene.notes),
            },
        }


def _thickness(ids, crossings, radii, layers, params, position) -> float:
    """Film thickness a given ordering would produce, top surface to bottom."""
    z, _status = D.solve_metric_z(ids, crossings, radii, layers, params,
                                  order_position=position)
    if not z:
        return 0.0
    return (max(z[i] + radii.get(i, params.default_radius_px) for i in ids)
            - min(z[i] - radii.get(i, params.default_radius_px) for i in ids))


def resolve_radii(scene: scene_io.Scene, settings: Settings) -> Dict[int, float]:
    """One radius per instance, from the annotation or from the fixed value."""
    fallback = float(settings.fixed_radius_px)
    if settings.radius_source == "fixed":
        return {i: fallback for i in scene.centrelines}
    return {i: (max(0.5, float(scene.widths[i]) / 2.0) if i in scene.widths
                else fallback)
            for i in scene.centrelines}


def _radius_key(scene: scene_io.Scene, radii: Dict[int, float]) -> str:
    return ",".join(f"{k}:{radii.get(k, 0.0):.4f}"
                    for k in sorted(scene.centrelines))


def _polyline_length(points: np.ndarray) -> float:
    if len(points) < 2:
        return 0.0
    seg = np.diff(np.asarray(points, dtype=np.float64), axis=0)
    return float(np.hypot(seg[:, 0], seg[:, 1]).sum())


def tube_inputs(result: dict) -> Tuple[Dict[int, np.ndarray], Dict[int, float],
                                       Dict[int, float]]:
    """(centrelines, z, radii) pulled back out of a result dict, for export."""
    centrelines = {int(r["id"]): np.asarray(r["xy"], dtype=np.float64)
                   for r in result["instances"]}
    z = {int(r["id"]): float(r["z"]) for r in result["instances"]}
    radii = {int(r["id"]): float(r["radius"]) for r in result["instances"]}
    return centrelines, z, radii
