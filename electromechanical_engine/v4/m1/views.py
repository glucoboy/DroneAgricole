"""Vues du trajet calculé et coupes des triangles du cartographe dans le repère monde."""

import argparse
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection
from matplotlib.lines import Line2D
from matplotlib.patches import Patch, Rectangle
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
import numpy as np

from ..m0.inputs import load_problem, load_scene, read_json
from .fillets import evaluate


COLORS = {"FREE": "#087a52", "UNKNOWN": "#b67713", "BLOCKED": "#be2937"}
SERVICE = "#7752b8"
CONTEXT = "#647b94"
CRITICAL = "#3e5064"
FACES = ((0, 1, 3, 2), (4, 5, 7, 6), (0, 1, 5, 4), (2, 3, 7, 6), (0, 2, 6, 4), (1, 3, 7, 5))


def points_box(bounds):
    a, b = bounds
    return np.array([[x, y, z] for x in (a[0], b[0]) for y in (a[1], b[1]) for z in (a[2], b[2])])


def layers(plan):
    route = plan["route"]
    if route is None:
        skeleton = plan["exploratory_skeleton_mm"]
        return [] if skeleton is None else [(np.array(skeleton), "UNKNOWN", "skeleton")]
    results = route["scenarios"][plan["scenario"]]["primitives"]
    return [(evaluate(p, np.linspace(0, 1, max(2, int(np.ceil(p["length_mm"] / .2)) + 1))), r["state"], p["kind"])
            for p, r in zip(route["primitives"], results, strict=True)]


def mesh_context(scene, bounds, critical):
    meshes = []
    for mesh in scene.meshes:
        triangles = mesh.vertices[mesh.triangles]
        keep = np.all(triangles.min(axis=1) <= bounds[1], axis=1) & np.all(triangles.max(axis=1) >= bounds[0], axis=1)
        if keep.any():
            meshes.append((mesh.id, triangles[keep], mesh.occurrence in critical))
    return meshes


def segment_plane(a, b, normal, level):
    displacement = b[..., normal] - a[..., normal]
    with np.errstate(divide="ignore", invalid="ignore"):
        fraction = (level - a[..., normal]) / displacement
    hit = (displacement != 0) & (fraction >= 0) & (fraction <= 1)
    return a[hit] + fraction[hit, None] * (b[hit] - a[hit])


def cut_triangles(triangles, normal, level, coords):
    # Le léger décalage d'une coupe sur un sommet évite les arêtes coplanaires
    # ambiguës. Deux intersections donnent le segment dans le plan.
    z = triangles[..., normal]
    candidates = triangles[(z.min(axis=1) < level) & (z.max(axis=1) > level)]
    if not len(candidates):
        return np.empty((0, 2, 2))
    points = []
    for a, b in ((0, 1), (1, 2), (2, 0)):
        delta = candidates[:, b, normal] - candidates[:, a, normal]
        with np.errstate(divide="ignore", invalid="ignore"):
            t = (level - candidates[:, a, normal]) / delta
        out = np.full((len(candidates), 2), np.nan)
        hit = (delta != 0) & (t >= 0) & (t < 1)
        start = candidates[hit, a][:, coords]
        out[hit] = start + t[hit, None] * (candidates[hit, b][:, coords] - start)
        points.append(out)
    stacked = np.stack(points, axis=1)
    valid = np.isfinite(stacked[..., 0])
    two = valid.sum(axis=1) == 2
    return stacked[two][valid[two]].reshape(-1, 2, 2)


def legend_items(paths, critical, boxes):
    names = {"FREE": "Garde continue établie", "UNKNOWN": "Exploratoire ou indéterminé",
             "BLOCKED": "Capsule refusée"}
    items = [Line2D([], [], color=COLORS[s], lw=3, label=names[s]) for s in COLORS
            if any(state == s for _, state, _ in paths)] + [
                Line2D([], [], color="#24364a", marker="o", lw=1.5, label="Ports et axes sortants"),
                Patch(facecolor=CRITICAL, alpha=.34, label="Obstacles mesurés" if critical else "Obstacles du cartographe")]
    if boxes:
        items.append(Patch(facecolor=SERVICE, alpha=.25, label="Gabarits de service"))
    return items


