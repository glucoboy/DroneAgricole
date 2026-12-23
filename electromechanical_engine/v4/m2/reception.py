"""Réception D.0 avec des entrées explicites pour chaque liaison statique."""

import argparse
import json
import os
from pathlib import Path
from shutil import copyfile
from time import perf_counter

from ..m0.inputs import load_problem, read_json, reference_path, require, scalar, sha256
from ..m1 import authority, contracts
from . import inputs


ROOT = authority.RUNTIME / "r1-bis"
CAPACITY_ROOT = authority.RUNTIME / "cap01"
CLOSURE = authority.WORKSPACE / "docs/verification/v3/d0/source_closure.json"
COVERAGE = {"files": 150, "documents": 137, "xlinks": 375,
            "occurrences": 2772, "visible_solids": 565}
BASELINE_SCHEMA = "v4.r1-bis-native-baseline/1"
NATIVE = Path("C:/Program Files/FreeCAD 1.1/bin/python.exe")
MODULE = "electromechanical_engine.v4.m2.reception"
BASELINE_ROLES = ("problem", "extract", "archive", "closure")
NATIVE_SCHEMA = "v4.r1-bis-native-protocol/1"


def local(path, *, exists=True):
    resolved = path.resolve(strict=exists)
    require(any(resolved.is_relative_to(root) and resolved != root for root in (ROOT, CAPACITY_ROOT)),
            resolved, "dossier R1 bis ou CAP-01 attendu")
    return resolved


def checked_input(pair):
    original, expected = pair
    path = Path(original).resolve(strict=True)
    row = authority.reference(path)
    require(row["sha256"] == expected, path, "empreinte d’entrée différente")
    return path, row


def load_historical(args, problem_sha):
    require(bool(args.historical) == bool(args.historical_freeze), args.output,
            "reçu historique et son gel requis ensemble")
    if not args.historical:
        return None, {}
    source, receipt_ref = checked_input(args.historical)
    freeze, freeze_ref = checked_input(args.historical_freeze)
    receipt = read_json(source, receipt_ref["sha256"])
    frozen = read_json(freeze, freeze_ref["sha256"])
    require(source.parent == freeze.parent and source.name == "baseline.json"
            and receipt["finalized"] is True, source, "rôle de baseline historique non établi")
    if frozen["schema"] == "v4.p0-c-bis.freeze/1":
        require(receipt.get("freeze_sha256") == freeze_ref["sha256"], source, "gel P0-C bis différent")
        previous = frozen["problem"]
    else:
        require(frozen["schema"] == "v4.m2-protocol/1"
                and receipt.get("protocol_sha256") == freeze_ref["sha256"]
                and receipt.get("candidate_folder") == "reference", source, "gel M2 différent")
        previous = frozen["input_files"]["case-a.json"]
    require(previous["sha256"] == problem_sha, source, "contrat historique différent")
    return receipt, {"receipt": receipt_ref, "freeze": freeze_ref}


