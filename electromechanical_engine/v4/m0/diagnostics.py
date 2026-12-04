"""Composantes des grilles et accès locaux, sur le modèle de recherche M0."""

from dataclasses import asdict

import numpy as np
from scipy.ndimage import label

from .geometry import CAUSES, State


def cause_counts(arrays, scenarios):
    counts = {}
    for scenario in scenarios:
        sid = scenario.id
        counts[sid] = {}
        for state_key, cause_key in (("state", "cause"), ("center_state", "center_cause")):
            state = arrays[f"{sid}_{state_key}"]
            bits = arrays[f"{sid}_{cause_key}"]
            counts[sid][state_key] = {
                result.name: {name: int(np.count_nonzero((state == result) & ((bits & bit) != 0)))
                              for bit, name in CAUSES.items() if bit != 16}
                for result in (State.UNKNOWN, State.BLOCKED)}
    return counts


def terminal_components(space, arrays, scenario, state_key, search_radius_mm=2, max_links=12):
    axes = tuple(arrays[key] for key in "xyz")
    # La structure SciPy par défaut ne relie que par une face, selon les 6 voisins.
    labels, count = label(arrays[f"{scenario}_{state_key}"] == State.FREE)
    sizes = np.bincount(labels.ravel())
    ports = {}
    reached = []
    for port in space.problem.ports:
        tip = port.position_mm + port.straight_mm * port.outward_axis
        subregion = tuple(slice(axis.searchsorted(x - search_radius_mm), axis.searchsorted(x + search_radius_mm,
                                                                                          side="right"))
                          for axis, x in zip(axes, tip, strict=True))
        indices = np.argwhere(labels[subregion] != 0) + [part.start for part in subregion]
        p = np.column_stack([axis[index] for axis, index in zip(axes, indices.T, strict=True)])
        distances = np.linalg.norm(p - tip, axis=1)
        local = np.flatnonzero(distances <= search_radius_mm)
        neighbors = local[np.argsort(distances[local], kind="stable")[:max_links]]
        connected = set()
        link_counts = dict.fromkeys((state.name for state in State), 0)
        for i in neighbors:
            result = space.segment_query(tip, p[i], scenario, max_samples=129)
            link_counts[result.state.name] += 1
            if result.state == State.FREE:
                connected.add(int(labels[tuple(indices[i])]))
        ports[port.id] = {"nearby_centers": len(local), "capsule_links_tested": link_counts,
                          "components_reached": sorted(connected),
                          "reachable_centers_in_graph": sum(int(sizes[index]) for index in connected)}
        reached.append(connected)
    return {"components": count, "largest_component_centers": int(sizes[1:].max(initial=0)),
            "search_radius_mm": search_radius_mm, "max_links_per_tip": max_links, "ports": ports,
            "shared_components": sorted(reached[0] & reached[1])}


def connectivity(space, arrays):
    return {scenario.id: {kind: terminal_components(space, arrays, scenario.id, kind)
                          for kind in ("state", "center_state")}
            for scenario in space.problem.scenarios}


def terminal_interfaces(space):
    interfaces = []
    for port in space.problem.ports:
        tip = port.position_mm + port.straight_mm * port.outward_axis
        scenarios = {}
        for scenario in space.problem.scenarios:
            sid = scenario.id
            scenarios[sid] = {"native_terminal": asdict(space.terminal_query(port.id, sid)),
                              "tip": asdict(space.point_query(tip, sid)),
                              "straight_1mm_model_join": asdict(space.terminal_join_query(port.id, sid, straight_mm=1))}
        interfaces.append({"port": port.id, "tip_mm": tip, "scenarios": scenarios})
    return interfaces
