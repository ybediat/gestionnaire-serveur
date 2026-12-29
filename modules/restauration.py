"""modules/restauration.py — page « Restauration » (brique 20).

Une sauvegarde qu'on ne peut pas restaurer ne sert à rien. Deux modes, très
différents en risque, sur une seule page :

  * **Test de restauration** : restaurer une sauvegarde dans une stack Docker
    TEMPORAIRE ET ISOLÉE (aucun port publié, volumes propres au projet) pour
    prouver qu'elle est complète et exploitable — sans jamais toucher à la
    production. Usage régulier, rassurant.
  * **Restauration réelle** : écraser la production avec une sauvegarde, après
    un incident. Lourdement gardée : intégrité préalable, SAUVEGARDE DE
    SÉCURITÉ obligatoire, double confirmation, saisie manuelle de RESTAURER.

Règles de sûreté (voir CLAUDE.md, règle « Restauration (brique 20) ») :
JAMAIS automatique (aucun cron, aucune routine — uniquement un clic explicite
ici) ; `docker compose down -v` émis UNIQUEMENT sur le projet de test, préfixe
dédié vérifié par la garde `est_projet_test` (le point le plus dangereux du
module : un mauvais nom de projet détruirait des volumes de production) ;
`rm -r` reste interdit (le test n'extrait jamais d'archive sur disque) ;
maintenance Nextcloud remise sur OFF dans tous les cas ; et l'appli termine
TOUJOURS une restauration réelle par la checklist « va vérifier toi-même » —
elle ne peut pas juger à la place de l'humain.

Fonctions pures (sans Qt) testées par `tests/test_restauration.py`.
Le module expose `get_page()` : la fenêtre principale le découvre par importlib.
"""
from __future__ import annotations

import os
import posixpath
import re
import shlex
import tarfile
import threading
import uuid
from collections import namedtuple
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressDialog,
    QMenu,
    QPushButton,
    QScrollArea,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
    QAbstractItemView,
)

from common_styles import (
    COLORS,
    apply_button_style_to_widget,
    apply_title_style_to_label,
    get_table_style,
)
from core import (
    backup_config,
    backup_distant,
    backup_manifest,
    backup_sources,
    paquet_app,
    pg_accounts,
    postgres_admin,
)
from core import coffre_rapatriement
from core import restauration_suivi
from core.recharge_bases import (
    tuyau_fiable,
    _exec_maria_stdin,
    _exec_pg_stdin,
    _pg_user,
    build_restore_dumpall_reel_cmd,
    build_restore_maria_reel_cmd,
)
from core.backup_storage import destination_sauvegarde
from custom_widgets import SafeComboBox
from ui.avancement import BarreAvancement
from ui.helpers import (
    FlowLayout,
    StreamConsole,
    amorcer_sudo,
    confirm_action,
    preparer_sudo,
    show_error,
)
from ui.recharge_differee import RechargeDiffereeMixin
from modules import restauration_coffre
from modules.backups import (
    BackupEntry,
    build_autre_base_dump_cmd,
    build_find_cmd,
    build_mariadb_dump_stream_cmd,
    build_nextcloud_tar_cmd,
    build_pg_dumpall_stream_cmd,
    build_tar_volumes_flux_cmd,
    build_tar_volumes_prefixe,
    format_date,
    format_timestamp,
    group_entries_by_category,
    human_size,
    id_source_depuis_nom,
    parse_find_listing,
    type_sauvegarde,
)

# Noms de conteneurs réels sur CE serveur (brique 53) — l'import d'un paquet
# (74) en a besoin : la machine d'arrivée nomme rarement ses conteneurs comme
# celle d'origine. Défensif comme les autres greffons de cette page.
try:
    from couverture_sauvegarde import CMD_DOCKER_PS, noms_conteneurs_actifs, resoudre
except ImportError:  # pragma: no cover - dépend de la présence de la brique 53
    CMD_DOCKER_PS = ""
    noms_conteneurs_actifs = None
    resoudre = None

# Maintenance et routine post-restauration Nextcloud — brique 03.
try:
    from modules.nextcloud import build_occ_cmd
except ImportError:  # pragma: no cover - dépend de la présence de la brique 03
    build_occ_cmd = None

# Destination effective (interne ou disque externe chiffré) — brique 10.
try:
    from modules.disque import (
        TransportPicker,
        build_findmnt_root_cmd,
        build_luksclose_cmd,
        build_luksopen_cmd,
        build_lsblk_cmd,
        build_mkdir_cmd,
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
        is_disk_encrypted,
        luks_source,
        mapper_path,
        parse_findmnt_source,
        parse_lsblk,
        system_disk_name,
    )
except ImportError:  # pragma: no cover - dépend de la présence de la brique 10
    pass

_Dest = namedtuple("_Dest", "dir kind avert check_cmd")

# Préfixe STRICT du projet compose de test : la garde de démontage ne laisse
# passer que lui. Ne jamais le raccourcir. Défini une seule fois, avec le test
# complet (`core/essai_restauration.py`), qui monte ses copies sous le même.
from core import essai_restauration  # noqa: E402
from core.essai_restauration import PREFIXE_PROJET_TEST  # noqa: E402

# Dossier de travail serveur (compose du bac à sable), sous le dossier de
# l'appli — même base que la brique 15.
DOSSIER_TRAVAIL_REL = ".local/share/gestionnaire-serveur/restauration"

# Service et conteneur de la stack de test (nommage compose v2). Un moteur
# par type de dump — MariaDB (brique 49) est le jumeau réduit du Postgres ;
# Mongo/Redis/Influx (brique 58) sont les jumeaux réduits de MariaDB.
_SERVICE_TEST_PG = "postgres"
_SERVICE_TEST_MARIA = "mariadb"
_SERVICE_TEST_MONGO = "mongo"
_SERVICE_TEST_REDIS = "redis"
_SERVICE_TEST_INFLUX = "influx"


# ============================================================================
#                          FONCTIONS PURES (testables)
# ============================================================================
def id_source_depuis_chemin(chemin: str, destination_dir: str) -> str:
    """Id de la source d'après le DOSSIER du fichier : `<destination>/<id>/<f>`.

    Un dump ne porte PAS l'id de sa source dans son nom, contrairement aux
    archives (`id_source_depuis_nom`) : `maria-all_<ts>.sql.gz` s'écrit pareil
    pour toutes les sources, seul son rangement dit laquelle. C'est pourtant
    la seule chose qui désigne le conteneur où la restaurer.

    "" quand le fichier est POSÉ directement dans la destination (rangement
    d'avant la brique 17) ou hors d'elle : l'appelant retombe alors sur le
    menu déroulant, faute de mieux.
    """
    # Resté dans un paquet du coffre : c'est le nom du paquet qui dit la source.
    paquet, _membre = backup_manifest.separer_membre(chemin)
    if paquet:
        nom = posixpath.basename(paquet).removesuffix(backup_manifest.SUFFIXE_PAQUET)
        return nom.rpartition("_")[0]
    base = posixpath.normpath(destination_dir or "/")
    dossier = posixpath.dirname(posixpath.normpath(chemin or ""))
    if not dossier.startswith(base + "/"):
        return ""
    rel = dossier[len(base) + 1:]
    return "" if "/" in rel else rel


def base_du_dump(nom: str) -> str:
    """Nom de la base d'un fichier `<base>_<ts>.dump` ("" si autre nommage)."""
    m = re.fullmatch(r"(.+)_\d{8}-\d{6}\.dump", nom)
    return m.group(1) if m else ""


def build_verif_integrite_cmd(chemin: str, type_: str) -> str:
    """Commande de contrôle d'intégrité selon le type.

    `.sql.gz` / `.tar.gz` / `.archive.gz` / `.rdb.gz` → `gzip -t` (décompresse
    tout : détecte un fichier tronqué, y compris les dumps `maria-all_*`,
    `mongo-all_*`, `redis-dump_*` et `influx-backup_*`) ; `.dump` (format
    custom Postgres) → `pg_restore --list` (lit l'index sans rien
    restaurer). Une archive est EN PLUS listée par `tar tzf`
    (voir `build_liste_archive_cmd`) : la liste prouve la lecture complète.
    """
    if backup_manifest.separer_membre(chemin)[0]:
        # L'archive a été contrôlée (`gzip -t`) avant le calcul de son empreinte.
        return backup_manifest.build_verifier_membre_cmd(chemin)
    q = shlex.quote(chemin)
    if type_ == "dump":
        return f"pg_restore --list {q} > /dev/null"
    return f"gzip -t {q}"


def build_liste_archive_cmd(chemin: str) -> str:
    if backup_manifest.separer_membre(chemin)[0]:
        return backup_manifest.build_donner_en_entree_cmd("tar tzf -", chemin)
    return f"tar tzf {shlex.quote(chemin)}"


def verifier_contenu_archive(listing: str, attendus: list[str]) -> tuple[bool, list[str]]:
    """Contrôle la présence des chemins `attendus` dans une liste `tar tzf`.

    Retourne (ok, manquants). `attendus` est décidé par l'appelant selon la
    source : la Nextcloud historique exige `config/config.php` et `data/`
    (fichier précis, pas seulement le dossier — comportement inchangé) ; une
    source générique attend simplement ses propres `archive.chemins`.
    """
    lignes = {l.strip() for l in (listing or "").splitlines()}
    manquants = []
    for chemin in attendus:
        c = chemin.rstrip("/")
        if c in lignes or f"{c}/" in lignes or any(l.startswith(f"{c}/") for l in lignes):
            continue
        manquants.append(chemin)
    return (not manquants, manquants)


def build_lire_version_nextcloud_cmd(chemin: str, membre: str = "config/config.php") -> str:
    """Lit `config.php` de l'archive SANS extraction sur disque (`-O`)."""
    if backup_manifest.separer_membre(chemin)[0]:
        return backup_manifest.build_donner_en_entree_cmd(
            f"tar xzOf - {shlex.quote(membre)}", chemin)
    return f"tar xzOf {shlex.quote(chemin)} {shlex.quote(membre)}"


def contenu_nextcloud_attendu(archive) -> tuple[list[str], str]:
    """(chemins clés, place de `config.php` dans l'archive) d'une sauvegarde
    Nextcloud. Historique (base `/var/www/html`) : `config/config.php` et
    `data/`. Paquet du coffre (base `/`) : les chemins sont complets
    (`var/www/html/…`) et dépendent des dossiers envoyés ; "" si aucun d'eux
    ne contient `config.php` (seul `data` est envoyé, par exemple)."""
    if archive.base != "/":
        return ["config/config.php", "data/"], "config/config.php"
    chemins = [c.strip("/") for c in shlex.split(archive.chemins or "")]
    for c in chemins:
        if c.endswith("/config"):
            membre = f"{c}/config.php"
        elif posixpath.basename(c) in ("html", "nextcloud"):
            membre = f"{c}/config/config.php"
        else:
            continue
        return [membre, *chemins], membre
    return chemins, ""


def parser_version_nextcloud(texte: str) -> str:
    """Version Nextcloud d'un `config.php` (« 29.0.1.1 » → "", si absente)."""
    m = re.search(r"['\"]version['\"]\s*=>\s*['\"]([\d.]+)['\"]", texte or "")
    return m.group(1) if m else ""


def meme_version_majeure(v1: str, v2: str) -> bool:
    """Vrai si les deux versions partagent la même majeure (inconnues → vrai)."""
    if not v1 or not v2:
        return True
    return v1.split(".")[0] == v2.split(".")[0]


def nom_projet_test(ts: str) -> str:
    return f"{PREFIXE_PROJET_TEST}{ts}"


def est_projet_test(nom: str) -> bool:
    """GARDE DE DÉMONTAGE : vrai seulement pour un projet de test à nous.

    `docker compose down -v` détruit les volumes du projet : cette garde est ce
    qui empêche, à jamais, de l'émettre sur autre chose que le bac à sable.
    """
    if not nom or not nom.startswith(PREFIXE_PROJET_TEST):
        return False
    suffixe = nom[len(PREFIXE_PROJET_TEST):]
    return bool(re.fullmatch(r"[0-9-]+", suffixe))


def generer_compose_test(image: str) -> str:
    """Compose du Postgres jetable : AUCUN port publié, trust, volume du projet.

    `POSTGRES_HOST_AUTH_METHOD=trust` : aucun secret nulle part — acceptable
    uniquement parce que le conteneur est isolé (pas de port, réseau du projet).
    Le volume nommé est préfixé par le projet : rien de commun avec la prod.
    """
    return (
        "# Stack TEMPORAIRE du test de restauration — Gestionnaire Serveur.\n"
        "# Aucun port publié ; démontée (down -v) après le verdict.\n"
        "services:\n"
        f"  {_SERVICE_TEST_PG}:\n"
        f"    image: {image}\n"
        "    environment:\n"
        "      POSTGRES_HOST_AUTH_METHOD: trust\n"
        "    volumes:\n"
        "      - donnees:/var/lib/postgresql/data\n"
        "volumes:\n"
        "  donnees: {}\n"
    )


def generer_compose_test_maria(image: str) -> str:
    """Compose du MariaDB jetable (brique 49) : jumeau réduit de la Postgres.

    `MARIADB_ALLOW_EMPTY_ROOT_PASSWORD` est l'équivalent MariaDB du `trust`
    Postgres — aucun secret nulle part, acceptable uniquement parce que le
    conteneur est isolé (pas de port, réseau du projet).
    """
    return (
        "# Stack TEMPORAIRE du test de restauration — Gestionnaire Serveur.\n"
        "# Aucun port publié ; démontée (down -v) après le verdict.\n"
        "services:\n"
        f"  {_SERVICE_TEST_MARIA}:\n"
        f"    image: {image}\n"
        "    environment:\n"
        "      MARIADB_ALLOW_EMPTY_ROOT_PASSWORD: '1'\n"
        "    volumes:\n"
        "      - donnees:/var/lib/mysql\n"
        "volumes:\n"
        "  donnees: {}\n"
    )


def generer_compose_test_mongo(image: str) -> str:
    """Compose du MongoDB jetable (brique 58) : jumeau réduit de la MariaDB.

    Aucune variable d'authentification : l'image officielle démarre SANS
    contrôle d'accès quand aucun `MONGO_INITDB_ROOT_*` n'est fourni — même
    principe que `trust`/`MARIADB_ALLOW_EMPTY_ROOT_PASSWORD`, acceptable
    uniquement parce que le conteneur est isolé (pas de port, réseau du
    projet).
    """
    return (
        "# Stack TEMPORAIRE du test de restauration — Gestionnaire Serveur.\n"
        "# Aucun port publié ; démontée (down -v) après le verdict.\n"
        "services:\n"
        f"  {_SERVICE_TEST_MONGO}:\n"
        f"    image: {image}\n"
        "    volumes:\n"
        "      - donnees:/data/db\n"
        "volumes:\n"
        "  donnees: {}\n"
    )


def generer_compose_test_redis(image: str) -> str:
    """Compose du Redis jetable (brique 58) : aucun `--requirepass`, aucun port
    publié — jumeau réduit des autres bacs à sable."""
    return (
        "# Stack TEMPORAIRE du test de restauration — Gestionnaire Serveur.\n"
        "# Aucun port publié ; démontée (down -v) après le verdict.\n"
        "services:\n"
        f"  {_SERVICE_TEST_REDIS}:\n"
        f"    image: {image}\n"
        "    volumes:\n"
        "      - donnees:/data\n"
        "volumes:\n"
        "  donnees: {}\n"
    )


def generer_compose_test_influx(image: str) -> str:
    """Compose de l'InfluxDB jetable (brique 58) : AUCUNE initialisation
    (pas de `DOCKER_INFLUXDB_INIT_MODE`) — une instance vierge, sans compte ni
    jeton, ce qui permet à `influx restore` d'y rejouer la sauvegarde SANS
    jeton (voir `build_influx_load_cmd`) ; la restauration RÉELLE, elle, vise
    une instance de production déjà provisionnée et a besoin du jeton de PROD
    (`build_restore_influx_reel_cmd`). Aucun port publié — jumeau des autres
    bacs à sable.
    """
    return (
        "# Stack TEMPORAIRE du test de restauration — Gestionnaire Serveur.\n"
        "# Aucun port publié ; démontée (down -v) après le verdict.\n"
        "services:\n"
        f"  {_SERVICE_TEST_INFLUX}:\n"
        f"    image: {image}\n"
        "    volumes:\n"
        "      - donnees:/var/lib/influxdb2\n"
        "volumes:\n"
        "  donnees: {}\n"
    )


def conteneur_test(projet: str, service: str = _SERVICE_TEST_PG) -> str:
    """Nom du conteneur de la stack de test (nommage compose v2)."""
    return f"{projet}-{service}-1"


def build_up_cmd(projet: str, compose_path: str) -> str:
    return (
        f"docker compose -p {shlex.quote(projet)} "
        f"-f {shlex.quote(compose_path)} up -d"
    )


def build_pg_isready_cmd(conteneur: str) -> str:
    return f"docker exec {shlex.quote(conteneur)} pg_isready -U postgres"


def build_mariadb_isready_cmd(conteneur: str) -> str:
    return f"docker exec {shlex.quote(conteneur)} mariadb-admin ping -uroot --silent"


def build_mongo_isready_cmd(conteneur: str) -> str:
    """Jumeau réduit de `build_mariadb_isready_cmd` pour MongoDB — même
    commande que la vérification du parcours « Bases de données »."""
    return (f"docker exec {shlex.quote(conteneur)} mongosh --quiet --eval "
            "\"db.adminCommand('ping').ok\"")


def build_redis_isready_cmd(conteneur: str) -> str:
    return f"docker exec {shlex.quote(conteneur)} redis-cli ping"


def build_influx_isready_cmd(conteneur: str) -> str:
    return f"docker exec {shlex.quote(conteneur)} influx ping"


def build_psql_load_cmd(fichier: str, conteneur: str) -> str:
    """Charge un dump global (`all_*.sql.gz`) dans le Postgres de TEST.

    Le code du pipeline est celui de psql (dernier maillon) : un échec de
    chargement est bien vu. `gunzip -c` a déjà été validé par `gzip -t`.
    """
    return (
        f"{backup_manifest.build_gunzip_cmd(fichier)} | "
        f"docker exec -i {shlex.quote(conteneur)} psql -U postgres -q"
    )


def build_mariadb_load_cmd(fichier: str, conteneur: str) -> str:
    """Charge un dump global (`maria-all_*.sql.gz`) dans le MariaDB de TEST.

    `--all-databases` recrée déjà bases ET tables : pas de création préalable,
    à la différence du dump ciblé Postgres (`createdb` + `pg_restore`).
    """
    return (
        f"{backup_manifest.build_gunzip_cmd(fichier)} | "
        f"docker exec -i {shlex.quote(conteneur)} mariadb -uroot"
    )


def build_mongo_load_cmd(fichier: str, conteneur: str) -> str:
    """Charge un `mongo-all_*.archive.gz` dans le MongoDB de TEST.

    Symétrique du dump (`mongodump --archive --gzip`) : `mongorestore` avec
    les mêmes options décompresse et recrée les bases directement depuis le
    fichier, donné en REDIRECTION (pas de pipe, comme `pg_restore`) — le bac
    à sable n'a pas de compte, donc aucune authentification ici.
    """
    return (f"docker exec -i {shlex.quote(conteneur)} mongorestore --archive "
            f"--gzip < {shlex.quote(fichier)}")


def build_mongo_bases_cmd(conteneur: str) -> str:
    """Nombre de bases restaurées — seul contrôle simple et sûr après un
    `mongorestore` (compter les collections exigerait un script plus fragile
    pour un gain d'information limité)."""
    return (f"docker exec {shlex.quote(conteneur)} mongosh --quiet --eval "
            "\"db.adminCommand('listDatabases').databases.length\"")


def build_redis_load_cmd(fichier: str, conteneur: str,
                         chemin_rdb: str = "/data/dump.rdb") -> str:
    """Écrase le RDB du conteneur (TEST ou PROD) avec le contenu de la
    sauvegarde — PAS de commande de restauration Redis (brique 55/58, voir
    CLAUDE.md) : on remplace directement le fichier que le serveur relira à
    son PROCHAIN DÉMARRAGE. `build_redis_restart_cmd` doit toujours suivre
    cette commande dans la séquence pour que le contenu prenne effet.
    """
    inner = f"cat > {shlex.quote(chemin_rdb)}"
    return (f"gunzip -c {shlex.quote(fichier)} | docker exec -i "
            f"{shlex.quote(conteneur)} sh -c {shlex.quote(inner)}")


def build_redis_restart_cmd(conteneur: str) -> str:
    """Redis ne relit son RDB qu'AU DÉMARRAGE : redémarre le conteneur après
    avoir écrasé le fichier (`build_redis_load_cmd`)."""
    return f"docker restart {shlex.quote(conteneur)}"


def build_redis_dbsize_cmd(conteneur: str, password_env: str = "") -> str:
    """Nombre de clés chargées après restauration — seul contrôle simple
    disponible sans connaître le schéma des données."""
    if password_env:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", password_env):
            raise ValueError(
                f"nom de variable d'environnement invalide : {password_env!r}"
            )
        inner = f'redis-cli -a "${password_env}" --no-auth-warning DBSIZE'
        return f"docker exec {shlex.quote(conteneur)} sh -lc {shlex.quote(inner)}"
    return f"docker exec {shlex.quote(conteneur)} redis-cli DBSIZE"


def build_influx_load_cmd(fichier: str, conteneur: str) -> str:
    """Restaure un `influx-backup_*.tar.gz` dans l'InfluxDB de TEST.

    `influx backup`/`restore` (CLI v2) travaillent sur un DOSSIER, pas sur
    stdout : symétrique de `build_influx_backup_stream_cmd`
    (`modules/backups.py`), un dossier temporaire DANS le conteneur reçoit
    l'archive dépliée (`tar xzf -`, lue en REDIRECTION), puis `influx
    restore` la rejoue, puis nettoyage systématique. Bac à sable NON
    provisionné (voir `generer_compose_test_influx`) : pas de jeton.
    """
    parts = [
        'TMP=$(mktemp -d) || exit 1',
        'tar xzf - -C "$TMP"',
        "RC=$?",
        'if [ "$RC" -eq 0 ]; then influx restore "$TMP" >/dev/null 2>&1; RC=$?; fi',
        'rm -rf "$TMP"',
        "exit $RC",
    ]
    inner = "( " + "; ".join(parts) + " )"
    return (f"docker exec -i {shlex.quote(conteneur)} sh -lc {shlex.quote(inner)} "
            f"< {shlex.quote(fichier)}")


def build_createdb_cmd(conteneur: str, base: str) -> str:
    return f"docker exec {shlex.quote(conteneur)} createdb -U postgres {shlex.quote(base)}"


def build_pg_restore_cmd(fichier: str, conteneur: str, base: str) -> str:
    """Restaure un `.dump` (format custom) dans le Postgres de TEST.

    Le fichier arrive par REDIRECTION shell côté serveur (pas de pipe : le code
    retour est celui de pg_restore). `--no-owner` : les rôles de prod n'existent
    pas dans le bac à sable, on ne teste pas les propriétaires.
    """
    return (
        f"docker exec -i {shlex.quote(conteneur)} pg_restore -U postgres "
        f"--no-owner -d {shlex.quote(base)} < {shlex.quote(fichier)}"
    )


def build_teardown_cmd(projet: str) -> str:
    """`down -v` du projet de test — REFUSE tout projet hors préfixe dédié."""
    if not est_projet_test(projet):
        raise ValueError(
            f"démontage refusé : « {projet} » n'est pas un projet de test "
            f"(préfixe attendu : {PREFIXE_PROJET_TEST})"
        )
    return f"docker compose -p {shlex.quote(projet)} down -v"


# --------------------------------------------- restauration RÉELLE (commandes)
def build_restore_dump_reel_cmd(fichier: str, conteneur: str, base: str,
                                user: str = "", password_env: str = "") -> str:
    """`pg_restore --clean --if-exists` : supprime les objets existants avant de
    les recréer — sans lui, la restauration se superposerait aux données
    actuelles au lieu de les remplacer."""
    connexion = f"psql {_pg_user(user)} -d postgres -q -v ON_ERROR_STOP=1"
    expulser = (
        connexion + " -c \"SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
        f"WHERE pid <> pg_backend_pid() AND datname = {postgres_admin.quote_literal(base)};\""
    )
    inner = (f"pg_restore {_pg_user(user)} --exit-on-error --clean --if-exists "
             f"-d {shlex.quote(base)}")
    return (f"{_exec_pg_stdin(conteneur, expulser, password_env)} && "
            f"{_exec_pg_stdin(conteneur, inner, password_env)} < {shlex.quote(fichier)}")


def build_stop_conteneurs_cmd(conteneurs: list[str]) -> str:
    noms = [nom for nom in dict.fromkeys(conteneurs) if nom]
    return "docker stop " + " ".join(shlex.quote(nom) for nom in noms) if noms else ""


def build_lire_montages_cmd(conteneur: str) -> str:
    """Montages d'un conteneur, `destination|inscriptible` (lecture seule)."""
    fmt = '{{range .Mounts}}{{.Destination}}|{{.RW}}{{"\\n"}}{{end}}'
    return f"docker inspect -f {shlex.quote(fmt)} {shlex.quote(conteneur)}"


def chemins_dans_volumes(sortie: str, base: str, chemins: list[str]) -> bool:
    """Vrai si chaque dossier restauré (`base`/`chemin`) est dans un montage
    INSCRIPTIBLE du conteneur : condition pour le restaurer application
    arrêtée, par un conteneur jetable qui ne voit que les volumes (relecture
    bêta du 21/12/2026, M2). Dans le doute (sortie vide, chemin bizarre) :
    faux, et l'ancienne méthode (application en marche) reste."""
    montages = []
    for ligne in (sortie or "").replace("\r", "").splitlines():
        destination, _, rw = ligne.strip().partition("|")
        if destination.startswith("/") and rw.strip() == "true":
            montages.append(posixpath.normpath(destination))
    if not montages or not chemins:
        return False
    for chemin in chemins:
        if not chemin or ".." in chemin.split("/"):
            return False
        cible = posixpath.normpath(posixpath.join(base or "/", chemin))
        if not any(cible == m or cible.startswith(m.rstrip("/") + "/") for m in montages):
            return False
    return True


def build_start_conteneurs_cmd(conteneurs: list[str]) -> str:
    noms = [nom for nom in dict.fromkeys(conteneurs) if nom]
    return "docker start " + " ".join(shlex.quote(nom) for nom in noms) if noms else ""


def build_restore_archive_cmd(fichier: str, conteneur: str, base: str) -> str:
    """Restaure une archive `tar` dans `conteneur`, au dossier `base` (`source.archive.base`)."""
    return tuyau_fiable(
        backup_manifest.build_gunzip_cmd(fichier),
        f"docker exec -i {shlex.quote(conteneur)} tar xf - -C {shlex.quote(base)}",
    )


def build_restore_archive_a_froid_cmd(fichier: str, conteneur: str, base: str) -> str:
    """Jumelle de `build_restore_archive_cmd` pour une archive à froid (23/09/2026).

    Même conteneur jetable que la sauvegarde (`build_tar_volumes_prefixe`) :
    le tar GNU remet les attributs étendus que l'archive transporte — le tar
    BusyBox de l'application les jetterait à l'extraction comme il les
    jetait à la création. Le conteneur doit être ARRÊTÉ : c'est à l'appelant
    de l'encadrer (arrêt avant, redémarrage `toujours` après). Le code
    retour est celui du tar.
    """
    programme = f"{build_tar_volumes_prefixe(conteneur, entree=True)} -xzf - -C {shlex.quote(base)}"
    if backup_manifest.separer_membre(fichier)[0]:
        # Lu dans son paquet : un paquet illisible en route fait échouer (M5).
        return tuyau_fiable(backup_manifest.build_lire_membre_cmd(fichier), programme)
    return backup_manifest.build_donner_en_entree_cmd(programme, fichier)


def build_restore_archive_source_cmd(fichier: str, archive) -> str:
    """Commande de restauration d'une composante `ArchiveSpec`, selon son `mode`."""
    if archive.mode == "arret":
        return build_restore_archive_a_froid_cmd(fichier, archive.conteneur, archive.base)
    return build_restore_archive_cmd(fichier, archive.conteneur, archive.base)


def _exec_mongo_stdin(conteneur: str, inner: str) -> str:
    """`docker exec -i` (stdin OUVERT : le fichier à restaurer) autour de
    `mongorestore` — jumeau réduit de `_exec_pg_stdin`/`_exec_maria_stdin`.

    Contrairement à Postgres/MariaDB, `mongorestore` ne lit pas son mot de
    passe dans l'environnement DU SHELL : il ne le prend qu'en argument
    (`--password`). Le nom de variable est donc déjà inséré comme référence
    `"$VAR"` DANS `inner` par l'appelant (même raisonnement que
    `build_mongodump_stream_cmd`) — pas d'`export` à faire ici.
    """
    return f"docker exec -i {shlex.quote(conteneur)} sh -lc {shlex.quote(inner)}"


def build_restore_mongo_reel_cmd(fichier: str, conteneur: str, user: str = "",
                                 password_env: str = "", auth_db: str = "admin") -> str:
    """Restaure un `mongo-all_*.archive.gz` (brique 54) dans le MongoDB de PROD.

    `--drop` supprime chaque collection AVANT de la recréer : sans lui, la
    restauration se superposerait aux données actuelles au lieu de les
    remplacer (même raison que `--clean --if-exists` pour Postgres).
    """
    morceaux = ["mongorestore", "--archive", "--gzip", "--drop"]
    if user:
        morceaux += ["--username", shlex.quote(user)]
    if password_env:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", password_env):
            raise ValueError(
                f"nom de variable d'environnement invalide : {password_env!r}"
            )
        morceaux += ["--password", f'"${password_env}"']
    if auth_db:
        morceaux += ["--authenticationDatabase", shlex.quote(auth_db)]
    inner = " ".join(morceaux)
    return f"{_exec_mongo_stdin(conteneur, inner)} < {shlex.quote(fichier)}"


