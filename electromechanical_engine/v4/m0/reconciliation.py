"""Reçu natif scellé et bornes de matière consommées par le solveur."""

from dataclasses import dataclass
from hashlib import file_digest
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from scipy.ndimage import distance_transform_edt

from .inputs import FRAME, array, digest, read_json, require, scalar


@dataclass(frozen=True)
class OccupancyBounds:
    occurrence: str
    origin: np.ndarray
    step: float
    inside: np.ndarray
    lower: np.ndarray
    upper: np.ndarray

    @classmethod
    def from_cells(cls, occurrence, origin, step, potential, inside):
        require(potential.ndim == 3 and potential.shape == inside.shape and 0 < potential.size <= 1_500_000
                and potential.dtype == inside.dtype == bool and not np.any(inside & ~potential),
                "partition", "couverture de matière invalide")
        step = scalar(step, "partition.step_mm", positive=True)
        half_diagonal = np.sqrt(3) * step / 2
        lower = (np.maximum(0, distance_transform_edt(~potential, sampling=step) - half_diagonal)
                 if potential.any() else np.full(potential.shape, np.inf))
        # La matière située en dehors de la boîte peut aussi être la plus proche.
        for axis, size in enumerate(potential.shape):
            indices = np.arange(size)
            face_distance = (np.minimum(indices, size - 1 - indices) + .5) * step
            shape = [1, 1, 1]
            shape[axis] = size
            np.minimum(lower, face_distance.reshape(shape), out=lower)
        upper = distance_transform_edt(~inside, sampling=step) if inside.any() else np.full(inside.shape, np.inf)
        return cls(occurrence, array(origin, (3,), "partition.lower_mm"), step, inside, lower, upper)

    def sample(self, points):
        relative = (points - self.origin) / self.step
        covered = np.all((relative >= 0) & (relative < self.inside.shape), axis=1)
        idx = relative[covered].astype(np.intp)
        cell = tuple(idx.T)
        delta = np.linalg.norm((relative[covered] - (idx + .5)) * self.step, axis=1)
        low, high = np.zeros(len(points)), np.full(len(points), np.inf)
        low[covered] = np.maximum(0, self.lower[cell] - delta)
        high[covered] = np.where(self.inside[cell], 0, self.upper[cell] + delta)
        return low, high


def load_occupancy(scene, path, evidence):
    identity = evidence["identity"]
    mesh = next((mesh for mesh in scene.meshes if mesh.occurrence == identity["occurrence"]), None)
    require(mesh is not None and mesh.definition == identity["definition"]
            and mesh.brep_sha256 == identity["brep_sha256"]
            and np.array_equal(mesh.world_matrix.ravel(), identity["world_matrix"]),
            path, "identité BRep de la partition incompatible")
    partition = evidence["partition"]
    if partition is None:
        return None
    filename = partition["archive"]
    require(filename == "occupancy-bounds.npz", path, "nom d'archive de partition invalide")
    archive_path = path.with_name(filename)
    require(archive_path.resolve() == archive_path and archive_path.stat().st_size == partition["archive_bytes"],
            archive_path, "chemin ou taille de la partition inattendu")
    with archive_path.open("rb") as stream:
        require(file_digest(stream, "sha256").hexdigest() == digest(partition["archive_sha256"], archive_path),
                archive_path, "SHA-256 de la partition différent")
        stream.seek(0)
        keys = {"lower_mm", "step_mm", "potential", "inside"}
        with ZipFile(stream) as archive:
            members = archive.infolist()
            require(len(members) == len(keys) and set(archive.namelist()) == {key + ".npy" for key in keys}
                    and sum(member.file_size for member in members) <= 4 * (1 << 20),
                    archive_path, "inventaire ou budget de partition invalide")
        stream.seek(0)
        with np.load(stream, allow_pickle=False) as archive:
            require(archive["step_mm"].shape == (), archive_path, "pas scalaire attendu")
            return OccupancyBounds.from_cells(mesh.occurrence, archive["lower_mm"], archive["step_mm"].item(),
                                              archive["potential"], archive["inside"])


