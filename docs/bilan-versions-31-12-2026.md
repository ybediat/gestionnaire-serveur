# Relecture des versions des parcours — 31/12/2026

Sources : registres (Docker Hub, ghcr.io) pour vérifier que chaque étiquette existe,
notes de version GitHub et documentation officielle pour les changements incompatibles.
Rien n'est commité. PostgreSQL, restic et rest-server n'ont pas été touchés.

## Montés (18)

| Logiciel | Avant | Après | Fichier |
|---|---|---|---|
| Uptime Kuma | `1` | `2` (2.5.14) + `UPTIME_KUMA_DB_TYPE=sqlite` | parcours/docker_apps.py |
| AutoKuma | `uptime-kuma-v1-master` | `2` (2.0.0, prévu pour Kuma 2) | parcours/docker_apps.py, briques/65 |
| Nextcloud | `34-apache` | `35-apache` (35.0.4, ligne production) | parcours/catalogue.py |
| MariaDB de Nextcloud | `11` | `12` (12.3 LTS, acceptée par NC 35) | parcours/catalogue.py |
| Radicale | `v3.9.2` | `v3.9.3` | parcours/catalogue.py |
| AdGuard Home | `v1.0.1` | `v1.0.3` | parcours/catalogue.py |
| Navidrome | `0.65.0` | `0.66.0` | parcours/catalogue.py |
| Stirling PDF | `3.5.0` | `3.6.3` | parcours/catalogue.py |
| Trilium | `v0.108.0` | `v0.109.0` | parcours/catalogue.py |
| Paperless-ngx | `3.5` | `3.6` | parcours/catalogue.py |
| Etherpad | `3.3` | `3.5` | parcours/catalogue.py |
| Rallly | `4.17` | `4.18` | parcours/catalogue.py |
| Mailpit | `v1.34` | `v1.35` | parcours/catalogue.py |
| ntfy | `v2.40` | `v2.41` | parcours/catalogue.py |
| GoToSocial | `0.22.3` | `0.22.6` | parcours/heberger_proches.py |
| Pangolin | `1.27.2` | `1.29.1` | core/pangolin.py |
| Gerbil | `1.6.0` | `1.6.1` | core/pangolin.py |
| Authelia | `4.39.20` | `4.39.28` | core/authelia.py |

Déjà à jour grâce à leur étiquette flottante (rien à changer) : Dockge `1` (1.5.0),
SFTPGo `v2` (2.8.0), NPM `2` (2.17.1), Jellyfin `12` (12.4), WordPress `7-apache`,
Redis `8`, Mongo `9`, Adminer `6`, pgAdmin `9`, wg-easy `15`, Minecraft `java25`,
Mumble `v1.5.939-0`, omni-tools `0.7`, Badger `v1.8.0`, Traefik `v3.7` (Pangolin) et `v3.8` (démo).
Les images en `latest` (*arr, Seerr, Glances, LanguageTool, Vaultwarden, Tor) restent en `latest`.

## Pas montés, et pourquoi

- **OpenCloud 9** : version « rolling » (correction de Yannis) ; on reste en `7`
  (7.2.7, dernière stable).
- **MariaDB 13** (WordPress, Bases de données) : la 13.1 est une version courte (fin de
  support en mars 2027), la 12.3 est la LTS (juin 2029). Nextcloud 35 n'accepte pas la 13.
- **listmonk v7** : seulement en bêta (v7.0.0-beta.3).
- **Mumble 1.6** : seulement en alpha.
- **AutoKuma 2.1.0** : seulement en release candidate.
- **InfluxDB 3** : un autre produit, pas une mise à jour de la 2.
- **nginx 1.31** : branche « mainline » ; 1.30 est la branche stable.
- **Traefik v3.8 dans Pangolin** : l'installateur officiel 1.29.1 fige toujours v3.7.20.

## Ce qui est risqué sur une installation déjà en place

Les compose du catalogue ne s'écrivent qu'à l'installation : un serveur déjà installé
garde son ancienne étiquette tant qu'on ne la change pas à la main.

- **Uptime Kuma 1 → 2** : la base est migrée au premier démarrage, sans retour arrière.
  AutoKuma doit passer en `2` en même temps, sinon il ne parle plus à Kuma. Dans
  l'autre sens, un serveur resté en Kuma 1 qui fait maintenant l'étape AutoKuma
  recevrait `autokuma:2`. L'étape vérifie donc les deux versions (première commande
  et `check`) et s'arrête avec un message qui dit quoi faire. Elle ne convertit
  jamais Kuma elle-même.
- **Nextcloud 34 → 35 et MariaDB 11 → 12** : Nextcloud monte d'une version majeure à la
  fois (ici une seule, ça va). Pour MariaDB, une montée majeure demande
  `MARIADB_AUTO_UPGRADE=1` (ou `mariadb-upgrade`) ; sauvegarder la base avant. Les
  compose MariaDB neufs (Nextcloud, WordPress, Bases de données) portent maintenant
  `MARIADB_AUTO_UPGRADE: "1"` ; un compose déjà installé ne l'a pas, il faut l'ajouter
  à la main avant de changer l'étiquette.
- **Navidrome 0.66** : au premier démarrage, toutes les dates de la base sont converties ;
  une version plus ancienne ne peut plus la lire.
- **Pangolin 1.28 et plus** : migration de la base au démarrage, pas de retour arrière
  simple. Monter une version mineure à la fois, en sauvegardant le dossier config.
- **Rallly 4.18** : 12 migrations de base au démarrage.
- **Trilium** : la v0.109 met en garde sur l'ancien chemin de volume ; le catalogue utilise
  déjà le bon (`/home/node/trilium-data`).
- **Etherpad 3.5** : crée une clé de session dans `var/`, que le compose ne garde pas ;
  recréer le conteneur déconnecte simplement les sessions ouvertes.

## Vérifications

- pytest : seuls les 7 échecs déjà connus (6 coffre, 1 test_bibliotheques_linux).
- `main.py --fake --smoke` : code 0.
