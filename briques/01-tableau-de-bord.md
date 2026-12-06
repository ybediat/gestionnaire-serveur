# Brique 01 — Tableau de bord des conteneurs

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Le socle (brique 00) fournit `SshService`, le mode `--fake`, le registre de pages et les
> helpers UI. Cette brique crée la page principale : vue et pilotage des conteneurs.

## Objectif

Voir d'un coup d'œil tous les conteneurs groupés par stack (comme Dockge), avec état,
CPU/RAM, et les actions démarrer / arrêter / redémarrer.

## À livrer

1. **`core/docker_api.py`** — parsing pur (testable sans Qt). Contrats FERMES, les briques
   02 et 05 les réutilisent :
   ```python
   @dataclass
   class ContainerInfo:
       name: str; image: str; state: str        # "running", "exited", "restarting"…
       status_text: str                          # ex. "Up 3 days"
       ports: str; running: bool
       stack: str                                # label com.docker.compose.project, "" sinon
       service: str                              # label com.docker.compose.service
       compose_file: str; compose_dir: str       # labels …project.config_files / working_dir

   def parse_docker_ps(output: str) -> list[ContainerInfo]
       # entrée : sortie de `docker ps -a --no-trunc --format '{{json .}}'` (1 JSON/ligne)
       # le champ Labels est une chaîne "k=v,k=v…" à découper

   @dataclass
   class ContainerStats: name: str; cpu_pct: float; mem_used: str; mem_pct: float

   def parse_docker_stats(output: str) -> dict[str, ContainerStats]
       # entrée : `docker stats --no-stream --format '{{json .}}'`
   ```
2. **`modules/dashboard.py`** — `get_page()` → PageDef("dashboard", "Tableau de bord", 10, …).
   - `QTreeWidget` stylé (`get_table_style`) : une ligne d'en-tête par stack (nom + n conteneurs,
     repliable), puis une ligne par conteneur : pastille d'état colorée (● vert `success` si
     running, gris si exited, orange si restarting), nom, service, image, CPU %, RAM, ports,
     uptime. Conteneurs sans stack regroupés sous « (hors stack) ».
   - **Actions** sur le conteneur sélectionné (boutons + menu contextuel, voir
     `custom_widgets.create_context_menu`) :
     - Démarrer → `docker start <nom>` (confirm simple)
     - Arrêter → `docker stop <nom>` (confirm **danger**)
     - Redémarrer → `docker restart <nom>` (confirm danger)
     - « Voir les logs » → `services.open_page("logs", container=<nom>)` ; bouton visible
       seulement si `services.page_exists("logs")`.
     Après chaque action réussie : rafraîchir. Échec → `show_error` avec stderr.
   - **Rafraîchissement** : bouton manuel (style `reload`) + auto toutes les
     `config.refresh_seconds` s, suspendu quand la page n'est pas visible ou la fenêtre
     inactive. `ps` et `stats` lancés en `run_async` séparés (stats est lent : l'UI affiche
     d'abord les états, les stats arrivent ensuite).
   - Bandeau récapitulatif en haut : « X conteneurs · Y actifs · Z arrêtés ».

## Fixtures à ajouter (mode `--fake`)

- `docker_ps.txt` : ~8 conteneurs réalistes reproduisant le serveur : stacks `dockge`, `npm`,
  `nextcloud` (app), `postgres`, `glance`, `listmonk` — labels compose complets
  (project/service/config_files sous `/opt/stacks/<stack>/compose.yaml`) + 1 conteneur exited.
- `docker_stats.txt` : stats correspondantes.
- Regex actions : `docker (start|stop|restart) \S+` → sortie vide, exit 0.

## Tests

`tests/test_docker_api.py` : nombre de conteneurs parsés, groupes par stack corrects,
labels compose extraits, ports, parsing stats (CPU float, mem %), sortie vide → liste vide,
ligne JSON corrompue → ignorée sans lever.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel : la page affiche les stacks du fixture, la sélection + « Redémarrer » ouvre
  une confirmation montrant `docker restart <nom>`, l'action est tracée au journal, le
  rafraîchissement manuel fonctionne.
- Commit « Brique 01 : tableau de bord ».

## Hors périmètre

Logs (02), mises à jour et détection de MAJ (05), suppression de conteneurs (interdite),
`docker exec` libre.
