"""Requête de proximité sur maillages réels et instruction témoin P0-B."""

import argparse
import hashlib
import json
from pathlib import Path
from time import perf_counter

import numpy as np
import open3d as o3d


FRAME = {"length_unit": "mm", "frame": "assembly_root",
         "matrix_order": "row-major_4x4_column_vector"}


def write(path, data):
    with path.open("x", encoding="utf-8") as output:
        json.dump(data, output, ensure_ascii=False, allow_nan=False, indent=2)
        output.write("\n")


def matrix(values):
    result = np.asarray(values, dtype=np.float64).reshape((4, 4))
    if not np.isfinite(result).all() or not np.array_equal(result[3], [0, 0, 0, 1]):
        raise ValueError("Matrice affine 4 × 4 non valide")
    return result


def proximity(row, queries):
    matrix(row["matrix"])
    # L'export est déjà global. La matrice trace l'occurrence source.
    vertices = np.asarray(row["vertices_mm"], dtype=np.float32)
    triangles = np.asarray(row["triangles"])
    if (vertices.ndim != 2 or vertices.shape[1] != 3 or len(vertices) < 3 or
            not np.isfinite(vertices).all() or triangles.ndim != 2 or triangles.shape[1] != 3 or
            not len(triangles) or triangles.dtype.kind not in "iu" or
            triangles.min() < 0 or triangles.max() >= len(vertices)):
        raise ValueError(f"Maillage invalide : {row['occurrence']}")
    scene = o3d.t.geometry.RaycastingScene()
    scene.add_triangles(o3d.core.Tensor(vertices, o3d.core.Dtype.Float32),
                        o3d.core.Tensor(triangles, o3d.core.Dtype.UInt32))
    distance = scene.compute_distance(queries).numpy()
    if not np.isfinite(distance).all() or (distance < 0).any():
        raise RuntimeError(f"Distance non signée invalide : {row['occurrence']}")
    return {"occurrence": row["occurrence"], "role": row["role"], "vertices": len(vertices),
            "triangles": len(triangles), "route_node_distances_mm": distance.tolist()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="Répertoire native de l'exécution P0-B")
    run = parser.parse_args().run
    raw = (run / "mesh-input.json").read_bytes()
    data = json.loads(raw)
    if data["schema"] != "v4.p0-b.mesh/1" or any(data[k] != v for k, v in FRAME.items()):
        raise ValueError("Contrat, unité ou repère de maillage inconnu")
    cable = data["cable"]
    matrix(cable["world_matrix"])
    points = np.asarray(cable["world_points_mm"], dtype=np.float64)
    meshes = data["meshes"]
    if (cable["id"] != "AIRY_ETH" or points.shape != (6, 3) or not np.isfinite(points).all() or
            sorted(row["role"] for row in meshes) != ["cable", "obstacle", "obstacle", "obstacle"] or
            len({row["occurrence"] for row in meshes}) != len(meshes)):
        raise ValueError("Périmètre du témoin P0-B inattendu")
    start = perf_counter()
    queries = o3d.core.Tensor(points, o3d.core.Dtype.Float32)
    distances = [proximity(mesh, queries) for mesh in meshes]
    elapsed = perf_counter() - start
    points[2, 1] += 0.25
    plan = run / "plan.json"
    write(plan, {cable["id"]: points.tolist()})
    write(run / "exchange.json", {"schema": "v4.p0-b.exchange/1", **FRAME, "backend": "Open3D " + o3d.__version__,
          "operation": "REBUILD_WITNESS", "cable": cable["id"], "elapsed_query_s": elapsed,
          "method": "unsigned triangle distance to six baseline route nodes, no continuous clearance claim",
          "mesh_input_sha256": hashlib.sha256(raw).hexdigest(),
          "plan_sha256": hashlib.sha256(plan.read_bytes()).hexdigest(), "distances": distances})


if __name__ == "__main__":
    main()
