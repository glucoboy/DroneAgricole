"""Vérifier les entrées, tracer trois coupes et finaliser les contrats T0 de M0."""

import argparse
import json
from pathlib import Path
import subprocess

from jsonschema import Draft202012Validator
import numpy as np
from referencing import Registry, Resource

from electromechanical_graph.tests.verify_reference import digest, read, utc, write
from electromechanical_engine.v4.p0_b.t0_evidence import FILES
from electromechanical_engine.v4.m0.inputs import FRAME, load_problem
from electromechanical_engine.v4.m0.views import AXES, render


WORKSPACE = Path(__file__).resolve().parents[3]
RUNTIME = WORKSPACE / ".runtime/v4/m0"
RUNTIME_BIS = WORKSPACE / ".runtime/v4/m0-bis"
HANDOFF = WORKSPACE / "docs/verification/v4/p0-c-bis/handoff.json"
VALIDATOR = WORKSPACE / ".runtime/v3-a-regressions/build-t0/cartographe-evidence.exe"
SCHEMAS = WORKSPACE / "configs/visualization/schemas"
SIMULATION_ID = "cartographe_v4_m0"
GRIDS = ("grid-1.npz", "grid-0.5.npz")
STATES = ("unknown", "free", "blocked")
STATE_LABELS = {"unknown": "inconnues", "free": "libres", "blocked": "bloquées"}
MANIFEST = "t0_run_manifest.json"
CHECK = "t0-check.json"


def check_inside(path, parent):
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(parent):
        raise ValueError(f"Chemin hors du périmètre M0 : {path}")
    return resolved


def input_references(inputs):
    case = read(HANDOFF)["case_a"]
    references = (case["problem"], *case["extract"])
    result = []
    for row in references:
        filename = Path(row["path"]).name
        path = check_inside(inputs / filename, inputs)
        measured = digest(path)
        if measured != row["sha256"] or path.stat().st_size != row["bytes"]:
            raise ValueError(f"Entrée M0 modifiée : {path}")
        result.append({"input_id": path.stem.lower(), "kind": "other",
                       "reference": {"path": path.relative_to(WORKSPACE).as_posix()},
                       "checksums": {"sha256": measured}})
    return result


def grid_counts(grid, scenarios):
    shape = tuple(len(grid[axis]) for axis in AXES)
    counts = {}
    for name in scenarios:
        key = f"{name}_state"
        states = grid[key]
        if states.shape != shape or states.dtype != np.uint8 or np.any(states > 2):
            raise ValueError(f"États de grille non valides : {key}")
        counts[name] = dict(zip(STATES, np.bincount(states.ravel(), minlength=3).tolist(), strict=True))
    return counts


def metric(name, label, value, unit, status="good"):
    return {"metric_id": name, "label": label, "value": value, "unit": unit,
            "direction": "neutral", "status": status}


def prepare_metrics_and_views(run, problem, summary):
    counts = {}
    measurements = [
        metric("solver_duration", "Durée du calcul géométrique", summary["run_seconds"], "s"),
        metric("solver_peak_rss", "Pic mémoire du processus solveur", summary["peak_working_set_bytes"], "octet"),
    ]
    scenarios = [scenario.id for scenario in problem.scenarios]
    reports = {float(report["resolution_mm"]): report for report in summary["grids"]}
    for filename in GRIDS:
        resolution = Path(filename).stem.removeprefix("grid-")
        report = reports[float(resolution)]
        path = check_inside(run / filename, run)
        if digest(path) != report["sha256"] or path.stat().st_size != report["file_bytes"]:
            raise ValueError(f"Grille modifiée depuis le calcul : {path}")
        with np.load(path, allow_pickle=False) as grid:
            counts[resolution] = grid_counts(grid, scenarios)
            reported = {key: {state.lower(): value for state, value in row["state"].items()}
                        for key, row in report["counts"].items()}
            if counts[resolution] != reported:
                raise ValueError(f"États des cellules différents du reçu de calcul : {path}")
            suffix = resolution.replace('.', '_')
            measurements.extend([
                metric(f"grid_seconds_{suffix}", f"Calcul de la grille à {resolution} mm", report["seconds"], "s"),
                metric(f"grid_bytes_{suffix}", f"Taille de la grille à {resolution} mm", report["file_bytes"], "octet"),
            ])
            for state, total in counts[resolution]["nominal"].items():
                measurements.append(metric(f"nominal_{state}_{suffix}",
                                           f"Cellules nominales {STATE_LABELS[state]} à {resolution} mm", total,
                                           "cellule", "warning" if state == "unknown" and total else "good"))
            if resolution == "0.5":
                views = render(problem, grid)
    return measurements, counts, views


