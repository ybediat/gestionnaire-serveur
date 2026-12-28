"""Résolution centrale du stockage principal des sauvegardes.

Cette logique ne dépend d'aucune page Qt : sauvegardes manuelles, cron,
restauration et services personnalisés doivent tous obtenir leur destination ici.
Les anciens noms de configuration sont conservés pour une migration sans rupture.
"""
from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass


AVERTISSEMENT_DISQUE_CLAIR = (
    "⚠ Destination : disque externe NON CHIFFRÉ. Les sauvegardes ne seront pas "
    "protégées si le disque est perdu ou volé."
)


# Fragment `find` qui écarte le dossier `lost+found` (05/12/2026).
# Un disque formaté en ext4 par l'appli (page Sauvegardes → Où vont les copies, onglet
# Disques) porte à sa racine un `lost+found` appartenant à root, en droits 700.
# Un `find` lancé par le compte SSH s'y voit refuser l'entrée et rend le code 1 :
# toutes les listes « sans pipe » (qui gardent volontairement le code de `find`
# pour signaler un dossier illisible) se croyaient alors PARTIELLES à chaque
# fois — bandeau « liste incomplète », rotation refusée, audit indéterminé — alors
# que ce dossier ne contient jamais de sauvegarde. On l'élague (`-prune` : find
# n'essaie même pas d'y entrer) plutôt que de masquer les erreurs avec
# `2>/dev/null` ou d'accepter le code 1 : un VRAI dossier illisible (copie
# déposée par root) doit continuer à se signaler.
# À placer juste après les options globales (`-maxdepth`) et avant le test
# principal, qui doit être précédé de `-o`, par exemple :
#   find DIR -maxdepth 2 <ELAGUER_LOST_FOUND> -type f -printf …
# Incompatible avec `-delete` (qui impose `-depth`, sous lequel `-prune` est sans
# effet) : ne pas s'en servir dans une commande de suppression.
# 20/12/2026 : le coffre hors-site reçu (root, 700) peut vivre sur le même disque
# que les sauvegardes ; son dossier est élagué de la même façon (il n'est pas
# lisible par le compte SSH et ne contient pas de sauvegarde de l'ancien système).
DOSSIER_COFFRE_RECU = "coffre-hors-site"
ELAGUER_LOST_FOUND = (
    r"-type d \( -name lost+found -o -name " + DOSSIER_COFFRE_RECU + r" \) -prune -o"
)


@dataclass(frozen=True)
class Destination:
    """Stockage principal effectif sur le serveur piloté."""

    dir: str
    kind: str
    avert: str | None = None
    check_cmd: str | None = None


def mapper_path(mapper: str) -> str:
    return f"/dev/mapper/{mapper}"


def build_mountpoint_cmd(mount: str) -> str:
    """Garde non privilégiée utilisable aussi depuis cron."""
    return f"mountpoint -q {shlex.quote(mount)}"


# Verrou COMMUN à la sauvegarde locale de nuit (`modules/planificateur.py`) et
# à l'envoi au coffre hors-site, relatif au `$HOME` du compte SSH. Relecture
# du 21/12/2026 : sans lui, une sauvegarde locale longue relançait OpenCloud
# (ou levait la maintenance de Nextcloud) au milieu de l'envoi au coffre, et
# inversement ; la copie était prise application en marche et notée réussie.
# Chacun attend l'autre au plus `ATTENTE_APPLICATIONS_S`, puis renonce en le
# disant.
VERROU_APPLICATIONS_REL = ".local/share/gestionnaire-serveur/applications.lock"
ATTENTE_APPLICATIONS_S = 7200


def lignes_verrou_applications(echec: str, attente: str) -> list[str]:
    """Lignes shell qui prennent le verrou commun (descripteur 8), en
    attendant au plus `ATTENTE_APPLICATIONS_S`. `attente` : ligne exécutée
    avant d'attendre (un message) ; `echec` : ligne exécutée si le verrou
    reste pris (elle doit sortir du script)."""
    dossier = posixpath.dirname(VERROU_APPLICATIONS_REL)
    return [
        f'mkdir -p "$HOME/{dossier}" 2>/dev/null || true',
        f'exec 8> "$HOME/{VERROU_APPLICATIONS_REL}"',
        "if ! flock -n 8; then",
        f"    {attente}",
        f"    if ! flock -w {ATTENTE_APPLICATIONS_S} 8; then",
        f"        {echec}",
        "    fi",
        "fi",
    ]


