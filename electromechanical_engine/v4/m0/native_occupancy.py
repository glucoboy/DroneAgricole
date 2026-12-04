"""Diagnostic de tessellation et partition conservative d'une occurrence BRep."""

import math
import shutil
from time import perf_counter

import numpy as np
from scipy import ndimage

from electromechanical_engine.v4.m0.native_probe import budget, native, require, sha256, value


PARTITION_STEP_MM = 0.5
MAX_PARTITION_CELLS = 1_500_000
MAX_COMPONENT_SEEDS = 4096


def topology(vertices, triangles):
    unique, inverse = np.unique(vertices, axis=0, return_inverse=True)
    faces = inverse.reshape(-1)[triangles]
    undirected = np.sort(faces[:, ((0, 1), (1, 2), (2, 0))].reshape(-1, 2), axis=1)
    edges, counts = np.unique(undirected, axis=0, return_counts=True)
    a, b, c = unique[faces].astype(float).transpose(1, 0, 2)
    cross = np.cross(b - a, c - a)
    multiplicities, frequencies = np.unique(counts, return_counts=True)
    bad = counts != 2
    return {
        "vertices": len(vertices), "unique_vertices": len(unique), "triangles": len(faces),
        "edge_face_counts": dict(zip(map(int, multiplicities), map(int, frequencies))),
        "bad_edges": len(edges[bad]), "bad_edges_sample_mm": unique[edges[bad][:32]].tolist(),
        "degenerate_triangles": int(np.count_nonzero(np.all(cross == 0, axis=1))),
        "duplicate_triangles": len(faces) - len(np.unique(np.sort(faces, axis=1), axis=0)),
        "surface_area_mm2": float(np.sum(np.linalg.norm(cross, axis=1)) / 2),
        "signed_mesh_volume_mm3": float(np.sum(np.einsum("ij,ij->i", a, np.cross(b, c))) / 6),
    }, unique[edges[bad]]


def tessellate_shells(solids, deflection, output, start):
    arrays = {}
    shells = []
    clean = True
    for solid_index, solid in enumerate(solids):
        for shell_index, shell in enumerate(solid.Shells):
            budget(start)
            # L'API Python Part.Shape accepte ces deux paramètres positionnels.
            vertices, triangles = shell.copy(True, False).tessellate(deflection)
            vertices = np.asarray([tuple(v) for v in vertices], dtype=float)
            triangles = np.asarray(triangles, dtype=np.int32)
            require(vertices.ndim == triangles.ndim == 2 and np.isfinite(vertices).all()
                    and triangles.min() >= 0 and triangles.max() < len(vertices), "Tessellation de coque invalide")
            raw, _ = topology(vertices, triangles)
            rounded = vertices.astype(np.float32)
            exported, _ = topology(rounded, triangles)
            clean &= not any(exported[key] for key in ("bad_edges", "degenerate_triangles", "duplicate_triangles"))
            prefix = f"solid{solid_index}_shell{shell_index}"
            arrays[prefix + "_vertices"] = rounded
            arrays[prefix + "_triangles"] = triangles
            shells.append({"solid": solid_index, "shell": shell_index, "float64": raw, "float32": exported,
                           "max_float32_shift_mm": float(np.max(np.linalg.norm(rounded - vertices, axis=1)))})
    path = output / f"occupancy-shells-{deflection:g}.npz"
    with path.open("xb") as stream:
        np.savez_compressed(stream, **arrays)
    return {"deflection_mm": deflection, "shells": shells, "edge_and_face_screen_pass": clean,
            "archive": path.name, "archive_sha256": sha256(path), "archive_bytes": path.stat().st_size}


