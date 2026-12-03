"""Extraction, reconstruction témoin et mesure du natif sauvegardé P0-B."""

import argparse
import ctypes
import math
import os
from pathlib import Path
import sys
from time import perf_counter

from convergence_manager.native import v3_carto_airy as airy


WORKSPACE = airy.WORKSPACE
PROOF = WORKSPACE / "docs/verification/v3"
TARGET = "AIRY_ETH"
TARGET_OCCURRENCE = airy.GROUP + TARGET + "/Cable"
FRAME = {"length_unit": "mm", "frame": "assembly_root",
         "matrix_order": "row-major_4x4_column_vector"}
DEFLECTION_MM = 0.1
TOLERANCE = 1e-8


def protected_hashes(sealed):
    active = airy.read(PROOF / "carto_final/freeze.json")["protected_active_files_sha256"]
    live = {name: airy.guard.sha256(airy.canonical(WORKSPACE / name)) for name in sorted(active)}
    airy.require(live == active, "Empreinte de la CAO active différente du gel AIRY")
    d0 = airy.closure_hashes(airy.SEALED, sealed)
    airy.require(d0 == sealed, "Empreinte de la copie D.0 différente du reçu")
    return {"active": live, "d0": d0}


def peak_working_set():
    class ProcessMemory(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_uint32), ("PageFaultCount", ctypes.c_uint32),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

    memory = ProcessMemory()
    memory.cb = ctypes.sizeof(memory)
    ctypes.windll.kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    process = ctypes.windll.kernel32.GetCurrentProcess()
    if not ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(process), ctypes.byref(memory), memory.cb):
        raise ctypes.WinError()
    return memory.PeakWorkingSetSize


def measurement(root, receipt, closure, hashes):
    _, opened, links, records, shapes, objects = airy.open_assembly(root, receipt, closure, hashes)
    cab = airy.inspect_cables(opened, records, shapes, objects)[TARGET]
    placements = {key: {"matrix": row["matrix"], "definition": row["definition"],
                        "visible": row["visible"], "brep_sha256": row.get("shape_sha256")}
                  for key, row in records.items() if row["placement_check"]["status"] == "PASS"}
    airy.require(len(placements) == len(records), "Composition indépendante incomplète")
    airy.require(cab["wire_valid"] and cab["cable_valid"] and cab["solid_count"] == 1,
                 "Formes natives du câble témoins incomplètes")
    cab["volume_mm3"] = shapes[TARGET_OCCURRENCE].Volume
    return opened, records, shapes, cab, placements, {
        "documents": len(opened), "xlinks": len(links), "native_paths": len(placements),
        "visible_solids": len(shapes),
        "max_placement_error": max(r["placement_check"]["maximum_absolute_difference"] for r in records.values()),
    }


def inherited_invalid(opened, records):
    historical = airy.read(PROOF / "d0/baseline_observations.json")["native_invalid_objects"]
    paths = {i.split("#")[0] for i in historical}
    mounted = {r["definition"] for r in records.values() if r["terminal_shape"]}
    invalid = {}
    cache = {}
    counters = dict(native_checks=0, compound_checks=0, exact_cache_hits=0)
    for path in sorted(paths):
        for obj in opened[path].Objects:
            shape = getattr(obj, "Shape", None)
            if shape is None or shape.isNull() or airy.native.check_native_shape(shape, cache, counters):
                continue
            ident = f"{path}#{obj.Name}"
            invalid[ident] = {"mounted_as_visible_leaf": ident in mounted,
                              "brep_sha256": airy.native.geometry.shape_sha256(shape)}
    airy.require(set(invalid) == set(historical) and not any(i["mounted_as_visible_leaf"] for i in invalid.values()),
                 "Défauts source X650 différents de D.0")
    return invalid


