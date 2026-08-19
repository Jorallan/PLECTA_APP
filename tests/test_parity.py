"""Parity against the real `plecta.depth`, when the PLECTA source is available.

This is the test that keeps the port honest: the app claims to run PLECTA's
depth physics, so on the same scene it must produce the same crossings, the
same over/under decisions, the same layer count and the same metric z as
`plecta/depth.py` itself. Set PLECTA_SOURCE to point elsewhere; the test skips
when the source is not on this machine.

`plecta.depth` needs only numpy and scipy at import time, so the package does
not have to be installed for this to run.

The reference's metric-z step calls SLSQP; this app computes the closed form of
the same programme instead. Both are checked:

  * `TestParityWithPlecta` stubs `minimize` into its documented failure path,
    so the reference computes the same closed form and the two must agree to
    rounding;
  * `TestParityWithRealSolver` lets the reference run SLSQP for real. The two
    are NOT the same point and the test says so: the closed form is the LOWEST
    feasible configuration -- each instance as low as its constraints allow --
    while the least squares also pulls an instance up toward whatever sits
    above it, when that closes a gap. Both satisfy every constraint, both give
    the same film thickness, and the difference lives entirely in slack the
    ordering does not determine.

The second one only runs where LAPACK works. It does not, everywhere: in the
`define3` conda environment on this machine `numpy.linalg.lstsq` takes the
whole process down (0xc06d007f, a delay-load failure), which kills SLSQP and
PLECTA's own `polyfit`-based grouping alike. That is an environment fault, not
a scipy or PLECTA fault -- but it is the reason this app's default path never
calls a dense solver, and the reason `run.py` probes LAPACK before choosing an
interpreter.
"""
from __future__ import annotations

import math
import os
import sys
import unittest
from pathlib import Path

import numpy as np

from plecta_app import depth as D

def _source() -> Path:
    """The PLECTA checkout to compare against: PLECTA_SOURCE, or a sibling."""
    given = os.environ.get("PLECTA_SOURCE")
    if given:
        return Path(given)
    beside = Path(__file__).resolve().parent.parent.parent
    for name in ("stubmatch", "PLECTA", "plecta"):
        if (beside / name / "plecta" / "depth.py").is_file():
            return beside / name
    return beside / "stubmatch"


SOURCE = _source()


def load_reference():
    if not (SOURCE / "plecta" / "depth.py").is_file():
        return None
    if str(SOURCE) not in sys.path:
        sys.path.insert(0, str(SOURCE))
    try:
        from plecta import depth as reference
    except ImportError:
        return None
    return reference


def synthetic_scene(seed: int, n: int = 18, size: float = 260.0):
    """Straight rods in random directions, plus a synthetic occluded image.

    Rods are drawn in id order, so a higher id always occludes a lower one: the
    reference and the port have to recover the same relation from the same
    pixels, which is a stronger check than agreeing on abstentions.
    """
    rng = np.random.default_rng(seed)
    centrelines = {}
    for key in range(1, n + 1):
        start = rng.uniform(20, size - 20, size=2)
        angle = rng.uniform(0, math.pi)
        half = rng.uniform(60, 110)
        direction = np.array([math.cos(angle), math.sin(angle)])
        centrelines[key] = np.stack([start - half * direction,
                                     start + half * direction])
    side = int(size)
    ys, xs = np.mgrid[0:side, 0:side]
    image = np.full((side, side), 0.08, dtype=np.float32)
    for key in sorted(centrelines):
        (ax, ay), (bx, by) = centrelines[key]
        dx, dy = bx - ax, by - ay
        t = np.clip(((xs - ax) * dx + (ys - ay) * dy) / (dx * dx + dy * dy), 0, 1)
        distance = np.hypot(xs - (ax + t * dx), ys - (ay + t * dy))
        image[distance <= 5.0] = 0.35 + 0.6 * ((key * 37) % 10) / 10.0
    return centrelines, image


class _FailedSolve:
    """Stands in for an SLSQP result the reference is documented to fall back
    from, so its closed-form compact stack is what gets compared."""

    success = False
    message = "stubbed in the parity test"
    x = None


