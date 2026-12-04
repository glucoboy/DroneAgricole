"""Coupes orthogonales SVG des états de cellule du scénario nominal."""

from html import escape

import numpy as np

from .geometry import DOMAIN, NATIVE_BOUND, PROXY, SERVICE, SOLID


AXES = "xyz"
PALETTE = ("#e6bb61", "#c5e1de", "#994852")
COLORS = ("#473aa3", "#027da6")


def edges(centers, lower, upper):
    return np.r_[lower, (centers[1:] + centers[:-1]) / 2, upper]


def label(x, y, value, size=13, extra=""):
    return (f'<text x="{x:.2f}" y="{y:.2f}" font-size="{size}" {extra}>'
            f'{escape(str(value))}</text>')


def rect(x, y, width, height, attributes):
    return (f'<rect x="{x:.2f}" y="{y:.2f}" width="{width:.2f}" '
            f'height="{height:.2f}" {attributes}/>')


def cells_svg(state, columns, rows, xy, palette=PALETTE):
    paths = [[] for _ in palette]
    for row_index, row in enumerate(state.T):
        changes = np.flatnonzero(row[:-1] != row[1:]) + 1
        cuts = np.r_[0, changes, len(row)]
        for start, stop in zip(cuts[:-1], cuts[1:], strict=True):
            x, y = xy(columns[start], rows[row_index + 1])
            right, bottom = xy(columns[stop], rows[row_index])
            paths[row[start]].append(
                f"M{x:.2f},{y:.2f}H{right:.2f}V{bottom:.2f}H{x:.2f}Z"
            )
    return [f'<path fill="{color}" shape-rendering="crispEdges" d="{" ".join(path)}"/>'
            for color, path in zip(palette, paths, strict=True) if path and color]


def service_boxes(problem):
    travel = problem.scenario("nominal").service_travel_mm
    return [(box.id, *box.bounds(travel)) for box in problem.service_boxes]


def caption(side, boxes, ports, axis, level, counts):
    items = [label(side, 119, "Cellules dans la coupe", 16, 'font-weight="600"')]
    for index, (color, name) in enumerate(zip(PALETTE, ("Inconnue", "Libre", "Bloquée"), strict=True)):
        y = 145 + index * 24
        total = f"{counts[index]:,}".replace(",", " ")
        items.extend((rect(side, y - 11, 14, 14, f'fill="{color}" stroke="#727b88"'),
                      label(side + 23, y, f"{name} · {total}")))
    items.append(label(side, 236, "Gabarits de service balayés", 16, 'font-weight="600"'))
    y = 261
    for index, (name, lower, upper) in enumerate(boxes):
        color = COLORS[index % len(COLORS)]
        gap = max(lower[axis] - level, level - upper[axis], 0)
        qualifier = "dans le plan" if gap == 0 else f"projeté · écart {gap:.2f} mm"
        items.extend((label(side, y, name, 13, f'fill="{color}" font-weight="600"'),
                      label(side + 12, y + 17, qualifier)))
        y += 42
    y += 12
    items.append(label(side, y, "Ports et segments droits minimaux", 16, 'font-weight="600"'))
    y += 24
    for index, port in enumerate(ports, 1):
        position = port.position_mm
        xyz = " / ".join(f"{coordinate:.6g}" for coordinate in position)
        items.extend((label(side, y, f"P{index}  {port.id}", 13, 'font-weight="600"'),
                      label(side + 12, y + 17, f"XYZ {xyz} mm"),
                      label(side + 12, y + 34, f"Écart signé au plan {position[axis] - level:+.2f} mm")))
        y += 62
    items.append(label(side, y + 8, "Projection hors du plan en pointillé"))
    return items, y + 48


