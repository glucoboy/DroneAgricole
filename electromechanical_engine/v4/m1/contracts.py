"""Capacités du routage statique, invariants et classement des mesures."""

from dataclasses import asdict, dataclass
import math
from pathlib import PurePosixPath
import re

from ..m0.inputs import digest, quantity, read_hashed_json, reference_path, require, scalar


INVARIANTS = {
    "Ports et axes CAO fixes": "fixed_ports",
    "Connectivité et occurrences fixes": "fixed_connectivity",
    "Câble natif continu, un solide valide": "one_continuous_solid",
    "Équipements, protections et composants OEM intacts": "immutable_obstacles",
}
SERVICE = "rectilinear_service_plus_z"
RAW_UART = "preserve_isolated_raw_uart"
HISTORICAL_SUPPORTS = "inherited_unattached_cad_supports"
COMPOSITE_UART = (
    "BMS UART brut distinct de l’USB, TX/RX et référence conservés.",
    "Appuis CAO hérités sans attache native au câble.",
)
CLAUSES = {
    "fixed_ports": ("geometry", "IMPÉRATIVE", "mesures des terminaux et contrôle des ports après réouverture"),
    "fixed_connectivity": ("identity", "IMPÉRATIVE", "inventaire des occurrences et propriétés natives persistées"),
    "one_continuous_solid": ("geometry", "IMPÉRATIVE", "contrôle natif de l’axe et du solide rouverts"),
    "immutable_obstacles": ("identity", "IMPÉRATIVE", "fermeture XLink et comparaison des occurrences hors cible"),
    SERVICE: ("geometry", "IMPÉRATIVE", "preuves continues et mesure native des gabarits gelés"),
    RAW_UART: ("connectivity", "IMPÉRATIVE", "réconciliation registre-inventaire et propriétés natives avant/après"),
    HISTORICAL_SUPPORTS: ("description", "HÉRITÉE", "classification P0-C, graphe et absence d’attache du Wire"),
}


@dataclass(frozen=True)
class Metric:
    unit: str
    direction: int
    aliases: tuple[str, ...]
    numerical_source: str
    native_source: str
    requires_service: bool = False


METRICS = {
    "axis_length_mm": Metric("mm", -1, (), "route.axis_length_mm", "axis.length_mm"),
    "max_solid_z_mm": Metric("mm", -1, ("max_z_mm",), "route.max_solid_z_mm", "max_solid_z_mm"),
    "max_axis_z_mm": Metric("mm", -1, (), "route.max_axis_z_mm", "max_axis_z_mm"),
    "minimum_obstacle_clearance_mm": Metric(
        "mm", 1, (), "nominal.solid_lower_mm", "obstacles.minimum_clearance_mm sans inconnue"),
    "service_clearance_mm": Metric(
        "mm", 1, (), "minimum(nominal.service_lower_mm)", "minimum des gardes BRep des gabarits du nominal", True),
}
PRIMARY = {
    name: (metric, METRICS[metric].direction)
    for name, metric in {
        "maximize_min_service_clearance": "service_clearance_mm",
        "minimize_axis_length": "axis_length_mm",
        "minimize_max_z": "max_solid_z_mm",
    }.items()
}
SECONDARY = {alias: key for key, spec in METRICS.items() for alias in (key, *spec.aliases)}


def invariant_clauses(data):
    invariants = data["constraints"]["invariants"]
    require(isinstance(invariants, list) and all(isinstance(item, str) for item in invariants),
            "constraints.invariants", "liste de règles sémantiques attendue")
    legacy_service = f"Balayage rectiligne +Z du gabarit de service dans le périmètre {data['cable']['id']}"
    aliases = {**INVARIANTS, legacy_service: SERVICE}
    compound = " ".join(COMPOSITE_UART)
    clauses = []
    for index, text in enumerate(invariants):
        meanings = zip(COMPOSITE_UART, (RAW_UART, HISTORICAL_SUPPORTS), strict=True) if text == compound else (
            (text, aliases.get(text, text)),)
        clauses.extend((index, text, part, semantic) for part, semantic in meanings)
    semantics = [row[3] for row in clauses]
    allowed = CLAUSES.keys() - ({SERVICE} if not data["forbidden_volumes"]["value"] else set())
    require(set(semantics) <= allowed and len(semantics) == len(set(semantics)),
            "constraints.invariants", "invariant inconnu, incompatible ou répété")
    return clauses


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
    invariant_clauses(data)
    objectives = data["objectives"]
    primary = objectives["primary"]
    secondary = objectives["secondary"]
    require(set(objectives) == {"primary", "secondary", "minimum_gain"} and isinstance(primary, str) and primary in PRIMARY
            and isinstance(secondary, list) and all(isinstance(key, str) and key in SECONDARY for key in secondary),
            "objectives", "objectif non pris en charge")
    secondary = tuple(SECONDARY[key] for key in secondary)
    require(len(secondary) == len(set(secondary)), "objectives.secondary", "objectif secondaire dupliqué")
    require(volumes or not any(METRICS[key].requires_service for key in (PRIMARY[primary][0], *secondary)),
            "objectives", "objectif de service sans volume de service")
    gain = scalar(quantity(objectives, "minimum_gain", "mm", "objectives"), "objectives.minimum_gain")
    return primary, secondary, gain


