"""Vérification des invariants et du rang de réception R1 bis."""

from pathlib import Path
from types import SimpleNamespace
import unittest

from ..m0.inputs import read_hashed_json, read_json
from . import contracts


ROOT = Path(__file__).resolve().parents[3]
CASE_A = ROOT / "docs/verification/v4/p0-c-bis/case-a.json"
CASE_B = ROOT / ".runtime/v4/evaluation/p0-c-bis/case-b-r2/case-b.json"
CASE_B_SHA = "e996843f80314dda5e2b9f960ad28b02f03ba32de9c8af5d971aae081804ef7e"


class Invariants(unittest.TestCase):
    def test_legacy_a_and_independent_synthetic_id(self):
        data, source_sha = read_hashed_json(CASE_A)
        trace = contracts.normalization(data, source_sha, ROOT)
        self.assertEqual(trace["source_sha256"], source_sha)
        self.assertEqual([row["semantic"] for row in trace["invariants"]],
                         [*contracts.INVARIANTS.values(), contracts.SERVICE])
        self.assertEqual([row["name"] for row in trace["metrics_in_rank_order"]],
                         ["service_clearance_mm", "axis_length_mm", "max_solid_z_mm"])
        data["cable"]["id"] = "LiaisonX"
        data["constraints"]["invariants"] = [*contracts.INVARIANTS.values(), contracts.SERVICE]
        self.assertEqual(contracts.capabilities(data)[1], ("axis_length_mm", "max_solid_z_mm"))
        data["constraints"]["invariants"][-1] = "Balayage rectiligne +Z du gabarit de service dans le périmètre LiaisonX"
        self.assertEqual(contracts.capabilities(data)[1], ("axis_length_mm", "max_solid_z_mm"))

    def test_sealed_b_trace_and_native_identity(self):
        if not CASE_B.exists():
            self.skipTest("Contrat B local scellé indisponible")
        data, source_sha = read_hashed_json(CASE_B, CASE_B_SHA)
        trace = contracts.normalization(data, source_sha, ROOT)
        raw_uart, supports = trace["invariants"][-2:]
        self.assertEqual(raw_uart["original"], supports["original"])
        self.assertEqual(raw_uart["semantic"], contracts.RAW_UART)
        self.assertEqual(raw_uart["classification"], "IMPÉRATIVE")
        self.assertEqual(supports["semantic"], contracts.HISTORICAL_SUPPORTS)
        self.assertEqual(supports["classification"], "HÉRITÉE")
        evidence = trace["uart_and_support_evidence"]
        self.assertEqual([row["id"] for row in evidence["historical_supports"]], ["P62", "P72", "P64"])
        self.assertEqual(evidence["connectivity"]["uart"]["id"], data["cable"]["logical_id"])
        self.assertNotEqual(evidence["connectivity"]["uart"]["id"], evidence["connectivity"]["separate_usb"]["id"])
        cable = SimpleNamespace(BOM_ID="ELEC-F40", Supports="P62,P72,P64",
                                Fonction="UART brut BMS vers côté isolé ; aucune dérivation USB")
        wire = SimpleNamespace(Vrtx_start=None, Vrtx_end=(None, []), Vrtxs_mid=[], AttachmentSupport=[])
        observed = contracts.verify_native_invariants(trace, cable, wire)
        self.assertEqual(observed["wire_has_external_attachment"], False)
        wire.Vrtxs_mid = [(object(), ["Vertex1"])]
        with self.assertRaisesRegex(ValueError, "attache native"):
            contracts.verify_native_invariants(trace, cable, wire)
        data["cable"]["logical_id"] = evidence["connectivity"]["separate_usb"]["id"]
        with self.assertRaisesRegex(ValueError, "identité de classification"):
            contracts.normalization(data, source_sha, ROOT)

    def test_rejects_unknown_imperative_and_duplicate_meaning(self):
        data = read_json(CASE_A)
        data["constraints"]["invariants"].append("Passage impératif dans la retenue P10")
        with self.assertRaisesRegex(ValueError, "invariant"):
            contracts.capabilities(data)
        data["constraints"]["invariants"][-1] = "fixed_ports"
        with self.assertRaisesRegex(ValueError, "répété"):
            contracts.capabilities(data)
        data["constraints"]["invariants"].pop()
        data["constraints"]["retentions"] = ["P10"]
        with self.assertRaisesRegex(ValueError, "retenues"):
            contracts.capabilities(data)


