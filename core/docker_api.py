"""core/docker_api.py — parsing pur des sorties Docker (sans Qt, testable).

Contrats FERMES : les briques 02 (logs) et 05 (mises à jour) réutilisent
`ContainerInfo` et `parse_docker_ps`. Ne rien casser ici sans coordination.

Entrées attendues :
  * `docker ps -a --no-trunc --format '{{json .}}'`  → une ligne JSON/conteneur
  * `docker stats --no-stream --format '{{json .}}'` → une ligne JSON/conteneur

Robustesse : une ligne JSON corrompue est ignorée sans lever d'exception ;
une sortie vide donne une liste (resp. un dict) vide.
"""
from __future__ import annotations

import json
import posixpath
import shlex
from dataclasses import dataclass
from datetime import datetime, timezone

import re

# Labels compose standard émis par `docker compose` / Dockge.
_LABEL_PROJECT = "com.docker.compose.project"
_LABEL_SERVICE = "com.docker.compose.service"
_LABEL_CONFIG_FILES = "com.docker.compose.project.config_files"
_LABEL_WORKING_DIR = "com.docker.compose.project.working_dir"


def extract_web_ports(ports_str: str) -> list[tuple[int, int]]:
    """Extrait la liste des paires (port_hote, port_conteneur) depuis la chaîne Ports d'un conteneur.

    Gère les mappings simples et les **plages** : Docker regroupe les ports
    consécutifs, p. ex. "0.0.0.0:80-81->80-81/tcp" → [(80, 80), (81, 81)].

    Exemples :
      "0.0.0.0:8080->80/tcp, :::8080->80/tcp"        -> [(8080, 80)]
      "0.0.0.0:80-81->80-81/tcp, [::]:80-81->80-81/tcp,
       0.0.0.0:443->443/tcp"                          -> [(80, 80), (81, 81), (443, 443)]
    """
    pairs: list[tuple[int, int]] = []
    if not ports_str:
        return pairs

    # Hôte (IPv4 / IPv6) : port ou plage → port ou plage. Ex. 80-81->80-81
    pattern = re.compile(
        r"(?:\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}|\[?::\]?):(\d+)(?:-(\d+))?->(\d+)(?:-(\d+))?"
    )
    seen = set()
    for match in pattern.finditer(ports_str):
        host_start = int(match.group(1))
        host_end = int(match.group(2)) if match.group(2) else host_start
        cont_start = int(match.group(3))
        cont_end = int(match.group(4)) if match.group(4) else cont_start

        host_ports = range(host_start, host_end + 1)
        cont_ports = range(cont_start, cont_end + 1)
        for offset, host_port in enumerate(host_ports):
            # Apparie terme à terme ; si les tailles diffèrent, on borne au conteneur.
            if offset < len(cont_ports):
                container_port = cont_start + offset
            else:
                container_port = cont_end
            pair = (host_port, container_port)
            if pair not in seen:
                seen.add(pair)
                pairs.append(pair)
    return pairs



# ============================================================================
#                              CONTENEURS (ps)
# ============================================================================
@dataclass
class ContainerInfo:
    """Un conteneur tel que renvoyé par `docker ps -a`."""

    name: str
    image: str
    state: str            # "running", "exited", "restarting"…
    status_text: str      # ex. "Up 3 days"
    ports: str
    mounts: str
    running: bool
    stack: str            # label com.docker.compose.project ("" si hors stack)
    service: str          # label com.docker.compose.service
    compose_file: str     # label …project.config_files
    compose_dir: str      # label …project.working_dir
    health: str = ""      # HEALTHCHECK : "healthy"/"unhealthy"/"starting"/"" (aucun)
    networks: str = ""    # réseaux Docker, séparés par des virgules (« proxy,npm_default »)
    created_at: str = ""  # « 2026-07-01 09:12:03 +0200 CEST » (champ CreatedAt brut)


# Formes du champ Status renvoyées par Docker quand le conteneur a un HEALTHCHECK :
# « Up 3 days (healthy) », « Up 2 hours (unhealthy) », « Up 5 seconds (health: starting) ».
_RE_HEALTH = re.compile(r"\((healthy|unhealthy|health: starting)\)")