def evidence_json(workspace, path, expected=None):
    path = reference_path(path, "invariant.evidence")
    source = workspace / path
    require(source.resolve() == source, path, "source de preuve hors du référentiel")
    data, observed = read_hashed_json(source, expected)
    return data, {"path": path, "sha256": observed}


def unique_record(records, ident, where):
    matches = [row for row in records if row["id"] == ident]
    require(len(matches) == 1, where, f"identité absente ou ambiguë : {ident}")
    return matches[0]


def uart_evidence(data, workspace):
    cable = data["cable"]
    ident = cable["id"]
    authority = data["physical_sources"]["authority"]
    require(isinstance(authority, str), "invariant.evidence", "autorité source requise")
    path, _, pointer = authority.partition("#")
    locator = re.fullmatch(r"/candidates/(0|[1-9][0-9]*)", pointer)
    require(locator is not None, "invariant.evidence", "pointeur de classification non pris en charge")
    handoff, handoff_ref = evidence_json(workspace, PurePosixPath(path).with_name("handoff.json").as_posix())
    record = [row for row in handoff["artifacts"] if row["path"] == path]
    require(len(record) == 1, "invariant.evidence", "classification absente du handoff d’origine")
    physical, authority_ref = evidence_json(workspace, path, record[0]["sha256"])
    index = int(locator[1])
    require(index < len(physical["candidates"]), "invariant.evidence", "classification introuvable")
    classified = physical["candidates"][index]
    require((classified["id"], classified["logical"], classified["bom"]) ==
            (ident, cable["logical_id"], cable["bom_id"]), "invariant.evidence", "identité de classification différente")
    require((physical["configuration"], physical["dock"]) ==
            (data["configuration"]["id"], data["configuration"]["dock"]),
            "invariant.evidence", "configuration de classification différente")
    authorities = physical["authorities"]
    graph_ref = cable["physical_graph"]
    require(authorities["refonte_physical_graph"] == graph_ref["path"],
            "invariant.evidence", "graphe physique différent de l’autorité")
    graph, graph_ref = evidence_json(workspace, graph_ref["path"], graph_ref["sha256"])
    graph_route = unique_record(graph["routes"], ident, "invariant.evidence.graph")
    inventory, inventory_ref = evidence_json(workspace, authorities["refonte_physical_mapping"])
    mapped = unique_record(inventory["routes"], ident, "invariant.evidence.inventory")
    file, object_name = cable["definition"].split("#")
    assembly, link_name = mapped["assembly_occurrence"].split("#")
    occurrence_suffix = f"/{PurePosixPath(assembly).stem}/{link_name}/{object_name}"
    expected_supports = classified["HÉRITÉE"].partition(",")[0].split("/")
    require(graph_route["objet"] == mapped["native_object"] == object_name
            and graph_route["fichier"] == mapped["native_path"]
            and file.endswith("/" + mapped["native_path"])
            and cable["occurrence"].endswith(occurrence_suffix)
            and mapped["connection_ids"] == [cable["logical_id"]]
            and mapped["bom_harness_ids"] == [cable["bom_id"]],
            "invariant.evidence", "liaison physique, occurrence ou définition contradictoire")
    imperative = classified["IMPÉRATIVE"]
    require(all(token in imperative for token in ("UART brut", "TX/RX", "retour de référence", "séparation"))
            and len(expected_supports) == len(set(expected_supports)) > 0
            and expected_supports == graph_route["support_documente"] == mapped["retention_candidates"]
            and graph_route["appuis"] == mapped["candidate"]["appuis"]
            and set(graph_route["appuis"]) <= {f"{item}_Guide" for item in expected_supports}
            and not any(re.search(rf"\b{re.escape(item)}\b", imperative) for item in expected_supports),
            "invariant.evidence", "appui impératif, contradictoire ou de statut inconnu")
    register, register_ref = evidence_json(workspace, authorities["logical_graph"])
    line = unique_record(register["connections"], cable["logical_id"], "invariant.evidence.register")
    usb = [row for row in register["connections"] if row["from"] == line["to"]
           and row["type"] == "USB diagnostic isolé" and row["id"] != line["id"]]
    require(line["type"] == "UART isolé" and line["conductor_count"] == 3
            and line["ground_domain"] == "BAT_MOINS_BRUT_ISOLE"
            and all(token in line["pins"] for token in
                    ("RXD_BMS←TXD_ISO", "TXD_BMS→RXD_ISO", "GND=B−brut", "VDD NC"))
            and len(usb) == 1 and usb[0]["to"] != line["from"]
            and "aucun fil5VTTL ni VDD_BMS raccordé" in usb[0]["pins"],
            "invariant.evidence", "TX/RX, référence ou séparation UART/USB non démontrés")
    return {
        "sources": {"classification": {**authority_ref, "pointer": pointer}, "handoff": handoff_ref,
                    "physical_graph": graph_ref, "physical_inventory": inventory_ref, "register": register_ref},
        "identity": {"cable_id": ident, "bom_id": cable["bom_id"], "logical_id": cable["logical_id"],
                     "occurrence": cable["occurrence"], "definition": cable["definition"]},
        "connectivity": {"uart": line, "separate_usb": usb[0]},
        "historical_supports": [{"id": name, "classification": "HÉRITÉE"} for name in expected_supports],
        "historical_guides": graph_route["appuis"],
    }


