"""Correspondance continue entre les arêtes natives et le plan analytique."""

import math

import numpy as np

from ..m1.fillets import evaluate, tangent
from .native import native, require


def norm(values):
    return float(np.linalg.norm(values))


def angle(a, b):
    return math.degrees(math.atan2(norm(np.cross(a, b)), float(np.dot(a, b))))


def world_wire(cable, wire, matrix):
    local = native.builder.effective_wire(cable)
    return local.transformShape(matrix.multiply(wire.Placement.inverse().toMatrix()), True, False)


def primitives(wire, start, tolerance):
    require(not wire.isNull() and wire.isValid() and len(wire.Wires) == 1 and not wire.isClosed(),
            "Un seul Wire ouvert et valide est requis")
    edges = list(wire.OrderedEdges)
    require(bool(edges), "Wire vide")
    start = native.vector(start)
    def endpoint_gap(edge):
        return min((edge.valueAt(t) - start).Length for t in (edge.FirstParameter, edge.LastParameter))
    if endpoint_gap(edges[-1]) < endpoint_gap(edges[0]):
        edges.reverse()
    cursor = start
    result = []
    for edge in edges:
        first, last = edge.FirstParameter, edge.LastParameter
        a, b = edge.valueAt(first), edge.valueAt(last)
        direction = 1
        if (b - cursor).Length < (a - cursor).Length:
            a, b, first, last, direction = b, a, last, first, -1
        require((a - cursor).Length <= tolerance, "Discontinuité ou départ du Wire inattendu")
        kind = edge.Curve.TypeId
        length = edge.Length
        require(math.isfinite(length) and length > tolerance, "Arête native dégénérée")
        row = {"a_mm": list(a), "b_mm": list(b), "length_mm": length}
        if kind == "Part::GeomLine":
            row["kind"] = "segment"
        elif kind == "Part::GeomCircle":
            circle = edge.Curve
            u = a - circle.Center
            direction_at_start = edge.tangentAt(first) * direction
            normal = u.cross(direction_at_start)
            normal.normalize()
            row.update(kind="arc", center_mm=list(circle.Center), axis=list(normal), u_mm=list(u),
                       sweep_rad=abs(last - first), radius_mm=circle.Radius)
        else:
            raise ValueError(f"Arête native non analytique : {kind}")
        result.append(row)
        cursor = b
    return result


def groups(rows):
    result = []
    for row in rows:
        kind = "arc" if row["kind"] == "arc" else "line"
        if kind == "line" and result and result[-1][0] == kind:
            result[-1][1].append(row)
        else:
            result.append((kind, [row]))
    return result


def line_coverage(actual, expected):
    """Compare en continu les polylignes sur leur abscisse curviligne normalisée."""
    def parameterize(rows):
        coordinates = np.array([rows[0]["a_mm"], *(row["b_mm"] for row in rows)])
        length = np.r_[0., np.cumsum([row["length_mm"] for row in rows])]
        return length / length[-1], coordinates, length[-1]
    ap, av, al = parameterize(actual)
    ep, ev, el = parameterize(expected)
    knots = np.union1d(ap, ep)
    axis_delta = np.column_stack([np.interp(knots, ap, a) - np.interp(knots, ep, e)
                                  for a, e in zip(av.T, ev.T, strict=True)])
    direction = tangent(expected[0], 0)
    return {"continuous_deviation_mm": float(np.max(np.linalg.norm(axis_delta, axis=1))),
            "length_error_mm": abs(al - el),
            "tangent_error_deg": max(angle(tangent(row, 0), direction) for row in actual + expected)}


def arc_coverage(a, e):
    u, v = np.asarray(a["u_mm"]), np.asarray(e["u_mm"])
    ac, ec = np.asarray(a["center_mm"]), np.asarray(e["center_mm"])
    an, en = np.asarray(a["axis"]), np.asarray(e["axis"])
    sweep = abs(a["sweep_rad"] - e["sweep_rad"])
    # Paramétrisation sur [0,1] bijective pour chaque arc orienté. Sinus et
    # cosinus sont 1-lipschitziens, et la vitesse sur le cercle vaut son rayon.
    bound = norm(ac - ec) + norm(u - v) + norm(np.cross(an, u) - np.cross(en, v)) + e["radius_mm"] * sweep
    return {"continuous_deviation_mm": bound, "center_error_mm": norm(ac - ec),
            "plane_angle_error_deg": angle(an, en), "sweep_error_deg": math.degrees(sweep),
            "radius_error_mm": abs(a["radius_mm"] - e["radius_mm"]),
            "length_error_mm": abs(a["length_mm"] - e["length_mm"]),
            "tangent_error_deg": max(angle(tangent(a, t), tangent(e, t)) for t in (0, 1))}


def compare(actual, expected, tolerances, required_radius):
    ag, eg = groups(actual), groups(expected)
    require([kind for kind, _ in ag] == [kind for kind, _ in eg],
            "Suite de droites et d’arcs native différente du plan")
    limits = {"continuous_deviation_mm": tolerances["position_mm"],
              "length_error_mm": tolerances["comparison_length_mm"],
              "tangent_error_deg": tolerances["comparison_angle_deg"],
              "center_error_mm": tolerances["position_mm"],
              "plane_angle_error_deg": tolerances["comparison_angle_deg"],
              "sweep_error_deg": tolerances["comparison_angle_deg"],
              "radius_error_mm": tolerances["native_radius_comparison_mm"]}
    def endpoints(rows):
        return rows[0]["a_mm"], rows[-1]["b_mm"]

    details = []
    for (kind, a), (_, e) in zip(ag, eg, strict=True):
        row = line_coverage(a, e) if kind == "line" else arc_coverage(a[0], e[0])
        endpoint_error = max(norm(np.subtract(x, y)) for x, y in zip(endpoints(a), endpoints(e), strict=True))
        require(endpoint_error <= tolerances["position_mm"], f"Extrémité de primitive différente : {endpoint_error}")
        require(all(math.isfinite(value) and value <= limits[key] for key, value in row.items()),
                f"Primitive analytique différente : {row}")
        if kind == "arc":
            require(a[0]["radius_mm"] >= required_radius - 1e-12,
                    f"Rayon impératif insuffisant : {a[0]['radius_mm']}")
            require(norm(evaluate(a[0], 1) - a[0]["b_mm"]) <= tolerances["distance_mm"],
                    "Arc natif mal orienté ou mal paramétré")
        details.append(dict(row, kind=kind, endpoint_error_mm=endpoint_error,
                            native_count=len(a), plan_count=len(e)))
    joints = [(norm(np.subtract(a["b_mm"], b["a_mm"])), angle(tangent(a, 1), tangent(b, 0)))
              for a, b in zip(actual, actual[1:])]
    require(all(gap <= tolerances["distance_mm"] and error <= tolerances["comparison_angle_deg"]
                for gap, error in joints), f"Continuité C1 native insuffisante : {joints}")
    delta = sum(row["length_mm"] for row in actual) - sum(row["length_mm"] for row in expected)
    require(abs(delta) <= tolerances["comparison_length_mm"], f"Longueur d’axe différente : {delta}")
    maxima = {key: max(row.get(key, 0.) for row in details) for key in (*limits, "endpoint_error_mm")}
    return {"pass": True, "blocks": details, "maxima": maxima, "signed_axis_length_delta_mm": delta,
            "native_max_joint_gap_mm": max((row[0] for row in joints), default=0.),
            "native_max_joint_angle_deg": max((row[1] for row in joints), default=0.),
            "coverage": "bijections par blocs, déviation uniforme bornée dans les deux sens"}
