"""Rejoue M0 sur les entrées autorisées du cas A."""

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
import importlib.metadata
import json
import math
from pathlib import Path
import platform
import re
import shutil
import sys
from time import perf_counter

import numpy as np

from electromechanical_engine.v4.p0_b.geometry_smoke import peak_working_set_bytes

from .geometry import Geometry, State
from .grid import MAX_CENTERS, MAX_GRID_BYTES, build_grid
from .inputs import load_problem, load_scene, read_json, require, sha256
from .diagnostics import cause_counts, connectivity, terminal_interfaces
from .reconciliation import load_reconciliation


WORKSPACE = Path(__file__).resolve().parents[3]
ROOT = WORKSPACE / ".runtime/v4/m0"
ROOT_BIS = WORKSPACE / ".runtime/v4/m0-bis"
HANDOFF = WORKSPACE / "docs/verification/v4/p0-c-bis/handoff.json"
ENVIRONMENT = WORKSPACE / "docs/verification/v4/p0-b/environment.json"
INPUT_NAMES = ("case-a.json", "extract.json", "solver-scene.npz")


def json_value(value):
    if isinstance(value, dict):
        return {key: json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list, np.ndarray)):
        return [json_value(item) for item in value]
    if isinstance(value, State):
        return value.name
    if isinstance(value, np.generic):
        return json_value(value.item())
    return None if isinstance(value, float) and not math.isfinite(value) else value


