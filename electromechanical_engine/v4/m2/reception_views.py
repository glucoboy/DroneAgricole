"""Vues comparables de la réception R1 bis depuis les BRep rouverts."""

import argparse
import os
from pathlib import Path
from time import perf_counter

from ..m0.inputs import load_problem, read_json, require, sha256
from ..m1 import authority, contracts
from . import inputs
from .reception import CLOSURE, COVERAGE, NATIVE, local


MODULE = "electromechanical_engine.v4.m2.reception_views"


def command_for(interpreter, *arguments):
    return [str(interpreter.resolve(strict=True)), "-X", "utf8", "-B", "-m", MODULE, *map(str, arguments)]


def export_meshes(output, raw, problem, report, shapes, cable, wire, matrix):
    import numpy as np

    from . import curves, native, views

    target = problem.target
    prefix = native.reference.ENTRY + "#Ensemble/"
    groups = {}
    for occurrence, shape in shapes.items():
        if occurrence != target:
            branch = occurrence.removeprefix(prefix).split("/", 1)[0] if occurrence.startswith(prefix) else "hors-Ensemble"
            groups.setdefault(branch, []).append(shape)
    require(len(set(groups) - {"hors-Ensemble"}) == 7, output, "couverture du rendu global différente")
    layers = {}
    for branch, siblings in sorted(groups.items()):
        views.store_layer(layers, branch, siblings, 0.8)
    views.store_layer(layers, "cable", [shapes[target]], 0.025)
    critical = report["obstacles"]["critical_occurrence"]
    if critical:
        views.store_layer(layers, "critical", [shapes[critical]], 0.04)
    for index, box in enumerate(raw["forbidden_volumes"]["value"]):
        proxy = native.p0.service_volume(box, problem.scenario("nominal").service_travel_mm)
        views.store_layer(layers, f"service{index}", [proxy], 0.10)
    for index, port in enumerate(problem.ports):
        center = native.native.vector(port.position_mm)
        views.store_layer(layers, f"port{index}", [native.native.Part.makeSphere(0.65, center)], 0.06)
    world = curves.world_wire(cable, wire, matrix)
    require(len(world.Wires) == 1, output, "axe natif unique attendu")
    layers["axis"] = np.asarray([native.native.coordinates(point) for point in
                                  world.Wires[0].discretize(Deflection=0.005)])
    archive = output.with_suffix(".npz")
    with archive.open("xb") as stream:
        np.savez_compressed(stream, **layers)
    return {"archive": authority.reference(archive),
            "global_groups": {key: len(rows) for key, rows in sorted(groups.items())}}


def observe(args):
    from . import measure, native

    output = local(args.output, exists=False)
    contract_path = args.problem.resolve(strict=True)
    raw = read_json(contract_path, args.problem_sha256)
    problem = load_problem(contract_path)
    contracts.capabilities(raw)
    require(not output.exists() and args.closure.resolve(strict=True) == CLOSURE
            and sha256(CLOSURE) == args.closure_sha256 == raw["scene"]["closure"]["sha256"],
            output, "sortie existante ou identité de fermeture différente")
    ref = native.reference
    source, closure, original = ref.sealed_source()
    require(raw["scene"]["entry"] == ref.ENTRY and problem.root_sha256 == original[ref.ENTRY]
            and len(original) == COVERAGE["files"], output, "identité de scène différente")
    root = args.root.resolve(strict=True)
    require(root.is_relative_to(authority.RUNTIME) or root == ref.SEALED,
            root, "fermeture d'évaluation attendue")
    before = native.protected_hashes(original)
    target_file = raw["cable"]["definition"].split("#", 1)[0]
    expected = dict(original)
    if args.target_sha256:
        expected[target_file] = args.target_sha256
    require(ref.closure_hashes(root, expected) == expected, root, "empreintes de la fermeture différentes")
    started = perf_counter()
    try:
        _, opened, links, records, shapes, objects = ref.open_assembly(root, source, closure, expected)
        require([len(rows) for rows in (opened, links, records, shapes)] ==
                [COVERAGE[key] for key in ("documents", "xlinks", "occurrences", "visible_solids")],
                root, "périmètre D.0 différent")
        limits = inputs.tolerances(raw, problem)
        report, cable, wire, matrix = measure.observe(raw, problem, limits, opened, links, records, shapes, objects)
        require(len(report["inventory"]) == len(records), root, "inventaire incomplet")
        report["monotone_service"] = measure.verify_service_monotonicity(
            report["scenarios"], limits["distance_mm"], limits["intersection_mm3"])
        report["export"] = export_meshes(output, raw, problem, report, shapes, cable, wire, matrix)
    finally:
        ref.close_all()
    require(native.protected_hashes(original) == before and ref.closure_hashes(root, expected) == expected,
            root, "sources ou copie altérées")
    peak = native.peak_working_set()
    elapsed = perf_counter() - started
    require(peak <= inputs.NATIVE_BYTES and elapsed <= inputs.NATIVE_SECONDS, output, "budget natif dépassé")
    report.update(finalized=True, pid=os.getpid(), elapsed_s=elapsed, peak_working_set_bytes=peak,
                  root_sha256=problem.root_sha256, problem_sha256=args.problem_sha256,
                  closure_sha256=args.closure_sha256, candidate_folder=str(root), file_sha256=expected[target_file],
                  source_files_verified=len(expected), sources_unchanged=True)
    inputs.write_json(output, report)
    print(sha256(output), flush=True)


