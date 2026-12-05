import math
import unittest

import numpy as np

from electromechanical_engine.v4.m0.inputs import Port, Problem
from electromechanical_engine.v4.m1.fillets import (FilletError, domain_clearance_mm, evaluate,
                                                    fillet, self_clearance, sweep_bounds_mm, tangent)


def fixture(points, *, departure=(1, 0, 0), arrival=(-1, 0, 0), domain=None):
    domain = [[-100, -100, -100], [100, 100, 100]] if domain is None else domain
    ports = (Port("departure", np.array(points[0], dtype=float), np.array(departure), 3.),
             Port("arrival", np.array(points[-1], dtype=float), np.array(arrival), 2.))
    return Problem("test", "", "", np.array(domain), 1.2, 5., ports, (), ())


class FilletTests(unittest.TestCase):
    def test_exact_oriented_ports_tangencies_and_length(self):
        points = [[0, 0, 0], [12, 0, 0], [12, 12, 0], [25, 12, 0]]
        problem = fixture(points)
        route = fillet(points, problem)
        self.assertEqual(route[0]["kind"], "terminal")
        self.assertEqual(route[-1]["kind"], "terminal")
        self.assertEqual(route[0]["a_mm"], points[0])
        self.assertEqual(route[-1]["b_mm"], points[-1])
        self.assertEqual((route[0]["length_mm"], route[-1]["length_mm"]), (3., 2.))
        self.assertEqual(tangent(route[0], 0).tolist(), [1., 0., 0.])
        self.assertEqual(tangent(route[-1], 1).tolist(), [1., 0., 0.])
        arcs = [p for p in route if p["kind"] == "arc"]
        self.assertEqual(len(arcs), 2)
        np.testing.assert_allclose(evaluate(arcs[0], [0, 1]), [[7, 0, 0], [12, 5, 0]], atol=1e-12)
        self.assertEqual([p["radius_mm"] for p in arcs], [5., 5.])
        for before, after in zip(route, route[1:]):
            np.testing.assert_allclose(evaluate(before, 1), evaluate(after, 0), atol=1e-12)
            np.testing.assert_allclose(tangent(before, 1), tangent(after, 0), atol=1e-12)
        self.assertAlmostEqual(sum(p["length_mm"] for p in route), 37 - 20 + 5 * math.pi)
        self.assertGreater(domain_clearance_mm(route, problem), 0)
        self.assertEqual(self_clearance(route, problem)["state"], "FREE")

    def test_arc_can_start_on_the_inner_terminal_face(self):
        points = [[0, 0, 0], [8, 0, 0], [8, 10, 0]]
        problem = fixture(points, arrival=(0, -1, 0))
        route = fillet(points, problem)
        self.assertEqual(route[1]["kind"], "arc")
        np.testing.assert_allclose(route[1]["a_mm"], route[0]["b_mm"], atol=1e-12)

    def test_rejects_bad_axis_and_short_terminal_and_shared_retractions(self):
        objectives = [
            ([[0, 0, 0], [0, 9, 0], [15, 9, 0]], "tangente_terminal", 0),
            ([[0, 0, 0], [6, 0, 0], [6, 12, 0], [25, 12, 0]], "retraits_incompatibles", 0),
            ([[0, 0, 0], [12, 0, 0], [12, 9, 0], [25, 9, 0]], "retraits_incompatibles", 1),
            ([[0, 0, 0], [12, 0, 0], [6, 0, 0], [25, 0, 0]], "demi_tour_degenere", 1),
        ]
        for points, code, index in objectives:
            with self.subTest(code=code, index=index), self.assertRaises(FilletError) as failure:
                fillet(points, fixture(points))
            self.assertEqual((failure.exception.code, failure.exception.index), (code, index))

    def test_straight_terminal_planes_do_not_inflate_axial_extent(self):
        points = [[0, 0, 0], [10, 0, 0]]
        problem = fixture(points, domain=[[-0.1, -2, -2], [10.1, 2, 2]])
        route = fillet(points, problem)
        self.assertAlmostEqual(domain_clearance_mm(route, problem), 0.1 - problem.position_tolerance_mm)
        self.assertEqual(self_clearance(route, problem)["state"], "FREE")

    def test_domain_proof_includes_arc_beyond_its_chord(self):
        points = [[5, 0, 0], [-5, 0, 0]]
        problem = fixture(points, domain=[[-9, -9, -9], [9, 4, 9]])
        segment = {"kind": "segment", "a_mm": points[0], "b_mm": points[-1], "length_mm": 10.}
        arc = {**segment, "kind": "arc", "center_mm": [0., 0., 0.], "u_mm": [5., 0., 0.],
               "axis": [0., 0., 1.], "sweep_rad": math.pi, "radius_mm": 5.,
               "length_mm": 5 * math.pi}
        self.assertGreater(domain_clearance_mm([segment], problem), 0)
        self.assertLess(domain_clearance_mm([arc], problem), 0)
        np.testing.assert_allclose(sweep_bounds_mm(arc, 1.2), [[-6.2, 0., -1.2], [6.2, 6.2, 1.2]],
                                   atol=1e-12)

    def test_self_interference_is_not_certified_and_budget_is_explicit(self):
        points = [[-10, 0, 0], [20, 0, 0], [20, 15, 0], [0, 15, 0], [0, -15, 0]]
        problem = fixture(points, arrival=(0, 1, 0))
        route = fillet(points, problem)
        proof = self_clearance(route, problem)
        self.assertEqual(proof["state"], "UNKNOWN")
        self.assertEqual(proof["non_local_axis_lower_bound_mm"], 0)
        self.assertIsNotNone(proof["critical_primitive_indices"])
        exhausted = self_clearance(route, problem, max_intervals=2)
        self.assertEqual(exhausted["method"], "budget_intervalles")


if __name__ == "__main__":
    unittest.main()
