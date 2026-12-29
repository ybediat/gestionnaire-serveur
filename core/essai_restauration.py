"""core/essai_restauration.py — test COMPLET d'une restauration : l'application
elle-même est démarrée à part, avec les données de la sauvegarde.

Le test de restauration historique (page Restauration) relit une archive et
recharge un dump dans un moteur de base nu : il prouve que les fichiers se
lisent, pas que l'application repart avec. Ici, une COPIE de l'application est
montée sous un projet compose de test (`gs-test-restauration-<horodatage>`),
remplie avec la sauvegarde choisie, démarrée, interrogée, puis détruite.

Ce qui garantit que la vraie application n'est jamais touchée :

  * la copie est lancée avec les fichiers compose de la vraie stack PLUS un
    fichier de surcharge écrit ici (`generer_surcharge`) qui remplace, grâce
    aux balises `!reset` / `!override` de Docker Compose (2.24.4 et plus) :
    les ports (aucun publié), les noms de conteneurs (ceux du projet de test),
    les réseaux (un seul réseau INTERNE, sans accès à internet : ni mail ni
    notification ne peut partir), les étiquettes (Traefik, AutoKuma… ne la
    voient pas), les périphériques et les privilèges ;
  * ses dossiers sont des VOLUMES DU PROJET DE TEST, vides au départ et
    remplis par la sauvegarde. Un dossier de la vraie stack n'est jamais
    monté en écriture : au mieux en lecture seule (fichier de réglage,
    médiathèque), jamais un socket (`docker.sock` donnerait la main sur tout
    le serveur) ;
  * le nettoyage final (`build_nettoyage_cmd`) passe par la même garde que le
    bac à sable historique (`est_projet_test`), et ne vise que des objets
    portant l'étiquette du projet de test.

Fonctions pures (aucun Qt, aucune connexion), testées par
`tests/test_essai_restauration.py`.
"""
from __future__ import annotations

import json
import posixpath
import re
import shlex
from dataclasses import dataclass, field

from core import backup_manifest

# Préfixe STRICT des projets compose de test : la garde de démontage ne laisse
# passer que lui (le bac à sable de la page Restauration utilise le même).
# Ne jamais le raccourcir.
PREFIXE_PROJET_TEST = "gs-test-restauration-"

# Les balises `!reset` / `!override` de la surcharge n'existent qu'à partir de
# Docker Compose 2.24.4 : une version plus ancienne lirait la surcharge de
# travers (ports et dossiers de la vraie stack gardés). On refuse en dessous.
VERSION_COMPOSE_MINIMALE = (2, 24, 4)

# Noms posés par la surcharge (clés du fichier compose). Préfixés pour ne
# jamais rencontrer une clé de la vraie stack (voir `_cle_libre`).
RESEAU_ESSAI = "gs_essai"
PREFIXE_VOLUME_ESSAI = "gs_essai_v"

# Place demandée sur le disque de Docker : deux fois la taille du paquet, plus
# 1 Gio. Une estimation : une archive compressée se déplie plus grande, et les
# images de la copie sont déjà là (ce sont celles de la vraie application).
MARGE_PLACE_OCTETS = 1024 ** 3

# Attentes bornées (en tours de boucle côté serveur).
TOURS_STABILITE = 60          # 60 × 5 s = 5 min pour que tout démarre
TOURS_REPONSE = 60            # 60 × 3 s = 3 min pour que l'application réponde

# Formats de base de données que le test sait recharger (rôle « base » du
# manifeste). Les autres composantes sont signalées, pas restaurées.
FORMATS_POSTGRES = ("postgres-sql.gz",)
FORMATS_MARIA = ("maria", "mariadb-sql.gz")

_RE_HORODATAGE = re.compile(r"\d{8}-\d{6}")
_RE_NOM_SIMPLE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


# ============================================================================
#                              PROJET DE TEST
# ============================================================================
def nom_projet_test(ts: str) -> str:
    """`gs-test-restauration-<AAAAMMJJ-HHMMSS>` ; refuse un horodatage bizarre."""
    if not _RE_HORODATAGE.fullmatch(ts or ""):
        raise ValueError(f"horodatage invalide : {ts!r}")
    return f"{PREFIXE_PROJET_TEST}{ts}"


def est_projet_test(nom: str) -> bool:
    """GARDE DE DÉMONTAGE : vrai seulement pour un projet de test à nous.

    `down -v` et les suppressions par étiquette détruisent tout ce qui porte
    ce nom de projet : cette garde est ce qui empêche, à jamais, de les
    émettre sur autre chose qu'une copie de test."""
    if not nom or not nom.startswith(PREFIXE_PROJET_TEST):
        return False
    suffixe = nom[len(PREFIXE_PROJET_TEST):]
    return bool(re.fullmatch(r"[0-9-]+", suffixe))


def conteneur_essai(projet: str, service: str) -> str:
    """Nom du conteneur d'un service dans la copie (nommage compose v2)."""
    return f"{projet}-{service}-1"


def reseau_essai(projet: str) -> str:
    """Nom Docker du réseau interne de la copie (`<projet>_<clé>`)."""
    return f"{projet}_{RESEAU_ESSAI}"


# ============================================================================
#                       CE QUE CONTIENT LA SAUVEGARDE
# ============================================================================
@dataclass
class Composantes:
    """Les fichiers d'un paquet `.gsbackup` que le test sait remettre en place.

    Chaque champ est un NOM de membre du paquet ("" = absent). `ignorees` :
    ce que le paquet contient mais que le test ne recharge pas encore (dump
    MongoDB, Redis…), dit dans le verdict plutôt que passé sous silence.
    """

    archive: str = ""
    postgres: str = ""
    maria: str = ""
    ignorees: list[str] = field(default_factory=list)


def composantes_du_manifeste(manifeste: dict, source) -> Composantes:
    """Range les artefacts du manifeste selon ce que le test sait en faire.

    Le rôle et le format viennent du manifeste lui-même (écrit par la
    sauvegarde) : rien n'est deviné d'après un nom de fichier.
    """
    resultat = Composantes()
    for artefact in (manifeste or {}).get("artefacts") or []:
        nom = str(artefact.get("fichier") or "")
        role = str(artefact.get("role") or "")
        fmt = str(artefact.get("format") or "")
        if not nom or role == backup_manifest.ROLE_STACK:
            continue
        if role == "fichiers" and source.archive is not None and not resultat.archive:
            resultat.archive = nom
        elif (role == "base" and fmt in FORMATS_POSTGRES and source.base is not None
              and not resultat.postgres):
            resultat.postgres = nom
        elif (role == "base" and fmt in FORMATS_MARIA and source.base_maria is not None
              and not resultat.maria):
            resultat.maria = nom
        else:
            resultat.ignorees.append(nom)
    return resultat


def conteneurs_de_la_source(source, composantes: Composantes) -> list[str]:
    """Conteneurs de la VRAIE application que la sauvegarde concerne."""
    noms = []
    if composantes.archive and source.archive is not None:
        noms.append(source.archive.conteneur)
    if composantes.postgres and source.base is not None:
        noms.append(source.base.conteneur)
    if composantes.maria and source.base_maria is not None:
        noms.append(source.base_maria.conteneur)
    return [n for n in dict.fromkeys(noms) if n]


