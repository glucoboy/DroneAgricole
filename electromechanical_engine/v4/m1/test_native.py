"""Cas analytiques de distance continue dans le Python FreeCAD."""

import math
from pathlib import Path
from time import perf_counter
import unittest
from unittest.mock import patch

from . import native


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


if __name__ == "__main__":
    unittest.main()
