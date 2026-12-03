"""Relecture indépendante des BRep AIRY sous FreeCAD Python, en lecture seule."""

import argparse
from hashlib import file_digest, sha256
from itertools import combinations
import json
import math
import os
from pathlib import Path
import stat
import sys

PROJECT = Path(__file__).resolve().parents[5]
sys.path.insert(0, str(PROJECT))

import FreeCAD as App
import Part

from electromechanical_engine.freecad_worker import cables_environment, complete_dependencies
from electromechanical_engine.xlink_native import collect

CAD = 'hardware/mecanique/cartographe/'
ENTRY = CAD + 'assemblages/Prototype_Cartographe.FCStd'
GROUP = ENTRY + '#Ensemble/SA07_Prototype_Faisceaux/'
AIRY = ('AIRY', 'AIRY_ETH', 'AIRY_PWR', 'AIRY_SYNC')
TOL = 1e-7


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def hash_file(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def sealed_tree(root, expected):
    found = {}
    for parent in (root, *root.parents):
        require(not parent.is_symlink() and
                not getattr(parent.lstat(), 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                f'Chemin redirigé : {parent}')
    for directory, dirs, files in os.walk(root):
        for name in sorted(dirs + files):
            path = Path(directory) / name
            info = path.lstat()
            require(not path.is_symlink() and
                    not getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                    f'Chemin redirigé : {path}')
            if name in files:
                require(path.is_file() and info.st_nlink == 1, f'Fichier partagé : {path}')
                found[path.relative_to(root).as_posix()] = hash_file(path)
    require(found == expected, f'Fermeture altérée : {[n for n in found.keys() | expected.keys() if found.get(n) != expected.get(n)]}')
    return found


def xyz(vector):
    return [vector.x, vector.y, vector.z]


def brep(shape):
    return sha256(shape.exportBrepToString().encode('utf-8')).hexdigest()


def key(root, obj):
    return Path(obj.Document.FileName).resolve().relative_to(root).as_posix() + '#' + obj.Name


def live_xlinks(root, docs):
    result = {}
    for doc in docs:
        for obj in doc.Objects:
            if obj.TypeId not in ('App::Link', 'App::LinkElement'):
                continue
            destination = obj.LinkedObject
            require(destination is not None, f'Lien App::Link vide : {obj.Name}')
            if isinstance(destination, tuple):
                destination = destination[0]
            if destination.Document != obj.Document:
                result[key(root, obj)] = key(root, destination)
    return result


def cable_state(root, records, objects, shapes):
    rows = {}
    for name in AIRY:
        wire_path, cable_path = GROUP + name + '/Wire', GROUP + name + '/Cable'
        wire, cable = objects[wire_path], objects[cable_path]
        profile = cable.ProfilExterieur
        definition = CAD + f'pieces/commerce/W_{name}_Prototype.FCStd'
        require(key(root, wire) == definition + '#Wire' and key(root, cable) == definition + '#Cable'
                and cable.Base == wire and type(wire.Proxy).__name__ == 'WireFlex'
                and type(cable.Proxy).__name__ == 'ArchCable' and profile.Document == cable.Document,
                f'Définitions du parcours inattendues : {name}')
        own_instances = [p for p, r in records.items() if r.get('definition') == definition + '#Ensemble']
        require(own_instances == [GROUP + name], f'Définition partagée : {name}')
        matrix = App.Matrix()
        matrix.A = tuple(records[wire_path]['matrix'])
        points = [xyz(matrix.multVec(point)) for point in wire.Points]
        path, solid = wire.Shape, shapes[cable_path]
        tangents = (path.Edges[0].tangentAt(path.Edges[0].FirstParameter),
                    path.Edges[-1].tangentAt(path.Edges[-1].LastParameter))
        radii = [edge.Curve.Radius for edge in path.Edges if isinstance(edge.Curve, Part.Circle)]
        rows[name] = {
            'definition_file': definition, 'definition_occurrences': own_instances,
            'points_world_mm': points, 'endpoints_world_mm': [points[0], points[-1]],
            'axis_tangents_local': [xyz(vector) for vector in tangents],
            'profile': key(root, profile), 'profile_brep_sha256': brep(profile.Shape),
            'diameter_mm': profile.DiametreExterieur.Value, 'fillet_mm': wire.FilletRadius.Value,
            'physical_radius_requirement': 'UNKNOWN', 'physical_service': 'UNKNOWN',
            'attachments': {p: repr(getattr(wire, p)) for p in ('Vrtx_start', 'Vrtx_end', 'Vrtxs_mid')},
            'path_length_mm': path.Length, 'edges': len(path.Edges), 'minimum_arc_radius_mm': min(radii, default=None),
            'wire_valid': path.isValid(), 'solid_valid': solid.isValid(), 'solid_count': len(solid.Solids),
            'wire_brep_sha256': brep(path), 'solid_brep_sha256': brep(solid), 'visible': cable_path in shapes,
        }
    return rows


def box_gap(a, b):
    offsets = (max(0., a.XMin-b.XMax, b.XMin-a.XMax),
               max(0., a.YMin-b.YMax, b.YMin-a.YMax),
               max(0., a.ZMin-b.ZMax, b.ZMin-a.ZMax))
    return math.hypot(*offsets)


def exact_common(a, b):
    return math.fsum(solid.Volume for solid in a.common(b).Solids)


def nearby(cable, other):
    ordered = sorted((box_gap(cable.BoundBox, shape.BoundBox), path)
                     for path, shape in other.items())
    positive = {}
    failed = []
    checked = 0
    for gap, path in ordered:
        if gap > TOL:
            break
        try:
            common = exact_common(cable, other[path])
            checked += 1
            if common > TOL:
                positive[path] = common
        except (Part.OCCError, RuntimeError) as error:
            failed.append({'path': path, 'error': str(error)})
    distance, nearest = math.inf, None
    distance_checks = 0
    for lower, path in ordered:
        if lower > distance + TOL:
            break
        try:
            observed = cable.distToShape(other[path])[0]
            distance_checks += 1
            if observed < distance:
                distance, nearest = observed, path
            if distance <= TOL:
                break
        except (Part.OCCError, RuntimeError) as error:
            failed.append({'path': path, 'error': str(error)})
    return {'potential_neighbors': len(ordered), 'boolean_checks': checked,
            'positive_contacts_mm3': positive, 'minimum_distance_mm': distance if nearest else None,
            'nearest': nearest, 'distance_checks': distance_checks, 'unknown': failed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('model')
    parser.add_argument('root', type=Path)
    parser.add_argument('index', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--p75-only', action='store_true',
                        help='Mesure rapide aux sept paires historiques et au témoin AIRY_PWR/P75.')
    args = parser.parse_args()
    root = args.root.absolute()
    index = read(args.index)
    expected = index['d0'] if args.model == 'd0' else index['candidate_files'][args.model]
    source = PROJECT / 'docs/verification/v3/d0/'
    seal = read(source / 'source_closure.json')
    require(index['d0'] == {item['path']: item['copy_sha256'] for item in seal['files']},
            'Fermeture D.0 différente du scellé historique')
    before = sealed_tree(root, expected)
    cables = cables_environment(False)
    print(f'{args.model}: {len(before)} fichiers approuvés', flush=True)
    doc = App.openDocument(str(root/ENTRY))
    complete_dependencies(doc, root)
    documents = App.listDocuments().values()
    opened = {Path(d.FileName).resolve().relative_to(root).as_posix() for d in documents if not d.Partial}
    require(opened == set(seal['native_paths']), 'Documents natifs ouverts différents de D.0')
    links = live_xlinks(root, documents)
    expected_links = {f"{link['owner_file']}#{link['owner_object']}": f"{link['target_file']}#{link['target_object']}"
                      for link in seal['xlinks']}
    require(links == expected_links, 'Cibles XLink inattendues')
    records, shapes, objects = collect(doc, root, before)
    cable_rows = cable_state(root, records, objects, shapes)
    solids = {name: shapes[GROUP + name + '/Cable'] for name in AIRY}
    assert len(records) == 2772
    pairs = []
    junction = App.Vector(-80,64,120)
    for a, b in combinations(AIRY, 2):
        model = solids[a].common(solids[b])
        volume = math.fsum(s.Volume for s in model.Solids)
        radius = max(cable_rows[a]['diameter_mm'], cable_rows[b]['diameter_mm'])
        outside = model.cut(Part.makeSphere(radius, junction)).Volume if volume > 0 else 0.
        pairs.append({'a': a, 'b': b, 'overlap_mm3': volume, 'outside_breakout_mm3': outside,
                      'nominal_zone_radius_mm': radius})
    non_airy = {p: s for p, s in shapes.items() if p not in {GROUP + n + '/Cable' for n in AIRY}}
    neighbors = {}
    for name in (('AIRY_PWR',) if args.p75_only else AIRY):
        print(f'{args.model}: voisinage {name}', flush=True)
        if args.p75_only:
            p75 = [p for p in non_airy if '/P75_Cadre/ResultatPassagesReprise' in p]
            require(len(p75) == 1, 'Occurence P75_Cadre non univoque')
            p75 = p75[0]
            common = exact_common(solids[name], non_airy[p75])
            neighbors[name] = {'positive_contacts_mm3': {p75: common} if common > TOL else {},
                               'p75_mm3': common, 'scope': 'P75_ONLY'}
        else:
            neighbors[name] = nearby(solids[name], non_airy)
    legacy = read(PROJECT / 'docs/verification/v3/d/legacy_pair_comparison.json')['pairs']
    historic = next(row for row in legacy if '/F37_POS/' in row['a'] + row['b'])
    historical_value = exact_common(*(shapes[CAD + historic[k]] for k in ('a', 'b')))
    invalid_paths = read(source / 'baseline_observations.json')['native_invalid_objects']
    require(len(invalid_paths) == 5, 'Inventaire D.0 des définitions invalides indisponible')
    document_objects = {key(root, obj): obj for document in documents for obj in document.Objects}
    invalid_readback = {name: not document_objects[name].Shape.isValid() for name in invalid_paths}
    state = {p: {'definition': row.get('definition'), 'matrix': row.get('matrix'),
                 'visible': row.get('visible'), 'shape_sha256': brep(shapes[p]) if p in shapes else None}
             for p, row in records.items()}
    for name in list(App.listDocuments()):
        if name in App.listDocuments():
            App.closeDocument(name)
    sealed_tree(root, expected)
    output = {'model': args.model, 'model_root_sha256': before[ENTRY], 'native_documents': len(opened),
              'live_xlinks': len(links), 'occurrences': len(state), 'visible_solids': len(shapes),
              'file_sha256': before, 'occurrence_state': state, 'cables': cable_rows,
              'pairs': pairs, 'total_overlap_mm3': math.fsum(row['overlap_mm3'] for row in pairs),
              'non_airy_neighbors': neighbors, 'historical_other_pair': {
              'a': historic['a'], 'b': historic['b'], 'overlap_mm3': historical_value},
              'inherited_invalid_definitions': invalid_readback,
              'process': {'pid': os.getpid(), 'freecad': App.Version(), 'occt': Part.OCC_VERSION, 'cables': cables['version']},
              'physical_admission': 'DENY', 'production_trust_pin': 'EMPTY'}
    with args.output.open('x', encoding='utf8', newline='\n') as stream:
        json.dump(output, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')
    print(f'{args.model}: {output["total_overlap_mm3"]:.15g} mm³, {historical_value:.15g} mm³ sur la 7e paire', flush=True)


if __name__ == '__main__':
    main()
