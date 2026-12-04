# Rejouer les cas de routage P0-C bis

Exécuter depuis la racine du dépôt avec l’[environnement P0-B](../../../docs/verification/v4/p0-b/environment.json)
et la [fermeture D.0](../../../docs/verification/v3/d0/README.md). Le lanceur retrouve le
Python FreeCAD depuis le manifeste et borne chaque processus. Le venv du solveur
reste celui de P0-B. Préparer un dossier neuf sous `.runtime/v4/evaluation/` par
rejeu et y placer le gel autorisé, la référence au problème et, pour le rejeu
du témoin, son fichier `witness.json`. Vérifier les chemins et les SHA-256 du
[handoff](../../../docs/verification/v4/p0-c-bis/handoff.json) avant le rejeu.

```powershell
$run = '.runtime/v4/evaluation/p0-c-bis-rejeu/lot'
$solver = '.runtime/v4/toolchains/venv-cp312/Scripts/python.exe'
$module = 'electromechanical_engine.v4.p0_c_bis'
python -B -m "$module.run" baseline $run
python -B -m "$module.run" build $run
python -B -m "$module.run" reopen $run
python -B -m "$module.run" extract $run
python -B -m "$module.run" render $run
& $solver -B -m "$module.evidence" finalize $run '.runtime/v3-a-regressions/build-t0/cartographe-evidence.exe'
```

Poursuivre après vérification du code retour de chaque commande. `baseline`
copie et mesure la fermeture de référence. `build` crée une seconde copie,
régénère le câble à partir des points du témoin avec vidage du cache, puis
sauvegarde uniquement la définition du câble. `reopen` vérifie les empreintes
du gel et de chaque fichier, relit la copie et contrôle la continuité, les
rayons, les gardes et les intersections avec la géométrie native. La passe
`render` utilise les BRep tessellés et la même caméra pour les deux vues.
Le fichier `build.json` contient le reçu de reconstruction. Le verdict
d’admission se lit dans `reopen.json#/comparison/admissible`.

## Contrat JSON d'entrée pour M0 et M1

Le [cas A](../../../docs/verification/v4/p0-c-bis/case-a.json) est l’instance
publique de `v4.routing-problem/1`. La scène est figée par l’entrée FCStd,
le SHA-256 racine et le SHA-256 de la fermeture. Elle utilise des mm dans
le repère de l’assemblage. Les matrices d’occurrence 4 × 4 sont stockées
par lignes et agissent sur des vecteurs colonnes. Les deux axes pointent
vers l’extérieur du port. La tangente orientée à l’arrivée est donc
l’opposé du second axe. Chaque valeur numérique du problème possède une
unité, une provenance, une justification et un domaine d’applicabilité.

| Bloc | Interprétation |
|---|---|
| `scene` | Identité, domaine du trajet occupé par le câble, règle de sélection des obstacles et corridors préférentiels facultatifs. |
| `cable` | Identité électrique, occurrence native, ports, poses, axes et longueurs droites minimales. |
| `constraints`, `cable_parameters` | Contraintes impératives, contacts autorisés et retenues éventuelles, diamètre, rayon de courbure analytique minimal, marges et tolérances. Une borne de longueur `null` laisse la longueur libre au niveau 1. |
| `forbidden_volumes`, `scenarios` | Volumes interdits au câble cible et paramètres du scénario. Une surcharge explicite de scénario prévaut sur la valeur commune. Un gabarit est une boîte balayée sur son axe. Les gabarits de ce lot utilisent le sens +Z. |
| `objectives` | Mesure principale orientée, amélioration minimale lorsque la baseline est admissible et mesures secondaires. |
| `physical_sources` | Données applicables au matériel et sources. Les inconnues ont classe `INCONNUE` et valeur `null`. |

`extract.json` et `solver-scene.npz` identifient les obstacles visibles qui
peuvent atteindre le domaine, avec un filtre par borne AABB et marge.
L’archive contient les tableaux `<mesh>_vertices` (coordonnées globales en
mm) et `<mesh>_triangles` (indices depuis zéro). Chaque entrée de l’index
porte aussi la matrice source et le SHA-256 du BRep. L’extracteur retire
l’occurrence du câble cible et réutilise la même procédure pour A et B.
La tessellation nominale de 0,1 mm sert d’entrée à la recherche. Les
gardes et booléens de référence portent sur les BRep après sauvegarde.

## Évaluation R1

Vérifier le scellé depuis le SHA-256 du handoff, par exemple avec
`python -B -m electromechanical_engine.v4.p0_c_bis.evidence verify-seal <seal.json> <sha256>`.
Le manifeste réserve à R1 les chemins vers le problème B, son gel et ses
révisions. La protection de fichiers en lecture seule et les empreintes
font de cette séparation une règle d’usage sur poste partagé.

Pour produire une entrée de solveur, exécuter `baseline` et `extract` sur
le gel du cas dans un dossier de rejeu distinct. Donner au même binaire ou
module M1 figé pour A les trois seuls fichiers d’entrée de B, le problème
JSON, l’index `extract.json` et `solver-scene.npz`. Sélectionner le scénario
dans le problème avec la même interface et le même budget expérimentés sur
A. Les répertoires de référence et les témoins restent du côté évaluateur.
Les parcours proposés s’évaluent avec `build` et `reopen` sous les mêmes
critères. Pour préparer un rejeu, la procédure d’évaluation fournit les
points produits par le solveur dans `witness.json#/points_mm`, en repère
global et dans l’ordre des ports. Comparer les résultats au témoin à partir
du reçu réservé après le calcul du solveur.

Le futur solveur reçoit la scène et les objectifs. Les chemins témoins,
points historiques, rapports de comparaison, vues, copies FreeCAD et traces
de sélection se trouvent sous `.runtime/v4/evaluation/`.
