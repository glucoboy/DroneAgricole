"""Cas analytiques de distance continue dans le Python FreeCAD."""

import math
from pathlib import Path
from time import perf_counter
import unittest
from unittest.mock import patch

from . import native
from .fillets import evaluate, sweep_bounds_mm, tangent


Part = native.native.Part
Vector = native.native.vector
TOL = 1e-6


def box(origin, size):
    return Part.makeBox(*size, Vector(origin))


def query(kind, a, b=None, middle=None, ident="q"):
    row = {"id": ident, "kind": kind, "a_mm": list(a)}
    if b is not None:
        row["b_mm"] = list(b)
    if middle is not None:
        row["mid_mm"] = list(middle)
    return row


def obstacles(*shapes):
    return [solid for index, shape in enumerate(shapes)
            for solid in native.probe.partition(f"fixture/{index}", shape)]


class NativeDistances(unittest.TestCase):
    def measure(self, spec, *shapes, excluded=()):
        curve, endpoints = native.make_primitive(spec, TOL)
        return native.clearance(curve, endpoints, native.brep_bounds(curve), obstacles(*shapes), excluded, TOL,
                                perf_counter())

    def test_inside_and_nested_cavity(self):
        body = box((0, 0, 0), (20, 20, 20)).cut(box((5, 5, 5), (10, 10, 10)))
        self.assertEqual(len(body.Shells), 2)
        inside = self.measure(query("segment", (1, 7, 7), (2, 7, 7)), body)
        self.assertTrue(inside["inside"])
        self.assertEqual(inside["set_mm"], 0)
        cavity = self.measure(query("segment", (6, 7, 7), (7, 7, 7)), body)
        self.assertFalse(cavity["inside"])
        self.assertLessEqual(cavity["lower_mm"], 1)
        self.assertGreaterEqual(cavity["upper_mm"], 1)
        self.assertAlmostEqual(cavity["set_mm"], 1)

    def test_thin_diagonal_intersection(self):
        plate = box((4.995, 0, 0), (.01, 10, 10))
        segment = query("segment", (2, 0, 0), (8, 10, 10))
        result = self.measure(segment, plate)
        self.assertFalse(result["inside"])
        self.assertLessEqual(result["upper_mm"], 2 * TOL)
        self.assertAlmostEqual(result["critical_mm"][0], 5, delta=.01)

    def test_arc_hit_with_free_chord(self):
        middle = (5 / math.sqrt(2), 5 / math.sqrt(2), 0)
        shape = box((3.43, 3.43, -.1), (.2, .2, .2))
        chord = self.measure(query("segment", (5, 0, 0), (0, 5, 0)), shape)
        arc = self.measure(query("arc", (5, 0, 0), (0, 5, 0), middle), shape)
        self.assertGreater(chord["lower_mm"], 1.3)
        self.assertLessEqual(arc["upper_mm"], 2 * TOL)
        self.assertAlmostEqual(math.hypot(*arc["critical_mm"][:2]), 5)

    def test_compound_gap_and_excluded_lower_bound(self):
        left = box((0, 0, 0), (2, 4, 4))
        right = box((8, 0, 0), (2, 4, 4))
        body = Part.makeCompound([left, right])
        segment = query("segment", (5, 1, 1), (5, 3, 3))
        result = self.measure(segment, body, excluded=[[[5.5, 1, 1], [6.5, 1.5, 2]]])
        self.assertAlmostEqual(result["set_mm"], 3)
        self.assertGreaterEqual(result["upper_mm"], 3)
        self.assertAlmostEqual(result["excluded_aabb_lower_bound_mm"], .5, delta=2 * TOL)
        self.assertAlmostEqual(result["lower_mm"], .5, delta=2 * TOL)

    def test_query_errors_do_not_become_free(self):
        solids = obstacles(box((0, 0, 0), (1, 1, 1)))
        specs = [query("segment", (3, 3, 3), (3, 3, 3), ident="degenerate"),
                 query("point", (2, 0, 0), ident="using_measurement")]
        failed, recovered = native.measure(specs, solids, (), {"nominal": {"service": solids}}, TOL, perf_counter())
        self.assertEqual(failed["state"], "UNKNOWN")
        self.assertNotIn("solid_lower_mm", failed)
        self.assertEqual(recovered["id"], "using_measurement")
        self.assertAlmostEqual(recovered["solid_lower_mm"], 1 - TOL)
        self.assertAlmostEqual(recovered["service"]["nominal"]["service"]["lower_mm"], 1 - TOL)