def supervise_observe(args):
    from .run import bounded

    output = local(args.output, exists=False)
    output.parent.mkdir(parents=True, exist_ok=True)
    command = command_for(args.native, "observe", output, "--problem", args.problem.resolve(strict=True),
                          args.problem_sha256, "--closure", args.closure.resolve(strict=True), args.closure_sha256,
                          "--root", args.root.resolve(strict=True), "--worker")
    if args.target_sha256:
        command.extend(["--target-sha256", args.target_sha256])
    receipt = bounded(command, output.with_suffix(".log"))
    require(not receipt["exit_code"] and output.is_file(), output, "observation native non finalisée")
    report = read_json(output)
    require(report["finalized"] and report["pid"] == receipt["pid"], output, "reçu d'observation incompatible")


def render(args):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    import vtk

    from . import views
    from ..p0_b.native_roundtrip import peak_working_set

    started = perf_counter()
    out = local(args.output, exists=False)
    raw = read_json(args.problem.resolve(strict=True), args.problem_sha256)
    receipt_paths = {}
    datasets = {}
    records = {}
    colors = {"baseline": views.OLD, "witness": "#167864", "candidate": views.NEW}
    labels = {"baseline": "Baseline", "witness": "Témoin réservé", "candidate": "Candidat R1 bis"}
    for role, filename, digest in args.observation:
        path = local(Path(filename))
        require(role in colors and role not in records, path, "rôle de vue ambigu")
        observed = read_json(path, digest)
        require(observed["finalized"] and observed["problem_sha256"] == args.problem_sha256
                and observed["root_sha256"] == raw["scene"]["root_sha256"]
                and observed["occurrence"] == raw["cable"]["occurrence"],
                path, "observation native hors contrat")
        archive = authority.check_ref(observed["export"]["archive"])
        with np.load(archive, allow_pickle=False) as arrays:
            datasets[role] = dict(arrays)
        records[role] = observed
        receipt_paths[role] = authority.reference(path)
    require("baseline" in records and "witness" in records, out, "baseline et témoin requis")
    groups = records["baseline"]["export"]["global_groups"]
    require(all(report["export"]["global_groups"] == groups for report in records.values()),
            out, "occurrences de vue différentes")
    chosen = "candidate" if "candidate" in records else "witness"
    context = datasets[chosen]
    volume_count = len(raw["forbidden_volumes"]["value"])
    services = [f"service{i}" for i in range(volume_count)]
    local_keys = [*services, "port0", "port1"]
    common = np.vstack([*(datasets["baseline"][key + "_vertices"] for key in groups),
                        *(data["cable_vertices"] for data in datasets.values())])
    focus = np.vstack([*(context[key + "_vertices"] for key in local_keys),
                       *(data["cable_vertices"] for data in datasets.values())])
    bounds = np.asarray([focus.min(axis=0) - 5, focus.max(axis=0) + 5])
    if "critical_triangles" in context:
        try:
            context["critical_vertices"], context["critical_triangles"] = views.clipped_surface(
                context["critical_vertices"], context["critical_triangles"], bounds)
        except ValueError as error:
            require(str(error) == "Obstacle critique absent du cadrage local", out, str(error))
            del context["critical_triangles"]
    global_layers = [(branch, views.GLOBAL_COLORS[i % len(views.GLOBAL_COLORS)], 0.52)
                     for i, branch in enumerate(groups)]
    local_layers = [(key, views.SERVICES[i % len(views.SERVICES)], 0.33)
                    for i, key in enumerate(services)]
    local_layers.extend((key, views.PORT, 1) for key in ("port0", "port1"))
    if "critical_triangles" in context:
        local_layers.insert(0, ("critical", views.CRITICAL, 0.18))
    out.mkdir(parents=True)
    images = {}
    for role, data in datasets.items():
        cable = [("cable", colors[role], 1)]
        header = f"{raw['cable']['id']} · {labels[role]}"
        images[role + "-global"] = views.render_surface(
            {**data, "drone_vertices": common}, [*global_layers, *cable], ["drone"], out / f"{role}-global.png",
            header, "Cartographe D.0 · Assemblage complet · BRep rouverts", 100)
        local_data = {**context, "focus_vertices": focus,
                 "cable_vertices": data["cable_vertices"], "cable_triangles": data["cable_triangles"]}
        images[role + "-local"] = views.render_surface(
            local_data, [*local_layers, *cable], ["focus"], out / f"{role}-local.png", header,
            "Ports, obstacle critique et gabarits applicables · BRep rouverts", 10)
    for view in ("global", "local"):
        keys = ("camera_focal_mm", "camera_axes_columns", "pixels_per_mm")
        require(all(images[f"{role}-{view}"][key] == images[f"baseline-{view}"][key]
                    for role in datasets for key in keys), out, "caméras de comparaison différentes")
    fig, panels = plt.subplots(1, 3, figsize=(14, 5), layout="constrained", facecolor="#f8fafd")
    axes = "XYZ"
    for panel, (first, second) in zip(panels, ((0, 1), (0, 2), (1, 2)), strict=True):
        for role, data in datasets.items():
            panel.plot(*data["axis"][:, (first, second)].T, color=colors[role], lw=2, label=labels[role])
        for port in raw["cable"]["ports"]:
            pos = port["position_mm"]["value"]
            panel.scatter(pos[first], pos[second], color=views.PORT, marker="o", zorder=5)
        panel.set(xlim=bounds[:, first], ylim=bounds[:, second], xlabel=f"{axes[first]} (mm)",
                  ylabel=f"{axes[second]} (mm)", title=f"Projection {axes[first]}{axes[second]}", aspect="equal")
        panel.grid(alpha=0.2)
    handles, legends = panels[0].get_legend_handles_labels()
    fig.legend(handles, legends, loc="outside lower center", ncols=len(datasets), frameon=False)
    fig.suptitle(f"{raw['cable']['id']} · Superposition des axes rouverts dans D.0")
    graphic = out / "projection-superposition.png"
    with graphic.open("xb") as stream:
        fig.savefig(stream, format="png", dpi=145)
    plt.close(fig)
    images["projection-superposition"] = views.verify_image(graphic)
    inputs.write_json(out / "render-evidence.json", {
        "finalized": True, "pid": os.getpid(), "elapsed_s": perf_counter() - started,
        "peak_working_set_bytes": peak_working_set(), "backend": "VTK hors écran, Matplotlib",
        "vtk": vtk.vtkVersion.GetVTKVersion(), "observations": receipt_paths,
        "critical_occurrence": records[chosen]["obstacles"]["critical_occurrence"],
        "critical_occurrence_in_local_view": "critical_triangles" in context,
        "focus_bounds_mm": bounds.tolist(),
        "images": {name: {**report, **authority.reference(out / f"{name}.png")} for name, report in images.items()},
    })


