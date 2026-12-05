"""Contre-mesure OCCT sur une copie de D.0, indépendante du noyau M0."""

import argparse
from dataclasses import dataclass
import math
import os
from pathlib import Path
import sys
from time import perf_counter

from electromechanical_engine.v4.p0_b.native_roundtrip import peak_working_set
from electromechanical_engine.v4.p0_c_bis import native as exchange


reference = exchange.reference
native = reference.native
read = exchange.read
publish = exchange.publish
require = exchange.require
sha256 = exchange.sha256
value = exchange.value

NATIVE_BYTES = 4 * (1 << 30)
NATIVE_SECONDS = 360
MAX_QUERIES = 64


def budget(start):
    require(perf_counter() - start < NATIVE_SECONDS, "Budget OCCT de temps épuisé")
    require(peak_working_set() <= NATIVE_BYTES, "Budget OCCT de mémoire dépassé")


def box_gap(left, right):
    return math.dist([max(0, l0 - r1, r0 - l1) for l0, l1, r0, r1 in zip(*left, *right)],
                     (0, 0, 0))


def workspace_hashes(sealed):
    active = {name: sha256(reference.guard.inside(reference.WORKSPACE, reference.WORKSPACE / name))
              for name in sorted(sealed)}
    require(reference.closure_hashes(reference.SEALED, sealed) == sealed, "Scellé D.0 altéré")
    return active


@dataclass(frozen=True)
class Obstacle:
    occurrence: str
    index: int
    shape: object
    boundary: object
    bounds: list


def partition(occurrence, shape):
    for index, solid in enumerate(shape.Solids):
        require(solid.Shells, f"Coque BRep absente : {occurrence}/{index}")
        boundary = solid.Shells[0] if len(solid.Shells) == 1 else native.Part.makeCompound(solid.Shells)
        yield Obstacle(occurrence, index, solid, boundary, native.bounds(solid))


def verify_inventory(problem, extracted, archive_path, records, shapes, links):
    inventory = exchange.occurrence_inventory(problem, records, shapes)
    scene = problem["scene"]
    require((extracted["schema"], extracted["frame"], extracted["length_unit"], extracted["root_sha256"])
            == ("v4.routing-obstacles/1", scene["frame"], scene["length_unit"], scene["root_sha256"]),
            "Index de la scène différent du contrat")
    require(sha256(archive_path) == extracted["mesh_sha256"], "Archive maillage différente de l’index")
    target = problem["cable"]["occurrence"]
    require(target in shapes and inventory[target]["definition"] == problem["cable"]["definition"],
            "Occurrence cible absente ou incohérente")
    radius = value(problem["cable_parameters"], "outer_diameter_mm") / 2
    margin = max(value(problem["cable_parameters"], "obstacle_clearance_mm"),
                 *(scenario.get("obstacle_clearance_mm", {"value": 0})["value"]
                   for scenario in problem["scenarios"]))
    domain = value(scene, "domain_box_mm")
    center_domain = [[low + radius for low in domain[0]], [high - radius for high in domain[1]]]
    bounds = {key: records[key]["bounds_mm"] for key in shapes if key != target}
    rows = {row["occurrence"]: row for row in extracted["obstacles"]}
    require(len(rows) == len(extracted["obstacles"]), "Occurrence exportée plusieurs fois")
    expected = {key for key, limits in bounds.items() if box_gap(limits, domain) <= margin + 1e-6}
    require(rows.keys() == expected, f"Périmètre exporté différent : {sorted(rows.keys() ^ expected)}")
    for key, row in rows.items():
        original = inventory[key]
        require(original["visible"] and (row["definition"], row["world_matrix"], row["brep_sha256"])
                == (original["definition"], original["matrix"], original["brep_sha256"]),
                f"Définition, placement ou empreinte BRep différent : {key}")
    excluded = {key: box_gap(limits, center_domain) for key, limits in bounds.items() if key not in rows}
    closest = min(excluded, key=excluded.get) if excluded else None
    return rows, excluded, {
        "occurrences": len(records), "resolved_xlinks": len(links), "visible_solids_including_target": len(shapes),
        "mesh_occurrences": len(rows), "spatially_excluded_occurrences": len(excluded),
        "excluded_target": target, "strict_aabb_filter_verified": True,
        "reference_mapping_verified": True, "required_axis_solid_clearance_mm": radius + margin,
        "excluded_min_axis_aabb_lower_bound_mm": excluded.get(closest), "closest_excluded_occurrence": closest,
        "excluded_cannot_reach_admissible_centers": all(bound > radius + margin for bound in excluded.values()),
        "aabb_mm_by_mesh": {row["mesh"]: bounds[key] for key, row in rows.items()},
        "native_solids_by_mesh": {row["mesh"]: len(shapes[key].Solids) for key, row in rows.items()},
    }


