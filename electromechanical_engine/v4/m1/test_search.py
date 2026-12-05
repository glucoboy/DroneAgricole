"""Cas discriminants de recherche et de réconciliation locale."""

from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import unittest

import numpy as np

from ..m0.geometry import State
from ..m0.inputs import sha256
from ..m0.run import write_json
from ..m0.test_geometry import geometry, mesh
from .proofs import Proofs, interval, query_key
from .search import STEPS, astar, voxel_links


class Routing(unittest.TestCase):
    def test_astar_dijkstra_same_cost_and_late_refusal(self):
        points = np.array([[0, 0, 0], [4, 0, 0], [0, 2, 0], [5, 2, 0], [8, 0, 0]])
        graph = ((1, 2), (4,), (3,), (4,), ())
        veto = set()

        def edges(node):
            return ((j, np.linalg.norm(points[node] - points[j])) for j in graph[node] if (node, j) not in veto)

        h = np.linalg.norm(points - points[4], axis=1)
        first = astar(5, 0, 4, edges, h, max_expansions=20, deadline=perf_counter() + 1)
        self.assertEqual(first.path, [0, 1, 4])
        space = geometry([mesh([2., -.5, -.5], [.1, 1., 1.])])
        sid = space.problem.scenarios[0].id
        self.assertEqual(space.segment_query(points[0], points[1], sid).state, State.BLOCKED)
        veto.add((0, 1))
        second = astar(5, 0, 4, edges, h, max_expansions=20, deadline=perf_counter() + 1)
        oracle = astar(5, 0, 4, edges, h * 0, max_expansions=20, deadline=perf_counter() + 1)
        self.assertEqual(second.path, [0, 2, 3, 4])
        self.assertEqual(second.cost, oracle.cost)
        self.assertTrue(all(space.segment_query(points[i], points[j], sid).state == State.FREE
                            for i, j in zip(second.path, second.path[1:])))

    def test_corner_and_limits(self):
        allowed = np.ones((3, 3, 3), dtype=bool)
        flag = 1 << STEPS.index((1, 1, 0))
        self.assertTrue(voxel_links(allowed)[0, 0, 0] & flag)
        allowed[1, 0, 0] = False
        self.assertFalse(voxel_links(allowed)[0, 0, 0] & flag)
        self.assertFalse(voxel_links(allowed)[-1, 0, 0] & flag)
        def run(budget):
            return astar(2, 0, 1, lambda _: (), np.zeros(2), max_expansions=budget, deadline=perf_counter() + 1)
        self.assertEqual(run(1).stop, "no_discrete_path")
        self.assertEqual(run(0).stop, "budget")

    def test_intervals(self):
        self.assertEqual(interval(1.3, 1.5, 1.3), "FREE")
        self.assertEqual(interval(.6, 1.1, 1.3), "BLOCKED")
        self.assertEqual(interval(1.1, 1.5, 1.3), "UNKNOWN")


class Cache(unittest.TestCase):
    def test_two_receipts_confined_to_scene_and_primitive(self):
        problem = geometry([mesh([2., -.5, -.5], [.1, 1., 1.])]).problem
        identity = {key: "1" * 64 for key in ("problem", "extract", "archive", "root")}
        authority = "2" * 64
        proofs = Proofs(identity, problem, authority)

        def write_batch(folder, a, lower, upper, signature):
            folder.mkdir()
            spec = {"kind": "point", "a_mm": a}
            spec["id"] = query_key(spec)
            frozen = folder / "native-queries.json"
            write_json(frozen, {"schema": "v4.m1-native-queries/1", "frame": "assembly_root", "length_unit": "mm",
                                "inputs_sha256": signature, "queries": [spec]})
            receipt = folder / "native-results.json"
            write_json(receipt, {"schema": "v4.m1-native-results/1", "inputs_sha256": signature,
                                 "frame": "assembly_root", "length_unit": "mm", "query_sha256": sha256(frozen),
                                 "matrix_convention": "row-major_4x4_column_vector", "authority_sha256": authority,
                                 "distance_model": "continuous_axis_to_union_of_brep_solids",
                                 "error_allowance_mm": problem.distance_tolerance_mm, "finalized": True,
                                 "inventory": {"reference_mapping_verified": True},
                                 "measurements": [{"id": spec["id"], "solid_lower_mm": lower, "solid_upper_mm": upper,
                                                   "solid_occurrence": "obstacle", "critical_mm": a,
                                                   "service": {s.id: {} for s in problem.scenarios}}]})
            return spec["id"], (frozen, sha256(frozen), receipt, sha256(receipt))

        with TemporaryDirectory() as temp:
            root = Path(temp)
            first, args = write_batch(root / "1", [0, 0, 0], 2., 2.01, identity)
            proofs.add(*args)
            second, args = write_batch(root / "2", [10, 0, 0], 0., .01, identity)
            proofs.add(*args)
            self.assertEqual(set(proofs.measurements), {first, second})
            self.assertEqual(len(proofs.lots), 2)
            m = proofs.measurements[first]
            np.testing.assert_array_equal(m.solid_at(np.array([[0., .25, 0.], [10., 0., 0.]])), [1.75, 0.])
            self.assertEqual(interval(m.observation["solid_lower_mm"], m.observation["solid_upper_mm"], 1.3), "FREE")
            m = proofs.measurements[second]
            self.assertEqual(interval(m.observation["solid_lower_mm"], m.observation["solid_upper_mm"], 1.3), "BLOCKED")
            with self.assertRaises(ValueError):
                proofs.add(*args)
            _, bad = write_batch(root / "3", [5, 0, 0], 2., 2., {**identity, "problem": "3" * 64})
            with self.assertRaises(ValueError):
                proofs.add(*bad)


if __name__ == "__main__":
    unittest.main()
