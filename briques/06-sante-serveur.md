# Brique 06 — Santé du serveur

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> S'appuie uniquement sur le socle (00). Objectif : voir l'état de la machine sans SSH,
> et faire le ménage Docker en sécurité.

## À livrer

**`modules/sante.py`** — `get_page()` → PageDef("sante", "Santé serveur", 60, …)
et parsing pur dans le même fichier (fonctions sans Qt).

1. **Cartes d'état** (rafraîchies à l'ouverture + bouton reload) :
   - **Système** : `uptime` (uptime + charge), `free -m` → RAM utilisée/totale avec barre de
     progression colorée (vert < 70 %, warning < 90 %, danger au-delà).
   - **Disques** : `df -h -x tmpfs -x devtmpfs -x overlay --output=target,size,used,avail,pcent`
     → tableau avec barre par point de montage. Si un disque > 85 % :
     `services.set_status_chip("disque", "Disque <mount> à N %", "warning"|"danger")`.
   - **Espace Docker** : `docker system df` → tableau Type / Total / Actifs / Taille /
     Récupérable (parsing colonnes du format texte standard).
   - **Sauvegardes** : `du -sh <backup_dir>` (taille totale occupée).
2. **Ménage ciblé** — trois boutons, chacun montre D'ABORD ce qui sera supprimé puis confirme :
   - Conteneurs arrêtés : lister via `docker ps -a --filter status=exited --format '{{.Names}} ({{.Image}})'`
     → confirmation listant les noms → `docker container prune -f`.
   - Images orphelines : `docker image ls -f dangling=true --format '{{.ID}} {{.Size}}'`
     → confirmation → `docker image prune -f`.
   - Cache de build : `docker builder prune -f` (confirmation avec la taille récupérable
     issue de `docker system df`).
   Si la liste est vide → bouton désactivé avec tooltip « rien à nettoyer ».
   Rappel : `docker system prune` et `docker volume prune` sont INTERDITS dans l'appli.
3. Parsing à contrat (testable) :
   ```python
   def parse_free(output) -> tuple[int, int]          # (utilisé_mo, total_mo), ligne "Mem:"
   def parse_df(output) -> list[DfLine]               # target,size,used,avail,pct:int
   def parse_docker_df(output) -> list[DockerDfLine]  # type,total,active,size,reclaimable
   def parse_uptime(output) -> str                    # texte affichable tel quel, nettoyé
   ```

## Fixtures à ajouter

`uptime.txt`, `free.txt`, `df.txt` (inclure un disque à 88 % pour tester le chip),
`docker_system_df.txt`, `du_backups.txt`, `ps_exited.txt` (1 conteneur),
`image_dangling.txt`, regex des trois prunes → sorties réalistes exit 0.

## Tests

`tests/test_sante.py` : les quatre parseurs sur les fixtures (valeurs exactes), df à 88 % →
niveau warning, sorties vides → listes vides sans lever.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel : les cartes affichent les valeurs des fixtures, le chip disque apparaît sur
  l'accueil, « Conteneurs arrêtés » liste le conteneur avant de confirmer, le journal trace les
  prunes.
- Commit « Brique 06 : santé serveur ».

## Hors périmètre

Températures, historiques/graphiques, alertes par notification, actions sur les volumes.
L'état S.M.A.R.T. des disques n'est plus hors périmètre : la brique 79 (17/11/2026) ajoute à
cette page la carte « Disques (état physique) ».
