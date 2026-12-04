"""Cas analytiques et contre-exemples pour le contrat de requêtes M0."""

from dataclasses import replace
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from electromechanical_engine.v4.p0_b.geometry_smoke import box

from .geometry import Geometry, State
from .grid import build_grid
from .inputs import Mesh, Port, Problem, Scenario, Scene, ServiceBox, load_problem, load_scene, read_json, sha256


ROOT = Path(__file__).resolve().parents[3]
CASE = ROOT / "docs/verification/v4/p0-c-bis/case-a.json"


def mesh(low, size, name="box", *, open_mesh=False, matrix=None):
    native = box(low, size)
    faces = np.asarray(native.triangles)
    frame = np.eye(4) if matrix is None else matrix
    return Mesh(name, f"root.FCStd#{name}", f"definition.FCStd#{name}", "0" * 64, frame,
                np.asarray(native.vertices), faces[2:] if open_mesh else faces)


def problem(*, radius=0.25, boxes=()):
    return Problem("analytic", "0" * 64, "root.FCStd#cable", np.array([[-10] * 3, [10] * 3]),
                   radius, 5, (Port("a", np.array([-4., 1, 0]), np.array([1., 0, 0]), 2),
                               Port("b", np.array([4., 1, 0]), np.array([-1., 0, 0]), 1)),
                   boxes, (Scenario("nominal", 0.1, 1, 0.25), Scenario("large", 0.3, 3, 0.5)))


def geometry(meshes, definition=None):
    return Geometry(problem() if definition is None else definition, Scene(0.01, tuple(meshes)),
                    mesh_review_band_mm=0, threads=1)