class MetricRanking(unittest.TestCase):
    def setUp(self):
        self.route = {"max_solid_z_mm": 4.1, "max_axis_z_mm": 4., "axis_length_mm": 33.}
        self.nominal = {"state": "FREE", "solid_lower_mm": .31, "service_lower_mm": {"g1": 1.8, "g2": 1.7}}

    def test_equal_primary_and_length_rank_higher_clearance_first(self):
        criteria = "minimize_max_z", ("axis_length_mm", "minimum_obstacle_clearance_mm")
        reference = contracts.candidate_rank(self.route, self.nominal, *criteria)
        better = contracts.candidate_rank(self.route, {**self.nominal, "solid_lower_mm": .32}, *criteria)
        worse = contracts.candidate_rank({**self.route, "max_solid_z_mm": 4.2, "max_axis_z_mm": 3.},
                                         {**self.nominal, "solid_lower_mm": 2.}, *criteria)
        self.assertEqual(reference["values_mm"]["minimum_obstacle_clearance_mm"], .31)
        self.assertGreater(better["signed"], reference["signed"])
        self.assertLess(worse["signed"], reference["signed"])

    def test_legacy_a_keeps_the_same_signed_order(self):
        primary, secondary, _ = contracts.capabilities(read_json(CASE_A))
        rank = contracts.candidate_rank(self.route, self.nominal, primary, secondary)
        self.assertEqual(rank["signed"], [1.7, -33., -4.1])

    def test_rejected_candidate_never_ranks_and_unavailable_metrics_fail(self):
        criteria = "minimize_max_z", ("minimum_obstacle_clearance_mm",)
        rejected = contracts.candidate_rank(self.route, {"state": "BLOCKED", "solid_lower_mm": 100.}, *criteria)
        self.assertIsNone(rejected)
        for value in (None, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "mesure finie"):
                contracts.candidate_rank(self.route, {**self.nominal, "solid_lower_mm": value}, *criteria)
        with self.assertRaisesRegex(ValueError, "service_clearance_mm"):
            contracts.candidate_rank(self.route, {**self.nominal, "service_lower_mm": {}},
                                     "maximize_min_service_clearance", ())
        data = read_json(CASE_A)
        data["objectives"]["secondary"] = ["unknown_metric"]
        with self.assertRaisesRegex(ValueError, "objectif non pris en charge"):
            contracts.capabilities(data)
        data["objectives"]["primary"] = "minimize_max_z"
        data["objectives"]["secondary"] = ["service_clearance_mm"]
        data["forbidden_volumes"]["value"] = []
        data["constraints"]["invariants"].pop()
        with self.assertRaisesRegex(ValueError, "sans volume"):
            contracts.capabilities(data)

    def test_native_clearance_requires_accounted_pairs_and_measured_minimum(self):
        metric = "minimum_obstacle_clearance_mm"
        data = read_json(CASE_A)
        obstacles = {"pairs": 3, "aabb_excluded": 1, "minimum_clearance_mm": .3,
                     "measured": {"A": {"clearance_mm": .4}, "B": {"clearance_mm": .3}}}
        self.assertEqual(contracts.measured_value(data, {"obstacles": obstacles}, metric), .3)
        for delta in ({"pairs": 4}, {"unknown": 1}, {"minimum_clearance_mm": .35},
                      {"measured": {**obstacles["measured"], "B": {"unknown": "incident"}}}):
            with self.subTest(delta=delta), self.assertRaisesRegex(ValueError, metric):
                contracts.measured_value(data, {"obstacles": {**obstacles, **delta}}, metric)
        projected = {key: value for key, value in obstacles.items() if key != "measured"}
        projected.update(measured_count=2, unknown=0)
        report = {"schema": "v4.r1-bis-native-baseline/1", "obstacles": projected}
        self.assertEqual(contracts.measured_value(data, report, metric), .3)
        projected["measured_count"] = 1
        with self.assertRaisesRegex(ValueError, metric):
            contracts.measured_value(data, report, metric)


if __name__ == "__main__":
    unittest.main()
