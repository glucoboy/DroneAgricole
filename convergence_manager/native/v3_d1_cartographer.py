"""Adaptation native du cartographe dans une transaction privée D.1."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import sys
import traceback
from uuid import uuid4
from xml.etree import ElementTree
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from convergence_manager.native.v3_mutate import (Assembly, canonical_file, close_all, describe_pose,
                                                  equal_matrix, pose, require)
from electromechanical_engine import freecad_worker as native
from electromechanical_engine.freecad import PROJECT, guard
from electromechanical_engine.v3_native import serialized_dependencies, verify_occurrence_placements
from electromechanical_engine.xlink_native import collect, publish, read, saved_root_content


CAD = Path('hardware/mecanique/cartographe')
PROOF = PROJECT / 'docs/verification/v3/d0/D0-HANDOFF.json'
DEPLOYED_EVIDENCE = PROJECT / 'docs/verification/v3/d1'
SCOPE = 'EXPERIMENTAL_PRIVATE_CAD'
WARNING = 'DESIGN_HYPOTHESIS_NOT_FOR_MANUFACTURE'
FENCES = dict(scope=SCOPE, warning=WARNING, physical_admission='DENY',
              cartographer_reference_mutation='DENY', flight_ready=False)
OPERATION = 'CREATE_SUPPORT'
TARGET = 'anchor:iso-carrier'
FEATURE = 'ReferenceBox'  # Type et création natifs éprouvés par freecad_worker.add_box.
ENGINE_ID = 'D1IsoCarrierSupport'
DISTANCE_TOLERANCE_MM = 1e-6
VOLUME_TOLERANCE_MM3 = 1e-7
AREA_TOLERANCE_MM2 = 1e-6
STATE = {'Invalid', 'Error'}


def sha_json(data):
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def canonical(path):
    require(path.is_absolute() and path.absolute() == path.resolve() and '..' not in path.parts,
            f'PRIVATE_PATH_FORBIDDEN: {path}')
    for ancestor in (path, *path.parents):
        if not ancestor.exists() and not ancestor.is_symlink():
            continue
        attributes = getattr(ancestor.lstat(), 'st_file_attributes', 0)
        require(not ancestor.is_symlink() and not attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                f'PRIVATE_PATH_FORBIDDEN: {ancestor}')
    if path.is_file():
        require(path.stat().st_nlink == 1, f'PRIVATE_HARDLINK_FORBIDDEN: {path}')
    return path


def stage_paths(root, job_path, output, workspace, mode):
    workspace = canonical(workspace)
    require(PROJECT == workspace or PROJECT.parent == workspace / '.runtime', 'WORKSPACE_MISMATCH')
    root, job_path, output = map(canonical, (root, job_path, output))
    parts = root.relative_to(workspace).parts if root.is_relative_to(workspace) else ()
    require(len(parts) == 5 and parts[:2] == ('.runtime', 'd1-candidates')
            and parts[2].startswith('.quarantine-') and parts[3] in ('trial-a', 'trial-b') and parts[4] == 'copy'
            and root.is_dir() and job_path == root.parent / 'job.json' and job_path.is_file()
            and output == root.parent / f'{mode}.json' and not output.exists(), 'PRIVATE_STAGE_FORBIDDEN')


def sealed_json(job, key, digest, parent=None):
    path = canonical(Path(job[key]))
    raw = path.read_bytes()
    require((parent is None or path.parent == parent) and job[f'{key}_sha256'] == digest
            and hashlib.sha256(raw).hexdigest() == digest, f'NATIVE_INPUT_SHA_MISMATCH: {key}')
    return json.loads(raw.decode('utf-8'))


def file_hashes(root, files):
    return {name: guard.sha256(canonical_file(root, name)) for name in sorted(files)}


def original_xlinks(root, hashes):
    _, rows, missing, documents, _ = serialized_dependencies(root, hashes)
    require(not missing and set(documents) == hashes.keys(), 'XLINK_CLOSURE_MISMATCH')
    return [row for row in rows if row['serialized_file']]


def loaded_xlinks(root, documents):
    def key(obj):
        return f'{guard.inside(root, obj.Document.FileName).relative_to(root).as_posix()}#{obj.Name}'

    links = {}
    for document in documents:
        for obj in document.Objects:
            if obj.TypeId not in ('App::Link', 'App::LinkElement'):
                continue
            target = obj.LinkedObject
            if isinstance(target, tuple):
                target = target[0]
            require(target is not None, f'XLINK_UNRESOLVED: {key(obj)}')
            if target.Document != document:
                links[key(obj)] = key(target)
    return links


def open_stage(root, entry, hashes, definitions):
    require(not native.App.listDocuments(), 'NATIVE_PROVIDER_ALREADY_HAS_DOCUMENTS')
    environment = native.cables_environment(gui=False)
    old_environment = definitions['environment']
    require(native.App.Version() == old_environment['freecad'] and native.Part.OCC_VERSION == old_environment['occt']
            and environment['version'] == old_environment['cables']['version']
            and environment['sha256_modules'] == old_environment['cables']['sha256_modules'],
            'NATIVE_PROVIDER_INCOMPATIBLE_WITH_D0')
    assembly = native.App.openDocument(str(root / entry))
    promoted = native.complete_dependencies(assembly, root)
    documents = list(native.App.listDocuments().values())
    opened = {guard.inside(root, doc.FileName).relative_to(root).as_posix() for doc in documents}
    require(opened == hashes.keys() and not any(doc.Partial for doc in documents), 'XLINK_DOCUMENTS_MISMATCH')
    expected_links = {key: definitions['objects'][key]['resolved_link']
                      for key in definitions['external_link_objects']}
    actual_links = loaded_xlinks(root, documents)
    require(actual_links == expected_links, 'XLINK_LIVE_TARGETS_MISMATCH')
    return assembly, dict(freecad='.'.join(native.App.Version()[:3]), occt=native.Part.OCC_VERSION,
                          cables=environment['version'], documents=len(documents),
                          promoted_partial=len(promoted), live_links=len(actual_links))


def saved_occurrences(assembly, root, entry, hashes, baseline):
    cad = root / CAD
    cad_hashes = {Path(path).relative_to(CAD).as_posix(): digest for path, digest in hashes.items()}
    records, shapes, _ = collect(assembly, cad, cad_hashes)
    verify_occurrence_placements(assembly, records, native.App)
    root_occurrence = f'{Path(entry).relative_to(CAD).as_posix()}#Ensemble'
    candidate = f'{root_occurrence}/{FEATURE}'
    old = baseline['paths']
    require(set(records) == old.keys() | {candidate}, 'NO_GEOMETRIC_CHANGE: identité des occurrences')
    require(all(row.get('placement_check', {}).get('status') == 'PASS' for row in records.values()),
            'NATIVE_OCCURRENCE_PLACEMENT_MISMATCH')
    fields = ('object', 'definition', 'matrix', 'local_matrix', 'independent_matrix', 'placement_check',
              'visible', 'type', 'terminal_shape', 'bounds_mm', 'geometry_scope', 'route', 'native_terminal', 'contact')
    mismatches = [key for key, row in old.items() if any(records[key].get(f) != row.get(f) for f in fields)]
    require(not mismatches, f'NATIVE_OCCURRENCE_MISMATCH: {mismatches[:4]}')
    shape_hash_mismatches = [key for key, row in old.items() if records[key].get('shape_sha256') != row.get('shape_sha256')]
    require(not shape_hash_mismatches, f'NATIVE_OCCURRENCE_BREP_MISMATCH: {shape_hash_mismatches[:4]}')
    require(candidate in shapes and len(shapes) == baseline['counts']['solids'] + 1,
            'NO_GEOMETRIC_CHANGE: solide candidat absent ou fermeture différente')
    return records, shapes, candidate


def original_definitions(assembly, entry, baseline):
    old = {key.partition('#')[2]: val for key, val in baseline['objects'].items() if key.startswith(f'{entry}#')}
    require({obj.Name for obj in assembly.Objects} == old.keys() | {FEATURE}, 'NATIVE_OBJECTS_MISMATCH')
    expected_shapes = sum('shape' in val for val in baseline['objects'].values())
    changed = {}
    for name, row in old.items():
        obj = assembly.getObject(name)
        require(obj.TypeId == row['type'] and obj.Label == row['label'] and not STATE.intersection(obj.State),
                f'NATIVE_ROOT_OBJECT_MISMATCH: {name}')
        for prop in ('Placement', 'LinkPlacement'):
            if prop in row:
                require(list(getattr(obj, prop).toMatrix().A) == row[prop],
                        f'NATIVE_DEFINITION_PLACEMENT_MISMATCH: {name}.{prop}')
        shape = getattr(obj, 'Shape', None)
        digest = native.geometry.shape_sha256(shape) if shape is not None and not shape.isNull() else None
        before = row.get('shape', {}).get('brep_sha256')
        if before != digest:
            changed[name] = {'before_sha256': before, 'after_sha256': digest}
    require(changed.keys() == {'Ensemble'} and all(changed['Ensemble'].values()),
            f'NATIVE_BREP_DIFFERENCE_SCOPE: {list(changed)}')
    return dict(inherited=expected_shapes, unchanged=expected_shapes - len(changed),
                unchanged_linked_document_contents=len(baseline['documents']) - 1,
                changed_aggregate=changed['Ensemble'])


def aabb_near(first, second, tolerance=DISTANCE_TOLERANCE_MM):
    a, b = first.BoundBox, second.BoundBox
    return all(getattr(a, axis + 'Min') <= getattr(b, axis + 'Max') + tolerance
               and getattr(b, axis + 'Min') <= getattr(a, axis + 'Max') + tolerance for axis in 'XYZ')


def face_contact_area(first, second):
    contacts = (left.common(right) for left in first.Faces for right in second.Faces if aabb_near(left, right))
    areas = [contact.Area for contact in contacts if not contact.isNull()]
    require(all(math.isfinite(area) and area >= 0 for area in areas), 'NATIVE_CONTACT_INCONCLUSIVE')
    return sum(areas)


def inspect_collision(shapes, candidate, support, domain):
    model = shapes[candidate]
    expected = {support['carrier_solid_occurrence']: support['expected_carrier_contact_area_mm2'],
                support['isolator_solid_occurrence']: support['expected_isolator_contact_area_mm2']}
    require(len(expected) == 2 and expected.keys() <= shapes.keys(), 'NATIVE_COMPONENT_ABSENT: contacts')
    measured = {}
    for key, other in sorted(shapes.items()):
        if key == candidate or (key not in expected and not aabb_near(model, other)):
            continue
        relation = None
        if key in expected:
            relation = {'kind': 'functional_contact', 'pair': [candidate, key],
                        'justification': WARNING}
        result = native.geometry.inspect_pair(model, other, candidate, key, relation=relation,
                                              volume_tolerance_mm3=VOLUME_TOLERANCE_MM3,
                                              distance_tolerance_mm=DISTANCE_TOLERANCE_MM)
        require(result['status'] != 'unknown', f'NATIVE_COLLISION_INCONCLUSIVE: {key} {result.get("error", "")}')
        require(result['status'] == 'pass', f'COLLISION_FORBIDDEN: {key}')
        require(key in expected or result['clearance_mm'] > DISTANCE_TOLERANCE_MM, f'CONTACT_FORBIDDEN: {key}')
        if key in expected:
            area = face_contact_area(model, other)
            require(result['authorized_relation'] and abs(area - expected[key]) <= AREA_TOLERANCE_MM2,
                    f'NATIVE_CONTACT_MISMATCH: {key} {area} mm²')
            result['contact_area_mm2'] = area
        measured[key] = result
    neighbors = dict(domain['native_feasibility_probe']['critical_neighbors'])
    neighbors['nearest'] = {'occurrence': domain['native_feasibility_probe']['closest_other_occurrence'],
                            'distance_mm': domain['native_feasibility_probe']['min_other_distance_mm']}
    distances = {}
    for spec in neighbors.values():
        key = spec['occurrence']
        require(key in shapes, f'NATIVE_COMPONENT_ABSENT: {key}')
        distance = model.distToShape(shapes[key])[0]
        require(math.isfinite(distance) and distance > DISTANCE_TOLERANCE_MM
                and abs(distance - spec['distance_mm']) <= DISTANCE_TOLERANCE_MM,
                f'NATIVE_PROTECTED_CLEARANCE_MISMATCH: {key} {distance} mm')
        distances[key] = distance
    return dict(visible_existing_solids=len(shapes) - 1, exact_pairs=len(measured),
                rejected_by_aabb=len(shapes) - 1 - len(measured), positive_overlap_count=0,
                observed_pairs=measured, observed_protected_distances_mm=distances,
                volume_tolerance_mm3=VOLUME_TOLERANCE_MM3,
                distance_tolerance_mm=DISTANCE_TOLERANCE_MM)


def relative_name(entry, occurrence):
    prefix = f'{Path(entry).relative_to(CAD).as_posix()}#'
    require(occurrence.startswith(prefix), f'NATIVE_COMPONENT_ABSENT: {occurrence}')
    return occurrence.removeprefix(prefix)


def build_support(assembly, entry, support):
    anchor = support['carrier_solid_occurrence']
    binding = Assembly(assembly, {TARGET: relative_name(entry, anchor), ENGINE_ID: f'Ensemble/{FEATURE}'})
    frame = binding.world(TARGET).multiply(pose(support['placement']).toMatrix())
    require(all(abs(a - b) <= DISTANCE_TOLERANCE_MM for a, b in
                zip(describe_pose(frame)['translation_mm'], support['origin_mm'], strict=True)),
            'NATIVE_ANCHOR_FRAME_MISMATCH')
    require(assembly.getObject(FEATURE) is None, 'NATIVE_CANDIDATE_NAME_ALREADY_USED')
    native.add_box(assembly, {'id': ENGINE_ID, 'origin_mm': [0, 0, 0], 'size_mm': support['size_mm']})
    obj = assembly.getObject(FEATURE)
    assembly.getObject('Ensemble').addObject(obj)
    binding.set_world(ENGINE_ID, frame)
    obj.Label = f'{ENGINE_ID} | {WARNING}'
    for name, value in FENCES.items():
        kind = 'App::PropertyBool' if isinstance(value, bool) else 'App::PropertyString'
        obj.addProperty(kind, name, SCOPE)
        setattr(obj, name, value)
    obj.addProperty('App::PropertyString', 'D1AnchorOccurrence', SCOPE)
    obj.D1AnchorOccurrence = anchor
    obj.addProperty('App::PropertyString', 'D1IsolatorOccurrence', SCOPE)
    obj.D1IsolatorOccurrence = support['isolator_solid_occurrence']
    require(assembly.recompute([obj], True, True) == 1 and not STATE.intersection(obj.State), 'NATIVE_BUILD_FAILED')


def inspect_support(assembly, entry, support, candidate, record, shape):
    obj = assembly.getObject(FEATURE)
    check = native.geometry.inspect_solid(shape)
    require(obj is not None and obj.TypeId == 'Part::Box' and obj.EngineId == ENGINE_ID
            and check['status'] == 'pass' and math.isfinite(shape.Volume) and shape.Volume > VOLUME_TOLERANCE_MM3
            and all(getattr(obj, key) == value for key, value in FENCES.items())
            and obj.D1AnchorOccurrence == support['carrier_solid_occurrence']
            and obj.D1IsolatorOccurrence == support['isolator_solid_occurrence'], 'NO_GEOMETRIC_CHANGE: natif ou métadonnées')
    dimensions = [float(getattr(obj, prop).Value) for prop in ('Length', 'Width', 'Height')]
    binding = Assembly(assembly, {TARGET: relative_name(entry, support['carrier_solid_occurrence'])})
    expected = binding.world(TARGET).multiply(pose(support['placement']).toMatrix())
    require(dimensions == support['size_mm'] and equal_matrix(obj.getGlobalPlacement().toMatrix(), expected),
            'NATIVE_BUILD_DIMENSIONS_MISMATCH')
    # A placed occurrence returned by Part.getShape can encode equivalent
    # OCCT location chains differently after a save. Fingerprint the actual
    # native BRep in the part's local frame and check the root pose separately.
    local_shape = obj.Shape.copy().cleaned()
    local_shape.Placement = native.App.Placement()
    return dict(object_id=f'{entry}#{obj.Name}', occurrence_path=f'{CAD.as_posix()}/{candidate}',
                engine_id=obj.EngineId, native_type=obj.TypeId, shape_sha256=native.geometry.shape_sha256(local_shape),
                volume_mm3=shape.Volume, size_mm=dimensions, bounds_mm=native.bounds(shape),
                matrix=record['matrix'], **FENCES)


def verify_mapping(paths, mapping, xlinks, support):
    def observe(row):
        path = row['cad_relative_occurrence']
        require(path in paths, f'NATIVE_COMPONENT_ABSENT: {path}')
        saved = paths[path]
        pairs = (('type', 'type'), ('visible', 'visible'), ('native_id', 'native_id'),
                 ('matrix_row_major', 'matrix'), ('definition_sha256', 'definition_sha256'),
                 ('saved_brep_sha256', 'shape_sha256'), ('saved_bbox_mm', 'bounds_mm'))
        prefix = f'{CAD.as_posix()}/'
        require(row['freecad_object'] == prefix + saved['object'] and row['definition'] == prefix + saved['definition']
                and all(left not in row or row[left] == saved.get(right) for left, right in pairs),
                f'NATIVE_MAPPING_MISMATCH: {path}')

    link_keys = {(row['origin'], row['property'], row['serialized_file'], row['target']) for row in xlinks}
    required = ('iso', TARGET, 'harness:f40', 'harness:f41', 'guide:p72', 'guide:p73', 'power:pdb',
                'interface:can1', 'battery:envelope')
    require(set(required) <= mapping.keys(), 'NATIVE_COMPONENT_ABSENT: liaisons requises')
    require(mapping[TARGET]['cad_relative_occurrence'] == support['carrier_occurrence']
            and any(row['cad_relative_occurrence'] == support['carrier_solid_occurrence']
                    for row in mapping[TARGET]['native_geometry'])
            and any(row['cad_relative_occurrence'] == support['isolator_solid_occurrence']
                    for row in mapping['iso']['native_geometry']), 'NATIVE_MAPPING_MISMATCH: appuis')
    for name, row in mapping.items():
        if name == 'interface:can1':
            require(row['status'] == 'UNKNOWN' and row['occurrence'] is None, 'NATIVE_CAN1_STATUS_MISMATCH')
            continue
        observe(row)
        for geometry in row.get('native_geometry', []):
            observe(geometry)
        if row.get('visual_port_proxy'):
            observe(row['visual_port_proxy'])
        for link in row.get('xlink_chain', []):
            key = (f'{link["owner_file"]}#{link["owner_object"]}', link['property'], link['raw_file'],
                   f'{link["target_file"]}#{link["target_object"]}')
            require(key in link_keys, f'XLINK_MAPPING_MISMATCH: {key[0]}')


def presentation_members(path):
    with ZipFile(path) as archive:
        return {member.filename: (member, archive.read(member)) for member in archive.infolist()
                if member.filename == 'GuiDocument.xml' or member.filename.startswith('ShapeAppearance')}


def retain_presentation(path, presentation):
    """FreeCAD App saves geometry headlessly. Carry over the existing views byte for byte."""
    temporary = path.with_name(f'.d1-view-{uuid4().hex}.tmp')
    try:
        with ZipFile(path) as native_archive, ZipFile(temporary, mode='x') as output:
            for member in native_archive.infolist():
                require(member.filename not in presentation, f'NATIVE_PRESENTATION_MEMBER_CONFLICT: {member.filename}')
                output.writestr(member, native_archive.read(member))
            for member, content in presentation.values():
                output.writestr(member, content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    require({name: row[1] for name, row in presentation_members(path).items()} ==
            {name: row[1] for name, row in presentation.items()}, 'NATIVE_PRESENTATION_CHANGED')


def persisted_support_brep(path):
    with ZipFile(path) as archive:
        tree = ElementTree.fromstring(archive.read('Document.xml'))
        shapes = tree.findall(f"./ObjectData/Object[@name='{FEATURE}']/Properties/"
                              "Property[@name='Shape'][@type='Part::PropertyPartShape']/Part")
        require(len(shapes) == 1, 'NATIVE_SAVED_BREP_PROPERTY_MISSING_OR_AMBIGUOUS')
        member = shapes[0].get('file')
        require(member == f'{FEATURE}.Shape.brp' and archive.namelist().count(member) == 1,
                'NATIVE_SAVED_BREP_MEMBER_MISSING_OR_AMBIGUOUS')
        payload = archive.read(member)
        require(payload, 'NATIVE_SAVED_BREP_MEMBER_EMPTY')
        return member, hashlib.sha256(payload).hexdigest()


def execute(mode, root, job, report):
    handoff = read(PROOF)
    entry, hashes = job['entry'], job['native_sha256']
    require(entry == handoff['private_copy']['root'] and job['source_sha256'] == handoff['private_copy']['root_sha256']
            and hashes.get(entry) == job['source_sha256'], 'D0_SOURCE_SHA_MISMATCH')
    require(all(type(job.get(key)) is type(value) and job.get(key) == value for key, value in FENCES.items()),
            'EXPERIMENTAL_SCOPE_MISMATCH')
    require(job['operation'] in (OPERATION, f'{OPERATION}({TARGET})') and job['target'] == TARGET,
            'UNSUPPORTED_NATIVE_OPERATION')
    baseline = sealed_json(job, 'occurrence_inventory', handoff['inventory']['full']['sha256'])
    definitions = sealed_json(job, 'definition_inventory', handoff['inventory']['definitions']['sha256'])
    require(hashes == {path: doc['sha256'] for path, doc in definitions['documents'].items()}, 'D0_NATIVE_CLOSURE_MISMATCH')
    mapping = sealed_json(job, 'mapping', guard.sha256(DEPLOYED_EVIDENCE / 'cartographer_mapping.json'), root.parent)
    domain = sealed_json(job, 'domain', guard.sha256(DEPLOYED_EVIDENCE / 'experimental_domain.json'), root.parent)
    require(all(document.get('source_sha256') == job['source_sha256'] and
                all(document.get(key) == value for key, value in FENCES.items()) for document in (mapping, domain))
            and domain['operation'] == OPERATION and domain['target'] == TARGET
            and mapping['baseline_inventory_sha256'] == handoff['inventory']['full']['sha256']
            and mapping['source_closure_sha256'] == handoff['source']['closure']['sha256'], 'EXPERIMENTAL_DOMAIN_MISMATCH')
    support = domain['support']
    require(job['rotation_xyzw'] == support['placement']['rotation_xyzw'], 'NATIVE_ROTATION_MISMATCH')
    for key in ('carrier_solid_occurrence', 'isolator_solid_occurrence'):
        require(support[key] in baseline['paths'], f'NATIVE_COMPONENT_ABSENT: {support[key]}')
    current = file_hashes(root, hashes)
    building = mode == 'build'
    build_path = canonical(Path(job['build_report']))
    require(build_path == root.parent / 'build.json', 'PRIVATE_STAGE_FORBIDDEN')
    old_build = None if building else read(build_path)
    if building:
        require(current == hashes, 'D0_STAGE_SHA_MISMATCH')
    else:
        require(old_build['phase'] == 'build' and old_build['status'] == 'PASS' and old_build['finalized']
                and old_build['pid'] != report['pid'] and old_build['entry'] == entry and
                current == {**hashes, entry: old_build['root_sha256']}, 'NATIVE_REOPEN_INPUT_MISMATCH')
    xlinks = original_xlinks(root, hashes)
    require(len(xlinks) == handoff['xlinks']['count'], 'XLINK_SERIALIZED_COUNT_MISMATCH')
    verify_mapping(baseline['paths'], mapping['occurrences'], xlinks, support)
    links_identity = sha_json(xlinks)
    if not building:
        require(links_identity == old_build['xlinks']['serialized_identity'], 'XLINK_SERIALIZED_TARGETS_MISMATCH')
    assembly, environment = open_stage(root, entry, hashes, definitions)
    if building:
        build_support(assembly, entry, support)
    records, shapes, candidate = saved_occurrences(assembly, root, entry, hashes, baseline)
    result = inspect_support(assembly, entry, support, candidate, records[candidate], shapes[candidate])
    collisions = inspect_collision(shapes, candidate, support, domain)
    breps = original_definitions(assembly, entry, definitions)
    geometry_identity = sha_json({'candidate': result, 'aggregate': breps['changed_aggregate']})
    if building:
        presentation = presentation_members(root / entry)
        require('GuiDocument.xml' in presentation, 'NATIVE_PRESENTATION_MISSING')
        # Set the FreeCAD preference in memory in this isolated child. The
        # transaction owns exactly one output and needs no copy of its input.
        native.App.ParamGet('User parameter:BaseApp/Preferences/Document').SetInt('CountBackupFiles', 0)
        assembly.save()
        retain_presentation(root / entry, presentation)
    after = file_hashes(root, hashes)
    require(after[entry] != hashes[entry] and all(after[key] == hashes[key] for key in hashes if key != entry),
            'NATIVE_SAVED_PATHS_MISMATCH')
    require(original_xlinks(root, hashes) == xlinks, 'XLINK_SERIALIZED_TARGETS_MISMATCH')
    saved_identity = saved_root_content(root / entry)
    saved_member, saved_brep_sha = persisted_support_brep(root / entry)
    report.update(entry=entry, modified_paths=[entry], native_candidate=result,
                  geometry_identity=geometry_identity, saved_content_identity=saved_identity,
                  root_sha256=after[entry], source_sha256=hashes[entry], environment=environment,
                  candidate_occurrence_brep_sha256=records[candidate]['shape_sha256'],
                  saved_candidate_brep_member=saved_member, saved_candidate_brep_sha256=saved_brep_sha,
                  xlinks=dict(serialized=len(xlinks), resolved=environment['live_links'], mismatch=0,
                              serialized_identity=links_identity),
                  placements=dict(inherited=len(baseline['paths']), unchanged=len(baseline['paths']), mismatch=0),
                  breps=breps, collisions=collisions, save_performed=building)
    if not building:
        require(after == current and saved_identity == old_build['saved_content_identity'], 'NATIVE_REOPEN_CHANGED_ARCHIVE')
        require(saved_brep_sha == old_build['saved_candidate_brep_sha256'], 'NATIVE_SAVED_BREP_CHANGED')
        require(geometry_identity == old_build['geometry_identity'], 'NATIVE_SAVE_NONDETERMINISTIC')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('build', 'reopen'))
    parser.add_argument('root', type=Path)
    parser.add_argument('job', type=Path)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    job = read(canonical(args.job))
    stage_paths(args.root, args.job, args.report, Path(job['workspace']), args.mode)
    marker = canonical(args.root.parent / f'.{args.mode}.started')
    with marker.open('xb') as lock:
        lock.write(str(os.getpid()).encode('ascii'))
    job_sha256 = guard.sha256(args.job)
    report = dict(schema='v3.d1.native_worker/1', status='FAIL', phase=args.mode, pid=os.getpid(),
                  finalized=False, job_sha256=job_sha256, **FENCES)
    code = 2
    try:
        execute(args.mode, args.root, job, report)
        require(guard.sha256(args.job) == job_sha256, 'NATIVE_JOB_CHANGED')
        report['status'] = 'PASS'
        code = 0
    except Exception as error:
        report['reason'] = str(error)
        traceback.print_exc()
    finally:
        report['documents_closed'] = close_all()
        report['finalized'] = report['documents_closed']
        if not report['finalized']:
            report.update(status='FAIL', reason='NATIVE_DOCUMENTS_NOT_CLOSED')
            code = 2
        publish(args.report, report)
    sys.stdout.flush()
    sys.stderr.flush()
    # Même finalisation que le constructeur C.4 après fermeture de la CAO.
    os._exit(code)


if __name__ == '__main__':
    main()
