# Ouvrir le paquet privé AIRY

Le paquet contient **airy-05**, variante couplée conservée pour le
diagnostic P75, et **one-airy**, témoin de mutation Ethernet. Chaque copie
possède les 150 fichiers scellés et les 137 documents FreeCAD liés. L’index
des fichiers et les preuves de réouverture figurent dans les manifestes.
[Paquet et chemins](artifacts_manifest.json)

Depuis la racine du workspace, vérifier le paquet puis l’extraire une
fois dans un dossier neuf. L’ouverture graphique peut prendre plusieurs
minutes. La campagne a contrôlé les modèles avec FreeCAD App.

```powershell
$run = '.runtime/v3-carto-final/20261202-airy-final'
$archive = Join-Path $run 'candidate-freecad.zip'
$expected = 'f0c086d41f6e3edbb88a39bcd5e7ebd7b5f83ed122ca16fcca66f0dd048e9b28'
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $expected) {
    throw 'Empreinte du paquet AIRY divergente'
}
$destination = Join-Path $run 'reouverture-utilisateur'
if (Test-Path -LiteralPath $destination) { throw 'Choisir un nouveau dossier' }
Expand-Archive -LiteralPath $archive -DestinationPath $destination
$entry = 'hardware/mecanique/cartographe/assemblages/Prototype_Cartographe.FCStd'
$model = Join-Path $destination "candidates/airy-05/copy/$entry"
& 'C:/Program Files/FreeCAD 1.1/bin/FreeCAD.exe' $model
```

Le groupe **Ensemble / SA07_Prototype_Faisceaux** contient les quatre
AIRY. Pour examiner le témoin Ethernet, remplacer `airy-05` par
`one-airy` dans le chemin. Les étapes de mesure App et de capture GUI
utilisent FreeCAD 1.1.3, OCCT 7.8.1 et Cables 0.3.7.
[Commande de remesure et macro](README.md)
