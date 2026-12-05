"""Recherche progressive M1 et contre-mesures sur le payload public du cas A."""

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import subprocess
from time import perf_counter

import numpy as np
import psutil

from ..m0.diagnostics import terminal_components
from ..m0.geometry import Geometry
from ..m0.grid import build_grid
from ..m0.inputs import load_problem, load_scene, read_json, require, sha256
from ..m0.reconciliation import load_reconciliation
from ..m0.run import ENVIRONMENT, WORKSPACE, allowed_inputs, environment, stage, write_json
from ..p0_b.geometry_smoke import peak_working_set_bytes
from .fillets import FilletError, domain_clearance_mm, evaluate, fillet, self_clearance, sweep_bounds_mm
from .proofs import Proofs, interval, query, query_key
from .refine import polish, repair
from .search import lattice, model_points, reduce_polyline, visibility


ROOT = WORKSPACE / ".runtime/v4/m1"
AUTHORITY = WORKSPACE / "docs/verification/v4/m0-bis/handoff.json"
PUBLIC = WORKSPACE / "docs/verification/v4/p0-c-bis/handoff.json"
GIB = 1 << 30
CYCLES = 4
SOLVER_SECONDS = 900
NATIVE_SECONDS = 360
MAX_QUERIES = 64
MAX_EXPANSIONS = 1_000_000
RESOLUTION = .5
# Poids sans unité, relâchement du modèle de proposition en mm, longueur
# supplémentaire minimale de l'ancrage dans le graphe en mm.
PROFILES = ((.6, .05, 2.), (2.5, .15, 3.), (6., .3, 4.), (1.2, .4, 1.))
SUPPORTED_INVARIANTS = [
    "Ports et axes CAO fixes",
    "Connectivité et occurrences fixes",
    "Câble natif continu, un solide valide",
    "Équipements, protections et composants OEM intacts",
    "Balayage rectiligne +Z du gabarit de service dans le périmètre F35",
]


def reference(path):
    return {"path": path.relative_to(WORKSPACE).as_posix(), "sha256": sha256(path), "bytes": path.stat().st_size}


def check_ref(row):
    path = WORKSPACE / row["path"]
    require(path.resolve() == path and path.is_relative_to(WORKSPACE)
            and path.stat().st_size == row["bytes"] and sha256(path) == row["sha256"],
            path, "chemin, taille ou SHA-256 différent de la transmission")
    return path


def contract(data, public):
    rules = data["constraints"]
    supported = {"invariants", "allowed_contacts", "retentions", "length_bounds_mm", "position_tolerance_mm",
                 "angle_tolerance_deg", "distance_tolerance_mm", "volume_tolerance_mm3"}
    require(set(rules) == supported and not rules["allowed_contacts"] and not rules["retentions"]
            and rules["length_bounds_mm"]["value"] is None and rules["invariants"] == SUPPORTED_INVARIANTS,
            "constraints", "contrainte non prise en charge par M1")
    require(not data["scene"]["preferred_corridors"], "scene", "corridors prédéfinis non pris en charge")
    objectives = data["objectives"]
    primary = objectives["primary"]
    require(primary in {"maximize_min_service_clearance", "minimize_axis_length", "minimize_max_z"}
            and set(objectives["secondary"]) <= {"axis_length_mm", "max_z_mm"}
            and set(objectives) == {"primary", "secondary", "minimum_gain"},
            "objectives", "objectif non pris en charge par M1")
    gain = objectives["minimum_gain"]["value"]
    require(objectives["minimum_gain"]["unit"] == "mm" and type(gain) in (float, int)
            and np.isfinite(gain) and gain >= 0, "objectives", "gain minimal invalide")
    nominal = public["scenarios"]["nominal"]
    if primary == "maximize_min_service_clearance":
        floor = min(row["clearance_mm"] for row in nominal["service_volumes"].values()) + gain
    elif primary == "minimize_axis_length":
        floor = public["axis_length_mm"] - gain
    else:
        require("max_z_mm" in public, "objectives", "altitude de baseline requise pour le gain contractuel")
        floor = public["max_z_mm"] - gain
    return primary, floor


