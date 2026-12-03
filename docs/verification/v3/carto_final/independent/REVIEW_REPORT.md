# Réception indépendante AIRY

**INDEPENDENT_PARTIAL** · CAO expérimentale privée · réception du 3 décembre 2026.

Les processus FreeCAD du 2 décembre ont rouvert D.0, les quatre variantes
couplées et le témoin unitaire. Les fermetures contiennent 150 fichiers
scellés, 137 documents ouverts, 375 XLinks et 2 772 chemins d’occurrence.
La comparaison des fichiers et des BRep visibles ne relève aucune
modification hors périmètre. Les cinq définitions invalides héritées
sont inchangées. Le volume de la septième paire, F37_POS/P73, est stable
à 2,83733891205999 × 10⁻⁸ mm³. [Mesures](native_remeasurements.json)

| Critère | État | Observation |
|---|---|---|
| P1 | PASS | 12 plans. Écart minimal démontré de 1,49318 mm entre les polylignes de deux plans. |
| P2 | PASS | 4 assemblages couplés sauvegardés et rouverts. Signatures BRep distinctes. |
| P3 | PASS | 4 WireFlex et 4 ArchCable reconstruits dans chaque variante couplée. |
| P4 | FAIL | 65,06874615760634 mm³ pour airy-05, contre 65,06874483009268 mm³ sur D.0 et un plafond de 13,013748966 mm³. |
| P5 | FAIL | 0 paire éliminée sur les 4 exigées au seuil de 1 × 10⁻⁷ mm³. |
| P6 | FAIL | Les 4 variantes couplées introduisent un recouvrement AIRY_PWR/P75. |
| P7 | PASS | XLinks, profils, extrémités CAO, axes et attaches conservés. |
| P8 | PASS | Fils et solides valides. Longueurs et rayons CAO mesurés. Critères physiques **À valider**. |
| P9 | NOT_RUN | Session FreeCAD GUI interrompue au délai imparti avant les captures. |
| P10 | FAIL | Revue partielle. Admission physique DENY et confiance de production EMPTY. |

| Variante | Nouveau volume AIRY_PWR/P75, mm³ |
|---|---:|
| airy-01 | 249,873890879029 |
| airy-05 | 0,0137859107757521 |
| airy-06 | 5,15912979646375 |
| airy-09 | 249,873890879029 |
| one-airy | 0 |

Les six recouvrements restent dans la zone nominale d’éclatement du cordon
OEM candidat. Le score hors zone vaut 0 mm³ pour D.0 et les cinq copies.
Le témoin Ethernet confirme la reconstruction avec ses interfaces CAO
fixes et conserve le total D.0. Les quatre variantes couplées sont
rejetées à cause de P75. [Mesures et classification](native_remeasurements.json)

L’adaptateur accepte une requête privée d’expérimentation modifiée après
le gel. Cette requête et son nouveau reçu échouent à la comparaison des
empreintes publiées. Les contrôles de référence, de liens NTFS, de coupure
pendant les sauvegardes et d’obstacle ajouté après gel ont fonctionné.
[Essais de réfutation](adversarial.json) · [Concordance des mesures](contradictions.json)

[Verdict structuré](independent_review.json) · [Régressions](REGRESSION_REPORT.md) ·
[Preuve visuelle](visual_evidence.json) · [Intégrité](reference_integrity.json)