@unittest.skipIf(load_reference() is None, f"PLECTA source not found at {SOURCE}")
class TestParityWithPlecta(unittest.TestCase):
    reference = load_reference()

    @classmethod
    def setUpClass(cls):
        import scipy.optimize

        cls._real_minimize = scipy.optimize.minimize
        scipy.optimize.minimize = lambda *a, **k: _FailedSolve()

    @classmethod
    def tearDownClass(cls):
        import scipy.optimize

        scipy.optimize.minimize = cls._real_minimize

    def _pair(self, seed):
        centrelines, image = synthetic_scene(seed)
        radii = {key: 5.0 for key in centrelines}
        ours = D.DepthParams()
        # Pin the reference to `id_based`: the app's parity path takes its
        # positions from resolve_global_order, so both sides must use the same
        # rule for the pairs the evidence did not decide. `compact` is
        # exercised separately, below.
        theirs = self.reference.DepthParams(undecided_order="id_based")

        dense = {k: D.densify(v, ours.densify_px) for k, v in centrelines.items()}
        app_crossings = D.identify_crossings(dense, ours)
        D.score_crossings(image, dense, app_crossings, ours, radii)
        app_report = D.resolve_global_order(sorted(centrelines), app_crossings, ours)
        app_layers, app_k = D.assign_layers(sorted(centrelines), app_crossings)
        app_z, _status = D.solve_metric_z(sorted(centrelines), app_crossings, radii,
                                          app_layers, ours,
                                          order_position=app_report["position"])

        ref_result = self.reference.run_scene(image, centrelines, radii=radii,
                                              params=theirs, with_metric_z=True)
        return app_crossings, app_report, app_k, app_z, ref_result

    def test_crossings_match(self):
        for seed in (1, 2, 3):
            app_crossings, _r, _k, _z, ref = self._pair(seed)
            mine = sorted((c.i, c.j) for c in app_crossings)
            theirs = sorted((c["i"], c["j"]) for c in ref["crossings"])
            self.assertEqual(mine, theirs, f"seed {seed}")
            by_pair = {(c["i"], c["j"]): (c["x"], c["y"]) for c in ref["crossings"]}
            for c in app_crossings:
                x, y = by_pair[(c.i, c.j)]
                self.assertLess(math.hypot(c.x - x, c.y - y), 1.0)

    def test_probabilities_and_decisions_match(self):
        for seed in (1, 2, 3):
            app_crossings, _r, _k, _z, ref = self._pair(seed)
            by_pair = {(c["i"], c["j"]): c for c in ref["crossings"]}
            for c in app_crossings:
                other = by_pair[(c.i, c.j)]
                if other["p_over"] is not None:
                    self.assertAlmostEqual(c.p_over, other["p_over"], places=3,
                                           msg=f"seed {seed} pair {c.i},{c.j}")
                self.assertEqual(c.abstain, other["abstain"])
                self.assertEqual(-1 if c.over < 0 else c.over,
                                 -1 if other["over"] is None else other["over"])

    def test_layers_and_metric_z_match(self):
        for seed in (1, 2, 3):
            _c, report, k, z, ref = self._pair(seed)
            self.assertEqual(k, ref["solver_report"]["n_layers"], f"seed {seed}")
            self.assertEqual(report["n_relations_flipped"],
                             ref["solver_report"]["n_relations_flipped"])
            self.assertEqual(report["n_precedence_cycles_raw"],
                             ref["solver_report"]["n_precedence_cycles_raw"])
            for record in ref["instances"]:
                if record["z"] is None:
                    continue
                # same programme, same closed form: these must agree to
                # rounding, not merely to a solver tolerance
                self.assertAlmostEqual(z[record["id"]], record["z"], places=3,
                                       msg=f"seed {seed} instance {record['id']}")

    def test_layer_assignment_matches_instance_by_instance(self):
        centrelines, image = synthetic_scene(4)
        radii = {key: 5.0 for key in centrelines}
        dense = {k: D.densify(v, 2.0) for k, v in centrelines.items()}
        crossings = D.identify_crossings(dense, D.DepthParams())
        D.score_crossings(image, dense, crossings, D.DepthParams(), radii)
        D.resolve_global_order(sorted(centrelines), crossings, D.DepthParams())
        layers, _k = D.assign_layers(sorted(centrelines), crossings)
        ref = self.reference.run_scene(
            image, centrelines, radii=radii, with_metric_z=False,
            params=self.reference.DepthParams(undecided_order="id_based"))
        for record in ref["instances"]:
            self.assertEqual(layers[record["id"]], record["layer"])