def zones_restaurees(source) -> list[str]:
    """Dossiers (dans le conteneur de l'archive) que la sauvegarde remet.

    `base/chemin` normalisé ; un chemin qui remonte (`..`) est refusé : on
    s'en sert pour décider ce qui devient un volume de la copie."""
    if source.archive is None:
        return []
    base = source.archive.base or "/"
    zones = []
    for chemin in shlex.split(source.archive.chemins or ""):
        if not chemin or ".." in chemin.split("/"):
            raise ValueError(f"chemin de sauvegarde invalide : {chemin!r}")
        zones.append(posixpath.normpath(posixpath.join(base, chemin)))
    return list(dict.fromkeys(zones))


# ============================================================================
#                         LECTURE DE LA VRAIE STACK
# ============================================================================
_FORMAT_INSPECTION = (
    "{{.Name}}|"
    '{{index .Config.Labels "com.docker.compose.project"}}|'
    '{{index .Config.Labels "com.docker.compose.service"}}|'
    '{{index .Config.Labels "com.docker.compose.project.working_dir"}}|'
    '{{index .Config.Labels "com.docker.compose.project.config_files"}}'
)


def build_inspecter_cmd(conteneurs: list[str]) -> str:
    """Projet, service, dossier et fichiers compose de chaque conteneur.

    Lus dans les étiquettes que Docker Compose pose lui-même : la copie est
    lancée avec EXACTEMENT les fichiers de la vraie stack, jamais devinés."""
    if not conteneurs:
        raise ValueError("aucun conteneur à inspecter")
    noms = " ".join(shlex.quote(c) for c in conteneurs)
    return f"docker inspect -f {shlex.quote(_FORMAT_INSPECTION)} {noms}"


@dataclass
class Stack:
    """La vraie stack de l'application : de quoi relancer ses fichiers compose."""

    projet: str
    dossier: str
    fichiers: list[str]
    services: dict          # conteneur réel -> service compose


def lire_inspection(sortie: str, conteneurs: list[str]) -> Stack:
    """La stack commune à tous les conteneurs ; ValueError (texte lisible) sinon."""
    services: dict = {}
    projets, dossiers, fichiers = set(), set(), set()
    for ligne in (sortie or "").replace("\r", "").splitlines():
        morceaux = ligne.strip().split("|")
        if len(morceaux) != 5:
            continue
        nom = morceaux[0].strip().lstrip("/")
        projet, service, dossier, liste = (m.strip() for m in morceaux[1:])
        if not projet or not service or not dossier or not liste:
            raise ValueError(
                f"« {nom} » n'a pas été lancé par Docker Compose : le test complet "
                "a besoin de son fichier compose pour en monter une copie.")
        services[nom] = service
        projets.add(projet)
        dossiers.add(posixpath.normpath(dossier))
        fichiers.add(liste)
    manquants = [c for c in conteneurs if c not in services]
    if manquants:
        raise ValueError("conteneur introuvable sur ce serveur : " + ", ".join(manquants)
                         + " (l'application est-elle installée ?)")
    if len(projets) != 1 or len(dossiers) != 1 or len(fichiers) != 1:
        raise ValueError(
            "les conteneurs de cette sauvegarde appartiennent à plusieurs stacks : "
            "le test complet ne sait monter la copie que d'une seule stack.")
    projet = projets.pop()
    if est_projet_test(projet):
        raise ValueError("ces conteneurs sont déjà ceux d'une copie de test.")
    liste = [f.strip() for f in fichiers.pop().split(",") if f.strip()]
    if not liste or any(not f.startswith("/") for f in liste):
        raise ValueError("fichiers compose de la stack illisibles dans les étiquettes Docker.")
    return Stack(projet, dossiers.pop(), liste, services)


def build_images_cmd(projet: str) -> str:
    """Image de chaque service de la vraie stack (`service|image`).

    La copie démarre avec ces images-là, déjà présentes : rien n'est
    téléchargé, rien n'est construit."""
    filtre = f"label=com.docker.compose.project={projet}"
    fmt = '{{.Label "com.docker.compose.service"}}|{{.Image}}'
    return f"docker ps -a --filter {shlex.quote(filtre)} --format {shlex.quote(fmt)}"


def lire_images(sortie: str) -> dict:
    images: dict = {}
    for ligne in (sortie or "").replace("\r", "").splitlines():
        service, _, image = ligne.strip().partition("|")
        if service and image and service not in images:
            images[service] = image.strip()
    return images


def _options_fichiers(stack: Stack, surcharge: str = "") -> str:
    fichiers = list(stack.fichiers) + ([surcharge] if surcharge else [])
    return (f"--project-directory {shlex.quote(stack.dossier)} "
            + " ".join(f"-f {shlex.quote(f)}" for f in fichiers))


def build_config_cmd(stack: Stack) -> str:
    """Configuration résolue de la vraie stack (lecture seule)."""
    return (f"docker compose -p {shlex.quote(stack.projet)} {_options_fichiers(stack)} "
            "config --format json")


@dataclass
class Montage:
    type: str           # bind | volume | tmpfs | autre
    source: str
    cible: str
    lecture_seule: bool


@dataclass
class Service:
    nom: str
    montages: list[Montage]
    ports: list[int]    # ports DANS le conteneur (publiés ou exposés)
    construit: bool     # `build:` sans image


def lire_config(texte: str) -> tuple[dict, set, set]:
    """({service: Service}, clés des volumes, clés des réseaux) d'un
    `docker compose config --format json`. ValueError si illisible.

    Seule la STRUCTURE est retenue : l'environnement (mots de passe) que
    contient aussi cette sortie n'est jamais gardé."""
    try:
        data = json.loads(texte or "")
    except (TypeError, ValueError) as exc:
        raise ValueError("configuration compose illisible") from exc
    if not isinstance(data, dict) or not isinstance(data.get("services"), dict):
        raise ValueError("configuration compose illisible")
    services: dict = {}
    for nom, brut in data["services"].items():
        if not isinstance(brut, dict):
            continue
        montages = []
        for vol in brut.get("volumes") or []:
            if not isinstance(vol, dict):
                continue
            cible = str(vol.get("target") or "")
            if not cible.startswith("/"):
                continue
            type_ = str(vol.get("type") or "")
            montages.append(Montage(
                type_ if type_ in ("bind", "volume", "tmpfs") else "autre",
                str(vol.get("source") or ""), posixpath.normpath(cible),
                bool(vol.get("read_only")),
            ))
        ports = []
        for port in brut.get("ports") or []:
            cible = port.get("target") if isinstance(port, dict) else None
            if isinstance(cible, int) or (isinstance(cible, str) and cible.isdigit()):
                ports.append(int(cible))
        for port in brut.get("expose") or []:
            texte_port = str(port).split("/")[0]
            if texte_port.isdigit():
                ports.append(int(texte_port))
        services[str(nom)] = Service(
            str(nom), montages, list(dict.fromkeys(ports)),
            bool(brut.get("build")) and not brut.get("image"),
        )
    if not services:
        raise ValueError("la stack ne déclare aucun service")
    volumes = set((data.get("volumes") or {}).keys()) if isinstance(data.get("volumes"), dict) else set()
    reseaux = set((data.get("networks") or {}).keys()) if isinstance(data.get("networks"), dict) else set()
    return services, volumes, reseaux


