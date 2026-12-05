"""Entrées explicites et empreintes de l'exécution du routage statique."""

import argparse
import json
from pathlib import Path
import shutil

from ..m0.inputs import read_json, reference_path, require, sha256


WORKSPACE = Path(__file__).resolve().parents[3]
RUNTIME = WORKSPACE / ".runtime/v4"
SCHEMA = "v4.routing-execution/1"
INPUTS = {"problem": "problem.json", "extract": "extract.json", "archive": "solver-scene.npz",
          "baseline": "baseline.json", "closure": "source_closure.json"}
PROOF = {"receipt": "native-results.json", "queries": "native-queries.json", "partition": "occupancy-bounds.npz"}


def reference(path):
    return {"path": path.relative_to(WORKSPACE).as_posix(), "sha256": sha256(path), "bytes": path.stat().st_size}


def check_ref(row, path=None):
    source = WORKSPACE / reference_path(row["path"], "authority.path")
    path = source if path is None else path
    require(path.resolve() == path and path.is_relative_to(WORKSPACE) and path.is_file()
            and path.stat().st_size == row["bytes"] and sha256(path) == row["sha256"],
            path, "chemin, taille ou SHA-256 différent de l'autorité")
    return path


def load(path, expected):
    require(path.resolve() == path and path.is_relative_to(WORKSPACE), path, "autorité hors du dépôt")
    authority = read_json(path, expected)
    require(set(authority) == {"schema", "inputs", "initial_proof", "partition_obstacle"}
            and authority["schema"] == SCHEMA and authority["inputs"].keys() == INPUTS.keys(),
            path, "autorité d'exécution incompatible")
    proof = authority["initial_proof"]
    require(proof is None or {"receipt", "queries"} <= proof.keys() <= PROOF.keys(),
            path, "preuves terminales incomplètes")
    partition = authority["partition_obstacle"]
    require(partition is None or (proof is None and set(partition) == {"occurrence", "brep_sha256"}),
            path, "partition à mesurer incompatible avec le reçu fourni")
    return authority


def stage(folder, manifest, authority):
    refs = authority["inputs"]
    paths = {key: check_ref(row) for key, row in refs.items()}
    require(len(set(paths.values())) == len(INPUTS), manifest, "rôles d'entrée ambigus")
    folder.mkdir(parents=True)
    destination = folder / "input"
    destination.mkdir()
    shutil.copyfile(manifest, destination / "authority.json")
    for role, src in paths.items():
        target = destination / INPUTS[role]
        shutil.copyfile(src, target)
        check_ref(refs[role], target)
    proof = authority["initial_proof"]
    if proof:
        initial = folder / "initial-proof"
        initial.mkdir()
        for key, row in proof.items():
            path = initial / PROOF[key]
            shutil.copyfile(check_ref(row), path)
            check_ref(row, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    for role in INPUTS:
        parser.add_argument(f"--{role}", type=Path, required=True)
    parser.add_argument("--initial-proof", type=Path, help="Dossier contenant le reçu terminal et son gel")
    parser.add_argument("--partition-obstacle", nargs=2, metavar=("OCCURRENCE", "SHA_BREP"))
    args = parser.parse_args()
    path = args.output.resolve()
    require(path.is_relative_to(RUNTIME) and not path.exists(), path, "nouvelle autorité locale V4 attendue")
    require(not (args.initial_proof and args.partition_obstacle), path, "choix de partition incompatible")
    refs = {role: reference(getattr(args, role).resolve(strict=True)) for role in INPUTS}
    proof = None
    if args.initial_proof:
        root = args.initial_proof.resolve(strict=True)
        proof = {key: reference((root / name).resolve(strict=True)) for key, name in PROOF.items()
                 if key != "partition" or (root / name).exists()}
    partition = (dict(zip(("occurrence", "brep_sha256"), args.partition_obstacle, strict=True))
                 if args.partition_obstacle else None)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump({"schema": SCHEMA, "inputs": refs, "initial_proof": proof,
                   "partition_obstacle": partition}, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(sha256(path), path)


if __name__ == "__main__":
    main()
