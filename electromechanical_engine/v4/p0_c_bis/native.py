"""Boucle BRep pour un problème gelé P0-C bis, dans le Python FreeCAD."""

import argparse
import math
import os
from pathlib import Path
import shutil
from time import perf_counter
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from convergence_manager.native import v3_carto_airy as reference
from electromechanical_engine.v4.p0_b.native_roundtrip import protected_hashes
from electromechanical_engine.v4.p0_b.views import mesh


native = reference.native
geometry = native.geometry
require = reference.require
read = reference.read
publish = reference.publish
sha256 = reference.guard.sha256


def value(parameters, name):
    return parameters[name]["value"]


def checked_reference(row):
    path = reference.guard.inside(reference.WORKSPACE, reference.WORKSPACE / row["path"])
    require(sha256(path) == row["sha256"], f"Empreinte différente : {path}")
    return path


def stage(src, destination, hashes):
    destination.mkdir()
    for relative in hashes:
        target = reference.guard.inside(destination, destination / relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src / relative, target)
    require(reference.closure_hashes(destination, hashes) == hashes, "Copie différente de D.0")


def cable_objects(problem, opened, records, objects):
    spec = problem["cable"]
    target = spec["occurrence"]
    file, object_name = spec["definition"].split("#")
    document = opened[file]
    cable = document.getObject(object_name)
    wire = cable.Base
    require(objects[target] == cable and records[target]["definition"] == spec["definition"]
            and type(cable.Proxy).__name__ == "ArchCable" and type(wire.Proxy).__name__ == "WireFlex"
            and [key for key, row in records.items() if row.get("definition") == spec["definition"]] == [target],
            "Définition, occurrence ou base de câble ambiguë")
    matrix = native.App.Matrix()
    matrix.A = tuple(records[target.rsplit("/", 1)[0] + "/" + wire.Name]["matrix"])
    return file, document, cable, wire, matrix


def build(run, problem, opened, records, objects, hashes):
    root = run / "candidate"
    file, document, cable, wire, matrix = cable_objects(problem, opened, records, objects)
    path = reference.guard.inside(root, root / file)
    require(path == Path(document.FileName) and not document.Partial, "Écriture hors copie")
    require(str(wire.PathType) == "Wire" and not (wire.Vrtx_start or wire.Vrtx_end or wire.Vrtxs_mid)
            and [obj for obj in wire.InList if type(getattr(obj, "Proxy", None)).__name__ == "ArchCable"] == [cable],
            "Attaches ou base partagée à instruire")
    points = read(run / "witness.json")["points_mm"]
    require(len(points) > 2 and all(len(p) == 3 and all(math.isfinite(v) for v in p) for p in points),
            "Points finis en mm requis")
    original = list(wire.Points)
    inverse = matrix.inverse()
    require(all((matrix.multVec(original[i]) - native.vector(points[i])).Length <= 1e-8 for i in (0, -1)),
            "Extrémité CAO modifiée")
    wire.Points = [original[0], *(inverse.multVec(native.vector(p)) for p in points[1:-1]), original[-1]]
    require(wire.Points != original, "Trajet identique")
    rebuilt = geometry.rebuild_cable_in_isolated_document(document, cable)
    require(rebuilt["status"] == "pass" and rebuilt["path_after_sha256"] != rebuilt["path_before_sha256"],
            f"Échec de reconstruction fraîche : {rebuilt}")
    original_presentation = reference.presentation_members(path)
    native.App.ParamGet('User parameter:BaseApp/Preferences/Document').SetInt('CountBackupFiles', 0)
    document.save()
    reference.retain_presentation(path, original_presentation)
    after = reference.closure_hashes(root, hashes)
    require({k for k in after if after[k] != hashes[k]} == {file}, "Écriture hors du câble sélectionné")
    return {"file": file, "sha256": after[file], "native_rebuild": rebuilt,
            "witness_sha256": sha256(run / "witness.json"), "files_sha256": after}


