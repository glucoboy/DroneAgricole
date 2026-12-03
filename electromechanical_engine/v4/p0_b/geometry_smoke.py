"""Vérifie les primitives de proximité P0-B sur des témoins analytiques en mm."""

import argparse
import ctypes
from ctypes import wintypes
from importlib.metadata import distributions
import json
import math
from pathlib import Path
import platform
import sys
import time


STARTED = time.perf_counter()

import numpy as np
import open3d as o3d
import scipy
from scipy.ndimage import distance_transform_edt


IMPORT_SECONDS = time.perf_counter() - STARTED
TOLERANCE_MM = 2e-6


def points(values):
    return o3d.core.Tensor(values, dtype=o3d.core.Dtype.Float32)


def box(origin, dimensions):
    return o3d.geometry.TriangleMesh.create_box(*dimensions).translate(origin)


def scene_for(mesh):
    scene = o3d.t.geometry.RaycastingScene()
    scene.add_triangles(
        points(np.asarray(mesh.vertices)),
        o3d.core.Tensor(np.asarray(mesh.triangles), dtype=o3d.core.Dtype.UInt32),
    )
    return scene


def assert_distances(observed, expected):
    np.testing.assert_allclose(observed, expected, rtol=0, atol=TOLERANCE_MM)


def known_distances():
    scene = scene_for(box((0, 0, 0), (2, 2, 2)))
    queries = points([[4, 1, 1], [3, 3, 3], [1, 1, 1], [2, 1, 1]])
    expected = [2.0, math.sqrt(3), 1.0, 0.0]
    observed = scene.compute_distance(queries).numpy()
    assert_distances(observed, expected)
    return {"expected_mm": expected, "observed_mm": observed.tolist()}


def thin_obstacle():
    scene = scene_for(box((4.95, -1, -1), (0.10, 2, 2)))
    endpoints = scene.compute_distance(points([[0, 0, 0], [10, 0, 0]])).numpy()
    hit = float(scene.cast_rays(points([[0, 0, 0, 1, 0, 0]]))["t_hit"][0].item())
    grazing_axis_hit = float(
        scene.cast_rays(points([[0, 1.2, 0, 1, 0, 0]]))["t_hit"][0].item()
    )
    # Pour cette boîte, la projection normale à x=5 réalise le minimum
    # global entre chaque segment horizontal et la boîte.
    grazing_clearance = scene.compute_distance(points([[5, 1.2, 0], [5, 1.4, 0]])).numpy()
    capsule_radius = 0.25
    assert_distances(endpoints, [4.95, 4.95])
    assert_distances(hit, 4.95)
    assert_distances(grazing_clearance, [0.2, 0.4])
    if not (
        0 < hit < 10
        and np.all(endpoints > capsule_radius)
        and math.isinf(grazing_axis_hit)
        and 0 < grazing_clearance[0] < capsule_radius < grazing_clearance[1]
    ):
        raise ValueError("Le témoin doit distinguer extrémités, axe et volume de capsule.")
    return {
        "slab_thickness_mm": 0.10,
        "capsule_radius_mm": capsule_radius,
        "endpoint_clearances_mm": endpoints.tolist(),
        "crossing_first_axis_hit_mm": hit,
        "grazing_axis_hit_mm": None,
        "grazing_capsule_axis_clearance_mm": float(grazing_clearance[0]),
        "separated_capsule_axis_clearance_mm": float(grazing_clearance[1]),
    }


def open_passage():
    bars = [
        box((0, 0, 0), (1, 3, 2)),
        box((4, 0, 0), (1, 3, 2)),
        box((0, 3, 0), (5, 1, 2)),
    ]
    vertices = np.concatenate([np.asarray(bar.vertices) for bar in bars])
    lower = vertices.min(axis=0)
    upper = vertices.max(axis=0)
    start = np.array([2.5, 1.5, -1])
    end = np.array([2.5, 1.5, 3])
    intersects_aabb = bool(np.all(start <= upper) and np.all(end >= lower))
    ray = points([[*start, 0, 0, 1]])
    witness = points([[2.5, 1.5, 1]])
    hits = []
    clearances = []
    for bar in bars:
        scene = scene_for(bar)
        hits.append(float(scene.cast_rays(ray)["t_hit"][0].item()))
        clearances.append(float(scene.compute_distance(witness)[0].item()))
    assert_distances(clearances, [1.5, 1.5, 1.5])
    if not intersects_aabb or not all(math.isinf(hit) for hit in hits):
        raise ValueError("La boîte globale doit bloquer un passage libre entre les barres.")
    return {
        "aggregate_aabb_min_mm": lower.tolist(),
        "aggregate_aabb_max_mm": upper.tolist(),
        "segment_intersects_aggregate_aabb": intersects_aabb,
        "native_triangle_hit": False,
        "segment_clearance_mm": min(clearances),
    }


