# Clôture V3 AIRY

**V3_CARTO_PARTIAL_PROGRESS** · 3 décembre 2026 · EXPERIMENTAL_PRIVATE_CAD

La revue indépendante confirme la reconstruction native. Douze plans
distincts ont été évalués. Quatre assemblages couplés ont été rouverts
avec les quatre courbes et solides régénérés dans chaque assemblage.
Le témoin Ethernet a été rouvert avec ses deux extrémités, son profil et les
375 XLinks conservés. Il conserve les six volumes de D.0, sans nouvelle
intersection détectée dans le voisinage contrôlé.
[Revue indépendante](independent/REVIEW_REPORT.md)

Le meilleur diagnostic couplé, **airy-05**, totalise **65,06874615760634 mm³**
sur les six paires contre **65,06874483009268 mm³** au gel. La variation
correspond à une réduction de **−0,00000204 %**. Aucune paire n’est éliminée.
Les quatre variantes introduisent un recouvrement AIRY_PWR/P75. Celui
d’airy-05, le plus faible, mesure **0,01378591077575211 mm³**.
[Six mesures avant/après](comparison_table.csv)

| Critère | Statut | Résultat indépendant |
|---|---|---|
| P1 · Plans distincts | PASS | 12 pour un minimum de 10 |
| P2 · Natifs distincts rouverts | PASS | 4 pour un minimum de 3 |
| P3 · Câbles modifiés par variante couplée | PASS | 4 pour un minimum de 2 |
| P4 · Volume commun brut des six paires | FAIL | 65,06874615760634 mm³ pour un plafond de 13,013748966 mm³ |
| P5 · Paires éliminées à 1e-7 mm³ | FAIL | 0 pour un minimum de 4 |
| P6 · Nouvelles interférences | FAIL | AIRY_PWR/P75 sur les quatre variantes |
| P7 · Profils, extrémités, XLinks et périmètre | PASS | 375 XLinks, 0 fichier modifié hors autorisation |
| P8 · Fils, solides, longueurs et rayons CAO | PASS | Mesures et géométries natives valides |
| P9 · Vues FreeCAD | NOT_RUN | Les deux chargements GUI ont expiré avant capture |
| P10 · Revue et régressions | FAIL | INDEPENDENT_PARTIAL, contrat T0 SITL interrompu par le délai |

Les limites principales concernent la jonction commune du cordon OEM,
dont l’intérieur reste **À valider**, la discrimination insuffisante du
criblage par boîtes au voisinage de P75 et l’absence de vues graphiques.
L’adaptateur accepte une requête expérimentale privée modifiée. La
réception compare les empreintes des plans et refuse la substitution
d’un paquet gelé.
[Contrôle de provenance](independent/contradictions.json)

Le build C++17 et L5 (14/14) ont réussi, de même que L1/L2 scellés
(24/24 et 7/7), L3/L4 (5/5 et 7/7), C.4 T1, le contrat T0 cartographe
et six CTest ciblés de la revue. Le rapport détaille les phases
C.3/C.4 et les transactions de banc A.6 non rejouées. Gazebo, PX4, essais
physiques et vols sont au statut NOT_RUN. Admission physique DENY.
[Régressions constructeur](regressions.json) ·
[Régressions indépendantes](independent/REGRESSION_REPORT.md)

[Verdict et empreintes](final_verdict.json) · [Ouvrir les natifs](REOPEN_CANDIDATE.md)