def pair(a, b, clearance, tolerances):
    distance_tol, volume_tol = tolerances
    overlaps = []
    gap = math.inf
    require(not b.isNull() and b.Solids, "Obstacle sans BRep solide")
    # Sur un composé, évaluer chaque solide utile et valider chaque booléen.
    solids = sorted(((native.box_gap(a, solid), i, solid) for i, solid in enumerate(b.Solids)),
                    key=lambda row: (row[0], row[1]))
    for bound, _, solid in solids:
        if bound > max(gap, distance_tol):
            break
        require(solid.isValid(), "Obstacle BRep invalide dans le périmètre")
        if bound <= distance_tol:
            common = a.common(solid)
            require(common.isNull() or common.isValid(), "Booléen BRep invalide")
            overlaps.append(common.Volume)
        if bound <= gap:
            measured = a.distToShape(solid)[0]
            require(math.isfinite(measured) and measured >= 0, "Distance BRep indéterminée")
            gap = min(gap, measured)
    overlap = sum(overlaps)
    require(math.isfinite(gap) and gap >= 0 and math.isfinite(overlap) and overlap >= 0,
            "Distance ou intersection BRep indéterminée")
    return {"clearance_mm": gap, "intersection_volume_mm3": overlap,
            "pass": overlap <= volume_tol and gap >= clearance - distance_tol}


def obstacle_measurement(problem, shapes, target, clearances, tolerances):
    require(not problem["constraints"]["allowed_contacts"], "Contacts autorisés non pris en charge")
    solid = shapes[target]
    neighbors = sorted((native.box_gap(solid, shape), key) for key, shape in shapes.items() if key != target)
    results = {}
    nearest = math.inf
    for bound, key in neighbors:
        if bound > max(nearest, max(clearances), tolerances[0]) + tolerances[0]:
            break
        try:
            result = pair(solid, shapes[key], min(clearances), tolerances)
            nearest = min(nearest, result["clearance_mm"])
        except Exception as error:
            result = {"pass": False, "unknown": str(error)}
        results[key] = result
    return {"pairs": len(neighbors), "aabb_excluded": len(neighbors) - len(results),
            "minimum_clearance_mm": nearest if math.isfinite(nearest) else None,
            "measured": results}


def service_volume(spec, travel):
    require(spec["direction"] == [0, 0, 1], "Le balayage implémenté est rectiligne sur +Z")
    w, d, h = spec["size_seated_mm"]
    return native.Part.makeBox(w, d, h + travel, native.vector(spec["origin_mm"]))


def save_meshes(destination, shapes):
    import numpy as np

    arrays = {}
    for key, shape in shapes.items():
        arrays[key + "_vertices"], arrays[key + "_triangles"] = mesh(shape, 0.1)
    with destination.open("xb") as stream:
        np.savez_compressed(stream, **arrays)
    return sha256(destination)


def occurrence_inventory(problem, records, shapes):
    require(problem["scene"]["obstacle_selection"] == "all_visible_solid_occurrences_except_target",
            "Règle d’obstacles inattendue")
    require(all(row["status"] == "PASS" for row in records.values() if row["visible"]),
            "Périmètre visible incomplet")
    return {key: {"definition": row["definition"], "matrix": row["matrix"],
                  "visible": row["visible"], "brep_sha256": row.get("shape_sha256")}
            for key, row in records.items() if key in shapes or row.get("placement_check", {}).get("status") == "PASS"}


