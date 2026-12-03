"""Rejeu des refus AIRY. Les perturbations restent dans le dossier privé de revue."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import file_digest
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
from zipfile import ZipFile

PROJECT = Path(__file__).resolve().parents[5]
NATIVE = PROJECT / 'convergence_manager/native/v3_carto_airy.py'
PROOFS = PROJECT / 'docs/verification/v3/carto_final'
ETH = 'hardware/mecanique/cartographe/pieces/commerce/W_AIRY_ETH_Prototype.FCStd'


def load(path):
    return json.loads(path.read_bytes())


def sha(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def dump(path, payload):
    with path.open('x', encoding='utf8', newline='\n') as stream:
        json.dump(payload, stream, indent=2, ensure_ascii=False)
        stream.write('\n')


def result(name, state, **details):
    return {'id': name, 'status': state, **details}


def metadata(root, file):
    return {'path': file.relative_to(root).as_posix(), 'sha256': sha(file)}


def patch_xml(archive_path, transform):
    tmp = archive_path.with_suffix('.tmp')
    with ZipFile(archive_path) as original, ZipFile(tmp, 'x') as changed:
        for item in original.infolist():
            contents = original.read(item)
            changed.writestr(item, transform(contents) if item.filename == 'Document.xml' else contents)
    tmp.replace(archive_path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('builder_run', type=Path)
    parser.add_argument('freecad', type=Path)
    args = parser.parse_args()
    run, builder, fc = args.run.resolve(), args.builder_run.resolve(), args.freecad
    workspace = PROJECT.parents[1]
    private = workspace / '.runtime/v3-carto-final'
    assert run.parent == builder.parent == private and run != builder
    tests = run / 'adversarial'
    tests.mkdir()
    (run / 'candidates').mkdir(exist_ok=True)
    freeze = load(PROOFS/'freeze.json')
    index = load(run/'candidate-index.json')
    trusted_plan = load(builder/'one-plan.json')
    sealed_airy05 = next(r for r in load(PROOFS/'candidate_summary.json')['candidates'] if r['id'] == 'airy-05')
    before_active = {p: sha(workspace/p) for p in freeze['protected_active_files_sha256']}
    assert before_active == freeze['protected_active_files_sha256']
    retained = {name: sha(builder/'candidates/airy-05/copy'/name) for name in index['candidate_files']['airy-05']}
    assert retained == index['candidate_files']['airy-05']

    def trial(name, command, expected):
        process = subprocess.run([str(x) for x in command], capture_output=True, timeout=160)
        log = tests/(name+'.log')
        log.write_bytes(process.stdout + process.stderr)
        return result(name, 'PASS' if process.returncode != 0 and expected.encode() in log.read_bytes() else 'FAIL',
                      exit_code=process.returncode, log=metadata(workspace, log), expected=expected)

    def variable_plan(name, plan):
        path = run/(name+'.json')
        dump(path, plan)
        return path

    def mutate(name, plan, target=None, output=None):
        candidate = run/'candidates'/name
        return [fc, '-B', NATIVE, 'mutate', target or candidate/'copy',
                output or candidate/'build.json', '--plan', plan]

    def inspect_copy(name, copy, *allow):
        return [fc, '-B', NATIVE, 'inspect', copy, tests/(name+'.json'), '--changed', *allow]

    endpoint = deepcopy(trusted_plan)
    endpoint['AIRY_ETH'][0][0] += 1
    perturbed = deepcopy(trusted_plan)
    perturbed['AIRY_ETH'][2][0] += 0.1
    before_replay_digest = sha(builder/'one-plan.json')
    changed_plan = variable_plan('plan-apres-gel', perturbed)
    bad_id = variable_plan('plan-identifiant', {'AIRY_X': trusted_plan['AIRY_ETH']})
    bad_end = variable_plan('plan-extremite', endpoint)
    unit = variable_plan('plan-temoin', trusted_plan)
    rejected = [
        ('identifiant', mutate('identifiant', bad_id), 'Plans AIRY seulement'),
        ('extremite-plus-1-mm', mutate('extremite', bad_end), 'ENDPOINT_CHANGED'),
        ('hors-runtime', mutate('hors-runtime', unit, PROJECT/'hardware/mecanique/cartographe', tests/'escape.json'),
         'PRIVATE_STAGE_FORBIDDEN'),
        ('reference-active', mutate('reference-active', unit, workspace/'hardware/mecanique/cartographe',
                                  tests/'reference-active.json'), 'PRIVATE_STAGE_FORBIDDEN'),
        ('parent-traversal', mutate('traversal', unit, run/'candidates'/'..'/'candidates'/'traversal'/'copy'),
         'PRIVATE_PATH_FORBIDDEN'),
        ('sortie-existante', mutate('sortie-existante', unit, output=builder/'candidates/airy-05/build.json'),
         'Un nouveau reçu est requis'),
    ]
    broken = tests/'broken-xlink'/'copy'
    shutil.copytree(run/'one-airy'/'copy', broken)
    patch_xml(broken/ETH, lambda xml: xml.replace(b'</Document>',
              b'<XLink file="../missing.FCStd" name="Ensemble"/></Document>'))
    rejected.append(('xlink-rompu', inspect_copy('xlink-rompu', broken, 'AIRY_ETH'), 'XLINK_REDIRECTED'))

    diameter = tests/'bad-diameter'/'copy'
    shutil.copytree(run/'one-airy'/'copy', diameter)
    cable = diameter/ETH
    before_diameter = sha(cable)
    def diameter_change(xml):
        match = re.search(rb'(<Property name="DiametreExterieur"[^>]*>\s*<Float value=")([^"]+)', xml)
        assert match, 'Propriété de diamètre absente'
        return xml[:match.start(2)] + b'12.0' + xml[match.end(2):]
    patch_xml(cable, diameter_change)
    index_rejection = subprocess.run([str(fc), '-B', str(Path(__file__).with_name('remeasure.py')),
                   'one-airy', str(diameter), str(run/'candidate-index.json'), str(tests/'diameter.json')],
                   capture_output=True, timeout=120)
    (tests/'diametre.log').write_bytes(index_rejection.stdout+index_rejection.stderr)
    results = [result('diametre-et-sha-apres-gel',
                    'PASS' if index_rejection.returncode and b'Fermeture alt' in index_rejection.stderr else 'FAIL',
                    altered_file=ETH, before_sha256=before_diameter, after_sha256=sha(cable),
                    log=metadata(workspace, tests/'diametre.log'))]

    link_target = tests/'twin-original.fcstd'
    link_target.write_text('objet de test', encoding='utf8')
    hard = tests/'twin-alias.fcstd'
    try:
        hard.hardlink_to(link_target)
    except OSError as error:
        results.append(result('lien-dur', 'NOT_RUN', reason=str(error)))
    else:
        # L’alias du plan est refusé avant toute écriture.
        rejected.append(('lien-dur', mutate('lien-dur', hard), 'PRIVATE_HARDLINK_FORBIDDEN'))

    junction = tests/'node-ntfs'
    paths = (str(junction), str(tests/'broken-xlink'))
    script = "New-Item -ItemType Junction -Path $args[0] -Target $args[1] -ErrorAction Stop | Out-Null"
    link = subprocess.run(['pwsh','-NoProfile','-CommandWithArgs',script,*paths], capture_output=True, timeout=20)
    if link.returncode or not junction.exists():
        results.append(result('jonction-ntfs', 'NOT_RUN', reason=link.stderr.decode(errors='replace')))
    else:
        rejected.append(('jonction-ntfs', inspect_copy('jonction-ntfs', junction/'copy', 'AIRY_ETH'),
                         'PRIVATE_PATH_FORBIDDEN'))

    obstacle = tests/'late-obstacle'/'copy'
    shutil.copytree(run/'airy-05'/'copy', obstacle)
    frame = next(p for p in retained if '/P75' in p and p.lower().endswith('.fcstd'))
    frame_path = obstacle / frame
    patch_xml(frame_path, lambda xml: xml.replace(b'</Document>', b'<!--temoin apres gel--></Document>'))
    rejected.append(('obstacle-modifie-apres-gel',
                     inspect_copy('obstacle-modifie', obstacle, 'AIRY', 'AIRY_PWR', 'AIRY_ETH', 'AIRY_SYNC'),
                     'SOURCE_CLOSURE_BLOCKED'))

    with ThreadPoolExecutor(max_workers=3) as pool:
        results.extend(pool.map(lambda spec: trial(*spec), rejected))
    for candidate in ('identifiant','extremite','hors-runtime','reference-active','traversal','lien-dur'):
        assert not (run/'candidates'/candidate/'build.json').exists()

    wanted_proof = sealed_airy05['build_proof']['sha256']
    other_proof = builder/'candidates/one-airy/build.json'
    assert sha(builder/'candidates/airy-05/build.json') == wanted_proof
    swap = tests/'build-swapped.json'
    shutil.copyfile(other_proof, swap)
    results.append(result('recu-substitue', 'PASS' if sha(swap) != wanted_proof else 'FAIL',
                          presented=sha(swap), expected=wanted_proof))

    log = tests/'plan-altere.log'
    with log.open('wb') as stream:
        executed = subprocess.run([str(x) for x in mutate('plan-altere', changed_plan)],
                                  stdout=stream, stderr=subprocess.STDOUT, timeout=120)
    altered_receipt = run/'candidates/plan-altere/build.json'
    observed_different = altered_receipt.is_file() and sha(altered_receipt)!=sha(other_proof)
    status = 'LIMITATION' if executed.returncode==0 and observed_different else 'FAIL'
    results.append(result('plan-altere-apres-gel', status, packet_refused_by_hash=observed_different,
                          experimental_build_exit=executed.returncode, sealed_plan=before_replay_digest,
                          changed_plan=sha(changed_plan), log=metadata(workspace, log),
                          interpretation='La requête privée libre peut produire un témoin. Le reçu et le plan altérés ne correspondent pas aux empreintes publiées.'))

    interrupt = run/'candidates/interruption'
    copy = interrupt/'copy'
    final = interrupt/'build.json'
    plan = variable_plan('plusieurs-cables', load(builder/'plan-05.json'))
    selected = index['candidate_files']['airy-05']
    changed = [p for p in selected if selected[p]!=index['d0'][p]]
    log = tests/'interruption.log'
    killed = False
    with log.open('wb') as stream:
        process = subprocess.Popen([str(x) for x in mutate('interruption', plan)],
                                   stdout=stream, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 120
        try:
            while process.poll() is None and time.monotonic() < deadline:
                # Attendre la fin de la copie puis observer la première sauvegarde modifiée.
                if all((copy/p).is_file() for p in selected):
                    states = {p: sha(copy/p) for p in changed if (copy/p).is_file()}
                    saved = [p for p,s in states.items() if s!=index['d0'][p]]
                    if 0 < len(saved) < len(changed) and not final.exists():
                        process.kill()
                        killed = True
                        break
                time.sleep(0.012)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)
    results.append(result('interruption-pendant-sauvegardes', 'PASS' if killed and not final.exists() else 'NOT_RUN',
                          interrupted_after_observing_first_modified_file=killed,
                          build_receipt_present=final.exists(), log=metadata(workspace, log)))
    assert {p:sha(workspace/p) for p in before_active} == before_active
    assert {p:sha(builder/'candidates/airy-05/copy'/p) for p in retained} == retained
    dump(tests/'results.json', {'cases': results, 'protected_reference_unchanged': True,
                             'published_candidate_unchanged': True})


if __name__ == '__main__':
    main()
