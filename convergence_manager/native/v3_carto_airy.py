"""Adaptateur FreeCAD de l'expérience AIRY sur la fermeture privée D.0."""

import argparse
from itertools import combinations
import math
import os
from pathlib import Path
import shutil
import sys
from xml.etree import ElementTree
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from convergence_manager.native.v3_d1_cartographer import (
    CAD, FENCES, canonical, loaded_xlinks, native, presentation_members, retain_presentation,
)
from convergence_manager.native.v3_mutate import close_all, require
from electromechanical_engine.freecad import PROJECT, guard
from electromechanical_engine.v3_native import verify_occurrence_placements
from electromechanical_engine.xlink_native import collect, publish, read


ENTRY = (CAD / 'assemblages/Prototype_Cartographe.FCStd').as_posix()
GROUP = ENTRY + '#Ensemble/SA07_Prototype_Faisceaux/'
IDS = ('AIRY', 'AIRY_PWR', 'AIRY_ETH', 'AIRY_SYNC')
FILES = {name: (CAD / f'pieces/commerce/W_{name}_Prototype.FCStd').as_posix()
         for name in IDS}
D0 = PROJECT / 'docs/verification/v3/d0'
ROOT_SHA = '87eec08311e206cdaadb85911afd2aec0cf5386ee206b764a1749016e2cfecaa'
TOLERANCE_MM3 = 1e-7
WORKSPACE = PROJECT.parents[1] if PROJECT.parent.name == '.runtime' else PROJECT
SEALED = WORKSPACE / '.runtime/d0/20261128-int4-401821d/copy'
PRIVATE = WORKSPACE / '.runtime/v3-carto-final'


def sealed_source():
    receipt = read(D0 / 'acceptance.json')
    expected = next(row['sha256'] for row in receipt['artifacts']
                    if row['path'] == 'source_closure.json')
    require(guard.sha256(D0 / 'source_closure.json') == expected, 'SOURCE_CLOSURE_BLOCKED: reçu D.0')
    closure = read(D0 / 'source_closure.json')
    hashes = {row['path']: row['copy_sha256'] for row in closure['files']}
    require(hashes[ENTRY] == ROOT_SHA and len(hashes) == 150, 'SOURCE_CLOSURE_BLOCKED: identité D.0')
    return receipt, closure, hashes


def closure_hashes(root, expected):
    seen = set()
    for directory, dirs, files in os.walk(canonical(root)):
        for name in sorted(dirs + files):
            path = canonical(Path(directory) / name)
            if name in files:
                require(path.is_file(), f'Fichier régulier attendu : {path}')
                seen.add(path.relative_to(root).as_posix())
    require(seen == expected.keys(), f'SOURCE_CLOSURE_BLOCKED: {sorted(seen ^ expected.keys())}')
    return {name: guard.sha256(root / name) for name in sorted(seen)}


def open_assembly(root, receipt, closure, hashes):
    environment = native.cables_environment(gui=False)
    expected = receipt['environment']
    require(native.App.Version() == expected['freecad'] and native.Part.OCC_VERSION == expected['occt']
            and environment['version'] == expected['cables']['version']
            and environment['sha256_modules'] == expected['cables']['sha256_modules'],
            'SOURCE_CLOSURE_BLOCKED: environnement FreeCAD différent de D.0')
    assembly = native.App.openDocument(str(root / ENTRY))
    native.complete_dependencies(assembly, root)
    docs = list(native.App.listDocuments().values())
    opened = {guard.inside(root, doc.FileName).relative_to(root).as_posix(): doc for doc in docs}
    require(opened.keys() == set(closure['native_paths']) and not any(doc.Partial for doc in docs),
            'XLINK_DOCUMENTS_MISMATCH')
    links = loaded_xlinks(root, docs)
    expected_links = {f"{link['owner_file']}#{link['owner_object']}":
                      f"{link['target_file']}#{link['target_object']}" for link in closure['xlinks']}
    require(len(expected_links) == 375 and links == expected_links, 'XLINK_TARGET_MISMATCH')
    records, shapes, objects = collect(assembly, root, hashes)
    verify_occurrence_placements(assembly, records, native.App)
    require(len(records) == 2772, 'NATIVE_OCCURRENCE_COUNT_MISMATCH')
    return assembly, opened, links, records, shapes, objects


