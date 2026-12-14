"""Vérifie l'identité D.0 du reçu numérique remis au solveur."""

from math import isfinite

import numpy as np

from ..m0.inputs import array, digest, read_json, require, scalar
from . import authority, contracts


SCHEMA = "v4.r1-bis-native-baseline/1"
D0_HANDOFF = authority.WORKSPACE / "docs/verification/v3/d0/D0-HANDOFF.json"


def verify_inventory(inventory, definition, file_hash, target, entry, frozen, where):
    """Rapproche chaque chemin et sa pose de l'inventaire D.0 indépendant."""
    relative_entry = frozen["entry"]
    require(entry.endswith("/" + relative_entry), where, "racine d'inventaire D.0 différente")
    prefix = entry[:-len(relative_entry)]
    rows = frozen["paths"]
    require(set(inventory) == {prefix + key for key in rows}, where, "inventaire D.0 incomplet ou ambigu")
    frozen_target = rows.get(target[len(prefix):], {})
    require(frozen_target.get("geometry_scope") == "solid" and frozen_target.get("visible") is True
            and prefix + frozen_target["definition"] == definition
            and frozen_target["definition_sha256"] == file_hash,
            where, "définition de la cible absente ou différente de D.0")
    for path, ref in rows.items():
        row = inventory[prefix + path]
        require(ref["placement_check"]["status"] == "PASS"
                and row["definition"] == prefix + ref["definition"] and row["visible"] is ref["visible"]
                and np.array_equal(array(row["matrix"], (16,), where), ref["matrix"]),
                where, f"occurrence, visibilité ou pose différente de D.0 : {path}")
        if ref["visible"] and ref["geometry_scope"] == "solid":
            digest(row.get("brep_sha256"), where)


def verify_values(report, raw, problem, where):
    primary, secondary, _ = contracts.capabilities(raw)
    for metric in dict.fromkeys((contracts.PRIMARY[primary][0], *secondary)):
        contracts.measured_value(raw, report, metric)
    axis, solid = report["axis"], report["solid"]
    scalar(axis.get("length_mm"), where, positive=True)
    scalar(solid.get("volume_mm3"), where, positive=True)
    require(abs(scalar(report.get("diameter_mm"), where, positive=True) - 2 * problem.cable_radius_mm)
            <= problem.distance_tolerance_mm, where, "diamètre de baseline différent du contrat")
    radius = axis.get("minimum_radius_mm")
    require(radius is None and axis.get("straight_radius_infinite") is True
            or type(radius) in (float, int) and isfinite(radius) and radius > 0,
            where, "rayon de baseline indéterminé")
    array(report["terminal_straights_mm"], (2,), where)
    bounds = array(report["bounds_mm"], (2, 3), where)
    require(np.all(bounds[0] <= bounds[1]) and report["max_solid_z_mm"] == bounds[1, 2],
            where, "enveloppe balayée de baseline incohérente")
    boxes = {box.id for box in problem.service_boxes}
    require(set(report["scenarios"]) == {row.id for row in problem.scenarios}, where, "scénarios différents")
    for scenario in problem.scenarios:
        row = report["scenarios"][scenario.id]
        require(row["solid_clearance_required_mm"] == scenario.obstacle_clearance_mm
                and row["service_clearance_required_mm"] == scenario.service_clearance_mm
                and row["service_travel_mm"] == scenario.service_travel_mm
                and type(row["pass"]) is bool and set(row["service_volumes"]) == boxes,
                where, f"couverture de scénario incohérente : {scenario.id}")
        for value in row["service_volumes"].values():
            require("unknown" not in value, where, f"garde de service indéterminée : {scenario.id}")
            scalar(value.get("clearance_mm"), where)
            scalar(value.get("intersection_volume_mm3"), where)
    obstacles = report["obstacles"]
    scalar(obstacles.get("minimum_clearance_mm"), where)
    scalar(obstacles.get("maximum_intersection_volume_mm3"), where)
    require(obstacles["unknown"] == 0
            and obstacles["pairs"] == report["visible_solids"] - 1
            and obstacles["measured_count"] > 0
            and obstacles["measured_count"] + obstacles["aabb_excluded"] == obstacles["pairs"],
            where, "couverture des paires de baseline incomplète")


