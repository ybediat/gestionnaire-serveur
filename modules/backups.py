"""modules/backups.py — page « Sauvegardes » (brique 04).

Sauvegardes manuelles de Postgres et de Nextcloud, écrites SUR LE SERVEUR
(redirection shell côté serveur — rien ne transite par le PC), avec l'ancienneté
de la dernière sauvegarde bien visible pour se rappeler d'en refaire une.

L'historique n'est pas stocké côté appli : c'est le listing du dossier serveur
(`find`, dates = mtime) qui fait foi, si bien que l'état est identique depuis le
PC de la maison et celui du bureau.

Conventions respectées (voir CLAUDE.md) :
  * réseau jamais bloquant : tout passe par `ssh.run_async` (+ minuteur de
    progression pour les dumps), `sftp_get` pour le téléchargement ;
  * actions sensibles (dump, suppression, ménage) via `confirm_action` ;
  * les SEULS `rm` de l'appli sont ici, et chaque chemin est vérifié sous
    `backup_dir` (`is_within_backup_dir`) avant exécution ;
  * styles GUSH, dates JJ/MM/AAAA ; démontrable en `--fake`.

Fonctions pures (sans Qt), testées par `tests/test_backups.py` : parsing du
listing, tailles lisibles, noms de fichiers, construction des commandes, niveau
de chip d'ancienneté, rétention, garde `is_within_backup_dir`.

Le module expose `get_page()` : la fenêtre principale le découvre par importlib.
"""
from __future__ import annotations

import base64
import binascii
import fnmatch
import os
import posixpath
import re
import shlex
import time
from collections import namedtuple
from dataclasses import dataclass, replace
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    COLORS, FONT_PT_SECTION, GAP, GAP_SM, apply_button_style_to_widget, get_table_style,
)
from core import backup_config, backup_manifest, backup_sources, paquet_app, pg_accounts
from core import coffre_etat, fraicheur_sauvegarde
from core import etat_applications as ea
from core import programme_serveur
from core.backup_distant import build_lire_etat_envoi_cmd, cible_distante, lire_etat_envoi
from core.coffre_rapatriement import DOSSIER_RAPATRIE
from core.backup_storage import ELAGUER_LOST_FOUND, destination_sauvegarde
from core.fraicheur_sauvegarde import age_days, format_age  # noqa: F401 — réexport
from core.docker_api import (
    build_inspect_mounts_cmd,
    calculer_base_et_chemins,
    chemin_probablement_bruyant,
    parse_docker_mounts,
    parse_docker_ps,
)
# Enveloppe `docker exec` des commandes Postgres : elle vit dans `core/` depuis
# la brique 21, qui en a besoin pour la page Postgres. Les constructeurs de
# sauvegarde ci-dessous restent ici — leurs appelants (restauration,
# planificateur, tests) les importent de ce module et n'ont pas à le savoir.
from core.postgres_admin import (
    ENV_NAME_RE,
    pg_exec as _pg_exec,
    pg_user_flag as _pg_user_flag,
)
from core.maria_admin import maria_exec as _maria_exec
from core.mongo_admin import mongo_exec as _mongo_exec
from core.redis_admin import redis_exec as _redis_exec
from core.influx_admin import influx_exec as _influx_exec
from custom_widgets import SafeComboBox
from ui.helpers import (
    ColonnesAdaptatives,
    FlowLayout,
    StreamConsole,
    ZoneDefilante,
    adapter_dialogue_ecran,
    confirm_action,
    franciser_boutons,
    preparer_sudo,
    show_error,
)
from ui.recharge_differee import RechargeDiffereeMixin
from couverture_sauvegarde import (
    _conteneur_reel,
    calculer_couverture,
    sources_orphelines,
    specs_connues,
)
from modules.mes_applications import DialogueProteger, ListeApplications

# La case « maintenance pendant l'archive » n'existe que si la brique 03 est là.
try:
    from modules.nextcloud import build_occ_cmd
except ImportError:  # pragma: no cover - dépend de la présence de la brique 03
    build_occ_cmd = None

# Destination effective (interne ou disque externe chiffré) — brique 10. Si le
# module n'est pas là, on retombe sur la destination interne classique.
try:
    from modules.disque import (
        build_findmnt_root_cmd,
        build_luksclose_cmd,
        build_luksopen_cmd,
        build_lsblk_cmd,
        # Renommé à l'import : ce module définit plus bas SON `build_mkdir_cmd`
        # (sous-dossiers de backup_dir), qui masquait celui-ci — « Emporter »
        # créait alors le point de montage sans sudo, donc échouait hors root.
        build_mkdir_cmd as build_mkdir_point_montage_cmd,
        build_mount_cmd,
        build_mount_for_user_cmd,
        build_mount_target_free_cmd,
        build_mounted_source_check_cmd,
        build_remount_for_user_cmd,
        build_safe_umount_cmd,
        disk_mount_source,
        disk_mounted_source,
        disk_mountpoint,
        external_disk_candidates,
        human_size as human_disk_size,
        is_disk_encrypted,
        luks_source,
        mapper_path,
        parse_findmnt_source,
        parse_lsblk,
        system_disk_name,
        TransportPicker,
    )
except ImportError:  # pragma: no cover - dépend de la présence de la brique 10
    pass

# Vue minimale d'une destination (compatible avec disque.Destination).
_Dest = namedtuple("_Dest", "dir kind avert check_cmd")

# Catégories toujours affichées, même vides : les sous-dossiers des sources
# déclarées (brique 17) — les autres sous-dossiers découverts (p. ex.
# sauvegardes de « Mes services », brique 07) s'ajoutent après.

# Repli pour les dumps protégés par mot de passe : ceux-ci ont besoin du stdin
# (mot de passe passé via `input_data`), que le chemin `stream()` ne sait pas
# alimenter. Ils restent donc sur `run_async`, avec un plafond très large (le
# chien de garde de progression ne s'applique qu'au chemin `stream()`).
_TIMEOUT_DUMP_STDIN = 6 * 3600  # 6 h

# Contrôle d'intégrité d'une sauvegarde terminée (`gzip -t`, `tar tf`…) : il
# relit le fichier entier SANS rien écrire, et le délai de `run_async` compte
# le SILENCE. Même plafond large que les dumps.
_TIMEOUT_CONTROLE_INTEGRITE = _TIMEOUT_DUMP_STDIN


# ============================================================================
#                          FONCTIONS PURES (testables)
# ============================================================================
@dataclass
class BackupEntry:
    """Un fichier de sauvegarde trouvé par `find` sur le serveur."""

    category: str     # sous-dossier immédiat de backup_dir (postgres, nextcloud…)
    filename: str     # nom du fichier
    path: str         # chemin absolu sur le serveur
    mtime: float      # date de modification (epoch, secondes)
    size: int         # taille en octets


def parse_find_listing(output: str, backup_dir: str) -> list[BackupEntry]:
    """Parse la sortie `find … -printf '%T@|%s|%p\\n'` (`build_find_cmd`).

    Une ligne = `mtime|taille|chemin`. La catégorie est le premier composant du
    chemin sous `backup_dir`. Les lignes vides/illisibles sont ignorées ; le
    résultat est trié par mtime décroissant (le plus récent d'abord).
    """
    base = posixpath.normpath(backup_dir)
    entries: list[BackupEntry] = []
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split("|", 2)
        if len(parts) != 3:
            continue
        mtime_raw, size_raw, path = parts
        path = path.strip()
        try:
            mtime = float(mtime_raw)
            size = int(size_raw)
        except ValueError:
            continue
        if not path:
            continue
        entries.append(
            BackupEntry(
                category=_category_of(path, base),
                filename=posixpath.basename(path),
                path=path,
                mtime=mtime,
                size=size,
            )
        )
    entries.sort(key=lambda e: e.mtime, reverse=True)
    return entries


def group_entries_by_category(
    entries: list[BackupEntry],
) -> list[tuple[str, list[BackupEntry]]]:
    """Regroupe l'historique par type, dans l'ordre du plus récent.

    ``parse_find_listing`` fournit déjà les fichiers du plus récent au plus
    ancien. Conserver l'ordre d'insertion du dictionnaire donne donc des
    groupes classés selon leur sauvegarde la plus récente, et garde ce même
    ordre à l'intérieur de chaque groupe.
    """
    groups: dict[str, list[BackupEntry]] = {}
    for entry in sorted(entries, key=lambda e: e.mtime, reverse=True):
        groups.setdefault(entry.category, []).append(entry)
    return list(groups.items())


def multi_download_targets(
    entries: list[BackupEntry], local_dir: str
) -> list[tuple[BackupEntry, str]]:
    """Destinations locales d'un lot, en conservant les dossiers de source.

    Deux sources peuvent produire le même nom (par exemple
    ``maria-all_<date>.sql.gz``). Recréer un sous-dossier par source évite donc
    tout écrasement et garde le lot prêt à être renvoyé vers un serveur.
    """
    return [
        (entry, os.path.join(local_dir, entry.category, entry.filename))
        for entry in entries
    ]


def id_source_depuis_nom(nom: str) -> str:
    """Préfixe d'un `<id>_<ts>.tar.gz` ("" si le nom ne suit pas ce nommage).

    Les archives (conteneur ou hôte) sont toujours écrites sous
    `<source.id>_<ts>.tar.gz` : c'est ce préfixe qui relie un fichier trouvé
    sur le disque à sa source dans le registre — utilisé aussi bien ici (page
    Sauvegardes) que par la page Restauration.
    """
    m = re.fullmatch(r"(.+)_\d{8}-\d{6}\.tar\.gz", nom)
    return m.group(1) if m else ""


def type_sauvegarde(nom: str, sources: list) -> str:
    """Type d'une sauvegarde d'après le nommage de la brique 04 ET le registre.

    `all_<ts>.sql.gz` → dumpall ; `maria-all_<ts>.sql.gz` → maria (brique 48,
    toujours l'instance entière, comme dumpall) ; `mongo-all_<ts>.archive.gz`
    → mongo, `redis-dump_<ts>.rdb.gz` → redis, `influx-backup_<ts>.tar.gz` →
    influx (brique 58, jumeaux réduits de maria — nommages posés par les
    briques 54/55) ; `<base>_<ts>.dump` → dump ; `<id>_<ts>.gsbackup` → paquet
    (briques 73/74, le jeu complet d'une source en un seul fichier). Pour un
    `<id>_<ts>.tar.gz`, le TYPE de la source `id` dans `sources` (brique 17)
    tranche : `archive` (composante `archive`, conteneur — Nextcloud comme
    n'importe quelle autre source) ou `archive_hote` (composante
    `archive_hote`, tar côté serveur, ex. « configuration »). Un préfixe sans
    source correspondante (source supprimée du registre) → inconnu : on ne
    restaure jamais vers une cible qui n'est plus déclarée.
    """
    if re.fullmatch(r"[a-z0-9-]+_\d{8}-\d{6}(\.partiel)?\.gsbackup", nom):
        return "paquet"
    if re.fullmatch(r"all_\d{8}-\d{6}\.sql\.gz", nom):
        return "dumpall"
    if re.fullmatch(r"maria-all_\d{8}-\d{6}\.sql\.gz", nom):
        return "maria"
    if re.fullmatch(r"mongo-all_\d{8}-\d{6}\.archive\.gz", nom):
        return "mongo"
    if re.fullmatch(r"redis-dump_\d{8}-\d{6}\.rdb\.gz", nom):
        return "redis"
    if re.fullmatch(r"influx-backup_\d{8}-\d{6}\.tar\.gz", nom):
        return "influx"
    if re.fullmatch(r".+_\d{8}-\d{6}\.dump", nom):
        return "dump"
    id_ = id_source_depuis_nom(nom)
    source = backup_sources.trouver(sources, id_) if id_ else None
    if source is not None and source.archive is not None:
        return "archive"
    if source is not None and source.archive_hote is not None:
        return "archive_hote"
    return "inconnu"


def _category_of(path: str, base: str) -> str:
    """Sous-dossier immédiat de `base` contenant `path` ("(hors dossier)" sinon)."""
    npath = posixpath.normpath(path)
    if npath.startswith(base + "/"):
        rel = npath[len(base) + 1:]
        return rel.split("/", 1)[0]
    return "(hors dossier)"


def human_size(n) -> str:
    """Taille lisible (règle commune de `core/tailles.py`) ; « — » si illisible."""
    from core.tailles import taille_lisible
    return taille_lisible(n, "—")


def format_timestamp(dt: datetime) -> str:
    """Horodatage pour les noms de fichiers : AAAAMMJJ-HHMMSS."""
    return dt.strftime("%Y%m%d-%H%M%S")


def dump_filename(db: str, ts: str) -> str:
    return f"{db}_{ts}.dump"


def all_filename(ts: str) -> str:
    return f"all_{ts}.sql.gz"


def maria_filename(ts: str) -> str:
    return f"maria-all_{ts}.sql.gz"


def mongo_filename(ts: str) -> str:
    return f"mongo-all_{ts}.archive.gz"


def redis_filename(ts: str) -> str:
    return f"redis-dump_{ts}.rdb.gz"


def influx_filename(ts: str) -> str:
    return f"influx-backup_{ts}.tar.gz"


def nextcloud_filename(ts: str) -> str:
    return f"nextcloud_{ts}.tar.gz"


def format_date(mtime: float) -> str:
    """mtime epoch → « JJ/MM/AAAA HH:MM » (heure locale du poste)."""
    return datetime.fromtimestamp(mtime).strftime("%d/%m/%Y %H:%M")


def most_recent_mtime(entries: list[BackupEntry], category: str) -> float | None:
    """mtime de la sauvegarde la plus récente d'une catégorie (None si aucune)."""
    times = [e.mtime for e in entries if e.category == category]
    return max(times) if times else None


def derniere_sauvegarde_complete(entries: list[BackupEntry], category: str) -> float | None:
    """mtime du paquet COMPLET le plus récent d'une source (None si aucun).

    Relecture du 21/12/2026 : le bandeau prenait le fichier le plus récent du
    dossier, quel qu'il soit. Une nuit dont la base échouait laissait l'archive
    des fichiers seule, et l'application passait pour « à jour » des semaines
    durant. Seul un paquet complet (`backup_manifest.est_paquet_complet`) compte."""
    times = [e.mtime for e in entries
             if e.category == category
             and backup_manifest.est_paquet_complet(e.filename, category)]
    return max(times) if times else None


def paquet_complet(source, artefacts: list[dict]) -> bool:
    """Le jeu `artefacts` couvre-t-il tout ce que la source déclare ?

    Fichiers (archive ou archive hôte), dump global Postgres (`pg_dumpall`,
    jamais un `pg_dump` de quelques bases) et « autre base » : il faut chacun
    de ceux que la source déclare. Sinon le paquet est partiel
    (`backup_manifest.nom_paquet_partiel`)."""
    formats = {str(a.get("format") or "") for a in artefacts}
    roles = {str(a.get("role") or "") for a in artefacts}
    if source.archive is not None and "fichiers" not in roles:
        return False
    if source.archive_hote is not None and "configuration-serveur" not in roles:
        return False
    if source.base is not None and "postgres-sql.gz" not in formats:
        return False
    moteur, _spec = composante_autre_base(source)
    if moteur is not None and moteur not in formats:
        return False
    return True


@dataclass
class RegleRotation:
    """Une règle de rotation : garder les `garder` fichiers `motif` les plus récents.

    `motif` est un motif `fnmatch` de NOM de fichier (ex. « nextcloud_*.tar.gz »),
    à chercher dans le sous-dossier de la source (catégorie = `source.id`).
    """

    motif: str
    garder: int


def regles_rotation(source) -> list[RegleRotation]:
    """Une source produit désormais un seul paquet et une seule rétention."""
    valeurs = []
    if source.archive is not None or source.archive_hote is not None:
        valeurs.append(source.retention_archive)
    if source.base is not None or composante_autre_base(source)[0] is not None:
        valeurs.append(source.retention_base)
    if not valeurs:
        return []
    garder = max(1, int(max(valeurs)))
    return [RegleRotation(backup_manifest.motif_paquet(source.id), garder)]


def rotation_a_supprimer(entries: list[BackupEntry], sources) -> list[BackupEntry]:
    """Fichiers que la rotation supprimerait, pour l'ensemble des sources.

    Pour chaque source et chaque règle : les fichiers de la catégorie
    `source.id` dont le NOM correspond au motif (`fnmatch`), triés du plus
    récent au plus ancien, au-delà des `garder` premiers. Un fichier ne
    correspondant à aucun motif (sauvegarde de sécurité `securite_*`, dump
    manuel `<base>_*.dump`), ou une catégorie sans source déclarée, ne sort
    JAMAIS de cette fonction : « ce qui est fait à la main se supprime à la main ».
    """
    a_supprimer: list[BackupEntry] = []
    for source in sources:
        for regle in regles_rotation(source):
            correspondants = [
                e for e in entries
                if e.category == source.id and fnmatch.fnmatch(e.filename, regle.motif)
            ]
            correspondants.sort(key=lambda e: e.mtime, reverse=True)
            a_supprimer.extend(correspondants[regle.garder:])
    return a_supprimer


def is_within_backup_dir(path: str, backup_dir: str) -> bool:
    """Vrai si `path` est STRICTEMENT sous `backup_dir` (garde-fou des `rm`).

    Refuse tout chemin relatif, le dossier lui-même, et toute évasion par « .. »
    (grâce à `posixpath.normpath`). Empêche un `rm` de sortir de backup_dir.
    """
    if not path or not backup_dir:
        return False
    base = posixpath.normpath(backup_dir)
    target = posixpath.normpath(path)
    if not posixpath.isabs(base) or not posixpath.isabs(target):
        return False
    return target.startswith(base + "/")


# --------------------------------------------------- constructeurs de commandes
def build_mkdir_cmd(backup_dir: str) -> str:
    pg = posixpath.join(backup_dir, "postgres")
    nc = posixpath.join(backup_dir, "nextcloud")
    return f"mkdir -p {shlex.quote(pg)} {shlex.quote(nc)}"


def build_find_cmd(backup_dir: str) -> str:
    """Listing des sauvegardes — SANS `| sort -rn` (brique 73).

    Le tri est fait par `parse_find_listing`, qui trie de toute façon par
    mtime : le `sort` n'ajoutait rien. Or le code retour d'un pipeline `sh`
    est celui du DERNIER maillon — `sort`, toujours 0 —, donc un `find`
    incapable de lire un sous-dossier (dossier déposé par root, ex. une copie
    depuis une clé USB) rendait un listing AMPUTÉ passé pour complet : les
    sauvegardes de ce dossier étaient invisibles, sans le moindre message
    (constaté par Yannis le 06/09/2026). Sans pipe, le code retour est celui
    de `find` : 1 dès qu'un dossier lui a été refusé. Les appelants affichent
    alors ce qui a pu être lu ET disent que c'est partiel — jamais l'un sans
    l'autre.

    `lost+found` (racine d'un disque ext4, root 700) est élagué : sans cela,
    chaque listing d'un disque formaté par l'appli sortait en code 1 et passait
    pour partiel (voir `ELAGUER_LOST_FOUND`).
    """
    return (
        f"find {shlex.quote(backup_dir)} -maxdepth 2 {ELAGUER_LOST_FOUND} "
        f"-type f -printf '%T@|%s|%p\\n'"
    )


def build_psql_list_cmd(
    pg_container: str, user: str = "", with_password: bool = False,
    base: str = "postgres", password_env: str = "",
) -> str:
    # `-d <base>` est indispensable : sans lui, psql se connecte à une base du nom
    # du rôle (ex. « admin »), qui n'existe pas forcément.
    inner = (
        f"psql {_pg_user_flag(user)} -d {shlex.quote(base or 'postgres')} -Atc "
        '"SELECT datname FROM pg_database WHERE NOT datistemplate;"'
    )
    return _pg_exec(pg_container, inner, with_password, password_env)


def parse_datnames(output: str) -> list[str]:
    """Une base par ligne (sortie `psql -At`). Vides ignorées."""
    return [line.strip() for line in output.splitlines() if line.strip()]


def build_pg_dump_cmd(
    pg_container: str, db: str, dest: str, user: str = "",
    with_password: bool = False, password_env: str = "",
) -> str:
    inner = f"pg_dump {_pg_user_flag(user)} -Fc {shlex.quote(db)}"
    return f"{_pg_exec(pg_container, inner, with_password, password_env)} > {shlex.quote(dest)}"


def build_pg_dumpall_stream_cmd(
    pg_container: str, user: str = "", with_password: bool = False,
    base: str = "postgres", password_env: str = "",
) -> str:
    """Flux `pg_dumpall` sur stdout, SANS compression ni redirection.

    Séparé de `build_pg_dumpall_cmd` pour que le script de sauvegarde automatique
    (brique 15) compose son propre pipeline en capturant le code retour de
    `pg_dumpall` (le code d'un pipeline `sh` est celui du dernier maillon, gzip).
    `-l <base>` : base de connexion pour découvrir/énumérer le cluster (utile
    quand le rôle n'a pas de base homonyme). `--clean --if-exists` : mêmes
    raisons que `pg_restore --clean --if-exists` (brique 20/44) — sans eux, un
    dump restauré sur un cluster déjà peuplé se superpose aux données
    actuelles au lieu de les remplacer (rôles/bases/tables « already exists »,
    puis violations de clé étrangère et de contrainte d'unicité en cascade).
    `--if-exists` rend aussi les DROP silencieux sur un cluster vide (aucun
    objet à supprimer), donc la restauration reste valide dans les deux cas.
    """
    inner = (
        f"pg_dumpall {_pg_user_flag(user)} -l {shlex.quote(base or 'postgres')} "
        "--clean --if-exists"
    )
    return _pg_exec(pg_container, inner, with_password, password_env)


def build_pg_dumpall_cmd(
    pg_container: str, dest: str, user: str = "", with_password: bool = False,
    base: str = "postgres", password_env: str = "",
) -> str:
    stream = build_pg_dumpall_stream_cmd(pg_container, user, with_password, base, password_env)
    q_dest = shlex.quote(dest)
    q_rc = shlex.quote(dest + ".rc")
    return (
        f"( {{ {stream}; echo $? > {q_rc}; }} | gzip > {q_dest}; "
        f'code=$?; test "$code" -eq 0 && test "$(cat {q_rc} 2>/dev/null)" = 0; '
        f'code=$?; rm -f -- {q_rc}; exit "$code" )'
    )


def build_mariadb_dump_stream_cmd(
    conteneur: str, user: str = "root", password_env: str = "MYSQL_ROOT_PASSWORD",
) -> str:
    """Flux `mariadb-dump --all-databases` sur stdout, SANS compression ni
    redirection (brique 48).

    Séparé de `build_mariadb_dump_cmd` pour que le script de sauvegarde
    automatique (brique 15) compose son propre pipeline en capturant le code
    retour de `mariadb-dump` — même raison que `build_pg_dumpall_stream_cmd`.
    Toujours l'instance entière, jamais une base choisie : chaque conteneur
    MariaDB de ce catalogue n'héberge qu'une seule base applicative — un
    sélecteur base par base n'ajouterait qu'un choix sans effet. `--events`
    garde les éventuels événements planifiés, absents des tables classiques ;
    `--routines` les procédures et fonctions stockées (absentes par défaut) ;
    `--single-transaction` donne un instantané cohérent des tables InnoDB
    sans bloquer les écritures de l'application pendant le dump.
    """
    inner = (
        f"mariadb-dump -u{shlex.quote(user)} "
        "--all-databases --single-transaction --routines --events"
    )
    return _maria_exec(conteneur, inner, password_env)


