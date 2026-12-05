"""Mesure continue OCCT des primitives M1 sur une copie de la fermeture D.0."""

import argparse
from dataclasses import replace
import math
import os
from pathlib import Path
import sys
from time import perf_counter

from electromechanical_engine.v4.m0 import native_probe as probe
from electromechanical_engine.v4.m0.inputs import digest as sha256_digest, load_problem, read_hashed_json
from . import authority, contracts


native = probe.native
reference = probe.reference
require = probe.require
QUERY_SCHEMA = "v4.m1-native-queries/1"
RESULT_SCHEMA = "v4.m1-native-results/1"
AUTHORITY = reference.WORKSPACE / "docs/verification/v4/m0-bis/handoff.json"
RUNTIME = reference.WORKSPACE / ".runtime/v4/m1"
INPUT_ROLES = ("problem", "extract", "archive")
POINT_KEYS = {
    "point": ("a_mm",),
    "segment": ("a_mm", "b_mm"),
    "arc": ("a_mm", "mid_mm", "b_mm"),
}


def authorized_inputs(inputs, manifest):
    refs = manifest["input_refs"]["solver_payload"]
    require(len(refs) == len(INPUT_ROLES), "Nombre d'entrées autorisées différent")
    paths = {}
    hashes = {}
    for role, row in zip(INPUT_ROLES, refs, strict=True):
        path = inputs / Path(row["path"]).name
        require(path.resolve() == path and path.stat().st_size == row["bytes"]
                and probe.sha256(path) == row["sha256"],
                f"Copie de l'entrée autorisée différente : {path}")
        paths[role] = path
        hashes[role] = row["sha256"]
    require(len(set(paths.values())) == len(INPUT_ROLES), "Rôles d'entrée ambigus")
    hashes["root"] = manifest["input_refs"]["native_root_sha256"]
    return paths, hashes


def parse_freeze(frozen, expected_digest, hashes, domain):
    freeze, digest = read_hashed_json(frozen, sha256_digest(expected_digest, frozen))
    require(isinstance(freeze, dict)
            and set(freeze) == {"schema", "frame", "length_unit", "inputs_sha256", "queries"}
            and freeze["schema"] == QUERY_SCHEMA and freeze["frame"] == "assembly_root"
            and freeze["length_unit"] == "mm" and freeze["inputs_sha256"] == hashes,
            "Gel natif M1 incompatible avec le contrat ou la scène")
    queries = freeze["queries"]
    require(isinstance(queries, list) and 0 < len(queries) <= probe.MAX_QUERIES,
            "Nombre de requêtes M1 hors budget")
    seen = set()
    for spec in queries:
        require(isinstance(spec, dict), "Requête M1 invalide")
        kind = spec.get("kind")
        ident = spec.get("id")
        require(isinstance(kind, str) and kind in POINT_KEYS
                and isinstance(ident, str) and ident.strip() and ident not in seen,
                "Identifiant ou type de primitive M1 invalide")
        coordinates = POINT_KEYS[kind]
        # Accepter les champs facultatifs nuls utilisés par les producteurs
        # de primitives, mais ne jamais ignorer une coordonnée renseignée.
        require(set(spec) <= {"id", "kind", "a_mm", "b_mm", "mid_mm"}
                and all(spec.get(key) is None for key in set(POINT_KEYS["arc"]) - set(coordinates)),
                f"Champs de primitive inattendus : {ident}")
        for key in coordinates:
            point = spec.get(key)
            require(isinstance(point, list) and len(point) == 3
                    and all(type(x) in (float, int) and math.isfinite(x) and lo <= x <= hi
                            for x, lo, hi in zip(point, *domain, strict=True)),
                    f"Coordonnée millimétrique invalide ou hors domaine : {ident}.{key}")
        seen.add(ident)
    return queries, digest