def verify(report, raw, problem, scene, closure_path, where, *, required=False):
    explicit = report.get("schema") == SCHEMA
    require(explicit or not required, where, "reçu R1 bis remesuré requis, ancien reçu ambigu")
    require(report.get("finalized") is True and report.get("occurrence") == problem.target
            and report.get("root_sha256", problem.root_sha256) == problem.root_sha256
            and isinstance(report.get("inventory"), dict), where,
            "reçu natif de baseline finalisé, occurrence et scène identifiables requis")
    inventory = report["inventory"]
    target = inventory.get(problem.target, {})
    definition = raw["cable"]["definition"]
    require(target.get("visible") is True and target.get("definition") == definition, where,
            "définition native de baseline différente")
    for mesh in scene.meshes:
        row = inventory.get(mesh.occurrence, {})
        require(row.get("visible") is True and row.get("definition") == mesh.definition
                and row.get("brep_sha256") == mesh.brep_sha256
                and np.array_equal(row.get("matrix"), mesh.world_matrix.ravel()),
                where, f"obstacle de la baseline incompatible avec la scène : {mesh.occurrence}")
    if not explicit:
        return

    scene_raw = raw["scene"]
    closure_hash = scene_raw["closure"]["sha256"]
    require(report.get("inputs_sha256") == {"problem": problem.source_sha256, "extract": scene.extract_sha256,
                                           "archive": scene.archive_sha256, "closure": closure_hash,
                                           "root": problem.root_sha256}
            and report.get("root_sha256") == problem.root_sha256 and report.get("definition") == definition
            and all(report.get(key) == scene_raw[key] for key in ("frame", "length_unit", "matrix_convention")),
            where, "empreintes, occurrence ou repère de la baseline différents")
    closure = read_json(closure_path, closure_hash)
    handoff = read_json(D0_HANDOFF)
    ref = handoff["inventory"]["full"]
    frozen = read_json(authority.check_ref(ref), ref["sha256"])
    require(closure["root"] == scene_raw["entry"]
            and closure["root_sha256"] == frozen["root_sha256"] == problem.root_sha256
            and report["source_files_verified"] == len(closure["files"])
            and report["sources_unchanged"] is True
            and report["documents"] == len(closure["native_paths"]) == frozen["loaded_documents"]
            and report["xlinks"] == len(closure["xlinks"])
            and report["native_paths"] == len(inventory) == frozen["counts"]["paths"]
            and report["visible_solids"] == frozen["counts"]["solids"],
            where, "couverture ou identité de fermeture D.0 différente")
    file = definition.split("#")[0]
    source_files = [row for row in closure["files"] if row["path"] == file]
    require(len(source_files) == 1 and report["file"] == file
            and report["file_sha256"] == source_files[0]["copy_sha256"],
            where, "empreinte de la définition différente de la fermeture")
    verify_inventory(inventory, definition, report["file_sha256"], problem.target, scene_raw["entry"], frozen, where)
    mapping = report["native_mapping"]
    require(mapping["excluded_target"] == problem.target and mapping["occurrences"] == len(inventory)
            and mapping["resolved_xlinks"] == report["xlinks"]
            and mapping["visible_solids_including_target"] == report["visible_solids"]
            and mapping["mesh_occurrences"] == len(scene.meshes)
            and mapping["spatially_excluded_occurrences"] + len(scene.meshes) == report["visible_solids"] - 1
            and mapping["strict_aabb_filter_verified"] is True and mapping["reference_mapping_verified"] is True
            and mapping["excluded_cannot_reach_admissible_centers"] is True,
            where, "filtrage de l'extraction différent de la couverture native")
    require(type(report["full_receipt"]["bytes"]) is int and report["full_receipt"]["bytes"] > 0,
            where, "taille du reçu natif source absente")
    digest(report["full_receipt"].get("sha256"), where)
    verify_values(report, raw, problem, where)
