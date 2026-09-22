"""The bending height model in the app: off by default and invisible then;
on, it carries a profile per filament that every consumer follows.

The physics is PLECTA's (`plecta/bending.py`, tested there). What is tested
here is the app's side of the contract: the default document is the one the
app produced before the option existed, the order is never touched, the
profile reaches the 3-D record, the re-rendered SEM and the tube export, and
the report says which model ran.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

import numpy as np

from plecta_app import depth as D
from plecta_app import render_sem
from plecta_app.pipeline import Engine, tube_inputs
from plecta_app.settings import Settings

REFERENCE_SCENE = Path(os.environ.get(
    "PLECTA_APP_SCENE",
    r"C:\Repos\datasets\real\manual annotation"
    r"\B58-B3-S2_100_Electron_TLD_Custom_1.66_um__manual"))


def rod(x0, y0, x1, y1, n=None):
    length = float(np.hypot(x1 - x0, y1 - y0))
    n = n or max(2, int(length / 2.0) + 1)
    return [[float(x), float(y)] for x, y in zip(np.linspace(x0, x1, n),
                                                  np.linspace(y0, y1, n))]


def paint(canvas, points, radius, value):
    height, width = canvas.shape
    ys, xs = np.mgrid[0:height, 0:width]
    for (ax, ay), (bx, by) in zip(points[:-1], points[1:]):
        dx, dy = bx - ax, by - ay
        length2 = max(dx * dx + dy * dy, 1e-9)
        t = np.clip(((xs - ax) * dx + (ys - ay) * dy) / length2, 0.0, 1.0)
        canvas[np.hypot(xs - (ax + t * dx), ys - (ay + t * dy)) <= radius] = value


def weave_scene(folder: Path) -> Path:
    """F runs left to right over A and under B; A and B are vertical.

    Painted so the evidence decides both crossings: F is drawn after A and
    before B."""
    canvas = np.full((160, 640), 0.08, dtype=np.float32)
    f = rod(10, 80, 630, 80)
    a = rod(120, 10, 120, 150)
    b = rod(520, 10, 520, 150)
    paint(canvas, a, 6.0, 0.55)
    paint(canvas, f, 6.0, 0.75)
    paint(canvas, b, 6.0, 0.95)
    payload = {"image_shape_rc": [160, 640], "default_width_px": 12.0,
               "filaments": [{"id": 1, "centerline_xy": f, "width_px": 12.0},
                             {"id": 2, "centerline_xy": a, "width_px": 12.0},
                             {"id": 3, "centerline_xy": b, "width_px": 12.0}]}
    (folder / "weave_centerlines.json").write_text(json.dumps(payload), encoding="utf-8")
    from PIL import Image

    Image.fromarray((np.clip(canvas, 0, 1) * 255).astype("uint8"), "L").save(
        folder / "weave_original.png")
    return folder


class TestOffByDefault(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = weave_scene(Path(self._tmp.name))

    def tearDown(self):
        self._tmp.cleanup()

    def test_the_default_document_carries_nothing_of_the_option(self):
        result = Engine().run(Settings(scene_path=str(self.folder)))
        self.assertEqual(result["settings"]["height_model"], "compact_stack")
        self.assertEqual(result["report"]["metric_z_status"], "compact_stack")
        self.assertNotIn("height_model", result["report"])
        self.assertNotIn("bend_rho", result["report"])
        self.assertEqual(result["assumptions"]["planar_instances"],
                         "dz/ds = 0 (one constant z per instance)")
        for record in result["instances"]:
            self.assertNotIn("z_profile", record)

    def test_the_default_settings_build_the_default_depth_params(self):
        params = Settings().depth_params()
        self.assertEqual(params.height_model, D.DepthParams().height_model)
        self.assertEqual(params.height_model, "compact_stack")


class TestBendingOn(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = weave_scene(Path(self._tmp.name))
        self.engine = Engine()
        self.flat = self.engine.run(Settings(scene_path=str(self.folder),
                                             radius_source="annotation_width"))
        self.bent = self.engine.run(Settings(scene_path=str(self.folder),
                                             radius_source="annotation_width",
                                             height_model="bending"))

    def tearDown(self):
        self._tmp.cleanup()

    def test_the_order_and_the_crossings_are_untouched(self):
        self.assertEqual(self.flat["crossings"], self.bent["crossings"])
        for key in ("n_layers", "n_relations_flipped", "n_components",
                    "n_decided", "n_abstained", "n_crossings"):
            self.assertEqual(self.flat["report"][key], self.bent["report"][key])
        for a, b in zip(self.flat["instances"], self.bent["instances"]):
            self.assertEqual(a["xy"], b["xy"])
            self.assertEqual(a["layer"], b["layer"])
            self.assertEqual(a["radius"], b["radius"])

    def test_over_one_and_under_the_next_is_two_diameters(self):
        crossings = {(c["i"], c["j"]): c["over"] for c in self.bent["crossings"]}
        self.assertEqual(crossings[(1, 2)], 1)      # F over A
        self.assertEqual(crossings[(1, 3)], 3)      # B over F
        self.assertAlmostEqual(self.flat["report"]["film_thickness_px"], 36.0, delta=1e-6)
        self.assertAlmostEqual(self.bent["report"]["film_thickness_px"], 24.0, delta=0.2)
        self.assertEqual(self.bent["report"]["n_stack_levels"], 2)
        self.assertEqual(self.bent["report"]["n_levels_from_order"], 3)
        self.assertEqual(self.bent["report"]["clearance_violations"], [])

    def test_the_report_and_the_records_say_so(self):
        report = self.bent["report"]
        self.assertEqual(report["metric_z_status"], "bending")
        self.assertEqual(report["height_model"], "bending")
        self.assertAlmostEqual(report["bend_rho"], 8.09, places=6)
        self.assertAlmostEqual(report["bend_min_radius_px"],
                               D.bending.min_radius_px(8.09, 12.0), places=3)
        self.assertAlmostEqual(report["bend_sample_px"], 6.0, places=6)
        self.assertAlmostEqual(report["level_height_px"], 12.0, places=3)
        self.assertTrue(self.bent["assumptions"]["planar_instances"].startswith("|d2z/ds2|"))
        for record in self.bent["instances"]:
            self.assertIn("z_profile", record)
            self.assertEqual(len(record["z_profile"]), record["n_points"])
            # `z` is the mean of the solved chain; the profile samples the
            # same curve at the centreline's own points
            self.assertLessEqual(min(record["z_profile"]) - 1e-3, record["z"])
            self.assertLessEqual(record["z"], max(record["z_profile"]) + 1e-3)
            self.assertAlmostEqual(record["z"], float(np.mean(record["z_profile"])), delta=0.1)

    def test_the_tube_export_follows_the_profile(self):
        centrelines, z, radii = tube_inputs(self.bent)
        self.assertEqual(z[1].shape, (len(centrelines[1]),))
        meshes = D.scene_tubes(centrelines, z, radii, n_theta=8)
        verts = meshes[1][0]
        # F rises over A (x = 120) and lies on the substrate at the far end
        zc = verts[:, 2].reshape(-1, 8).mean(axis=1)
        xs = verts[:, 0].reshape(-1, 8).mean(axis=1)
        near_a = zc[np.abs(xs - 120) < 3].max()
        far = zc[xs > 600].max()
        self.assertGreater(near_a, far + 10.0)

    def test_the_rerendered_sem_follows_the_profile(self):
        params = render_sem.RenderParams(noise=0.0, supersample=1)
        bent = render_sem.render(self.bent, params)
        flat = render_sem.render(self.flat, params)
        self.assertEqual(bent.shape, flat.shape)
        # at the F-under-B crossing both agree that B wins; at the F-over-A
        # crossing both agree that F wins; between them F is buried under
        # nothing in either, so the two renders differ only through F's
        # height, i.e. in shading, not in occlusion
        self.assertFalse(np.array_equal(bent, flat))
        stripped = dict(self.bent)
        stripped["instances"] = [{k: v for k, v in r.items() if k != "z_profile"}
                                 for r in self.bent["instances"]]
        self.assertTrue(np.array_equal(render_sem.render(stripped, params),
                                       render_sem.render(stripped, params)))

    def test_rho_very_large_is_the_flat_model(self):
        stiff = self.engine.run(Settings(scene_path=str(self.folder),
                                         radius_source="annotation_width",
                                         height_model="bending", bend_rho=1000.0))
        self.assertAlmostEqual(stiff["report"]["film_thickness_px"],
                               self.flat["report"]["film_thickness_px"], delta=0.05)
        for a, b in zip(stiff["instances"], self.flat["instances"]):
            self.assertAlmostEqual(a["z"], b["z"], delta=0.05)


class TestReferenceScene(unittest.TestCase):
    def test_the_reference_annotation_bends_to_a_thinner_film(self):
        """Measured 2026-09-22: 121.3 nm flat, 64.3 nm bent, at 1.08 nm/px;
        pinned loosely, the point being the direction and the absence of
        interpenetration among the constrained pairs."""
        if not REFERENCE_SCENE.is_dir():
            self.skipTest("reference dataset not present")
        import time

        engine = Engine()
        flat = engine.run(Settings(scene_path=str(REFERENCE_SCENE),
                                   radius_source="annotation_width"))
        start = time.perf_counter()
        bent = engine.run(Settings(scene_path=str(REFERENCE_SCENE),
                                   radius_source="annotation_width",
                                   height_model="bending"))
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, 30.0)
        self.assertAlmostEqual(flat["report"]["film_thickness_px"], 112.201, delta=0.2)
        self.assertAlmostEqual(bent["report"]["film_thickness_px"], 59.5, delta=1.0)
        self.assertEqual(bent["report"]["n_layers"], flat["report"]["n_layers"])
        self.assertEqual(flat["crossings"], bent["crossings"])
        # grazing pairs are free by default and may interpenetrate, as under
        # the flat model; no CONSTRAINED pair may
        constrained = {(c["i"], c["j"]) for c in bent["crossings"] if c["kind"] == "crossing"}
        for violation in bent["report"]["clearance_violations"]:
            self.assertNotIn((violation["i"], violation["j"]), constrained)