def build_restore_redis_reel_cmd(fichier: str, conteneur: str,
                                 chemin_rdb: str = "/data/dump.rdb") -> str:
    """Restaure un `redis-dump_*.rdb.gz` (brique 55) dans le Redis de PROD.

    PAS une restauration symétrique (Redis n'a aucun outil de restauration) :
    la commande de bac à sable ET celle-ci écrasent le même fichier de la
    même façon — `build_redis_restart_cmd` doit suivre dans les DEUX cas pour
    que le nouveau contenu prenne effet au redémarrage.
    """
    return build_redis_load_cmd(fichier, conteneur, chemin_rdb)


def build_restore_influx_reel_cmd(
    fichier: str, conteneur: str,
    token_env: str = "DOCKER_INFLUXDB_INIT_ADMIN_TOKEN",
) -> str:
    """Restaure un `influx-backup_*.tar.gz` (brique 55) dans l'InfluxDB de PROD.

    Symétrique de `build_influx_load_cmd` (bac à sable), avec le jeton de
    PROD en plus : contrairement au bac à sable (instance vierge, non
    provisionnée), l'instance de production exige une authentification.
    """
    if token_env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token_env):
        raise ValueError(f"nom de variable d'environnement invalide : {token_env!r}")
    parts = [
        'TMP=$(mktemp -d) || exit 1',
        'tar xzf - -C "$TMP"',
        "RC=$?",
        'if [ "$RC" -eq 0 ]; then influx restore "$TMP" --token '
        f'"${token_env}" >/dev/null 2>&1; RC=$?; fi',
        'rm -rf "$TMP"',
        "exit $RC",
    ]
    inner = "( " + "; ".join(parts) + " )"
    return (f"docker exec -i {shlex.quote(conteneur)} sh -lc {shlex.quote(inner)} "
            f"< {shlex.quote(fichier)}")


def nom_sauvegarde_securite(type_: str, ts: str) -> str:
    """Nom dédié : hors des motifs de rétention (`all_*`, `<id>_*`), donc jamais
    supprimé par le ménage automatique tant qu'on ne le fait pas soi-même.

    L'extension suit le format RÉEL de la sauvegarde de sécurité (brique 58) :
    contrairement à maria/postgres, qui produisent tous deux un SQL gzippé,
    mongo/redis/influx ont chacun leur propre format — un `.sql.gz` mentirait
    sur leur contenu.
    """
    if type_ == "archive":
        return f"securite_{ts}.tar.gz"
    if type_ == "mongo":
        return f"securite_{ts}.archive.gz"
    if type_ == "redis":
        return f"securite_{ts}.rdb.gz"
    if type_ == "influx":
        return f"securite_{ts}.tar.gz"
    return f"securite_{ts}.sql.gz"


# Types qui savent se lire DANS leur paquet (`<paquet>.gsbackup/<membre>`) :
# contrôle d'intégrité, test et restauration passent par
# `backup_manifest.build_lire_membre_cmd`. Les autres sont encore extraits.
TYPES_LISIBLES_SUR_PLACE = ("archive", "dumpall", "maria")


def lisible_sur_place(manifeste: dict, sources: list) -> bool:
    """Vrai si toutes les composantes restaurables d'un paquet local se lisent
    sur place (relecture bêta du 21/12/2026, G3)."""
    source = backup_sources.depuis_dict((manifeste or {}).get("source"))
    if source is None:
        return False
    connues = [s for s in sources if s.id != source.id] + [source]
    noms = backup_manifest.noms_restaurables(manifeste)
    return bool(noms) and all(
        type_sauvegarde(nom, connues) in TYPES_LISIBLES_SUR_PLACE for nom in noms)


def build_place_extraction_cmd(paquet: str, dossier: str) -> str:
    """Refuse d'extraire un paquet si le disque du dossier d'import n'a pas
    sa taille + 5 % de libre : la zone d'import est sur le disque système, le
    remplir ferait tomber bases et applications (G3)."""
    script = (
        f"mkdir -p {shlex.quote(dossier)} || exit 1; "
        f"N=$(stat -c %s -- {shlex.quote(paquet)}) || exit 1; "
        f"L=$(df -Pk -- {shlex.quote(dossier)} | awk 'NR==2 {{ print $4 }}'); "
        '[ -n "$L" ] && [ "$L" -gt $(( N / 1024 * 105 / 100 + 1 )) ] || { '
        "echo 'Place insuffisante sur le disque système pour ouvrir ce paquet : "
        "libérez de la place, ou restaurez depuis un autre serveur.' >&2; exit 1; }"
    )
    return f"sh -c {shlex.quote(script)}"


def chemin_sauvegarde_securite(destination_dir: str, source_id: str,
                               type_: str, ts: str, import_path: str = "") -> str:
    """Place le filet près d'un import PC, sinon dans le stockage principal."""
    dossier = (posixpath.dirname(import_path) if import_path
               else posixpath.join(destination_dir, source_id))
    return posixpath.join(dossier, nom_sauvegarde_securite(type_, ts))


def build_securite_cmd(commande: str, dest: str, flux: bool = False) -> str:
    """Enveloppe la sauvegarde de sécurité pour qu'elle soit VRAIMENT sûre (73).

    Le contrat de la brique 20 est « échec ici = arrêt complet, rien n'est
    restauré ». Trois trous le rendaient faux, tous constatés le 06/09/2026 :

      * **le dossier n'était pas créé.** Toute autre écriture de sauvegarde
        (page Sauvegardes, script de la brique 15) fait un `mkdir -p` du
        sous-dossier de la source ; cette page-ci redirigeait directement,
        donc échouait sur « Aucun fichier ou dossier de ce nom » dès que le
        dossier manquait ;
      * **le code retour était celui de `gzip`** pour les dumps qui passent
        par un `| gzip` (`pg_dumpall`, `mariadb-dump`) : mot de passe faux ou
        conteneur arrêté = fichier minuscule, étape VERTE, et la production
        écrasée derrière un filet vide. Le script automatique de la brique 15
        capture déjà ce code dans un fichier `.rc` : `flux=True` reprend
        exactement ce patron (`commande` est alors le FLUX, sans redirection) ;
      * **le fichier n'était jamais relu.** `gzip -t` le décompresse en
        entier, comme le contrôle d'intégrité imposé à la sauvegarde qu'on
        s'apprête à restaurer : le filet subit le même examen que le trapèze.

    Et si quelque chose cloche, le fichier douteux est **supprimé** : les
    `securite_*` échappent à la rétention (`nom_sauvegarde_securite`), un
    fichier tronqué resterait donc là pour toujours à se faire passer pour un
    retour en arrière possible. Le code retour de l'ensemble reste celui du
    premier maillon qui a cédé, pour que la séquence s'arrête.
    """
    q = shlex.quote(dest)
    dossier = shlex.quote(posixpath.dirname(dest) or ".")
    if flux:
        rc = shlex.quote(dest + ".rc")
        ecriture = (f"{{ {commande}; echo $? > {rc}; }} | gzip > {q} "
                    f'&& [ "$(cat {rc} 2>/dev/null)" = 0 ]')
        menage = f"rm -f {rc}; "
    else:
        ecriture = commande
        menage = ""
    return (f"mkdir -p {dossier} && {ecriture} && gzip -t {q}; "
            f"RC=$?; {menage}[ $RC -eq 0 ] || rm -f {q}; exit $RC")


# --------------------------------- restauration de la CONFIGURATION (brique 49)
def extraire_archive_locale(archive_locale: str, dossier_dest: str) -> list[str]:
    """Déplie une archive de configuration (`archive_hote`, brique 30) DÉJÀ
    téléchargée sur CE PC — jamais côté serveur.

    Décision retenue (discussion du 25/08/2026) : contrairement à une archive
    de conteneur (Postgres/MariaDB/Nextcloud, restaurée EN PLACE dans le
    conteneur cible), la configuration n'est JAMAIS réappliquée
    automatiquement DEPUIS CE CHEMIN — elle contient à la fois des fichiers
    système sensibles (`sshd_config`, `fstab`) et des secrets (`.env`), et sa
    structure de destination (quel `/opt/stacks/<app>/` existe sur le NOUVEAU
    serveur) n'est pas connue de l'appli. On télécharge, on déplie ICI pour
    relecture, et la procédure manuelle (`core.backup_config.
    PROCEDURE_RESTAURATION`) reste seule responsable de la remise en place.

    Exception scopée (brique 52) : le bouton « Reconstruire automatiquement »
    extrait lui aussi des membres de cette même archive, mais UNIQUEMENT ceux
    sous `stacks_dir` (jamais un chemin système), CÔTÉ SERVEUR (jamais
    téléchargés ici), et seulement après avoir vérifié que le serveur est
    vide. Cette fonction-ci reste le seul chemin de lecture manuelle.

    `filter="data"` (stdlib) : aucun membre ne peut sortir de `dossier_dest`
    ni écrire un lien/périphérique dangereux — défense en profondeur même si
    l'archive vient de nous. Retourne les fichiers extraits, triés.
    """
    with tarfile.open(archive_locale, "r:gz") as tar:
        tar.extractall(dossier_dest, filter="data")
        return sorted(m.name for m in tar.getmembers() if m.isfile())


GUIDE_REPRISE_CONFIG = (
    "— Après une perte de serveur —\n"
    "1. Réinstallez un serveur de base et Docker (assistant Installation).\n"
    "2. Recopiez sous /opt/stacks/<app>/ les compose.yaml et .env qui vous "
    "servent, un par un, en les relisant (chemins, images, ports).\n"
    "3. `docker compose up -d` stack par stack — pas toutes en même temps : "
    "vous repériez plus vite ce qui bloque.\n"
    "4. Revenez sur cette page restaurer les fichiers et bases de chaque "
    "application, source par source.\n"
    "5. Vérifiez chaque service comme le rappelle la checklist de fin de "
    "restauration.\n\n"
    "Vous pouvez aussi laisser l'appli faire les étapes 2 à 4 pour vous : bouton "
    "« Reconstruire automatiquement (serveur neuf) » en haut de cette page — "
    "elle ne le fait que sur un serveur VÉRIFIÉ vide, jamais sur un fichier "
    "système."
)


# ------------------------------------------------------------------- verdict
def verdict_test(resultats: dict) -> tuple[str, str]:
    """Agrège les contrôles du test en (niveau GUSH, texte lisible).

    `resultats` : {"integrite": bool, "restauration": bool | None,
    "bases": int, "tables": int, "taille": str, "erreurs": list[str],
    "detail": str}. `detail`, s'il est fourni, REMPLACE le décompte
    « base(s)/table(s) » du succès — pour un moteur qui n'a pas cette notion.
    """
    erreurs = list(resultats.get("erreurs") or [])
    if not resultats.get("integrite", False):
        return ("danger", "✖ Sauvegarde NON restaurable : le contrôle d'intégrité a "
                          "échoué (archive tronquée ou corrompue). "
                + (" — ".join(erreurs) if erreurs else ""))
    restauration = resultats.get("restauration")
    if restauration is False:
        return ("danger", "✖ Sauvegarde NON restaurable : la restauration dans le bac "
                          "à sable a échoué. " + (" — ".join(erreurs) if erreurs else ""))
    if erreurs:
        return ("warning", "⚠ Test terminé avec des réserves : " + " — ".join(erreurs))
    if restauration is None:
        return ("ok", "✔ Archive complète et lisible (intégrité + liste vérifiées). "
                      "Ce test ne monte pas l'application : il prouve que l'archive "
                      "est exploitable, pas la cohérence de son contenu.")
    detail = resultats.get("detail")
    if detail:
        # Moteurs sans notion de « base(s)/table(s) » (Mongo/Redis/Influx,
        # brique 58) : un libellé rédigé par l'appelant plutôt que le
        # décompte relationnel ci-dessous, qui ne leur correspond pas.
        return ("ok", f"✔ Sauvegarde restaurable : {detail}. Ce test prouve la "
                      "restaurabilité TECHNIQUE, pas la cohérence applicative de vos "
                      "données.")
    bases = int(resultats.get("bases") or 0)
    tables = int(resultats.get("tables") or 0)
    taille = str(resultats.get("taille") or "?")
    return ("ok", f"✔ Sauvegarde restaurable : {bases} base(s), {tables} table(s), "
                  f"{taille} restaurés dans le bac à sable. Ce test prouve la "
                  "restaurabilité TECHNIQUE, pas la cohérence applicative de vos "
                  "données.")


def checklist_verification(cible: str, date_sauvegarde: str, chemin_securite: str) -> list[str]:
    """Checklist « va vérifier TOI-MÊME » affichée après toute restauration réelle.

    Une restauration techniquement réussie ne prouve pas que le service
    refonctionne : l'appli ne peut pas juger à la place de l'humain.
    `cible` ∈ {"base", "fichiers", "les-deux"} — la liste s'adapte et rappelle
    ce qui N'A PAS été restauré.
    """
    lignes: list[str] = []
    if cible == "base":
        lignes.append("⚠ Seule la BASE a été restaurée — pas les fichiers : ne crois "
                      "pas le système entièrement rétabli.")
    elif cible == "fichiers":
        lignes.append("⚠ Seuls les FICHIERS ont été restaurés — pas la base : ne crois "
                      "pas le système entièrement rétabli.")
    if cible in ("base", "les-deux"):
        # Piège constaté le 06/09/2026 : restaurer un dump sur une stack
        # RÉINSTALLÉE remet les anciens comptes de la base (le dump est
        # toujours l'instance entière) face à un `.env` fraîchement régénéré.
        # L'application ne peut alors plus se connecter à sa propre base, et
        # le message qu'elle affiche ne dit pas pourquoi.
        lignes.append(
            "• Stack réinstallée depuis la sauvegarde ? Le dump a remis les "
            "ANCIENS comptes de la base, alors que le `.env` de la stack a été "
            "regénéré : symptôme « erreur de connexion à la base de données ». "
            "Remède : remettez l'ANCIEN `.env` (il est dans la sauvegarde "
            "« Configuration » — « Extraire pour relecture ») puis "
            "`docker compose up -d` la stack ; ou changez le mot de passe du "
            "compte applicatif DANS la base pour qu'il colle au nouveau `.env`."
        )
    lignes += [
        "• Ouvrez le service dans un NAVIGATEUR : la page se charge, la connexion "
        "fonctionne.",
        "• Vérifiez la présence de fichiers RÉCENTS et de quelques fichiers ANCIENS.",
        "• Vérifiez utilisateurs, partages et applications activées.",
        "• Lancez « occ status » (page Nextcloud) et relisez les logs des conteneurs "
        "(page Logs) à la recherche d'erreurs.",
        f"• Les données restaurées datent du {date_sauvegarde or '?'} : tout ce qui "
        "a été créé APRÈS cette date est perdu.",
        f"• NE SUPPRIME PAS la sauvegarde de sécurité tant que tout n'est pas "
        f"validé — c'est le seul retour en arrière possible : {chemin_securite}",
    ]
    return lignes


# ============================================================================
#     RECONSTRUCTION AUTOMATIQUE APRÈS UN SERVEUR NEUF (brique 52)
# ============================================================================
def lister_stacks_archive(listing: str, stacks_dir_rel: str) -> list[str]:
    """Noms des dossiers de stacks (premier niveau sous `stacks_dir_rel`)
    présents dans un listing `tar tzf` de l'archive « Configuration ».

    Ne regarde QUE sous `stacks_dir_rel/` : un chemin système de l'archive
    (`etc/…`) ne peut jamais apparaître dans le résultat — c'est cette
    frontière qui empêche cette brique de toucher un fichier système (voir le
    docstring du module, §Décision préalable).
    """
    prefixe = stacks_dir_rel.strip("/") + "/"
    noms: set[str] = set()
    for ligne in (listing or "").splitlines():
        ligne = ligne.strip()
        if not ligne.startswith(prefixe):
            continue
        reste = ligne[len(prefixe):]
        nom = reste.split("/", 1)[0]
        if nom:
            noms.add(nom)
    return sorted(noms)


def build_lister_dossiers_stacks_cmd(stacks_dir: str) -> str:
    """Dossiers de premier niveau déjà présents sous `stacks_dir` sur le
    serveur — sert la garde `verifier_serveur_vide` (rien ne doit s'y trouver
    déjà)."""
    return (
        f"find {shlex.quote(stacks_dir)} -mindepth 1 -maxdepth 1 -type d "
        "-printf '%f\\n' 2>/dev/null"
    )


def verifier_serveur_vide(docker_ps_out: str, dossiers_existants: list[str],
                          stacks_a_redeployer: list[str]) -> tuple[bool, list[str]]:
    """GARDE bloquante : vrai seulement si RIEN de ce qu'on va écrire n'existe déjà.

    Pendant de `est_projet_test` pour cette brique : une case cochée par
    l'utilisateur ne suffit jamais, ce contrôle est la seule chose qui
    autorise la suite. `docker_ps_out` est la sortie de `docker ps -a` (une
    ligne d'en-tête sur un serveur vide, RIEN d'autre) ; `dossiers_existants`
    vient de `build_lister_dossiers_stacks_cmd`.
    """
    raisons: list[str] = []
    lignes = [l for l in (docker_ps_out or "").splitlines() if l.strip()]
    conteneurs = lignes[1:] if len(lignes) > 1 else []
    if conteneurs:
        raisons.append(
            f"{len(conteneurs)} conteneur(s) déjà présent(s) sur le serveur "
            "(docker ps -a) — ce n'est pas un serveur neuf."
        )
    recoupement = sorted(set(dossiers_existants) & set(stacks_a_redeployer))
    if recoupement:
        raisons.append(
            "des dossiers de stack existent déjà : " + ", ".join(recoupement)
        )
    return (not raisons, raisons)


def build_extraire_stack_cmd(archive_path: str, stacks_dir_rel: str, nom_stack: str,
                             avec_sudo: bool = True) -> str:
    """Extrait CÔTÉ SERVEUR le dossier d'UNE stack depuis l'archive Configuration.

    Jamais téléchargée sur le PC (même règle que la brique 30 : « aucun
    secret ne transite par l'appli »). Un seul membre nommé — jamais
    l'archive entière — donc jamais un chemin système (`etc/…`), qui n'est de
    toute façon pas sous `stacks_dir` (voir le docstring du module).

    **`sudo` depuis la brique 74** (défaut corrigé le 06/09/2026) : cette
    commande écrit sous `/opt/stacks`, hors de Docker, et les parcours y
    écrivent en root (`commande_ecrire_fichier_sudo`) — un `.env` y est en
    0600 root. Sans `sudo`, l'extraction ne pouvait donc réussir QUE sur un
    compte root ; sur le compte non-root du cas nominal (règle « Le compte SSH
    n'est pas root » de CLAUDE.md), la reconstruction automatique échouait sur
    sa toute première stack. `avec_sudo=False` reste possible pour un appelant
    qui sait qu'il n'en a pas besoin.
    """
    chemin = posixpath.join(stacks_dir_rel.strip("/"), nom_stack)
    prefixe = "sudo " if avec_sudo else ""
    if backup_manifest.separer_membre(archive_path)[0]:
        # Configuration rangée dans son paquet `.gsbackup` (format des
        # sauvegardes depuis le 11/09/2026) : lue sur place, un seul `sudo`.
        script = (f"{backup_manifest.build_lire_membre_cmd(archive_path)} | "
                  f"tar xzf - -C / {shlex.quote(chemin)}")
        return f"{prefixe}sh -c {shlex.quote(script)}"
    return f"{prefixe}tar xzf {shlex.quote(archive_path)} -C / {shlex.quote(chemin)}"


def build_demarrer_stack_cmd(dossier: str, en_echec: list[str]) -> str:
    """`docker compose up -d` dans `dossier`, SAUF si un de ses conteneurs a
    des données à moitié restaurées (reconstruction, M4/M3) : la stack reste
    alors arrêtée, et le dit."""
    q = shlex.quote
    if not en_echec:
        return f"cd {q(dossier)} && docker compose up -d"
    noms = " ".join(q(c) for c in en_echec)
    script = (
        f"cd {q(dossier)} || exit 1\n"
        "L=$(docker compose ps -a --format '{{.Name}}') || exit 1\n"
        f"for c in {noms}; do\n"
        '    if printf \'%s\\n\' "$L" | grep -qx -- "$c"; then\n'
        '        echo "Stack laissée arrêtée : $c a des données à moitié restaurées."\n'
        "        exit 0\n"
        "    fi\n"
        "done\n"
        "docker compose up -d"
    )
    return f"sh -c {q(script)}"


def build_conteneur_running_cmd(conteneur: str) -> str:
    """Vrai si `conteneur` est démarré — sert l'attente bornée avant de
    restaurer dans un conteneur qui vient d'être (re)créé."""
    return (
        "[ \"$(docker inspect -f '{{.State.Running}}' "
        + shlex.quote(conteneur) + " 2>/dev/null)\" = true ]"
    )


def paquets_recents(entries: list) -> list:
    """Le `.gsbackup` COMPLET le plus récent de chaque dossier de source (hors
    versions rapatriées du coffre, jamais prises par la reconstruction).

    Un paquet partiel (`<id>_<ts>.partiel.gsbackup`, une base sauvegardée à
    la main avant une mise à jour…) n'est jamais retenu : pris pour « la
    dernière sauvegarde », il faisait restaurer la base seule et annoncer
    l'application « restaurée » (contre-relecture du lot 1, 22/12/2026)."""
    recents: dict = {}
    for entry in entries:
        if (not backup_manifest.est_paquet_complet(entry.filename, entry.category)
                or backup_manifest.separer_membre(entry.path)[0]
                or entry.category == coffre_rapatriement.DOSSIER_RAPATRIE):
            continue
        if entry.category not in recents or entry.mtime > recents[entry.category].mtime:
            recents[entry.category] = entry
    return [recents[c] for c in sorted(recents)]


_SECTION_PAQUET = "@@@PAQUET"


def build_lister_paquets_cmd(paquets: list) -> str:
    """Contenu de chaque paquet (lecture seule) ; un paquet illisible est
    signalé, jamais pris pour vide."""
    lignes = []
    for entry in paquets:
        q = shlex.quote(entry.path)
        lignes.append(f"echo {_SECTION_PAQUET} {q}; tar -tf {q} || echo {_SECTION_PAQUET}-ILLISIBLE")
    return f"sh -c {shlex.quote(chr(10).join(lignes) or 'true')}"


def lire_listings_paquets(sortie: str) -> dict:
    """{chemin du paquet: [membres]} ; un paquet illisible n'y figure pas."""
    listings: dict = {}
    courant = None
    for ligne in (sortie or "").replace("\r", "").splitlines():
        if ligne.startswith(_SECTION_PAQUET + "-ILLISIBLE"):
            if courant is not None:
                listings.pop(courant, None)
            courant = None
        elif ligne.startswith(_SECTION_PAQUET + " "):
            courant = ligne[len(_SECTION_PAQUET) + 1:]
            listings[courant] = []
        elif courant is not None and ligne.strip():
            nom = ligne.strip()
            if nom == posixpath.basename(nom):
                listings[courant].append(nom)
    return listings


def entrees_reconstruction(entries: list, listings: dict) -> list:
    """Ce que la reconstruction voit de chaque source (relecture bêta du
    21/12/2026, G2) : les sauvegardes sont rangées en `.gsbackup` depuis le
    11/09/2026, et leurs morceaux en vrac supprimés. Pour une source qui a un
    paquet lisible, SEULS les fichiers de son paquet le plus récent comptent
    (lus sur place, `<paquet>/<membre>`) : jamais les morceaux d'une nuit
    ratée, ni un jeu mêlant deux nuits. Sans paquet : les fichiers en vrac
    d'avant ce format, comme avant."""
    recents = {e.category: e for e in paquets_recents(entries) if e.path in listings}
    resultat = []
    for entry in entries:
        if entry.category in recents or entry.filename.endswith(backup_manifest.SUFFIXE_PAQUET):
            continue
        if backup_manifest.separer_membre(entry.path)[0]:
            continue      # fichiers d'un paquet ouvert à la main : repris ci-dessous
        resultat.append(entry)
    for categorie, paquet in recents.items():
        for membre in listings[paquet.path]:
            if membre.endswith((backup_manifest.SUFFIXE_MANIFESTE,
                                backup_manifest.SUFFIXE_EMPREINTES)):
                continue
            resultat.append(BackupEntry(categorie, membre,
                                        posixpath.join(paquet.path, membre), paquet.mtime, 0))
    return resultat


def sources_a_restaurer(sources: list, entries: list) -> list[dict]:
    """Pour chaque source déclarée (hors « configuration » elle-même), le plus
    récent fichier de CHAQUE composante (archive / base / base MariaDB /
    Mongo / Redis / Influx, brique 58) trouvé dans SON sous-dossier
    (`entry.category == source.id`) — jamais par nom de fichier seul (voir
    `type_sauvegarde`), pour ne dépendre d'aucun choix humain dans cette
    séquence automatique (un `all_*.sql.gz` ne dit pas à lui seul de quelle
    source il vient : c'est le sous-dossier qui le sait).

    Retourne `[{"source": SourceSauvegarde, "archive"?: entry, "base"?: entry,
    "base_maria"?: entry, "base_mongo"?: entry, "base_redis"?: entry,
    "base_influx"?: entry}]` — une source sans aucun fichier trouvé est
    absente du résultat (rien à restaurer, ni échec ni succès à rapporter).

    Une version du coffre (ouverte ou importée) n'y entre jamais : elle vise les
    mêmes conteneurs que la sauvegarde ordinaire, et passerait par-dessus.
    """
    plan: list[dict] = []
    for source in sources:
        if (source.id == backup_config.SOURCE_CONFIGURATION_ID
                or coffre_rapatriement.est_source_rapatriee(source)):
            continue
        fichiers = [e for e in entries if e.category == source.id]
        if not fichiers:
            continue
        item: dict = {"source": source}
        if source.archive is not None:
            candidats = [e for e in fichiers if type_sauvegarde(e.filename, sources) == "archive"]
            if candidats:
                item["archive"] = max(candidats, key=lambda e: e.mtime)
        if source.base is not None:
            candidats = [e for e in fichiers
                         if type_sauvegarde(e.filename, sources) in ("dumpall", "dump")]
            if candidats:
                item["base"] = max(candidats, key=lambda e: e.mtime)
        for champ, type_attendu in (
            ("base_maria", "maria"), ("base_mongo", "mongo"),
            ("base_redis", "redis"), ("base_influx", "influx"),
        ):
            if getattr(source, champ) is not None:
                candidats = [e for e in fichiers
                             if type_sauvegarde(e.filename, sources) == type_attendu]
                if candidats:
                    item[champ] = max(candidats, key=lambda e: e.mtime)
        if len(item) > 1:
            plan.append(item)
    return plan


def checklist_fin_reconstruction(resultats: list[dict]) -> list[str]:
    """Écran de fin de la reconstruction automatique : bandeau rassurant, un
    succès/échec par source (avec SA propre date — deux sources peuvent dater
    différemment), et le rappel de recréer l'automatisation des sauvegardes
    (perdue avec l'ancien serveur, comme le reste de son crontab).

    `resultats` : `[{"id", "libelle", "ok", "date_sauvegarde", "erreur"}]`.
    """
    reussites = [r for r in resultats if r.get("ok")]
    echecs = [r for r in resultats if not r.get("ok")]
    lignes: list[str] = []
    if not resultats:
        lignes.append("ℹ Les stacks ont été redéployées, mais aucune application "
                      "déclarée n'a été trouvée à restaurer.")
    elif reussites and not echecs:
        lignes.append("✔ Votre serveur retrouve les données de ses dernières sauvegardes.")
    elif reussites:
        lignes.append("⚠ Votre serveur retrouve une partie de ses données — le reste ci-dessous.")
    else:
        lignes.append("✖ Aucune application n'a pu être restaurée.")
    for r in reussites:
        date = r.get("date_sauvegarde") or "?"
        lignes.append(f"• {r.get('libelle') or r.get('id')} : restauré (sauvegarde du {date}).")
    for r in echecs:
        erreur = r.get("erreur") or "raison inconnue"
        lignes.append(f"✖ {r.get('libelle') or r.get('id')} : NON restauré — {erreur}")
    lignes.append(
        "• Recrée l'automatisation des sauvegardes (page Sauvegardes → "
        "Planning) — elle a disparu avec l'ancien serveur, "
        "comme le reste de sa configuration système."
    )
    lignes.append(
        "• Pour chaque application restaurée, vérifiez-la vous-même (navigateur, "
        "fichiers récents, utilisateurs, logs) avant de la considérer "
        "opérationnelle — une restauration sans erreur technique n'est pas "
        "une preuve que le service refonctionne."
    )
    return lignes