def make_primitive(spec, tolerance):
    points = tuple(native.vector(spec[key]) for key in POINT_KEYS[spec["kind"]])
    if spec["kind"] == "point":
        return native.Part.Vertex(points[0]), points
    require(all((left - right).Length > tolerance
                for i, left in enumerate(points) for right in points[i + 1:]),
            "Primitive dégénérée")
    if spec["kind"] == "segment":
        curve = native.Part.makeLine(*points)
    else:
        curve = native.Part.Arc(*points).toShape()
        require(curve.Curve.TypeId == "Part::GeomCircle", "Arc OCCT non circulaire")
    require(not curve.isNull() and curve.isValid(), "Primitive OCCT invalide")
    return curve, (points[0], points[-1])


def brep_bounds(shape):
    # Borne calculée sur la géométrie BRep, avec tolérances de forme.
    box = shape.optimalBoundingBox(False, True)
    low, high = [box.XMin, box.YMin, box.ZMin], [box.XMax, box.YMax, box.ZMax]
    require(all(math.isfinite(a) and math.isfinite(b) and a <= b for a, b in zip(low, high, strict=True)),
            "Boîte englobante OCCT indéterminée")
    return [low, high]


def clearance(curve, endpoints, bounds, obstacles, excluded, tolerance, start):
    """Encadre la distance minimum sur l'axe entier à l'union des matières."""
    best = math.inf
    nearest = None
    tested = 0
    ordered = sorted(((probe.box_gap(bounds, item.bounds), item) for item in obstacles),
                     key=lambda row: row[0])
    for aabb_gap, obstacle in ordered:
        if aabb_gap > best + tolerance:
            break
        probe.budget(start)
        tested += 1
        # Toute courbe connexe dans la matière a une extrémité interne ou
        # rencontre une coque. La classification est faite sur le solide
        # complet, avec ses cavités, et OCCT mesure toutes ses coques.
        inside = next((point for point in endpoints
                       if aabb_gap <= tolerance and obstacle.shape.isInside(point, tolerance, False)), None)
        if inside is None:
            distance, pairs, _ = curve.distToShape(obstacle.boundary, tolerance / 10)
            require(math.isfinite(distance) and distance >= 0 and pairs,
                    f"Distance OCCT indéterminée : {obstacle.occurrence}/{obstacle.index}")
            critical, other = min(pairs, key=lambda pair: abs((pair[0] - pair[1]).Length - distance))
            require(all(math.isfinite(value) for point in (critical, other) for value in point)
                    and abs((critical - other).Length - distance) <= 2 * tolerance,
                    f"Points OCCT incompatibles avec la mesure : {obstacle.occurrence}/{obstacle.index}")
        else:
            distance, critical, other = 0.0, inside, inside
        if distance < best:
            best = distance
            nearest = {"occurrence": obstacle.occurrence, "solid_index": obstacle.index,
                       "critical_mm": list(critical), "closest_mm": list(other), "inside": inside is not None}
        if best == 0:
            break
    require(nearest is not None, "Aucune mesure BRep disponible")
    outside = min((probe.box_gap(bounds, box) for box in excluded), default=math.inf)
    return {"lower_mm": max(0.0, min(best, outside) - tolerance), "upper_mm": best + tolerance,
            "set_mm": best, "excluded_aabb_lower_bound_mm": outside if math.isfinite(outside) else None,
            "solids_tested": tested, "solids_skipped": len(obstacles) - tested,
            **nearest}


