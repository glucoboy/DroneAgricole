# Drone Agricole

Workspace maître du projet de système autonome de cartographie et de traitement de vignobles à forte pente.

La documentation active est consolidée dans quatre architectures vivantes et un
registre transversal de validation. Les anciens comptes rendus ont été
consolidés puis supprimés. Voir [`docs/INDEX.md`](docs/INDEX.md).

## Reprendre le travail

Commencer par la [feuille de route système](docs/architecture/HLD.md#feuille-systeme)
et les [résultats et critères de sortie](docs/VALIDATION_QUALIFICATION.md#missions-cartographe).
La configuration active est le cartographe sans dock.

| Travail | Point d’entrée |
|---|---|
| Moteur de routage V4 | [Expérience F40 et arrêt](docs/VALIDATION_QUALIFICATION.md#reprise-cartographe) · [sources](electromechanical_engine/v4/) |
| Châssis, masse, faisceaux et bras | [DOC-MEC](docs/architecture/ARCHITECTURE_MECANIQUE.md#feuille-meca) |
| Énergie, CA01, liaisons et synchronisation | [DOC-ELEC](docs/architecture/ARCHITECTURE_ELECTRIQUE_RESEAUX.md#feuille-elec) |
| Station, ROS 2, simulation, cartes et traitement | [DOC-SW](docs/architecture/ARCHITECTURE_LOGICIELLE.md#feuille-logiciel) |

### Créer un worktree

Partir d’`integration`, branche par défaut, pour créer une branche courte
`feature/*` ou `fix/*`. Réserver `master` aux versions stabilisées.
Depuis la racine du dépôt sous PowerShell 7, actualiser la base avec
`git switch integration` puis `git pull --ff-only origin integration`.
Pour un développement courant, utiliser par exemple
`git worktree add -b feature/mesure .runtime/mesure integration`.

### Réimport local GIT-01

Pour le [rejeu CAP](electromechanical_engine/v4/m1/README.md#rejouer-t-carto-v4-cap),
utiliser une copie neuve dédiée. Adapter le nom de branche, le chemin et
la liste des archives avant exécution. Le bloc ci-dessous remplace aussi
des fichiers suivis par leurs octets historiques. Examiner les différences
avant tout travail et ne pas les inclure dans un commit de développement.

```powershell
$ErrorActionPreference = 'Stop'
$wt = '.runtime/git02-test'
$archives = 'dependencies','cap-inputs','cap-tests'
$hashes = (Get-Content -Raw docs/verification/git01.json | ConvertFrom-Json).sauvegarde_locale_sha256
if (Test-Path $wt) { throw "Dossier déjà présent $wt" }
foreach ($name in $archives) {
    $zip = ".runtime/git01/$name.zip"
    if ((Get-FileHash $zip).Hash -ne $hashes.$zip) { throw $zip }
}
git worktree add -b feature/git02-test $wt integration
if ($LASTEXITCODE) { throw 'Échec de création du worktree' }
foreach ($name in $archives) {
    $zip = (Resolve-Path ".runtime/git01/$name.zip").Path
    [IO.Compression.ZipFile]::ExtractToDirectory($zip, (Resolve-Path $wt).Path, $true)
}
git -C $wt status -sb
```

Depuis la racine du worktree restauré, appeler les interpréteurs du
solveur et de FreeCAD par leurs chemins absolus sur le poste. Les archives
ne contiennent pas ces environnements. En cas d’échec, examiner la copie
partielle et choisir une nouvelle destination pour le prochain essai.

Conserver les sauvegardes de `.runtime/git01/` hors Git. Une copie locale
sur le même volume ne protège pas de la perte du disque. Pour retrouver
une ancienne tête, consulter `git bundle list-heads .runtime/git01/before.bundle`.
Vérifier les [empreintes](docs/verification/git01.json) et comparer les
fichiers extraits aux index JSON de même nom lorsqu’ils existent.
Pour le registre massique, comparer aussi la représentation CRLF du
manifeste mécanique en mémoire sans modifier le manifeste actif.
Avant de fermer une branche, vérifier les PR, les têtes distantes,
leur inclusion dans l’intégration et les worktrees associés. Examiner
aussi les fichiers ignorés avec `git status --ignored -uall`.

| Archive complémentaire | Utilisation |
|---|---|
| `cap-inputs.zip` | Compléter `dependencies.zip` avec les scènes, descriptions et fermeture D.0 référencées par les autorités A et B. |
| `cap-tests.zip` | Restaurer les deux jeux M0 bis pour les tests. Comparer les empreintes à `cap-tests.json`. |
| `cap-original.zip` | Consulter les calculs M1 et les premières réceptions du 21 décembre. Comparer à `cap-original.json`. |
| `cap-recheck.zip` | Consulter les tests et la réception ordonnée du 23 décembre. Comparer à `cap-recheck.json`. |

Les deux dernières archives servent à l'audit. Relancer les calculs dans
un dossier neuf. Les environnements du solveur et de FreeCAD restent séparés.

## Référence du projet

- Emplacement Windows : `D:\ProjetGuillaume\DroneAgricole`
- Accès WSL2 : `/mnt/d/ProjetGuillaume/DroneAgricole`
- Langue documentaire : français
- Statut : conception préliminaire et premier socle logiciel opérationnel
- Architecture de développement : Windows 11 + WSL2 + Docker Desktop
- Cible embarquée : Jetson Orin + JetPack + conteneurs ARM64
- Contrôle de vol : PX4 sur autopilote dédié
- Calcul avancé : ROS 2 sur ordinateur compagnon

Avant une évolution, consulter la [méthode et la priorité du projet](docs/architecture/HLD.md#methodologie),
ses [22 préceptes](docs/architecture/HLD.md#preceptes) et les
[écarts de l'audit](docs/VALIDATION_QUALIFICATION.md#audit-preceptes).

## Documents de référence

1. [High Level Design](docs/architecture/HLD.md) — fonctionnement du système complet.
2. [Architecture logicielle](docs/architecture/ARCHITECTURE_LOGICIELLE.md) — modules, contrats, déploiement et tests.
3. [Architecture mécanique](docs/architecture/ARCHITECTURE_MECANIQUE.md) — choix, pièces, sous-assemblages, BOM et vérifications.
4. [Architecture électrique et réseaux](docs/architecture/ARCHITECTURE_ELECTRIQUE_RESEAUX.md) — énergie, électronique, liaisons et synchronisation.
5. [Validation et qualification](docs/VALIDATION_QUALIFICATION.md) — stratégie, campagnes, résultats, preuves et reste à qualifier.

## Préparer le poste de développement

Le poste de référence utilise Windows 11, WSL 2 et Docker Desktop avec son
moteur Linux WSL 2. Installer ou contrôler WSL avec `wsl --install` puis
`wsl --update`, installer Docker Desktop et activer l'intégration de la
distribution Ubuntu. Ne pas installer un second Docker Engine ni un pilote
NVIDIA Linux dans WSL : le pilote Windows expose le GPU aux conteneurs.

QGroundControl Windows est requis pour les travaux PX4/SITL et les futurs
essais matériels. ROS 2, PX4, Gazebo, CUDA et les LIO restent fournis par les
images du projet ; aucune installation globale n'est nécessaire.

Contrôle minimal :

```powershell
wsl --version
wsl -l -v
docker version
docker compose version
```

Références : [WSL](https://learn.microsoft.com/fr-fr/windows/wsl/install),
[Docker Desktop WSL 2](https://docs.docker.com/desktop/features/wsl/) et
[CUDA sur WSL](https://docs.nvidia.com/cuda/wsl-user-guide/index.html).

## Démarrage rapide

Le point d'entrée opérateur est une application desktop native, pas un site Web. Cette application constitue la station de mission : acquisitions du cartographe, cartes, missions, transferts, rapports et simulations seront intégrés par modules. Les fonctions autres que la simulation sont encore planifiées. Dans Visual Studio Code, ouvrir **Exécuter et déboguer**, puis choisir `Dashboard Qt 6 — Debug`. La configuration versionnée utilise directement CMake, Ninja et GDB de MSYS2 UCRT64 ; le programme n'est pas lancé par un script PowerShell.

Construction équivalente depuis un terminal MSYS2 UCRT64 ou PowerShell :

La chaîne native requiert notamment Qt 6, `yaml-cpp` et `mingw-w64-ucrt-x86_64-libtiff` ; libtiff assure la lecture sans perte des TIFF multispectraux 16 bits.

```powershell
C:\msys64\ucrt64\bin\cmake.exe --preset desktop-debug
C:\msys64\ucrt64\bin\cmake.exe --build --preset desktop-debug --parallel
& .\build\desktop-debug\software\cpp\drone-agricole-dashboard.exe --workspace .
```

Les outils headless sont regroupés dans `drone-agricole-tools`. Les environnements ROS 2 et les algorithmes LIO restent reproductibles dans Docker :

```powershell
docker compose build telemetry-bridge fast-lio2 point-lio lio-sam qt-dashboard-toolchain
docker compose --profile lio run --rm botanicgarden-adapter drone-agricole-tools help
```

Lors d'un lancement LIO depuis l'application, Compose démarre automatiquement
le pont de télémétrie C++ `telemetry-bridge`. Il écoute uniquement sur
`127.0.0.1:8092` et transmet à Qt les trajectoires, le nuage, les compteurs et
les ressources pendant le rejeu. Son diagnostic manuel est :

```powershell
docker compose --profile lio up -d telemetry-bridge
Invoke-RestMethod http://127.0.0.1:8092/api/health
```

Depuis le dashboard natif, le premier lancement PX4 vérifie l'API locale et démarre automatiquement le banc Docker SITL si nécessaire. Pour contrôler ou démarrer manuellement ce banc :

```powershell
docker compose --profile sim --profile viz up -d px4-runner-api
docker compose --profile sim --profile viz ps
Invoke-RestMethod http://127.0.0.1:8091/api/health
```

L'essai Offboard reste doublement verrouillé et réservé à SITL. PX4 conserve le vol critique et les failsafes ; ROS 2 ne fournit que les consignes avancées.

## Organisation

```text
DroneAgricole/
├── docs/           documentation et décisions d'architecture
├── software/cpp/   application Qt 6, bibliothèque et outils C++17
├── software/src/   paquets ROS 2 C++ et messages
├── software/docker images reproductibles amd64/arm64
├── simulation/     mondes, scénarios, PX4 SITL et Gazebo
├── datasets/       manifestes et données locales non versionnées
├── configs/        paramètres partagés
├── hardware/       mécanique, électronique et interfaces
├── research/       études, articles, brevets et essais
├── tools/          documentation des commandes et ressources de données
└── results/        sorties de benchmark non versionnées
```

## Règles de travail

- Ce dossier est la source de vérité du projet.
- Les décisions d'architecture et leur justification utile sont intégrées au document vivant concerné.
- Les données brutes et résultats volumineux restent dans `datasets/` et `results/`, mais ne sont pas ajoutés à Git.
- Les exigences utilisent des identifiants stables afin de relier besoin, algorithme, test et résultat.
- Les valeurs encore incertaines portent la mention **À valider** et ne doivent pas être interprétées comme des spécifications figées.