def binds_a_classer(services: dict) -> list[str]:
    """Chemins de l'hôte montés par la vraie stack (à classer avant de décider)."""
    chemins = []
    for service in services.values():
        for m in service.montages:
            if m.type == "bind" and m.source.startswith("/"):
                chemins.append(posixpath.normpath(m.source))
    return list(dict.fromkeys(chemins))


# Dossiers de l'hôte jamais prêtés à la copie, même en lecture seule : ils
# contiennent (ou sont les parents de) l'accès à Docker et au système. Un
# socket Unix se connecte très bien à travers un montage `:ro`.
DOSSIERS_JAMAIS_PRETES = ("/", "/run", "/var", "/var/run", "/var/lib", "/var/lib/docker",
                          "/run/containerd", "/var/lib/containerd", "/run/docker",
                          "/proc", "/sys", "/dev", "/etc", "/root", "/home")

# Profondeur de la recherche d'un socket dans un dossier prêté en lecture seule.
PROFONDEUR_SOCKET = 4


def jamais_prete(chemin: str) -> bool:
    """Vrai pour un dossier système (ou un parent de l'accès à Docker)."""
    c = posixpath.normpath(chemin or "/")
    return c in DOSSIERS_JAMAIS_PRETES or any(
        _dans(s, c) for s in ("/var/run/docker.sock", "/run/docker.sock", "/var/lib/docker"))


def build_classer_cmd(chemins: list[str]) -> str:
    """`nature|chemin` pour chaque chemin : s socket, S dossier qui CONTIENT
    un socket (jusqu'à `PROFONDEUR_SOCKET` niveaux, sans changer de disque)
    OU un sous-dossier que le compte SSH ne peut pas lire (le conteneur, lui,
    tourne souvent en root : dans le doute, on ne prête pas), d dossier,
    f fichier, - autre ou absent. Lecture seule, aucun droit particulier.
    `find -H` suit un lien symbolique donné au départ, comme Docker au montage."""
    if not chemins:
        return ""
    args = " ".join(shlex.quote(c) for c in chemins)
    script = (
        'for p in "$@"; do '
        'if [ -S "$p" ]; then n=s; elif [ -d "$p" ]; then n=d; '
        f'[ -n "$(find -H "$p" -xdev -maxdepth {PROFONDEUR_SOCKET} '
        '\\( -type s -o \\( -type d ! -readable \\) \\) -print -quit '
        '2>/dev/null)" ] && n=S; '
        'elif [ -f "$p" ]; then n=f; else n=-; fi; '
        'printf "%s|%s\\n" "$n" "$p"; done'
    )
    return f"sh -c {shlex.quote(script)} sh {args}"


def lire_classement(sortie: str) -> dict:
    natures: dict = {}
    for ligne in (sortie or "").replace("\r", "").splitlines():
        nature, _, chemin = ligne.partition("|")
        if nature in ("s", "S", "d", "f", "-") and chemin.startswith("/"):
            natures[posixpath.normpath(chemin)] = nature
    return natures


# ============================================================================
#                           LA COPIE (SURCHARGE)
# ============================================================================
def _dans(chemin: str, zone: str) -> bool:
    return chemin == zone or chemin.startswith(zone.rstrip("/") + "/")


def _touche_zone(cible: str, zones: list[str]) -> bool:
    """Le montage contient une zone restaurée, ou est contenu dans l'une d'elles."""
    return any(_dans(cible, z) or _dans(z, cible) for z in zones)


def _cle_libre(base: str, prises: set) -> str:
    cle, n = base, 1
    while cle in prises:
        n += 1
        cle = f"{base}{n}"
    return cle


@dataclass
class PlanCopie:
    surcharge: str                       # contenu du fichier de surcharge
    reserves: list[str]                  # ce que la copie ne reproduit pas
    volumes: list[str]                   # clés des volumes de la copie
    reseau: str                          # clé du réseau interne


def _q(texte: str) -> str:
    """Chaîne YAML sûre (le JSON est du YAML valide)."""
    return json.dumps(str(texte), ensure_ascii=False)


