"""Matérialisation M1 dans les natifs D.0, exclusivement sur copie."""

import argparse
from pathlib import Path
from time import perf_counter
import os

from ..p0_b.native_roundtrip import peak_working_set, protected_hashes
from ..p0_c_bis import native as p0
from .inputs import NATIVE_BYTES, NATIVE_SECONDS, PLAN_SHA, ROOT, read_json, sha256


reference = p0.reference
require = p0.require
native = p0.native
geometry = p0.geometry


def global_errors(points, matrix, planned):
    return [(matrix.multVec(p) - native.vector(q)).Length for p, q in zip(points, planned, strict=True)]


def local_points(planned, original, matrix, tolerance):
    require(len(planned) > 2, "Un parcours à reconstruire est attendu")
    inverse = matrix.inverse()
    points = [original[0], *(inverse.multVec(native.vector(p)) for p in planned[1:-1]), original[-1]]
    errors = global_errors(points, matrix, planned)
    require(max(errors) <= tolerance, f"Transformation ou extrémités incompatibles : {errors}")
    return points, errors


def require_fresh_signatures(axis_before, axis_after, solid_before, solid_after):
    require(axis_before != axis_after and solid_before != solid_after,
            "L’axe ou le solide natif est périmé")


def build(run, problem, opened, records, objects, hashes, plan, tolerances, *, plan_sha=PLAN_SHA):
    root = run / "candidate"
    file, document, cable, wire, matrix = p0.cable_objects(problem, opened, records, objects)
    path = reference.guard.inside(root, root / file)
    require(path == Path(document.FileName) and not document.Partial, "Écriture hors copie")
    require(str(wire.PathType) == "Wire" and not (wire.Vrtx_start or wire.Vrtx_end or wire.Vrtxs_mid
                                                  or wire.AttachmentSupport or wire.Base)
            and str(wire.MapMode) == "Deactivated"
            and [obj for obj in wire.InList if type(getattr(obj, "Proxy", None)).__name__ == "ArchCable"] == [cable],
            "Attaches ou base partagée à instruire")
    planned = plan["route"]["wire_points_mm"]
    original = list(wire.Points)
    points, errors = local_points(planned, original, matrix, tolerances["native_endpoint_roundtrip_mm"])
    radius = plan["bend_radius_mm"]
    minimum = p0.value(problem["cable_parameters"], "minimum_bend_radius_mm")
    require(points != original and radius >= minimum, "Aucun changement ou rayon insuffisant")
    solid_before = geometry.shape_sha256(cable.Shape)
    wire.Points = points
    wire.FilletRadius = radius
    rebuilt = geometry.rebuild_cable_in_isolated_document(document, cable)
    realised = wire.FilletRadius.Value
    solid_after = geometry.shape_sha256(cable.Shape)
    require(rebuilt["status"] == "pass", f"Échec de reconstruction fraîche : {rebuilt}")
    require_fresh_signatures(rebuilt["path_before_sha256"], rebuilt["path_after_sha256"], solid_before, solid_after)
    require(realised >= minimum and abs(realised - radius) <= tolerances["native_radius_comparison_mm"],
            f"Rayon natif {realised} incompatible avec {radius}")
    require(cable.BaseWireFilletRadius.Value == realised and str(cable.BaseWirePathType) == "Wire",
            "Propriétés ArchCable et WireFlex différentes")
    original_presentation = reference.presentation_members(path)
    native.App.ParamGet("User parameter:BaseApp/Preferences/Document").SetInt("CountBackupFiles", 0)
    document.save()
    reference.retain_presentation(path, original_presentation)
    after = reference.closure_hashes(root, hashes)
    require({key for key, value in after.items() if value != hashes[key]} == {file}, "Écriture hors câble")
    return {"file": file, "occurrence": problem["cable"]["occurrence"], "sha256": after[file],
            "files_sha256": after, "native_rebuild": rebuilt, "plan_sha256": plan_sha,
            "source_wire_matrix": list(matrix.A), "max_point_roundtrip_error_mm": max(errors),
            "wire_radius_requested_mm": radius, "wire_radius_stored_mm": realised,
            "wire_radius_representation_delta_mm": realised - radius,
            "local_solid_before_sha256": solid_before, "local_solid_after_sha256": solid_after}


