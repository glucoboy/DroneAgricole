"""Vues appariées des mesures BRep, sans ouvrir de document FreeCAD."""

import argparse
import json
from pathlib import Path

import numpy as np

from electromechanical_engine.v4.p0_b.views import render_surface, sha256, write


def render(run):
    phases = ("baseline", "reopen")
    measures = [json.loads((run / f"{name}.json").read_text(encoding="utf-8")) for name in phases]
    archives = [run / f"{name}-views.npz" for name in phases]
    for path, report in zip(archives, measures, strict=True):
        if sha256(path) != report["mesh_sha256"]:
            raise ValueError(f"Maillage modifié : {path}")
    with np.load(archives[0], allow_pickle=False) as baseline, np.load(archives[1], allow_pickle=False) as candidate:
        cables = np.concatenate((baseline["cable_vertices"], candidate["cable_vertices"]))
        lower, upper = cables.min(axis=0) - 4, cables.max(axis=0) + 4
        context = {}
        layers = []
        for key in baseline.files:
            if not key.endswith("_vertices") or key.startswith("cable_"):
                continue
            name = key.removesuffix("_vertices")
            vertices, triangles = baseline[key], baseline[name + "_triangles"]
            if name.startswith("obstacle"):
                inside = np.all((vertices >= lower) & (vertices <= upper), axis=1)
                triangles = triangles[np.all(inside[triangles], axis=1)]
                if not len(triangles):
                    continue
                indices, remap = np.unique(triangles.ravel(), return_inverse=True)
                vertices, triangles = vertices[indices], remap.reshape(-1, 3)
            context[key] = vertices
            context[name + "_triangles"] = triangles
            layers.append((name, "#197660" if name.startswith("service") else "#536984",
                           .34 if name.startswith("service") else .22))
        context["camera_vertices"] = np.concatenate((cables, *(context[key + "_vertices"] for key, _, _ in layers)))
        images = []
        for data, name, title, hue in zip((baseline, candidate), phases, ("Baseline", "Témoin"),
                                          ("#c06234", "#215bd0"), strict=True):
            inputs = {**context, **{key: data[key] for key in ("cable_vertices", "cable_triangles")}}
            caption = "Câble et extrait local des obstacles"
            if any(key.startswith("service") for key, _, _ in layers):
                caption += "   ·   Gabarits CAN1 en vert"
            image = render_surface(inputs, [*layers, ("cable", hue, 1)], ["camera"],
                                   run / f"{name}.png", title, caption, 10)
            images.append(image)
    keys = ("pixels_per_mm", "camera_focal_mm", "camera_axes_columns", "layers")
    if any(images[0][key] != images[1][key] for key in keys):
        raise ValueError("Cadrages avant/après différents")
    write(run / "views.json", {"images": images, "mesh_sha256": [sha256(p) for p in archives],
                               "context_triangle_crop_mm": [lower.tolist(), upper.tolist()]})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    render(parser.parse_args().run)