def extract_health(status_text: str) -> str:
    """État de santé HEALTHCHECK lu dans le champ Status de `docker ps`.

    « (healthy) » → "healthy" ; « (unhealthy) » → "unhealthy" ;
    « (health: starting) » → "starting" ; aucun HEALTHCHECK → "" (chaîne vide).

    C'est GRATUIT : l'info est déjà dans la sortie `docker ps`, aucune commande
    supplémentaire. Un conteneur peut être `running` ET `unhealthy` — c'est
    justement le cas que la pastille verte cachait jusqu'ici.
    """
    match = _RE_HEALTH.search(status_text or "")
    if not match:
        return ""
    valeur = match.group(1)
    return "starting" if valeur == "health: starting" else valeur


def parse_labels(raw: str) -> dict[str, str]:
    """Découpe la chaîne "k=v,k=v…" du champ Labels en dictionnaire.

    Les clés/valeurs vides sont ignorées. Le cas particulier
    `com.docker.compose.project.config_files` est réassemblé : sa valeur est
    elle-même une liste séparée par des virgules dans la chaîne aplatie rendue
    par `docker ps`.
    """
    labels: dict[str, str] = {}
    if not raw:
        return labels
    derniere_cle = ""
    for chunk in raw.split(","):
        if "=" not in chunk:
            # Le label Compose `project.config_files` contient lui-même une
            # liste séparée par des virgules. `docker ps` l'aplatit dans la
            # chaîne Labels : rattacher ces segments au label précédent.
            if derniere_cle == _LABEL_CONFIG_FILES and chunk.strip():
                labels[derniere_cle] += "," + chunk.strip()
            continue
        key, value = chunk.split("=", 1)
        key = key.strip()
        if key:
            labels[key] = value.strip()
            derniere_cle = key
    return labels


def parse_docker_ps(output: str) -> list[ContainerInfo]:
    """Parse la sortie `docker ps -a --no-trunc --format '{{json .}}'`.

    Une ligne = un objet JSON. Les lignes vides ou illisibles sont ignorées.
    """
    containers: list[ContainerInfo] = []
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue  # ligne corrompue → ignorée sans lever
        if not isinstance(data, dict):
            continue

        labels = parse_labels(str(data.get("Labels", "")))
        state = str(data.get("State", "")).strip()
        status_text = str(data.get("Status", "")).strip()
        containers.append(
            ContainerInfo(
                name=str(data.get("Names", "")).strip(),
                image=str(data.get("Image", "")).strip(),
                state=state,
                status_text=status_text,
                ports=str(data.get("Ports", "")).strip(),
                mounts=str(data.get("Mounts", "")).strip(),
                running=state == "running",
                stack=labels.get(_LABEL_PROJECT, ""),
                service=labels.get(_LABEL_SERVICE, ""),
                compose_file=labels.get(_LABEL_CONFIG_FILES, ""),
                compose_dir=labels.get(_LABEL_WORKING_DIR, ""),
                health=extract_health(status_text),
                networks=str(data.get("Networks", "")).strip(),
                created_at=str(data.get("CreatedAt", "")).strip(),
            )
        )
    return containers


def group_by_stack(containers: list[ContainerInfo]) -> dict[str, list[ContainerInfo]]:
    """Regroupe les conteneurs par stack, conteneurs sans stack sous "".

    L'ordre d'apparition des stacks (et des conteneurs dans chaque stack) est
    conservé — utile pour un affichage stable.
    """
    groups: dict[str, list[ContainerInfo]] = {}
    for container in containers:
        groups.setdefault(container.stack, []).append(container)
    return groups


# ============================================================================
#                               STATS (stats)
# ============================================================================
@dataclass
class ContainerStats:
    """Statistiques instantanées d'un conteneur (`docker stats --no-stream`)."""

    name: str
    cpu_pct: float
    mem_used: str
    mem_pct: float
    # Compteurs CUMULÉS depuis le démarrage du conteneur (octets) : un débit
    # se calcule entre deux lectures (voir core/stats_application.py).
    mem_octets: int = 0
    net_recu: int = 0
    net_envoye: int = 0
    disque_lu: int = 0
    disque_ecrit: int = 0


