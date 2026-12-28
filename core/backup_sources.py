"""core/backup_sources.py — registre des sources de sauvegarde (brique 17).

Pur et testable (aucun Qt), calqué sur `pg_accounts.py`. Le serveur héberge
plusieurs stacks, chacune avec ses fichiers et/ou son conteneur Postgres dédié :
une **source** correspond à une application et porte des composantes
optionnelles — maintenance nommée (`nextcloud_occ`), archive tar de chemins
dans un conteneur, dump global (`pg_dumpall`) d'un cluster via un compte de la
brique 11. Exécution d'une source : maintenance ON → archive → dump →
maintenance OFF, pour que fichiers et base soient capturés dans la même fenêtre.

Le registre vit dans `backup_sources.json` **par profil** (brique 16), protégé
via `core/fichiers_proteges` (brique 18). AUCUN secret n'y figure : la base
référence un compte de `pg_accounts.json`, dont le mot de passe éventuel vit
dans le coffre ou dans l'environnement du conteneur (`mdp_env`).

**Déclaration à l'installation, pas de migration aveugle (revu le 25/08/2026).**
Un profil neuf démarre avec la seule source « configuration » (brique 30) —
plus de création automatique de sources « nextcloud »/« postgres » à partir
d'anciennes clés de config dont les défauts sont non vides même quand rien
n'est installé (c'était le trou signalé par Yannis : deux sources fantômes
pour un profil vierge, pendant que rien n'existait pour listmonk ou File
Browser). `declarer_source` est le chemin actuel : appelée par une étape
`type="speciale"` du parcours concerné, au moment où l'application vient
RÉELLEMENT d'être installée — idempotente, elle ne touche jamais une source
déjà déclarée (l'utilisateur a pu la modifier depuis).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from core import backup_config
from core.fichiers_proteges import ecrire_json, lire_json
from core.pg_accounts import slug_depuis, trouver as trouver_compte
from core.postgres_admin import ENV_NAME_RE

# Un identifiant de source est un slug simple : il devient le sous-dossier de la
# destination (`<destination>/<id>/`) et un morceau de motif de rétention.
_SLUG_RE = re.compile(r"[a-z0-9-]+")

# Cas de maintenance NOMMÉS uniquement : aucune commande pré/post libre (elle
# tournerait en root depuis le cron). Vide = pas de maintenance.
MAINTENANCES = ("", "nextcloud_occ")

# Rétentions par défaut d'une source créée à la main : les dumps sont petits et
# se gardent plus longtemps que les archives (décision 6 de la brique 17).
RETENTION_ARCHIVE_DEFAUT = 2
RETENTION_BASE_DEFAUT = 6

# Base historique du `tar -C` (brique 44, phase B) : héritée de Nextcloud, seul
# cas avant la généralisation du sélecteur de montages. Reste le défaut d'une
# `ArchiveSpec` sans `base` explicite — un JSON écrit avant cette brique migre
# donc SANS modification de comportement.
BASE_TAR_DEFAUT = "/var/www/html"

# Deux façons de produire l'archive d'un conteneur (23/09/2026) :
#   * `exec`  — historique : `docker exec <conteneur> tar czf -`, à chaud, avec
#     le tar de L'IMAGE de l'application ;
#   * `arret` — à froid : le conteneur est arrêté le temps de l'archive, qui est
#     faite par un conteneur jetable (`--volumes-from`) portant le tar GNU, avec
#     les attributs étendus (xattrs). Né d'OpenCloud : son stockage range ses
#     métadonnées (identifiants de fichiers et d'espaces) dans les xattrs, que
#     le tar BusyBox de son image perdait SANS erreur — archive « réussie »,
#     restauration inutilisable — et sa doc exige l'instance arrêtée.
MODES_ARCHIVE = ("exec", "arret")


@dataclass
class ArchiveSpec:
    """Composante « archive » : tar de chemins DANS un conteneur.

    `chemins` est la liste des chemins relatifs à archiver, au format champ
    libre « config data » (découpé par `shlex` au moment de construire la
    commande, comme le champ historique `nextcloud_backup_paths`). `base` est
    le dossier du `tar -C` : les chemins lui sont relatifs. Généralisé en
    brique 44 (phase B) pour qu'une source sur un conteneur qui ne suit pas le
    patron Nextcloud (`/var/www/html`) puisse quand même archiver ses montages
    tels quels, sans détourner leurs chemins réels. `mode` : voir
    `MODES_ARCHIVE`.
    """

    conteneur: str
    chemins: str = "config data"
    base: str = BASE_TAR_DEFAUT
    mode: str = "exec"


@dataclass
class ArchiveHoteSpec:
    """Composante « archive de chemins hôte » (brique 30) : tar CÔTÉ SERVEUR.

    Sauvegarde la configuration du serveur — fichiers système choisis, listés
    dans `chemins` (ex. `/etc/fstab`) — directement depuis l'hôte, pas dans un
    conteneur. `stacks_dir` (25/08/2026) ajoute en plus les composes/`.env`
    trouvés sous ce dossier : à la différence de `chemins`, ce n'est PAS un
    dossier archivé en entier — seuls les noms de
    `core.backup_config.NOMS_FICHIERS_STACK` y sont retenus, quel que soit le
    nom que chaque application donne à SON dossier de données. `exclusions`
    reste une défense en profondeur pour `chemins` (voir `core.backup_config`).
    `inventaire` ajoute un état des lieux généré (docker ps, images, df…).
    ⚠️ L'archive contient des secrets (`.env`).
    """

    chemins: list[str]
    exclusions: list[str]
    inventaire: bool = True
    stacks_dir: str = ""


@dataclass
class BaseSpec:
    """Composante « base » : un conteneur Postgres + un compte de la brique 11.

    Le dump est un `pg_dumpall` du cluster : chaque application ayant son
    cluster dédié, le dump global couvre sa base ET ses rôles. `compte` vide =
    rôle par défaut du conteneur (`${POSTGRES_USER:-postgres}`).
    """

    conteneur: str
    compte: str = ""


@dataclass
class BaseMariaSpec:
    """Composante « base MariaDB » : un conteneur, dump `--all-databases` (brique 48).

    MariaDB n'a pas ici de registre de comptes (jumeau de `pg_accounts.py`) :
    chaque stack de ce catalogue a un unique conteneur MariaDB, dédié à une
    seule application, avec un rôle root dont le mot de passe vit DÉJÀ dans
    l'environnement du conteneur (`mdp_env`, ex. `MYSQL_ROOT_PASSWORD` injectée
    par le compose) — un registre séparé n'ajouterait rien qu'un champ ne
    couvre déjà. Le dump est TOUJOURS l'instance entière (`mariadb-dump
    --all-databases`) : sélectionner une base n'a pas de sens quand le
    conteneur n'en héberge qu'une.
    """

    conteneur: str
    user: str = "root"
    mdp_env: str = "MYSQL_ROOT_PASSWORD"


@dataclass
class BaseMongoSpec:
    """Composante « base MongoDB » : un conteneur, dump `mongodump --archive --gzip` (brique 54).

    Jumelle de `BaseMariaSpec` : chaque conteneur MongoDB de ce catalogue est un
    serveur dédié à une seule application, avec un unique compte administrateur
    dont le mot de passe vit DÉJÀ dans l'environnement du conteneur (`mdp_env`,
    ex. `MONGO_INITDB_ROOT_PASSWORD` injectée par le compose). `auth_db` est la
    base d'authentification de ce compte (`admin`, celle où l'image officielle
    crée le compte root). Le dump est TOUJOURS l'instance entière (`--archive`,
    sans `--db`) : chaque conteneur de ce catalogue n'héberge qu'une seule base
    applicative.
    """

    conteneur: str
    user: str = "admin"
    mdp_env: str = "MONGO_INITDB_ROOT_PASSWORD"
    auth_db: str = "admin"


@dataclass
class BaseRedisSpec:
    """Composante « base Redis » : un conteneur, dump via `SAVE` + RDB (brique 55).

    Redis n'a pas d'outil de dump séparé comme `pg_dump`/`mariadb-dump`/
    `mongodump` : la sauvegarde standard EST le fichier RDB que le serveur
    écrit lui-même (`SAVE`, synchrone — voir `build_redis_dump_cmd`).
    `mdp_env` est optionnel et VIDE par défaut : contrairement à MariaDB/
    MongoDB, l'image officielle Redis n'expose pas son mot de passe
    (`--requirepass`) dans une variable d'environnement du conteneur — ça
    dépend entièrement de la façon dont le conteneur a été déployé. Vide =
    Redis interrogé SANS authentification (cas par défaut de l'image
    officielle, sans `--requirepass`). `chemin_rdb` est l'emplacement du
    fichier RDB DANS le conteneur (« /data/dump.rdb », la convention par
    défaut de l'image officielle : `WORKDIR /data`).
    """

    conteneur: str
    mdp_env: str = ""
    chemin_rdb: str = "/data/dump.rdb"


@dataclass
class BaseInfluxSpec:
    """Composante « base InfluxDB » : un conteneur, dump `influx backup` (brique 55).

    `influx backup` (CLI v2) écrit dans un DOSSIER, pas sur stdout — le dossier
    est produit DANS le conteneur puis compressé en tar (voir
    `build_influx_backup_cmd`, jumeau du patron de
    `core.backup_config.build_archive_config_cmd`). `token_env` est le nom de
    la variable d'environnement DU CONTENEUR portant le jeton d'accès complet
    (« DOCKER_INFLUXDB_INIT_ADMIN_TOKEN », injectée par le compose depuis le
    `.env`) — jamais saisi ni stocké ici. Toujours l'instance ENTIÈRE (aucun
    `--org`/`--bucket`) : chaque conteneur de ce catalogue n'héberge qu'une
    seule application.
    """

    conteneur: str
    token_env: str = "DOCKER_INFLUXDB_INIT_ADMIN_TOKEN"


@dataclass
class SourceSauvegarde:
    """Une application à sauvegarder (composantes optionnelles, aucun secret)."""

    id: str
    libelle: str
    auto: bool = False
    copie_distante: bool = False  # réplication vers le second serveur (brique 60)
    retention_archive: int = RETENTION_ARCHIVE_DEFAUT
    retention_base: int = RETENTION_BASE_DEFAUT
    maintenance: str = ""
    archive: ArchiveSpec | None = None
    archive_hote: ArchiveHoteSpec | None = None
    base: BaseSpec | None = None
    base_maria: BaseMariaSpec | None = None
    base_mongo: BaseMongoSpec | None = None
    base_redis: BaseRedisSpec | None = None
    base_influx: BaseInfluxSpec | None = None


def backup_sources_json_path(config) -> str:
    """Chemin de `backup_sources.json` dans le dossier de données du profil actif.

    Comme `pg_accounts_json_path` : le registre suit le serveur actif
    (`profils/<id>/`, brique 16). Repli à côté de `config.json` pour une config
    sans profils (tests du socle).
    """
    dossier = getattr(config, "chemin_donnees_profil", None)
    if callable(dossier):
        return os.path.join(dossier(), "backup_sources.json")
    return os.path.join(os.path.dirname(os.path.abspath(config.path)), "backup_sources.json")


# ---------------------------------------------------------- chargement / écriture
def _entier(valeur, defaut: int) -> int:
    try:
        return int(valeur)
    except (ValueError, TypeError):
        return defaut


def _booleen(valeur, defaut: bool = False) -> bool:
    """Lecture tolérante d'une case à cocher du registre.

    L'appli écrit un vrai booléen JSON, mais un fichier retouché à la main peut
    porter « "false" », « "Oui" » ou « 0 » : `bool("false")` vaudrait Vrai.
    On normalise donc le texte (casse, espaces, espaces insécables) avant de
    trancher ; une valeur non reconnue garde le défaut.
    """
    if isinstance(valeur, bool):
        return valeur
    if isinstance(valeur, (int, float)):
        return valeur != 0
    if isinstance(valeur, str):
        texte = valeur.replace("\u00a0", " ").replace("\u202f", " ").strip().casefold()
        if texte in ("true", "vrai", "oui", "yes", "1", "on"):
            return True
        if texte in ("false", "faux", "non", "no", "0", "off", ""):
            return False
    return defaut


def depuis_dict(item) -> SourceSauvegarde | None:
    """Une entrée JSON → `SourceSauvegarde` (None si l'entrée n'est pas un objet).

    Extraite de `charger` (brique 74) pour être réutilisable telle quelle par
    le **manifeste d'un paquet d'application** (`core/paquet_app.py`), qui
    transporte une source d'un serveur à l'autre : le format du registre ET
    celui du manifeste ne peuvent ainsi pas diverger — c'est le même code qui
    lit les deux. Tolérante par construction (valeurs manquantes = défauts),
    comme l'était le corps de boucle d'origine.
    """
    if not isinstance(item, dict):
        return None
    archive = None
    raw_archive = item.get("archive")
    if isinstance(raw_archive, dict):
        archive = ArchiveSpec(
            conteneur=str(raw_archive.get("conteneur", "")),
            chemins=str(raw_archive.get("chemins", "") or "config data"),
            base=str(raw_archive.get("base") or BASE_TAR_DEFAUT),
            mode=str(raw_archive.get("mode") or "exec"),
        )
    archive_hote = None
    raw_hote = item.get("archive_hote")
    if isinstance(raw_hote, dict):
        archive_hote = ArchiveHoteSpec(
            chemins=[str(c) for c in raw_hote.get("chemins", []) if str(c)],
            exclusions=[str(e) for e in raw_hote.get("exclusions", []) if str(e)],
            inventaire=bool(raw_hote.get("inventaire", True)),
            stacks_dir=str(raw_hote.get("stacks_dir") or ""),
        )
    base = None
    raw_base = item.get("base")
    if isinstance(raw_base, dict):
        base = BaseSpec(
            conteneur=str(raw_base.get("conteneur", "")),
            compte=str(raw_base.get("compte") or ""),
        )
    base_maria = None
    raw_maria = item.get("base_maria")
    if isinstance(raw_maria, dict):
        base_maria = BaseMariaSpec(
            conteneur=str(raw_maria.get("conteneur", "")),
            user=str(raw_maria.get("user") or "root"),
            mdp_env=str(raw_maria.get("mdp_env") or "MYSQL_ROOT_PASSWORD"),
        )
    base_mongo = None
    raw_mongo = item.get("base_mongo")
    if isinstance(raw_mongo, dict):
        base_mongo = BaseMongoSpec(
            conteneur=str(raw_mongo.get("conteneur", "")),
            user=str(raw_mongo.get("user") or "admin"),
            mdp_env=str(raw_mongo.get("mdp_env") or "MONGO_INITDB_ROOT_PASSWORD"),
            auth_db=str(raw_mongo.get("auth_db") or "admin"),
        )
    base_redis = None
    raw_redis = item.get("base_redis")
    if isinstance(raw_redis, dict):
        base_redis = BaseRedisSpec(
            conteneur=str(raw_redis.get("conteneur", "")),
            mdp_env=str(raw_redis.get("mdp_env") or ""),
            chemin_rdb=str(raw_redis.get("chemin_rdb") or "/data/dump.rdb"),
        )
    base_influx = None
    raw_influx = item.get("base_influx")
    if isinstance(raw_influx, dict):
        base_influx = BaseInfluxSpec(
            conteneur=str(raw_influx.get("conteneur", "")),
            token_env=str(raw_influx.get("token_env") or "DOCKER_INFLUXDB_INIT_ADMIN_TOKEN"),
        )
    return SourceSauvegarde(
        id=str(item.get("id", "")),
        libelle=str(item.get("libelle", "")),
        auto=_booleen(item.get("auto"), False),
        copie_distante=_booleen(item.get("copie_distante"), False),
        retention_archive=_entier(item.get("retention_archive"), RETENTION_ARCHIVE_DEFAUT),
        retention_base=_entier(item.get("retention_base"), RETENTION_BASE_DEFAUT),
        maintenance=str(item.get("maintenance") or ""),
        archive=archive,
        archive_hote=archive_hote,
        base=base,
        base_maria=base_maria,
        base_mongo=base_mongo,
        base_redis=base_redis,
        base_influx=base_influx,
    )


def en_dict(s: SourceSauvegarde) -> dict:
    """`SourceSauvegarde` → entrée JSON. Jumelle exacte de `depuis_dict`.

    AUCUN secret : une composante base ne porte qu'un NOM de variable
    d'environnement (`mdp_env`), jamais sa valeur — c'est ce qui autorise ce
    même dictionnaire à voyager dans le manifeste d'un paquet (brique 74).
    """
    item: dict = {
        "id": s.id,
        "libelle": s.libelle,
        "auto": s.auto,
        "copie_distante": s.copie_distante,
        "retention_archive": s.retention_archive,
        "retention_base": s.retention_base,
        "maintenance": s.maintenance or "",
    }
    if s.archive is not None:
        item["archive"] = {
            "conteneur": s.archive.conteneur,
            "chemins": s.archive.chemins or "config data",
            "base": s.archive.base or BASE_TAR_DEFAUT,
        }
        # Écrit seulement hors défaut : un registre (ou un manifeste de paquet)
        # sans archive à froid reste octet pour octet celui d'avant ce champ.
        if s.archive.mode and s.archive.mode != "exec":
            item["archive"]["mode"] = s.archive.mode
    if s.archive_hote is not None:
        item["archive_hote"] = {
            "chemins": list(s.archive_hote.chemins),
            "exclusions": list(s.archive_hote.exclusions),
            "inventaire": s.archive_hote.inventaire,
            "stacks_dir": s.archive_hote.stacks_dir,
        }
    if s.base is not None:
        item["base"] = {"conteneur": s.base.conteneur, "compte": s.base.compte or ""}
    if s.base_maria is not None:
        item["base_maria"] = {
            "conteneur": s.base_maria.conteneur,
            "user": s.base_maria.user or "root",
            "mdp_env": s.base_maria.mdp_env or "MYSQL_ROOT_PASSWORD",
        }
    if s.base_mongo is not None:
        item["base_mongo"] = {
            "conteneur": s.base_mongo.conteneur,
            "user": s.base_mongo.user or "admin",
            "mdp_env": s.base_mongo.mdp_env or "MONGO_INITDB_ROOT_PASSWORD",
            "auth_db": s.base_mongo.auth_db or "admin",
        }
    if s.base_redis is not None:
        item["base_redis"] = {
            "conteneur": s.base_redis.conteneur,
            "mdp_env": s.base_redis.mdp_env or "",
            "chemin_rdb": s.base_redis.chemin_rdb or "/data/dump.rdb",
        }
    if s.base_influx is not None:
        item["base_influx"] = {
            "conteneur": s.base_influx.conteneur,
            "token_env": s.base_influx.token_env or "DOCKER_INFLUXDB_INIT_ADMIN_TOKEN",
        }
    return item


def charger(path: str) -> list[SourceSauvegarde]:
    """Charge les sources depuis un JSON. Fichier absent/illisible → liste vide."""
    data = lire_json(path)
    if not isinstance(data, list):
        return []
    sources = [depuis_dict(item) for item in data]
    return [s for s in sources if s is not None]


def enregistrer(path: str, sources: list[SourceSauvegarde]) -> None:
    """Écrit les sources dans un JSON (protégé, brique 18). Aucun secret n'y figure."""
    ecrire_json(path, [en_dict(s) for s in sources])


def conteneurs_requis(source: SourceSauvegarde) -> list[str]:
    """Noms de conteneur référencés par une source, dédupliqués, dans l'ordre.

    Écrite d'abord dans `couverture_sauvegarde.py` (briques 53/67), remontée
    ici (brique 74) parce que trois appelants la veulent maintenant — dont
    l'export d'un paquet d'application, qui doit inspecter ces conteneurs.
    C'est une propriété de la source : sa place est auprès d'elle.

    `archive_hote` n'y figure pas : elle archive des chemins de l'hôte, sans
    conteneur — une source qui n'a QU'elle rend donc une liste vide.
    """
    noms: list[str] = []
    composantes = (
        source.archive, source.base, source.base_maria,
        source.base_mongo, source.base_redis, source.base_influx,
    )
    for composante in composantes:
        if composante is not None and composante.conteneur and composante.conteneur not in noms:
            noms.append(composante.conteneur)
    return noms


def trouver(sources: list[SourceSauvegarde], source_id: str) -> SourceSauvegarde | None:
    """Retourne la source d'identifiant donné, ou None (id vide → None)."""
    if not source_id:
        return None
    for source in sources:
        if source.id == source_id:
            return source
    return None


# ---------------------------------------------------------------- validation
def valider(sources: list[SourceSauvegarde], comptes) -> list[str]:
    """Valide une liste de sources. Retourne les erreurs (français), vide si OK.

    `comptes` : les PgAccount de la brique 11, pour vérifier que le compte
    référencé par une composante base existe encore.
    """
    erreurs: list[str] = []
    vus: dict[str, int] = {}

    for index, source in enumerate(sources):
        etiquette = source.libelle.strip() or source.id.strip() or f"n°{index + 1}"
        prefixe = f"Source « {etiquette} »"

        if not source.id or not _SLUG_RE.fullmatch(source.id):
            erreurs.append(
                f"{prefixe} : l'identifiant doit être un slug [a-z0-9-] non vide "
                "(il devient le sous-dossier des sauvegardes)."
            )
        else:
            vus[source.id] = vus.get(source.id, 0) + 1

        if not source.libelle.strip():
            erreurs.append(f"{prefixe} : le libellé est obligatoire.")

        if (
            source.archive is None and source.archive_hote is None
            and source.base is None and source.base_maria is None
            and source.base_mongo is None and source.base_redis is None
            and source.base_influx is None
        ):
            erreurs.append(
                f"{prefixe} : au moins une composante est requise "
                "(archive de fichiers, base Postgres, base MariaDB, base MongoDB, "
                "base Redis ou base InfluxDB)."
            )
        if source.archive is not None and source.archive_hote is not None:
            erreurs.append(
                f"{prefixe} : une source porte SOIT une archive de conteneur, "
                "SOIT une archive de chemins hôte (pas les deux)."
            )

        if source.maintenance not in MAINTENANCES:
            erreurs.append(
                f"{prefixe} : maintenance inconnue « {source.maintenance} » "
                "(cas gérés : aucune, nextcloud_occ)."
            )

        if source.archive is not None:
            if not source.archive.conteneur.strip():
                erreurs.append(f"{prefixe} : le conteneur de l'archive est obligatoire.")
            if not source.archive.chemins.strip():
                erreurs.append(f"{prefixe} : indique au moins un chemin à archiver.")
            # Insérée telle quelle dans un `tar -C <base>` : un chemin non absolu
            # rendrait la commande dépendante du répertoire courant du conteneur
            # (indéfini selon l'image), imprévisible plutôt que faux.
            if not source.archive.base.strip().startswith("/"):
                erreurs.append(
                    f"{prefixe} : la base dans le conteneur doit être un chemin "
                    "absolu (ex. /var/www/html)."
                )
            if source.archive.mode not in MODES_ARCHIVE:
                erreurs.append(
                    f"{prefixe} : mode d'archive inconnu « {source.archive.mode} » "
                    "(cas gérés : exec, arret)."
                )
            if source.retention_archive < 1:
                erreurs.append(f"{prefixe} : la rétention des archives doit être ≥ 1.")

        if source.archive_hote is not None:
            if not source.archive_hote.chemins:
                erreurs.append(f"{prefixe} : indique au moins un chemin hôte à archiver.")
            for chemin in source.archive_hote.chemins:
                # Ces chemins sont insérés (quotés) dans une commande tar côté
                # serveur : absolus uniquement, sans « .. » ni espace.
                if not chemin.startswith("/") or ".." in chemin.split("/") or any(
                    c.isspace() for c in chemin
                ):
                    erreurs.append(
                        f"{prefixe} : chemin hôte refusé « {chemin} » "
                        "(absolu, sans « .. » ni espace)."
                    )
            sd = source.archive_hote.stacks_dir
            if sd and (
                not sd.startswith("/") or ".." in sd.split("/")
                or any(c.isspace() for c in sd)
            ):
                erreurs.append(
                    f"{prefixe} : dossier des stacks refusé « {sd} » "
                    "(absolu, sans « .. » ni espace)."
                )
            if not source.archive_hote.exclusions:
                erreurs.append(
                    f"{prefixe} : les exclusions sont obligatoires (sans elles, "
                    "l'archive embarquerait les données applicatives)."
                )
            if source.retention_archive < 1:
                erreurs.append(f"{prefixe} : la rétention des archives doit être ≥ 1.")

        if source.base is not None:
            if not source.base.conteneur.strip():
                erreurs.append(f"{prefixe} : le conteneur Postgres est obligatoire.")
            if source.retention_base < 1:
                erreurs.append(f"{prefixe} : la rétention des dumps doit être ≥ 1.")
            if source.base.compte and trouver_compte(comptes, source.base.compte) is None:
                erreurs.append(
                    f"{prefixe} : le compte Postgres « {source.base.compte} » "
                    "n'existe plus (page Sauvegardes → Gérer les comptes)."
                )

        if source.base_maria is not None:
            if not source.base_maria.conteneur.strip():
                erreurs.append(f"{prefixe} : le conteneur MariaDB est obligatoire.")
            if source.base_maria.mdp_env and not ENV_NAME_RE.fullmatch(source.base_maria.mdp_env):
                erreurs.append(
                    f"{prefixe} : « {source.base_maria.mdp_env} » n'est pas un nom de "
                    "variable d'environnement valide (lettres, chiffres et _, sans espace)."
                )
            if source.retention_base < 1:
                erreurs.append(f"{prefixe} : la rétention des dumps doit être ≥ 1.")

        if source.base_mongo is not None:
            if not source.base_mongo.conteneur.strip():
                erreurs.append(f"{prefixe} : le conteneur MongoDB est obligatoire.")
            if source.base_mongo.mdp_env and not ENV_NAME_RE.fullmatch(source.base_mongo.mdp_env):
                erreurs.append(
                    f"{prefixe} : « {source.base_mongo.mdp_env} » n'est pas un nom de "
                    "variable d'environnement valide (lettres, chiffres et _, sans espace)."
                )
            if source.retention_base < 1:
                erreurs.append(f"{prefixe} : la rétention des dumps doit être ≥ 1.")

        if source.base_redis is not None:
            if not source.base_redis.conteneur.strip():
                erreurs.append(f"{prefixe} : le conteneur Redis est obligatoire.")
            if source.base_redis.mdp_env and not ENV_NAME_RE.fullmatch(source.base_redis.mdp_env):
                erreurs.append(
                    f"{prefixe} : « {source.base_redis.mdp_env} » n'est pas un nom de "
                    "variable d'environnement valide (lettres, chiffres et _, sans espace)."
                )
            if not source.base_redis.chemin_rdb.strip().startswith("/"):
                erreurs.append(
                    f"{prefixe} : le chemin du fichier RDB doit être un chemin absolu "
                    "(ex. /data/dump.rdb)."
                )
            if source.retention_base < 1:
                erreurs.append(f"{prefixe} : la rétention des dumps doit être ≥ 1.")

        if source.base_influx is not None:
            if not source.base_influx.conteneur.strip():
                erreurs.append(f"{prefixe} : le conteneur InfluxDB est obligatoire.")
            if source.base_influx.token_env and not ENV_NAME_RE.fullmatch(
                source.base_influx.token_env
            ):
                erreurs.append(
                    f"{prefixe} : « {source.base_influx.token_env} » n'est pas un nom de "
                    "variable d'environnement valide (lettres, chiffres et _, sans espace)."
                )
            if source.retention_base < 1:
                erreurs.append(f"{prefixe} : la rétention des dumps doit être ≥ 1.")

    for id_source, n in vus.items():
        if n > 1:
            erreurs.append(
                f"L'identifiant « {id_source} » est utilisé par plusieurs sources "
                "(il doit être unique)."
            )

    return erreurs


# ---------------------------------------------------------------- déclaration
def source_configuration_defaut(config) -> SourceSauvegarde:
    """La source « Configuration du serveur » (brique 30), créée d'office.

    `auto=True` et rétention élevée : ces archives font quelques mégaoctets et
    personne ne doit avoir à y penser pour en bénéficier — c'était le trou de
    sauvegarde que cette source comble (composes + `.env` de `/opt/stacks`,
    retenus par NOM via `stacks_dir` — quel que soit le nom du dossier de
    données de chaque application, voir `core.backup_config`).
    """
    return SourceSauvegarde(
        id=backup_config.SOURCE_CONFIGURATION_ID,
        libelle=backup_config.SOURCE_CONFIGURATION_LIBELLE,
        auto=True,
        retention_archive=backup_config.RETENTION_CONFIGURATION_DEFAUT,
        retention_base=backup_config.RETENTION_CONFIGURATION_DEFAUT,
        archive_hote=ArchiveHoteSpec(
            chemins=backup_config.chemins_defaut(),
            exclusions=list(backup_config.EXCLUSIONS_DEFAUT),
            inventaire=True,
            stacks_dir=str(config.get("stacks_dir")) or "/opt/stacks",
        ),
    )


def completer_configuration(config, sources: list[SourceSauvegarde]) -> bool:
    """Ajoute la source « configuration » si elle manque. Vrai si ajoutée.

    Idempotent : un registre qui la contient déjà (même modifiée) n'est pas
    touché — deux migrations successives n'en créent jamais deux.
    """
    if trouver(sources, backup_config.SOURCE_CONFIGURATION_ID) is not None:
        return False
    sources.append(source_configuration_defaut(config))
    return True


def _backup_remote_enabled(config) -> bool:
    try:
        return bool(config.get("backup_remote_enabled"))
    except (KeyError, AttributeError):
        return False


def _migrer_copie_distante(raw, sources: list[SourceSauvegarde], config) -> bool:
    """Un fichier écrit avant la brique 60 n'a pas le champ `copie_distante`.

    S'il répliquait déjà tout (réglage global `backup_remote_enabled` actif,
    brique 59), les sources déjà présentes dans le JSON gagnent
    `copie_distante=True` : sans ça, la migration couperait silencieusement
    une réplication déjà en place. Une source créée après cette brique n'est
    jamais concernée (elle porte déjà le champ, à `False` par défaut — un
    choix explicite, plus un défaut hérité). Vrai si une source a été migrée.
    """
    if not isinstance(raw, list) or not _backup_remote_enabled(config):
        return False
    ids_sans_champ = {
        str(item.get("id", "")) for item in raw
        if isinstance(item, dict) and "copie_distante" not in item
    }
    if not ids_sans_champ:
        return False
    migre = False
    for source in sources:
        if source.id in ids_sans_champ:
            source.copie_distante = True
            migre = True
    return migre


# Recettes d'archive déclarées AVANT le mode `arret` et qui l'exigent : (id,
# chemins, base) exactement tels que les parcours les écrivaient. Une source
# qui ne correspond plus à l'identique (chemins retouchés à la main) n'est pas
# touchée — on ne réécrit pas un choix humain. Doit suivre les recettes
# `mode="arret"` des parcours : tests/test_archive_a_froid.py le vérifie
# (core n'importe pas parcours, d'où cette copie plutôt qu'une dérivation).
_RECETTES_A_FROID = {
    ("opencloud", "etc/opencloud var/lib/opencloud", "/"),
    ("dockge", ".", "/app/data"),
    ("uptime-kuma", ".", "/app/data"),
    ("sftpgo", "srv/sftpgo var/lib/sftpgo", "/"),
    ("npm", "data etc/letsencrypt", "/"),
    ("sftp", "home/fichiers/upload etc/sftp/users.conf "
     "etc/ssh/ssh_host_ed25519_key etc/ssh/ssh_host_rsa_key", "/"),
    ("prowlarr", ".", "/config"),
    ("qbittorrent", ".", "/config"),
    ("sonarr", ".", "/config"),
    ("radarr", ".", "/config"),
    ("bazarr", ".", "/config"),
    ("seerr", ".", "/app/config"),
    ("authelia", ".", "/config"),
    ("pgadmin", ".", "/var/lib/pgadmin"),
    ("vaultwarden", ".", "/data"),
    ("jellyfin", "config", "/"),
    ("navidrome", "data", "/"),
    ("trilium", ".", "/home/node/trilium-data"),
    ("paperless", "data media consume", "/usr/src/paperless"),
    ("pangolin", ".", "/app/config"),
    ("mumble", ".", "/data"),
    ("gotosocial", ".", "/gotosocial/storage"),
    ("minecraft", ".", "/data"),
}


def _migrer_archives_a_froid(sources: list[SourceSauvegarde]) -> bool:
    """Passe en mode `arret` les archives connues pour être inutilisables à chaud.

    Sans elle, une source déclarée avant le 23/09/2026 garderait l'ancienne
    recette (OpenCloud : xattrs perdus ; bases SQLite : copiées pendant
    qu'elles s'écrivent) : `declarer_source` ne réécrit jamais une source
    existante, et c'est voulu. Vrai si une source a été migrée.
    """
    migre = False
    for source in sources:
        arc = source.archive
        if (arc is not None and arc.mode == "exec"
                and (source.id, arc.chemins.strip(), arc.base) in _RECETTES_A_FROID):
            arc.mode = "arret"
            migre = True
    return migre


def _migrer_base_paperless(sources: list[SourceSauvegarde]) -> bool:
    """Ajoute la base `paperless-db` à une source Paperless déclarée sans elle.

    Jusqu'au 23/09/2026, la recette ne couvrait que les fichiers (base crue
    hors de portée — à tort, voir `parcours/catalogue.py`). Le nom de la base
    se déduit de celui de l'application, et SEULEMENT dans les deux formes
    que produit le compose du catalogue : `container_name` respecté
    (`paperless` → `paperless-db`) ou nommage Compose par défaut, service
    `webserver` → service `db` du même projet (`<projet>-webserver-<n>` →
    `<projet>-db-<n>`). Tout autre nom ne se devine pas sans lire le serveur :
    la source reste telle quelle, à compléter dans l'éditeur. Vrai si la
    source a été complétée.
    """
    source = trouver(sources, "paperless")
    if source is None or source.base is not None or source.archive is None:
        return False
    conteneur = source.archive.conteneur
    if conteneur == "paperless":
        base = "paperless-db"
    else:
        m = re.fullmatch(r"(.+)-webserver-(\d+)", conteneur)
        if m is None:
            return False
        base = f"{m.group(1)}-db-{m.group(2)}"
    source.base = BaseSpec(conteneur=base)
    return True


def charger_pour_config(config, comptes) -> list[SourceSauvegarde]:
    """Sources du profil actif ; écrit le fichier au premier accès.

    Un profil sans `backup_sources.json` démarre avec la seule source
    « configuration » (brique 30, toujours pertinente : un compose et un
    `.env` existent dès qu'une stack existe). Les autres sources arrivent par
    `declarer_source`, appelée au moment de l'installation RÉELLE de chaque
    application — jamais par supposition à partir des défauts de `config`
    (`comptes` n'est plus consulté ici depuis le retrait de l'ancienne
    migration ; conservé dans la signature pour ne pas casser les appelants).
    """
    path = backup_sources_json_path(config)
    if os.path.exists(path):
        sources = charger(path)
        # Brique 30 : un registre créé avant elle gagne la source
        # « configuration » au premier accès (une seule fois).
        ajoute = completer_configuration(config, sources)
        # Brique 60 : un registre créé avant elle gagne `copie_distante=True`
        # sur ses sources existantes si la réplication globale était active.
        migre = _migrer_copie_distante(lire_json(path), sources, config)
        # 23/09/2026 : archives à froid (OpenCloud, bases SQLite) et base
        # Paperless ajoutée à sa recette.
        a_froid = _migrer_archives_a_froid(sources)
        paperless = _migrer_base_paperless(sources)
        if ajoute or migre or a_froid or paperless:
            enregistrer(path, sources)
        return sources
    sources: list[SourceSauvegarde] = []
    completer_configuration(config, sources)
    enregistrer(path, sources)
    return sources


def declarer_source(config, comptes, spec: SourceSauvegarde) -> bool:
    """Ajoute `spec` au registre du profil actif si son id est encore absent.

    Appelée par une étape `type="speciale"` de parcours, au moment où
    l'application vient RÉELLEMENT d'être installée (brique 47). Idempotente
    à dessein, comme `completer_configuration` pour la source
    « configuration » : une réinstallation, ou revisiter le parcours, ne doit
    jamais écraser une source que l'utilisateur a modifiée depuis (rétention,
    chemins...). Retourne Vrai si `spec` a été ajoutée, Faux si son id
    existait déjà (rien touché).
    """
    path = backup_sources_json_path(config)
    sources = charger_pour_config(config, comptes)
    if trouver(sources, spec.id) is not None:
        return False
    sources.append(spec)
    enregistrer(path, sources)
    return True


def retirer_source(config, comptes, source_id: str) -> bool:
    """Retire la source `source_id` du registre du profil actif (brique 65).

    Symétrique de `declarer_source`, pour l'onglet « Mes applications » quand une
    source est devenue orpheline (son application n'existe plus). Comme elle :
    effet 100 % local, aucune commande serveur, idempotente — un id absent
    rend Faux sans rien écrire. Retourne Vrai si une source a été retirée.

    **Ne touche à aucun fichier de sauvegarde** : les archives et dumps déjà
    produits par cette source restent sur le serveur. Retirer la déclaration
    arrête seulement de la sauvegarder à l'avenir et de la compter dans les
    règles d'audit — le ménage des fichiers reste un geste séparé et manuel,
    au même titre que dans l'éditeur de sources (`modules/backups.py`).
    """
    path = backup_sources_json_path(config)
    sources = charger_pour_config(config, comptes)
    if trouver(sources, source_id) is None:
        return False
    enregistrer(path, [s for s in sources if s.id != source_id])
    return True
