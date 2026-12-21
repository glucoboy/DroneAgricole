"""V4-CAP-01 : admission M1 et non-régression du plafond M0."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from ..m0.grid import build_grid, check_capacity
from ..m0.test_geometry import geometry, mesh
from ..m0.inputs import read_json
from .monitored import measure


class Capacity(unittest.TestCase):
    def test_budget_refusal_preserves_profiles_and_propagates(self):
        def refused():
            print("A* 1 0 path expansions 13 seconds 0.2 peak_bytes 200")
            print("A* 1 1 budget expansions 8 seconds 0.3 peak_bytes 220")
            raise ValueError("budget")

        with TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "budget"):
                measure(refused, Path(folder))
            receipt = read_json(Path(folder) / "telemetry.json")
            self.assertEqual(receipt["completed_profile_expansions"], 21)
            self.assertEqual(receipt["profiles"][1]["stop"], "budget")
            self.assertGreater(receipt["peak_working_set_bytes"], 0)
            self.assertGreater(receipt["elapsed_s"], 0)
            self.assertIn("budget", receipt["error"])

    def test_center_thresholds(self):
        for search, cap in ((False, 1_500_000), (True, 3_000_000)):
            for n in (cap - 1, cap):
                check_capacity(n, n * 25, search=search)
            with self.assertRaisesRegex(ValueError, "budget"):
                check_capacity(cap + 1, (cap + 1) * 25, search=search)

    def test_byte_thresholds(self):
        for search in (False, True):
            for n in (2**28 - 1, 2**28):
                check_capacity(1_000_000, n, search=search)
            with self.assertRaisesRegex(ValueError, "budget"):
                check_capacity(1_000_000, 2**28 + 1, search=search)

    def test_f40(self):
        with self.assertRaisesRegex(ValueError, "budget"):
            check_capacity(2_784_000, 69_600_000)
        check_capacity(2_784_000, 69_600_000, search=True)

    def test_search_profile_rejects_partitions_multiple_scenarios_or_missing_causes(self):
        space = geometry([mesh((0, 0, 0), (1, 1, 1))])
        for params in ({"scenarios": "nominal"}, {"center_causes": True},
                       {"scenarios": "nominal", "center_causes": True,
                        "domain_mm": [[-5] * 3, [5] * 3]}):
            with self.assertRaisesRegex(ValueError, "recherche M1"):
                build_grid(space, 1., search=True, **params)

    def test_unchanged_fields(self):
        space = geometry([mesh((0, 0, 0), (1, 1, 1))])
        before, _ = build_grid(space, 1., "nominal", center_causes=True)
        after, stats = build_grid(space, 1., "nominal", center_causes=True, search=True)
        self.assertEqual(before.keys(), after.keys())
        self.assertEqual(stats["array_bytes"], 25 * stats["cells"] + 3 * 20 * 8)
        for key in before:
            np.testing.assert_array_equal(before[key], after[key])