def make_query(a, b):
    endpoints = [native.vector(a)]
    if b is None:
        return native.Part.Vertex(endpoints[0]), endpoints
    endpoints.append(native.vector(b))
    return native.Part.makeLine(*endpoints), endpoints


def distances(query, endpoints, obstacles, tolerance):
    limits = native.bounds(query)
    surface = set_gap = math.inf
    surface_occurrence = set_occurrence = nearest = None
    inside_endpoints = [False] * len(endpoints)
    for bound, _, _, obstacle in sorted((box_gap(limits, item.bounds), item.occurrence, item.index, item)
                                        for item in obstacles):
        if bound > surface + tolerance:
            break
        distance, positions, _ = query.distToShape(obstacle.boundary)
        require(math.isfinite(distance) and distance >= 0 and positions,
                f"Distance BRep indéterminée : {obstacle.occurrence}/{obstacle.index}")
        if distance < surface:
            surface, surface_occurrence = distance, obstacle.occurrence
            nearest = tuple(positions[0][1])
        within = [False] * len(endpoints)
        if bound <= tolerance:
            within = [obstacle.shape.isInside(point, tolerance, False) for point in endpoints]
            inside_endpoints = [before or now for before, now in zip(inside_endpoints, within)]
        gap = 0.0 if any(within) else distance
        if gap < set_gap:
            set_gap, set_occurrence = gap, obstacle.occurrence
    require(set_occurrence is not None, "Aucun obstacle BRep disponible")
    return {"surface_mm": surface, "set_mm": set_gap, "surface_occurrence": surface_occurrence,
            "set_occurrence": set_occurrence, "inside": any(inside_endpoints),
            "inside_endpoints": inside_endpoints, "nearest_surface_mm": nearest}


def point_offset(position, direction, distance):
    return [p + distance * t for p, t in zip(position, direction)]


def service_boxes(problem):
    return {scenario["id"]: {
        spec["id"]: tuple(partition(spec["id"], exchange.service_volume(spec, value(scenario, "service_travel_mm"))))
        for spec in value(problem, "forbidden_volumes")} for scenario in problem["scenarios"]}


def narrow_gaps(problem, obstacles, start):
    """Intervalles libres sur six droites BRep déterminées par le domaine et les ports."""
    low, high = value(problem["scene"], "domain_box_mm")
    middle = [(a + b) / 2 for a, b in zip(low, high)]
    ports = [value(port, "position_mm") for port in problem["cable"]["ports"]]
    port_middle = [(a + b) / 2 for a, b in zip(*ports)]
    threshold = value(problem["cable_parameters"], "outer_diameter_mm") + 2 * value(
        problem["cable_parameters"], "obstacle_clearance_mm")
    gaps = []
    for axis in range(3):
        for index, origin in enumerate((middle, port_middle)):
            budget(start)
            a, b = list(origin), list(origin)
            a[axis], b[axis] = low[axis], high[axis]
            line, _ = make_query(a, b)
            bounds = native.bounds(line)
            occupied = []
            for obstacle in obstacles:
                if box_gap(bounds, obstacle.bounds) > 1e-6:
                    continue
                intersection = obstacle.shape.common(line)
                for edge in intersection.Edges:
                    lo, hi = native.bounds(edge)
                    occupied.append((lo[axis], hi[axis]))
            merged = []
            for lo, hi in sorted(occupied):
                if merged and lo <= merged[-1][1] + 1e-6:
                    merged[-1][1] = max(merged[-1][1], hi)
                else:
                    merged.append([lo, hi])
            for left, right in zip(merged, merged[1:]):
                gap = right[0] - left[1]
                gaps.append((abs(gap - threshold), axis, index, left[1], right[0], origin))
    return sorted(gaps)[:3]


