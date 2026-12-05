"""Lecture des deux contrats V4 et des maillages globaux associés."""

from dataclasses import dataclass
from hashlib import file_digest, sha256 as hash_bytes
import json
from pathlib import Path, PurePosixPath
import re
from zipfile import ZipFile

import numpy as np


FRAME = "assembly_root"
MATRIX = "row-major_4x4_column_vector"
SELECTION = "all_visible_solid_occurrences_except_target"
MAX_ARCHIVE_BYTES = 512 * 1024**2


def require(condition, where, reason):
    if not condition:
        raise ValueError(f"{where} : {reason}")


def sha256(path):
    with Path(path).open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def digest(value, where):
    require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value),
            where, "SHA-256 hexadécimal attendu")
    return value


def read_json(path, expected=None):
    return read_hashed_json(path, expected)[0]


def read_hashed_json(path, expected=None):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, path, f"clé JSON dupliquée : {key}")
            result[key] = value
        return result

    def invalid_number(token):
        raise ValueError(f"{path} : nombre JSON non fini : {token}")

    path = Path(path)
    with path.open("rb") as stream:
        contents = stream.read()
    measured = hash_bytes(contents).hexdigest()
    if expected is not None:
        require(measured == digest(expected, path), path, "SHA-256 différent")
    return json.loads(contents, object_pairs_hook=unique, parse_constant=invalid_number), measured


def field(row, key, where):
    require(isinstance(row, dict) and key in row, where, f"champ manquant : {key}")
    return row[key]


def equal(row, key, expected, where):
    require(field(row, key, where) == expected, f"{where}.{key}", f"{expected!r} attendu")


def identifier(value, where):
    require(isinstance(value, str) and bool(value.strip()), where, "identifiant vide ou invalide")
    return value


def reference_path(value, where):
    value = identifier(value, where)
    path = PurePosixPath(value)
    require(not path.is_absolute() and ".." not in path.parts and not any(c in value for c in "\\:#"),
            where, "référence relative au dépôt attendue")
    return value


def reference(row, where):
    reference_path(field(row, "path", where), f"{where}.path")
    return digest(field(row, "sha256", where), f"{where}.sha256")


def occurrence(value, where):
    parts = identifier(value, where).split("#")
    require(len(parts) == 2, where, "référence fichier#objet attendue")
    reference_path(parts[0], where)
    identifier(parts[1], where)
    return value


def quantity(row, key, unit, where):
    item = field(row, key, where)
    label = f"{where}.{key}"
    equal(item, "unit", unit, label)
    for metadata in ("provenance", "justification", "applicability"):
        identifier(field(item, metadata, label), f"{label}.{metadata}")
    return field(item, "value", label)


def scalar(value, where, *, positive=False):
    require(type(value) in (int, float) and np.isfinite(value) and value >= 0,
            where, "nombre fini positif ou nul attendu")
    require(not positive or value > 0, where, "valeur strictement positive attendue")
    return float(value)


