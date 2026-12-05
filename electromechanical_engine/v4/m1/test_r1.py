"""Cas analytiques de l'interface et de la boucle nominale de routage."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import unittest

import numpy as np

from ..m0.geometry import Geometry
from ..m0.grid import build_grid
from ..m0.inputs import Port, Scene, load_problem, read_json, sha256
from ..m0.reconciliation import Reconciliation, TerminalValidation
from ..m0.run import write_json
from ..m0.test_geometry import CASE, mesh, problem
from . import contracts
from .proofs import Proofs, query
from .fillets import evaluate
from .run import assess, fit
from .search import lattice, reduce_polyline


class RoutingContract(unittest.TestCase):
    def static_problem(self):
        data = read_json(CASE)
        data["case_id"] = "fixture"
        data["cable"]["id"] = "LiaisonX"
        data["cable"]["occurrence"] = data["scene"]["entry"] + "#Ensemble/Deflecteur/LiaisonX"
        data["constraints"]["invariants"] = sorted(contracts.INVARIANTS.values())
        data["forbidden_volumes"]["value"] = []
        data["scenarios"] = [{"id": "nominal"}]
        data["objectives"]["primary"] = "minimize_max_z"
        data["objectives"]["secondary"] = ["axis_length_mm", "max_axis_z_mm"]
        return data

    def test_static_contract_other_occurrence_and_solid_objective(self):
        data = self.static_problem()
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "problem.json"
            write_json(path, data)
            typed = load_problem(path)
        self.assertTrue(typed.target.endswith("#Ensemble/Deflecteur/LiaisonX"))
        self.assertEqual(typed.service_boxes, ())
        baseline = {"max_solid_z_mm": 4.8, "max_axis_z_mm": 4., "axis_length_mm": 16.}
        candidate = {"max_solid_z_mm": 3.5, "max_axis_z_mm": 3., "axis_length_mm": 22.,
                     "scenarios": {"nominal": {"pass": True, "service_volumes": {}}}}
        self.assertEqual(contracts.objective(data, baseline),
                         ("minimize_max_z", 3.8, ("axis_length_mm", "max_axis_z_mm")))
        self.assertAlmostEqual(contracts.compare_native(data, baseline, candidate)["gain_mm"], 1.3)
        self.assertTrue(contracts.compare_native(data, baseline, candidate)["admissible"])
        data["objectives"]["primary"] = "minimize_axis_length"
        self.assertFalse(contracts.compare_native(data, baseline, candidate)["admissible"])

    def test_rejects_unmodeled_constraints_and_metrics(self):
        data = self.static_problem()
        data["constraints"]["invariants"].append("drone_equipment_moves")
        with self.assertRaisesRegex(ValueError, "invariant"):
            contracts.capabilities(data)
        data["constraints"]["invariants"].pop()
        data["constraints"]["retentions"] = ["clip"]
        with self.assertRaisesRegex(ValueError, "retenues"):
            contracts.capabilities(data)
        data["constraints"]["retentions"] = []
        with self.assertRaisesRegex(ValueError, "max_solid_z_mm"):
            contracts.objective(data, {"max_z_mm": 3.})
        data["objectives"]["primary"] = "maximize_min_service_clearance"
        with self.assertRaisesRegex(ValueError, "sans volume"):
            contracts.capabilities(data)


class Feedback(unittest.TestCase):
    def test_nominal_research_after_refusal_reuses_verified_bounds(self):
        model = replace(
            problem(radius=.25), target="root.FCStd#alternative_cable",
            domain_mm=np.array([[-17.25, -5.25, -4.25], [17.25, 5.25, 4.25]]),
            ports=(Port("p1", np.array([-15., 0, 0]), np.array([1., 0, 0]), 1.),
                   Port("p2", np.array([15., 0, 0]), np.array([-1., 0, 0]), 1.)),
            scenarios=(replace(problem().scenarios[0], service_travel_mm=0., service_clearance_mm=0.),))
        nominal = model.scenario("nominal")
        obstacle = mesh((-1., 8., -1.), (2., .2, 2.), "obstacle")
        scene = Scene(.01, (obstacle,))
        terminal = TerminalValidation("FREE", (), (2., 2.01), {})
        recon = Reconciliation(model, scene, None, {(p.id, nominal.id): terminal for p in model.ports}, "c" * 64)
        identity = {key: "1" * 64 for key in ("problem", "extract", "archive", "root")}
        proofs = Proofs(identity, model, "2" * 64)

        def find(space, feedback):
            grid, _ = build_grid(space, .5, nominal.id)
            result, skeleton, _ = lattice(space, grid, nominal, weight=.6, optimism=.05, extension_min=2.,
                                          service_target=0., feedback=feedback, deadline=perf_counter() + 4.,
                                          max_expansions=120_000)
            self.assertEqual(result.stop, "path")
            return skeleton

        initial = Geometry(model, scene, reconciliation=recon, threads=1)
        first = find(initial, ())
        direct = fit(initial, reduce_polyline(first, .5), nominal, 0., set(), {}, ())
        self.assertIsNone(direct["model_service_slack_mm_sampled"])
        indexes = {i: query(p, evaluate) for i, p in enumerate(direct["primitives"]) if p["kind"] != "terminal"}
        blocked = next(spec for spec in indexes.values() if spec["a_mm"][0] < 0 < spec["b_mm"][0])
        self.assertEqual(blocked["a_mm"][1:], [0., 0.])
        self.assertEqual(blocked["b_mm"][1:], [0., 0.])
        accepted = query({"kind": "segment", "a_mm": [-9., 0., 0.], "b_mm": [-8., 0., 0.]}, evaluate)
        with TemporaryDirectory() as tmp:
            gel = Path(tmp) / "native-queries.json"
            receipt = Path(tmp) / "native-results.json"
            write_json(gel, {"schema": "v4.m1-native-queries/1", "frame": "assembly_root", "length_unit": "mm",
                             "inputs_sha256": identity, "queries": [blocked, accepted]})
            observations = [{"id": spec["id"], "solid_lower_mm": distance,
                             "solid_upper_mm": distance + 1e-6, "solid_occurrence": obstacle.occurrence,
                             "critical_mm": point, "service": {nominal.id: {}}}
                            for spec, distance, point in ((blocked, 0., [0., 0., 0.]),
                                                          (accepted, 3., [-8., 0., 0.]))]
            write_json(receipt, {"schema": "v4.m1-native-results/1", "frame": "assembly_root", "length_unit": "mm",
                                 "matrix_convention": "row-major_4x4_column_vector", "inputs_sha256": identity,
                                 "query_sha256": sha256(gel), "authority_sha256": proofs.authority_sha256,
                                 "distance_model": "continuous_axis_to_union_of_brep_solids",
                                 "error_allowance_mm": model.distance_tolerance_mm, "finalized": True,
                                 "inventory": {"reference_mapping_verified": True}, "measurements": observations})
            proofs.add(gel, sha256(gel), receipt, sha256(receipt))
        results, feedback = assess(initial, direct, proofs, indexes, "minimize_axis_length", 30.)
        self.assertEqual(results[nominal.id]["state"], "BLOCKED")
        self.assertIsNone(results[nominal.id]["service_required_mm"])
        self.assertEqual(feedback, [[0., 0., 0.]])
        bounded = proofs.reconcile(recon, model.cable_radius_mm)
        self.assertEqual(len(bounded.local_clearances), 1)
        self.assertEqual(bounded.local_clearances[0].lower_at(np.array([[-8., 0., 0.]]))[0], 3.)
        updated = Geometry(model, scene, reconciliation=bounded, threads=1)
        second = find(updated, feedback)
        self.assertFalse(np.array_equal(first, second))
        self.assertGreater(np.linalg.norm(second, axis=1).min(), np.linalg.norm(first, axis=1).min() + .5)


if __name__ == "__main__":
    unittest.main()
