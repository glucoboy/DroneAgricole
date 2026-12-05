"""Vérification et copie des seules entrées publiques de la reconstruction M1."""

import argparse
import json
from math import asin, degrees
from pathlib import Path
from shutil import copyfile

import numpy as np

from ..m0.inputs import load_problem, read_json, require, sha256
from ..m0.reconciliation import load_terminals
from ..m1.fillets import domain_clearance_mm, evaluate, fillet, self_clearance


WORKSPACE = Path(__file__).resolve().parents[3]
ROOT = WORKSPACE / ".runtime/v4/m2"
HANDOFF = WORKSPACE / "docs/verification/v4/m1/handoff.json"
PLAN_SHA = "e4747e3261581cf12bee2b1d31f689524075641f8f93947bc7f8184e6952d795"
PUBLIC = ("case-a.json", "extract.json", "solver-scene.npz")
NATIVE_SECONDS = 600
NATIVE_BYTES = 4 * (1 << 30)


def write_json(path, data):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")


def checked(row):
    path = (WORKSPACE / row["path"]).resolve(strict=True)
    require(path.is_relative_to(WORKSPACE) and sha256(path) == row["sha256"]
            and path.stat().st_size == row.get("bytes", path.stat().st_size),
            path, "référence gelée différente")
    return path


def same(actual, expected, tolerance, where):
    require(np.allclose(actual, expected, rtol=0, atol=tolerance),
            where, f"écart de recomposition : {actual!r} / {expected!r}")


def validate_plan(plan, problem):
    require((plan["schema"], plan["status"], plan["frame"], plan["length_unit"], plan["matrix_convention"])
            == ("v4.m1-route/1", "CANDIDATE_M1", "assembly_root", "mm", "row-major_4x4_column_vector"),
            "M1", "version, statut ou repère différent")
    route = plan["route"]
    same(plan["cable_diameter_mm"], 2 * problem.cable_radius_mm, 1e-12, "diamètre")
    require(len(plan["ports"]) == len(problem.ports), "M1", "ports incomplets")
    for row, port in zip(plan["ports"], problem.ports, strict=True):
        require(row["id"] == port.id, row, "port différent")
        for field, measured in (("position_mm", port.position_mm), ("outward_axis", port.outward_axis),
                                ("straight_mm", port.straight_mm)):
            same(row[field], measured, 1e-12, port.id)
    primitives = fillet(route["wire_points_mm"], problem, plan["bend_radius_mm"])
    for expected, reproduced in zip(route["primitives"], primitives, strict=True):
        require(expected.keys() == reproduced.keys(), expected, "format de primitive différent")
        for field, value in reproduced.items():
            if isinstance(value, str):
                require(expected[field] == value, expected, f"{field} différent")
            else:
                same(expected[field], value, 1e-10, field)
    same(sum(row["length_mm"] for row in primitives), route["axis_length_mm"], 1e-10, "longueur")
    check = self_clearance(primitives, problem)
    require(check["state"] == "FREE" and check == route["self_clearance"],
            "M1", "injectivité du balayage non établie")
    domain = domain_clearance_mm(primitives, problem)
    require(domain >= 0, "M1", "domaine balayé insuffisant")
    same(domain, route["domain_clearance_mm"], 1e-10, "garde au domaine")
    return primitives


def verify_proofs(plan, problem, terminal, terminal_sha, authority_sha, lots):
    from ..m1.proofs import Proofs, query

    proofs = Proofs(plan["inputs_sha256"], problem, authority_sha)
    for gel, gel_sha, receipt, receipt_sha in lots:
        proofs.add(gel, gel_sha, receipt, receipt_sha)
    terminals = load_terminals(problem, terminal["terminals"], "M0 bis")
    route = plan["route"]
    require(set(route["scenarios"]) == {row.id for row in problem.scenarios}, "M1", "scénarios différents")
    for scenario in problem.scenarios:
        result = route["scenarios"][scenario.id]
        required_service = max(scenario.service_clearance_mm, plan["service_floor_mm"]) if (
            scenario.id == plan["scenario"]) else scenario.service_clearance_mm
        require(result["solid_required_mm"] == scenario.obstacle_clearance_mm
                and result["service_required_mm"] == required_service and result["state"] == "FREE",
                scenario.id, "critères ou résultat agrégé différents")
        for primitive, row in zip(route["primitives"], result["primitives"], strict=True):
            proof = row["proof"]
            if primitive["kind"] == "terminal":
                port = primitive["port_id"]
                observation = terminals[port, scenario.id]
                require(proof == {"kind": "native_flat_terminal", "receipt_sha256": terminal_sha, "port_id": port}
                        and observation.state == "FREE", port, "autorité terminale différente")
                solid, services = observation.solid_bounds_mm, observation.service_bounds_mm
            else:
                spec = query(primitive, evaluate)
                measurement = proofs.measurements[spec["id"]]
                observation = measurement.observation
                require(measurement.spec == spec and proof["kind"] == "continuous_axis_capsule"
                        and proof["query_id"] == spec["id"] and proof["receipt_sha256"] == measurement.receipt_sha256
                        and proof["query_sha256"] == measurement.query_sha256
                        and proof["solid_occurrence"] == observation["solid_occurrence"]
                        and proof["critical_mm"] == observation["critical_mm"],
                        spec["id"], "primitive et reçu non appariés")
                radius = problem.cable_radius_mm
                solid = tuple(observation[f"solid_{bound}_mm"] - radius for bound in ("lower", "upper"))
                services = {key: tuple(value[f"{bound}_mm"] - radius for bound in ("lower", "upper"))
                            for key, value in observation["service"][scenario.id].items()}
            same(row["obstacle_clearance_bounds_mm"], solid, 1e-12, proof["kind"])
            require(row["state"] == row["solid_state"] == "FREE" and solid[0] >= scenario.obstacle_clearance_mm
                    and row["service_states"] == {key: "FREE" for key in services}
                    and services.keys() == row["service_clearance_bounds_mm"].keys(),
                    proof["kind"], "primitive non admise")
            for key, bounds in services.items():
                same(row["service_clearance_bounds_mm"][key], bounds, 1e-12, key)
                require(bounds[0] >= required_service, key, "garde primitive insuffisante")
        same(result["solid_lower_mm"], min(row["obstacle_clearance_bounds_mm"][0]
                                           for row in result["primitives"]), 1e-12, scenario.id)
        for box in problem.service_boxes:
            same(result["service_lower_mm"][box.id], min(row["service_clearance_bounds_mm"][box.id][0]
                 for row in result["primitives"]), 1e-12, box.id)


