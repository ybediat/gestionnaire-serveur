# Brique 17 — Sources de sauvegarde (par application)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Refonte des briques **04 (Sauvegardes)** et **15 (Sauvegardes automatiques)** autour d'un
> registre déclaré de sources. Réutilise les comptes Postgres de la **brique 11** (dont le
> mode `mdp_env`) et la destination de la **brique 10**.
>
> **Ordre de réalisation** : les briques **16 (profils de serveurs)** et **18 (fichiers
> locaux)** sont faites AVANT celle-ci. Conséquences à respecter sans y revenir :
> `backup_sources.json` vit dans le dossier de données du profil actif et passe par le
> module de fichiers protégés de la 18 — voir « Modèle de données » ci-dessous.
>
> Besoin utilisateur : le serveur héberge **plusieurs stacks**, chacune avec son propre
> conteneur Postgres (`postgres-metier` — le plus critique —, `postgres_nextcloud`,
> `listmonk_db`, …). La chaîne actuelle suppose UN seul cluster (`postgres_container`) :
> il faut pouvoir déclarer N applications à sauvegarder, chacune avec ses fichiers et/ou
> sa base, sans empiler des clés de config.

## Décisions actées (validées en discussion, 22/07/2026)

Ces six points ont été tranchés : les appliquer tels quels, ne pas les rouvrir.

1. **Emplacement** — `backup_sources.json` est **par serveur** :
   `config.chemin_donnees_profil()` (dossier `profils/<id>/`, brique 16), comme
   `services.json` et `pg_accounts.json`, et **protégé** via `core/fichiers_proteges`
   (brique 18). Corollaire : la migration depuis les anciennes clés de config se rejoue
   **pour chaque profil**, au premier accès à ses sources — pas une fois pour toutes.
2. **Clés dépréciées conservées dans le schéma** — `auto_backup_nextcloud`,
   `auto_backup_postgres`, `auto_backup_keep`, `nextcloud_backup_paths`,
   `pg_account_postgres` restent dans `PROFIL_DEFAULTS` (retirées des Réglages et des
   pages, plus lues nulle part après migration). Les supprimer ferait perdre leurs valeurs
   à un profil pas encore migré.
3. **Identifiants de sources migrées inchangés** — la source issue de `postgres_container`
   garde l'**id `postgres`** (et « nextcloud » son id) : c'est lui qui porte le
   sous-dossier, donc la continuité de l'historique et de la rétention. Seul le **libellé**
   est modifiable dans l'interface (cas de Yannis : id `postgres`, libellé « Logiciel
   métier », conteneur `postgres-metier`).
4. **Le dump ciblé de la brique 04 est conservé** — `nextcloud_db` et
   `pg_account_nextcloud` restent, en plus du `pg_dumpall` par source : le dump ciblé sert
   au dépannage ponctuel, le dumpall à la sauvegarde. Cohabitation assumée.
5. **Maintenance = cas nommés uniquement** — `maintenance` ∈ `{"", "nextcloud_occ"}`.
   Aucune commande pré/post libre : elles tourneraient en root depuis le cron.
6. **Rétentions par défaut d'une source créée à la main** — `retention_archive = 2`,
   `retention_base = 6` (les dumps sont petits et se gardent plus longtemps). Les sources
   **migrées** reprennent `auto_backup_keep` pour les deux composantes, comme prévu.

## Principe : une source = une application

Une **source** correspond à une stack/application et porte des **composantes optionnelles** :

- **`maintenance`** : `""` (aucune) ou `"nextcloud_occ"` (occ maintenance:mode on/off).
  Pas de commandes pré/post libres (surface de risque) — cas nommés uniquement.
- **`archive`** : tar de chemins DANS un conteneur (ex. `nextcloud` → `config data`).
- **`base`** : un conteneur Postgres + un compte de la brique 11 → `pg_dumpall` du cluster
  (chaque appli ayant son cluster dédié, le dump global couvre sa base ET ses rôles).

Exécution d'une source : maintenance ON (si définie) → archive → dump → maintenance OFF.
Ainsi les fichiers et la base d'une même appli sont capturés dans la même fenêtre —
la cohérence Nextcloud actuelle est préservée par construction.

Chaque source a son sous-dossier `<destination>/<id>/`, ses motifs de nommage et **sa
rétention** (les dumps, petits, peuvent être gardés plus longtemps que les archives).

