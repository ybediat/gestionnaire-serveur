# Brique 41 — Santé des conteneurs Docker (état applicatif)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Prolonge le Tableau de bord (01) et la page Santé (06). **Ne crée pas de page** : elle
> enrichit deux pages existantes et `core/docker_api.py`.
>
> Le trou qu'elle comble : aujourd'hui un conteneur est « vert » dès qu'il *tourne*. Un
> conteneur qui répond des erreurs mais dont le process vit, qui redémarre en boucle, ou qui
> vient d'être tué faute de mémoire, passe pour sain. Cette brique fait remonter l'état
> **applicatif** — pas seulement « le process existe ».
>
> **Frontière avec la brique 32 (Audit).** La 32 juge la *configuration* : le conteneur a-t-il
> une politique de redémarrage déclarée, une rotation des logs configurée, un port orphelin.
> La 41 juge l'*état courant* : est-il en mauvaise santé, en train de boucler, tué à l'instant,
> et quelle taille font ses logs **maintenant**. Deux angles, aucun recouvrement de code : la 41
> ne lit aucune politique, la 32 ne lit aucun `RestartCount`.

## À livrer

### 1. Santé HEALTHCHECK sur le Tableau de bord (le cœur, quasi gratuit)

`docker ps` renvoie déjà la santé dans le champ `Status` (« Up 3 days (healthy) »,
« (unhealthy) », « (health: starting) »). On l'exploite **sans commande nouvelle** :