def _parse_pct(raw) -> float:
    """"12.34%" → 12.34 ; "--" ou valeur illisible → 0.0."""
    try:
        return float(str(raw).replace("%", "").strip())
    except (ValueError, AttributeError):
        return 0.0


# Unités de `docker stats` : décimales (kB, MB, GB) pour NetIO/BlockIO,
# binaires (KiB, MiB, GiB) pour MemUsage. Clés en minuscules (lecture normalisée).
_UNITES_DOCKER = {
    "b": 1, "kb": 1000, "mb": 1000 ** 2, "gb": 1000 ** 3, "tb": 1000 ** 4,
    "kib": 1024, "mib": 1024 ** 2, "gib": 1024 ** 3, "tib": 1024 ** 4,
}
_RE_OCTETS_DOCKER = re.compile(r"^\s*([0-9]+(?:[.,][0-9]+)?)\s*([a-zA-Z]*)\s*$")


def octets_docker(texte) -> int:
    """« 1.02MB », « 880kB », « 48.2MiB », « 0B » → octets. Illisible → 0."""
    brut = str(texte or "").replace("\u00a0", " ").strip()
    correspondance = _RE_OCTETS_DOCKER.match(brut)
    if correspondance is None:
        return 0
    unite = correspondance.group(2).lower() or "b"
    if unite not in _UNITES_DOCKER:
        return 0
    return int(float(correspondance.group(1).replace(",", ".")) * _UNITES_DOCKER[unite])


def paire_octets_docker(texte) -> tuple[int, int]:
    """« 1.02MB / 880kB » → (1020000, 880000). Champ absent ou « -- » → (0, 0)."""
    morceaux = str(texte or "").split("/", 1)
    if len(morceaux) != 2:
        return 0, 0
    return octets_docker(morceaux[0]), octets_docker(morceaux[1])


def parse_docker_stats(output: str) -> dict[str, ContainerStats]:
    """Parse `docker stats --no-stream --format '{{json .}}'` → {nom: stats}.

    Lignes vides/corrompues ignorées. `MemUsage` ("45.5MiB / 1.9GiB") est
    réduit à la partie utilisée avant le « / ».
    """
    stats: dict[str, ContainerStats] = {}
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue

        name = str(data.get("Name", "")).strip()
        if not name:
            continue
        mem_usage = str(data.get("MemUsage", "")).strip()
        mem_used = mem_usage.split("/", 1)[0].strip() if mem_usage else ""
        net_recu, net_envoye = paire_octets_docker(data.get("NetIO", ""))
        disque_lu, disque_ecrit = paire_octets_docker(data.get("BlockIO", ""))
        stats[name] = ContainerStats(
            name=name,
            cpu_pct=_parse_pct(data.get("CPUPerc", "")),
            mem_used=mem_used,
            mem_pct=_parse_pct(data.get("MemPerc", "")),
            mem_octets=octets_docker(mem_used),
            net_recu=net_recu,
            net_envoye=net_envoye,
            disque_lu=disque_lu,
            disque_ecrit=disque_ecrit,
        )
    return stats


