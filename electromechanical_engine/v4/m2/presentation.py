"""Complète les données de présentation du premier FCStd sans réécrire sa CAO."""

import argparse
from copy import copy
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from ..p0_c_bis import native as p0
from .inputs import PLAN_SHA, ROOT, read_json, sha256, write_json


FOLDER = "candidate-presented"


def gui_members(archive):
    gui = "GuiDocument.xml"
    references = {node.attrib["file"] for node in ET.fromstring(archive.read(gui)).iter()
                  if node.attrib.get("file")}
    return {gui, *references, "thumbnails/Thumbnail.png"}


def repair(run, protocol_sha, *, reception=False):
    if reception:
        from .reception import checked_protocol

        plan_sha = checked_protocol(run, protocol_sha)["route_sha256"]
    else:
        p0.require(run.parent == ROOT and sha256(run / "protocol.json") == protocol_sha, "Gel M2 différent")
        plan_sha = PLAN_SHA
    receipt = read_json(run / "build.json")
    p0.require(receipt["plan_sha256"] == plan_sha and receipt["protocol_sha256"] == protocol_sha
               and receipt["finalized"], "Premier reçu natif différent")
    _, _, original = p0.reference.sealed_source()
    initial = run / "candidate"
    target = run / FOLDER
    expected = receipt["files_sha256"]
    file = receipt["file"]
    p0.require(expected.keys() == original.keys() and set(key for key in expected if expected[key] != original[key]) == {file}
               and p0.reference.closure_hashes(initial, expected) == expected
               and p0.reference.closure_hashes(p0.reference.SEALED, original) == original,
               "Fermeture de la première tentative ou source différente")
    with ZipFile(p0.reference.SEALED / file) as source, ZipFile(initial / file) as built:
        presentation = gui_members(source)
        p0.require(presentation <= set(source.namelist()), "Présentation de référence incomplète")
        restored = presentation.difference(built.namelist())
        p0.require(reception or bool(restored), "Présentation déjà complète")
        p0.require(all(source.read(name) == built.read(name) for name in presentation - restored),
                   "Présentation conservée différente de la référence")
        path = target / file
        if not target.exists():
            p0.stage(initial, target, expected)
            if restored:
                temporary = path.with_suffix(".tmp")
                with ZipFile(temporary, "x") as output:
                    for entry in built.infolist():
                        output.writestr(copy(entry), built.read(entry))
                    for name in sorted(restored):
                        output.writestr(copy(source.getinfo(name)), source.read(name))
                temporary.replace(path)
        with ZipFile(path) as output:
            p0.require(gui_members(output) == presentation
                       and set(output.namelist()) == set(built.namelist()) | presentation
                       and all(output.read(name) == source.read(name) for name in presentation)
                       and all(output.read(name) == built.read(name) for name in built.namelist()),
                       "Correction de présentation non isolée")
    after = {**expected, file: sha256(path)}
    p0.require(p0.reference.closure_hashes(target, after) == after
               and p0.reference.closure_hashes(initial, expected) == expected, "Fermeture candidate altérée")
    write_json(run / "presentation.json", {"finalized": True, "protocol_sha256": protocol_sha,
               "construction_receipt_sha256": sha256(run / "build.json"),
               "candidate_folder": FOLDER, "file": file, "sha256": after[file], "files_sha256": after,
               "initial_sha256": expected[file], "restored_gui_members": sorted(restored),
               "initial_members_unchanged": True, "geometric_rebuilds": 0})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("protocol_sha256")
    args = parser.parse_args()
    repair(args.run.resolve(strict=True), args.protocol_sha256)