def cut_svg(problem, axes, states, horizontal, vertical, normal, boxes, *, causes=None, stage=None):
    domain = problem.domain_mm
    lower, upper = domain
    ports = problem.ports
    target_level = (np.mean([(a[normal] + b[normal]) / 2 for _, a, b in boxes])
                    if boxes else (lower[normal] + upper[normal]) / 2)
    index = np.argmin(np.abs(axes[normal] - target_level))
    level = axes[normal][index]
    plane = np.moveaxis(states, (horizontal, vertical, normal), (0, 1, 2))[:, :, index]
    xa, ya, na = (AXES[i] for i in (horizontal, vertical, normal))
    columns = edges(axes[horizontal], lower[horizontal], upper[horizontal])
    rows = edges(axes[vertical], lower[vertical], upper[vertical])
    scale = 520 / max(np.ptp(domain[:, horizontal]), np.ptp(domain[:, vertical]))
    x0, y0 = 74, 105

    def xy(x, y):
        return x0 + (x - lower[horizontal]) * scale, y0 + (upper[vertical] - y) * scale

    right, bottom = xy(upper[horizontal], lower[vertical])
    name = xa + ya
    title = f"Espace navigable · Coupe {name.upper()}" + (f" · {stage}" if stage else "")
    cell_layers = cells_svg(plane, columns, rows, xy)
    items = [
        label(38, 42, title, 26, 'font-weight="650"'),
        label(38, 70, f"Cas {problem.case_id} · nominal · {na} = {level:.3f} mm · pas 0,5 mm", 15),
        *cell_layers,
        rect(x0, y0, right - x0, bottom - y0, 'fill="none" stroke="#252c38" stroke-width="1.5"'),
    ]
    for tick in range(int(np.ceil(lower[horizontal] / 10)) * 10, int(np.floor(upper[horizontal])) + 1, 10):
        x, _ = xy(tick, 0)
        items.extend((f'<path d="M{x:.2f},{bottom:.2f}v5" stroke="#252c38"/>',
                      label(x, bottom + 21, tick, 12, 'text-anchor="middle"')))
    for tick in range(int(np.ceil(lower[vertical] / 10)) * 10, int(np.floor(upper[vertical])) + 1, 10):
        _, y = xy(0, tick)
        items.extend((f'<path d="M{x0},{y:.2f}h-5" stroke="#252c38"/>',
                      label(x0 - 8, y + 4, tick, 12, 'text-anchor="end"')))
    items.extend((label(x0 - 39, y0 - 12, f"{ya} (mm)"),
                  label((x0 + right) / 2, bottom + 42, f"{xa} (mm)", extra='text-anchor="middle"')))
    for box_index, (_, lo, hi) in enumerate(boxes):
        x, y = xy(lo[horizontal], hi[vertical])
        right_box, bottom_box = xy(hi[horizontal], lo[vertical])
        color = COLORS[box_index % len(COLORS)]
        dash = "" if lo[normal] <= level <= hi[normal] else 'stroke-dasharray="5 3"'
        width = 4 if box_index == 0 else 2
        items.append(rect(x, y, right_box - x, bottom_box - y,
                          f'fill="none" stroke="{color}" stroke-width="{width}" {dash}'))
    for port_index, port in enumerate(ports, 1):
        position = port.position_mm
        end = position + port.outward_axis * port.straight_mm
        x, y = xy(position[horizontal], position[vertical])
        end_x, end_y = xy(end[horizontal], end[vertical])
        dashed = "" if position[normal] == end[normal] == level else 'stroke-dasharray="4 3"'
        items.extend((f'<path d="M{x:.2f},{y:.2f}L{end_x:.2f},{end_y:.2f}" '
                      f'stroke="#202332" stroke-width="2" {dashed}/>',
                      f'<circle cx="{x:.2f}" cy="{y:.2f}" r="5" fill="#ffffff" '
                      f'stroke="#202332" stroke-width="2" {dashed}/>',
                      rect(x + 6, y - 21, 21, 16, 'fill="#ffffff" rx="2"'),
                      label(x + 9, y - 8, f"P{port_index}", 13, 'font-weight="700"')))
    sidebar = 630
    legend, legend_bottom = caption(sidebar, boxes, ports, normal, level,
                                    np.bincount(plane.ravel(), minlength=3))
    items.extend(legend)
    if causes is not None:
        flags = np.moveaxis(causes, (horizontal, vertical, normal), (0, 1, 2))[:, :, index]
        geometry_unknown = ((plane == 0) & ((flags & (NATIVE_BOUND | PROXY)) != 0)).astype(np.uint8)
        overlay_index = 2 + len(cell_layers)
        items[overlay_index:overlay_index] = [
            '<defs><pattern id="mesh" width="5" height="5" patternUnits="userSpaceOnUse">'
            '<path d="M0 5L5 0" stroke="#856e38" stroke-width="0.7"/></pattern></defs>',
            *cells_svg(geometry_unknown, columns, rows, xy, (None, "url(#mesh)"))]
        items.append(label(sidebar, legend_bottom, "Causes dans la coupe", 16, 'font-weight="600"'))
        for i, (bit, title_bit) in enumerate(((SOLID, "Solides"), (SERVICE, "Service"), (DOMAIN, "Domaine"),
                                              (PROXY, "Intérieur maillé indéterminé"),
                                              (NATIVE_BOUND, "Borne native insuffisante")), 1):
            total = int(np.count_nonzero(flags & bit))
            items.append(label(sidebar, legend_bottom + 20 * i, f"{title_bit} · {total}"))
        legend_bottom += 130
        items.append(label(sidebar, legend_bottom, "Hachures · inconnue d’occupation ou de borne"))
        legend_bottom += 30
    length = 10 * scale
    bar_y = max(bottom + 65, legend_bottom)
    items.extend((f'<path d="M{x0},{bar_y - 4}v8m0,-4h{length:.2f}m0,-4v8" stroke="#252c38" stroke-width="1.5"/>',
                  label(x0 + length + 8, bar_y + 4, "10 mm")))
    width, height = 935, int(bar_y + 28)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" role="img" aria-label="{escape(title)}">\n'
            f'<title>{escape(title)}</title>\n'
            f'<rect width="{width}" height="{height}" fill="#fafbfd"/>\n'
            '<g font-family="Segoe UI" fill="#252c38">\n'
            + "\n".join(items) + "\n</g>\n</svg>\n")


def render(problem, grid, *, stage=None):
    axes = tuple(grid[name] for name in AXES)
    states = grid["nominal_state"]
    if states.shape != tuple(len(axis) for axis in axes) or states.dtype != np.uint8 or np.any(states > 2):
        raise ValueError("Grille nominale invalide pour les coupes")
    boxes = service_boxes(problem)
    flags = grid["nominal_cause"] if stage else None
    return {f"coupe-{AXES[a]}{AXES[b]}.svg": cut_svg(problem, axes, states, a, b, n, boxes, causes=flags, stage=stage)
            for a, b, n in ((0, 1, 2), (0, 2, 1), (1, 2, 0))}