def compare_terminal_profiles(run, file, cable):
    profile = cable.ProfilExterieur
    clones = list(cable.SubProfiles)
    require(len(clones) == 2 and cable.Profile == clones[0]
            and all(not clone.Visibility and list(clone.Objects) == [profile] for clone in clones),
            "Profils terminaux natifs différents")
    shapes = []
    properties = []
    for folder in ("reference", "candidate"):
        with ZipFile(run / folder / file) as archive:
            document = ET.fromstring(archive.read("Document.xml"))
            current_shapes = {}
            current_properties = {}
            fields = ((cable.Name, ("Base", "Profile", "SubProfiles", "ProfilExterieur", "BOM_ID", "Fonction")),
                      *((clone.Name, ("Objects", "Scale")) for clone in clones))
            for name, keys in fields:
                for key in keys:
                    node = document.find(f'./ObjectData/Object[@name="{name}"]/Properties/Property[@name="{key}"]')
                    require(node is not None, f"Propriété native absente : {name}/{key}")
                    current_properties[name, key] = ET.tostring(node).strip()
            for clone in clones:
                shape = native.Part.Shape()
                shape.importBrepFromString(archive.read(f"{clone.Name}.Shape.brp").decode("utf-8"))
                require(not shape.isNull() and shape.isValid(), "BRep de profil invalide")
                require(len(shape.Edges) == 1 and shape.isClosed()
                        and shape.Edges[0].Curve.TypeId == "Part::GeomCircle", "Section terminale non circulaire")
                circle = shape.Edges[0].Curve
                require(abs(shape.Edges[0].Length - 2 * math.pi * circle.Radius) <= 1e-8,
                        "Section terminale incomplète")
                current_shapes[clone.Name] = (circle.Center, circle.Axis, circle.Radius)
            shapes.append(current_shapes)
            properties.append(current_properties)
    require(properties[0] == properties[1], "Lien, échelle ou connectivité modifiés")
    errors = {}
    for name, (center, axis, radius) in shapes[0].items():
        new_center, new_axis, new_radius = shapes[1][name]
        error = {"center_error_mm": (center - new_center).Length,
                 "axis_vector_error": min((axis - new_axis).Length, (axis + new_axis).Length),
                 "radius_error_mm": abs(radius - new_radius)}
        require(max(error.values()) <= 1e-8, f"Profil terminal modifié : {name}")
        errors[name] = error
    return errors


def matrix_error(a, b):
    return max(abs(x - y) for x, y in zip(a, b, strict=True))


def compare_cable_document(run, file, before, after, generated, clones):
    derived_shapes = {f"{name}.Shape.brp" for name in (*generated, *clones)}
    with ZipFile(run / "reference" / file) as source, ZipFile(run / "candidate" / file) as saved:
        immutable = {name for name in source.namelist() if name.endswith(".brp") and name not in derived_shapes}
        require(immutable == {name for name in saved.namelist() if name.endswith(".brp") and name not in derived_shapes}
                and all(source.read(name) == saved.read(name) for name in immutable), "BRep source auxiliaire modifié")
        hierarchy = []
        for archive in (source, saved):
            document = ET.fromstring(archive.read("Document.xml"))
            hierarchy.append([ET.tostring(node).strip() for node in document.findall(
                './ObjectData/Object/Properties/Property[@name="Group"]')])
        require(hierarchy[0] == hierarchy[1], "Hiérarchie du document câble modifiée")
    require(before.keys() == after.keys(), "Objets du document câble modifiés")
    for key, row in after.items():
        old = before[key]
        if key in clones:
            ignored = {"placement", "shape_sha256"}
        elif key in generated or row["type"] == "App::Part":
            ignored = {"shape_sha256"}
        elif row["type"] in ("App::Plane", "App::Line", "App::Point") and row["placement"] is not None:
            require(matrix_error(row["placement"], old["placement"]) <= 1e-8, f"Repère natif déplacé : {key}")
            ignored = {"placement", "shape_sha256"}
        else:
            ignored = set()
        diff = [col for col in row if col not in ignored and row[col] != old[col]]
        require(not diff, f"Objet natif modifié : {key} {diff}")
    return len(immutable)


