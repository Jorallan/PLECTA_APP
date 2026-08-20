"""What the app requires of PLECTA, stated so a break says which promise broke.

The physics lives in `plecta.depth` and the app imports it, so a change there
reaches the app immediately — which is the point, and also the risk. Behaviour
changes are meant to propagate: if PLECTA decides crossings differently, the app
should decide them differently too, and `tests/test_pipeline.py` will say so by
failing on the reference numbers.

What must NOT change silently is the interface. These tests name every function
the app imports, every parameter it sets, every attribute it reads and every
return shape it unpacks. If PLECTA renames something, one of these fails with
the name in the message, instead of an AttributeError twenty frames deep in a
pipeline stage.
"""
from __future__ import annotations

import inspect
import unittest

import numpy as np

from plecta_app import depth as D
from plecta_app.settings import Settings

# Every name `plecta_app.depth` re-exports, and what it has to be.
REQUIRED_CALLABLES = [
    "densify", "identify_crossings", "identify_contacts", "crossing_evidence",
    "apply_abstention", "resolve_global_order", "compact_order",
    "assign_layers", "stack_levels", "raw_cycle_groups", "solve_metric_z",
    "clearance_violations", "film_thickness", "gradient_magnitude",
    "tube_mesh", "scene_tubes", "write_ply", "write_obj",
]

# Fields the app sets when it builds DepthParams from its own settings.
REQUIRED_PARAMETERS = ["merge_px", "abstain_band", "default_radius_px",
                       "z_gap_px", "clear_grazing_overlaps", "undecided_order"]

# Attributes the pipeline reads from, or writes to, a crossing.
REQUIRED_CROSSING_FIELDS = ["i", "j", "x", "y", "p_over", "features",
                            "abstain", "raw_over", "over", "flipped"]

# Keys the pipeline pulls out of the ordering report.
REQUIRED_REPORT_KEYS = ["position", "n_components", "n_precedence_cycles_raw",
                        "n_relations_flipped", "n_components_exact"]


def two_rods():
    """The smallest scene with a crossing: one horizontal, one vertical."""
    return {1: np.array([[20.0, 100.0], [180.0, 100.0]]),
            2: np.array([[100.0, 20.0], [100.0, 180.0]])}


class TestPlectaInterface(unittest.TestCase):
    def test_the_physics_is_imported_not_local(self):
        path = D.source().replace("\\", "/").lower()
        self.assertTrue(path.endswith("plecta/depth.py"),
                        f"the depth physics came from {D.source()}")

    def test_every_imported_name_exists_and_is_callable(self):
        for name in REQUIRED_CALLABLES:
            self.assertTrue(hasattr(D, name), f"PLECTA no longer provides {name}")
            self.assertTrue(callable(getattr(D, name)), f"{name} is not callable")

    def test_depth_params_accepts_what_the_app_sets(self):
        fields = D.DepthParams.__dataclass_fields__
        for name in REQUIRED_PARAMETERS:
            self.assertIn(name, fields,
                          f"DepthParams lost {name}, which settings.py sets")
        # and the app's own construction still works end to end
        params = Settings(crossing_merge_px=3.0, contact_gap_px=1.5,
                          abstain_band=0.2).depth_params()
        self.assertEqual(params.merge_px, 3.0)
        self.assertEqual(params.z_gap_px, 1.5)
        self.assertEqual(params.abstain_band, 0.2)

    def test_a_crossing_carries_the_fields_the_pipeline_uses(self):
        crossing = D.Crossing(i=1, j=2, x=0.0, y=0.0)
        for name in REQUIRED_CROSSING_FIELDS:
            self.assertTrue(hasattr(crossing, name),
                            f"a crossing no longer has {name}")

    def test_identify_crossings_takes_centrelines_and_returns_crossings(self):
        found = D.identify_crossings(two_rods(), D.DepthParams())
        self.assertEqual(len(found), 1)
        self.assertEqual({found[0].i, found[0].j}, {1, 2})
        self.assertIsInstance(found[0].x, float)

    def test_identify_contacts_takes_an_exclusion_set(self):
        pair = {1: np.array([[20.0, 100.0], [180.0, 100.0]]),
                2: np.array([[20.0, 106.0], [180.0, 106.0]])}
        radii = {1: 5.0, 2: 5.0}
        contacts = D.identify_contacts(pair, radii, D.DepthParams())
        self.assertEqual([(c.i, c.j) for c in contacts], [(1, 2)])
        self.assertTrue(contacts[0].abstain)
        self.assertEqual(
            D.identify_contacts(pair, radii, D.DepthParams(), {(1, 2)}), [])

    def test_the_ordering_report_has_the_keys_the_pipeline_reads(self):
        crossings = D.identify_crossings(two_rods(), D.DepthParams())
        crossings[0].p_over = 0.9
        D.apply_abstention(crossings, 0.15)
        report = D.resolve_global_order([1, 2], crossings, D.DepthParams())
        for key in REQUIRED_REPORT_KEYS:
            self.assertIn(key, report, f"the ordering report lost {key}")
        # smaller position means nearer the top -- the app draws on this
        self.assertLess(report["position"][crossings[0].over],
                        report["position"][2 if crossings[0].over == 1 else 1])

    def test_the_multi_value_returns_keep_their_shape(self):
        crossings = D.identify_crossings(two_rods(), D.DepthParams())
        crossings[0].p_over = 0.9
        D.apply_abstention(crossings, 0.15)
        report = D.resolve_global_order([1, 2], crossings, D.DepthParams())

        layers, k = D.assign_layers([1, 2], crossings)
        self.assertIsInstance(layers, dict)
        self.assertIsInstance(k, int)

        levels, n = D.stack_levels([1, 2], crossings,
                                   order_position=report["position"])
        self.assertIsInstance(levels, dict)
        self.assertIsInstance(n, int)

        position, level = D.compact_order([1, 2], crossings)
        self.assertIsInstance(position, dict)
        self.assertIsInstance(level, dict)

        z, status = D.solve_metric_z([1, 2], crossings, {1: 5.0, 2: 5.0},
                                     layers, D.DepthParams(),
                                     order_position=report["position"])
        self.assertIsInstance(z, dict)
        self.assertIsInstance(status, str)

        groups = D.raw_cycle_groups([1, 2], crossings)
        self.assertIsInstance(groups, dict)

    def test_over_is_always_one_of_the_two_instances(self):
        crossings = D.identify_crossings(two_rods(), D.DepthParams())
        crossings[0].p_over = 0.9
        D.apply_abstention(crossings, 0.15)
        D.resolve_global_order([1, 2], crossings, D.DepthParams())
        for c in crossings:
            self.assertIn(c.over, (-1, c.i, c.j),
                          "`over` must name one of the crossing's own instances")

    def test_the_evidence_call_still_takes_a_gradient_image(self):
        signature = inspect.signature(D.crossing_evidence)
        self.assertEqual(list(signature.parameters)[:3],
                         ["image", "grad_mag", "centrelines_dense"])

    def test_a_tube_mesh_is_vertices_and_quads(self):
        verts, faces = D.tube_mesh(np.array([[0.0, 0.0], [100.0, 0.0]]),
                                   z=5.0, radius=3.0, n_theta=8)
        self.assertEqual(verts.shape[1], 3)
        self.assertEqual(faces.shape[1], 4)
        self.assertGreater(len(verts), 0)


if __name__ == "__main__":
    unittest.main()
