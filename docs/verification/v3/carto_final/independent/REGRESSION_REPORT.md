# Régressions contrôlées en revue AIRY

La revue utilise le code 320f7a387fb15bb2334a70dd3f4090593c21e8dd et
les preuves constructeur 7468dcc55941b70c9bc185c4e8b0b29a26d10ab2.
GCC 16.2.0 et Qt 6.11.2 ont compilé C++17 sans extensions dans un
répertoire dédié. La recherche reconstruite a reproduit les 12 propositions
publiées. Le test multi-faisceaux C.2 a validé composition et refus.

| Suite | Résultat dans la revue |
|---|---|
| L5 ciblé | 6/6. Rapports D.1, réception A.7, preuve A.4, autorité A.5, mutation et vérification natives. |
| D.0 et variantes AIRY | 6 réouvertures. Empreintes avant/après, BRep, XLinks, axes, volumes et contrôle exact du voisinage. |
| L1, L2, L3, L4, L5 complet et C.4 T1 | Reçus du constructeur authentifiés. Suites non répétées intégralement dans la revue. |
| C.3 complet, C.4 T2–T4 et A.6 signé | NOT_RUN pour cette itération. |
| T0 | Contrat cartographe exécuté par le constructeur. Contrat SITL interrompu par délai. |
| Gazebo, PX4, essais matériels et vol | NOT_RUN dans le périmètre CAO privé. |

[Reçus de revue](independent_review.json) · [Régressions constructeur](../regressions.json)