def measured_bounds(row, tolerance, where):
    measured = scalar(row["set_mm"], where)
    lower = scalar(row["lower_bound_mm"], where)
    upper = scalar(row["upper_bound_mm"], where)
    excluded = row["excluded_aabb_lower_bound_mm"]
    closest = measured if excluded is None else min(measured, scalar(excluded, where))
    require(lower <= max(0.0, closest - tolerance) and upper >= measured + tolerance, where,
            "intervalle natif incohérent")
    return lower, upper


def volume_state(row, margin, problem, where):
    lower, upper = measured_bounds(row, problem.distance_tolerance_mm, where)
    overlap = scalar(row["intersection_volume_max_mm3"], where)
    state = "BLOCKED" if overlap > problem.volume_tolerance_mm3 or upper < margin else (
        "FREE" if lower > 0 and lower >= margin else "UNKNOWN")
    return state, (lower, upper)


@dataclass(frozen=True)
class TerminalValidation:
    state: str
    causes: tuple[str, ...]
    solid_bounds_mm: tuple[float, float]
    service_bounds_mm: dict[str, tuple[float, float]]


def load_terminals(problem, report, where):
    require((report["model"], report["frame"], report["length_unit"])
            == ("oriented_flat_cylinder", FRAME, "mm"), where, "modèle terminal incompatible")
    require(report["tolerances"] == {"distance_mm": problem.distance_tolerance_mm,
                                     "volume_mm3": problem.volume_tolerance_mm3,
                                     "position_mm": problem.position_tolerance_mm}, where,
            "tolérances terminales différentes du problème")
    entries = report["terminals"]
    require(len(entries) == len(problem.ports), where, "terminaux incomplets")
    result = {}
    for port, entry in zip(problem.ports, entries, strict=True):
        tip = port.position_mm + port.straight_mm * port.outward_axis
        require(entry["port_id"] == port.id and entry["radius_mm"] == problem.cable_radius_mm
                and entry["straight_mm"] == port.straight_mm
                and np.array_equal(array(entry["position_mm"], (3,), where), port.position_mm)
                and np.array_equal(array(entry["outward_axis"], (3,), where), port.outward_axis)
                and np.allclose(array(entry["tip_mm"], (3,), where), tip, rtol=0, atol=1e-12),
                where, "position, axe ou dimensions du terminal incompatibles")
        extent = problem.cable_radius_mm * np.sqrt(np.maximum(0, 1 - port.outward_axis**2))
        clearance = min(np.min(np.minimum(port.position_mm, tip) - extent - problem.domain_mm[0]),
                        np.min(problem.domain_mm[1] - np.maximum(port.position_mm, tip) - extent))
        tolerance = problem.position_tolerance_mm
        domain_state = "FREE" if clearance >= tolerance else "BLOCKED" if clearance < -tolerance else "UNKNOWN"
        require(entry["domain"]["state"] == domain_state, where, "état du domaine incohérent")
        scenarios = entry["scenarios"]
        require(set(scenarios) == {s.id for s in problem.scenarios}, where, "scénarios terminaux différents")
        for scenario in problem.scenarios:
            row = scenarios[scenario.id]
            require((row["solid_clearance_required_mm"], row["service_clearance_required_mm"])
                    == (scenario.obstacle_clearance_mm, scenario.service_clearance_mm), where,
                    "gardes terminales différentes du problème")
            require(set(row["services"]) == {box.id for box in problem.service_boxes}, where,
                    "inventaire des gabarits incomplet")
            solid, solid_bounds = volume_state(entry["cylinder_solids"], scenario.obstacle_clearance_mm,
                                               problem, where)
            states = {"domain": domain_state, "solid": solid}
            services = {}
            for name, service in row["services"].items():
                states[name], services[name] = volume_state(service["cylinder"], scenario.service_clearance_mm,
                                                           problem, where)
                require(states[name] == service["state"], where, "état du gabarit incohérent")
            state = "BLOCKED" if "BLOCKED" in states.values() else "UNKNOWN" if "UNKNOWN" in states.values() else "FREE"
            causes = {key: value for key, value in states.items() if value != "FREE"}
            require(state == row["state"] and causes == row["causes"], where, "état terminal incohérent")
            result[port.id, scenario.id] = TerminalValidation(state, tuple(causes), solid_bounds, services)
    return result