def event(run_id, sequence, timestamp, kind, state, message):
    return {"schema": "drone_agricole.event.v1", "run_id": run_id, "sequence": sequence,
            "timestamp_utc": timestamp, "event_type": kind, "state": state,
            "severity": "info", "message": message, "data": {}}


def artifact_row(run, name, index):
    path = check_inside(run / name, run)
    kind, media, role = {
        ".json": ("report", "application/json", "output"),
        ".jsonl": ("events", "application/x-ndjson", "output"),
        ".npz": ("model", "application/octet-stream", "output"),
        ".svg": ("image", "image/svg+xml", "visualization"),
    }[path.suffix]
    return {"artifact_id": f"proof-{index}", "kind": kind, "label": path.name,
            "path": path.relative_to(run).as_posix(), "media_type": media, "role": role,
            "replayable": True, "checksum_sha256": digest(path), "metadata": {"size_bytes": path.stat().st_size}}


def schema_check(items):
    schemas = {p.name: read(p) for p in SCHEMAS.glob("*.schema.json")}
    registry = Registry().with_resources(
        (f"https://drone-agricole.local/schemas/{name}", Resource.from_contents(document))
        for name, document in schemas.items()
    )
    for schema, documents in items:
        validator = Draft202012Validator(schemas[f"{schema}.schema.json"], registry=registry,
                                         format_checker=Draft202012Validator.FORMAT_CHECKER)
        for document in documents:
            validator.validate(document)


def reconciliation_refs(run, summary, native, views):
    native = check_inside(native, run.parent)
    receipt = check_inside(native / "native-results.json", native)
    if digest(receipt) != summary["native_receipt_sha256"]:
        raise ValueError("Reçu natif différent du calcul")
    report = read(receipt)
    refs = [("native-receipt", receipt, summary["native_receipt_sha256"]),
            ("native-queries", native / "native-queries.json", report["query_sha256"])]
    partition = report["occupancy"]["partition"]
    if partition:
        refs.append(("native-partition", native / partition["archive"], partition["archive_sha256"]))
    for ident, path, expected in refs:
        if digest(check_inside(path, native)) != expected:
            raise ValueError(f"Entrée de réconciliation modifiée : {path}")
    artifacts = []
    for row in summary["before"]["grids"]:
        name = f"before/grid-{row['resolution_mm']:g}.npz"
        path = check_inside(run / name, run)
        if digest(path) != row["sha256"] or path.stat().st_size != row["file_bytes"]:
            raise ValueError(f"Grille avant correction modifiée : {path}")
        artifacts.append(name)
    problem = load_problem(run / "input/case-a.json", expected_sha256=summary["input_sha256"]["case-a.json"])
    for dirname, stage, prefix in (("before", "Avant", "avant"), (".", "Après", "apres")):
        with np.load(run / dirname / "grid-0.5.npz", allow_pickle=False) as grid:
            views.update({f"{prefix}-{name}": svg for name, svg in render(problem, grid, stage=stage).items()})
    return ([{"input_id": ident, "kind": "other", "reference": {"path": path.relative_to(WORKSPACE).as_posix()},
              "checksums": {"sha256": expected}} for ident, path, expected in refs], artifacts)


