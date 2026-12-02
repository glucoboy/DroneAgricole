"""Rejoue les refus D.1 sur des copies jetables et vérifie le reçu privé."""

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[2]
D0 = ROOT / "docs/verification/v3/d0"
AUTHORITIES = (
    "d/acceptance.json", "d/admission.json", "d/problem_spec.json", "d/measurement_actions.md",
    "a3/operation_admission.json", "a7/missing_evidence_by_operation.json", "a6/physical_readiness.json",
)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, content):
    path.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def hashes(root):
    return {path.relative_to(root).as_posix(): sha(path) for path in root.rglob("*") if path.is_file()}


def keep_private(path):
    if os.name == "nt":
        identity = subprocess.check_output(["whoami", "/user", "/fo", "csv", "/nh"], text=True).strip()
        sid = next(csv.reader([identity]))[1]
        subprocess.run(["icacls", path, "/grant:r", f"*{sid}:(OI)(CI)(F)", "*S-1-5-18:(OI)(CI)(F)"],
                       check=True, capture_output=True)
        subprocess.run(["icacls", path, "/inheritance:r"], check=True, capture_output=True)
    else:
        path.chmod(0o700)


def redirect_directory(path, target):
    try:
        path.symlink_to(target, target_is_directory=True)
        return "symlink"
    except OSError:
        if os.name != "nt":
            raise
        environment = {**os.environ, "D1_TEST_JUNCTION_PATH": str(path), "D1_TEST_JUNCTION_TARGET": str(target)}
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "$ErrorActionPreference='Stop'; New-Item -ItemType Junction -Path $env:D1_TEST_JUNCTION_PATH"
             " -Target $env:D1_TEST_JUNCTION_TARGET | Out-Null"],
            env=environment, check=True, capture_output=True,
        )
        return "junction"


def assert_fences(receipt):
    assert receipt["scope"] == "EXPERIMENTAL_PRIVATE_CAD", receipt
    assert receipt["warning"] == "DESIGN_HYPOTHESIS_NOT_FOR_MANUFACTURE", receipt
    assert receipt["cartographer_reference_mutation"] == receipt["physical_admission"] == "DENY", receipt
    assert receipt["flight_ready"] is False, receipt


def deny(cli, options, reason, output):
    process = subprocess.run([cli, *options], cwd=ROOT, capture_output=True, timeout=30)
    assert process.returncode == 2 and not output.exists(), (process.returncode, process.stderr)
    receipt = json.loads(process.stderr)
    assert receipt["status"] == "DENY" and receipt["candidate_count"] == 0, receipt
    assert receipt["reason"].startswith(reason), receipt
    assert_fences(receipt)
    return {"status": "PASS", "exit_code": 2, "reason": reason, "published": False}


def reroute_xlink(entry):
    diverted = entry.with_name("diverted.tmp")
    old = b"../sous_assemblages/SA01_Prototype_Structure.FCStd"
    new = b"../sous_assemblages/SA02_Prototype_Batterie.FCStd"
    with ZipFile(entry) as source, ZipFile(diverted, "x") as target:
        for member in source.infolist():
            contents = source.read(member)
            if member.filename == "Document.xml":
                assert old in contents
                contents = contents.replace(old, new, 1)
            target.writestr(member, contents)
    diverted.replace(entry)


def verify_a6(a6, temp, dry_receipt):
    sandbox = temp / "input"
    sandbox.mkdir()
    request = temp / "claim.json"
    output = temp / "a6-result"
    assert dry_receipt["target"] == "anchor:iso-carrier"
    write(request, {
        "schema": "v3.a6.admission_request/1",
        "evidence_class": "PHYSICAL_MEASURED",
        "domain": dry_receipt["scope"],
        "bindings": {"occurrence": dry_receipt["target"], "operation": dry_receipt["operation"]},
        "effect": {},
        "submission": {},
    })
    process = subprocess.run([a6, "v3-build", "--root", ROOT, "--request", request, "--sandbox", sandbox,
                              "--output", output], cwd=ROOT, capture_output=True, timeout=30)
    assert process.returncode == 2, (process.returncode, process.stderr)
    report = read(output / "admission.json")
    reason = "EVIDENCE_CLASS_OR_DOMAIN_DENIED"
    assert report["reason"] == reason and report["authority"] == "DENY", report
    assert report["transaction_state"] == "NOT_RESERVED" and report["construction_result"] == "NOT_RUN", report
    assert report["candidate_transactions"] == 0 and not list(output.rglob("*.FCStd")), report
    return {"status": "PASS", "exit_code": 2, "reason": reason,
            "transaction_state": report["transaction_state"], "published": False}


