# Rejouer le routage M1 du cartographe

Depuis la racine du dépôt sous Windows amd64, utiliser le venv verrouillé
de [P0-B](../p0_b/README.md) et le Python distinct de FreeCAD 1.1.3.
Le solveur lit les trois entrées publiques A et copie les preuves M0 bis
dans un dossier neuf. Les mesures OCCT ouvrent leur copie de D.0, contrôlent
les occurrences et ferment l’assemblage sans le sauvegarder.

```powershell
$solver = '.runtime/v4/toolchains/venv-cp312/Scripts/python.exe'
$native = 'C:/Program Files/FreeCAD 1.1/bin/python.exe'
$module = 'electromechanical_engine.v4.m1'
$run = ".runtime/v4/m1/run-$([DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ'))"

& $solver -X utf8 -B -m unittest -v "$module.test_search" "$module.test_fillets"
$env:QT_QPA_PLATFORM = 'offscreen'
& $native -X utf8 -B -m unittest -v "$module.test_native"
& $solver -X utf8 -B -m "$module.run" $run --native $native
& $native -X utf8 -B -m "$module.views" $run
& $solver -X utf8 -B -m "$module.evidence" $run
```

Contrôler les codes retour avant de passer à la commande suivante. Pour
les 33 régressions de référence, suivre la
[recette M0 bis](../m0/README.md#m0-bis).
`--skeletons-from` reprend les squelettes d’un dossier M1 achevé de même
scène, contrat et résolution. La recette de la transmission M1 donne les
références exactes de l’exécution sur A.

Consulter `strict-free.json`, puis `cycle-*.json` pour les itinéraires
provisoires, les rejets de cintrage et les mesures. Les fichiers
`queries-*.json` gèlent les primitives avant chaque passe native. Pour
rejouer un lot dans un dossier neuf sous le même répertoire M1, fournir
au processus natif l’empreinte du gel déjà enregistrée dans le résumé.

```powershell
$gel = "$run/queries-1.json"
$sha = ((Get-Content -Raw "$run/summary.json" | ConvertFrom-Json).lots[0]).freeze.sha256
& $native -X utf8 -B -m "$module.native" "$run/input" $gel $sha "$run/native-replay-1"
```

`route.json` donne les intersections des droites pour un Wire à congés
constants et les primitives orientées. L’ordre des coordonnées est X, Y, Z
dans `assembly_root` en mm. Les cylindres des deux ports gardent leurs faces
planes. Les bornes de garde des intervalles intérieurs portent sur une
enveloppe de capsules. Un minorant négatif indique que cette enveloppe
reste à départager. Les états des primitives par scénario proviennent des
reçus, avec les états du modèle de proposition consignés à part. Les images
sont `route-3d.png` et `route-cuts.png`.
L'option `--trial 2 1` de `views` trace le premier candidat mesuré du
cycle 2 à partir du journal de cette exécution.

Le calcul émet `CANDIDATE_M1` si le nominal satisfait les contrôles numériques.
Le verdict de mission, la revue indépendante et les limites de la
transmission figurent dans le [handoff M1](../../../docs/verification/v4/m1/handoff.json).