def reuse_shell_export(solids, deflection, output, source, digest, start):
    require(sha256(source) == digest, "Empreinte du réexport précédent différente")
    shells = []
    expected = set()
    with np.load(source, allow_pickle=False) as archive:
        for solid_index, solid in enumerate(solids):
            for shell_index, _ in enumerate(solid.Shells):
                budget(start)
                prefix = f"solid{solid_index}_shell{shell_index}"
                vertex_key, triangle_key = prefix + "_vertices", prefix + "_triangles"
                expected.update((vertex_key, triangle_key))
                vertices, triangles = archive[vertex_key], archive[triangle_key]
                require(vertices.dtype == np.float32 and triangles.dtype == np.int32 and np.isfinite(vertices).all()
                        and vertices.ndim == triangles.ndim == 2 and vertices.shape[1] == triangles.shape[1] == 3
                        and triangles.min() >= 0 and triangles.max() < len(vertices), "Réexport précédent invalide")
                exported, _ = topology(vertices, triangles)
                shells.append({"solid": solid_index, "shell": shell_index, "float64": None, "float32": exported,
                               "max_float32_shift_mm": None})
        require(set(archive.files) == expected, "Identité des coques du réexport précédent différente")
    clean = not any(shell["float32"][key] for shell in shells
                    for key in ("bad_edges", "degenerate_triangles", "duplicate_triangles"))
    path = output / f"occupancy-shells-{deflection:g}.npz"
    with source.open("rb") as original, path.open("xb") as replay:
        shutil.copyfileobj(original, replay)
    require(sha256(path) == digest, "Copie du réexport différente")
    return {"deflection_mm": deflection, "shells": shells, "edge_and_face_screen_pass": clean,
            "archive": path.name, "archive_sha256": digest, "archive_bytes": path.stat().st_size,
            "reused_export": True}


def brep_box(shape):
    box = shape.optimalBoundingBox(False, True)
    low, high = (box.XMin, box.YMin, box.ZMin), (box.XMax, box.YMax, box.ZMax)
    result = np.asarray([low, high])
    require(np.isfinite(result).all() and np.all(result[0] <= result[1]), "Boîte BRep indéterminée")
    return result


def collect_faces(solids, start):
    faces = []
    for solid_index, solid in enumerate(solids):
        for shell_index, shell in enumerate(solid.Shells):
            for face_index, face in enumerate(shell.Faces):
                budget(start)
                faces.append((solid_index, shell_index, face_index, face, brep_box(face)))
    require(faces, "Occurrence sans faces BRep")
    return faces


def nearest_faces(point, faces, face_bounds, start, *, ties_mm=1e-6):
    distances = np.linalg.norm(np.maximum(np.maximum(face_bounds[:, 0] - point, point - face_bounds[:, 1]),
                                          0), axis=1)
    vertex = native.Part.Vertex(native.vector(point))
    best = math.inf
    nearest = []
    for index in np.argsort(distances):
        if distances[index] > best + ties_mm:
            break
        budget(start)
        solid, shell, face_number, face, _ = faces[index]
        gap, positions, _ = vertex.distToShape(face)
        require(math.isfinite(gap) and gap >= 0 and positions, "Distance au BRep indéterminée")
        best = min(best, gap)
        nearest.append({"solid": solid, "shell": shell, "face": face_number, "surface": face.Surface.TypeId,
                        "distance_mm": gap, "closest_mm": tuple(positions[0][1])})
    return best, [row for row in nearest if row["distance_mm"] <= best + ties_mm]


