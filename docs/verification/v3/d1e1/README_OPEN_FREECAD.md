# Ouvrir le candidat privé V3-D.1-E1 sous Windows

Le paquet local se trouve sous
`.runtime/d1e1/e1-20261202T115322380Z-p64/candidate-freecad.zip` à la racine
du workspace DroneAgricole. Pour l’ouvrir sur un autre poste, récupérer ce
fichier auprès du détenteur du workspace, par un canal privé autorisé.
Les fichiers publiés sur GitHub permettent de vérifier les empreintes. Le
zip et les natifs sont disponibles sur le poste où E1 a été exécuté.
Après récupération, placer le zip au même emplacement relatif ou affecter
son chemin local à la variable `$zip` ci-dessous.

Utiliser FreeCAD **1.1.3** avec OCCT **7.8.1** et Cables Workbench **0.3.7**.
Ouvrir PowerShell à la racine du workspace. Le bloc suivant compare le zip
à l’empreinte publique, restaure dans un répertoire neuf, vérifie chaque
natif et ouvre la racine du drone. Dans un clone où la branche E1 est déjà
extraite, remplacer le chemin d’`artifacts_manifest.json` par
`docs/verification/v3/d1e1/artifacts_manifest.json`.

```powershell
$project = (Get-Location).Path
$zip = "$project/.runtime/d1e1/e1-20261202T115322380Z-p64/candidate-freecad.zip"
$proof = "$project/.runtime/e1w/docs/verification/v3/d1e1/artifacts_manifest.json"
$published = Get-Content -LiteralPath $proof -Raw | ConvertFrom-Json
if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $published.private_archive.sha256) {
    throw 'Empreinte du paquet E1 différente de la preuve publiée'
}
$destination = Join-Path $project ('.runtime/d1e1-restored-' + [guid]::NewGuid().ToString('N'))
Expand-Archive -LiteralPath $zip -DestinationPath $destination -ErrorAction Stop
$index = Get-Content -LiteralPath "$destination/FCStd_SHA256.json" -Raw | ConvertFrom-Json
if ($index.files.Count -ne 137) { throw 'Fermeture de liens incomplète' }
foreach ($row in $index.files) {
    $file = Join-Path $destination $row.path
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $row.sha256) {
        throw "Empreinte différente pour $($row.path)"
    }
}
& 'C:/Program Files/FreeCAD 1.1/bin/FreeCAD.exe' (Join-Path $destination $index.entry)
```

Le paquet conserve les 137 fichiers FCStd aux chemins relatifs employés par
les XLinks. Éviter de déplacer un fichier séparément. Dans l’arbre FreeCAD,
développer l’objet `Ensemble` et sélectionner `ReferenceBox`, libellé
`D1IsoCarrierSupport | DESIGN_HYPOTHESIS_NOT_FOR_MANUFACTURE`. La racine
retenue et les hypothèses sont identifiées dans [le manifeste du candidat](candidate_manifest.json).

## Relancer la contre-mesure locale

Depuis le checkout principal, utiliser le snapshot D.0 scellé, le dossier
candidat complet avec son reçu et le script de cette branche. Le script
écrit son reçu dans un fichier neuf du dossier E1 et clôt les documents
avant de retourner son résultat. Un zip restauré suffit pour l’ouverture
graphique. La contre-mesure utilise en plus le reçu D.1 et les inventaires
scellés du snapshot D.0 présent dans le workspace d’exécution.

```powershell
$project = (Get-Location).Path
$e1 = "$project/.runtime/d1e1/e1-20261202T115322380Z-p64"
$d0 = "$project/.runtime/d0/20261128-int4-401821d"
$recipe = "$project/.runtime/e1w/docs/verification/v3/d1e1/reopen_freecad.py"
$env:QT_QPA_PLATFORM = 'offscreen'
& 'C:/Program Files/FreeCAD 1.1/bin/python.exe' -B -X utf8 $recipe $d0 "$e1/candidate/copy" "$e1/reopen-rejeu.json"
```