def exchange_meshes(records, shapes, cable):
    box = shapes[TARGET_OCCURRENCE].BoundBox

    def gap(ident):
        other = shapes[ident].BoundBox
        axis_gaps = (max(0.0, getattr(box, a+"Min")-getattr(other, a+"Max"),
                         getattr(other, a+"Min")-getattr(box, a+"Max")) for a in "XYZ")
        return math.hypot(*axis_gaps), ident

    obstacles = sorted((i for i in shapes if i != TARGET_OCCURRENCE), key=gap)[:3]
    meshes = []
    for ident in (TARGET_OCCURRENCE, *obstacles):
        shape = shapes[ident]
        airy.require(shape.isValid() and shape.Volume > 0, f"Solide non exportable : {ident}")
        vertices, triangles = shape.tessellate(DEFLECTION_MM)
        airy.require(vertices and triangles, f"Maillage vide : {ident}")
        meshes.append({"occurrence": ident, "role": "cable" if ident == TARGET_OCCURRENCE else "obstacle",
                       "matrix": records[ident]["matrix"], "brep_sha256": records[ident]["shape_sha256"],
                       "vertices_mm": [airy.native.coordinates(v) for v in vertices], "triangles": triangles})
    return {"schema": "v4.p0-b.mesh/1", **FRAME, "source_entry": airy.ENTRY,
            "tessellation_deflection_mm": DEFLECTION_MM, "meshes": meshes,
            "cable": {"id": TARGET, "world_points_mm": cable["world_points_mm"],
                      "world_matrix": cable["world_matrix"], "diameter_mm": cable["diameter_mm"]}}


def extraction(run, receipt, closure, sealed):
    import PySide
    from PySide import QtCore

    protected = protected_hashes(sealed)
    # La CAO active est ouverte uniquement en lecture et fermée avant d'ouvrir D.0.
    _, _, _, live_cable, live_placements, live_counts = measurement(WORKSPACE, receipt, closure, protected["active"])
    airy.close_all()
    docs, records, shapes, cable, placements, counts = measurement(airy.SEALED, receipt, closure, protected["d0"])
    from freecad.cables import wireutils

    airy.require(live_placements == placements and live_cable == cable, "Actif et D.0 divergent")
    invalid = inherited_invalid(docs, records)
    wire = docs[airy.FILES[TARGET]].getObject("Wire")
    solid = docs[airy.FILES[TARGET]].getObject("Cable")
    api = {"wire_properties": sorted(wire.PropertiesList), "cable_properties": sorted(solid.PropertiesList),
           "path_types": wire.getEnumerationsOfProperty("PathType"),
           "fillet_radius_mm": wire.FilletRadius.Value,
           "wireutils_getMinimumRadius_callable": callable(wireutils.getMinimumRadius),
           "rebuild_callable": callable(airy.native.geometry.rebuild_cable_in_isolated_document)}
    airy.require(set(api["path_types"]) == {"Wire", "BSpline_P", "BSpline_K"} and
                 "MinimumRadius" not in api["wire_properties"] and "FilletRadius" in api["wire_properties"],
                 "Contrat WireFlex différent")
    environment = {"executable": sys.executable, "python": sys.version,
                   "freecad": airy.native.App.Version(), "occt": airy.native.Part.OCC_VERSION,
                   "qt": QtCore.qVersion(), "pyside": getattr(PySide, "__version__", None),
                   "cables": airy.native.cables_environment(gui=False), "wireflex_archcable": api}
    airy.publish(run / "mesh-input.json", exchange_meshes(records, shapes, cable))
    return {"active": live_counts, "d0": counts, "cable": cable, "placements": placements,
            "source_hashes": protected, "inherited_invalid": invalid,
            "environment": environment}


def build(run, receipt, closure, sealed):
    exchange, plan_path = run / "exchange.json", run / "plan.json"
    response = airy.read(exchange)
    mesh_input = run / "mesh-input.json"
    baseline = airy.read(run / "baseline.json")
    airy.require(response["schema"] == "v4.p0-b.exchange/1" and
                 all(response[key] == value for key, value in FRAME.items()) and
                 response["mesh_input_sha256"] == airy.guard.sha256(mesh_input) and
                 response["operation"] == "REBUILD_WITNESS" and response["cable"] == TARGET and
                 response["plan_sha256"] == airy.guard.sha256(plan_path),
                 "Échange extérieur incomplet ou modifié")
    points = airy.read(plan_path)
    expected_points = [point.copy() for point in baseline["cable"]["world_points_mm"]]
    expected_points[2][1] += 0.25
    airy.require(points == {TARGET: expected_points}, "Instruction hors témoin Ethernet")
    candidate = run / "candidates/one-airy"
    airy.canonical(candidate.parent).mkdir(exist_ok=True)
    return airy.mutate(candidate / "copy", plan_path, candidate / "build.json", receipt, closure, sealed)