def freeze_queries(problem, obstacles, start, tolerance):
    queries = []

    def add(ident, group, a, b=None):
        queries.append({"id": ident, "group": group, "a_mm": a, "b_mm": b})

    radius = value(problem["cable_parameters"], "outer_diameter_mm") / 2
    threshold = radius + value(problem["cable_parameters"], "obstacle_clearance_mm")
    low, high = value(problem["scene"], "domain_box_mm")
    anchors = [[(a + b) / 2 for a, b in zip(low, high)]]
    for index, port in enumerate(problem["cable"]["ports"]):
        ident = f"port-{index + 1}"
        a = value(port, "position_mm")
        axis = value(port, "outward_axis")
        length = value(port, "terminal_straight_min_mm")
        b = point_offset(a, axis, length)
        middle = point_offset(a, axis, length / 2)
        anchors.extend([a, b])
        add(f"{ident}-base", "ports", a)
        add(f"{ident}-middle", "ports", middle)
        add(f"{ident}-tip", "ports", b)
        add(f"{ident}-axis", "ports", a if index == 0 else b, b if index == 0 else a)

    for index, anchor in enumerate(anchors):
        budget(start)
        query, endpoints = make_query(anchor, None)
        measurement = distances(query, endpoints, obstacles, tolerance)
        surface = measurement["nearest_surface_mm"]
        gap = measurement["surface_mm"]
        if gap <= tolerance:
            continue
        direction = [(a - b) / gap for a, b in zip(anchor, surface)]
        for name, distance in (("near", 0.02), ("below", max(0.01, threshold - 0.05)),
                               ("above", threshold + 0.05)):
            add(f"surface-{index + 1}-{name}", "surfaces", point_offset(surface, direction, distance))

    for index, (_, axis, _, u, v, origin) in enumerate(narrow_gaps(problem, obstacles, start)):
        middle, a, b = list(origin), list(origin), list(origin)
        middle[axis] = (u + v) / 2
        a[axis], b[axis] = (3 * u + v) / 4, (u + 3 * v) / 4
        add(f"gap-{index + 1}-middle", "passages", middle)
        add(f"gap-{index + 1}-axis", "passages", a, b)

    scenario = problem["scenarios"][0]
    for index, spec in enumerate(value(problem, "forbidden_volumes")):
        a = spec["origin_mm"]
        dimensions = spec["size_seated_mm"]
        midpoint = [x + width / 2 for x, width in zip(a, dimensions)]
        top = a[2] + dimensions[2] + value(scenario, "service_travel_mm")
        threshold = radius + value(scenario, "service_clearance_mm")
        add(f"service-{index + 1}-seated", "service", midpoint)
        add(f"service-{index + 1}-below", "service", [*midpoint[:2], top + max(0.01, threshold - 0.05)])
        add(f"service-{index + 1}-above", "service", [*midpoint[:2], top + threshold + 0.05])
        add(f"service-{index + 1}-axis", "service", [*midpoint[:2], top + threshold + 0.05], midpoint)
    require(queries and len(queries) <= MAX_QUERIES, "Budget de requêtes OCCT dépassé")
    return queries


