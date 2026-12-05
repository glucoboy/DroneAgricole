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

## Préparer une exécution R1 sur D.0

Fournir le contrat `v4.routing-problem/1`, l'index d'extraction et son NPZ,
la fermeture D.0 et le reçu natif finalisé de baseline. Le reçu porte
l'occurrence cible, son inventaire BRep et les mesures nécessaires à
l'objectif. Un résumé sans cet inventaire ne sert qu'à la recette A
historique ci-dessus. L'autorité fixe les cinq entrées avec leurs tailles
et SHA-256. Les données spécifiques à la liaison restent en entrée.

```powershell
# Variables à renseigner : $problem, $extract, $archive, $baseline
$closure = 'docs/verification/v3/d0/source_closure.json'
$run = ".runtime/v4/r1/run-$([DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ'))"
$authority = "$run-authority.json"
& $solver -X utf8 -B -m "$module.authority" $authority --problem $problem --extract $extract --archive $archive --baseline $baseline --closure $closure
$sha = (Get-FileHash $authority -Algorithm SHA256).Hash.ToLowerInvariant()
& $solver -X utf8 -B -m "$module.run" $run --native $native --authority $authority --authority-sha256 $sha
```

Le parcours nominal commence sans squelette préexistant. La préparation
initiale mesure les deux cylindres d'après les ports et les amorces
tangentes d'un millimètre dans un processus natif distinct. Ajouter
`--initial-proof <dossier>` à la commande d'autorité pour reprendre un
reçu terminal et son gel de même contrat, avec sa partition si elle existe.
Une mesure de partition est facultative. Pour l'autoriser d'après un
diagnostic géométrique, passer
`--partition-obstacle <occurrence fichier#chemin> <sha256_brep>`.
Une mesure continue reste nécessaire sur chaque primitive non terminale.

Ajouter `--check-inputs` pour contrôler l'autorité, la baseline et les preuves
terminales, puis arrêter avant la grille et A*. Une exécution de routage
part d'un dossier neuf. Les lots sont gérés avec le même SHA d'autorité
et les empreintes des requêtes. Le retour des refus modifie les coûts de
la recherche suivante. Les bornes natives positives sont réutilisées
localement et une zone inconnue reste à départager.

Sont pris en charge les deux ports fixes d'une liaison circulaire statique,
les obstacles visibles de la fermeture D.0 et les boîtes de service à
balayage rectiligne +Z si elles sont présentes. Les invariants structurés
reconnus sont `fixed_ports`, `fixed_connectivity`, `one_continuous_solid`,
`immutable_obstacles` et, en présence de gabarits, `rectilinear_service_plus_z`.
Les libellés historiques correspondants restent lisibles. Un contrat avec
contacts autorisés, retenues, longueur imposée, corridors ou mouvement
d'équipements est rejeté. Sans gabarit, les valeurs de service sont absentes
ou nulles, les objectifs de longueur et d'altitude restent disponibles
avec une baseline mesurée. Le résultat sépare `max_axis_z_mm` et
`max_solid_z_mm`, calculés sur l'axe et le balayage circulaire respectivement.
L'objectif `minimize_max_z` et le libellé secondaire historique `max_z_mm`
désignent le solide dans les nouveaux résultats. L'ordre des métriques
secondaires départage les égalités sur l'objectif primaire mesuré.

Vérifier `protocol.json` pour les fichiers du solveur, le lock P0-B, les
profils, la résolution et les plafonds. Une fois la recherche achevée, les
commandes `views` et `evidence` ci-dessus consomment le même dossier.