def measure(queries, obstacles, excluded, services, tolerance, start):
    observations = []
    for spec in queries:
        probe.budget(start)
        try:
            curve, endpoints = make_primitive(spec, tolerance)
            bounds = brep_bounds(curve)
            solid = clearance(curve, endpoints, bounds, obstacles, excluded, tolerance, start)
            service = {scenario: {
                name: clearance(curve, endpoints, bounds, parts, (), tolerance, start)
                for name, parts in boxes.items()} for scenario, boxes in services.items()}
        except Exception as error:
            probe.budget(start)
            observations.append({"id": spec["id"], "error": str(error) or type(error).__name__, "state": "UNKNOWN"})
            continue
        primitive = {"kind": spec["kind"], "length_mm": 0.0 if spec["kind"] == "point" else curve.Length,
                     "radius_mm": curve.Curve.Radius if spec["kind"] == "arc" else None}
        observations.append({"id": spec["id"], "solid_lower_mm": solid["lower_mm"],
                             "solid_upper_mm": solid["upper_mm"], "solid_occurrence": solid["occurrence"],
                             "critical_mm": solid["critical_mm"], "solid": solid, "service": service,
                             "native_primitive": primitive})
    return observations


def source_inputs(inputs, manifest_path, expected_authority):
    if expected_authority is None:
        manifest, manifest_digest = read_hashed_json(manifest_path)
        paths, hashes = authorized_inputs(inputs, manifest)
        closure_digest = manifest["input_refs"]["d0_closure"]["sha256"]
        partition = None
    else:
        manifest = authority.load(manifest_path, expected_authority)
        manifest_digest = expected_authority
        refs = manifest["inputs"]
        paths = {key: authority.check_ref(row, inputs / authority.INPUTS[key]) for key, row in refs.items()}
        hashes = {key: refs[key]["sha256"] for key in INPUT_ROLES}
        closure_digest = refs["closure"]["sha256"]
        partition = manifest["partition_obstacle"]
    return paths, hashes, closure_digest, manifest_digest, partition


def verify_scene(paths, hashes, closure_digest):
    load_problem(paths["problem"], expected_sha256=hashes["problem"])
    problem, _ = read_hashed_json(paths["problem"], hashes["problem"])
    extracted, _ = read_hashed_json(paths["extract"], hashes["extract"])
    problem_scene = problem["scene"]
    receipt, closure, closure_hashes = reference.sealed_source()
    hashes.setdefault("root", closure_hashes[reference.ENTRY])
    require(problem["schema"] == "v4.routing-problem/1" and problem_scene["frame"] == "assembly_root"
            and problem_scene["length_unit"] == "mm"
            and problem_scene["matrix_convention"] == "row-major_4x4_column_vector"
            and problem_scene["entry"] == reference.ENTRY
            and problem_scene["root_sha256"] == hashes["root"] == closure_hashes[reference.ENTRY]
            and problem_scene["closure"]["sha256"] == closure_digest
            and probe.exchange.checked_reference(problem_scene["closure"]) == reference.D0 / "source_closure.json"
            and extracted["mesh_sha256"] == hashes["archive"], "Identité de scène D.0 différente")
    contracts.capabilities(problem)
    tolerance = probe.value(problem["constraints"], "distance_tolerance_mm")
    require(type(tolerance) in (float, int) and math.isfinite(tolerance) and tolerance > 0,
            "Tolérance de distance invalide")
    return problem, extracted, receipt, closure, closure_hashes, tolerance


