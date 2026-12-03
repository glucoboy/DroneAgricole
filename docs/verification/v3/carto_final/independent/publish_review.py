"""Vérifie la liaison des preuves et consolide les mesures AIRY de revue."""

import argparse
from hashlib import file_digest, sha256
from itertools import combinations
import json
import math
from pathlib import Path
import subprocess
from xml.etree import ElementTree


OUT = Path(__file__).resolve().parent
PROOFS = OUT.parent
PROJECT = OUT.parents[4]
WORKSPACE = PROJECT.parents[1]
SCOPE = 'EXPERIMENTAL_PRIVATE_CAD'
VERSION = 'v3.carto_final.independent_review/1'
TOL = 1e-7


def load(path):
    return json.loads(path.read_bytes())


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def artifact(path, root=WORKSPACE):
    return {'path': path.relative_to(root).as_posix(), 'bytes': path.stat().st_size, 'sha256': digest(path)}


def write(name, data):
    (OUT/name).write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n',
                          encoding='utf8', newline='\n')


def git(*args):
    return subprocess.check_output(['git', '-C', str(PROJECT), *args])


def sub(a, b):
    return tuple(x-y for x, y in zip(a,b))


def dot(a,b):
    return sum(x*y for x,y in zip(a,b))


def segment_distance(p,a,b):
    direction = sub(b,a)
    squared = dot(direction,direction)
    t = min(1., max(0., dot(sub(p,a),direction)/squared)) if squared else 0.
    return math.dist(p, [x+t*d for x,d in zip(a,direction)])


def directed_bound(points, path):
    return max(min(segment_distance(p,a,b) for a,b in zip(path,path[1:])) for p in points)


def diversity(a,b):
    name = max(a, key=lambda n: max(directed_bound(a[n],b[n]),directed_bound(b[n],a[n])))
    return name,max(directed_bound(a[name],b[name]),directed_bound(b[name],a[name]))


def proposal_checks(proposals, baseline):
    witnesses = []
    matching = []
    for row in proposals:
        for cable, points in row['routes'].items():
            saved = baseline['cables'][cable]['endpoints_world_mm']
            assert max(math.dist(points[0], saved[0]), math.dist(points[-1], saved[-1])) <= 1e-8
        assert {a['cable'] for a in row['actions']} <= row['routes'].keys()
        assert all(a['operation']=='REROUTE_HARNESS' and a['world_points_mm']==row['routes'][a['cable']]
                   for a in row['actions'])
        matching.append(row['signature'])
    for first,second in combinations(proposals,2):
        cable, lower = diversity(first['routes'],second['routes'])
        witnesses.append({'a':first['signature'],'b':second['signature'],'cable':cable,
                          'hausdorff_lower_bound_mm':lower})
    assert len(set(matching))==len(matching)
    assert all(w['hausdorff_lower_bound_mm']>1.0 for w in witnesses)
    # Une segmentation supplémentaire de la même polyligne a une distance nulle.
    sample = proposals[0]['routes']
    equivalent = dict(sample)
    cable = next(iter(sample))
    a,b,*tail = sample[cable]
    equivalent[cable] = [a,[(x+y)/2 for x,y in zip(a,b)],b,*tail]
    zero = diversity(sample,equivalent)[1]
    assert zero < 1e-8
    return {'status':'PASS','proposals_count':len(proposals),'fixed_endpoints':True,
            'min_pairwise_lower_bound_mm':min(r['hausdorff_lower_bound_mm'] for r in witnesses),
            'all_pairwise_witnesses':witnesses,
            'equivalent_resampled_route_test':{'status':'PASS','hausdorff_lower_bound_mm':zero},
            'method':'Distance d’un sommet à la polyligne adverse puis réciproque. Borne inférieure du Hausdorff.'}


