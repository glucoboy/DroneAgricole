# Réutiliser la copie privée V3-D.0

Consulter [le reçu d’acceptation](acceptance.json) et [le contrat de remise](D0-HANDOFF.json) avant d’utiliser la copie. Le contrat désigne la racine, l’inventaire natif complet, leurs empreintes SHA-256 et les limites d’emploi. Les chemins qui commencent par `.runtime/` sont relatifs à la racine du projet local. Les chemins qui commencent par `hardware/` dans `source_closure.json` sont relatifs à `copy/`.

## Ouvrir le drone complet dans FreeCAD

1. Partir d’une session FreeCAD neuve avec FreeCAD 1.1.3, OCCT 7.8.1 et Cables Workbench 0.3.7. Ouvrir la copie avec PowerShell depuis la racine du projet.

   ```powershell
   $root = Resolve-Path '.runtime/d0/20261128-int4-401821d/copy/hardware/mecanique/cartographe/assemblages/Prototype_Cartographe.FCStd'
   & 'C:\Program Files\FreeCAD 1.1\bin\FreeCAD.exe' $root.Path
   ```

2. Activer l’onglet `Prototype_Cartographe`, passer en vue axonométrique et ajuster la vue à l’écran. Déplier `Ensemble` pour inspecter les sept branches du drone. Déplier Énergie, Avionique et Faisceaux pour retrouver l’isolateur, les platines et F40/F41. Leur index et les chemins internes sont dans `baseline_observations.json`.
3. Fermer la session en abandonnant les éventuelles modifications d’affichage. Pour une utilisation qui écrit dans la CAO, partir d’un nouveau clone intégral du dossier `copy/`.

## Vérifier l’artefact privé

À la racine du projet, vérifier l’ensemble des fichiers, le graphe des liens et les empreintes attendues avec la recette conservée dans le dossier du run.

```powershell
$run = '.runtime/d0/20261128-int4-401821d'
& 'C:/Program Files/FreeCAD 1.1/bin/python.exe' -B "$run/d0_closure.py" verify-copy "$run/copy"
```

Le code retour `2` signifie que le dossier est refusé. Vérifier aussi le SHA de l’inventaire privé indiqué dans le handoff avant de l’exploiter. Pour déplacer la copie dans un autre espace privé autorisé, copier le dossier `copy/` en entier avec son arborescence et vérifier le nouveau dossier avec la même commande. Le dépôt Git contient les reçus et les empreintes. La copie locale contient des originaux fabricant conservés hors Git.

## Rejouer la comparaison en lecture seule

Exécuter les trois lectures dans des processus distincts sur Windows depuis la racine du projet, avec `.runtime/d0w` au commit de preuve. Utiliser un répertoire de sortie neuf pour conserver les preuves du run initial. Le premier processus lit la référence, le suivant ferme la première ouverture privée, puis le dernier inspecte la réouverture et les BRep sauvegardés.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
$env:PYTHONUTF8 = '1'
$python = 'C:/Program Files/FreeCAD 1.1/bin/python.exe'
$run = '.runtime/d0/20261128-int4-401821d'
$out = New-Item -ItemType Directory "$run/rejeu"
$entry = 'hardware/mecanique/cartographe/assemblages/Prototype_Cartographe.FCStd'
$construction = 'hardware/mecanique/cartographe/verification/construction_prototype.json'
& $python -B "$run/inventory_probe.py" .runtime/d0w . $entry $construction "$out/reference.json"
& $python -B "$run/inventory_probe.py" .runtime/d0w "$run/copy" $entry $construction "$out/open.json" --open-only
& $python -B "$run/inventory_probe.py" .runtime/d0w "$run/copy" $entry $construction "$out/private.json"
& $python -B "$run/compare_inventory.py" "$out/reference.json" "$out/private.json" "$out/compare.json"
```