# ============================================================================
#                          ÉTAPES (runtime)
# ============================================================================
@dataclass
class _Etape:
    """Une étape narrée de la séquence : commande + pourquoi + traitement.

    `traiter(result, ctx)` renvoie un message d'erreur (str) pour échouer,
    None pour continuer. `longue` → `ssh.stream` (Stop réel, pas de plafond).
    `preparer(ctx)` peut fournir la commande au dernier moment (elle dépend
    d'étapes précédentes). `toujours` → jouée même après un échec (maintenance).

    `ecriture` : l'étape qui ÉCRIT les données (relecture bêta du 21/12/2026,
    G1/M3). Sa commande est déjà enveloppée par
    `restauration_suivi.envelopper_ecriture` (détachée, marquée) ; Stop ne
    l'interrompt pas. `apres_ecriture` : une étape `toujours` (redémarrage,
    sortie de maintenance) qui est SAUTÉE si l'écriture a échoué : une
    application ne repart jamais sur des données à moitié restaurées.
    """

    label: str
    cmd: str = ""
    pourquoi: str = ""
    traiter: object = None
    preparer: object = None          # ctx -> cmd, résolue au dernier moment
    preparer_input: object = None    # ctx -> stdin, résolu au dernier moment
    longue: bool = False
    toujours: bool = False
    ecriture: bool = False
    apres_ecriture: bool = False
    input_data: str | None = None
    timeout: int = 600
    # `longue` + `capturer` : les lignes du flux sont AUSSI gardées et
    # données à `traiter` (une attente longue reste interruptible par Stop).
    capturer: bool = False


# ============================================================================
#                                  PAGE
# ============================================================================
_PEDAGOGIE = (
    "— Pourquoi tester ses sauvegardes ? —\n"
    "Une sauvegarde jamais restaurée n'est pas une sauvegarde : archive tronquée, "
    "dump interrompu, version incompatible, fichier écrit sur un disque non monté "
    "— tout cela ne se voit QUE quand on essaie de restaurer.\n\n"
    "— Que prouve un test de restauration ? —\n"
    "Que l'archive est lisible en entier et se recharge dans un Postgres de la "
    "même version : la restaurabilité TECHNIQUE. Il ne prouve pas que les données "
    "qu'elle contient sont celles que vous croyez (cohérence applicative).\n\n"
    "— Et le test complet ? —\n"
    "Choisissez la sauvegarde complète d'une application (fichier .gsbackup), puis "
    "« Test complet ». L'appli monte une COPIE de l'application à part, sans port "
    "ouvert ni accès à internet, y remet les fichiers et la base de la sauvegarde, la "
    "démarre, vérifie qu'elle tourne, qu'elle répond et que ses données sont là, puis "
    "la supprime. La vraie application continue de tourner. C'est la preuve la plus "
    "proche d'une vraie restauration : à faire au moins tous les six mois, et après "
    "chaque grosse mise à jour.\n\n"
    "— Tester ou restaurer ? —\n"
    "Le test se fait dans une stack jetable et isolée : aucun risque, à faire "
    "régulièrement. La restauration réelle ÉCRASE la production : après un "
    "incident seulement, avec toutes les gardes de cette page.\n\n"
    "— Que faire si le test échoue ? —\n"
    "Refaire une sauvegarde MAINTENANT (l'actuelle ne protège pas), puis chercher "
    "la cause : place disque, coupure pendant la sauvegarde, disque non monté.\n\n"
    "— Et la configuration du serveur ? —\n"
    "L'archive « Configuration » (compose, .env, fichiers système) n'est JAMAIS "
    "réappliquée automatiquement : sa destination sur un nouveau serveur n'est "
    "pas connue de l'appli, et certains fichiers (sshd_config, fstab) peuvent "
    "rendre le serveur inaccessible s'ils sont mal recopiés. « Extraire pour "
    "relecture » la télécharge et la déplie sur CE PC — à vous de recopier ce "
    "qui sert, en relisant chaque fichier."
)

_COL_FILE, _COL_TYPE, _COL_DATE, _COL_SIZE = range(4)
_ROLE_CATEGORY = Qt.UserRole + 1