def normalization(data, source_sha256, workspace):
    """Interprète les clauses en conservant texte original, preuve et décision."""
    digest(source_sha256, "invariant.source_sha256")
    primary, secondary, _ = capabilities(data)
    clauses = invariant_clauses(data)
    extra = {RAW_UART, HISTORICAL_SUPPORTS}
    evidence = uart_evidence(data, workspace) if any(row[3] in extra for row in clauses) else None
    trace = []
    for index, original, part, semantic in clauses:
        kind, classification, checker = CLAUSES[semantic]
        proof = ({"kind": "static_authorities", "ref": "#/uart_and_support_evidence"}
                 if semantic in extra else {"kind": "input_and_native_receipts"})
        trace.append({"source": f"#/constraints/invariants/{index}", "original": original, "clause": part,
                      "type": kind, "classification": classification, "semantic": semantic,
                      "checker": checker, "proof": proof,
                      "decision": "réception impérative" if classification == "IMPÉRATIVE"
                      else "description conservée, obstacles fixes et aucun passage imposé"})
    return {"schema": "v4.normalized-routing-contract/1", "source_sha256": source_sha256,
            "invariants": trace, "uart_and_support_evidence": evidence,
            "metrics_in_rank_order": [{"name": key, **asdict(METRICS[key]), "aliases": list(METRICS[key].aliases)}
                                      for key in (PRIMARY[primary][0], *secondary)]}


def verify_native_invariants(trace, cable, wire):
    """Relie les clauses spécialisées aux propriétés de l’occurrence native ouverte."""
    semantics = {row["semantic"] for row in trace["invariants"]}
    evidence = trace["uart_and_support_evidence"]
    observed = {}
    if RAW_UART in semantics:
        bom_id, function = cable.BOM_ID, cable.Fonction
        require(bom_id == evidence["identity"]["bom_id"] and
                all(token in function for token in ("UART brut BMS", "côté isolé", "aucune dérivation USB")),
                "invariant.native", "identité ou fonction UART native différente")
        observed.update(bom_id=bom_id, function=function)
    if HISTORICAL_SUPPORTS in semantics:
        supports = [name.strip() for name in cable.Supports.split(",")]
        attachments = (wire.Vrtx_start, wire.Vrtx_end, *(wire.AttachmentSupport or ()), *(wire.Vrtxs_mid or ()))
        attached = any(link is not None and link[0] is not None for link in attachments)
        require(supports == [row["id"] for row in evidence["historical_supports"]] and not attached,
                "invariant.native", "liste des appuis hérités différente ou attache native découverte")
        observed.update(supports=supports, wire_has_external_attachment=attached)
    return observed


