"""Exporte et rend les BRep de deux fermetures M2 en lecture seule."""

import argparse
import os
from pathlib import Path
from time import perf_counter

import numpy as np

from ..m0.inputs import read_json
from ..m1.fillets import evaluate
from ..p0_b.views import (GLOBAL_COLORS, PROJECT, mesh, render_surface, sha256,
                          verify_image, write)
from .inputs import NATIVE_BYTES, PLAN_SHA


OLD = "#ba552f"
NEW = "#215bd0"
PLAN = "#f6b73c"
CRITICAL = "#526176"
SERVICES = ("#118679", "#954ba4")
PORT = "#25354b"


def store_layer(arrays, key, items, deflection_mm):
    vertices, triangles = [], []
    offset = 0
    for shape in items:
        points, cells = mesh(shape, deflection_mm)
        if not np.isfinite(points).all() or cells.min() < 0 or cells.max() >= len(points):
            raise ValueError(f"Maillage BRep invalide pour la couche {key}")
        vertices.append(points)
        triangles.append(cells + offset)
        offset += len(points)
    arrays[key + "_vertices"] = np.concatenate(vertices)
    arrays[key + "_triangles"] = np.concatenate(triangles)


def export(run, phase, closure_root, problem_path, build_path, presentation_path, reopen_path):
    from ..p0_b.native_roundtrip import peak_working_set
    from ..p0_c_bis import native as protocol

    started = perf_counter()
    problem = read_json(problem_path)
    target = problem["cable"]["occurrence"]
    file = problem["cable"]["definition"].split("#", 1)[0]
    reference = protocol.reference
    receipt, closure, hashes = reference.sealed_source()
    if problem["scene"]["entry"] != reference.ENTRY or problem["scene"]["root_sha256"] != hashes[reference.ENTRY]:
        raise ValueError("La scène du contrat diffère de D.0")
    expected = hashes
    critical = None
    read_only_reference = phase == "baseline" and closure_root == reference.SEALED.resolve(strict=True)
    if not (closure_root.is_relative_to(run) or read_only_reference):
        raise ValueError("La fermeture doit appartenir à la copie M2 ou à la référence D.0 scellée")
    if phase == "candidate":
        build = read_json(build_path)
        presentation = read_json(presentation_path)
        reopen = read_json(reopen_path)
        expected = presentation["files_sha256"]
        if (expected.keys() != hashes.keys() or {name for name in hashes if hashes[name] != expected[name]} != {file}
                or not (build["finalized"] and presentation["finalized"] and reopen["finalized"])
                or presentation["construction_receipt_sha256"] != sha256(build_path)
                or not presentation["initial_members_unchanged"] or expected[file] != presentation["sha256"]
                or expected[file] != reopen["freshness"]["saved_cable_sha256"]
                or closure_root != run / reopen["candidate_folder"]
                or os.getpid() in (build["pid"], reopen["pid"])):
            raise ValueError("Reçus incomplets ou fermeture candidate hors périmètre")
        critical = reopen["obstacles"]["critical_occurrence"]
    if reference.closure_hashes(closure_root, expected) != expected:
        raise ValueError("Fermeture de la vue différente des empreintes attendues")

    result = {}
    try:
        _, opened, links, records, shapes, objects = reference.open_assembly(closure_root, receipt, closure, expected)
        _, _, cable, wire, matrix = protocol.cable_objects(problem, opened, records, objects)
        groups = {}
        prefix = reference.ENTRY + "#Ensemble/"
        for occurrence, shape in shapes.items():
            if occurrence == target:
                continue
            branch = (occurrence.removeprefix(prefix).split("/", 1)[0]
                      if occurrence.startswith(prefix) else "hors-Ensemble")
            groups.setdefault(branch, []).append(shape)
        if len(set(groups) - {"hors-Ensemble"}) != 7 or len(shapes) != 565:
            raise ValueError("Périmètre global des solides visibles divergent")
        for branch, siblings in sorted(groups.items()):
            store_layer(result, branch, siblings, 0.8)
            if peak_working_set() > NATIVE_BYTES:
                raise RuntimeError("Budget mémoire de l’export natif dépassé")
        store_layer(result, "cable", [shapes[target]], 0.025)
        effective = protocol.native.builder.effective_wire(cable)
        world = effective.transformShape(matrix.multiply(wire.Placement.inverse().toMatrix()), True, False)
        if len(world.Wires) != 1:
            raise ValueError("Axe WireFlex effectif absent de la fermeture rouverte")
        result["axis"] = np.array([protocol.native.coordinates(p)
                                  for p in world.Wires[0].discretize(Deflection=0.005)])
        occurrence_sha = records[target]["shape_sha256"]
        if critical is not None:
            if occurrence_sha != reopen["inventory"][target]["brep_sha256"]:
                raise ValueError("Le BRep tessellé diffère du BRep du reçu de réouverture")
            store_layer(result, "critical", [shapes[critical]], 0.04)
            nominal = next(row for row in problem["scenarios"] if row["id"] == "nominal")
            travel = nominal["service_travel_mm"]["value"]
            for index, box in enumerate(problem["forbidden_volumes"]["value"]):
                store_layer(result, f"service{index}", [protocol.service_volume(box, travel)], 0.1)
            for index, port in enumerate(problem["cable"]["ports"]):
                center = protocol.native.vector(port["position_mm"]["value"])
                marker = protocol.native.Part.makeSphere(0.65, center)
                store_layer(result, f"port{index}", [marker], 0.06)
    finally:
        reference.close_all()

    if reference.closure_hashes(closure_root, expected) != expected:
        raise ValueError("La lecture des BRep a modifié la fermeture")
    out = run / "views"
    out.mkdir(exist_ok=True)
    archive = out / f"{phase}-meshes.npz"
    with archive.open("xb") as stream:
        np.savez_compressed(stream, **result)
    write(out / f"{phase}-export.json", {
        "pid": os.getpid(), "seconds": perf_counter() - started, "peak_working_set_bytes": peak_working_set(),
        "phase": phase, "entry": str(closure_root / reference.ENTRY), "target": target,
        "documents": len(opened), "xlinks": len(links), "occurrences": len(records), "visible_solids": len(shapes),
        "solid_brep_sha256": occurrence_sha, "cable_file_sha256": expected[file], "closure_intact": True,
        "global_groups": {branch: len(siblings) for branch, siblings in sorted(groups.items())},
        "axis_length_mm": world.Length, "critical_occurrence": critical, "problem_sha256": sha256(problem_path),
        "build_sha256": sha256(build_path) if phase == "candidate" else None,
        "presentation_sha256": sha256(presentation_path) if phase == "candidate" else None,
        "reopen_sha256": sha256(reopen_path) if phase == "candidate" else None,
        "archive": {"file": archive.name, "sha256": sha256(archive)},
    })


