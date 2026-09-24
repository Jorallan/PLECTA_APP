"""Six stages, cached on what each one actually depends on.

    scene -> densify -> crossings -> radii -> evidence -> decision (order,
    layers, metric z: flat, or bent under the bending option)

The scene, the densified centrelines, the crossings, the evidence and the
grazing pairs are memoised on a digest of exactly the inputs that change them,
so moving the abstention threshold or the contact gap does not re-measure the
image evidence. The radii are resolved on every run: under the default
`sem_fwhm` that re-measures the width off the image, which is most of a
re-run's time. The decision stage is always recomputed from the cached evidence
scores, which keeps it impossible for the displayed order to be stale with
respect to the displayed evidence.
"""
from __future__ import annotations

import time
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Tuple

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

    def load_scene(self, path: str, image_path: str = "",
                   grouping_config: str = "") -> scene_io.Scene:
        resolved = scene_io.discover(path)
        # the grouping config belongs in the cache key: changing it changes the
        # instances, so a cached scene from the previous config would be wrong
        stamp = (f"{resolved}|{resolved.stat().st_mtime_ns}|{image_path}"
                 f"|{grouping_config}")
        scene_io.set_grouping_config(grouping_config)
        return self._scene.get(
            stamp, lambda: scene_io.load(resolved, image_path or None))

    def _densified(self, scene: scene_io.Scene) -> Dict[int, np.ndarray]:
        # only the evidence sampler needs these; PLECTA densifies its own
        key = f"{scene.path}|dense"
        return self._dense.get(key, lambda: {
            i: D.densify(np.asarray(points))
            for i, points in scene.centrelines.items()})

    def _crossing_geometry(self, scene: scene_io.Scene, params
                           ) -> List[Tuple[int, int, float, float]]:
        key = f"{scene.path}|{params.merge_px}"
        return self._crossings.get(key, lambda: [
            (c.i, c.j, c.x, c.y)
            for c in D.identify_crossings(scene.centrelines, params)])

    def _contact_geometry(self, scene: scene_io.Scene, geometry, radii,
                          params: D.DepthParams
                          ) -> List[Tuple[int, int, float, float, float]]:
        """Grazing pairs: projected stroke overlap with no centreline crossing."""
        radius_key = _radius_key(scene, radii)
        key = (f"{scene.path}|{params.merge_px}|{params.z_gap_px}|{radius_key}")

        def build():
            exclude = {(min(i, j), max(i, j)) for i, j, _x, _y in geometry}
            return [(c.i, c.j, c.x, c.y, c.features.get("min_separation", 0.0))
                    for c in D.identify_contacts(scene.centrelines, radii,
                                                 params, exclude)]

        return self._contacts.get(key, build)

    def _evidence_scores(self, scene: scene_io.Scene, dense, geometry, radii,
                         params: D.DepthParams, use_image: bool):
        """Evidence score per crossing, its p relabelling and its features.

        The expensive stage. Cached separately from the abstention threshold:
        the threshold is a decision on these numbers, never a reason to
        re-measure the image.

        The key names every input that can move a score. `scoring`, `core_mode`
        and `core_px` are in it even though nothing in `Settings` sets them
        today — the moment one of them becomes settable, a key without them
        would serve a stale measurement. The per-rod radii are in it only under
        `core_mode == "radius_scaled"`: the shipped flat core reads no radius
        at all, so keying on radii there would evict and re-measure the whole
        image for an identical result.
        """
        radius_term = ("" if params.core_mode == "flat"
                       else _radius_key(scene, radii))
        key = (f"{scene.path}|{params.merge_px}|"
               f"{use_image}|{scene.image_path}|{params.scoring}|"
               f"{params.core_mode}|{params.core_px}|{radius_term}")

        def build():
            crossings = [D.Crossing(i=i, j=j, x=x, y=y) for i, j, x, y in geometry]
            image = None
            if use_image and scene.image_path is not None:
                image = scene_io.read_gray(scene.image_path)
            D.score_crossings(image, dense, crossings, params, radii)
            # The score first: it is the quantity that decides and weights.
            # `p_over` rides along for the export schema only.
            return ([c.score for c in crossings],
                    [c.p_over for c in crossings],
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

        scene = timed("scene", lambda: self.load_scene(
            settings.scene_path, settings.image_path,
            settings.grouping_config_path))
        ids = sorted(scene.centrelines)
        dense = timed("densify", lambda: self._densified(scene))
        geometry = timed("crossings",
                         lambda: self._crossing_geometry(scene, params))
        radii = timed("radii",
                      lambda: resolve_radii(scene, settings, geometry, params))
        use_image = bool(settings.use_image_evidence) and scene.image_path is not None
        scores, probabilities, features = timed(
            "evidence",
            lambda: self._evidence_scores(scene, dense, geometry, radii, params,
                                          use_image))

        contact_geometry = timed(
            "contacts",
            lambda: self._contact_geometry(scene, geometry, radii, params))

        crossings = [D.Crossing(i=i, j=j, x=x, y=y)
                     for i, j, x, y in geometry]
        for c, score, p, feature in zip(crossings, scores, probabilities,
                                        features):
            c.score = score
            c.p_over = p
            c.features = dict(feature)
        # params=, never the positional band=: the second positional slot is
        # the legacy probability band, which drives only the two legacy scoring
        # rules. `params=` asks PLECTA what THIS rule abstains at.
        D.apply_abstention(crossings, params=params)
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

        order = timed("order",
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
        order["undecided_order"] = settings.undecided_order
        order["undecided_placement"] = "id_rank"
        layers, n_layers = timed("layers",
                                 lambda: D.assign_layers(ids, constrained))
        if settings.undecided_order == "compact":
            coloured = timed("compact", lambda: D.compact_order(ids, constrained)[0])
            here = _thickness(ids, constrained, radii, layers, params,
                              order["position"])
            there = _thickness(ids, constrained, radii, layers, params, coloured)
            if there < here - 1e-9:
                order["position"] = coloured
                order["undecided_placement"] = "coloured"
        levels, n_levels = timed(
            "levels",
            lambda: D.stack_levels(ids, constrained,
                                   order_position=order.get("position")))
        # -- bending option -- (PLECTA's plecta/bending.py; the `height_model`
        # setting). Off, this block is skipped and nothing below differs from
        # before the option existed. The order above is read, never changed.
        extent = None
        profiles = {}
        chains = None
        if settings.height_model == "bending":
            z, extent, z_status, bend = timed(
                "metric_z",
                lambda: D.bending.solve_bending_z(
                    ids, constrained, scene.centrelines, radii, params,
                    order.get("position") or {}, settings.bend_rho))
            profiles = bend["profiles"]
            chains = bend.get("chains") or None
            order["height_model"] = "bending"
            order["bend_rho"] = bend["rho"]
            order["bend_min_radius_px"] = bend["min_radius_px"]
            order["bend_sample_px"] = bend.get("sample_px")
            # `assign_layers` and `stack_levels` count the ORDER: the longest
            # chain of over/under relations. That is the right answer for a
            # flat stack, where one relation is one layer, and the wrong one
            # here, where a filament weaves through several. Slice by height
            # instead, in whole filament diameters, each filament in the
            # highest slab its profile reaches, and keep the ordering count
            # beside it under its own name.
            order["n_levels_from_order"] = int(n_levels)
            diameter = 2.0 * float(np.median([radii.get(i, params.default_radius_px)
                                              for i in ids])) or 1.0
            top = {i: (extent[i][1] if i in extent else z.get(i, 0.0)) for i in ids}
            levels = {i: int(max(0.0, top[i]) // diameter) for i in ids}
            n_levels = (max(levels.values()) + 1) if levels else 1
            order["level_height_px"] = round(diameter, 3)
        # -- end bending option --
        else:
            z, z_status = timed(
                "metric_z",
                lambda: D.solve_metric_z(ids, constrained, radii, layers, params,
                                         order_position=order.get("position")))
        # The gate always measures BOTH sets, whatever was constrained, so
        # turning the grazing option off reports the interpenetration it causes
        # instead of hiding it.
        # -- bending option -- under it the gate reads each profile where the
        # pair meets; one height per filament would be the mean of a curve
        if chains:
            violations = D.bending.clearance_violations(
                crossings + contacts, chains, scene.centrelines, radii, params)
        # -- end bending option --
        else:
            violations = D.clearance_violations(crossings + contacts, z, radii, params)

        return _document(scene=scene, settings=settings, params=params,
                         ids=ids, radii=radii, crossings=crossings,
                         extent=extent, profiles=profiles,
                         contacts=contacts, order=order, cycle_of=cycle_of,
                         layers=layers, n_layers=n_layers, levels=levels,
                         n_levels=n_levels, z=z, z_status=z_status,
                         violations=violations, use_image=use_image,
                         timings=timings)


def _document(*, scene, settings, params, ids, radii, crossings, contacts,
              order, cycle_of, layers, n_layers, levels, n_levels, z, z_status,
              violations, use_image, timings, extent=None, profiles=None) -> dict:
    """The result the UI, the exports and the tests all read.

    Assembly only: every number here was decided upstream, and nothing in this
    function may compute geometry. It is separate from `run` because the two
    are read for different reasons -- `run` to see the six stages in order,
    this to see the shape of what comes out -- and because the schema is a
    public surface that exports and saved documents depend on.
    """
    n_abstained = sum(1 for c in crossings if c.abstain)
    # -- bending option -- the film is the envelope of the profiles
    bent = bool(extent) and order.get("height_model") == "bending"
    thickness = (D.bending.film_thickness(ids, extent, radii, params) if bent
                 else D.film_thickness(ids, z, radii, params))
    # -- end bending option --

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
            # -- bending option -- a record says which shape it assumed
            "planar_instances": (
                "|d2z/ds2| <= 1/R_min(d), dz/ds = 0 at the ends (bending)"
                if bent else "dz/ds = 0 (one constant z per instance)"),
            "cross_section": "circular, radius r_i",
            "metric_z_prior": (
                "compact prior along each filament: least lifted area, "
                "subject to non-interpenetration and the bend radius"
                if bent else
                "compact stack: above-relations pulled to "
                "touching, subject to non-interpenetration"),
            # -- end bending option --
            "evidence": _evidence_description(params, use_image),
        },
        "instances": [
            {"id": int(i),
             "z": round(float(z.get(i, 0.0)), 4),
             "layer": int(layers.get(i, 0)),
             "level": int(levels.get(i, 0)),
             "radius": round(float(radii.get(i, params.default_radius_px)), 4),
             # the annotated/measured stroke width, kept beside the radius
             # the run actually used: with a fixed radius the two disagree,
             # and an inspector that shows only one cannot say which
             "width": (round(float(scene.widths[i]), 3)
                       if i in scene.widths else None),
             "length": round(float(_polyline_length(scene.centrelines[i])), 2),
             "n_points": int(len(scene.centrelines[i])),
             "xy": np.round(scene.centrelines[i], 2).tolist(),
             # -- bending option -- the solved height at every centreline
             # point, present only under the bending model; the 3-D view, the
             # re-rendered SEM and the tube export follow it
             **({"z_profile": np.round(profiles[i], 3).tolist()}
                if profiles and i in profiles else {})}
             # -- end bending option --
            for i in ids
        ],
        "crossings": [
            {"i": int(c.i), "j": int(c.j),
             "x": round(float(c.x), 2), "y": round(float(c.y), 2),
             # the score decides and weights; p_over is the monotone
             # relabelling the export schema still carries
             "score": (None if not np.isfinite(c.score)
                       else round(float(c.score), 4)),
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
             "score": None, "p_over": None, "abstain": True,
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
            "ordering": settings.ordering,
            # -- bending option -- present only when the bending model ran
            **({"height_model": "bending",
                "bend_rho": order.get("bend_rho"),
                "bend_min_radius_px": order.get("bend_min_radius_px"),
                "bend_sample_px": order.get("bend_sample_px"),
                "n_levels_from_order": order.get("n_levels_from_order"),
                "level_height_px": order.get("level_height_px")}
               if bent else {}),
            # -- end bending option --
            "undecided_order": order.get("undecided_order"),
            "undecided_placement": order.get("undecided_placement"),
            "grazing_constrained": bool(settings.clear_grazing_overlaps),
            "n_relations_flipped": int(order["n_relations_flipped"]),
            "n_precedence_cycles_raw": int(order["n_precedence_cycles_raw"]),
            "n_components": int(order["n_components"]),
            "n_components_exact": int(order["n_components_exact"]),
            "n_layers": int(n_layers),
            "n_stack_levels": int(n_levels),
            "film_thickness_px": round(thickness, 3),
            "metric_z_status": z_status,
            "clearance_violations": violations,
            "image_evidence": use_image,
            # Which rule and which sampling geometry produced these
            # numbers, so a stored run says so itself rather than
            # depending on the defaults of the day.
            "scoring": params.scoring,
            "abstain_threshold": round(D.decision_threshold(params), 6),
            "core_mode": params.core_mode,
            "core_px": float(params.core_px),
            "timings_s": timings,
            "total_s": round(sum(timings.values()), 4),
            "physics": D.source(),
            "notes": list(scene.notes),
        },
    }


def _evidence_description(params: D.DepthParams, use_image: bool) -> str:
    """What the evidence path actually was, mirroring PLECTA's own branch.

    Read off `params.scoring` rather than hardcoded, because this string is
    written into every exported result document: a rule change has to reach
    the artefact, not just the code.
    """
    if not use_image:
        return "none: every crossing abstains"
    if params.scoring == "noise_floored":
        return ("occlusion continuity (intensity, noise-floored; "
                "one channel, no radius)")
    return "occlusion continuity (intensity + edge sharpness)"


def _thickness(ids, crossings, radii, layers, params, position) -> float:
    """Film thickness a given ordering would produce, top surface to bottom."""
    z, _status = D.solve_metric_z(ids, crossings, radii, layers, params,
                                  order_position=position)
    return D.film_thickness(ids, z, radii, params)


def resolve_radii(scene: scene_io.Scene, settings: Settings,
                  geometry=(), params=None) -> Dict[int, float]:
    """One radius per instance: measured off the image, from the annotation,
    or the fixed value."""
    fallback = float(settings.fixed_radius_px)
    if settings.radius_source == "fixed":
        return {i: fallback for i in scene.centrelines}
    if settings.radius_source == "sem_fwhm":
        if scene.image_path is None:
            raise ValueError("Measured width needs the greyscale image: "
                             "set it under Scene, or pick another radius.")
        crossings = [D.Crossing(i=i, j=j, x=x, y=y) for i, j, x, y in geometry]
        measured = D.measure_diameters(D.load_sem(scene.image_path),
                                       scene.centrelines, crossings, params)
        out = {}
        for i, rec in measured.items():
            d = D.width_to_diameter(rec["w_obs"])
            if d is not None:
                out[i] = max(0.5, d / 2.0)
        median = (float(np.median(list(out.values()))) if out else fallback)
        return {i: out.get(i, median) for i in scene.centrelines}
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
    # -- bending option -- a profile where the record carries one
    z = {int(r["id"]): (np.asarray(r["z_profile"], dtype=np.float64)
                        if r.get("z_profile") else float(r["z"]))
         for r in result["instances"]}
    # -- end bending option --
    radii = {int(r["id"]): float(r["radius"]) for r in result["instances"]}
    return centrelines, z, radii
