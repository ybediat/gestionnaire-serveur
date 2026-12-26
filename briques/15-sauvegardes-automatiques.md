# Brique 15 — Sauvegardes automatiques (cron + script serveur)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (00) et de la brique **04 Sauvegardes** (dont elle réutilise les
> constructeurs de commandes et la mécanique de progression). Utilise, si présente, la brique
> **10 Disque** (`destination_sauvegarde`) pour écrire sur la bonne destination et vérifier
> qu'elle est montée. Indépendante des briques 12-14 (assistant « mode serveur pas à pas »).
>
> Besoin utilisateur : les sauvegardes « chaudes » doivent tourner **toutes seules**, à
> intervalle régulier (ex. 2×/semaine), avec **nettoyage automatique** (garder N exemplaires).
> L'appli est une GUI, pas un démon : elle **ne peut pas** lancer les sauvegardes elle-même.

## Principe

L'automatisation vit **sur le serveur**, pas dans l'appli :

1. l'appli **génère et installe** un **script shell** de sauvegarde sur le serveur (à partir de
   la config, en réutilisant les commandes de la brique 04) ;
2. l'appli **gère une entrée cron** de l'utilisateur SSH qui lance ce script selon l'horaire
   choisi ;
3. l'appli **montre l'état** : planification active ou non, horaire, dernière exécution
   (date + succès/échec), journal.

Le script tourne **en tant que l'utilisateur SSH** (`admin`), qui est dans le groupe `docker`
(donc `docker exec` sans `sudo`) et **propriétaire de la destination** (`/mnt/backup`). Aucune
élévation nécessaire. Le script écrit sur la **destination active** (`destination_sauvegarde`
de la brique 10, sinon `backup_dir`) et **refuse d'écrire si elle n'est pas montée** — c'est ce
qui évite le piège vécu en dev (écrire dans un point de montage vide sur le disque système).

## Règles de sûreté (reprennent celles de la brique 04)

- **Maintenance toujours rétablie** : le script passe Nextcloud en maintenance avant l'archive
  et la **remet sur OFF via `trap … EXIT`**, même si l'archive échoue ou si le script est tué.
- **Aucune commande interdite** (`rm -r`, `docker system/volume prune`, restauration auto). La
  rétention supprime uniquement des **fichiers précis** sous la destination, dans le sous-dossier
  de la catégorie, correspondant au motif de nommage de la brique 04.
- **Vérifier le montage** (`mountpoint -q <dest>`) **avant** toute écriture ; sinon, ne rien
  écrire, journaliser l'erreur, sortir en code ≠ 0.
- **Aucun secret** dans le script ni dans la crontab. En v1, l'auto-sauvegarde ne gère que les
  comptes Postgres **sans mot de passe** (rôle par défaut du conteneur, cf. brique 11) — un dump
  protégé par mot de passe est **hors périmètre** (il faudrait un secret côté serveur).
- Installer/remplacer le script **et** modifier la crontab = modification du serveur → passer par
  `confirm_action(...)` montrant le **contenu exact** (script + ligne cron). Jamais `crontab -e`
  (interactif, interdit) : lire par `crontab -l`, écrire par `crontab -` (contenu sur stdin).
- La crontab de l'appli vit dans un **bloc délimité par marqueurs** ; l'appli ne touche
  **que son bloc** et préserve les autres lignes cron de l'utilisateur.

## Config (nouvelles clés — ajouter aux défauts de `core/config.py`)

