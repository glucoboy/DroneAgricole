"""Recette FreeCAD App en lecture seule pour le contrôle E1 après transfert."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import time
import traceback


CHECKOUT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(CHECKOUT))

from convergence_manager.native import v3_d1_cartographer as d1
from electromechanical_engine.v3_native import observe_axis
from electromechanical_engine.xlink_native import collect, read, saved_root_content


def check(snapshot, candidate, report):
    handoff = read(d1.PROOF)
    entry = handoff['private_copy']['root']
    source = snapshot / 'copy'
    definitions = d1.sealed_json({
        'definitions': str(snapshot / 'private_inventory.json'),
        'definitions_sha256': handoff['inventory']['definitions']['sha256'],
    }, 'definitions', handoff['inventory']['definitions']['sha256'])
    baseline = d1.sealed_json({
        'occurrences': str(snapshot / 'root_occurrences_private.json'),
        'occurrences_sha256': handoff['inventory']['full']['sha256'],
    }, 'occurrences', handoff['inventory']['full']['sha256'])
    domain = read(d1.DEPLOYED_EVIDENCE / 'experimental_domain.json')
    receipt = read(candidate.parent / 'receipt.json')
    d1.require(os.getpid() not in (receipt['native_evidence']['build_pid'], receipt['native_evidence']['reopen_pid']),
               'E1_REOPEN_PROCESS_NOT_INDEPENDENT')
    support = domain['support']

    expected = {name: doc['sha256'] for name, doc in definitions['documents'].items()}
    before = d1.file_hashes(source, expected)
    after = d1.file_hashes(candidate, expected)
    d1.require(before == expected and before[entry] == handoff['source']['root_sha256'],
               'E1_D0_CLOSURE_DIGEST_MISMATCH')
    d1.require(after[entry] != before[entry] and after[entry] == receipt['candidate_root_sha256']
               and after == {**before, entry: after[entry]}, 'E1_FILE_DELTA_MISMATCH')
    old_links = d1.original_xlinks(source, before)
    new_links = d1.original_xlinks(candidate, after)
    d1.require(old_links == new_links and len(new_links) == handoff['xlinks']['count'],
               'E1_SERIALIZED_XLINK_MISMATCH')
    assembly, environment = d1.open_stage(candidate, entry, after, definitions)
    report.update(environment=environment, root_document=assembly.Name,
                  root_label=assembly.Label, source_sha256=before[entry],
                  candidate_sha256=after[entry], linked_files_unchanged=len(after) - 1,
                  xlinks=dict(serialized=len(new_links), resolved_live=environment['live_links'],
                              identity_sha256=d1.sha_json(new_links), mismatches=0))

    ensemble = assembly.getObject('Ensemble')
    root_before = definitions['objects'][definitions['root_object']]
    branches = [obj.Name for obj in ensemble.Group]
    d1.require(branches == [item.split('#', 1)[1] for item in root_before['group']] + [d1.FEATURE],
               'E1_ROOT_ASSEMBLY_MISMATCH')
    records, shapes, occurrence = d1.saved_occurrences(assembly, candidate, entry, after, baseline)
    result = d1.inspect_support(assembly, entry, support, occurrence, records[occurrence], shapes[occurrence])
    added = assembly.getObject(d1.FEATURE)
    current_root = ensemble.Shape
    box = current_root.BoundBox
    validity_cache = {}
    validity_checks = dict(native_checks=0, compound_checks=0, exact_cache_hits=0)
    root_after = dict(
        matrix=list(ensemble.Placement.toMatrix().A),
        bbox_mm=[box.XMin, box.YMin, box.ZMin, box.XMax, box.YMax, box.ZMax],
        volume_mm3=current_root.Volume, area_mm2=current_root.Area, type=current_root.ShapeType,
        solids=len(current_root.Solids),
        valid=d1.native.check_native_shape(current_root, validity_cache, validity_checks),
    )
    breps = d1.original_definitions(assembly, entry, definitions)
    root_after['brep_sha256'] = breps['changed_aggregate']['after_sha256']
    solid = d1.native.geometry.inspect_solid(shapes[occurrence])
    member, stored_brep = d1.persisted_support_brep(candidate / entry)
    d1.require(stored_brep == receipt['native_evidence']['saved_candidate_brep_sha256']
               and saved_root_content(candidate / entry) == receipt['native_evidence']['saved_content_identity'],
               'E1_SAVED_NATIVE_BREP_MISMATCH')
    report.update(root_object=ensemble.Name, branches=branches,
                  placements=dict(inherited=len(baseline['paths']), unchanged=len(baseline['paths']),
                                  additions=1, mismatches=0),
                  root_before=dict(matrix=root_before['Placement'], **root_before['shape']),
                  root_after=root_after, inherited_breps=breps,
                  support=result, support_area_mm2=shapes[occurrence].Area,
                  support_solid=solid, support_member=member, support_saved_brep_sha256=stored_brep,
                  support_occurrence_brep_sha256=records[occurrence]['shape_sha256'],
                  support_local_matrix=list(added.Placement.toMatrix().A))
    report['new_pairs'] = d1.inspect_collision(shapes, occurrence, support, domain)

    old_defects = read(d1.PROOF.parent / 'inherited_defects.json')
    historic_pairs = []
    for old in old_defects['known_forbidden_pairs']:
        a, b = old['a'], old['b']
        measured = d1.native.geometry.inspect_pair(
            shapes[a], shapes[b], a, b, clearance_mm=0,
            volume_tolerance_mm3=old['volume_tolerance_mm3'], distance_tolerance_mm=1e-6,
        )
        volume = measured['intersection_volume_mm3']
        original = old['intersection_volume_mm3']
        historic_pairs.append({
            'pair': [a, b], 'volume_mm3_d0': original, 'volume_mm3_e1': volume,
            'delta_mm3': None if volume is None else volume - original,
            'volume_tolerance_mm3': old['volume_tolerance_mm3'],
            'forbidden_confirmed': 'forbidden_interference' in measured['failures'],
            'measurement': measured,
        })
    report['historic_pairs'] = historic_pairs

    invalids = []
    for key in definitions['invalid_objects']:
        document_path, name = key.split('#', 1)
        document = next(doc for doc in d1.native.App.listDocuments().values()
                        if Path(doc.FileName).resolve() == (candidate / document_path).resolve())
        shape = document.getObject(name).Shape
        invalids.append(dict(object=key, valid_d0=False,
                             valid_e1=d1.native.check_native_shape(shape, validity_cache, validity_checks),
                             same_brep=d1.native.geometry.shape_sha256(shape)
                             == definitions['objects'][key]['shape']['brep_sha256']))
    report['inherited_invalid_objects'] = invalids
    report['occt_validity_checks'] = validity_checks

    cad = candidate / d1.CAD
    cad_hashes = {Path(path).relative_to(d1.CAD).as_posix(): digest for path, digest in after.items()}
    _, _, objects = collect(assembly, cad, cad_hashes)
    report['axes'] = {}
    for harness, old in old_defects['axes_and_port_proxies'].items():
        key = old['occurrence']
        axis = observe_axis(records[key], objects[key], d1.native.App, d1.native.builder, d1.native.geometry)
        report['axes'][harness] = dict(
            occurrence=key, before_mm=old['minimum_radius_mm'], after_mm=axis['minimum_radius_mm'],
            length_mm=axis['length_mm'], method=axis['radius_evidence'],
            same_axis_brep=axis['shape_sha256'] == old['shape_sha256'],
            radius_requirement_mm=None, physical_radius_status='UNKNOWN',
            physical_service_status='NOT_RUN', unknowns=axis['unknowns'],
        )

    d1.require(root_after['valid'] == root_before['shape']['valid']
               and all(pair['forbidden_confirmed'] and math.isclose(pair['volume_mm3_d0'], pair['volume_mm3_e1'],
                                                              rel_tol=1e-12, abs_tol=1e-6)
                   for pair in historic_pairs)
               and all(row['same_brep'] and not row['valid_e1'] for row in invalids)
               and all(row['same_axis_brep'] and row['before_mm'] == row['after_mm']
                       for row in report['axes'].values()), 'E1_INHERITED_GEOMETRY_CONTROL_DIVERGED')
    d1.require(d1.file_hashes(candidate, after) == after and d1.file_hashes(source, before) == before,
               'E1_READ_ONLY_VERIFICATION_CHANGED_FILES')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('candidate_copy', type=Path)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    snapshot, candidate, output = (item.resolve() for item in (args.snapshot, args.candidate_copy, args.report))
    run = candidate.parent.parent
    if (run.parent != Path.cwd().resolve() / '.runtime' / 'd1e1'
            or candidate != run / 'candidate' / 'copy' or output.parent != run
            or snapshot / 'copy' == candidate or output.exists()):
        parser.error('Utiliser une copie finale privée E1 et un fichier de preuve neuf dans son dossier de run.')
    start = time.monotonic()
    report = dict(schema='v3.d1e1.freecad_reopen/1', status='FAIL', pid=os.getpid(),
                  copy=str(args.candidate_copy), save=False, explicit_recompute=False)
    try:
        check(snapshot, candidate, report)
        report['status'] = 'PASS'
    except Exception as error:
        report['error'] = str(error)
        traceback.print_exc()
    finally:
        report['documents_closed'] = d1.close_all()
        report['duration_seconds'] = round(time.monotonic() - start, 3)
        report['finalized'] = report['documents_closed']
        report['script_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        with output.open('x', encoding='utf-8') as stream:
            json.dump(report, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write('\n')
        sys.stdout.flush()
        sys.stderr.flush()
    os._exit(0 if report['status'] == 'PASS' and report['finalized'] else 2)


if __name__ == '__main__':
    main()