def build_dossier_interne_check_cmd(directory: str) -> str:
    """Garde de la destination INTERNE (un simple dossier du disque système) :
    créé au besoin, puis accessible en écriture. Relecture du 21/12/2026 : le
    script de nuit lui appliquait `mountpoint -q`, qui échoue toujours sur un
    dossier ordinaire — aucune sauvegarde automatique ne se faisait."""
    q_dir = shlex.quote(directory)
    return f"mkdir -p {q_dir} && test -w {q_dir}"


def build_mounted_source_check_cmd(source: str, mount: str) -> str:
    """Vérifie que le point de montage appartient toujours au support attendu."""
    q_source = shlex.quote(source)
    q_mount = shlex.quote(mount)
    script = (
        f"actual=$(findmnt -n -o SOURCE --target {q_mount} 2>/dev/null) || exit 1; "
        f'[ "$(readlink -f "$actual")" = "$(readlink -f {q_source})" ] || {{ '
        "echo 'Le support attendu n’est plus monté à cet emplacement.' >&2; exit 1; }"
    )
    return f"sh -c {shlex.quote(script)}"


# ============================================================================
#            NOMS DU DISQUE DE SAUVEGARDE : UNE SEULE SOURCE (12/12/2026)
# ============================================================================
# Le point de montage, le nom du volume chiffré (/dev/mapper/…) et l'étiquette
# du système de fichiers du disque de sauvegarde se lisaient chacun à sa façon
# (clé brute, valeur par défaut recopiée, « sauvegardes » en dur…). Tout passe
# désormais par `noms_disque_sauvegarde` : un réglage changé (par exemple des
# noms repris du serveur) vaut alors partout à la fois.
POINT_SAUVEGARDE_DEFAUT = "/mnt/sauvegardes"
MAPPER_SAUVEGARDE_DEFAUT = "sauvegardes"
# ext4 limite l'étiquette à 16 caractères ; mêmes caractères que le mapper.
_ETIQUETTE_OK = re.compile(r"^[A-Za-z0-9_-]{1,16}$")


@dataclass(frozen=True)
class NomsDisqueSauvegarde:
    """Les noms du disque de sauvegarde EXTERNE pour le profil actif."""

    point: str        # point de montage, ex. /mnt/sauvegardes
    mapper: str       # nom du volume chiffré ouvert, ex. sauvegardes
    etiquette: str    # étiquette ext4 posée au formatage

    @property
    def chemin_mapper(self) -> str:
        return mapper_path(self.mapper)


def _lire(config, cle: str) -> str:
    """Valeur texte normalisée d'un réglage, "" s'il manque."""
    try:
        return str(config.get(cle) or "").strip()
    except (KeyError, AttributeError):
        return ""


def noms_disque_sauvegarde(config, avec_defauts: bool = True) -> NomsDisqueSauvegarde:
    """Point de montage, nom du volume chiffré et étiquette du disque externe.

    Lecture tolérante et normalisée (blancs, « / » final, « /dev/mapper/x »
    réduit à « x »). `avec_defauts=False` : un réglage absent ou vide reste
    vide — pour RECONNAÎTRE un disque (on ne prend pas pour le disque de
    sauvegarde un volume qui porte seulement le nom par défaut).
    """
    point = _lire(config, "crypt_mount")
    if point.startswith("/"):
        point = posixpath.normpath(point)
    else:
        point = POINT_SAUVEGARDE_DEFAUT if avec_defauts else ""
    mapper = _lire(config, "crypt_mapper").rsplit("/", 1)[-1]
    if not mapper and avec_defauts:
        mapper = MAPPER_SAUVEGARDE_DEFAUT
    etiquette = mapper[:16] if _ETIQUETTE_OK.match(mapper[:16]) else MAPPER_SAUVEGARDE_DEFAUT
    return NomsDisqueSauvegarde(point, mapper, etiquette)


def destination_sauvegarde(config) -> Destination:
    """Retourne l'unique stockage principal effectif pour le profil actif."""
    try:
        target = config.get("backup_target")
    except (KeyError, AttributeError):
        target = "interne"
    if target == "disque_externe":
        mount = noms_disque_sauvegarde(config).point
        source = _lire(config, "backup_target_source")
        chiffre = bool(config.get("backup_target_chiffre"))
        mapper = noms_disque_sauvegarde(config, avec_defauts=False).mapper
        if not source and chiffre and mapper:
            source = mapper_path(mapper)
        check = (
            build_mounted_source_check_cmd(source, mount)
            if source else build_mountpoint_cmd(mount)
        )
        if chiffre:
            return Destination(mount, "externe_chiffre", None, check)
        return Destination(mount, "externe_clair", AVERTISSEMENT_DISQUE_CLAIR, check)
    return Destination(str(config.get("backup_dir")), "interne", None, None)