def write_json(path, data):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(json_value(data), stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")


def allowed_inputs():
    case = read_json(HANDOFF)["case_a"]
    references = (case["problem"], *case["extract"])
    paths = ("docs/verification/v4/p0-c-bis/case-a.json",
             ".runtime/v4/evaluation/p0-c-bis/case-a/extract.json",
             ".runtime/v4/evaluation/p0-c-bis/case-a/solver-scene.npz")
    require(tuple(row["path"] for row in references) == paths, HANDOFF, "références d'entrée inattendues")
    return references


def stage(run):
    refs = allowed_inputs()
    for row in refs:
        source = WORKSPACE / row["path"]
        require(source.resolve() == source and source.stat().st_size == row["bytes"]
                and sha256(source) == row["sha256"], source, "entrée différente de la référence autorisée")
    run.mkdir(parents=True)
    target = run / "input"
    target.mkdir()
    for row, name in zip(refs, INPUT_NAMES, strict=True):
        shutil.copyfile(WORKSPACE / row["path"], target / name)
        require(sha256(target / name) == row["sha256"], target / name, "copie différente")


def environment():
    ref = read_json(ENVIRONMENT)
    lock_ref = ref["recipe"]["lock"]
    path = WORKSPACE / lock_ref["path"]
    require(sha256(path) == lock_ref["sha256"], path, "empreinte du lock P0-B différente")
    pins = dict(re.findall(r"^([\w.-]+)==([^\s]+)", path.read_text(encoding="utf-8"), flags=re.M))
    expected = ref["solver"]["installed_packages"]
    installed = {dist.metadata["Name"]: dist.version for dist in importlib.metadata.distributions()}

    def normalized(mapping):
        return {re.sub(r"[-_.]+", "-", name.lower()): version for name, version in mapping.items()}

    require(normalized(installed) == normalized(expected) == normalized(pins),
            "environment", "les distributions installées diffèrent du lock ou du manifeste P0-B")
    require(platform.python_version() == "3.12.13" and platform.machine().upper() == ref["solver"]["architecture"],
            "environment", "interpréteur ou architecture différents de P0-B")
    return {"python": platform.python_version(), "arch": platform.machine(), "platform": platform.platform(),
            "numpy": installed["numpy"], "scipy": installed["scipy"], "open3d": installed["open3d"],
            "installed_distributions": len(installed), "lock_sha256": lock_ref["sha256"]}


def monotonicity(geometry, arrays):
    checks = []
    for smaller in geometry.problem.scenarios:
        for larger in geometry.problem.scenarios:
            if (smaller.id == larger.id or smaller.service_travel_mm > larger.service_travel_mm
                    or smaller.service_clearance_mm > larger.service_clearance_mm
                    or smaller.obstacle_clearance_mm > larger.obstacle_clearance_mm):
                continue
            small, large = (arrays[f"{row.id}_service_set_mm"] for row in (smaller, larger))
            violations = {"service_distance": int(np.count_nonzero(large > small))}
            for kind in ("state", "center_state"):
                old, new = (arrays[f"{row.id}_{kind}"] for row in (smaller, larger))
                violations[f"{kind}_free"] = int(np.count_nonzero((new == State.FREE) & (old != State.FREE)))
                violations[f"{kind}_blocked"] = int(np.count_nonzero((old == State.BLOCKED) & (new != State.BLOCKED)))
            require(not any(violations.values()), "scenarios", f"violation de monotonie : {violations}")
            checks.append({"from": smaller.id, "to": larger.id, "violations": violations})
    return checks


def comparison(geometry, native_dir, hashes):
    gel = native_dir / "native-queries.json"
    receipt = native_dir / "native-results.json"
    query = read_json(gel)
    native = read_json(receipt)
    native_inputs = dict(zip(("problem", "extract", "archive"), (hashes[key] for key in INPUT_NAMES), strict=True))
    native_inputs["root"] = geometry.problem.root_sha256
    require(query["frame"] == "assembly_root" and query["length_unit"] == "mm"
            and query["schema"] == "v4.m0-native-queries/1" and native["schema"] == "v4.m0-native-results/1"
            and native["finalized"] is True and native["query_sha256"] == sha256(gel)
            and query["inputs_sha256"] == native["inputs_sha256"] == native_inputs,
            "OCCT", "gel, résultat ou entrées de contre-mesure différents")
    measures = {row["id"]: row for row in native["measurements"]}
    require(0 < len(query["queries"]) <= 64
            and len(measures) == len(query["queries"]) == len(native["measurements"])
            and set(measures) == {row["id"] for row in query["queries"]},
            "OCCT", "inventaires de requêtes et mesures différents ou hors budget")
    rows = []
    refinement_ids = {row.id for row in geometry.reconciliation.local_clearances} if geometry.reconciliation else set()
    for specimen in query["queries"]:
        a = np.asarray(specimen["a_mm"], dtype=float)
        endpoint = specimen["b_mm"]
        if endpoint is None:
            points = a[None, :]
            half_step = 0.0
        else:
            b = np.asarray(endpoint, dtype=float)
            length = float(np.linalg.norm(b - a))
            intervals = max(1, math.ceil(length / 0.02))
            require(intervals <= 2048, specimen["id"], "budget de comparaison du segment dépassé")
            points = a + np.linspace(0, 1, intervals + 1)[:, None] * (b - a)
            half_step = length / (2 * intervals)
        samples = geometry.sample(points)
        measured = measures[specimen["id"]]
        surface = float(np.min(samples.surface_mm))
        closest_index = int(np.argmin(samples.surface_mm))
        surface_native = measured["solid_surface_mm"]
        set_mesh = float(np.min(samples.solid_set_mm))
        min_proxy = float(np.min(samples.proxy_mm))
        row = {
            "id": specimen["id"], "group": specimen["group"], "samples": len(points),
            "local_bound_input": specimen["id"] in refinement_ids,
            "mesh_triangle_surface_mm": surface, "native_solid_surface_mm": surface_native,
            "mesh_nearest": geometry.geometry_ids[int(samples.geometry_id[closest_index])],
            "mesh_minus_brep_surface_mm": [max(0., surface - half_step - geometry.numeric_mm) - surface_native,
                                          surface + geometry.numeric_mm - surface_native],
            "mesh_candidate_set_mm": set_mesh, "native_solid_set_mm": measured["solid_set_mm"],
            "native_occurrence": measured["solid_set_occurrence"],
            "mesh_inside_closed_sample": bool(np.any(samples.inside)),
            "native_inside_endpoints": measured["inside_solid_endpoints"],
            "native_set_minimum_includes_exclusion_bound": measured["solid_set_min_certified_over_excluded"],
            "proxy_may_change_set_minimum": min_proxy <= set_mesh + half_step + geometry.numeric_mm,
            "scenarios": {},
        }
        for scenario in geometry.problem.scenarios:
            sid = scenario.id
            if endpoint is None:
                status = asdict(geometry.point_query(a, sid))
            else:
                status = asdict(geometry.segment_query(a, b, sid))
                status.pop("unresolved_intervals")
            _, _, _, service = geometry.classify(samples, sid)
            native_service = measured["service"][sid]["volumes"]
            require(set(service) == set(native_service), specimen["id"], "gabarits natifs différents du contrat")
            tolerance = native["distance_tolerance_mm"]
            solid_slack = measured["solid_set_mm"] - geometry.problem.cable_radius_mm - scenario.obstacle_clearance_mm
            native_slack = min(solid_slack, *(item["set_mm"] - geometry.problem.cable_radius_mm
                                             - scenario.service_clearance_mm for item in native_service.values()),
                               float(samples.domain_slack_mm.min()))
            exact = measured["solid_set_min_certified_over_excluded"]
            verdict = ("BLOCKED" if native_slack < -tolerance else
                       "FREE" if exact and native_slack > tolerance else "UNKNOWN")
            row["scenarios"][sid] = {
                "query": status,
                "native_solid_axis_margin_mm": solid_slack,
                "native_capsule_state": verdict,
                "mesh_service_minus_brep_mm": {key: float(np.min(values)) - native_service[key]["set_mm"]
                                               for key, values in service.items()},
            }
        rows.append(row)
    return {
        "query_sha256": sha256(gel), "native_receipt_sha256": sha256(receipt),
        "count": len(rows),
        "independent_of_local_bounds": len(rows) - len(refinement_ids),
        "surface_delta_sample_max_abs_mm": max(abs(row["mesh_triangle_surface_mm"] - row["native_solid_surface_mm"])
                                               for row in rows),
        "surface_delta_envelope_mm": [min(row["mesh_minus_brep_surface_mm"][0] for row in rows),
                                      max(row["mesh_minus_brep_surface_mm"][1] for row in rows)],
        "comparison_half_step_max_mm": 0.01,
        "false_free": [{"id": row["id"], "scenario": key} for row in rows for key, result in row["scenarios"].items()
                       if result["query"]["state"] == State.FREE and result["native_capsule_state"] == "BLOCKED"],
        "false_blocked": [{"id": row["id"], "scenario": key} for row in rows
                          for key, result in row["scenarios"].items()
                          if result["query"]["state"] == State.BLOCKED and result["native_capsule_state"] == "FREE"],
        "service_delta_sample_max_abs_mm": max((abs(delta) for row in rows
                                                for scenario in row["scenarios"].values()
                                                for delta in scenario["mesh_service_minus_brep_mm"].values()),
                                               default=0.),
        "queries": rows,
    }


def evaluate_grids(geometry, run, *, center_causes=False, analyze_connectivity=False):
    measurements = []
    for resolution in (1, 0.5):
        arrays, measure = build_grid(geometry, resolution, center_causes=center_causes)
        measure["scenario_monotonicity"] = monotonicity(geometry, arrays)
        if center_causes:
            measure["causes"] = cause_counts(arrays, geometry.problem.scenarios)
        if analyze_connectivity:
            measure["connectivity_6_neighbors"] = connectivity(geometry, arrays)
        key = f"grid-{resolution:g}.npz"
        started_write = perf_counter()
        with (run / key).open("xb") as stream:
            np.savez_compressed(stream, **arrays)
        measure.update(compression_seconds=perf_counter() - started_write,
                       file_bytes=(run / key).stat().st_size, sha256=sha256(run / key),
                       peak_working_set_bytes=peak_working_set_bytes())
        measurements.append(measure)
        print(f"Grille {resolution:g} mm : {measure['cells']} centres, {measure['seconds']:.2f} s", flush=True)
    return measurements


def evaluate(run, native_dir, *, native_sha256=None):
    started_at = datetime.now(timezone.utc)
    started = perf_counter()
    for name in ("summary.json", "grid-1.npz", "grid-0.5.npz", "comparison.json"):
        require(not (run / name).exists(), run / name, "sortie existante, dossier neuf requis")
    env = environment()
    input_dir = run / "input"
    hashes = {name: sha256(input_dir / name) for name in INPUT_NAMES}
    require(hashes == {name: row["sha256"] for name, row in zip(INPUT_NAMES, allowed_inputs(), strict=True)},
            input_dir, "empreintes différentes du cas A autorisé")
    problem = load_problem(input_dir / INPUT_NAMES[0], expected_sha256=hashes[INPUT_NAMES[0]])
    scene = load_scene(problem, input_dir / INPUT_NAMES[1], input_dir / INPUT_NAMES[2],
                       expected_extract_sha256=hashes[INPUT_NAMES[1]])
    reconciliation = (load_reconciliation(problem, scene, native_dir / "native-results.json",
                                          expected_sha256=native_sha256) if native_sha256 else None)
    before = None
    if reconciliation:
        folder = run / "before"
        folder.mkdir()
        baseline_started = perf_counter()
        before = {"grids": evaluate_grids(Geometry(problem, scene), folder, center_causes=True),
                  "elapsed_s": perf_counter() - baseline_started}
    measured_started = perf_counter()
    geometry = Geometry(problem, scene, reconciliation=reconciliation)
    load_seconds = perf_counter() - (measured_started if reconciliation else started)
    print(f"Scène {problem.case_id} : {len(scene.meshes)} occurrences, {geometry.triangle_count} triangles, "
          f"préparation {load_seconds:.2f} s", flush=True)
    measurements = evaluate_grids(geometry, run, center_causes=bool(reconciliation),
                                  analyze_connectivity=bool(reconciliation))
    comparison_ref = None
    if native_dir is not None:
        results = comparison(geometry, native_dir, hashes)
        write_json(run / "comparison.json", results)
        comparison_ref = {key: value for key, value in results.items() if key != "queries"}
        comparison_ref.update(sha256=sha256(run / "comparison.json"))
    terminals = []
    query_costs = {"point_us": [], "segment_ms": []}
    for port, (a, b) in zip(problem.ports, problem.terminals(), strict=True):
        terminal_results = {}
        for scenario in problem.scenarios:
            clock = perf_counter()
            point = geometry.point_query(port.position_mm, scenario.id)
            query_costs["point_us"].append((perf_counter() - clock) * 1e6)
            clock = perf_counter()
            result = asdict(geometry.segment_query(a, b, scenario.id))
            query_costs["segment_ms"].append((perf_counter() - clock) * 1e3)
            result["unresolved_interval_count"] = len(result.pop("unresolved_intervals"))
            terminal_results[scenario.id] = {"port": asdict(point), "axis": result}
        terminals.append({"id": port.id, "a_mm": a, "b_mm": b, "length_mm": float(np.linalg.norm(b - a)),
                          "results": terminal_results})
    audit = {mesh.id: Counter(part.topology for part in geometry.components if part.mesh_id == mesh.id)
             for mesh in scene.meshes}
    summary = {
        "case_id": problem.case_id, "input_sha256": hashes, "scene_root_sha256": problem.root_sha256,
        "environment": env, "started_at_utc": started_at.isoformat(),
        "ended_at_utc": datetime.now(timezone.utc).isoformat(),
        "run_seconds": perf_counter() - started, "peak_working_set_bytes": peak_working_set_bytes(),
        "budgets": {"solver_seconds": 720, "solver_process_bytes": 4 * 1024**3, "centres": MAX_CENTERS,
                    "grid_storage_bytes": MAX_GRID_BYTES, "segment_samples": 1025},
        "parameters": {"nominal_tessellation_mm": scene.deflection_mm, "numeric_guard_mm": geometry.numeric_mm,
                       "mesh_review_band_mm": geometry.mesh_review_band_mm, "subdivision_tolerance_mm": 0.025},
        "preparation_seconds": load_seconds, "meshes": len(scene.meshes), "triangles": geometry.triangle_count,
        "topology_by_mesh": audit, "intersection_pair_checks_upper_budget_consumed": geometry.audit_pairs,
        "grids": measurements, "terminals": terminals, "query_costs_at_terminals": query_costs,
        "comparison": comparison_ref,
        "finalized": True,
    }
    if reconciliation:
        summary.update(before=before, corrected_seconds=perf_counter() - measured_started,
                       native_receipt_sha256=reconciliation.receipt_sha256,
                       bounded_occurrence=reconciliation.occupancy.occurrence if reconciliation.occupancy else None,
                       local_clearance_queries=[asdict(row) for row in reconciliation.local_clearances],
                       interfaces=terminal_interfaces(geometry))
    require(perf_counter() - started < 720 and peak_working_set_bytes() <= 4 * (1 << 30),
            "solveur", "budget temps ou mémoire dépassé")
    write_json(run / "summary.json", summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("stage", "evaluate"))
    parser.add_argument("run", type=Path)
    parser.add_argument("--native", type=Path, help="dossier M0 de contre-mesure OCCT déjà finalisé")
    parser.add_argument("--native-sha256", help="empreinte attendue du reçu de réconciliation pour M0 bis")
    args = parser.parse_args()
    run = args.run.resolve()
    native = args.native.resolve() if args.native else None
    if run.parent.parent == ROOT_BIS:
        if args.phase == "evaluate" and (native is None or native.parent != run.parent or not args.native_sha256):
            parser.error("M0 bis exige un reçu natif du même lot et son SHA-256")
    elif run.parent != ROOT or args.native_sha256 or (native is not None and native.parent != ROOT):
        parser.error(f"dossier enfant direct de {ROOT} ou lot M0 bis attendu")
    try:
        if args.phase == "stage":
            stage(run)
        else:
            evaluate(run, native, native_sha256=args.native_sha256)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"M0 : {error}\n")


if __name__ == "__main__":
    main()