def plan_copie(services: dict, natures: dict, images: dict, zones: list[str],
               service_archive: str, volumes_pris: set, reseaux_pris: set,
               memoire: dict | None = None,
               version_compose: tuple = VERSION_COMPOSE_MINIMALE) -> PlanCopie:
    """Décide, service par service, ce que la copie monte — et l'écrit.

    Règles (de la plus sûre à la moins) :
      * socket de l'hôte, dossier qui en contient un, dossier système
        (`jamais_prete`) → retiré (jamais la main sur Docker ou le système) ;
      * dossier ou fichier de l'hôte en lecture seule, hors des données
        restaurées → gardé EN LECTURE SEULE (réglages, médiathèque) ;
      * fichier de l'hôte monté en écriture → prêté en lecture seule, signalé ;
      * tout le reste (volumes, dossiers en écriture, chemins absents de
        l'hôte) → un volume NEUF du projet de test, vide, que la sauvegarde
        remplit s'il recouvre ses données ;
      * un dossier sauvegardé qui n'est sous aucun montage reçoit lui aussi
        son volume, pour que la restauration ait où écrire.

    Deux services qui partagent un volume ou un dossier dans la vraie stack
    (l'application et sa tâche planifiée, par exemple) partagent le MÊME
    volume dans la copie : sinon l'un ne verrait pas les données de l'autre.

    `memoire` : {service: octets} de limite mémoire par service (voir
    `limites_memoire`) ; la copie qui en manque est arrêtée par le noyau,
    jamais la vraie application. `version_compose` : la clé `gpus` n'est
    connue qu'à partir de Compose 2.30.
    """
    reseau = _cle_libre(RESEAU_ESSAI, reseaux_pris)
    pris = set(volumes_pris)
    volumes: list[str] = []
    reserves: list[str] = []
    par_source: dict = {}
    lignes = [
        "# Copie TEMPORAIRE du test complet de restauration — Gestionnaire Serveur.",
        "# Surcharge de la vraie stack : aucun port, aucun dossier de la vraie",
        "# application en écriture, réseau interne sans internet. Détruite à la fin.",
        "services:",
    ]

    def volume_pour(m: Montage | None) -> str:
        """Le volume de la copie qui remplace `m` (partagé si sa source l'est)."""
        cle_source = (m.type, posixpath.normpath(m.source)) if m is not None and m.source else None
        if cle_source is not None and cle_source in par_source:
            return par_source[cle_source]
        cle = _cle_libre(f"{PREFIXE_VOLUME_ESSAI}{len(volumes) + 1}", pris)
        pris.add(cle)
        volumes.append(cle)
        if cle_source is not None:
            par_source[cle_source] = cle
        return cle

    def entree_volume(cle: str, cible: str) -> str:
        return f"      - type: volume\n        source: {cle}\n        target: {_q(cible)}"

    # Ce que la sauvegarde remplit chez l'application principale devient un
    # volume pour TOUS les services qui le montent, même en lecture seule :
    # personne dans la copie ne lit la version de la vraie application.
    restaurees = {
        (m.type, posixpath.normpath(m.source))
        for m in getattr(services.get(service_archive), "montages", [])
        if m.source and m.type in ("bind", "volume") and _touche_zone(m.cible, zones)
    }

    for nom in sorted(services):
        service = services[nom]
        if service.construit and nom not in images:
            raise ValueError(
                f"le service « {nom} » est construit sur place et n'a pas de conteneur : "
                "la copie ne peut pas réutiliser son image.")
        principal = nom == service_archive
        zones_service = zones if principal else []
        entrees: list[str] = []
        for m in service.montages:
            touche = (_touche_zone(m.cible, zones_service)
                      or (m.type, posixpath.normpath(m.source or "/")) in restaurees)
            if m.type == "tmpfs":
                entrees.append(f"      - type: tmpfs\n        target: {_q(m.cible)}")
                continue
            if m.type == "autre":
                reserves.append(f"« {nom} » : le montage {m.cible} (type particulier) "
                                "n'est pas reproduit.")
                continue
            if m.type == "bind":
                nature = natures.get(posixpath.normpath(m.source), "-")
                if nature == "s":
                    reserves.append(f"« {nom} » : le socket {m.source} n'est pas donné à la "
                                    "copie (il donnerait la main sur le serveur).")
                    continue
                if nature == "S" or (nature == "d" and jamais_prete(m.source)):
                    if not touche:
                        reserves.append(
                            f"« {nom} » : le dossier {m.source} n'est pas prêté à la copie "
                            "(il donne, ou pourrait donner, accès à Docker ou au système "
                            "du serveur).")
                        continue
                if nature == "f" and touche:
                    # Fichier recouvert par les données restaurées : la
                    # sauvegarde le contient déjà, il n'est pas prêté.
                    continue
                if nature == "f" or (nature == "d" and m.lecture_seule and not touche):
                    if nature == "f" and not m.lecture_seule:
                        reserves.append(f"« {nom} » : le fichier {m.source} est prêté en "
                                        "lecture seule (la copie ne peut pas le modifier).")
                    entrees.append(f"      - type: bind\n        source: {_q(m.source)}\n"
                                   f"        target: {_q(m.cible)}\n        read_only: true")
                    continue
            # Volume, dossier en écriture, chemin absent : volume neuf.
            if principal and not touche and m.source:
                reserves.append(f"« {nom} » : le dossier {m.cible} n'est pas dans la "
                                "sauvegarde ; la copie le démarre vide.")
            entrees.append(entree_volume(volume_pour(m), m.cible))
        # Une zone sauvegardée qu'aucun montage ne couvre : un volume pour elle.
        for zone in zones_service:
            if not any(_dans(zone, m.cible) for m in service.montages
                       if m.type in ("bind", "volume")):
                entrees.append(entree_volume(volume_pour(None), zone))
        lignes += [
            f"  {_q(nom)}:",
            "    container_name: !reset null",
            "    ports: !reset []",
            "    labels: !reset {}",
            "    devices: !reset []",
            "    links: !reset []",
            "    external_links: !reset []",
            "    volumes_from: !reset []",
            "    network_mode: !reset null",
            "    pid: !reset null",
            "    ipc: !reset null",
            "    cap_add: !reset []",
            "    security_opt: !reset []",
            "    userns_mode: !reset null",
            "    uts: !reset null",
            "    cgroup: !reset null",
            "    sysctls: !reset {}",
            "    extra_hosts: !reset []",
            "    deploy: !reset {}",
            "    memswap_limit: !reset null",
            "    mem_reservation: !reset null",
            "    oom_score_adj: !reset null",
            "    oom_kill_disable: !reset null",
            "    privileged: false",
            '    restart: "no"',
        ]
        if tuple(version_compose) >= (2, 30, 0):
            lignes.append("    gpus: !reset null")
        if memoire and memoire.get(nom):
            lignes.append(f'    mem_limit: "{int(memoire[nom]) // (1024 * 1024)}m"')
        if nom in images:
            lignes.append(f"    image: {_q(images[nom])}")
        lignes += ["    networks: !override", f"      - {reseau}"]
        if entrees:
            lignes.append("    volumes: !override")
            lignes += entrees
        else:
            lignes.append("    volumes: !reset []")
    # Réseaux et volumes de la vraie stack RETIRÉS du projet de test (et pas
    # seulement inutilisés) : un volume qu'elle nomme elle-même (`name:`)
    # garderait ce nom dans la copie, et un `down -v` pourrait le viser.
    # `inhibit_ipv4` : le pont n'a pas d'adresse, donc ni passerelle ni
    # serveur joignable depuis la copie (`internal` seul coupe internet, pas
    # l'hôte). Vérifié à chaque test par `build_hote_injoignable_cmd`.
    lignes += ["networks: !override", f"  {reseau}:", "    internal: true",
               "    driver: bridge", "    driver_opts:",
               '      com.docker.network.bridge.inhibit_ipv4: "true"']
    if volumes:
        lignes.append("volumes: !override")
        lignes += [f"  {cle}: {{}}" for cle in volumes]
    else:
        lignes.append("volumes: !reset {}")
    return PlanCopie("\n".join(lignes) + "\n", reserves, volumes, reseau)


# ============================================================================
#                               MÉMOIRE
# ============================================================================
# Limite d'un service de la copie : deux fois ce qu'il consomme dans la vraie
# stack (un premier démarrage après restauration en demande davantage), au
# moins `MEMOIRE_MIN_SERVICE`. La copie doit tenir dans la mémoire disponible
# moins `MARGE_MEMOIRE` : sinon le noyau pourrait tuer un processus de la
# VRAIE application pour faire de la place.
MEMOIRE_MIN_SERVICE = 512 * 1024 ** 2
MARGE_MEMOIRE = 512 * 1024 ** 2


def build_memoire_cmd(projet: str) -> str:
    """Mémoire disponible du serveur (Kio, 1re ligne), puis `service|usage`
    de chaque conteneur EN MARCHE de la vraie stack (`docker stats`)."""
    filtre = shlex.quote(f"label=com.docker.compose.project={projet}")
    fmt_s = shlex.quote('{{index .Config.Labels "com.docker.compose.service"}}')
    script = (
        "awk '/^MemAvailable:/ { print $2 }' /proc/meminfo || exit 1; "
        f"for i in $(docker ps -q --filter {filtre}); do "
        f's=$(docker inspect -f {fmt_s} "$i"); '
        "u=$(docker stats --no-stream --format '{{.MemUsage}}' \"$i\"); "
        'printf "%s|%s\\n" "$s" "$u"; done'
    )
    return f"sh -c {shlex.quote(script)}"


_UNITES = {"b": 1, "kb": 1000, "kib": 1024, "mb": 1000 ** 2, "mib": 1024 ** 2,
           "gb": 1000 ** 3, "gib": 1024 ** 3, "tb": 1000 ** 4, "tib": 1024 ** 4}


def octets_docker(texte: str) -> int:
    """`1.234GiB` → octets ; -1 si illisible."""
    m = re.fullmatch(r"\s*([0-9]+(?:[.,][0-9]+)?)\s*([A-Za-z]+)\s*", texte or "")
    if not m or m.group(2).lower() not in _UNITES:
        return -1
    return int(float(m.group(1).replace(",", ".")) * _UNITES[m.group(2).lower()])