def read_export(out, name, problem_path):
    receipt = read_json(out / f"{name}-export.json")
    archive = out / f"{name}-meshes.npz"
    if (receipt["phase"] != name or not receipt["closure_intact"] or receipt["visible_solids"] != 565
            or receipt["archive"]["file"] != archive.name
            or receipt["problem_sha256"] != sha256(problem_path) or sha256(archive) != receipt["archive"]["sha256"]):
        raise ValueError("Reçu ou archive d’export différent")
    with np.load(archive, allow_pickle=False) as arrays:
        return receipt, dict(arrays)


def clipped_surface(vertices, triangles, bounds):
    import vtk
    from vtk.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray, vtk_to_numpy

    points = vtk.vtkPoints()
    points.SetData(numpy_to_vtk(vertices, deep=True))
    cells = vtk.vtkCellArray()
    offsets = np.arange(0, 3 * (len(triangles) + 1), 3, dtype=np.int64)
    cells.SetData(numpy_to_vtkIdTypeArray(offsets, deep=True),
                  numpy_to_vtkIdTypeArray(triangles.ravel().astype(np.int64), deep=True))
    surface = vtk.vtkPolyData()
    surface.SetPoints(points)
    surface.SetPolys(cells)
    # Six plans successifs conservent aussi les longues faces qui traversent la boîte.
    for axis, unit in enumerate(np.eye(3)):
        for side, sign in ((0, 1), (1, -1)):
            plane = vtk.vtkPlane()
            plane.SetOrigin(*(bounds[side, axis] * unit))
            plane.SetNormal(*(sign * unit))
            clip = vtk.vtkClipPolyData()
            clip.SetInputData(surface)
            clip.SetClipFunction(plane)
            clip.Update()
            surface = clip.GetOutput()
    if not surface.GetNumberOfPolys():
        raise ValueError("Obstacle critique absent du cadrage local")
    triangulate = vtk.vtkTriangleFilter()
    triangulate.SetInputData(surface)
    triangulate.Update()
    result = triangulate.GetOutput()
    return (vtk_to_numpy(result.GetPoints().GetData()).copy(),
            vtk_to_numpy(result.GetPolys().GetConnectivityArray()).reshape(-1, 3).copy())