def run(inputs, frozen, expected_digest, output, manifest_path=AUTHORITY, expected_authority=None):
    start = perf_counter()
    paths, hashes, closure_digest, manifest_digest, _ = source_inputs(inputs, manifest_path, expected_authority)
    problem, extracted, receipt, closure, closure_hashes, tolerance = verify_scene(paths, hashes, closure_digest)
    problem_scene = problem["scene"]
    domain = probe.value(problem_scene, "domain_box_mm")
    queries, digest = parse_freeze(frozen, expected_digest, hashes, domain)
    output.mkdir()
    query_copy = output / "native-queries.json"
    with query_copy.open("xb") as file:
        file.write(frozen.read_bytes())
    require(probe.sha256(query_copy) == digest, "Gel modifié avant la copie OCCT")
    print(f"Gel OCCT M1 : {query_copy} {digest}", flush=True)

    before = probe.workspace_hashes(closure_hashes)
    root = output / "copy"
    probe.exchange.stage(reference.SEALED, root, closure_hashes)
    try:
        _, opened, links, records, shapes, _ = reference.open_assembly(root, receipt, closure, closure_hashes)
        probe.budget(start)
        rows, excluded, inventory = probe.verify_inventory(problem, extracted, paths["archive"],
                                                            records, shapes, links)
        del shapes[problem["cable"]["occurrence"]]
        obstacles = [replace(solid, bounds=brep_bounds(solid.shape))
                     for occurrence in rows for solid in probe.partition(occurrence, shapes[occurrence])]
        require(obstacles and all(item.shape.isValid() for item in obstacles), "Matière BRep invalide")
        excluded_bounds = [records[key]["bounds_mm"] for key in excluded]
        observations = measure(queries, obstacles, excluded_bounds, probe.service_boxes(problem), tolerance, start)
    finally:
        reference.close_all()
    require(probe.workspace_hashes(closure_hashes) == before, "CAO active modifiée")
    require(reference.closure_hashes(root, closure_hashes) == closure_hashes, "Copie D.0 modifiée")
    require(probe.sha256(manifest_path) == manifest_digest and probe.sha256(query_copy) == digest
            and probe.sha256(frozen) == digest
            and all(probe.sha256(paths[key]) == hashes[key] for key in INPUT_ROLES),
            "Autorité, requêtes ou entrées modifiées pendant les mesures")
    probe.budget(start)
    report = {"schema": RESULT_SCHEMA, "frame": "assembly_root", "length_unit": "mm",
              "matrix_convention": problem_scene["matrix_convention"],
              "query_sha256": digest, "inputs_sha256": hashes, "authority_sha256": manifest_digest,
              "environment": {"python": sys.version.split()[0], "FreeCAD": native.App.Version(),
                              "OCCT": native.Part.OCC_VERSION}, "inventory": inventory,
              "distance_model": "continuous_axis_to_union_of_brep_solids",
              "error_allowance_mm": tolerance, "measurements": observations,
              "elapsed_s": perf_counter() - start, "peak_working_set_bytes": probe.peak_working_set(),
              "closed_native_documents": len(opened), "protected_active_files": len(before),
              "closed_copy_files": len(closure_hashes), "finalized": True}
    path = output / "native-results.json"
    probe.publish(path, report)
    print(path, probe.sha256(path), flush=True)


