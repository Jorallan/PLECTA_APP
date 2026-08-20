"""End-to-end tests on synthetic scenes written to a temporary folder."""
from __future__ import annotations

import json
import math
import os
import tempfile
import unittest
from pathlib import Path

import numpy as np

from plecta_app import depth as D
from plecta_app.pipeline import Engine
from plecta_app.settings import Settings, coerce

# The annotation these numbers were measured on. Not shipped -- set
# PLECTA_APP_SCENE to point somewhere else, and every test that needs it skips
# when it is not there, so a clone still passes.
REFERENCE_SCENE = Path(os.environ.get(
    "PLECTA_APP_SCENE",
    r"C:\Repos\datasets\real\manual annotation"
    r"\B58-B3-S2_100_Electron_TLD_Custom_1.66_um__manual"))


def draw_rod(canvas: np.ndarray, start, end, radius, value) -> None:
    """Paint one rod, overwriting whatever is under it (occlusion by drawing order)."""
    height, width = canvas.shape
    ys, xs = np.mgrid[0:height, 0:width]
    ax, ay = start
    bx, by = end
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    t = np.clip(((xs - ax) * dx + (ys - ay) * dy) / length2, 0.0, 1.0)
    distance = np.hypot(xs - (ax + t * dx), ys - (ay + t * dy))
    canvas[distance <= radius] = value


def write_scene(folder: Path, filaments, image=None) -> Path:
    payload = {"image_shape_rc": [200, 200], "default_width_px": 10.0,
               "filaments": [{"id": key, "centerline_xy": points, "width_px": width}
                             for key, points, width in filaments]}
    (folder / "scene_centerlines.json").write_text(json.dumps(payload), encoding="utf-8")
    if image is not None:
        from PIL import Image

        Image.fromarray((np.clip(image, 0, 1) * 255).astype("uint8"), "L").save(
            folder / "scene_original.png")
    return folder