def limites_memoire(sortie: str, services: list[str]) -> tuple[dict, int, int]:
    """({service: limite en octets}, total demandé, mémoire disponible).

    Un service sans conteneur en marche reçoit le minimum. Disponible = -1
    si la mémoire du serveur est illisible (l'appelant refuse alors)."""
    lignes = [l.strip() for l in (sortie or "").replace("\r", "").splitlines() if l.strip()]
    dispo = int(lignes[0]) * 1024 if lignes and lignes[0].isdigit() else -1
    usage: dict = {}
    for ligne in lignes[1:]:
        service, _, texte = ligne.partition("|")
        octets = octets_docker(texte.split("/")[0])
        if service and octets >= 0:
            usage[service] = usage.get(service, 0) + octets
    limites = {s: max(2 * usage.get(s, 0), MEMOIRE_MIN_SERVICE) for s in services}
    return limites, sum(limites.values()), dispo


def memoire_suffisante(total: int, dispo: int) -> bool:
    return dispo >= 0 and total + MARGE_MEMOIRE <= dispo


# ============================================================================
#                          COMMANDES DE LA COPIE
# ============================================================================
def _compose_essai(projet: str, stack: Stack, surcharge: str) -> str:
    if not est_projet_test(projet):
        raise ValueError(f"« {projet} » n'est pas un projet de test")
    return f"docker compose -p {shlex.quote(projet)} {_options_fichiers(stack, surcharge)}"


def build_creer_cmd(projet: str, stack: Stack, surcharge: str) -> str:
    """Conteneurs et volumes de la copie créés, rien ne démarre encore :
    l'application ne s'initialise pas à neuf avant d'avoir ses données."""
    return (f"{_compose_essai(projet, stack, surcharge)} --progress plain "
            "up --no-start --no-build --pull never 2>&1")


def build_demarrer_cmd(projet: str, stack: Stack, surcharge: str) -> str:
    return (f"{_compose_essai(projet, stack, surcharge)} --progress plain "
            "up -d --no-build --pull never 2>&1")


def build_demarrer_base_cmd(conteneur: str, attente: str) -> str:
    """Démarre le seul conteneur de la base, puis attend qu'il accepte les
    connexions (au plus 2 min). `attente` : la commande de test (code 0)."""
    return (f"docker start {shlex.quote(conteneur)} >/dev/null && n=0; until {attente}; "
            "do n=$((n+1)); [ $n -ge 60 ] && exit 1; sleep 2; done")


def attente_postgres(conteneur: str) -> str:
    """Prêt PAR LE RÉSEAU : pendant son initialisation, l'image officielle
    n'écoute que sur son socket local ; attendre le socket ferait charger la
    sauvegarde dans un serveur sur le point de redémarrer."""
    return (f"docker exec {shlex.quote(conteneur)} pg_isready -q -h 127.0.0.1 "
            ">/dev/null 2>&1")


def attente_maria(conteneur: str) -> str:
    """Même raison que `attente_postgres` : l'initialisation tourne sans réseau.
    `ping` répond 0 dès que le serveur tourne, même sans mot de passe."""
    script = ("command -v mariadb-admin >/dev/null && A=mariadb-admin || A=mysqladmin; "
              "$A ping -h 127.0.0.1 --protocol=tcp --silent")
    return f"docker exec {shlex.quote(conteneur)} sh -c {shlex.quote(script)} >/dev/null 2>&1"


def build_attendre_stabilite_cmd(projet: str) -> str:
    """Attend que la copie tourne de façon STABLE (trois relevés de suite,
    5 s d'écart), au plus `TOURS_STABILITE` × 5 s.

    Code 0 : tout tourne (un conteneur de préparation sorti en 0 est admis).
    Code 2 : un conteneur s'est arrêté en erreur, redémarre en boucle ou se
    déclare malade. Code 3 : toujours pas prêt au bout de l'attente. La
    dernière liste `nom|état|statut` est écrite dans tous les cas."""
    if not est_projet_test(projet):
        raise ValueError(f"« {projet} » n'est pas un projet de test")
    filtre = f"label=com.docker.compose.project={projet}"
    fmt = "{{.Names}}|{{.State}}|{{.Status}}"
    script = (
        f"n=0; ok=0; L=''; while [ $n -lt {TOURS_STABILITE} ]; do "
        f"L=$(docker ps -a --filter {shlex.quote(filtre)} --format {shlex.quote(fmt)}) || exit 1; "
        "if printf '%s\\n' \"$L\" | grep -Eq '\\|(dead|restarting)\\||Exited \\([1-9]|unhealthy'; "
        "then printf '%s\\n' \"$L\"; exit 2; fi; "
        "if [ -z \"$L\" ] || printf '%s\\n' \"$L\" | grep -Eq '\\|created\\||health: starting'; "
        "then ok=0; else ok=$((ok+1)); fi; "
        "[ $ok -ge 3 ] && { printf '%s\\n' \"$L\"; exit 0; }; "
        "n=$((n+1)); sleep 5; done; printf '%s\\n' \"$L\"; exit 3"
    )
    return f"sh -c {shlex.quote(script)}"


def lire_etats(sortie: str) -> list[tuple[str, str]]:
    """[(conteneur, statut lisible)] d'après la liste écrite par l'attente."""
    etats = []
    for ligne in (sortie or "").replace("\r", "").splitlines():
        morceaux = ligne.strip().split("|")
        if len(morceaux) == 3 and morceaux[0]:
            etats.append((morceaux[0], morceaux[2]))
    return etats


def etiqueter(cmd: str, projet: str) -> str:
    """Pose l'étiquette du projet de test sur le conteneur jetable de `cmd`
    (`docker run --rm …`) : s'il reste (coupure, délai dépassé), le
    nettoyage le trouve et le supprime avec le reste de la copie."""
    if not est_projet_test(projet) or "docker run --rm " not in cmd:
        raise ValueError("commande ou projet de test invalide")
    etiquette = shlex.quote(f"com.docker.compose.project={projet}")
    return cmd.replace("docker run --rm ", f"docker run --rm --label {etiquette} ", 1)


# Ports essayés en plus du port SSH : web, partage Windows, API Docker.
PORTS_HOTE_ESSAYES = (80, 443, 445, 2375, 2376, 8080)


