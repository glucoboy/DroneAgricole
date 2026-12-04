"""Requêtes de dégagement du câble dans l'espace tessellé de V4."""

from dataclasses import dataclass
from enum import IntEnum
import math

import numpy as np
import open3d as o3d
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from .inputs import array, require, scalar
from .reconciliation import TerminalValidation


class State(IntEnum):
    UNKNOWN = 0
    FREE = 1
    BLOCKED = 2


SOLID = 1
SERVICE = 2
DOMAIN = 4
PROXY = 8
SUBDIVISION = 16
NATIVE_BOUND = 32
CAUSES = {SOLID: "solid", SERVICE: "service", DOMAIN: "domain",
          PROXY: "unresolved_mesh_interior", SUBDIVISION: "subdivision_budget_or_tolerance",
          NATIVE_BOUND: "unresolved_native_distance_bound"}
MAX_BATCH = 32_768
MAX_COMPONENT_PAIR_CHECKS = 20_000_000


def causes(mask):
    return tuple(name for bit, name in CAUSES.items() if mask & bit)


def box_distance(points, low, high):
    return np.linalg.norm(np.maximum(np.maximum(low - points, points - high), 0), axis=-1)


def triangles_to_scene(scene, vertices, faces):
    return scene.add_triangles(o3d.core.Tensor(vertices, dtype=o3d.core.Dtype.Float32),
                               o3d.core.Tensor(faces, dtype=o3d.core.Dtype.UInt32))