def array(value, shape, where):
    try:
        raw = np.asarray(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{where} : tableau numérique {shape} attendu") from error
    require(raw.shape == shape and raw.dtype.kind in "iuf", where, f"tableau numérique {shape} attendu")
    result = raw.astype(np.float64)
    require(np.isfinite(result).all(), where, "coordonnée non finie")
    result.flags.writeable = False
    return result


def rows(value, where, *, allow_empty=False):
    require(isinstance(value, list) and (allow_empty or len(value) > 0), where, "liste invalide")
    return value


def unique_ids(values, where):
    result = set()
    for value in values:
        require(value not in result, where, f"identité dupliquée : {value}")
        result.add(value)


def service_quantity(row, key, has_service, where):
    if not has_service:
        value = quantity(row, key, "mm", where) if key in row else None
        require(value is None or (type(value) in (float, int) and value == 0),
                f"{where}.{key}", "paramètre de service sans gabarit")
        return 0.
    return scalar(quantity(row, key, "mm", where), f"{where}.{key}")


@dataclass(frozen=True)
class Port:
    id: str
    position_mm: np.ndarray
    outward_axis: np.ndarray
    straight_mm: float


@dataclass(frozen=True)
class ServiceBox:
    id: str
    origin_mm: np.ndarray
    seated_mm: np.ndarray

    def bounds(self, travel_mm):
        return self.origin_mm, self.origin_mm + self.seated_mm + np.array([0, 0, travel_mm])


@dataclass(frozen=True)
class Scenario:
    id: str
    obstacle_clearance_mm: float
    service_travel_mm: float
    service_clearance_mm: float


@dataclass(frozen=True)
class Problem:
    case_id: str
    root_sha256: str
    target: str
    domain_mm: np.ndarray
    cable_radius_mm: float
    minimum_bend_radius_mm: float
    ports: tuple[Port, Port]
    service_boxes: tuple[ServiceBox, ...]
    scenarios: tuple[Scenario, ...]
    source_sha256: str | None = None
    distance_tolerance_mm: float = 1e-6
    volume_tolerance_mm3: float = 1e-6
    position_tolerance_mm: float = 1e-6

    def scenario(self, scenario_id):
        for scenario in self.scenarios:
            if scenario.id == scenario_id:
                return scenario
        raise ValueError(f"Scénario inconnu : {scenario_id}")

    def terminals(self):
        """Paires orientées dans le sens départ → arrivée, sans quantification."""
        departure, arrival = self.ports
        return ((departure.position_mm, departure.position_mm + departure.straight_mm * departure.outward_axis),
                (arrival.position_mm + arrival.straight_mm * arrival.outward_axis, arrival.position_mm))


def load_problem(path, *, expected_sha256=None):
    data, source_sha256 = read_hashed_json(path, expected_sha256)
    equal(data, "schema", "v4.routing-problem/1", "problem")
    scene = field(data, "scene", "problem")
    for key, value in (("frame", FRAME), ("length_unit", "mm"), ("matrix_convention", MATRIX),
                       ("obstacle_selection", SELECTION)):
        equal(scene, key, value, "scene")
    entry = reference_path(field(scene, "entry", "scene"), "scene.entry")
    reference(field(scene, "closure", "scene"), "scene.closure")
    root_hash = digest(field(scene, "root_sha256", "scene"), "scene.root_sha256")
    domain = array(quantity(scene, "domain_box_mm", "mm", "scene"), (2, 3), "scene.domain_box_mm")
    require(np.all(domain[0] < domain[1]), "scene.domain_box_mm", "bornes inversées ou domaine vide")

    cable = field(data, "cable", "problem")
    target = occurrence(field(cable, "occurrence", "cable"), "cable.occurrence")
    require(target.split("#")[0] == entry, "cable.occurrence", "occurrence hors de la racine")
    occurrence(field(cable, "definition", "cable"), "cable.definition")
    reference(field(cable, "physical_graph", "cable"), "cable.physical_graph")
    ports = []
    for index, row in enumerate(rows(field(cable, "ports", "cable"), "cable.ports")):
        where = f"cable.ports[{index}]"
        axis = array(quantity(row, "outward_axis", "1", where), (3,), f"{where}.outward_axis")
        require(abs(np.linalg.norm(axis) - 1) <= 1e-10, f"{where}.outward_axis", "axe unitaire attendu")
        ports.append(Port(identifier(field(row, "id", where), where),
                          array(quantity(row, "position_mm", "mm", where), (3,), f"{where}.position_mm"),
                          axis,
                          scalar(quantity(row, "terminal_straight_min_mm", "mm", where), where)))
    require(len(ports) == 2, "cable.ports", "deux ports orientés attendus")
    unique_ids((port.id for port in ports), "cable.ports")

    constraints = field(data, "constraints", "problem")
    equal(constraints, "allowed_contacts", [], "constraints")
    equal(constraints, "retentions", [], "constraints")
    for key, unit in (("position_tolerance_mm", "mm"), ("angle_tolerance_deg", "deg"),
                      ("distance_tolerance_mm", "mm"), ("volume_tolerance_mm3", "mm³")):
        scalar(quantity(constraints, key, unit, "constraints"), key, positive=True)
    length = quantity(constraints, "length_bounds_mm", "mm", "constraints")
    if length is not None:
        low, high = array(length, (2,), "constraints.length_bounds_mm")
        require(0 <= low <= high, "constraints.length_bounds_mm", "bornes de longueur invalides")

    params = field(data, "cable_parameters", "problem")
    diameter = scalar(quantity(params, "outer_diameter_mm", "mm", "cable_parameters"),
                      "outer_diameter_mm", positive=True)
    bend = scalar(quantity(params, "minimum_bend_radius_mm", "mm", "cable_parameters"),
                  "minimum_bend_radius_mm", positive=True)
    margin = scalar(quantity(params, "obstacle_clearance_mm", "mm", "cable_parameters"),
                    "obstacle_clearance_mm")
    service_boxes = []
    volumes = quantity(data, "forbidden_volumes", "mm", "problem")
    for index, row in enumerate(rows(volumes, "forbidden_volumes", allow_empty=True)):
        where = f"forbidden_volumes[{index}]"
        direction = array(field(row, "direction", where), (3,), f"{where}.direction")
        require(np.array_equal(direction, [0, 0, 1]), f"{where}.direction", "seul le balayage +Z est pris en charge")
        size = array(field(row, "size_seated_mm", where), (3,), f"{where}.size_seated_mm")
        require(np.all(size > 0), f"{where}.size_seated_mm", "dimensions strictement positives attendues")
        service_boxes.append(ServiceBox(identifier(field(row, "id", where), where),
                                        array(field(row, "origin_mm", where), (3,), f"{where}.origin_mm"), size))
    unique_ids((box.id for box in service_boxes), "forbidden_volumes")

    scenarios = []
    for index, row in enumerate(rows(field(data, "scenarios", "problem"), "scenarios")):
        where = f"scenarios[{index}]"
        obstacle_margin = margin
        if isinstance(row, dict) and "obstacle_clearance_mm" in row:
            obstacle_margin = scalar(quantity(row, "obstacle_clearance_mm", "mm", where),
                                     f"{where}.obstacle_clearance_mm")
        scenarios.append(Scenario(identifier(field(row, "id", where), where), obstacle_margin,
                                  service_quantity(row, "service_travel_mm", service_boxes, where),
                                  service_quantity(row, "service_clearance_mm", service_boxes, where)))
    unique_ids((scenario.id for scenario in scenarios), "scenarios")
    sources = field(field(data, "physical_sources", "problem"), "data", "physical_sources")
    require(isinstance(sources, dict), "physical_sources.data", "objet attendu")
    for key, row in sources.items():
        where = f"physical_sources.data.{key}"
        if field(row, "classification", where) == "INCONNUE":
            require(field(row, "value", where) is None, where, "donnée inconnue à conserver à null")
    return Problem(identifier(field(data, "case_id", "problem"), "problem.case_id"), root_hash,
                   target, domain, diameter / 2, bend, tuple(ports), tuple(service_boxes), tuple(scenarios),
                   source_sha256, constraints["distance_tolerance_mm"]["value"],
                   constraints["volume_tolerance_mm3"]["value"], constraints["position_tolerance_mm"]["value"])


@dataclass(frozen=True)
class Mesh:
    id: str
    occurrence: str
    definition: str
    brep_sha256: str
    world_matrix: np.ndarray
    vertices: np.ndarray
    triangles: np.ndarray


@dataclass(frozen=True)
class Scene:
    deflection_mm: float
    meshes: tuple[Mesh, ...]
    extract_sha256: str | None = None
    archive_sha256: str | None = None


def load_scene(problem, extract_path, mesh_path, *, expected_extract_sha256=None):
    extract, extract_sha256 = read_hashed_json(extract_path, expected_extract_sha256)
    for key, value in (("schema", "v4.routing-obstacles/1"), ("frame", FRAME),
                       ("length_unit", "mm"), ("root_sha256", problem.root_sha256)):
        equal(extract, key, value, "extract")
    if "finalized" in extract:
        require(extract["finalized"] is True, "extract.finalized", "extraction inachevée")
    if "matrix_convention" in extract:
        equal(extract, "matrix_convention", MATRIX, "extract")
    deflection = scalar(field(extract, "deflection_mm", "extract"), "extract.deflection_mm", positive=True)
    expected_hash = digest(field(extract, "mesh_sha256", "extract"), "extract.mesh_sha256")
    obstacle_rows = rows(field(extract, "obstacles", "extract"), "extract.obstacles")
    names = [identifier(field(row, "mesh", "extract.obstacles"), "extract.obstacles.mesh")
             for row in obstacle_rows]
    unique_ids(names, "extract.obstacles.mesh")
    require(all(re.fullmatch(r"[A-Za-z0-9_-]+", name) for name in names),
            "extract.obstacles.mesh", "nom de tableau non sûr")
    expected_members = {f"{name}_{suffix}.npy" for name in names for suffix in ("vertices", "triangles")}
    meshes = []
    with Path(mesh_path).open("rb") as stream:
        require(file_digest(stream, "sha256").hexdigest() == expected_hash,
                "NPZ", "SHA-256 différent de extract.mesh_sha256")
        stream.seek(0)
        with ZipFile(stream) as archive:
            members = archive.infolist()
            require(len(members) == len(expected_members) and set(archive.namelist()) == expected_members,
                    "NPZ", "inventaire des tableaux différent ou membre dupliqué")
            require(sum(member.file_size for member in members) <= MAX_ARCHIVE_BYTES,
                    "NPZ", "budget de décompression dépassé")
        stream.seek(0)
        with np.load(stream, allow_pickle=False) as archive:
            for name, row in zip(names, obstacle_rows, strict=True):
                where = f"extract.obstacles[{name}]"
                key = occurrence(field(row, "occurrence", where), f"{where}.occurrence")
                require(key != problem.target, where, "occurrence cible présente dans les obstacles")
                require(key.split("#")[0] == problem.target.split("#")[0], where, "obstacle hors de la racine")
                definition = occurrence(field(row, "definition", where), f"{where}.definition")
                brep = digest(field(row, "brep_sha256", where), f"{where}.brep_sha256")
                world = array(field(row, "world_matrix", where), (16,), f"{where}.world_matrix").reshape(4, 4)
                rotation = world[:3, :3]
                require(np.array_equal(world[3], [0, 0, 0, 1])
                        and np.allclose(rotation.T @ rotation, np.eye(3), atol=1e-7, rtol=0)
                        and abs(np.linalg.det(rotation) - 1) <= 1e-7,
                        f"{where}.world_matrix", "transformation rigide homogène attendue")
                vertices = archive[name + "_vertices"]
                triangles = archive[name + "_triangles"]
                require(vertices.dtype.kind == "f" and vertices.ndim == 2 and vertices.shape[1] == 3
                        and len(vertices) > 0 and np.isfinite(vertices).all(),
                        f"{name}_vertices", "sommets globaux finis Nx3 attendus")
                require(triangles.dtype.kind in "iu" and triangles.ndim == 2 and triangles.shape[1] == 3
                        and len(triangles) > 0 and triangles.min() >= 0 and triangles.max() < len(vertices),
                        f"{name}_triangles", "indices entiers Mx3 hors limites ou forme invalide")
                vertices.flags.writeable = False
                triangles.flags.writeable = False
                meshes.append(Mesh(name, key, definition, brep, world, vertices, triangles))
    unique_ids((mesh.occurrence for mesh in meshes), "extract.obstacles.occurrence")
    return Scene(deflection, tuple(meshes), extract_sha256, expected_hash)
