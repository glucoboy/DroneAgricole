"""Finalise les cinq contrats T0 de la matérialisation M2."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess

from electromechanical_graph.tests.verify_reference import utc

from ..m0.evidence import VALIDATOR, artifact_row, event, input_references, metric, schema_check
from ..p0_b.t0_evidence import FILES
from .inputs import PLAN_SHA, ROOT, WORKSPACE, read_json, require, sha256, write_json


def publish(run, validator):
    protocol = run / "protocol.json"
    protocol_sha = sha256(protocol)
    phases = ("build", "baseline", "reopen")
    reports = {phase: read_json(run / f"{phase}.json") for phase in phases}
    for phase, row in reports.items():
        process = read_json(run / f"{phase}.process.json")
        require(row["pid"] == process["pid"] and process["exit_code"] == 0
                and row["protocol_sha256"] == protocol_sha and row["finalized"],
                phase, "preuve native ou processus incompatible")
    require(len({row["pid"] for row in reports.values()}) == len(phases), run, "phases natives non indépendantes")
    plan = run / "input/route.json"
    read_json(plan, PLAN_SHA)
    refs = input_references(run / "input")
    refs.extend({"input_id": label, "kind": "other", "reference": {"path": path.relative_to(WORKSPACE).as_posix()},
                 "checksums": {"sha256": sha256(path)}}
                for label, path in (("plan_m1", plan), ("protocol_m2", protocol)))
    run_id = "m2_" + run.name.lower().replace("-", "_")
    sim = "cartographe_v4_m2"
    started = datetime.fromtimestamp(protocol.stat().st_mtime, timezone.utc).isoformat()
    finished = utc()
    head = {"request_id": run_id + "_request", "simulation_id": sim, "variant_id": "d0_case_a",
            "inputs": refs, "parameters": {"frame": "assembly_root", "length_unit": "mm",
                                          "level": 1, "protocol_sha256": protocol_sha, "plan_sha256": PLAN_SHA}}
    request = {**head, "schema": "drone_agricole.run_request.v1", "requested_at_utc": started}
    reopen = reports["reopen"]
    comparison = reopen["comparison"]
    measured = [metric("axis_length", "Longueur de l’axe après réouverture", reopen["axis"]["length_mm"], "mm"),
                metric("volume", "Volume du câble rouvert", reopen["solid"]["volume_mm3"], "mm³"),
                metric("max_axis_z", "Altitude maximale de l’axe", reopen["max_axis_z_mm"], "mm"),
                metric("max_solid_z", "Altitude maximale du solide", reopen["max_solid_z_mm"], "mm"),
                metric("obstacle_clearance", "Garde minimale aux solides", reopen["obstacles"]["minimum_clearance_mm"], "mm"),
                metric("checked_pairs", "Paires du périmètre", reopen["obstacles"]["pairs"], "paire")]
    for index, row in enumerate(reopen["scenarios"]["nominal"]["service_volumes"].items()):
        ident, measured_volume = row
        clearance = measured_volume.get("clearance_mm")
        if clearance is not None:
            measured.append(metric(f"service_{index}", f"Garde nominale {ident}", clearance, "mm"))
    metrics = {"schema": "drone_agricole.metrics.v1", "run_id": run_id, "simulation_id": sim,
               "status": "complete", "summary": measured, "groups": {
                   "geometric_result": {"admissible": comparison["admissible"], "level": 1}}}
    events = [event(run_id, 0, started, "campaign_started", "running", "Protocole M2 et plan M1 figés")]
    for phase in phases:
        entry = event(run_id, len(events), finished, "geometry_measured", "analyzing", f"Reçu natif {phase} finalisé")
        entry["data"] = {"pid": reports[phase]["pid"], "sha256": sha256(run / f"{phase}.json")}
        events.append(entry)
    events.append(event(run_id, len(events), finished, "campaign_finalized", "completed",
                        "Matérialisation et mesures M2 finalisées"))
    manifest = {**head, "schema": "drone_agricole.run_manifest.v1", "run_id": run_id,
                "runner_id": "v4_m2_native", "domain": "electromechanical", "state": "completed",
                "created_at_utc": started, "started_at_utc": started, "finished_at_utc": finished,
                "files": FILES, "software": read_json(run / "input/m1-protocol.json")["host"],
                "metadata": {"numeric_level": 1, "nominal_admissible": comparison["admissible"]},
                "compatibility": {"comparison_group": sim, "result_contract_version": 1}}
    schema_check((("run_request", [request]), ("metrics", [metrics]), ("event", events), ("run_manifest", [manifest])))
    write_json(run / FILES["request"], request)
    write_json(run / FILES["metrics"], metrics)
    with (run / FILES["events"]).open("x", encoding="utf-8", newline="\n") as out:
        for row in events:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    files = [FILES["request"], FILES["metrics"], FILES["events"], "protocol.json",
             "input/route.json", "presentation.json", *(f"{phase}.json" for phase in phases),
             *(f"{phase}.process.json" for phase in phases)]
    items = [artifact_row(run, name, i) for i, name in enumerate(files)]
    for path in sorted((run / "views").glob("*.png")):
        items.append({"artifact_id": f"proof-{len(items)}", "kind": "image", "label": path.name,
                      "path": path.relative_to(run).as_posix(), "media_type": "image/png", "role": "visualization",
                      "replayable": True, "checksum_sha256": sha256(path),
                      "metadata": {"size_bytes": path.stat().st_size}})
    artifacts = {"schema": "drone_agricole.artifacts.v1", "run_id": run_id, "items": items}
    schema_check((("artifacts", [artifacts]),))
    write_json(run / FILES["artefacts"], artifacts)
    write_json(run / "t0_run_manifest.json", manifest)
    result = subprocess.run([str(validator), "validate", str(run), str(WORKSPACE)], capture_output=True,
                            encoding="utf-8", timeout=60, check=False)
    write_json(run / "t0-check.json", {"schemas": 5, "event_instances": len(events),
               "exit_code": result.returncode, "validator_sha256": sha256(validator),
               "stdout": result.stdout, "stderr": result.stderr})
    require(result.returncode == 0, run, f"validation T0 code {result.returncode} : {result.stderr}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--validator", type=Path, default=VALIDATOR)
    args = parser.parse_args()
    workspace_run = args.run.resolve(strict=True)
    require(workspace_run.parent == ROOT, workspace_run, "répertoire M2 attendu")
    publish(workspace_run, args.validator.resolve(strict=True))