# ============================================================================
#                     ÉTAT APPLICATIF (inspect) — brique 41
# ============================================================================
# Ce que `docker ps` ne dit PAS : combien de fois un conteneur a redémarré, s'il
# a été tué faute de mémoire, avec quel code il s'est arrêté, sa santé HEALTHCHECK.
# Une seule commande `docker inspect` groupée les remonte, une ligne par
# conteneur. L'`.Id` sert à relier un fichier de log
# `/var/lib/docker/containers/<id>/<id>-json.log` à son conteneur. Format :
#     {{.Name}}|{{.RestartCount}}|{{.Id}}|{{.HostConfig.RestartPolicy.Name}}|{{json .State}}
#
# Le dernier champ est l'objet `State` COMPLET en JSON — et c'est volontaire.
# Sur certaines versions de Docker, `.State` est une map en mode strict : un
# `{{if .State.Health}}` PLANTE (« map has no entry for key Health ») dès qu'un
# conteneur n'a pas de HEALTHCHECK, et fait échouer TOUTE la commande (code 1,
# constaté le 12/08/2026 sur le serveur). `{{json .State}}` sérialise le bloc
# sans jamais accéder à une clé qui pourrait manquer : on lit ExitCode /
# OOMKilled / Status / Health.Status côté Python, où l'absence est bénigne.
# Le JSON est placé EN DERNIER : une éventuelle barre « | » dans une valeur
# (p. ex. `State.Error`) reste dans le JSON. La politique de redémarrage
# (`HostConfig.RestartPolicy.Name`) existe toujours, même vide : pas de risque
# de « map has no entry ». L'ancien format à 4 champs (sans politique) reste lu.
@dataclass
class ContainerState:
    """État détaillé d'un conteneur, issu de `docker inspect` (brique 41)."""

    name: str
    restart_count: int    # cumulatif DEPUIS LA CRÉATION — pas un bouclage actuel
    exit_code: int        # code de sortie du dernier arrêt (0 = propre)
    oom_killed: bool      # tué par le noyau faute de mémoire
    health: str           # "healthy"/"unhealthy"/"starting"/"" (pas de HEALTHCHECK)
    status: str           # "running"/"exited"/"restarting"…
    id: str = ""          # identifiant complet (relie un fichier de log au conteneur)
    restart_policy: str = ""  # "no"/"always"/"unless-stopped"/"on-failure" ("" = inconnue)
    finished_at: str = ""     # date du dernier arrêt (State.FinishedAt brut, en UTC)
    erreur: str = ""          # State.Error : message de Docker quand le démarrage a échoué


def _int(raw: str, defaut: int = 0) -> int:
    try:
        return int(str(raw).strip())
    except (ValueError, TypeError):
        return defaut


def parse_docker_inspect(output: str) -> list[ContainerState]:
    """Parse la sortie de l'inspection groupée (voir en-tête ci-dessus).

    Une ligne = « name|restart|id|<JSON de State> ». Le nom porte le « / » de
    tête que Docker met devant (`/dockge`) : on le retire. Une ligne à moins de
    quatre champs, ou dont le JSON est illisible, est ignorée sans lever. La
    santé se lit dans `State.Health.Status` quand le bloc `Health` existe, sinon
    "" (le conteneur n'a pas de HEALTHCHECK — un cas normal, pas une erreur).
    """
    etats: list[ContainerState] = []
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        champs = line.split("|", 3)  # le JSON, en dernier, peut contenir des « | »
        if len(champs) < 4:
            continue  # ligne tronquée / illisible → ignorée
        name = champs[0].strip().lstrip("/")
        if not name:
            continue
        # Format actuel : la politique de redémarrage précède le JSON. Ancien
        # format (4 champs) : le reste commence directement par « { ».
        reste = champs[3].lstrip()
        politique = ""
        if not reste.startswith("{") and "|" in reste:
            politique, reste = reste.split("|", 1)
        try:
            state = json.loads(reste)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(state, dict):
            continue
        health = ""
        bloc = state.get("Health")
        if isinstance(bloc, dict):
            health = str(bloc.get("Status", "")).strip()
        etats.append(
            ContainerState(
                name=name,
                restart_count=_int(champs[1]),
                exit_code=_int(state.get("ExitCode", 0)),
                oom_killed=bool(state.get("OOMKilled", False)),
                health="" if health == "-" else health,
                status=str(state.get("Status", "")).strip(),
                id=champs[2].strip(),
                restart_policy=_normaliser(politique),
                finished_at=str(state.get("FinishedAt", "") or "").strip(),
                erreur=str(state.get("Error", "") or "").strip(),
            )
        )
    return etats


def _normaliser(valeur: str) -> str:
    """Minuscules, sans espaces ni espaces insécables autour (lecture robuste)."""
    return str(valeur or "").replace("\u00a0", " ").strip().casefold()