def measure(run, phase, problem, opened, links, records, shapes, objects):
    file, _, cable, wire, matrix = cable_objects(problem, opened, records, objects)
    cable_id = problem["cable"]["occurrence"]
    inventory = occurrence_inventory(problem, records, shapes)
    require(len(inventory) == len(records), "Inventaire de placements incomplet")
    target = shapes[cable_id]
    constraints = problem["constraints"]
    tolerances = tuple(value(constraints, key) for key in ("distance_tolerance_mm", "volume_tolerance_mm3"))
    parameters = problem["cable_parameters"]
    ports = problem["cable"]["ports"]
    position_tol = value(constraints, "position_tolerance_mm")
    effective = native.builder.effective_wire(cable)
    world = effective.transformShape(matrix.multiply(wire.Placement.inverse().toMatrix()), True, False)
    axis = geometry.inspect_route(world, value(parameters, "minimum_bend_radius_mm"),
                                  *(value(p, "outward_axis") for p in ports),
                                  start_position=value(ports[0], "position_mm"),
                                  end_position=value(ports[1], "position_mm"),
                                  position_tolerance_mm=position_tol,
                                  tangent_tolerance_deg=value(constraints, "angle_tolerance_deg"))
    diam = cable.ProfilExterieur.DiametreExterieur.Value
    solid = geometry.inspect_solid(target)
    occupied = target.optimalBoundingBox(False, False)
    box = [[occupied.XMin, occupied.YMin, occupied.ZMin],
           [occupied.XMax, occupied.YMax, occupied.ZMax]]
    z_max = occupied.ZMax
    domain = value(problem["scene"], "domain_box_mm")
    keep_inside = all(lo >= dlo - position_tol and hi <= dhi + position_tol
                      for lo, hi, dlo, dhi in zip(*box, *domain, strict=True))
    straight = [edge["length_mm"] if edge["method"] == "analytic_line" else 0
                for edge in (axis["edge_measurements"][0], axis["edge_measurements"][-1])]
    bounds = value(constraints, "length_bounds_mm")
    length = axis["length_mm"]
    checks = {"route": axis["status"] == "pass", "solid": solid["status"] == "pass",
              "profile": abs(diam - value(parameters, "outer_diameter_mm")) <= position_tol
                         and math.isclose(solid["volume_mm3"], math.pi * diam**2 / 4 * length, rel_tol=1e-6),
              "domain": keep_inside, "nonstraight": axis["minimum_radius_mm"] is not None,
              "terminal_straights": all(x + position_tol >= value(p, "terminal_straight_min_mm")
                                        for x, p in zip(straight, ports, strict=True)),
              "length_bounds": bounds is None or bounds[0] - position_tol <= length <= bounds[1] + position_tol}
    global_clearance = value(parameters, "obstacle_clearance_mm")
    clearances = {s["id"]: s.get("obstacle_clearance_mm", {"value": global_clearance})["value"]
                  for s in problem["scenarios"]}
    obstacles = obstacle_measurement(problem, shapes, cable_id, list(clearances.values()), tolerances)
    boxes = value(problem, "forbidden_volumes")
    scenarios = {}
    for scenario in problem["scenarios"]:
        ident = scenario["id"]
        volumes = {}
        for box_spec in boxes:
            proxy = service_volume(box_spec, value(scenario, "service_travel_mm"))
            volumes[box_spec["id"]] = pair(target, proxy, value(scenario, "service_clearance_mm"), tolerances)
        gap = obstacles["minimum_clearance_mm"]
        obstacle_ok = (gap is not None and gap >= clearances[ident] - tolerances[0]
                       and all(row.get("intersection_volume_mm3", math.inf) <= tolerances[1]
                               for row in obstacles["measured"].values()))
        scenarios[ident] = {"obstacle_clearance_required_mm": clearances[ident], "obstacles_pass": obstacle_ok,
                            "service_volumes": volumes, "pass": all(checks.values()) and obstacle_ok
                            and all(row["pass"] for row in volumes.values())}
    context = {"cable": target}
    nearest = sorted(((row.get("clearance_mm", math.inf), k) for k, row in obstacles["measured"].items()))[:4]
    context.update({f"obstacle{i}": shapes[k] for i, (_, k) in enumerate(nearest)})
    for i, spec in enumerate(boxes):
        nominal = next(s for s in problem["scenarios"] if s["id"] == "nominal")
        context[f"service{i}"] = service_volume(spec, value(nominal, "service_travel_mm"))
    report = {"checks": checks, "bounds_mm": box, "max_z_mm": z_max,
              "axis": axis, "solid": solid, "diameter_mm": diam, "terminal_straights_mm": straight,
              "scenarios": scenarios, "obstacles": obstacles, "inventory": inventory,
              "document_objects": {obj.Name: reference.native_signature(obj) for obj in cable.Document.Objects},
              "local_axis_sha256": geometry.shape_sha256(wire.Shape), "visible_solids": len(shapes),
              "xlinks": len(links), "documents": len(opened)}
    if phase == "reopen":
        baseline = read(run / "baseline.json")
        build_report = read(run / "build.json")
        old = baseline["inventory"]
        require(baseline["pid"] != os.getpid() and build_report["pid"] != os.getpid(),
                "Réouverture dans le processus de construction")
        require(old.keys() == inventory.keys(), "Inventaire d’occurrences différent")
        clone_profiles = compare_terminal_profiles(run, file, cable)
        clones = {cable_id.rsplit("/", 1)[0] + "/" + name for name in clone_profiles}
        changes = {key: [col for col in row if row[col] != old[key][col]] for key, row in inventory.items()
                   if key != cable_id and key not in clones and row != old[key]}
        require(not changes, f"Autre occurrence ou géométrie modifiée : {changes}")
        require(all(not inventory[key]["visible"] and all(
            inventory[key][col] == old[key][col] for col in ("definition", "visible", "brep_sha256"))
            for key in clones), "Occurrence de profil différente")
        # La rotation dans le plan est libre pour ces seuls profils circulaires masqués.
        clone_pose_error = max(matrix_error(inventory[key]["matrix"], old[key]["matrix"]) for key in clones)
        columns = ("definition", "matrix", "visible")
        require(all(old[cable_id][col] == inventory[cable_id][col] for col in columns)
                and old[cable_id]["brep_sha256"] != inventory[cable_id]["brep_sha256"],
                "Occurrence cible modifiée ou ancien solide conservé")
        immutable = compare_cable_document(run, file, baseline["document_objects"], report["document_objects"],
                                           (wire.Name, cable.Name), clone_profiles)
        planned = read(run / "witness.json")["points_mm"]
        point_error = max((matrix.multVec(p) - native.vector(q)).Length
                          for p, q in zip(wire.Points, planned, strict=True))
        fresh = build_report["native_rebuild"]
        # Le hash BRep en mémoire avant sauvegarde et celui de l’objet relu
        # portent sur des sérialisations distinctes. Le SHA du FCStd relie
        # le cache vidé et le fichier relu. Les mesures contrôlent à nouveau
        # le chemin, le profil et le volume sur les objets de ce fichier.
        freshness_checks = {"points": point_error <= position_tol,
                            "saved_axis_differs": report["local_axis_sha256"] != baseline["local_axis_sha256"],
                            "fresh_build": fresh["cache_cleared"] and fresh["recompute_return"] and fresh["status"] == "pass",
                            "volume": abs(solid["volume_mm3"] - fresh["volume_mm3"]) <= 1e-7}
        require(all(freshness_checks.values()), f"Fraîcheur sauvegardée non démontrée : {freshness_checks}")
        report["freshness"] = {"pass": True, "max_planned_point_error_mm": point_error,
                               "saved_cable_sha256": build_report["sha256"],
                               "checks": freshness_checks,
                               "hidden_profile_circle_errors": clone_profiles,
                               "immutable_brep_members": immutable,
                               "max_hidden_profile_matrix_difference": clone_pose_error}
        objective = problem["objectives"]["primary"]
        if objective == "maximize_min_service_clearance":
            def score(measurement):
                return min(row["clearance_mm"] for row in measurement["scenarios"]["nominal"]["service_volumes"].values())
            gain = score(report) - score(baseline)
        elif objective == "minimize_max_z":
            gain = baseline["max_z_mm"] - report["max_z_mm"]
        elif objective == "minimize_axis_length":
            gain = baseline["axis"]["length_mm"] - length
        else:
            raise ValueError(f"Objectif inconnu : {objective}")
        baseline_ok = baseline["scenarios"]["nominal"]["pass"]
        gain_ok = gain >= value(problem["objectives"], "minimum_gain") - tolerances[0]
        report["comparison"] = {"primary": objective, "gain": gain,
                                "baseline_nominal_pass": baseline_ok,
                                "admissible": scenarios["nominal"]["pass"] and (not baseline_ok or gain_ok)}
    report["mesh_sha256"] = save_meshes(run / f"{phase}-views.npz", context)
    return report


