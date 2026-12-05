"""Cas discriminants sur des BRep synthétiques dans l’environnement FreeCAD."""

from copy import deepcopy
from math import sqrt
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from . import curves, measure
from .inputs import PLAN_SHA, ROOT, read_json
from .native import global_errors, local_points, native, require_fresh_signatures


VECTOR = native.vector
PART = native.Part
LIMITS = {"position_mm": 1e-5, "distance_mm": 1e-6, "comparison_length_mm": 1e-5,
          "comparison_angle_deg": 1.15e-5, "native_radius_comparison_mm": 1e-6}


def line(a, b):
    return PART.makeLine(VECTOR(a), VECTOR(b))


class NativeReconstruction(unittest.TestCase):
    def test_roundtrip_rotated_translated_and_exact_endpoints(self):
        rotation = native.App.Rotation(VECTOR((0, 0, 1)), 52)
        matrix = native.App.Placement(VECTOR((12, -9, 3)), rotation).toMatrix()
        original = [VECTOR((0, 0, 0)), VECTOR((1, 0, 0)), VECTOR((5, 0, 0))]
        expected = [original[0], VECTOR((3, 4, -5)), original[-1]]
        planned = [list(matrix.multVec(point)) for point in expected]
        points, errors = local_points(planned, original, matrix, 1e-8)
        self.assertEqual(points[0], original[0])
        self.assertEqual(points[-1], original[-1])
        self.assertLess(max(errors), 1e-12)
        self.assertLess((points[1] - expected[1]).Length, 1e-12)
        with self.assertRaises((ValueError, RuntimeError)):
            local_points(planned[::-1], original, matrix, 1e-8)
        changed = points[:]
        changed[1] = VECTOR((3, 4, -4.9))
        self.assertGreater(max(global_errors(changed, matrix, planned)), .09)

    def test_oriented_line_arc_match_with_subdivided_terminal(self):
        s = 5 / sqrt(2)
        arc = PART.Arc(VECTOR((0, 0, 0)), VECTOR((s, 5-s, 0)), VECTOR((5, 5, 0))).toShape()
        wire = PART.Wire([line((-8, 0, 0), (0, 0, 0)), arc, line((5, 5, 0), (5, 13, 0))])
        split = PART.Wire([line((-8, 0, 0), (-3, 0, 0)), line((-3, 0, 0), (0, 0, 0)),
                           arc, line((5, 5, 0), (5, 13, 0))])
        expected = curves.primitives(split, (-8, 0, 0), 1e-5)
        wire.reverse()
        actual = curves.primitives(wire, (-8, 0, 0), 1e-5)
        report = curves.compare(actual, expected, LIMITS, 5.)
        self.assertTrue(report["pass"])
        self.assertEqual(report["blocks"][0]["plan_count"], 2)
        displaced = deepcopy(expected)
        displaced[2]["center_mm"][2] += 0.02
        with self.assertRaises((ValueError, RuntimeError)):
            curves.compare(actual, displaced, LIMITS, 5.)
        with self.assertRaises((ValueError, RuntimeError)):
            curves.compare(actual, expected, LIMITS, 5.00001)

    def test_equal_length_polyline_shortcut_is_rejected(self):
        original = PART.Wire([line((0, 0, 0), (1, 1, 0)), line((1, 1, 0), (2, 0, 0))])
        changed = PART.Wire([line((0, 0, 0), (1, -1, 0)), line((1, -1, 0), (2, 0, 0))])
        with self.assertRaises((ValueError, RuntimeError)):
            curves.compare(curves.primitives(changed, (0, 0, 0), 1e-5),
                           curves.primitives(original, (0, 0, 0), 1e-5), LIMITS, 5.)

    def test_plan_digest_rejects_even_whitespace_changes(self):
        with TemporaryDirectory(dir=ROOT) as folder:
            path = Path(folder) / "route.json"
            path.write_bytes(b'{"schema":"v4.m1-route/1"}\n')
            with self.assertRaisesRegex(ValueError, "SHA-256 différent"):
                read_json(path, PLAN_SHA)

    def test_old_solid_rejected_even_when_axis_changed(self):
        require_fresh_signatures("axis-old", "axis-new", "solid-old", "solid-new")
        for inputs in [("axis-old", "axis-new", "solid-old", "solid-old"),
                       ("axis-old", "axis-old", "solid-old", "solid-new")]:
            with self.assertRaises((ValueError, RuntimeError)):
                require_fresh_signatures(*inputs)

    def test_collision_and_indeterminate_pair_are_discriminated(self):
        body = PART.makeBox(4, 4, 4)
        obstacle = PART.makeBox(2, 2, 2, VECTOR((3, 0, 0)))
        result = measure.pair(body, obstacle, 1e-6)
        self.assertEqual(result["clearance_mm"], 0.)
        self.assertAlmostEqual(result["intersection_volume_mm3"], 4.)
        with patch.object(measure, "pair", side_effect=ValueError("distance indéterminée")):
            coverage = measure.measure_obstacles(body, {"other": obstacle}, "target", [.1], 1e-6)
        self.assertEqual(coverage["unknown"], 1)
        self.assertIsNone(coverage["minimum_clearance_mm"])
        self.assertIn("indéterminée", coverage["measured"]["other"]["unknown"])

    def test_service_clearance_recovers_witness_missed_by_direct_extrema(self):
        body = PART.makeCylinder(1., 10.)
        axis = PART.Wire([line((0, 0, 0), (0, 0, 10))])
        proxy = PART.makeBox(1., 1., 3., VECTOR((3, 0, 3)))
        # Choisir deux vrais points dont la distance surestime le minimum,
        # comme le couple d'extrema locaux observé sur les grandes boîtes.
        upper = {"clearance_mm": sqrt(5), "intersection_volume_mm3": 0.0,
                 "points_mm": [[1., 0., 2.], [3., 0., 3.]]}
        with patch.object(measure, "pair", return_value=upper):
            certified = measure.service_clearance(body, axis, 1., proxy, 1e-6)
        self.assertAlmostEqual(certified["clearance_mm"], 2.)
        self.assertGreater(certified["raw_solid_clearance_mm"], 2.)
        self.assertLessEqual(certified["clearance_lower_mm"], 2.)

    def test_nested_service_consistency_rejects_nonmonotone_distance(self):
        def result(travel, gap):
            return {"service_travel_mm": travel,
                    "service_volumes": {"fixture": {"clearance_mm": gap, "intersection_volume_mm3": 0.}}}
        scenarios = {"narrow": result(5, 2.), "wide": result(7, 2.1)}
        self.assertFalse(measure.verify_service_monotonicity(scenarios, 1e-6, 1e-9))
        scenarios["wide"] = result(7, 1.99)
        self.assertTrue(measure.verify_service_monotonicity(scenarios, 1e-6, 1e-9))


if __name__ == "__main__":
    unittest.main()