def load_run(folder):
    authority = read_json(AUTHORITY)
    require(authority["status"] == "READY_M0_BIS" and tuple(authority["input_refs"]["solver_payload"]) == allowed_inputs(),
            AUTHORITY, "transmission M0 bis incompatible")
    receipt = authority["outputs"]["native_receipt"]
    saved = [authority["outputs"][key] for key in ("native_receipt", "native_queries", "partition")]
    sources = [check_ref(row) for row in saved]
    check_ref(authority["input_refs"]["environment"])
    host = environment()
    stage(folder)
    staged = folder / "initial-proof"
    staged.mkdir()
    for path, ref in zip(sources, saved, strict=True):
        require(path.parent == sources[0].parent, path, "preuves M0 bis provenant de dossiers différents")
        shutil.copyfile(path, staged / path.name)
        require(sha256(staged / path.name) == ref["sha256"], path, "copie M0 bis différente")
    paths = folder / "input"
    problem = load_problem(paths / "case-a.json")
    scene = load_scene(problem, paths / "extract.json", paths / "solver-scene.npz")
    recon = load_reconciliation(problem, scene, staged / sources[0].name, expected_sha256=receipt["sha256"])
    identity = {"problem": problem.source_sha256, "extract": scene.extract_sha256,
                "archive": scene.archive_sha256, "root": problem.root_sha256}
    baseline = read_json(PUBLIC)["case_a"]["baseline"]
    primary, floor = contract(read_json(paths / "case-a.json"), baseline)
    return problem, scene, recon, identity, primary, floor, baseline, host


def model_results(space, primitives, nominal):
    results = []
    for i, p in enumerate(primitives):
        if p["kind"] == "terminal":
            result = space.terminal_query(p["port_id"], nominal.id)
            results.append(asdict(result))
            continue
        if p["kind"] == "segment":
            result = space.segment_query(p["a_mm"], p["b_mm"], nominal.id, max_samples=129)
        else:
            result = space.arc_query(p["center_mm"], p["u_mm"], p["axis"], p["sweep_rad"], nominal.id, max_samples=129)
        results.append(asdict(result))
    for terminal, index in ((primitives[0], 1), (primitives[-1], -2)):
        p = primitives[index]
        if p["kind"] == "terminal":
            continue
        if p["kind"] == "segment":
            joined = space.terminal_join_query(terminal["port_id"], nominal.id, straight_mm=p["length_mm"])
        else:
            sweep = p["sweep_rad"] if index == 1 else -p["sweep_rad"]
            joined = space.terminal_join_query(terminal["port_id"], nominal.id, center_mm=p["center_mm"],
                                               axis=p["axis"], sweep_rad=sweep)
        results[index]["terminal_join"] = asdict(joined)
    return results


def sample_route(primitives, step):
    return [evaluate(p, np.linspace(0, 1, max(2, int(np.ceil(p["length_mm"] / step)) + 1)))
            for p in primitives]


def fit(space, points, nominal, target, used, rejected, feedback):
    key = query_key({"kind": "wire", "points_mm": points.tolist()})
    if key in used:
        return None
    used.add(key)
    try:
        primitives = fillet(points, space.problem, radius_mm=space.problem.minimum_bend_radius_mm + 1e-9)
    except FilletError as error:
        rejected[error.code] += 1
        return None
    domain = domain_clearance_mm(primitives, space.problem)
    if domain < space.problem.position_tolerance_mm:
        rejected["domain"] += 1
        return None
    self_result = self_clearance(primitives, space.problem)
    if self_result["state"] != "FREE":
        rejected["self_clearance_unknown"] += 1
        return None
    samples = sample_route(primitives, .2)
    centers = np.concatenate(samples[1:-1])
    slack = model_points(space, centers, nominal, target).min(axis=0)
    feedback_penalty = max((np.exp(-np.sum((centers - point)**2, axis=1) / 2.).max() for point in feedback),
                           default=0.)
    return {"id": key, "wire_points_mm": points, "primitives": primitives,
            "axis_length_mm": sum(p["length_mm"] for p in primitives),
            "max_z_mm": float(max(sweep_bounds_mm(p, 0)[1][2] for p in primitives)),
            "domain_clearance_mm": domain, "self_clearance": self_result,
            "feedback_penalty_mm": float(feedback_penalty),
            "model_solid_slack_mm_sampled": float(slack[0]), "model_service_slack_mm_sampled": float(slack[1]),
            "service_target_mm": target}


