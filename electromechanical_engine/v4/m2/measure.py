"""Mesures OCCT de référence et du candidat sauvegardé, résolution par occurrence."""

import math
import os
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import numpy as np

from ..m0.inputs import load_problem
from ..m1.contracts import compare_native
from ..m1.fillets import self_clearance, sweep_bounds_mm
from . import curves
from .inputs import PLAN_SHA, read_json, sha256
from .native import geometry, global_errors, native, p0, reference, require, require_fresh_signatures


def pair(left, right, tolerance):
    solids = sorted((native.box_gap(left, part), index, part) for index, part in enumerate(right.Solids))
    require(bool(solids), "Obstacle sans solide")
    gap, points = math.inf, None
    intersection = 0.
    tested = 0
    for bound, _, part in solids:
        if bound > max(gap, tolerance) + tolerance:
            break
        tested += 1
        if bound <= tolerance:
            common = left.common(part)
            require(common.isNull() or common.isValid(), "Booléen BRep invalide")
            volume = common.Volume
            require(math.isfinite(volume) and volume >= 0, "Volume d’intersection indéterminé")
            intersection += volume
        if bound <= gap + tolerance:
            distance, contacts, _ = left.distToShape(part)
            require(math.isfinite(distance) and distance >= 0 and bool(contacts),
                    "Distance BRep ou points témoins indéterminés")
            if distance < gap:
                gap, points = distance, [list(point) for point in contacts[0]]
    require(math.isfinite(gap) and points and np.isfinite(points).all() and math.isfinite(intersection),
            "Paire BRep incomplète")
    return {"clearance_mm": gap, "intersection_volume_mm3": intersection, "points_mm": points,
            "constituent_solids": len(solids), "solids_measured": tested,
            "solid_exclusion_minimum_bound_mm": solids[tested][0] if tested < len(solids) else None}


def service_clearance(solid, axis, radius, proxy, tolerance):
    observed = pair(solid, proxy, tolerance)
    if observed["intersection_volume_mm3"] > 0 or observed["clearance_mm"] <= tolerance:
        return observed

    # L'extremum solide-solide peut manquer une arête de la boîte. Pour
    # borner la vraie garde, mesurer toutes les arêtes d'axe à sa coque.
    # Le tube est inclus dans l'enveloppe des boules de rayon r. Un point
    # vérifié sur la matière referme la borne dans l'autre sens.
    boundary = native.Part.makeCompound(proxy.Shells)
    minimum = math.inf
    closest = None
    for edge in axis.OrderedEdges:
        require(not any(proxy.isInside(vertex.Point, tolerance, False) for vertex in edge.Vertexes),
                "Axe dans un gabarit malgré une distance solide-solide positive")
        distance, contacts, _ = edge.distToShape(boundary, tolerance / 10)
        require(math.isfinite(distance) and distance >= 0 and bool(contacts),
                "Distance de l’axe au gabarit indéterminée")
        a, b = min(contacts, key=lambda points: abs((points[0] - points[1]).Length - distance))
        require(abs((a - b).Length - distance) <= 2 * tolerance, "Témoin OCCT d’axe incohérent")
        if distance < minimum:
            minimum, closest = distance, (a, b, edge)
    require(closest is not None, "Axe vide dans la mesure de service")
    lower = max(0., minimum - radius - tolerance)
    centre, goal, edge = closest
    upper = observed["clearance_mm"]
    points = observed["points_mm"]
    if minimum > radius:
        direction = edge.tangentAt(edge.Curve.parameter(centre))
        radial = goal - centre
        radial -= direction * radial.dot(direction)
        if radial.Length > tolerance:
            on_tube = centre + radial * (radius / radial.Length)
            solid_error, actual, _ = native.Part.Vertex(on_tube).distToShape(solid, tolerance / 10)
            require(math.isfinite(solid_error) and solid_error >= 0 and actual, "Témoin du solide indéterminé")
            if solid_error <= tolerance:
                # Le point de la boîte est lui-même issu d'une distance à sa coque.
                witness = actual[0][1]
                candidate = (witness - goal).Length
                if candidate < upper:
                    upper, points = candidate, [list(witness), list(goal)]
    require(lower <= upper + tolerance and upper - lower <= 2 * tolerance,
            f"Garde au gabarit insuffisamment encadrée : [{lower}, {upper}] mm")
    observed.update(clearance_mm=upper, points_mm=points, clearance_lower_mm=lower,
                    clearance_interval_mm=[min(lower, upper), upper],
                    raw_solid_clearance_mm=observed["clearance_mm"],
                    axis_clearance_mm=minimum, method="continuous_occt_axis_and_saved_solid_witness")
    return observed


