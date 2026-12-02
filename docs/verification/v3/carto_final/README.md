# Ouvrir les copies FreeCAD AIRY

Sous `.runtime/v3-carto-final/20261202-airy-final/`, `candidate-freecad.zip`
contient les copies `airy-05` et `one-airy`. Le
[manifeste](artifacts_manifest.json) donne l’empreinte de l’archive,
l’index des empreintes natives et les chemins des quatre variantes couplées.

Extraire dans un dossier privé neuf. Conserver toute la fermeture et ouvrir
`candidates/airy-05/copy/hardware/mecanique/cartographe/assemblages/Prototype_Cartographe.FCStd`
avec FreeCAD 1.1.3 et Cables 0.3.7. Pour le témoin unitaire, remplacer
`airy-05` par `one-airy`. `Ensemble/SA07_Prototype_Faisceaux` contient
les quatre occurrences natives.

Pour rejouer la mesure en mode App, utiliser
`convergence_manager/native/v3_carto_airy.py inspect`. Les arguments sont
la racine privée `copy`, un chemin JSON neuf dans `.runtime/v3-carto-final`
et `--changed AIRY AIRY_PWR AIRY_ETH AIRY_SYNC` pour une variante
couplée. Employer `--changed AIRY_ETH` pour le témoin.

La [macro FreeCAD](../../../../convergence_manager/native/v3_carto_airy_views.FCMacro)
lit les trois variables ci-dessous et réutilise la caméra D.0 pour l’ensemble,
le groupe AIRY et la superposition. Exécuter dans FreeCAD GUI depuis un
processus neuf et contrôler les PNG produits avec `gui_capture.json`.

| Variable | Valeur |
|---|---|
| `DRONE_AIRY_GUI_RUN` | Dossier privé existant et réservé aux captures |
| `DRONE_AIRY_GUI_BASELINE` | Racine scellée `copy` de D.0 |
| `DRONE_AIRY_GUI_CANDIDATE` | Racine `copy` de la variante privée extraite |