def compare_historical(old, report, raw, tolerances, refs):
    """Relie la mesure neuve au reçu ancien sans en projeter l’identité."""
    where = refs["receipt"]["path"]
    require(old["inventory"] == report["inventory"] and old.get("occurrence", report["occurrence"]) == report["occurrence"]
            and old.get("root_sha256", report["root_sha256"]) == report["root_sha256"]
            and old["local_axis_sha256"] == report["local_axis_sha256"]
            and old["obstacles"]["pairs"] == report["obstacles"]["pairs"]
            and set(old["scenarios"]) == set(report["scenarios"]), where,
            "identité, inventaire, axe ou couverture de la baseline historique différents")
    requested = {
        "axis_length_mm": (old["axis"]["length_mm"], report["axis"]["length_mm"]),
        "minimum_radius_mm": (old["axis"]["minimum_radius_mm"], report["axis"]["minimum_radius_mm"]),
        "max_solid_z_mm": (old.get("max_solid_z_mm", old.get("max_z_mm")), report["max_solid_z_mm"]),
        "diameter_mm": (old["diameter_mm"], report["diameter_mm"]),
        "minimum_obstacle_clearance_mm": (old["obstacles"]["minimum_clearance_mm"],
                                           report["obstacles"]["minimum_clearance_mm"]),
    }
    for key in old["scenarios"]:
        before, after = old["scenarios"][key], report["scenarios"][key]
        require(set(before["service_volumes"]) == set(after["service_volumes"]), where,
                f"gabarits historiques différents : {key}")
        for box, row in before["service_volumes"].items():
            requested[f"{key}/{box}/service_clearance_mm"] = (
                row["clearance_mm"], after["service_volumes"][box]["clearance_mm"])
    deltas = {}
    for key, (a, b) in requested.items():
        if a is None and b is None and key == "minimum_radius_mm":
            continue
        delta = scalar(b, key) - scalar(a, key)
        deltas[key] = {"historical": a, "observed": b, "delta_mm": delta,
                       "within_tolerance": abs(delta) <= tolerances["distance_mm"]}
    scenario_status = {key: {"historical": old["scenarios"][key]["pass"], "observed": row["pass"]}
                       for key, row in report["scenarios"].items()}
    return {**refs, "objective": raw["objectives"]["primary"], "measurements": deltas,
            "scenarios": scenario_status, "comparable": all(row["within_tolerance"] for row in deltas.values())
            and all(row["historical"] == row["observed"] for row in scenario_status.values())}


def baseline_payload(report, full_ref):
    """Projection positive sans axe, points critiques ni points de profil."""
    keys = ("schema", "file", "occurrence", "definition", "root_sha256", "frame", "length_unit",
            "matrix_convention", "inputs_sha256", "source_files_verified", "sources_unchanged",
            "file_sha256", "native_paths", "documents", "xlinks", "visible_solids", "checks",
            "bounds_mm", "diameter_mm", "terminal_straights_mm", "max_axis_z_mm", "max_solid_z_mm",
            "inventory", "native_mapping", "finalized")
    output = {key: report[key] for key in keys}
    output["axis"] = {key: report["axis"][key] for key in (
        "length_mm", "minimum_radius_mm", "status", "straight_radius_infinite")}
    output["solid"] = {key: report["solid"][key] for key in ("volume_mm3", "status")}
    obstacles = report["obstacles"]
    output["obstacles"] = {key: obstacles[key] for key in (
        "minimum_clearance_mm", "unknown", "pairs", "aabb_excluded", "maximum_intersection_volume_mm3")}
    output["obstacles"]["measured_count"] = len(obstacles["measured"])
    output["scenarios"] = {}
    for ident, scenario in report["scenarios"].items():
        row = {key: scenario[key] for key in (
            "pass", "obstacles_pass", "solid_clearance_required_mm", "service_clearance_required_mm", "service_travel_mm")}
        row["service_volumes"] = {box: {key: value[key] for key in (
            "pass", "clearance_mm", "clearance_lower_mm", "intersection_volume_mm3", "unknown") if key in value}
            for box, value in scenario["service_volumes"].items()}
        output["scenarios"][ident] = row
    output["full_receipt"] = {key: full_ref[key] for key in ("sha256", "bytes")}
    return output


