"""Capacités du routage statique et métriques communes aux mesures."""

import math

from ..m0.inputs import quantity, require, scalar


INVARIANTS = {
    "Ports et axes CAO fixes": "fixed_ports",
    "Connectivité et occurrences fixes": "fixed_connectivity",
    "Câble natif continu, un solide valide": "one_continuous_solid",
    "Équipements, protections et composants OEM intacts": "immutable_obstacles",
}
SERVICE = "rectilinear_service_plus_z"
PRIMARY = {
    "maximize_min_service_clearance": ("service_clearance_mm", 1),
    "minimize_axis_length": ("axis_length_mm", -1),
    "minimize_max_z": ("max_solid_z_mm", -1),
}
SECONDARY = {"axis_length_mm": "axis_length_mm", "max_solid_z_mm": "max_solid_z_mm",
             "max_z_mm": "max_solid_z_mm", "max_axis_z_mm": "max_axis_z_mm"}


def capabilities(data):
    rules = data["constraints"]
    require(set(data) == {"schema", "case_id", "configuration", "scene", "cable", "constraints",
                          "cable_parameters", "forbidden_volumes", "scenarios", "objectives", "physical_sources"},
            "problem", "champs hors du problème de routage statique")
    scene = data["scene"]
    require(set(scene) == {"id", "entry", "root_sha256", "closure", "frame", "length_unit",
                           "matrix_convention", "obstacle_selection", "domain_box_mm", "preferred_corridors"}
            and scene["preferred_corridors"] == [], "scene", "corridors ou scène dynamique non pris en charge")
    supported = {"invariants", "allowed_contacts", "retentions", "length_bounds_mm", "position_tolerance_mm",
                 "angle_tolerance_deg", "distance_tolerance_mm", "volume_tolerance_mm3"}
    require(set(rules) == supported and rules["allowed_contacts"] == rules["retentions"] == []
            and rules["length_bounds_mm"]["value"] is None,
            "constraints", "contacts, retenues, longueur imposée ou autres contraintes non pris en charge")
    require(set(data["cable_parameters"]) == {"outer_diameter_mm", "minimum_bend_radius_mm", "obstacle_clearance_mm"},
            "cable_parameters", "paramètre de câble non pris en charge")
    require(set(data["cable"]) == {"id", "occurrence", "definition", "logical_id", "bom_id",
                                  "physical_graph", "ports"}
            and all(set(port) == {"id", "position_mm", "outward_axis", "terminal_straight_min_mm"}
                    for port in data["cable"]["ports"]),
            "cable", "caractéristiques de liaison ou de port non prises en charge")
    volumes = data["forbidden_volumes"]["value"]
    require(all(set(box) == {"id", "origin_mm", "size_seated_mm", "direction"} for box in volumes),
            "forbidden_volumes", "seules les boîtes à balayage rectiligne sont prises en charge")
    require(all(set(row) <= {"id", "obstacle_clearance_mm", "service_travel_mm", "service_clearance_mm"}
                for row in data["scenarios"]) and sum(row["id"] == "nominal" for row in data["scenarios"]) == 1,
            "scenarios", "scénario nominal unique et statique attendu")
    legacy_service = f"Balayage rectiligne +Z du gabarit de service dans le périmètre {data['cable']['id']}"
    aliases = {**INVARIANTS, legacy_service: SERVICE}
    require(isinstance(rules["invariants"], list)
            and all(isinstance(item, str) for item in rules["invariants"]),
            "constraints.invariants", "liste de règles sémantiques attendue")
    semantics = [aliases.get(item, item) for item in rules["invariants"]]
    allowed = {*INVARIANTS.values(), *([SERVICE] if volumes else [])}
    require(set(semantics) <= allowed and len(semantics) == len(set(semantics)),
            "constraints.invariants", "invariant inconnu, incompatible ou répété")
    objectives = data["objectives"]
    primary = objectives["primary"]
    secondary = objectives["secondary"]
    require(set(objectives) == {"primary", "secondary", "minimum_gain"} and primary in PRIMARY
            and isinstance(secondary, list) and all(key in SECONDARY for key in secondary),
            "objectives", "objectif non pris en charge")
    secondary = tuple(SECONDARY[key] for key in secondary)
    require(len(secondary) == len(set(secondary)), "objectives.secondary", "objectif secondaire dupliqué")
    require(primary != "maximize_min_service_clearance" or volumes, "objectives.primary",
            "objectif de service sans volume de service")
    gain = scalar(quantity(objectives, "minimum_gain", "mm", "objectives"), "objectives.minimum_gain")
    return primary, secondary, gain


def finite(value, metric):
    require(type(value) in (float, int) and math.isfinite(value), metric, "mesure finie requise")
    return value


def measured_value(data, report, metric):
    if metric == "axis_length_mm":
        value = report.get("axis_length_mm", report.get("axis", {}).get("length_mm"))
    elif metric == "max_solid_z_mm":
        # Le champ historique P0-C bis porte sur le solide si le rapport
        # contient la mesure BRep, contrairement au plan M1 historique.
        value = report.get(metric, report.get("max_z_mm") if "solid" in report else None)
    else:
        boxes = {box["id"] for box in data["forbidden_volumes"]["value"]}
        service = report.get("scenarios", {}).get("nominal", {}).get("service_volumes", {})
        require(boxes and service.keys() == boxes, metric, "mesures de service nominales incomplètes")
        value = min(scalar(row["clearance_mm"], metric) for row in service.values())
    return finite(value, metric)


def objective(data, baseline):
    primary, secondary, gain = capabilities(data)
    metric, direction = PRIMARY[primary]
    return primary, measured_value(data, baseline, metric) + direction * gain, secondary


def compare_native(data, baseline, candidate):
    """Compare des BRep avec le même objectif et les mêmes scénarios."""
    primary, _, minimum_gain = capabilities(data)
    metric, direction = PRIMARY[primary]
    baseline_value = measured_value(data, baseline, metric)
    candidate_value = measured_value(data, candidate, metric)
    gain = direction * (candidate_value - baseline_value)
    tol = data["constraints"]["distance_tolerance_mm"]["value"]
    nominal = candidate["scenarios"]["nominal"]["pass"]
    require(type(nominal) is bool, "candidate.nominal", "verdict natif nominal requis")
    return {"primary": primary, "metric": metric, "baseline_mm": baseline_value,
            "candidate_mm": candidate_value, "gain_mm": gain, "minimum_gain_mm": minimum_gain,
            "nominal_pass": nominal, "admissible": nominal and gain >= minimum_gain - tol}