def search_cycle(space, arrays, nominal, primary, target, feedback, used, cycle, deadline, memory_limit,
                 prior_paths=None):
    paths = []
    routes = []
    rejections = Counter()
    def objective(row):
        return {"maximize_min_service_clearance": row["model_service_slack_mm_sampled"],
                "minimize_axis_length": -row["axis_length_mm"], "minimize_max_z": -row["max_z_mm"]}[primary]

    def score(row):
        solid = row["model_solid_slack_mm_sampled"]
        service = row["model_service_slack_mm_sampled"]
        return min(solid, service, .25) - row["feedback_penalty_mm"] + .015 * objective(row)

    for i, (weight, optimism, extension_min) in enumerate(PROFILES):
        if perf_counter() >= deadline or peak_working_set_bytes() > memory_limit:
            break
        if cycle > 0:
            weight += cycle * .45
        if prior_paths is not None:
            path = prior_paths[i]
            points = np.array(path["skeleton_mm"]) if path["skeleton_mm"] is not None else None
            paths.append({**path, "reused_skeleton": True})
        else:
            result, points, counts = lattice(
                space, arrays, nominal, weight=weight, optimism=optimism,
                extension_min=extension_min, service_target=target, feedback=feedback, deadline=deadline,
                max_expansions=MAX_EXPANSIONS)
            paths.append({**asdict(result), **counts, "profile": i, "weight": weight,
                          "skeleton_mm": points, "optimism_mm": optimism, "extension_min_mm": extension_min})
        if points is None:
            continue
        # Rééchantillonner le squelette si de nombreux noeuds traversent la
        # même zone puis essayer des coûts de visibilité et des déviations.
        if len(points) > 160:
            points = points[np.r_[0, 1, np.linspace(2, len(points) - 3, 156, dtype=int), len(points)-2, len(points)-1]]
        proposals = [reduce_polyline(points, deviation) for deviation in (.5, .8, 1.1, 1.5, 2., 3., 5., 7.)]
        for threshold, cost in ((-.02, 2.), (-.25, 1.), (.25, 4.)):
            if perf_counter() >= deadline:
                break
            proposed = visibility(space, points, nominal, target, threshold, cost)
            if proposed is not None:
                proposals.append(proposed)
        fitted = []
        def score_route(polygon):
            if perf_counter() >= deadline or peak_working_set_bytes() > memory_limit:
                return None
            candidate = fit(space, polygon, nominal, target, used, rejections, feedback)
            if candidate is not None:
                candidate["profile"] = i
            return candidate

        for polygon in proposals:
            for repaired in repair(polygon, space.problem):
                route = score_route(repaired)
                if route is not None:
                    fitted.append(route)
        fitted.sort(key=score, reverse=True)
        distinct_seeds = {}
        for start in fitted:
            distinct_seeds.setdefault(len(start["wire_points_mm"]), start)
        polished = [polish(start, space.problem, score_route, score)
                    for start in list(distinct_seeds.values())[:3]]
        winners = {row["id"]: row for row in polished + fitted}
        routes.extend(sorted(winners.values(), key=score, reverse=True)[:3])

    def rank(row):
        solid = row["model_solid_slack_mm_sampled"]
        service = row["model_service_slack_mm_sampled"]
        return max(0., -min(solid, service)) + row["feedback_penalty_mm"], -score(row), row["axis_length_mm"]

    return sorted(routes, key=rank), paths, dict(rejections)