class TestSyntheticScene(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_evidence_finds_the_rod_that_was_drawn_on_top(self):
        # rod 2 is painted last, so it occludes rod 1 at the crossing core
        canvas = np.full((200, 200), 0.08, dtype=np.float32)
        draw_rod(canvas, (20, 100), (180, 100), 6.0, 0.55)
        draw_rod(canvas, (100, 20), (100, 180), 6.0, 0.95)
        write_scene(self.folder,
                    [(1, [[20, 100], [180, 100]], 12.0),
                     (2, [[100, 20], [100, 180]], 12.0)],
                    image=canvas)
        result = Engine().run(Settings(scene_path=str(self.folder)))
        self.assertEqual(result["report"]["n_crossings"], 1)
        crossing = result["crossings"][0]
        self.assertFalse(crossing["abstain"])
        self.assertEqual(crossing["over"], 2)
        self.assertEqual(result["report"]["n_layers"], 2)
        heights = {r["id"]: r["z"] for r in result["instances"]}
        self.assertGreater(heights[2], heights[1])
        self.assertAlmostEqual(heights[2] - heights[1], 12.0, places=6)

    def test_identical_rods_abstain_but_still_clear(self):
        canvas = np.full((200, 200), 0.08, dtype=np.float32)
        draw_rod(canvas, (20, 100), (180, 100), 6.0, 0.9)
        draw_rod(canvas, (100, 20), (100, 180), 6.0, 0.9)
        write_scene(self.folder,
                    [(1, [[20, 100], [180, 100]], 12.0),
                     (2, [[100, 20], [100, 180]], 12.0)],
                    image=canvas)
        result = Engine().run(Settings(scene_path=str(self.folder)))
        self.assertTrue(result["crossings"][0]["abstain"])
        self.assertEqual(result["report"]["clearance_violations"], [])
        heights = sorted(r["z"] for r in result["instances"])
        self.assertAlmostEqual(heights[1] - heights[0], 12.0, places=6)

    def test_grazing_pair_is_cleared_or_honestly_reported(self):
        write_scene(self.folder,
                    [(1, [[20, 100], [180, 100]], 12.0),
                     (2, [[20, 108], [180, 108]], 12.0)])
        engine = Engine()
        on = engine.run(Settings(scene_path=str(self.folder),
                                 clear_grazing_overlaps=True))
        self.assertEqual(on["report"]["n_crossings"], 0)
        self.assertEqual(on["report"]["n_grazing_overlaps"], 1)
        self.assertEqual(on["report"]["clearance_violations"], [])

        off = engine.run(Settings(scene_path=str(self.folder),
                                  clear_grazing_overlaps=False))
        # the gate measures the same geometry either way: turning the option off
        # must SHOW the interpenetration, never hide it
        self.assertEqual(len(off["report"]["clearance_violations"]), 1)

    def test_no_image_means_every_crossing_abstains(self):
        write_scene(self.folder,
                    [(1, [[20, 100], [180, 100]], 12.0),
                     (2, [[100, 20], [100, 180]], 12.0)])
        result = Engine().run(Settings(scene_path=str(self.folder)))
        self.assertFalse(result["report"]["image_evidence"])
        self.assertEqual(result["report"]["n_abstained"], 1)
        self.assertEqual(result["report"]["clearance_violations"], [])

    def test_radius_source_switches_the_contact_separation(self):
        write_scene(self.folder,
                    [(1, [[20, 100], [180, 100]], 12.0),
                     (2, [[100, 20], [100, 180]], 20.0)])
        engine = Engine()
        annotated = engine.run(Settings(scene_path=str(self.folder)))
        self.assertAlmostEqual(annotated["report"]["film_thickness_px"], 32.0, places=6)
        fixed = engine.run(Settings(scene_path=str(self.folder),
                                    radius_source="fixed", fixed_radius_px=4.0))
        self.assertAlmostEqual(fixed["report"]["film_thickness_px"], 16.0, places=6)

    def test_repeat_runs_are_identical_and_cached(self):
        canvas = np.full((200, 200), 0.08, dtype=np.float32)
        draw_rod(canvas, (20, 100), (180, 100), 6.0, 0.5)
        draw_rod(canvas, (100, 20), (100, 180), 6.0, 0.95)
        write_scene(self.folder,
                    [(1, [[20, 100], [180, 100]], 12.0),
                     (2, [[100, 20], [100, 180]], 12.0)],
                    image=canvas)
        engine = Engine()
        settings = Settings(scene_path=str(self.folder))
        first = engine.run(settings)
        second = engine.run(settings)
        self.assertEqual(first["instances"], second["instances"])
        self.assertEqual(first["crossings"], second["crossings"])
        self.assertGreater(engine._evidence.hits, 0)

    def test_moving_the_abstention_band_reuses_the_measured_evidence(self):
        canvas = np.full((200, 200), 0.08, dtype=np.float32)
        draw_rod(canvas, (20, 100), (180, 100), 6.0, 0.5)
        draw_rod(canvas, (100, 20), (100, 180), 6.0, 0.95)
        write_scene(self.folder,
                    [(1, [[20, 100], [180, 100]], 12.0),
                     (2, [[100, 20], [100, 180]], 12.0)],
                    image=canvas)
        engine = Engine()
        engine.run(Settings(scene_path=str(self.folder), abstain_band=0.05))
        misses = engine._evidence.misses
        wide = engine.run(Settings(scene_path=str(self.folder), abstain_band=0.45))
        self.assertEqual(engine._evidence.misses, misses)    # no re-measurement
        self.assertTrue(wide["crossings"][0]["abstain"])


class TestSettingsCoercion(unittest.TestCase):
    def test_unknown_keys_ignored_and_numbers_clamped(self):
        settings = coerce({"abstain_band": 99, "contact_gap_px": -5,
                           "radius_source": "nonsense", "bogus": 1})
        self.assertEqual(settings.abstain_band, 0.45)
        self.assertEqual(settings.contact_gap_px, 0.0)
        self.assertEqual(settings.radius_source, "annotation_width")

    def test_depth_params_follow_the_settings(self):
        params = Settings(crossing_merge_px=3.0, contact_gap_px=1.5).depth_params()
        self.assertEqual(params.merge_px, 3.0)
        self.assertEqual(params.z_gap_px, 1.5)
        self.assertIsInstance(params, D.DepthParams)


class TestUndecidedOrder(unittest.TestCase):
    """The thin placement must buy thickness without losing any decision."""

    def test_thinner_but_every_decided_relation_survives(self):
        if not REFERENCE_SCENE.is_dir():
            self.skipTest("reference dataset not present")
        engine = Engine()
        base = dict(scene_path=str(REFERENCE_SCENE), clear_grazing_overlaps=True)
        plecta = engine.run(Settings(undecided_order="id_based", **base))
        thin = engine.run(Settings(undecided_order="compact", **base))

        self.assertLessEqual(thin["report"]["film_thickness_px"],
                             plecta["report"]["film_thickness_px"])
        self.assertLessEqual(thin["report"]["n_stack_levels"],
                             plecta["report"]["n_stack_levels"])
        # same evidence, so the same crossings must be decided the same way
        self.assertEqual([c["over"] for c in thin["crossings"]],
                         [c["over"] for c in plecta["crossings"]])
        self.assertEqual(thin["report"]["n_layers"], plecta["report"]["n_layers"])
        self.assertEqual(thin["report"]["clearance_violations"], [])

        # and every decided relation still holds in the solved heights
        heights = {r["id"]: r["z"] for r in thin["instances"]}
        for crossing in thin["crossings"]:
            if crossing["over"] is None:
                continue
            lower = crossing["j"] if crossing["over"] == crossing["i"] else crossing["i"]
            self.assertGreater(heights[crossing["over"]], heights[lower],
                               f"crossing {crossing['i']}x{crossing['j']} inverted")


class TestReferenceNumbers(unittest.TestCase):
    """The measured result on the reference annotation, pinned.

    With the physics delegated to PLECTA there is no second implementation to
    compare against, so this is what catches a change in it: every headline
    number from the run these documents quote.
    """

    def test_headline_numbers_are_unchanged(self):
        if not REFERENCE_SCENE.is_dir():
            self.skipTest("reference dataset not present")
        report = Engine().run(Settings(scene_path=str(REFERENCE_SCENE),
                                       clear_grazing_overlaps=True))["report"]
        self.assertEqual(report["n_instances"], 307)
        self.assertEqual(report["n_crossings"], 414)
        self.assertEqual(report["n_decided"], 381)
        self.assertEqual(report["n_abstained"], 33)
        self.assertEqual(report["n_relations_flipped"], 75)
        self.assertEqual(report["n_precedence_cycles_raw"], 7)
        self.assertEqual(report["n_components"], 73)
        self.assertEqual(report["n_grazing_overlaps"], 445)
        self.assertEqual(report["n_layers"], 8)
        self.assertEqual(report["n_stack_levels"], 10)
        self.assertAlmostEqual(report["film_thickness_px"], 159.8, delta=0.2)
        self.assertEqual(report["clearance_violations"], [])

    def test_the_physics_comes_from_plecta(self):
        from plecta_app import depth

        self.assertIn("plecta", depth.source().lower().replace("\\", "/"))


class TestRealSceneShape(unittest.TestCase):
    """The scene that motivated the app, when it is present on this machine."""

    def test_large_manual_annotation_completes_quickly(self):
        if not REFERENCE_SCENE.is_dir():
            self.skipTest("reference dataset not present")
        import time

        start = time.perf_counter()
        result = Engine().run(Settings(scene_path=str(REFERENCE_SCENE)))
        elapsed = time.perf_counter() - start
        self.assertEqual(result["report"]["n_instances"], 307)
        self.assertLess(elapsed, 20.0)
        self.assertTrue(math.isfinite(result["report"]["film_thickness_px"]))

    def test_the_default_reports_the_interpenetration_it_leaves(self):
        """The default is PLECTA's constraint set: crossings only.

        That leaves grazing pairs free, and on this scene some of them end up
        interpenetrating. The point of the test is that the number is REPORTED
        rather than hidden, and that switching the option on removes it.
        """
        if not REFERENCE_SCENE.is_dir():
            self.skipTest("reference dataset not present")
        engine = Engine()
        default = engine.run(Settings(scene_path=str(REFERENCE_SCENE)))
        self.assertFalse(default["report"]["grazing_constrained"])
        self.assertGreater(len(default["report"]["clearance_violations"]), 0)

        cleared = engine.run(Settings(scene_path=str(REFERENCE_SCENE),
                                      clear_grazing_overlaps=True))
        self.assertEqual(cleared["report"]["clearance_violations"], [])
        self.assertGreater(cleared["report"]["film_thickness_px"],
                           default["report"]["film_thickness_px"])

    def test_pixel_size_is_detected_and_display_only(self):
        if not REFERENCE_SCENE.is_dir():
            self.skipTest("reference dataset not present")
        engine = Engine()
        pixels = engine.run(Settings(scene_path=str(REFERENCE_SCENE)))
        self.assertGreater(pixels["scale"]["nm_per_px"], 0.0)
        self.assertFalse(pixels["scale"]["measured"])     # guessed from the name
        # a unit change must not move a single coordinate
        nanometres = engine.run(Settings(scene_path=str(REFERENCE_SCENE),
                                         length_unit="nm"))
        self.assertEqual(pixels["instances"], nanometres["instances"])
        self.assertEqual(pixels["report"]["film_thickness_px"],
                         nanometres["report"]["film_thickness_px"])


if __name__ == "__main__":
    unittest.main()
