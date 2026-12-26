# Brique 04 — Sauvegardes

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> S'appuie sur le socle (00) et, si présent, sur `modules/nextcloud.build_occ_cmd` (03).
> Besoin utilisateur : sauvegardes manuelles de Postgres et Nextcloud, avec la date de la
> dernière sauvegarde bien visible pour se rappeler d'en refaire une.

## Principe

Les sauvegardes sont **écrites sur le serveur** (redirection shell côté serveur — rien ne
transite par le PC), dans `<backup_dir>/postgres/` et `<backup_dir>/nextcloud/`. L'historique
n'est PAS stocké côté appli : c'est le listing du dossier serveur qui fait foi (dates = mtime),
ainsi l'état est identique depuis le PC maison et celui du bureau.

## À livrer

**`modules/backups.py`** — `get_page()` → PageDef("backups", "Sauvegardes", 40, …).

1. **Historique** : `mkdir -p` des deux sous-dossiers, puis
   `find <backup_dir> -maxdepth 2 -type f -printf '%T@|%s|%p\n' | sort -rn`
   → tableau (catégorie déduite du sous-dossier, nom de fichier, date JJ/MM/AAAA HH:MM,
   taille lisible). Rafraîchi à l'ouverture et après chaque opération.
2. **Ancienneté / rappels** : les catégories sont `postgres` et `nextcloud` (toujours
   affichées, même vides) plus tout autre sous-dossier trouvé dans `backup_dir` — p. ex. les
   sauvegardes déclarées par la brique 07 « Mes services », qui s'intègrent ici sans
   modification. Pour chaque catégorie, calculer l'âge de la sauvegarde la plus récente.
   Affichage en tête de page (« Postgres : il y a 3 j · Nextcloud : jamais ») avec couleur :
   `success` si à jour, `warning` si en retard, `danger` si aucune (règle du
   21/12/2026, `core/fraicheur_sauvegarde.py` : sauvegarde locale OU coffre hors site ;
   seuil = jours programmés + 1 si automatique, `backup_warn_days` sinon). Pousser aussi
   sur l'accueil : `services.set_status_chip("backups", texte, niveau)` (chip au niveau du
   pire de toutes). Mise à jour à chaque listing.
3. **Sauvegarde Postgres** :
   - « Lister les bases » →
     `docker exec <pg> sh -lc 'psql -U "${POSTGRES_USER:-postgres}" -Atc "SELECT datname FROM pg_database WHERE NOT datistemplate;"'`
     → cases à cocher par base.
   - « Sauvegarder la sélection » : pour chaque base cochée (séquentiel) :
     `docker exec <pg> sh -lc 'pg_dump -U "${POSTGRES_USER:-postgres}" -Fc <base>' > <backup_dir>/postgres/<base>_<AAAAMMJJ-HHMMSS>.dump`
   - « Tout sauvegarder (pg_dumpall) » :
     `docker exec <pg> sh -lc 'pg_dumpall -U "${POSTGRES_USER:-postgres}"' | gzip > <backup_dir>/postgres/all_<ts>.sql.gz`
   - Pendant un dump : progression = taille du fichier pollée toutes les 2 s
     (`stat -c %s <fichier>` en `run_async`), affichée dans une `StreamConsole` (« … 84 Mo »).
   - Fin : vérifier exit 0 ET taille > 0, sinon `show_error` + proposer la suppression du
     fichier raté. Récap `ls -lh` dans la console.
4. **Sauvegarde Nextcloud** :
   - Champ « chemins à archiver » (défaut `config data`, relatifs à `/var/www/html`) mémorisé
     dans config (`nextcloud_backup_paths`, ajouter aux défauts).
   - Case « passer en maintenance pendant l'archive » (défaut cochée) — utilise
     `build_occ_cmd` importé de `modules.nextcloud` ; si ce module n'existe pas encore
     (ImportError), masquer la case. Le `--off` final est TOUJOURS tenté, même si le tar échoue.
   - Archive : `docker exec <nc> tar cf - -C /var/www/html <chemins> | gzip > <backup_dir>/nextcloud/nextcloud_<ts>.tar.gz`
   - Si `config.nextcloud_db` non vide : enchaîner un dump de cette base (même mécanique que 3).
   - Confirmation initiale : avertir que l'archive du dossier `data` peut être volumineuse et
     longue, et couper Nextcloud pendant la durée si maintenance cochée.
5. **Téléchargement vers le PC** : bouton sur le fichier sélectionné → `QFileDialog` puis
   `ssh.sftp_get` avec dialogue de progression annulable.
6. **Suppression** (seuls `rm` autorisés de l'appli — chemin vérifié sous `backup_dir` avant
   exécution) :
   - Fichier sélectionné → confirm danger montrant `rm <chemin exact>`.
   - « Faire le ménage (garder les N plus récents) » par catégorie (N = spin, défaut 5) →
     la confirmation LISTE les fichiers qui seront supprimés, puis un `rm` par fichier.

## Fixtures à ajouter

`find_backups.txt` (2 dumps postgres récents + 1 vieux, 1 archive nextcloud vieille de 10 j —
pour voir le chip warning), `psql_datnames.txt` (nextcloud, listmonk, glance), regex pour :
mkdir -p (exit 0), pg_dump/pg_dumpall/tar (exit 0), `stat -c %s` (taille fixe), `ls -lh`,
`rm <chemin>` (exit 0).

## Tests

`tests/test_backups.py` : parsing du listing `find` (tri, catégories, tailles), génération des
noms de fichiers, construction des commandes (quoting), calcul d'ancienneté → niveau de chip,
logique de rétention (garder N → bonne liste à supprimer), refus d'un `rm` hors `backup_dir`.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel : historique affiché avec chips d'ancienneté cohérents (warning attendu),
  dump d'une base déroule progression + récap, le ménage liste les bons fichiers avant de
  supprimer, l'accueil montre le chip sauvegardes.
- Commit « Brique 04 : sauvegardes ».

## Hors périmètre

Restauration (v1 : ajouter simplement un panneau repliable « Comment restaurer » avec les
commandes à taper manuellement), planification automatique, envoi vers un stockage externe.
