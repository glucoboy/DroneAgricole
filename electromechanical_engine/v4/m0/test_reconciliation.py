"""Régressions du reçu, des bornes de matière et de la jonction terminale."""

from dataclasses import replace
from pathlib import Path
import os
import math
import unittest

import numpy as np

from .geometry import Geometry, State
from .inputs import Scene, load_problem, load_scene, read_json
from .reconciliation import LocalClearance, OccupancyBounds, Reconciliation, TerminalValidation, load_reconciliation
from .test_geometry import mesh, problem


class ReconciledGeometry(unittest.TestCase):
    def test_native_lower_upper_keep_cavity_and_unknown_boundary(self):
        shape = (16, 16, 16)
        potential, inside = np.zeros(shape, bool), np.zeros(shape, bool)
        potential[3:13, 3:13, 3:13] = True
        potential[6:10, 6:10, 6:10] = False
        inside[4:12, 4:12, 4:12] = True
        inside[5:11, 5:11, 5:11] = False
        broken = mesh((-4, -4, -4), (8, 8, 8), open_mesh=True)
        bounds = OccupancyBounds.from_cells(broken.occurrence, [-8] * 3, 1, potential, inside)
        p = problem()
        scene = Scene(.01, (broken,))
        g = Geometry(p, scene, reconciliation=Reconciliation(p, scene, bounds, {}, "test"))
        self.assertEqual(g.point_query([.5, .5, .5], "nominal").state, State.FREE)
        self.assertEqual(g.point_query([3.5, .5, .5], "nominal").state, State.BLOCKED)
        self.assertEqual(g.point_query([2.1, .5, .5], "nominal").state, State.UNKNOWN)
        self.assertEqual(g.point_query([6.5, .5, .5], "nominal").state, State.FREE)
        self.assertEqual(g.point_query([8.5, .5, .5], "nominal").state, State.UNKNOWN)
        self.assertEqual(Geometry(p, scene).point_query([.5, .5, .5], "nominal").state, State.UNKNOWN)

    def test_local_native_bound_propagates_only_within_coverage(self):
        broken = mesh((-4, -4, -4), (8, 8, 8), open_mesh=True)
        p, scene = problem(), Scene(.01, (broken,))
        tested = LocalClearance("span", np.array([-1., 0, 0]), np.array([1., 0, 0]), 2.)
        g = Geometry(p, scene, reconciliation=Reconciliation(p, scene, None, {}, "test", (tested,)))
        self.assertEqual(g.point_query([1.5, 0, 0], "nominal").state, State.FREE)
        self.assertEqual(g.point_query([0, 1.8, 0], "nominal").state, State.UNKNOWN)
        self.assertEqual(g.segment_query([-1, 0, 0], [1, 0, 0], "nominal").state, State.FREE)
        samples = g.sample([[0, 1.5, 0]])
        self.assertEqual(g.classify(samples, "nominal", coverage_mm=.2)[0][0], State.UNKNOWN)

    def test_join_starts_on_the_disc_and_checks_thin_obstacle(self):
        p = problem()
        scene = Scene(.01, (mesh((-1.58, .6, -.4), (.01, .8, .8)),))
        terminal = TerminalValidation("FREE", (), (.3, .4), {})
        g = Geometry(p, scene, reconciliation=Reconciliation(p, scene, None, {("a", "nominal"): terminal}, "test"))
        self.assertEqual(g.point_query([-2., 1., 0], "nominal").state, State.FREE)
        self.assertEqual(g.terminal_join_query("a", "nominal", straight_mm=1).state, State.BLOCKED)
        kwargs = {"center_mm": [-2., 6., 0], "axis": [0, 0, 1]}
        self.assertEqual(g.terminal_join_query("a", "nominal", sweep_rad=math.pi / 4, **kwargs).state, State.BLOCKED)
        with self.assertRaisesRegex(ValueError, "tangente"):
            g.terminal_join_query("a", "nominal", sweep_rad=-math.pi / 4, **kwargs)
        with self.assertRaisesRegex(ValueError, "rayon"):
            g.terminal_join_query("a", "nominal", center_mm=[-2., 5.9, 0], axis=[0, 0, 1], sweep_rad=.5)


@unittest.skipUnless(os.environ.get("CARTOGRAPHE_M0_BIS_RUN"), "reçu D.0 et exécution M0 bis requis")
class Cartographe(unittest.TestCase):
    def setUp(self):
        self.run = Path(os.environ["CARTOGRAPHE_M0_BIS_RUN"]).resolve(strict=True)
        env = os.environ.get("CARTOGRAPHE_M0_BIS_NATIVE", str(self.run.parent / "native"))
        self.native = Path(env) / "native-results.json"
        self.summary = read_json(self.run / "summary.json")
        self.sha256 = self.summary["native_receipt_sha256"]
        self.problem = load_problem(self.run / "input/case-a.json",
                                    expected_sha256=self.summary["input_sha256"]["case-a.json"])
        self.scene = load_scene(self.problem, self.run / "input/extract.json", self.run / "input/solver-scene.npz",
                                expected_extract_sha256=self.summary["input_sha256"]["extract.json"])

    def test_two_terminals_and_real_pockets(self):
        received = load_reconciliation(self.problem, self.scene, self.native, expected_sha256=self.sha256)
        self.assertIsNotNone(received.occupancy)
        self.assertEqual(len(received.local_clearances), 2)
        self.assertTrue(all(result.state == "FREE" for result in received.terminals.values()))
        self.assertFalse(self.summary["comparison"]["false_free"])
        self.assertFalse(self.summary["comparison"]["false_blocked"])
        for grid in self.summary["grids"]:
            self.assertTrue(all(not any(check["violations"].values()) for check in grid["scenario_monotonicity"]))
            for counts in grid["counts"].values():
                self.assertGreater(counts["state"]["FREE"], 0)
                self.assertGreater(counts["center_state"]["FREE"], 0)
                self.assertGreater(counts["state"]["UNKNOWN"], 0)
            for row in grid["connectivity_6_neighbors"].values():
                for ports in (row["state"]["ports"], row["center_state"]["ports"]):
                    self.assertTrue(all(port["components_reached"] for port in ports.values()))
        for terminal in self.summary["interfaces"]:
            self.assertTrue(all(row["straight_1mm_model_join"]["state"] == "FREE"
                                for row in terminal["scenarios"].values()))

    def test_receipt_rejects_modified_inputs_and_wrong_digest(self):
        with self.assertRaisesRegex(ValueError, "SHA-256 différent"):
            load_reconciliation(self.problem, self.scene, self.native, expected_sha256="0" * 64)
        changed = replace(self.problem, source_sha256="0" * 64)
        with self.assertRaisesRegex(ValueError, "identité du reçu"):
            load_reconciliation(changed, self.scene, self.native, expected_sha256=self.sha256)
        changed_scene = replace(self.scene, archive_sha256="0" * 64)
        with self.assertRaisesRegex(ValueError, "identité du reçu"):
            load_reconciliation(self.problem, changed_scene, self.native, expected_sha256=self.sha256)
        changed_dimensions = replace(self.problem, cable_radius_mm=1.1)
        with self.assertRaisesRegex(ValueError, "dimensions du terminal"):
            load_reconciliation(changed_dimensions, self.scene, self.native, expected_sha256=self.sha256)


if __name__ == "__main__":
    unittest.main()
