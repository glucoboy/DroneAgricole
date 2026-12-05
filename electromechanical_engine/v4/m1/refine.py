"""Reprise locale des retraits et des gardes sur un squelette calculé."""

from collections import deque

import numpy as np

from .fillets import FilletError, fillet


def repair(points, problem, limit=24):
    """Ajuste les intersections du Wire en réponse à un retrait incompatible."""
    pending = deque([points])
    visited = set()
    while pending and len(visited) < limit:
        candidate = pending.popleft()
        key = candidate.tobytes()
        if key in visited:
            continue
        visited.add(key)
        try:
            fillet(candidate, problem, radius_mm=problem.minimum_bend_radius_mm + 1e-9)
        except FilletError as error:
            if error.code != "retraits_incompatibles":
                continue
            i = error.index
            j = len(candidate) - 2
            if i in (0, j):
                side = int(i == j)
                port = problem.ports[side]
                index = 1 if side == 0 else j
                first = np.linalg.norm(candidate[index] - port.position_mm)
                delta = max(.25, 1.2 * (error.required_mm - error.available_mm))
                if first + delta <= port.straight_mm + 18.:
                    changed = candidate.copy()
                    changed[index] += delta * port.outward_axis
                    pending.append(changed)
            # Deux alternatives correspondent aux deux congés qui se partagent
            # le segment trop court. Les points axiaux ne sont jamais retirés.
            for index in (i, i + 1):
                if 2 <= index < j:
                    pending.append(np.delete(candidate, index, axis=0))
        else:
            yield candidate


def polish(route, problem, score_route, score, *, steps=(1.5, .65, .25)):
    """Recherche locale autour des intersections, ports et rayons fixes."""
    current = route
    for step in steps:
        for _ in range(2):
            before = current
            polygon = current["wire_points_mm"]
            best_score = score(current)
            for i in range(1, len(polygon) - 1):
                if i == 1:
                    directions = (problem.ports[0].outward_axis,)
                elif i == len(polygon) - 2:
                    directions = (problem.ports[1].outward_axis,)
                else:
                    directions = np.eye(3)
                for direction in directions:
                    for sign in (-1, 1):
                        proposal = polygon.copy()
                        proposal[i] += sign * step * direction
                        result = score_route(proposal)
                        if result is not None and score(result) > best_score:
                            current, best_score = result, score(result)
            if before is current:
                break
    return current
