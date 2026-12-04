"""Finaliser les contrats T0 ou vérifier une archive scellée P0-C bis."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess

from electromechanical_graph.tests.verify_reference import digest, read, utc, write
from electromechanical_engine.v4.p0_b.t0_evidence import FILES


def finalize(run, validator):
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource

    freeze_path = run / "freeze.json"
    freeze = read(freeze_path)
    freeze_digest = digest(freeze_path)
    paths = (freeze["problem"], *freeze["inputs"])
    for row in paths:
        if digest(Path(row["path"])) != row["sha256"]:
            raise ValueError(f"Entrée du gel modifiée : {row['path']}")
    baseline, build, candidate, extraction, views = (read(run / f"{item}.json")
            for item in ("baseline", "build", "reopen", "extract", "views"))
    if any(row["freeze_sha256"] != freeze_digest or not row["finalized"]
           for row in (baseline, build, candidate, extraction)):
        raise ValueError("Reçu native incomplet ou gel différent")
    if extraction["mesh_sha256"] != digest(run / "solver-scene.npz"):
        raise ValueError("Maillage du solveur modifié")
    if any(digest(run / row["file"]) != row["sha256"] for row in views["images"]):
        raise ValueError("Vue modifiée")
    if not candidate["freshness"]["pass"] or candidate["freshness"]["saved_cable_sha256"] != build["sha256"]:
        raise ValueError("Câble rouvert différent du reçu de reconstruction")
    admitted = candidate["comparison"]["admissible"]
    started = datetime.fromtimestamp(freeze_path.stat().st_mtime, timezone.utc).isoformat().replace("+00:00", "Z")
    finished = utc()
    run_id = "p0_c_bis_" + run.name.lower().replace("-", "_")
    sim = "cartographe_v4_p0_c_bis"
    refs = {row["path"]: row["sha256"] for row in paths}
    for path in (freeze_path, run / "witness.json"):
        refs[path.relative_to(Path.cwd()).as_posix()] = digest(path)
    head = {"request_id": run_id + "_request", "simulation_id": sim, "variant_id": run_id,
            "inputs": [{"input_id": f"input-{i}", "kind": "other", "reference": {"path": path},
                        "checksums": {"sha256": sha}} for i, (path, sha) in enumerate(refs.items())],
            "parameters": {"level": 1, "frame": "assembly_root", "length_unit": "mm", "freeze_sha256": freeze_digest}}
    write(run / FILES["request"], {**head, "schema": "drone_agricole.run_request.v1", "requested_at_utc": started})
    observations = (("axis_length", candidate["axis"]["length_mm"], "mm"),
                    ("max_z", candidate["max_z_mm"], "mm"),
                    ("min_gap", candidate["obstacles"]["minimum_clearance_mm"], "mm"),
                    ("gain", candidate["comparison"]["gain"], "mm"),
                    ("covered_pairs", candidate["obstacles"]["pairs"], "paire"))
    write(run / FILES["metrics"], {"schema": "drone_agricole.metrics.v1", "run_id": run_id,
          "simulation_id": sim, "status": "complete", "summary": [
              {"metric_id": name, "label": name, "value": val, "unit": unit, "direction": "neutral", "status": "good"}
              for name, val, unit in observations],
          "groups": {"comparison": candidate["comparison"], "scenarios": candidate["scenarios"]}})
    with (run / FILES["events"]).open("x", encoding="utf-8", newline="\n") as stream:
        for i, (kind, when, phase, message) in enumerate((
            ("campaign_started", started, "running", "Gel du problème et des critères avant construction"),
            ("campaign_finalized", finished, "completed", "Témoin admissible" if admitted else "Témoin rejeté"),
        )):
            stream.write(json.dumps({"schema": "drone_agricole.event.v1", "run_id": run_id, "sequence": i,
                                     "timestamp_utc": when, "event_type": kind, "state": phase,
                                     "severity": "info" if admitted or i == 0 else "warning",
                                     "message": message, "data": {}}, ensure_ascii=False) + "\n")
    artefacts = {".json": ("report", "application/json"), ".jsonl": ("events", "application/x-ndjson"),
                 ".png": ("image", "image/png"), ".npz": ("model", "application/octet-stream"),
                 ".log": ("log", "text/plain")}
    paths = sorted(p for p in run.iterdir() if p.is_file() and p.suffix in artefacts)
    write(run / FILES["artefacts"], {"schema": "drone_agricole.artifacts.v1", "run_id": run_id, "items": [
        {"artifact_id": f"proof-{i}", "kind": artefacts[p.suffix][0], "label": p.name, "path": p.name,
         "media_type": artefacts[p.suffix][1], "role": "output", "replayable": True, "checksum_sha256": digest(p),
         "metadata": {"size_bytes": p.stat().st_size}} for i, p in enumerate(paths)]})
    env = read(Path("docs/verification/v4/p0-b/environment.json"))
    write(run / "t0_run_manifest.json", {**head, "schema": "drone_agricole.run_manifest.v1", "run_id": run_id,
          "runner_id": "p0_c_bis_private_cad", "domain": "electromechanical", "state": "completed",
          "created_at_utc": started, "started_at_utc": started, "finished_at_utc": finished, "files": FILES,
          "software": {key: env["native"][key] for key in ("freecad", "occt", "python", "cables")},
          "compatibility": {"comparison_group": sim, "result_contract_version": 1}})
    schemas = Path("configs/visualization/schemas")
    resources = {}
    for path in schemas.glob("*.schema.json"):
        schema = read(path)
        resource = Resource.from_contents(schema)
        resources[schema["$id"]] = resource
        resources["https://drone-agricole.local/schemas/" + path.name] = resource
    registry = Registry().with_resources(resources.items())
    for name, path in (("run_request", FILES["request"]), ("run_manifest", "t0_run_manifest.json"),
                       ("metrics", FILES["metrics"]), ("artifacts", FILES["artefacts"]), ("event", FILES["events"])):
        check = Draft202012Validator(read(schemas / f"{name}.schema.json"), registry=registry)
        for doc in ([json.loads(line) for line in (run / path).read_text(encoding="utf-8").splitlines()]
                    if name == "event" else [read(run / path)]):
            check.validate(doc)
    result = subprocess.run([str(validator), "validate", str(run), "."], check=True,
                            capture_output=True, text=True, encoding="utf-8", timeout=60)
    write(run / "t0-check.json", {"schemas": 5, "event_instances": 2, "exit_code": result.returncode,
                                 "validator_sha256": digest(validator), "stdout": result.stdout, "stderr": result.stderr})


def verify_seal(seal, sha256):
    if digest(seal) != sha256:
        raise ValueError("Empreinte du scellé différente")
    for item in read(seal)["files"]:
        path = (Path.cwd() / item["path"]).resolve(strict=True)
        if not path.is_relative_to(Path.cwd().resolve()) or digest(path) != item["sha256"]:
            raise ValueError(f"Artefact différent : {item['path']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    finish = sub.add_parser("finalize")
    finish.add_argument("run", type=Path)
    finish.add_argument("validator", type=Path)
    verify = sub.add_parser("verify-seal")
    verify.add_argument("seal", type=Path)
    verify.add_argument("sha256")
    args = parser.parse_args()
    if args.action == "finalize":
        finalize(args.run.resolve(strict=True), args.validator)
    else:
        verify_seal(args.seal, args.sha256)