def observe_baseline(args):
    from ..m0 import native_probe
    from . import measure, native

    start = perf_counter()
    output = local(args.output, exists=False)
    paths, refs = {}, {}
    for role in BASELINE_ROLES:
        paths[role], refs[role] = checked_input(getattr(args, role))
    require(paths["closure"] == CLOSURE, paths["closure"], "fermeture D.0 requise")
    raw = read_json(paths["problem"], refs["problem"]["sha256"])
    contract = load_problem(paths["problem"], expected_sha256=refs["problem"]["sha256"])
    require(raw["scene"]["closure"]["sha256"] == refs["closure"]["sha256"],
            paths["problem"], "fermeture différente du contrat")
    extracted = read_json(paths["extract"], refs["extract"]["sha256"])
    old, legacy = load_historical(args, contract.source_sha256)
    ref = native.reference
    source, closure, expected = ref.sealed_source()
    require(raw["scene"]["entry"] == ref.ENTRY and contract.root_sha256 == expected[ref.ENTRY]
            and len(expected) == COVERAGE["files"], output, "identité de scène différente")
    before = native.protected_hashes(expected)
    require(ref.closure_hashes(ref.SEALED, expected) == expected, ref.SEALED, "source D.0 altérée")
    root = output.parent / "reference"
    native.p0.stage(ref.SEALED, root, expected)
    try:
        _, opened, links, records, shapes, objects = ref.open_assembly(root, source, closure, expected)
        require([len(rows) for rows in (opened, links, records, shapes)] ==
                [COVERAGE[key] for key in ("documents", "xlinks", "occurrences", "visible_solids")],
                root, "périmètre D.0 différent")
        _, _, mapping = native_probe.verify_inventory(raw, extracted, paths["archive"], records, shapes, links)
        limits = inputs.tolerances(raw, contract)
        report, cable, wire, matrix = measure.observe(raw, contract, limits, opened, links, records, shapes, objects)
        require(len(report["inventory"]) == len(records), root, "inventaire incomplet")
        report["profile"] = {
            "definition": f"{report['file']}#{cable.ProfilExterieur.Name}", "diameter_mm": report["diameter_mm"],
            "terminal_profiles": [profile.Name for profile in cable.SubProfiles],
            "wire_definition": f"{report['file']}#{wire.Name}", "wire_matrix": list(matrix.A),
            "wire_fillet_mm": wire.FilletRadius.Value,
        }
        report["ports"] = [{"id": port.id, "position_mm": port.position_mm.tolist(),
                            "outward_axis": port.outward_axis.tolist(), "straight_required_mm": port.straight_mm}
                           for port in contract.ports]
    finally:
        ref.close_all()
    require(native.protected_hashes(expected) == before and ref.closure_hashes(root, expected) == expected
            and ref.closure_hashes(ref.SEALED, expected) == expected, root, "source ou copie altérée")
    for row in (*refs.values(), *legacy.values()):
        authority.check_ref(row)
    peak, elapsed = native.peak_working_set(), perf_counter() - start
    require(peak <= inputs.NATIVE_BYTES and elapsed <= inputs.NATIVE_SECONDS, output, "budget natif dépassé")
    identity = {role: row["sha256"] for role, row in refs.items()}
    identity["root"] = contract.root_sha256
    report.update(schema=BASELINE_SCHEMA, definition=raw["cable"]["definition"], finalized=True,
                  pid=os.getpid(), elapsed_s=elapsed, peak_working_set_bytes=peak,
                  frame=raw["scene"]["frame"], length_unit=raw["scene"]["length_unit"],
                  matrix_convention=raw["scene"]["matrix_convention"], inputs_sha256=identity,
                  root_sha256=contract.root_sha256, file_sha256=expected[report["file"]],
                  source_files_verified=len(expected), sources_unchanged=True, native_mapping=mapping,
                  input_refs=refs, candidate_folder=root.name)
    report["historical_comparison"] = compare_historical(old, report, raw, limits, legacy) if old else None
    inputs.write_json(output, report)
    require(old is None or report["historical_comparison"]["comparable"], output, "mesures historiques divergentes")
    inputs.write_json(output.with_name("solver-baseline.json"), baseline_payload(report, authority.reference(output)))


def worker_command(interpreter, *arguments):
    return [str(interpreter.resolve(strict=True)), "-X", "utf8", "-B", "-m", MODULE, *map(str, arguments)]