def native_batch(folder, native, index, specs, proofs):
    frozen = folder / f"queries-{index}.json"
    write_json(frozen, {"schema": "v4.m1-native-queries/1", "frame": "assembly_root", "length_unit": "mm",
                        "inputs_sha256": proofs.identity, "queries": specs})
    output = folder / f"native-{index}"
    digest = sha256(frozen)
    command = [str(native), "-X", "utf8", "-B", "-m", "electromechanical_engine.v4.m1.native",
               str(folder / "input"), str(frozen), digest, str(output)]
    start = perf_counter()
    peak = 0
    with (folder / f"native-{index}.log").open("xb") as log, subprocess.Popen(
            command, stdout=log, stderr=subprocess.STDOUT,
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}) as process:
        monitored = psutil.Process(process.pid)
        while process.poll() is None:
            try:
                peak = max(peak, monitored.memory_info().peak_wset)
            except psutil.NoSuchProcess:
                pass
            if peak > 4 * GIB or perf_counter() - start > NATIVE_SECONDS:
                process.kill()
                raise RuntimeError(f"Budget du lot OCCT {index} dépassé")
            try:
                process.wait(timeout=.25)
            except subprocess.TimeoutExpired:
                continue
        require(process.returncode == 0, output, f"processus OCCT terminé avec code {process.returncode}")
    receipt = output / "native-results.json"
    digest_receipt = sha256(receipt)
    report = proofs.add(frozen, digest, receipt, digest_receipt)
    require(report["peak_working_set_bytes"] <= 4 * GIB and report["elapsed_s"] <= NATIVE_SECONDS,
            output, "limites natives dépassées")
    return {"command": command, "freeze": reference(frozen), "receipt": reference(receipt),
            "seconds_wall": perf_counter() - start, "peak_working_set_bytes": max(peak, report["peak_working_set_bytes"]),
            "queries": len(specs), "resolved_measurements": sum("error" not in row for row in report["measurements"])}


def assess(space, route, proofs, queries, primary, floor):
    problem = space.problem
    scenarios = {}
    feedback = []
    for scenario in problem.scenarios:
        rows = []
        solid_req = scenario.obstacle_clearance_mm
        service_req = scenario.service_clearance_mm
        if scenario.id == "nominal" and primary == "maximize_min_service_clearance":
            service_req = max(floor, service_req)
        for i, p in enumerate(route["primitives"]):
            if p["kind"] == "terminal":
                terminal = space.terminal_query(p["port_id"], scenario.id)
                solid, services = terminal.solid_bounds_mm, terminal.service_bounds_mm
                proof = {"kind": "native_flat_terminal", "receipt_sha256": space.reconciliation.receipt_sha256,
                         "port_id": p["port_id"]}
            else:
                spec = queries[i]
                measurement = proofs.measurements.get(spec["id"])
                obs = measurement.observation if measurement else {}
                if "solid_lower_mm" not in obs:
                    rows.append({"state": "UNKNOWN", "query_id": spec["id"], "reason": obs.get("error", "not_measured")})
                    continue
                radius = problem.cable_radius_mm
                solid = (obs["solid_lower_mm"] - radius, obs["solid_upper_mm"] - radius)
                services = {key: (b["lower_mm"] - radius, b["upper_mm"] - radius)
                            for key, b in obs["service"][scenario.id].items()}
                proof = {"kind": "continuous_axis_capsule", "query_id": spec["id"],
                         "receipt_sha256": measurement.receipt_sha256, "query_sha256": measurement.query_sha256,
                         "solid_occurrence": obs["solid_occurrence"], "critical_mm": obs["critical_mm"]}
                if scenario.id == "nominal" and solid[1] < solid_req:
                    feedback.append(obs["critical_mm"])
            solid_state = interval(*solid, solid_req)
            service_state = {key: interval(*bounds, service_req) for key, bounds in services.items()}
            states = [solid_state, *service_state.values()]
            state = "BLOCKED" if "BLOCKED" in states else "FREE" if all(s == "FREE" for s in states) else "UNKNOWN"
            rows.append({"state": state, "obstacle_clearance_bounds_mm": solid, "solid_state": solid_state,
                         "service_clearance_bounds_mm": services, "service_states": service_state, "proof": proof})
        if primary == "minimize_axis_length" and route["axis_length_mm"] > floor:
            objective_met = False
        elif primary == "minimize_max_z" and route["max_z_mm"] > floor:
            objective_met = False
        else:
            objective_met = True
        complete = all("proof" in row for row in rows)
        scenarios[scenario.id] = {
            "state": "FREE" if objective_met and all(row["state"] == "FREE" for row in rows)
            else "BLOCKED" if not objective_met or any(row["state"] == "BLOCKED" for row in rows) else "UNKNOWN",
            "solid_required_mm": solid_req, "service_required_mm": service_req, "primitives": rows,
            "solid_lower_mm": min(row["obstacle_clearance_bounds_mm"][0] for row in rows) if complete else None,
            "service_lower_mm": {box.id: min(row["service_clearance_bounds_mm"][box.id][0] for row in rows)
                                 for box in problem.service_boxes} if complete else {},
        }
    return scenarios, feedback