class Queries(unittest.TestCase):
    def test_thin_obstacle_between_free_endpoints_and_grazing_capsule(self):
        space = geometry([mesh((-.05, -1, -1), (.1, 2, 2))])
        a = [-2, 0, 0]
        b = [2, 0, 0]
        self.assertEqual(space.point_query(a, "nominal").state, State.FREE)
        self.assertEqual(space.point_query(b, "nominal").state, State.FREE)
        self.assertEqual(space.segment_query(a, b, "nominal").state, State.BLOCKED)
        self.assertEqual(space.segment_query([-2, 1.24, 0], [2, 1.24, 0], "nominal").state, State.BLOCKED)
        self.assertEqual(space.segment_query([-2, 1.35, 0], [2, 1.35, 0], "nominal").state, State.UNKNOWN)
        self.assertEqual(space.segment_query([-2, 1.45, 0], [2, 1.45, 0], "nominal").state, State.FREE)
        self.assertEqual(space.segment_query([-2, 1.45, 0], [2, 1.45, 0], "large").state, State.BLOCKED)

    def test_union_is_occupancy_or_and_exterior_surface_distance_is_retained(self):
        space = geometry([mesh((-2, -2, -2), (3, 4, 4), "left"), mesh((-1, -2, -2), (3, 4, 4), "right")])
        result = space.point_query([0, 0, 0], "nominal")
        self.assertTrue(result.inside_closed)
        self.assertEqual(result.state, State.BLOCKED)
        self.assertEqual(result.solid_mesh_set_mm, 0)
        self.assertAlmostEqual(result.solid_surface_mm, 1)

    def test_compound_overlapping_shells_are_separate_components(self):
        left = mesh((-2, -2, -2), (3, 4, 4), "left")
        right = mesh((-1, -1, -1), (3, 4, 4), "right")
        compound = replace(left, vertices=np.concatenate((left.vertices, right.vertices)),
                           triangles=np.concatenate((left.triangles, right.triangles + len(left.vertices))))
        space = geometry([compound])
        self.assertEqual(len(space.components), 2)
        self.assertEqual(space.point_query([0, 0, 0], "nominal").state, State.BLOCKED)

    def test_nested_shells_in_one_occurrence_may_bound_a_cavity(self):
        outer = mesh((-4, -4, -4), (8, 8, 8), "outer")
        inner = mesh((-2, -2, -2), (4, 4, 4), "inner")
        shell = replace(outer, vertices=np.concatenate((outer.vertices, inner.vertices)),
                        triangles=np.concatenate((outer.triangles, inner.triangles[:, ::-1] + len(outer.vertices))))
        space = geometry([shell])
        center = space.point_query([0, 0, 0], "nominal")
        self.assertEqual(center.state, State.UNKNOWN)
        self.assertFalse(center.inside_closed)
        self.assertAlmostEqual(center.solid_surface_mm, 2)

    def test_flattened_closed_shell_stays_unknown(self):
        closed = replace(mesh((-2, -2, -2), (4, 4, 4)),
                         vertices=np.array([[4., 0, 0], [0, 4, 0], [0, 0, 4], [1, 1, 2]]),
                         triangles=np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]]))
        space = geometry([closed])
        self.assertEqual(space.components[0].topology, "zero_or_unresolved_volume")
        self.assertEqual(space.point_query([3, 3, 3], "nominal").state, State.UNKNOWN)

    def test_open_mesh_preserves_proxy_and_surface(self):
        space = geometry([mesh((-2, -2, -2), (4, 4, 4), open_mesh=True)])
        p = space.point_query([0, 0, 0], "nominal")
        self.assertEqual(p.state, State.UNKNOWN)
        self.assertIn("unresolved_mesh_interior", p.causes)
        self.assertFalse(p.inside_closed)
        self.assertAlmostEqual(p.solid_surface_mm, 2)
        self.assertEqual(space.point_query([2.1, 0, 0], "nominal").state, State.BLOCKED)
        self.assertEqual(space.point_query([2.5, 0, 0], "nominal").state, State.FREE)

    def test_domain_eroded_by_radius_and_terminals_oriented(self):
        p = problem(radius=0.5)
        space = geometry([mesh((-4, -4, -4), (1, 1, 1))], p)
        self.assertIn("domain", space.point_query([9.75, 0, 0], "nominal").causes)
        self.assertEqual(space.point_query([9.75, 0, 0], "nominal").state, State.BLOCKED)
        self.assertEqual(space.point_query([9.4, 0, 0], "nominal").state, State.FREE)
        departure, arrival = p.terminals()
        np.testing.assert_array_equal(departure[1] - departure[0], p.ports[0].outward_axis * 2)
        np.testing.assert_array_equal(arrival[1] - arrival[0], -p.ports[1].outward_axis)
        self.assertEqual(space.segment_query(*departure, "nominal").state, State.FREE)

    def test_gabarits_swept_and_both_centres_apply(self):
        boxes = (ServiceBox("a", np.array([0, 0, 0]), np.ones(3)),
                 ServiceBox("b", np.array([2, 0, 0]), np.ones(3)))
        space = geometry([mesh((-4, -4, -4), (1, 1, 1))], problem(boxes=boxes))
        p = [2.5, 0.5, 3]
        small = space.point_query(p, "nominal")
        large = space.point_query(p, "large")
        self.assertEqual(small.state, State.FREE)
        self.assertEqual(large.state, State.BLOCKED)
        self.assertEqual(large.service_set_mm["b"], 0)
        self.assertEqual(large.service_set_mm["a"], 1.5)

    def test_arc_detects_contact_outside_chord_and_can_be_free(self):
        space = geometry([mesh((-.1, 1.8, -.1), (.2, .15, .2))])
        self.assertEqual(space.segment_query([2, 0, 0], [-2, 0, 0], "nominal").state, State.FREE)
        self.assertEqual(space.arc_query([0, 0, 0], [2, 0, 0], [0, 0, 1], math.pi, "nominal").state,
                         State.BLOCKED)
        self.assertEqual(space.arc_query([0, 0, 0], [2, 0, 0], [0, 0, 1], -math.pi, "nominal").state,
                         State.FREE)
        near = geometry([mesh((-2.7, -1.7, -.1), (.2, .2, .2))])
        unresolved = near.arc_query([0, 0, 0], [2, 0, 0], [0, 0, 1], -math.pi, "nominal", max_samples=3)
        self.assertEqual(unresolved.state, State.UNKNOWN)
        self.assertIn("subdivision_budget_or_tolerance", unresolved.causes)

    def test_voxel_with_free_center_cannot_hide_thin_obstacle(self):
        p = replace(problem(radius=.04), domain_mm=np.array([[0., 0, 0], [4, 4, 4]]))
        space = geometry([mesh((.96, .1, .1), (.04, 3.8, 3.8))], p)
        arrays, measure = build_grid(space, 1, "nominal")
        self.assertEqual(measure["shape_xyz"], (4, 4, 4))
        self.assertEqual(arrays["nominal_center_state"][1, 1, 1], State.FREE)
        self.assertEqual(arrays["nominal_state"][1, 1, 1], State.UNKNOWN)
        with self.assertRaisesRegex(ValueError, "budget"):
            build_grid(space, 0.001)
        with self.assertRaisesRegex(ValueError, "dupliquée"):
            build_grid(space, 1, ["nominal", "nominal"])

    def test_non_intersecting_aabbs_do_not_replace_surfaces(self):
        space = geometry([mesh((-5, -2, -1), (1, 4, 2)), mesh((4, -2, -1), (1, 4, 2), "other")])
        self.assertEqual(space.segment_query([0, -3, 0], [0, 3, 0], "nominal").state, State.FREE)


