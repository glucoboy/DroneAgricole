"""Contre-tests d'identité du reçu remis à la recherche."""

import unittest

from ..m0.inputs import Scene, load_problem, read_json
from ..m0.test_geometry import CASE
from . import baseline


class BaselineIdentity(unittest.TestCase):
    def setUp(self):
        self.problem = load_problem(CASE)
        self.raw = read_json(CASE)
        self.scene = Scene(0.1, (), "2" * 64, "3" * 64)
        raw_scene = self.raw["scene"]
        self.definition = self.raw["cable"]["definition"]
        self.entry = raw_scene["entry"]
        self.target = self.problem.target
        self.file_hash = "4" * 64
        prefix = "hardware/mecanique/cartographe/"
        self.matrix = [1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.]
        relative = self.target.removeprefix(prefix)
        self.frozen = {"entry": self.entry.removeprefix(prefix), "paths": {relative: {
            "geometry_scope": "solid", "visible": True, "definition": self.definition.removeprefix(prefix),
            "definition_sha256": self.file_hash, "matrix": self.matrix,
            "placement_check": {"status": "PASS"},
        }}}
        self.inventory = {self.target: {"visible": True, "definition": self.definition,
                                       "matrix": self.matrix.copy(), "brep_sha256": "5" * 64}}
        self.report = {"schema": baseline.SCHEMA, "finalized": True, "occurrence": self.target,
                       "definition": self.definition, "root_sha256": self.problem.root_sha256,
                       "inventory": self.inventory, "frame": raw_scene["frame"],
                       "matrix_convention": raw_scene["matrix_convention"], "length_unit": raw_scene["length_unit"],
                       "inputs_sha256": {"problem": self.problem.source_sha256, "extract": self.scene.extract_sha256,
                                         "archive": self.scene.archive_sha256,
                                         "closure": raw_scene["closure"]["sha256"], "root": self.problem.root_sha256}}

    def inventory_matches(self):
        baseline.verify_inventory(self.inventory, self.definition, self.file_hash,
                                  self.target, self.entry, self.frozen, "fixture")

    def verify_receipt(self):
        baseline.verify(self.report, self.raw, self.problem, self.scene, None, "fixture", required=True)

    def test_inventory_accepts_proven_unique_identity(self):
        self.inventory_matches()

    def test_same_object_name_on_another_link_is_rejected(self):
        self.inventory[self.target]["definition"] = "elsewhere#Cable"
        with self.assertRaisesRegex(ValueError, "pose différente"):
            self.inventory_matches()

    def test_same_definition_at_another_transform_is_rejected(self):
        self.inventory[self.target]["matrix"][3] = 1.
        with self.assertRaisesRegex(ValueError, "pose différente"):
            self.inventory_matches()

    def test_incomplete_inventory_is_rejected(self):
        self.inventory.clear()
        with self.assertRaisesRegex(ValueError, "inventaire D.0 incomplet"):
            self.inventory_matches()

    def test_other_scene_is_rejected(self):
        self.report["root_sha256"] = "6" * 64
        with self.assertRaisesRegex(ValueError, "occurrence et scène"):
            self.verify_receipt()

    def test_wrong_occurrence_is_rejected(self):
        self.report["occurrence"] = self.target.replace("/Cable", "/Wire")
        with self.assertRaisesRegex(ValueError, "occurrence et scène"):
            self.verify_receipt()

    def test_hash_changes_are_rejected(self):
        for key in ("problem", "extract", "archive", "closure"):
            with self.subTest(key=key):
                original = self.report["inputs_sha256"][key]
                self.report["inputs_sha256"][key] = "7" * 64
                with self.assertRaisesRegex(ValueError, "empreintes"):
                    self.verify_receipt()
                self.report["inputs_sha256"][key] = original

    def test_legacy_receipt_without_explicit_target_is_rejected(self):
        self.report.pop("schema")
        self.report.pop("occurrence")
        with self.assertRaisesRegex(ValueError, "ancien reçu ambigu"):
            self.verify_receipt()

    def test_missing_objective_measurement_is_rejected(self):
        self.raw["objectives"]["primary"] = "minimize_max_z"
        self.raw["objectives"]["secondary"] = []
        with self.assertRaisesRegex(ValueError, "max_solid_z_mm"):
            baseline.verify_values({}, self.raw, self.problem, "fixture")
