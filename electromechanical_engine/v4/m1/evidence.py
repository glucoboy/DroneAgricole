"""Vérifie les preuves M1 et publie les cinq contrats T0."""

import argparse
import json
from pathlib import Path
import subprocess

from electromechanical_graph.tests.verify_reference import utc

from ..m0.evidence import VALIDATOR, artifact_row, event, input_references, metric, schema_check
from ..m0.inputs import read_json, require, sha256
from ..m0.run import WORKSPACE, write_json
from ..p0_b.t0_evidence import FILES
from . import authority


def publish(run, validator):
    protocol = read_json(run / "protocol.json")
    summary = read_json(run / "summary.json")
    plan = read_json(run / "route.json")
    require(plan["status"] == summary["status"] and plan["inputs_sha256"] == protocol["inputs_sha256"],
            run, "calcul et plan différents")
    if protocol.get("explicit_authority", False):
        manifest_path = run / "input" / "authority.json"
        manifest = authority.load(manifest_path, protocol["authority_sha256"])
        refs = [{"input_id": "execution_authority", "kind": "other",
                 "reference": {"path": manifest_path.relative_to(WORKSPACE).as_posix()},
                 "checksums": {"sha256": protocol["authority_sha256"]}}]
        for role, name in authority.INPUTS.items():
            path = authority.check_ref(manifest["inputs"][role], run / "input" / name)
            refs.append({"input_id": role, "kind": "other",
                         "reference": {"path": path.relative_to(WORKSPACE).as_posix()},
                         "checksums": {"sha256": manifest["inputs"][role]["sha256"]}})
    else:
        refs = input_references(run / "input")
    initial = run / "initial-proof" / "native-results.json"
    native = read_json(initial, protocol["initial_receipt_sha256"])
    native_refs = {"initial_native": initial, "initial_native_freeze": initial.with_name("native-queries.json")}
    if (native.get("occupancy") or {}).get("partition"):
        native_refs["initial_occupancy"] = initial.with_name(native["occupancy"]["partition"]["archive"])
    refs.extend({
        "input_id": ident, "kind": "other", "reference": {"path": path.relative_to(WORKSPACE).as_posix()},
        "checksums": {"sha256": sha256(path)}
    } for ident, path in native_refs.items())
    for lot in summary["lots"]:
        for role in ("freeze", "receipt"):
            proof = lot[role]
            path = WORKSPACE / proof["path"]
            require(path.is_relative_to(run) and path.stat().st_size == proof["bytes"]
                    and sha256(path) == proof["sha256"], path, "preuve native modifiée")
    run_id = "m1_" + run.name.lower().replace("-", "_")
    started = summary["started_utc"]
    finished = utc()
    simulation_id = "cartographe_v4_m1"
    head = {"request_id": run_id + "_request", "simulation_id": simulation_id,
            "variant_id": run_id if protocol.get("explicit_authority", False) else "d0_case_a",
            "inputs": refs, "parameters": {
                "frame": "assembly_root", "length_unit": "mm", "level": 1,
                "protocol_sha256": sha256(run / "protocol.json"), "resolution_mm": protocol["resolution_mm"]}}
    request = {**head, "schema": "drone_agricole.run_request.v1", "requested_at_utc": started}
    measured = [metric("search_time", "Durée de la recherche et des mesures", summary["elapsed_s"], "s"),
                metric("solver_rss", "Pic mémoire solveur", summary["solver_peak_working_set_bytes"], "octet"),
                metric("graph_expansions", "Expansions du graphe", summary["expansions"], "état"),
                metric("native_queries", "Primitives mesurées", summary["unique_queries"], "requête")]
    route = plan["route"]
    if route:
        measured.append(metric("axis_length", "Longueur de l’axe calculé", route["axis_length_mm"], "mm"))
        nominal = route["scenarios"]["nominal"]
        if nominal["solid_lower_mm"] is not None:
            measured.append(metric("solid_lower", "Minorant de garde aux solides", nominal["solid_lower_mm"], "mm"))
        for i, (box, clearance) in enumerate(nominal["service_lower_mm"].items()):
            measured.append(metric(f"service_lower_{i}", f"Minorant de garde {box}", clearance, "mm"))
    metrics = {"schema": "drone_agricole.metrics.v1", "run_id": run_id, "simulation_id": simulation_id,
               "status": "complete", "summary": measured, "groups": {
                   "geometric_result": {"status": summary["status"], "stop": summary["stop"]}}}
    events = [event(run_id, 0, started, "campaign_started", "running", "Protocole et entrées de routage figés")]
    for n in range(1, summary["cycles"] + 1):
        cycle = read_json(run / f"cycle-{n}.json")
        entry = event(run_id, n, cycle["ended_utc"] if "ended_utc" in cycle else finished,
                      "geometry_measured", "analyzing", f"Cycle de routage {n}")
        entry["data"] = {"selected": len(cycle["selected"]), "cache_size": cycle["cache_size"]}
        events.append(entry)
    events.append(event(run_id, len(events), finished, "campaign_finalized", "completed",
                        "Recherche et artefacts M1 finalisés"))
    manifest = {**head, "schema": "drone_agricole.run_manifest.v1", "run_id": run_id,
                "runner_id": "v4_m1_routing", "domain": "electromechanical", "state": "completed",
                "created_at_utc": started, "started_at_utc": started, "finished_at_utc": finished,
                "files": FILES, "software": protocol["host"], "metadata": {
                    "conclusion": "préliminaire", "geometric_result": summary["status"], "numeric_level": 1},
                "compatibility": {"comparison_group": simulation_id, "result_contract_version": 1}}
    schema_check((("run_request", [request]), ("metrics", [metrics]), ("event", events),
                  ("run_manifest", [manifest])))
    write_json(run / FILES["request"], request)
    write_json(run / FILES["metrics"], metrics)
    with (run / FILES["events"]).open("x", encoding="utf-8", newline="\n") as stream:
        for row in events:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    names = [FILES["request"], FILES["metrics"], FILES["events"], "protocol.json", "summary.json", "route.json",
             "strict-free.json", "grid.npz", *[f"cycle-{n}.json" for n in range(1, summary["cycles"] + 1)]]
    names.extend(str((WORKSPACE / lot[key]["path"]).relative_to(run)) for lot in summary["lots"]
                 for key in ("freeze", "receipt"))
    items = [artifact_row(run, name, i) for i, name in enumerate(names)]
    for name in ("route-3d.png", "route-cuts.png"):
        path = run / name
        items.append({"artifact_id": f"proof-{len(items)}", "kind": "image", "label": name,
                      "path": name, "media_type": "image/png", "role": "visualization", "replayable": True,
                      "checksum_sha256": sha256(path), "metadata": {"size_bytes": path.stat().st_size}})
    artifacts = {"schema": "drone_agricole.artifacts.v1", "run_id": run_id, "items": items}
    schema_check((("artifacts", [artifacts]),))
    write_json(run / FILES["artefacts"], artifacts)
    write_json(run / "t0_run_manifest.json", manifest)
    result = subprocess.run([str(validator), "validate", str(run), str(WORKSPACE)], capture_output=True,
                            encoding="utf-8", timeout=60, check=False)
    write_json(run / "t0-check.json", {"schemas": 5, "event_instances": len(events), "exit_code": result.returncode,
                                     "validator_sha256": sha256(validator), "stdout": result.stdout, "stderr": result.stderr})
    require(result.returncode == 0, run, f"validation T0 code {result.returncode} : {result.stderr}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--validator", type=Path, default=VALIDATOR)
    args = parser.parse_args()
    run = args.run.resolve(strict=True)
    require(run.is_relative_to(authority.RUNTIME), run, "répertoire local V4 attendu")
    publish(run, args.validator)


if __name__ == "__main__":
    main()
