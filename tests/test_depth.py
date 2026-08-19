"""Known-solution tests for the depth physics.

    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import math
import unittest

import numpy as np

from plecta_app import depth as D


def crossing(i, j, p_over, x=0.0, y=0.0, band=0.15):
    c = D.Crossing(i=i, j=j, x=x, y=y)
    c.p_over = p_over
    D.apply_abstention([c], band)
    return c


class TestCrossingIdentification(unittest.TestCase):
    def test_single_x_crossing(self):
        dense = {1: D.densify(np.array([[0.0, 50.0], [100.0, 50.0]])),
                 2: D.densify(np.array([[50.0, 0.0], [50.0, 100.0]]))}
        found = D.identify_crossings(dense, D.DepthParams())
        self.assertEqual(len(found), 1)
        self.assertAlmostEqual(found[0].x, 50.0, delta=1.5)
        self.assertAlmostEqual(found[0].y, 50.0, delta=1.5)

    def test_parallel_lines_never_cross(self):
        dense = {1: D.densify(np.array([[0.0, 40.0], [100.0, 40.0]])),
                 2: D.densify(np.array([[0.0, 46.0], [100.0, 46.0]]))}
        self.assertEqual(D.identify_crossings(dense, D.DepthParams()), [])

    def test_shallow_crossing_merges_to_one(self):
        # a 3-degree crossing yields many segment hits along one contact
        dense = {1: D.densify(np.array([[0.0, 50.0], [200.0, 50.0]])),
                 2: D.densify(np.array([[0.0, 45.0], [200.0, 55.0]]))}
        found = D.identify_crossings(dense, D.DepthParams(merge_px=8.0))
        self.assertEqual(len(found), 1)

    def test_grazing_pair_is_a_contact_not_a_crossing(self):
        dense = {1: D.densify(np.array([[0.0, 40.0], [100.0, 40.0]])),
                 2: D.densify(np.array([[0.0, 46.0], [100.0, 46.0]]))}
        params = D.DepthParams()
        radii = {1: 5.0, 2: 5.0}
        self.assertEqual(D.identify_crossings(dense, params), [])
        contacts = D.identify_contacts(dense, radii, params)
        self.assertEqual([(c.i, c.j) for c in contacts], [(1, 2)])
        self.assertTrue(contacts[0].abstain)

    def test_contacts_exclude_pairs_that_already_cross(self):
        dense = {1: D.densify(np.array([[0.0, 50.0], [100.0, 50.0]])),
                 2: D.densify(np.array([[50.0, 0.0], [50.0, 100.0]]))}
        params = D.DepthParams()
        exclude = {(1, 2)}
        self.assertEqual(D.identify_contacts(dense, {1: 5.0, 2: 5.0}, params, exclude), [])


class TestGlobalOrder(unittest.TestCase):
    def test_consistent_chain_is_kept(self):
        cs = [crossing(1, 2, 0.9), crossing(2, 3, 0.9)]
        report = D.resolve_global_order([1, 2, 3], cs, D.DepthParams())
        self.assertEqual(report["n_precedence_cycles_raw"], 0)
        self.assertEqual(report["n_relations_flipped"], 0)
        self.assertEqual([c.over for c in cs], [1, 2])

    def test_cycle_flips_the_weakest_relation(self):
        # A>B (.9), B>C (.9), C>A (.7) cannot hold with one z per rod
        cs = [crossing(1, 2, 0.9), crossing(2, 3, 0.9), crossing(3, 1, 0.7)]
        report = D.resolve_global_order([1, 2, 3], cs, D.DepthParams())
        self.assertEqual(report["n_precedence_cycles_raw"], 1)
        self.assertEqual(report["n_relations_flipped"], 1)
        flipped = [c for c in cs if c.flipped]
        self.assertEqual((flipped[0].i, flipped[0].j), (3, 1))
        self.assertEqual(flipped[0].over, 1)        # corrected
        self.assertEqual(flipped[0].raw_over, 3)    # raw kept for inspection

    def test_exact_and_greedy_agree(self):
        w = {}
        for u, v, p in [(1, 2, 0.9), (2, 3, 0.8), (1, 3, 0.7), (3, 4, 0.95)]:
            w[(u, v)] = abs(math.log(p / (1 - p)))
        self.assertEqual(D._exact_order([1, 2, 3, 4], w)[::-1], [1, 2, 3, 4])
        self.assertEqual(D._greedy_order([1, 2, 3, 4], w), [1, 2, 3, 4])

    def test_abstained_crossings_do_not_order(self):
        cs = [crossing(1, 2, 0.52)]
        report = D.resolve_global_order([1, 2], cs, D.DepthParams())
        self.assertTrue(cs[0].abstain)
        self.assertEqual(cs[0].over, -1)
        self.assertEqual(report["n_relations_flipped"], 0)

    def test_every_instance_gets_a_position(self):
        cs = [crossing(1, 2, 0.9)]
        report = D.resolve_global_order([1, 2, 3], cs, D.DepthParams())
        self.assertEqual(sorted(report["position"]), [1, 2, 3])


class TestLayers(unittest.TestCase):
    def test_k_is_the_longest_path_not_the_instance_count(self):
        cs = [crossing(1, 2, 0.9), crossing(3, 4, 0.9)]
        D.resolve_global_order([1, 2, 3, 4], cs, D.DepthParams())
        layers, k = D.assign_layers([1, 2, 3, 4], cs)
        self.assertEqual(k, 2)                      # two independent pairs
        self.assertEqual(layers[2], 0)
        self.assertEqual(layers[1], 1)

    def test_chain_of_three_needs_three_layers(self):
        cs = [crossing(1, 2, 0.9), crossing(2, 3, 0.9)]
        D.resolve_global_order([1, 2, 3], cs, D.DepthParams())
        _layers, k = D.assign_layers([1, 2, 3], cs)
        self.assertEqual(k, 3)

    def test_deep_chain_does_not_recurse(self):
        ids = list(range(1, 400))
        cs = [crossing(a, a + 1, 0.9) for a in ids[:-1]]
        D.resolve_global_order(ids, cs, D.DepthParams())
        _layers, k = D.assign_layers(ids, cs)
        self.assertEqual(k, len(ids))


class TestCompactOrder(unittest.TestCase):
    """Placing the pairs the evidence could not decide."""

    def test_non_conflicting_instances_share_a_level(self):
        # 1x2 and 3x4 conflict; nothing else does, so two levels suffice
        cs = [crossing(1, 2, 0.5), crossing(3, 4, 0.5)]       # both abstain
        _position, level = D.compact_order([1, 2, 3, 4], cs)
        self.assertEqual(max(level.values()) + 1, 2)
        self.assertNotEqual(level[1], level[2])
        self.assertNotEqual(level[3], level[4])

    def test_it_beats_id_rank_where_id_rank_is_wasteful(self):
        # a "star": rod 1 crosses everything, the leaves cross nothing.
        # id rank stacks all five; two levels are enough.
        ids = [1, 2, 3, 4, 5]
        cs = [crossing(1, other, 0.5) for other in (2, 3, 4, 5)]
        _position, level = D.compact_order(ids, cs)
        # id rank would need five levels; two are enough, and which end the
        # hub lands on is the colourer's business, not the test's
        self.assertEqual(max(level.values()) + 1, 2)
        self.assertEqual(len({level[n] for n in (2, 3, 4, 5)}), 1)
        self.assertNotEqual(level[1], level[2])

    def test_decided_relations_are_still_obeyed(self):
        cs = [crossing(1, 2, 0.95), crossing(2, 3, 0.95), crossing(1, 3, 0.5)]
        D.resolve_global_order([1, 2, 3], cs, D.DepthParams())
        position, level = D.compact_order([1, 2, 3], cs)
        for c in cs:
            if c.over < 0:
                continue
            lower = c.j if c.over == c.i else c.i
            self.assertGreater(level[c.over], level[lower])
            self.assertLess(position[c.over], position[lower])   # nearer the top

    def test_every_conflicting_pair_still_separates(self):
        ids = list(range(1, 12))
        cs = [crossing(a, b, 0.5) for a in ids for b in ids if a < b and (a + b) % 3]
        _position, level = D.compact_order(ids, cs)
        for c in cs:
            self.assertNotEqual(level[c.i], level[c.j])

    def test_it_is_deterministic(self):
        ids = list(range(1, 20))
        cs = [crossing(a, b, 0.5) for a in ids for b in ids if a < b and (a * b) % 5 == 0]
        first = D.compact_order(ids, cs)
        for _repeat in range(3):
            self.assertEqual(D.compact_order(ids, cs), first)


class TestMetricZ(unittest.TestCase):
    params = D.DepthParams()

    def test_compact_stack_touches_exactly(self):
        cs = [crossing(1, 2, 0.9)]
        D.resolve_global_order([1, 2], cs, self.params)
        layers, _k = D.assign_layers([1, 2], cs)
        radii = {1: 3.0, 2: 4.0}
        z, status = D.solve_metric_z([1, 2], cs, radii, layers, self.params)
        self.assertEqual(status, "compact_stack_closed_form")
        self.assertAlmostEqual(z[1] - z[2], 7.0, places=9)

    def test_gap_is_added_to_contact(self):
        params = D.DepthParams(z_gap_px=2.5)
        cs = [crossing(1, 2, 0.9)]
        D.resolve_global_order([1, 2], cs, params)
        layers, _k = D.assign_layers([1, 2], cs)
        z, _status = D.solve_metric_z([1, 2], cs, {1: 3.0, 2: 4.0}, layers, params)
        self.assertAlmostEqual(z[1] - z[2], 9.5, places=9)

    def test_abstained_crossing_still_clears(self):
        cs = [crossing(1, 2, 0.5)]                  # abstained
        report = D.resolve_global_order([1, 2], cs, self.params)
        layers, _k = D.assign_layers([1, 2], cs)
        radii = {1: 3.0, 2: 3.0}
        z, _status = D.solve_metric_z([1, 2], cs, radii, layers, self.params,
                                      order_position=report["position"])
        self.assertAlmostEqual(abs(z[1] - z[2]), 6.0, places=9)
        self.assertEqual(D.clearance_violations(cs, z, radii, self.params), [])

    def test_no_constraint_leaves_everything_coplanar(self):
        z, status = D.solve_metric_z([1, 2], [], {1: 3.0, 2: 3.0}, {1: 0, 2: 0},
                                     self.params)
        self.assertEqual(status, "no_edges")
        self.assertEqual(set(z.values()), {0.0})

    def test_stacked_triple_is_feasible_and_tight(self):
        cs = [crossing(1, 2, 0.9), crossing(2, 3, 0.8), crossing(1, 3, 0.7)]
        report = D.resolve_global_order([1, 2, 3], cs, self.params)
        layers, _k = D.assign_layers([1, 2, 3], cs)
        radii = {1: 2.0, 2: 3.0, 3: 4.0}
        z, _status = D.solve_metric_z([1, 2, 3], cs, radii, layers, self.params,
                                      order_position=report["position"])
        self.assertEqual(D.clearance_violations(cs, z, radii, self.params), [])
        self.assertAlmostEqual(z[1] - z[2], 5.0, places=9)   # touching
        self.assertAlmostEqual(z[2] - z[3], 7.0, places=9)   # touching

    def test_violations_are_reported_when_a_pair_is_unconstrained(self):
        # two rods at the same height with nothing forcing them apart
        radii = {1: 3.0, 2: 3.0}
        graze = D.Crossing(i=1, j=2, x=0.0, y=0.0)
        self.assertEqual(len(D.clearance_violations([graze], {1: 0.0, 2: 0.0},
                                                    radii, self.params)), 1)


class TestDeterminism(unittest.TestCase):
    def test_same_input_same_output(self):
        rng = np.random.default_rng(7)
        dense = {}
        for key in range(1, 25):
            start = rng.uniform(0, 200, size=2)
            angle = rng.uniform(0, math.pi)
            end = start + 180.0 * np.array([math.cos(angle), math.sin(angle)])
            dense[key] = D.densify(np.stack([start, end]))
        params = D.DepthParams()
        radii = {key: 4.0 for key in dense}

        def once():
            cs = D.identify_crossings(dense, params)
            for index, c in enumerate(cs):          # deterministic pseudo-evidence
                c.p_over = 0.5 + 0.4 * math.sin(index)
            D.apply_abstention(cs, params.abstain_band)
            report = D.resolve_global_order(sorted(dense), cs, params)
            layers, k = D.assign_layers(sorted(dense), cs)
            z, _s = D.solve_metric_z(sorted(dense), cs, radii, layers, params,
                                     order_position=report["position"])
            return [(c.i, c.j, round(c.x, 6), c.over) for c in cs], k, z

        first = once()
        for _repeat in range(3):
            self.assertEqual(once(), first)


if __name__ == "__main__":
    unittest.main()