def run(folder, native, skeletons_from=None):
    started = datetime.now(timezone.utc).isoformat()
    begun = perf_counter()
    problem, scene, recon, identity, primary, floor, baseline, host = load_run(folder)
    nominal = problem.scenario("nominal")
    proofs = Proofs(identity, problem, sha256(AUTHORITY))
    memory_limit = min(4 * GIB, psutil.virtual_memory().available // 2)
    target = max(nominal.service_clearance_mm, floor) if primary == "maximize_min_service_clearance" else nominal.service_clearance_mm
    initial_target = target
    sources = []
    if skeletons_from:
        old = read_json(skeletons_from / "protocol.json")
        require(old["inputs_sha256"] == identity and old["resolution_mm"] == RESOLUTION,
                skeletons_from, "identité des squelettes antérieurs différente")
        sources = [reference(skeletons_from / f"proposals-{i}.json") for i in range(1, CYCLES + 1)]
    protocol = {"schema": "v4.m1-protocol/1", "inputs_sha256": identity, "host": host,
                "initial_receipt_sha256": recon.receipt_sha256, "max_cycles": CYCLES,
                "solver_seconds_per_cycle": SOLVER_SECONDS, "solver_memory_bytes": memory_limit,
                "max_expansions_per_profile": MAX_EXPANSIONS, "native_seconds": NATIVE_SECONDS,
                "native_memory_bytes": 4 * GIB, "max_queries_per_lot": MAX_QUERIES, "resolution_mm": RESOLUTION,
                "profiles": PROFILES, "coefficient_per_cycle": .45, "initial_service_target_mm": target,
                "objective": primary, "objective_floor": floor, "public_baseline": baseline,
                "skeleton_sources": sources,
                "algorithm_files": [reference(Path(__file__).with_name(name)) for name in
                                    ("run.py", "search.py", "fillets.py", "proofs.py", "native.py", "refine.py")],
                "criteria": {"scope": "D.0, cas A, géométrie de niveau 1",
                             "complete": "C1, Rmin, domaine, auto-interférence, bornes natives continues et terminaux",
                             "optimization": "une passe supplémentaire à garde relevée de 0,5 mm si le budget le permet"}}
    write_json(folder / "protocol.json", protocol)
    feedback = []
    used = set()
    cycles = []
    best = None
    admissible = None
    first_skeleton = None
    lots = []
    stop = "cycle_budget"
    for cycle in range(CYCLES):
        cycle_start = perf_counter()
        deadline = cycle_start + SOLVER_SECONDS
        space = Geometry(problem, scene, reconciliation=proofs.reconcile(recon, problem.cable_radius_mm))
        arrays, stats = build_grid(space, RESOLUTION, nominal.id, center_causes=True)
        if cycle == 0:
            terminals = [space.terminal_query(p.id, nominal.id) for p in problem.ports]
            joins = [space.terminal_join_query(p.id, nominal.id, straight_mm=1.) for p in problem.ports]
            require(all(t.state == "FREE" for t in terminals) and all(j.state.name == "FREE" for j in joins),
                    folder, "terminaux ou amorces M0 bis non résolus")
            strict = {key: terminal_components(space, arrays, nominal.id, key) for key in ("state", "center_state")}
            write_json(folder / "strict-free.json", {"grid": stats, "connectivity": strict,
                                                     "terminals": [asdict(t) for t in terminals],
                                                     "joins": [asdict(j) for j in joins]})
            np.savez_compressed(folder / "grid.npz", **arrays)
        prior = read_json(check_ref(sources[cycle]))["paths"] if sources else None
        routes, paths, rejections = search_cycle(
            space, arrays, nominal, primary, target, feedback, used, cycle, deadline, memory_limit,
            prior_paths=prior)
        if first_skeleton is None:
            first_skeleton = next((p["skeleton_mm"] for p in paths if p["skeleton_mm"] is not None), None)
        summary = {"cycle": cycle + 1, "paths": paths, "fillet_rejections": rejections, "grid": stats,
                   "filleted_candidates": len(routes), "service_target_mm": target,
                   "feedback_points_in": len(feedback), "selected": []}
        specs = {}
        selected = []
        cache_hits = 0
        for route in routes:
            queries = {i: query(p, evaluate) for i, p in enumerate(route["primitives"]) if p["kind"] != "terminal"}
            new = {q["id"]: q for q in queries.values() if q["id"] not in proofs.measurements and q["id"] not in specs}
            if len(new) + len(specs) > MAX_QUERIES:
                continue
            # Couvrir plusieurs topologies du même cycle dans un seul démarrage OCCT.
            if len(selected) >= 4:
                break
            cache_hits += len(queries) - len(new)
            specs.update(new)
            route["model_nominal"] = model_results(space, route["primitives"], nominal)
            selected.append((route, queries))
        summary["cache_hits"] = cache_hits
        summary["solver_seconds_before_native"] = perf_counter() - cycle_start
        summary["solver_peak_working_set_bytes"] = peak_working_set_bytes()
        require(summary["solver_seconds_before_native"] <= SOLVER_SECONDS
                and summary["solver_peak_working_set_bytes"] <= memory_limit, folder, "budget solveur épuisé")
        write_json(folder / f"proposals-{cycle + 1}.json",
                   {**summary, "selected": [route for route, _ in selected]})
        if specs:
            try:
                lots.append(native_batch(folder, native, cycle + 1, list(specs.values()), proofs))
            except (OSError, RuntimeError, ValueError) as error:
                summary["native_error"] = str(error)
                stop = "native_incident"
        previous = admissible
        for route, queries in selected:
            results, refused = assess(space, route, proofs, queries, primary, floor)
            route["scenarios"] = results
            route["origin_cycle"] = cycle + 1
            feedback.extend(refused)
            summary["selected"].append(route)
            result = results[nominal.id]
            if result["state"] == "FREE":
                value = min(result["service_lower_mm"].values(), default=0.)
                rank = {"maximize_min_service_clearance": value, "minimize_axis_length": -route["axis_length_mm"],
                        "minimize_max_z": -route["max_z_mm"]}[primary]
                if admissible is None or rank > admissible[0]:
                    admissible = (rank, route)
            failures = sum(row["state"] == "BLOCKED" for row in result["primitives"])
            missing = sum(row["state"] == "UNKNOWN" for row in result["primitives"])
            partial_rank = (failures, missing, -route["model_solid_slack_mm_sampled"])
            if best is None or partial_rank < best[0]:
                best = (partial_rank, route)
        summary["seconds_wall"] = perf_counter() - cycle_start
        summary["ended_utc"] = datetime.now(timezone.utc).isoformat()
        summary["cache_size"] = len(proofs.measurements)
        summary["new_feedback_points"] = len(feedback) - summary["feedback_points_in"]
        cycles.append(summary)
        write_json(folder / f"cycle-{cycle + 1}.json", summary)
        if stop == "native_incident":
            break
        if not any(path["stop"] == "path" for path in paths):
            stop = "graph_budget" if any(path["stop"] == "budget" for path in paths) else "no_discrete_path"
            break
        if previous is not None:
            stop = "bounded_optimization"
            break
        if admissible is not None:
            if primary != "maximize_min_service_clearance" or cycle + 1 == CYCLES:
                stop = "complete"
                break
            target = admissible[0] + .5
    chosen = admissible or best
    route = chosen[1] if chosen else None
    status = ("CANDIDATE_M1" if admissible else "BLOCKED_M1" if stop == "native_incident" else
              "PARTIAL_M1" if chosen and chosen[0][0] == 0 else "INCONCLUSIVE_M1")
    write_json(folder / "route.json", {
        "schema": "v4.m1-route/1", "frame": "assembly_root", "length_unit": "mm",
        "matrix_convention": "row-major_4x4_column_vector", "inputs_sha256": identity, "status": status,
        "ports": [asdict(p) for p in problem.ports], "bend_radius_mm": problem.minimum_bend_radius_mm + 1e-9,
        "cable_diameter_mm": 2 * problem.cable_radius_mm, "scenario": nominal.id, "service_floor_mm": initial_target,
        "route": route, "exploratory_skeleton_mm": first_skeleton if route is None else None,
        "construction": "Intersections de droites pour Wire à congé constant. Contrôle du natif sauvegardé en M2.",
        "limits": ["Niveau 1 numérique", "Capsules conservatives hors terminaux à faces planes",
                   "Meilleure valeur mesurée dans le budget", "Longueur de coupe, matériau et geste physique inconnus"],
    })
    write_json(folder / "summary.json", {
        "status": status, "stop": stop, "started_utc": started, "elapsed_s": perf_counter() - begun,
        "solver_peak_working_set_bytes": peak_working_set_bytes(), "lots": lots, "cycles": len(cycles),
        "distinct_polygons": len(used), "selected": sum(len(c["selected"]) for c in cycles),
        "expansions": sum(p["expansions"] for c in cycles for p in c["paths"] if not p.get("reused_skeleton")),
        "reused_expansions": sum(p["expansions"] for c in cycles for p in c["paths"] if p.get("reused_skeleton")),
        "cache_hits": sum(c["cache_hits"] for c in cycles), "unique_queries": len(proofs.measurements),
        "cache_native_unknown": sum("error" in m.observation for m in proofs.measurements.values()),
        "run_command": f"python -m electromechanical_engine.v4.m1.run {folder} --native {native}",
    })
    print(status, stop, folder, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--native", type=Path, default=Path(read_json(ENVIRONMENT)["native"]["executable"]))
    parser.add_argument("--skeletons-from", type=Path, help="Reprendre les squelettes calculés par une exécution M1")
    args = parser.parse_args()
    folder = args.output.absolute()
    require(folder.resolve() == folder and folder.is_relative_to(ROOT) and folder != ROOT and not folder.exists(),
            folder, "nouveau répertoire M1 attendu")
    require(args.native.is_file(), args.native, "interpréteur FreeCAD manquant")
    source = args.skeletons_from.resolve(strict=True) if args.skeletons_from else None
    require(source is None or source.is_relative_to(ROOT), source, "source de squelettes hors du périmètre M1")
    run(folder, args.native.absolute(), source)


if __name__ == "__main__":
    main()