# Codes de sortie laissés par un arrêt DEMANDÉ (`docker stop`, Dockge, l'appli) :
#   0   : le programme s'est arrêté proprement ;
#   143 : 128 + 15 (SIGTERM), le signal envoyé par `docker stop` ;
#   130 : 128 + 2 (SIGINT), le signal d'arrêt de certaines images (Postgres) ;
# 137 (128 + 9, SIGKILL) n'en fait PAS partie : `docker stop` l'envoie quand le
# programme traîne, mais un `kill -9` ou le système à court de mémoire donnent
# le même code, sans que Docker le signale toujours (OOMKilled reste faux quand
# c'est le noyau, et non la limite du conteneur, qui tue). Seul, il ne prouve
# donc rien ; il n'est jugé voulu qu'avec une politique de relance (ci-dessous).
_CODES_ARRET_DEMANDE = {0, 130, 143}

# Politiques avec lesquelles Docker relance TOUJOURS un conteneur qui s'arrête
# seul : s'il est arrêté quand même, c'est qu'on l'a arrêté à la main.
_POLITIQUES_RELANCE = {"always", "unless-stopped"}


def arret_demande(etat: ContainerState) -> bool:
    """Le conteneur est-il arrêté VOLONTAIREMENT (appli, console ou Dockge) ?

    Docker ne garde pas « qui » a arrêté un conteneur ; on le déduit de deux
    indices qu'il fournit :
      • le code de sortie typique d'un `docker stop` (voir _CODES_ARRET_DEMANDE) ;
      • une politique `always`/`unless-stopped` : Docker aurait relancé le
        conteneur s'il s'était arrêté tout seul, il ne le laisse à l'arrêt que
        sur un arrêt manuel.
    Ne sont JAMAIS des arrêts voulus :
      • un conteneur tué faute de mémoire ;
      • un démarrage raté (`State.Error` rempli : disque de données pas encore
        monté au démarrage du serveur, port déjà pris…). Docker ne relance pas
        un conteneur qui n'a pas pu démarrer, même en `unless-stopped` : sans ce
        garde-fou, la politique le ferait passer pour un arrêt manuel ;
      • un conteneur `created`, jamais démarré : il n'a pas été « arrêté ».
    """
    if _normaliser(etat.status) != "exited" or etat.oom_killed or etat.erreur:
        return False
    if etat.exit_code in _CODES_ARRET_DEMANDE:
        return True
    return etat.restart_policy in _POLITIQUES_RELANCE