def prepare(run):
    require(run.parent == ROOT and not run.exists(), run, "dossier M2 neuf attendu")
    handoff = read_json(HANDOFF)
    require(handoff["status"] == "READY_M1" and handoff["artifacts"]["plan"]["sha256"] == PLAN_SHA,
            HANDOFF, "plan original M1 indisponible")
    refs = handoff["input_refs"]
    for row in refs["handoffs"]:
        checked(row)
    checked(handoff["environment_ref"])
    sources = {name: checked(row) for name, row in zip(PUBLIC, refs["solver_payload"], strict=True)}
    for key in ("plan", "protocol"):
        sources["route.json" if key == "plan" else "m1-protocol.json"] = checked(handoff["artifacts"][key])
    for key in ("d0_closure", "initial_native_receipt", "initial_native_queries", "initial_partition"):
        sources[Path(refs[key]["path"]).name if key == "d0_closure" else key + Path(refs[key]["path"]).suffix] = checked(refs[key])
    plan = read_json(sources["route.json"], PLAN_SHA)
    protocol = read_json(sources["m1-protocol.json"])
    problem = load_problem(sources["case-a.json"])
    identity = {role: sha256(sources[name]) for role, name in zip(("problem", "extract", "archive"), PUBLIC, strict=True)}
    identity["root"] = problem.root_sha256
    require(plan["inputs_sha256"] == protocol["inputs_sha256"] == identity,
            "M1", "problème, extraction, archive ou scène différents")
    initial_sha = refs["initial_native_receipt"]["sha256"]
    terminal = read_json(sources["initial_native_receipt.json"], initial_sha)
    require(terminal["finalized"] and protocol["initial_receipt_sha256"] == initial_sha
            and terminal["query_sha256"] == refs["initial_native_queries"]["sha256"],
            "M0 bis", "autorité terminale incompatible")
    lots = []
    for index, row in enumerate(handoff["artifacts"]["native_lots"], start=1):
        gel, receipt = checked(row["freeze"]), checked(row["receipt"])
        copies = {f"native-{index}/{name}": path for name, path in (
            ("queries.json", gel), ("native-results.json", receipt),
            ("native-queries.json", receipt.with_name("native-queries.json")))}
        sources.update(copies)
        lots.append((gel, row["freeze"]["sha256"], receipt, row["receipt"]["sha256"]))
    require(len(lots) == 2, "M1", "deux lots natifs attendus")
    validate_plan(plan, problem)
    authority = next(row for row in refs["handoffs"] if "/m0-bis/" in row["path"])
    verify_proofs(plan, problem, terminal, initial_sha, authority["sha256"], lots)
    report = {
        "schema": "v4.m2-protocol/1", "level": 1, "input_files": {
            name: {"source": path.relative_to(WORKSPACE).as_posix(), "sha256": sha256(path)}
            for name, path in sources.items()},
        "budgets": {"maximum_builds": 3, "maximum_corrections": 2, "maximum_route_revisions": 1,
                    "native_seconds": NATIVE_SECONDS, "native_peak_working_set_bytes": NATIVE_BYTES},
        "tolerances": {"position_mm": problem.position_tolerance_mm,
                       "angular_deg": read_json(sources["case-a.json"])["constraints"]["angle_tolerance_deg"]["value"],
                       "distance_mm": problem.distance_tolerance_mm,
                       "intersection_mm3": problem.volume_tolerance_mm3,
                       "comparison_length_mm": problem.position_tolerance_mm,
                       "comparison_angle_deg": degrees(2 * asin(problem.distance_tolerance_mm / (
                           2 * problem.minimum_bend_radius_mm))),
                       "native_radius_comparison_mm": problem.distance_tolerance_mm,
                       "native_endpoint_roundtrip_mm": 1e-8,
                       "sweep_volume_relative": 1e-6,
                       "reopen_volume_mm3": 1e-7},
        "criteria": {"curve": "lignes et cercles orientés, couverture analytique symétrique complète",
                     "comparison_angle": "corde de la tolérance de distance au rayon minimal du contrat",
                     "reopen_volume": "contrôle de fraîcheur P0-C bis, comparé avant/après sauvegarde",
                     "sweep_volume": "cohérence section fois longueur P0-C bis, à balayage injectif",
                     "range": "aucune marge contractuelle réduite",
                     "expectations": {"files": 150, "documents": 137, "xlinks": 375,
                                      "occurrences": 2772, "visible_solids": 565}}}
    run.mkdir(parents=True)
    for name, path in sources.items():
        target = run / "input" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copyfile(path, target)
        require(sha256(target) == report["input_files"][name]["sha256"], target, "copie différente")
    write_json(run / "protocol.json", report)
    print(sha256(run / "protocol.json"), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    prepare(parser.parse_args().run.resolve())
