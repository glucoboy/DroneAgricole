"""Reçus génériques T0 pour l'expérience P0-B, sans relancer la CAO."""

import argparse
from pathlib import Path

from electromechanical_graph.tests.verify_reference import digest, read, utc, write


FILES = {"request": "run_request.json", "metrics": "t0_metrics.json",
         "events": "events.jsonl", "artefacts": "artifacts.json"}
SIMULATION_ID = "cartographe_v4_p0_b"
INPUTS = {
    "p0_a": "docs/verification/v4/p0-a/handoff.json",
    "d0_receipt": "docs/verification/v3/d0/acceptance.json",
    "d0_xlink_closure": "docs/verification/v3/d0/source_closure.json",
    "protected_trees": "docs/verification/v3/carto_final/freeze.json",
    "assembly": "hardware/mecanique/cartographe/assemblages/Prototype_Cartographe.FCStd",
    "constructor": "convergence_manager/native/v3_carto_airy.py",
    "solver_wheels": "electromechanical_engine/v4/p0_b/requirements-windows-amd64-cp312.lock.txt",
}


def prepare(run):
    refs = [{"input_id": name, "kind": "other", "reference": {"path": path},
             "checksums": {"sha256": digest(Path(path))}} for name, path in INPUTS.items()]
    write(run / FILES["request"], {
        "schema": "drone_agricole.run_request.v1", "request_id": run.name.lower().replace("-", "_") + "_request",
        "simulation_id": SIMULATION_ID, "variant_id": "d0_airy_eth_witness",
        "requested_at_utc": utc(), "inputs": refs,
        "parameters": {"target": "AIRY_ETH", "operation": "REBUILD_WITNESS", "delta_y_mm": 0.25,
                       "node_index_zero_based": 2, "frame": "assembly_root", "length_unit": "mm"},
    })


def finish(run, report_path):
    import json

    report = read(report_path)
    request = read(run / FILES["request"])
    refs = request["inputs"]
    for ref in refs:
        if digest(Path(ref["reference"]["path"])) != ref["checksums"]["sha256"]:
            raise ValueError(f"Entrée altérée : {ref['input_id']}")
    success = report["status"] == "READY_P0B"
    state = "completed" if success else "failed"
    run_id = request["request_id"].removesuffix("_request")
    finished = utc()
    paths = [FILES["request"], FILES["metrics"], FILES["events"]]
    paths.extend(report["runtime_proof_paths"])
    write(run / FILES["metrics"], {"schema": "drone_agricole.metrics.v1", "run_id": run_id,
                                    "simulation_id": SIMULATION_ID, "status": "complete" if success else "partial",
                                    "summary": report["metrics_t0"], "groups": {"impact": report["checks"]}})
    with (run / FILES["events"]).open("x", encoding="utf-8") as events:
        for n, (event, when, phase, message, data) in enumerate((
            ("campaign_started", request["requested_at_utc"], "running", "Périmètre et entrées P0-B figés", {}),
            ("campaign_finalized", finished, state, report["status"], report["checks"]),
        )):
            events.write(json.dumps({"schema": "drone_agricole.event.v1", "run_id": run_id, "sequence": n,
                                     "timestamp_utc": when, "event_type": event, "state": phase,
                                     "severity": "info" if phase != "failed" else "error",
                                     "message": message, "data": data}, ensure_ascii=False) + "\n")
    items = []
    for n, path in enumerate(paths):
        types = {".jsonl": ("events", "application/x-ndjson"), ".json": ("report", "application/json"),
                 ".png": ("image", "image/png")}
        kind, media = types[Path(path).suffix]
        items.append({"artifact_id": f"proof-{n}", "kind": kind, "label": path, "path": path,
                      "media_type": media, "role": "output", "replayable": True,
                      "checksum_sha256": digest(run / path),
                      "metadata": {"size_bytes": (run / path).stat().st_size}})
    write(run / FILES["artefacts"], {"schema": "drone_agricole.artifacts.v1", "run_id": run_id, "items": items})
    manifest = {key: request[key] for key in ("request_id", "simulation_id", "variant_id", "inputs", "parameters")}
    write(run / "t0_run_manifest.json", {
        **manifest, "schema": "drone_agricole.run_manifest.v1", "run_id": run_id, "runner_id": "p0_b_private_cad",
        "domain": "electromechanical", "state": state, "created_at_utc": request["requested_at_utc"],
        "started_at_utc": request["requested_at_utc"], "finished_at_utc": finished, "files": FILES,
        "software": report["software_t0"],
        "compatibility": {"comparison_group": SIMULATION_ID, "result_contract_version": 1},
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--finish-with", type=Path)
    opts = parser.parse_args()
    if opts.finish_with:
        finish(opts.run, opts.finish_with)
    else:
        prepare(opts.run)


if __name__ == "__main__":
    main()
