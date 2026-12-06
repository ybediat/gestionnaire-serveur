# Gestionnaire Serveur

Application de bureau (Windows et Linux) pour **monter et administrer un serveur Linux
auto-hébergé**, sans installer quoi que ce soit dessus : tout passe par **SSH**.

L'appli tape les mêmes commandes qu'un administrateur taperait à la main (`docker`, `apt`,
`pg_dump`, `tar`, `ufw`…), mais elle **montre la commande exacte avant de la lancer**, demande
confirmation pour tout ce qui modifie le serveur, et garde un journal de ce qui a été fait.
On voit donc toujours ce qui se passe, et on apprend en chemin.

Elle s'adresse à deux publics à la fois :

- **le débutant** qui part d'un Ubuntu vierge et veut arriver à un serveur Docker propre et
  sécurisé, en comprenant chaque étape ;
- **celui qui a déjà son serveur** et veut l'exploiter au quotidien : voir l'état des
  applications, sauvegarder, restaurer, mettre à jour, dépanner.

> Interface entièrement en français.

---

## Sommaire

- [Pourquoi par SSH ?](#pourquoi-par-ssh-)
- [Fonctionnalités](#fonctionnalités)
- [Les parcours guidés](#les-parcours-guidés)
- [Prérequis](#prérequis)
- [Essayer sans serveur (mode simulation)](#essayer-sans-serveur-mode-simulation)
- [Installation depuis les sources](#installation-depuis-les-sources)
- [Compiler un exécutable (Nuitka)](#compiler-un-exécutable-nuitka)
- [Sécurité et données locales](#sécurité-et-données-locales)
- [Organisation du code](#organisation-du-code)
- [Contribuer](#contribuer)
- [Licence](#licence)

---

## Pourquoi par SSH ?

```
PC (appli de bureau)  ──── SSH ────►  Serveur Linux + Docker
  configuration, coffre,               docker / apt / psql / tar / df …
  profils, clés                        stacks Docker Compose, sauvegardes
```

- **Rien ne tourne sur le serveur** pour l'appli : pas d'agent, pas de conteneur
  d'administration, aucun port supplémentaire ouvert. Elle réutilise l'accès SSH déjà en place.
- **Indépendance** : comme l'appli ne fait pas partie du serveur, elle peut redémarrer ou
  mettre à jour Docker, Dockge ou le proxy inverse sans « se scier la branche ».
- **Transparence** : chaque action affiche la commande réellement exécutée. Rien n'est caché,
  et rien n'empêche de reprendre la main en SSH à tout moment.

---

## Fonctionnalités

Chaque entrée de la barre latérale répond à une question précise.

| Page | Ce qu'elle fait |
|---|---|
| **Accueil** | Connexion, pastilles d'état (sauvegardes, disque, mises à jour, conteneurs en difficulté), derniers événements datés |
| **Tableau de bord** | Applications groupées par stack, état, CPU et mémoire, démarrer / arrêter / redémarrer ; onglet Supervision (courbes Glances, fail2ban…) |
| **Logs** | Suivi en direct des journaux d'un conteneur |
| **Console** | Commande libre en direct, avec mode interactif (saisie en cours de route, Ctrl-C) ; éditeur de fichier distant intégré |
| **Stockage** | Disques et montages (y compris chiffrement LUKS), espace occupé par Docker et ménage ciblé, client FTP / SFTP |
| **App'** | Applications installées, Postgres (bases, activité, entretien, création de rôles et de bases, chaque geste expliqué), Nextcloud (`occ`, maintenance, routine après mise à jour), et « Mes services » : déclarer ses propres boutons, routines et sauvegardes sans programmer |
| **Sauvegardes** | Sauvegarder maintenant et historique, automatisation et rotation (tâche planifiée côté serveur), destination sur disque externe chiffré, couverture (ce qui est installé mais pas encore sauvegardé), copie vers un second serveur |
| **Restauration** | Test d'une sauvegarde dans un environnement jetable, puis restauration réelle très encadrée (contrôle d'intégrité, sauvegarde de sécurité préalable, double confirmation) |
| **Mises à jour** | Trois cadres séparés : images Docker (détection « mise à jour disponible », mise à jour par stack), paquets Ubuntu, micrologiciels (fwupd / LVFS) |
| **Dépannage** | « Ça marchait, ça ne marche plus » : symptôme → vérifications guidées → interprétation → geste proposé |
| **Audit** | « Ça marche, mais qu'est-ce qui tombera plus tard ? » : certificats, journaux, croissance du disque, taille des services, redémarrage… |
| **Sécurité** | Verrou par mot de passe maître et coffre chiffré, gestion des clés SSH autorisées, empreintes d'hôte |
| **Installation & guides** | Parcours pas à pas, fiches d'usage, catalogue de logiciels (voir ci-dessous) |

Et aussi :

- **Plusieurs serveurs** : un profil par serveur, bascule depuis la barre latérale.
- **Compte non-root** pris en charge : `sudo` est demandé une seule fois par session, gardé en
  mémoire vive uniquement, jamais écrit sur le disque.
- **Redémarrage du serveur** piloté, y compris le déverrouillage à distance d'un système chiffré
  (dropbear-initramfs).
- **Visite guidée** au premier lancement, et lexique cliquable dans tous les textes.
- **Historique** des faits marquants par serveur, rédigé en clair (jamais de commande brute ni
  de sortie serveur, donc jamais de secret).

---

## Les parcours guidés

La page **Installation & guides** déroule des parcours pas à pas. Chaque étape explique d'abord
*pourquoi*, puis montre *la commande exacte* avant de l'exécuter. Les étapes sont
**idempotentes** : chacune vérifie d'abord si elle est déjà faite, donc relancer un parcours est
toujours sans danger, et un « Tout vérifier » sert d'audit d'un serveur existant.

L'ordre des étapes est pensé pour ne **jamais se couper l'accès** : la clé SSH est testée par une
vraie connexion avant de désactiver le mot de passe, le pare-feu autorise SSH avant d'être
activé, la configuration SSH est validée avant d'être rechargée.

**Pour monter le serveur**

- **Base saine** : d'un Ubuntu Server fraîchement installé à un serveur sécurisé (accès par clé
  SSH, pare-feu UFW, fail2ban, mises à jour de sécurité automatiques, déverrouillage à distance
  si le disque est chiffré).
- **Débuter un serveur avec Docker** : Docker, Dockge pour gérer les stacks depuis un navigateur,
  puis de premières applications (supervision, surveillance des services, drive).
- **Accéder à ses services** : décider qui doit atteindre quoi (soi seul, ses proches, le public)
  et installer seulement ce qu'il faut : VPN WireGuard, proxy inverse (Nginx Proxy Manager ou
  Pangolin), portail d'authentification Authelia…
- **Catalogue de logiciels** : des logiciels en plus, chacun optionnel (pgAdmin, Adminer,
  Navidrome…), avec ce qu'il fait, ce qu'il remplace et pourquoi on pourrait s'en passer.
- **Automatiser le téléchargement (\*arr)** : Prowlarr, qBittorrent, Sonarr, Radarr.
- **Bases de données** : PostgreSQL (avec réplica optionnel), MariaDB, et des bases non
  relationnelles, présentées famille par famille.
- **Héberger pour ses proches** : salon vocal, petite instance du fédiverse, serveur de jeu, en
  accès fermé.
- **Contribuer à Tor** : pont, relais ou Snowflake.
- **Sauvegarde vers un second serveur** : copie automatique des sauvegardes sur une autre machine.

**Fiches d'usage** (pour se servir de ce qui est installé) : publier un service sur Internet avec
NPM ou Pangolin, rendre son serveur accessible depuis Internet (box, redirections), premiers pas
dans Nextcloud, surveiller ses services avec Uptime Kuma, utiliser Dockge, adapter un
`compose.yaml` trouvé sur Internet, reprendre après la perte du serveur, reprendre l'accès après
la perte du PC.

Chaque `compose.yaml` est affiché en clair avant d'être écrit ; survoler ses lignes et les mots en
bleu des commandes en donne le sens.

Les parcours utilisent une **connexion SSH dédiée** : on peut installer un nouveau serveur pendant
que l'appli reste branchée sur l'ancien.

---

## Prérequis

**Côté PC**

- Windows 10 / 11 ou Linux x86_64 (glibc 2.35 ou plus récente pour l'exécutable compilé :
  Ubuntu 22.04+, Debian 12+, Mint 21+, Fedora 36+…).
- Pour lancer depuis les sources : Python 3.12 ou 3.13.

**Côté serveur**

- Cible principale des parcours : **Ubuntu Server 26.04 LTS** (une variante bureau type
  Kubuntu ou Lubuntu est détectée et prise en compte). Les pages d'exploitation fonctionnent sur
  tout serveur Linux avec Docker.
- Un accès SSH (clé recommandée, mot de passe accepté). Le compte n'a pas besoin d'être root.
- Docker et Docker Compose pour les pages d'exploitation (le parcours Docker les installe).

---

## Essayer sans serveur (mode simulation)

L'option `--fake` remplace la connexion SSH par un serveur simulé (sorties de commandes
réalistes stockées dans `fixtures/`). Toute l'interface est utilisable, parcours compris : c'est
aussi un mode démonstration ou formation, sans risque.

```bash
python main.py --fake
```

---

## Installation depuis les sources

```bash
git clone <adresse-du-dépôt>
cd gestionnaire-serveur
python -m venv .venv
```

Sous Windows :

```powershell
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python main.py
```

Sous Linux :

```bash
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python main.py
```

Dépendances principales : PySide6 (Qt), paramiko (SSH), cryptography, keyring, markdown.

### Vérifier

```bash
python -m pytest                    # tests unitaires
python main.py --fake --smoke       # test de démarrage : quitte seul après 3 s, code 0 attendu
```

Les deux vérifications sont complémentaires : les tests couvrent la logique, le test de
démarrage construit réellement l'interface.

---

## Compiler un exécutable (Nuitka)

L'appli se compile en un **dossier autonome** (pas besoin de Python sur la machine cible) avec
[Nuitka](https://nuitka.net/). Chaque script crée son propre environnement isolé `venv_build/`.

| Système | Commande | Résultat |
|---|---|---|
| Windows | `build_nuitka.bat` | `dist_nuitka\main.dist\GestionnaireServeur.exe` |
| Linux | `./build_nuitka.sh` | `dist_nuitka/main.dist/GestionnaireServeur` |

Sous Linux (Debian / Ubuntu), installer d'abord `gcc`, `patchelf`, `pythonX.Y-dev` et
`pythonX.Y-venv`. Le binaire exige une glibc au moins égale à celle de la machine de compilation :
compiler sur un système ancien pour qu'il tourne sur le plus de distributions possible.

Nuitka est volontairement **épinglé en 4.1.3** : une version plus récente a produit un binaire
qui plantait au démarrage. Ne monter de version qu'après un essai `--fake --smoke` du binaire.

Le dossier `main.dist` se copie **en entier** : l'exécutable a besoin de tout ce qu'il contient.

### Compilation par GitHub Actions (à la demande)

Le workflow **« Compiler l'application »** (`.github/workflows/Compiler.yml`) ne se déclenche
jamais tout seul : onglet **Actions** → « Compiler l'application » → **Run workflow**.

- **Linux x86_64** toujours, compilé dans un conteneur Ubuntu 22.04 pour une large
  compatibilité, livré en `.tar.gz` (qui conserve le bit exécutable) ;
- **Windows x64** en option, livré en `.zip` ;
- chaque exécutable est lancé en `--fake --smoke` avant d'être archivé : une compilation qui ne
  démarre pas fait échouer le job ;
- option **« Publier une Release »** pour joindre les archives à une Release GitHub datée.

---

## Sécurité et données locales

- **Aucun secret dans `config.json`** : il ne contient que la connexion (hôte, port, compte),
  les chemins et les seuils.
- Les **mots de passe** (SSH, sudo, LUKS) ne passent jamais en argument de commande : ils sont
  transmis par l'entrée standard, et n'apparaissent ni dans le journal ni dans l'historique.
- **Coffre chiffré optionnel** (scrypt + Fernet) protégé par un mot de passe maître, pour
  mémoriser le mot de passe SSH.
- Les fichiers locaux (configuration, profils, empreintes d'hôte) sont protégés par une clé
  rangée dans le **trousseau du système** (Gestionnaire d'identifiants Windows, Secret Service
  sous Linux ; DPAPI en repli sous Windows).
- Les **empreintes d'hôte** SSH sont mémorisées à la première connexion et vérifiées ensuite.
- Tout ce qui modifie le serveur passe par une **confirmation qui affiche la commande exacte**.
  Les commandes de suppression large (`docker system prune`, `rm -r` arbitraire…) n'existent pas
  dans l'appli ; les quelques gestes destructeurs nécessaires (formater un disque de sauvegarde,
  supprimer une stack) sont strictement bornés et revérifiés côté serveur.
- La **restauration n'est jamais automatique** : uniquement depuis sa page, après test et double
  confirmation.

Les données locales sont **portables** : elles vivent à côté de l'exécutable (ou à la racine du
projet en développement), rien dans le profil utilisateur. Elles sont exclues du dépôt par
`.gitignore` : ne jamais les versionner.

---

## Organisation du code

```
main.py            point d'entrée (--fake, --smoke)
core/              logique sans interface : SSH, configuration, coffre, Docker, sauvegardes…
ui/                fenêtre principale, navigation, éléments d'interface partagés
modules/           une page de la barre latérale par fichier
parcours/          parcours guidés et fiches d'usage, écrits comme des données
fixtures/          sorties de commandes factices pour le mode simulation
assets/            icônes, police, images de la visite guidée
tests/             tests unitaires (pytest)
```

Le principe structurant : ce qui se **dit** à l'utilisateur (étapes, règles d'audit, symptômes
de dépannage, requêtes SQL expliquées) est de la **donnée** dans un fichier séparé ; ce qui se
**décide** est une fonction pure dans `core/` ; ce qui s'**affiche** est un module d'interface.
On peut donc ajouter une règle d'audit, un symptôme ou un logiciel au catalogue sans toucher au
moteur.

Pour aller plus loin :

- [`CARTOGRAPHIE.md`](CARTOGRAPHIE.md) : quel fichier toucher pour quelle fonction ;
- [`parcours/GUIDE.md`](parcours/GUIDE.md) : le format complet d'un parcours, avec un modèle
  exécutable dans `parcours/demo.py` ;
- [`docs/regles-detaillees.md`](docs/regles-detaillees.md) : les règles à respecter (SSH, sudo,
  secrets, commandes destructrices, mode simulation).

---

## Contribuer

Les contributions sont bienvenues, en particulier sur le contenu : nouveaux parcours, entrées du
catalogue, règles d'audit, symptômes de dépannage, termes du lexique.

Quelques règles à respecter :

- l'interface ne bloque jamais sur le réseau (commandes SSH dans des threads) ;
- toute nouvelle commande serveur a sa réponse factice dans `fixtures/`, sinon le mode simulation
  casse ;
- toute action qui modifie le serveur passe par la confirmation qui affiche la commande ;
- textes en français, dates au format JJ/MM/AAAA ;
- avant de proposer une modification : `pytest` vert **et** `main.py --fake --smoke` avec le
  code de sortie 0.

---

## Licence

Code sous licence **BSD 3-Clause** (voir [`LICENSE`](LICENSE)).

La police d'interface **Faune** (Alice Savoie / CNAP) est distribuée sous licence SIL Open Font
License 1.1.