class Loading(unittest.TestCase):
    def setUp(self):
        root = ROOT / ".runtime/v4/m0"
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = TemporaryDirectory(dir=root, prefix="tests-")
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.case = read_json(CASE)
        self.problem = load_problem(CASE)
        self.archive = self.folder / "scene.npz"
        self.index = self.folder / "extract.json"
        self.object = mesh((-2, -2, -2), (4, 4, 4))
        self.extract = {"schema": "v4.routing-obstacles/1", "frame": "assembly_root", "length_unit": "mm",
                        "root_sha256": self.problem.root_sha256, "deflection_mm": 0.01, "obstacles": [{
                            "mesh": self.object.id, "definition": self.object.definition,
                            "occurrence": self.problem.target.rsplit("/", 1)[0] + "/Neighbor",
                            "world_matrix": np.eye(4).ravel().tolist(), "brep_sha256": "0" * 64}]}

    def write(self, triangles=None, vertices=None):
        np.savez(self.archive, box_vertices=self.object.vertices if vertices is None else vertices,
                 box_triangles=self.object.triangles if triangles is None else triangles)
        self.extract["mesh_sha256"] = sha256(self.archive)
        self.index.write_text(json.dumps(self.extract), encoding="utf-8")

    def load(self):
        return load_scene(self.problem, self.index, self.archive)

    def test_global_vertices_do_not_receive_matrix_twice(self):
        self.extract["obstacles"][0]["world_matrix"][3] = 100
        self.write()
        actual = self.load()
        self.assertEqual(actual.meshes[0].world_matrix[0, 3], 100)
        np.testing.assert_array_equal(actual.meshes[0].vertices, self.object.vertices)

    def test_problem_unit_direction_and_digest(self):
        contract = self.folder / CASE.name
        self.case["cable_parameters"]["outer_diameter_mm"]["unit"] = "m"
        contract.write_text(json.dumps(self.case), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "outer_diameter_mm.unit"):
            load_problem(contract)
        self.case["cable_parameters"]["outer_diameter_mm"]["unit"] = "mm"
        self.case["forbidden_volumes"]["value"][0]["direction"] = [0, 0, -1]
        contract.write_text(json.dumps(self.case), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "balayage"):
            load_problem(contract)
        with self.assertRaisesRegex(ValueError, "SHA-256 différent"):
            load_problem(contract, expected_sha256="1" * 64)

    def test_invalid_fingerprint_and_index(self):
        for key, invalid in (("root_sha256", "9" * 64), ("schema", "v4.routing-obstacles/2"),
                             ("length_unit", "cm"), ("frame", "local")):
            value = self.extract[key]
            with self.subTest(key=key):
                self.extract[key] = invalid
                self.write()
                with self.assertRaisesRegex(ValueError, key):
                    self.load()
            self.extract[key] = value
        self.write(np.array([[0, 1, 99]]))
        with self.assertRaisesRegex(ValueError, "box_triangles"):
            self.load()
        self.write()
        with self.archive.open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA-256 différent"):
            self.load()

    def test_target_occurrence_is_rejected_but_its_definition_can_be_reused(self):
        self.extract["obstacles"][0]["definition"] = self.case["cable"]["definition"]
        self.write()
        self.assertEqual(len(self.load().meshes), 1)
        self.extract["obstacles"][0]["occurrence"] = self.problem.target
        self.write()
        with self.assertRaisesRegex(ValueError, "occurrence cible"):
            self.load()

    def test_reject_pickle_and_nonfinite_coordinates(self):
        vertices = self.object.vertices.copy()
        vertices[0, 0] = np.nan
        self.write(vertices=vertices)
        with self.assertRaisesRegex(ValueError, "box_vertices"):
            self.load()
        self.write(vertices=vertices.astype(object))
        with self.assertRaisesRegex(ValueError, "allow_pickle=False"):
            self.load()


if __name__ == "__main__":
    unittest.main()