- `core/docker_api.py` : ajouter le champ `health: str` à `ContainerInfo`
  (`"healthy"` / `"unhealthy"` / `"starting"` / `""` si le conteneur n'a pas de HEALTHCHECK),
  rempli par une fonction pure `extract_health(status_text) -> str` appelée dans
  `parse_docker_ps`.
- `modules/dashboard.py` : `_state_color` tient compte de la santé — un conteneur `running`
  mais `unhealthy` prend la couleur `danger`, `starting` la couleur `warning`, `healthy` ou
  sans HEALTHCHECK gardent le vert `success`. Le tooltip de la pastille mentionne l'état de
  santé. Le récapitulatif du haut compte les conteneurs en mauvaise santé le cas échéant.

### 2. Carte « État des conteneurs » sur la page Santé (le snapshot au chargement)

Nouvelle carte dans `modules/sante.py`, rafraîchie **à l'ouverture** (pas dans une boucle de
10 s, contrairement au Tableau de bord : l'inspection est plus lourde). Elle réunit trois
signaux que `docker ps` ne donne pas :

- **Le démon Docker lui-même** : `systemctl is-active docker` (aucun sudo requis). Si la
  réponse n'est pas `active`, la carte l'affiche en `danger` et le dit d'entrée — sans ça,
  un `dockerd` mort ne se traduit aujourd'hui que par des « impossible de lister » épars.
- **Les conteneurs en difficulté** via une inspection groupée :
  ```
  ids=$(docker ps -aq --no-trunc); [ -n "$ids" ] && docker inspect \
    --format '{{.Name}}|{{.RestartCount}}|{{.State.ExitCode}}|{{.State.OOMKilled}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}-{{end}}|{{.State.Status}}' $ids
  ```
  (Une seule commande, une ligne par conteneur, séparateur `|` ; groupe `docker` suffit, pas
  de sudo. La garde `[ -n "$ids" ]` évite l'erreur de `docker inspect` sans argument.)
  On en tire, pour chaque conteneur : **tué faute de mémoire** (`OOMKilled=true`),
  **crash** (arrêté avec `ExitCode` ≠ 0, distinct d'un `Exited (0)` propre), **en boucle**
  (`State.Status == "restarting"`), **en mauvaise santé** (`Health == unhealthy`). Le
  `RestartCount` est affiché à titre informatif à côté du conteneur concerné.
  *Évolution du 24/11/2026 (arrêt voulu ≠ panne) :* l'inspection lit aussi
  `{{.HostConfig.RestartPolicy.Name}}` (avant le JSON) et `State.FinishedAt` / `State.Error`.
  « En mauvaise santé » ne compte que si le conteneur tourne (Docker met lui-même
  `unhealthy` à l'arrêt). Un arrêt est **voulu** (cité à part, sans alerte, avec sa date
  JJ/MM/AAAA) si le conteneur est `exited`, sans OOM ni `State.Error`, et soit son code
  vaut 0/130/143, soit sa politique est `always`/`unless-stopped`. Le code 137 seul ne
  prouve rien (`kill -9`, mémoire du système). Un `State.Error` rempli (démarrage raté)
  n'est jamais un arrêt voulu ; un `created` avec erreur donne « n'a pas pu démarrer ».
  *Nuance à respecter dans le code et la spec :* `RestartCount` est **cumulatif depuis la
  création** — un compteur élevé ne prouve pas un bouclage *actuel*. Le signal « boucle
  maintenant » est `Status == "restarting"` ; le `RestartCount` n'est qu'un contexte affiché,
  jamais à lui seul un motif d'alerte.
- **Les logs de conteneurs les plus gros** (partie **sudo**, cf. ci-dessous) : le pilote
  `json-file` sans rotation est le remplisseur de disque silencieux classique, invisible pour
  `docker system df`. Lister les plus volumineux :
  ```
  sudo sh -c 'du -ab /var/lib/docker/containers/*/*-json.log 2>/dev/null | sort -rn | head -n 5'
  ```
  Le chemin `/var/lib/docker/containers/<id>/<id>-json.log` porte l'ID du conteneur : on
  résout l'ID → nom côté client à partir de l'inspection déjà obtenue. Ce dossier appartient à
  root, donc **sudo obligatoire** : suivre exactement le motif fail2ban de la page Santé —
  `sudo_si_disponible` sur un rafraîchissement automatique (la ligne dit « indisponible » tant
  que le mot de passe n'a pas été donné), `preparer_sudo` uniquement sur un clic « Rafraîchir »
  (`interactif=True`). Jamais d'invite modale surgissant seule (règle `--fake --smoke`).

### 3. Chip d'accueil + historique

- Chip via `services.set_status_chip("conteneurs", …)` : « Conteneurs OK » (`ok`) ou
  « N conteneur(s) en difficulté » (`warning` / `danger` selon le pire cas).
- Historique (brique 24) : tracer **au franchissement** (motif `franchissement`, jamais à
  chaque rafraîchissement) le passage d'un conteneur en `unhealthy` ou son `OOMKilled`, via
  `services.evenement("sante", …, "probleme", …)` — libellé rédigé, **jamais** de sortie brute.
  Accès défensif `getattr(self._services, "evenement", None)` comme partout.

### 4. Parsing à contrat (pur, sans Qt, testable)

Dans `core/docker_api.py` :
```python
def extract_health(status_text: str) -> str
    # "Up 3 days (healthy)" -> "healthy" ; "(health: starting)" -> "starting" ; sinon ""

@dataclass
class ContainerState:
    name: str
    restart_count: int
    exit_code: int
    oom_killed: bool
    health: str        # "healthy"/"unhealthy"/"starting"/"" (pas de HEALTHCHECK)
    status: str        # "running"/"exited"/"restarting"…

def parse_docker_inspect(output: str) -> list[ContainerState]
    # une ligne "name|restart|exit|oom|health|status" -> un ContainerState ;
    # lignes vides/illisibles ignorées sans lever

def containers_en_difficulte(states: list[ContainerState]) -> list[tuple[ContainerState, str]]
    # rend (état, motif) pour chaque conteneur à problème ; motif FR court :
    # "tué (mémoire saturée)", "arrêté sur erreur (code N)", "redémarre en boucle",
    # "en mauvaise santé", "n'a pas pu démarrer". Un conteneur sain ou arrêté
    # volontairement (voir arret_demande) n'apparaît pas.
```
Dans `modules/sante.py` (parsing propre à la carte) :
```python
def parse_daemon_actif(output: str) -> bool          # "active" -> True, tout le reste False
def parse_log_sizes(output: str) -> list[tuple[str, int]]
    # ("<id-conteneur>", octets) à partir du chemin ; trié décroissant conservé
```

## Contrats à respecter (CLAUDE.md)

- Réseau **jamais bloquant** : tout via `ssh.run_async`.
- La partie logs (sudo) suit le motif fail2ban : `sudo_si_disponible` en auto, `preparer_sudo`
  sur clic ; secret sur stdin ; jamais d'invite non sollicitée.
- **Aucune action destructrice ici** : la brique est en **lecture seule**. Pas de bouton qui
  redémarre/tue/purge — on *observe*. Les gestes existent déjà (Tableau de bord pour
  redémarrer, Santé pour le ménage). Si on renvoie l'utilisateur vers un geste, c'est par un
  simple lien de page.
- Styles GUSH, couleurs via `COLORS`, dates JJ/MM/AAAA.
- Historique : libellés rédigés, jamais de commande ni de sortie brute persistée.

## Points d'intégration (fichiers touchés)

- `core/docker_api.py` : champ `health` sur `ContainerInfo`, `extract_health`,
  `ContainerState`, `parse_docker_inspect`, `containers_en_difficulte`.
- `modules/dashboard.py` : `_state_color` + tooltip + récap tiennent compte de `health`.
- `modules/sante.py` : nouvelle carte « État des conteneurs » (démon, difficultés, gros logs),
  chip et historique.
- `fixtures/` + table de `FakeSshService` : voir ci-dessous.

## Fixtures à ajouter

- `docker_ps.txt` (existant) enrichi : un conteneur `(healthy)`, un `(unhealthy)`, un
  `(health: starting)`, un sans HEALTHCHECK — pour que la pastille se teste à l'œil et surtout
  en `pytest`.
- `docker_inspect.txt` : un conteneur sain, un `OOMKilled=true` (`ExitCode` 137), un arrêté
  `ExitCode` 1, un `restarting` à `RestartCount` élevé, un `unhealthy`.
- `systemctl_is_active_docker.txt` : `active`.
- `du_container_logs.txt` : quelques logs volumineux (un très gros, deux moyens).
- Entrées regex → fichier (exit 0) dans `FakeSshService` pour `docker inspect …`,
  `systemctl is-active docker`, et le `du` des logs (variante sudo incluse).

## Tests (`tests/test_docker_health.py` + ajouts à `tests/test_sante.py`)

- `extract_health` sur les quatre formes de `Status` (valeurs exactes, dont `""`).
- `parse_docker_inspect` sur `docker_inspect.txt` : valeurs exactes, booléens, entiers ;
  lignes vides/corrompues → ignorées sans lever.
- `containers_en_difficulte` : sélectionne exactement OOM + exit≠0 + restarting + unhealthy,
  ignore le conteneur sain, motifs FR attendus.
- `parse_daemon_actif` : `active` → True, `inactive`/`failed`/vide → False.
- `parse_log_sizes` : extraction id + octets, tri décroissant conservé.
- Nuance `RestartCount` cumulatif : un conteneur `running` à `RestartCount` élevé mais
  `Status != restarting` **n'est pas** classé « en boucle ».

## Critères d'acceptation

- `pytest` vert (code de sortie 0) **et** `python main.py --fake --smoke` → code 0.
- `--fake` manuel : sur le Tableau de bord, la pastille du conteneur `unhealthy` est rouge et
  son tooltip le dit ; sur la page Santé, la carte « État des conteneurs » liste le conteneur
  tué (mémoire), celui en boucle et l'unhealthy avec leur motif, indique le démon `active`, et
  affiche les gros logs après saisie du mot de passe sudo (« indisponible » avant). Le chip
  d'accueil « conteneurs » reflète le pire cas ; le journal trace les commandes.
- Commit « Brique 41 : santé des conteneurs Docker ».

## Hors périmètre

- **Toute la configuration** (politique de redémarrage déclarée, rotation des logs configurée,
  ports orphelins) : c'est la **brique 32 (Audit)**, on ne la refait pas.
- Aucune remédiation automatique, aucun geste destructeur (pas de purge de logs, pas de kill).
- Pas d'historique de métriques ni de graphiques dans le temps.
- Swap, inodes (`df -i`) et charge normalisée au nombre de cœurs : signaux **système**, pas
  Docker — hors de cette brique (candidats à un petit ajout séparé à la carte Système de la 06).