def project(out, before, after, plan, problem, context, bounds, critical_points):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.collections import PolyCollection
    from matplotlib.patches import Rectangle

    samples = np.vstack([evaluate(p, np.linspace(0, 1, max(2, int(np.ceil(p["length_mm"] / 0.10)) + 1)))
                         for p in plan["route"]["primitives"]])
    ports = problem["cable"]["ports"]
    fig, panels = plt.subplots(1, 2, figsize=(13.5, 6.5), layout="constrained", facecolor="#f8fafd")
    for axis, second in zip(panels, (1, 2), strict=True):
        dims = [0, second]
        facets = context["critical_vertices"][context["critical_triangles"]][..., dims]
        axis.add_collection(PolyCollection(facets, facecolors=CRITICAL, edgecolors="none", alpha=.14,
                                          label="Obstacle critique", zorder=1, rasterized=True))
        boxes = problem["forbidden_volumes"]["value"]
        for i, (color, box) in enumerate(zip(SERVICES, boxes, strict=True)):
            vertices = context[f"service{i}_vertices"][:, dims]
            extent = np.ptp(vertices, axis=0)
            axis.add_patch(Rectangle(vertices.min(axis=0), *extent, facecolor=color, alpha=.13, zorder=2))
            axis.add_patch(Rectangle(vertices.min(axis=0), *extent, fill=False, edgecolor=color,
                                     linestyle="--" if i else "-", linewidth=1.6, label=box["id"], zorder=3))
        axis.plot(*before["axis"][:, dims].T, color=OLD, linewidth=2.2, label="Axe baseline", zorder=4)
        axis.plot(*after["axis"][:, dims].T, color=NEW, linewidth=3.0, label="Axe FreeCAD rouvert", zorder=5)
        axis.plot(*samples[:, dims].T, color=PLAN, linewidth=1.4, linestyle="--", label="Axe calculé M1", zorder=6)
        axis.plot(*critical_points[:, dims].T, color=PORT, linewidth=1.0, marker="o", markersize=3,
                  label="Paire critique OCCT projetée", zorder=7)
        for port in ports:
            position = np.array(port["position_mm"]["value"])[dims]
            direction = np.array(port["outward_axis"]["value"])[dims]
            axis.scatter(*position, color=PORT, edgecolor="white", linewidth=.8, s=36, zorder=7)
            if np.linalg.norm(direction) > 1e-12:
                axis.quiver(*position, *(3 * direction), angles="xy", scale_units="xy", scale=1, color=PORT, zorder=7)
            axis.annotate(port["id"], position, xytext=(6, 6), textcoords="offset points", color=PORT, zorder=8)
        axis.set(xlim=bounds[:, 0], ylim=bounds[:, second], xlabel="X (mm)", ylabel=f"{'XYZ'[second]} (mm)",
                 title=f"Projection X{'XYZ'[second]}", aspect="equal")
        axis.grid(alpha=.21, zorder=0)
    handles, labels = panels[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="outside lower center", ncols=3, frameon=False)
    fig.suptitle("F35 et CAN1 · Superposition des axes dans le repère du cartographe D.0", fontweight="bold")
    path = out / "projection-superposition.png"
    with path.open("xb") as stream:
        fig.savefig(stream, format="png", dpi=145)
    plt.close(fig)
    return {**verify_image(path), "view": ["XY", "XZ"], "axis_units": "mm", "bounds_mm": bounds.tolist()}