def overlapping_solids():
    solids = [box((0, 0, 0), (2, 2, 2)), box((1, 0, 0), (2, 2, 2))]
    locations = points([[0.5, 0.6, 0.8], [1.5, 1, 1], [2.5, 0.6, 0.8], [3.5, 0.6, 0.8]])
    occupied_by_solid = []
    signed_by_solid = []
    for solid in solids:
        if not solid.is_watertight() or solid.is_self_intersecting():
            raise ValueError("Le calcul signé exige un solide individuel fermé sans auto-intersection.")
        scene = scene_for(solid)
        occupied_by_solid.append(scene.compute_occupancy(locations, nsamples=5).numpy() == 1)
        signed_by_solid.append(scene.compute_signed_distance(locations, nsamples=5).numpy())
    np.testing.assert_array_equal(
        occupied_by_solid, [[True, True, False, False], [False, True, True, False]]
    )
    union = np.logical_or.reduce(occupied_by_solid)
    np.testing.assert_array_equal(union, [True, True, True, False])
    assert_distances(signed_by_solid, [[-0.5, -0.5, 0.5, 1.5], [0.5, -0.5, -0.5, 0.5]])
    return {
        "occupancy_per_solid": np.array(occupied_by_solid).tolist(),
        "conservative_union_occupancy": union.tolist(),
        "signed_distance_per_solid_mm": np.array(signed_by_solid).tolist(),
        "overlap_min_of_signed_mm": min(float(signed[1]) for signed in signed_by_solid),
        "overlap_analytical_union_signed_mm": -1.0,
    }


def open_mesh():
    mesh = o3d.geometry.TriangleMesh()
    mesh.vertices = o3d.utility.Vector3dVector([[0, 0, 0], [1, 0, 0], [0, 1, 0]])
    mesh.triangles = o3d.utility.Vector3iVector([[0, 1, 2]])
    if mesh.is_watertight():
        raise ValueError("Le témoin d'ouverture doit être non étanche.")
    unsigned = float(scene_for(mesh).compute_distance(points([[0.25, 0.25, 1]]))[0].item())
    assert_distances(unsigned, 1.0)
    return {"watertight": False, "occupancy": "unknown", "unsigned_distance_mm": unsigned}


def grid_edt():
    sampling_mm = (2.0, 1.0, 0.5)
    occupied = np.zeros((7, 7, 7), dtype=bool)
    occupied[3, 3, 3] = True
    distances = distance_transform_edt(~occupied, sampling=sampling_mm)
    to_centre = float(distances[5, 4, 3])
    to_cell_surface = math.hypot(4 - sampling_mm[0] / 2, 1 - sampling_mm[1] / 2)
    assert_distances([distances[3, 3, 3], to_centre], [0, math.sqrt(17)])
    if to_centre <= to_cell_surface:
        raise ValueError("Le témoin EDT doit distinguer centre occupé et surface de cellule.")
    half_integer_centres = np.arange(0.5, 10.0, 1.0)
    slab_seen = np.any((half_integer_centres >= 4.95) & (half_integer_centres <= 5.05))
    if slab_seen:
        raise ValueError("Le témoin mince est volontairement absent d'une occupation par centres.")
    return {
        "grid_spacing_mm": sampling_mm,
        "edt_to_occupied_sample_mm": to_centre,
        "analytical_distance_to_cell_surface_mm": to_cell_surface,
        "thin_slab_seen_by_centres_of_1_mm_grid": bool(slab_seen),
    }


class ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("page_fault_count", wintypes.DWORD),
        ("peak_working_set", ctypes.c_size_t),
        ("working_set", ctypes.c_size_t),
        ("peak_paged_pool", ctypes.c_size_t),
        ("paged_pool", ctypes.c_size_t),
        ("peak_nonpaged_pool", ctypes.c_size_t),
        ("nonpaged_pool", ctypes.c_size_t),
        ("pagefile", ctypes.c_size_t),
        ("peak_pagefile", ctypes.c_size_t),
    ]


def peak_working_set_bytes():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    query = kernel.K32GetProcessMemoryInfo
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessMemoryCounters), wintypes.DWORD]
    query.restype = wintypes.BOOL
    counters = ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    if not query(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return counters.peak_working_set


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    tests = (known_distances, thin_obstacle, open_passage, overlapping_solids, open_mesh, grid_edt)
    results = {}
    for test in tests:
        start = time.perf_counter()
        results[test.__name__] = {
            "status": "pass",
            "measurements": test(),
            "elapsed_seconds": time.perf_counter() - start,
        }

    report = {
        "status": "pass",
        "scope": "synthetic_geometry_only",
        "backend": "Open3D RaycastingScene CPU",
        "python": sys.version,
        "executable": sys.executable,
        "base_prefix": sys.base_prefix,
        "architecture": platform.machine(),
        "imports": {
            "numpy": {"version": np.__version__, "file": np.__file__},
            "scipy": {"version": scipy.__version__, "file": scipy.__file__},
            "open3d": {"version": o3d.__version__, "file": o3d.__file__},
        },
        "installed_packages": {
            item.metadata["Name"]: item.version for item in distributions()
        },
        "tol_distance_mm": TOLERANCE_MM,
        "import_elapsed_seconds": IMPORT_SECONDS,
        "elapsed_seconds": time.perf_counter() - STARTED,
        "peak_working_set_bytes": peak_working_set_bytes(),
        "checks": results,
    }
    with args.output.open("x", encoding="utf-8") as destination:
        json.dump(report, destination, indent=2, allow_nan=False)
        destination.write("\n")


if __name__ == "__main__":
    main()