def native_signature(obj):
    shape = getattr(obj, 'Shape', None)
    return {'type': obj.TypeId, 'label': obj.Label, 'visibility': obj.Visibility,
            'placement': list(obj.Placement.toMatrix().A) if hasattr(obj, 'Placement') else None,
            'shape_sha256': (native.geometry.shape_sha256(shape)
                             if shape is not None and not shape.isNull() else None)}


def inspect_cables(opened, records, shapes, objects):
    cables = {}
    for name in IDS:
        path = GROUP + name
        document = opened[FILES[name]]
        wire, cable = document.getObject('Wire'), document.getObject('Cable')
        require(wire is not None and cable is not None and cable.Base == wire
                and type(wire.Proxy).__name__ == 'WireFlex' and type(cable.Proxy).__name__ == 'ArchCable',
                f'WRONG_NATIVE_CABLE: {name}')
        require(objects[path] == document.getObject('Ensemble') and objects[path + '/Cable'] == cable
                and objects[path + '/Wire'] == wire and path + '/Cable' in shapes,
                f'WRONG_NATIVE_OCCURRENCE: {name}')
        shared = [key for key, row in records.items() if row.get('definition') == FILES[name] + '#Ensemble']
        require(shared == [path], f'SHARED_CABLE_DEFINITION: {name}: {shared}')
        profile = cable.ProfilExterieur
        require(profile is not None and profile.Document == document, f'WRONG_CABLE_PROFILE: {name}')
        world_matrix = native.App.Matrix()
        world_matrix.A = tuple(records[path + '/Wire']['matrix'])
        points = list(wire.Points)
        terminals = [world_matrix.multVec(points[0]), world_matrix.multVec(points[-1])]
        centreline = wire.Shape.Wires[0]
        radii = [edge.Curve.Radius for edge in centreline.Edges if hasattr(edge.Curve, 'Radius')]
        cables[name] = {
            'file': FILES[name], 'occurrence': path, 'instances': shared,
            'wire_type': type(wire.Proxy).__name__, 'cable_type': type(cable.Proxy).__name__,
            'base': cable.Base.Name, 'profile': profile.Name, 'profile_signature': native_signature(profile),
            'diameter_mm': profile.DiametreExterieur.Value,
            'path_type': str(wire.PathType), 'fillet_mm': wire.FilletRadius.Value,
            'cable_fillet_mm': cable.BaseWireFilletRadius.Value,
            'local_points_mm': [native.coordinates(point) for point in points],
            'world_points_mm': [native.coordinates(world_matrix.multVec(point)) for point in points],
            'world_matrix': list(world_matrix.A), 'ends_world_mm': [native.coordinates(p) for p in terminals],
            'ends_provenance': 'SAVED_CAD', 'terminal_attachment': {
                key: repr(getattr(wire, key)) for key in ('Vrtx_start', 'Vrtx_end', 'Vrtxs_mid')},
            'physical_service': 'UNKNOWN', 'physical_bend_requirement_mm': None,
            'wire_sha256': native.geometry.shape_sha256(wire.Shape),
            'cable_sha256': native.geometry.shape_sha256(shapes[path + '/Cable']),
            'wire_valid': centreline.isValid(), 'cable_valid': cable.Shape.isValid(),
            'solid_count': len(cable.Shape.Solids), 'length_mm': centreline.Length,
            'edge_types': [type(edge.Curve).__name__ for edge in centreline.Edges],
            'minimum_arc_radius_mm': min(radii, default=None),
            'terminal_tangents_local': [native.coordinates(edge.tangentAt(parameter)) for edge, parameter in (
                (centreline.Edges[0], centreline.Edges[0].FirstParameter),
                (centreline.Edges[-1], centreline.Edges[-1].LastParameter))],
            'document_objects': {obj.Name: native_signature(obj) for obj in document.Objects},
        }
    return cables


def cable_shapes(shapes):
    return {name: shapes[GROUP + name + '/Cable'] for name in IDS}


def measure_pairs(cables, shapes):
    pair_rows = []
    junction = native.vector([-80, 64, 120])
    require(all(any((native.vector(p) - junction).Length <= 1e-6 for p in row['ends_world_mm'])
                for row in cables.values()), 'AIRY_JUNCTION_DATUM_MISMATCH')
    for a, b in combinations(IDS, 2):
        radius = max(cables[a]['diameter_mm'], cables[b]['diameter_mm'])
        common = shapes[a].common(shapes[b])
        outside = common.cut(native.Part.makeSphere(radius, junction)).Volume if common.Volume else 0
        pair_rows.append({'a': a, 'b': b, 'overlap_mm3': common.Volume,
                          'outside_nominal_breakout_mm3': outside, 'nominal_zone_radius_mm': radius})
    return pair_rows