def render(run, problem_path, plan_path, reopen_path):
    from PIL import __version__ as pillow_version
    import matplotlib
    import vtk

    started = perf_counter()
    out = run / "views"
    problem, plan = read_json(problem_path), read_json(plan_path, PLAN_SHA)
    before_receipt, before = read_export(out, "baseline", problem_path)
    after_receipt, after = read_export(out, "candidate", problem_path)
    groups = list(before_receipt["global_groups"])
    baseline_path = run / "baseline.json"
    baseline, reopen = read_json(baseline_path), read_json(reopen_path)
    target = problem["cable"]["occurrence"]
    if (after_receipt["global_groups"] != before_receipt["global_groups"]
            or after_receipt["reopen_sha256"] != sha256(reopen_path)
            or plan["inputs_sha256"]["problem"] != sha256(problem_path)
            or before_receipt["solid_brep_sha256"] != baseline["inventory"][target]["brep_sha256"]
            or abs(before_receipt["axis_length_mm"] - baseline["axis"]["length_mm"]) > 1e-8
            or abs(after_receipt["axis_length_mm"] - reopen["axis"]["length_mm"]) > 1e-8):
        raise ValueError("La scène rouverte ou le plan ne correspondent pas aux preuves d’export")
    common = np.concatenate([before[key + "_vertices"] for key in [*groups, "cable"]] + [after["cable_vertices"]])
    service_labels = [row["id"] for row in problem["forbidden_volumes"]["value"]]
    nominal = next(row for row in problem["scenarios"] if row["id"] == "nominal")
    travel = nominal["service_travel_mm"]["value"]
    local_keys = [*(f"service{i}" for i in range(len(service_labels))), "port0", "port1"]
    local_fit = np.vstack([before["cable_vertices"], after["cable_vertices"],
                           *(after[key + "_vertices"] for key in local_keys)])
    bounds = np.array((local_fit.min(axis=0) - 5, local_fit.max(axis=0) + 5))
    context = {key + part: after[key + part] for key in local_keys for part in ("_vertices", "_triangles")}
    context["critical_vertices"], context["critical_triangles"] = clipped_surface(
        after["critical_vertices"], after["critical_triangles"], bounds)
    obstacle = after_receipt["critical_occurrence"].split("#Ensemble/", 1)[-1]
    obstacle_label = "/".join(obstacle.split("/")[-2:])
    ports = " / ".join(row["id"] for row in problem["cable"]["ports"])
    images = []
    for phase, data, color, label in (("baseline", before, OLD, "Avant · F35 d’origine"),
                                      ("candidate", after, NEW, "Après · F35 calculé par M1")):
        global_layers = [(branch, GLOBAL_COLORS[i % len(GLOBAL_COLORS)], .52) for i, branch in enumerate(groups)]
        images.append(render_surface({**data, "drone_vertices": common}, [*global_layers, ("cable", color, 1)],
                                     ["drone"], out / f"{phase}-global.png", f"Cartographe D.0 · {label}",
                                     "Assemblage complet · F35 surligné · BRep rouverts", 100))
        service_layers = [(f"service{i}", hue, .33) for i, hue in enumerate(SERVICES[:len(service_labels)])]
        local_layers = [("critical", CRITICAL, .18), *service_layers,
                        ("cable", color, 1), ("port0", PORT, 1), ("port1", PORT, 1)]
        caption = (f"{ports} · Course {travel:g} mm · {service_labels[0]} (vert), "
                   f"{service_labels[1]} (violet) · {obstacle_label} (gris)")
        local = {**context, "cable_vertices": data["cable_vertices"], "cable_triangles": data["cable_triangles"],
                 "focus_vertices": local_fit}
        images.append(render_surface(local, local_layers, ["focus"], out / f"{phase}-local.png",
                                     f"CAN1 · {label}", caption, 10))
    camera = ("camera_focal_mm", "camera_axes_columns", "pixels_per_mm", "layers")
    if any(images[a][k] != images[b][k] for a, b in ((0, 2), (1, 3)) for k in camera):
        raise ValueError("Caméras avant et après différentes")
    critical_points = np.asarray(reopen["obstacles"]["critical_points_mm"])
    images.append(project(out, before, after, plan, problem, context, bounds, critical_points))
    write(out / "render-evidence.json", {
        "pid": os.getpid(), "seconds": perf_counter() - started,
        "backend": "VTK hors écran, projections Matplotlib", "versions": {"VTK": vtk.vtkVersion.GetVTKVersion(),
            "Matplotlib": matplotlib.__version__, "Pillow": pillow_version, "NumPy": np.__version__},
        "plan_sha256": sha256(plan_path), "baseline_sha256": sha256(baseline_path), "reopen_sha256": sha256(reopen_path),
        "export_sha256": {phase: sha256(out / f"{phase}-export.json") for phase in ("baseline", "candidate")},
        "global_visible_solids_per_phase": 565, "critical_occurrence": after_receipt["critical_occurrence"],
        "critical_path_in_view": obstacle, "cropping_mm": bounds.tolist(), "images": images,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    mesh_command = subcommands.add_parser("export")
    mesh_command.add_argument("run", type=Path)
    mesh_command.add_argument("phase", choices=("baseline", "candidate"))
    mesh_command.add_argument("closure", type=Path)
    mesh_command.add_argument("--build-receipt", type=Path)
    mesh_command.add_argument("--presentation-receipt", type=Path)
    render_command = subcommands.add_parser("render")
    render_command.add_argument("run", type=Path)
    render_command.add_argument("--plan", type=Path)
    for command in (mesh_command, render_command):
        command.add_argument("--problem", type=Path)
        command.add_argument("--reopen-receipt", type=Path)
    args = parser.parse_args()
    run = args.run.resolve(strict=True)
    if not run.is_relative_to(PROJECT / ".runtime/v4/m2"):
        raise ValueError("Les preuves visuelles doivent rester dans .runtime/v4/m2")
    problem_path = args.problem or run / "input/case-a.json"
    reopen_path = args.reopen_receipt or run / "reopen.json"
    if args.command == "export":
        export(run, args.phase, args.closure.resolve(strict=True), problem_path,
               args.build_receipt or run / "build.json", args.presentation_receipt or run / "presentation.json",
               reopen_path)
    else:
        render(run, problem_path, args.plan or run / "input/route.json", reopen_path)


if __name__ == "__main__":
    main()