def finite(value, metric):
    require(type(value) in (float, int) and math.isfinite(value), metric, "mesure finie requise")
    return value


def measured_value(data, report, metric):
    require(metric in METRICS, metric, "métrique inconnue")
    if metric == "axis_length_mm":
        value = report.get("axis_length_mm", report.get("axis", {}).get("length_mm"))
    elif metric == "max_solid_z_mm":
        # Le champ historique P0-C bis porte sur le solide si le rapport
        # contient la mesure BRep, contrairement au plan M1 historique.
        value = report.get(metric, report.get("max_z_mm") if "solid" in report else None)
    elif metric == "max_axis_z_mm":
        value = report.get(metric)
    elif metric == "minimum_obstacle_clearance_mm":
        obstacles = report.get("obstacles", {})
        projected = report.get("schema") == "v4.r1-bis-native-baseline/1"
        measured = obstacles.get("measured", {})
        count = obstacles.get("measured_count") if projected else len(measured)
        excluded = obstacles.get("aabb_excluded")
        require(type(excluded) is int and excluded >= 0 and type(count) is int and count > 0
                and obstacles.get("pairs") == count + excluded
                and not obstacles.get("unknown") and all("unknown" not in row for row in measured.values()),
                metric, "couverture native indéterminée")
        value = obstacles.get("minimum_clearance_mm")
        if not projected:
            require(value == min(finite(row.get("clearance_mm"), metric) for row in measured.values()),
                    metric, "minimum de garde incohérent")
    else:
        boxes = {box["id"] for box in data["forbidden_volumes"]["value"]}
        service = report.get("scenarios", {}).get("nominal", {}).get("service_volumes", {})
        require(boxes and service.keys() == boxes and all("unknown" not in row for row in service.values()),
                metric, "mesures de service nominales incomplètes")
        value = min(scalar(row.get("clearance_mm"), metric) for row in service.values())
    return finite(value, metric)


def candidate_rank(route, nominal, primary, secondary):
    """Classe uniquement un résultat nominal admissible, sans tolérance de rang."""
    if nominal["state"] != "FREE":
        return None
    ordered = PRIMARY[primary][0], *secondary
    values = {}
    for metric in ordered:
        if metric == "minimum_obstacle_clearance_mm":
            value = nominal.get("solid_lower_mm")
        elif metric == "service_clearance_mm":
            services = nominal.get("service_lower_mm", {})
            value = min(finite(row, metric) for row in services.values()) if services else None
        else:
            value = route.get(metric)
        values[metric] = finite(value, metric)
    return {"values_mm": values, "signed": [METRICS[key].direction * values[key] for key in ordered]}


def objective(data, baseline):
    primary, secondary, gain = capabilities(data)
    metric, direction = PRIMARY[primary]
    return primary, measured_value(data, baseline, metric) + direction * gain, secondary


def compare_native(data, baseline, candidate):
    """Compare des BRep avec le même objectif et les mêmes scénarios."""
    primary, secondary, minimum_gain = capabilities(data)
    metric, direction = PRIMARY[primary]
    baseline_value = measured_value(data, baseline, metric)
    candidate_value = measured_value(data, candidate, metric)
    gain = direction * (candidate_value - baseline_value)
    tol = data["constraints"]["distance_tolerance_mm"]["value"]
    nominal = candidate["scenarios"]["nominal"]["pass"]
    require(type(nominal) is bool, "candidate.nominal", "verdict natif nominal requis")
    native_secondary = [{"metric": key, "baseline_mm": measured_value(data, baseline, key),
                         "candidate_mm": measured_value(data, candidate, key)} for key in secondary]
    return {"primary": primary, "metric": metric, "baseline_mm": baseline_value,
            "candidate_mm": candidate_value, "gain_mm": gain, "minimum_gain_mm": minimum_gain,
            "secondary": native_secondary, "nominal_pass": nominal, "admissible": nominal and gain >= minimum_gain - tol}