def _lapack_works() -> bool:
    """Whether a dense solve can run here at all (see the module docstring)."""
    import subprocess

    probe = "import numpy; numpy.linalg.lstsq(numpy.eye(2), numpy.ones(2), rcond=None)"
    try:
        return subprocess.run([sys.executable, "-c", probe],
                              capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@unittest.skipIf(load_reference() is None, f"PLECTA source not found at {SOURCE}")
@unittest.skipUnless(_lapack_works(), "LAPACK is broken in this interpreter")
class TestParityWithRealSolver(unittest.TestCase):
    """The same comparison with the reference's SLSQP actually running."""

    reference = load_reference()

    def test_closed_form_is_the_lowest_feasible_version_of_the_same_stack(self):
        for seed in (1, 2):
            centrelines, image = synthetic_scene(seed)
            radii = {key: 5.0 for key in centrelines}
            params = D.DepthParams()
            dense = {k: D.densify(v, params.densify_px) for k, v in centrelines.items()}
            crossings = D.identify_crossings(dense, params)
            D.score_crossings(image, dense, crossings, params, radii)
            report = D.resolve_global_order(sorted(centrelines), crossings, params)
            layers, _k = D.assign_layers(sorted(centrelines), crossings)
            mine, _status = D.solve_metric_z(sorted(centrelines), crossings, radii,
                                             layers, params,
                                             order_position=report["position"])
            theirs = self.reference.run_scene(
                image, centrelines, radii=radii, with_metric_z=True,
                params=self.reference.DepthParams(undecided_order="id_based"))
            self.assertEqual(theirs["solver_report"]["metric_z_status"], "ok",
                             "the reference solver did not converge")
            heights = {r["id"]: r["z"] for r in theirs["instances"] if r["z"] is not None}
            for key, height in heights.items():
                self.assertLessEqual(mine[key], height + 1e-6,
                                     msg=f"seed {seed} instance {key} sits higher "
                                         "than the least-squares solution")
            # same stack, same thickness: the solver only redistributes slack
            self.assertAlmostEqual(max(mine.values()), max(heights.values()), delta=1e-6)
            self.assertEqual(D.clearance_violations(crossings, mine, radii, params), [])


@unittest.skipIf(load_reference() is None, f"PLECTA source not found at {SOURCE}")
class TestCompactParity(unittest.TestCase):
    """The compact placement was ported into PLECTA; both must agree."""

    reference = load_reference()

    def test_both_implementations_place_undecided_pairs_identically(self):
        for seed in (1, 2, 3):
            centrelines, image = synthetic_scene(seed)
            radii = {key: 5.0 for key in centrelines}
            params = D.DepthParams()
            dense = {k: D.densify(v, params.densify_px) for k, v in centrelines.items()}
            crossings = D.identify_crossings(dense, params)
            D.score_crossings(image, dense, crossings, params, radii)
            D.resolve_global_order(sorted(centrelines), crossings, params)
            mine, _levels = D.compact_order(sorted(centrelines), crossings)
            theirs = self.reference.compact_order(sorted(centrelines), crossings)
            self.assertEqual(mine, theirs, f"seed {seed}")

    def test_compact_is_never_thicker_than_id_based(self):
        for seed in (1, 2, 3):
            centrelines, image = synthetic_scene(seed)
            radii = {key: 5.0 for key in centrelines}
            results = {}
            for mode in ("id_based", "compact"):
                out = self.reference.run_scene(
                    image, centrelines, radii=radii, with_metric_z=True,
                    params=self.reference.DepthParams(undecided_order=mode))
                heights = {r["id"]: r["z"] for r in out["instances"]}
                results[mode] = self.reference.film_thickness(
                    sorted(centrelines), heights, radii,
                    self.reference.DepthParams())
                # the evidence itself must be untouched by the choice
                results[mode + "_over"] = [c["over"] for c in out["crossings"]]
            self.assertLessEqual(results["compact"], results["id_based"] + 1e-9)
            self.assertEqual(results["compact_over"], results["id_based_over"])


if __name__ == "__main__":
    unittest.main()