def supervise_baseline(args):
    from .run import bounded

    output = local(args.output, exists=False)
    require(output.name == "baseline.json" and not output.parent.exists(), output, "dossier de mesure neuf attendu")
    output.parent.mkdir(parents=True)
    command = worker_command(args.native, "baseline", output, "--worker")
    for role in (*BASELINE_ROLES, "historical", "historical_freeze"):
        if pair := getattr(args, role):
            command.extend(("--" + role.replace("_", "-"), *pair))
    process = bounded(command, output.with_suffix(".log"))
    require(process["exit_code"] == 0 and output.is_file(), output, "mesure native non finalisée")
    report = read_json(output)
    require(report["finalized"] is True and report["pid"] == process["pid"],
            output, "reçu de mesure incompatible")
    require(read_json(output.with_name("solver-baseline.json"))["full_receipt"]["sha256"] == sha256(output),
            output, "projection différente du reçu natif")


def canonical(value):
    return json.loads(json.dumps(value, allow_nan=False))


def initial_service_target(problem, primary, floor):
    if not problem.service_boxes:
        return None
    nominal = problem.scenario("nominal").service_clearance_mm
    return max(nominal, floor) if primary == "maximize_min_service_clearance" else nominal


def check_grid_limits(run, protocol, routing):
    """Conserver les anciens protocoles R1 bis sans plafonds explicites."""
    limits = {"grid_max_centers": routing.MAX_SEARCH_CENTERS,
              "grid_max_field_bytes": routing.MAX_GRID_BYTES}
    if run.is_relative_to(CAPACITY_ROOT) or limits.keys() & protocol.keys():
        for name, expected in limits.items():
            value = protocol.get(name)
            require(type(value) is int and value == expected, run,
                    f"plafond de grille absent ou différent : {name}")