def make_partition(problem, solids, face_bounds_by_solid, tolerance, start):
    domain = np.asarray(value(problem["scene"], "domain_box_mm"))
    radius = value(problem["cable_parameters"], "outer_diameter_mm") / 2
    margin = max(value(problem["cable_parameters"], "obstacle_clearance_mm"),
                 *(scenario.get("obstacle_clearance_mm", {"value": 0})["value"]
                   for scenario in problem["scenarios"]))
    step = PARTITION_STEP_MM
    halo = radius + margin + math.sqrt(3) * step
    low = np.floor((domain[0] - halo) / step) * step
    dimensions = np.ceil((domain[1] + halo - low) / step).astype(int)
    require(math.prod(dimensions) <= MAX_PARTITION_CELLS, "Budget de partition BRep dépassé")
    potential = np.zeros(dimensions, dtype=bool)
    inside = potential.copy()
    components = []
    representatives = []
    for solid, bounds in zip(solids, face_bounds_by_solid, strict=True):
        budget(start)
        face_cells = np.zeros(dimensions, dtype=bool)
        starts = np.maximum(0, np.floor((bounds[:, 0] - tolerance - low) / step).astype(int))
        stops = np.minimum(dimensions, np.floor((bounds[:, 1] + tolerance - low) / step).astype(int) + 1)
        for begin, end in zip(starts, stops, strict=True):
            if np.all(begin < end):
                face_cells[tuple(slice(a, b) for a, b in zip(begin, end, strict=True))] = True
        labels, count = ndimage.label(~face_cells)
        require(count <= MAX_COMPONENT_SEEDS, "Nombre de composantes BRep supérieur au budget")
        interior_labels = np.zeros(count + 1, dtype=bool)
        seen, offsets = np.unique(labels, return_index=True)
        for label, offset in zip(seen, offsets, strict=True):
            if label == 0:
                continue
            budget(start)
            center = low + (np.asarray(np.unravel_index(offset, dimensions)) + 0.5) * step
            material = solid.isInside(native.vector(center), tolerance, False)
            interior_labels[label] = material
            representatives.append(("component-seed", center))
        solid_inside = interior_labels[labels]
        potential |= face_cells | solid_inside
        inside |= solid_inside
        components.append({"components_without_boundary": count, "inside_component_count": int(interior_labels.sum()),
                           "boundary_candidate_cells": int(face_cells.sum()), "inside_cells": int(solid_inside.sum())})
    return low, step, potential, inside, components, representatives


def certify_points(points, solids, faces, face_bounds, partition, tolerance, start, *, old_bounds=None):
    low, step, potential, inside = partition[:4]
    dimensions = np.asarray(potential.shape)
    high = low + dimensions * step
    # La distance EDT vaut jusqu'au centre d'une cellule. Retrancher le rayon de
    # la cellule, puis celui du déplacement de la requête depuis son centre.
    lower_at_center = ndimage.distance_transform_edt(~potential, sampling=step) if potential.any() else None
    upper_at_center = ndimage.distance_transform_edt(~inside, sampling=step) if inside.any() else None
    half_diagonal = math.sqrt(3) * step / 2
    results = []
    used = set()
    for group, coordinates in points:
        point = np.asarray(coordinates, dtype=float)
        key = tuple(point)
        if key in used:
            continue
        used.add(key)
        native_distance, _ = nearest_faces(point, faces, face_bounds, start)
        material = any(solid.isInside(native.vector(point), tolerance, False) for solid in solids)
        native_set = 0 if material else native_distance
        cell = np.floor((point - low) / step).astype(int)
        classification = "outside_partition"
        lower = 0.0
        upper = math.inf
        if np.all((cell >= 0) & (cell < dimensions)):
            index = tuple(cell)
            centre = low + (cell + 0.5) * step
            shift = float(np.linalg.norm(point - centre))
            rim = float(np.min(np.minimum(point - low, high - point)))
            grid_lower = float(lower_at_center[index] - half_diagonal - shift) if lower_at_center is not None else math.inf
            lower = max(0, min(grid_lower, rim) - tolerance)
            if upper_at_center is not None:
                upper = float(upper_at_center[index] + shift) + tolerance
            if inside[index]:
                classification = "inside"
                upper = 0.0
            elif potential[index]:
                classification = "unknown_boundary"
            else:
                classification = "outside"
        consistent = ((classification != "inside" or material) and (classification != "outside" or not material)
                      and lower <= native_set + tolerance and upper + tolerance >= native_set)
        old_occupation = None
        if old_bounds is not None:
            old_occupation = "unknown" if np.all((point >= old_bounds[0]) & (point <= old_bounds[1])) else "outside_proxy"
        results.append({"group": group, "point_mm": key, "native_in_material": material,
                        "native_surface_mm": native_distance, "native_set_mm": native_set,
                        "old_occupancy": old_occupation,
                        "partition_occupancy": classification, "partition_lower_mm": lower,
                        "partition_upper_mm": upper if math.isfinite(upper) else None,
                        "bounds_and_occupation_consistent": consistent})
    return results