def render(run, trial=None):
    plan = read_json(run / "route.json")
    prefix = "route"
    title = "parcours retenu"
    if trial is not None:
        cycle, candidate = trial
        plan["route"] = read_json(run / f"cycle-{cycle}.json")["selected"][candidate - 1]
        prefix = f"essai-{cycle}-{candidate}"
        title = f"cycle {cycle}, candidat {candidate}"
    source = run / "input/problem.json"
    if not source.is_file():
        source = run / "input/case-a.json"
    problem = load_problem(source, expected_sha256=plan["inputs_sha256"]["problem"])
    scene = load_scene(problem, run / "input/extract.json", run / "input/solver-scene.npz",
                       expected_extract_sha256=plan["inputs_sha256"]["extract"])
    if scene.archive_sha256 != plan["inputs_sha256"]["archive"]:
        raise ValueError("archive différente du calcul")
    paths = layers(plan)
    ports = np.array([port.position_mm for port in problem.ports])
    boxes = [box.bounds(problem.scenario(plan["scenario"]).service_travel_mm) for box in problem.service_boxes]
    focus = np.vstack([ports, *[row[0] for row in paths], *[points_box(box) for box in boxes]])
    bounds = np.array([np.maximum(problem.domain_mm[0], focus.min(axis=0) - 5),
                       np.minimum(problem.domain_mm[1], focus.max(axis=0) + 5)])
    prims = plan["route"]["scenarios"][plan["scenario"]]["primitives"] if plan["route"] else []
    proofs = [row["proof"] for row in prims if row.get("proof", {}).get("solid_occurrence")]
    critical = {row["solid_occurrence"] for row in proofs}
    meshes = mesh_context(scene, bounds, critical)
    colors = {"background": "#fafbfd", "title": "#15283d", "axis": "#4c5f72"}
    plt.rcParams.update({"font.family": "DejaVu Sans", "axes.labelcolor": colors["axis"],
                         "xtick.color": colors["axis"], "ytick.color": colors["axis"],
                         "axes.titlesize": 11, "axes.labelsize": 9})
    fig = plt.figure(figsize=(10.7, 8.6), layout="constrained", facecolor=colors["background"])
    ax = fig.add_subplot(projection="3d", computed_zorder=False)
    for ident, triangles, active in meshes:
        # La géométrie complète est utilisée pour les coupes, le rendu 3D
        # sous-échantillonne uniquement les faces denses par occurrence.
        keep = np.linspace(0, len(triangles) - 1, min(len(triangles), 6000), dtype=int)
        layer = Poly3DCollection(triangles[keep], facecolors=CRITICAL if active else CONTEXT,
                                edgecolors="none", alpha=.13 if active else .045, zorder=1)
        ax.add_collection3d(layer)
    for box in boxes:
        corners = points_box(box)
        ax.add_collection3d(Poly3DCollection(corners[list(FACES)], facecolor=SERVICE, edgecolor=SERVICE,
                                             linewidth=.8, alpha=.22, zorder=2))
    for samples, state, kind in paths:
        ax.plot(*samples.T, color=COLORS[state], lw=3.0 if kind == "arc" else 2.4,
                ls="--" if kind == "skeleton" else "-", zorder=4)
    for index, port in enumerate(problem.ports, start=1):
        ax.scatter(*port.position_mm, c="#24364a", s=32, depthshade=False, zorder=5)
        ax.quiver(*port.position_mm, *(4. * port.outward_axis), linewidth=1.8, color="#24364a", zorder=5)
        ax.text(*port.position_mm, f"  P{index}", color=colors["title"], fontsize=10, zorder=5)
    ax.set(xlim=bounds[:, 0], ylim=bounds[:, 1], zlim=bounds[:, 2], xlabel="X (mm)", ylabel="Y (mm)", zlabel="Z (mm)")
    ax.set_box_aspect(bounds[1] - bounds[0], zoom=.86)
    ax.view_init(elev=24, azim=-59)
    fig.suptitle(f"D.0 · Cas {problem.case_id} — {title}", color=colors["title"], fontweight="bold")
    ax.legend(handles=legend_items(paths, critical, boxes), loc="upper left", frameon=False, fontsize=9)
    subtitle = "    ·    ".join(f"P{i}  {port.id}" for i, port in enumerate(problem.ports, 1))
    if critical:
        subtitle += "    ·    Occurrences proches  " + ", ".join(ident for ident, _, active in meshes if active)
    fig.text(.07, .025, subtitle, color=colors["axis"], fontsize=9)
    fig.savefig(run / f"{prefix}-3d.png", dpi=150)
    plt.close(fig)

    anchor = np.asarray(proofs[0]["critical_mm"]) if proofs else focus.mean(axis=0)
    if prims:
        measured = [r for r in prims if r.get("proof", {}).get("critical_mm") is not None]
        if measured:
            tight = min(measured, key=lambda row: row["obstacle_clearance_bounds_mm"][0])
            anchor = np.asarray(tight["proof"]["critical_mm"])
    fig, axes = plt.subplots(1, 3, figsize=(15., 6.1), layout="constrained", facecolor=colors["background"])
    for normal, ax in enumerate(axes):
        coords = [i for i in range(3) if i != normal]
        level = float(anchor[normal] + .000137)
        x, y = coords
        for _, triangles, active in meshes:
            lines = cut_triangles(triangles, normal, level, coords)
            ax.add_collection(LineCollection(lines, colors=CRITICAL if active else CONTEXT,
                                              linewidths=.7, alpha=.72 if active else .42))
        for low, high in boxes:
            if low[normal] <= level <= high[normal]:
                ax.add_patch(Rectangle(low[coords], high[x] - low[x], high[y] - low[y],
                                       fc=SERVICE, ec=SERVICE, alpha=.24))
        for samples, state, _ in paths:
            ax.plot(samples[:, x], samples[:, y], c=COLORS[state], lw=1.35, ls="--", alpha=.75)
            hits = segment_plane(samples[:-1], samples[1:], normal, level)
            ax.scatter(hits[:, x], hits[:, y], c=COLORS[state], s=21, edgecolors="white", linewidths=.4, zorder=5)
        ax.scatter(ports[:, x], ports[:, y], c="#24364a", marker="+")
        for i, p in enumerate(ports, 1):
            ax.annotate(f"P{i}", p[coords], xytext=(4, 4), textcoords="offset points", fontsize=8)
        ax.set(xlim=bounds[:, x], ylim=bounds[:, y], xlabel=f"{'XYZ'[x]} (mm)", ylabel=f"{'XYZ'[y]} (mm)",
               title=f"Coupe {'XYZ'[normal]} = {level:.2f} mm")
        ax.set_aspect("equal", adjustable="box")
        ax.grid(lw=.4, alpha=.20)
    fig.suptitle("D.0 · Coupes au voisinage de la garde minimale", color=colors["title"], fontweight="bold")
    fig.legend(handles=legend_items(paths, critical, boxes) + [
        Line2D([], [], color="#516474", ls="--", marker="o", label="Axe projeté et traversées du plan")],
        loc="outside lower center", ncols=5, frameon=False, fontsize=8)
    fig.savefig(run / f"{prefix}-cuts.png", dpi=150)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--trial", nargs=2, type=int, metavar=("CYCLE", "CANDIDAT"))
    args = parser.parse_args()
    if args.trial and min(args.trial) < 1:
        parser.error("Indices du cycle et du candidat à partir de 1")
    render(args.run, trial=args.trial)


if __name__ == "__main__":
    main()