def build_mariadb_dump_cmd(
    conteneur: str, dest: str, user: str = "root", password_env: str = "MYSQL_ROOT_PASSWORD",
) -> str:
    stream = build_mariadb_dump_stream_cmd(conteneur, user, password_env)
    q_dest = shlex.quote(dest)
    q_rc = shlex.quote(dest + ".rc")
    return (
        f"( {{ {stream}; echo $? > {q_rc}; }} | gzip > {q_dest}; "
        f'code=$?; test "$code" -eq 0 && test "$(cat {q_rc} 2>/dev/null)" = 0; '
        f'code=$?; rm -f -- {q_rc}; exit "$code" )'
    )


def build_mongodump_stream_cmd(
    conteneur: str, user: str = "admin",
    password_env: str = "MONGO_INITDB_ROOT_PASSWORD", auth_db: str = "admin",
) -> str:
    """Flux `mongodump --archive --gzip` sur stdout, SANS redirection (brique 54).

    Jumelle de `build_mariadb_dump_stream_cmd`, avec une différence :
    `mongodump` n'a pas de mot de passe par variable d'environnement (contrairement
    à `MYSQL_PWD`/`PGPASSWORD`) — il ne le prend qu'en argument `--password`. Le
    nom de variable (`password_env`) est donc inséré comme RÉFÉRENCE `"$VAR"`
    dans cet argument, résolue par le shell DU CONTENEUR à l'exécution, jamais
    recopiée par l'appli. `--gzip` compresse déjà le flux : contrairement à
    `pg_dumpall`/`mariadb-dump`, aucun `| gzip` externe n'est nécessaire, donc
    le code retour de `mongodump` reste directement fiable. Toujours l'instance
    ENTIÈRE (`--archive`, sans `--db`) : chaque conteneur MongoDB de ce
    catalogue n'héberge qu'une seule base applicative.
    """
    if password_env and not ENV_NAME_RE.fullmatch(password_env):
        raise ValueError(
            f"nom de variable d'environnement invalide : {password_env!r}"
        )
    morceaux = ["mongodump", "--archive", "--gzip"]
    if user:
        morceaux += ["--username", shlex.quote(user)]
    if password_env:
        morceaux += ["--password", f'"${password_env}"']
    if auth_db:
        morceaux += ["--authenticationDatabase", shlex.quote(auth_db)]
    return _mongo_exec(conteneur, " ".join(morceaux))


def build_mongodump_cmd(
    conteneur: str, dest: str, user: str = "admin",
    password_env: str = "MONGO_INITDB_ROOT_PASSWORD", auth_db: str = "admin",
) -> str:
    stream = build_mongodump_stream_cmd(conteneur, user, password_env, auth_db)
    return f"{stream} > {shlex.quote(dest)}"


def build_redis_dump_stream_cmd(
    conteneur: str, password_env: str = "", chemin_rdb: str = "/data/dump.rdb",
) -> str:
    """Flux du fichier RDB compressé sur stdout, SANS redirection (brique 55).

    Redis n'a pas d'outil de dump séparé comme `pg_dump`/`mariadb-dump`/
    `mongodump` : la sauvegarde standard EST le fichier que le serveur écrit
    lui-même. `SAVE` (synchrone, contrairement à `BGSAVE`) bloque le serveur
    le temps de l'écriture mais donne un code retour fiable et un fichier
    immédiatement complet — pas de sondage de `LASTSAVE` à faire. Une fois
    l'écriture terminée, le fichier est compressé DANS le conteneur
    (`gzip -c`), comme le `tar czf -` de l'archive Nextcloud : aucun pipe
    externe, le code retour reste celui du dernier maillon de la chaîne `&&`
    (gzip si `SAVE` a réussi, sinon celui de `redis-cli` lui-même — `gzip`
    n'est alors jamais lancé, et le flux reste vide).
    """
    if password_env and not ENV_NAME_RE.fullmatch(password_env):
        raise ValueError(
            f"nom de variable d'environnement invalide : {password_env!r}"
        )
    auth = f'-a "${password_env}" --no-auth-warning ' if password_env else ""
    inner = f"redis-cli {auth}SAVE >/dev/null 2>&1 && gzip -c {shlex.quote(chemin_rdb)}"
    return _redis_exec(conteneur, inner)


def build_redis_dump_cmd(
    conteneur: str, dest: str, password_env: str = "", chemin_rdb: str = "/data/dump.rdb",
) -> str:
    stream = build_redis_dump_stream_cmd(conteneur, password_env, chemin_rdb)
    return f"{stream} > {shlex.quote(dest)}"


def build_influx_backup_stream_cmd(
    conteneur: str, token_env: str = "DOCKER_INFLUXDB_INIT_ADMIN_TOKEN",
) -> str:
    """Flux tar/gzip d'une sauvegarde `influx backup`, SANS redirection (brique 55).

    `influx backup` (CLI v2) écrit dans un DOSSIER, pas sur stdout —
    contrairement à `mongodump`/`mariadb-dump`/`pg_dumpall`. Même patron que
    `core.backup_config.build_archive_config_cmd` : un dossier temporaire
    DANS le conteneur (`mktemp -d`), UN `tar czf -` sans pipe (le code retour
    de la chaîne reflète `influx backup` s'il échoue, sinon celui de `tar`),
    nettoyage systématique. Toujours l'instance ENTIÈRE (aucun `--org`/
    `--bucket`) : chaque conteneur InfluxDB de ce catalogue n'héberge qu'une
    seule application.
    """
    if token_env and not ENV_NAME_RE.fullmatch(token_env):
        raise ValueError(
            f"nom de variable d'environnement invalide : {token_env!r}"
        )
    parts = [
        'TMP=$(mktemp -d) || exit 1',
        f'influx backup "$TMP" --token "${token_env}" >/dev/null 2>&1',
        "RC=$?",
        'if [ "$RC" -eq 0 ]; then tar czf - -C "$TMP" . ; RC=$?; fi',
        'rm -rf "$TMP"',
        "exit $RC",
    ]
    inner = "( " + "; ".join(parts) + " )"
    return _influx_exec(conteneur, inner)


def build_influx_backup_cmd(
    conteneur: str, dest: str, token_env: str = "DOCKER_INFLUXDB_INIT_ADMIN_TOKEN",
) -> str:
    stream = build_influx_backup_stream_cmd(conteneur, token_env)
    return f"{stream} > {shlex.quote(dest)}"


# ============================================================================
#            PANNEAU GÉNÉRIQUE « DUMP — AUTRE BASE » (brique 56)
# ============================================================================
# MariaDB/MongoDB/Redis/InfluxDB partagent le même squelette (un conteneur,
# toujours l'instance ENTIÈRE, un identifiant optionnel résolu DANS le
# conteneur) mais chacun avait son propre panneau et son propre bloc de
# formulaire (briques 48/54) — un pur duplicata qui grossissait à chaque
# moteur ajouté. `_MoteurAutreBase` centralise ce qui varie (libellés, champs
# à montrer, valeurs par défaut) pour qu'un SEUL panneau et un SEUL bloc de
# `_SourceForm` s'y branchent. Postgres reste à part : compte tiré d'un
# registre (brique 11) et dump sélectif par base, deux capacités que les
# quatre autres n'ont pas — le fondre ici perdrait ces capacités ou
# alourdirait ce panneau pour tout le monde.
@dataclass(frozen=True)
class _MoteurAutreBase:
    cle: str
    libelle: str
    indice_image: str        # sous-chaîne (minuscule) du nom d'image Docker
    champ_compte: str        # libellé du champ Compte/Rôle ("" = pas de champ)
    compte_defaut: str
    libelle_env: str
    env_defaut: str
    champ_extra: str         # libellé du champ supplémentaire ("" = aucun)
    extra_defaut: str
    placeholder_conteneur: str


MOTEURS_AUTRE_BASE: tuple[_MoteurAutreBase, ...] = (
    _MoteurAutreBase(
        cle="maria", libelle="MariaDB", indice_image="mariadb",
        champ_compte="Rôle", compte_defaut="root",
        libelle_env="Variable mot de passe", env_defaut="MYSQL_ROOT_PASSWORD",
        champ_extra="", extra_defaut="",
        placeholder_conteneur="ex. nextcloud-db",
    ),
    _MoteurAutreBase(
        cle="mongo", libelle="MongoDB", indice_image="mongo",
        champ_compte="Compte", compte_defaut="admin",
        libelle_env="Variable mot de passe", env_defaut="MONGO_INITDB_ROOT_PASSWORD",
        champ_extra="Base d'authentification", extra_defaut="admin",
        placeholder_conteneur="ex. mongodb-bdd",
    ),
    _MoteurAutreBase(
        cle="redis", libelle="Redis", indice_image="redis",
        champ_compte="", compte_defaut="",
        libelle_env="Variable mot de passe (optionnel)", env_defaut="",
        champ_extra="Chemin du fichier RDB", extra_defaut="/data/dump.rdb",
        placeholder_conteneur="ex. redis-bdd",
    ),
    _MoteurAutreBase(
        cle="influx", libelle="InfluxDB", indice_image="influxdb",
        champ_compte="", compte_defaut="",
        libelle_env="Variable du jeton", env_defaut="DOCKER_INFLUXDB_INIT_ADMIN_TOKEN",
        champ_extra="", extra_defaut="",
        placeholder_conteneur="ex. influxdb-bdd",
    ),
)

_MOTEUR_PAR_CLE: dict[str, _MoteurAutreBase] = {m.cle: m for m in MOTEURS_AUTRE_BASE}


def deviner_moteur_base(image: str) -> str | None:
    """Devine la clé de moteur (`MOTEURS_AUTRE_BASE`) depuis un nom d'image Docker.

    SUGGESTION SEULEMENT : jamais une autorité, même raisonnement que le refus
    d'une détection Docker générique ailleurs dans l'appli (voir
    `couverture_sauvegarde.py`, brique 53). Sert uniquement à présélectionner
    le combo moteur du formulaire Source — l'utilisateur choisit toujours
    lui-même, et peut corriger la suggestion à tout moment.
    """
    bas = (image or "").lower()
    for moteur in MOTEURS_AUTRE_BASE:
        if moteur.indice_image in bas:
            return moteur.cle
    return None


def composante_autre_base(source):
    """(clé moteur, spec) de la composante « autre base » d'une source (brique 56).

    Unifie `base_maria`/`base_mongo`/`base_redis`/`base_influx` derrière UN
    SEUL accès, pour que le panneau générique et « Sauvegarder cette source »
    n'aient qu'un chemin à parcourir au lieu d'un `if` par moteur. Une source
    ne porte jamais plus d'une de ces quatre composantes (formulaire à
    sélection unique) : le premier moteur trouvé fait foi.
    """
    if source.base_maria is not None:
        return "maria", source.base_maria
    if source.base_mongo is not None:
        return "mongo", source.base_mongo
    if source.base_redis is not None:
        return "redis", source.base_redis
    if source.base_influx is not None:
        return "influx", source.base_influx
    return None, None


def autre_base_filename(moteur: str, ts: str) -> str:
    """Nom de fichier du dump pour un moteur du panneau « autre base »."""
    if moteur == "maria":
        return maria_filename(ts)
    if moteur == "mongo":
        return mongo_filename(ts)
    if moteur == "redis":
        return redis_filename(ts)
    if moteur == "influx":
        return influx_filename(ts)
    raise ValueError(f"moteur inconnu : {moteur!r}")


def build_autre_base_dump_cmd(moteur: str, spec, dest: str) -> str:
    """Commande de dump complète (déjà redirigée vers `dest`) pour un moteur
    du panneau « autre base » — dispatch unique réutilisé par le panneau
    manuel ET par « Sauvegarder cette source »."""
    if moteur == "maria":
        return build_mariadb_dump_cmd(spec.conteneur, dest, user=spec.user,
                                       password_env=spec.mdp_env)
    if moteur == "mongo":
        return build_mongodump_cmd(spec.conteneur, dest, user=spec.user,
                                    password_env=spec.mdp_env, auth_db=spec.auth_db)
    if moteur == "redis":
        return build_redis_dump_cmd(spec.conteneur, dest, password_env=spec.mdp_env,
                                     chemin_rdb=spec.chemin_rdb)
    if moteur == "influx":
        return build_influx_backup_cmd(spec.conteneur, dest, token_env=spec.token_env)
    raise ValueError(f"moteur inconnu : {moteur!r}")


def build_autre_base_dump_stream_cmd(moteur: str, spec) -> str:
    """Flux (SANS redirection) pour un moteur du panneau « autre base ».

    Réservé à Mongo/Redis/Influx (`moteur != "maria"`) : ces trois-là
    compressent DÉJÀ leur propre flux (`--gzip`/`gzip -c`/`tar czf -`), donc
    le script automatique (`modules/planificateur.py`) peut rediriger direct
    (`stream > dest`) sans passer par un `| gzip` externe — le code retour de
    la chaîne reste alors celui du flux lui-même, sans capture dans un
    fichier `.rc`. MariaDB, à l'inverse, a besoin d'un `| gzip` externe (voir
    `build_mariadb_dump_stream_cmd`) : la capture de son code retour reste
    câblée à la main dans `generer_script`, jumelle de celle de Postgres.
    """
    if moteur == "mongo":
        return build_mongodump_stream_cmd(spec.conteneur, spec.user,
                                          password_env=spec.mdp_env, auth_db=spec.auth_db)
    if moteur == "redis":
        return build_redis_dump_stream_cmd(spec.conteneur, password_env=spec.mdp_env,
                                           chemin_rdb=spec.chemin_rdb)
    if moteur == "influx":
        return build_influx_backup_stream_cmd(spec.conteneur, token_env=spec.token_env)
    raise ValueError(f"moteur sans flux direct (pipe externe requis) : {moteur!r}")


def libelle_moteur_autre_base(moteur: str) -> str:
    """Libellé affichable d'un moteur du panneau « autre base » (ex. « MongoDB »)."""
    return _MOTEUR_PAR_CLE[moteur].libelle


def build_nextcloud_tar_cmd(
    nc_container: str, paths: list[str], dest: str,
    base: str = backup_sources.BASE_TAR_DEFAUT,
) -> str:
    # `tar czf` DANS le conteneur (l'image Nextcloud a gzip) plutôt que
    # `tar cf - | gzip` côté hôte : sans pipe, le code retour reflète tar/docker.
    # Avec l'ancien pipe, un conteneur arrêté donnait une archive vide « réussie »
    # (code du pipeline = gzip), trompant l'appelant ET la rétention.
    #
    # `base` (brique 44, phase B) : `-C` n'est plus figé sur `/var/www/html`.
    # Le défaut le reste — les appelants qui ne passent pas `base` (sauvegarde
    # de sécurité avant restauration, brique 20) gardent EXACTEMENT le même
    # comportement, ce qui compte : ces archives-là doivent rester restaurables
    # par le chemin Nextcloud historique, inchangé.
    quoted_paths = " ".join(shlex.quote(p) for p in paths)
    return (
        f"docker exec {shlex.quote(nc_container)} tar czf - -C {shlex.quote(base)} "
        f"{quoted_paths} > {shlex.quote(dest)}"
    )


# ── Archive « à froid » (`ArchiveSpec.mode == "arret"`, 23/09/2026) ──────────
# Conteneur jetable qui porte le tar GNU : le seul qui sache copier les
# attributs étendus (xattrs). Celui de BusyBox (images Alpine, dont OpenCloud)
# les ignore sans erreur. `--volumes-from` monte les volumes de l'application
# aux MÊMES chemins que chez elle — et marche sur un conteneur arrêté, ce que
# `docker exec` ne sait pas faire. Root dans ce conteneur : tout est lisible,
# sans `sudo` côté hôte (le cron n'a pas de mot de passe à taper). Version
# épinglée : un tag flottant changerait l'outil sans prévenir.
IMAGE_TAR_XATTRS = "debian:bookworm-slim"
# `user.*` : l'espace de noms des xattrs applicatifs (OpenCloud : `user.oc.*`).
# `--numeric-owner` : l'image jetable ne connaît pas les noms des comptes de
# l'application, seuls les uid/gid numériques ont un sens des deux côtés.
_OPTIONS_TAR_XATTRS = "--xattrs --xattrs-include='user.*' --numeric-owner"


def build_tar_volumes_prefixe(conteneur: str, entree: bool = False) -> str:
    """`docker run … tar <options xattrs>` sur les volumes de `conteneur`.

    `entree` : stdin ouvert (`-i`), pour une extraction qui lit l'archive.
    `--network none` : ce conteneur n'a rien à joindre.
    """
    i = "-i " if entree else ""
    return (
        f"docker run --rm {i}--network none --volumes-from {shlex.quote(conteneur)} "
        f"{IMAGE_TAR_XATTRS} tar {_OPTIONS_TAR_XATTRS}"
    )


def build_tar_volumes_flux_cmd(conteneur: str, paths: list[str], base: str) -> str:
    """Archive tar.gz des volumes de `conteneur` sur la sortie standard.

    Ne touche PAS à l'état du conteneur : l'appelant l'a arrêté (restauration)
    ou passe par `build_archive_a_froid_cmd`, qui s'en charge.
    """
    quoted_paths = " ".join(shlex.quote(p) for p in paths)
    return (f"{build_tar_volumes_prefixe(conteneur)} -czf - -C {shlex.quote(base)} "
            f"{quoted_paths}")


def build_archive_a_froid_cmd(conteneur: str, paths: list[str], dest: str, base: str) -> str:
    """Arrêt → archive (tar GNU, xattrs) → redémarrage, en UN script serveur.

    Un seul script plutôt que trois commandes : le redémarrage ne dépend ni
    de l'appli ni de la connexion SSH. Le `trap … EXIT` relance le conteneur
    quoi qu'il arrive (échec du tar, coupure réseau — `HUP` converti en
    sortie pour que le piège joue). Seulement s'il TOURNAIT : un conteneur
    arrêté volontairement reste arrêté, et s'archive quand même.

    `docker stop -t 60` : OpenCloud vide ses files avant de s'éteindre ; les
    10 s par défaut le tueraient au milieu. Toute sortie de `docker stop/start`
    part dans /dev/null — la sortie standard EST l'archive. Code retour :
    celui du tar (un redémarrage raté n'invalide pas une archive saine).
    """
    script = (
        f"C={shlex.quote(conteneur)}; "
        "E=$(docker inspect -f '{{.State.Running}}' \"$C\") || exit 1; "
        'if [ "$E" = true ]; then '
        "trap 'docker start \"$C\" >/dev/null' EXIT; trap 'exit 129' HUP INT TERM; "
        'docker stop -t 60 "$C" >/dev/null || exit 1; fi; '
        f"{build_tar_volumes_flux_cmd(conteneur, paths, base)}; "
        "rc=$?; exit $rc"
    )
    return f"sh -c {shlex.quote(script)} > {shlex.quote(dest)}"


def build_archive_source_cmd(archive: backup_sources.ArchiveSpec, dest: str) -> str:
    """Commande d'archive d'une composante `ArchiveSpec`, selon son `mode`.

    Point unique pour la page Sauvegardes, « Emporter » et le script cron :
    un mode ajouté ici vaut partout.
    """
    chemins = shlex.split(archive.chemins or "config data") or ["config", "data"]
    if archive.mode == "arret":
        return build_archive_a_froid_cmd(archive.conteneur, chemins, dest, archive.base)
    return build_nextcloud_tar_cmd(archive.conteneur, chemins, dest, archive.base)


def build_stat_size_cmd(path: str) -> str:
    return f"stat -c %s {shlex.quote(path)}"


def build_poll_size_cmd(path: str) -> str:
    """Sonde de progression tolérante tant que le fichier n'existe pas.

    Plusieurs écritures sont atomiques : elles remplissent un fichier ``.part``
    puis le renomment vers ``path``. L'absence du nom final pendant l'opération
    est donc normale et ne doit pas apparaître comme une erreur dans le journal.
    Le contrôle effectué après la commande reste, lui, un ``stat`` strict.
    """
    q_path = shlex.quote(path)
    return f"if [ -e {q_path} ]; then stat -c %s {q_path}; fi"


def build_ls_lh_cmd(path: str) -> str:
    return f"ls -lh {shlex.quote(path)}"


def build_backup_integrity_cmd(path: str) -> str:
    """Contrôle de lecture appliqué à toute sauvegarde manuelle terminée."""
    q = shlex.quote(path)
    if path.endswith(".dump"):
        return f"pg_restore --list {q} > /dev/null"
    if path.endswith(".tar.gz"):
        return f"gzip -t {q} && tar tzf {q} > /dev/null"
    if path.endswith(backup_manifest.SUFFIXE_PAQUET):
        return f"tar tf {q} > /dev/null"
    if path.endswith((".sql.gz", ".archive.gz", ".rdb.gz")):
        return f"gzip -t {q}"
    return f"test -s {q}"


_MARQUEUR_CODE_TAR = "GS_RC="


def build_extraction_base64_cmd(archive_path: str, membre: str) -> str:
    """Extrait UN membre sur la sortie standard, encodé en base64.

    La sortie SSH est décodée en texte : un fichier binaire (clé, certificat
    DER, image) y serait abîmé. Le base64 le transporte intact. Le code du
    pipeline serait celui de `base64` (toujours 0) : celui de `tar` est donc
    écrit à part, sur stderr, après un marqueur. Rien n'est écrit sur le serveur.
    """
    extraction = backup_config.build_tar_extract_member_cmd(archive_path, membre)
    return f'{{ {extraction}; echo "{_MARQUEUR_CODE_TAR}$?" >&2; }} | base64 -w0'


def lire_extraction_base64(code: int, sortie: str, erreur: str) -> tuple[bytes | None, str]:
    """(contenu binaire, "") ou (None, message) pour `build_extraction_base64_cmd`.

    Sans marqueur (commande interrompue, simulation), c'est le code de la
    commande qui tranche.
    """
    erreur = erreur or ""
    trouve = re.search(rf"{_MARQUEUR_CODE_TAR}(\d+)", erreur)
    code_tar = int(trouve.group(1)) if trouve else code
    message = re.sub(rf"^{_MARQUEUR_CODE_TAR}\d+\s*$", "", erreur, flags=re.M).strip()
    if code != 0 or code_tar != 0:
        return None, message or f"Code de retour {code_tar or code}."
    try:
        return base64.b64decode("".join((sortie or "").split()), validate=True), ""
    except (binascii.Error, ValueError):
        return None, "Le contenu reçu du serveur est illisible (base64 invalide)."


def controle_a_conclu(code: int) -> bool:
    """Vrai si un contrôle d'intégrité a pu rendre un VERDICT sur le fichier.

    -1 = la commande n'a pas abouti côté appli (délai dépassé, connexion
    perdue) : le fichier n'a pas été jugé, il peut être parfaitement sain.
    Seul un vrai code du contrôle (≠ 0) autorise à le dire raté — et donc à
    proposer sa suppression.
    """
    return code != -1


def build_rm_cmd(path: str) -> str:
    return f"rm {shlex.quote(path)}"


def _first_int(text: str) -> int | None:
    """Premier entier d'une sortie (`stat -c %s` → taille), None si absent."""
    try:
        return int((text or "").split()[0])
    except (ValueError, IndexError):
        return None