def assess_proofs(run, args):
    """Rejoue l'admission numérique M1 sur les lots OCCT gelés."""
    from ..m0.geometry import Geometry
    from ..m0.inputs import load_scene
    from ..m0.reconciliation import load_reconciliation
    from ..m1 import baseline as baseline_receipt, run as routing
    from ..m1.fillets import evaluate
    from ..m1.proofs import Proofs, query

    manifest_path = args.authority.resolve(strict=True)
    manifest_sha = args.authority_sha256
    manifest = authority.load(manifest_path, manifest_sha)
    require(manifest["initial_proof"] is None and manifest["partition_obstacle"] is None,
            manifest_path, "terminaux mesurés dans un processus neuf et sans partition requis")
    frozen = manifest["inputs"]
    copied = {role: run / "input" / name for role, name in authority.INPUTS.items()}
    for role, path in copied.items():
        authority.check_ref(frozen[role])
        authority.check_ref(frozen[role], path)
    authority_copy = run / "input/authority.json"
    require(authority.check_ref(frozen["closure"]) == CLOSURE and sha256(authority_copy) == manifest_sha,
            run, "autorité copiée ou fermeture différente")
    raw = read_json(copied["problem"], frozen["problem"]["sha256"])
    problem = load_problem(copied["problem"], expected_sha256=frozen["problem"]["sha256"])
    normalized = contracts.normalization(raw, problem.source_sha256, authority.WORKSPACE)
    scene = load_scene(problem, copied["extract"], copied["archive"],
                       expected_extract_sha256=frozen["extract"]["sha256"])
    baseline = read_json(copied["baseline"], frozen["baseline"]["sha256"])
    baseline_receipt.verify(baseline, raw, problem, scene, copied["closure"], copied["baseline"], required=True)
    primary, floor, secondary = contracts.objective(raw, baseline)
    identity = {role: frozen[role]["sha256"] for role in ("problem", "extract", "archive")}
    identity["root"] = problem.root_sha256
    protocol = read_json(run / "protocol.json", args.routing_protocol_sha256)
    check_grid_limits(run, protocol, routing)
    plan = read_json(run / "route.json", args.route_sha256)
    summary = read_json(run / "summary.json", args.summary_sha256)
    require(protocol["schema"] == "v4.m1-protocol/1" and protocol["explicit_authority"]
            and protocol["authority_sha256"] == manifest_sha and not protocol["skeleton_sources"]
            and protocol["target"] == problem.target and protocol["case_id"] == problem.case_id
            and protocol["normalized_contract"] == normalized
            and protocol["inputs_sha256"] == plan["inputs_sha256"] == identity,
            run, "autorité, provenance ou identité de routage différente")
    for row in protocol["algorithm_files"]:
        authority.check_ref(row)
    budgets = {"max_cycles": routing.CYCLES, "solver_seconds_per_cycle": routing.SOLVER_SECONDS,
               "max_expansions_per_profile": routing.MAX_EXPANSIONS, "native_seconds": routing.NATIVE_SECONDS,
               "native_memory_bytes": routing.GIB * 4, "max_queries_per_lot": routing.MAX_QUERIES,
               "resolution_mm": routing.RESOLUTION, "profiles": canonical(routing.PROFILES),
               "coefficient_per_cycle": .45}
    require(all(protocol[name] == value for name, value in budgets.items())
            and 0 < summary["solver_peak_working_set_bytes"] <= protocol["solver_memory_bytes"] <= routing.GIB * 4,
            run, "paramètres ou budget du routage différents")
    authority.check_ref(protocol["baseline_reference"], copied["baseline"])
    require((primary, floor, list(secondary)) == (protocol["objective"], protocol["objective_floor"],
            protocol["secondary_metrics"]) and plan["scenario"] == "nominal",
            run, "objectif ou scénario calculé différent")
    target_service = initial_service_target(problem, primary, floor)
    require(plan["service_floor_mm"] == protocol["initial_service_target_mm"] == target_service,
            run, "seuil de service différent")
    require(summary["status"] == plan["status"] == "CANDIDATE_M1"
            and 1 <= len(summary["lots"]) <= summary["cycles"] <= routing.CYCLES,
            run, "absence de candidat ou limites des lots/cycles incompatibles")
    primitives = inputs.validate_plan(plan, problem)
    route = plan["route"]
    for field, measured in routing.altitudes(primitives, problem.cable_radius_mm).items():
        inputs.same(route[field], measured, 1e-10, field)
    terminal_path = run / "initial-proof/native-results.json"
    terminal_sha = protocol["initial_receipt_sha256"]
    terminal = read_json(terminal_path, terminal_sha)
    reconciled = load_reconciliation(problem, scene, terminal_path, expected_sha256=terminal_sha)
    require(reconciled.occupancy is None and terminal["authority_sha256"] == manifest_sha
            and terminal["pid"] == protocol["initial_native_process"]["pid"]
            and terminal["elapsed_s"] <= routing.NATIVE_SECONDS
            and terminal["peak_working_set_bytes"] <= routing.GIB * 4,
            terminal_path, "reçu natif initial incompatible")
    proofs = Proofs(identity, problem, manifest_sha)
    files = {path.name: path for path in copied.values()}
    files.update({"authority.json": authority_copy, "route.json": run / "route.json",
                  "m1-protocol.json": run / "protocol.json", "m1-summary.json": run / "summary.json",
                  "initial-proof/native-results.json": terminal_path,
                  "initial-proof/native-queries.json": terminal_path.with_name("native-queries.json")})
    lots = []
    for row in summary["lots"]:
        gel, receipt = [authority.check_ref(row[role]) for role in ("freeze", "receipt")]
        require(gel.parent == run and receipt.parent.parent == run, run, "lot hors du routage reçu")
        proof = gel, row["freeze"]["sha256"], receipt, row["receipt"]["sha256"]
        loaded = proofs.add(*proof)
        require(row["command"][-7:] == [str(gel), row["freeze"]["sha256"], str(receipt.parent),
                "--authority", str(authority_copy), "--authority-sha256", manifest_sha]
                and (loaded.get("pid") is None or loaded["pid"] != terminal["pid"])
                and 0 < loaded["elapsed_s"] <= row["seconds_wall"] <= routing.NATIVE_SECONDS
                and row["peak_working_set_bytes"] <= routing.GIB * 4
                and len(loaded["measurements"]) == row["queries"],
                receipt, "processus, budget ou comptage incompatible")
        lots.append(proof)
        for path in (gel, receipt, receipt.with_name("native-queries.json")):
            files[path.relative_to(run).as_posix()] = path
    require(len(proofs.measurements) == summary["unique_queries"], run, "cache de preuves incomplet")
    inputs.same(plan["bend_radius_mm"], problem.minimum_bend_radius_mm + 1e-9, 1e-12, "rayon de construction M1")
    queries = {index: query(row, evaluate) for index, row in enumerate(primitives) if row["kind"] != "terminal"}
    require(all(spec["id"] in proofs.measurements and proofs.measurements[spec["id"]].spec == spec
                for spec in queries.values()), run, "primitive sans preuve appariée")
    scenarios, _ = routing.assess(Geometry(problem, scene, reconciliation=reconciled),
                                  route, proofs, queries, primary, floor)
    require(canonical(scenarios) == route["scenarios"] and scenarios["nominal"]["state"] == "FREE"
            and contracts.candidate_rank(route, scenarios["nominal"], primary, secondary) == route["ranking"],
            run, "preuve native ou classement d'un scénario différent du plan")
    historical = bool(problem.service_boxes) and all(row["state"] == "FREE" for row in scenarios.values())
    if historical:
        inputs.verify_proofs(plan, problem, terminal, terminal_sha, manifest_sha, lots)
    return raw, problem, normalized, files, {
        "states": {name: row["state"] for name, row in scenarios.items()}, "nominal_free": True,
        "m2_historical_proofs_checked": historical, "native_lots": len(lots), "unique_queries": len(proofs.measurements),
        "ranking": route["ranking"]}


