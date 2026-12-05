"""Reçus de mesures locales, distincts des états tessellés du solveur."""

from dataclasses import dataclass
from hashlib import sha256 as hash_bytes
import json

import numpy as np

from ..m0.geometry import State
from ..m0.inputs import array, read_json, require, scalar, sha256


def query_key(spec):
    payload = {key: value for key, value in spec.items() if key != "id"}
    return hash_bytes(json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def query(primitive, evaluate):
    row = {key: np.asarray(primitive[key]).tolist() for key in ("a_mm", "b_mm")}
    row["kind"] = primitive["kind"]
    if row["kind"] == "arc":
        row["mid_mm"] = np.asarray(evaluate(primitive, .5)).tolist()
    row["id"] = query_key(row)
    return row


def interval(lower, upper, threshold):
    if lower >= threshold:
        return "FREE"
    if upper < threshold:
        return "BLOCKED"
    return "UNKNOWN"


@dataclass(frozen=True)
class Measurement:
    observation: dict
    spec: dict
    receipt_sha256: str
    query_sha256: str

    def solid_at(self, points):
        """Minoration par la distance à un sous-ensemble de la primitive."""
        lower = self.observation.get("solid_lower_mm", 0.)
        a = np.asarray(self.spec["a_mm"])
        if self.spec["kind"] == "segment":
            delta = np.asarray(self.spec["b_mm"]) - a
            offset = points - a
            fraction = np.clip(offset @ delta / (delta @ delta), 0., 1.)
            distance = np.linalg.norm(offset - fraction[:, None] * delta, axis=1)
        else:
            support = [a]
            if self.spec["kind"] == "arc":
                support.extend(np.asarray(self.spec[key]) for key in ("mid_mm", "b_mm"))
            distance = np.minimum.reduce([np.linalg.norm(points - p, axis=1) for p in support])
        return np.maximum(0., lower - distance)


class Proofs:
    def __init__(self, identity, problem, authority_sha256):
        self.identity = identity
        self.problem = problem
        self.authority_sha256 = authority_sha256
        self.measurements = {}
        self.lots = []

    def add(self, frozen, frozen_sha256, receipt, receipt_sha256):
        gel = read_json(frozen, frozen_sha256)
        report = read_json(receipt, receipt_sha256)
        frame = "assembly_root"
        require((gel["schema"], gel["frame"], gel["length_unit"], gel["inputs_sha256"])
                == ("v4.m1-native-queries/1", frame, "mm", self.identity), frozen, "gel incompatible")
        require((report["schema"], report["frame"], report["length_unit"], report["inputs_sha256"],
                 report["query_sha256"], report["authority_sha256"], report["matrix_convention"],
                 report["distance_model"], report["error_allowance_mm"])
                == ("v4.m1-native-results/1", frame, "mm", self.identity, frozen_sha256, self.authority_sha256,
                    "row-major_4x4_column_vector", "continuous_axis_to_union_of_brep_solids",
                    self.problem.distance_tolerance_mm)
                and report["finalized"] is True and report["inventory"]["reference_mapping_verified"] is True,
                receipt, "reçu ou scène incompatible")
        require(sha256(receipt.with_name("native-queries.json")) == frozen_sha256,
                receipt, "copie du gel différente")
        require(sha256(receipt) not in self.lots, receipt, "lot déjà chargé")
        queries = {row["id"]: row for row in gel["queries"]}
        observations = {row["id"]: row for row in report["measurements"]}
        require(0 < len(queries) <= 64 and len(queries) == len(gel["queries"]) == len(report["measurements"])
                and queries.keys() == observations.keys(), receipt, "mesures incomplètes")
        boxes = {box.id for box in self.problem.service_boxes}
        additions = {}
        for key, row in observations.items():
            spec = queries[key]
            require(key == query_key(spec) and key not in self.measurements, receipt, "requête altérée ou répétée")
            if "error" in row:
                require(row["state"] == State.UNKNOWN.name, receipt, "erreur native sans état UNKNOWN")
            else:
                lower, upper = [scalar(row[f"solid_{bound}_mm"], key) for bound in ("lower", "upper")]
                require(lower <= upper and row["solid_occurrence"] != self.problem.target,
                        receipt, "bornes ou occurrence incohérentes")
                array(row["critical_mm"], (3,), key)
                require(set(row["service"]) == {scenario.id for scenario in self.problem.scenarios},
                        receipt, "scénarios incomplets")
                for measured in row["service"].values():
                    require(set(measured) == boxes, receipt, "gabarits incomplets")
                    for bounds in measured.values():
                        require(0 <= scalar(bounds["lower_mm"], key) <= scalar(bounds["upper_mm"], key),
                                receipt, "bornes de service incohérentes")
            additions[key] = Measurement(row, spec, receipt_sha256, frozen_sha256)
        self.measurements.update(additions)
        self.lots.append(receipt_sha256)
        return report

    def reconcile(self, previous, radius_mm):
        # Geometry.sample consomme ces minorants avec la couverture de chaque
        # intervalle ou voxel. Le scénario et le domaine restent testés à part.
        from dataclasses import replace

        measured = tuple(UnionBound(row) for row in self.measurements.values()
                         if row.observation.get("solid_lower_mm", 0.) > radius_mm)
        return replace(previous, local_clearances=previous.local_clearances + measured)


@dataclass(frozen=True)
class UnionBound:
    measurement: Measurement

    def lower_at(self, points):
        return self.measurement.solid_at(points)