def build_hote_injoignable_cmd(projet: str, image: str, port_ssh: int = 22) -> str:
    """Vérifie, depuis le réseau de la copie, que le SERVEUR n'y répond pas.

    1. La copie ne doit avoir AUCUNE route par défaut (table `/proc/net/route`
       du conteneur) : sans elle, aucune adresse hors de son réseau n'est
       joignable, quel que soit le port.
    2. Par précaution, chaque adresse du serveur (`hostname -I`) est essayée
       sur le port SSH et sur `PORTS_HOTE_ESSAYES`.
    La moindre route ou connexion acceptée fait échouer (code 1, raison
    écrite), et le test s'arrête avant que la copie démarre."""
    if not 0 < int(port_ssh) < 65536:
        raise ValueError("port invalide")
    ports = " ".join(str(p) for p in PORTS_HOTE_ESSAYES)
    script = (
        'r="${3:-/proc/net/route}"; '
        "if awk 'NR > 1 && $2 == \"00000000\" && $8 == \"00000000\" { f = 1 } "
        "END { exit !f }' \"$r\"; then "
        'echo "La copie a une route vers l\'extérieur de son réseau : isolement incomplet." >&2; '
        "exit 1; fi; "
        f'for p in "$1" {ports}; do for h in $2; do '
        'if timeout 3 bash -c \'exec 3<>"/dev/tcp/$0/$1"\' "$h" "$p" 2>/dev/null; then '
        'echo "Le serveur répond à la copie ($h, port $p) : isolement incomplet." >&2; '
        "exit 1; fi; done; done; exit 0"
    )
    run = etiqueter(f"docker run --rm --network {shlex.quote(reseau_essai(projet))} "
                    f"{shlex.quote(image)} bash -c {shlex.quote(script)} sonde", projet)
    return (f'A=$(hostname -I 2>/dev/null); [ -n "$A" ] || A=127.0.0.1; '
            f'{run} {int(port_ssh)} "$A"')


# Filet de sécurité : si plus AUCUN processus du serveur ne travaille sur la
# copie pendant `INACTIVITE_FILET_S` (relevé toutes les `PAS_FILET_S`), elle
# est supprimée, même si l'application a perdu la connexion. Un test qui
# avance (dépliage de plusieurs heures compris) n'est jamais coupé : chaque
# étape est une commande qui porte le nom du projet de test.
INACTIVITE_FILET_S = 3600
PAS_FILET_S = 300
# Marque du filet dans la liste des processus (dernier argument de son `sh`).
MARQUE_FILET = "gs-filet-"


def _awk_actif() -> str:
    """Code 0 si un processus (hors filet) porte le projet `$P` dans sa ligne
    de commande. Le nom passe par l'environnement : awk ne se voit pas."""
    return ("awk 'index($0, ENVIRON[\"P\"]) && !index($0, \"" + MARQUE_FILET + "\") "
            "{ f = 1 } END { exit !f }'")


def build_filet_cmd(projet: str) -> str:
    """Lance, détaché sur le serveur, le nettoyage de la copie après
    `INACTIVITE_FILET_S` sans activité, puis vérifie qu'il tourne (sans
    `setsid` ou `nohup`, l'étape échoue et le test s'arrête). Sans effet sur
    une copie déjà supprimée : il ne vise que l'étiquette de CE projet."""
    tours = INACTIVITE_FILET_S // PAS_FILET_S
    script = (
        f"P={shlex.quote(projet)}; n=0; while sleep {PAS_FILET_S}; do "
        f'if ps -ww -eo args= | P="$P" {_awk_actif()}; then n=0; else n=$((n+1)); fi; '
        f'[ "$n" -ge {tours} ] && break; done; '
        f"{build_nettoyage_cmd(projet)}"
    )
    return (f"nohup setsid sh -c {shlex.quote(script)} {MARQUE_FILET}{projet} "
            "</dev/null >/dev/null 2>&1 & k=$!; sleep 1; "
            'kill -0 "$k" 2>/dev/null || { echo "Le nettoyage automatique n\'a pas pu '
            'être lancé sur le serveur." >&2; exit 1; }; echo filet')


# Noms de services qui servent souvent le web DEVANT l'application
# (Nextcloud-fpm derrière nginx, par exemple).
_NOMS_WEB = ("web", "nginx", "caddy", "httpd", "apache", "proxy", "front", "frontend")


def service_web(services: dict, service_archive: str) -> str:
    """Le service à interroger : celui de l'application s'il a un port, sinon
    un service au nom de serveur web, sinon le premier qui a un port ; ""
    si aucun n'en a."""
    if service_archive in services and services[service_archive].ports:
        return service_archive
    avec_port = [n for n in sorted(services) if services[n].ports]
    for nom in avec_port:
        if any(m in nom.lower() for m in _NOMS_WEB):
            return nom
    return avec_port[0] if avec_port else ""


def build_sonde_http_cmd(projet: str, service: str, port: int, image: str) -> str:
    """Interroge l'application DEPUIS le réseau de la copie (aucun port publié).

    Un conteneur jetable de l'image `image` (celle des sauvegardes, déjà
    présente) ouvre une connexion HTTP brute avec `bash` (`/dev/tcp`) : aucun
    outil à installer. Recommence pendant `TOURS_REPONSE` × 3 s, tant que
    l'application ne répond pas ou répond une erreur 5xx (elle démarre).
    Écrit la dernière ligne d'état HTTP. Code 0 : réponse < 500 ; 3 :
    seulement des erreurs 5xx ; 1 : aucune réponse."""
    if not _RE_NOM_SIMPLE.fullmatch(service or "") or not 0 < int(port) < 65536:
        raise ValueError("service ou port invalide")
    interne = (
        'exec 3<>"/dev/tcp/$0/$1" && '
        'printf "GET / HTTP/1.0\\r\\nHost: %s\\r\\nConnection: close\\r\\n\\r\\n" "$0" >&3 '
        "&& head -n 1 <&3"
    )
    script = (
        f'h="$1"; p="$2"; n=0; d=""; while [ "$n" -lt {TOURS_REPONSE} ]; do '
        f"r=$(timeout 10 bash -c {shlex.quote(interne)} \"$h\" \"$p\" 2>/dev/null | tr -d '\\r'); "
        'case "$r" in HTTP/*) d="$r"; c=${r#* }; c=${c%% *}; '
        'case "$c" in [1234][0-9][0-9]) printf "%s\\n" "$r"; exit 0;; esac;; esac; '
        'n=$((n+1)); sleep 3; done; '
        '[ -n "$d" ] && { printf "%s\\n" "$d"; exit 3; }; exit 1'
    )
    return etiqueter(f"docker run --rm --network {shlex.quote(reseau_essai(projet))} "
                     f"{shlex.quote(image)} bash -c {shlex.quote(script)} sonde "
                     f"{shlex.quote(service)} {int(port)}", projet)


def code_http(sortie: str) -> int:
    """Code de la ligne `HTTP/1.1 302 Found` (0 si illisible)."""
    for ligne in (sortie or "").replace("\r", "").splitlines():
        morceaux = ligne.split()
        if len(morceaux) >= 2 and morceaux[0].startswith("HTTP/") and morceaux[1].isdigit():
            return int(morceaux[1])
    return 0


def build_compter_fichiers_cmd(conteneur: str, base: str, chemins: list[str],
                               image: str, projet: str) -> str:
    """Nombre de fichiers et taille (Kio) des dossiers restaurés, vus par un
    conteneur jetable qui monte les volumes de la copie."""
    args = " ".join(shlex.quote(c) for c in chemins)
    script = (f"cd {shlex.quote(base)} || exit 1; "
              f"find {args} -type f 2>/dev/null | wc -l; "
              f"du -sk {args} 2>/dev/null | awk '{{s+=$1}} END {{print s+0}}'")
    return etiqueter(f"docker run --rm --network none --volumes-from {shlex.quote(conteneur)} "
                     f"{shlex.quote(image)} sh -c {shlex.quote(script)}", projet)


