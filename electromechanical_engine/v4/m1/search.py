"""A* sur centres de grille, puis propositions de polylignes cintrables."""

from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import combinations, product
from time import perf_counter

import numpy as np

from ..m0.geometry import State, box_distance


@dataclass
class Search:
    stop: str
    path: list[int]
    cost: float | None
    expansions: int
    states: int
    seconds: float


def astar(size, start, goal, edges, heuristic, *, max_expansions, deadline):
    """Les coûts sont fixes pendant une passe. h=0 donne l'oracle Dijkstra."""
    begun = perf_counter()
    costs = np.full(size, np.inf)
    parents = np.full(size, -1, dtype=np.int32)
    costs[start] = 0
    queue = [(heuristic[start], 0., start)]
    expansions = 0
    states = 1
    while queue:
        _, distance, current = heappop(queue)
        if distance != costs[current]:
            continue
        if current == goal:
            path = [goal]
            while path[-1] != start:
                path.append(int(parents[path[-1]]))
            return Search("path", path[::-1], distance, expansions, states, perf_counter() - begun)
        if expansions >= max_expansions or perf_counter() >= deadline:
            return Search("budget", [], None, expansions, states, perf_counter() - begun)
        expansions += 1
        for neighbor, cost in edges(current):
            candidate = distance + cost
            if candidate < costs[neighbor]:
                states += int(parents[neighbor] < 0 and neighbor != start)
                costs[neighbor] = candidate
                parents[neighbor] = current
                heappush(queue, (candidate + heuristic[neighbor], candidate, neighbor))
    return Search("no_discrete_path", [], None, expansions, states, perf_counter() - begun)


STEPS = tuple(step for step in product((-1, 0, 1), repeat=3) if any(step))


def voxel_links(allowed):
    """Chaque centre orthogonal intermédiaire doit appartenir au graphe.

    Ce contrôle de coin est discret. Les arêtes retenues restent à mesurer
    en continu, notamment lorsqu'une paroi est plus mince que le pas.
    """
    padded = np.pad(allowed, 1)
    links = np.zeros(allowed.shape, dtype=np.uint32)
    for bit, step in enumerate(STEPS):
        axes = [i for i, delta in enumerate(step) if delta]
        possible = allowed.copy()
        for count in range(1, len(axes) + 1):
            for subset in combinations(axes, count):
                slices = tuple(slice(1 + delta, 1 + delta + n) for delta, n in zip(
                    (d if i in subset else 0 for i, d in enumerate(step)), allowed.shape, strict=True))
                possible &= padded[slices]
        links[possible] |= np.uint32(1 << bit)
    return links


def propose_grid(arrays, problem, scenario, *, weight, optimism, service_target, feedback):
    """Modèle de proposition; aucun état accepté ici n'est une preuve BRep."""
    solid_margin = problem.cable_radius_mm + scenario.obstacle_clearance_mm
    surface = arrays["solid_surface_mm"]
    service = arrays[f"{scenario.id}_service_set_mm"]
    state = arrays[f"{scenario.id}_center_state"]
    allowed = (arrays["domain_slack_mm"] >= 0) & (
        service >= problem.cable_radius_mm + service_target)
    mesh_ok = (~arrays["inside_closed"]) & (surface >= solid_margin - optimism)
    allowed &= mesh_ok | (state == State.FREE)
    # Grandeur sans unité. Le coût d'une arête reste >= sa longueur en mm.
    pinch = np.clip((solid_margin + 2.5 - surface) / 2.5, 0, 2)
    weights = 1 + weight * pinch**2 + .03 * (state != State.FREE)
    coords = np.ix_(*(arrays[axis] for axis in "xyz"))
    for point in feedback:
        squared = sum((axis - value)**2 for axis, value in zip(coords, point, strict=True))
        # Retour souple autour d'un refus. Une capsule ne condamne pas une région.
        weights += 8 * np.exp(-squared / 4)
    return allowed, weights


