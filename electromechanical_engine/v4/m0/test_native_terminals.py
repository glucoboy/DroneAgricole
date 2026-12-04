"""Régressions synthétiques à exécuter avec le Python FreeCAD dédié."""

import unittest
from time import perf_counter

from . import native_probe as probe
from .native_terminals import clearance_state, measure_terminals


def quantities(**values):
    return {name: {"value": value} for name, value in values.items()}


def fixture(gap, excluded=()):
    specs = [{"id": name, "origin_mm": [x, 7, 0], "size_seated_mm": [1, 1, 1], "direction": [0, 0, 1]}
             for name, x in (("service-a", -2), ("service-b", -1))]
    problem = {
        "scene": quantities(domain_box_mm=[[-15] * 3, [15] * 3]),
        "cable_parameters": quantities(outer_diameter_mm=2.4, obstacle_clearance_mm=0.1),
        "constraints": quantities(distance_tolerance_mm=1e-6, position_tolerance_mm=1e-5,
                                  volume_tolerance_mm3=1e-9),
        "cable": {"ports": [
            {"id": "p1", **quantities(position_mm=[0, 0, 0], outward_axis=[0, 0, 1], terminal_straight_min_mm=2.5)},
            {"id": "p2", **quantities(position_mm=[8, 0, 0], outward_axis=[1, 0, 0], terminal_straight_min_mm=5)},
        ]},
        "scenarios": [
            {"id": "base", **quantities(service_travel_mm=5, service_clearance_mm=1)},
            {"id": "override", **quantities(service_travel_mm=7, service_clearance_mm=1, obstacle_clearance_mm=0.02)},
        ],
        **quantities(forbidden_volumes=specs),
    }
    box = probe.native.Part.makeBox(1, 1, 1, probe.native.vector([-0.5, -0.5, -1 - gap]))
    return measure_terminals(problem, list(probe.partition("plaque", box)), excluded, perf_counter())["terminals"]


class NativeTerminalTests(unittest.TestCase):
    def test_flat_face_keeps_clearance_where_capsule_fails(self):
        terminal, second = fixture(1.241)
        self.assertAlmostEqual(terminal["axis_solids"]["set_mm"], 1.241)
        self.assertAlmostEqual(terminal["axis_solids"]["nearest"]["longitudinal_mm"], 0)
        self.assertAlmostEqual(terminal["cylinder_solids"]["set_mm"], 1.241)
        self.assertEqual(terminal["scenarios"]["base"]["capsule_axis_solid_state"], "BLOCKED")
        for port in (terminal, second):
            for scenario in port["scenarios"].values():
                self.assertEqual(scenario["state"], "FREE")
                self.assertEqual(set(scenario["services"]), {"service-a", "service-b"})

    def test_insufficient_clearance_and_explicit_scenario_override(self):
        terminal, _ = fixture(0.05)
        self.assertEqual(terminal["cylinder_solids"]["intersection_volume_max_mm3"], 0)
        self.assertEqual(terminal["scenarios"]["base"]["state"], "BLOCKED")
        self.assertEqual(terminal["scenarios"]["override"]["state"], "FREE")
        threshold, _ = fixture(0.1)
        self.assertEqual(threshold["scenarios"]["base"]["state"], "UNKNOWN")

    def test_touch_and_intersection_fail(self):
        for gap in (0, -0.15):
            with self.subTest(gap=gap):
                terminal, _ = fixture(gap)
                self.assertAlmostEqual(terminal["cylinder_solids"]["intersection_volume_max_mm3"], -gap)
                self.assertEqual(terminal["cylinder_solids"]["set_mm"], 0)
                self.assertEqual(terminal["scenarios"]["base"]["state"], "BLOCKED")

    def test_unresolved_excluded_box_cannot_yield_free(self):
        terminal, _ = fixture(1.241, excluded=([[-0.5, -0.5, -0.03], [0.5, 0.5, -0.01]],))
        self.assertFalse(terminal["cylinder_solids"]["min_certified_over_excluded"])
        self.assertLess(terminal["cylinder_solids"]["lower_bound_mm"], 0.1)
        self.assertEqual(terminal["scenarios"]["base"]["state"], "UNKNOWN")
        # Une marge nulle exige encore une séparation prouvée.
        terminal, _ = fixture(1.241, excluded=([[-0.5, -0.5, -0.03], [0.5, 0.5, 0.01]],))
        self.assertEqual(clearance_state(terminal["cylinder_solids"], 0, 1e-9), "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