def verify_service_monotonicity(scenarios, tolerance, volume_tolerance):
    ordered = sorted(scenarios.values(), key=lambda row: row["service_travel_mm"])
    for small, big in zip(ordered, ordered[1:]):
        for key, broader in big["service_volumes"].items():
            narrower = small["service_volumes"][key]
            if "clearance_mm" not in narrower or "clearance_mm" not in broader:
                return False
            if broader.get("clearance_lower_mm", broader["clearance_mm"]) > narrower["clearance_mm"] + tolerance:
                return False
            if broader["intersection_volume_mm3"] + volume_tolerance < narrower["intersection_volume_mm3"]:
                return False
    return True


def measure_obstacles(solid, shapes, target, clearances, tolerance):
    others = sorted((native.box_gap(solid, shape), ident) for ident, shape in shapes.items() if ident != target)
    cache = {}
    checks = dict(native_checks=0, compound_checks=0, exact_cache_hits=0)
    measured, excluded = {}, {}
    gap, critical = math.inf, None
    for bound, ident in others:
        obstacle = shapes[ident]
        try:
            require(not obstacle.isNull() and native.check_native_shape(obstacle, cache, checks),
                    "BRep visible invalide")
            if bound > max(gap, max(clearances), tolerance) + tolerance:
                excluded[ident] = bound
            else:
                row = pair(solid, obstacle, tolerance)
                measured[ident] = row
                if row["clearance_mm"] < gap:
                    gap, critical = row["clearance_mm"], ident
        except (ValueError, RuntimeError) as error:
            measured[ident] = {"unknown": str(error)}
    unknown = sum("unknown" in row for row in measured.values())
    require(len(others) == len(measured) + len(excluded), "Périmètre des paires non couvert")
    return {"pairs": len(others), "aabb_excluded": len(excluded), "aabb_lower_bounds_mm": excluded,
            "aabb_minimum_lower_bound_mm": min(excluded.values(), default=None),
            "measured": measured, "unknown": unknown, "brep_validation": checks,
            "minimum_clearance_mm": gap if critical else None, "critical_occurrence": critical,
            "critical_points_mm": measured[critical]["points_mm"] if critical else None,
            "maximum_intersection_volume_mm3": max((row["intersection_volume_mm3"] for row in measured.values()
                                                    if "unknown" not in row), default=None)}


def bbox(shape):
    bb = shape.optimalBoundingBox(False, False)
    return [[bb.XMin, bb.YMin, bb.ZMin], [bb.XMax, bb.YMax, bb.ZMax]]


def compare_persisted_metadata(old, new, cable, wire, clones, document_objects, edge_counts):
    properties = []
    identities = []
    for path in (old, new):
        with ZipFile(path) as archive:
            xml = ET.fromstring(archive.read("Document.xml"))
        identities.append([row.attrib for row in xml.findall("./Objects/Object")])
        values = {}
        for obj in xml.findall("./ObjectData/Object"):
            for prop in obj.findall("./Properties/Property"):
                prop.attrib.pop("status", None)
                values[obj.attrib["name"], prop.attrib["name"]] = ET.tostring(prop).strip()
        properties.append(values)
    before, after = properties
    require(identities[0] == identities[1] and before.keys() == after.keys(), "Identités ou propriétés natives modifiées")
    allowed = {(wire.Name, "FilletRadius"), (wire.Name, "Length"), (cable.Name, "BaseWireFilletRadius"),
               (cable.Name, "Length"), (cable.ProfilExterieur.Name, "AttacherEngine")}
    allowed.update((name, prop) for name in clones for prop in
                   ("AttacherEngine", "Placement", "AttachmentOffset", "AttachmentSupport"))
    allowed.update((name, "Placement") for name, row in document_objects.items()
                   if row["type"] in ("App::Plane", "App::Line", "App::Point"))
    changed = {key for key, value in before.items() if value != after[key]}
    require(changed <= allowed, f"Métadonnées natives ou liens modifiés : {changed - allowed}")
    def endpoint_support(value, edge_count):
        support = ET.fromstring(value).find("LinkSubList")
        require(support is not None and support.get("count") == "2" and len(support) == 2
                and all(link.tag == "Link" and link.get("obj") == wire.Name for link in support),
                "Les profils terminaux doivent rester attachés au Wire")
        subelements = {link.get("sub") for link in support}
        if subelements == {"Vertex1", "Edge1"}:
            return "start"
        require(subelements == {f"Vertex{edge_count + 1}", f"Edge{edge_count}"},
                f"Attache de profil hors terminal : {subelements}")
        return "end"

    attachments = {}
    for name in clones:
        key = name, "AttachmentSupport"
        original, candidate = [endpoint_support(source[key], count) for source, count in
                               zip((before, after), edge_counts, strict=True)]
        require(original == candidate, f"Support terminal changé : {name}")
        attachments[name] = candidate
    require(set(attachments.values()) == {"start", "end"}, "Les deux faces terminales doivent être attachées")
    return [f"{name}.{key}" for name, key in sorted(changed)], attachments


