# Réception constructeur V3 AIRY

**BUILDER_PARTIAL** · 20261202-airy-final · EXPERIMENTAL_PRIVATE_CAD

| Porte | Résultat | Preuve |
|---|---|---|
| 0 · Gel D.0 | PASS · 150 fichiers, 137 documents ouverts, 375 XLinks | [Gel](freeze.json) · [Volumes D.0](baseline_metrics.json) |
| 1 · Mutation unitaire | PASS · courbe et solide AIRY_ETH régénérés, sauvegardés puis rouverts | [Preuve unitaire](native_one_cable_proof.json) |
| 2 · Couplage | PASS · 1 296 combinaisons évaluées, 12 plans distincts | [Contrat](search_contract.json) · [Trace](search_trace.json) |
| 3 · Modèles | FAIL pour le dégagement et le gain · 4 variantes couplées rouvertes, 4 câbles modifiés par variante | [Mesures](candidate_summary.json) · [Refus](rejections.json) |
| 3 · Captures | NOT_RUN · la session FreeCAD graphique n’a pas finalisé le chargement de D.0 | [Contrôles](native_checks.json) |

Le meilleur diagnostic couplé, airy-05, mesure un nouveau recouvrement
AIRY_PWR/P75 de 0,01378591077575211 mm³. Les six volumes totalisent
65,06874615760637 mm³ contre 65,0687448300927 mm³ sur D.0. Les deux valeurs
sont issues des BRep. Le témoin one-airy conserve les six volumes de
D.0 et ne présente aucun nouveau recouvrement détecté avec les solides
visibles contrôlés.

[Régressions](regressions.json) · [Paquet privé et ouverture](README.md) ·
[Transmission](handoff.json) · [DOC-VAL](../../../VALIDATION_QUALIFICATION.md#cartographe-v3-airy)