def prepare(args):
    output, routing = local(args.run, exists=False), local(args.routing)
    require(output.is_relative_to(CAPACITY_ROOT) == routing.is_relative_to(CAPACITY_ROOT),
            output, "réception et recherche de campagnes différentes")
    require(not output.exists(), output, "copie native neuve attendue")
    raw, problem, normalized, files, proofs = assess_proofs(routing, args)
    protocol = {"schema": NATIVE_SCHEMA, "level": 1, "adapter": authority.reference(Path(__file__)),
                "routing_authority_sha256": args.authority_sha256, "route_sha256": args.route_sha256,
                "input_files": {name: authority.reference(path) for name, path in files.items()},
                "budgets": {"maximum_builds": 1, "native_seconds": inputs.NATIVE_SECONDS,
                            "native_peak_working_set_bytes": inputs.NATIVE_BYTES},
                "tolerances": inputs.tolerances(raw, problem), "coverage": COVERAGE,
                "invariants": normalized, "verified_proofs": proofs}
    output.mkdir(parents=True)
    for name, path in files.items():
        destination = output / "input" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        copyfile(path, destination)
        authority.check_ref(protocol["input_files"][name], destination)
    inputs.write_json(output / "protocol.json", protocol)
    print(sha256(output / "protocol.json"), flush=True)


def checked_protocol(run, digest):
    local(run)
    protocol = read_json(run / "protocol.json", digest)
    require(protocol["schema"] == NATIVE_SCHEMA, run, "protocole natif incompatible")
    authority.check_ref(protocol["adapter"], Path(__file__))
    for name, row in protocol["input_files"].items():
        path = reference_path(name, "protocol.input_files")
        authority.check_ref(row, run / "input" / path)
    require(protocol["route_sha256"] == protocol["input_files"]["route.json"]["sha256"]
            and protocol["routing_authority_sha256"] == protocol["input_files"]["authority.json"]["sha256"]
            and protocol["invariants"]["source_sha256"] == protocol["input_files"]["problem.json"]["sha256"],
            run, "empreinte du plan, contrat ou autorité incompatible")
    return protocol


def native_phase(phase, run, digest):
    require(os.environ.get("QT_QPA_PLATFORM") == "offscreen", run, "processus natif offscreen attendu")
    if phase == "presentation":
        from .presentation import repair

        repair(run, digest, reception=True)
    else:
        from .native import run_phase

        run_phase(phase, run, digest, reception=True)