def verify_candidate(receipt_path, file_hashes, expected_entry, definitions_path, definitions_sha256):
    sys.path.insert(0, str(ROOT))
    from convergence_manager.native import v3_d1_cartographer as native

    receipt = read(receipt_path)
    assert_fences(receipt)
    assert receipt["status"] == "PASS" and receipt["candidate_count"] == 1, receipt
    assert receipt["mode"] == "attempt-build" and receipt["semantic_reproducibility"] == "PASS", receipt
    copy = receipt_path.parent / "copy"
    actual = hashes(copy)
    assert actual.keys() == file_hashes.keys()
    assert [name for name, value in actual.items() if value != file_hashes[name]] == [expected_entry]
    assert actual[expected_entry] == receipt["candidate_root_sha256"]
    assert receipt["candidate_entry"] == f"copy/{expected_entry}"
    assert sha(definitions_path) == definitions_sha256
    definitions = read(definitions_path)
    natives = {path: doc["sha256"] for path, doc in definitions["documents"].items()}
    try:
        doc, environment = native.open_stage(copy, expected_entry, natives, definitions)
        obj = doc.getObject(native.FEATURE)
        measured = receipt["native_evidence"]
        member, brep = native.persisted_support_brep(copy / expected_entry)
        assert obj.TypeId == "Part::Box" and obj.EngineId == measured["native_candidate"]["engine_id"]
        assert all(getattr(obj, key) == value for key, value in native.FENCES.items())
        assert abs(obj.Shape.Volume - 64) <= 1e-7
        assert brep == measured["saved_candidate_brep_sha256"]
        assert environment["documents"] == 137 and environment["live_links"] == 375
    finally:
        assert native.close_all()
    assert hashes(copy) == actual
    return receipt, {"status": "PASS", "documents": 137, "resolved_xlinks": 375,
                     "saved_brep_member": member, "saved_brep_sha256": brep, "save_performed": False,
                     "files_preserved": len(actual)}