def supervise_render(args):
    from .run import bounded

    out = local(args.output, exists=False)
    out.parent.mkdir(parents=True, exist_ok=True)
    command = command_for(args.native, "render", out, "--problem", args.problem.resolve(strict=True),
                          args.problem_sha256, "--worker")
    for role, path, digest in args.observation:
        command.extend(["--observation", role, path, digest])
    process = bounded(command, out.with_suffix(".log"))
    evidence = out / "render-evidence.json"
    require(not process["exit_code"] and evidence.is_file(), out, "rendu non finalisé")
    receipt = read_json(evidence)
    require(receipt["finalized"] and receipt["pid"] == process["pid"], out, "reçu de rendu incompatible")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    observed = sub.add_parser("observe")
    observed.add_argument("output", type=Path)
    observed.add_argument("--closure", nargs=2, required=True, metavar=("PATH", "SHA256"))
    observed.add_argument("--root", type=Path, required=True)
    observed.add_argument("--target-sha256")
    render_parser = sub.add_parser("render")
    render_parser.add_argument("output", type=Path)
    render_parser.add_argument("--observation", nargs=3, action="append", required=True,
                               metavar=("ROLE", "PATH", "SHA256"))
    for child in (observed, render_parser):
        child.add_argument("--problem", nargs=2, required=True, metavar=("PATH", "SHA256"))
        child.add_argument("--native", type=Path, default=NATIVE)
        child.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    args.problem, args.problem_sha256 = Path(args.problem[0]), args.problem[1]
    if args.worker:
        require(os.environ.get("QT_QPA_PLATFORM") == "offscreen", args.output, "processus natif offscreen attendu")
    if args.command == "observe":
        args.closure, args.closure_sha256 = Path(args.closure[0]), args.closure[1]
        (observe if args.worker else supervise_observe)(args)
    else:
        (render if args.worker else supervise_render)(args)


if __name__ == "__main__":
    main()