def face_components(vertices, faces):
    # Soudure exacte : aucun déplacement de sommet et aucun rayon de fusion.
    vertices, remap = np.unique(vertices, axis=0, return_inverse=True)
    faces = remap[faces]
    starts = faces.ravel()
    ends = faces[:, [1, 2, 0]].ravel()
    graph = coo_matrix((np.ones(len(starts), np.uint8), (starts, ends)),
                       shape=(len(vertices), len(vertices))).tocsr()
    _, labels = connected_components(graph, directed=False)
    # Un scalaire par arête orientée permet de compter les incidences en O(E log E).
    stride = np.uint64(len(vertices))
    edges = np.minimum(starts, ends).astype(np.uint64) * stride + np.maximum(starts, ends).astype(np.uint64)
    edges, counts = np.unique(edges, return_counts=True)
    invalid_vertices = (edges[counts != 2] // stride).astype(np.intp)
    invalid_labels = set(labels[invalid_vertices])
    face_labels = labels[faces[:, 0]]
    ordered = np.argsort(face_labels, kind="stable")
    cuts = np.flatnonzero(np.diff(face_labels[ordered])) + 1
    for group in np.split(ordered, cuts):
        used, indices = np.unique(faces[group], return_inverse=True)
        yield vertices[used], indices.reshape(-1, 3), face_labels[group[0]] in invalid_labels


def intersection_audit(mesh, vertices, faces, remaining):
    """Partition spatiale recouvrante de la détection Open3D, à coût borné."""
    triangle_vertices = vertices[faces]
    low, high = triangle_vertices.min(axis=1), triangle_vertices.max(axis=1)
    del triangle_vertices
    stack = [(np.arange(len(faces)), 0)]
    while stack:
        indices, depth = stack.pop()
        count = len(indices)
        if count <= 128:
            pairs = count * (count - 1) // 2
            if pairs > remaining:
                return "intersection_budget", remaining
            remaining -= pairs
            mesh.triangles = o3d.utility.Vector3iVector(faces[indices])
            if mesh.is_self_intersecting():
                return "self_intersection", remaining
            continue
        centers = (low[indices] + high[indices]) / 2
        for axis in np.argsort(np.ptp(centers, axis=0))[::-1]:
            split = np.median(centers[:, axis])
            left = indices[low[indices, axis] <= split]
            right = indices[high[indices, axis] >= split]
            if max(len(left), len(right)) < count * 0.98:
                stack.extend(((left, depth + 1), (right, depth + 1)))
                break
        else:
            return "intersection_partition", remaining
        if depth >= 40:
            return "intersection_partition", remaining
    return "closed", remaining


def has_volume(vertices, oriented_faces):
    p, q, r = (vertices[oriented_faces].astype(float) - vertices[0]).transpose(1, 0, 2)
    triple = np.einsum("ij,ij->i", p, np.cross(q, r))
    roundoff = 64 * np.finfo(float).eps * np.max(np.ptp(vertices, axis=0))**3
    return abs(np.sum(triple)) > roundoff * len(oriented_faces)


@dataclass(frozen=True)
class Component:
    mesh_id: str
    low: np.ndarray
    high: np.ndarray
    triangles: int
    topology: str
    ray_scene: object = None


@dataclass(frozen=True)
class PointResult:
    state: State
    causes: tuple[str, ...]
    solid_surface_mm: float
    nearest_mesh: str
    inside_closed: bool
    solid_mesh_set_mm: float
    proxy_distance_mm: float
    service_set_mm: dict[str, float]
    domain_slack_mm: float
    free_slack_mm: float
    native_solid_bounds_mm: tuple[float, float] | None = None
    native_union_lower_mm: float | None = None


@dataclass(frozen=True)
class PrimitiveResult:
    state: State
    causes: tuple[str, ...]
    samples: int
    location_mm: tuple[float, float, float] | None = None
    unresolved_intervals: tuple[tuple[float, float], ...] = ()


@dataclass(frozen=True)
class Samples:
    points: np.ndarray
    surface_mm: np.ndarray
    geometry_id: np.ndarray
    inside: np.ndarray
    proxy_mm: np.ndarray
    domain_slack_mm: np.ndarray
    model_surface_mm: np.ndarray
    native_lower_mm: np.ndarray | None
    native_upper_mm: np.ndarray | None
    native_union_lower_mm: np.ndarray | None

    @property
    def solid_set_mm(self):
        return np.where(self.inside, 0, self.model_surface_mm)


class Geometry:
    def __init__(self, problem, scene, *, mesh_review_band_mm=None, threads=4,
                 intersection_pair_budget=300_000_000, reconciliation=None):
        self.problem = problem
        self.scene = scene
        self.threads = threads
        require(reconciliation is None or (reconciliation.problem is problem and reconciliation.scene is scene),
                "geometry", "reçu chargé pour un autre problème ou une autre scène")
        self.reconciliation = reconciliation
        self._native_bounds = reconciliation.occupancy if reconciliation else None
        self._native_surface = None
        self._native_mesh = None
        self.mesh_review_band_mm = scalar(scene.deflection_mm if mesh_review_band_mm is None
                                          else mesh_review_band_mm, "mesh_review_band_mm")
        self.surfaces = o3d.t.geometry.RaycastingScene(nthreads=threads)
        self.components = []
        self.geometry_ids = {}
        self.triangle_count = 0
        scale = np.max(np.abs(problem.domain_mm))
        remaining = intersection_pair_budget
        for mesh in scene.meshes:
            scale = max(scale, np.max(np.abs(mesh.vertices)))
            with np.errstate(over="ignore"):
                rounded = mesh.vertices.astype(np.float32)
            require(np.isfinite(rounded).all(), mesh.id, "sommets hors de la plage Float32")
            components = [(vertices, faces, open_edges, vertices.min(axis=0).astype(float),
                           vertices.max(axis=0).astype(float))
                          for vertices, faces, open_edges in face_components(rounded, mesh.triangles)]
            lows = np.asarray([part[3] for part in components])
            highs = np.asarray([part[4] for part in components])
            valid_vertices = []
            valid_triangles = []
            offset = 0
            for vertices, faces, open_edges, low, high in components:
                a, b, c = vertices[faces].astype(float).transpose(1, 0, 2)
                valid_faces = np.any(np.cross(b - a, c - a) != 0, axis=1)
                topology = "open_or_nonmanifold_edges"
                if not valid_faces.all():
                    topology = "degenerate_faces"
                elif not open_edges:
                    contains = np.all(lows >= low, axis=1) & np.all(highs <= high, axis=1)
                    contained = np.all(lows <= low, axis=1) & np.all(highs >= high, axis=1)
                    if np.count_nonzero(contains | contained) > 1:
                        # Une coque interne peut borner un vide du même solide.
                        # L'index NPZ ne permet pas de choisir entre cavité et composé.
                        topology = "nested_shells"
                    else:
                        legacy = o3d.geometry.TriangleMesh(o3d.utility.Vector3dVector(vertices),
                                                          o3d.utility.Vector3iVector(faces))
                        if not legacy.is_vertex_manifold():
                            topology = "nonmanifold_vertices"
                        elif not legacy.orient_triangles():
                            topology = "nonorientable_shell"
                        elif not has_volume(vertices, np.asarray(legacy.triangles)):
                            topology = "zero_or_unresolved_volume"
                        else:
                            budget = min(remaining, MAX_COMPONENT_PAIR_CHECKS)
                            topology, unused = intersection_audit(legacy, vertices, faces, budget)
                            remaining -= budget - unused
                ray_scene = None
                if topology == "closed":
                    ray_scene = o3d.t.geometry.RaycastingScene(nthreads=threads)
                    triangles_to_scene(ray_scene, vertices, faces)
                self.components.append(Component(mesh.id, low, high, len(faces), topology, ray_scene))
                if valid_faces.any():
                    valid_vertices.append(vertices)
                    valid_triangles.append(faces[valid_faces] + offset)
                    offset += len(vertices)
            if valid_triangles:
                if self._native_bounds and self._native_bounds.occurrence == mesh.occurrence:
                    # Les triangles restent disponibles pour la comparaison de surfaces.
                    self._native_surface = o3d.t.geometry.RaycastingScene(nthreads=threads)
                    triangles_to_scene(self._native_surface, np.concatenate(valid_vertices), np.concatenate(valid_triangles))
                    self._native_mesh = mesh.id
                else:
                    scene_id = triangles_to_scene(self.surfaces, np.concatenate(valid_vertices),
                                                  np.concatenate(valid_triangles))
                    self.geometry_ids[scene_id] = mesh.id
            self.triangle_count += len(mesh.triangles)
        self._has_model_surfaces = bool(self.geometry_ids)
        require(self._has_model_surfaces or self._native_surface is not None, "geometry",
                "aucun triangle surfacique exploitable")
        if self._native_bounds:
            require(self._native_surface is not None, "geometry", "occurrence bornée sans triangles de diagnostic")
            self._native_geometry_id = max(self.geometry_ids, default=-1) + 1
            self.geometry_ids[self._native_geometry_id] = self._native_mesh
        self.audit_pairs = intersection_pair_budget - remaining
        # Garde de travail du calcul Float32, corroborée localement par les essais.
        # Elle ne certifie ni le moteur d'intersection ni l'écart de tessellation.
        self.numeric_mm = max(1e-6, 32 * np.finfo(np.float32).eps * max(1, float(scale)))
        self._closed = tuple(part for part in self.components
                             if part.topology == "closed" and part.mesh_id != self._native_mesh)
        self._proxies = tuple(sorted((part for part in self.components
                                      if part.topology != "closed" and part.mesh_id != self._native_mesh),
                                     key=lambda part: -np.prod(part.high - part.low)))

    def service_bounds(self, scenario_id):
        scenario = self.problem.scenario(scenario_id)
        return {box.id: box.bounds(scenario.service_travel_mm)
                for box in self.problem.service_boxes}

    def sample(self, points):
        points = np.asarray(points, dtype=float)
        require(points.ndim == 2 and points.shape[1] == 3 and 0 < len(points) <= MAX_BATCH
                and np.isfinite(points).all() and np.max(np.abs(points)) < np.finfo(np.float32).max / 4,
                "sample", "lot de points dans la plage Float32 attendu")
        tensor = o3d.core.Tensor(points, dtype=o3d.core.Dtype.Float32)
        if self._has_model_surfaces:
            nearest = self.surfaces.compute_closest_points(tensor, nthreads=self.threads)
            model_surface = np.linalg.norm(nearest["points"].numpy().astype(float) - points, axis=1)
            ids = nearest["geometry_ids"].numpy()
            require(np.all(np.isfinite(model_surface)) and all(int(key) in self.geometry_ids for key in np.unique(ids)),
                    "sample", "distance ou géométrie Open3D indéterminée")
        else:
            model_surface = np.full(len(points), np.inf)
            ids = np.full(len(points), -1)
        surface = model_surface
        native_lower = native_upper = None
        native_union_lower = None
        if self.reconciliation and self.reconciliation.local_clearances:
            native_union_lower = np.zeros(len(points))
            for measured in self.reconciliation.local_clearances:
                np.maximum(native_union_lower, measured.lower_at(points), out=native_union_lower)
        if self._native_bounds:
            native_lower, native_upper = self._native_bounds.sample(points)
            nearest_native = self._native_surface.compute_closest_points(tensor, nthreads=self.threads)
            diagnostic = np.linalg.norm(nearest_native["points"].numpy().astype(float) - points, axis=1)
            require(np.isfinite(diagnostic).all(), "sample", "distance diagnostique Open3D indéterminée")
            ids = np.where(diagnostic < model_surface, self._native_geometry_id, ids)
            surface = np.minimum(model_surface, diagnostic)
        inside = np.zeros(len(points), dtype=bool)
        batch_low, batch_high = points.min(axis=0), points.max(axis=0)
        for component in self._closed:
            if (np.any(component.low - self.numeric_mm > batch_high)
                    or np.any(component.high + self.numeric_mm < batch_low)):
                continue
            bound = (~inside & np.all(points >= component.low - self.numeric_mm, axis=1)
                     & np.all(points <= component.high + self.numeric_mm, axis=1))
            if np.any(bound):
                query = o3d.core.Tensor(points[bound], dtype=o3d.core.Dtype.Float32)
                inside[bound] = component.ray_scene.compute_occupancy(
                    query, nthreads=self.threads, nsamples=3).numpy() == 1
        proxy = np.full(len(points), np.inf)
        for component in self._proxies:
            if not np.any(proxy > 0):
                break
            bound = np.maximum(np.maximum(component.low - points, points - component.high), 0)
            useful = np.max(bound, axis=1) < proxy
            proxy[useful] = np.minimum(proxy[useful], np.linalg.norm(bound[useful], axis=1))
        domain = np.min(np.minimum(points - self.problem.domain_mm[0],
                                   self.problem.domain_mm[1] - points), axis=1)
        return Samples(points, surface, ids, inside, proxy, domain - self.problem.cable_radius_mm,
                       model_surface, native_lower, native_upper, native_union_lower)

    def classify(self, samples, scenario_id, coverage_mm=0):
        """Couvre des boules de rayon coverage_mm autour des échantillons."""
        scenario = self.problem.scenario(scenario_id)
        radius = self.problem.cable_radius_mm
        margin = radius + scenario.obstacle_clearance_mm
        service = {key: box_distance(samples.points, *bounds)
                   for key, bounds in self.service_bounds(scenario_id).items()}
        margin_service = radius + scenario.service_clearance_mm
        service_slack = np.minimum.reduce(tuple(service.values())) - margin_service if service else np.full(
            len(samples.points), np.inf)
        mesh_slack = samples.solid_set_mm - margin
        proxy_slack = samples.proxy_mm - margin
        mesh_guard = self.numeric_mm + self.mesh_review_band_mm
        # Un témoin trop proche d'un triangle suffit, même si sa composante est ouverte.
        # Un intérieur fermé a une distance à l'ensemble égale à zéro.
        blocked = ((mesh_slack + mesh_guard + coverage_mm < 0).astype(np.uint8) * SOLID
                   | (service_slack + self.numeric_mm + coverage_mm < 0).astype(np.uint8) * SERVICE
                   | (samples.domain_slack_mm + self.numeric_mm + coverage_mm < 0).astype(np.uint8) * DOMAIN)
        slacks = ((SOLID, mesh_slack - mesh_guard), (PROXY, proxy_slack - mesh_guard),
                  (SERVICE, service_slack - self.numeric_mm),
                  (DOMAIN, samples.domain_slack_mm - self.numeric_mm))
        if samples.native_lower_mm is not None:
            blocked |= ((samples.native_upper_mm + self.numeric_mm + coverage_mm < margin).astype(np.uint8) * SOLID)
            slacks += ((NATIVE_BOUND, samples.native_lower_mm - margin - self.numeric_mm),)
        if samples.native_union_lower_mm is not None:
            native_slack = samples.native_union_lower_mm - margin - self.numeric_mm
            native_free = native_slack > coverage_mm
            # La borne de l'union native couvre aussi les occurrences dont le
            # maillage est indéterminé, sur la seule région prouvée par cette borne.
            blocked[native_free] &= SERVICE | DOMAIN
            slacks = tuple((code, np.where(native_free, native_slack, slack))
                           if code in (SOLID, PROXY, NATIVE_BOUND) else (code, slack) for code, slack in slacks)
        undecided = np.zeros(len(samples.points), dtype=np.uint8)
        for code, slack in slacks:
            undecided[slack <= coverage_mm] |= code
        state = np.where(blocked != 0, State.BLOCKED,
                         np.where(undecided == 0, State.FREE, State.UNKNOWN)).astype(np.uint8)
        free_slack = np.minimum.reduce([slack for _, slack in slacks])
        return state, np.where(blocked != 0, blocked, undecided), free_slack, service

    def point_query(self, point_mm, scenario_id):
        point = array(point_mm, (3,), "point_mm")
        samples = self.sample(point[None, :])
        state, reason, slack, service = self.classify(samples, scenario_id)
        return PointResult(State(state[0]), causes(reason[0]), float(samples.surface_mm[0]),
                           self.geometry_ids[int(samples.geometry_id[0])], bool(samples.inside[0]),
                           float(samples.solid_set_mm[0]), float(samples.proxy_mm[0]),
                           {key: float(values[0]) for key, values in service.items()},
                           float(samples.domain_slack_mm[0]), float(slack[0]),
                           None if samples.native_lower_mm is None else
                           (float(samples.native_lower_mm[0]), float(samples.native_upper_mm[0])),
                           None if samples.native_union_lower_mm is None else float(samples.native_union_lower_mm[0]))

    def terminal_query(self, port_id, scenario_id):
        self._port(port_id)
        self.problem.scenario(scenario_id)
        if self.reconciliation is None:
            return TerminalValidation("UNKNOWN", ("missing_native_terminal_receipt",), (0., math.inf), {})
        return self.reconciliation.terminals[port_id, scenario_id]

    def _port(self, port_id):
        for port in self.problem.ports:
            if port.id == port_id:
                return port
        raise ValueError(f"Port inconnu : {port_id}")

    def terminal_join_query(self, port_id, scenario_id, *, straight_mm=None, center_mm=None,
                            axis=None, sweep_rad=None):
        """Contrôle depuis la face intérieure, en sens sortant pour chacun des ports."""
        terminal = self.terminal_query(port_id, scenario_id)
        if terminal.state != "FREE":
            return PrimitiveResult(State[terminal.state], terminal.causes, 0)
        port = self._port(port_id)
        tip = port.position_mm + port.straight_mm * port.outward_axis
        if straight_mm is not None:
            require(center_mm is None and axis is None and sweep_rad is None, "raccord", "une seule primitive attendue")
            length = scalar(straight_mm, "raccord.straight_mm", positive=True)
            return self.segment_query(tip, tip + length * port.outward_axis, scenario_id)
        center = array(center_mm, (3,), "raccord.center_mm")
        normal = array(axis, (3,), "raccord.axis")
        u = tip - center
        radius = np.linalg.norm(u)
        require(radius >= self.problem.minimum_bend_radius_mm, "raccord", "rayon de courbure insuffisant")
        require(type(sweep_rad) in (float, int) and 0 < abs(sweep_rad) <= 2 * math.pi,
                "raccord", "angle de raccord invalide")
        tangent = np.sign(sweep_rad) * np.cross(normal, u) / radius
        require(np.allclose(tangent, port.outward_axis, rtol=0, atol=1e-10), "raccord", "tangente non continue")
        return self.arc_query(center, u, normal, sweep_rad, scenario_id)

    def segment_query(self, a_mm, b_mm, scenario_id, *, tolerance_mm=0.025, max_samples=1025):
        a = array(a_mm, (3,), "a_mm")
        b = array(b_mm, (3,), "b_mm")
        length = np.linalg.norm(b - a)
        if length == 0:
            result = self.point_query(a, scenario_id)
            return PrimitiveResult(result.state, result.causes, 1, tuple(a))
        return self._subdivide(lambda t: a + t[:, None] * (b - a),
                               lambda dt: length * dt / 2, scenario_id, tolerance_mm, max_samples)

    def arc_query(self, center_mm, u_mm, axis, sweep_rad, scenario_id, *, tolerance_mm=0.025,
                  max_samples=1025):
        """Arc de centre donné, vecteur initial u, axe unitaire et angle signé."""
        center = array(center_mm, (3,), "center_mm")
        u = array(u_mm, (3,), "u_mm")
        normal = array(axis, (3,), "axis")
        radius = np.linalg.norm(u)
        require(radius > 0 and abs(np.linalg.norm(normal) - 1) <= 1e-10
                and abs(np.dot(normal, u)) <= 1e-10 * radius, "arc", "axe unitaire et orthogonal au rayon")
        require(type(sweep_rad) in (float, int) and 0 < abs(sweep_rad) <= 2 * math.pi,
                "sweep_rad", "arc de longueur angulaire dans ]0, 2π] attendu")
        v = np.cross(normal, u)

        def evaluate(t):
            angles = sweep_rad * t[:, None]
            return center + np.cos(angles) * u + np.sin(angles) * v

        # La distance maximale du milieu de l'arc à l'arc est la corde
        # vers une extrémité. Cette borne inclut la flèche et vaut aussi pour
        # un intervalle dont l'angle atteint 2π.
        return self._subdivide(evaluate, lambda dt: 2 * radius * np.sin(abs(sweep_rad) * dt / 4),
                               scenario_id, tolerance_mm, max_samples)

    def _subdivide(self, evaluate, cover, scenario_id, tolerance_mm, max_samples):
        scalar(tolerance_mm, "tolerance_mm", positive=True)
        require(type(max_samples) is int and 3 <= max_samples <= MAX_BATCH, "max_samples", "budget de 3 à 32768")
        endpoints = evaluate(np.array([0.0, 1.0]))
        state, reasons, _, _ = self.classify(self.sample(endpoints), scenario_id)
        blocked = np.flatnonzero(state == State.BLOCKED)
        if len(blocked):
            index = blocked[0]
            return PrimitiveResult(State.BLOCKED, causes(reasons[index]), 2, tuple(endpoints[index]))
        unresolved = []
        reason = 0
        used = 2
        intervals = [(0.0, 1.0)]
        while intervals:
            if used + len(intervals) > max_samples:
                unresolved.extend(intervals)
                reason |= SUBDIVISION
                break
            left, right = np.asarray(intervals).T
            mid = (left + right) / 2
            points = evaluate(mid)
            radii = cover(right - left)
            samples = self.sample(points)
            state, sample_reasons, _, _ = self.classify(samples, scenario_id)
            used += len(points)
            blocked = np.flatnonzero(state == State.BLOCKED)
            if len(blocked):
                index = blocked[0]
                return PrimitiveResult(State.BLOCKED, causes(sample_reasons[index]), used, tuple(points[index]))
            covered, coverage_reasons, _, _ = self.classify(samples, scenario_id, coverage_mm=radii)
            intervals = []
            for i in np.flatnonzero(covered != State.FREE):
                if radii[i] <= tolerance_mm:
                    unresolved.append((float(left[i]), float(right[i])))
                    reason |= int(coverage_reasons[i])
                    continue
                intervals.extend(((left[i], mid[i]), (mid[i], right[i])))
        return PrimitiveResult(State.UNKNOWN if unresolved else State.FREE, causes(reason), used,
                               unresolved_intervals=tuple(unresolved))