class Freeze(unittest.TestCase):
    def parse(self, specs, hashes=None):
        identity = dict(problem="problem", archive="archive", extract="extract", root="root")
        freeze = {"schema": native.QUERY_SCHEMA, "frame": "assembly_root", "length_unit": "mm",
                  "inputs_sha256": identity if hashes is None else hashes, "queries": specs}
        digest = "f" * 64
        with patch.object(native, "read_hashed_json", return_value=(freeze, "verified")) as checked:
            result = native.parse_freeze(Path("synthetic-query.json"), digest, identity,
                                         ((0, 0, 0), (10, 10, 10)))
        checked.assert_called_once_with(Path("synthetic-query.json"), digest)
        return result

    def test_preserves_request_order_and_identity(self):
        specs = [query("arc", (1, 1, 1), (3, 3, 1), (4, 2, 1)), query("point", (1, 1, 1), ident="p")]
        self.assertEqual(self.parse(specs), (specs, "verified"))
        with self.assertRaises(ValueError):
            self.parse(specs, {"problem": "foreign-contract"})

    def test_rejects_duplicate_out_of_domain_and_excess_queries(self):
        point = query("point", (1, 1, 1))
        for specs in ([point, point], [query("point", (-1, 0, 0))], [query("point", (True, 1, 1))],
                      [query("point", (1, 1, 1), ident=str(i)) for i in range(65)]):
            with self.subTest(specs=len(specs)), self.assertRaises(ValueError):
                self.parse(specs)


class SweptEnvelope(unittest.TestCase):
    def check_native_envelope(self, spec, primitive, expected_axis_z, expected_solid_z):
        curve, _ = native.make_primitive(spec, TOL)
        start = Vector(evaluate(primitive, 0))
        profile = Part.Wire([Part.makeCircle(1.2, start, Vector(tangent(primitive, 0)))])
        swept = Part.Wire([curve]).makePipeShell([profile], True, False, 2)
        self.assertTrue(swept.isValid() and len(swept.Solids) == 1)
        self.assertAlmostEqual(sweep_bounds_mm(primitive, 0)[1][2], expected_axis_z, places=8)
        self.assertAlmostEqual(sweep_bounds_mm(primitive, 1.2)[1][2], expected_solid_z, places=8)
        self.assertAlmostEqual(curve.optimalBoundingBox(False, False).ZMax, expected_axis_z, places=6)
        self.assertAlmostEqual(swept.optimalBoundingBox(False, False).ZMax, expected_solid_z, places=6)

    def test_oblique_segment_includes_flat_faces(self):
        spec = query("segment", (0, 0, 0), (3, 0, 4))
        self.check_native_envelope(spec, {**spec, "length_mm": 5.}, 4., 4.72)

    def test_tilted_arc_has_interior_altitude_extremum(self):
        sweep = 2 * math.pi / 3
        axis = [0., -math.sqrt(.5), math.sqrt(.5)]
        primitive = {"kind": "arc", "a_mm": [5., 0., 0.], "b_mm": [0., 0., 0.],
                     "center_mm": [0., 0., 0.], "u_mm": [5., 0., 0.], "axis": axis,
                     "radius_mm": 5., "sweep_rad": sweep, "length_mm": 5. * sweep}
        primitive["b_mm"] = evaluate(primitive, 1).tolist()
        spec = query("arc", primitive["a_mm"], primitive["b_mm"], evaluate(primitive, .5))
        self.check_native_envelope(spec, primitive, 5. / math.sqrt(2), 5. / math.sqrt(2) + 1.2)


if __name__ == "__main__":
    unittest.main()