def check_reopen(run, root, problem, report, cable, wire, matrix, plan, tolerance, *, plan_sha=PLAN_SHA):
    baseline = read_json(run / "baseline.json")
    built = read_json(run / "build.json")
    require(os.getpid() not in {baseline["pid"], built["pid"]}
            and baseline["protocol_sha256"] == built["protocol_sha256"], "Réouverture ou protocole non indépendant")
    saved = read_json(run / "presentation.json")
    # La correction de présentation a comparé tous les membres natifs du
    # premier candidat à ceux du fichier effectivement ouvert. Les utilitaires
    # P0-C bis comparent les membres natifs depuis le premier candidat.
    old, new = baseline["inventory"], report["inventory"]
    target, file = problem["cable"]["occurrence"], built["file"]
    require(old.keys() == new.keys(), "Inventaire des occurrences modifié")
    clones = p0.compare_terminal_profiles(run, file, cable)
    clone_keys = {target.rsplit("/", 1)[0] + "/" + name for name in clones}
    require(all(new[key] == old[key] for key in old.keys() - {target} - clone_keys),
            "Géométrie ou placement d’une autre occurrence modifié")
    same = ("definition", "matrix", "visible")
    require(all(new[target][key] == old[target][key] for key in same)
            and new[target]["brep_sha256"] != old[target]["brep_sha256"], "Identité de la cible ou solide périmé")
    require(all(not new[key]["visible"] and all(new[key][col] == old[key][col] for col in (
        "definition", "visible", "brep_sha256")) for key in clone_keys), "Profil terminal dérivé différent")
    immutable = p0.compare_cable_document(run, file, baseline["document_objects"], report["document_objects"],
                                          (wire.Name, cable.Name), clones)
    persisted, attachments = compare_persisted_metadata(
        run / "reference" / file, root / file, cable, wire, clones, report["document_objects"],
        [len(row["axis"]["edge_measurements"]) for row in (baseline, report)])
    point_error = max(global_errors(wire.Points, matrix, plan["route"]["wire_points_mm"]))
    fresh = built["native_rebuild"]
    volume_delta = report["solid"]["volume_mm3"] - fresh["volume_mm3"]
    require_fresh_signatures(baseline["local_axis_sha256"], report["local_axis_sha256"],
                             baseline["local_solid_sha256"], report["local_solid_sha256"])
    require(point_error <= tolerance["native_endpoint_roundtrip_mm"]
            and sha256(root / file) == saved["sha256"]
            and fresh["cache_cleared"] and fresh["recompute_return"] and fresh["status"] == "pass"
            and abs(volume_delta) <= tolerance["reopen_volume_mm3"],
            "Fraîcheur de l’axe et du solide rouverts non établie")
    report["freshness"] = {"pass": True, "plan_sha256": plan_sha, "point_error_mm": point_error,
                           "signed_reopened_volume_delta_mm3": volume_delta,
                           "radius_property_mm": wire.FilletRadius.Value,
                           "saved_cable_sha256": saved["sha256"], "immutable_brep_members": immutable,
                           "derived_persisted_properties_changed": persisted,
                           "profile_terminal_attachments": attachments,
                           "unchanged_occurrences": len(old) - len(clone_keys) - 1,
                           "hidden_profile_circle_errors": clones,
                           "hidden_profile_matrix_error": max(p0.matrix_error(new[key]["matrix"], old[key]["matrix"])
                                                              for key in clone_keys)}
    return baseline