def run(args):
    workspace = args.workspace.resolve(strict=True)
    snapshot = args.snapshot.resolve(strict=True)
    source = read(snapshot / "D0-HANDOFF.json")
    entry = source["private_copy"]["root"]
    source_sha = source["private_copy"]["root_sha256"]
    copy = snapshot / "copy"
    evidence = ROOT / "docs/verification/v3"
    protected_sources = {name: sha(evidence / name) for name in AUTHORITIES}
    files = hashes(copy)
    reference = workspace / entry
    reference_sha = sha(reference)
    output = workspace / ".runtime/d1-candidates" / f"boundary-{uuid4().hex}"
    command = ["--snapshot", snapshot, "--source-sha256", source_sha]
    dry_command = ["--dry-run", *command, "--output", output]
    dry = subprocess.run([args.cli, *dry_command], cwd=ROOT, capture_output=True, timeout=30)
    assert dry.returncode == 0 and not output.exists(), (dry.stderr, output)
    dry_receipt = json.loads(dry.stdout)
    assert_fences(dry_receipt)
    assert dry_receipt["status"] == "PASS" and dry_receipt["candidate_count"] == 0
    assert dry_receipt["source_files"] == 150 and dry_receipt["source_xlinks"] == 375
    unprovisioned = subprocess.run([args.audit_cli, *dry_command], cwd=ROOT, capture_output=True, timeout=30)
    assert unprovisioned.returncode == 0 and json.loads(unprovisioned.stdout) == dry_receipt

    reference_output = reference.parent / output.name
    negative = {
        "output_in_reference": deny(args.cli, ["--attempt-build", *command, "--output", reference_output],
                                    "D1_OUTPUT_OUTSIDE_PRIVATE_ROOT", reference_output),
        "invalid_source_sha256": deny(args.cli, ["--dry-run", *command[:-1], "0" * 64, "--output", output],
                                      "D1_INVALID_SOURCE_SHA256", output),
        "fake_physical_admission": deny(args.cli, [*dry_command, "--physical-admission", "ALLOW"],
                                        "D1_INVALID_ARGUMENT", output),
        "unsupported_operation": deny(args.cli, [*dry_command, "--operation", "REROUTE_HARNESS"],
                                      "D1_UNSUPPORTED_OPERATION", output),
        "unsupported_target": deny(args.cli, [*dry_command, "--target", "anchor:absent"],
                                   "D1_UNSUPPORTED_TARGET", output),
        "missing_provider": deny(args.audit_cli, ["--attempt-build", *command, "--output", output],
                                 "D1_PROVIDER_MISSING", output),
    }

    with TemporaryDirectory(prefix="d1-boundary-", dir=workspace / ".runtime") as directory:
        scratch = Path(directory).resolve(strict=True)
        assert scratch.parent == workspace / ".runtime" and scratch.name.startswith("d1-boundary-")
        keep_private(scratch)
        clone = scratch / "snapshot"
        shutil.copytree(copy, clone / "copy")
        for artifact in ("D0-HANDOFF.json", Path(source["inventory"]["full"]["path"]).name,
                         Path(source["inventory"]["definitions"]["path"]).name):
            shutil.copyfile(snapshot / artifact, clone / artifact)
        request = ["--dry-run", "--snapshot", clone, "--source-sha256", source_sha, "--output", output]
        clone_entry = clone / "copy" / entry
        reroute_xlink(clone_entry)
        negative["diverted_xlink"] = deny(args.cli, request, "D1_SOURCE_CHANGED", output)
        shutil.copyfile(copy / entry, clone_entry)
        fiche = next(name for name in files if name.endswith("/routes_prototype.json"))
        with (clone / "copy" / fiche).open("ab") as stream:
            stream.write(b"\n")
        negative["altered_private_snapshot"] = deny(args.cli, request, "D1_SOURCE_CHANGED", output)
        shutil.copyfile(copy / fiche, clone / "copy" / fiche)
        source_manifest = read(D0 / "source_closure.json")
        missing = next(name for name in source_manifest["native_paths"] if name != entry)
        (clone / "copy" / missing).unlink()
        negative["missing_native_file"] = deny(args.cli, request, "D1_MISSING_CLOSURE_FILE", output)
        shutil.copyfile(copy / missing, clone / "copy" / missing)

        alias = scratch / "second-link.FCStd"
        try:
            os.link(clone_entry, alias)
        except OSError as error:
            negative["hardlink"] = {"status": "NOT_RUN", "reason": f"Création du lien refusée ({error.winerror})"
                                    if hasattr(error, "winerror") else f"Création du lien refusée ({error.errno})"}
        else:
            negative["hardlink"] = deny(args.cli, request, "D1_MISSING_OR_SHARED_FILE", output)
            alias.unlink()
        redirected = scratch / "redirected"
        try:
            alias_type = redirect_directory(redirected, clone)
        except (OSError, subprocess.CalledProcessError):
            negative["redirected_snapshot"] = {"status": "NOT_RUN", "reason": "Création de la redirection refusée"}
        else:
            redirected_request = list(request)
            redirected_request[2] = redirected
            negative["redirected_snapshot"] = deny(args.cli, redirected_request, "D1_REDIRECTED_PATH", output)
            negative["redirected_snapshot"]["alias_type"] = alias_type
            redirected.rmdir() if alias_type == "junction" else redirected.unlink()

    (ROOT / ".runtime").mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="d1-a6-boundary-", dir=ROOT / ".runtime") as directory:
        scratch = Path(directory).resolve(strict=True)
        assert scratch.parent == ROOT / ".runtime" and scratch.name.startswith("d1-a6-boundary-")
        negative["d1_in_a6"] = verify_a6(args.a6, scratch, dry_receipt)
    assert files == hashes(copy) and sha(reference) == reference_sha
    assert protected_sources == {name: sha(evidence / name) for name in AUTHORITIES}
    result = {"dry_run": dry_receipt, "negative": negative, "private_snapshot_files_preserved": len(files),
              "active_reference_sha256_before_after": reference_sha, "dry_run_without_provider": "PASS",
              "unchanged_authority_sha256": protected_sources}
    if args.receipt:
        receipt_path = args.receipt.resolve(strict=True)
        assert receipt_path.name == "receipt.json" and receipt_path.parent.parent == workspace / ".runtime/d1-candidates"
        definitions = source["inventory"]["definitions"]
        result["attempt_build"], result["reopen_after_publication"] = verify_candidate(
            receipt_path, files, entry, snapshot / Path(definitions["path"]).name, definitions["sha256"])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("cli", "audit-cli", "a6", "workspace", "snapshot"):
        parser.add_argument(f"--{arg}", type=Path, required=True)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    for key in ("cli", "audit_cli", "a6"):
        setattr(args, key, getattr(args, key).resolve(strict=True))
    print(json.dumps(run(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