def model_points(space, points, scenario, service_target):
    samples = space.sample(points)
    radius = space.problem.cable_radius_mm
    service = [box_distance(points, *bounds) for bounds in space.service_bounds(scenario.id).values()]
    service_slack = np.minimum.reduce(service) - radius - service_target if service else np.full(len(points), np.inf)
    solid = np.where(samples.inside, 0., samples.surface_mm)
    if samples.native_union_lower_mm is not None:
        solid = np.maximum(solid, samples.native_union_lower_mm)
    if samples.native_upper_mm is not None:
        solid = np.minimum(solid, samples.native_upper_mm)
    return np.column_stack((solid - radius - scenario.obstacle_clearance_mm,
                            service_slack, samples.domain_slack_mm))


def link_samples(a, b, step=.25):
    count = max(2, int(np.ceil(np.linalg.norm(b - a) / step)) + 1)
    return np.linspace(a, b, count)


def attachments(space, arrays, allowed, port, scenario, service_target, optimism, extension):
    tip = port.position_mm + port.straight_mm * port.outward_axis
    anchor = tip + extension * port.outward_axis
    fixed = model_points(space, link_samples(tip, anchor), scenario, service_target)
    if np.any(fixed < [-optimism, 0, 0]):
        return []
    axes = tuple(arrays[axis] for axis in "xyz")
    slices = tuple(slice(axis.searchsorted(p - 1.6), axis.searchsorted(p + 1.6, side="right"))
                   for axis, p in zip(axes, anchor, strict=True))
    bounds = np.array([s.start for s in slices])
    indices = np.argwhere(allowed[slices]) + bounds
    points = np.column_stack([axis[i] for axis, i in zip(axes, indices.T, strict=True)])
    lengths = np.linalg.norm(points - anchor, axis=1)
    largest_angle = min(np.deg2rad(120.), 2 * np.arctan(extension / space.problem.minimum_bend_radius_mm))
    aligned = ((points - anchor) @ port.outward_axis >= lengths * np.cos(largest_angle))
    picked = np.flatnonzero(aligned & (lengths > 1e-8) & (lengths <= 1.6))
    if not len(picked):
        return []
    samples = [link_samples(anchor, points[i]) for i in picked]
    measured = model_points(space, np.concatenate(samples), scenario, service_target)
    minima = np.minimum.reduceat(measured, np.cumsum([0, *(len(s) for s in samples[:-1])]), axis=0)
    return [(int(np.ravel_multi_index(tuple(indices[i]), allowed.shape)),
             port.straight_mm + extension + float(lengths[i]), anchor)
            for i, row in zip(picked, minima, strict=True) if np.all(row >= [-optimism, 0, 0])]


def lattice(space, arrays, scenario, *, weight, optimism, extension_min, service_target,
            feedback, deadline, max_expansions):
    allowed, weights = propose_grid(arrays, space.problem, scenario, weight=weight, optimism=optimism,
                                    service_target=service_target, feedback=feedback)
    # Les raccords exacts sont des arêtes du graphe, avec plusieurs longueurs
    # de prolongement possibles. Aucun port n'est projeté sur un centre.
    attachments_by_port = []
    for port in space.problem.ports:
        connected = {}
        for extension in (1., 2., 3., 4., 5., 6., 8., 10.):
            if extension < extension_min:
                continue
            for node, cost, anchor in attachments(space, arrays, allowed, port, scenario, service_target,
                                                  optimism, extension):
                if node not in connected or cost < connected[node][0]:
                    connected[node] = (cost, anchor)
        attachments_by_port.append(connected)
    starts, ends = attachments_by_port
    info = {"allowed_centers": int(allowed.sum()), "start_links": len(starts), "goal_links": len(ends)}
    if not starts or not ends:
        return Search("no_terminal_attachment", [], None, 0, 0, 0.), None, info

    shape = allowed.shape
    links = voxel_links(allowed).ravel()
    weights = weights.ravel()
    offsets = [int(np.dot(step, (shape[1] * shape[2], shape[2], 1))) for step in STEPS]
    spacing = float(arrays["x"][1] - arrays["x"][0])
    lengths = [float(spacing * np.linalg.norm(step)) for step in STEPS]
    start, goal = links.size, links.size + 1
    target = space.problem.ports[-1].position_mm
    coords = np.ix_(*(arrays[axis] for axis in "xyz"))
    heuristic = np.r_[np.sqrt(sum((axis - value)**2 for axis, value in zip(coords, target, strict=True))).ravel(),
                      np.linalg.norm(space.problem.ports[0].position_mm - target), 0.]

    def edges(node):
        if node == start:
            yield from ((neighbor, cost) for neighbor, (cost, _) in starts.items())
            return
        if node in ends:
            yield goal, ends[node][0]
        bits = int(links[node])
        while bits:
            flag = bits & -bits
            bits ^= flag
            index = flag.bit_length() - 1
            neighbor = node + offsets[index]
            yield neighbor, lengths[index] * .5 * (weights[node] + weights[neighbor])

    search = astar(goal + 1, start, goal, edges, heuristic,
                   max_expansions=max_expansions, deadline=deadline)
    if not search.path:
        return search, None, info
    indices = np.unravel_index(search.path[1:-1], shape)
    centers = np.column_stack([arrays[axis][idx] for axis, idx in zip("xyz", indices, strict=True)])
    return search, np.vstack((space.problem.ports[0].position_mm, starts[search.path[1]][1],
                              centers, ends[search.path[-2]][1], target)), info


