"""Champ scalaire de voxels, sans discrétisation des orientations."""

import math
from time import perf_counter

import numpy as np

from .geometry import MAX_BATCH, State
from .inputs import require, scalar, unique_ids


MAX_CENTERS = 1_500_000
MAX_GRID_BYTES = 256 * 1024**2


def build_grid(geometry, resolution_mm, scenarios=None, *, domain_mm=None):
    """Construit les champs dans l'ordre x, y, z, avec les états du voxel entier."""
    resolution = scalar(resolution_mm, "resolution_mm", positive=True)
    if isinstance(scenarios, str):
        scenarios = [scenarios]
    chosen = geometry.problem.scenarios if scenarios is None else tuple(
        geometry.problem.scenario(key) for key in scenarios)
    unique_ids((f"{scenario.id}_{suffix}" for scenario in chosen
                for suffix in ("state", "center_state", "cause", "service_set_mm", "free_slack_mm")),
               "grid.scenario_fields")
    domain = geometry.problem.domain_mm if domain_mm is None else np.asarray(domain_mm, dtype=float)
    require(domain.shape == (2, 3) and np.all(domain[0] < domain[1])
            and np.all(domain[0] >= geometry.problem.domain_mm[0])
            and np.all(domain[1] <= geometry.problem.domain_mm[1]), "grid.domain_mm", "sous-domaine invalide")
    shape = tuple(math.ceil(float(extent) / resolution) for extent in domain[1] - domain[0])
    total = math.prod(shape)
    # 3 champs f32 + bool, puis états centre/volume, cause et deux champs f32 par scénario.
    output_bytes = total * (13 + 11 * len(chosen))
    require(total <= MAX_CENTERS and output_bytes <= MAX_GRID_BYTES,
            "grid", f"{total} centres et {output_bytes} octets au-delà du budget")
    axes = {}
    for axis, key in enumerate("xyz"):
        lower = domain[0, axis] + resolution * np.arange(shape[axis], dtype=float)
        upper = np.minimum(lower + resolution, domain[1, axis])
        axes[key] = (lower + upper) / 2
    fields = {
        "solid_surface_mm": np.empty(total, np.float32),
        "proxy_distance_mm": np.empty(total, np.float32),
        "inside_closed": np.empty(total, bool),
        "domain_slack_mm": np.empty(total, np.float32),
    }
    for scenario in chosen:
        for field in ("state", "center_state", "cause"):
            fields[f"{scenario.id}_{field}"] = np.empty(total, np.uint8)
        for field in ("service_set_mm", "free_slack_mm"):
            fields[f"{scenario.id}_{field}"] = np.empty(total, np.float32)
    half_diagonal = math.sqrt(3) * resolution / 2
    largest_batch_s = 0.0
    start = perf_counter()
    for begin in range(0, total, MAX_BATCH):
        end = min(begin + MAX_BATCH, total)
        offset = slice(begin, end)
        indices = np.unravel_index(np.arange(begin, end), shape)
        points = np.column_stack([axis[index] for axis, index in zip(axes.values(), indices, strict=True)])
        batch_start = perf_counter()
        samples = geometry.sample(points)
        largest_batch_s = max(largest_batch_s, perf_counter() - batch_start)
        fields["solid_surface_mm"][offset] = samples.surface_mm
        fields["proxy_distance_mm"][offset] = samples.proxy_mm
        fields["inside_closed"][offset] = samples.inside
        fields["domain_slack_mm"][offset] = samples.domain_slack_mm
        for scenario in chosen:
            ids = scenario.id
            center, _, slack, service = geometry.classify(samples, ids)
            cells, reason, _, _ = geometry.classify(samples, ids, coverage_mm=half_diagonal)
            fields[f"{ids}_state"][offset] = cells
            fields[f"{ids}_center_state"][offset] = center
            fields[f"{ids}_cause"][offset] = reason
            fields[f"{ids}_free_slack_mm"][offset] = slack
            if service:
                fields[f"{ids}_service_set_mm"][offset] = np.minimum.reduce(tuple(service.values()))
            else:
                fields[f"{ids}_service_set_mm"][offset] = np.inf
    elapsed = perf_counter() - start
    arrays = {**axes, **{key: values.reshape(shape) for key, values in fields.items()}}
    return arrays, {
        "resolution_mm": resolution,
        "shape_xyz": shape,
        "cells": total,
        "half_diagonal_mm": half_diagonal,
        "seconds": elapsed,
        "centres_per_second": total / elapsed,
        "max_batch_query_seconds": largest_batch_s,
        "array_bytes": sum(values.nbytes for values in arrays.values()),
        "counts": {scenario.id: {
            key: {state.name: int(np.count_nonzero(arrays[f"{scenario.id}_{key}"] == state))
                  for state in State}
            for key in ("state", "center_state")} for scenario in chosen},
    }
