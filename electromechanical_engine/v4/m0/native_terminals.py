"""Mesure OCCT des cylindres terminaux du contrat public, en repère global."""

import math

from . import native_probe as probe


native = probe.native
require = probe.require
value = probe.value


def cylinder_bounds(base, tip, direction, radius):
    # Extrema coordonnée par coordonnée d'un disque normal à l'axe,
    # translaté sur l'intervalle fermé du segment.
    extent = [radius * math.sqrt(max(0.0, 1 - u**2)) for u in direction]
    return [[min(a, b) - r for a, b, r in zip(base, tip, extent, strict=True)],
            [max(a, b) + r for a, b, r in zip(base, tip, extent, strict=True)]]


def closest(query, bounds, obstacles, excluded_bounds, base, direction, tolerance, start, *, cylinder=False):
    """Distance d'ensemble et recouvrement volumétrique, par solide natif."""
    nearest = None
    best = math.inf
    overlaps = []
    ordered = sorted(obstacles, key=lambda item: probe.box_gap(bounds, item.bounds))
    for obstacle in ordered:
        gap = probe.box_gap(bounds, obstacle.bounds)
        if gap > best + tolerance:
            break
        probe.budget(start)
        distance, positions, _ = query.distToShape(obstacle.shape)
        identity = {"occurrence": obstacle.occurrence, "solid_index": obstacle.index}
        require(math.isfinite(distance) and distance >= 0 and positions,
                f"Distance terminale OCCT indéterminée : {identity}")
        if cylinder and gap <= tolerance:
            common = query.common(obstacle.shape)
            require(common.isNull() or common.isValid(), f"Intersection terminale invalide : {identity}")
            volume = 0.0 if common.isNull() else common.Volume
            require(math.isfinite(volume) and volume >= 0, f"Volume terminal invalide : {identity}")
            if volume > 0:
                overlaps.append(dict(identity, volume_mm3=volume))
                # OCCT renvoie zéro sur l'intersection et sur l'inclusion.
                require(distance <= tolerance, f"Distance et intersection incohérentes : {identity}")
        if distance < best:
            best = distance
            a, b = min(positions, key=lambda pair: abs((pair[0] - pair[1]).Length - distance))
            require(all(math.isfinite(coord) for point in (a, b) for coord in point)
                    and abs((a - b).Length - distance) <= 2 * tolerance,
                    f"Couple de points terminal inconnu : {identity}")
            nearest = dict(identity, query_point_mm=tuple(a), obstacle_point_mm=tuple(b),
                           longitudinal_mm=(a - base).dot(direction))
    require(nearest is not None, "Aucun solide natif disponible pour le terminal")
    excluded = min((probe.box_gap(bounds, limits) for limits in excluded_bounds), default=math.inf)
    result = {"set_mm": best, "nearest": nearest,
              "lower_bound_mm": max(0.0, min(best, excluded) - tolerance),
              "upper_bound_mm": best + tolerance,
              "excluded_aabb_lower_bound_mm": excluded if math.isfinite(excluded) else None,
              "min_certified_over_excluded": excluded > best + tolerance}
    if cylinder:
        result.update(intersections=overlaps,
                      intersection_volume_max_mm3=max((item["volume_mm3"] for item in overlaps), default=0.0))
    return result


def clearance_state(measurement, required, volume_tolerance):
    if (measurement.get("intersection_volume_max_mm3", 0.0) > volume_tolerance
            or measurement["upper_bound_mm"] < required):
        return "BLOCKED"
    if measurement["lower_bound_mm"] > 0 and measurement["lower_bound_mm"] >= required:
        return "FREE"
    return "UNKNOWN"


def sweep_evidence(axis, base, direction, radius, length, volume_tolerance):
    """Rejoue l'appel du constructeur ArchCable sur la droite du contrat."""
    wire = native.Part.Wire([axis])
    profile = native.Part.Wire([native.Part.makeCircle(radius, base, direction)])
    sweep = wire.makePipeShell([profile], True, False, 2)
    faces = sorted(face.Surface.TypeId for face in sweep.Faces)
    expected_volume = math.pi * radius**2 * length
    require(sweep.isValid() and len(sweep.Solids) == 1
            and faces == ["Part::GeomCylinder", "Part::GeomPlane", "Part::GeomPlane"]
            and abs(sweep.Volume - expected_volume) <= volume_tolerance,
            "Le balayage circulaire de la droite ne produit pas le cylindre attendu")
    return {"solid_count": len(sweep.Solids), "face_types": faces, "volume_mm3": sweep.Volume}