def execute(run, digest, interpreter):
    from .run import bounded

    protocol = checked_protocol(run, digest)
    raw = read_json(run / "input/problem.json", protocol["input_files"]["problem.json"]["sha256"])
    original = read_json(run / "input/baseline.json", protocol["input_files"]["baseline.json"]["sha256"])
    for phase in ("baseline", "build", "presentation", "reopen"):
        result = run / f"{phase}.json"
        require(not result.exists(), result, "phase déjà exécutée")
        process = bounded(worker_command(interpreter, "native", phase, run, digest), run / f"{phase}.log")
        require(process["exit_code"] == 0 and result.is_file(), result, "phase non finalisée, consulter le journal")
        receipt = read_json(result)
        require(receipt["finalized"] and receipt["protocol_sha256"] == digest
                and (phase == "presentation" or receipt["pid"] == process["pid"]),
                result, "reçu natif incompatible")
        if phase == "baseline":
            before, after = contracts.objective(raw, original), contracts.objective(raw, receipt)
            require(before[0] == after[0] and abs(before[1] - after[1]) <= protocol["tolerances"]["distance_mm"]
                    and original["inventory"] == receipt["inventory"], result, "baseline BRep non reproduite")
    comparison = receipt["comparison"]
    lower, required = comparison["gain_lower_mm"], comparison["minimum_gain_mm"]
    gain = lower is not None and lower >= required - protocol["tolerances"]["distance_mm"]
    nominal = receipt["scenarios"]["nominal"]["pass"]
    inputs.write_json(run / "reception.json", {
        "baseline": authority.reference(run / "baseline.json"), "reopen": authority.reference(run / "reopen.json"),
        "gain_required": comparison["baseline_nominal_pass"], "gain_demonstrated": gain,
        "admissible": nominal and comparison["lower_bounds_consistent"] and (
            not comparison["baseline_nominal_pass"] or gain),
        "native_lower_bounds_consistent": comparison["lower_bounds_consistent"],
        "scenarios": {key: row["pass"] for key, row in receipt["scenarios"].items()},
    })


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    baseline = sub.add_parser("baseline", help="mesurer D.0 en lecture seule")
    baseline.add_argument("output", type=Path)
    for role in BASELINE_ROLES:
        baseline.add_argument("--" + role, required=True, nargs=2, metavar=("PATH", "SHA"))
    baseline.add_argument("--historical", nargs=2, metavar=("PATH", "SHA"))
    baseline.add_argument("--historical-freeze", nargs=2, metavar=("PATH", "SHA"))
    baseline.add_argument("--native", type=Path, default=NATIVE)
    baseline.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    prep = sub.add_parser("prepare", help="vérifier le plan et ses preuves avant matérialisation")
    prep.add_argument("run", type=Path)
    prep.add_argument("--authority", type=Path, required=True)
    prep.add_argument("--authority-sha256", required=True)
    prep.add_argument("--routing", type=Path, required=True)
    for role in ("route", "routing-protocol", "summary"):
        prep.add_argument("--" + role + "-sha256", required=True)
    launch = sub.add_parser("execute", help="construire et rouvrir dans des processus séparés")
    launch.add_argument("run", type=Path)
    launch.add_argument("protocol_sha256")
    launch.add_argument("--native", type=Path, default=NATIVE)
    worker = sub.add_parser("native")
    worker.add_argument("phase", choices=("baseline", "build", "presentation", "reopen"))
    worker.add_argument("run", type=Path)
    worker.add_argument("protocol_sha256")
    args = parser.parse_args(argv)
    if args.command == "prepare":
        prepare(args)
    elif args.command == "execute":
        execute(local(args.run), args.protocol_sha256, args.native)
    elif args.command == "native":
        native_phase(args.phase, local(args.run), args.protocol_sha256)
    elif args.worker:
        require(os.environ.get("QT_QPA_PLATFORM") == "offscreen", args.output, "processus natif offscreen attendu")
        observe_baseline(args)
    else:
        supervise_baseline(args)


if __name__ == "__main__":
    main()