def prepare_terminals(inputs, output, manifest_path, expected_authority):
    """Mesure les terminaux et leurs prolongements depuis le contrat."""
    from ..m0.native_terminals import measure_terminals

    start = perf_counter()
    paths, hashes, closure_digest, manifest_digest, partition = source_inputs(inputs, manifest_path, expected_authority)
    problem, extracted, receipt, closure, closure_hashes, tolerance = verify_scene(paths, hashes, closure_digest)
    queries = []
    for index, port in enumerate(problem["cable"]["ports"], 1):
        direction = probe.value(port, "outward_axis")
        a = probe.point_offset(probe.value(port, "position_mm"), direction,
                               probe.value(port, "terminal_straight_min_mm"))
        queries.append({"id": f"port-{index}-continuation", "group": "ports",
                        "a_mm": a, "b_mm": probe.point_offset(a, direction, 1.)})
    output.mkdir()
    gel = output / "native-queries.json"
    probe.publish(gel, {"schema": "v4.m0-native-queries/1", "frame": "assembly_root", "length_unit": "mm",
                        "inputs_sha256": hashes, "queries": queries})
    query_sha256 = probe.sha256(gel)
    before = probe.workspace_hashes(closure_hashes)
    root = output / "copy"
    probe.exchange.stage(reference.SEALED, root, closure_hashes)
    try:
        _, opened, links, records, shapes, _ = reference.open_assembly(root, receipt, closure, closure_hashes)
        rows, excluded, inventory = probe.verify_inventory(problem, extracted, paths["archive"],
                                                            records, shapes, links)
        obstacles = [solid for occurrence in rows for solid in probe.partition(occurrence, shapes[occurrence])]
        require(obstacles and all(item.shape.isValid() for item in obstacles), "Matière BRep invalide")
        excluded_bounds = [records[key]["bounds_mm"] for key in excluded]
        terminals = measure_terminals(problem, obstacles, excluded_bounds, start)
        measurements = probe.measure(queries, probe.service_boxes(problem), obstacles, excluded_bounds,
                                     tolerance, start)
        occupancy = None
        if partition:
            from ..m0.native_occupancy import measure_occupancy

            occurrence = partition["occurrence"]
            row = rows.get(occurrence)
            domain = probe.value(problem["scene"], "domain_box_mm")
            radius_and_margin = inventory["required_axis_solid_clearance_mm"]
            require(row is not None and row["brep_sha256"] == partition["brep_sha256"]
                    and probe.box_gap(brep_bounds(shapes[occurrence]), domain) <= radius_and_margin + tolerance,
                    "Partition sans identité BRep ou influence dans le domaine")
            occupancy = measure_occupancy(problem, row, shapes[occurrence], paths["archive"], output, start, queries)
    finally:
        reference.close_all()
    require(probe.workspace_hashes(closure_hashes) == before
            and reference.closure_hashes(root, closure_hashes) == closure_hashes,
            "Source active, scellé D.0 ou copie modifiés")
    require(probe.sha256(manifest_path) == manifest_digest and probe.sha256(gel) == query_sha256
            and all(probe.sha256(paths[key]) == hashes[key] for key in INPUT_ROLES),
            "Autorité, requêtes ou entrées modifiées pendant les mesures terminales")
    probe.budget(start)
    result = output / "native-results.json"
    probe.publish(result, {"schema": "v4.m0-native-results/1", "inputs_sha256": hashes,
                          "authority_sha256": manifest_digest, "query_sha256": query_sha256,
                          "finalized": True, "inventory": inventory, "distance_tolerance_mm": tolerance,
                          "terminals": terminals, "occupancy": occupancy, "measurements": measurements,
                          "environment": {"python": sys.version.split()[0], "FreeCAD": native.App.Version(),
                                          "OCCT": native.Part.OCC_VERSION}, "pid": os.getpid(),
                          "protected_active_files": len(before), "closed_copy_files": len(closure_hashes),
                          "closed_native_documents": len(opened), "elapsed_s": perf_counter() - start,
                          "peak_working_set_bytes": probe.peak_working_set()})
    print(result, probe.sha256(result), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("queries", type=Path, nargs="?")
    parser.add_argument("query_sha256", nargs="?")
    parser.add_argument("output", type=Path)
    parser.add_argument("--authority", type=Path)
    parser.add_argument("--authority-sha256")
    parser.add_argument("--prepare-terminals", action="store_true")
    args = parser.parse_args()
    require(bool(args.authority) == bool(args.authority_sha256), "Autorité et SHA-256 requis ensemble")
    runtime = authority.RUNTIME if args.authority else RUNTIME
    inputs, output = (reference.guard.inside(runtime, path.absolute()) for path in (args.inputs, args.output))
    require(inputs.is_dir() and not output.exists()
            and os.environ.get("QT_QPA_PLATFORM") == "offscreen",
            "Entrées M1, sortie neuve et QT_QPA_PLATFORM=offscreen requis")
    manifest = args.authority.resolve(strict=True) if args.authority else AUTHORITY
    if args.prepare_terminals:
        require(args.authority and not args.queries and not args.query_sha256,
                "Préparation terminale avec une autorité et sans requêtes de routage")
        prepare_terminals(inputs, output, manifest, args.authority_sha256)
    else:
        require(args.queries and args.query_sha256, "Gel de requêtes et SHA-256 requis")
        queries = reference.guard.inside(runtime, args.queries.absolute())
        run(inputs, queries, args.query_sha256, output, manifest, args.authority_sha256)


if __name__ == "__main__":
    main()