def measure(queries, scenarios, obstacles, excluded_bounds, tolerance, start):
    measurements = []
    for spec in queries:
        budget(start)
        query, endpoints = make_query(spec["a_mm"], spec["b_mm"])
        solid = distances(query, endpoints, obstacles, tolerance)
        limits = native.bounds(query)
        services = {}
        for scenario, boxes in scenarios.items():
            volumes = {name: distances(query, endpoints, parts, tolerance) for name, parts in boxes.items()}
            services[scenario] = {"surface_mm": min((v["surface_mm"] for v in volumes.values()), default=None),
                                  "set_mm": min((v["set_mm"] for v in volumes.values()), default=None),
                                  "inside": any(v["inside"] for v in volumes.values()), "volumes": volumes}
        outside_bound = min((box_gap(limits, box) for box in excluded_bounds), default=math.inf)
        measurements.append({"id": spec["id"], "solid_surface_mm": solid["surface_mm"],
                             "solid_set_mm": solid["set_mm"], "solid_surface_occurrence": solid["surface_occurrence"],
                             "solid_set_occurrence": solid["set_occurrence"], "inside_solid": solid["inside"],
                             "inside_solid_endpoints": solid["inside_endpoints"], "service": services,
                             "solid_set_min_certified_over_excluded": outside_bound > solid["set_mm"] + tolerance,
                             "excluded_aabb_lower_bound_mm": outside_bound if math.isfinite(outside_bound) else None})
    return measurements