def maj_progression(
    taille_prec: int, ts_prec: float, taille_cur: int, ts_now: float, seuil: float
) -> tuple[int, float, bool]:
    """Chien de garde d'une sauvegarde en cours d'écriture (fonction pure).

    À chaque relevé de taille : si le fichier a grossi, on repousse l'horloge de
    progression ; sinon on vérifie s'il stagne depuis `seuil` secondes.

    Renvoie `(taille_retenue, ts_dernière_croissance, bloqué)`. `bloqué` = vrai
    seulement si la taille n'a pas augmenté depuis au moins `seuil` secondes — il
    n'y a AUCUN plafond de durée : une sauvegarde qui progresse dure aussi
    longtemps qu'il faut.
    """
    if taille_cur > taille_prec:
        return taille_cur, ts_now, False
    bloque = (ts_now - ts_prec) >= seuil
    return taille_prec, ts_prec, bloque


# ============================================================================
#                          MODÈLE D'OPÉRATION (runtime)
# ============================================================================
@dataclass
class _Op:
    """Une sous-opération d'une séquence de sauvegarde.

    `dest` défini → fichier produit : progression pollée + contrôle taille>0.
    `always` → tentée même après un échec précédent (sortie de maintenance).
    `is_check` → participe au verdict d'échec (les bascules de maintenance non).
    """

    label: str
    cmd: str
    dest: str | None = None
    always: bool = False
    is_check: bool = True
    input_data: str | None = None   # stdin (ex. mot de passe Postgres), jamais tracé


# ============================================================================
#                                  PAGE
# ============================================================================
# La restauration se fait uniquement depuis la page Restauration (intégrité,
# sauvegarde de sécurité, double confirmation). Cette page n'y renvoie que par
# un lien : plus aucune commande de restauration à recopier à la main.
_COL_CAT, _COL_FILE, _COL_TYPE, _COL_DATE, _COL_SIZE = range(5)
_HEADERS = ["Sélection", "Sauvegarde", "Type", "Date", "Taille"]
_ROLE_PATH = Qt.UserRole
_ROLE_CATEGORY = Qt.UserRole + 1


