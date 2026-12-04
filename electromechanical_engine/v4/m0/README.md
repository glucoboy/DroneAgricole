# Rejouer M0 et interroger le noyau depuis M1

Exécuter depuis la racine du dépôt sous Windows amd64. La préparation vérifie
les trois références publiques du cas A avant de les copier dans un dossier
neuf. Le venv et son lock sont ceux de P0-B. Pour la contre-mesure, utiliser
l'interpréteur FreeCAD, dans un autre processus.
[Environnement P0-B](../../../docs/verification/v4/p0-b/environment.json) ·
[Transmission M0](../../../docs/verification/v4/m0/handoff.json)

```powershell
$solver = '.runtime/v4/toolchains/venv-cp312/Scripts/python.exe'
$freecad = 'C:/Program Files/FreeCAD 1.1/bin/python.exe'
$module = 'electromechanical_engine.v4.m0'
$tag = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ')
$run = ".runtime/v4/m0/run-$tag"
$native = ".runtime/v4/m0/native-$tag"

& $solver -X utf8 -B -m "$module.run" stage $run
$env:QT_QPA_PLATFORM = 'offscreen'
& $freecad -X utf8 -B -m "$module.native_probe" "$run/input" $native
& $solver -X utf8 -B -m "$module.run" evaluate $run --native $native
& $solver -X utf8 -B -m "$module.evidence" $run
```

Contrôler le code retour et le reçu à chaque étape. Pour le protocole de
validation, surveiller le processus solveur avec un délai de 720 s et une
limite de 4 Gio, et le processus FreeCAD avec 360 s et 4 Gio. Le solveur
compare 1 et 0,5 mm et fixe à 1,5 million de centres et à 256 Mio le
plafond d'allocation d'une grille. La passe native crée sa propre copie
fermée de D.0, gèle avant mesure au plus 64 requêtes de référence, puis
ferme les documents et vérifie les empreintes. L'option `--queries` du
module natif rejoue un gel antérieur. L'option `--native` du solveur
associe les mesures et contrôle leurs empreintes. Le finaliseur utilise
`cartographe-evidence` pour valider la preuve T0. Son chemin se règle via
`--validator`.

Tests du noyau et de ses entrées

```powershell
& $solver -X utf8 -B -m unittest -v electromechanical_engine.v4.m0.test_geometry
& $solver -X utf8 -B -m electromechanical_engine.v4.p0_b.geometry_smoke --output "$run/p0b-smoke.json"
```

## Interface Python

```python
from pathlib import Path

from electromechanical_engine.v4.m0.geometry import Geometry
from electromechanical_engine.v4.m0.grid import build_grid
from electromechanical_engine.v4.m0.inputs import load_problem, load_scene

inputs = Path(run) / "input"
problem = load_problem(inputs / "case-a.json")
scene = load_scene(problem, inputs / "extract.json", inputs / "solver-scene.npz")
space = Geometry(problem, scene)
scenario = problem.scenarios[0].id
departure, arrival = problem.terminals()
point = space.point_query(departure[0], scenario)
axis = space.segment_query(*arrival, scenario)
grid, statistics = build_grid(space, 1, scenario)
```

Les vecteurs et les coordonnées sont en millimètres dans `assembly_root`.
La convention des matrices est lignes × vecteurs colonnes. Les sommets sont
déjà exprimés dans le repère racine. Le contrat porte deux axes sortants.
`terminals()` rend les segments orientés dans le sens de parcours, donc
l'arrivée suit l'opposé du second axe. La discrétisation de la grille reste
indépendante des positions des ports.

| Appel | Résultat et interprétation |
|---|---|
| `load_problem`, `load_scene` | Contrats V4 d'origine. Une empreinte publiée peut être fournie à chaque chargeur pour vérifier le JSON. La scène vérifie l'archive et exclut la cible par identité d'occurrence. |
| `point_query(p, scenario)` | État, causes, distance non signée au triangle le plus proche, identifiant du maillage, drapeau d'occupation de l'union des composantes fermées admises, distance candidate à la matière, distance aux AABB d'incertitude, distance à chaque gabarit et garde au domaine érodé. |
| `segment_query(a, b, scenario)` | État du déplacement du câble de rayon contractuel. Échantillonne les extrémités puis les milieux d'intervalles, avec une borne de variation pour couvrir les portions entre eux. |
| `arc_query(center, u, axis, sweep_rad, scenario)` | Même contrôle pour un arc. `u` est le rayon vectoriel initial, `axis` unitaire et orthogonal à `u`, et `sweep_rad` un angle signé sur au plus un tour. La corde entre le milieu de l'arc et ses extrémités borne tout l'intervalle et inclut l'écart de l'arc à sa corde. Le rayon minimal de cintrage est fourni par le problème pour M1. |
| `build_grid(space, pas, scenario)` | Axes des centres `x,y,z` et champs NumPy dans cet ordre. `domain_mm` permet de limiter le calcul à une sous-boîte du domaine. Les domaines de rayon et de service restent ceux du problème. |

`FREE` (1) signifie que les bornes du modèle tessellé dépassent les seuils
sur le point, la primitive ou le voxel entier. `BLOCKED` (2) indique un
dépassement du seuil par le domaine, la géométrie ou le gabarit. Pour une
primitive, un point suffit à établir ce dépassement. `UNKNOWN` (0)
conserve les conflits non résolus, la bande de sensibilité ou la limite
de subdivision. Une primitive expose les causes, le nombre d'échantillons,
la position d'un point bloquant si disponible et les intervalles non résolus
paramétrés sur [0,1]. Le maximum par défaut est 1 025 échantillons, avec
0,025 mm de rayon de couverture minimal pour poursuivre la subdivision.

Les champs `<scénario>_state` couvrent un voxel par sa demi-diagonale et
`<scénario>_center_state` s'applique à son centre. Le masque
`<scénario>_cause` combine solide (1), service (2), domaine (4) et intérieur
de maillage indéterminé (8). Les autres champs donnent les distances aux
triangles, aux volumes de service et aux proxies, le drapeau
`inside_closed`, et la garde minimale de l'axe avant la correction de taille
du voxel. La distance candidate aux solides vaut zéro dans l'union des
composantes fermées admises et la distance aux triangles à l'extérieur
de cette union. Dans un proxy, l'occupation peut changer ce minimum.
Les champs numériques Float32 sont des diagnostics de recherche.

La distance aux ensembles fermés et la garde au domaine sont 1-Lipschitz.
Les seuils valent le rayon plus la marge propre aux solides ou aux deux
gabarits. Les volumes balayés +Z sont des boîtes exactes. Le domaine
borne l'enveloppe du câble et impose une érosion par son rayon. Une AABB
de composante ouverte, imbriquée, dégénérée ou insuffisamment auditée
borne une région d'incertitude. Les distances utilisent les triangles
en Float32, avec une garde numérique de travail. La bande de revue par
défaut reprend la déflexion nominale et sert à conserver l'incertitude
près des seuils. La comparaison OCCT teste localement cet écart sans
certifier la tessellation ni la parité Open3D sur le domaine entier.
Conserver `UNKNOWN` pour une décision qui dépend de ces zones et
rapprocher localement le résultat d'une mesure BRep.
