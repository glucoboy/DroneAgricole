"""Congés analytiques d'une polyligne orientée, en millimètres."""
from math import ceil, isfinite, pi

import numpy as np


_TANGENT_TOLERANCE = 1e-10
_ROUNDING_MM = 1e-10


class FilletError(ValueError):
    def __init__(self, code, index=None, *, required_mm=None, available_mm=None):
        self.code = code
        self.index = index
        self.required_mm = required_mm
        self.available_mm = available_mm
        detail = "" if index is None else f" (indice {index})"
        if required_mm is not None:
            detail += f" : {required_mm:.6f} mm requis, {available_mm:.6f} mm disponibles"
        super().__init__(code + detail)


def _line(a, b, port_id=None):
    line = {"kind": "segment", "a_mm": a.tolist(), "b_mm": b.tolist(),
            "length_mm": float(np.linalg.norm(b - a))}
    if port_id is not None:
        line.update(kind="terminal", port_id=port_id)
    return line


def fillet(points_mm, problem, radius_mm=None):
    """Construit les cylindres fixes et la suite de droites et d'arcs C1.

    Les points sont les intersections des droites du Wire, ports inclus.
    Une arête d'entrée ou de sortie doit fournir le retrait du congé et
    la droite terminale minimale. Les points sont conservés par l'appelant
    pour transmettre la construction Wire, dont la réouverture relève de M2.
    """
    points = np.array(points_mm, dtype=float, copy=True)
    if points.ndim != 2 or points.shape[1] != 3 or len(points) < 2 or not np.isfinite(points).all():
        raise FilletError("points_invalides")
    radius = problem.minimum_bend_radius_mm if radius_mm is None else float(radius_mm)
    if not isfinite(radius) or radius < problem.minimum_bend_radius_mm or radius <= problem.cable_radius_mm:
        raise FilletError("rayon_insuffisant")
    ports = problem.ports
    for endpoint, port in zip((0, -1), ports, strict=True):
        if port.straight_mm <= 0:
            raise FilletError("longueur_terminal_non_positive", endpoint)
        if np.linalg.norm(points[endpoint] - port.position_mm) > problem.position_tolerance_mm:
            raise FilletError("position_terminal", endpoint)
        points[endpoint] = port.position_mm

    delta = np.diff(points, axis=0)
    lengths = np.linalg.norm(delta, axis=1)
    if np.any(lengths <= _ROUNDING_MM):
        raise FilletError("segment_degenere", int(np.flatnonzero(lengths <= _ROUNDING_MM)[0]))
    directions = delta / lengths[:, None]
    for endpoint, direction in ((0, ports[0].outward_axis), (-1, -ports[1].outward_axis)):
        if np.linalg.norm(directions[endpoint] - direction) > _TANGENT_TOLERANCE:
            raise FilletError("tangente_terminal", endpoint)

    a = points.copy()
    b = points.copy()
    setbacks = np.zeros(len(points))
    arcs = {}
    for index in range(1, len(points) - 1):
        incoming, outgoing = directions[index - 1:index + 1]
        normal = np.cross(incoming, outgoing)
        sine = np.linalg.norm(normal)
        cosine = np.clip(np.dot(incoming, outgoing), -1.0, 1.0)
        if sine <= _TANGENT_TOLERANCE:
            if cosine < 0:
                raise FilletError("demi_tour_degenere", index)
            continue
        sweep = float(np.arctan2(sine, cosine))
        normal /= sine
        retreat = radius * np.tan(sweep / 2)
        setbacks[index] = retreat
        a[index] -= retreat * incoming
        b[index] += retreat * outgoing
        u = -radius * np.cross(normal, incoming)
        arcs[index] = {"kind": "arc", "a_mm": a[index].tolist(), "b_mm": b[index].tolist(),
                       "center_mm": (a[index] - u).tolist(), "u_mm": u.tolist(),
                       "axis": normal.tolist(), "sweep_rad": sweep, "radius_mm": radius,
                       "length_mm": radius * sweep}

    required = setbacks[:-1] + setbacks[1:]
    required[0] += ports[0].straight_mm
    required[-1] += ports[1].straight_mm
    for index in np.flatnonzero(required > lengths + _ROUNDING_MM):
        raise FilletError("retraits_incompatibles", int(index),
                          required_mm=float(required[index]), available_mm=float(lengths[index]))

    start, finish = problem.terminals()
    curve = [_line(*start, ports[0].id)]
    for index in range(len(lengths)):
        left = start[1] if index == 0 else b[index]
        right = finish[0] if index == len(lengths) - 1 else a[index + 1]
        if np.dot(right - left, directions[index]) > _ROUNDING_MM:
            curve.append(_line(left, right))
        if index + 1 in arcs:
            curve.append(arcs[index + 1])
    curve.append(_line(*finish, ports[1].id))
    _check_connections(curve, problem)
    return curve


def evaluate(primitive, t):
    """Positions pour une fraction scalaire ou un tableau de fractions."""
    t = np.asarray(t, dtype=float)[..., None]
    a = np.asarray(primitive["a_mm"])
    b = np.asarray(primitive["b_mm"])
    if primitive["kind"] != "arc":
        return a + t * (b - a)
    u = np.asarray(primitive["u_mm"])
    v = np.cross(primitive["axis"], u)
    angle = t * primitive["sweep_rad"]
    return primitive["center_mm"] + np.cos(angle) * u + np.sin(angle) * v