def neighbor_check(cables, shapes):
    cable_paths = {GROUP + name + '/Cable' for name in IDS}
    contacts = {}
    audited = {}
    for name, cable_shape in cables.items():
        bounds = cable_shape.BoundBox
        for path, shape in shapes.items():
            if path in cable_paths or not bounds.intersect(shape.BoundBox):
                continue
            key = name + ' | ' + path
            print(f'OCCT {key}', flush=True)
            try:
                volume = cable_shape.common(shape).Volume
            except native.Part.OCCError:
                audited[key] = None
                continue
            audited[key] = volume
            if volume > TOLERANCE_MM3:
                contacts[key] = volume
    return {'considered_visible_solids': len(shapes) - len(cable_paths),
            'occt_pairs_mm3': audited, 'overlaps_mm3': contacts}


def inspect(root, receipt, closure, expected, changed):
    hashes = closure_hashes(root, expected)
    require({name for name in hashes if hashes[name] != expected[name]} == set(changed),
            'SOURCE_CLOSURE_BLOCKED: changements hors liste autorisée ou sauvegarde absente')
    for name in changed:
        with ZipFile(root / name) as archive:
            xml = ElementTree.fromstring(archive.read('Document.xml'))
        require(not any(node.get('file') for node in xml.iter() if node.tag.startswith('XLink')),
                f'XLINK_REDIRECTED: {name}')
    print(f'Ouverture FreeCAD {root}', flush=True)
    _, opened, links, records, shapes, objects = open_assembly(root, receipt, closure, hashes)
    print(f'{len(opened)} documents, {len(links)} XLinks, {len(shapes)} solides visibles', flush=True)
    cables = inspect_cables(opened, records, shapes, objects)
    airy_shapes = cable_shapes(shapes)
    pairs = measure_pairs(cables, airy_shapes)
    neighbors = neighbor_check(airy_shapes, shapes)
    data = {**FENCES, 'source_root_sha256': ROOT_SHA, 'cables': cables, 'pairs': pairs,
            'sum_pairs_mm3': sum(pair['overlap_mm3'] for pair in pairs),
            'neighbors': neighbors, 'documents': sorted(opened), 'links': links,
            'records': {key: {k: row.get(k) for k in ('definition', 'matrix', 'visible',
                         'shape_sha256', 'status', 'placement_check')} for key, row in records.items()},
            'junction_world_mm': [-80, 64, 120],
            'obstacle_bounds_mm': {key: native.bounds(shape) for key, shape in shapes.items()
                                   if key not in {GROUP + name + '/Cable' for name in IDS}},
            'files': hashes}
    require(closure_hashes(root, expected) == hashes, 'SOURCE_CLOSURE_BLOCKED: lecture non idempotente')
    return data


def private_candidate(root, plan, output):
    parts = root.relative_to(PRIVATE).parts if root.is_relative_to(PRIVATE) else ()
    require(len(parts) == 4 and parts[1] == 'candidates' and parts[3] == 'copy'
            and root.parent.parent.is_dir() and plan.parent == root.parents[2]
            and output == root.parent / 'build.json' and not root.parent.exists(),
            'PRIVATE_STAGE_FORBIDDEN')


