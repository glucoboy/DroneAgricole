# Rejouer l’expérience privée V3-D.1

Utiliser PowerShell à la racine du checkout principal. La compilation ci-dessous
prépare le binaire dans le worktree `.runtime/d1w` avec Qt 6 et GCC MSYS2 UCRT64.
Le [handoff E1](D1-HANDOFF.json) décrit les entrées scellées et la sortie.

```powershell
$project = (Get-Location).Path.Replace('\', '/')
$checkout = "$project/.runtime/d1w"
$build = "$checkout/.runtime/d1cli"
$python = 'C:/Program Files/FreeCAD 1.1/bin/python.exe'
$env:PATH = 'C:/msys64/ucrt64/bin;' + $env:PATH
cmake -S "$checkout/convergence_manager" -B $build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_COMPILER=C:/msys64/ucrt64/bin/g++.exe -DCMAKE_PREFIX_PATH=C:/msys64/ucrt64 -DBUILD_TESTING=OFF -DL5_D1_EXPERIMENTAL=ON "-DL5_D1_WORKSPACE=$project" "-DL5_D1_FREECAD_PYTHON=$python"
cmake --build $build --target cartographe_experimental
$cli = "$build/cartographe_experimental.exe"
$snapshot = "$project/.runtime/d0/20261128-int4-401821d"
$sha = '87eec08311e206cdaadb85911afd2aec0cf5386ee206b764a1749016e2cfecaa'
& $cli --dry-run --snapshot $snapshot --source-sha256 $sha
```

Le mode `--dry-run` rend un reçu JSON sur la sortie standard et fonctionne
avec un binaire compilé sans fournisseur FreeCAD. Il vérifie la fermeture D.0
et le domaine en lecture seule. `--output` est facultatif dans ce mode.

La construction E1 demande FreeCAD 1.1.3, OCCT 7.8.1 et les mêmes modules
Cables Workbench 0.3.7 que D.0. La destination est un nouveau dossier
au premier niveau de `.runtime/d1-candidates/`.

```powershell
& $cli --attempt-build --snapshot $snapshot --source-sha256 $sha --operation CREATE_SUPPORT --target 'anchor:iso-carrier' --output "$project/.runtime/d1-candidates/e1-p64-01"
```

Au code retour `0`, lire `receipt.json` dans la destination et ouvrir le
chemin `candidate_entry` depuis celle-ci. Les documents liés gardent
l’arborescence D.0 sous `copy/`. Garder le dossier complet dans l’espace
privé. Le reçu et le support natif portent
`DESIGN_HYPOTHESIS_NOT_FOR_MANUFACTURE`.

Au code retour `2`, lire le motif JSON sur la sortie d’erreur. Quand le
reçu indique `quarantine`, les journaux de diagnostic sont dans les
sous-dossiers `trial-a` et, selon l’étape atteinte, `trial-b`. Rejouer avec
un nom de sortie neuf après résolution. Les autres opérations, porteurs,
poses et paramètres sont hors de l’interface de cette expérience.