def objective(problem, baseline, report):
    spec = problem["objectives"]
    primary = spec["primary"]
    before = baseline["scenarios"]["nominal"]["service_volumes"]
    after = report["scenarios"]["nominal"]["service_volumes"]
    required = p0.value(spec, "minimum_gain")
    if primary == "maximize_min_service_clearance" and any("unknown" in row for row in (*before.values(), *after.values())):
        return {"primary": primary, "minimum_gain_mm": required, "gain_mm": None, "gain_pass": False}
    result = compare_native(problem, baseline, report)
    lower = result["gain_mm"]
    if primary == "maximize_min_service_clearance":
        lower = min(row.get("clearance_lower_mm", row["clearance_mm"]) for row in after.values()) - result["baseline_mm"]
    return {**result, "gain_lower_mm": lower, "gain_pass": lower >= required}


def observe(problem, contract, limits, opened, links, records, shapes, objects):
    """Mesure un câble ouvert, pour le contrat statique explicite de la scène."""
    file, document, cable, wire, matrix = p0.cable_objects(problem, opened, records, objects)
    target = problem["cable"]["occurrence"]
    solid_shape = shapes[target]
    tol, vtol = limits["distance_mm"], limits["intersection_mm3"]
    radius = contract.minimum_bend_radius_mm
    ports = problem["cable"]["ports"]
    world = curves.world_wire(cable, wire, matrix)
    rows = curves.primitives(world, p0.value(ports[0], "position_mm"), limits["position_mm"])
    axis = geometry.inspect_route(world, radius, *(p0.value(port, "outward_axis") for port in ports),
                                  start_position=p0.value(ports[0], "position_mm"),
                                  end_position=p0.value(ports[1], "position_mm"),
                                  position_tolerance_mm=limits["position_mm"],
                                  tangent_tolerance_deg=limits["angular_deg"])
    straight = [sum(row["length_mm"] for row in group) if kind == "line" else 0.
                for kind, group in (curves.groups(rows)[0], curves.groups(rows)[-1])]
    solid = geometry.inspect_solid(solid_shape)
    axis_box, occupied = bbox(world), bbox(solid_shape)
    diameter = cable.ProfilExterieur.DiametreExterieur.Value
    expected_volume = math.pi * diameter**2 / 4 * axis["length_mm"]
    injection = self_clearance(rows, contract)
    analytic = np.asarray([sweep_bounds_mm(row, diameter/2) for row in rows])
    swept_box = np.array([analytic[:, 0].min(axis=0), analytic[:, 1].max(axis=0)])
    sweep_error = float(np.max(np.abs(swept_box - occupied)))
    domain = float(min(*(np.asarray(occupied[0]) - contract.domain_mm[0]),
                       *(contract.domain_mm[1] - np.asarray(occupied[1]))))
    checks = {"wire": axis["status"] == "pass", "solid": solid["status"] == "pass",
              "round_profile_and_volume": abs(diameter/2 - contract.cable_radius_mm) <= tol
                 and math.isclose(solid["volume_mm3"], expected_volume, rel_tol=limits["sweep_volume_relative"]),
              "inside_domain": domain >= 0,
              "terminal_straights": all(value + tol >= port.straight_mm
                                        for value, port in zip(straight, contract.ports, strict=True))}
    obstacles = measure_obstacles(solid_shape, shapes, target, [s.obstacle_clearance_mm for s in contract.scenarios], tol)
    scenarios = {}
    for scenario in contract.scenarios:
        definitions = p0.value(problem, "forbidden_volumes")
        boxes = {}
        for definition in definitions:
            try:
                proxy = p0.service_volume(definition, scenario.service_travel_mm)
                row = service_clearance(solid_shape, world, diameter/2, proxy, tol)
                row["pass"] = row.get("clearance_lower_mm", row["clearance_mm"]) >= scenario.service_clearance_mm - tol and (
                    row["intersection_volume_mm3"] <= vtol)
            except (ValueError, RuntimeError) as error:
                row = {"pass": False, "unknown": str(error)}
            boxes[definition["id"]] = row
        valid = not obstacles["unknown"] and obstacles["minimum_clearance_mm"] is not None
        obstacles_pass = (valid and obstacles["minimum_clearance_mm"] >= scenario.obstacle_clearance_mm - tol
                          and obstacles["maximum_intersection_volume_mm3"] <= vtol)
        scenarios[scenario.id] = {"solid_clearance_required_mm": scenario.obstacle_clearance_mm,
                                  "service_clearance_required_mm": scenario.service_clearance_mm,
                                  "service_travel_mm": scenario.service_travel_mm,
                                  "service_volumes": boxes, "obstacles_pass": obstacles_pass,
                                  "pass": all(checks.values()) and obstacles_pass and all(b["pass"] for b in boxes.values())}
    report = {"file": file, "occurrence": target, "checks": checks, "axis": axis, "solid": solid,
              "terminal_straights_mm": straight, "diameter_mm": diameter, "axis_bounds_mm": axis_box,
              "bounds_mm": occupied, "max_axis_z_mm": axis_box[1][2], "max_solid_z_mm": occupied[1][2],
              "analytic_sweep_aabb_max_error_mm": sweep_error, "domain_clearance_mm": float(domain),
              "self_clearance": injection, "expected_sweep_volume_mm3": expected_volume,
              "scenarios": scenarios, "obstacles": obstacles, "primitives": rows,
              "documents": len(opened), "xlinks": len(links), "native_paths": len(records), "visible_solids": len(shapes),
              "inventory": p0.occurrence_inventory(problem, records, shapes),
              "local_axis_sha256": geometry.shape_sha256(wire.Shape),
              "local_solid_sha256": geometry.shape_sha256(cable.Shape),
              "document_objects": {obj.Name: reference.native_signature(obj) for obj in document.Objects}}
    return report, cable, wire, matrix