class BackupsPage(RechargeDiffereeMixin, QWidget):
    """Onglet « Mes applications » : la liste, la fiche d'une application et ses
    versions, puis les outils avancés. Une seule vue à la fois (28/12/2026)."""

    VUE_LISTE, VUE_FICHE, VUE_OUTILS = range(3)

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._config = services.config
        self._vault = getattr(services, "vault", None)
        self._entries: list[BackupEntry] = []
        self._busy = False

        # Le téléchargement multiple reste distinct des longues opérations de
        # sauvegarde : les fichiers SFTP sont enchaînés un par un et peuvent
        # être annulés sans toucher à une commande serveur en cours.
        self._download_running = False
        self._download_jobs: list[tuple[BackupEntry, str]] = []
        self._download_index = 0
        self._download_failures: list[tuple[str, str]] = []
        self._download_canceled = False
        self._download_progress: QProgressDialog | None = None
        self._download_handle = None

        # Comptes Postgres (brique 11) + cache mémoire des mots de passe saisis.
        self._accounts = pg_accounts.charger(pg_accounts.pg_accounts_json_path(self._config))
        self._pg_pw_cache: dict[str, str] = {}

        # Sources de sauvegarde (brique 17) — le premier accès migre depuis les
        # anciennes clés de config du profil actif.
        self._sources = backup_sources.charger_pour_config(self._config, self._accounts)

        # Derniers envois au coffre hors site (`coffre_etat.EtatCoffre`, `None` =
        # illisible) ; le verdict n'est publié qu'après une vraie lecture.
        self._etat_coffre = None
        self._verdict_possible = False

        # Vue « Mes applications » : conteneurs présents (`None` = pas lus) et
        # dernier envoi de la copie vers le second serveur (`None` = non réglée).
        self._conteneurs: list | None = None
        self._copie: tuple | None = None
        self._inventaire: ea.Inventaire | None = None
        self._ident_courant: str | None = None      # `None` = tous les fichiers
        self._file_sauvegardes: list[tuple[list, str]] = []
        self._conteneurs_recus = False
        self._listing_incomplet = False
        # Branchés par `modules/sauvegardes.py` (page autonome : sans effet).
        # `planning` : page de l'onglet Planning ; `annoncer(inventaire)`.
        self.planning = None
        self.annoncer = None

        # État de la séquence d'opérations en cours (voir _run_ops).
        self._ops: list[_Op] = []
        self._ops_i = 0
        self._ops_failed = False
        self._ops_title = ""
        self._ops_results: dict[str, str] = {}   # label -> "ok"/"échec"/"ignorée"
        self._failed_files: list[str] = []
        self._current_op: _Op | None = None
        self._current_op_stderr: str = ""

        # Minuteur de progression / chien de garde (taille du fichier en écriture).
        self._poll_timer: QTimer | None = None
        self._poll_dest: str | None = None
        self._poll_last_size: int = 0
        self._poll_last_growth: float = 0.0
        self._stall_seconds: int = 300

        # Flux de l'opération longue en cours (dump/archive sans stdin) : permet
        # un Stop qui TUE réellement la commande distante (voir _abort_stream).
        self._current_stream = None

        # Cases à cocher des bases Postgres.
        self._base_checks: dict[str, QCheckBox] = {}

        self._build()
        self._ssh.state_changed.connect(self._on_ssh_state)

    # ------------------------------------------------------------------ UI
    def _build(self):
        # Montée en onglet (brique 37), la page dispose de moins de hauteur : on
        # place tout son contenu dans une zone défilante pour qu'aucun bloc ne
        # soit écrasé quand l'onglet est court. Les hauteurs minimales ci-dessous
        # (liste, panneaux, console) fixent le plancher ; au-delà, on défile.
        # La largeur, elle, ne défile jamais : les panneaux s'empilent
        # (`ColonnesAdaptatives`) et les boutons passent à la ligne (`FlowLayout`).
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = ZoneDefilante()
        outer.addWidget(scroll)
        layout = scroll.nouveau_contenu(marges=(20, 8, 20, 16), espacement=10)

        # Bandeau permanent : destination = disque externe non chiffré (brique 10).
        self._dest_banner = QLabel()
        self._dest_banner.setWordWrap(True)
        self._dest_banner.setVisible(False)
        layout.addWidget(self._dest_banner)

        self._scroll = scroll
        # Pas de pile Qt : sa hauteur serait celle de la plus grande des vues.
        self._vues = [self._build_vue_liste(), self._build_vue_fiche(),
                      self._build_vue_outils()]
        for vue in self._vues:
            layout.addWidget(vue)
        for vue in self._vues[1:]:
            vue.setVisible(False)

        # Console des opérations : seulement quand quelque chose a tourné.
        self._console = StreamConsole()
        self._console.stop_requested.connect(self._request_cancel)
        self._console.setMinimumHeight(200)
        layout.addWidget(self._console)
        self._console.setVisible(False)
        layout.addStretch(1)

        self._update_file_actions()
        self._refresh_sources_ui()

    def _build_vue_liste(self) -> QWidget:
        vue = QWidget()
        v = QVBoxLayout(vue)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(GAP)
        actions = FlowLayout(espacement=GAP_SM)
        self._proteger_btn = QPushButton("Protéger mes applications…")
        apply_button_style_to_widget(self._proteger_btn, "primary")
        self._proteger_btn.clicked.connect(self._proteger_tout)
        actions.addWidget(self._proteger_btn)
        self._proteger_btn.setVisible(False)
        self._reload_btn = QPushButton("Rafraîchir")
        apply_button_style_to_widget(self._reload_btn, "reload")
        self._reload_btn.clicked.connect(self.refresh)
        actions.addWidget(self._reload_btn)
        self._outils_btn = QPushButton("Outils avancés")
        apply_button_style_to_widget(self._outils_btn, "subtle")
        self._outils_btn.setToolTip(
            "Sauvegarder une seule base, ajouter une application à la main, voir tous "
            "les fichiers de sauvegarde.")
        self._outils_btn.clicked.connect(lambda: self._aller(self.VUE_OUTILS))
        actions.addWidget(self._outils_btn)
        v.addLayout(actions)
        self._liste = ListeApplications()
        self._liste.geste.connect(self._geste_application)
        v.addWidget(self._liste)
        return vue

    def _build_retour(self) -> QPushButton:
        bouton = QPushButton("←  Toutes les applications")
        apply_button_style_to_widget(bouton, "subtle")
        bouton.clicked.connect(lambda: self._aller(self.VUE_LISTE))
        return bouton

    def _build_vue_fiche(self) -> QWidget:
        """Une application : son état, ses gestes, ses versions."""
        vue = QWidget()
        layout = QVBoxLayout(vue)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(GAP)
        layout.addWidget(self._build_retour(), 0, Qt.AlignLeft)
        self._fiche_titre = QLabel()
        self._fiche_titre.setStyleSheet(f"font-size:{FONT_PT_SECTION}px; font-weight:600;")
        self._fiche_titre.setWordWrap(True)
        layout.addWidget(self._fiche_titre)
        self._fiche_etat = QLabel()
        self._fiche_etat.setWordWrap(True)
        self._fiche_etat.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._fiche_etat.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(self._fiche_etat)

        self._fiche_gestes = QWidget()
        gestes = FlowLayout(self._fiche_gestes, marge=0, espacement=GAP_SM)
        self._source_backup_btn = QPushButton("Sauvegarder maintenant")
        apply_button_style_to_widget(self._source_backup_btn, "primary")
        self._source_backup_btn.clicked.connect(self._backup_source)
        gestes.addWidget(self._source_backup_btn)
        self._restore_btn = QPushButton("Restaurer…")
        apply_button_style_to_widget(self._restore_btn, "secondary")
        self._restore_btn.setToolTip(
            "Ouvre la page Restauration sur cette application. Rien n'est restauré "
            "sans aperçu ni confirmation.")
        self._restore_btn.clicked.connect(lambda: self._restaurer(self._ident_courant))
        gestes.addWidget(self._restore_btn)
        self._source_edit_btn = QPushButton("Modifier les réglages…")
        apply_button_style_to_widget(self._source_edit_btn, "secondary")
        self._source_edit_btn.clicked.connect(self._source_modifier)
        gestes.addWidget(self._source_edit_btn)
        # Brique 74 : la même séquence, vers un SUPPORT amovible, avec de quoi
        # remonter l'application ailleurs (fichiers de la stack + manifeste).
        self._source_emporter_btn = QPushButton("Emporter cette application…")
        apply_button_style_to_widget(self._source_emporter_btn, "secondary")
        self._source_emporter_btn.setToolTip(
            "Écrit un paquet complet (données, base, compose et .env, carte "
            "d'identité) dans un dossier de votre choix, une clé USB branchée au "
            "serveur par exemple, pour remonter cette application sur une autre "
            "machine."
        )
        self._source_emporter_btn.clicked.connect(self._emporter_source)
        gestes.addWidget(self._source_emporter_btn)
        self._source_del_btn = QPushButton("Ne plus protéger")
        apply_button_style_to_widget(self._source_del_btn, "danger")
        self._source_del_btn.clicked.connect(self._source_supprimer)
        gestes.addWidget(self._source_del_btn)
        layout.addWidget(self._fiche_gestes)

        versions = QLabel("Versions sauvegardées sur ce serveur")
        versions.setStyleSheet("font-weight:600;")
        layout.addWidget(versions)
        # Historique + actions sur le fichier sélectionné.
        self._tree = QTreeWidget()
        self._tree.setColumnCount(len(_HEADERS))
        self._tree.setHeaderLabels(_HEADERS)
        self._tree.setStyleSheet(get_table_style())
        self._tree.setRootIsDecorated(True)
        self._tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self._tree.itemSelectionChanged.connect(self._on_tree_selection_changed)
        self._tree.itemChanged.connect(self._on_tree_item_changed)
        self._tree.itemCollapsed.connect(self._on_group_collapsed)
        header = self._tree.header()
        header.setSectionResizeMode(_COL_FILE, QHeaderView.Stretch)
        # Colonnes courtes à la taille de leur contenu : elles étaient tronquées
        # (« next… », « 18/07/202… ») alors que la colonne étirée restait vide.
        for colonne in (_COL_CAT, _COL_TYPE, _COL_DATE, _COL_SIZE):
            header.setSectionResizeMode(colonne, QHeaderView.ResizeToContents)
        # Hauteur minimale : montée en onglet (brique 37), la page partage sa
        # place verticale avec le bandeau et les autres onglets ; sans plancher,
        # la liste se réduisait à une ou deux lignes. Elle défile alors sur sa
        # propre barre dès que les sauvegardes dépassent cette hauteur.
        self._tree.setMinimumHeight(150)

        # Barre d'actions AU-DESSUS de la liste (comme une barre d'outils) : en
        # dessous, elle sortait de l'écran sur un 11 pouces et il fallait
        # défiler pour atteindre « Télécharger » ou « Supprimer ».
        # Une seule rangée qui passe à la ligne : « Rafraîchir » n'a plus la
        # sienne (elle coûtait une ligne entière de hauteur sur petit écran).
        file_actions = FlowLayout(espacement=8)
        self._download_btn = QPushButton("Télécharger…")
        apply_button_style_to_widget(self._download_btn, "secondary")
        self._download_btn.setToolTip(
            "Cochez plusieurs sauvegardes pour les télécharger à la suite, "
            "ou sélectionnez une seule ligne."
        )
        self._download_btn.clicked.connect(self._download_selected)
        file_actions.addWidget(self._download_btn)

        self._delete_btn = QPushButton("Supprimer")
        apply_button_style_to_widget(self._delete_btn, "danger")
        self._delete_btn.clicked.connect(self._delete_selected)
        file_actions.addWidget(self._delete_btn)

        # Archives de configuration (brique 30) : lecture seule, jamais
        # d'extraction sur le serveur — la brique 20 reprendra ces gestes.
        self._list_content_btn = QPushButton("Lister le contenu")
        apply_button_style_to_widget(self._list_content_btn, "secondary")
        self._list_content_btn.clicked.connect(self._list_archive_contents)
        file_actions.addWidget(self._list_content_btn)

        self._extract_btn = QPushButton("Extraire un fichier vers le PC…")
        apply_button_style_to_widget(self._extract_btn, "secondary")
        self._extract_btn.clicked.connect(self._extract_member)
        file_actions.addWidget(self._extract_btn)
        layout.addLayout(file_actions)
        self._tree.setMinimumHeight(220)
        layout.addWidget(self._tree)
        return vue

    def _build_vue_outils(self) -> QWidget:
        """Gestes rares, hors du chemin principal."""
        vue = QWidget()
        v = QVBoxLayout(vue)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(GAP)
        v.addWidget(self._build_retour(), 0, Qt.AlignLeft)
        aide = QLabel(
            "Pour l'usage courant, la liste des applications suffit. Une copie de base "
            "faite ici ne contient pas les fichiers de l'application."
        )
        aide.setWordWrap(True)
        aide.setStyleSheet(f"color:{COLORS['text_secondary']};")
        v.addWidget(aide)
        gestes = FlowLayout(espacement=GAP_SM)
        self._source_add_btn = QPushButton("Ajouter une application à la main…")
        apply_button_style_to_widget(self._source_add_btn, "secondary")
        self._source_add_btn.clicked.connect(lambda: self._source_ajouter())
        gestes.addWidget(self._source_add_btn)
        self._tous_fichiers_btn = QPushButton("Voir tous les fichiers de sauvegarde")
        apply_button_style_to_widget(self._tous_fichiers_btn, "secondary")
        self._tous_fichiers_btn.clicked.connect(lambda: self._ouvrir_fiche(None))
        gestes.addWidget(self._tous_fichiers_btn)
        v.addLayout(gestes)
        panneaux = ColonnesAdaptatives(espacement=GAP, hauteur_min=240)
        panneaux.ajouter(self._build_postgres_panel(), 1)
        panneaux.ajouter(self._build_autre_base_panel(), 1)
        v.addWidget(panneaux)
        return vue

    # ------------------------------------------------- navigation entre les vues
    def _aller(self, vue: int):
        for numero, widget in enumerate(self._vues):
            widget.setVisible(numero == vue)
        if not self._busy:
            self._console.setVisible(False)
        self._scroll.verticalScrollBar().setValue(0)

    def ouvrir_application(self, ident: str | None = None):
        """Fiche d'une application (liens venus d'autres pages), sinon la liste."""
        if ident and any(s.id == ident for s in self._sources):
            self._ouvrir_fiche(ident)
        else:
            self._aller(self.VUE_LISTE)

    def _ouvrir_fiche(self, ident: str | None):
        self._ident_courant = ident
        self._tree.clear()          # les cases cochées ne passent pas d'une fiche à l'autre
        self._rebuild_tree()
        self._rendre_fiche()
        self._update_source_actions()
        self._aller(self.VUE_FICHE)

    def _montrer_console(self):
        self._console.setVisible(True)
        QTimer.singleShot(0, self, lambda: self._scroll.ensureWidgetVisible(self._console))

    def _application(self, ident: str | None) -> ea.Application | None:
        """La ligne `ident`, désignée par sa clé ou par son identifiant. Une
        application déclarée passe avant un conteneur inconnu du même nom."""
        applications = self._inventaire.applications if self._inventaire else []
        trouvees = [a for a in applications if ident in (a.cle, a.ident)]
        trouvees.sort(key=lambda a: a.genre in (ea.A_PROTEGER, ea.INCONNUE))
        return trouvees[0] if trouvees else None

    def _rendre_fiche(self):
        source = self._selected_source()
        app = self._application(self._ident_courant)
        self._fiche_gestes.setVisible(source is not None)
        if self._ident_courant is None:
            self._fiche_titre.setText("Tous les fichiers de sauvegarde")
            self._fiche_etat.setText("")
            self._fiche_etat.setVisible(False)
            return
        nom = (source.libelle or source.id) if source else (
            app.libelle if app else self._ident_courant)
        self._fiche_titre.setText(nom)
        lignes = []
        if app is not None:
            if app.avertissement:
                lignes.append(app.avertissement)
            lignes.append(f"Sur ce serveur : {app.local[0]}. "
                          f"Second serveur : {app.distant[0]}.")
        if source is not None:
            lignes.append(programme_serveur.detail_contenu(source))
        else:
            lignes.append("Cette application n'est plus déclarée : ses fichiers restent "
                          "disponibles, aucun nouveau n'est ajouté.")
        self._fiche_etat.setText("\n".join(l for l in lignes if l))
        self._fiche_etat.setVisible(True)

    # ------------------------------------------------- gestes de la liste
    def _geste_application(self, geste: str, cle: str):
        app = self._application(cle)
        ident = app.ident if app is not None else cle
        if geste == "ouvrir":
            self._ouvrir_fiche(ident)
        elif geste == "restaurer":
            self._restaurer(ident)
        elif geste == "coffre":
            if self._services.page_exists("coffre"):
                self._services.open_page("coffre")
        elif self._busy:
            return
        elif geste == "sauvegarder":
            source = backup_sources.trouver(self._sources, ident)
            if source is not None:
                self._sauvegarder([source])
        elif geste == "proteger":
            if app is not None:
                self._proteger([app])
        elif geste == "preciser":
            self._preciser(cle)
        elif geste == "rattacher":
            source = backup_sources.trouver(self._sources, ident)
            if source is not None and app is not None:
                self._modifier(source, app.source)
        elif geste == "ignorer":
            ignorees = list(self._config.get(ea.CLE_IGNOREES) or [])
            self._config.set(ea.CLE_IGNOREES, sorted({*ignorees, ident}))
            self._recalculer_inventaire()
        elif geste == "reafficher":
            self._config.set(ea.CLE_IGNOREES, [])
            self._recalculer_inventaire()

    def _restaurer(self, ident: str | None):
        if self._services.page_exists("restauration"):
            self._services.open_page("restauration", application=ident)

    def _preciser(self, ident: str):
        """Application que l'appli ne connaît pas : l'utilisateur dit quoi copier."""
        app = self._application(ident)
        if app is None:
            return
        images = {c.nom: c.image_courte for c in self._conteneurs or []}
        ebauche = app.source or ebauche_source(app, images)
        source = self._source_ajouter(ebauche)
        if source is not None:
            self._proteger([ea.Application(
                source.id, ea.INCONNUE, source.libelle,
                programme_serveur.decrire_contenu(source), source=source)])

    def _proteger_tout(self):
        connues = [a for a in (self._inventaire.a_proteger if self._inventaire else [])
                   if a.genre == ea.A_PROTEGER]
        if connues:
            self._proteger(connues)

    def _proteger(self, applications: list):
        """Déclarer, programmer, première sauvegarde : un seul geste."""
        if self._busy or not self._require_connected():
            return
        planning = self.planning
        if planning is not None and planning.occupe:
            show_error(self, "Planning occupé",
                       "Une opération est en cours dans l'onglet Planning : attendez "
                       "sa fin, puis recommencez.")
            return
        horaire = planning.horaire_lisible() if planning is not None else ""
        dialogue = DialogueProteger(self, applications, horaire,
                                    bool(self._config.get("backup_remote_enabled")))
        if dialogue.exec() != QDialog.Accepted:
            return
        choix = dialogue.choix()
        sources = []
        for spec in choix.sources:
            # `auto` ne devient vrai qu'une fois le planning écrit sur le serveur.
            source = replace(spec, copie_distante=choix.second_serveur, auto=False)
            existante = backup_sources.trouver(self._sources, spec.id)
            if existante is None:
                self._sources.append(source)
            else:
                # Déjà déclarée : son planning et ses versions gardées restent.
                source = replace(source, auto=existante.auto,
                                 retention_archive=existante.retention_archive,
                                 retention_base=existante.retention_base)
                self._sources[self._sources.index(existante)] = source
            sources.append(source)
        if not self._persist_sources():
            # Rien n'a été écrit : on reprend la liste du disque.
            self._sources = backup_sources.charger_pour_config(self._config, self._accounts)
            return
        self._refresh_sources_ui()
        self._recalculer_inventaire()

        def suite(installe: bool = True):
            self._occuper(False)
            self._sources = backup_sources.charger_pour_config(self._config, self._accounts)
            self._refresh_sources_ui()
            self._recalculer_inventaire()
            if not installe:
                noms = ", ".join(s.libelle or s.id for s in sources)
                show_error(
                    self, "Pas encore dans le planning",
                    f"{noms} : ajoutées à vos applications, mais pas à la sauvegarde "
                    "automatique. L'onglet Planning dit pourquoi et permet de réessayer.")
            if choix.maintenant:
                self._sauvegarder([s for s in self._sources
                                   if s.id in {x.id for x in sources}])

        if choix.planifier and planning is not None:
            self._occuper(True)     # un second « Protéger… » attendrait pour rien
            planning.installer({s.id for s in sources}, suite)
        else:
            suite()

    # ------------------------------------------------- inventaire
    def _recalculer_inventaire(self):
        """Refait la liste à partir des dernières lectures (aucun réseau)."""
        if not self._verdict_possible or not self._conteneurs_recus:
            return
        self._inventaire = ea.construire(
            sources=self._sources, entrees=self._entries, conteneurs=self._conteneurs,
            etat_coffre=self._etat_coffre, copie=self._copie,
            ignorees=self._config.get(ea.CLE_IGNOREES) or (),
            maintenant=time.time(), rappel_jours=int(self._config.get("backup_warn_days")),
            jours_programmes=fraicheur_sauvegarde.jours_programmes(self._config),
            derniere_complete=derniere_sauvegarde_complete,
            calculer_couverture=calculer_couverture, sources_orphelines=sources_orphelines,
            conteneur_reel=_conteneur_reel, specs=specs_connues(),
        )
        message = ""
        if not self._inventaire.conteneurs_lus:
            message = ("La liste des applications installées n'a pas pu être lue : seules "
                       "celles déjà déclarées sont affichées.")
        if self._listing_incomplet:
            message = ("Un dossier de sauvegarde n'a pas pu être lu (voir le journal) : "
                       "les dates affichées peuvent être fausses.")
        self._liste.montrer(self._inventaire, message)
        self._liste.activer(not self._busy)
        n = sum(a.genre == ea.A_PROTEGER for a in self._inventaire.a_proteger)
        self._proteger_btn.setText(
            f"Protéger les {n} applications reconnues…" if n > 1
            else "Protéger l'application reconnue…")
        self._proteger_btn.setVisible(n > 1)
        self._rendre_fiche()
        if self.annoncer is not None:
            self.annoncer(self._inventaire)

    def _on_conteneurs(self, result):
        self._conteneurs_recus = True
        self._conteneurs = (ea.lire_conteneurs(result.stdout)
                            if result.exit_code == 0 else None)
        self._recalculer_inventaire()

    def _on_copie(self, result):
        etat = lire_etat_envoi(result.stdout) if result.exit_code == 0 else None
        self._copie = etat or ()
        self._recalculer_inventaire()

    def _build_postgres_panel(self) -> QWidget:
        box = QGroupBox("Copier des bases PostgreSQL")
        v = QVBoxLayout(box)
        v.setSpacing(6)

        source_row = QHBoxLayout()
        source_row.addWidget(QLabel("Source :"))
        self._pg_source_combo = SafeComboBox()
        source_row.addWidget(self._pg_source_combo, 1)
        self._manage_accounts_btn = QPushButton("Comptes…")
        apply_button_style_to_widget(self._manage_accounts_btn, "secondary")
        self._manage_accounts_btn.clicked.connect(self._manage_accounts)
        source_row.addWidget(self._manage_accounts_btn)
        v.addLayout(source_row)

        self._list_bases_btn = QPushButton("Lister les bases")
        apply_button_style_to_widget(self._list_bases_btn, "secondary")
        self._list_bases_btn.clicked.connect(self._list_bases)
        v.addWidget(self._list_bases_btn)

        self._bases_holder = QWidget()
        self._bases_layout = QVBoxLayout(self._bases_holder)
        self._bases_layout.setContentsMargins(4, 0, 4, 0)
        self._bases_layout.setSpacing(2)
        self._bases_hint = QLabel("Cliquez « Lister les bases » pour choisir.")
        self._bases_hint.setStyleSheet(f"color:{COLORS['text_light']};")
        self._bases_layout.addWidget(self._bases_hint)
        v.addWidget(self._bases_holder)

        self._dump_sel_btn = QPushButton("Sauvegarder la sélection")
        apply_button_style_to_widget(self._dump_sel_btn, "success")
        self._dump_sel_btn.clicked.connect(self._dump_selection)
        v.addWidget(self._dump_sel_btn)

        self._dumpall_btn = QPushButton("Toutes les bases de ce conteneur")
        apply_button_style_to_widget(self._dumpall_btn, "secondary")
        self._dumpall_btn.clicked.connect(self._dump_all)
        v.addWidget(self._dumpall_btn)

        v.addStretch(1)
        return box

    def _build_autre_base_panel(self) -> QWidget:
        # Dump « autre base » (brique 56) : outil générique, jumeau réduit des
        # « Outils Postgres » ci-contre — remplace les panneaux dédiés MariaDB
        # (48) et MongoDB (54), et couvre en plus Redis/InfluxDB (55) SANS
        # panneau supplémentaire. Une source déclare une composante
        # base_maria/base_mongo/base_redis/base_influx (page Sources) ;
        # `composante_autre_base` la retrouve, `build_autre_base_dump_cmd` la
        # dumpe — toujours l'instance ENTIÈRE, quel que soit le moteur.
        box = QGroupBox("Copier une autre base")
        v = QVBoxLayout(box)
        v.setSpacing(6)

        aide = QLabel(
            "Copie complète de la base MariaDB, MongoDB, Redis ou InfluxDB d'une "
            "application déjà protégée."
        )
        aide.setStyleSheet(f"color:{COLORS['text_secondary']};")
        aide.setWordWrap(True)
        v.addWidget(aide)

        source_row = QHBoxLayout()
        source_row.addWidget(QLabel("Source :"))
        self._autre_source_combo = SafeComboBox()
        source_row.addWidget(self._autre_source_combo, 1)
        v.addLayout(source_row)

        self._dump_autre_btn = QPushButton("Copier cette base")
        apply_button_style_to_widget(self._dump_autre_btn, "success")
        self._dump_autre_btn.clicked.connect(self._dump_autre_base)
        v.addWidget(self._dump_autre_btn)

        v.addStretch(1)
        return box

    # ------------------------------------------------- cycle de vie de la page
    def showEvent(self, event):
        super().showEvent(event)
        # Le DISQUE fait foi à chaque affichage (brique 72). Une source peut
        # avoir été déclarée AILLEURS depuis la construction de cette page :
        # onglet « Mes applications » juste à côté (53), étape satellite d'un parcours
        # d'installation (47), autre profil. Cette page-ci gardait la liste
        # chargée à sa construction — la source n'apparaissait donc qu'au
        # prochain lancement de l'appli (signalé par Yannis le 06/09/2026 :
        # « je comprends pas à quel moment elle finit par apparaître »). Même
        # geste que `modules/restauration.py`, qui rechargeait déjà ainsi.
        self._accounts = pg_accounts.charger(
            pg_accounts.pg_accounts_json_path(self._config)
        )
        self._sources = backup_sources.charger_pour_config(self._config, self._accounts)
        self._refresh_sources_ui()
        self._refresh_dest_banner()
        self.refresh()

    def _on_ssh_state(self, state: str):
        if state == "connecté":
            self.refresh()
            return
        # Un autre serveur peut suivre : rien de l'ancien ne doit rester affiché.
        self._verdict_possible = self._conteneurs_recus = False
        self._conteneurs = self._copie = self._inventaire = self._etat_coffre = None
        self._entries = []
        self._rebuild_tree()
        self._liste.montrer(None, "Connectez-vous au serveur pour voir vos applications.")
        self._proteger_btn.setVisible(False)
        if self.annoncer is not None:
            self.annoncer(None)

    def recharger_donnees_locales(self):
        """Relit les données du profil gardées en mémoire (état du serveur
        relu à la connexion, 14/12/2026) : sinon le prochain enregistrement
        de cette page réécrirait l'ancienne version. Aucune lecture réseau."""
        if self._busy:
            # Relue à la fin de l'opération (RechargeDiffereeMixin).
            self._noter_recharge_differee()
            return  # une opération en cours s'appuie sur la liste actuelle
        self._accounts = pg_accounts.charger(
            pg_accounts.pg_accounts_json_path(self._config)
        )
        self._sources = backup_sources.charger_pour_config(self._config, self._accounts)
        self._refresh_sources_ui()
        self._refresh_dest_banner()

    # ------------------------------------------------ destination (brique 10)
    def _destination(self):
        """Destination effective des sauvegardes (interne ou disque externe)."""
        if destination_sauvegarde is not None:
            return destination_sauvegarde(self._config)
        return _Dest(str(self._config.get("backup_dir")), "interne", None, None)

    def _backup_dir(self) -> str:
        return self._destination().dir

    @staticmethod
    def _dest_prefix(destination) -> str:
        """Préfixe d'avertissement (⚠ disque non chiffré) pour les confirmations."""
        return (destination.avert + "\n\n") if destination.avert else ""

    def _refresh_dest_banner(self):
        dest = self._destination()
        if dest.kind == "externe_clair":
            self._dest_banner.setText(dest.avert or "")
            self._dest_banner.setStyleSheet(
                f"background:{COLORS['bg_alt']}; color:{COLORS['warning']}; "
                f"font-weight:600; border:1px solid {COLORS['warning']}; "
                f"border-radius:6px; padding:8px;"
            )
            self._dest_banner.setVisible(True)
        else:
            self._dest_banner.setVisible(False)

    def _precondition_ops(self, dest) -> list:
        """Op de vérification « disque monté » à exécuter avant d'écrire (brique 10)."""
        if dest.check_cmd:
            return [_Op("Vérification du disque de sauvegarde monté", dest.check_cmd)]
        return []

    # -------------------------------------------------------- historique
    def refresh(self):
        """mkdir -p des sous-dossiers puis `find` (async). Ignoré si déconnecté."""
        if self._busy or not self._ssh.is_connected():
            return
        destination = self._destination()
        backup_dir = destination.dir
        self._ssh.run_async(ea.CMD_CONTENEURS, self._on_conteneurs)
        cible = cible_distante(self._config)
        if cible is None:
            self._copie = None
        else:
            self._ssh.run_async(build_lire_etat_envoi_cmd(cible.key_path), self._on_copie)

        def lister(_result=None):
            self._ssh.run_async(
                build_mkdir_cmd(backup_dir),
                lambda _r: self._ssh.run_async(build_find_cmd(backup_dir), self._on_find),
            )

        if not destination.check_cmd:
            lister()
            return

        # Disque externe : on vérifie qu'il est monté AVANT le `mkdir -p`, qui
        # sinon créerait ses dossiers dans le point de montage vide — donc sur
        # le disque système — et listerait un historique vide trompeur.
        def apres_verif(result):
            if result.exit_code != 0:
                self._on_destination_absente()
            else:
                lister()

        self._ssh.run_async(destination.check_cmd, apres_verif)

    def _on_destination_absente(self):
        """Disque de sauvegarde configuré mais non monté : pas d'historique à
        montrer, et surtout pas « aucune sauvegarde » (ce serait faux)."""
        self._listing_incomplet = False
        self._verdict_possible = False
        self._entries = []
        self._rebuild_tree()
        self._liste.montrer(None, "Le disque de sauvegarde n'est pas monté : impossible de "
                                  "dire ce qui est sauvegardé. Ouvrez « Où vont les copies ».")
        self._proteger_btn.setVisible(False)
        if self.annoncer is not None:
            self.annoncer(None)
        self._services.set_status_chip(
            "backups",
            "Sauvegardes — disque de sauvegarde non monté : historique indisponible",
            "danger",
        )
        self._refresh_dest_banner()

    def _on_find(self, result):
        # Code retour non nul = `find` n'a pas pu tout lire (brique 73). On
        # affiche quand même ce qui est revenu — c'est mieux que rien — mais
        # l'âge affiché ne vaut plus rien : le dernier exemplaire d'une source
        # peut être justement dans le dossier illisible. Le chip le dit.
        self._listing_incomplet = result.exit_code != 0
        backup_dir = self._backup_dir()
        self._entries = parse_find_listing(result.stdout, backup_dir)
        self._rebuild_tree()
        self._refresh_dest_banner()
        # Une application peut n'être sauvegardée que par le coffre hors site :
        # son dernier envoi est relu AVANT de publier le verdict, sinon le
        # bandeau passerait par l'orange à chaque rafraîchissement.
        self._ssh.run_async(
            fraicheur_sauvegarde.build_lire_envois_cmd(), self._on_envois_coffre
        )

    def _on_envois_coffre(self, result):
        # Lecture ratée → on ne sait rien du coffre : seul le local compte.
        self._etat_coffre = (
            coffre_etat.lire_etat(result.stdout) if result.exit_code == 0 else None
        )
        self._verdict_possible = True
        self._update_ages_and_chip()

    def recalculer_etat(self):
        """Rejuge sans relire le serveur (les jours programmés ont pu changer,
        cf. `modules/sauvegardes.py`). Sans effet avant une première lecture."""
        if self._verdict_possible:
            self._update_ages_and_chip()

    def _rebuild_tree(self):
        selected = self._selected_path()
        checked = {entry.path for entry in self._checked_entries()}
        expanded = {
            self._tree.topLevelItem(i).data(_COL_CAT, _ROLE_CATEGORY)
            for i in range(self._tree.topLevelItemCount())
            if self._tree.topLevelItem(i).isExpanded()
        }
        self._tree.blockSignals(True)
        self._tree.clear()
        seul = self._ident_courant
        for category, entries in group_entries_by_category(
                [e for e in self._entries if seul is None or e.category == seul]):
            parent = QTreeWidgetItem(self._tree)
            parent.setFlags(parent.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate)
            parent.setCheckState(_COL_CAT, Qt.Unchecked)
            parent.setText(_COL_CAT, self._category_label(category))
            parent.setText(
                _COL_FILE,
                f"{len(entries)} sauvegarde" + ("s" if len(entries) > 1 else ""),
            )
            parent.setText(_COL_DATE, format_date(entries[0].mtime))
            parent.setText(_COL_SIZE, human_size(sum(e.size for e in entries)))
            parent.setData(_COL_CAT, _ROLE_CATEGORY, category)
            parent.setToolTip(_COL_DATE, "Date de la sauvegarde la plus récente")
            parent.setToolTip(_COL_SIZE, "Taille totale de ces sauvegardes")
            for column in range(len(_HEADERS)):
                font = parent.font(column)
                font.setBold(True)
                parent.setFont(column, font)
            parent.setExpanded(seul is not None or category in expanded)

            for entry in entries:
                item = QTreeWidgetItem(parent)
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(
                    _COL_CAT, Qt.Checked if entry.path in checked else Qt.Unchecked
                )
                item.setText(_COL_FILE, entry.filename)
                item.setText(_COL_TYPE, type_sauvegarde(entry.filename, self._sources))
                item.setText(_COL_DATE, format_date(entry.mtime))
                item.setText(_COL_SIZE, human_size(entry.size))
                item.setData(_COL_CAT, _ROLE_PATH, entry.path)
        self._tree.blockSignals(False)
        if selected is not None:
            self._reselect(selected)
        self._update_file_actions()

    def _category_label(self, category: str) -> str:
        """Libellé humain de la source, avec repli sur son identifiant."""
        if category == DOSSIER_RAPATRIE:
            return "Versions rapatriées du coffre"
        source = backup_sources.trouver(self._sources, category)
        return source.libelle if source is not None else category

    def _categories(self) -> list[str]:
        found = {e.category for e in self._entries}
        ordered = [s.id for s in self._sources]
        for cat in sorted(found):
            if cat not in ordered:
                ordered.append(cat)
        return ordered

    def _update_ages_and_chip(self):
        self._recalculer_inventaire()
        # L'ancienneté par catégorie n'a plus d'affichage propre ici (brique 37) :
        # elle est portée par le chip `backups`, que le bandeau partagé de la page
        # Sauvegardes rend sur sa ligne « Dernier exemplaire ? ».
        if getattr(self, "_listing_incomplet", False):
            # Un âge calculé sur un listing amputé est un âge FAUX : ne jamais
            # le rendre en vert, et dire pourquoi (brique 73).
            self._services.set_status_chip(
                "backups",
                "Sauvegardes — listing INCOMPLET (un dossier n'a pas pu être lu, "
                "voir le journal) : anciennetés non fiables",
                "danger",
            )
            return
        now = time.time()
        rappel = int(self._config.get("backup_warn_days"))
        jours = fraicheur_sauvegarde.jours_programmes(self._config)
        verdicts = []
        for cat in self._categories():
            source = backup_sources.trouver(self._sources, cat)
            if not fraicheur_sauvegarde.a_juger(cat, source):
                continue
            verdicts.append((cat, fraicheur_sauvegarde.juger(
                source, cat, derniere_sauvegarde_complete(self._entries, cat), now,
                fraicheur_sauvegarde.seuil_jours(source, rappel, jours),
                self._etat_coffre,
            )))
        self._services.set_status_chip("backups", *fraicheur_sauvegarde.resumer(verdicts))

    # ----------------------------------------------- sélection historique
    def _selected_path(self) -> str | None:
        items = self._tree.selectedItems()
        if not items:
            return None
        return items[0].data(_COL_CAT, _ROLE_PATH)

    def _selected_entry(self) -> BackupEntry | None:
        path = self._selected_path()
        if path is None:
            return None
        for entry in self._entries:
            if entry.path == path:
                return entry
        return None

    def _checked_entries(self) -> list[BackupEntry]:
        """Sauvegardes cochées, dans l'ordre de l'historique (récentes d'abord)."""
        checked_paths: set[str] = set()
        for i in range(self._tree.topLevelItemCount()):
            parent = self._tree.topLevelItem(i)
            for j in range(parent.childCount()):
                item = parent.child(j)
                if item.checkState(_COL_CAT) == Qt.Checked:
                    path = item.data(_COL_CAT, _ROLE_PATH)
                    if path:
                        checked_paths.add(path)
        return [entry for entry in self._entries if entry.path in checked_paths]

    def _reselect(self, path: str):
        for i in range(self._tree.topLevelItemCount()):
            parent = self._tree.topLevelItem(i)
            for j in range(parent.childCount()):
                item = parent.child(j)
                if item.data(_COL_CAT, _ROLE_PATH) == path:
                    parent.setExpanded(True)
                    self._tree.setCurrentItem(item)
                    return

    def _on_tree_selection_changed(self):
        """Un clic sur un type révèle ses sauvegardes ; un fichier active les actions."""
        items = self._tree.selectedItems()
        if items and items[0].data(_COL_CAT, _ROLE_PATH) is None:
            items[0].setExpanded(True)
        self._update_file_actions()

    def _on_tree_item_changed(self, _item, column):
        """Actualise le nombre à télécharger après une case cochée/décochée."""
        if column == _COL_CAT:
            self._update_file_actions()

    def _on_group_collapsed(self, parent):
        """Ne garde pas active une sauvegarde devenue invisible dans un groupe fermé."""
        items = self._tree.selectedItems()
        if items and items[0].parent() is parent:
            self._tree.clearSelection()
        self._update_file_actions()

    def _update_file_actions(self):
        checked_count = len(self._checked_entries())
        selected = self._selected_path() is not None
        available = not self._busy and not self._download_running
        self._download_btn.setText(
            f"Télécharger ({checked_count})…" if checked_count else "Télécharger…"
        )
        self._download_btn.setEnabled((checked_count > 0 or selected) and available)
        self._delete_btn.setEnabled(selected and available)
        config_ok = self._selected_config_archive() is not None and available
        self._list_content_btn.setEnabled(config_ok)
        self._extract_btn.setEnabled(config_ok)

    # ------------------------------------------------- bases Postgres
    def _list_bases(self):
        if self._busy or not self._require_connected():
            return
        source = self._pg_source()
        if source is None:
            return
        creds = self._resolve_pg_credentials(source.base.compte)
        if creds is None:
            return
        user, pwd, base, env = creds
        pg = source.base.conteneur
        self._ssh.run_async(
            build_psql_list_cmd(pg, user, with_password=bool(pwd), base=base,
                                password_env=env),
            self._on_bases,
            input_data=pwd or None,
        )

    def _on_bases(self, result):
        if result.exit_code != 0:
            show_error(
                self,
                "Liste des bases",
                result.stderr.strip() or f"Code de retour {result.exit_code}.",
            )
            return
        bases = parse_datnames(result.stdout)
        self._populate_bases(bases)

    def _populate_bases(self, bases: list[str]):
        self._clear_layout(self._bases_layout)
        self._base_checks = {}
        if not bases:
            lab = QLabel("Aucune base trouvée.")
            lab.setStyleSheet(f"color:{COLORS['text_light']};")
            self._bases_layout.addWidget(lab)
            return
        for base in bases:
            check = QCheckBox(base)
            self._base_checks[base] = check
            self._bases_layout.addWidget(check)

    @staticmethod
    def _clear_layout(layout):
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _selected_bases(self) -> list[str]:
        return [name for name, chk in self._base_checks.items() if chk.isChecked()]

    # ------------------------------------------------- comptes Postgres
    def _manage_accounts(self):
        dialog = _PgAccountsDialog(self, self._accounts, self._vault, self._config)
        dialog.exec()
        # Le disque fait foi : on recharge et on oublie les mots de passe en cache.
        self._accounts = pg_accounts.charger(pg_accounts.pg_accounts_json_path(self._config))
        self._pg_pw_cache.clear()
        self._refresh_sources_ui()   # les chips 🔑/$VAR des sources peuvent changer

    def _resolve_pg_credentials(self, account_id: str):
        """(user, mot_de_passe, base_connexion, variable_env) pour un dump.

        ("", "", "postgres", "") = rôle par défaut du conteneur. Si le compte
        déclare `mdp_env`, le secret vit dans l'environnement du conteneur :
        rien à demander, mot de passe vide et variable renvoyée à part. Sinon,
        ordre pour un rôle protégé : cache mémoire → coffre → saisie (avec offre
        de mémoriser si le coffre est ouvert). None si l'utilisateur annule.
        """
        if not account_id:
            return ("", "", "postgres", "")
        compte = pg_accounts.trouver(self._accounts, account_id)
        if compte is None:
            return ("", "", "postgres", "")   # compte supprimé entre-temps → défaut
        base = compte.base_connexion or "postgres"
        if not compte.requiert_mdp:
            return (compte.user, "", base, "")
        if compte.mdp_env:
            return (compte.user, "", base, compte.mdp_env)
        if account_id in self._pg_pw_cache:
            return (compte.user, self._pg_pw_cache[account_id], base, "")
        coffre_ouvert = self._vault is not None and self._vault.is_unlocked()
        if coffre_ouvert:
            secret = self._vault.get_secret(pg_accounts.vault_key(account_id))
            if secret:
                self._pg_pw_cache[account_id] = secret
                return (compte.user, secret, base, "")
        prompt = _PgPasswordPrompt(self, compte.user, coffre_ouvert)
        if prompt.exec() != QDialog.Accepted:
            return None
        pwd = prompt.password()
        self._pg_pw_cache[account_id] = pwd     # réutilisé le temps de la session
        if pwd and coffre_ouvert and prompt.remember():
            try:
                self._vault.set_secret(pg_accounts.vault_key(account_id), pwd)
            except Exception:  # noqa: BLE001 — mémorisation non bloquante
                pass
        return (compte.user, pwd, base, "")

    # ------------------------------------------------- sources (brique 17)
    def _refresh_sources_ui(self):
        """Reconstruit la fiche affichée et les sélecteurs des outils avancés."""
        if self._ident_courant is not None:
            self._rendre_fiche()
        # Sélecteur des outils Postgres : seules les sources AVEC une base.
        current = str(self._pg_source_combo.currentData() or "")
        self._pg_source_combo.blockSignals(True)
        self._pg_source_combo.clear()
        for source in self._sources:
            if source.base is not None:
                self._pg_source_combo.addItem(source.libelle or source.id, source.id)
        idx = self._pg_source_combo.findData(current)
        if idx >= 0:
            self._pg_source_combo.setCurrentIndex(idx)
        self._pg_source_combo.blockSignals(False)
        # Sélecteur du panneau « autre base » (brique 56) : seules les sources
        # avec une composante MariaDB/MongoDB/Redis/InfluxDB, moteur affiché
        # entre parenthèses pour lever toute ambiguïté.
        current_a = str(self._autre_source_combo.currentData() or "")
        self._autre_source_combo.blockSignals(True)
        self._autre_source_combo.clear()
        for source in self._sources:
            moteur, _ = composante_autre_base(source)
            if moteur is not None:
                self._autre_source_combo.addItem(
                    f"{source.libelle or source.id} ({_MOTEUR_PAR_CLE[moteur].libelle})",
                    source.id,
                )
        idx_a = self._autre_source_combo.findData(current_a)
        if idx_a >= 0:
            self._autre_source_combo.setCurrentIndex(idx_a)
        self._autre_source_combo.blockSignals(False)
        self._update_source_actions()

    def _selected_source(self):
        """L'application dont la fiche est ouverte."""
        if self._ident_courant is None:
            return None
        return backup_sources.trouver(self._sources, self._ident_courant)

    def _update_source_actions(self):
        a_selection = self._selected_source() is not None and not self._busy
        self._source_edit_btn.setEnabled(a_selection)
        self._source_del_btn.setEnabled(a_selection)
        self._source_backup_btn.setEnabled(a_selection)
        source = self._selected_source()
        self._source_emporter_btn.setEnabled(
            a_selection and bool(backup_sources.conteneurs_requis(source)))
        self._restore_btn.setEnabled(a_selection)

    def _persist_sources(self) -> bool:
        erreurs = backup_sources.valider(self._sources, self._accounts)
        if erreurs:
            show_error(self, "Sources invalides", "\n".join(erreurs))
            return False
        backup_sources.enregistrer(
            backup_sources.backup_sources_json_path(self._config), self._sources
        )
        return True

    def _source_ajouter(self, ebauche=None):
        """Ajoute une application, `ebauche` pré-remplissant le formulaire.
        Retourne la source ajoutée, `None` si rien ne l'a été."""
        form = _SourceForm(self, self._accounts, ebauche, config=self._config, ssh=self._ssh)
        if form.exec() != QDialog.Accepted:
            return None
        source = form.source()
        source.id = pg_accounts.slug_depuis(source.libelle, [s.id for s in self._sources])
        self._sources.append(source)
        if not self._persist_sources():
            self._sources.pop()
            return None
        self._refresh_sources_ui()
        self._recalculer_inventaire()
        return source

    def _source_modifier(self):
        source = self._selected_source()
        if source is not None:
            self._modifier(source, source)

    def _modifier(self, source, proposition):
        """Formulaire d'une application déclarée, rempli avec `proposition`."""
        form = _SourceForm(self, self._accounts, proposition, config=self._config,
                           ssh=self._ssh)
        if form.exec() != QDialog.Accepted:
            return
        modifiee = form.source()
        # L'id ne change JAMAIS (il porte le sous-dossier, donc l'historique et
        # la rétention — décision 3) ; seul le libellé est modifiable.
        modifiee.id = source.id
        modifiee.auto = source.auto
        idx = self._sources.index(source)
        self._sources[idx] = modifiee
        if not self._persist_sources():
            self._sources[idx] = source
            return
        self._refresh_sources_ui()
        self._recalculer_inventaire()
        if self.planning is not None:
            self.planning.recharger_donnees_locales()   # écarts avec le serveur

    def _source_supprimer(self):
        source = self._selected_source()
        if source is None:
            return
        if not confirm_action(
            self, "Ne plus protéger",
            f"Ne plus sauvegarder « {source.libelle or source.id} » ? Les versions déjà "
            f"faites restent sur le serveur, dans « {source.id}/ »."
            + (" Le planning du serveur la sauvegardera encore jusqu'à sa prochaine "
               "mise à jour (onglet Planning)." if source.auto else ""),
            f"backup_sources.json — {source.id}", danger=True,
        ):
            return
        idx = self._sources.index(source)
        self._sources.remove(source)
        if not self._persist_sources():
            # Rien n'a été écrit : la liste affichée doit rester celle du disque.
            self._sources.insert(idx, source)
            return
        self._refresh_sources_ui()
        self._recalculer_inventaire()
        if self.planning is not None:
            self.planning.recharger_donnees_locales()
        self._aller(self.VUE_LISTE)

    def _backup_source(self):
        """Sauvegarde l'application dont la fiche est ouverte."""
        source = self._selected_source()
        if source is not None:
            self._sauvegarder([source])

    def _sauvegarder(self, sources: list):
        """Sauvegarde ces applications l'une après l'autre, après UNE seule
        confirmation montrant toutes les commandes. Chacune garde sa propre
        séquence : l'échec de l'une n'empêche pas les suivantes."""
        if self._busy or not sources or not self._require_connected():
            return
        destination = self._destination()
        lots = []
        for source in sources:
            ops = self._ops_sauvegarde(source)
            if ops is None:
                return
            lots.append((source.libelle or source.id, ops))
        # ⚠ archive de configuration hors disque chiffré : dit UNE fois, ici,
        # sans être répété ailleurs (règle de ton du projet).
        prefixe = self._dest_prefix(destination)
        if (any(s.archive_hote is not None for s in sources)
                and destination.kind != "externe_chiffre"):
            prefixe += backup_config.AVERTISSEMENT_SECRETS + "\n\n"
        noms = ", ".join(f"« {nom} »" for nom, _ops in lots)
        if not confirm_action(
            self, "Sauvegarder maintenant",
            prefixe + f"Sauvegarder {noms} maintenant ?",
            "\n\n".join(f"# {nom}\n" + "\n".join(op.cmd for op in ops) for nom, ops in lots),
        ):
            return
        file = []
        for nom, ops in lots:
            ops = self._appliquer_sudo(ops)
            if ops is None:
                return
            file.append((self._precondition_ops(destination) + ops, f"Sauvegarde « {nom} »"))
        self._file_sauvegardes = file[1:]
        self._run_ops(*file[0])

    def _ops_sauvegarde(self, source) -> list[_Op] | None:
        """Séquence d'une application : maintenance ON → archive → base →
        maintenance OFF. `None` si la saisie d'un mot de passe est annulée."""
        destination = self._destination()
        backup_dir = destination.dir
        dossier = posixpath.join(backup_dir, source.id)
        ts = format_timestamp(datetime.now())
        nom = source.libelle or source.id

        use_maint = source.maintenance == "nextcloud_occ" and build_occ_cmd is not None
        artefacts: list[dict] = []
        fichiers_jeu: list[str] = []
        ops: list[_Op] = [
            _Op("Préparation du dossier", f"mkdir -p {shlex.quote(dossier)}", is_check=False)
        ]
        if use_maint:
            ops.append(_Op(
                "Passage en maintenance",
                build_occ_cmd(self._config, ["maintenance:mode", "--on"]),
                is_check=False,
            ))
        if source.archive is not None:
            arc_dest = posixpath.join(dossier, f"{source.id}_{ts}.tar.gz")
            a_froid = source.archive.mode == "arret"
            ops.append(_Op(
                f"Archive « {nom} »" + (" (application arrêtée le temps de l'archive)"
                                        if a_froid else ""),
                build_archive_source_cmd(source.archive, arc_dest),
                dest=arc_dest,
            ))
            artefacts.append({"role": "fichiers", "format": "tar.gz",
                              "fichier": posixpath.basename(arc_dest)})
            fichiers_jeu.append(arc_dest)
        if source.archive_hote is not None:
            arc_dest = posixpath.join(dossier, f"{source.id}_{ts}.tar.gz")
            # `avec_sudo` : sans root, `sshd_config`, `jail.local` et les `.env`
            # des stacks (0600 root) sortiraient de l'archive SANS erreur, à
            # cause de `--ignore-failed-read`. Une archive de configuration
            # amputée de ses secrets serait pire qu'une archive en échec.
            ops.append(_Op(
                f"Archive de configuration « {nom} »",
                backup_config.build_archive_config_cmd(
                    arc_dest, source.archive_hote.chemins,
                    source.archive_hote.exclusions, source.archive_hote.inventaire,
                    avec_sudo=True, stacks_dir=source.archive_hote.stacks_dir,
                ),
                dest=arc_dest,
            ))
            artefacts.append({"role": "configuration-serveur", "format": "tar.gz",
                              "fichier": posixpath.basename(arc_dest)})
            fichiers_jeu.append(arc_dest)
        if source.base is not None:
            creds = self._resolve_pg_credentials(source.base.compte)
            if creds is None:
                return
            user, pwd, base, env = creds
            pg_dest = posixpath.join(dossier, all_filename(ts))
            ops.append(_Op(
                f"Dump global « {nom} » (pg_dumpall)",
                build_pg_dumpall_cmd(source.base.conteneur, pg_dest, user,
                                     with_password=bool(pwd), base=base,
                                     password_env=env),
                dest=pg_dest, input_data=pwd or None,
            ))
            artefacts.append({"role": "base", "format": "postgres-sql.gz",
                              "fichier": posixpath.basename(pg_dest)})
            fichiers_jeu.append(pg_dest)
        moteur, spec_autre = composante_autre_base(source)
        if moteur is not None:
            autre_dest = posixpath.join(dossier, autre_base_filename(moteur, ts))
            libelle_moteur = _MOTEUR_PAR_CLE[moteur].libelle
            ops.append(_Op(
                f"Dump {libelle_moteur} « {nom} »",
                build_autre_base_dump_cmd(moteur, spec_autre, autre_dest),
                dest=autre_dest,
            ))
            artefacts.append({"role": "base", "format": moteur,
                              "fichier": posixpath.basename(autre_dest)})
            fichiers_jeu.append(autre_dest)
        if fichiers_jeu:
            nom_sha = backup_manifest.nom_empreintes(source.id, ts)
            dest_sha = posixpath.join(dossier, nom_sha)
            ops.append(_Op(
                "Empreintes SHA-256 du jeu",
                backup_manifest.build_ecrire_empreintes_cmd(dossier, fichiers_jeu, dest_sha),
                dest=dest_sha,
            ))
            nom_manifest = backup_manifest.nom_manifeste(source.id, ts)
            dest_manifest = posixpath.join(dossier, nom_manifest)
            try:
                serveur_origine = str(self._config.get("host") or "")
            except (KeyError, AttributeError, TypeError):
                serveur_origine = ""
            manifeste = backup_manifest.construire(
                source,
                horodatage=ts,
                serveur=serveur_origine,
                artefacts=artefacts,
                empreintes=nom_sha,
                compte=(pg_accounts.trouver(self._accounts, source.base.compte)
                        if source.base is not None else None),
            )
            ops.append(_Op(
                "Manifeste portable du jeu",
                backup_manifest.build_ecrire_manifeste_cmd(dest_manifest),
                dest=dest_manifest,
                input_data=backup_manifest.en_json(manifeste),
            ))
            dest_paquet = posixpath.join(
                dossier, backup_manifest.nom_paquet(source.id, ts)
            )
            ops.append(_Op(
                f"Paquet unique « {nom} »",
                backup_manifest.build_creer_paquet_cmd(
                    dossier, fichiers_jeu + [dest_sha, dest_manifest], dest_paquet
                ),
                dest=dest_paquet,
            ))
        if use_maint:
            ops.append(_Op(
                "Sortie de maintenance",
                build_occ_cmd(self._config, ["maintenance:mode", "--off"]),
                always=True,
                is_check=False,
            ))

        return ops

    # ------------------------------------ emporter une application (brique 74)
    def _emporter_source(self):
        """Premier temps : détecter les supports de transport branchés.

        Le dossier de la stack n'est pas deviné à partir de l'id de la source :
        il est LU sur le conteneur (label posé par Compose). D'où cet aller-
        retour avant de construire la séquence — une commande de lecture, sans
        effet, qui évite d'archiver un dossier inventé.
        """
        if self._busy or not self._require_connected():
            return
        source = self._selected_source()
        if source is None:
            return
        conteneurs = backup_sources.conteneurs_requis(source)
        if not conteneurs:
            show_error(
                self, "Emporter cette application",
                "Cette source ne vise aucun conteneur (c'est le cas de la source "
                "« configuration », qui archive des chemins de l'hôte) : il n'y a "
                "pas d'application à emporter ici. Utilisez la page Restauration "
                "→ « Extraire pour relecture… » pour la configuration du serveur.",
            )
            return
        self._source_emporter_btn.setEnabled(False)
        self._ssh.run_async(
            build_findmnt_root_cmd(),
            lambda r: self._emporter_disque_systeme(source, r),
        )

    def _emporter_disque_systeme(self, source, result):
        """Identifie d'abord le disque système : il ne sera jamais proposé."""
        if result.exit_code != 0 or not parse_findmnt_source(result.stdout):
            self._update_source_actions()
            show_error(
                self, "Recherche des supports",
                "Impossible d'identifier le disque système. Par sécurité, aucun "
                "disque n'est proposé. Rebranchez le support puis réessayez.",
            )
            return
        root_source = parse_findmnt_source(result.stdout)
        self._ssh.run_async(
            build_lsblk_cmd(),
            lambda r: self._emporter_supports_trouves(source, root_source, r),
        )

    def _emporter_supports_trouves(self, source, root_source: str, result):
        """Affiche le choix lisible, puis prépare le montage éventuel."""
        self._update_source_actions()
        if result.exit_code != 0:
            show_error(
                self, "Recherche des supports",
                result.stderr.strip() or "Impossible de lister les disques du serveur.",
            )
            return
        devices = parse_lsblk(result.stdout)
        system = system_disk_name(devices, root_source)
        supports = external_disk_candidates(devices, system)
        if not supports:
            show_error(
                self, "Aucun support externe trouvé",
                "Branchez une clé USB ou un disque externe sur le SERVEUR, attendez "
                "quelques secondes, puis cliquez de nouveau sur « Emporter cette "
                "application… ». Vous n'avez rien à monter ni aucun chemin à saisir.",
            )
            return
        dev = TransportPicker.choisir(self, supports, devices, mode="ecrire")
        if dev is None:
            return

        support = disk_mountpoint(devices, dev.name)
        preparation: list[_Op] = []
        nettoyage: list[_Op] = []
        chiffre = is_disk_encrypted(devices, dev.name)
        monte_par_appli = not bool(support)
        mount_source = ""
        if monte_par_appli:
            support = str(self._config.get("transport_dir")).strip().rstrip("/") or "/mnt/transport"
            preparation.append(_Op("Création du point de montage",
                                   build_mkdir_point_montage_cmd(support)))
            preparation.append(_Op(
                "Vérification du point de montage",
                build_mount_target_free_cmd(support),
            ))
            if chiffre:
                luks_dev = luks_source(devices, dev.name)
                if luks_dev is None:
                    show_error(self, "Support chiffré",
                               "Le volume LUKS est détecté, mais sa source est introuvable.")
                    return
                passphrase, ok = QInputDialog.getText(
                    self, "Déverrouiller le support",
                    "Ce support est chiffré (LUKS). Sa phrase secrète sert uniquement "
                    "à le déverrouiller pendant cette copie :",
                    QLineEdit.Password,
                )
                if not ok or not passphrase:
                    return
                mapper = (
                    "transport_" + re.sub(r"[^a-zA-Z0-9_.-]", "_", dev.name)
                    + "_" + datetime.now().strftime("%H%M%S")
                )
                preparation.insert(0, _Op(
                    "Déverrouillage du support chiffré",
                    build_luksopen_cmd(luks_dev.path, mapper),
                    input_data=passphrase,
                ))
                mount_source = mapper_path(mapper)
                nettoyage = [
                    _Op("Démontage du support",
                        build_safe_umount_cmd(mapper_path(mapper), support),
                        always=True, is_check=False),
                    _Op("Verrouillage du support chiffré", build_luksclose_cmd(mapper),
                        always=True, is_check=False),
                ]
            else:
                mount_dev = TransportPicker.choisir_volume(
                    self, devices, dev.name, monte=False,
                )
                if mount_dev is None or not mount_dev.fstype:
                    show_error(
                        self, "Support inutilisable",
                        "Ce support ne contient aucun système de fichiers reconnu. "
                        "Formatez-le d'abord depuis votre système habituel, puis réessayez. "
                        "Aucune donnée n'a été modifiée.",
                    )
                    return
                mount_source = mount_dev.path
                mount_fstype = mount_dev.fstype
                nettoyage = [
                    _Op("Démontage du support (vous pourrez le débrancher)",
                        build_safe_umount_cmd(mount_source, support),
                        always=True, is_check=False),
                ]
            mount_cmd = (
                build_mount_cmd(mount_source, support)
                if chiffre else
                build_mount_for_user_cmd(mount_source, support, mount_fstype)
            )
            preparation.append(_Op("Montage du support", mount_cmd))
        else:
            mounted = TransportPicker.choisir_volume(
                self, devices, dev.name, monte=True,
            )
            if mounted is None:
                show_error(
                    self, "Support inutilisable",
                    "Aucune partition montée exploitable n'a été choisie.",
                )
                return
            support = mounted.mountpoint
            mount_source = mounted.path
            remount = build_remount_for_user_cmd(
                mount_source, support, mounted.fstype,
            )
            if remount:
                preparation.append(_Op(
                    "Adaptation des droits du support exFAT/FAT/NTFS",
                    remount,
                ))

        preparation.append(_Op(
            "Vérification de l'identité du support",
            build_mounted_source_check_cmd(mount_source, support),
        ))

        if monte_par_appli:
            self._config.set("transport_dir", support)
        conteneurs = backup_sources.conteneurs_requis(source)
        self._ssh.run_async(
            paquet_app.build_inspect_stack_cmd(conteneurs),
            lambda r: self._emporter_suite(
                source, support, r, preparation, nettoyage, dev, chiffre, monte_par_appli,
                mount_source,
            ),
        )

    def _emporter_suite(
        self, source, support: str, result, preparation=None, nettoyage=None,
        support_dev=None, chiffre=False, monte_par_appli=False, mount_source="",
    ):
        """Second temps : la séquence, une fois le serveur interrogé.

        `mount_source` : périphérique du support, revalidé avant chaque fichier
        écrit. Il manquait à cette fonction (NameError à chaque « Emporter
        cette application », vu à la relecture bêta lot 4)."""
        preparation = list(preparation or [])
        nettoyage = list(nettoyage or [])
        if result.exit_code != 0:
            show_error(self, "Emporter cette application",
                       "Impossible d'inspecter les conteneurs de cette source — "
                       "sont-ils bien créés sur ce serveur ?\n\n"
                       + (result.stderr or "").strip())
            return
        images, dossier_stack = paquet_app.parse_inspect_stack(result.stdout)
        if not dossier_stack:
            # Stack créée sans Compose (ou label absent) : on demande plutôt que
            # de supposer `<stacks_dir>/<id>`, qui serait faux une fois sur deux.
            stacks_dir = str(self._config.get("stacks_dir"))
            propose = posixpath.join(stacks_dir, source.id)
            # Champ avec « Parcourir le serveur… » (22/12/2026), règle PILE.
            from core import chemins_serveur
            from ui.champ_emplacement import demander_emplacement

            dossier_stack = demander_emplacement(
                self, "Dossier de la stack",
                "Docker ne dit pas où vit le compose de cette application "
                "(conteneur créé sans Docker Compose ?).\n"
                "Dossier de la stack sur le serveur :",
                propose, usage=chemins_serveur.PILE, ssh=self._ssh,
                contexte={"stacks_dir": stacks_dir},
                raccourcis=lambda: chemins_serveur.raccourcis(self._config),
            )
            if not dossier_stack:
                return
        parent = posixpath.dirname(dossier_stack) or "/"
        nom_stack = posixpath.basename(dossier_stack)

        ts = format_timestamp(datetime.now())
        dossier = posixpath.join(support, source.id)
        nom = source.libelle or source.id
        use_maint = source.maintenance == "nextcloud_occ" and build_occ_cmd is not None
        fichiers: dict = {}

        utilisateur = str(self._config.get("user"))
        preparer_dossier = (
            f"mkdir -p {shlex.quote(dossier)} && "
            f"(chown -- {shlex.quote(utilisateur)} {shlex.quote(dossier)} "
            "2>/dev/null || true)"
        )
        ops: list[_Op] = preparation + [
            _Op("Contrôle du dossier du support", f"test -d {shlex.quote(support)}"),
            # Ce que le support EST vraiment (brique 74) : une clé oubliée
            # produirait un paquet écrit sur le disque du serveur, ce qu'on ne
            # découvrirait qu'en la rebranchant ailleurs, vide.
            _Op("Support (périphérique et système de fichiers)",
                f"findmnt -no SOURCE,FSTYPE,TARGET -T {shlex.quote(support)}",
                is_check=False),
            # Un montage Linux appartient souvent à root. L'assistant crée donc
            # le seul sous-dossier qu'il utilisera puis le donne au compte SSH.
            _Op("Création du dossier de l'application",
                f"sudo sh -c {shlex.quote(preparer_dossier)}"),
            _Op("Vérification de l'accès en écriture",
                f"test -w {shlex.quote(dossier)}"),
        ]
        if use_maint:
            ops.append(_Op("Passage en maintenance",
                           build_occ_cmd(self._config, ["maintenance:mode", "--on"]),
                           is_check=False))
        if source.archive is not None:
            dest = posixpath.join(dossier, f"{source.id}_{ts}.tar.gz")
            fichiers["donnees"] = posixpath.basename(dest)
            ops.append(_Op(
                f"Données « {nom} »",
                build_archive_source_cmd(source.archive, dest),
                dest=dest,
            ))
        if source.base is not None:
            creds = self._resolve_pg_credentials(source.base.compte)
            if creds is None:
                return
            user, pwd, base, env = creds
            dest = posixpath.join(dossier, all_filename(ts))
            fichiers["base"] = posixpath.basename(dest)
            ops.append(_Op(
                f"Base Postgres « {nom} »",
                build_pg_dumpall_cmd(source.base.conteneur, dest, user,
                                     with_password=bool(pwd), base=base, password_env=env),
                dest=dest, input_data=pwd or None,
            ))
        moteur, spec_autre = composante_autre_base(source)
        if moteur is not None:
            dest = posixpath.join(dossier, autre_base_filename(moteur, ts))
            fichiers["base"] = posixpath.basename(dest)
            ops.append(_Op(
                f"Base {_MOTEUR_PAR_CLE[moteur].libelle} « {nom} »",
                build_autre_base_dump_cmd(moteur, spec_autre, dest),
                dest=dest,
            ))
        dest_stack = posixpath.join(dossier, paquet_app.nom_stack_archive(source.id, ts))
        fichiers["stack"] = posixpath.basename(dest_stack)
        ops.append(_Op(
            "Fichiers de la stack (compose, .env…)",
            backup_config.build_archive_stack_cmd(parent, nom_stack, dest_stack),
            dest=dest_stack,
        ))
        fichiers_absolus = [posixpath.join(dossier, nom_fichier)
                            for nom_fichier in fichiers.values()]
        dest_empreintes = posixpath.join(
            dossier, paquet_app.nom_empreintes(source.id, ts),
        )
        ops.append(_Op(
            "Empreintes SHA-256 du paquet",
            paquet_app.build_ecrire_empreintes_cmd(
                dossier, fichiers_absolus, dest_empreintes,
            ),
            dest=dest_empreintes,
        ))
        ops.append(_Op(
            "Contrôle du paquet créé",
            paquet_app.build_verifier_paquet_cmd(
                fichiers_absolus, dest_stack, nom_stack, dest_empreintes,
            ),
        ))
        manifeste = paquet_app.construire_manifeste(
            source, ts=ts, serveur=self._nom_serveur(), dossier_stack=dossier_stack,
            images=images, fichiers=fichiers,
            empreintes=posixpath.basename(dest_empreintes),
        )
        dest_manifeste = posixpath.join(dossier, paquet_app.nom_manifeste(source.id, ts))
        ops.append(_Op(
            "Carte d'identité du paquet (manifeste)",
            paquet_app.build_ecrire_manifeste_cmd(dest_manifeste),
            dest=dest_manifeste,
            input_data=paquet_app.manifeste_json(manifeste),
        ))
        if use_maint:
            ops.append(_Op("Sortie de maintenance",
                           build_occ_cmd(self._config, ["maintenance:mode", "--off"]),
                           always=True, is_check=False))
        ops.extend(nettoyage)

        # Une sauvegarde peut durer longtemps. Avant CHAQUE création de fichier,
        # on revalide le périphérique : si la clé a été retirée entre deux
        # étapes, aucun fichier ne tombe dans le dossier vide du disque système.
        gardees: list[_Op] = []
        for op in ops:
            if op.dest:
                gardees.append(_Op(
                    "Support toujours présent",
                    build_mounted_source_check_cmd(mount_source, support),
                ))
            gardees.append(op)
        ops = gardees

        modele = (
            (support_dev.model or support_dev.path)
            if support_dev is not None else "support"
        )
        etat_montage = (
            f"L'application va le monter temporairement sur {support}, puis le démonter "
            "pour que vous puissiez le débrancher."
            if monte_par_appli else
            f"Il est déjà monté sur {support} : l'application l'utilisera à cet "
            "emplacement et le laissera monté."
        )
        avert_support = ""
        if not chiffre:
            avert_support = (
                "\n\n⚠ Ce support n'est pas chiffré : le paquet contient le fichier "
                ".env et peut donc contenir des mots de passe."
            )

        if not confirm_action(
            self, f"Emporter « {nom} »",
            f"Support choisi : {modele} ({human_disk_size(support_dev.size)})\n"
            f"{etat_montage}\n\n"
            f"Écrire un paquet complet de « {nom} » dans {dossier} ?\n\n"
            "Il contiendra les données, la base, les fichiers de la stack "
            "(compose et .env) et une carte d'identité qui permettra à l'autre "
            "serveur de savoir quoi en faire.\n\n"
            + backup_config.AVERTISSEMENT_SECRETS + avert_support,
            "\n".join(op.cmd for op in ops), danger=False,
        ):
            return
        ops = self._appliquer_sudo(ops)
        if ops is None:
            return
        self._run_ops(ops, f"Emporter « {nom} »")

    def _nom_serveur(self) -> str:
        """Étiquette du serveur d'origine écrite dans le manifeste — de quoi
        s'y retrouver plus tard, jamais un secret."""
        return f"{self._config.get('user')}@{self._config.get('host')}"

    def _appliquer_sudo(self, ops: list[_Op]) -> list[_Op] | None:
        """Transforme les ops en `sudo …` en `sudo -S …` + entrée standard.

        Les autres reviennent inchangées (y compris leur `input_data`, mot de
        passe Postgres compris). `None` si l'utilisateur refuse la saisie : la
        séquence entière est abandonnée plutôt que de produire une sauvegarde
        silencieusement incomplète. La demande a lieu APRÈS la confirmation,
        qui a montré la commande telle qu'elle est écrite (`sudo` en tête).
        """
        prets: list[_Op] = []
        for op in ops:
            a_lancer, entree = preparer_sudo(self, op.cmd, self._ssh,
                                             entree_programme=op.input_data)
            if a_lancer is None:
                return None
            prets.append(replace(op, cmd=a_lancer, input_data=entree))
        return prets

    def _pg_source(self):
        """Source sélectionnée dans les outils Postgres (None + message si aucune)."""
        source = backup_sources.trouver(
            self._sources, str(self._pg_source_combo.currentData() or "")
        )
        if source is None or source.base is None:
            show_error(
                self, "Aucune base PostgreSQL",
                "Protégez d'abord une application qui a une base PostgreSQL.",
            )
            return None
        return source

    # -------------------------------------- archives de configuration (brique 30)
    def _selected_config_archive(self):
        """L'entrée sélectionnée SI c'est une archive d'une source à chemins hôte."""
        entry = self._selected_entry()
        if entry is None or not entry.filename.endswith(".tar.gz"):
            return None
        source = backup_sources.trouver(self._sources, entry.category)
        if source is None or source.archive_hote is None:
            return None
        return entry

    def _list_archive_contents(self):
        entry = self._selected_config_archive()
        if entry is None or self._busy or not self._require_connected():
            return
        self._ssh.run_async(
            backup_config.build_tar_list_cmd(entry.path),
            lambda r, e=entry: self._on_tar_listing(r, e),
        )

    def _on_tar_listing(self, result, entry):
        self._montrer_console()
        self._console.clear()
        self._console.append_line(f"== Contenu de {entry.filename} ==")
        if result.exit_code != 0:
            self._console.append_line(
                result.stderr.strip() or f"Lecture impossible (code {result.exit_code})."
            )
            return
        self._console.append_line(result.stdout.rstrip() or "(archive vide)")
        self._console.append_line("")
        self._console.append_line(backup_config.PROCEDURE_RESTAURATION)

    def _extract_member(self):
        entry = self._selected_config_archive()
        if entry is None or self._busy or not self._require_connected():
            return
        self._ssh.run_async(
            backup_config.build_tar_list_cmd(entry.path),
            lambda r, e=entry: self._on_members_for_extract(r, e),
        )

    def _on_members_for_extract(self, result, entry):
        if result.exit_code != 0:
            show_error(self, "Lecture de l'archive",
                       result.stderr.strip() or f"Code de retour {result.exit_code}.")
            return
        membres = backup_config.parse_tar_listing(result.stdout)
        if not membres:
            show_error(self, "Archive vide", "Aucun fichier à extraire.")
            return
        membre = _MemberPicker.choisir(self, membres)
        if not membre:
            return
        local, _ = QFileDialog.getSaveFileName(
            self, "Enregistrer le fichier extrait", posixpath.basename(membre)
        )
        if not local:
            return
        self._ssh.run_async(
            build_extraction_base64_cmd(entry.path, membre),
            lambda r, m=membre, l=local: self._on_member_extracted(r, m, l),
        )

    def _on_member_extracted(self, result, membre, local):
        contenu, erreur = lire_extraction_base64(
            result.exit_code, result.stdout, result.stderr
        )
        if contenu is None:
            show_error(self, "Extraction échouée", erreur)
            return
        try:
            with open(local, "wb") as fh:
                fh.write(contenu)
        except OSError as exc:
            show_error(self, "Écriture impossible", str(exc))
            return
        # Le journal ne mentionne que les NOMS (jamais le contenu, qui peut
        # porter des secrets).
        self._services.journal.ok(f"Fichier extrait de l'archive : {membre} → {local}")
        self._montrer_console()
        self._console.clear()
        self._console.append_line(f"✔ « {membre} » extrait vers {local}")
        self._console.append_line("")
        self._console.append_line(backup_config.PROCEDURE_RESTAURATION)

    # ------------------------------------------------- sauvegardes Postgres
    def _ops_paquet_unique(self, source, dossier: str, ts: str,
                           artefacts: list[dict], fichiers: list[str]) -> list[_Op]:
        """Finalisation commune : empreintes + manifeste + unique `.gsbackup`.

        Un jeu qui ne couvre pas toute la source devient un paquet PARTIEL
        (`paquet_complet`) : hors rotation, jamais pris pour une sauvegarde à jour."""
        nom_sha = backup_manifest.nom_empreintes(source.id, ts)
        dest_sha = posixpath.join(dossier, nom_sha)
        nom_manifest = backup_manifest.nom_manifeste(source.id, ts)
        dest_manifest = posixpath.join(dossier, nom_manifest)
        try:
            serveur = str(self._config.get("host") or "")
        except (KeyError, AttributeError, TypeError):
            serveur = ""
        compte = (pg_accounts.trouver(self._accounts, source.base.compte)
                  if source.base is not None else None)
        manifeste = backup_manifest.construire(
            source, horodatage=ts, serveur=serveur, artefacts=artefacts,
            empreintes=nom_sha, compte=compte,
        )
        nommer = (backup_manifest.nom_paquet if paquet_complet(source, artefacts)
                  else backup_manifest.nom_paquet_partiel)
        dest_paquet = posixpath.join(dossier, nommer(source.id, ts))
        return [
            _Op("Empreintes SHA-256 du jeu",
                backup_manifest.build_ecrire_empreintes_cmd(
                    dossier, fichiers, dest_sha
                ), dest=dest_sha),
            _Op("Manifeste portable du jeu",
                backup_manifest.build_ecrire_manifeste_cmd(dest_manifest),
                dest=dest_manifest, input_data=backup_manifest.en_json(manifeste)),
            _Op(f"Paquet unique « {source.libelle or source.id} »",
                backup_manifest.build_creer_paquet_cmd(
                    dossier, fichiers + [dest_sha, dest_manifest], dest_paquet
                ), dest=dest_paquet),
        ]

    def _dump_selection(self):
        if self._busy or not self._require_connected():
            return
        bases = self._selected_bases()
        if not bases:
            show_error(self, "Aucune base", "Cochez au moins une base à sauvegarder.")
            return
        source = self._pg_source()
        if source is None:
            return
        creds = self._resolve_pg_credentials(source.base.compte)
        if creds is None:
            return
        user, pwd, _base, env = creds
        with_pw = bool(pwd)
        destination = self._destination()
        backup_dir = destination.dir
        pg = source.base.conteneur
        ts = format_timestamp(datetime.now())
        ops = []
        artefacts = []
        fichiers = []
        for base in bases:
            dest = posixpath.join(backup_dir, source.id, dump_filename(base, ts))
            ops.append(_Op(
                f"Dump de « {base} »",
                build_pg_dump_cmd(pg, base, dest, user, with_password=with_pw,
                                  password_env=env),
                dest=dest, input_data=pwd or None,
            ))
            artefacts.append({"role": "base", "format": "postgres-dump",
                              "fichier": posixpath.basename(dest)})
            fichiers.append(dest)
        dossier = posixpath.join(backup_dir, source.id)
        ops += self._ops_paquet_unique(source, dossier, ts, artefacts, fichiers)
        apercu = "\n".join(op.cmd for op in ops)
        if not confirm_action(
            self,
            "Sauvegarder Postgres",
            self._dest_prefix(destination) + f"Sauvegarder {len(bases)} base(s) ?",
            apercu,
        ):
            return
        prep = _Op("Préparation du dossier",
                   f"mkdir -p {shlex.quote(dossier)}",
                   is_check=False)
        self._run_ops(self._precondition_ops(destination) + [prep] + ops,
                      "Sauvegarde Postgres")

    def _dump_all(self):
        if self._busy or not self._require_connected():
            return
        source = self._pg_source()
        if source is None:
            return
        creds = self._resolve_pg_credentials(source.base.compte)
        if creds is None:
            return
        user, pwd, base, env = creds
        destination = self._destination()
        backup_dir = destination.dir
        pg = source.base.conteneur
        ts = format_timestamp(datetime.now())
        dest = posixpath.join(backup_dir, source.id, all_filename(ts))
        cmd = build_pg_dumpall_cmd(pg, dest, user, with_password=bool(pwd), base=base,
                                   password_env=env)
        dossier = posixpath.join(backup_dir, source.id)
        ops = [_Op("Dump global (pg_dumpall)", cmd, dest=dest, input_data=pwd or None)]
        ops += self._ops_paquet_unique(
            source, dossier, ts,
            [{"role": "base", "format": "postgres-sql.gz",
              "fichier": posixpath.basename(dest)}], [dest],
        )
        if not confirm_action(
            self,
            "Toutes les bases de ce conteneur",
            self._dest_prefix(destination) + "Sauvegarder TOUTES les bases (pg_dumpall) ?",
            "\n".join(op.cmd for op in ops),
        ):
            return
        prep = _Op("Préparation du dossier",
                   f"mkdir -p {shlex.quote(dossier)}",
                   is_check=False)
        self._run_ops(
            self._precondition_ops(destination)
            + [prep] + ops,
            "Sauvegarde globale",
        )

    # ------------------------------------------------- dump « autre base » (brique 56)
    def _dump_autre_base(self):
        if self._busy or not self._require_connected():
            return
        source = backup_sources.trouver(
            self._sources, str(self._autre_source_combo.currentData() or "")
        )
        moteur, spec = composante_autre_base(source) if source else (None, None)
        if moteur is None:
            show_error(self, "Aucune source",
                       "Protégez d'abord une application qui a une base MariaDB, "
                       "MongoDB, Redis ou InfluxDB.")
            return
        libelle_moteur = _MOTEUR_PAR_CLE[moteur].libelle
        destination = self._destination()
        backup_dir = destination.dir
        ts = format_timestamp(datetime.now())
        dest = posixpath.join(backup_dir, source.id, autre_base_filename(moteur, ts))
        cmd = build_autre_base_dump_cmd(moteur, spec, dest)
        dossier = posixpath.join(backup_dir, source.id)
        ops = [_Op(f"Dump {libelle_moteur} « {source.libelle} »", cmd, dest=dest)]
        ops += self._ops_paquet_unique(
            source, dossier, ts,
            [{"role": "base", "format": moteur,
              "fichier": posixpath.basename(dest)}], [dest],
        )
        if not confirm_action(
            self, f"Copier la base {libelle_moteur}",
            self._dest_prefix(destination)
            + f"Copier toute la base {libelle_moteur} de « {source.libelle} » ?",
            "\n".join(op.cmd for op in ops),
        ):
            return
        prep = _Op("Préparation du dossier",
                   f"mkdir -p {shlex.quote(dossier)}",
                   is_check=False)
        self._run_ops(
            self._precondition_ops(destination)
            + [prep] + ops,
            f"Dump {libelle_moteur}",
        )

    # ============================================ séquence d'opérations
    def _run_ops(self, ops: list[_Op], titre: str, suite: bool = False):
        """`suite` : sauvegarde enchaînée, la console garde les précédentes."""
        self._ops = ops
        self._ops_i = 0
        self._ops_failed = False
        self._ops_title = titre
        self._ops_results = {}
        self._failed_files = []
        self._current_op = None
        self._current_stream = None
        # Historique (brique 24) : de quoi rédiger « 2,3 Go en 4 min » à la fin.
        self._ops_debut = time.monotonic()
        self._ops_octets = 0
        self._montrer_console()
        if suite:
            self._console.append_line("")
        else:
            self._console.clear()
        self._console.append_line(f"== {titre} ==")
        self._begin_op()
        self._run_next_op()

    def _run_next_op(self):
        ops = self._ops
        while self._ops_i < len(ops):
            op = ops[self._ops_i]
            if self._ops_failed and not op.always:
                self._ops_results[op.label] = "ignorée"
                self._ops_i += 1
                continue
            break
        if self._ops_i >= len(ops):
            self._finish_ops()
            return
        op = ops[self._ops_i]
        self._current_op = op
        self._current_op_stderr = ""
        self._console.append_line("")
        self._console.append_line(f"▶ {op.label}")
        if op.dest and op.input_data is None:
            # Opération longue produisant un fichier, sans stdin : flux SANS plafond
            # de temps (le pty permet à .stop() de tuer la commande distante),
            # progression + chien de garde + lignes (avertissements) en direct.
            self._start_size_poll(op.dest)
            handle = self._ssh.stream(op.cmd)
            self._current_stream = handle
            handle.line_received.connect(self._on_stream_line)
            handle.finished.connect(self._on_stream_finished)
            return
        # Ops rapides (maintenance…) OU dump avec mot de passe (stdin requis, non
        # géré par stream) : run_async. Timeout large uniquement si un fichier est
        # produit (dump protégé) ; sinon le défaut suffit.
        if op.dest:
            self._start_size_poll(op.dest)
        timeout = _TIMEOUT_DUMP_STDIN if op.dest else 60
        self._ssh.run_async(op.cmd, self._on_op_done, timeout=timeout, input_data=op.input_data)

    def _on_op_done(self, result):
        self._stop_size_poll()
        op = self._current_op
        if op is None:
            return
        self._current_op_stderr = result.stderr or ""
        if op.dest:
            # Contrôle taille finale puis récap `ls -lh`, avant de statuer.
            self._ssh.run_async(
                build_stat_size_cmd(op.dest),
                lambda r, code=result.exit_code: self._on_op_final_size(r, code),
            )
            return
        self._settle_op(op, ok=(result.exit_code == 0), code=result.exit_code)

    def _on_stream_line(self, line: str):
        """Relaie une ligne du flux à la console ET garde les lignes utiles au
        diagnostic (droits) : `stream()` ne rend pas de stderr agrégé comme
        `run_async`, seulement des lignes une à une — on retient ici celles qui
        ressemblent à une erreur de permission pour `_settle_op`."""
        self._console.append_line(line)
        if "permission" in line.lower():
            self._current_op_stderr = (self._current_op_stderr + "\n" + line).strip()

    def _on_stream_finished(self, code: int):
        """Fin d'une op longue passée par `stream()` : même bilan que `_on_op_done`.

        code = -1 si la commande a été tuée (Stop manuel ou chien de garde) → l'op
        sera jugée en échec (taille>0 seule ne suffit pas), le fichier partiel
        proposé à la suppression, et les étapes `always` (sortie de maintenance)
        s'exécutent quand même.
        """
        self._stop_size_poll()
        self._current_stream = None
        op = self._current_op
        if op is None:
            return
        self._ssh.run_async(
            build_stat_size_cmd(op.dest),
            lambda r, c=code: self._on_op_final_size(r, c),
        )

    def _on_op_final_size(self, result, code: int):
        op = self._current_op
        if op is None:
            return
        size = _first_int(result.stdout) if result.exit_code == 0 else None
        self._ssh.run_async(
            build_ls_lh_cmd(op.dest),
            lambda r, c=code, s=size: self._on_op_ls(r, c, s),
        )

    def _on_op_ls(self, result, code: int, size: int | None):
        op = self._current_op
        if op is None:
            return
        if result.exit_code == 0 and result.stdout.strip():
            self._console.append_line(result.stdout.strip())
        ok = code == 0 and size is not None and size > 0
        if ok and op.dest:
            self._console.append_line("… contrôle d’intégrité en lecture")
            # Le contrôle relit TOUT le fichier sans rien afficher : le délai par
            # défaut (60 s sans sortie) le couperait sur n'importe quelle archive
            # de quelques Go, qui passerait alors pour ratée.
            self._ssh.run_async(
                build_backup_integrity_cmd(op.dest),
                lambda r, s=size: self._on_op_integrity(r, s),
                timeout=_TIMEOUT_CONTROLE_INTEGRITE,
            )
            return
        if op.dest:
            self._failed_files.append(op.dest)
        self._settle_op(op, ok=ok, code=code)

    def _on_op_integrity(self, result, size: int):
        op = self._current_op
        if op is None:
            return
        ok = result.exit_code == 0
        if ok:
            self._ops_octets += size
        elif op.dest:
            self._current_op_stderr = result.stderr or "contrôle d’intégrité échoué"
            if controle_a_conclu(result.exit_code):
                self._failed_files.append(op.dest)
            else:
                # Contrôle interrompu (connexion, délai) : on ne sait RIEN du
                # fichier. Ne jamais proposer de supprimer ce qui est peut-être
                # le seul exemplaire (un paquet a déjà effacé ses morceaux).
                self._console.append_line(
                    "⚠ Le contrôle d’intégrité n’a pas pu aller au bout : le fichier "
                    "est conservé, vérifiez-le depuis la page Restauration."
                )
        self._settle_op(op, ok=ok, code=result.exit_code)

    def _settle_op(self, op: _Op, ok: bool, code: int):
        if ok:
            self._ops_results[op.label] = "ok"
            self._console.append_html(
                f"<span style='color:{COLORS['success_log']};'>✔ {op.label}</span>"
            )
        else:
            self._ops_results[op.label] = "échec"
            self._console.append_html(
                f"<span style='color:{COLORS['danger']};'>✖ {op.label} (code {code})</span>"
            )
            if op.dest and "permission" in self._current_op_stderr.lower():
                # Même diagnostic + même commande de correction qu'à l'installation
                # de la planification (core.backup_config.message_droits) : inutile
                # de faire deviner deux fois la même chose.
                self._console.append_line("")
                self._console.append_line(backup_config.message_droits(
                    posixpath.dirname(op.dest),
                    str(self._config.get("user")),
                    self._current_op_stderr,
                ))
            if op.is_check:
                self._ops_failed = True
        self._ops_i += 1
        self._run_next_op()

    def _finish_ops(self):
        self._end_op()
        self.refresh()
        failed_files = list(self._failed_files)
        any_fail = any(v == "échec" for v in self._ops_results.values())
        self._tracer_evenement(any_fail)
        if any_fail:
            show_error(
                self,
                self._ops_title,
                "Une opération a échoué (voir la console et le journal).",
            )
        for dest in failed_files:
            self._offer_delete_failed(dest)
        if self._file_sauvegardes and not self._busy:
            self._run_ops(*self._file_sauvegardes.pop(0), suite=True)

    def _tracer_evenement(self, echec: bool):
        """Historique (brique 24) : une ligne au moment où le résultat est connu.

        Libellé rédigé uniquement : ni commande, ni sortie du serveur. Accès
        défensif — la page doit fonctionner sur un socle sans historique.
        """
        evenement = getattr(self._services, "evenement", None)
        if evenement is None:
            return
        duree = max(0, int(time.monotonic() - self._ops_debut))
        detail = f"{duree // 60} min {duree % 60} s" if duree >= 60 else f"{duree} s"
        if self._ops_octets:
            detail = f"{human_size(self._ops_octets)} en {detail}"
        evenement(
            "backups",
            f"{self._ops_title} : {'échec' if echec else 'terminée'}",
            "probleme" if echec else "reussite",
            detail,
        )

    def _offer_delete_failed(self, dest: str):
        if not is_within_backup_dir(dest, self._backup_dir()):
            return
        cmd = build_rm_cmd(dest)
        if confirm_action(
            self,
            "Fichier de sauvegarde raté",
            f"La sauvegarde « {posixpath.basename(dest)} » a échoué. "
            "Supprimer le fichier incomplet ?",
            cmd,
            danger=True,
        ):
            self._ssh.run_async(
                cmd, lambda r, nom=posixpath.basename(dest): self._apres_rm(r, nom)
            )

    def _apres_rm(self, result, nom: str):
        """Suite d'un `rm` : un refus (fichier de root, disque démonté…) se DIT,
        sinon le fichier réapparaît simplement dans la liste, sans explication."""
        if result.exit_code != 0:
            show_error(
                self, "Suppression refusée",
                f"« {nom} » n'a pas pu être supprimé.\n\n"
                + ((result.stderr or "").strip() or f"Code de retour {result.exit_code}."),
            )
        self.refresh()

    # ---------------------------------------------- progression / chien de garde
    def _start_size_poll(self, dest: str):
        self._poll_dest = dest
        self._poll_last_size = 0
        self._poll_last_growth = time.monotonic()
        self._stall_seconds = max(1, int(self._config.get("backup_stall_seconds")))
        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll_tick)
        self._releve_en_vol = False
        self._poll_tick()               # un premier point tout de suite
        self._poll_timer.start(2000)    # puis toutes les 2 s

    def _poll_tick(self):
        if not self._poll_dest or self._releve_en_vol:
            return   # serveur lent : on attend la réponse au lieu d'empiler
        self._releve_en_vol = True
        # Une sonde n'est pas un verdict : le fichier final peut légitimement ne
        # pas encore exister (écriture dans un `.part`, puis renommage atomique).
        self._ssh.run_async(build_poll_size_cmd(self._poll_dest), self._on_poll_size,
                            auto=True)

    def _on_poll_size(self, result):
        self._releve_en_vol = False
        # Relevé arrivé après l'arrêt du sondage (op terminée/interrompue) : ignoré.
        if self._poll_dest is None:
            return
        # Fichier pas encore créé (tout premier tick) : on ignore silencieusement
        # (pas de fausse alerte, et l'horloge de progression ne démarre pas encore).
        if result.exit_code != 0:
            return
        n = _first_int(result.stdout)
        if n is None:
            return
        self._console.append_line(f"… {human_size(n)}")
        self._poll_last_size, self._poll_last_growth, bloque = maj_progression(
            self._poll_last_size, self._poll_last_growth, n, time.monotonic(),
            self._stall_seconds,
        )
        if bloque and self._current_stream is not None:
            minutes = max(1, int(self._stall_seconds // 60))
            self._abort_stream(
                f"— aucune progression depuis {minutes} min : sauvegarde interrompue —"
            )

    def _stop_size_poll(self):
        if self._poll_timer is not None:
            self._poll_timer.stop()
            self._poll_timer = None
        self._poll_dest = None

    def _abort_stream(self, message: str):
        """Interrompt PROPREMENT l'op longue en cours (Stop manuel ou blocage).

        Ferme le flux → tue la commande distante. `finished(-1)` déclenche alors
        le reste du pipeline : l'op est marquée en échec, les étapes `always`
        (sortie de maintenance) s'exécutent, le fichier partiel est proposé à la
        suppression, l'interface se déverrouille.
        """
        stream = self._current_stream
        if stream is None:
            return
        self._ops_failed = True
        self._stop_size_poll()
        self._console.append_line(message)
        stream.stop()   # → finished(-1) → _on_stream_finished

    def _request_cancel(self):
        """Bouton Stop : tue l'op longue en cours si possible, sinon stoppe la suite."""
        if not self._busy:
            return
        self._file_sauvegardes = []     # « Stop » vaut aussi pour les suivantes
        if self._current_stream is not None:
            self._abort_stream("— arrêt demandé : sauvegarde en cours interrompue —")
        else:
            # Op rapide (ou dump avec mot de passe via run_async) : pas interruptible,
            # mais on empêche la suite de démarrer.
            self._ops_failed = True
            self._console.append_line(
                "— arrêt demandé : la séquence s'arrêtera après l'étape en cours —"
            )

    # ------------------------------------------------- téléchargement SFTP
    def _download_selected(self):
        if self._download_running:
            return

        entries = self._checked_entries()
        if not entries:
            entry = self._selected_entry()
            entries = [entry] if entry is not None else []
        if not entries or not self._require_connected():
            return

        if len(entries) == 1:
            local, _ = QFileDialog.getSaveFileName(
                self, "Enregistrer la sauvegarde", entries[0].filename
            )
            if not local:
                return
            jobs = [(entries[0], local)]
        else:
            local_dir = QFileDialog.getExistingDirectory(
                self,
                f"Choisir le dossier pour {len(entries)} sauvegardes",
            )
            if not local_dir:
                return
            jobs = multi_download_targets(entries, local_dir)
            try:
                for _entry, local in jobs:
                    os.makedirs(os.path.dirname(os.path.abspath(local)), exist_ok=True)
            except OSError as exc:
                show_error(
                    self,
                    "Dossier inaccessible",
                    f"Impossible de préparer les dossiers de téléchargement : {exc}",
                )
                return

        self._download_jobs = jobs
        self._download_index = 0
        self._download_failures = []
        self._download_canceled = False
        self._download_running = True

        progress = QProgressDialog(
            "Préparation du téléchargement…",
            "Annuler",
            0,
            len(jobs) * 100,
            self,
        )
        progress.setWindowTitle("Téléchargement")
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.setValue(0)
        progress.canceled.connect(self._cancel_download)
        self._download_progress = progress
        self._update_file_actions()
        self._download_next()

    def geste_en_cours(self) -> str:
        """Libellé du geste qu'une fermeture couperait, "" s'il n'y en a pas.

        Lu par la fenêtre principale avant de fermer ou de changer de serveur
        (relecture bêta lot 4, M1)."""
        if self._current_stream is not None:
            return "une sauvegarde manuelle"
        return ""

    def _download_next(self):
        """Démarre le fichier suivant seulement après la fin du précédent."""
        if self._download_canceled or self._download_index >= len(self._download_jobs):
            self._finish_downloads()
            return

        index = self._download_index
        entry, local = self._download_jobs[index]
        total_files = len(self._download_jobs)
        progress = self._download_progress
        if progress is not None:
            progress.setLabelText(
                f"Téléchargement {index + 1}/{total_files} : {entry.filename}"
            )
            progress.setValue(index * 100)

        def on_progress(done, total):
            if total <= 0 or self._download_progress is None:
                return
            file_percent = min(100, int(done * 100 / total))
            self._download_progress.setValue(index * 100 + file_percent)

        def on_done(ok, message):
            self._download_handle = None
            if self._download_canceled:
                self._finish_downloads()
                return
            if ok:
                self._services.journal.ok(f"Sauvegarde téléchargée : {local}")
            else:
                self._download_failures.append(
                    (entry.filename, message or "Erreur inconnue.")
                )
            self._download_index += 1
            QTimer.singleShot(0, self._download_next)

        try:
            self._download_handle = self._ssh.sftp_get(
                entry.path, local, on_progress, on_done
            )
        except Exception as exc:  # noqa: BLE001 - la suite du lot doit continuer
            on_done(False, str(exc))

    def _cancel_download(self):
        """Annule le transfert actif et empêche le reste du lot de démarrer."""
        if not self._download_running:
            return
        self._download_canceled = True
        if self._download_handle is not None:
            self._download_handle.cancel()
        else:
            self._finish_downloads()

    def _finish_downloads(self):
        """Referme la progression et résume les échecs éventuels du lot."""
        if not self._download_running:
            return

        progress = self._download_progress
        failures = list(self._download_failures)
        canceled = self._download_canceled
        completed = self._download_index
        total = len(self._download_jobs)

        # Passer d'abord à l'état inactif : selon la plateforme, fermer un
        # QProgressDialog peut émettre `canceled`. Le slot devient alors neutre.
        self._download_running = False
        if progress is not None:
            progress.close()
            progress.deleteLater()
        self._download_jobs = []
        self._download_index = 0
        self._download_failures = []
        self._download_canceled = False
        self._download_progress = None
        self._download_handle = None
        self._update_file_actions()

        if canceled:
            self._services.journal.info(
                f"Téléchargement annulé après {completed}/{total} fichier(s)."
            )
        elif failures:
            details = "\n".join(f"• {name} : {message}" for name, message in failures)
            show_error(
                self,
                "Téléchargement échoué"
                if total == 1
                else "Téléchargement partiellement échoué",
                f"{total - len(failures)}/{total} fichier(s) téléchargé(s).\n\n{details}",
            )

    # ------------------------------------------------- suppression
    def _delete_selected(self):
        entry = self._selected_entry()
        if entry is None or not self._require_connected():
            return
        backup_dir = self._backup_dir()
        if not is_within_backup_dir(entry.path, backup_dir):
            show_error(
                self,
                "Suppression refusée",
                f"Le chemin « {entry.path} » n'est pas sous le dossier des sauvegardes.",
            )
            return
        cmd = build_rm_cmd(entry.path)
        if not confirm_action(
            self,
            "Supprimer la sauvegarde",
            f"Supprimer définitivement « {entry.filename} » ?",
            cmd,
            danger=True,
        ):
            return
        self._ssh.run_async(cmd, lambda r, nom=entry.filename: self._apres_rm(r, nom))

    # ------------------------------------------------- état commun
    def _occuper(self, occupe: bool):
        """Bloque les gestes de la page, sans opération dans SA console."""
        self._busy = occupe
        self._set_controls_enabled(not occupe)

    def _begin_op(self):
        self._busy = True
        self._console.set_running(True)
        self._set_controls_enabled(False)

    def _end_op(self):
        self._busy = False
        self._console.set_running(False)
        self._set_controls_enabled(True)

    def _set_controls_enabled(self, enabled: bool):
        for btn in (
            self._list_bases_btn,
            self._dump_sel_btn,
            self._dumpall_btn,
            self._reload_btn,
            self._manage_accounts_btn,
            self._source_add_btn,
        ):
            btn.setEnabled(enabled)
        self._dump_autre_btn.setEnabled(enabled)
        self._pg_source_combo.setEnabled(enabled)
        self._autre_source_combo.setEnabled(enabled)
        self._proteger_btn.setEnabled(enabled)
        self._liste.activer(enabled)
        self._update_file_actions()
        self._update_source_actions()

    def _require_connected(self) -> bool:
        if self._ssh.is_connected():
            return True
        show_error(
            self,
            "Non connecté",
            "Connectez-vous au serveur (menu Fichier → Se connecter) avant de sauvegarder.",
        )
        return False


# ============================================================================
#                     GESTIONNAIRE DE COMPTES POSTGRES (dialogues)
# ============================================================================
class _PgPasswordPrompt(QDialog):
    """Saisie à la volée d'un mot de passe Postgres, avec option de mémorisation.

    La case « Mémoriser » n'est proposée que si le coffre est déverrouillé (seul
    endroit où l'on peut chiffrer le secret). Décochée = mot de passe utilisé
    pour cette session uniquement, jamais écrit sur le disque.
    """

    def __init__(self, parent, role: str, coffre_ouvert: bool):
        super().__init__(parent)
        self.setWindowTitle("Mot de passe Postgres")
        adapter_dialogue_ecran(self, 400, 220, largeur_min=300, hauteur_min=180)
        v = QVBoxLayout(self)
        v.addWidget(QLabel(f"Mot de passe du rôle « {role} » :"))
        self._pwd = QLineEdit()
        self._pwd.setEchoMode(QLineEdit.Password)
        v.addWidget(self._pwd)

        self._remember = QCheckBox("Mémoriser ce mot de passe (chiffré dans le coffre)")
        if coffre_ouvert:
            v.addWidget(self._remember)
        else:
            note = QLabel("Coffre verrouillé : le mot de passe ne sera pas mémorisé.")
            note.setWordWrap(True)
            note.setStyleSheet(f"color:{COLORS['text_secondary']};")
            v.addWidget(note)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        franciser_boutons(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        v.addWidget(buttons)
        self._pwd.setFocus()

    def password(self) -> str:
        return self._pwd.text()

    def remember(self) -> bool:
        return self._remember.isChecked()


class _PgAccountForm(QDialog):
    """Formulaire d'un compte : libellé, rôle, et mot de passe optionnel.

    Le mot de passe n'est PAS un attribut du compte : il est renvoyé à part
    (`nouveau_mdp`) pour être chiffré dans le coffre par le dialogue appelant.
    """

    def __init__(self, parent, compte=None, a_un_secret: bool = False):
        super().__init__(parent)
        self.setWindowTitle("Compte Postgres")
        adapter_dialogue_ecran(self, 460, 360, largeur_min=320, hauteur_min=260)
        form = QFormLayout(self)

        self._libelle = QLineEdit(compte.libelle if compte else "")
        form.addRow("Nom", self._libelle)

        self._user = QLineEdit(compte.user if compte else "")
        self._user.setPlaceholderText("rôle Postgres (ex. backup)")
        form.addRow("Utilisateur (rôle)", self._user)

        self._base = QLineEdit(compte.base_connexion if compte else "postgres")
        self._base.setPlaceholderText("postgres")
        self._base.setToolTip(
            "Base à laquelle se connecter pour lister les bases et pg_dumpall.\n"
            "Utile si le rôle n'a pas de base à son nom (ex. un rôle admin "
            "central). Le dump d'une base précise se connecte à cette base."
        )
        form.addRow("Base de connexion", self._base)

        self._need_pwd = QCheckBox("Ce rôle nécessite un mot de passe")
        self._need_pwd.setChecked(compte.requiert_mdp if compte else False)
        self._need_pwd.toggled.connect(self._sync_pwd_enabled)
        form.addRow("", self._need_pwd)

        self._pwd = QLineEdit()
        self._pwd.setEchoMode(QLineEdit.Password)
        self._pwd.setPlaceholderText(
            "(inchangé — laisser vide pour conserver)" if a_un_secret else "mot de passe"
        )
        form.addRow("Mot de passe", self._pwd)

        self._env = QLineEdit(compte.mdp_env if compte else "")
        self._env.setPlaceholderText("(optionnel) ex. POSTGRES_PASSWORD")
        self._env.setToolTip(
            "Nom d'une variable d'environnement DU CONTENEUR Postgres qui contient "
            "déjà le mot de passe (ex. POSTGRES_PASSWORD injectée par le compose "
            "depuis le .env). Renseignée, l'appli ne demande plus le mot de passe : "
            "il est résolu par le shell du conteneur à l'exécution, sans jamais "
            "transiter par l'appli — et le compte devient utilisable par la "
            "sauvegarde AUTOMATIQUE. Laisser vide pour le coffre / la saisie."
        )
        form.addRow("Mot de passe via variable", self._env)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        franciser_boutons(buttons)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self._sync_pwd_enabled(self._need_pwd.isChecked())

    def _sync_pwd_enabled(self, checked: bool):
        self._pwd.setEnabled(checked)
        self._env.setEnabled(checked)

    def _on_accept(self):
        if not self._libelle.text().strip():
            show_error(self, "Nom manquant", "Donne un libellé au compte.")
            return
        if not self._user.text().strip():
            show_error(self, "Rôle manquant", "Indique le nom d'utilisateur (rôle) Postgres.")
            return
        self.accept()

    def libelle(self) -> str:
        return self._libelle.text().strip()

    def user(self) -> str:
        return self._user.text().strip()

    def base_connexion(self) -> str:
        return self._base.text().strip() or "postgres"

    def requiert_mdp(self) -> bool:
        return self._need_pwd.isChecked()

    def mdp_env(self) -> str:
        """Variable d'environnement du conteneur ("" si non utilisée)."""
        if not self._need_pwd.isChecked():
            return ""
        return self._env.text().strip()

    def nouveau_mdp(self) -> str | None:
        """Mot de passe saisi (None si le champ est vide → conserver l'existant)."""
        if not self._need_pwd.isChecked():
            return None
        texte = self._pwd.text()
        return texte if texte else None


class _MemberPicker(QDialog):
    """Choix d'UN fichier dans le contenu d'une archive (extraction vers le PC)."""

    def __init__(self, parent, membres: list[str]):
        super().__init__(parent)
        self.setWindowTitle("Extraire un fichier")
        adapter_dialogue_ecran(self, 560, 420, largeur_min=340, hauteur_min=260)
        v = QVBoxLayout(self)
        v.addWidget(QLabel("Choisissez le fichier à extraire vers ce PC :"))
        self._list = QListWidget()
        self._list.addItems(membres)
        self._list.itemDoubleClicked.connect(lambda _i: self.accept())
        v.addWidget(self._list, 1)

        rappel = QLabel(
            "Rien n'est écrit sur le serveur : la remise en place d'un fichier "
            "reste un geste manuel (voir la procédure affichée ensuite)."
        )
        rappel.setWordWrap(True)
        rappel.setStyleSheet(f"color:{COLORS['text_secondary']};")
        v.addWidget(rappel)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        franciser_boutons(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        v.addWidget(buttons)

    @staticmethod
    def choisir(parent, membres: list[str]) -> str | None:
        dialog = _MemberPicker(parent, membres)
        if dialog.exec() != QDialog.Accepted:
            return None
        item = dialog._list.currentItem()
        return item.text() if item is not None else None


_CMD_PS_SOURCES = "docker ps -a --no-trunc --format '{{json .}}'"


class _MountPicker(QDialog):
    """Choix de montages à archiver parmi ceux d'UN conteneur (brique 44) :
    évite de les retaper à la main et d'en oublier.

    Coche les montages à inclure — Base ET Chemins du formulaire sont déduits
    automatiquement (`calculer_base_et_chemins`) : la Base n'est PLUS un
    préalable à régler à la main avant d'ouvrir ce dialogue (phase B initiale,
    confuse — Yannis n'a pas compris le message renvoyant au champ Base).
    Un aperçu en bas se met à jour à chaque coche/décoche.
    """

    def __init__(self, parent, mounts: list):
        super().__init__(parent)
        self.setWindowTitle("Choisir depuis les montages")
        adapter_dialogue_ecran(self, 520, 440, largeur_min=340, hauteur_min=260)
        v = QVBoxLayout(self)

        self._checks: list[tuple[QCheckBox, str]] = []
        if mounts:
            v.addWidget(QLabel("Montages du conteneur :"))
            for m in sorted(mounts, key=lambda m: m.destination):
                acces = "lecture seule" if m.read_only else "lecture/écriture"
                case = QCheckBox(f"{m.destination}  ({m.type}, {acces})")
                case.setChecked(not chemin_probablement_bruyant(m.destination))
                v.addWidget(case)
                self._checks.append((case, m.destination))
        else:
            v.addWidget(QLabel("Ce conteneur n'a aucun montage (volume ou bind)."))

        self._apercu = QLabel()
        self._apercu.setWordWrap(True)
        self._apercu.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:12px;")
        v.addWidget(self._apercu)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        franciser_boutons(buttons)
        self._btn_ok = buttons.button(QDialogButtonBox.Ok)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        v.addWidget(buttons)

        for case, _dest in self._checks:
            case.toggled.connect(self._maj_apercu)
        self._maj_apercu()

    def _maj_apercu(self, _checked=False):
        resultat = self._calculer()
        if resultat is None:
            self._apercu.setText("Cochez au moins un montage.")
            self._btn_ok.setEnabled(False)
            return
        base, chemins = resultat
        self._apercu.setText(f"Base retenue : {base}  —  Chemins : {' '.join(chemins)}")
        self._btn_ok.setEnabled(True)

    def _calculer(self) -> tuple[str, list[str]] | None:
        destinations = [dest for case, dest in self._checks if case.isChecked()]
        if not destinations:
            return None
        return calculer_base_et_chemins(destinations)

    @staticmethod
    def choisir(parent, mounts: list) -> tuple[str, list[str]] | None:
        dialog = _MountPicker(parent, mounts)
        if dialog.exec() != QDialog.Accepted:
            return None
        return dialog._calculer()


def _backup_remote_actif(config) -> bool:
    """La réplication globale (brique 59) est-elle active ? Défensif : un
    `config` de test sans la clé, ou `None`, répond simplement Faux."""
    if config is None:
        return False
    try:
        return bool(config.get("backup_remote_enabled"))
    except (KeyError, AttributeError):
        return False


def ebauche_source(app, images: dict[str, str]) -> backup_sources.SourceSauvegarde:
    """Formulaire pré-rempli d'une application inconnue : son conteneur principal
    pour les fichiers, et la base trouvée à côté (`images` : nom → image courte)."""
    source = backup_sources.SourceSauvegarde(
        id="", libelle=app.libelle,
        archive=backup_sources.ArchiveSpec(app.conteneurs[0], "", "/", mode="arret"),
    )
    for nom in app.conteneurs:
        image = images.get(nom, "")
        if image in ("postgres", "postgis", "pgvector", "timescaledb", "pgautoupgrade"):
            source.base = backup_sources.BaseSpec(nom, "")
        elif image in ("mariadb", "mysql"):
            source.base_maria = backup_sources.BaseMariaSpec(
                nom, "root", "MARIADB_ROOT_PASSWORD" if image == "mariadb"
                else "MYSQL_ROOT_PASSWORD")
        elif image == "mongo":
            source.base_mongo = backup_sources.BaseMongoSpec(nom)
        else:
            continue
        break
    if images.get(app.conteneurs[0], "") in ea._BASES:
        source.archive = None       # une base seule : son contenu, pas ses fichiers bruts
    return source


class _SourceForm(QDialog):
    """Formulaire d'une source de sauvegarde (brique 17).

    Libellé, maintenance nommée, bloc archive optionnel, bloc base Postgres
    optionnel (compte choisi parmi ceux de la brique 11), bloc « autre base »
    optionnel — MariaDB/MongoDB/Redis/InfluxDB derrière UN SEUL bloc (brique 56,
    remplace les blocs dupliqués des briques 48/54) : un combo Moteur choisit
    les champs à montrer, présélectionné en devinant depuis l'image Docker du
    conteneur choisi (`deviner_moteur_base`, simple suggestion, jamais imposée).
    L'identifiant n'est PAS saisi : il est dérivé du libellé à la création et
    ne change jamais ensuite (il porte le sous-dossier des sauvegardes).
    Case « Copier aussi sur le second serveur » (brique 60) : visible
    seulement si `config.get("backup_remote_enabled")` (brique 59) est actif.
    """

    def __init__(self, parent, comptes, source=None, config=None, ssh=None):
        super().__init__(parent)
        self.setWindowTitle("Application à sauvegarder")
        adapter_dialogue_ecran(self, 640, 720, largeur_min=360, hauteur_min=320)
        # Les rétentions ne se règlent plus ici (brique 36) : un seul lieu, la
        # page Sauvegardes → Planning. On mémorise les valeurs existantes pour les
        # restituer telles quelles (elles vivent toujours dans backup_sources.json).
        self._source = source
        # `ssh` : optionnel (brique 44) — sert UNIQUEMENT à peupler les combos
        # de conteneurs et le sélecteur de montages, en best-effort. Un
        # formulaire sans ssh (ou déconnecté) reste utilisable en texte libre.
        self._ssh = ssh
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        contenu = QWidget()
        scroll.setWidget(contenu)
        outer.addWidget(scroll, 1)
        v = QVBoxLayout(contenu)

        form = QFormLayout()
        self._libelle = QLineEdit(source.libelle if source else "")
        form.addRow("Nom", self._libelle)

        self._maint = SafeComboBox()
        self._maint.addItem("Aucune", "")
        self._maint.addItem("Nextcloud (occ maintenance:mode on/off)", "nextcloud_occ")
        idx = self._maint.findData(source.maintenance if source else "")
        self._maint.setCurrentIndex(idx if idx >= 0 else 0)
        self._maint.setToolTip(
            "Maintenance encadrant la sauvegarde — cas nommés uniquement, "
            "aucune commande libre (le script automatique tourne sans surveillance)."
        )
        form.addRow("Maintenance", self._maint)
        v.addLayout(form)

        # Composante « chemins hôte » (brique 30) : gérée automatiquement (source
        # « configuration »), préservée telle quelle par ce formulaire.
        self._archive_hote = source.archive_hote if source else None
        if self._archive_hote is not None:
            stacks_txt = (
                f" + config. des stacks ({self._archive_hote.stacks_dir})"
                if self._archive_hote.stacks_dir else ""
            )
            note = QLabel(
                f"Archive de chemins hôte : {len(self._archive_hote.chemins)} chemins"
                f"{stacks_txt}, {len(self._archive_hote.exclusions)} exclusions — "
                "conservée telle quelle (⚠ l'archive contient des secrets)."
            )
            note.setWordWrap(True)
            note.setStyleSheet(f"color:{COLORS['text_secondary']};")
            v.addWidget(note)

        # --- Composante archive (optionnelle) ---
        self._arc_check = QCheckBox("Sauvegarder les fichiers d'un conteneur")
        self._arc_check.toggled.connect(self._sync_enabled)
        v.addWidget(self._arc_check)
        arc_form = QFormLayout()
        # Combo éditable (brique 44) : autocomplétion sur les conteneurs
        # découverts par `docker ps`, mais reste un texte libre (peuplé en
        # best-effort — voir `_charger_conteneurs`).
        self._arc_conteneur = SafeComboBox()
        self._arc_conteneur.set_filterable(True)
        self._arc_conteneur.setEditText(
            source.archive.conteneur if source and source.archive else ""
        )
        self._arc_conteneur.lineEdit().setPlaceholderText("ex. nextcloud")
        arc_form.addRow("Conteneur", self._arc_conteneur)
        self._arc_base = QLineEdit(
            source.archive.base if source and source.archive else backup_sources.BASE_TAR_DEFAUT
        )
        self._arc_base.setToolTip(
            "Dossier `tar -C` DANS le conteneur : les chemins ci-dessous lui "
            "sont relatifs. /var/www/html convient à un conteneur de type "
            "Nextcloud. Le bouton « Choisir les dossiers… » remplit ce champ "
            "tout seul — inutile de le régler à la main avant de cliquer dessus."
        )
        arc_form.addRow("Dossier de départ", self._arc_base)
        arc_chemins_row = QHBoxLayout()
        self._arc_chemins = QLineEdit(
            source.archive.chemins if source and source.archive else "config data"
        )
        self._arc_chemins.setPlaceholderText("cliquez sur « Choisir les dossiers… »")
        self._arc_chemins.setToolTip(
            "Chemins à archiver dans le conteneur, séparés par des espaces, "
            "relatifs au dossier de départ ci-dessus."
        )
        arc_chemins_row.addWidget(self._arc_chemins, 1)
        self._arc_chemins_btn = QPushButton("Choisir les dossiers…")
        self._arc_chemins_btn.setToolTip(
            "Lit les montages du conteneur ci-dessus (docker inspect) et propose "
            "de cocher ceux à archiver. Remplit les deux champs tout seul, à "
            "partir de ce qui est coché — rien à régler avant de cliquer."
        )
        self._arc_chemins_btn.clicked.connect(self._choisir_chemins)
        arc_chemins_row.addWidget(self._arc_chemins_btn)
        arc_form.addRow("Dossiers à copier", arc_chemins_row)
        self._arc_a_froid = QCheckBox("Arrêter le conteneur pendant l'archive (copie à froid)")
        self._arc_a_froid.setChecked(bool(source and source.archive
                                          and source.archive.mode == "arret"))
        self._arc_a_froid.setToolTip(
            "Le conteneur est arrêté, archivé par un conteneur jetable "
            f"({IMAGE_TAR_XATTRS}, tar GNU avec les attributs étendus), puis "
            "relancé. Indispensable pour OpenCloud ; utile à toute application "
            "dont les bases internes ne supportent pas une copie à chaud."
        )
        arc_form.addRow("", self._arc_a_froid)
        v.addLayout(arc_form)

        # --- Composante base (optionnelle) ---
        self._base_check = QCheckBox("Sauvegarder une base PostgreSQL")
        self._base_check.toggled.connect(self._sync_enabled)
        v.addWidget(self._base_check)
        base_form = QFormLayout()
        self._base_conteneur = SafeComboBox()
        self._base_conteneur.set_filterable(True)
        self._base_conteneur.setEditText(
            source.base.conteneur if source and source.base else ""
        )
        self._base_conteneur.lineEdit().setPlaceholderText("ex. postgres-metier")
        base_form.addRow("Conteneur Postgres", self._base_conteneur)
        self._base_compte = SafeComboBox()
        self._base_compte.addItem("(défaut du conteneur)", "")
        for compte in comptes:
            self._base_compte.addItem(compte.libelle or compte.id, compte.id)
        idx = self._base_compte.findData(source.base.compte if source and source.base else "")
        self._base_compte.setCurrentIndex(idx if idx >= 0 else 0)
        base_form.addRow("Compte", self._base_compte)
        v.addLayout(base_form)

        # --- Composante « autre base » (optionnelle, brique 56) ---
        # MariaDB/MongoDB/Redis/InfluxDB derrière UN SEUL bloc : le combo
        # Moteur choisit les champs à montrer (Compte absent pour Redis/
        # InfluxDB, champ Extra absent pour MariaDB/InfluxDB — voir
        # `MOTEURS_AUTRE_BASE`). `_images_par_conteneur` (rempli par
        # `_on_conteneurs_charges`) permet de PRÉSÉLECTIONNER le moteur en
        # devinant depuis l'image du conteneur choisi : une suggestion,
        # jamais une autorité — l'utilisateur garde toujours la main.
        self._images_par_conteneur: dict[str, str] = {}
        moteur_defaut, spec_existante = composante_autre_base(source) if source else (None, None)
        self._autre_moteur_initial = moteur_defaut
        self._autre_spec_existante = spec_existante

        self._autre_check = QCheckBox("Sauvegarder une autre base (MariaDB, MongoDB, Redis, InfluxDB)")
        self._autre_check.toggled.connect(self._sync_enabled)
        v.addWidget(self._autre_check)

        self._autre_form = QFormLayout()
        self._autre_moteur = SafeComboBox()
        for m in MOTEURS_AUTRE_BASE:
            self._autre_moteur.addItem(m.libelle, m.cle)
        idx = self._autre_moteur.findData(moteur_defaut or MOTEURS_AUTRE_BASE[0].cle)
        self._autre_moteur.setCurrentIndex(idx if idx >= 0 else 0)
        self._autre_form.addRow("Moteur", self._autre_moteur)

        self._autre_conteneur = SafeComboBox()
        self._autre_conteneur.set_filterable(True)
        self._autre_form.addRow("Conteneur", self._autre_conteneur)

        self._autre_compte = QLineEdit()
        self._autre_form.addRow("Compte", self._autre_compte)

        self._autre_env = QLineEdit()
        self._autre_env.setToolTip(
            "Nom de la variable d'environnement DU CONTENEUR qui contient le "
            "secret (mot de passe ou jeton, injecté par le compose depuis le "
            ".env) — jamais saisi ni stocké ici."
        )
        self._autre_form.addRow("Variable", self._autre_env)

        self._autre_extra = QLineEdit()
        self._autre_form.addRow("Extra", self._autre_extra)
        v.addLayout(self._autre_form)

        # Change de moteur → réapplique les champs (valeurs existantes SI on
        # revient sur le moteur d'origine de la source éditée, défauts sinon).
        self._autre_moteur.currentIndexChanged.connect(lambda _i: self._appliquer_moteur())
        # Conteneur reconnu (peuplé par `docker ps`) → suggestion de moteur.
        self._autre_conteneur.currentTextChanged.connect(self._suggerer_moteur)
        self._appliquer_moteur()

        # --- Réplication vers le second serveur (brique 60) ---
        # Visible seulement si le réglage global (brique 59) est actif : sinon
        # la case n'aurait aucun effet — le réglage global reste le seul
        # interrupteur général, ceci n'est qu'un filtre en dessous.
        self._copie_distante = QCheckBox("Copier aussi sur le second serveur")
        self._copie_distante.setChecked(bool(source and source.copie_distante))
        self._copie_distante.setVisible(_backup_remote_actif(config))
        v.addWidget(self._copie_distante)

        rotation_note = QLabel(
            "Le nombre de versions gardées se règle dans l'onglet « Planning »."
        )
        rotation_note.setWordWrap(True)
        rotation_note.setStyleSheet(f"color:{COLORS['text_secondary']};")
        v.addWidget(rotation_note)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        franciser_boutons(buttons)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        v.addWidget(buttons)

        self._arc_check.setChecked(bool(source and source.archive))
        self._base_check.setChecked(bool(source and source.base))
        self._autre_check.setChecked(moteur_defaut is not None)
        self._sync_enabled()
        self._charger_conteneurs()

    def _appliquer_moteur(self):
        """(Ré)applique les champs du moteur choisi dans le combo « Moteur ».

        Valeurs de la source éditée restituées SI le moteur choisi est encore
        celui d'origine (`_autre_moteur_initial`) ; défauts du moteur sinon —
        changer de moteur réinitialise donc les champs, comme changer de type
        dans n'importe quel formulaire à choix exclusif.
        """
        cle = str(self._autre_moteur.currentData() or MOTEURS_AUTRE_BASE[0].cle)
        m = _MOTEUR_PAR_CLE[cle]
        spec = self._autre_spec_existante if cle == self._autre_moteur_initial else None

        self._autre_conteneur.setEditText(spec.conteneur if spec else "")
        self._autre_conteneur.lineEdit().setPlaceholderText(m.placeholder_conteneur)

        self._autre_form.labelForField(self._autre_compte).setText(m.champ_compte or "Compte")
        self._autre_compte.setText(getattr(spec, "user", "") if spec else m.compte_defaut)
        self._autre_form.setRowVisible(self._autre_compte, bool(m.champ_compte))

        self._autre_form.labelForField(self._autre_env).setText(m.libelle_env)
        if spec is not None:
            env = getattr(spec, "mdp_env", None)
            if env is None:
                env = getattr(spec, "token_env", "")
        else:
            env = m.env_defaut
        self._autre_env.setText(env)

        self._autre_form.labelForField(self._autre_extra).setText(m.champ_extra or "Extra")
        if spec is not None:
            extra = getattr(spec, "auth_db", None)
            if extra is None:
                extra = getattr(spec, "chemin_rdb", "")
        else:
            extra = m.extra_defaut
        self._autre_extra.setText(extra)
        self._autre_form.setRowVisible(self._autre_extra, bool(m.champ_extra))

    def _suggerer_moteur(self, texte: str):
        """Présélection douce du moteur depuis l'image du conteneur choisi.

        SUGGESTION SEULEMENT : n'agit que si le conteneur est reconnu (peuplé
        par `docker ps`) et qu'une image correspondante est devinée —
        l'utilisateur reste toujours libre de corriger ensuite (voir
        `deviner_moteur_base`).
        """
        image = self._images_par_conteneur.get(texte.strip(), "")
        cle = deviner_moteur_base(image)
        if cle is None:
            return
        idx = self._autre_moteur.findData(cle)
        if idx >= 0:
            self._autre_moteur.setCurrentIndex(idx)

    def _sync_enabled(self, _checked=False):
        arc = self._arc_check.isChecked()
        for w in (self._arc_conteneur, self._arc_base, self._arc_chemins,
                  self._arc_chemins_btn, self._arc_a_froid):
            w.setEnabled(arc)
        base = self._base_check.isChecked()
        for w in (self._base_conteneur, self._base_compte):
            w.setEnabled(base)
        autre = self._autre_check.isChecked()
        for w in (self._autre_moteur, self._autre_conteneur, self._autre_compte,
                  self._autre_env, self._autre_extra):
            w.setEnabled(autre)

    def _charger_conteneurs(self):
        """Peuple les combos de conteneurs via `docker ps` — best-effort (brique 44).

        Silencieux si pas de ssh ou pas connecté : les combos restent alors du
        texte libre, comme avant cette brique.
        """
        if self._ssh is None or not self._ssh.is_connected():
            return
        self._ssh.run_async(_CMD_PS_SOURCES, self._on_conteneurs_charges)

    def _on_conteneurs_charges(self, result):
        if result.exit_code != 0:
            return
        containers = [c for c in parse_docker_ps(result.stdout) if c.name]
        # Nom → image : sert à `_suggerer_moteur` (brique 56), best-effort.
        self._images_par_conteneur = {c.name: c.image for c in containers}
        noms = sorted(self._images_par_conteneur)
        for combo in (self._arc_conteneur, self._base_conteneur, self._autre_conteneur):
            texte_actuel = combo.currentText()
            combo.clear()
            combo.addItems(noms)
            combo.setEditText(texte_actuel)

    def _choisir_chemins(self):
        conteneur = self._arc_conteneur.currentText().strip()
        if not conteneur:
            show_error(self, "Conteneur manquant",
                       "Indiquez d'abord le conteneur dont lire les dossiers.")
            return
        if self._ssh is None or not self._ssh.is_connected():
            show_error(self, "Non connecté",
                       "La lecture des montages demande une connexion au serveur.")
            return
        self._arc_chemins_btn.setEnabled(False)
        self._ssh.run_async(
            build_inspect_mounts_cmd(conteneur),
            lambda result: self._on_mounts_charges(result, conteneur),
        )

    def _on_mounts_charges(self, result, conteneur: str):
        self._arc_chemins_btn.setEnabled(self._arc_check.isChecked())
        if result.exit_code != 0:
            show_error(self, "Lecture impossible",
                       "Impossible d'inspecter ce conteneur (existe-t-il encore ?).")
            return
        mounts = [m for m in parse_docker_mounts(result.stdout) if m.container == conteneur]
        resultat = _MountPicker.choisir(self, mounts)
        if resultat is not None:
            base, chemins = resultat
            self._arc_base.setText(base)
            self._arc_chemins.setText(" ".join(shlex.quote(c) for c in chemins) or "config data")

    def _on_accept(self):
        if not self._libelle.text().strip():
            show_error(self, "Nom manquant", "Donnez un nom à cette application.")
            return
        if (not self._arc_check.isChecked() and not self._base_check.isChecked()
                and not self._autre_check.isChecked() and self._archive_hote is None):
            show_error(self, "Rien à sauvegarder",
                       "Cochez au moins une chose à sauvegarder : fichiers ou base.")
            return
        if self._arc_check.isChecked() and not self._arc_conteneur.currentText().strip():
            show_error(self, "Conteneur manquant",
                       "Indiquez le conteneur dont sauvegarder les fichiers.")
            return
        if self._arc_check.isChecked() and not self._arc_base.text().strip().startswith("/"):
            show_error(self, "Dossier de départ invalide",
                       "Le dossier de départ dans le conteneur doit être un chemin absolu "
                       "(ex. /var/www/html).")
            return
        if self._arc_check.isChecked() and not self._arc_chemins.text().strip():
            show_error(self, "Dossiers manquants",
                       "Dites quels dossiers copier : « Choisir les dossiers… » lit ceux "
                       "de l'application.")
            return
        if self._base_check.isChecked() and not self._base_conteneur.currentText().strip():
            show_error(self, "Conteneur manquant",
                       "Indiquez le conteneur PostgreSQL à sauvegarder.")
            return
        if self._autre_check.isChecked() and not self._autre_conteneur.currentText().strip():
            show_error(self, "Conteneur manquant",
                       "Indiquez le conteneur à sauvegarder.")
            return
        self.accept()

    def source(self) -> backup_sources.SourceSauvegarde:
        """La source saisie (id vide : posé par l'appelant, jamais modifié ensuite)."""
        archive = None
        if self._arc_check.isChecked():
            archive = backup_sources.ArchiveSpec(
                conteneur=self._arc_conteneur.currentText().strip(),
                chemins=self._arc_chemins.text().strip() or "config data",
                base=self._arc_base.text().strip() or backup_sources.BASE_TAR_DEFAUT,
                mode="arret" if self._arc_a_froid.isChecked() else "exec",
            )
        base = None
        if self._base_check.isChecked():
            base = backup_sources.BaseSpec(
                conteneur=self._base_conteneur.currentText().strip(),
                compte=str(self._base_compte.currentData() or ""),
            )
        base_maria = base_mongo = base_redis = base_influx = None
        if self._autre_check.isChecked():
            cle = str(self._autre_moteur.currentData() or "")
            m = _MOTEUR_PAR_CLE[cle]
            conteneur = self._autre_conteneur.currentText().strip()
            compte = self._autre_compte.text().strip() or m.compte_defaut
            env = self._autre_env.text().strip() or m.env_defaut
            extra = self._autre_extra.text().strip() or m.extra_defaut
            if cle == "maria":
                base_maria = backup_sources.BaseMariaSpec(
                    conteneur=conteneur, user=compte, mdp_env=env,
                )
            elif cle == "mongo":
                base_mongo = backup_sources.BaseMongoSpec(
                    conteneur=conteneur, user=compte, mdp_env=env, auth_db=extra,
                )
            elif cle == "redis":
                # `env_defaut` de Redis est vide : `env` vaut déjà le texte
                # saisi tel quel (vide = pas d'authentification, cas par
                # défaut de l'image officielle).
                base_redis = backup_sources.BaseRedisSpec(
                    conteneur=conteneur, mdp_env=env, chemin_rdb=extra,
                )
            elif cle == "influx":
                base_influx = backup_sources.BaseInfluxSpec(
                    conteneur=conteneur, token_env=env,
                )
        # Rétentions restituées telles quelles (réglées sur la page Sauvegardes
        # auto, brique 36) : valeurs existantes en édition, défauts en création.
        src = self._source
        return backup_sources.SourceSauvegarde(
            id="",
            libelle=self._libelle.text().strip(),
            retention_archive=(
                src.retention_archive if src else backup_sources.RETENTION_ARCHIVE_DEFAUT
            ),
            retention_base=(
                src.retention_base if src else backup_sources.RETENTION_BASE_DEFAUT
            ),
            maintenance=str(self._maint.currentData() or ""),
            copie_distante=self._copie_distante.isChecked(),
            archive=archive,
            archive_hote=self._archive_hote,
            base=base,
            base_maria=base_maria,
            base_mongo=base_mongo,
            base_redis=base_redis,
            base_influx=base_influx,
        )


def copier_comptes(comptes) -> list:
    """Copie de travail des comptes Postgres pour le dialogue d'édition.

    `replace` recopie TOUS les champs : la copie à la main d'autrefois oubliait
    `mdp_env`, et le premier enregistrement du dialogue l'effaçait alors de
    tous les comptes — la sauvegarde automatique refusait ensuite ces comptes.
    """
    return [replace(c) for c in comptes]


class _PgAccountsDialog(QDialog):
    """Liste des comptes Postgres : ajouter, modifier, supprimer.

    Les rôles sont persistés dans `pg_accounts.json` ; les mots de passe sont
    chiffrés dans le coffre (clé `pg_password:<id>`) quand il est déverrouillé.
    """

    def __init__(self, parent, comptes, vault, config):
        super().__init__(parent)
        self.setWindowTitle("Comptes Postgres")
        adapter_dialogue_ecran(self, 520, 480, largeur_min=340, hauteur_min=280)
        self._vault = vault
        self._config = config
        self._path = pg_accounts.pg_accounts_json_path(config)
        self._comptes = copier_comptes(comptes)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Comptes utilisés pour les sauvegardes Postgres :"))

        self._list = QListWidget()
        layout.addWidget(self._list, 1)

        hint = QLabel(
            "Coffre déverrouillé : les mots de passe sont chiffrés dans le coffre."
            if self._vault_ready()
            else "Coffre verrouillé : les mots de passe ne peuvent pas être mémorisés "
            "ici (ils seront demandés au moment de la sauvegarde)."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(hint)

        row = QHBoxLayout()
        add_btn = QPushButton("Ajouter")
        apply_button_style_to_widget(add_btn, "success")
        add_btn.clicked.connect(self._ajouter)
        row.addWidget(add_btn)
        edit_btn = QPushButton("Modifier")
        apply_button_style_to_widget(edit_btn, "secondary")
        edit_btn.clicked.connect(self._modifier)
        row.addWidget(edit_btn)
        del_btn = QPushButton("Supprimer")
        apply_button_style_to_widget(del_btn, "danger")
        del_btn.clicked.connect(self._supprimer)
        row.addWidget(del_btn)
        row.addStretch(1)
        layout.addLayout(row)

        close_box = QDialogButtonBox(QDialogButtonBox.Close)
        close_box.rejected.connect(self.reject)
        close_box.accepted.connect(self.accept)
        layout.addWidget(close_box)

        self._refresh_list()

    # -------------------------------------------------------- coffre
    def _vault_ready(self) -> bool:
        return self._vault is not None and self._vault.is_unlocked()

    def _has_secret(self, account_id: str) -> bool:
        return self._vault_ready() and bool(
            self._vault.get_secret(pg_accounts.vault_key(account_id))
        )

    def _store_password(self, account_id: str, pwd: str):
        if pwd and self._vault_ready():
            try:
                self._vault.set_secret(pg_accounts.vault_key(account_id), pwd)
            except Exception:  # noqa: BLE001 — mémorisation non bloquante
                pass

    def _clear_password(self, account_id: str):
        if self._vault_ready():
            try:
                self._vault.set_secret(pg_accounts.vault_key(account_id), "")
            except Exception:  # noqa: BLE001
                pass

    # -------------------------------------------------------- liste
    def _refresh_list(self):
        self._list.clear()
        for compte in self._comptes:
            marque = ""
            if compte.requiert_mdp:
                marque = f" 🔑 ${compte.mdp_env}" if compte.mdp_env else " 🔑"
            self._list.addItem(f"{compte.libelle}  —  {compte.user}{marque}")

    def _selection(self):
        row = self._list.currentRow()
        if 0 <= row < len(self._comptes):
            return row, self._comptes[row]
        return None, None

    def _persist(self) -> bool:
        erreurs = pg_accounts.valider(self._comptes)
        if erreurs:
            show_error(self, "Comptes invalides", "\n".join(erreurs))
            return False
        pg_accounts.enregistrer(self._path, self._comptes)
        return True

    # -------------------------------------------------------- actions
    def _ajouter(self):
        form = _PgAccountForm(self)
        if form.exec() != QDialog.Accepted:
            return
        ids = [c.id for c in self._comptes]
        account_id = pg_accounts.slug_depuis(form.libelle(), ids)
        compte = pg_accounts.PgAccount(
            id=account_id, libelle=form.libelle(), user=form.user(),
            requiert_mdp=form.requiert_mdp(), base_connexion=form.base_connexion(),
            mdp_env=form.mdp_env(),
        )
        self._comptes.append(compte)
        if not self._persist():
            self._comptes.pop()
            return
        self._store_password(account_id, form.nouveau_mdp() or "")
        self._refresh_list()

    def _modifier(self):
        _row, compte = self._selection()
        if compte is None:
            return
        form = _PgAccountForm(self, compte, a_un_secret=self._has_secret(compte.id))
        if form.exec() != QDialog.Accepted:
            return
        compte.libelle = form.libelle()
        compte.user = form.user()
        compte.requiert_mdp = form.requiert_mdp()
        compte.base_connexion = form.base_connexion()
        compte.mdp_env = form.mdp_env()
        if not self._persist():
            return
        if not compte.requiert_mdp:
            self._clear_password(compte.id)      # plus de mot de passe → on nettoie le coffre
        else:
            self._store_password(compte.id, form.nouveau_mdp() or "")
        self._refresh_list()

    def _supprimer(self):
        row, compte = self._selection()
        if compte is None:
            return
        if not confirm_action(
            self, "Supprimer le compte",
            f"Supprimer le compte « {compte.libelle} » "
            "(et son mot de passe mémorisé) ?",
            f"pg_accounts.json — {compte.id}", danger=True,
        ):
            return
        self._clear_password(compte.id)
        self._comptes.pop(row)
        self._persist()
        self._refresh_list()

    def minimumSizeHint(self) -> QSize:
        from PySide6.QtCore import QSize
        return QSize(280, 240)


def get_page():
    """Descripteur de page pour la fenêtre principale (registre par importlib)."""
    from ui.main_window import PageDef

    return PageDef("backups", "Sauvegardes", 40, BackupsPage)