def lire_compte_fichiers(sortie: str) -> tuple[int, int]:
    """(fichiers, Kio) ; (-1, -1) si illisible."""
    nombres = [l.strip() for l in (sortie or "").splitlines() if l.strip()]
    if len(nombres) < 2 or not nombres[0].isdigit() or not nombres[1].isdigit():
        return -1, -1
    return int(nombres[0]), int(nombres[1])


def build_bases_postgres_cmd(conteneur: str, user: str = "", password_env: str = "") -> str:
    """`base|octets` de chaque base applicative de la copie."""
    if password_env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", password_env):
        raise ValueError("nom de variable invalide")
    qui = f"-U {shlex.quote(user)}" if user else '-U "${POSTGRES_USER:-postgres}"'
    requete = ("SELECT datname || '|' || pg_database_size(datname) FROM pg_database "
               "WHERE NOT datistemplate AND datname <> 'postgres' ORDER BY 1")
    inner = f"psql {qui} -d postgres -At -c {shlex.quote(requete)}"
    if password_env:
        inner = f'export PGPASSWORD="${password_env}"; ' + inner
    return f"docker exec {shlex.quote(conteneur)} sh -lc {shlex.quote(inner)}"


def build_bases_maria_cmd(conteneur: str, user: str = "root", password_env: str = "") -> str:
    """`base|octets` de chaque base applicative de la copie."""
    if password_env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", password_env):
        raise ValueError("nom de variable invalide")
    requete = ("SELECT CONCAT(table_schema,'|',SUM(data_length+index_length)) "
               "FROM information_schema.tables WHERE table_schema NOT IN "
               "('mysql','information_schema','performance_schema','sys') "
               "GROUP BY table_schema ORDER BY 1;")
    inner = f"mariadb -u{shlex.quote(user or 'root')} -N -e {shlex.quote(requete)}"
    if password_env:
        inner = f'export MYSQL_PWD="${password_env}"; ' + inner
    return f"docker exec {shlex.quote(conteneur)} sh -lc {shlex.quote(inner)}"


def lire_bases(sortie: str) -> list[tuple[str, int]]:
    bases = []
    for ligne in (sortie or "").replace("\r", "").splitlines():
        nom, _, taille = ligne.strip().partition("|")
        if nom and taille.strip().isdigit():
            bases.append((nom, int(taille.strip())))
    return bases


def build_diagnostic_cmd(projet: str) -> str:
    """Après un échec : `n|<nombre de conteneurs de la copie>`, puis
    `oom|<conteneur>` pour chacun arrêté par sa limite de mémoire."""
    if not est_projet_test(projet):
        raise ValueError(f"« {projet} » n'est pas un projet de test")
    filtre = shlex.quote(f"label=com.docker.compose.project={projet}")
    fmt = shlex.quote("{{.Name}}|{{.State.OOMKilled}}")
    return (f"I=$(docker ps -aq --filter {filtre}); "
            'echo "n|$(printf \'%s\' "$I" | grep -c .)"; '
            f'[ -z "$I" ] || docker inspect -f {fmt} $I | '
            "awk -F'|' '$2 == \"true\" { sub(\"^/\", \"\", $1); print \"oom|\" $1 }'")


def lire_diagnostic(sortie: str) -> tuple[int, list[str]]:
    """(nombre de conteneurs, -1 si illisible ; conteneurs tués faute de mémoire)."""
    nombre, oom = -1, []
    for ligne in (sortie or "").replace("\r", "").splitlines():
        cle, _, valeur = ligne.strip().partition("|")
        if cle == "n" and valeur.isdigit():
            nombre = int(valeur)
        elif cle == "oom" and valeur:
            oom.append(valeur)
    return nombre, oom


def build_journaux_cmd(projet: str, stack: Stack, surcharge: str) -> str:
    """Les dernières lignes de chaque conteneur de la copie, après un échec."""
    return f"{_compose_essai(projet, stack, surcharge)} logs --no-color --tail 25 2>&1"


def build_nettoyage_cmd(projet: str) -> str:
    """Détruit la copie : tout objet Docker qui porte l'étiquette du projet de
    test (conteneurs d'abord, puis volumes et réseau).

    Volontairement SANS Docker Compose : un `down` sans fichier irait chercher
    un compose.yaml dans le dossier courant ou ses parents, et pourrait viser
    un volume qu'un autre projet nomme lui-même. Ici, seule l'étiquette compte,
    et seulement celle du projet de test (garde `est_projet_test`), jamais un
    nom approché. Code 0 seulement si plus rien du projet n'existe à la fin."""
    if not est_projet_test(projet):
        raise ValueError(
            f"nettoyage refusé : « {projet} » n'est pas un projet de test "
            f"(préfixe attendu : {PREFIXE_PROJET_TEST})")
    filtre = shlex.quote(f"label=com.docker.compose.project={projet}")
    return (
        f"docker ps -aq --filter {filtre} | xargs -r docker rm -f >/dev/null; "
        f"docker volume ls -q --filter {filtre} | xargs -r docker volume rm >/dev/null; "
        f"docker network ls -q --filter {filtre} | xargs -r docker network rm >/dev/null; "
        f"R=$( {{ docker ps -aq --filter {filtre}; docker volume ls -q --filter {filtre}; "
        f"docker network ls -q --filter {filtre}; }} ); "
        "[ -z \"$R\" ] || { echo 'Des éléments de la copie de test restent sur le serveur.' >&2; "
        "exit 1; }"
    )


def build_effacer_surcharge_cmd(dossier: str, surcharge: str) -> str:
    """Le fichier de surcharge puis son dossier (vide) : ni `rm -r`, ni joker."""
    if posixpath.dirname(surcharge) != posixpath.normpath(dossier):
        raise ValueError("la surcharge doit être dans son dossier de travail")
    return (f"rm -f -- {shlex.quote(surcharge)}; "
            f"rmdir -- {shlex.quote(dossier)} 2>/dev/null; true")


# ============================================================================
#                       RESTES D'UN TEST PRÉCÉDENT
# ============================================================================
def build_restes_cmd() -> str:
    """Noms des projets compose présents sur le serveur (conteneurs, volumes,
    réseaux), puis, pour chaque projet de test : `actif|<projet>` si un
    processus du serveur y travaille encore (test en cours, peut-être depuis
    un autre PC), `filet|<projet>` si son nettoyage automatique tourne."""
    fmt = shlex.quote('{{.Label "com.docker.compose.project"}}')
    script = (
        f"L=$({{ docker ps -a --format {fmt}; docker volume ls --format {fmt}; "
        f"docker network ls --format {fmt}; }} 2>/dev/null | sort -u); "
        "printf '%s\\n' \"$L\"; A=$(ps -ww -eo args= 2>/dev/null); "
        f'for p in $L; do case "$p" in {PREFIXE_PROJET_TEST}*) ;; *) continue;; esac; '
        f'printf \'%s\\n\' "$A" | P="$p" {_awk_actif()} && echo "actif|$p"; '
        f'printf \'%s\\n\' "$A" | T="{MARQUE_FILET}$p" '
        "awk '$NF == ENVIRON[\"T\"] { f = 1 } END { exit !f }' && echo \"filet|$p\"; done"
    )
    return f"sh -c {shlex.quote(script)}"