## Règles de sûreté (reprennent 04/11/15 — RIEN n'est retiré)

- **Le système de mot de passe Postgres est conservé intégralement.** Trois modes par compte
  (brique 11) : sans mot de passe (confiance locale), `mdp_env` (variable d'environnement du
  conteneur, ex. `POSTGRES_PASSWORD` — cas `postgres-metier`), coffre/saisie. En sauvegarde
  **automatique**, seuls les deux premiers sont acceptés (`refus_compte_auto`) : jamais de
  valeur de secret côté serveur ni dans la crontab. Le mode coffre reste disponible pour les
  dumps **manuels** (secret par stdin au clic).
- Durcissements de la brique 15 conservés et généralisés à chaque composante : verrou `flock`,
  rotation du journal, contrôle du montage, codes retour fiables (`tar czf` sans pipe ; code
  de `pg_dumpall` capturé dans un fichier), `gzip -t`, suppression du fichier partiel,
  **rétention par composante seulement si sa sauvegarde vient de réussir**.
- Aucune commande interdite (`rm -r`, `prune`) ; rétention restreinte au sous-dossier de la
  source ET au motif. Toute écriture serveur passe par `confirm_action` (contenu exact).

## Modèle de données — `backup_sources.json` (par profil, protégé, AUCUN secret)

Chemin : `<config.chemin_donnees_profil()>/backup_sources.json` (décision 1). Lecture et
écriture via `core/fichiers_proteges` (brique 18) — jamais `open()` direct.



```json
[
  {
    "id": "nextcloud",
    "libelle": "Nextcloud",
    "auto": true,
    "retention_archive": 2,
    "retention_base": 4,
    "maintenance": "nextcloud_occ",
    "archive": {"conteneur": "nextcloud", "chemins": "config data"},
    "base": {"conteneur": "postgres_nextcloud", "compte": "nextcloud"}
  },
  {
    "id": "metier",
    "libelle": "Logiciel métier",
    "auto": true,
    "retention_base": 6,
    "base": {"conteneur": "postgres-metier", "compte": "admin-metier"}
  }
]
```

### `core/backup_sources.py` (pur, sans Qt — calqué sur `pg_accounts.py`)

- Dataclasses `SourceSauvegarde` / `ArchiveSpec` / `BaseSpec` ; `charger`/`enregistrer`
  (round-trip JSON tolérant), `trouver`, `slug_depuis` (réutiliser celui de la 11 ou copier),
  `backup_sources_json_path(config)` calqué sur `pg_accounts_json_path` (décision 1).
- Rétentions par défaut d'une source neuve : `retention_archive = 2`, `retention_base = 6`
  (décision 6).
- `valider(sources, comptes) -> list[str]` : slug `[a-z0-9-]`, unicité, libellé obligatoire,
  **au moins une composante** (archive ou base), conteneurs non vides, rétentions ≥ 1,
  `maintenance` ∈ {"", "nextcloud_occ"}, compte référencé existant (si base).
- `migrer_depuis_config(config, comptes) -> list[SourceSauvegarde]` : si le fichier n'existe
  pas, reconstruire **à l'identique** le comportement actuel — source « nextcloud » (archive
  `nextcloud_container` + chemins + maintenance occ, si `auto_backup_nextcloud`) et source
  « postgres » (base `postgres_container` + `pg_account_postgres`, si `auto_backup_postgres`),
  rétentions = `auto_backup_keep`. **Ne rien deviner** (ne pas inventer le conteneur de la base
  Nextcloud) : l'utilisateur affinera dans l'interface. Les ids restent `nextcloud` et
  `postgres` quel que soit le conteneur réel (décision 3) ; la migration se rejoue par profil
  (décision 1) et ne consomme les clés dépréciées qu'en lecture (décision 2).

### Nommage (compatibilité totale avec l'existant après migration)

- Sous-dossier : `<destination>/<id>/`. Archive : `<id>_<ts>.tar.gz`. Dump : `all_<ts>.sql.gz`.
- La source migrée « nextcloud » écrit donc `nextcloud/nextcloud_<ts>.tar.gz` et « postgres »
  `postgres/all_<ts>.sql.gz` — **exactement les chemins et motifs actuels** : l'historique et
  la rétention continuent sans rupture.