def mutate(root, plan, output, receipt, closure, expected):
    private_candidate(root, plan, output)
    require(closure_hashes(SEALED, expected) == expected, 'SOURCE_CLOSURE_BLOCKED: source altérée')
    actions = read(plan)
    require(actions and actions.keys() <= FILES.keys(), 'Plans AIRY seulement')
    root.parent.mkdir()
    root.mkdir()
    for relative in expected:
        dest = canonical(root / relative)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(canonical(SEALED / relative), dest)
    require(closure_hashes(root, expected) == expected, 'SOURCE_CLOSURE_BLOCKED: copie altérée')
    assembly, opened, links, records, shapes, objects = open_assembly(root, receipt, closure, expected)
    before = inspect_cables(opened, records, shapes, objects)
    native.App.ParamGet('User parameter:BaseApp/Preferences/Document').SetInt('CountBackupFiles', 0)
    saved = {}
    for name, points in actions.items():
        spec = before[name]
        document = opened[spec['file']]
        wire, cable = document.getObject('Wire'), document.getObject('Cable')
        require(spec['path_type'] == 'Wire' and spec['fillet_mm'] > 0
                and not (wire.Vrtx_start or wire.Vrtx_end or wire.Vrtxs_mid),
                f'Attaches ou méthode de construction à instruire : {name}')
        require([obj for obj in wire.InList if type(getattr(obj, 'Proxy', None)).__name__ == 'ArchCable']
                == [cable], f'SHARED_CABLE_DEFINITION: {name}')
        require(len(points) >= 3 and all(len(p) == 3 and all(math.isfinite(v) for v in p) for p in points),
                f'Points 3D finis requis : {name}')
        require(points[0] == spec['world_points_mm'][0] and points[-1] == spec['world_points_mm'][-1],
                f'ENDPOINT_CHANGED: {name}')
        require(points != spec['world_points_mm'], f'DUPLICATE_GEOMETRY: {name}')
        matrix = native.App.Matrix()
        matrix.A = tuple(spec['world_matrix'])
        inverse = matrix.inverse()
        original_local = wire.Points
        wire.Points = [original_local[0], *(inverse.multVec(native.vector(p)) for p in points[1:-1]),
                       original_local[-1]]
        for endpoint, neighbor in ((0, 1), (-1, -2)):
            before_direction = original_local[neighbor] - original_local[endpoint]
            updated_direction = wire.Points[neighbor] - wire.Points[endpoint]
            require(updated_direction.Length > 0 and
                    (before_direction / before_direction.Length - updated_direction / updated_direction.Length).Length
                    <= 1e-8, f'TERMINAL_TANGENT_CHANGED: {name}')
        result = native.geometry.rebuild_cable_in_isolated_document(document, cable)
        require(result['status'] == 'pass' and result['path_before_sha256'] != result['path_after_sha256'],
                f'NATIVE_CABLE_WRITE_BLOCKED: {name}: {result}')
        require(cable.Shape.Volume > 0 and cable.Shape.isValid()
                and not native.App.listDocuments()[document.Name].Partial,
                f'NATIVE_CABLE_WRITE_BLOCKED: {name}')
        target = canonical(root / spec['file'])
        presentation = presentation_members(target)
        require(Path(document.FileName) == target, f'PRIVATE_STAGE_FORBIDDEN: {document.FileName}')
        document.save()
        retain_presentation(target, presentation)
        saved[name] = result
    require(len(assembly.Objects) and len(links) == 375, 'XLINK_DURING_SAVE_MISMATCH')
    changed = closure_hashes(root, expected)
    require({name for name in expected if changed[name] != expected[name]}
            == {FILES[name] for name in actions}, 'PRIVATE_STAGE_CHANGED_OUTSIDE_ALLOWLIST')
    require(closure_hashes(SEALED, expected) == expected, 'SOURCE_CLOSURE_BLOCKED: référence modifiée')
    return {**FENCES, 'plans': actions, 'native_rebuild': saved, 'written_sha256': changed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['inspect', 'mutate'])
    parser.add_argument('root', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--plan', type=Path)
    parser.add_argument('--changed', choices=IDS, nargs='*', default=[])
    opts = parser.parse_args()
    root = canonical(opts.root.absolute())
    output = canonical(opts.output.absolute())
    require(not output.exists(), 'Un nouveau reçu est requis.')
    require(output.is_relative_to(PRIVATE), 'PRIVATE_OUTPUT_FORBIDDEN')
    receipt, closure, hashes = sealed_source()
    try:
        if opts.mode == 'inspect':
            require(output.parent.is_dir() and (root == SEALED or root.is_relative_to(PRIVATE)),
                    'PRIVATE_INSPECTION_FORBIDDEN')
            data = inspect(root, receipt, closure, hashes, [FILES[name] for name in opts.changed])
        else:
            require(opts.plan is not None, 'Plan manquant')
            data = mutate(root, canonical(opts.plan.absolute()), output, receipt, closure, hashes)
        close_all()
        publish(output, data)
        print(f'Reçu : {output}', flush=True)
    finally:
        close_all()


if __name__ == '__main__':
    main()