| Clé | Défaut | Rôle |
|---|---|---|
| `auto_backup_enabled` | `False` | Planification installée/active ? (reflète la présence du bloc cron) |
| `auto_backup_days` | `"1,4"` | Jours cron (0-6, dim=0 … sam=6). Défaut : lundi + jeudi |
| `auto_backup_hour` | `3` | Heure d'exécution (0-23) |
| `auto_backup_minute` | `0` | Minute (0-59) |
| `auto_backup_keep` | `2` | Rétention : garder N exemplaires par catégorie (ici « 1 d'avance ») |
| `auto_backup_nextcloud` | `True` | Inclure l'archive Nextcloud (config + data) + dump de `nextcloud_db` |
| `auto_backup_postgres` | `True` | Inclure le dump global Postgres (`pg_dumpall`) |

La destination reste celle de la brique 10 (`destination_sauvegarde(config)`), sinon `backup_dir`.

**Emplacements serveur** (constantes du module, pas de config ; `$HOME` résolu à l'installation
via `echo "$HOME"`) : base `"$HOME/.local/share/gestionnaire-serveur/"`, script
`sauvegarde.sh`, journal `sauvegarde.log`, statut `derniere.json`.

## À livrer

### `modules/planificateur.py` — `get_page()` → `PageDef("planificateur", "Sauvegardes auto", 48, …)`

Ajouter `"planificateur"` à `MODULE_IDS` (`ui/main_window.py`).

#### 1. Fonctions **pures** (testables, sans Qt)

- `expression_cron(minute, heure, jours) -> str` → ex. `"0 3 * * 1,4"`.
- `build_verif_ecriture_cmd(dir) -> str` : teste l'écriture dans la **destination**
  (`mkdir -p <dir> && touch <témoin> && rm -f <témoin>`) — exit ≠ 0 = droits insuffisants.
- `message_droits(dir, user, stderr) -> str` : explication **pédagogique** (droits r/w/x,
  propriétaire, `ls -ld`, `chown`, rôle de `sudo`) + commande de correction exacte.

**Garde-fou à l'installation** : « Installer » teste d'abord l'écriture sur la **destination**
(`build_verif_ecriture_cmd`). Si elle échoue, **rien n'est installé** (ni script ni cron) et le
message pédagogique (`message_droits`) s'affiche **dans la console** — pas une boîte modale :
non bloquant + texte sélectionnable/copiable, pour aller lancer le `chown` puis revenir cliquer
« Installer » à nouveau. On n'écrit script + cron **qu'une fois** la destination accessible.
- `generer_script(config, destination) -> str` : produit le texte du script `/bin/sh`.
  Réutilise les constructeurs de la brique 04 (`build_occ_cmd` de la 03, `build_pg_dumpall_cmd`,
  `build_nextcloud_tar_cmd`, noms de fichiers `nextcloud_filename`/`all_filename`,
  `format_timestamp`). Structure attendue :
  - `#!/bin/sh` + `set -u` + en-tête « généré automatiquement — ne pas éditer » ;
  - horodatage de début, journalisation lisible ;
  - **contrôle du montage** de `destination.dir` (`destination.check_cmd` si fourni, sinon
    `mountpoint -q <dir>`) → sortie ≠ 0 si absent ;
  - `mkdir -p <dir>/postgres <dir>/nextcloud` ;
  - si `auto_backup_nextcloud` : `trap`-set de la sortie de maintenance, `maintenance --on`,
    archive `tar … | gzip > …`, dump de `nextcloud_db` si non vide ;
  - si `auto_backup_postgres` : `pg_dumpall | gzip > …` ;
  - **rétention** par catégorie : garder les `auto_backup_keep` plus récents, `rm` des autres
    (shell sûr, restreint au sous-dossier de la catégorie et au motif de nommage) ;
  - écrire `derniere.json` (`{"date": "...", "code": <exit>}`) en fin de script.
- `injecter_bloc(crontab: str, ligne: str, marqueur: str) -> str` et
  `retirer_bloc(crontab: str, marqueur: str) -> str` : insèrent/remplacent/retirent le bloc
  délimité (`# >>> <marqueur> >>>` … `# <<< <marqueur> <<<`) **sans toucher** aux autres lignes.
  Idempotents (réinstaller = remplacer, pas dupliquer).
- `bloc_present(crontab, marqueur) -> bool` et `parser_statut(texte) -> Statut(date, code)`.

#### 2. Page

- **Bandeau d'état** : « Sauvegardes auto : activées — lun + jeu à 03:00 · dernière : 19/07 03:00 ✔ »
  (couleur `success`/`danger`/`text_secondary` selon le dernier code / l'absence de run).
  Pousser un chip d'accueil `services.set_status_chip("auto_backup", …, niveau)`.
- **Réglages** : cases jours (lun…dim), spin heure/minute, spin rétention (défaut 2), cases
  « inclure Nextcloud » / « inclure Postgres ».
- **Actions** :
  - **Installer / mettre à jour la planification** : `confirm_action` montrant **le script**
    **et** la ligne cron → écrire le script (`mkdir -p <base>` puis `cat > <script>` avec le
    contenu en `input_data`, `chmod 700`), puis réécrire la crontab
    (`crontab -l` → `injecter_bloc` → `crontab -` avec `input_data`). `auto_backup_enabled = True`.
  - **Désactiver** : `confirm_action` → `crontab -l` → `retirer_bloc` → `crontab -`.
    `auto_backup_enabled = False` (laisser le script en place, inoffensif).
  - **Lancer maintenant** : exécuter le script via **`ssh.stream(<script>)`** (sortie en direct
    dans une `StreamConsole`, **sans plafond de temps**, **bouton Stop** qui tue proprement — même
    mécanique que la brique 04 revue). Utile pour tester la planification sans attendre l'horaire.
  - **Voir le journal** : `tail -n 200 <log>` dans la console.

#### 3. Ligne cron (bloc géré)

```
# >>> gestionnaire-serveur : sauvegarde auto (ne pas éditer) >>>
<expression_cron> <script> >> <log> 2>&1
# <<< gestionnaire-serveur : sauvegarde auto <<<
```

## Fixtures à ajouter (mode `--fake`)

- `echo "$HOME"` → `/home/admin` (résolution du dossier).
- `crontab -l` → `crontab_actuel.txt` (une ou deux lignes utilisateur SANS notre bloc, pour
  vérifier qu'on ne les écrase pas), code 0.
- `crontab -` (écriture) → code 0 ; `cat > .*sauvegarde\.sh` (écriture du script) → code 0 ;
  `chmod ` → 0 ; `mkdir -p` déjà couvert.
- exécution du script (`stream` sur `.*sauvegarde\.sh`) → `run_auto.txt` (quelques lignes de log
  simulant un run réussi), code 0.
- `tail -n .* .*sauvegarde\.log` → `auto_log.txt` ; `cat .*derniere\.json` → statut factice
  (`{"date":"...","code":0}`), code 0.
- `mountpoint -q` déjà fourni par la brique 10 (sinon l'ajouter, code 0).

## Tests — `tests/test_planificateur.py` (sans Qt)

- `expression_cron` : minutes/heures/jours → chaîne cron attendue (dont plusieurs jours).
- `injecter_bloc` / `retirer_bloc` : insertion quand absent, **remplacement** quand déjà présent
  (pas de doublon), **préservation** des autres lignes, retrait propre.
- `generer_script` : contient bien le contrôle de montage, le `trap` de sortie de maintenance,
  l'archive Nextcloud et/ou `pg_dumpall` selon les cases, la rétention, l'écriture de statut ;
  **ne contient aucune** commande interdite (`rm -r`, `prune`) ; respecte `auto_backup_nextcloud`
  / `auto_backup_postgres` (générer avec chaque combinaison).
- `parser_statut` : JSON valide / vide / illisible → valeurs par défaut sûres.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel : régler jours/heure/rétention, « Installer » → la confirmation montre le
  script **et** la ligne cron ; le bandeau passe à « activées » avec l'horaire ; « Lancer
  maintenant » déroule un run en direct (Stop interruptible) ; « Voir le journal » affiche le log ;
  « Désactiver » retire le bloc **sans** toucher aux autres lignes cron.
- Commit « Brique 15 : sauvegardes automatiques (cron + script serveur) ».

## Hors périmètre

- **Dumps Postgres protégés par mot de passe** en auto (nécessitent un secret côté serveur) :
  v1 = comptes sans mot de passe uniquement.
- Variante **systemd-timer** (v1 = cron), notifications e-mail en cas d'échec, plusieurs
  planifications distinctes (v1 = un seul bloc géré).
- Automatisation du **disque froid hors-site** (brique 10 reste ponctuelle/manuelle par nature).
- Purge/rotation avancée (GFS…) : v1 = « garder les N plus récents » comme la brique 04.
```
