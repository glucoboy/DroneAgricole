# Rejouer la matérialisation M2

Exécuter depuis la racine du dépôt sous Windows amd64. Utiliser le venv
verrouillé et le Python FreeCAD distinct de [P0-B](../p0_b/README.md). La
recette de construction consomme le plan et les preuves publiques A de la
[transmission M1](../../../docs/verification/v4/m1/handoff.json). La fermeture
D.0 doit être disponible au chemin de la [recette scellée](../../../docs/verification/v3/d0/README.md).

```powershell
$solver = '.runtime/v4/toolchains/venv-cp312/Scripts/python.exe'
$native = 'C:/Program Files/FreeCAD 1.1/bin/python.exe'
$module = 'electromechanical_engine.v4.m2'
$run = ".runtime/v4/m2/run-$([DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ'))"
$env:QT_QPA_PLATFORM = 'offscreen'

& $solver -X utf8 -B -m "$module.inputs" $run
$gel = (Get-FileHash -Algorithm SHA256 "$run/protocol.json").Hash.ToLowerInvariant()
& $solver -X utf8 -B -m "$module.run" build $run $gel --native $native
& $native -X utf8 -B -m "$module.presentation" $run $gel
& $solver -X utf8 -B -m "$module.run" baseline $run $gel --native $native
& $solver -X utf8 -B -m "$module.run" reopen $run $gel --native $native
```

Contrôler le reçu et le code retour avant chaque phase suivante.
`inputs` vérifie les empreintes, recompose le trajet et rapproche chaque
primitive de ses preuves. `build` travaille sur `candidate/` et sauvegarde
uniquement le document du câble cible après recalcul. `presentation`
complète les flux GUI d’origine dans `candidate-presented/`. Les membres
de géométrie restent identiques octet pour octet. `baseline` et `reopen`
mesurent des copies en lecture seule avec des processus distincts.

Dans FreeCAD 1.1.3 avec Cables Workbench 0.3.7, ouvrir
`<run>/candidate-presented/hardware/mecanique/cartographe/assemblages/Prototype_Cartographe.FCStd`.
Conserver l’arborescence relative des dépendances. Dans l’assemblage,
développer `Ensemble/SA07_Prototype_Faisceaux/F35` et sélectionner `Cable`.
Sa définition se trouve dans `hardware/mecanique/cartographe/pieces/commerce/W_F35_Prototype.FCStd`
au sein de la copie.

Effectuer les exports et le rendu avec le même interpréteur FreeCAD. Les
processus publient leur PID, temps, pic mémoire et empreintes. La procédure
de preuve est bornée à 600 s et 4 Gio par processus.

```powershell
& $native -X utf8 -B -m "$module.views" export $run baseline "$run/reference"
& $native -X utf8 -B -m "$module.views" export $run candidate "$run/candidate-presented"
& $native -X utf8 -B -m "$module.views" render $run
& $solver -X utf8 -B -m "$module.evidence" $run
```

Pour un essai d’évaluation R1, suivre l’interface paramétrable de la
[recette solveur](../m1/README.md). Le dossier de preuve M2 reste attaché
au plan A original.