def export_scene(run, problem, records, shapes):
    occurrence_inventory(problem, records, shapes)
    domain = value(problem["scene"], "domain_box_mm")
    origin = native.vector(domain[0])
    box = native.Part.makeBox(*(b - a for a, b in zip(*domain, strict=True)), origin)
    target = problem["cable"]["occurrence"]
    padding = max(value(problem["cable_parameters"], "obstacle_clearance_mm"),
                  *(s.get("obstacle_clearance_mm", {"value": 0})["value"] for s in problem["scenarios"]))
    selected = [(key, shape) for key, shape in sorted(shapes.items())
                if key != target and native.box_gap(box, shape) <= padding + 1e-6]
    geometry = {f"o{i}": shape for i, (_, shape) in enumerate(selected)}
    digest = save_meshes(run / "solver-scene.npz", geometry)
    return {"schema": "v4.routing-obstacles/1", "frame": problem["scene"]["frame"], "length_unit": "mm",
            "root_sha256": problem["scene"]["root_sha256"], "deflection_mm": 0.1,
            "mesh_sha256": digest, "obstacles": [
                {"mesh": f"o{i}", "occurrence": key, "definition": records[key]["definition"],
                 "world_matrix": records[key]["matrix"], "brep_sha256": records[key]["shape_sha256"]}
                for i, (key, _) in enumerate(selected)]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("baseline", "build", "reopen", "extract"))
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    run = reference.canonical(args.run.absolute())
    require(run.is_relative_to(reference.WORKSPACE / ".runtime/v4/evaluation") and run.is_dir(),
            "Dossier privé V4 requis")
    output = run / f"{args.phase}.json"
    require(not output.exists(), f"Reçu déjà écrit : {output}")
    freeze_path = run / "freeze.json"
    freeze = read(freeze_path)
    problem = read(checked_reference(freeze["problem"]))
    require(problem["schema"] == "v4.routing-problem/1", "Version de contrat différente")
    for row in freeze["inputs"]:
        checked_reference(row)
    receipt, closure, hashes = reference.sealed_source()
    require(problem["scene"]["entry"] == reference.ENTRY
            and problem["scene"]["root_sha256"] == hashes[reference.ENTRY]
            and checked_reference(problem["scene"]["closure"]) == reference.D0 / "source_closure.json",
            "Identité de scène différente")
    before = protected_hashes(hashes)
    started = perf_counter()
    phase = args.phase
    root = run / ("reference" if phase in ("baseline", "extract") else "candidate")
    try:
        if phase in ("baseline", "build"):
            stage(reference.SEALED, root, hashes)
        expected = hashes
        if phase == "reopen":
            build_report = read(run / "build.json")
            require(build_report["freeze_sha256"] == sha256(freeze_path)
                    and build_report["witness_sha256"] == sha256(run / "witness.json")
                    and read(run / "baseline.json")["freeze_sha256"] == sha256(freeze_path),
                    "Gel, témoin ou baseline modifiés")
            expected = build_report["files_sha256"]
            file = problem["cable"]["definition"].split("#")[0]
            require(expected.keys() == hashes.keys() and build_report["file"] == file
                    and {k for k in expected if expected[k] != hashes[k]} == {file}
                    and build_report["sha256"] == expected[file], "Reçu d’écriture hors périmètre")
        require(reference.closure_hashes(root, expected) == expected, "Empreintes de la copie différentes")
        _, opened, links, records, shapes, objects = reference.open_assembly(root, receipt, closure, expected)
        if phase == "build":
            report = build(run, problem, opened, records, objects, hashes)
        elif phase == "extract":
            report = export_scene(run, problem, records, shapes)
        else:
            report = measure(run, phase, problem, opened, links, records, shapes, objects)
    finally:
        reference.close_all()
    require(before == protected_hashes(hashes), "Sources CAO altérées")
    if phase != "build":
        require(reference.closure_hashes(root, expected) == expected, "Copie altérée pendant la lecture")
    report.update(pid=os.getpid(), elapsed_s=perf_counter() - started,
                  freeze_sha256=sha256(freeze_path), finalized=True)
    publish(output, report)
    print(output, flush=True)


if __name__ == "__main__":
    main()