def measure_terminals(problem, obstacles, excluded_bounds, start):
    """Mesure les deux terminaux fixes et les services de chaque scénario."""
    parameters = problem["cable_parameters"]
    radius = value(parameters, "outer_diameter_mm") / 2
    base_margin = value(parameters, "obstacle_clearance_mm")
    distance_tolerance = value(problem["constraints"], "distance_tolerance_mm")
    volume_tolerance = value(problem["constraints"], "volume_tolerance_mm3")
    position_tolerance = value(problem["constraints"], "position_tolerance_mm")
    domain = value(problem["scene"], "domain_box_mm")
    service_parts = probe.service_boxes(problem)
    terminals = []
    for port in problem["cable"]["ports"]:
        origin = value(port, "position_mm")
        outward = value(port, "outward_axis")
        length = value(port, "terminal_straight_min_mm")
        require(abs(math.hypot(*outward) - 1) <= 1e-8, "Axe terminal non unitaire")
        tip = probe.point_offset(origin, outward, length)
        axis, (base, end) = probe.make_query(origin, tip)
        direction = (end - base) / (end - base).Length
        cylinder = native.Part.makeCylinder(radius, length, base, direction)
        require(cylinder.isValid() and len(cylinder.Solids) == 1, "Cylindre terminal natif invalide")
        swept = sweep_evidence(axis, base, direction, radius, length, volume_tolerance)
        exact_bounds = cylinder_bounds(origin, tip, tuple(direction), radius)
        # La bornitude du domaine est celle du solide complet, faces incluses.
        domain_gap = min(min(a - lo, hi - b) for a, b, lo, hi in zip(*exact_bounds, *domain, strict=True))
        domain_state = ("FREE" if domain_gap >= position_tolerance
                        else "BLOCKED" if domain_gap < -position_tolerance else "UNKNOWN")
        axis_extents = native.bounds(axis)
        # Conserver aussi la boîte native (avec tolérances) pour les exclusions.
        cylinder_extents = native.bounds(cylinder)

        def measure(parts, excluded):
            return (closest(axis, axis_extents, parts, excluded, base, direction, distance_tolerance, start),
                    closest(cylinder, cylinder_extents, parts, excluded, base, direction,
                            distance_tolerance, start, cylinder=True))

        axis_solids, cylinder_solids = measure(obstacles, excluded_bounds)
        scenarios = {}
        for scenario in problem["scenarios"]:
            key = scenario["id"]
            solid_margin = scenario.get("obstacle_clearance_mm", {"value": base_margin})["value"]
            service_margin = value(scenario, "service_clearance_mm") if service_parts[key] else 0.
            states = {"domain": domain_state,
                      "solid": clearance_state(cylinder_solids, solid_margin, volume_tolerance)}
            services = {}
            for name, parts in service_parts[key].items():
                axis_service, cylinder_service = measure(parts, ())
                state = clearance_state(cylinder_service, service_margin, volume_tolerance)
                services[name] = {"axis": axis_service, "cylinder": cylinder_service, "state": state}
                states[name] = state
            state = "BLOCKED" if "BLOCKED" in states.values() else "UNKNOWN" if "UNKNOWN" in states.values() else "FREE"
            scenarios[key] = {"solid_clearance_required_mm": solid_margin,
                              "service_clearance_required_mm": service_margin,
                              "capsule_axis_solid_state": clearance_state(axis_solids, radius + solid_margin,
                                                                          volume_tolerance),
                              "services": services, "state": state,
                              "causes": {name: status for name, status in states.items() if status != "FREE"}}
        terminals.append({"port_id": port["id"], "position_mm": origin, "outward_axis": outward, "straight_mm": length,
                          "tip_mm": tip, "radius_mm": radius, "axis_solids": axis_solids,
                          "cylinder_solids": cylinder_solids, "native_sweep": swept,
                          "domain": {"state": domain_state, "bounds_mm": exact_bounds, "clearance_mm": domain_gap},
                          "scenarios": scenarios})
    return {"model": "oriented_flat_cylinder", "length_unit": "mm", "frame": "assembly_root",
            "tolerances": {"distance_mm": distance_tolerance, "volume_mm3": volume_tolerance,
                           "position_mm": position_tolerance},
            "terminals": terminals}