## Config

- **Dépréciées** (relues par la migration de chaque profil, puis ignorées ; retirées des
  pages mais **maintenues dans `PROFIL_DEFAULTS`** — décision 2) : `auto_backup_nextcloud`,
  `auto_backup_postgres`, `auto_backup_keep`, `nextcloud_backup_paths`,
  `pg_account_postgres` (le compte vit désormais dans la source).
- **Conservées** : horaire cron (`auto_backup_days/hour/minute`), `auto_backup_enabled`,
  destination (brique 10), `nextcloud_container`/`nextcloud_db`/`pg_account_nextcloud`
  (utilisées par la page Nextcloud et le dump ciblé de la 04, conservé — décision 4).

## À livrer

### 1. Page **Sauvegardes** (04) — panneau « Sources de sauvegarde »

- Liste des sources (libellé, composantes en résumé, chip 🔑/`$VAR` du compte) +
  Ajouter/Modifier/Supprimer (dialogue par source : libellé, maintenance, bloc archive
  optionnel, bloc base optionnel avec choix du compte parmi la brique 11).
- Bouton **« Sauvegarder cette source »** : exécute la séquence de la source (mêmes ops,
  progression et confirmation que les sauvegardes actuelles).
- Les outils fins Postgres existants (lister les bases, dumps par base, dumpall) restent,
  pilotés par un **sélecteur de source** (remplace le couple conteneur global + compte).

### 2. Page **Sauvegardes auto** (15) — sources au lieu des deux cases

- La zone « contenu » devient la **liste des sources avec cases à cocher** (persistées dans
  le champ `auto` de chaque source). Refus à l'installation si une source cochée a un compte
  « coffre seulement » (message actuel de `refus_compte_auto`, qui propose `mdp_env`).
- `generer_script(config, destination, sources, comptes)` : boucle sur les sources actives —
  un bloc par composante avec `CODE_<n>` individuel, rétention conditionnelle par composante
  (`retention_archive` / `retention_base`), structure et durcissements de la 15 inchangés.
- Statut : `derniere.json` garde `{date, code}` global (détail par source = hors périmètre).

## Fixtures (mode `--fake`)

- Les regex existantes couvrent déjà `tar czf`, `pg_dumpall`, `mountpoint`, crontab, script.
- Mettre à jour `run_auto.txt`/`auto_log.txt` : un run multi-sources (nextcloud + metier).
- Fournir un `backup_sources.json` de démonstration n'est PAS nécessaire : la migration crée
  les sources au premier lancement ; la démo `--fake` doit permettre d'en ajouter une.

## Tests

- `tests/test_backup_sources.py` : round-trip, tolérance fichier absent/corrompu, `valider`
  (composante manquante, slug, compte inconnu, rétentions), **migration** (config actuelle →
  deux sources reproduisant les chemins/motifs présents, respect des cases décochées), et
  **cloisonnement par profil** : deux profils, deux registres, chacun migré depuis SES clés.
- `tests/test_planificateur.py` : script multi-sources (ordre maintenance→archive→dump→off
  PAR source, blocs indépendants), rétentions distinctes, refus compte coffre, toujours
  aucun secret (`$(cat)`, `docker exec -i`, valeur de mot de passe) ni commande interdite.
- `tests/test_backups.py` : constructeurs inchangés ; ce qui bouge est couvert par les tests
  de sources.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- En `--fake` : au premier lancement les sources migrées apparaissent ; ajouter une source
  « listmonk » (base seule, compte sans mdp) ; « Sauvegarder cette source » déroule ses ops ;
  page auto : cocher nextcloud + metier + listmonk → le script de confirmation montre un bloc
  par source avec ses rétentions ; « Lancer maintenant » rejoue le run multi-sources.
- Aucun secret dans `backup_sources.json`, le script généré, la crontab ou le journal.

## Hors périmètre

- Archives de **chemins hôte** (bind mounts type `./uploads` de listmonk) : prévu par le
  modèle (`archive.hote` futur), implémentation en v2.
- Commandes pré/post **libres** par source ; détail des codes par source dans `derniere.json` ;
  rétention GFS ; notifications d'échec ; plusieurs planifications cron distinctes.
- Restauration automatique (interdite, comme toujours).