def reopen(run, receipt, closure, sealed):
    baseline = airy.read(run / "baseline.json")
    candidate = run / "candidates/one-airy"
    built = airy.read(candidate / "build.json")
    airy.require(built["pid"] != baseline["pid"] and os.getpid() not in (built["pid"], baseline["pid"]),
                 "Trois processus indépendants requis")
    root = candidate / "copy"
    hashes = airy.closure_hashes(root, sealed)
    delta = [name for name in hashes if hashes[name] != sealed[name]]
    airy.require(hashes == built["written_sha256"] and delta == [airy.FILES[TARGET]],
                 "Sauvegarde différente du reçu ou hors document témoin")
    docs, records, shapes, cab, placements, counts = measurement(root, receipt, closure, hashes)
    prior = baseline["cable"]
    prior_rows = baseline["placements"]
    airy.require(prior_rows.keys() == placements.keys(), "Occurrences ajoutées ou supprimées")
    columns = ("definition", "matrix", "visible")
    airy.require(all(placements[k][c] == prior_rows[k][c] for k in placements for c in columns),
                 "Identités, placements ou visibilité modifiés")
    changed_breps = [k for k in placements if placements[k]["brep_sha256"] != prior_rows[k]["brep_sha256"]]
    airy.require(changed_breps == [TARGET_OCCURRENCE], f"BRep modifiés : {changed_breps}")
    invariants = ("instances", "wire_type", "cable_type", "base", "profile_signature",
                  "diameter_mm", "path_type", "fillet_mm", "cable_fillet_mm",
                  "world_matrix", "ends_world_mm", "terminal_attachment")
    airy.require(all(cab[k] == prior[k] for k in invariants), "Port, profil ou placement altéré")
    angular_vectors = [math.dist(old, new) for old, new in zip(
        prior["terminal_tangents_local"], cab["terminal_tangents_local"], strict=True)]
    fresh = built["native_rebuild"][TARGET]
    global_points_error = max(math.dist(actual, planned) for actual, planned in zip(
        cab["world_points_mm"], built["plans"][TARGET], strict=True))
    airy.require(max(angular_vectors) < TOLERANCE and global_points_error < TOLERANCE and
                 cab["wire_sha256"] != prior["wire_sha256"] and cab["cable_sha256"] != prior["cable_sha256"] and
                 fresh["cache_cleared"] and fresh["recompute_return"] and fresh["status"] == "pass" and
                 math.isclose(cab["volume_mm3"], fresh["volume_mm3"], abs_tol=1e-7),
                 "Fraîcheur, volume ou tangentes non démontrés")
    invalid = inherited_invalid(docs, records)
    airy.require(invalid == baseline["inherited_invalid"], "Défauts X650 modifiés")
    nearby = [{"occurrence": row["occurrence"], "distance_mm": shapes[TARGET_OCCURRENCE].distToShape(
        shapes[row["occurrence"]])[0]} for row in airy.read(run / "mesh-input.json")["meshes"]
        if row["role"] == "obstacle"]
    return {"counts": counts, "changed_files": delta, "changed_visible_breps": changed_breps,
            "cable": cab, "invariants": list(invariants), "max_terminal_tangent_error": max(angular_vectors),
            "max_command_point_error_mm": global_points_error, "nearby_brep_distances": nearby,
            "inherited_invalid": invalid, "candidate_file_sha256": hashes[airy.FILES[TARGET]]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("extract", "build", "reopen"))
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    run = airy.canonical(args.run.absolute())
    relative = run.relative_to(WORKSPACE).parts
    airy.require(len(relative) == 4 and relative[:2] == (".runtime", "v4") and relative[3] == "native",
                 "Répertoire .runtime/v4/<exécution>/native attendu")
    airy.PRIVATE = run.parent
    phase = args.phase
    output = {"extract": run / "baseline.json", "build": run / "candidates/one-airy/build.json",
              "reopen": run / "reopened.json"}[phase]
    airy.require(not output.exists(), f"Reçu déjà présent : {output}")
    receipt, closure, sealed = airy.sealed_source()
    started = perf_counter()
    try:
        report = {"extract": extraction, "build": build, "reopen": reopen}[phase](run, receipt, closure, sealed)
    finally:
        airy.close_all()
    protected = protected_hashes(sealed)
    airy.require(not airy.native.App.listDocuments(), "Documents FreeCAD restés ouverts")
    if phase == "reopen":
        baseline = airy.read(run / "baseline.json")
        airy.require(protected == baseline["source_hashes"], "Fichier source modifié")
        report["protected_files_unchanged"] = {name: len(files) for name, files in protected.items()}
    report.update(pid=os.getpid(), elapsed_s=perf_counter() - started,
                  peak_working_set_bytes=peak_working_set(), finalized=True)
    airy.publish(output, report)
    print(output, flush=True)


if __name__ == "__main__":
    main()