def lire_etat_restes(sortie: str) -> dict:
    """{projet: {"actif": bool, "filet": bool}} pour chaque projet de test resté."""
    etats = {p: {"actif": False, "filet": False} for p in lire_restes(sortie)}
    for ligne in (sortie or "").replace("\r", "").splitlines():
        cle, _, projet = ligne.strip().partition("|")
        if cle in ("actif", "filet") and projet in etats:
            etats[projet][cle] = True
    return etats


def lire_restes(sortie: str) -> list[str]:
    """Les projets de test laissés par un test interrompu (garde stricte)."""
    return sorted({l.strip() for l in (sortie or "").replace("\r", "").splitlines()
                   if est_projet_test(l.strip())})


# ============================================================================
#                          PLACE ET VERSION
# ============================================================================
def build_place_cmd(paquet: str) -> str:
    """Deux nombres : taille du paquet, place libre sur le disque de Docker."""
    script = (
        f"stat -c %s -- {shlex.quote(paquet)} || exit 1; "
        "D=$(docker info -f '{{.DockerRootDir}}' 2>/dev/null); [ -n \"$D\" ] || D=/var/lib/docker; "
        "df -PB1 -- \"$D\" | awk 'NR==2 { print $4 }'"
    )
    return f"sh -c {shlex.quote(script)}"


def place_suffisante(sortie: str) -> tuple[bool, int, int]:
    """(assez de place ?, octets demandés, octets libres) ; illisible → refus."""
    nombres = [l.strip() for l in (sortie or "").splitlines() if l.strip()]
    if len(nombres) < 2 or not nombres[0].isdigit() or not nombres[1].isdigit():
        return False, 0, 0
    besoin = int(nombres[0]) * 2 + MARGE_PLACE_OCTETS
    libre = int(nombres[1])
    return libre >= besoin, besoin, libre


CMD_VERSION_COMPOSE = "docker compose version --short"


def version_compose_suffisante(sortie: str) -> tuple[bool, str]:
    """(assez récente ?, version lue) ; `v2.29.7` ou `2.29.7-desktop.1`."""
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", sortie or "")
    if not m:
        return False, (sortie or "").strip()
    version = tuple(int(x) for x in m.groups())
    return version >= VERSION_COMPOSE_MINIMALE, ".".join(m.groups())


# ============================================================================
#                                 VERDICT
# ============================================================================
def taille_lisible(octets: int) -> str:
    valeur = float(max(octets, 0))
    for unite in ("o", "Kio", "Mio", "Gio", "Tio"):
        if valeur < 1024 or unite == "Tio":
            texte = f"{valeur:.0f}" if unite == "o" else f"{valeur:.1f}".replace(".", ",")
            return f"{texte} {unite}"
        valeur /= 1024
    return f"{octets} o"


def verdict(resultats: dict) -> tuple[str, list[str]]:
    """(niveau « ok » / « warning » / « danger », lignes du verdict).

    `resultats` : `demarree` (bool), `echec` (str), `http` (code, 0 = pas de
    réponse, None = pas sondé), `fichiers` ((nombre, Kio) ou None), `bases`
    ([(nom, octets)] ou None), `nextcloud` (texte ou None), `reserves`
    ([str]), `nettoyee` (bool)."""
    lignes: list[str] = []
    reserves = list(resultats.get("reserves") or [])
    echec = resultats.get("echec") or ""
    oom = resultats.get("oom") or []
    if resultats.get("disparue"):
        # Supprimée pendant le test (depuis un autre PC, ou nettoyage
        # automatique) : la sauvegarde n'est pas en cause.
        lignes.append("✖ Test non concluant : la copie a été supprimée pendant le test "
                      "(depuis un autre PC, ou par le nettoyage automatique). Cela ne dit "
                      "rien de la sauvegarde : relancez le test.")
        niveau = "danger"
    elif oom:
        lignes.append("✖ Test non concluant : " + ", ".join(oom) + " a manqué de mémoire "
                      "(la copie a une limite, pour protéger la vraie application). Cela ne "
                      "dit rien de la sauvegarde : relancez le test quand le serveur est "
                      "moins chargé.")
        niveau = "danger"
    elif not resultats.get("demarree"):
        lignes.append("✖ L'application n'a PAS redémarré avec cette sauvegarde"
                      + (f" : {echec}" if echec else "."))
        niveau = "danger"
    else:
        niveau = "ok"
        lignes.append("✔ L'application a redémarré à part avec les données de la sauvegarde.")
        http = resultats.get("http")
        if http is None:
            reserves.append("l'application n'a pas de port web connu : sa réponse n'a pas "
                            "été vérifiée.")
        elif http == 0:
            niveau = "danger"
            lignes.append("✖ Elle ne répond pas sur son port web.")
        elif http >= 500:
            niveau = "danger"
            lignes.append(f"✖ Elle répond, mais par une erreur (code {http}).")
        elif http < 400 or http in (401, 403):
            lignes.append(f"✔ Elle répond sur son port web (code {http}).")
        else:
            # 400, 404, 421… : le serveur web tourne, mais refuse la demande.
            # Souvent le nom d'accès (la copie est interrogée par le nom de
            # son service, pas par votre adresse habituelle) : un indice,
            # pas une preuve que l'application marche.
            if niveau == "ok":
                niveau = "warning"
            lignes.append(
                f"⚠ Son serveur web répond, mais refuse la demande (code {http}). Souvent "
                "parce que la copie est appelée par un autre nom que votre adresse "
                "habituelle : vérifiez le jour d'une vraie restauration.")
        fichiers = resultats.get("fichiers")
        if fichiers is not None:
            nombre, kio = fichiers
            if nombre <= 0:
                niveau = "danger"
                lignes.append("✖ Aucun fichier retrouvé dans les dossiers sauvegardés.")
            else:
                lignes.append(f"✔ {nombre} fichier(s) retrouvé(s), "
                              f"{taille_lisible(kio * 1024)}.")
        bases = resultats.get("bases")
        if bases is not None:
            if not bases:
                niveau = "danger"
                lignes.append("✖ La base de données de la copie est vide.")
            else:
                total = sum(t for _n, t in bases)
                lignes.append(f"✔ Base de données : {len(bases)} base(s), "
                              f"{taille_lisible(total)}.")
        nextcloud = resultats.get("nextcloud")
        if nextcloud:
            if nextcloud.startswith("✔"):
                lignes.append(nextcloud)
            else:
                niveau = "danger"
                lignes.append(nextcloud)
        if echec and niveau == "ok":
            niveau = "warning"
            lignes.append(f"⚠ {echec}")
    if reserves:
        if niveau == "ok":
            niveau = "warning"
        lignes.append("Ce que la copie ne reproduit pas :")
        lignes += [f"  • {r}" for r in reserves]
    if not resultats.get("nettoyee", True):
        lignes.append("⚠ La copie de test n'a pas pu être entièrement supprimée : relancez un "
                      "test complet, il proposera de la nettoyer.")
    lignes.append(
        "Ce test prouve que la sauvegarde remet l'application en marche. Il ne remplace "
        "pas un coup d'œil à vos données le jour d'une vraie restauration.")
    return niveau, lignes