def visibility(space, points, scenario, service_target, threshold, strategy):
    """Raccourcis continus dans le modèle de proposition, jamais un certificat."""
    # Garder les deux rayons de départ/arrivée exactement sur leurs axes.
    core = points[1:-1]
    radius = space.problem.minimum_bend_radius_mm
    ports = space.problem.ports
    extra = [np.linalg.norm(anchor - port.position_mm) - port.straight_mm
             for port, anchor in zip(ports, (core[0], core[-1]), strict=True)]
    cos_max = np.cos(2 * np.arctan(np.array(extra) / radius))
    edges = []
    for i in range(len(core) - 1):
        for j in range(i + 1, len(core)):
            chord = core[j] - core[i]
            length = np.linalg.norm(chord)
            if (i == 0 and chord @ ports[0].outward_axis < length * cos_max[0] - 1e-10
                    or j == len(core) - 1 and -chord @ ports[1].outward_axis < length * cos_max[1] - 1e-10):
                continue
            edges.append((i, j))
    visible = [[] for _ in core]
    for begin in range(0, len(edges), 256):
        batch = edges[begin:begin + 256]
        samples = [link_samples(core[i], core[j], .35) for i, j in batch]
        measured = model_points(space, np.concatenate(samples), scenario, service_target)
        minima = np.minimum.reduceat(measured, np.cumsum([0, *(len(s) for s in samples[:-1])]), axis=0)
        for (i, j), slack in zip(batch, minima, strict=True):
            if np.all(slack >= [threshold, -1e-9, -1e-9]):
                visible[i].append((j, float(np.linalg.norm(core[j] - core[i]))))
    n = len(core)
    costs = np.full(n, np.inf)
    successor = np.full(n, -1)
    costs[-1] = 0.
    for i in range(n - 2, -1, -1):
        for j, distance in visible[i]:
            cost = costs[j] + distance + strategy
            if cost < costs[i]:
                successor[i], costs[i] = j, cost
    if not np.isfinite(costs[0]):
        return None
    order = [0]
    while order[-1] < n - 1:
        order.append(int(successor[order[-1]]))
    return np.vstack((points[0], core[order], points[-1]))


def reduce_polyline(points, deviation):
    """Propose une autre segmentation du squelette si la visibilité échoue."""
    def indices(a, b):
        if b <= a + 1:
            return [a]
        chord = points[b] - points[a]
        u = points[a + 1:b] - points[a]
        denominator = chord @ chord
        t = np.clip(u @ chord / denominator, 0., 1.) if denominator else np.zeros(len(u))
        errors = np.linalg.norm(u - t[:, None] * chord, axis=1)
        i = int(np.argmax(errors))
        if errors[i] <= deviation:
            return [a]
        middle = a + 1 + i
        return indices(a, middle) + indices(middle, b)

    return points[[0, *indices(1, len(points) - 2), len(points) - 2, len(points) - 1]]