def measure_occupancy(problem, row, shape, archive_path, output, start, queries=(), *, prior_exports=None):
    """Mesure une occurrence identifiée par la ligne d'extraction vérifiée par l'appelant."""
    began = perf_counter()
    tolerance = value(problem["constraints"], "distance_tolerance_mm")
    solids = shape.Solids
    require(solids and all(solid.isValid() and solid.Volume > 0 and solid.Shells
                           and all(shell.isValid() and shell.isClosed() for shell in solid.Shells)
                           for solid in solids), "Solide ou coque BRep non admis pour la partition")
    with np.load(archive_path, allow_pickle=False) as archive:
        vertices = archive[row["mesh"] + "_vertices"]
        triangles = archive[row["mesh"] + "_triangles"]
    before, defects = topology(vertices, triangles)
    test_exports = []
    for deflection in (0.05, 0.025):
        if prior_exports is None:
            evidence = tessellate_shells(solids, deflection, output, start)
        else:
            require(deflection in prior_exports, "Réexport de la passe précédente manquant")
            source, digest = prior_exports[deflection]
            evidence = reuse_shell_export(solids, deflection, output, source, digest, start)
        test_exports.append(evidence)
        if evidence["edge_and_face_screen_pass"]:
            break
    faces = collect_faces(solids, start)
    face_bounds = np.stack([record[4] for record in faces])
    grouped = [np.stack([record[4] for record in faces if record[0] == index]) for index in range(len(solids))]
    partition = make_partition(problem, solids, grouped, tolerance, start)
    low, step, potential, inside, components, seeds = partition
    locations = []
    points = []
    for edge in defects[:12]:
        middle = edge.mean(axis=0)
        _, closest = nearest_faces(middle, faces, face_bounds, start)
        locations.append({"edge_mm": edge.tolist(), "midpoint_mm": middle.tolist(), "closest_brep_faces": closest})
        points.append(("mesh-defect", middle))
        for axis in np.eye(3):
            points.append(("near-mesh-defect", middle + 0.05 * axis))
            points.append(("near-mesh-defect", middle - 0.05 * axis))
    points.extend((spec["id"], spec["a_mm"]) for spec in queries if spec["b_mm"] is None)
    points.extend(seeds[:8])
    for name, mask in (("partition-material", inside), ("partition-exterior", ~potential),
                       ("partition-boundary", potential & ~inside)):
        indices = np.flatnonzero(mask)
        for offset in indices[::max(1, len(indices) // 4)][:4]:
            points.append((name, low + (np.asarray(np.unravel_index(offset, mask.shape)) + 0.5) * step))
    old_bounds = np.stack((vertices.min(axis=0), vertices.max(axis=0)))
    samples = certify_points(points, solids, faces, face_bounds, partition, tolerance, start,
                             old_bounds=old_bounds)
    require(all(point["bounds_and_occupation_consistent"] for point in samples),
            "Contradiction OCCT de la partition BRep")
    path = output / "occupancy-bounds.npz"
    with path.open("xb") as stream:
        np.savez_compressed(stream, lower_mm=low, step_mm=step, potential=potential, inside=inside)
    return {"identity": row, "method": "boundary_face_aabb_partition",
            "native_solids": [{"valid": True, "volume_mm3": solid.Volume, "surface_area_mm2": solid.Area,
                               "shells": [{"closed": True, "faces": len(shell.Faces),
                                           "orientation": str(shell.Orientation)} for shell in solid.Shells]}
                              for solid in solids],
            "original": {**before, "aabb_mm": old_bounds.tolist()},
            "defect_locations": locations, "reexports": test_exports,
            "partition": {"archive": path.name, "archive_sha256": sha256(path), "archive_bytes": path.stat().st_size,
                          "lower_mm": low.tolist(), "upper_mm": (low + np.asarray(potential.shape) * step).tolist(),
                          "step_mm": step, "shape_xyz": list(potential.shape), "rounding_guard_mm": tolerance,
                          "outside_cells": int((~potential).sum()), "inside_cells": int(inside.sum()),
                          "unknown_boundary_cells": int((potential & ~inside).sum()), "solids": components},
            "comparison": samples, "elapsed_s": perf_counter() - began}