def date_arret_fr(etat: ContainerState) -> str:
    """Date du dernier arrêt au format JJ/MM/AAAA (heure de ce PC), "" si inconnue.

    `FinishedAt` est en UTC avec des nanosecondes (« 2026-11-24T10:12:03.1234Z ») ;
    Docker met « 0001-01-01T00:00:00Z » pour un conteneur jamais arrêté.
    """
    brut = (etat.finished_at or "").strip()
    if not brut or brut.startswith("0001-"):
        return ""
    # On ne garde que « AAAA-MM-JJTHH:MM:SS » : les nanosecondes et le fuseau
    # varient, et l'heure exacte n'est pas affichée.
    try:
        instant = datetime.strptime(brut[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return ""
    return instant.replace(tzinfo=timezone.utc).astimezone().strftime("%d/%m/%Y")


def conteneurs_arretes_volontairement(
    etats: list[ContainerState],
) -> list[ContainerState]:
    """Conteneurs arrêtés normalement : ni alerte, juste une mention neutre."""
    return [e for e in etats if arret_demande(e)]


def containers_en_difficulte(
    etats: list[ContainerState],
) -> list[tuple[ContainerState, str]]:
    """Conteneurs à problème AU PRÉSENT, chacun avec un motif rédigé (FR).

    Ordre de priorité du motif — le plus grave d'abord, un seul par conteneur :
      1. tué faute de mémoire (`OOMKilled`) ;
      2. redémarre en boucle (`status == "restarting"`) — c'est LE signal d'un
         bouclage *actuel* ; `restart_count`, cumulatif, n'en est pas un ;
      3. en mauvaise santé (`health == "unhealthy"`), SEULEMENT s'il tourne :
         Docker passe lui-même la santé à « unhealthy » quand on arrête (ou met
         en pause) un conteneur qui a un HEALTHCHECK. Sur un conteneur arrêté,
         cette valeur ne veut donc rien dire ;
      4. arrêté sur erreur (`exited` avec un code d'erreur) — un arrêt demandé
         (voir `arret_demande`), lui, est voulu : on ne s'en alarme pas ;
      5. n'a pas pu démarrer (`created` avec un message d'erreur de Docker :
         port déjà pris, dossier monté absent…). Un `created` sans erreur
         (créé mais pas encore lancé) n'est pas une difficulté.
    Un « starting » est transitoire (démarrage en cours) : pas une difficulté.
    """
    difficiles: list[tuple[ContainerState, str]] = []
    for e in etats:
        if e.oom_killed:
            motif = "tué (mémoire saturée)"
        elif e.status == "restarting":
            motif = "redémarre en boucle"
        elif e.status == "running" and e.health == "unhealthy":
            motif = "en mauvaise santé"
        elif e.status == "exited" and not arret_demande(e):
            motif = f"arrêté sur erreur (code {e.exit_code})"
        elif e.status == "created" and e.erreur:
            motif = "n'a pas pu démarrer"
        else:
            continue
        difficiles.append((e, motif))
    return difficiles


# ============================================================================
#                              VOLUMES (volume ls)
# ============================================================================
@dataclass
class VolumeInfo:
    """Un volume tel que renvoyé par `docker volume ls`."""
    name: str
    driver: str
    mountpoint: str
    size: str = "—"


def parse_docker_volumes_size(output: str) -> dict[str, str]:
    """Extrait la taille des volumes depuis la sortie brute de `docker system df -v`.
    Retourne un dict {nom_volume: taille}."""
    sizes: dict[str, str] = {}
    in_volumes = False
    for line in output.splitlines():
        line = line.strip()
        if "Local Volumes space usage" in line:
            in_volumes = True
            continue
        if "Build cache usage" in line or (in_volumes and not line and len(sizes) > 0):
            # On sort de la section si on trouve la section suivante ou une ligne vide après des données
            if "Build cache usage" in line:
                in_volumes = False
            continue

        if in_volumes:
            if not line or line.startswith("VOLUME NAME"):
                continue
            parts = line.split()
            if len(parts) >= 3:
                name = parts[0]
                size = parts[-1]
                sizes[name] = size
    return sizes


# ============================================================================
#           MONTAGES (inspect .Mounts) — tableau de bord + sources de sauvegarde
# ============================================================================
@dataclass
class MountInfo:
    """Un montage d'un conteneur vu par `docker inspect` (bind OU volume nommé).

    Sert de base commune à `BindMount` (tableau de bord, binds uniquement) et
    au sélecteur de chemins des sources de sauvegarde (brique 44, les deux
    types) — un seul parsing du JSON `.Mounts`, deux vues dessus.
    """

    container: str
    type: str           # "bind" ou "volume" ; autres valeurs Docker ignorées
    source: str         # chemin sur l'hôte (bind) ou nom du volume (volume)
    destination: str    # chemin DANS le conteneur
    read_only: bool = False


def parse_docker_mounts(output: str) -> list[MountInfo]:
    """Parse « <nom>|<JSON Mounts> », une ligne par conteneur (docker inspect).

    `.Name` porte le « / » de tête que Docker met devant (`/dockge`) : on le
    retire, comme dans `parse_docker_inspect`. Ligne sans « | », JSON corrompu,
    liste absente, ou montage `tmpfs`/autre → ignorés sans lever.
    """
    mounts: list[MountInfo] = []
    for line in output.splitlines():
        line = line.strip()
        if not line or "|" not in line:
            continue
        name, _, raw_mounts = line.partition("|")
        name = name.strip().lstrip("/")
        if not name:
            continue
        try:
            raw = json.loads(raw_mounts)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(raw, list):
            continue
        for m in raw:
            if not isinstance(m, dict) or m.get("Type") not in ("bind", "volume"):
                continue
            mounts.append(
                MountInfo(
                    container=name,
                    type=str(m.get("Type")),
                    source=str(m.get("Source", "")).strip(),
                    destination=str(m.get("Destination", "")).strip(),
                    read_only=not bool(m.get("RW", True)),
                )
            )
    return mounts


@dataclass
class BindMount:
    """Un montage `Type: bind` (répertoire de l'hôte monté dans un conteneur).

    Distinct d'un `VolumeInfo` : ce n'est pas un objet géré par Docker, juste un
    chemin de l'hôte — `docker volume ls` ne le voit pas.
    """

    container: str
    source: str        # chemin sur l'hôte
    destination: str   # chemin dans le conteneur
    read_only: bool = False


def parse_docker_binds(output: str) -> list[BindMount]:
    """Sous-ensemble `Type == "bind"` de `parse_docker_mounts` (tableau de bord).

    Les montages `Type == "volume"` sont déjà couverts par `parse_docker_volumes`,
    les lister ici ferait doublon.
    """
    return [
        BindMount(
            container=m.container,
            source=m.source,
            destination=m.destination,
            read_only=m.read_only,
        )
        for m in parse_docker_mounts(output)
        if m.type == "bind"
    ]


# Segments de chemin qui laissent penser à du contenu éphémère/volumineux —
# une AIDE au tri du sélecteur de chemins des sources de sauvegarde, pas un
# filtre strict : l'utilisateur reste libre de cocher/décocher.
_SEGMENTS_BRUYANTS = {"tmp", "cache", "log", "logs", "run"}


def chemin_probablement_bruyant(destination: str) -> bool:
    """Vrai si un segment du chemin ressemble à du contenu à ne pas archiver."""
    segments = [s.lower() for s in destination.strip("/").split("/") if s]
    return any(s in _SEGMENTS_BRUYANTS for s in segments)


def build_inspect_mounts_cmd(container: str) -> str:
    """`docker inspect` d'UN conteneur, même format que l'inspection groupée du
    tableau de bord (`{{.Name}}|{{json .Mounts}}`) : partage donc la même
    fixture --fake, sans regex dédiée à ajouter.
    """
    return f"docker inspect --format '{{{{.Name}}}}|{{{{json .Mounts}}}}' {shlex.quote(container)}"


def calculer_base_et_chemins(destinations: list[str]) -> tuple[str, list[str]]:
    """Base `tar -C` et chemins relatifs à partir de montages cochés (brique 44,
    phase B) : le plus long préfixe commun des destinations devient la base,
    chaque destination devient le chemin qui lui reste relatif.

    Sert à peupler Base ET Chemins d'un coup dans le sélecteur de montages,
    sans que l'utilisateur ait à deviner puis régler la Base à la main AVANT
    d'ouvrir le sélecteur — la confusion que ça créait est ce qui a motivé ce
    calcul automatique. Liste vide → ("", []).

    Une seule destination → son DOSSIER PARENT devient la base, son nom
    devient le chemin (constat du 27/09/2026 : l'ancien comportement, la
    destination elle-même en base avec un chemin ".", ne se restaure pas
    différemment en pratique, mais casse dès qu'on retape le champ Chemins
    à la main — toutes les sources pré-déclarées du catalogue montrent un
    vrai nom de dossier, jamais un point, et l'écart a fini par faire créer
    une base ET un chemin qui ne se correspondent plus). Seule exception :
    une destination qui EST la racine (`/`, sans parent) garde l'ancienne
    forme, faute de mieux.
    """
    dests = sorted({d.rstrip("/") or "/" for d in destinations if d.strip()})
    if not dests:
        return "", []
    if len(dests) == 1:
        d = dests[0]
        parent, nom = posixpath.dirname(d), posixpath.basename(d)
        return (d, ["."]) if not nom else (parent, [nom])
    base = posixpath.commonpath(dests)
    chemins = ["." if d == base else posixpath.relpath(d, base) for d in dests]
    return base, chemins


def parse_docker_volumes(output: str) -> list[VolumeInfo]:
    """Parse `docker volume ls --format '{{json .}}'` → list[VolumeInfo]."""
    volumes: list[VolumeInfo] = []
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue

        name = str(data.get("Name", "")).strip()
        if not name:
            continue
            
        volumes.append(
            VolumeInfo(
                name=name,
                driver=str(data.get("Driver", "")).strip(),
                mountpoint=str(data.get("Mountpoint", "")).strip(),
            )
        )
    return volumes