def tangent(primitive, t):
    """Tangente unitaire orientée dans le sens du parcours."""
    t = np.asarray(t, dtype=float)[..., None]
    if primitive["kind"] != "arc":
        return np.broadcast_to((np.asarray(primitive["b_mm"]) - primitive["a_mm"]) /
                               primitive["length_mm"], t.shape[:-1] + (3,))
    u = np.asarray(primitive["u_mm"])
    v = np.cross(primitive["axis"], u)
    angle = t * primitive["sweep_rad"]
    return (np.sign(primitive["sweep_rad"]) * (-np.sin(angle) * u + np.cos(angle) * v)
            / primitive["radius_mm"])


def _check_connections(curve, problem):
    tolerance = problem.position_tolerance_mm
    for index, (left, right) in enumerate(zip(curve, curve[1:])):
        if np.linalg.norm(evaluate(left, 1) - evaluate(right, 0)) > tolerance:
            raise FilletError("discontinuite_position", index)
        if np.linalg.norm(tangent(left, 1) - tangent(right, 0)) > _TANGENT_TOLERANCE:
            raise FilletError("discontinuite_tangente", index)


def sweep_bounds_mm(primitive, cable_radius_mm):
    """Bornes du disque normal balayé, y compris les faces planes."""
    start, end = evaluate(primitive, [0, 1])
    low, high = np.minimum(start, end), np.maximum(start, end)
    if primitive["kind"] != "arc":
        direction = tangent(primitive, 0)
        radial = cable_radius_mm * np.sqrt(np.maximum(0, 1 - direction**2))
        return low - radial, high + radial
    center = np.asarray(primitive["center_mm"])
    axis = np.asarray(primitive["axis"])
    u = np.asarray(primitive["u_mm"])
    v = np.cross(axis, u)
    radius = primitive["radius_mm"]
    sweep = abs(primitive["sweep_rad"])
    peak = np.mod(np.arctan2(np.sign(primitive["sweep_rad"]) * v, u), 2 * pi)
    trough = np.mod(peak + pi, 2 * pi)
    amplitude = np.hypot(u, v)
    # L'enveloppe projetée R*q ± r*hypot(q, n) croît avec q si R > r.
    low = np.where(trough <= sweep, -amplitude, low - center)
    high = np.where(peak <= sweep, amplitude, high - center)
    return (center + low - cable_radius_mm * np.hypot(low / radius, axis),
            center + high + cable_radius_mm * np.hypot(high / radius, axis))


def domain_clearance_mm(primitives, problem):
    """Minorant de garde du volume continu aux six faces du domaine."""
    low, high = problem.domain_mm
    clearance = float("inf")
    for primitive in primitives:
        a, b = sweep_bounds_mm(primitive, problem.cable_radius_mm)
        clearance = min(clearance, np.min(a - low), np.min(high - b))
    return float(clearance - problem.position_tolerance_mm)


def self_clearance(primitives, problem, *, step_mm=0.5, max_intervals=2048):
    """Vérifie l'injectivité du balayage par disques normaux.

    Sur une longueur s <= pi*R à courbure <= 1/R, la projection de
    la corde sur la tangente médiane vaut au moins 2*R*sin(s/(2*R)).
    Les deux disques normaux projettent ensemble au plus
    2*r*sin(s/(2*R)) sur cette tangente. Comme r < R, ces disques sont
    disjoints. Pour des sections plus distantes, une borne continue
    sur la distance entre leurs centres doit dépasser 2*r.
    """
    radii = [p["radius_mm"] for p in primitives if p["kind"] == "arc"]
    if not radii:
        return {"state": "FREE", "method": "axe_rectiligne", "intervals": 0}
    radius = min(radii)
    if radius <= problem.cable_radius_mm or not isfinite(step_mm) or step_mm <= 0 or max_intervals < 1:
        raise ValueError("coefficients de vérification du balayage invalides")
    local_range = pi * radius
    step = min(step_mm, local_range / 8)
    counts = [ceil(p["length_mm"] / step) for p in primitives]
    if sum(counts) > max_intervals:
        return {"state": "UNKNOWN", "method": "budget_intervalles",
                "intervals_required": sum(counts)}
    mids, covers, offsets, ids = [], [], [], []
    length = 0.0
    for index, (primitive, count) in enumerate(zip(primitives, counts, strict=True)):
        fractions = (np.arange(count) + 0.5) / count
        span = primitive["length_mm"]
        mids.extend(evaluate(primitive, fractions))
        covers.extend(np.full(count, span / (2 * count)))
        offsets.extend(length + fractions * span)
        ids.extend([index] * count)
        length += span
    mids, covers, offsets = map(np.asarray, (mids, covers, offsets))
    lower = float("inf")
    critical = None
    # Traitement par ligne pour limiter la mémoire quand un long parcours est vérifié.
    for index in range(len(mids)):
        potential = offsets - offsets[index] + covers + covers[index] >= local_range
        neighbors = np.flatnonzero(potential)
        if len(neighbors):
            gaps = np.linalg.norm(mids[neighbors] - mids[index], axis=1) - covers[neighbors] - covers[index]
            closest = int(np.argmin(gaps))
            if gaps[closest] < lower:
                lower = float(gaps[closest])
                critical = [ids[index], ids[neighbors[closest]]]
    required = 2 * problem.cable_radius_mm
    lower -= problem.distance_tolerance_mm
    return {"state": "FREE" if lower > required else "UNKNOWN",
            "method": "courbure_locale_et_couverture_arclength",
            "intervals": len(mids), "local_range_mm": local_range,
            "non_local_axis_lower_bound_mm": max(0.0, lower) if isfinite(lower) else None,
            "critical_primitive_indices": critical}