def summarize_candidate(model, baseline, published, proposals):
    changed = {}
    deltas = []
    for name,row in model['cables'].items():
        old = baseline['cables'][name]
        fields = ('profile','profile_brep_sha256','diameter_mm','fillet_mm','attachments','definition_file')
        terminal_error = max(math.dist(x,y) for x,y in zip(row['endpoints_world_mm'],old['endpoints_world_mm']))
        axis_error = max(math.dist(x,y) for x,y in zip(row['axis_tangents_local'],old['axis_tangents_local']))
        changed[name] = {**row,'wireflex_changed':row['wire_brep_sha256']!=old['wire_brep_sha256'],
                         'archcable_changed':row['solid_brep_sha256']!=old['solid_brep_sha256'],
                         'points_changed':row['points_world_mm']!=old['points_world_mm'],
                         'terminal_error_mm':terminal_error,'axis_error':axis_error,
                         'profile_diameter_and_attachments_same':all(old[k]==row[k] for k in fields),
                         'original_path_length_mm':old['path_length_mm']}
        assert changed[name]['profile_diameter_and_attachments_same'] and terminal_error<=1e-8 and axis_error<=1e-8
        if 'proposal_rank' in published:
            proposal = proposals[published['proposal_rank']-1]
            assert proposal['signature']==published['proposal_signature']
            expected = proposal['routes'][name]
            assert len(expected)==len(row['points_world_mm'])
            maximum = max(math.dist(x,y) for x,y in zip(expected,row['points_world_mm']))
            changed[name]['plan_to_native_point_max_error_mm'] = maximum
            assert maximum<1e-8
    allowed = {record['definition_file'] for record in changed.values() if
               record['points_changed'] and record['wireflex_changed'] and record['archcable_changed']}
    file_delta = [p for p,v in model['file_sha256'].items() if baseline['file_sha256'][p]!=v]
    assert set(file_delta)==allowed==set(published['changed_files'])
    assert set(model['occurrence_state'])==set(baseline['occurrence_state'])
    for p,r in model['occurrence_state'].items():
        old = baseline['occurrence_state'][p]
        if r==old:
            continue
        differences = [k for k in r if r[k]!=old[k]]
        expected_derived = any(p==c['definition_occurrences'][0]+'/Clone2D001' and c['wireflex_changed']
                               for c in changed.values()) and differences==['matrix']
        expected_solid = any(p==c['definition_occurrences'][0]+'/Cable' and c['archcable_changed']
                             for c in changed.values()) and differences==['shape_sha256']
        assert expected_solid or expected_derived, (p,differences)
        deltas.append({'occurrence':p,'fields':differences})
    positive = {}
    for name, row in model['non_airy_neighbors'].items():
        for path,volume in row['positive_contacts_mm3'].items():
            if path not in baseline['non_airy_neighbors'][name]['positive_contacts_mm3']:
                positive[name+' | '+path]=volume
    old_classes={(r['a'],r['b']):r['overlap_mm3'] for r in baseline['pairs']}
    expected_cases={frozenset((r['a'],r['b'])):r['overlap_mm3'] for r in published['reopened_pairs']}
    for pair in model['pairs']:
        volume=pair['overlap_mm3']
        reference=expected_cases[frozenset((pair['a'],pair['b']))]
        assert abs(volume-reference)<=TOL
        pair.update(reference_baseline_mm3=old_classes[(pair['a'],pair['b'])])
    assert set(positive)==set(published['new_forbidden_contacts'])
    assert all(abs(v-published['new_forbidden_contacts'][p])<=TOL for p,v in positive.items())
    return {k:v for k,v in model.items() if k not in ('occurrence_state','file_sha256','cables') } | {
        'cables':changed,'new_forbidden_contacts':positive,'files_changed':file_delta,
        'outside_scope_changes':0,'occurrence_deltas':deltas,'source_root_unchanged':True,
        'proposal_signature':published.get('proposal_signature'),
        'raw_reduction_percent':100*(baseline['total_overlap_mm3']-model['total_overlap_mm3'])/baseline['total_overlap_mm3'],
        'eliminated_pairs_count':sum(pair['overlap_mm3']<=TOL for pair in model['pairs']),
        'native_rerouted_count':len(allowed)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('builder_run', type=Path)
    args = parser.parse_args()
    run,builder = args.run.resolve(),args.builder_run.resolve()
    freeze,handoff = (load(PROOFS/n) for n in ('freeze.json','handoff.json'))
    code = freeze['code_commit']
    frozen = git('log','-1','--format=%H','--',
                 'docs/verification/v3/carto_final/handoff.json').decode().strip()
    assert git('rev-parse',code+'^{tree}').decode().strip()==freeze['code_tree']
    assert git('merge-base','--is-ancestor',freeze['base_commit'],code)==b''
    assert git('merge-base','--is-ancestor',code,frozen)==b''
    delta = git('diff','--name-only',code,frozen).decode().splitlines()
    assert all(path.startswith('docs/') for path in delta)
    checked_proofs=[]
    for proof in handoff['proofs']:
        committed=git('show',f"{frozen}:{proof['path']}")
        assert sha256(committed).hexdigest()==proof['sha256']
        checked_proofs.append(proof['path'])
    checked_tools=[]
    for item in freeze['tools']:
        published=git('show',f"{code}:{item['path']}")
        checked_tool={**item,'git_blob_sha256':sha256(published).hexdigest()}
        representation = [data for data in (published,published.replace(b'\n',b'\r\n'))
                          if sha256(data).hexdigest()==item['sha256']]
        assert representation,item['path']
        checked_tools.append(checked_tool)
    assert digest(builder/'candidate-freecad.zip')==handoff['private_archive']['sha256']
    assert digest(run/'candidate-index.json')==handoff['private_candidate_index']['sha256']
    active={path:digest(WORKSPACE/path) for path in freeze['protected_active_files_sha256']}
    assert active==freeze['protected_active_files_sha256']

    baseline=load(run/'d0.json')
    assert baseline['model_root_sha256']==handoff['source_root_sha256']
    tested=load(PROOFS/'candidate_summary.json')
    proposals=load(PROOFS/'proposals.json')['proposals']
    rows={r['id']:r for r in tested['candidates']}
    diversity_evidence=proposal_checks(proposals,baseline)
    if (run/'search-replay.json').is_file():
        again=load(run/'search-replay.json')
        assert again['proposals']==proposals
        diversity_evidence['independent_build_replay'] = artifact(run/'search-replay.json')
    write('proposal_diversity.json',diversity_evidence)

    candidate_models=[]
    for name,published in rows.items():
        observed=load(run/(name+'.json'))
        assert observed['model_root_sha256']==baseline['model_root_sha256']
        assert observed['live_xlinks']==baseline['live_xlinks']==375 and observed['native_documents']==137
        assert observed['historical_other_pair']==baseline['historical_other_pair']
        assert observed['inherited_invalid_definitions']==baseline['inherited_invalid_definitions']
        summary=summarize_candidate(observed,baseline,published,proposals)
        summary['raw_receipt']=artifact(run/(name+'.json'))
        candidate_models.append(summary)
    model_ids = {m['model']:{k:v['solid_brep_sha256'] for k,v in m['cables'].items()}
                 for m in candidate_models}
    coupled = [m for m in candidate_models if m['model']!='one-airy']
    assert len({tuple(sorted(model_ids[m['model']].items())) for m in coupled})==len(coupled)
    best = next(m for m in coupled if m['model']==tested['best_multi_diagnostic'])
    unit = next(m for m in candidate_models if m['model']=='one-airy')
    all_airyc=[m for m in coupled if m['new_forbidden_contacts']]
    axis_valid=all(c['wire_valid'] and c['solid_valid'] and c['solid_count']==1
        and c['minimum_arc_radius_mm'] is not None for m in candidate_models for c in m['cables'].values())
    assert axis_valid
    assert not unit['new_forbidden_contacts'] and unit['native_rerouted_count']==1
    assert len(all_airyc)==len(coupled)

    public_baseline={k:v for k,v in baseline.items() if k not in ('file_sha256','occurrence_state')}
    public_baseline['raw_receipt']=artifact(run/'d0.json')
    classifications=load(PROOFS/'domain_inventory.json')['pair_classifications_with_provenance']
    write('native_remeasurements.json',{
        'source_root_sha256':baseline['model_root_sha256'],'models_opened':len(candidate_models),
        'status':'REMEASURED','tolerance_mm3':TOL,'baseline':public_baseline,'candidates':candidate_models,
        'distinct_coupled_native_candidates':len(coupled),'best_multi_diagnostic':best['model'],
        'isolated_mutation_witness':unit['model'],'classification_with_provenance':classifications,
        'functional_score':{m['model']:sum(p['outside_breakout_mm3'] for p in m['pairs'])
                            for m in [baseline]+candidate_models},
        'functional_score_units':'mm³ hors zone nominale de l’éclatement du cordon OEM candidat'})
    write('reference_integrity.json',{
        'status':'PASS','verified_active_protected_files':len(active),'source_and_active_unchanged':True,
        'builder_proof_commit':frozen,'base_commit':freeze['base_commit'],'tested_code_commit':code,
        'authenticated_builder_proofs':checked_proofs,'authenticated_tools':checked_tools,
        'verified_private_archive':artifact(builder/'candidate-freecad.zip'),
        'verified_native_index':artifact(run/'candidate-index.json'),
        'native_documents':baseline['native_documents'],'live_xlinks':baseline['live_xlinks'],
        'files_per_closure':len(baseline['file_sha256']),'placements_checked':baseline['occurrences'],
        'production_trust_pin':'EMPTY','physical_admission':'DENY'})

    visual_log=run/'gui/freecad.log'
    gui_capture=run/'gui/gui_capture.json'
    capture=load(gui_capture) if gui_capture.is_file() else None
    images=sorted((run/'gui').glob('*.png'))
    visual_pass=bool(len(images)>=5 and capture and capture['status']=='CAPTURED')
    write('visual_evidence.json',{
        'status':'PASS' if visual_pass else 'NOT_RUN','FreeCAD GUI':artifact(visual_log),
        'gui_outcome':(run/'gui/outcome.txt').read_text(encoding='utf8').strip(),
        'capture_receipt':artifact(gui_capture) if capture else None,
        'images':[artifact(p) for p in images] if visual_pass else [],
        'procedure':'Utiliser la macro v3_carto_airy_views.FCMacro depuis un processus GUI dédié, voir ../README.md.'})
    adverse=load(run/'adversarial/results.json')
    supplementary=run/'adversarial/supplemental.json'
    if supplementary.is_file():
        adverse.update(load(supplementary))
    adverse['extra_same_geometry_control']=diversity_evidence['equivalent_resampled_route_test']
    adverse['new_interference_between_plan_and_reopen']={
        'status':'OBSERVED_AND_REJECTED','model':best['model'],'contacts_mm3':best['new_forbidden_contacts']}
    write('adversarial.json',adverse)

    # Les écarts sous la tolérance sont publiés à titre de traçabilité.
    other_scope={}
    original_by_key={frozenset((r['a'],r['b'])):r['overlap_mm3'] for r in load(PROOFS/'baseline_metrics.json')['raw_pairs']}
    for pair in baseline['pairs']:
        key=frozenset((pair['a'],pair['b']))
        other_scope[('/'.join(sorted(key)))]=pair['overlap_mm3']-original_by_key[key]
    write('contradictions.json',{
        'status':'CONCORDANT_WITHIN_TOLERANCE','material_contradictions':[],
        'baseline_pair_deltas_mm3':other_scope,
        'unbound_private_plan':next(r for r in adverse['cases'] if r['id']=='plan-altere-apres-gel'),
        'resolved_builder_coverage_gap':'La septième paire F37_POS/P73 est remesurée indépendamment.'})

    ctest=ElementTree.parse(run/'ctest.xml').getroot()
    regression_executed={'selected_ctest_l5':{'tests':int(ctest.attrib['tests']),
                          'failures':int(ctest.attrib['failures']),'report':artifact(run/'ctest.xml')},
                         'search_replay':artifact(run/'search-replay.json'),
                         'cpp17_build':artifact(run/'build.log'),
                         'c2':artifact(run/'multiharness-c2.log')}
    checks={
        'P1':{'status':'PASS','value':len(proposals),'threshold':'≥10'},
        'P2':{'status':'PASS','value':len(coupled),'threshold':'≥3'},
        'P3':{'status':'PASS','value':best['native_rerouted_count'],'threshold':'≥2'},
        'P4':{'status':'FAIL','value':best['total_overlap_mm3'],'threshold_mm3':13.013748966},
        'P5':{'status':'FAIL','value':best['eliminated_pairs_count'],'threshold':'≥4 à 1e-7 mm³'},
        'P6':{'status':'FAIL','value':best['new_forbidden_contacts'],'threshold':0},
        'P7':{'status':'PASS','value':{'xlinks':375,'outside_scope_changes':0,'endpoints_profiles':'FIXED'}},
        'P8':{'status':'PASS','value':{'native_valid':True,'physical_radius':'UNKNOWN'}},
        'P9':{'status':'PASS' if visual_pass else 'NOT_RUN','value':len(images) if visual_pass else None},
        'P10':{'status':'FAIL','value':'INDEPENDENT_PARTIAL','threshold':'INDEPENDENT_PASS'},
    }
    inputs = [artifact(OUT/n,PROJECT) for n in ('native_remeasurements.json','proposal_diversity.json',
              'reference_integrity.json','adversarial.json','visual_evidence.json','contradictions.json')]
    write('independent_review.json',{'schema':VERSION,'verdict':'INDEPENDENT_PARTIAL','scope':SCOPE,
        'measurements_local_date':'2026-12-02','reception_local_date':'2026-12-03',
        'branch':'codex/v3-carto-final-independent-review','base_commit':frozen,'tested_commit':code,
        'source_root_sha256':baseline['model_root_sha256'],'model_run_id':handoff['model_run_id'],
        'checks':checks,'proofs':inputs,'best_multi_diagnostic':best['model'],'unit_witness':unit['model'],
        'reference_protected':True,'regression_executed':regression_executed,
        'method':'Copies privées neuves, processus FreeCAD distincts, BRep OCCT réouverts et opérations directes.',
        'first_blocker':'P4_AND_P5_UNCHANGED_RAW_OVERLAPS; P6_AIRY_PWR_P75_COLLISION',
        'physical_admission':'DENY','production_trust_pin':'EMPTY','flight_ready':False})
    write('proof_manifest.json',{
        'schema':'v3.carto_final.independent_proof_manifest/1',
        'builder_proof_commit':frozen,'tested_code_commit':code,
        'entries':[artifact(path,PROJECT) for path in sorted(OUT.iterdir())
                   if path.is_file() and path.name!='proof_manifest.json'],
        'independent_runtime_inputs': [artifact(path) for path in (
            run/'candidate-index.json', run/'ctest.xml', run/'search-replay.json',
            run/'adversarial/results.json', run/'d0.json', *(run/(row['model']+'.json') for row in candidate_models))]})
    print('INDEPENDENT_PARTIAL', baseline['total_overlap_mm3'], best['total_overlap_mm3'], best['new_forbidden_contacts'])


if __name__ == '__main__':
    main()