class RestaurationPage(RechargeDiffereeMixin, QWidget):
    """Page Restauration : test isolé + restauration réelle très gardée."""

    _jeu_local_verifie = Signal(object, object, str)

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._config = services.config
        self._busy = False
        self._entries = []
        self._pc_entries: list[BackupEntry] = []
        # Fichiers lus dans un paquet du coffre ouvert, sans extraction.
        self._paquet_entries: list[BackupEntry] = []
        self._pc_import_files: dict[str, list[str]] = {}
        self._pc_transfer = None
        self._validation_pc_annulee = None
        self._validation_pc_dialog = None
        self._manifest_refresh_id = ""
        self._accounts = pg_accounts.charger(pg_accounts.pg_accounts_json_path(self._config))
        self._sources = backup_sources.charger_pour_config(self._config, self._accounts)
        self._jeu_local_verifie.connect(self._on_jeu_local_verifie)
        self._home: str | None = None

        # Séquence en cours.
        self._etapes: list[_Etape] = []
        self._i = 0
        self._echec: str | None = None
        self._ctx: dict = {}
        self._fin = None
        self._stream = None
        self._ecriture_echouee = False
        self._ecriture_lancee = False
        # Restaurations coupées en route, lues sur le serveur (G1).
        self._marques: list = []
        # Nettoyage différé du support utilisé par l'import d'un paquet. Vide
        # quand le support était déjà monté avant l'assistant.
        self._import_cleanup: list[_Etape] = []
        self._import_support_auto_cleanup = False
        self._import_support_check = ""
        # Import d'un paquet rapatrié depuis le coffre hors-site : même
        # assistant, mais le « support » est un dossier du disque de sauvegarde.
        self._import_coffre = False

        self._build()
        self._ssh.state_changed.connect(self._on_ssh_state)

    # ------------------------------------------------------------------ UI
    def _build(self):
        exterieur = QVBoxLayout(self)
        exterieur.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        contenu = QWidget()
        scroll.setWidget(contenu)
        exterieur.addWidget(scroll)

        layout = QVBoxLayout(contenu)
        layout.setContentsMargins(20, 8, 20, 16)
        layout.setSpacing(10)

        title = QLabel("Restauration")
        apply_title_style_to_label(title, "main")
        layout.addWidget(title)

        # Restauration coupée en route (lue sur le serveur à chaque ouverture) :
        # dit en premier, avant toute autre action (relecture bêta, G1).
        self._bandeau_marques = QLabel("")
        self._bandeau_marques.setWordWrap(True)
        self._bandeau_marques.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._bandeau_marques.setStyleSheet(
            f"background:{COLORS['bg_alt']}; color:{COLORS['text_primary']}; "
            f"border:2px solid {COLORS['danger']}; border-radius:6px; padding:10px;"
        )
        layout.addWidget(self._bandeau_marques)
        self._bandeau_marques.setVisible(False)
        self._effacer_marques_btn = QPushButton("J'ai vérifié : effacer cet avertissement…")
        apply_button_style_to_widget(self._effacer_marques_btn, "secondary")
        self._effacer_marques_btn.setToolTip(
            "À faire seulement après avoir remis l'application en état (même restauration "
            "relancée, ou sauvegarde de sécurité restaurée) et vérifié qu'elle fonctionne.")
        self._effacer_marques_btn.clicked.connect(self._effacer_marques)
        layout.addWidget(self._effacer_marques_btn)
        self._effacer_marques_btn.setVisible(False)

        # Copie d'un « Test complet » restée sur le serveur (coupure, appli
        # fermée) : le serveur la supprime seul au bout de quelques heures,
        # mais on peut le faire tout de suite.
        self._restes_essai: list[str] = []
        self._etats_restes: dict = {}
        self._bandeau_restes = QLabel("")
        self._bandeau_restes.setWordWrap(True)
        self._bandeau_restes.setStyleSheet(
            f"background:{COLORS['bg_alt']}; color:{COLORS['text_primary']}; "
            f"border:2px solid {COLORS['warning']}; border-radius:6px; padding:10px;"
        )
        layout.addWidget(self._bandeau_restes)
        self._bandeau_restes.setVisible(False)
        self._restes_btn = QPushButton("Supprimer la copie de test…")
        apply_button_style_to_widget(self._restes_btn, "secondary")
        self._restes_btn.setToolTip(
            "Ne supprime que les conteneurs, volumes et réseaux du projet de test, "
            "jamais la vraie application.")
        self._restes_btn.clicked.connect(self._nettoyer_restes_essai)
        layout.addWidget(self._restes_btn)
        self._restes_btn.setVisible(False)

        # Panneau pédagogique repliable.
        self._peda_toggle = QPushButton("▸ Pourquoi tester ses sauvegardes ?")
        self._peda_toggle.setCheckable(True)
        self._peda_toggle.setStyleSheet(
            f"QPushButton {{ text-align:left; border:none; background:transparent; "
            f"color:{COLORS['primary']}; font-weight:600; padding:4px; }}"
        )
        self._peda_toggle.toggled.connect(self._toggle_peda)
        layout.addWidget(self._peda_toggle)
        self._peda_body = QLabel(_PEDAGOGIE)
        self._peda_body.setWordWrap(True)
        self._peda_body.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._peda_body.setStyleSheet(
            f"background:{COLORS['bg_alt']}; color:{COLORS['text_secondary']}; "
            f"border:1px solid {COLORS['border']}; border-radius:6px; padding:8px;"
        )
        self._peda_body.setVisible(False)
        layout.addWidget(self._peda_body)

        # Reconstruction automatique (brique 52) : opère sur TOUTES les
        # sources d'un coup, pas sur le fichier sélectionné ci-dessous — un
        # bouton à part, avant la liste, plutôt que mêlé aux actions par fichier.
        recon_box = QWidget()
        recon_row = FlowLayout(recon_box, marge=0, espacement=8)
        self._recon_btn = QPushButton("Reconstruire automatiquement (serveur neuf)…")
        apply_button_style_to_widget(self._recon_btn, "warning")
        self._recon_btn.clicked.connect(self._ouvrir_panneau_reconstruction)
        # Une sauvegarde rangée ailleurs que sur ce serveur : un seul bouton,
        # quatre provenances (28/12/2026 ; cinq boutons côte à côte avant).
        self._ailleurs_btn = QPushButton("Elle est ailleurs (coffre, ce PC, clé USB)…")
        apply_button_style_to_widget(self._ailleurs_btn, "secondary")
        menu = QMenu(self._ailleurs_btn)
        menu.setToolTipsVisible(True)
        self._ailleurs_btn.setMenu(menu)
        # Brique 74 : le pendant d'« Emporter cette application… » (page
        # Sauvegardes), pour une application qui arrive d'un AUTRE serveur.
        self._import_btn = menu.addAction("Importer une application depuis un support…")
        self._import_btn.setToolTip(
            "Lit un paquet d'application écrit par « Emporter cette application… » "
            "sur une clé USB branchée au serveur. L'application détecte et monte "
            "elle-même le support, puis recopie ses fichiers dans la "
            "destination de sauvegarde, déclare la source ici, et remet en place "
            "compose et .env d'origine."
        )
        self._import_btn.triggered.connect(lambda _c=False: self._importer_paquet())
        # Versions rapatriées avant le format `.gsbackup` (un dossier par
        # version) : elles seules ont encore besoin d'un import.
        self._import_coffre_btn = menu.addAction("Importer une ancienne version rapatriée…")
        self._import_coffre_btn.setToolTip(
            "Seulement pour une version rapatriée du coffre avant le 21/12/2026. Les "
            "nouvelles sont directement dans la liste ci-dessous. Copie ses fichiers dans "
            "la destination de sauvegarde et déclare la source ici ; rien n'est restauré."
        )
        self._import_coffre_btn.triggered.connect(
            lambda _c=False: self._importer_depuis_coffre())
        # Sans copie intermédiaire, et seul chemin pour un serveur remis à zéro.
        self._coffre_direct_btn = menu.addAction("Restaurer directement depuis le coffre…")
        self._coffre_direct_btn.setToolTip(
            "Ramène une application à une version du coffre hors-site sans copie "
            "intermédiaire : il faut beaucoup moins de place. Sur un serveur remis à "
            "zéro, remet aussi son compose et son .env. Une application à la fois, "
            "après aperçu et confirmations."
        )
        self._coffre_direct_btn.triggered.connect(
            lambda _c=False: restauration_coffre.ouvrir(self))
        self._import_pc_btn = menu.addAction("Importer une sauvegarde depuis ce PC…")
        self._import_pc_btn.setToolTip(
            "Choisissez le fichier .gsbackup : il contient la recette, les "
            "empreintes et toutes les composantes de la source."
        )
        self._import_pc_btn.triggered.connect(lambda _c=False: self._importer_depuis_pc())
        # Du plus courant au plus rare.
        for action in (self._coffre_direct_btn, self._import_pc_btn, self._import_btn,
                       self._import_coffre_btn):
            menu.removeAction(action)
            menu.addAction(action)
        recon_row.addWidget(self._ailleurs_btn)
        recon_row.addWidget(self._recon_btn)

        # Liste des sauvegardes.
        top = QHBoxLayout()
        top.addWidget(QLabel("Choisissez une sauvegarde de ce serveur :"))
        top.addStretch(1)
        self._reload_btn = QPushButton("Rafraîchir")
        apply_button_style_to_widget(self._reload_btn, "reload")
        self._reload_btn.clicked.connect(self.refresh)
        top.addWidget(self._reload_btn)
        layout.addLayout(top)
        layout.addWidget(recon_box)

        self._tree = QTreeWidget()
        self._tree.setColumnCount(4)
        self._tree.setHeaderLabels(["Sauvegarde", "Type", "Date", "Taille"])
        self._tree.setStyleSheet(get_table_style())
        self._tree.setRootIsDecorated(True)
        self._tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self._tree.itemSelectionChanged.connect(self._on_tree_selection_changed)
        self._tree.itemCollapsed.connect(self._on_group_collapsed)
        self._tree.header().setSectionResizeMode(_COL_FILE, QHeaderView.Stretch)
        # Colonnes courtes à la taille de leur contenu (elles étaient tronquées).
        for colonne in (_COL_TYPE, _COL_DATE, _COL_SIZE):
            self._tree.header().setSectionResizeMode(colonne, QHeaderView.ResizeToContents)
        layout.addWidget(self._tree, 2)

        # Pointeur vers l'onglet Destination quand il n'y a rien à restaurer
        # localement mais qu'une copie hors-site existe (brique 62) — un rappel
        # textuel, jamais un bouton : le rapatriement reste un geste à part.
        self._hint_distant = QLabel("")
        self._hint_distant.setWordWrap(True)
        self._hint_distant.setStyleSheet(
            f"background:{COLORS['bg_alt']}; color:{COLORS['text_secondary']}; "
            f"border:1px solid {COLORS['border']}; border-radius:6px; padding:8px;"
        )
        self._hint_distant.setVisible(False)
        layout.addWidget(self._hint_distant)

        # Un listing amputé ne doit JAMAIS passer pour complet (brique 73) :
        # une sauvegarde absente de cette liste n'existe pas, aux yeux de qui
        # la lit — c'est exactement ce qui a fait croire à Yannis, le
        # 06/09/2026, que ses archives copiées depuis une clé USB n'étaient
        # pas là. Bandeau rouge, jamais un simple silence.
        self._avert_listing = QLabel("")
        self._avert_listing.setWordWrap(True)
        self._avert_listing.setStyleSheet(
            f"background:{COLORS['bg_alt']}; color:{COLORS['danger']}; "
            f"border:1px solid {COLORS['danger']}; border-radius:6px; padding:8px;"
        )
        self._avert_listing.setVisible(False)
        layout.addWidget(self._avert_listing)

        # Cible base de données (sources de la brique 17) pour les dumps —
        # Postgres et MariaDB (brique 49) partagent le même sélecteur.
        cible_row = QHBoxLayout()
        cible_row.addWidget(QLabel("Cible base de données (source) :"))
        self._cible_combo = SafeComboBox()
        cible_row.addWidget(self._cible_combo, 1)
        cible_row.addStretch(2)
        layout.addLayout(cible_row)

        # Actions.
        actions_box = QWidget()
        actions = FlowLayout(actions_box, marge=0, espacement=8)
        self._test_btn = QPushButton("Tester cette sauvegarde (sans risque)")
        apply_button_style_to_widget(self._test_btn, "primary")
        self._test_btn.clicked.connect(self._lancer_test)
        actions.addWidget(self._test_btn)
        # Test complet : la copie de l'application démarre vraiment avec la
        # sauvegarde (modules/restauration_essai.py), à part de la vraie.
        self._complet_btn = QPushButton("Test complet : démarrer une copie de l'application…")
        apply_button_style_to_widget(self._complet_btn, "primary")
        self._complet_btn.setToolTip(
            "Monte une copie de l'application à part, avec les données de ce paquet, la "
            "démarre et vérifie qu'elle répond, puis la supprime. La vraie application "
            "continue de tourner et n'est jamais touchée.")
        self._complet_btn.clicked.connect(self._lancer_test_complet)
        actions.addWidget(self._complet_btn)
        self._restore_btn = QPushButton("Restaurer pour de vrai…")
        apply_button_style_to_widget(self._restore_btn, "danger")
        self._restore_btn.clicked.connect(self._lancer_restauration)
        actions.addWidget(self._restore_btn)
        self._remove_pc_btn = QPushButton("Retirer l’import temporaire")
        apply_button_style_to_widget(self._remove_pc_btn, "secondary")
        self._remove_pc_btn.clicked.connect(self._retirer_import_pc)
        actions.addWidget(self._remove_pc_btn)
        layout.addWidget(actions_box)

        # Console + verdict/checklist (texte sélectionnable, jamais de modale).
        self._console = StreamConsole()
        self._console.stop_requested.connect(self._request_stop)
        layout.addWidget(self._console, 2)
        self._avancement = BarreAvancement(self)
        layout.addWidget(self._avancement)

        self._verdict = QLabel("")
        self._verdict.setWordWrap(True)
        self._verdict.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._verdict.setVisible(False)
        layout.addWidget(self._verdict)

        self._refresh_cibles()
        self._update_buttons()

    def _toggle_peda(self, checked: bool):
        self._peda_body.setVisible(checked)
        self._peda_toggle.setText(
            ("▾" if checked else "▸") + " Pourquoi tester ses sauvegardes ?"
        )

    # ------------------------------------------------- cycle de vie
    def showEvent(self, event):
        super().showEvent(event)
        self._accounts = pg_accounts.charger(pg_accounts.pg_accounts_json_path(self._config))
        self._sources = backup_sources.charger_pour_config(self._config, self._accounts)
        self._refresh_cibles()
        self.refresh()

    def recharger_donnees_locales(self):
        """Relit les données du profil gardées en mémoire (état du serveur
        relu à la connexion, 14/12/2026) : sinon le prochain enregistrement
        de cette page réécrirait l'ancienne version. Aucune lecture réseau."""
        if self._busy:
            # Relue à la fin de l'opération (RechargeDiffereeMixin).
            self._noter_recharge_differee()
            return  # une restauration ou un import en cours garde sa liste
        self._accounts = pg_accounts.charger(pg_accounts.pg_accounts_json_path(self._config))
        self._sources = backup_sources.charger_pour_config(self._config, self._accounts)
        self._refresh_cibles()

    def _on_ssh_state(self, state: str):
        if state == "connecté":
            self.refresh()

    def _destination(self):
        if destination_sauvegarde is not None:
            return destination_sauvegarde(self._config)
        return _Dest(str(self._config.get("backup_dir")), "interne", None, None)

    def refresh(self):
        if self._busy or not self._ssh.is_connected():
            return
        backup_dir = self._destination().dir
        self._ssh.run_async(build_find_cmd(backup_dir), self._on_find)
        self._ssh.run_async(restauration_suivi.build_lire_cmd(), self._on_marques)
        self._ssh.run_async(essai_restauration.build_restes_cmd(), self._on_restes_essai)

    # ------------------------------------------ copies de test complet restées
    def _on_restes_essai(self, result):
        ok = result.exit_code == 0
        self._restes_essai = essai_restauration.lire_restes(result.stdout) if ok else []
        self._etats_restes = essai_restauration.lire_etat_restes(result.stdout) if ok else {}
        visible = bool(self._restes_essai)
        if visible:
            lignes = []
            for projet in self._restes_essai:
                etat = self._etats_restes.get(projet, {})
                if etat.get("actif"):
                    suite = ("le serveur y travaille encore : un test est sans doute en cours "
                             "depuis un autre PC")
                elif etat.get("filet"):
                    suite = ("le serveur la supprimera de lui-même, une heure après la fin "
                             "de toute activité")
                else:
                    suite = ("aucune suppression automatique n'est prévue pour elle : "
                             "supprimez-la")
                lignes.append(f"⚠ Copie de test encore sur le serveur ({projet}) : {suite}.")
            self._bandeau_restes.setText("\n".join(lignes))
        self._bandeau_restes.setVisible(visible)
        self._restes_btn.setVisible(visible)

    def _nettoyer_restes_essai(self):
        from modules import restauration_essai
        restauration_essai.nettoyer_restes(self, list(self._restes_essai),
                                           dict(getattr(self, "_etats_restes", {})))

    # ------------------------------------- restaurations coupées en route (G1)
    def _on_marques(self, result):
        self._marques = (restauration_suivi.lire_marques(result.stdout)
                         if result.exit_code == 0 else [])
        if not self._marques:
            self._bandeau_marques.setVisible(False)
            self._effacer_marques_btn.setVisible(False)
            return
        texte = "\n\n".join("⚠ " + restauration_suivi.message_marque(m) for m in self._marques)
        self._bandeau_marques.setText(texte)
        self._bandeau_marques.setVisible(True)
        # Une écriture qui tourne encore ne s'efface pas.
        self._effacer_marques_btn.setVisible(not any(m.vivante for m in self._marques))

    def _refus_ecriture_vivante(self, conteneurs) -> bool:
        """Vrai (et le dit) si une restauration écrit encore dans l'un de ces
        conteneurs (`None` : n'importe lequel). Contre-relecture du lot 1, M3 :
        après une coupure, la page affichait l'échec pendant que l'écriture
        continuait ; en relancer une autre les faisait écrire à deux."""
        vivantes = [m for m in self._marques if m.vivante and (
            conteneurs is None or set(m.conteneurs) & set(conteneurs))]
        if not vivantes:
            return False
        show_error(
            self, "Restauration encore en cours",
            "Une restauration écrit encore sur le serveur ("
            + ", ".join(f"« {m.libelle or '?'} »" for m in vivantes)
            + "). Attendez sa fin : le résultat s'affiche en haut de cette page "
            "(« Rafraîchir » pour le relire). Rien n'a été lancé.")
        return True

    def _effacer_marques(self):
        marques = [m for m in self._marques if not m.vivante]
        if self._busy or not marques or not self._require_connected():
            return
        commande = " && ".join(restauration_suivi.build_effacer_cmd(m.identifiant, m.conteneurs)
                               for m in marques)
        if not confirm_action(
            self, "Effacer l'avertissement",
            "L'avertissement de restauration inachevée est retiré du serveur, et la sauvegarde "
            "automatique reprend pour ces conteneurs. À faire seulement après avoir remis "
            "l'application en état et vérifié qu'elle fonctionne. Aucune donnée n'est touchée.",
            commande,
        ):
            return

        def fini(result):
            if result.exit_code != 0:
                show_error(self, "Effacer l'avertissement",
                           result.stderr.strip() or "Le serveur a refusé.")
            else:
                self._evenement("Avertissement de restauration inachevée effacé", "info",
                                "après vérification par l'utilisateur")
            self.refresh()

        self._ssh.run_async(commande, fini)

    def geste_en_cours(self) -> str:
        """Libellé du geste qu'une fermeture ou un changement de serveur couperait.

        Une seule garde pour toute l'appli (contre-relecture du lot 1, F12) : la
        fenêtre principale réunit ces libellés dans UNE question, à la fermeture
        comme à « Changer de serveur »."""
        if not self._busy:
            return ""
        return ("une opération de restauration : l'écriture des données en cours "
                "continue sur le serveur, mais le redémarrage des applications et la "
                "sortie de maintenance ne seront pas faits (un avertissement "
                "s'affichera sur la page Restauration)")

    def _on_find(self, result):
        # `build_find_cmd` n'a plus de pipe (brique 73) : un code retour non
        # nul veut dire que `find` s'est vu refuser un dossier. Ce qui est
        # revenu reste affiché — amputer la liste EN SILENCE est le pire des
        # deux mondes — mais le bandeau dit que la liste est partielle.
        self._maj_avert_listing(result)
        toutes = parse_find_listing(result.stdout, self._destination().dir)
        self._entries = [
            e for e in toutes
            if not e.filename.endswith((backup_manifest.SUFFIXE_MANIFESTE,
                                        backup_manifest.SUFFIXE_EMPREINTES))
        ]
        connus = {entry.path for entry in self._entries}
        self._entries.extend(e for e in self._pc_entries if e.path not in connus)
        # Paquet supprimé entre-temps : ses fichiers disparaissent avec lui.
        self._paquet_entries = [
            e for e in self._paquet_entries
            if backup_manifest.separer_membre(e.path)[0] in connus
        ]
        self._entries.extend(self._paquet_entries)
        self._entries.sort(key=lambda e: e.mtime, reverse=True)
        self._charger_sources_manifestes(toutes)

    def _charger_sources_manifestes(self, toutes):
        """Récupère une recette portable seulement pour les sources locales absentes."""
        connus = {source.id for source in self._sources}
        candidats = {}
        for entry in toutes:
            if (entry.filename.endswith(backup_manifest.SUFFIXE_MANIFESTE)
                    and entry.category not in connus
                    and entry.category not in candidats):
                candidats[entry.category] = entry
        jeton = uuid.uuid4().hex
        self._manifest_refresh_id = jeton
        file = list(candidats.values())

        def suivant():
            if jeton != self._manifest_refresh_id:
                return
            if not file:
                self._refresh_cibles()
                self._render_entries()
                return
            entry = file.pop(0)
            self._ssh.run_async(
                f"cat -- {shlex.quote(entry.path)}",
                lambda result, e=entry: manifeste_lu(e, result),
            )

        def manifeste_lu(entry, result):
            manifeste = backup_manifest.lire(result.stdout) if result.exit_code == 0 else None
            source = (backup_sources.depuis_dict(manifeste.get("source"))
                      if manifeste is not None else None)
            if source is None or source.id != entry.category:
                suivant()
                return
            try:
                cmd = backup_manifest.build_verifier_empreintes_cmd(
                    posixpath.dirname(entry.path), manifeste["empreintes"]
                )
            except ValueError:
                suivant()
                return

            def verifie(resultat):
                # Même garde qu'au sommet de `suivant()` : une réponse tardive
                # d'un balayage abandonné (nouveau clic sur « Reconnaissance »
                # avant la fin du précédent) ne doit pas muter l'état courant.
                if jeton != self._manifest_refresh_id:
                    return
                if resultat.exit_code == 0:
                    compte = backup_manifest.compte_postgres(manifeste)
                    if compte is not None and pg_accounts.trouver(self._accounts, compte.id) is None:
                        self._accounts.append(compte)
                    if backup_sources.trouver(self._sources, source.id) is None:
                        self._sources.append(source)
                suivant()

            self._ssh.run_async(cmd, verifie)

        suivant()

    def _render_entries(self):
        """Regroupe par source (comme la page Sauvegardes, brique 37) : à plat,
        les sauvegardes de dix applications se mélangeaient en une liste sans
        repère, la plus récente de chacune perdue au milieu des autres.
        """
        selected = self._selected_path()
        expanded = {
            self._tree.topLevelItem(i).data(_COL_FILE, _ROLE_CATEGORY)
            for i in range(self._tree.topLevelItemCount())
            if self._tree.topLevelItem(i).isExpanded()
        }
        self._tree.clear()
        for category, entries in group_entries_by_category(self._entries):
            parent = QTreeWidgetItem(self._tree)
            parent.setText(_COL_FILE, self._category_label(category))
            parent.setText(
                _COL_TYPE,
                f"{len(entries)} sauvegarde" + ("s" if len(entries) > 1 else ""),
            )
            parent.setText(_COL_DATE, format_date(entries[0].mtime))
            # Fichier lu dans une version du coffre : sa taille est celle de
            # cette version, affichée sur sa propre ligne.
            connues = [e.size for e in entries if self._taille_connue(e)]
            parent.setText(_COL_SIZE, human_size(sum(connues)) if connues else "—")
            parent.setData(_COL_FILE, _ROLE_CATEGORY, category)
            parent.setToolTip(_COL_DATE, "Date de la sauvegarde la plus récente")
            parent.setToolTip(_COL_SIZE, "Taille totale de ces sauvegardes")
            for column in range(4):
                font = parent.font(column)
                font.setBold(True)
                parent.setFont(column, font)
            parent.setExpanded(category in expanded)

            for entry in entries:
                item = QTreeWidgetItem(parent)
                item.setText(_COL_FILE, entry.filename)
                item.setText(_COL_TYPE, "vient du coffre" if self._vient_du_coffre(entry)
                             else type_sauvegarde(entry.filename, self._sources))
                item.setText(_COL_DATE, format_date(entry.mtime))
                item.setText(_COL_SIZE, human_size(entry.size) if self._taille_connue(entry) else "—")
                item.setData(_COL_FILE, Qt.UserRole, entry.path)
        if selected is not None:
            self._reselect(selected)
        self._deplier_application()
        self._maj_hint_distant()
        self._update_buttons()

    def set_params(self, application=None, **_ignore):
        """Venu de « Restaurer… » (page Sauvegardes) : montre les sauvegardes de
        cette application. Rien n'est choisi ni lancé."""
        self._application_demandee = application
        self._deplier_application()

    def _deplier_application(self):
        demandee = getattr(self, "_application_demandee", None)
        if not demandee:
            return
        for i in range(self._tree.topLevelItemCount()):
            parent = self._tree.topLevelItem(i)
            if parent.data(_COL_FILE, _ROLE_CATEGORY) == demandee:
                # Une seule fois : ensuite, l'utilisateur replie ce qu'il veut.
                self._application_demandee = None
                parent.setExpanded(True)
                self._tree.scrollToItem(parent, QAbstractItemView.PositionAtTop)
                return

    def _taille_connue(self, entry) -> bool:
        """Faux pour un fichier sorti d'un paquet, dont la taille n'est pas lue.
        Partout ailleurs « 0 o » s'affiche : c'est le signe d'une sauvegarde ratée."""
        return bool(entry.size) or not (
            backup_manifest.separer_membre(entry.path)[0] or entry in self._pc_entries)

    @staticmethod
    def _vient_du_coffre(entry) -> bool:
        """Paquet rapatrié : lu sur place, jamais recopié."""
        return (entry.category == coffre_rapatriement.DOSSIER_RAPATRIE
                and entry.filename.endswith(backup_manifest.SUFFIXE_PAQUET))

    def _category_label(self, category: str) -> str:
        """Libellé humain de la source, avec repli sur son identifiant."""
        if category == coffre_rapatriement.DOSSIER_RAPATRIE:
            return "Versions rapatriées du coffre"
        source = backup_sources.trouver(self._sources, category)
        return source.libelle if source is not None else category

    def _selected_path(self) -> str | None:
        entry = self._selected_entry()
        return entry.path if entry is not None else None

    def _reselect(self, path: str):
        for i in range(self._tree.topLevelItemCount()):
            parent = self._tree.topLevelItem(i)
            for j in range(parent.childCount()):
                item = parent.child(j)
                if item.data(_COL_FILE, Qt.UserRole) == path:
                    parent.setExpanded(True)
                    self._tree.setCurrentItem(item)
                    return

    def _on_tree_selection_changed(self):
        """Un clic sur une source révèle ses sauvegardes ; un fichier active les actions."""
        items = self._tree.selectedItems()
        if items and items[0].data(_COL_FILE, Qt.UserRole) is None:
            items[0].setExpanded(True)
        self._update_buttons()

    def _on_group_collapsed(self, parent):
        """Ne garde pas active une sauvegarde devenue invisible dans un groupe fermé."""
        items = self._tree.selectedItems()
        if items and items[0].parent() is parent:
            self._tree.clearSelection()
        self._update_buttons()

    def _maj_avert_listing(self, result):
        """Bandeau rouge quand `find` n'a pas pu tout lire (brique 73).

        Cause de loin la plus fréquente : un dossier déposé par root dans la
        destination (copie depuis une clé USB en `sudo`), que le compte SSH ne
        peut pas ouvrir. On donne la sortie d'erreur telle quelle ET le geste
        qui répare, plutôt qu'un « impossible de lister » sans suite.
        """
        if result.exit_code == 0:
            self._avert_listing.setVisible(False)
            return
        detail = (result.stderr or "").strip().splitlines()
        detail = " / ".join(d.strip() for d in detail[:3]) or f"code {result.exit_code}"
        self._avert_listing.setText(
            "⚠ Liste INCOMPLÈTE : le serveur a refusé au moins un dossier de la "
            f"destination — {detail}. Les sauvegardes qui s'y trouvent "
            "n'apparaissent pas ci-dessous. Cause habituelle : un dossier "
            "déposé en root (copie depuis une clé USB avec sudo) que le compte "
            "SSH ne peut pas ouvrir — rends-le lui lisible "
            "(`sudo chown -R $USER: <dossier>`) puis rafraîchissez."
        )
        self._avert_listing.setVisible(True)

    def _maj_hint_distant(self):
        """Affiche le pointeur « Récupérer depuis le second serveur » quand la
        liste locale est ENTIÈREMENT vide et qu'une cible distante est
        configurée (brique 62). Rien de plus : pas de pull anticipé depuis
        cette page."""
        montre = (
            not self._entries
            and backup_distant.cible_distante(self._config) is not None
        )
        if montre:
            self._hint_distant.setText(
                "Aucune sauvegarde trouvée localement. Une copie existe "
                "peut-être sur le second serveur : page Sauvegardes → onglet "
                "Où vont les copies → « Récupérer depuis le second serveur », puis "
                "revenez ici."
            )
        self._hint_distant.setVisible(montre)

    def _refresh_cibles(self):
        current = str(self._cible_combo.currentData() or "")
        self._cible_combo.blockSignals(True)
        self._cible_combo.clear()
        for source in self._sources:
            if (source.base is not None or source.base_maria is not None
                    or source.base_mongo is not None or source.base_redis is not None
                    or source.base_influx is not None):
                self._cible_combo.addItem(source.libelle or source.id, source.id)
        idx = self._cible_combo.findData(current)
        if idx >= 0:
            self._cible_combo.setCurrentIndex(idx)
        self._cible_combo.blockSignals(False)

    def _selected_entry(self):
        items = self._tree.selectedItems()
        if not items:
            return None
        path = items[0].data(_COL_FILE, Qt.UserRole)
        for entry in self._entries:
            if entry.path == path:
                return entry
        return None

    def _update_buttons(self):
        entry = self._selected_entry()
        type_ = type_sauvegarde(entry.filename, self._sources) if entry else "inconnu"
        testable = type_ in ("dump", "dumpall", "archive", "archive_hote", "maria",
                             "mongo", "redis", "influx", "paquet")
        restaurable = type_ in ("dump", "dumpall", "archive", "maria", "archive_hote",
                                "mongo", "redis", "influx")
        self._test_btn.setEnabled(testable and not self._busy)
        self._complet_btn.setEnabled(type_ == "paquet" and not self._busy)
        self._restore_btn.setEnabled(restaurable and not self._busy)
        self._recon_btn.setEnabled(not self._busy)
        self._ailleurs_btn.setEnabled(not self._busy)
        self._import_btn.setEnabled(not self._busy)
        self._import_coffre_btn.setEnabled(not self._busy)
        self._coffre_direct_btn.setEnabled(not self._busy)
        self._import_pc_btn.setEnabled(not self._busy)
        self._remove_pc_btn.setEnabled(
            entry is not None and entry in self._pc_entries and not self._busy
        )
        self._maj_cible_verrouillee(entry)
        # La configuration ne s'écrase JAMAIS en place (voir GUIDE_REPRISE_CONFIG) :
        # geste sans risque pour le serveur, le bouton le dit — jamais de rouge
        # « danger » pour une action qui n'en est pas une.
        if type_ == "paquet":
            self._test_btn.setText("Ouvrir cette version…" if self._vient_du_coffre(entry)
                                   else "Ouvrir et vérifier le paquet…")
            self._restore_btn.setEnabled(False)
            self._restore_btn.setText("Ouvrez d’abord cette version" if self._vient_du_coffre(entry)
                                      else "Ouvrir d’abord le paquet")
            apply_button_style_to_widget(self._restore_btn, "secondary")
        elif type_ == "archive_hote":
            self._test_btn.setText("Tester la restauration")
            self._restore_btn.setText("Extraire pour relecture…")
            apply_button_style_to_widget(self._restore_btn, "primary")
        else:
            self._test_btn.setText("Tester la restauration")
            self._restore_btn.setText("Restaurer pour de vrai…")
            apply_button_style_to_widget(self._restore_btn, "danger")

    def _maj_cible_verrouillee(self, entry):
        """Aligne et VERROUILLE le menu « Cible » sur le dossier du fichier choisi.

        Le menu ne décide plus de rien quand le fichier est rangé dans le
        dossier d'une source (`_cible_base`) : le laisser modifiable ferait
        croire le contraire. Il reste ouvert — et seul maître à bord — pour
        un fichier posé hors de tout dossier de source.
        """
        id_dossier = (
            id_source_depuis_chemin(entry.path, self._destination().dir)
            if entry is not None else ""
        )
        verrou = bool(id_dossier) and backup_sources.trouver(
            self._sources, id_dossier
        ) is not None
        # L'index n'est déplacé que si la source EST dans le menu : celui-ci ne
        # liste que les sources à base de données, et une source d'archives
        # seules (Vaultwarden…) le viderait pour rien — on garde alors son
        # choix précédent, simplement grisé, faute d'être concerné.
        idx = self._cible_combo.findData(id_dossier) if verrou else -1
        if idx >= 0:
            self._cible_combo.setCurrentIndex(idx)
        if verrou:
            self._cible_combo.setToolTip(
                f"Cible imposée par le rangement du fichier (dossier "
                f"« {id_dossier}/ ») : on ne restaure pas la sauvegarde d'une "
                "application dans le conteneur d'une autre."
            )
        else:
            self._cible_combo.setToolTip(
                "Utilisé seulement pour un fichier posé hors du dossier d'une "
                "source : sinon, la cible vient du dossier où il est rangé."
            )
        self._cible_combo.setEnabled(not verrou and not self._busy)

    # ------------------------------------- cible d'une restauration de base
    # La cible vient du DOSSIER du fichier choisi (`<destination>/<id>/`), pas
    # du menu déroulant. Un dump ne porte pas l'id de sa source dans son nom
    # (`maria-all_<ts>.sql.gz` s'écrit pareil pour toutes) : seul son rangement
    # le dit. Jusqu'à la brique 73, la page restaurait dans la cible AFFICHÉE
    # par le menu, sans aucun rapport avec le fichier sélectionné — un dump
    # WordPress pouvait ainsi écraser la MariaDB partagée, la confirmation ne
    # nommant que le conteneur (constaté par Yannis le 06/09/2026). Le menu ne
    # sert plus que de repli, pour un fichier posé hors du dossier d'une
    # source (rangement d'avant la brique 17), où rien ne dit d'où il vient.
    _MOTEUR_COMPOSANTE = {
        "base": "Postgres", "base_maria": "MariaDB", "base_mongo": "MongoDB",
        "base_redis": "Redis", "base_influx": "InfluxDB",
    }

    def _cible_base(self, composante: str):
        """(source, motif_refus) pour la composante demandée du fichier choisi."""
        moteur = self._MOTEUR_COMPOSANTE[composante]
        entry = self._selected_entry()
        id_dossier = (
            id_source_depuis_chemin(entry.path, self._destination().dir)
            if entry is not None else ""
        )
        if id_dossier:
            source = backup_sources.trouver(self._sources, id_dossier)
            if source is None:
                return (None, f"Ce fichier est rangé dans « {id_dossier}/ », mais "
                              f"aucune source « {id_dossier} » n'existe dans le "
                              "registre (page Sauvegardes) : impossible de savoir "
                              "dans quel conteneur le restaurer.")
            if getattr(source, composante) is None:
                return (None, f"Ce fichier est rangé dans « {id_dossier}/ », mais la "
                              f"source « {source.libelle or source.id} » n'a pas de "
                              f"base {moteur} déclarée. Complétez cette application (page "
                              "Sauvegardes → Mes applications) : on ne restaure pas un dump "
                              "dans le conteneur d'une AUTRE application.")
            return (source, None)
        source = backup_sources.trouver(
            self._sources, str(self._cible_combo.currentData() or "")
        )
        if source is None or getattr(source, composante) is None:
            return (None, f"Ce fichier n'est pas rangé dans le dossier d'une source : "
                          f"sa cible vient alors du menu « Cible base de données », "
                          f"où aucune source avec une base {moteur} n'est choisie "
                          "(page Sauvegardes).")
        return (source, None)

    def _cible_postgres(self):
        """(source, compte, motif_refus) — cible du fichier (`_cible_base`), plus
        le refus propre à Postgres : un compte coffre-seulement est impossible
        ici (le stdin de la restauration est déjà pris par le fichier)."""
        source, refus = self._cible_base("base")
        if refus:
            return (None, None, refus)
        compte = pg_accounts.trouver(self._accounts, source.base.compte)
        if compte is not None and compte.requiert_mdp and not compte.mdp_env:
            return (None, None,
                    f"Le compte « {compte.libelle or compte.id} » n'a son mot de passe "
                    "que dans le coffre : impossible ici (le canal de saisie est déjà "
                    "utilisé par le fichier à restaurer). Renseignez la « variable "
                    "d'environnement » du compte (ex. POSTGRES_PASSWORD).")
        return (source, compte, None)

    def _cible_maria(self):
        """(source, motif_refus) — pas de compte séparé : MariaDB n'a qu'un
        rôle root par conteneur (`BaseMariaSpec`, brique 48), donc pas du tout
        le cas « coffre-seulement » qui refuse Postgres."""
        return self._cible_base("base_maria")

    def _cible_mongo(self):
        """(source, motif_refus) — jumeau de `_cible_maria` pour MongoDB (brique 58)."""
        return self._cible_base("base_mongo")

    def _cible_redis(self):
        """(source, motif_refus) — jumeau de `_cible_maria` pour Redis (brique 58)."""
        return self._cible_base("base_redis")

    def _cible_influx(self):
        """(source, motif_refus) — jumeau de `_cible_maria` pour InfluxDB (brique 58)."""
        return self._cible_base("base_influx")

    # ============================================ moteur de séquence
    def _run_suite(self, etapes: list[_Etape], titre: str, fin, clear: bool = True):
        """`clear=False` : une suite CHAÎNÉE à la précédente (reconstruction
        automatique, brique 52) — le titre est ajouté à la console au lieu de
        la vider, pour garder le fil de toutes les stacks/sources déjà
        traitées dans une seule et même reconstruction."""
        self._etapes = etapes
        self._i = 0
        self._echec = None
        self._ecriture_echouee = False
        self._ecriture_lancee = False
        self._fin = fin
        self._busy = True
        self._console.set_running(True)
        self._verdict.setVisible(False)
        self._update_buttons()
        self._reload_btn.setEnabled(False)
        if clear:
            self._console.clear()
        else:
            self._console.append_line("")
        self._console.append_line(f"== {titre} ==")
        self._next()

    def _next(self):
        while self._i < len(self._etapes):
            etape = self._etapes[self._i]
            if self._echec is not None and (
                not etape.toujours or (etape.apres_ecriture and self._ecriture_echouee)
            ):
                if etape.apres_ecriture and self._ecriture_echouee:
                    self._console.append_line(
                        f"— « {etape.label} » n'est pas fait : les données sont à moitié "
                        "restaurées, l'application reste arrêtée.")
                self._i += 1
                continue
            break
        if self._i >= len(self._etapes):
            self._terminer()
            return
        etape = self._etapes[self._i]
        try:
            if etape.preparer is not None:
                etape.cmd = etape.preparer(self._ctx)
            if etape.preparer_input is not None:
                etape.input_data = etape.preparer_input(self._ctx)
        except Exception as exc:  # noqa: BLE001 — garde (ex. teardown refusé)
            self._echec = self._echec or str(exc)
            self._i += 1
            self._next()
            return
        self._console.append_line("")
        self._console.append_line(f"▶ {etape.label}")
        if etape.pourquoi:
            self._console.append_html(
                f"<span style='color:{COLORS['text_secondary']};'>{etape.pourquoi}</span>"
            )
        if etape.ecriture:
            self._ecriture_lancee = True
        if not etape.cmd:      # étape purement informative
            self._settle(etape, 0, "", "")
            return
        if etape.longue:
            # Un mot de passe sudo éventuel part par stdin, jamais dans la commande.
            handle = (self._ssh.stream(etape.cmd) if etape.input_data is None
                      else self._ssh.stream(etape.cmd, input_data=etape.input_data))
            self._stream = handle
            handle.line_received.connect(self._console.append_line)
            lignes: list[str] = []
            if etape.capturer:
                handle.line_received.connect(lignes.append)
            handle.finished.connect(
                lambda code, e=etape, l=lignes: self._settle(e, code, "\n".join(l), "")
            )
            return
        self._ssh.run_async(
            etape.cmd,
            lambda r, e=etape: self._settle(e, r.exit_code, r.stdout, r.stderr),
            timeout=etape.timeout,
            input_data=etape.input_data,
        )

    def _settle(self, etape: _Etape, code: int, stdout: str, stderr: str):
        self._stream = None
        erreur = None
        if code != 0:
            erreur = stderr.strip().splitlines()[0] if stderr.strip() else f"code {code}"
            erreur = f"{etape.label} : {erreur}"
        elif etape.traiter is not None:
            erreur = etape.traiter(stdout, self._ctx)
        if erreur:
            self._console.append_html(
                f"<span style='color:{COLORS['danger']};'>✖ {erreur}</span>"
            )
            if etape.ecriture and code == restauration_suivi.CODE_AUTRE_ECRITURE:
                self._ecriture_lancee = False
            elif etape.ecriture:
                # Refus parce qu'une autre restauration écrit encore (M3 de la
                # contre-relecture) : rien n'a été écrit, les redémarrages
                # prévus se font comme pour un échec avant l'écriture.
                self._ecriture_echouee = True
            if self._echec is None:
                self._echec = erreur
        else:
            self._console.append_html(
                f"<span style='color:{COLORS['success_log']};'>✔ {etape.label}</span>"
            )
        self._i += 1
        self._next()

    def _terminer(self):
        self._busy = False
        self._console.set_running(False)
        self._reload_btn.setEnabled(True)
        self._update_buttons()
        # Une écriture coupée côté PC continue peut-être sur le serveur : le
        # bandeau (et le refus d'en relancer une autre) doivent le savoir.
        if self._ssh.is_connected():
            self._ssh.run_async(restauration_suivi.build_lire_cmd(), self._on_marques)
        if self._fin is not None:
            fin, self._fin = self._fin, None
            fin(self._echec)

    def _etape_en_cours(self):
        return self._etapes[self._i] if 0 <= self._i < len(self._etapes) else None

    def _request_stop(self):
        etape = self._etape_en_cours()
        if self._busy and etape is not None and etape.ecriture:
            # Couper l'écriture au milieu laisserait des données à moitié
            # restaurées : elle tourne détachée sur le serveur et va au bout.
            QMessageBox.information(
                self, "Restauration en cours",
                "La restauration est en train d'écrire les données : elle ne s'interrompt pas "
                "en route, sinon l'application garderait des données à moitié restaurées.\n\n"
                "Elle continue sur le serveur même si la connexion tombe ou si vous fermez "
                "l'application ; le résultat s'affiche alors en haut de cette page.")
            return
        if self._stream is not None:
            self._console.append_line("— arrêt demandé —")
            self._stream.stop()
        elif self._busy:
            self._echec = self._echec or "arrêt demandé"
            self._console.append_line("— la séquence s'arrêtera après l'étape en cours —")

    def _afficher_verdict(self, niveau: str, lignes: list[str]):
        couleur = {"ok": COLORS["success"], "warning": COLORS["warning"],
                   "danger": COLORS["danger"]}[niveau]
        self._verdict.setText("\n".join(lignes))
        self._verdict.setStyleSheet(
            f"background:{COLORS['bg_alt']}; color:{COLORS['text_primary']}; "
            f"border:2px solid {couleur}; border-radius:6px; padding:10px;"
        )
        self._verdict.setVisible(True)

    def _require_connected(self) -> bool:
        if self._ssh.is_connected():
            return True
        show_error(self, "Non connecté",
                   "Connectez-vous au serveur (menu Fichier → Se connecter) avant de restaurer.")
        return False

    def _ensure_home(self, then):
        if self._home:
            then(self._home)
            return

        def on_home(result):
            self._home = result.stdout.strip() if result.exit_code == 0 else None
            if not self._home:
                self._busy = False
                self._update_buttons()
                show_error(self, "Dossier serveur",
                           "Impossible de résoudre $HOME sur le serveur.")
                return
            then(self._home)

        self._ssh.run_async('echo "$HOME"', on_home)

    # ================================ IMPORTER UNE SAUVEGARDE DEPUIS LE PC
    def _importer_depuis_pc(self):
        """Dépose temporairement une sauvegarde locale dans la zone de reprise."""
        if self._busy or not self._require_connected():
            return
        local, _ = QFileDialog.getOpenFileName(
            self,
            "Choisir une sauvegarde présente sur ce PC",
            "",
            "Sauvegardes Gestionnaire Serveur (*.gsbackup);;Tous les fichiers (*)",
        )
        if not local:
            return
        if not local.endswith(backup_manifest.SUFFIXE_PAQUET):
            show_error(
                self, "Format non pris en charge",
                "Choisissez un fichier .gsbackup produit par Gestionnaire Serveur.",
            )
            return
        try:
            taille = os.path.getsize(local)
        except OSError as exc:
            show_error(self, "Fichier local illisible", str(exc))
            return
        if taille <= 0:
            show_error(self, "Fichier local vide", "Cette sauvegarde ne contient aucun octet.")
            return
        nom = os.path.basename(local)
        type_ = type_sauvegarde(nom, self._sources)
        if type_ == "inconnu":
            show_error(
                self,
                "Sauvegarde non reconnue",
                "Le nom de ce fichier ne correspond à aucune sauvegarde connue. "
                "Pour une archive applicative, déclarez d’abord sa source dans "
                "Sauvegardes → Mes applications, sans renommer le fichier téléchargé.",
            )
            return
        self._ensure_home(
            lambda home: self._preparer_import_pc(home, local, nom, taille)
        )

    def _verifier_manifeste_pc(self, local: str):
        """Contrôle hors interface un jeu complet avant le moindre envoi."""
        annulation = threading.Event()
        self._validation_pc_annulee = annulation
        progress = QProgressDialog(
            "Vérification des empreintes du jeu local…", "Annuler", 0, 0, self
        )
        progress.setWindowTitle("Import d’un jeu portable")
        progress.setMinimumDuration(0)
        progress.canceled.connect(annulation.set)
        self._validation_pc_dialog = progress
        self._busy = True
        self._update_buttons()

        def travail():
            try:
                resultat = backup_manifest.verifier_jeu_local(
                    local, annule=annulation.is_set
                )
                self._jeu_local_verifie.emit(local, resultat, "")
            except ValueError as exc:
                self._jeu_local_verifie.emit(local, None, str(exc))

        threading.Thread(target=travail, daemon=True).start()

    def _on_jeu_local_verifie(self, local: str, resultat, erreur: str):
        progress = self._validation_pc_dialog
        if progress is not None:
            progress.reset()
        self._validation_pc_dialog = None
        annule = self._validation_pc_annulee
        self._validation_pc_annulee = None
        self._busy = False
        self._update_buttons()
        if resultat is None:
            if not (annule is not None and annule.is_set()):
                show_error(self, "Jeu portable invalide", erreur)
            return
        manifeste, fichiers = resultat
        source = backup_sources.depuis_dict(manifeste["source"])
        if source is None:
            show_error(self, "Jeu portable invalide", "La recette de restauration est illisible.")
            return
        self._ensure_home(
            lambda home: self._preparer_jeu_pc(home, manifeste, source, fichiers)
        )

    def _preparer_jeu_pc(self, home: str, manifeste: dict, source, fichiers: list[str]):
        identifiant = uuid.uuid4().hex
        dossier = posixpath.join(home, DOSSIER_TRAVAIL_REL, "imports", identifiant)
        commande = f"mkdir -p {shlex.quote(dossier)} && chmod 700 {shlex.quote(dossier)}"

        def apres_dossier(result):
            if result.exit_code != 0:
                show_error(
                    self, "Préparation de l’import",
                    result.stderr.strip() or "Impossible de créer la zone temporaire.",
                )
                return
            self._envoyer_jeu_pc(dossier, manifeste, source, fichiers)

        self._ssh.run_async(commande, apres_dossier)

    def _envoyer_jeu_pc(self, dossier: str, manifeste: dict, source, fichiers: list[str]):
        total = sum(os.path.getsize(path) for path in fichiers)
        progress = QProgressDialog("Envoi du jeu portable…", "Annuler", 0, 100, self)
        progress.setWindowTitle("Import depuis ce PC")
        progress.setMinimumDuration(0)
        etat = {"index": 0, "avant": 0, "annule": False}

        def nettoyer():
            distants = [posixpath.join(dossier, os.path.basename(path)) for path in fichiers]
            args = " ".join(shlex.quote(path) for path in distants)
            self._ssh.run_async(f"rm -f -- {args} && rmdir -- {shlex.quote(dossier)}", lambda _r: None)

        def annuler():
            etat["annule"] = True
            if self._pc_transfer is not None:
                self._pc_transfer.cancel()

        progress.canceled.connect(annuler)

        def suivant():
            if etat["annule"]:
                progress.reset()
                nettoyer()
                return
            if etat["index"] >= len(fichiers):
                progress.setValue(100)
                self._pc_transfer = None
                self._finaliser_jeu_pc(dossier, manifeste, source, fichiers)
                return
            local = fichiers[etat["index"]]
            distant = posixpath.join(dossier, os.path.basename(local))

            def avance(fait, _taille):
                if total:
                    progress.setValue(min(99, int((etat["avant"] + fait) * 100 / total)))

            def fini(ok, message):
                self._pc_transfer = None
                if not ok:
                    progress.reset()
                    nettoyer()
                    if not etat["annule"] and message != "transfert annulé":
                        show_error(self, "Import échoué", message or "Erreur inconnue.")
                    return
                etat["avant"] += os.path.getsize(local)
                etat["index"] += 1
                suivant()

            self._pc_transfer = self._ssh.sftp_put(local, distant, avance, fini)

        suivant()

    def _finaliser_jeu_pc(self, dossier: str, manifeste: dict, source, fichiers: list[str]):
        compte = backup_manifest.compte_postgres(manifeste)
        if compte is not None and pg_accounts.trouver(self._accounts, compte.id) is None:
            self._accounts.append(compte)
        if backup_sources.trouver(self._sources, source.id) is None:
            self._sources.append(source)
        noms_artefacts = backup_manifest.noms_restaurables(manifeste)
        maintenant = datetime.now().timestamp()
        nouveaux = [
            BackupEntry(source.id, os.path.basename(path),
                        posixpath.join(dossier, os.path.basename(path)),
                        maintenant, os.path.getsize(path))
            for path in fichiers if os.path.basename(path) in noms_artefacts
        ]
        self._pc_import_files[dossier] = [
            posixpath.join(dossier, os.path.basename(path)) for path in fichiers
        ]
        self._pc_entries.extend(nouveaux)
        self._entries = nouveaux + self._entries
        self._refresh_cibles()
        self._render_entries()
        if nouveaux:
            self._reselect(nouveaux[0].path)
        self._console.clear()
        self._console.append_line(
            f"✔ Jeu portable vérifié et importé ({len(nouveaux)} sauvegarde(s))."
        )
        self._console.append_line("→ recette de restauration chargée pour cette session")

    def _preparer_import_pc(self, home: str, local: str, nom: str, taille: int):
        identifiant = uuid.uuid4().hex
        dossier = posixpath.join(home, DOSSIER_TRAVAIL_REL, "imports", identifiant)
        distant = posixpath.join(dossier, nom)
        commande = f"mkdir -p {shlex.quote(dossier)} && chmod 700 {shlex.quote(dossier)}"

        def apres_dossier(result):
            if result.exit_code != 0:
                show_error(
                    self, "Préparation de l’import",
                    result.stderr.strip() or "Impossible de créer la zone temporaire.",
                )
                return
            self._envoyer_import_pc(local, distant, taille)

        self._ssh.run_async(commande, apres_dossier)

    def _envoyer_import_pc(self, local: str, distant: str, taille: int):
        progress = QProgressDialog("Envoi et vérification…", "Annuler", 0, 100, self)
        progress.setWindowTitle("Import depuis ce PC")
        progress.setMinimumDuration(0)
        progress.setValue(0)

        def on_progress(fait, total):
            if total > 0:
                progress.setValue(min(99, int(fait * 100 / total)))

        def on_done(ok, message):
            progress.reset()
            self._pc_transfer = None
            if not ok:
                if message != "transfert annulé":
                    show_error(self, "Import échoué", message or "Erreur inconnue.")
                return
            entry = BackupEntry(
                category="(importé du PC)", filename=os.path.basename(local),
                path=distant, mtime=datetime.now().timestamp(), size=taille,
            )
            self._pc_entries.append(entry)
            self._pc_import_files[posixpath.dirname(distant)] = [distant]
            self._entries.insert(0, entry)
            self._render_entries()
            self._reselect(distant)
            self._console.clear()
            self._console.append_line(f"✔ Sauvegarde importée depuis ce PC : {local}")
            self._console.append_line("→ copie temporaire vérifiée sur le serveur")

        self._pc_transfer = self._ssh.sftp_put(local, distant, on_progress, on_done)
        progress.canceled.connect(self._pc_transfer.cancel)

    def _retirer_import_pc(self):
        entry = self._selected_entry()
        if entry is None or entry not in self._pc_entries or self._busy:
            return
        dossier = posixpath.dirname(entry.path)
        racine = posixpath.join(self._home or "", DOSSIER_TRAVAIL_REL, "imports")
        if not racine or not dossier.startswith(racine.rstrip("/") + "/"):
            show_error(self, "Nettoyage refusé", "Le fichier n’appartient pas à la zone d’import.")
            return
        fichiers = self._pc_import_files.get(dossier, [entry.path])
        args = " ".join(shlex.quote(path) for path in fichiers)
        cmd = f"rm -f -- {args} && rmdir -- {shlex.quote(dossier)}"

        def apres(result):
            if result.exit_code != 0:
                show_error(self, "Nettoyage impossible", result.stderr.strip() or "Échec distant.")
                return
            paths = set(fichiers)
            self._pc_entries = [e for e in self._pc_entries if e.path not in paths]
            self._entries = [e for e in self._entries if e.path not in paths]
            self._pc_import_files.pop(dossier, None)
            self._render_entries()

        self._ssh.run_async(cmd, apres)

    # =================================== IMPORTER UN PAQUET (brique 74)
    # Le pendant d'« Emporter cette application… ». Trois gestes, et trois
    # seulement : recopier les fichiers dans la destination (à partir de là,
    # tout le reste de cette page les traite comme les siens), déclarer la
    # source ici (sans elle, rien n'est restaurable — c'est elle qui dit dans
    # quel conteneur écrire), et remettre compose/.env d'origine.
    #
    # Ce qu'il NE fait PAS, volontairement (décision de Yannis, 06/09/2026) :
    # démarrer la stack. Selon l'application, c'est un moment sensible, qui se
    # fait dans Dockge, à l'œil — pas dans une séquence automatique. La
    # restauration des données, elle, reste le geste normal de cette page,
    # avec toutes ses gardes (brique 20).
    def _importer_depuis_coffre(self):
        """Importe un paquet que la page « Coffre hors-site » a rapatrié dans
        `<destination>/coffre-rapatrie/`. Même assistant que l'import depuis
        un support, sans montage : le dossier est déjà sur le disque de
        sauvegarde (le contrôle de montage de la destination reste une étape
        de l'import)."""
        if self._busy or not self._require_connected():
            return
        self._import_coffre = True
        self._import_cleanup = []
        self._import_support_check = ""
        self._import_support_auto_cleanup = False
        destination = self._destination()
        support = coffre_rapatriement.dossier_support(destination.dir)
        if not destination.check_cmd:
            self._importer_lister_support(support)
            return

        # Disque de sauvegarde absent : le dire, au lieu d'annoncer qu'aucune
        # version n'a été rapatriée.
        def apres(res):
            if res.exit_code != 0:
                self._importer_abandonner(
                    "Importer depuis le coffre hors-site",
                    "Le disque de sauvegarde n'est pas monté : les versions rapatriées sont "
                    "dessus. Ouvrez-le depuis la page Sauvegardes, puis réessayez.",
                )
                return
            self._importer_lister_support(support)

        self._ssh.run_async(destination.check_cmd, apres)

    def _importer_paquet(self):
        if self._busy or not self._require_connected():
            return
        self._import_coffre = False
        self._import_btn.setEnabled(False)
        self._ssh.run_async(
            build_findmnt_root_cmd(), self._importer_disque_systeme,
        )

    def _importer_disque_systeme(self, result):
        self._update_buttons()
        root_source = parse_findmnt_source(result.stdout) if result.exit_code == 0 else ""
        if not root_source:
            show_error(
                self, "Recherche des supports",
                "Impossible d'identifier le disque système. Par sécurité, aucun "
                "disque n'est proposé. Rebranchez le support puis réessayez.",
            )
            return
        self._ssh.run_async(
            build_lsblk_cmd(),
            lambda r: self._importer_supports_trouves(root_source, r),
        )

    def _importer_supports_trouves(self, root_source: str, result):
        self._update_buttons()
        if result.exit_code != 0:
            show_error(self, "Recherche des supports",
                       result.stderr.strip() or "Impossible de lister les disques du serveur.")
            return
        devices = parse_lsblk(result.stdout)
        system = system_disk_name(devices, root_source)
        supports = external_disk_candidates(devices, system)
        if not supports:
            show_error(
                self, "Aucun support externe trouvé",
                "Branche sur le SERVEUR la clé USB ou le disque contenant le paquet, "
                "attendez quelques secondes, puis réessayez. Vous n'avez rien à monter ni "
                "aucun chemin à saisir.",
            )
            return
        dev = TransportPicker.choisir(self, supports, devices, mode="lire")
        if dev is None:
            return

        support = disk_mountpoint(devices, dev.name)
        self._import_cleanup = []
        self._import_support_check = ""
        self._import_support_auto_cleanup = not bool(support)
        if support:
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
            self._import_support_check = build_mounted_source_check_cmd(
                mounted.path, support,
            )
            etapes = []
            remount = build_remount_for_user_cmd(
                mounted.path, support, mounted.fstype,
            )
            if remount:
                if not amorcer_sudo(self, [remount], self._ssh):
                    return
                pret, entree = preparer_sudo(self, remount, self._ssh)
                if pret is None:
                    return
                etapes.append(_Etape(
                    "Adaptation des droits du support exFAT/FAT/NTFS",
                    pret, input_data=entree,
                ))
            etapes.append(_Etape(
                "Vérification de l'identité du support",
                self._import_support_check,
            ))
            self._run_suite(
                etapes, "Vérification du support d'import",
                lambda echec: self._importer_apres_montage(echec, support),
            )
            return

        support = str(self._config.get("transport_dir")).strip().rstrip("/") or "/mnt/transport"
        chiffre = is_disk_encrypted(devices, dev.name)
        commandes: list[tuple[str, str, str | None]] = []
        nettoyages: list[tuple[str, str]] = []
        if chiffre:
            luks_dev = luks_source(devices, dev.name)
            if luks_dev is None:
                show_error(self, "Support chiffré",
                           "Le volume LUKS est détecté, mais sa source est introuvable.")
                return
            passphrase, ok = QInputDialog.getText(
                self, "Déverrouiller le support",
                "Ce support est chiffré (LUKS). Sa phrase secrète sert uniquement "
                "à le déverrouiller pendant cet import :",
                QLineEdit.Password,
            )
            if not ok or not passphrase:
                return
            mapper = (
                "transport_" + re.sub(r"[^a-zA-Z0-9_.-]", "_", dev.name)
                + "_" + datetime.now().strftime("%H%M%S")
            )
            source_montage = mapper_path(mapper)
            commandes.append(("Déverrouillage du support chiffré",
                              build_luksopen_cmd(luks_dev.path, mapper), passphrase))
            commande_montage = build_mount_cmd(source_montage, support)
            nettoyages = [
                ("Démontage du support", build_safe_umount_cmd(source_montage, support)),
                ("Verrouillage du support chiffré", build_luksclose_cmd(mapper)),
            ]
        else:
            mount_dev = TransportPicker.choisir_volume(
                self, devices, dev.name, monte=False,
            )
            if mount_dev is None or not mount_dev.fstype:
                show_error(
                    self, "Support inutilisable",
                    "Ce support ne contient aucun système de fichiers reconnu. "
                    "Aucune donnée n'a été modifiée.",
                )
                return
            source_montage = mount_dev.path
            commande_montage = build_mount_for_user_cmd(
                source_montage, support, mount_dev.fstype
            )
            nettoyages = [
                ("Démontage du support (vous pourrez le débrancher)",
                 build_safe_umount_cmd(source_montage, support)),
            ]
        commandes += [
            ("Création du point de montage", build_mkdir_cmd(support), None),
            ("Vérification du point de montage", build_mount_target_free_cmd(support), None),
            ("Montage du support", commande_montage, None),
            ("Vérification de l'identité du support",
             build_mounted_source_check_cmd(source_montage, support), None),
        ]
        self._import_support_check = build_mounted_source_check_cmd(
            source_montage, support,
        )
        toutes = [cmd for _label, cmd, _input in commandes] + [cmd for _label, cmd in nettoyages]
        if not amorcer_sudo(self, toutes, self._ssh):
            show_error(self, "Droits insuffisants",
                       "Le montage demande les droits sudo. Rien n'a été lancé.")
            return

        etapes: list[_Etape] = []
        for label, cmd, input_data in commandes:
            pret, entree = preparer_sudo(
                self, cmd, self._ssh, entree_programme=input_data
            )
            if pret is None:
                return
            etapes.append(_Etape(label, pret, input_data=entree))
        for label, cmd in nettoyages:
            pret, entree = preparer_sudo(self, cmd, self._ssh)
            if pret is None:
                return
            self._import_cleanup.append(
                _Etape(label, pret, input_data=entree, toujours=True)
            )
        self._config.set("transport_dir", support)
        self._run_suite(
            etapes, "Montage du support d'import",
            lambda echec: self._importer_apres_montage(echec, support),
        )

    def _importer_apres_montage(self, echec: str | None, support: str):
        if echec:
            self._importer_abandonner(
                "Montage du support", f"Impossible de monter le support : {echec}"
            )
            return
        self._importer_lister_support(support)

    def _importer_lister_support(self, support: str):
        self._ssh.run_async(
            paquet_app.build_lister_paquets_cmd(support, absent_permis=self._import_coffre),
            lambda r: self._importer_liste(r, support),
        )

    def _nettoyer_support_import(self, fin=None):
        """Démonte ce que l'assistant a monté, y compris après erreur/annulation."""
        etapes, self._import_cleanup = self._import_cleanup, []
        if not etapes:
            if fin is not None:
                fin(None)
            return
        self._run_suite(
            etapes, "Libération du support d'import",
            fin or (lambda _echec: None), clear=False,
        )

    def _importer_abandonner(self, titre: str, message: str):
        def apres_nettoyage(echec):
            detail = f"\n\nLe démontage a aussi échoué : {echec}" if echec else ""
            show_error(self, titre, message + detail)
        self._nettoyer_support_import(apres_nettoyage)

    def _importer_liste(self, result, support: str):
        chemins = [l.strip() for l in (result.stdout or "").splitlines() if l.strip()]
        if not chemins and self._import_coffre and result.exit_code != 0:
            self._importer_abandonner(
                "Importer depuis le coffre hors-site",
                f"Le dossier des versions rapatriées ({support}) n'a pas pu être lu. Vérifie "
                "la connexion et les droits de ce dossier, puis réessayez.",
            )
            return
        if not chemins and self._import_coffre:
            self._importer_abandonner(
                "Importer depuis le coffre hors-site",
                "Aucune version à l'ancien format. Une version que vous venez de rapatrier "
                "est directement dans la liste de cette page, sous « Versions rapatriées "
                "du coffre » : il n'y a rien à importer.",
            )
            return
        if not chemins:
            self._importer_abandonner(
                "Importer une application",
                f"Aucun paquet trouvé dans « {support} ».\n\n"
                "Un paquet est un dossier contenant un fichier "
                f"« …{paquet_app.SUFFIXE_MANIFESTE} », écrit par « Emporter cette "
                "application… » depuis la page Sauvegardes de l'autre serveur. "
                "Vérifiez que vous avez choisi le bon support."
                + (("\n\n" + (result.stderr or "").strip()) if result.exit_code != 0 else ""),
            )
            return
        # Coffre : « application — date », la plus récente d'abord ; support :
        # les chemins, comme avant.
        libelles = {c: c for c in chemins}
        if self._import_coffre:
            chemins.sort(key=lambda c: paquet_app.id_et_ts_depuis_manifeste(
                posixpath.basename(c))[1], reverse=True)
            libelles = {coffre_rapatriement.libelle_paquet(c): c for c in chemins}
        chemin = chemins[0]
        if len(chemins) > 1:
            choix, ok = QInputDialog.getItem(
                self, "Importer une application",
                "Plusieurs versions rapatriées — laquelle ?" if self._import_coffre
                else "Plusieurs paquets sur ce support — lequel ?", list(libelles), 0, False,
            )
            if not ok:
                self._nettoyer_support_import()
                return
            chemin = libelles[choix]
        self._ssh.run_async(
            paquet_app.build_lire_paquet_cmd(chemin),
            lambda r: self._importer_manifeste(r, chemin),
        )

    def _importer_manifeste(self, result, chemin: str):
        manifeste = paquet_app.lire_manifeste(result.stdout) if result.exit_code == 0 else None
        if manifeste is None:
            self._importer_abandonner(
                "Importer une application",
                f"« {chemin} » n'est pas un manifeste de paquet lisible par cette "
                "version de l'appli. On ne devine pas le contenu d'un paquet : "
                "sans manifeste valable, rien n'est importé.",
            )
            return
        id_nom, ts_nom = paquet_app.id_et_ts_depuis_manifeste(posixpath.basename(chemin))
        source_manifest = paquet_app.source_du_manifeste(manifeste)
        if (source_manifest is None or id_nom != source_manifest.id
                or ts_nom != manifeste.get("horodatage")):
            self._importer_abandonner(
                "Importer une application",
                "Le nom du manifeste ne correspond pas à l'identité annoncée dans "
                "son contenu. Le paquet a peut-être été renommé ou mélangé : rien "
                "n'est importé.",
            )
            return
        self._ctx_import = {
            "manifeste": manifeste,
            "chemin": chemin,
            "support_check": self._import_support_check,
        }
        if not CMD_DOCKER_PS or resoudre is None:
            self._importer_confirmer(None)
            return
        self._ssh.run_async(CMD_DOCKER_PS, self._importer_contexte)

    def _importer_contexte(self, result):
        """Résout les noms de conteneurs sur CE serveur, puis lit leurs images."""
        ctx = self._ctx_import
        actifs = set(noms_conteneurs_actifs(result.stdout) if result.exit_code == 0 else [])
        source = paquet_app.source_du_manifeste(ctx["manifeste"])
        resolue = resoudre(source, actifs) if source is not None else None
        ctx["source"] = source
        ctx["source_resolue"] = resolue if resolue is not None else source
        # Origine → local, dans l'ordre : `resoudre` remplace les noms
        # composante par composante, sans en changer l'ordre.
        origines = backup_sources.conteneurs_requis(source) if source else []
        locaux = backup_sources.conteneurs_requis(ctx["source_resolue"]) if source else []
        ctx["noms"] = dict(zip(origines, locaux))
        presents = [c for c in locaux if c in actifs]
        if not presents:
            self._importer_confirmer(None)
            return
        self._ssh.run_async(
            paquet_app.build_inspect_stack_cmd(presents), self._importer_confirmer
        )

    def _importer_confirmer(self, result):
        ctx = self._ctx_import
        manifeste = ctx["manifeste"]
        source = ctx.get("source_resolue") or paquet_app.source_du_manifeste(manifeste)
        if source is None:
            self._importer_abandonner(
                "Importer une application",
                "Le manifeste ne décrit aucune source exploitable.",
            )
            return
        erreurs_source = backup_sources.valider([source], self._accounts)
        if erreurs_source:
            self._importer_abandonner(
                "Source du paquet invalide",
                "La source décrite par ce paquet ne peut pas être déclarée sur ce "
                "serveur :\n\n• " + "\n• ".join(erreurs_source),
            )
            return
        images_locales = {}
        if result is not None and result.exit_code == 0:
            brutes, _ = paquet_app.parse_inspect_stack(result.stdout)
            # Ramenées aux noms d'ORIGINE, seuls comparables au manifeste.
            for origine, local in (ctx.get("noms") or {}).items():
                if local in brutes:
                    images_locales[origine] = brutes[local]
        alertes = paquet_app.alertes_migration(manifeste, images_locales)

        destination = self._destination()
        dossier_dest = posixpath.join(destination.dir, source.id)
        dossier_paquet = posixpath.dirname(ctx["chemin"])
        fichiers = [posixpath.join(dossier_paquet, f)
                    for f in paquet_app.fichiers_du_paquet(manifeste)]
        if not fichiers:
            self._importer_abandonner(
                "Importer une application",
                "Ce manifeste n'annonce aucun fichier : il n'y a rien à importer.",
            )
            return
        stack_nom = str((manifeste.get("fichiers") or {}).get("stack") or "")
        empreintes_nom = str(manifeste.get("empreintes") or "")
        stacks_dir = str(self._config.get("stacks_dir")).rstrip("/")
        nom_stack = posixpath.basename(str(manifeste.get("dossier_stack") or "")) or source.id

        archive_stack = posixpath.join(dossier_paquet, stack_nom) if stack_nom else ""
        empreintes = (posixpath.join(dossier_paquet, empreintes_nom)
                      if empreintes_nom else "")
        etapes: list[_Etape] = []
        support_check = str(ctx.get("support_check") or "")
        if support_check:
            etapes.append(_Etape(
                "Vérification du support source",
                support_check,
                pourquoi="La clé choisie doit toujours être présente et montée au "
                         "même endroit avant de lire le paquet.",
            ))
        if destination.check_cmd:
            etapes.append(_Etape(
                "Vérification du disque de sauvegarde destinataire",
                destination.check_cmd,
                pourquoi="Cette garde empêche d'écrire sur le disque système si le "
                         "disque de sauvegarde a été débranché.",
            ))
        etapes.extend([
            _Etape(
                "Contrôle de l'intégrité et des chemins du paquet",
                paquet_app.build_verifier_paquet_cmd(
                    fichiers, archive_stack, nom_stack, empreintes,
                ),
                pourquoi="Chaque fichier est relu avant copie ; les liens symboliques "
                         "et les chemins d'archive sortant du dossier de la stack sont refusés.",
                longue=True,
            ),
            _Etape(
                "Vérification de l'espace disponible",
                paquet_app.build_verifier_espace_cmd(fichiers, destination.dir),
            ),
            _Etape(
                "Copie des fichiers dans la destination de sauvegarde",
                ((support_check + " && ") if support_check else "")
                + paquet_app.build_copier_paquet_cmd(fichiers, dossier_dest),
                pourquoi="Une fois rangés dans le dossier de la source, ces "
                         "fichiers sont traités par cette page EXACTEMENT comme "
                         "ceux produits ici — la cible d'une restauration vient "
                         "de ce dossier. Le support garde son exemplaire.",
                longue=True,
            ),
        ])
        cmd_stack = ""
        if stack_nom:
            cmd_stack = paquet_app.build_deplier_stack_cmd(
                posixpath.join(dossier_paquet, stack_nom), stacks_dir, nom_stack,
                format_timestamp(datetime.now()),
            )

        apercu = "\n".join([e.cmd for e in etapes] + ([cmd_stack] if cmd_stack else []))
        existante = backup_sources.trouver(self._sources, source.id)
        deja = existante is not None
        source_changee = existante is not None and existante != source
        texte = [paquet_app.resume_paquet(manifeste, ctx["chemin"]), ""]
        texte.append("Ce que l'import va faire :")
        texte.append(f"  1. copier les fichiers du paquet dans {dossier_dest}")
        texte.append("  2. déclarer cette application dans les sources de CE serveur"
                     + (" (la déclaration existante sera remplacée après succès)"
                        if source_changee else
                        " (déjà déclarée à l'identique)" if deja else ""))
        if cmd_stack:
            texte.append(f"  3. remettre compose et .env d'origine dans "
                         f"{posixpath.join(stacks_dir, nom_stack)} "
                         "(les fichiers actuels sont copiés en .bak-<date>)")
        texte += [
            "",
            "Ce que l'import NE fait PAS : démarrer la stack (faites-le dans Dockge, "
            "quand vous êtes prêt) ni restaurer les données — la restauration reste un "
            "geste à part, sur cette page, une fois le conteneur en route.",
            "",
            "À savoir avant :",
        ]
        if self._import_support_auto_cleanup:
            texte.insert(
                -1,
                "Le support a été monté temporairement par l'application : il sera "
                "démonté à la fin, y compris si l'import échoue.",
            )
        if self._import_coffre:
            texte.insert(
                -1,
                f"Le paquet rapatrié reste dans {posixpath.dirname(ctx['chemin'])} : "
                "une fois la restauration réussie, supprimez-le depuis la page « Coffre "
                "hors-site » (« Versions rapatriées ») pour libérer la place.",
            )
        if self._import_coffre and source_changee:
            texte.append(
                "  • Les réglages de cette application ont changé depuis le dernier import : "
                f"les sauvegardes plus anciennes déjà rangées dans {dossier_dest} ne "
                "correspondent plus à la nouvelle déclaration. Ne les restaure pas ; "
                "rapatrie plutôt la version voulue."
            )
        texte += [f"  • {a}" for a in alertes]
        if not confirm_action(self, "Importer une application", "\n".join(texte),
                              apercu, danger=False):
            self._nettoyer_support_import()
            return
        if cmd_stack:
            a_lancer, entree = preparer_sudo(self, cmd_stack, self._ssh)
            if a_lancer is None:
                self._nettoyer_support_import()
                return
            if support_check:
                etapes.append(_Etape(
                    "Support toujours présent avant la configuration",
                    support_check,
                ))
            etapes.append(_Etape(
                "Remise en place de compose et .env d'origine",
                a_lancer, input_data=entree,
                pourquoi="Sans le .env d'origine, l'application ne pourra pas se "
                         "connecter à sa base une fois celle-ci restaurée : le dump "
                         "porte les comptes du serveur de départ.",
            ))
        self._ctx_import["source_a_enregistrer"] = source
        self._run_suite(etapes, f"Import — {source.libelle or source.id}",
                        lambda echec: self._fin_import_avant_nettoyage(echec, source))

    def _fin_import_avant_nettoyage(self, echec, source):
        """Valide l'import métier, puis libère le support dans une suite séparée.

        Un échec de démontage ne transforme ainsi plus une copie réussie en
        « import interrompu ». Il reste signalé explicitement et interdit de
        prétendre que le support peut être débranché.
        """
        if not echec:
            nouvelle = self._ctx_import.get("source_a_enregistrer")
            if nouvelle is not None:
                self._sources = [s for s in self._sources if s.id != nouvelle.id]
                self._sources.append(nouvelle)
                backup_sources.enregistrer(
                    backup_sources.backup_sources_json_path(self._config), self._sources
                )
                self._refresh_cibles()
        self._nettoyer_support_import(
            lambda erreur_nettoyage: self._fin_import(
                echec, source, erreur_nettoyage,
            )
        )

    def _fin_import(self, echec, source, erreur_nettoyage=None):
        nom = source.libelle or source.id
        if echec:
            detail = [f"✖ Import interrompu : {echec}"]
            if erreur_nettoyage:
                detail.append(
                    f"⚠ Le support n'a pas pu être libéré : {erreur_nettoyage}. "
                    "Ne le débranche pas encore."
                )
            self._afficher_verdict("danger", detail)
            self._evenement(f"Import de « {nom} » interrompu", "probleme", echec)
            return
        verdict = [
            f"✔ Paquet « {nom} » importé sur ce serveur.",
            "",
            "À vous de jouer, dans cet ordre :",
            "  1. démarrez (ou redémarrez) la stack dans Dockge — l'appli ne le fait "
            "pas à votre place : selon l'application, c'est un moment à surveiller ;",
            "  2. revenez ici, choisissez les fichiers importés dans la liste "
            "ci-dessus et restaurez-les (données puis base) ;",
            "  3. suivez la checklist affichée en fin de restauration.",
        ]
        niveau = "ok"
        if erreur_nettoyage:
            niveau = "warning"
            verdict += [
                "",
                f"⚠ L'import est réussi, mais le support n'a pas pu être démonté : "
                f"{erreur_nettoyage}. Ne le débranche pas ; réessaie depuis la page Disque.",
            ]
        self._afficher_verdict(niveau, verdict)
        self.refresh()
        self._evenement(f"Import du paquet « {nom} »", "reussite",
                        "fichiers copiés, source déclarée, configuration remise en place")

    # ============================================ TEST DE RESTAURATION
    def _ouvrir_paquet(self, entry: BackupEntry):
        """Déplie un `.gsbackup` vérifié dans la zone privée de restauration."""
        self._busy = True
        self._update_buttons()
        self._console.clear()
        self._console.append_line(f"== Ouverture de {entry.filename} ==")

        def echec(message: str):
            self._busy = False
            self._update_buttons()
            show_error(self, "Paquet de sauvegarde invalide", message)

        def listing_lu(result):
            if result.exit_code != 0:
                echec(result.stderr.strip() or "Impossible de lire le paquet.")
                return
            try:
                membres, nom_manifeste = backup_manifest.valider_listing_paquet(result.stdout)
            except ValueError as exc:
                echec(str(exc))
                return
            cmd = f"tar -xOf {shlex.quote(entry.path)} -- {shlex.quote(nom_manifeste)}"
            self._ssh.run_async(
                cmd, lambda r: manifeste_lu(r, membres, nom_manifeste)
            )

        def manifeste_lu(result, membres, nom_manifeste):
            manifeste = backup_manifest.lire(result.stdout) if result.exit_code == 0 else None
            if manifeste is None:
                echec(result.stderr.strip() or "Le manifeste embarqué est invalide.")
                return
            try:
                backup_manifest.valider_membres_manifeste(
                    manifeste, membres, nom_manifeste
                )
            except ValueError as exc:
                echec(str(exc))
                return
            if self._vient_du_coffre(entry):
                self._ouvrir_version_coffre(entry, manifeste, echec)
                return
            # Lu sur place quand chaque fichier sait se lire dans son paquet :
            # l'extraire recopiait tout sur le disque système, sans contrôle de
            # place (relecture bêta du 21/12/2026, G3).
            if lisible_sur_place(manifeste, self._sources):
                self._ouvrir_paquet_sur_place(entry, manifeste, echec)
                return
            self._ensure_home(
                lambda home: extraire(home, manifeste, membres)
            )

        def extraire(home, manifeste, membres):
            imports = posixpath.join(home, DOSSIER_TRAVAIL_REL, "imports")
            dossier = posixpath.join(imports, uuid.uuid4().hex)
            try:
                cmd = (build_place_extraction_cmd(entry.path, imports) + " && "
                       + backup_manifest.build_extraire_paquet_cmd(
                           entry.path, dossier, membres))
            except ValueError as exc:
                echec(str(exc))
                return
            self._ssh.run_async(
                cmd, lambda r: extrait(r, dossier, manifeste, membres)
            )

        def extrait(result, dossier, manifeste, membres):
            if result.exit_code != 0:
                echec(result.stderr.strip() or "Impossible d’extraire le paquet.")
                return
            try:
                cmd = backup_manifest.build_verifier_empreintes_cmd(
                    dossier, manifeste["empreintes"]
                )
            except ValueError as exc:
                echec(str(exc))
                return
            self._ssh.run_async(
                cmd, lambda r: verifie(r, dossier, manifeste, membres)
            )

        def verifie(result, dossier, manifeste, membres):
            if result.exit_code != 0:
                echec(result.stderr.strip() or "Les empreintes du paquet sont incorrectes.")
                return
            source = backup_sources.depuis_dict(manifeste["source"])
            if source is None:
                echec("La recette de restauration du paquet est invalide.")
                return
            compte = backup_manifest.compte_postgres(manifeste)
            if compte is not None and pg_accounts.trouver(self._accounts, compte.id) is None:
                self._accounts.append(compte)
            if backup_sources.trouver(self._sources, source.id) is None:
                self._sources.append(source)
            artefacts = backup_manifest.noms_restaurables(manifeste)
            maintenant = datetime.now().timestamp()
            nouveaux = [
                BackupEntry(source.id, nom, posixpath.join(dossier, nom), maintenant, 0)
                for nom in membres if nom in artefacts
            ]
            self._pc_import_files[dossier] = [
                posixpath.join(dossier, nom) for nom in membres
            ]
            self._pc_entries.extend(nouveaux)
            self._entries = nouveaux + self._entries
            self._busy = False
            self._refresh_cibles()
            self._render_entries()
            self._console.append_line("✔ Paquet et empreintes vérifiés.")
            self._console.append_line(
                "→ ses composantes sont maintenant disponibles pour le test ou la restauration"
            )

        self._ssh.run_async(f"tar -tf {shlex.quote(entry.path)}", listing_lu)

    def _ouvrir_paquet_sur_place(self, entry: BackupEntry, manifeste: dict, echec):
        """Suite de `_ouvrir_paquet` pour un paquet de CE serveur : ses fichiers
        restent dans le paquet (aucune seconde copie), relus et comparés à
        leur empreinte avant tout test ou toute restauration. La sauvegarde de
        sécurité va donc dans le dossier de la source, sur le disque de
        sauvegarde, et non plus dans la zone d'import du disque système."""
        source = backup_sources.depuis_dict(manifeste["source"])
        if source is None:
            echec("La recette de restauration du paquet est invalide.")
            return
        compte = backup_manifest.compte_postgres(manifeste)
        if compte is not None and pg_accounts.trouver(self._accounts, compte.id) is None:
            self._accounts.append(compte)
        if backup_sources.trouver(self._sources, source.id) is None:
            self._sources.append(source)
        deja = {e.path for e in self._paquet_entries}
        noms = backup_manifest.noms_restaurables(manifeste)
        fichiers = [
            BackupEntry(entry.category, a["fichier"], posixpath.join(entry.path, a["fichier"]),
                        entry.mtime, 0)
            for a in manifeste["artefacts"] if a["fichier"] in noms
        ]
        nouveaux = [e for e in fichiers if e.path not in deja]
        self._paquet_entries.extend(nouveaux)
        self._entries = nouveaux + self._entries
        self._busy = False
        self._refresh_cibles()
        self._render_entries()
        if fichiers:
            self._reselect(fichiers[0].path)
        self._console.append_line("✔ Paquet ouvert, sans copie supplémentaire.")
        self._console.append_line(
            "→ ses composantes sont dans la liste : choisissez-en une, puis testez-la ou "
            "restaure-la. Son empreinte est vérifiée à ce moment-là.")

    def _ouvrir_version_coffre(self, entry: BackupEntry, manifeste: dict, echec):
        """Suite de `_ouvrir_paquet` pour une version rapatriée : ses fichiers
        restent dans le paquet (aucune seconde copie), ils y sont relus et
        comparés à leur empreinte avant tout test ou toute restauration.
        L'application est déclarée dans les sources, telle que cette version la
        décrit : ses dossiers peuvent différer de ceux d'une autre version."""
        source = backup_sources.depuis_dict(manifeste["source"])
        nom_attendu = backup_manifest.nom_paquet(source.id, str(manifeste.get("horodatage") or ""))
        if entry.filename != nom_attendu or not source.id.startswith("coffre-"):
            echec("Le nom de cette version ne correspond pas à son contenu : elle a "
                  "peut-être été renommée. Rien n'est ouvert.")
            return
        erreurs = backup_sources.valider([source], self._accounts)
        if erreurs:
            echec("L'application décrite par cette version ne peut pas être déclarée ici :\n\n• "
                  + "\n• ".join(erreurs))
            return
        ancienne = backup_sources.trouver(self._sources, source.id)
        if ancienne is not None and ancienne != source and QMessageBox.question(
            self, "Réglages différents",
            f"« {ancienne.libelle or ancienne.id} » est déjà déclarée dans les sources de "
            "sauvegarde, avec d'autres réglages que ceux de cette version (modifiés par vous, ou "
            "venus d'une autre version).\n\nPour ouvrir cette version, ses propres réglages "
            "doivent les remplacer. Continuer ?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            self._busy = False
            self._update_buttons()
            self._console.append_line("Version non ouverte : vos réglages sont inchangés.")
            return
        if ancienne != source:
            # Une autre version de la même application décrivait autre chose :
            # ses fichiers ouverts ne correspondraient plus à la déclaration.
            retirees = {e.path for e in self._paquet_entries if e.category == source.id}
            self._paquet_entries = [e for e in self._paquet_entries if e.path not in retirees]
            self._entries = [e for e in self._entries if e.path not in retirees]
            self._sources = [s for s in self._sources if s.id != source.id] + [source]
            backup_sources.enregistrer(
                backup_sources.backup_sources_json_path(self._config), self._sources)
        deja = {e.path for e in self._paquet_entries}
        noms = backup_manifest.noms_restaurables(manifeste)
        fichiers = [
            BackupEntry(source.id, a["fichier"], posixpath.join(entry.path, a["fichier"]),
                        entry.mtime, 0)
            for a in manifeste["artefacts"] if a["fichier"] in noms
        ]
        nouveaux = [e for e in fichiers if e.path not in deja]
        self._paquet_entries.extend(nouveaux)
        self._entries = nouveaux + self._entries
        self._busy = False
        self._refresh_cibles()
        self._render_entries()
        if fichiers:
            self._reselect(fichiers[0].path)
        self._console.append_line("✔ Version ouverte, sans copie supplémentaire.")
        self._console.append_line(
            "→ ses fichiers sont dans la liste : choisissez-en un, puis testez-le ou restaurez-le. "
            "Son empreinte est vérifiée à ce moment-là.")
        if len(fichiers) > 1:
            self._console.append_line("→ pour tout restaurer : les dossiers d'abord, puis la base.")
        archive, nom_stack = backup_manifest.stack_embarquee(manifeste)
        if archive:
            self._proposer_compose(posixpath.join(entry.path, archive), nom_stack, source)

    def _proposer_compose(self, archive: str, nom_stack: str, source):
        """Compose et .env d'origine, sur demande : ils remplacent les réglages
        actuels de l'application, donc question à part, confirmation à part."""
        nom = source.libelle or source.id
        dossier = posixpath.join(str(self._config.get("stacks_dir")).rstrip("/"), nom_stack)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("Compose et .env")
        box.setText(f"Cette version contient aussi les fichiers compose et .env de « {nom} ». "
                    "Les remettre en place ?")
        box.setInformativeText(
            f"Oui, si l'application n'est plus installée, ou si son dossier {dossier} est "
            "perdu ou abîmé : sans eux, elle ne peut pas redémarrer comme avant.\n\n"
            "Non, si l'application est installée et que seules ses données sont à restaurer.")
        remettre = box.addButton("Les remettre en place…", QMessageBox.AcceptRole)
        garder = box.addButton("Non, seulement les données", QMessageBox.RejectRole)
        box.setDefaultButton(garder)
        box.setEscapeButton(garder)
        box.exec()
        if box.clickedButton() is remettre:
            self._ensure_home(lambda home: self._remettre_compose(home, archive, nom_stack, nom))

    def _remettre_compose(self, home: str, archive: str, nom_stack: str, nom: str):
        stacks_dir = str(self._config.get("stacks_dir")).rstrip("/")
        dossier = posixpath.join(stacks_dir, nom_stack)
        # Le .env contient des mots de passe : dossier privé, retiré à la fin.
        travail = posixpath.join(home, DOSSIER_TRAVAIL_REL, "imports", uuid.uuid4().hex)
        copie = posixpath.join(travail, posixpath.basename(archive))
        cmd_copie = (f"umask 077 && mkdir -p {shlex.quote(travail)} && "
                     + backup_manifest.build_lire_membre_cmd(archive)
                     + f" > {shlex.quote(copie)}")
        cmd_empreinte = backup_manifest.build_verifier_membre_cmd(archive)
        cmd_controle = paquet_app.build_verifier_paquet_cmd([copie], copie, nom_stack)
        cmd_stack = paquet_app.build_deplier_stack_cmd(
            copie, stacks_dir, nom_stack, format_timestamp(datetime.now()))
        cmd_menage = f"rm -f -- {shlex.quote(copie)} && rmdir -- {shlex.quote(travail)}"
        if not confirm_action(
            self, "Remettre compose et .env en place",
            f"Remet dans {dossier} les fichiers compose et .env de cette version. Les fichiers "
            "actuels du même nom sont d'abord copiés à côté (.bak-<date>).\n\n"
            "L'application n'est ni démarrée ni redémarrée, et aucune donnée n'est restaurée.",
            "\n".join([cmd_empreinte, cmd_copie, cmd_controle, cmd_stack, cmd_menage]), danger=True,
        ):
            return
        a_lancer, entree = preparer_sudo(self, cmd_stack, self._ssh)
        if a_lancer is None:
            return

        def fin(erreur):
            if erreur:
                self._afficher_verdict("danger", [
                    f"✖ Compose et .env non remis en place : {erreur}",
                    "Les données n'ont pas été touchées.",
                ])
            else:
                self._afficher_verdict("ok", [
                    f"✔ Compose et .env de « {nom} » remis dans {dossier}.", "",
                    "La suite, dans cet ordre :",
                    "  1. démarrez la stack dans Dockge (ou redémarrez-la) ;",
                    "  2. revenez ici : les fichiers de cette version sont dans la liste, "
                    "restaurez les dossiers, puis la base s'il y en a une.",
                ])
            self._evenement(
                f"Compose et .env de « {nom} » " + ("non remis en place" if erreur else "remis en place"),
                "probleme" if erreur else "reussite", "version rapatriée du coffre hors-site")

        self._run_suite([
            _Etape("Vérification de l'empreinte", cmd_empreinte),
            _Etape("Lecture de compose et .env dans la version rapatriée", cmd_copie),
            _Etape("Contrôle des chemins de l'archive", cmd_controle),
            _Etape("Remise en place de compose et .env", a_lancer, input_data=entree),
            _Etape("Retrait de la copie de travail", cmd_menage, toujours=True),
        ], f"Compose et .env — {nom}", fin)

    def _lancer_test(self):
        if self._busy or not self._require_connected():
            return
        entry = self._selected_entry()
        if entry is None:
            return
        type_ = type_sauvegarde(entry.filename, self._sources)
        if type_ == "paquet":
            self._ouvrir_paquet(entry)
            return
        self._ctx = {"entry": entry, "type": type_, "erreurs": [],
                     "integrite": False, "restauration": None}
        if type_ in ("archive", "archive_hote"):
            self._test_archive(entry, type_)
        elif type_ == "maria":
            self._ensure_home(lambda home: self._test_maria(entry, home))
        elif type_ == "mongo":
            self._ensure_home(lambda home: self._test_mongo(entry, home))
        elif type_ == "redis":
            self._ensure_home(lambda home: self._test_redis(entry, home))
        elif type_ == "influx":
            self._ensure_home(lambda home: self._test_influx(entry, home))
        else:
            self._ensure_home(lambda home: self._test_postgres(entry, type_, home))

    def _lancer_test_complet(self):
        """Copie de l'application démarrée avec le paquet choisi (voir
        modules/restauration_essai.py). Importé ici : ce module-là importe
        celui-ci."""
        entry = self._selected_entry()
        if entry is None or type_sauvegarde(entry.filename, self._sources) != "paquet":
            return
        from modules import restauration_essai
        restauration_essai.lancer(self, entry)

    # ---- test d'une archive (lecture seule, aucune stack montée) ----
    def _test_archive(self, entry, type_):
        ctx = self._ctx
        source = backup_sources.trouver(
            self._sources, id_source_depuis_nom(entry.filename)
        )
        nextcloud_ish = (
            type_ == "archive" and source is not None
            and source.maintenance == "nextcloud_occ"
        )
        etapes = [
            _Etape(
                "Contrôle d'intégrité (gzip -t)",
                build_verif_integrite_cmd(entry.path, type_),
                longue=True,
                pourquoi="Ce contrôle relit l'archive en entier : il détecte une "
                         "sauvegarde tronquée ou corrompue.",
                traiter=lambda out, c: c.update(integrite=True) or None,
            ),
            _Etape(
                "Liste du contenu (tar tzf)",
                build_liste_archive_cmd(entry.path),
                timeout=6 * 3600,      # l'archive est lue en entier
                pourquoi="Lister toute l'archive prouve qu'elle se lit de bout en bout.",
                traiter=lambda out, c: self._traiter_listing(out, c, source),
            ),
        ]
        membre = (contenu_nextcloud_attendu(source.archive)[1]
                  if nextcloud_ish and source.archive is not None else "")
        if membre:
            etapes.append(_Etape(
                "Version Nextcloud de l'archive",
                build_lire_version_nextcloud_cmd(entry.path, membre),
                timeout=6 * 3600,      # l'archive est lue en entier
                pourquoi="Lue dans config.php SANS extraction sur disque : une "
                         "restauration ne marche que dans la même version majeure.",
                traiter=self._traiter_version,
            ))
        self._run_suite(etapes, f"Test de restauration — {entry.filename}",
                        lambda echec: self._fin_test(echec))

    def _traiter_listing(self, listing, ctx, source):
        """`source` : la source d'origine (registre), pour savoir QUOI attendre.

        Une archive conteneur (`source.archive`) est contrôlée contre ses
        propres chemins archivés — la Nextcloud historique garde EXACTEMENT
        `config/config.php` + `data/` (comportement inchangé). Une archive
        hôte (`archive_hote`, ex. « configuration ») n'a pas ce contrôle :
        ses chemins ne sont pas des entrées de premier niveau du tar.
        """
        nb = len([l for l in listing.splitlines() if l.strip()])
        self._console.append_line(f"… {nb} entrées listées")
        if source is not None and source.archive is not None:
            if source.maintenance == "nextcloud_occ":
                attendus, membre = contenu_nextcloud_attendu(source.archive)
                if not membre:
                    self._console.append_line(
                        "… config.php ne fait pas partie de cette sauvegarde : version "
                        "Nextcloud non contrôlée")
            else:
                attendus = shlex.split(source.archive.chemins or "config data")
            ok, manquants = verifier_contenu_archive(listing, attendus)
            if not ok:
                ctx["erreurs"].append(
                    "chemins clés absents de l'archive : " + ", ".join(manquants)
                )
        return None

    def _traiter_version(self, texte, ctx):
        version = parser_version_nextcloud(texte)
        if version:
            self._console.append_line(f"… version Nextcloud archivée : {version}")
            ctx["version"] = version
        else:
            ctx["erreurs"].append("version illisible dans config/config.php")
        return None

    # ---- test d'un dump dans le bac à sable Postgres ----
    def _test_postgres(self, entry, type_, home):
        # La cible ne sert ici qu'à DÉTECTER l'image Postgres de prod : rien de
        # prod n'est touché par le test.
        source, _compte, refus = self._cible_postgres()
        ts = format_timestamp(datetime.now())
        projet = nom_projet_test(ts)
        dossier = posixpath.join(home, DOSSIER_TRAVAIL_REL, ts)
        compose_path = posixpath.join(dossier, "compose.yaml")
        cont = conteneur_test(projet)
        ctx = self._ctx
        ctx.update(projet=projet, dossier=dossier, compose=compose_path, cont=cont)

        image_conf = str(self._config.get("restore_pg_image")).strip()
        garder = bool(self._config.get("restore_test_keep"))

        etapes: list[_Etape] = [
            _Etape(
                "Contrôle d'intégrité",
                build_verif_integrite_cmd(entry.path, type_),
                longue=True,
                pourquoi="Ce contrôle relit la sauvegarde en entier : il détecte un "
                         "fichier tronqué ou corrompu AVANT de monter quoi que ce soit.",
                traiter=lambda out, c: c.update(integrite=True) or None,
            ),
            _Etape(
                "Place disque",
                "df -h /var/lib/docker",
                pourquoi="La restauration de test consomme l'équivalent du volume des "
                         "données dans /var/lib/docker : vérifiez qu'il reste large.",
                traiter=lambda out, c: (self._console.append_line(out.rstrip()) or None),
            ),
        ]
        if image_conf:
            ctx["image"] = image_conf
        else:
            if source is None:
                show_error(self, "Cible Postgres",
                           (refus or "Aucune source avec une base Postgres.")
                           + "\n\nSans elle, impossible de détecter l'image de "
                             "prod du bac à sable : complétez la source (page "
                             "Sauvegardes) ou renseignez « restore_pg_image ».")
                return
            etapes.append(_Etape(
                "Image Postgres de production",
                "docker inspect --format '{{.Config.Image}}' "
                + shlex.quote(source.base.conteneur),
                pourquoi="On restaure dans la MÊME version majeure : un dump ne se "
                         "restaure pas forcément dans une version différente.",
                traiter=self._traiter_image,
            ))
        etapes += [
            _Etape("Dossier de travail", preparer=lambda c: f"mkdir -p {shlex.quote(c['dossier'])}"),
            _Etape(
                "Écriture du compose de test",
                preparer=lambda c: f"cat > {shlex.quote(c['compose'])}",
                preparer_input=lambda c: generer_compose_test(c["image"]),
            ),
            _Etape(
                "Démarrage de la stack temporaire",
                preparer=lambda c: build_up_cmd(c["projet"], c["compose"]),
                pourquoi="Stack ISOLÉE : aucun port publié, volumes propres au projet "
                         "— rien de commun avec la production.",
            ),
            _Etape(
                "Attente de Postgres (pg_isready, 60 s max)",
                # Boucle bornée CÔTÉ SERVEUR (aucune attente dans le thread UI).
                preparer=lambda c: (
                    "n=0; until " + build_pg_isready_cmd(c["cont"])
                    + "; do n=$((n+1)); [ $n -ge 30 ] && exit 1; sleep 2; done"
                ),
                pourquoi="Le conteneur met quelques secondes à accepter les "
                         "connexions ; au-delà de 60 s, il ne démarre pas.",
                timeout=90,
            ),
        ]
        if type_ == "dumpall":
            etapes.append(_Etape(
                "Restauration dans le bac à sable (psql)",
                preparer=lambda c: build_psql_load_cmd(entry.path, c["cont"]),
                pourquoi="Le dump global recrée bases ET rôles dans le Postgres jetable.",
                longue=True,
                traiter=lambda out, c: c.update(restauration=True) or None,
            ))
        else:
            base = base_du_dump(entry.filename) or "restauration"
            ctx["base"] = base
            etapes += [
                _Etape("Création de la base",
                       preparer=lambda c: build_createdb_cmd(c["cont"], c["base"])),
                _Etape(
                    "Restauration dans le bac à sable (pg_restore)",
                    preparer=lambda c: build_pg_restore_cmd(entry.path, c["cont"], c["base"]),
                    longue=True,
                    traiter=lambda out, c: c.update(restauration=True) or None,
                ),
            ]
        etapes += [
            _Etape(
                "Contrôle : bases et tailles",
                preparer=lambda c: (
                    f"docker exec {shlex.quote(c['cont'])} psql -U postgres -At -F '|' -c "
                    + shlex.quote("SELECT datname, pg_size_pretty(pg_database_size(datname)) "
                                  "FROM pg_database WHERE NOT datistemplate;")
                ),
                traiter=self._traiter_bases,
            ),
            _Etape(
                "Contrôle : nombre de tables",
                preparer=lambda c: (
                    f"docker exec {shlex.quote(c['cont'])} psql -U postgres -Atc "
                    + shlex.quote("SELECT count(*) FROM pg_tables WHERE schemaname NOT IN "
                                  "('pg_catalog','information_schema');")
                ),
                traiter=self._traiter_tables,
            ),
        ]
        if not garder:
            etapes += [
                _Etape(
                    "Démontage de la stack de test",
                    preparer=lambda c: build_teardown_cmd(c["projet"]),
                    pourquoi="down -v : conteneur, réseau et volume du projet de test "
                             "sont détruits (garde du préfixe vérifiée).",
                    toujours=True,
                ),
                _Etape(
                    "Nettoyage des fichiers de travail",
                    preparer=lambda c: (
                        f"rm -f -- {shlex.quote(c['compose'])}; "
                        f"rmdir -- {shlex.quote(c['dossier'])} 2>/dev/null; true"
                    ),
                    toujours=True,
                ),
            ]
        else:
            etapes.append(_Etape(
                "Stack de test conservée (réglage restore_test_keep)",
                pourquoi="Pensez à la démonter vous-même une fois le débogage fini.",
                toujours=True,
            ))

        self._run_suite(etapes, f"Test de restauration — {entry.filename}",
                        lambda echec: self._fin_test(echec))

    # ---- test d'un dump MariaDB dans le bac à sable (brique 49, jumeau réduit) ----
    def _test_maria(self, entry, home):
        source, refus = self._cible_maria()
        ts = format_timestamp(datetime.now())
        projet = nom_projet_test(ts)
        dossier = posixpath.join(home, DOSSIER_TRAVAIL_REL, ts)
        compose_path = posixpath.join(dossier, "compose.yaml")
        cont = conteneur_test(projet, _SERVICE_TEST_MARIA)
        ctx = self._ctx
        ctx.update(projet=projet, dossier=dossier, compose=compose_path, cont=cont)

        image_conf = str(self._config.get("restore_maria_image")).strip()
        garder = bool(self._config.get("restore_test_keep"))

        etapes: list[_Etape] = [
            _Etape(
                "Contrôle d'intégrité",
                build_verif_integrite_cmd(entry.path, "maria"),
                longue=True,
                pourquoi="Ce contrôle relit la sauvegarde en entier : il détecte un "
                         "fichier tronqué ou corrompu AVANT de monter quoi que ce soit.",
                traiter=lambda out, c: c.update(integrite=True) or None,
            ),
            _Etape(
                "Place disque",
                "df -h /var/lib/docker",
                pourquoi="La restauration de test consomme l'équivalent du volume des "
                         "données dans /var/lib/docker : vérifiez qu'il reste large.",
                traiter=lambda out, c: (self._console.append_line(out.rstrip()) or None),
            ),
        ]
        if image_conf:
            ctx["image"] = image_conf
        else:
            if source is None:
                show_error(self, "Cible MariaDB",
                           (refus or "Aucune source avec une base MariaDB.")
                           + "\n\nSans elle, impossible de détecter l'image de "
                             "prod du bac à sable : complétez la source (page "
                             "Sauvegardes) ou renseignez « restore_maria_image ».")
                return
            etapes.append(_Etape(
                "Image MariaDB de production",
                "docker inspect --format '{{.Config.Image}}' "
                + shlex.quote(source.base_maria.conteneur),
                pourquoi="On restaure dans la MÊME version majeure : un dump ne se "
                         "restaure pas forcément dans une version différente.",
                traiter=self._traiter_image,
            ))
        etapes += [
            _Etape("Dossier de travail", preparer=lambda c: f"mkdir -p {shlex.quote(c['dossier'])}"),
            _Etape(
                "Écriture du compose de test",
                preparer=lambda c: f"cat > {shlex.quote(c['compose'])}",
                preparer_input=lambda c: generer_compose_test_maria(c["image"]),
            ),
            _Etape(
                "Démarrage de la stack temporaire",
                preparer=lambda c: build_up_cmd(c["projet"], c["compose"]),
                pourquoi="Stack ISOLÉE : aucun port publié, volumes propres au projet "
                         "— rien de commun avec la production.",
            ),
            _Etape(
                "Attente de MariaDB (ping, 60 s max)",
                preparer=lambda c: (
                    "n=0; until " + build_mariadb_isready_cmd(c["cont"])
                    + "; do n=$((n+1)); [ $n -ge 30 ] && exit 1; sleep 2; done"
                ),
                pourquoi="Le conteneur met quelques secondes à accepter les "
                         "connexions ; au-delà de 60 s, il ne démarre pas.",
                timeout=90,
            ),
            _Etape(
                "Restauration dans le bac à sable (mariadb)",
                preparer=lambda c: build_mariadb_load_cmd(entry.path, c["cont"]),
                pourquoi="Le dump --all-databases recrée bases ET tables dans le "
                         "MariaDB jetable.",
                longue=True,
                traiter=lambda out, c: c.update(restauration=True) or None,
            ),
            _Etape(
                "Contrôle : bases et tailles",
                preparer=lambda c: (
                    f"docker exec {shlex.quote(c['cont'])} mariadb -uroot -N -e "
                    + shlex.quote(
                        "SELECT CONCAT(table_schema,'|',"
                        "ROUND(SUM(data_length+index_length)/1024/1024,1),' MB') "
                        "FROM information_schema.tables WHERE table_schema NOT IN "
                        "('mysql','information_schema','performance_schema','sys') "
                        "GROUP BY table_schema;"
                    )
                ),
                traiter=self._traiter_bases,
            ),
            _Etape(
                "Contrôle : nombre de tables",
                preparer=lambda c: (
                    f"docker exec {shlex.quote(c['cont'])} mariadb -uroot -N -e "
                    + shlex.quote(
                        "SELECT count(*) FROM information_schema.tables WHERE "
                        "table_schema NOT IN "
                        "('mysql','information_schema','performance_schema','sys');"
                    )
                ),
                traiter=self._traiter_tables,
            ),
        ]
        if not garder:
            etapes += [
                _Etape(
                    "Démontage de la stack de test",
                    preparer=lambda c: build_teardown_cmd(c["projet"]),
                    pourquoi="down -v : conteneur, réseau et volume du projet de test "
                             "sont détruits (garde du préfixe vérifiée).",
                    toujours=True,
                ),
                _Etape(
                    "Nettoyage des fichiers de travail",
                    preparer=lambda c: (
                        f"rm -f -- {shlex.quote(c['compose'])}; "
                        f"rmdir -- {shlex.quote(c['dossier'])} 2>/dev/null; true"
                    ),
                    toujours=True,
                ),
            ]
        else:
            etapes.append(_Etape(
                "Stack de test conservée (réglage restore_test_keep)",
                pourquoi="Pensez à la démonter vous-même une fois le débogage fini.",
                toujours=True,
            ))

        self._run_suite(etapes, f"Test de restauration — {entry.filename}",
                        lambda echec: self._fin_test(echec))

    # ---- test d'un dump MongoDB dans le bac à sable (brique 58, jumeau réduit) ----
    def _test_mongo(self, entry, home):
        source, refus = self._cible_mongo()
        ts = format_timestamp(datetime.now())
        projet = nom_projet_test(ts)
        dossier = posixpath.join(home, DOSSIER_TRAVAIL_REL, ts)
        compose_path = posixpath.join(dossier, "compose.yaml")
        cont = conteneur_test(projet, _SERVICE_TEST_MONGO)
        ctx = self._ctx
        ctx.update(projet=projet, dossier=dossier, compose=compose_path, cont=cont)

        image_conf = str(self._config.get("restore_mongo_image")).strip()
        garder = bool(self._config.get("restore_test_keep"))

        etapes: list[_Etape] = [
            _Etape(
                "Contrôle d'intégrité",
                build_verif_integrite_cmd(entry.path, "mongo"),
                longue=True,
                pourquoi="Ce contrôle relit la sauvegarde en entier : il détecte un "
                         "fichier tronqué ou corrompu AVANT de monter quoi que ce soit.",
                traiter=lambda out, c: c.update(integrite=True) or None,
            ),
            _Etape(
                "Place disque",
                "df -h /var/lib/docker",
                pourquoi="La restauration de test consomme l'équivalent du volume des "
                         "données dans /var/lib/docker : vérifiez qu'il reste large.",
                traiter=lambda out, c: (self._console.append_line(out.rstrip()) or None),
            ),
        ]
        if image_conf:
            ctx["image"] = image_conf
        else:
            if source is None:
                show_error(self, "Cible MongoDB",
                           (refus or "Aucune source avec une base MongoDB.")
                           + "\n\nSans elle, impossible de détecter l'image de "
                             "prod du bac à sable : complétez la source (page "
                             "Sauvegardes) ou renseignez « restore_mongo_image ».")
                return
            etapes.append(_Etape(
                "Image MongoDB de production",
                "docker inspect --format '{{.Config.Image}}' "
                + shlex.quote(source.base_mongo.conteneur),
                pourquoi="On restaure dans la MÊME version majeure : un dump ne se "
                         "restaure pas forcément dans une version différente.",
                traiter=self._traiter_image,
            ))
        etapes += [
            _Etape("Dossier de travail", preparer=lambda c: f"mkdir -p {shlex.quote(c['dossier'])}"),
            _Etape(
                "Écriture du compose de test",
                preparer=lambda c: f"cat > {shlex.quote(c['compose'])}",
                preparer_input=lambda c: generer_compose_test_mongo(c["image"]),
            ),
            _Etape(
                "Démarrage de la stack temporaire",
                preparer=lambda c: build_up_cmd(c["projet"], c["compose"]),
                pourquoi="Stack ISOLÉE : aucun port publié, volumes propres au projet "
                         "— rien de commun avec la production.",
            ),
            _Etape(
                "Attente de MongoDB (ping, 60 s max)",
                preparer=lambda c: (
                    "n=0; until " + build_mongo_isready_cmd(c["cont"])
                    + "; do n=$((n+1)); [ $n -ge 30 ] && exit 1; sleep 2; done"
                ),
                pourquoi="Le conteneur met quelques secondes à accepter les "
                         "connexions ; au-delà de 60 s, il ne démarre pas.",
                timeout=90,
            ),
            _Etape(
                "Restauration dans le bac à sable (mongorestore)",
                preparer=lambda c: build_mongo_load_cmd(entry.path, c["cont"]),
                pourquoi="L'archive --gzip recrée toutes les bases dans le MongoDB jetable.",
                longue=True,
                traiter=lambda out, c: c.update(restauration=True) or None,
            ),
            _Etape(
                "Contrôle : bases restaurées",
                preparer=lambda c: build_mongo_bases_cmd(c["cont"]),
                traiter=self._traiter_mongo_bases,
            ),
        ]
        if not garder:
            etapes += [
                _Etape(
                    "Démontage de la stack de test",
                    preparer=lambda c: build_teardown_cmd(c["projet"]),
                    pourquoi="down -v : conteneur, réseau et volume du projet de test "
                             "sont détruits (garde du préfixe vérifiée).",
                    toujours=True,
                ),
                _Etape(
                    "Nettoyage des fichiers de travail",
                    preparer=lambda c: (
                        f"rm -f -- {shlex.quote(c['compose'])}; "
                        f"rmdir -- {shlex.quote(c['dossier'])} 2>/dev/null; true"
                    ),
                    toujours=True,
                ),
            ]
        else:
            etapes.append(_Etape(
                "Stack de test conservée (réglage restore_test_keep)",
                pourquoi="Pensez à la démonter vous-même une fois le débogage fini.",
                toujours=True,
            ))

        self._run_suite(etapes, f"Test de restauration — {entry.filename}",
                        lambda echec: self._fin_test(echec))

    # ---- test d'un dump Redis dans le bac à sable (brique 58) ----
    def _test_redis(self, entry, home):
        source, refus = self._cible_redis()
        ts = format_timestamp(datetime.now())
        projet = nom_projet_test(ts)
        dossier = posixpath.join(home, DOSSIER_TRAVAIL_REL, ts)
        compose_path = posixpath.join(dossier, "compose.yaml")
        cont = conteneur_test(projet, _SERVICE_TEST_REDIS)
        ctx = self._ctx
        ctx.update(projet=projet, dossier=dossier, compose=compose_path, cont=cont)

        image_conf = str(self._config.get("restore_redis_image")).strip()
        garder = bool(self._config.get("restore_test_keep"))
        chemin_rdb = source.base_redis.chemin_rdb if source is not None else "/data/dump.rdb"

        etapes: list[_Etape] = [
            _Etape(
                "Contrôle d'intégrité",
                build_verif_integrite_cmd(entry.path, "redis"),
                longue=True,
                pourquoi="Ce contrôle relit la sauvegarde en entier : il détecte un "
                         "fichier tronqué ou corrompu AVANT de monter quoi que ce soit.",
                traiter=lambda out, c: c.update(integrite=True) or None,
            ),
            _Etape(
                "Place disque",
                "df -h /var/lib/docker",
                pourquoi="La restauration de test consomme l'équivalent du volume des "
                         "données dans /var/lib/docker : vérifiez qu'il reste large.",
                traiter=lambda out, c: (self._console.append_line(out.rstrip()) or None),
            ),
        ]
        if image_conf:
            ctx["image"] = image_conf
        else:
            if source is None:
                show_error(self, "Cible Redis",
                           (refus or "Aucune source avec une base Redis.")
                           + "\n\nSans elle, impossible de détecter l'image de "
                             "prod du bac à sable : complétez la source (page "
                             "Sauvegardes) ou renseignez « restore_redis_image ».")
                return
            etapes.append(_Etape(
                "Image Redis de production",
                "docker inspect --format '{{.Config.Image}}' "
                + shlex.quote(source.base_redis.conteneur),
                pourquoi="On restaure dans la MÊME version majeure : un RDB ne se "
                         "recharge pas forcément dans une version différente.",
                traiter=self._traiter_image,
            ))
        etapes += [
            _Etape("Dossier de travail", preparer=lambda c: f"mkdir -p {shlex.quote(c['dossier'])}"),
            _Etape(
                "Écriture du compose de test",
                preparer=lambda c: f"cat > {shlex.quote(c['compose'])}",
                preparer_input=lambda c: generer_compose_test_redis(c["image"]),
            ),
            _Etape(
                "Démarrage de la stack temporaire",
                preparer=lambda c: build_up_cmd(c["projet"], c["compose"]),
                pourquoi="Stack ISOLÉE : aucun port publié, volumes propres au projet "
                         "— rien de commun avec la production.",
            ),
            _Etape(
                "Attente de Redis (ping, 60 s max)",
                preparer=lambda c: (
                    "n=0; until " + build_redis_isready_cmd(c["cont"])
                    + "; do n=$((n+1)); [ $n -ge 30 ] && exit 1; sleep 2; done"
                ),
                pourquoi="Le conteneur met quelques secondes à accepter les "
                         "connexions ; au-delà de 60 s, il ne démarre pas.",
                timeout=90,
            ),
            _Etape(
                "Écriture du RDB dans le bac à sable",
                preparer=lambda c: build_redis_load_cmd(entry.path, c["cont"], chemin_rdb),
                pourquoi="Redis ne relit son fichier RDB qu'AU DÉMARRAGE : on écrase "
                         "le fichier PUIS on redémarre le conteneur pour le charger.",
                longue=True,
            ),
            _Etape(
                "Redémarrage du conteneur (chargement du RDB)",
                preparer=lambda c: build_redis_restart_cmd(c["cont"]),
            ),
            _Etape(
                "Attente de Redis après redémarrage (ping, 60 s max)",
                preparer=lambda c: (
                    "n=0; until " + build_redis_isready_cmd(c["cont"])
                    + "; do n=$((n+1)); [ $n -ge 30 ] && exit 1; sleep 2; done"
                ),
                pourquoi="Si le RDB était corrompu, Redis refuse de démarrer avec — "
                         "cette attente est donc AUSSI la preuve que le chargement a marché.",
                traiter=lambda out, c: c.update(restauration=True) or None,
                timeout=90,
            ),
            _Etape(
                "Contrôle : clés chargées",
                preparer=lambda c: build_redis_dbsize_cmd(c["cont"]),
                traiter=self._traiter_redis_dbsize,
            ),
        ]
        if not garder:
            etapes += [
                _Etape(
                    "Démontage de la stack de test",
                    preparer=lambda c: build_teardown_cmd(c["projet"]),
                    pourquoi="down -v : conteneur, réseau et volume du projet de test "
                             "sont détruits (garde du préfixe vérifiée).",
                    toujours=True,
                ),
                _Etape(
                    "Nettoyage des fichiers de travail",
                    preparer=lambda c: (
                        f"rm -f -- {shlex.quote(c['compose'])}; "
                        f"rmdir -- {shlex.quote(c['dossier'])} 2>/dev/null; true"
                    ),
                    toujours=True,
                ),
            ]
        else:
            etapes.append(_Etape(
                "Stack de test conservée (réglage restore_test_keep)",
                pourquoi="Pensez à la démonter vous-même une fois le débogage fini.",
                toujours=True,
            ))

        self._run_suite(etapes, f"Test de restauration — {entry.filename}",
                        lambda echec: self._fin_test(echec))

    # ---- test d'un dump InfluxDB dans le bac à sable (brique 58) ----
    def _test_influx(self, entry, home):
        source, refus = self._cible_influx()
        ts = format_timestamp(datetime.now())
        projet = nom_projet_test(ts)
        dossier = posixpath.join(home, DOSSIER_TRAVAIL_REL, ts)
        compose_path = posixpath.join(dossier, "compose.yaml")
        cont = conteneur_test(projet, _SERVICE_TEST_INFLUX)
        ctx = self._ctx
        ctx.update(projet=projet, dossier=dossier, compose=compose_path, cont=cont)

        image_conf = str(self._config.get("restore_influx_image")).strip()
        garder = bool(self._config.get("restore_test_keep"))

        etapes: list[_Etape] = [
            _Etape(
                "Contrôle d'intégrité",
                build_verif_integrite_cmd(entry.path, "influx"),
                longue=True,
                pourquoi="Ce contrôle relit la sauvegarde en entier : il détecte un "
                         "fichier tronqué ou corrompu AVANT de monter quoi que ce soit.",
                traiter=lambda out, c: c.update(integrite=True) or None,
            ),
            _Etape(
                "Place disque",
                "df -h /var/lib/docker",
                pourquoi="La restauration de test consomme l'équivalent du volume des "
                         "données dans /var/lib/docker : vérifiez qu'il reste large.",
                traiter=lambda out, c: (self._console.append_line(out.rstrip()) or None),
            ),
        ]
        if image_conf:
            ctx["image"] = image_conf
        else:
            if source is None:
                show_error(self, "Cible InfluxDB",
                           (refus or "Aucune source avec une base InfluxDB.")
                           + "\n\nSans elle, impossible de détecter l'image de "
                             "prod du bac à sable : complétez la source (page "
                             "Sauvegardes) ou renseignez « restore_influx_image ».")
                return
            etapes.append(_Etape(
                "Image InfluxDB de production",
                "docker inspect --format '{{.Config.Image}}' "
                + shlex.quote(source.base_influx.conteneur),
                pourquoi="On restaure dans la MÊME version majeure : une sauvegarde "
                         "ne se restaure pas forcément dans une version différente.",
                traiter=self._traiter_image,
            ))
        etapes += [
            _Etape("Dossier de travail", preparer=lambda c: f"mkdir -p {shlex.quote(c['dossier'])}"),
            _Etape(
                "Écriture du compose de test",
                preparer=lambda c: f"cat > {shlex.quote(c['compose'])}",
                preparer_input=lambda c: generer_compose_test_influx(c["image"]),
            ),
            _Etape(
                "Démarrage de la stack temporaire",
                preparer=lambda c: build_up_cmd(c["projet"], c["compose"]),
                pourquoi="Stack ISOLÉE : aucun port publié, volumes propres au projet "
                         "— rien de commun avec la production.",
            ),
            _Etape(
                "Attente d'InfluxDB (ping, 60 s max)",
                preparer=lambda c: (
                    "n=0; until " + build_influx_isready_cmd(c["cont"])
                    + "; do n=$((n+1)); [ $n -ge 30 ] && exit 1; sleep 2; done"
                ),
                pourquoi="Le conteneur met quelques secondes à accepter les "
                         "connexions ; au-delà de 60 s, il ne démarre pas.",
                timeout=90,
            ),
            _Etape(
                "Restauration dans le bac à sable (influx restore)",
                preparer=lambda c: build_influx_load_cmd(entry.path, c["cont"]),
                pourquoi="L'archive est dépliée DANS le conteneur puis rejouée avec "
                         "« influx restore » — bac à sable non provisionné, donc "
                         "sans jeton.",
                longue=True,
                traiter=lambda out, c: c.update(
                    restauration=True,
                    detail="sauvegarde décompressée et restaurée (influx restore)",
                ) or None,
            ),
        ]
        if not garder:
            etapes += [
                _Etape(
                    "Démontage de la stack de test",
                    preparer=lambda c: build_teardown_cmd(c["projet"]),
                    pourquoi="down -v : conteneur, réseau et volume du projet de test "
                             "sont détruits (garde du préfixe vérifiée).",
                    toujours=True,
                ),
                _Etape(
                    "Nettoyage des fichiers de travail",
                    preparer=lambda c: (
                        f"rm -f -- {shlex.quote(c['compose'])}; "
                        f"rmdir -- {shlex.quote(c['dossier'])} 2>/dev/null; true"
                    ),
                    toujours=True,
                ),
            ]
        else:
            etapes.append(_Etape(
                "Stack de test conservée (réglage restore_test_keep)",
                pourquoi="Pensez à la démonter vous-même une fois le débogage fini.",
                toujours=True,
            ))

        self._run_suite(etapes, f"Test de restauration — {entry.filename}",
                        lambda echec: self._fin_test(echec))

    def _traiter_mongo_bases(self, out, ctx):
        try:
            n = int(out.strip().splitlines()[0])
        except (ValueError, IndexError):
            n = 0
        ctx["bases"] = n
        ctx["detail"] = f"{n} base(s) MongoDB restaurée(s)"
        self._console.append_line(f"… {n} base(s) restaurée(s)")
        return None

    def _traiter_redis_dbsize(self, out, ctx):
        try:
            n = int(out.strip().splitlines()[0])
        except (ValueError, IndexError):
            n = 0
        ctx["detail"] = f"{n} clé(s) restaurée(s) (redis-cli DBSIZE)"
        self._console.append_line(f"… {n} clé(s) en base après restauration")
        return None

    def _traiter_image(self, out, ctx):
        image = out.strip().splitlines()[0] if out.strip() else ""
        if not image:
            return "image de production introuvable (conteneur arrêté ?)"
        ctx["image"] = image
        self._console.append_line(f"… image détectée : {image}")
        return None

    def _traiter_bases(self, out, ctx):
        lignes = [l for l in out.splitlines() if l.strip()]
        ctx["bases"] = len(lignes)
        total = ""
        self._console.append_line("… bases restaurées :")
        for ligne in lignes:
            nom, _, taille = ligne.partition("|")
            self._console.append_line(f"    {nom:<24} {taille}")
            total = taille
        ctx["taille"] = total
        return None

    def _traiter_tables(self, out, ctx):
        try:
            ctx["tables"] = int(out.strip().splitlines()[0])
        except (ValueError, IndexError):
            ctx["tables"] = 0
        self._console.append_line(f"… {ctx['tables']} table(s) au total")
        return None

    def _fin_test(self, echec):
        ctx = self._ctx
        if echec:
            ctx["erreurs"].append(echec)
            if ctx.get("restauration") is None and ctx.get("integrite"):
                ctx["restauration"] = False
        niveau, texte = verdict_test(ctx)
        self._afficher_verdict(niveau, [texte])
        self._console.append_line("")
        self._console.append_line(texte)
        entry = ctx.get("entry")
        nom = getattr(entry, "filename", "") or "sauvegarde"
        self._evenement(
            f"Test de restauration : {nom}",
            "reussite" if niveau == "ok" else "probleme",
            "sauvegarde restaurable (test technique)" if niveau == "ok"
            else "verdict défavorable — voir la page Restauration",
        )

    # ============================================ RESTAURATION RÉELLE
    def _lancer_restauration(self):
        if self._busy or not self._require_connected():
            return
        entry = self._selected_entry()
        if entry is None:
            return
        type_ = type_sauvegarde(entry.filename, self._sources)
        if type_ == "archive_hote":
            self._restaurer_config(entry)
            return
        destination = self._destination()
        ts = format_timestamp(datetime.now())
        self._ctx = {"entry": entry, "type": type_, "erreurs": [], "integrite": False}
        conteneurs_clients: list[str] = []
        conteneur_a_froid = ""   # archive `mode="arret"` : arrêté pendant tout le geste
        # Nextcloud mis en maintenance : CELUI de la source, pas forcément
        # l'instance de la configuration (relecture bêta F1).
        conteneur_occ = ""
        # Un artefact importé du PC vit volontairement dans une zone privée sous
        # $HOME. Son filet de sécurité doit rester dans cette zone inscriptible :
        # la destination générale peut être un montage appartenant à root et un
        # `mkdir` y échouerait avant même la restauration.
        dossier_securite_import = (
            posixpath.dirname(entry.path) if entry in self._pc_entries else ""
        )

        def chemin_securite(source_id: str) -> str:
            return chemin_sauvegarde_securite(
                destination.dir, source_id, type_, ts,
                import_path=entry.path if dossier_securite_import else "",
            )

        # Cible + commandes exactes, décidées AVANT toute confirmation.
        if type_ == "archive":
            id_source = id_source_depuis_nom(entry.filename)
            source = backup_sources.trouver(self._sources, id_source)
            if source is None or source.archive is None:
                show_error(self, "Source introuvable",
                           f"Aucune source « {id_source} » dans le registre (page "
                           f"Sauvegardes) : impossible de savoir où restaurer "
                           f"« {entry.filename} ».")
                return
            conteneur = source.archive.conteneur
            base_archive = source.archive.base
            chemins = shlex.split(source.archive.chemins or "config data")
            use_occ_flag = source.maintenance == "nextcloud_occ"
            conteneur_occ = conteneur if use_occ_flag else ""
            cible_txt = f"les fichiers du conteneur « {conteneur} » ({base_archive})"
            securite = chemin_securite(source.id)
            if source.archive.mode == "arret":
                # À froid : le conteneur est arrêté AVANT le filet (étape
                # dédiée plus bas) et le reste jusqu'après la restauration —
                # personne n'écrit entre les deux, et le filet garde les xattrs.
                conteneur_a_froid = conteneur
                cmd_securite = build_securite_cmd(
                    build_tar_volumes_flux_cmd(conteneur, chemins, base_archive)
                    + f" > {shlex.quote(securite)}",
                    securite,
                )
            else:
                cmd_securite = build_securite_cmd(
                    build_nextcloud_tar_cmd(conteneur, chemins, securite, base_archive),
                    securite,
                )
            cmd_restore = build_restore_archive_source_cmd(entry.path, source.archive)
            cible_checklist = "fichiers"
        elif type_ == "maria":
            use_occ_flag = False
            source, refus = self._cible_maria()
            if refus:
                show_error(self, "Cible MariaDB", refus)
                return
            cont = source.base_maria.conteneur
            conteneurs_clients = [
                nom for nom in backup_sources.conteneurs_requis(source) if nom != cont
            ]
            user = source.base_maria.user or "root"
            env = source.base_maria.mdp_env or ""
            securite = chemin_securite(source.id)
            cmd_securite = build_securite_cmd(
                build_mariadb_dump_stream_cmd(cont, user=user, password_env=env),
                securite, flux=True,
            )
            cible_txt = f"TOUTES les bases du conteneur « {cont} »"
            cmd_restore = build_restore_maria_reel_cmd(entry.path, cont, user, env)
            cible_checklist = "base"
        elif type_ == "mongo":
            use_occ_flag = False
            source, refus = self._cible_mongo()
            if refus:
                show_error(self, "Cible MongoDB", refus)
                return
            spec = source.base_mongo
            conteneurs_clients = [
                nom for nom in backup_sources.conteneurs_requis(source)
                if nom != spec.conteneur
            ]
            securite = chemin_securite(source.id)
            cmd_securite = build_securite_cmd(
                build_autre_base_dump_cmd("mongo", spec, securite), securite
            )
            cible_txt = f"TOUTES les bases du conteneur « {spec.conteneur} »"
            cmd_restore = build_restore_mongo_reel_cmd(
                entry.path, spec.conteneur, spec.user, spec.mdp_env, spec.auth_db
            )
            cible_checklist = "base"
        elif type_ == "redis":
            use_occ_flag = False
            source, refus = self._cible_redis()
            if refus:
                show_error(self, "Cible Redis", refus)
                return
            spec = source.base_redis
            conteneurs_clients = [
                nom for nom in backup_sources.conteneurs_requis(source)
                if nom != spec.conteneur
            ]
            securite = chemin_securite(source.id)
            cmd_securite = build_securite_cmd(
                build_autre_base_dump_cmd("redis", spec, securite), securite
            )
            cible_txt = f"les données du conteneur « {spec.conteneur} »"
            cmd_restore = build_restore_redis_reel_cmd(entry.path, spec.conteneur, spec.chemin_rdb)
            cible_checklist = "base"
        elif type_ == "influx":
            use_occ_flag = False
            source, refus = self._cible_influx()
            if refus:
                show_error(self, "Cible InfluxDB", refus)
                return
            spec = source.base_influx
            conteneurs_clients = [
                nom for nom in backup_sources.conteneurs_requis(source)
                if nom != spec.conteneur
            ]
            securite = chemin_securite(source.id)
            cmd_securite = build_securite_cmd(
                build_autre_base_dump_cmd("influx", spec, securite), securite
            )
            cible_txt = f"TOUTES les données du conteneur « {spec.conteneur} »"
            cmd_restore = build_restore_influx_reel_cmd(entry.path, spec.conteneur, spec.token_env)
            cible_checklist = "base"
        else:
            use_occ_flag = False
            source, compte, refus = self._cible_postgres()
            if refus:
                show_error(self, "Cible Postgres", refus)
                return
            cont = source.base.conteneur
            conteneurs_clients = [
                nom for nom in backup_sources.conteneurs_requis(source) if nom != cont
            ]
            user = compte.user if compte else ""
            env = compte.mdp_env if compte else ""
            securite = chemin_securite(source.id)
            cmd_securite = build_securite_cmd(
                build_pg_dumpall_stream_cmd(
                    cont, user, with_password=False,
                    base=(compte.base_connexion if compte else "postgres") or "postgres",
                    password_env=env,
                ),
                securite, flux=True,
            )
            if type_ == "dumpall":
                cible_txt = f"TOUTES les bases du conteneur « {cont} »"
                cmd_restore = build_restore_dumpall_reel_cmd(entry.path, cont, user, env)
            else:
                base = base_du_dump(entry.filename)
                cible_txt = f"la base « {base} » du conteneur « {cont} »"
                cmd_restore = build_restore_dump_reel_cmd(entry.path, cont, base, user, env)
            cible_checklist = "base"
        self._ctx.update(securite=securite, cible_checklist=cible_checklist)

        # Écriture détachée et marquée côté serveur (relecture bêta 21/12/2026,
        # G1) : coupée en route, elle laisse une trace que la page relit.
        if type_ == "archive":
            touches = [conteneur]
        else:
            touches = [nom for nom in backup_sources.conteneurs_requis(source) if nom]
        if self._refus_ecriture_vivante(touches):
            return
        nom_appli = source.libelle or source.id
        maintenance_nc = conteneur_occ or (str(self._config.get("nextcloud_container") or "")
                                           if use_occ_flag else "")

        def suivi(relancer):
            return restauration_suivi.Suivi(
                nom_appli, tuple(touches), tuple(relancer), maintenance_nc, securite,
                identifiant=ident_marque)

        ident_marque = restauration_suivi.nouvel_identifiant()
        # Archive « à chaud » : l'application tournait pendant que tar
        # remplaçait ses fichiers (M2). Désormais elle est arrêtée aussi, et
        # restaurée par le tar GNU d'un conteneur jetable — à condition que
        # ses dossiers soient dans des volumes (sinon ils seraient écrits dans
        # le conteneur jetable, donc perdus) : c'est vérifié juste avant.
        a_chaud = type_ == "archive" and not conteneur_a_froid
        restore_arrete = ""
        if a_chaud:
            restore_arrete = restauration_suivi.envelopper_ecriture(
                build_restore_archive_a_froid_cmd(entry.path, conteneur, base_archive),
                suivi([conteneur]))
        # Ce que la séquence a arrêté, et qu'il faudra relancer si elle est coupée.
        relancer_marche = ([conteneur_a_froid] if conteneur_a_froid else []) + conteneurs_clients
        restore_en_marche = restauration_suivi.envelopper_ecriture(
            cmd_restore, suivi(relancer_marche))
        effacer_marque = restauration_suivi.build_effacer_cmd(ident_marque, touches)

        # Double confirmation : commandes exactes + texte sans ambiguïté…
        apercu = (f"# 1. Sauvegarde de sécurité (obligatoire)\n{cmd_securite}\n\n"
                  f"# 2. Restauration (détachée de la connexion, notée sur le serveur)\n"
                  f"{restore_arrete or restore_en_marche}")
        if a_chaud:
            apercu += (f"\n\n# Arrêt de l'application avant d'écrire, si ses dossiers sont "
                       f"dans des volumes\n{build_lire_montages_cmd(conteneur)}\n"
                       f"{build_stop_conteneurs_cmd([conteneur])}\n\n"
                       f"# Sinon (dossiers hors volume), écriture dans l'application en marche\n"
                       f"{restore_en_marche}\n\n"
                       f"# Redémarrage si tout est restauré\n"
                       f"{build_start_conteneurs_cmd([conteneur])}")
        if conteneur_a_froid:
            apercu = (f"# 0. Arrêt de l'application (copie à froid)\n"
                      f"{build_stop_conteneurs_cmd([conteneur_a_froid])}\n\n{apercu}\n\n"
                      f"# 3. Redémarrage si tout est restauré\n"
                      f"{build_start_conteneurs_cmd([conteneur_a_froid])}")
        apercu += f"\n\n# Fin : l'avertissement côté serveur est retiré\n{effacer_marque}"
        if type_ == "archive":
            remplacement = (
                "Les fichiers de la sauvegarde remplacent ceux du même nom. Les fichiers créés "
                "depuis cette date ne sont PAS supprimés : ils restent à côté. L'application est "
                "arrêtée pendant l'écriture.")
        elif type_ == "maria":
            remplacement = (
                "Les bases présentes dans la sauvegarde sont supprimées puis recréées : tout ce "
                "qui y a été créé depuis cette date sera perdu. Les bases absentes de la "
                "sauvegarde ne sont pas touchées.")
        else:
            remplacement = "Tout ce qui a été créé depuis cette date sera perdu."
        if not confirm_action(
            self, "Restaurer pour de vrai",
            (self._dest_avert(destination))
            + f"Cette restauration va ÉCRASER DÉFINITIVEMENT {cible_txt} avec le "
            f"contenu de « {entry.filename} » ({format_date(entry.mtime)}).\n"
            f"{remplacement}\n\n"
            "Une sauvegarde de sécurité de l'état ACTUEL sera faite d'abord : "
            "si elle échoue, rien n'est restauré.\n\n"
            "Si l'écriture échoue en route, l'application est laissée arrêtée (données à moitié "
            "restaurées) et un avertissement reste affiché sur cette page.",
            apercu, danger=True,
        ):
            return
        # …puis saisie manuelle, pour tuer le clic réflexe.
        saisie, ok = QInputDialog.getText(
            self, "Confirmation finale",
            f"Les données actuelles ({cible_txt}) vont être remplacées.\n"
            "Tapez RESTAURER (en majuscules) pour lancer :",
        )
        if not ok or saisie.strip() != "RESTAURER":
            if ok:
                # Faute de frappe : le dire, sinon la fenêtre qui se ferme
                # ressemble à un plantage (relecture bêta F8).
                QMessageBox.information(
                    self, "Restauration non lancée",
                    "Le mot saisi n'est pas RESTAURER (en majuscules) : rien n'a été lancé, "
                    "rien n'a été modifié.")
            return

        etapes: list[_Etape] = [
            _Etape(
                "Contrôle d'intégrité (obligatoire)",
                build_verif_integrite_cmd(entry.path, type_),
                longue=True,
                pourquoi="On ne restaure JAMAIS un fichier dont l'intégrité n'est pas "
                         "prouvée : mieux vaut un refus qu'une production à moitié écrasée.",
                traiter=lambda out, c: c.update(integrite=True) or None,
            ),
            # Avant le premier geste qui modifie le serveur (contre-relecture
            # du lot 1, M4) : une coupure d'ici l'écriture laisse une trace.
            _Etape(
                "Restauration notée sur le serveur",
                restauration_suivi.build_marquer_preparation_cmd(
                    suivi(relancer_marche + ([conteneur] if a_chaud else []))),
            ),
        ]
        if conteneur_a_froid:
            etapes.append(_Etape(
                f"Arrêt de « {conteneur_a_froid} »",
                build_stop_conteneurs_cmd([conteneur_a_froid]),
                pourquoi="Cette application ne se copie qu'à l'arrêt : le filet de "
                         "sécurité puis la restauration se font sur des fichiers "
                         "que personne n'écrit. Elle est relancée à la fin si tout "
                         "s'est bien passé (en cas d'échec avant l'écriture aussi).",
            ))
        etapes += [
            _Etape(
                "Sauvegarde de sécurité de l'état actuel",
                cmd_securite,
                pourquoi="Si la restauration se passe mal, c'est CE fichier qui vous "
                         "sauve. Échec ici = arrêt complet, rien n'est restauré. Le "
                         "fichier produit est relu (gzip -t) avant d'aller plus "
                         "loin : un filet non vérifié n'est pas un filet.",
                longue=True,
            ),
        ]
        use_occ = use_occ_flag and build_occ_cmd is not None
        if use_occ:
            etapes.append(_Etape(
                "Passage en maintenance",
                build_occ_cmd(self._config, ["maintenance:mode", "--on"], conteneur_occ),
            ))
        if conteneurs_clients:
            etapes.append(_Etape(
                "Arrêt des applications connectées à la base",
                build_stop_conteneurs_cmd(conteneurs_clients),
                pourquoi="Une base utilisée ne peut pas être remplacée proprement. "
                         "Les conteneurs clients déclarés dans cette source sont "
                         "arrêtés pendant la restauration.",
            ))
        if a_chaud:
            def lire_montages(out, c):
                c["a_froid"] = chemins_dans_volumes(out, base_archive, chemins)
                if not c["a_froid"]:
                    self._console.append_line(
                        "⚠ Un dossier de l'application n'est pas dans un volume : elle reste en "
                        "marche pendant l'écriture (comme avant).")
                return None

            def preparer_arret(c):
                return build_stop_conteneurs_cmd([conteneur]) if c.get("a_froid") else ""

            etapes += [
                _Etape("Dossiers de l'application rangés dans des volumes",
                       build_lire_montages_cmd(conteneur), traiter=lire_montages),
                _Etape(f"Arrêt de « {conteneur} » pendant l'écriture", preparer=preparer_arret,
                       pourquoi="Personne n'écrit dans ses fichiers pendant qu'on les remplace "
                                "(une base SQLite ouverte s'abîmerait)."),
            ]
        etapes.append(_Etape(
            "Restauration",
            restore_en_marche,
            preparer=((lambda c: restore_arrete if c.get("a_froid") else restore_en_marche)
                      if a_chaud else None),
            pourquoi="Les données de la sauvegarde remplacent les données actuelles. "
                     "L'écriture continue sur le serveur même si la connexion tombe.",
            longue=True, ecriture=True,
        ))
        if conteneur_a_froid:
            etapes.append(_Etape(
                f"Redémarrage de « {conteneur_a_froid} »",
                build_start_conteneurs_cmd([conteneur_a_froid]),
                toujours=True, apres_ecriture=True,
            ))
        if a_chaud:
            etapes.append(_Etape(
                f"Redémarrage de « {conteneur} »",
                preparer=lambda c: build_start_conteneurs_cmd([conteneur]) if c.get("a_froid") else "",
                toujours=True, apres_ecriture=True,
            ))
        if type_ == "redis":
            etapes.append(_Etape(
                "Redémarrage du conteneur (chargement du RDB)",
                build_redis_restart_cmd(spec.conteneur),
                pourquoi="Redis ne relit son fichier RDB qu'AU DÉMARRAGE : sans ce "
                         "redémarrage, le fichier écrasé à l'étape précédente ne "
                         "prendrait effet qu'à un redémarrage futur, imprévisible.",
            ))
        if conteneurs_clients:
            etapes.append(_Etape(
                "Redémarrage des applications",
                build_start_conteneurs_cmd(conteneurs_clients),
                toujours=True, apres_ecriture=True,
            ))
        if use_occ:
            etapes += [
                _Etape("Réparation (occ maintenance:repair)",
                       build_occ_cmd(self._config, ["maintenance:repair"], conteneur_occ)),
                _Etape("Index manquants (occ db:add-missing-indices)",
                       build_occ_cmd(self._config, ["db:add-missing-indices"], conteneur_occ)),
                _Etape("Sortie de maintenance",
                       build_occ_cmd(self._config, ["maintenance:mode", "--off"], conteneur_occ),
                       toujours=True, apres_ecriture=True),
            ]
        etapes.append(self._etape_fin_marque(effacer_marque))
        self._run_suite(etapes, f"Restauration réelle — {entry.filename}",
                        self._fin_restauration)

    def _etape_fin_marque(self, effacer: str) -> _Etape:
        """Dernière étape : l'avertissement côté serveur part seulement si TOUT
        a réussi ; sinon il reste, et la page l'affiche (G1)."""
        etape = _Etape("Avertissement de restauration retiré du serveur", toujours=True)

        def preparer(_ctx):
            if self._echec is None:
                return effacer
            if not self._ecriture_lancee:
                # Rien n'a été écrit, et les remises en marche `toujours` ont
                # été jouées : la marque de préparation (M4) n'a plus lieu
                # d'être. Si la connexion est perdue, ce retrait échoue et la
                # marque reste, comme voulu.
                etape.label = "Aucune donnée n'a été écrite"
                return effacer
            else:
                etape.label = "Avertissement gardé sur le serveur (restauration à vérifier)"
            return ""

        etape.preparer = preparer
        return etape

    @staticmethod
    def _dest_avert(destination) -> str:
        return (destination.avert + "\n\n") if getattr(destination, "avert", None) else ""

    def _fin_restauration(self, echec):
        ctx = self._ctx
        entry = ctx["entry"]
        lignes: list[str] = []
        if echec and self._ecriture_echouee:
            lignes.append(f"✖ Restauration INTERROMPUE pendant l'écriture : {echec}")
            lignes.append("Les données sont à moitié restaurées : l'application est laissée "
                          "ARRÊTÉE (Nextcloud reste en maintenance). Si la connexion a été "
                          "perdue, l'écriture a pu continuer sur le serveur : son résultat "
                          "s'affiche en haut de cette page. Ensuite, relancez la même "
                          "restauration, ou restaurez la sauvegarde de sécurité "
                          f"{ctx.get('securite', '?')}, avant de redémarrer l'application.")
            niveau = "danger"
        elif echec and not self._ecriture_lancee:
            lignes.append(f"✖ Restauration annulée avant d'écrire : {echec}")
            lignes.append("Aucune donnée n'a été restaurée ; l'application a été relancée "
                          "si elle avait été arrêtée.")
            niveau = "danger"
        elif echec:
            lignes.append(f"✖ Restauration INTERROMPUE : {echec}")
            lignes.append("Les données sont restaurées, mais une étape suivante a échoué "
                          "(redémarrage, maintenance) : vérifiez IMMÉDIATEMENT, la sauvegarde "
                          "de sécurité est votre retour en arrière.")
            niveau = "danger"
        else:
            lignes.append("Restauration terminée sans erreur technique. Ce n'est PAS "
                          "une preuve que le service refonctionne : vérifiez vous-même, "
                          "point par point :")
            niveau = "warning"
        lignes.append("")
        lignes += checklist_verification(
            ctx.get("cible_checklist", "base"),
            format_date(entry.mtime),
            ctx.get("securite", "?"),
        )
        self._afficher_verdict(niveau, lignes)
        self._console.append_line("")
        for ligne in lignes:
            self._console.append_line(ligne)
        self._evenement(
            f"Restauration réelle interrompue : {entry.filename}" if echec
            else f"Restauration réelle effectuée : {entry.filename}",
            "probleme" if echec else "reussite",
            "vérification humaine à faire (checklist de la page Restauration)",
        )
        self.refresh()

    # ============================================ RESTAURATION DE LA CONFIGURATION
    def _restaurer_config(self, entry):
        """Configuration (`archive_hote`, brique 30) : jamais réappliquée
        automatiquement (brique 49, voir `extraire_archive_locale`) — on la
        télécharge et on la déplie sur CE PC, pour relecture. Aucune commande
        n'est envoyée au serveur au-delà du téléchargement SFTP déjà utilisé
        ailleurs dans l'appli (page Sauvegardes) : rien à confirmer côté
        production, donc pas de `confirm_action` ici.
        """
        dossier = QFileDialog.getExistingDirectory(
            self, "Dossier où déplier la configuration (sur ce PC)"
        )
        if not dossier:
            return
        archive_locale = os.path.join(dossier, entry.filename)

        progress = QProgressDialog("Téléchargement…", "Annuler", 0, 100, self)
        progress.setWindowTitle("Configuration — téléchargement")
        progress.setMinimumDuration(0)
        progress.setValue(0)
        state = {"canceled": False}

        def on_progress(fait, total):
            if total > 0:
                progress.setValue(min(100, int(fait * 100 / total)))

        def on_done(ok, message):
            progress.reset()
            if not ok:
                if not state["canceled"]:
                    show_error(self, "Téléchargement échoué", message or "Erreur inconnue.")
                return
            try:
                noms = extraire_archive_locale(archive_locale, dossier)
            except (tarfile.TarError, OSError) as exc:
                show_error(self, "Dépliage impossible", str(exc))
                self._evenement(f"Configuration : dépliage impossible ({entry.filename})",
                                "probleme", str(exc))
                return
            self._afficher_config_extraite(entry, dossier, noms)

        handle = self._ssh.sftp_get(entry.path, archive_locale, on_progress, on_done)
        progress.canceled.connect(
            lambda: (state.__setitem__("canceled", True), handle.cancel())
        )

    def _afficher_config_extraite(self, entry, dossier, noms):
        self._console.clear()
        self._console.append_line(f"== Configuration dépliée — {entry.filename} ==")
        self._console.append_line(f"→ {dossier}")
        self._console.append_line("")
        self._console.append_line(f"{len(noms)} fichier(s) :")
        for nom in noms[:30]:
            self._console.append_line(f"  {nom}")
        if len(noms) > 30:
            self._console.append_line(f"  … et {len(noms) - 30} de plus")
        self._console.append_line("")
        self._console.append_line(backup_config.PROCEDURE_RESTAURATION)
        self._console.append_line("")
        self._console.append_line(GUIDE_REPRISE_CONFIG)
        self._afficher_verdict("ok", [
            f"✔ Configuration dépliée sur ce PC : {dossier}",
            "Rien n'a été modifié sur le serveur — relisez chaque fichier et "
            "recopiez vous-même ce qui vous sert (voir la console ci-dessous).",
        ])
        self._evenement(f"Configuration extraite pour relecture : {entry.filename}",
                        "reussite", f"dépliée dans {dossier}")

    # ============================================ RECONSTRUCTION AUTOMATIQUE (brique 52)
    def _derniere_config(self):
        """Entrée la plus récente de la source « configuration », ou None."""
        candidats = [e for e in self._entries
                    if e.category == backup_config.SOURCE_CONFIGURATION_ID]
        return max(candidats, key=lambda e: e.mtime) if candidats else None

    def _ouvrir_panneau_reconstruction(self):
        """Premier clic : explique avant de proposer (rien n'est exécuté ici).

        Renvoie vers la fiche « Reprendre après avoir perdu son serveur »
        (brique 51) pour qui préfère comprendre et faire chaque étape
        lui-même. Le contrôle qui suit un « Continuer » VÉRIFIE la précondition
        « serveur vide » — ce panneau ne fait que la rappeler, il ne se
        substitue jamais à cette vérification.
        """
        if self._busy or not self._require_connected():
            return
        box = QMessageBox(self)
        box.setWindowTitle("Reconstruire automatiquement")
        box.setIcon(QMessageBox.Information)
        box.setText(
            "Ce bouton redéploie automatiquement vos applications et restaure "
            "leurs données à partir de vos sauvegardes."
        )
        box.setInformativeText(
            "Si vous préférez comprendre et faire chaque étape vous-même, ouvrez "
            "plutôt l'Assistant d'installation → fiches d'usage → « Reprendre "
            "après avoir perdu son serveur ».\n\n"
            "⚠️ À utiliser UNIQUEMENT sur un serveur tout juste reconstruit "
            "(Docker installé, SSH opérationnel), sur lequel AUCUNE "
            "application n'a encore été redéployée. Le contrôle qui suit "
            "VÉRIFIE cette condition et refuse s'il subsiste le moindre "
            "doute — ce n'est pas un simple avertissement."
        )
        continuer = box.addButton("Continuer", QMessageBox.AcceptRole)
        box.addButton("Annuler", QMessageBox.RejectRole)
        box.setDefaultButton(continuer)
        box.exec()
        if box.clickedButton() is not continuer:
            return
        self._lancer_verification_reconstruction()

    def _lancer_verification_reconstruction(self):
        """Second clic : la GARDE (docker ps -a + dossiers + archive) — pas
        encore de confirmation lourde, on ne sait pas encore quoi confirmer."""
        if self._refus_ecriture_vivante(None):
            return
        if not any(e.category == backup_config.SOURCE_CONFIGURATION_ID for e in self._entries):
            show_error(self, "Configuration introuvable",
                      "Aucune sauvegarde « Configuration du serveur » trouvée : "
                      "impossible de savoir quelles stacks redéployer.")
            return
        stacks_dir = str(self._config.get("stacks_dir") or "/opt/stacks")
        self._ctx = {"stacks_dir": stacks_dir}

        def lire_paquets(out, c):
            # Chaque source lue dans son paquet le plus récent (G2).
            c["entrees"] = entrees_reconstruction(self._entries, lire_listings_paquets(out))
            configs = [e for e in c["entrees"]
                       if e.category == backup_config.SOURCE_CONFIGURATION_ID
                       and type_sauvegarde(e.filename, self._sources) == "archive_hote"]
            if not configs:
                return ("Aucune sauvegarde « Configuration du serveur » lisible : impossible "
                        "de savoir quelles stacks redéployer.")
            c["config_entry"] = max(configs, key=lambda e: e.mtime)
            return None

        etapes = [
            _Etape(
                "Contenu des dernières sauvegardes de chaque application",
                build_lister_paquets_cmd(paquets_recents(self._entries)),
                pourquoi="Chaque application est reprise depuis sa sauvegarde la plus "
                         "récente, en entier : jamais des morceaux de deux nuits.",
                traiter=lire_paquets,
            ),
            _Etape(
                "Conteneurs déjà présents (docker ps -a)",
                "docker ps -a",
                pourquoi="Un serveur qui héberge déjà des conteneurs n'est pas "
                         "un serveur neuf : ce bouton refuse d'y toucher.",
                traiter=lambda out, c: c.update(docker_ps=out) or None,
            ),
            _Etape(
                "Dossiers déjà présents sous le dossier des stacks",
                build_lister_dossiers_stacks_cmd(stacks_dir),
                traiter=lambda out, c: c.update(
                    dossiers=[l.strip() for l in out.splitlines() if l.strip()]
                ) or None,
            ),
            _Etape(
                "Contenu de la dernière sauvegarde « Configuration »",
                preparer=lambda c: build_liste_archive_cmd(c["config_entry"].path),
                pourquoi="Cette liste dit quelles stacks vont être redéployées.",
                traiter=lambda out, c: c.update(listing=out) or None,
            ),
            _Etape(
                "Clé de réplication hors-site présente sur ce serveur",
                f"test -f {backup_distant.chemin_cle_distante(self._config)} "
                "&& echo oui || echo non",
                pourquoi="Si l'ancien serveur répliquait vers un second serveur, "
                         "sa clé a disparu avec lui : le lien doit être rétabli "
                         "avant de reconstruire (sinon l'historique hors-site, "
                         "parfois plus frais, resterait inaccessible).",
                traiter=lambda out, c: c.update(
                    cle_distante_presente=out.strip() == "oui"
                ) or None,
            ),
        ]
        self._run_suite(etapes, "Reconstruction automatique — vérification",
                        self._fin_verification_reconstruction)

    def _fin_verification_reconstruction(self, echec):
        ctx = self._ctx
        if echec:
            show_error(self, "Reconstruction automatique", echec)
            return
        stacks_dir_rel = backup_config.stacks_dir_relatif(ctx["stacks_dir"])
        stacks = lister_stacks_archive(ctx.get("listing", ""), stacks_dir_rel)
        if not stacks:
            show_error(self, "Reconstruction automatique",
                      "Aucune stack trouvée dans la dernière sauvegarde "
                      f"« Configuration » sous {ctx['stacks_dir']}.")
            return
        ok, raisons = verifier_serveur_vide(
            ctx.get("docker_ps", ""), ctx.get("dossiers", []), stacks
        )
        if not ok:
            show_error(self, "Ce n'est pas un serveur neuf",
                      "Impossible de continuer :\n\n"
                      + "\n".join(f"• {r}" for r in raisons))
            return
        # Garde brique 62 : un lien de réplication hors-site existait mais sa
        # clé a disparu avec l'ancien serveur — refuser et expliquer (jamais
        # de pull silencieux avec une clé absente), comme les autres gardes 52.
        message_cle = backup_distant.garde_cle_distante_reconstruction(
            str(self._config.get("backup_remote_host") or ""),
            ctx.get("cle_distante_presente", False),
        )
        if message_cle:
            show_error(self, "Réplication hors-site à rétablir d'abord", message_cle)
            return
        self._confirmer_reconstruction(
            ctx["config_entry"], ctx["stacks_dir"], stacks_dir_rel, stacks, ctx["entrees"]
        )

    def _confirmer_reconstruction(self, config_entry, stacks_dir, stacks_dir_rel, stacks,
                                  entrees):
        plan = sources_a_restaurer(self._sources, entrees)
        apercu = "\n".join([
            f"# Stacks redéployées (depuis {config_entry.filename}) :",
            *[f"  - {nom}" for nom in stacks],
            "",
            "# Sources restaurées si leur conteneur répond :",
            *[f"  - {item['source'].libelle or item['source'].id}" for item in plan],
        ])
        du_coffre = [s.libelle for s in self._sources if coffre_rapatriement.est_source_rapatriee(s)
                     and any(e.category == s.id for e in self._entries)]
        if du_coffre:
            apercu += ("\n\n# Versions du coffre, NON restaurées ici (à restaurer ensuite, à la main) :\n"
                       + "\n".join(f"  - {nom}" for nom in du_coffre))
        if not confirm_action(
            self, "Reconstruire automatiquement",
            "Le serveur a été vérifié vide. Cette opération va recréer "
            "chaque stack ci-dessous SANS la démarrer, restaurer les données de "
            "chaque application déclarée (depuis sa sauvegarde la plus récente), "
            "puis seulement démarrer les stacks, sans autre confirmation "
            "intermédiaire. Une application dont la restauration échoue reste "
            "arrêtée.",
            apercu, danger=True,
        ):
            return
        saisie, ok = QInputDialog.getText(
            self, "Confirmation finale",
            "Tapez RECONSTRUIRE (en majuscules) pour lancer :",
        )
        if not ok or saisie.strip() != "RECONSTRUIRE":
            if ok:
                QMessageBox.information(
                    self, "Reconstruction non lancée",
                    "Le mot saisi n'est pas RECONSTRUIRE (en majuscules) : rien n'a été "
                    "lancé, rien n'a été modifié.")
            return
        # Les extractions de stacks écrivent sous `stacks_dir`, donc en root
        # (brique 74). Le mot de passe se demande ICI, avant que la série ne
        # commence : une invite au milieu d'une reconstruction déjà entamée
        # est le pire moment (règle sudo de CLAUDE.md).
        extractions = [
            build_extraire_stack_cmd(config_entry.path, stacks_dir_rel, nom)
            for nom in stacks
        ]
        if not amorcer_sudo(self, extractions, self._ssh):
            show_error(self, "Reconstruire automatiquement",
                       "Sans les droits root, les fichiers des stacks ne peuvent "
                       "pas être remis sous " + stacks_dir + " : reconstruction "
                       "annulée avant d'avoir rien touché.")
            return
        self._lancer_reconstruction(config_entry, stacks_dir, stacks_dir_rel, stacks, plan)

    def _lancer_reconstruction(self, config_entry, stacks_dir, stacks_dir_rel, stacks, plan):
        # Stacks créées SANS démarrer, données restaurées, puis seulement les
        # stacks démarrées (relecture bêta du 21/12/2026, M4) : une application
        # démarrée avant ses données s'initialise à neuf, et ses connexions
        # empêchent le rechargement de sa base.
        unites: list[tuple[str, object]] = [("stack", nom) for nom in stacks]
        unites += [("source", item) for item in plan]
        unites += [("demarrage", nom) for nom in stacks]
        unites += [("nextcloud", item) for item in plan
                   if item["source"].maintenance == "nextcloud_occ" and build_occ_cmd is not None]
        # Toutes les extractions sont préparées AVANT le premier geste : après
        # `amorcer_sudo`, `preparer_sudo` n'ouvre plus aucun dialogue, mais on
        # ne veut même pas en courir le risque au milieu de la série.
        extractions: dict = {}
        for nom in stacks:
            cmd, entree = preparer_sudo(
                self, build_extraire_stack_cmd(config_entry.path, stacks_dir_rel, nom),
                self._ssh,
            )
            if cmd is None:
                return
            extractions[nom] = (cmd, entree)
        self._ctx = {
            "config_entry": config_entry, "stacks_dir": stacks_dir,
            "stacks_dir_rel": stacks_dir_rel, "resultats": [],
            "unites": unites, "index_unite": 0, "extractions": extractions,
            # Conteneurs dont l'écriture a échoué : leur stack n'est pas démarrée.
            "conteneurs_en_echec": set(),
        }
        self._busy = True
        self._console.clear()
        self._console.set_running(True)
        self._console.append_line("== Reconstruction automatique ==")
        self._verdict.setVisible(False)
        self._update_buttons()
        self._reload_btn.setEnabled(False)
        self._traiter_unite_suivante()

    def _traiter_unite_suivante(self):
        ctx = self._ctx
        unites = ctx["unites"]
        i = ctx["index_unite"]
        if i >= len(unites):
            self._fin_reconstruction()
            return
        ctx["index_unite"] = i + 1
        genre, valeur = unites[i]
        if genre == "stack":
            self._run_suite(
                self._etapes_redeploiement_stack(valeur), f"Redéploiement — {valeur}",
                lambda echec, n=valeur: self._fin_unite_stack(echec, n), clear=False,
            )
        elif genre == "demarrage":
            self._run_suite(
                self._etapes_demarrage_stack(valeur), f"Démarrage — {valeur}",
                lambda echec, n=valeur: self._fin_unite_stack(echec, n), clear=False,
            )
        elif genre == "nextcloud":
            libelle = valeur["source"].libelle or valeur["source"].id
            self._run_suite(
                self._etapes_nextcloud_apres(valeur), f"Nextcloud — {libelle}",
                lambda echec, n=libelle: self._fin_unite_stack(echec, n), clear=False,
            )
        else:
            libelle = valeur["source"].libelle or valeur["source"].id
            self._run_suite(
                self._etapes_restauration_source(valeur), f"Restauration — {libelle}",
                lambda echec, item=valeur: self._fin_unite_source(echec, item), clear=False,
            )

    def _etapes_redeploiement_stack(self, nom: str) -> list[_Etape]:
        ctx = self._ctx
        dossier = posixpath.join("/", ctx["stacks_dir_rel"], nom)
        cmd, entree = ctx["extractions"][nom]
        return [
            _Etape(
                f"Extraction — {nom}",
                cmd, input_data=entree,
                pourquoi="Extraction CÔTÉ SERVEUR du compose/.env de cette stack "
                         "— jamais un fichier système (voir CLAUDE.md). En root : "
                         "ces fichiers appartiennent à root, un `.env` y est en 0600.",
            ),
            _Etape(
                f"Création sans démarrage — {nom}",
                f"cd {shlex.quote(dossier)} && docker compose up --no-start",
                pourquoi="Conteneurs et volumes sont créés, mais rien ne tourne : "
                         "l'application ne s'initialise pas à neuf avant de "
                         "retrouver ses données.",
                timeout=1800,
            ),
        ]

    def _etapes_demarrage_stack(self, nom: str) -> list[_Etape]:
        ctx = self._ctx
        dossier = posixpath.join("/", ctx["stacks_dir_rel"], nom)
        return [_Etape(
            f"Démarrage — {nom}",
            preparer=lambda c: build_demarrer_stack_cmd(
                dossier, sorted(c.get("conteneurs_en_echec") or ())),
            pourquoi="Les données sont en place : la stack démarre. Une stack dont "
                     "une restauration a échoué reste arrêtée.",
            timeout=1800,
        )]

    def _etapes_nextcloud_apres(self, item: dict) -> list[_Etape]:
        """La sauvegarde a été prise en maintenance : la configuration
        restaurée le dit encore. Sortie de maintenance et réparation, une
        fois Nextcloud démarré."""
        conteneur = item["source"].archive.conteneur if item["source"].archive else ""
        if not conteneur or conteneur in self._ctx.get("conteneurs_en_echec", set()):
            return [_Etape("Nextcloud laissé tel quel (restauration incomplète)")]
        return [
            _Etape(f"Attente de « {conteneur} »",
                   "n=0; until " + build_conteneur_running_cmd(conteneur)
                   + "; do n=$((n+1)); [ $n -ge 30 ] && exit 1; sleep 2; done", timeout=90),
            _Etape("Sortie de maintenance",
                   build_occ_cmd(self._config, ["maintenance:mode", "--off"], conteneur)),
            _Etape("Réparation (occ maintenance:repair)",
                   build_occ_cmd(self._config, ["maintenance:repair"], conteneur)),
            _Etape("Index manquants (occ db:add-missing-indices)",
                   build_occ_cmd(self._config, ["db:add-missing-indices"], conteneur)),
        ]

    def _etapes_restauration_source(self, item: dict) -> list[_Etape]:
        source = item["source"]
        libelle = source.libelle or source.id
        etapes: list[_Etape] = []
        conteneurs = set()
        if "archive" in item:
            conteneurs.add(source.archive.conteneur)
        if "base" in item:
            conteneurs.add(source.base.conteneur)
        if "base_maria" in item:
            conteneurs.add(source.base_maria.conteneur)
        if "base_mongo" in item:
            conteneurs.add(source.base_mongo.conteneur)
        if "base_redis" in item:
            conteneurs.add(source.base_redis.conteneur)
        if "base_influx" in item:
            conteneurs.add(source.base_influx.conteneur)
        # Seules les BASES démarrent ici : l'application, créée sans démarrer,
        # ne s'initialise pas à neuf et ne se connecte pas pendant le
        # rechargement (M4). Elle démarre avec sa stack, une fois tout restauré.
        archive_conteneur = source.archive.conteneur if "archive" in item else ""
        for conteneur in sorted(conteneurs - {archive_conteneur}):
            etapes.append(_Etape(
                f"Démarrage de la base « {conteneur} »",
                f"docker start {shlex.quote(conteneur)} >/dev/null && n=0; until "
                + build_conteneur_running_cmd(conteneur)
                + "; do n=$((n+1)); [ $n -ge 30 ] && exit 1; sleep 2; done",
                pourquoi="Le conteneur vient d'être créé ; on le laisse "
                         "quelques secondes avant d'y écrire quoi que ce soit.",
                timeout=90,
            ))
        ident = restauration_suivi.nouvel_identifiant()
        suivi = restauration_suivi.Suivi(libelle, tuple(sorted(conteneurs)), (), "", "",
                                         identifiant=ident)

        def ecrire(commande: str) -> str:
            return restauration_suivi.envelopper_ecriture(commande, suivi)

        if "archive" in item:
            entry = item["archive"]
            spec = source.archive
            etapes.append(_Etape(f"Intégrité — {entry.filename}",
                                 build_verif_integrite_cmd(entry.path, "archive"),
                                 longue=True))
            # Conteneur créé mais arrêté : restauré par le tar d'un conteneur
            # jetable qui voit ses volumes. Un dossier hors volume serait
            # perdu ainsi : l'application démarre alors, comme avant.
            par_volumes = ecrire(build_restore_archive_a_froid_cmd(entry.path, spec.conteneur,
                                                                   spec.base))
            en_marche = ecrire(build_restore_archive_cmd(entry.path, spec.conteneur, spec.base))
            chemins_spec = shlex.split(spec.chemins or "config data")

            def lire_montages(out, c, base=spec.base, chemins=chemins_spec):
                c["par_volumes"] = (spec.mode == "arret"
                                    or chemins_dans_volumes(out, base, chemins))
                return None

            etapes += [
                _Etape("Dossiers de l'application rangés dans des volumes",
                       build_lire_montages_cmd(spec.conteneur), traiter=lire_montages),
                _Etape(f"Démarrage de « {spec.conteneur} » (dossier hors volume)",
                       preparer=lambda c, n=spec.conteneur: (
                           "" if c.get("par_volumes") else
                           f"docker start {shlex.quote(n)} >/dev/null && n=0; until "
                           + build_conteneur_running_cmd(n)
                           + "; do n=$((n+1)); [ $n -ge 30 ] && exit 1; sleep 2; done"),
                       timeout=90),
                _Etape(f"Restauration des fichiers — {libelle}", par_volumes,
                       preparer=lambda c, v=par_volumes, m=en_marche: v if c.get("par_volumes") else m,
                       longue=True, ecriture=True),
            ]
        if "base" in item:
            entry = item["base"]
            type_ = type_sauvegarde(entry.filename, self._sources)
            compte = pg_accounts.trouver(self._accounts, source.base.compte)
            user = compte.user if compte else ""
            env = compte.mdp_env if compte else ""
            if type_ == "dumpall":
                cmd = build_restore_dumpall_reel_cmd(entry.path, source.base.conteneur, user, env)
            else:
                base = base_du_dump(entry.filename) or source.id
                cmd = build_restore_dump_reel_cmd(entry.path, source.base.conteneur, base, user, env)
            etapes += [
                _Etape(f"Intégrité — {entry.filename}",
                       build_verif_integrite_cmd(entry.path, type_), longue=True),
                _Etape(f"Restauration de la base — {libelle}", ecrire(cmd), longue=True,
                       ecriture=True),
            ]
        if "base_maria" in item:
            entry = item["base_maria"]
            etapes += [
                _Etape(f"Intégrité — {entry.filename}",
                       build_verif_integrite_cmd(entry.path, "maria"), longue=True),
                _Etape(
                    f"Restauration MariaDB — {libelle}",
                    ecrire(build_restore_maria_reel_cmd(
                        entry.path, source.base_maria.conteneur,
                        source.base_maria.user or "root", source.base_maria.mdp_env or "",
                    )),
                    longue=True, ecriture=True,
                ),
            ]
        if "base_mongo" in item:
            entry = item["base_mongo"]
            etapes += [
                _Etape(f"Intégrité — {entry.filename}",
                       build_verif_integrite_cmd(entry.path, "mongo"), longue=True),
                _Etape(
                    f"Restauration MongoDB — {libelle}",
                    ecrire(build_restore_mongo_reel_cmd(
                        entry.path, source.base_mongo.conteneur,
                        source.base_mongo.user or "", source.base_mongo.mdp_env or "",
                        source.base_mongo.auth_db or "admin",
                    )),
                    longue=True, ecriture=True,
                ),
            ]
        if "base_redis" in item:
            entry = item["base_redis"]
            etapes += [
                _Etape(f"Intégrité — {entry.filename}",
                       build_verif_integrite_cmd(entry.path, "redis"), longue=True),
                _Etape(
                    f"Restauration Redis — {libelle}",
                    ecrire(build_restore_redis_reel_cmd(
                        entry.path, source.base_redis.conteneur,
                        source.base_redis.chemin_rdb or "/data/dump.rdb",
                    )),
                    longue=True, ecriture=True,
                ),
                _Etape(
                    f"Redémarrage du conteneur Redis — {libelle}",
                    build_redis_restart_cmd(source.base_redis.conteneur),
                    apres_ecriture=True,
                    pourquoi="Redis ne relit son fichier RDB qu'AU DÉMARRAGE : sans "
                             "ce redémarrage, le fichier écrasé à l'étape précédente "
                             "ne prendrait effet qu'à un redémarrage futur, imprévisible.",
                ),
            ]
        if "base_influx" in item:
            entry = item["base_influx"]
            etapes += [
                _Etape(f"Intégrité — {entry.filename}",
                       build_verif_integrite_cmd(entry.path, "influx"), longue=True),
                _Etape(
                    f"Restauration InfluxDB — {libelle}",
                    ecrire(build_restore_influx_reel_cmd(
                        entry.path, source.base_influx.conteneur,
                        source.base_influx.token_env or "DOCKER_INFLUXDB_INIT_ADMIN_TOKEN",
                    )),
                    longue=True, ecriture=True,
                ),
            ]
        # Toutes les écritures ont abouti : la marque « inachevée » s'efface.
        # Sinon elle reste et bloque l'envoi de nuit des conteneurs touchés (G1).
        # (Les gestes Nextcloud — réparation, sortie de maintenance — viennent
        # après le démarrage de la stack : voir _etapes_nextcloud_apres.)
        etapes.append(self._etape_fin_marque(
            restauration_suivi.build_effacer_cmd(ident, suivi.conteneurs)))
        return etapes

    def _fin_unite_stack(self, echec, nom):
        if echec:
            self._console.append_line(f"⚠ stack « {nom} » non redéployée : {echec}")
        self._traiter_unite_suivante()

    def _fin_unite_source(self, echec, item):
        source = item["source"]
        if echec and self._ecriture_echouee:
            # Données à moitié écrites : la stack de cette application ne
            # démarre pas tout à l'heure (M4), elle reste arrêtée et marquée.
            self._ctx.setdefault("conteneurs_en_echec", set()).update(
                n for n in (getattr(getattr(source, k, None), "conteneur", "")
                            for k in ("archive", "base", "base_maria", "base_mongo",
                                      "base_redis", "base_influx"))
                if n)
        composants = [e for k, e in item.items() if k != "source"]
        date = format_date(max(e.mtime for e in composants)) if composants else "?"
        self._ctx["resultats"].append({
            "id": source.id, "libelle": source.libelle or source.id,
            "ok": echec is None, "date_sauvegarde": date, "erreur": echec,
        })
        self._traiter_unite_suivante()

    def _fin_reconstruction(self):
        resultats = self._ctx.get("resultats", [])
        lignes = checklist_fin_reconstruction(resultats)
        if not resultats:
            niveau, niveau_evt = "warning", "info"
        elif all(r["ok"] for r in resultats):
            niveau, niveau_evt = "ok", "reussite"
        elif any(r["ok"] for r in resultats):
            niveau, niveau_evt = "warning", "reussite"
        else:
            niveau, niveau_evt = "danger", "probleme"
        self._afficher_verdict(niveau, lignes)
        self._console.append_line("")
        for ligne in lignes:
            self._console.append_line(ligne)
        self._console.set_running(False)
        self._busy = False
        self._update_buttons()
        self._reload_btn.setEnabled(True)
        ok_n = sum(1 for r in resultats if r["ok"])
        self._evenement(
            f"Reconstruction automatique : {ok_n}/{len(resultats)} application(s) restaurée(s)",
            niveau_evt,
            "vérification humaine à faire (checklist de la page Restauration)",
        )
        self.refresh()

    # --------------------------------------------------- historique (brique 24)
    def _evenement(self, titre: str, niveau: str, detail: str = ""):
        """Trace un fait marquant : test et restauration réelle, toujours les deux.

        Libellé rédigé — jamais de commande ni de sortie serveur. Accès défensif :
        la page fonctionne sur un socle sans historique.
        """
        evenement = getattr(self._services, "evenement", None)
        if evenement is not None:
            evenement("restauration", titre, niveau, detail)


def get_page():
    """Descripteur de page pour la fenêtre principale (registre par importlib)."""
    from ui.main_window import PageDef

    return PageDef("restauration", "Restauration", 50, RestaurationPage)
