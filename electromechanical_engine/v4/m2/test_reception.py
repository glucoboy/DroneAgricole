"""Contre-tests des identités et de la projection de la réception R1 bis."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from ..m1 import authority
from . import inputs, reception


class Reception(unittest.TestCase):
    def test_capacity_limits_are_mandatory_and_exact(self):
        run = reception.CAPACITY_ROOT / "case-b" / "search"
        limits = SimpleNamespace(MAX_SEARCH_CENTERS=3_000_000, MAX_GRID_BYTES=256 * 1024**2)
        protocol = {"grid_max_centers": limits.MAX_SEARCH_CENTERS,
                    "grid_max_field_bytes": limits.MAX_GRID_BYTES}
        reception.check_grid_limits(run, protocol, limits)
        for key, expected in protocol.items():
            for value in (None, expected - 1, expected + 1, str(expected), float(expected), True):
                changed = dict(protocol)
                if value is None:
                    del changed[key]
                else:
                    changed[key] = value
                with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, key):
                    reception.check_grid_limits(run, changed, limits)
        with self.assertRaisesRegex(ValueError, "plafond"):
            reception.check_grid_limits(run, {}, limits)
        reception.check_grid_limits(reception.ROOT / "historique", {}, limits)
        with self.assertRaisesRegex(ValueError, "grid_max_field_bytes"):
            reception.check_grid_limits(reception.ROOT / "rejeu",
                                        {"grid_max_centers": limits.MAX_SEARCH_CENTERS}, limits)

    def test_capacity_root_and_cross_campaign_rejection(self):
        reception.CAPACITY_ROOT.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=reception.CAPACITY_ROOT) as folder:
            routing = Path(folder)
            self.assertEqual(reception.local(routing), routing)
            with self.assertRaisesRegex(ValueError, "campagnes différentes"):
                reception.prepare(SimpleNamespace(run=reception.ROOT / "unused", routing=routing))
        for root in (reception.CAPACITY_ROOT, reception.ROOT, authority.RUNTIME / "cap01-other"):
            with self.assertRaises(ValueError):
                reception.local(root, exists=False)

    def test_service_absent_or_nominal(self):
        no_service = SimpleNamespace(service_boxes=())
        self.assertIsNone(reception.initial_service_target(no_service, "minimize_max_z", 59.4))
        with_service = SimpleNamespace(service_boxes=("guide",),
                                       scenario=lambda name: SimpleNamespace(service_clearance_mm=1.))
        self.assertEqual(reception.initial_service_target(with_service, "maximize_min_service_clearance", 2.), 2.)
        self.assertEqual(reception.initial_service_target(with_service, "minimize_max_z", 59.4), 1.)

    def test_projection_excludes_geometric_seeds(self):
        from .reception import baseline_payload

        report = dict.fromkeys(("schema", "file", "occurrence", "definition", "root_sha256", "frame", "length_unit",
                                "matrix_convention", "inputs_sha256", "source_files_verified", "sources_unchanged",
                                "file_sha256", "native_paths", "documents", "xlinks", "visible_solids", "checks",
                                "bounds_mm", "diameter_mm", "terminal_straights_mm", "max_axis_z_mm", "max_solid_z_mm",
                                "inventory", "native_mapping", "finalized"))
        report.update(axis={"length_mm": 4., "minimum_radius_mm": None, "status": "pass",
                            "straight_radius_infinite": True, "edge_measurements": ["points réservés"]},
                      primitives=["points réservés"], profile={"terminal_points": [0, 0, 0]},
                      solid={"volume_mm3": 2., "status": "pass", "critical_mm": [0, 0, 0]},
                      obstacles={"minimum_clearance_mm": .3, "unknown": 0, "pairs": 1, "aabb_excluded": 0,
                                 "maximum_intersection_volume_mm3": 0., "measured": {"d": {"points_mm": [0, 0, 0]}}},
                      scenarios={"nominal": {"pass": True, "obstacles_pass": True,
                                             "solid_clearance_required_mm": .15, "service_clearance_required_mm": 0.,
                                             "service_travel_mm": 0., "service_volumes": {}}})
        payload = baseline_payload(report, {"sha256": "1" * 64, "bytes": 1, "path": "/exclus"})
        self.assertNotIn("primitives", payload)
        self.assertNotIn("profile", payload)
        self.assertNotIn("edge_measurements", payload["axis"])
        self.assertNotIn("measured", payload["obstacles"])
        self.assertEqual(payload["obstacles"]["measured_count"], 1)
        self.assertEqual(payload["full_receipt"], {"sha256": "1" * 64, "bytes": 1})
        self.assertEqual(payload["scenarios"]["nominal"]["service_volumes"], {})

    def test_hash_binding_and_output_guard(self):
        reception.ROOT.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=reception.ROOT) as folder:
            run = Path(folder)
            stage = run / "input"
            stage.mkdir()
            refs = {}
            for name in ("route.json", "problem.json", "authority.json"):
                path = stage / name
                inputs.write_json(path, {"name": name})
                refs[name] = authority.reference(path)
            protocol = {"schema": reception.NATIVE_SCHEMA, "adapter": authority.reference(Path(reception.__file__)),
                        "input_files": refs, "route_sha256": refs["route.json"]["sha256"],
                        "routing_authority_sha256": refs["authority.json"]["sha256"],
                        "invariants": {"source_sha256": refs["problem.json"]["sha256"]}}
            path = run / "protocol.json"
            inputs.write_json(path, protocol)
            self.assertEqual(reception.checked_protocol(run, inputs.sha256(path)), protocol)
            with self.assertRaises(ValueError):
                reception.checked_protocol(run, "0" * 64)
            (stage / "route.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                reception.checked_protocol(run, inputs.sha256(path))
            with self.assertRaises(ValueError):
                reception.local(authority.WORKSPACE)


if __name__ == "__main__":
    unittest.main()