def finalize(run, inputs, validator, native=None):
    refs = input_references(inputs)
    problem = load_problem(check_inside(inputs / "case-a.json", inputs),
                           expected_sha256=refs[0]["checksums"]["sha256"])
    summary = read(check_inside(run / "summary.json", run))
    if summary["finalized"] is not True:
        raise ValueError("Calcul géométrique inachevé")
    referenced = {Path(row["reference"]["path"]).name: row["checksums"]["sha256"] for row in refs}
    if summary["input_sha256"] != referenced or summary["case_id"] != problem.case_id:
        raise ValueError("Entrées différentes du reçu de calcul")
    measures, counts, views = prepare_metrics_and_views(run, problem, summary)
    comparison = summary.get("comparison")
    extra = []
    if native is not None:
        views.clear()
        extra_refs, extra = reconciliation_refs(run, summary, native, views)
        refs.extend(extra_refs)
    process_file = run / "solver-process.json"
    if process_file.is_file():
        process = read(check_inside(process_file, run))
        if process["exit_code"] != 0 or process["stop"] is not None:
            raise ValueError("Échec du processus solveur signalé par le reçu du lanceur")
        extra.append(process_file.name)
    if comparison:
        path = check_inside(run / "comparison.json", run)
        if digest(path) != comparison["sha256"]:
            raise ValueError("Comparaison OCCT modifiée depuis le calcul")
        extra.append(path.name)
        measures.append(metric("surface_sample_delta", "Écart absolu max maillage/BRep sur les points mesurés",
                               comparison["surface_delta_sample_max_abs_mm"], "mm", "warning"))
    for name in (*FILES.values(), MANIFEST, CHECK, *views):
        if (run / name).exists():
            raise FileExistsError(run / name)
    started = summary["started_at_utc"]
    evaluated = summary["ended_at_utc"]
    finished = utc()
    run_id = (("m0_bis_" + run.parent.name.lower()) if native else "m0_" + run.name.lower()).replace("-", "_")
    simulation_id = SIMULATION_ID + "_bis" if native else SIMULATION_ID
    head = {"request_id": run_id + "_request", "simulation_id": simulation_id,
            "variant_id": "d0_case_a", "inputs": refs,
            "parameters": {"case": problem.case_id, "frame": FRAME, "length_unit": "mm",
                           "resolutions_mm": [1, 0.5], "scenarios": [scenario.id for scenario in problem.scenarios],
                           "budget": summary["budgets"], "tolerances": summary["parameters"]}}
    request = {**head, "schema": "drone_agricole.run_request.v1", "requested_at_utc": started}
    metrics = {"schema": "drone_agricole.metrics.v1", "run_id": run_id, "simulation_id": simulation_id,
               "status": "complete", "summary": measures, "groups": {"voxel_counts": counts}}
    events = [
        event(run_id, 0, started, "campaign_started", "running", "Évaluation M0 sur le cas A vérifié"),
        event(run_id, 1, evaluated, "geometry_measured", "analyzing", "Champs et requêtes du solveur consignés"),
        event(run_id, 2, finished, "campaign_finalized", "completed", "Mesures et coupes M0 réunies"),
    ]
    manifest = {**head, "schema": "drone_agricole.run_manifest.v1", "run_id": run_id,
                "runner_id": "v4_m0_geometry", "domain": "electromechanical", "state": "completed",
                "created_at_utc": started, "started_at_utc": started, "finished_at_utc": finished,
                "files": FILES, "software": summary["environment"],
                "compatibility": {"comparison_group": simulation_id, "result_contract_version": 1},
                "metadata": {"conclusion": "préliminaire", "numeric_level": 1}}
    schema_check((("run_request", [request]), ("metrics", [metrics]), ("event", events),
                  ("run_manifest", [manifest])))
    for filename, svg in views.items():
        with (run / filename).open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(svg)
    write(run / FILES["request"], request)
    write(run / FILES["metrics"], metrics)
    with (run / FILES["events"]).open("x", encoding="utf-8", newline="\n") as stream:
        for item in events:
            stream.write(json.dumps(item, ensure_ascii=False) + "\n")
    names = [FILES["request"], FILES["metrics"], FILES["events"], "summary.json", *GRIDS, *views, *extra]
    artifacts = {"schema": "drone_agricole.artifacts.v1", "run_id": run_id,
                 "items": [artifact_row(run, name, i) for i, name in enumerate(names)]}
    schema_check((("artifacts", [artifacts]),))
    write(run / FILES["artefacts"], artifacts)
    write(run / MANIFEST, manifest)
    result = subprocess.run([str(validator), "validate", str(run), str(WORKSPACE)],
                            capture_output=True, encoding="utf-8", timeout=60, check=False)
    if result.returncode:
        raise RuntimeError(f"Validation T0, code {result.returncode} : {result.stderr.strip()}")
    write(run / CHECK, {"schemas": 5, "event_instances": len(events), "exit_code": result.returncode,
                        "validator_sha256": digest(validator), "stdout": result.stdout, "stderr": result.stderr})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--inputs", type=Path, help="Répertoire des trois entrées M0 (par défaut run/input)")
    parser.add_argument("--validator", type=Path, default=VALIDATOR)
    parser.add_argument("--native", type=Path, help="Reçu natif M0 bis du même lot")
    args = parser.parse_args()
    root = (RUNTIME_BIS if args.native else RUNTIME).resolve(strict=True)
    run = check_inside(args.run, root)
    if run == root or not run.is_dir():
        parser.error("Le dossier d'une exécution M0 est requis")
    inputs = check_inside(args.inputs or run / "input", root)
    finalize(run, inputs, args.validator.resolve(strict=True), args.native)
    print(run / CHECK)


if __name__ == "__main__":
    main()