@dataclass(frozen=True)
class LocalClearance:
    id: str
    a_mm: np.ndarray
    b_mm: np.ndarray
    lower_mm: float

    def lower_at(self, points):
        delta = self.b_mm - self.a_mm
        relative = points - self.a_mm
        if np.any(delta):
            t = np.clip(relative @ delta / np.dot(delta, delta), 0, 1)
            relative -= t[:, None] * delta
        return np.maximum(0, self.lower_mm - np.linalg.norm(relative, axis=1))


def load_local_clearances(problem, path, evidence):
    gel = read_json(path.with_name("native-queries.json"), evidence["query_sha256"])
    require((gel["schema"], gel["frame"], gel["length_unit"], gel["inputs_sha256"])
            == ("v4.m0-native-queries/1", FRAME, "mm", evidence["inputs_sha256"]),
            path, "gel de contre-mesure différent du reçu")
    queries, measures = gel["queries"], evidence["measurements"]
    by_id = {row["id"]: row for row in measures}
    require(0 < len(queries) <= 64 and len(queries) == len(measures) == len(by_id)
            and set(by_id) == {row["id"] for row in queries}, path, "requêtes ou mesures natives incomplètes")
    continuations = {}
    for i, port in enumerate(problem.ports, 1):
        tip = port.position_mm + port.straight_mm * port.outward_axis
        continuations[f"port-{i}-continuation"] = (tip, tip + port.outward_axis)
    clearances = []
    for query in queries:
        ident = query["id"]
        if ident not in continuations and query["group"] != "local-clearance":
            continue
        a = array(query["a_mm"], (3,), ident)
        b = a if query["b_mm"] is None else array(query["b_mm"], (3,), ident)
        if ident in continuations:
            require(np.allclose([a, b], continuations[ident], rtol=0, atol=1e-12), ident,
                    "points de contre-mesure du raccord différents du contrat")
        measure = by_id[ident]
        minimum = scalar(measure["solid_set_mm"], ident)
        excluded = measure["excluded_aabb_lower_bound_mm"]
        if excluded is not None:
            minimum = min(minimum, scalar(excluded, ident))
        lower = max(0, minimum - problem.distance_tolerance_mm)
        clearances.append(LocalClearance(ident, a, b, lower))
    return tuple(clearances)


@dataclass(frozen=True)
class Reconciliation:
    problem: object
    scene: object
    occupancy: OccupancyBounds | None
    terminals: dict[tuple[str, str], TerminalValidation]
    receipt_sha256: str
    local_clearances: tuple[LocalClearance, ...] = ()


def load_reconciliation(problem, scene, path, *, expected_sha256):
    path = Path(path).resolve(strict=True)
    evidence = read_json(path, expected_sha256)
    inputs = {"problem": problem.source_sha256, "extract": scene.extract_sha256,
              "archive": scene.archive_sha256, "root": problem.root_sha256}
    require(all(inputs.values()) and evidence["inputs_sha256"] == inputs
            and evidence["schema"] == "v4.m0-native-results/1" and evidence["finalized"] is True
            and evidence["inventory"]["reference_mapping_verified"] is True
            and evidence["distance_tolerance_mm"] == problem.distance_tolerance_mm,
            path, "identité du reçu natif incompatible")
    occupancy = evidence.get("occupancy")
    return Reconciliation(problem, scene, load_occupancy(scene, path, occupancy) if occupancy else None,
                          load_terminals(problem, evidence["terminals"], path), expected_sha256,
                          load_local_clearances(problem, path, evidence))