def run_phase(phase, run, protocol_sha, *, reception=False):
    output = run / f"{phase}.json"
    require(not output.exists(), f"Reçu déjà écrit : {output}")
    started = perf_counter()
    if reception:
        from .reception import checked_protocol

        protocol = checked_protocol(run, protocol_sha)
        contract_path = run / "input/problem.json"
        plan_sha = protocol["route_sha256"]
    else:
        require(run.parent == ROOT and run.is_dir(), "Dossier de travail M2 requis")
        protocol = read_json(run / "protocol.json", protocol_sha)
        require(protocol["schema"] == "v4.m2-protocol/1", "Schéma de protocole incompatible")
        for name, row in protocol["input_files"].items():
            path = reference.guard.inside(run / "input", run / "input" / name)
            require(sha256(path) == row["sha256"], f"Entrée altérée : {name}")
        contract_path = run / "input/case-a.json"
        plan_sha = PLAN_SHA
    plan = read_json(run / "input/route.json", plan_sha)
    problem = read_json(contract_path)
    receipt, closure, hashes = reference.sealed_source()
    require(problem["scene"]["entry"] == reference.ENTRY
            and problem["scene"]["root_sha256"] == hashes[reference.ENTRY]
            and p0.checked_reference(problem["scene"]["closure"]) == reference.D0 / "source_closure.json",
            "Identité de scène différente")
    before = protected_hashes(hashes)
    root = run / ("reference" if phase == "baseline" else "candidate")
    expected = hashes
    if phase == "build" or (phase == "baseline" and not root.exists()):
        p0.stage(reference.SEALED, root, hashes)
    if phase == "reopen":
        saved = read_json(run / "build.json")
        file = problem["cable"]["definition"].split("#")[0]
        expected = saved["files_sha256"]
        require(saved["protocol_sha256"] == protocol_sha and saved["plan_sha256"] == plan_sha
                and saved["finalized"] and saved["pid"] != os.getpid()
                and expected.keys() == hashes.keys() and saved["file"] == file
                and {key for key, value in expected.items() if value != hashes[key]} == {file}
                and saved["sha256"] == expected[file], "Reçu de reconstruction incompatible")
        from .presentation import FOLDER, gui_members
        from zipfile import ZipFile

        visual = read_json(run / "presentation.json")
        require(visual["finalized"] and visual["protocol_sha256"] == protocol_sha
                and visual["construction_receipt_sha256"] == sha256(run / "build.json")
                and visual["candidate_folder"] == FOLDER and visual["file"] == file
                and visual["files_sha256"] == {**expected, file: visual["sha256"]}
                and reference.closure_hashes(root, expected) == expected,
                "Correction de présentation incompatible")
        root = run / FOLDER
        expected = visual["files_sha256"]
        with ZipFile(root / file) as candidate, ZipFile(run / "candidate" / file) as first:
            require(gui_members(candidate) <= set(candidate.namelist())
                    and all(candidate.read(member) == first.read(member) for member in first.namelist()),
                    "Présentation incomplète ou modification de la sauvegarde native")
    require(reference.closure_hashes(root, expected) == expected, "Fermeture de travail différente")
    try:
        _, opened, links, records, shapes, objects = reference.open_assembly(root, receipt, closure, expected)
        require((len(opened), len(links), len(records), len(shapes)) == (137, 375, 2772, 565),
                "Périmètre D.0 différent")
        if phase == "build":
            report = build(run, problem, opened, records, objects, hashes, plan, protocol["tolerances"],
                           plan_sha=plan_sha)
        else:
            from .measure import measure

            report = measure(run, root, phase, problem, opened, links, records, shapes, objects, plan, protocol,
                             contract_path=contract_path, plan_sha=plan_sha)
    finally:
        reference.close_all()
    require(protected_hashes(hashes) == before, "Sources CAO altérées")
    require(reference.closure_hashes(root, report.get("files_sha256", expected)) == report.get("files_sha256", expected),
            "Copie altérée pendant la lecture")
    rss = peak_working_set()
    require(rss <= NATIVE_BYTES and perf_counter() - started <= NATIVE_SECONDS, "Budget natif dépassé")
    report.update(pid=os.getpid(), elapsed_s=perf_counter() - started, peak_working_set_bytes=rss,
                  protocol_sha256=protocol_sha, source_files_verified=len(hashes),
                  sources_unchanged=True, candidate_folder=root.name, finalized=True)
    p0.publish(output, report)
    print(output, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("build", "baseline", "reopen"))
    parser.add_argument("run", type=Path)
    parser.add_argument("protocol_sha256")
    args = parser.parse_args()
    run_phase(args.phase, args.run.resolve(strict=True), args.protocol_sha256)