def run(inputs, output, frozen=None, *, reconcile=False, prior_exports=None):
    start = perf_counter()
    problem_path = inputs / "case-a.json"
    extract_path = inputs / "extract.json"
    if reconcile:
        case = read(reference.WORKSPACE / "docs/verification/v4/p0-c-bis/handoff.json")["case_a"]
        for path, ref in zip((problem_path, extract_path, inputs / "solver-scene.npz"),
                             (case["problem"], *case["extract"]), strict=True):
            require(path.stat().st_size == ref["bytes"] and sha256(path) == ref["sha256"],
                    f"Entrée différente du scellé P0-C bis : {path}")
    problem = read(problem_path)
    extracted = read(extract_path)
    require(problem["schema"] == "v4.routing-problem/1", "Schéma du problème incompatible")
    receipt, closure, hashes = reference.sealed_source()
    scene = problem["scene"]
    require(scene["entry"] == reference.ENTRY and scene["root_sha256"] == hashes[reference.ENTRY]
            and exchange.checked_reference(scene["closure"]) == reference.D0 / "source_closure.json",
            "Identité de la scène D.0 différente")
    before = workspace_hashes(hashes)
    root = output / "copy"
    exchange.stage(reference.SEALED, root, hashes)
    try:
        _, opened, links, records, shapes, _ = reference.open_assembly(root, receipt, closure, hashes)
        rows, excluded, inventory = verify_inventory(problem, extracted, inputs / "solver-scene.npz",
                                                      records, shapes, links)
        obstacles = [solid for key in rows for solid in partition(key, shapes[key])]
        require(all(item.shape.isValid() for item in obstacles), "Solide BRep invalide dans le périmètre")
        inventory["mesh_native_solids_total"] = len(obstacles)
        tolerance = value(problem["constraints"], "distance_tolerance_mm")
        inputs_sha256 = {"problem": sha256(problem_path), "extract": sha256(extract_path), "root": hashes[reference.ENTRY],
                         "archive": extracted["mesh_sha256"]}
        if frozen is None:
            queries = freeze_queries(problem, obstacles, start, tolerance)
            if reconcile:
                for i, port in enumerate(problem["cable"]["ports"], 1):
                    axis = value(port, "outward_axis")
                    tip = point_offset(value(port, "position_mm"), axis, value(port, "terminal_straight_min_mm"))
                    queries.append({"id": f"port-{i}-continuation", "group": "ports",
                                    "a_mm": tip, "b_mm": point_offset(tip, axis, 1)})
                require(len(queries) <= MAX_QUERIES, "Budget de requêtes OCCT dépassé")
            freeze = {"schema": "v4.m0-native-queries/1", "length_unit": "mm", "frame": "assembly_root",
                      "inputs_sha256": inputs_sha256, "queries": queries}
        else:
            freeze = read(frozen)
            require(freeze["schema"] == "v4.m0-native-queries/1" and freeze["length_unit"] == "mm"
                    and freeze["frame"] == "assembly_root" and freeze["inputs_sha256"] == inputs_sha256,
                    "Gel natif incompatible")
            queries = freeze["queries"]
            require(0 < len(queries) <= MAX_QUERIES and len({q["id"] for q in queries}) == len(queries),
                    "Nombre de requêtes gelées invalide")
        path = output / "native-queries.json"
        publish(path, freeze)
        digest = sha256(path)
        print(f"Requêtes OCCT gelées : {path} {digest}", flush=True)
        excluded_bounds = [records[key]["bounds_mm"] for key in excluded]
        measurements = measure(queries, service_boxes(problem), obstacles, excluded_bounds, tolerance, start)
        additions = {}
        if reconcile:
            from .native_occupancy import measure_occupancy
            from .native_terminals import measure_terminals

            additions["terminals"] = measure_terminals(problem, obstacles, excluded_bounds, start)
            # L'index M0 désigne un défaut de cette extraction. L'identité
            # complète a été comparée au BRep avant de sélectionner la pièce.
            row = next(row for row in rows.values() if row["mesh"] == "o21")
            additions["occupancy"] = measure_occupancy(problem, row, shapes[row["occurrence"]],
                                                       inputs / "solver-scene.npz", output, start, queries,
                                                       prior_exports=prior_exports)
        require(digest == sha256(path), "Le gel OCCT a changé pendant les mesures")
        require(all(sha256(inputs / filename) == inputs_sha256[key]
                    for filename, key in (("case-a.json", "problem"), ("extract.json", "extract"),
                                          ("solver-scene.npz", "archive"))), "Payload modifié pendant la passe OCCT")
    finally:
        reference.close_all()
    require(workspace_hashes(hashes) == before, "CAO active modifiée")
    require(reference.closure_hashes(root, hashes) == hashes, "Copie isolée modifiée")
    budget(start)
    report = {"schema": "v4.m0-native-results/1", "query_sha256": digest, "inputs_sha256": inputs_sha256,
              "environment": {"python": sys.version.split()[0], "FreeCAD": native.App.Version(),
                              "OCCT": native.Part.OCC_VERSION}, "inventory": inventory, "measurements": measurements,
              "distance_tolerance_mm": tolerance, "elapsed_s": perf_counter() - start,
              "peak_working_set_bytes": peak_working_set(), "closed_native_documents": len(opened),
              "protected_active_files": len(before), "closed_copy_files": len(hashes),
              "finalized": True, **additions}
    publish(output / "native-results.json", report)
    print(output / "native-results.json", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path, help="Dossier du payload A vérifié")
    parser.add_argument("output", type=Path, help="Répertoire natif neuf sous .runtime/v4/m0/")
    parser.add_argument("--queries", type=Path, help="Rejouer les requêtes gelées d’une passe précédente")
    parser.add_argument("--m0-bis", action="store_true", help="Occupation BRep et terminaux à faces planes")
    parser.add_argument("--reuse-exports", nargs=3, metavar=("DOSSIER", "SHA_0_05", "SHA_0_025"),
                        help="Réutiliser les deux réexports d'une passe M0 bis interrompue")
    args = parser.parse_args()
    runtime = reference.WORKSPACE / (".runtime/v4/m0-bis" if args.m0_bis else ".runtime/v4/m0")
    inputs = reference.guard.inside(runtime, args.inputs.absolute())
    output = reference.guard.inside(runtime, args.output.absolute())
    prior_exports = None
    if args.reuse_exports:
        require(args.m0_bis, "Réexports réservés à M0 bis")
        folder, *digests = args.reuse_exports
        prior = reference.guard.inside(runtime, Path(folder).absolute())
        prior_exports = {step: (prior / f"occupancy-shells-{step:g}.npz", digest)
                         for step, digest in zip((.05, .025), digests, strict=True)}
    require(inputs.is_dir() and not output.exists() and os.environ.get("QT_QPA_PLATFORM") == "offscreen",
            "Entrée M0, nouvelle sortie et QT_QPA_PLATFORM=offscreen requis")
    output.mkdir()
    frozen = reference.guard.inside(runtime, args.queries.absolute()) if args.queries else None
    run(inputs, output, frozen, reconcile=args.m0_bis, prior_exports=prior_exports)


if __name__ == "__main__":
    main()
