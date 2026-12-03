# Rejouer P0-B sous Windows amd64

Exécuter les commandes depuis la racine du dépôt. La recette consomme la
[fermeture D.0 scellée](../../../docs/verification/v3/d0/README.md)
et le [gel AIRY](../../../docs/verification/v3/carto_final/freeze.json).
Utiliser un nouveau dossier par exécution. Le témoin autorise l'écriture
d'un seul fichier FCStd dans la copie privée.

## Environnement du calcul externe

```powershell
$env:UV_CACHE_DIR = "$PWD/.runtime/v4/toolchains/uv-cache"
$env:UV_PYTHON_INSTALL_DIR = "$PWD/.runtime/v4/toolchains/python"
uv python install 3.12.13 --no-bin
uv venv --python 3.12.13 --no-project .runtime/v4/toolchains/venv-cp312
$solver = '.runtime/v4/toolchains/venv-cp312/Scripts/python.exe'
$here = 'electromechanical_engine/v4/p0_b'
uv pip sync --require-hashes --only-binary :all: --python $solver "$here/requirements-windows-amd64-cp312.lock.txt"
uv pip check --python $solver
$env:OPEN3D_DISABLE_WEB_VISUALIZER = 'true'
```

Le verrou Windows x64 inclut les dépendances directes et transitives. Pour
le régénérer, passer `requirements.in` à
`uv pip compile --only-binary :all: --python-version 3.12.13 --python-platform x86_64-pc-windows-msvc --generate-hashes --no-header`.
Le Python FreeCAD, ses modules et les bibliothèques de rendu sont ceux de
l'installation décrite par le [manifeste](../../../docs/verification/v4/p0-b/environment.json).

## Boucle native et vues

```powershell
$run = '.runtime/v4/p0-b-rejeu'
New-Item -ItemType Directory -ErrorAction Stop $run | Out-Null
New-Item -ItemType Directory "$run/native","$run/geometry","$run/views" | Out-Null
$fcpy = 'C:/Program Files/FreeCAD 1.1/bin/python.exe'
$env:QT_QPA_PLATFORM = 'offscreen'
& $solver -B -m electromechanical_engine.v4.p0_b.t0_evidence $run
& $solver -B "$here/geometry_smoke.py" --output "$run/geometry/smoke.json"
& $fcpy -B -m electromechanical_engine.v4.p0_b.native_roundtrip extract "$run/native"
& $solver -B -m electromechanical_engine.v4.p0_b.exchange "$run/native"
& $fcpy -B -m electromechanical_engine.v4.p0_b.native_roundtrip build "$run/native"
& $fcpy -B -m electromechanical_engine.v4.p0_b.native_roundtrip reopen "$run/native"
$candidate = "$run/native/candidates/one-airy"
& $fcpy -B "$here/views.py" export "$candidate/copy" "$candidate/build.json" "$run/views"
& $fcpy -B "$here/views.py" render "$run/views"
```

Vérifier le code retour et le reçu final à chaque commande avant de passer
à la suivante. Borner chaque processus FreeCAD natif à 360 s, l'export des
vues à 150 s et le rendu VTK à 90 s. Le test GUI facultatif utilise
`views.py gui <copy> <build.json> <views>` dans un processus Windows de
150 s maximum, avec `QT_QPA_PLATFORM=windows`. Le rendu indépendant
produit la vue globale, la vue locale et la projection XY depuis les
maillages de la copie rouverte.

L'échange `mesh-input.json` transporte des sommets déjà exprimés dans le
repère racine de l'assemblage en mm. Les triangles désignent des indices à
partir de zéro. Les matrices affines 4 × 4 sont stockées par lignes et
agissent sur des vecteurs colonnes. Elles tracent la transformation des
occurrences source. `exchange.json` scelle le maillage lu et `plan.json`,
qui donne les six points monde du câble témoin. Les distances non signées
aux triangles sont échantillonnées sur les six points d'origine.

Pour finaliser les contrats T0 du rejeu, rassembler les résultats, métriques
avec unités, logiciels et chemins des reçus au format de
`t0_evidence.py --finish-with`, puis exécuter `cartographe-evidence validate <run> .`
avec le validateur générique de [DOC-VAL](../../../docs/VALIDATION_QUALIFICATION.md#cartographe-v4-p0b).