def measure(run, root, phase, problem, opened, links, records, shapes, objects, plan, protocol,
            *, contract_path=None, plan_sha=PLAN_SHA):
    limits = protocol["tolerances"]
    contract = load_problem(contract_path or run / "input/case-a.json")
    report, cable, wire, matrix = observe(problem, contract, limits, opened, links, records, shapes, objects)
    if protocol.get("invariants"):
        from ..m1.contracts import verify_native_invariants

        report["invariants"] = verify_native_invariants(protocol["invariants"], cable, wire)
    if phase == "reopen":
        extra_checks = {"injective_sweep": report["self_clearance"]["state"] == "FREE",
                        "analytic_solid_bounds": report["analytic_sweep_aabb_max_error_mm"] <= limits["position_mm"],
                        "monotone_service": verify_service_monotonicity(
                            report["scenarios"], limits["distance_mm"], limits["intersection_mm3"])}
        report["checks"].update(extra_checks)
        obstacles, scenarios = report["obstacles"], report["scenarios"]
        for scenario in scenarios.values():
            scenario["pass"] &= all(extra_checks.values())
        baseline = check_reopen(run, root, problem, report, cable, wire, matrix, plan, limits, plan_sha=plan_sha)
        require(baseline.get("invariants") == report.get("invariants"), "Identité fonctionnelle native modifiée")
        report["correspondence"] = curves.compare(report["primitives"], plan["route"]["primitives"],
                                                  limits, contract.minimum_bend_radius_mm)
        comparison = objective(problem, baseline, report)
        deltas = {}
        for ident, proof in plan["route"]["scenarios"].items():
            deltas[ident] = {
                "solid_mm": obstacles["minimum_clearance_mm"] - proof["solid_lower_mm"]
                if obstacles["minimum_clearance_mm"] is not None and not obstacles["unknown"] else None,
                "service_mm": {name: boxes["clearance_mm"] - proof["service_lower_mm"][name]
                               if "clearance_mm" in boxes else None
                               for name, boxes in scenarios[ident]["service_volumes"].items()}}
        consistent = all(value is not None and value >= -limits["distance_mm"] for row in deltas.values()
                         for value in (row["solid_mm"], *row["service_mm"].values()))
        comparison.update(baseline_nominal_pass=baseline["scenarios"]["nominal"]["pass"],
                          native_minus_m1_lower_bounds=deltas, lower_bounds_consistent=consistent,
                          admissible=scenarios["nominal"]["pass"] and comparison["gain_pass"] and consistent)
        report["comparison"] = comparison
    return report
