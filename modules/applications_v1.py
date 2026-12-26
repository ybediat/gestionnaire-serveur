"""Vue « Applications » : gestion unifiée des applications Docker.

Premier onglet de la page App', à côté de « Postgres » et « Mes services ».
Elle regroupe les conteneurs par projet Compose, présente leur état sans jargon
inutile et rassemble les gestes quotidiens ; la fiche Nextcloud s'y intègre, et
une application qui contient un Postgres renvoie vers l'onglet Postgres. Le nom
du module (`applications_v1`) reste l'identifiant technique de l'onglet
(`open_page(..., onglet="applications_v1")`) ; il n'est plus affiché.
"""
from __future__ import annotations

import base64
from collections import deque
import os
import shlex
import posixpath
import tarfile
import tempfile
import threading
import time
import unicodedata
import webbrowser
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import QEvent, QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QMenu,
    QToolButton,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
    QInputDialog,
    QMessageBox,
    QProgressDialog,
)

from common_styles import COLORS, FONT_PT_TITRE, apply_button_style_to_widget
from core import chemins_serveur, services_perso
from core.stats_application import (
    HistoriqueStats,
    NB_POINTS_MAX,
    date_docker_fr,
    debit_lisible,
    depuis_docker_fr,
    echantillon_application,
    octets_lisibles,
    pourcentage_lisible,
    ports_lisibles,
)
from core.backup_storage import destination_sauvegarde
from ui.lien_web_console import (
    AIDE_LIEN_CONSOLE,
    LIBELLE_LIEN_CONSOLE,
    ouvrir_lien_console,
)
from core.terminal_externe import (
    TerminalIndisponible,
    commande_shell_conteneur,
    ouvrir_terminal_session,
)
from core.docker_api import (
    ContainerInfo,
    extract_web_ports,
    parse_docker_mounts,
    parse_docker_ps,
    parse_docker_stats,
)
from ui.helpers import (
    ColonnesSecondaires,
    DynamicStackedWidget,
    amorcer_sudo,
    FlowLayout,
    hauteur_selon_lignes,
    adapter_dialogue_ecran,
    carte,
    confirm_action,
    avatar_application,
    etiquette,
    pastille,
    pastille_pixmap,
    show_error,
    style_etiquette,
    TuileTendance,
    sudo_si_disponible,
    texte_carte,
    preparer_sudo,
)
from ui.console_interactive import ConsoleInteractive
from ui.vue_fichiers import VueFichiers
from core import liste_fichiers as lf
from core.glances import NOM_CONTENEUR_COLLECTEUR
from modules import nextcloud as nextcloud_mod

CMD_DOCKER_PS = "docker ps -a --no-trunc --format '{{json .}}'"
CMD_DOCKER_STATS = "docker stats --no-stream --format '{{json .}}'"
CMD_DOCKER_MOUNTS = (
    'ids=$(docker ps -aq --no-trunc); [ -n "$ids" ] && '
    "docker inspect --format '{{.Name}}|{{json .Mounts}}' $ids"
)
_ACTIONS = {"start": "Démarrer", "stop": "Arrêter", "restart": "Redémarrer"}


@dataclass(frozen=True)
class ApplicationVue:
    """Une application affichée : un projet Compose ou un conteneur autonome."""

    identifiant: str
    nom: str
    conteneurs: tuple[ContainerInfo, ...]
    services_declares: tuple[object, ...] = ()


def regrouper_applications(conteneurs, services_declares=()) -> list[ApplicationVue]:
    """Regroupe par stack Compose ; un conteneur hors stack reste une application."""
    groupes: dict[str, list[ContainerInfo]] = {}
    for conteneur in conteneurs or []:
        cle = f"stack:{conteneur.stack}" if conteneur.stack else f"conteneur:{conteneur.name}"
        groupes.setdefault(cle, []).append(conteneur)

    resultat: list[ApplicationVue] = []
    for cle, membres in groupes.items():
        noms = {c.name for c in membres}
        declares = tuple(s for s in services_declares or [] if s.conteneur in noms)
        stack = membres[0].stack
        if stack:
            nom = stack.replace("-", " ").replace("_", " ").strip().title()
        elif declares:
            nom = str(declares[0].nom).strip() or membres[0].name
        else:
            nom = membres[0].name
        resultat.append(ApplicationVue(cle, nom, tuple(membres), declares))

    # Les applications qui tournent remontent, puis ordre alphabétique stable.
    return sorted(
        resultat,
        key=lambda app: (not any(c.running for c in app.conteneurs), app.nom.casefold()),
    )


# Conteneurs FACULTATIFS d'une application : arrêtés, ils ne la rendent pas
# « partiellement active ». Le seul cas aujourd'hui est le collecteur
# d'historique de Glances, que l'interrupteur « Garder l'historique sur le
# serveur » (Supervision) arrête exprès : sans cette exception, couper
# l'historique faisait passer Glances en orange (« tourne à moitié : 1 sur 2 »).
# Un conteneur arrêté d'une autre stack (Nextcloud…) reste signalé.
CONTENEURS_FACULTATIFS = frozenset({NOM_CONTENEUR_COLLECTEUR})


def conteneurs_attendus(application: ApplicationVue) -> tuple[ContainerInfo, ...]:
    """Conteneurs qui DOIVENT tourner pour que l'application soit « active ».

    Retire un conteneur facultatif seulement s'il est arrêté (`exited`) : un
    collecteur qui redémarre en boucle ou en mauvaise santé reste compté, et
    signalé. Si l'application ne contenait que lui, rien n'est retiré (une
    application ne doit jamais se retrouver sans conteneur).
    """
    membres = application.conteneurs
    attendus = tuple(
        c for c in membres
        if not (
            c.name in CONTENEURS_FACULTATIFS
            and str(c.state or "").strip().casefold() == "exited"
        )
    )
    return attendus or membres


def etat_application(application: ApplicationVue) -> tuple[str, str]:
    """Résumé humain et niveau de couleur d'une application."""
    membres = conteneurs_attendus(application)
    if any(c.health == "unhealthy" for c in membres):
        return ("dégradée", "danger")
    actifs = sum(1 for c in membres if c.running)
    if actifs == len(membres):
        return ("active", "ok")
    if actifs:
        return (f"partiellement active ({actifs}/{len(membres)})", "warning")
    return ("arrêtée", "warning")


def commande_action(action: str, noms: list[str]) -> str:
    """Commande Docker sûre pour agir sur tous les conteneurs d'une application."""
    if action not in _ACTIONS:
        raise ValueError(f"Action Docker inconnue : {action}")
    propres = [str(nom).strip() for nom in noms if str(nom).strip()]
    if not propres:
        raise ValueError("Aucun conteneur à piloter.")
    return f"docker {action} " + " ".join(shlex.quote(nom) for nom in propres)


def commande_analyse_stockage(chemin: str) -> str:
    """Construit la lecture de taille et d'espace disque d'un stockage."""
    if not posixpath.isabs(chemin or ""):
        raise ValueError("Le chemin du stockage doit être absolu.")
    cible = shlex.quote(posixpath.normpath(chemin))
    script = (
        f"du -sh -- {cible}; printf '\\n__DF__\\n'; "
        f"df -hP -- {cible}"
    )
    return "sudo sh -c " + shlex.quote(script)


def parse_analyse_stockage(sortie: str) -> tuple[str, str, str, str] | None:
    """Retourne (taille utilisée, disque, libre, occupation) depuis du + df."""
    partie_du, marqueur, partie_df = (sortie or "").partition("__DF__")
    if not marqueur:
        return None
    lignes_du = [ligne.strip() for ligne in partie_du.splitlines() if ligne.strip()]
    lignes_df = [ligne.strip() for ligne in partie_df.splitlines() if ligne.strip()]
    if not lignes_du or len(lignes_df) < 2:
        return None
    champs_du = lignes_du[-1].split(maxsplit=1)
    champs_df = lignes_df[-1].split(maxsplit=5)
    if len(champs_du) < 1 or len(champs_df) < 6:
        return None
    return champs_du[0], champs_df[1], champs_df[3], champs_df[4]


def commande_liste_stockage(chemin: str) -> str:
    """Décrit la racine, liste son contenu et lit la place libre (champs NUL-délimités).

    Six champs par enregistrement (27/11/2026) : genre, octets, horodatage
    (`%T@`, secondes UTC — converties à l'heure du PC à l'affichage), propriétaire,
    droits octaux, nom. Deux enregistrements spéciaux : `R` (genre de la racine)
    en tête, `P` (total et libre en Ko, `df -Pk`) en fin. Lecture seule, en sudo
    car le dossier d'une stack peut n'être lisible que par root.
    """
    if not posixpath.isabs(chemin or ""):
        raise ValueError("Le chemin du stockage doit être absolu.")
    cible = shlex.quote(posixpath.normpath(chemin))
    format_find = "-printf '%y\\0%s\\0%T@\\0%u\\0%m\\0%f\\0'"
    script = (
        f"if [ -L {cible} ]; then t=l; "
        f"elif [ -d {cible} ]; then t=d; "
        f"elif [ -f {cible} ]; then t=f; else t=x; fi; "
        "{ printf '%s\\0%s\\0%s\\0%s\\0%s\\0%s\\0' R 0 '' '' '' \"$t\"; "
        f"if [ \"$t\" = d ]; then find {cible} -mindepth 1 -maxdepth 1 {format_find}; "
        f"elif [ \"$t\" != x ]; then find {cible} -maxdepth 0 {format_find}; fi; "
        f"if [ \"$t\" != x ]; then pl=$(df -Pk -- {cible} 2>/dev/null "
        "| awk 'NR==2{print $2\" \"$4}'); set -- $pl; "
        "printf '%s\\0%s\\0%s\\0%s\\0%s\\0%s\\0' P \"${1:-}\" \"${2:-}\" '' '' ''; fi; "
        "} | base64 -w0"
    )
    return "sudo sh -c " + shlex.quote(script)


def commande_preparation_telechargement(
    chemin: str, est_dossier: bool = False
) -> str:
    """Prépare un fichier, ou l'archive d'un dossier, pour le transfert SFTP."""
    if not posixpath.isabs(chemin or ""):
        raise ValueError("Le chemin du fichier doit être absolu.")
    normalise = posixpath.normpath(chemin)
    cible = shlex.quote(normalise)
    if est_dossier:
        if normalise == "/":
            raise ValueError("Le téléchargement de la racine système est interdit.")
        parent = shlex.quote(posixpath.dirname(normalise))
        nom = shlex.quote(posixpath.basename(normalise))
        copie = f"tar -czf \"$tmp\" -C {parent} -- {nom}"
    else:
        copie = f"cat -- {cible} > \"$tmp\""
    script = (
        "tmp=$(mktemp /tmp/gestionnaire-stockage.XXXXXX) || exit 1; "
        f"{copie} || {{ rm -f -- \"$tmp\"; exit 1; }}; "
        "if [ -n \"${SUDO_UID:-}\" ]; then "
        "chown \"$SUDO_UID:${SUDO_GID:-$SUDO_UID}\" \"$tmp\" || "
        "{ rm -f -- \"$tmp\"; exit 1; }; fi; "
        "chmod 600 \"$tmp\" || { rm -f -- \"$tmp\"; exit 1; }; "
        "printf '%s\\n' \"$tmp\""
    )
    return "sudo sh -c " + shlex.quote(script)


def commande_preparation_telechargement_multiple(dossier: str, noms) -> str:
    """Prépare UNE archive tar.gz de plusieurs éléments d'un même dossier (27/11/2026).

    Même dossier temporaire privé et même ménage que pour un seul élément
    (`commande_preparation_telechargement`). Les noms sont des noms simples
    du dossier affiché : jamais de chemin, jamais « .. »."""
    if not posixpath.isabs(dossier or ""):
        raise ValueError("Le chemin du dossier doit être absolu.")
    propres = [str(n) for n in noms or []]
    if not propres:
        raise ValueError("Rien à télécharger.")
    for nom in propres:
        if nom_fichier_envoi_valide(nom):
            raise ValueError(f"Nom inattendu dans la sélection : « {nom} ».")
    parent = shlex.quote(posixpath.normpath(dossier))
    liste = " ".join(shlex.quote(n) for n in propres)
    script = (
        "tmp=$(mktemp /tmp/gestionnaire-stockage.XXXXXX) || exit 1; "
        f"tar -czf \"$tmp\" -C {parent} -- {liste} || {{ rm -f -- \"$tmp\"; exit 1; }}; "
        "if [ -n \"${SUDO_UID:-}\" ]; then "
        "chown \"$SUDO_UID:${SUDO_GID:-$SUDO_UID}\" \"$tmp\" || "
        "{ rm -f -- \"$tmp\"; exit 1; }; fi; "
        "chmod 600 \"$tmp\" || { rm -f -- \"$tmp\"; exit 1; }; "
        "printf '%s\\n' \"$tmp\""
    )
    return "sudo sh -c " + shlex.quote(script)


def chemin_temporaire_telechargement(sortie: str) -> str:
    """Valide le chemin temporaire renvoyé avant transfert ou suppression."""
    chemin = (sortie or "").strip()
    nom = posixpath.basename(chemin)
    if (
        posixpath.dirname(chemin) == "/tmp"
        and nom.startswith("gestionnaire-stockage.")
        and len(nom) > len("gestionnaire-stockage.")
        and "/" not in nom
    ):
        return chemin
    return ""


# Plafond d'un envoi : un fichier de configuration, un certificat ou une icône
# n'en approchent pas. Au-delà, c'est un transfert de données, pas un geste ici.
PLAFOND_ENVOI = 50 * 1024 * 1024

CMD_PREPARER_ENVOI = "mktemp -d /tmp/gestionnaire-envoi.XXXXXX"
_NOM_FICHIER_ENVOI = "envoi"


def nom_fichier_envoi_valide(nom: str) -> str:
    """Explique pourquoi `nom` ne peut pas être un nom de fichier envoyé, ou ""."""
    nom = nom or ""
    if not nom or nom in {".", ".."} or "/" in nom or "\0" in nom or "\n" in nom:
        return "Le nom du fichier doit être un nom simple, sans barre oblique."
    return ""


def dossier_temporaire_envoi(sortie: str) -> str:
    """Valide le dossier privé (mode 700) créé pour recevoir un envoi, ou ""."""
    chemin = (sortie or "").strip()
    nom = posixpath.basename(chemin)
    if (
        posixpath.dirname(chemin) == "/tmp"
        and nom.startswith("gestionnaire-envoi.")
        and len(nom) > len("gestionnaire-envoi.")
    ):
        return chemin
    return ""


def fichier_temporaire_envoi(dossier: str) -> str:
    """Chemin, dans le dossier privé, où `sftp_put` dépose le fichier envoyé."""
    return posixpath.join(dossier, _NOM_FICHIER_ENVOI)


def commande_nettoyage_envoi(dossier: str) -> str:
    """Retire le fichier déposé (et son `.part`) puis le dossier — sans `rm -r`."""
    if not dossier_temporaire_envoi(dossier):
        raise ValueError("Dossier temporaire d'envoi invalide.")
    fichier = fichier_temporaire_envoi(dossier)
    return (
        f"rm -f -- {shlex.quote(fichier)} {shlex.quote(fichier + '.part')}; "
        f"rmdir -- {shlex.quote(dossier)}"
    )


def commande_envoi_fichier(
    source: str, chemin: str, stacks_dir: str = "/opt/stacks", disque: str = ""
) -> str:
    """Place le fichier déposé en `source` à `chemin`, dans le dossier d'une stack.

    Gardes REJOUÉES côté serveur (le dossier a pu changer depuis l'affichage) :
    chemin réel du dossier identique au chemin demandé (pas de lien symbolique),
    cible sous `<stacks_dir>/<stack>/`, cible absente ou fichier ordinaire, aucun
    conteneur en marche ne monte ce fichier précis.
    Remplacement : l'ancien fichier est copié en `.bak-<horodatage>` (rotation
    de l'éditeur, `MAX_SAUVEGARDES`), le nouveau reprend son propriétaire et ses
    droits. Création : propriétaire du dossier, droits 644 — jamais exécutable.
    Le fichier est d'abord copié dans le dossier cible puis renommé : un envoi
    interrompu ne laisse jamais un fichier à moitié écrit à la place de l'autre.
    Codes de sortie : 3 = chemin refusé, 4 = fichier monté par un conteneur.
    `disque` (point de montage d'un disque de données, 16/11/2026) : zone = ce
    disque, toujours monté au moment d'écrire ; pas de refus pour un conteneur
    en marche (l'appli prévient avant, c'est le choix de Yannis).
    """
    from core.edition_fichier import MAX_SAUVEGARDES, _ROTATION

    motif = _motif_zone(chemin, stacks_dir, disque)
    if motif:
        raise ValueError(motif)
    if not dossier_temporaire_envoi(posixpath.dirname(source)):
        raise ValueError("Fichier temporaire d'envoi invalide.")
    erreur_nom = nom_fichier_envoi_valide(posixpath.basename(chemin))
    if erreur_nom:
        raise ValueError(erreur_nom)
    rotation = _ROTATION.replace("__MAX_SAUVEGARDES__", str(MAX_SAUVEGARDES))
    script = (
        f"s={shlex.quote(source)}; t={shlex.quote(posixpath.normpath(chemin))}; "
        f"z={shlex.quote(_racine_zone(stacks_dir, disque))}\n"
        '[ -f "$s" ] && [ ! -L "$s" ] || '
        '{ echo "Refus : fichier déposé introuvable." >&2; exit 3; }\n'
        'd=$(dirname -- "$t"); rd=$(realpath -e -- "$d") || exit 3\n'
        'if [ "$rd" != "$d" ]; then '
        'echo "Refus : le chemin passe par un lien symbolique." >&2; exit 3; fi\n'
        + _garde_zone_sh("$t", disque)
        + 'if [ -L "$t" ]; then '
        'echo "Refus : la cible est un lien symbolique." >&2; exit 3; fi\n'
        'if [ -e "$t" ]; then\n'
        '  [ -f "$t" ] || { echo "Refus : la cible n\'est pas un fichier ordinaire." '
        ">&2; exit 3; }\n"
        + ("" if disque else (
            '  ids=$(docker ps -q --no-trunc)\n'
            '  if [ -n "$ids" ]; then\n'
            "    docker inspect --format '{{range .Mounts}}{{.Source}}{{println}}{{end}}' $ids"
            ' | while IFS= read -r m; do if [ "$m" = "$t" ]; then exit 4; fi; done || { '
            'echo "Refus : un conteneur en marche monte ce fichier. '
            'Arrêtez l\'application puis recommencez." >&2; exit 4; }\n'
            "  fi\n"
        ))
        + "fi\n"
        'p=$(mktemp -- "$d/.gs-envoi.XXXXXX") || exit 1\n'
        "trap 'rm -f -- \"$p\"' EXIT\n"
        'cp -- "$s" "$p" || exit 1\n'
        'if [ -e "$t" ]; then\n'
        '  F="$t"; B="$t.bak-$(date +%Y%m%d-%H%M%S)"\n'
        '  [ ! -e "$B" ] || B="$B-$$"\n'
        '  cp -p -- "$t" "$B" || { echo "Sauvegarde impossible : rien n\'a été remplacé." '
        ">&2; exit 5; }\n"
        '  chown --reference="$t" -- "$p" && chmod --reference="$t" -- "$p" || exit 1\n'
        "else\n"
        '  chown --reference="$d" -- "$p" && chmod 644 -- "$p" || exit 1\n'
        "fi\n"
        'mv -f -- "$p" "$t" || exit 1\n'
        'if [ -n "${B:-}" ]; then\n'
        + rotation
        + "fi\n"
    )
    return "sudo sh -c " + shlex.quote(script)


# ----------------------------------------------------------------------------
#  Envoi d'un DOSSIER complet (récursif)
# ----------------------------------------------------------------------------
# Le dossier est empaqueté sur le PC en une archive tar.gz (fichiers ordinaires
# et dossiers seulement), envoyée par le même chemin qu'un fichier (dossier
# privé /tmp, empreinte vérifiée), puis décompressée côté serveur dans un
# dossier caché de la stack avant d'être renommé à sa place : la cible
# n'apparaît que complète. Un dossier du même nom n'est jamais fusionné ni
# remplacé : l'envoi est refusé.
# Pas de plafond fixe (choix de Yannis, 16/11/2026) : seule compte la place
# réelle, vérifiée AVANT l'envoi sur le PC (archive) et sur le serveur
# (archive dans /tmp + dossier décompressé), puis revérifiée au moment de
# décompresser.
_MARGE_ARCHIVE = 1024 * 1024        # en-têtes gzip, fin d'archive…
_ENTETE_TAR = 1024                  # majorant d'en-tête par élément (512 réels)


class EnvoiAnnule(Exception):
    """Levée par la construction de l'archive quand l'envoi est annulé."""


@dataclass
class InventaireDossier:
    """Ce qui sera envoyé : entrées (chemin local, nom dans l'archive, est_dossier)."""

    nom: str = ""
    entrees: list = None
    fichiers: int = 0
    dossiers: int = 0
    taille: int = 0
    ignores: int = 0
    erreur: str = ""


def _nom_normalise(nom: str) -> str:
    """Nom en forme Unicode composée (NFC) : « é » s'écrit pareil d'où qu'il vienne."""
    return unicodedata.normalize("NFC", nom or "")


def _est_lien(chemin: str) -> bool:
    """Lien symbolique ou jonction Windows : jamais suivi ni envoyé."""
    est_jonction = getattr(os.path, "isjunction", None)
    return os.path.islink(chemin) or bool(est_jonction and est_jonction(chemin))


def inventaire_dossier_local(dossier: str, annulation=None) -> InventaireDossier:
    """Parcourt `dossier` (sans suivre les liens) et prépare la liste à archiver.

    Tourne dans un thread de travail : un gros dossier peut être long à
    parcourir. `annulation` (threading.Event) est consultée à chaque dossier.
    """
    inv = InventaireDossier(entrees=[])
    dossier = os.path.normpath(dossier or "")
    inv.nom = _nom_normalise(os.path.basename(dossier))
    erreur_nom = nom_fichier_envoi_valide(inv.nom)
    if erreur_nom or not os.path.isdir(dossier):
        inv.erreur = "Ce dossier ne peut pas être envoyé (nom ou emplacement invalide)."
        return inv
    if _est_lien(dossier):
        inv.erreur = "Ce dossier est un lien : choisissez le dossier réel."
        return inv
    inv.entrees.append((dossier, inv.nom, True))
    inv.dossiers = 1
    for racine, sous_dossiers, fichiers in os.walk(dossier, followlinks=False):
        if annulation is not None and annulation.is_set():
            raise EnvoiAnnule()
        relatif = os.path.relpath(racine, dossier)
        prefixe = inv.nom if relatif == "." else posixpath.join(
            inv.nom, *[_nom_normalise(p) for p in relatif.split(os.sep)]
        )
        gardes = []
        for nom in sorted(sous_dossiers):
            chemin = os.path.join(racine, nom)
            if _est_lien(chemin) or nom_fichier_envoi_valide(_nom_normalise(nom)):
                inv.ignores += 1
                continue
            gardes.append(nom)
            inv.dossiers += 1
            inv.entrees.append((chemin, posixpath.join(prefixe, _nom_normalise(nom)), True))
        # On ne descend que dans les dossiers retenus (os.walk relit la liste).
        sous_dossiers[:] = gardes
        for nom in sorted(fichiers):
            chemin = os.path.join(racine, nom)
            if (
                _est_lien(chemin)
                or not os.path.isfile(chemin)
                or nom_fichier_envoi_valide(_nom_normalise(nom))
            ):
                inv.ignores += 1
                continue
            try:
                inv.taille += os.path.getsize(chemin)
            except OSError as exc:
                inv.erreur = f"Fichier illisible : {chemin} ({exc})"
                return inv
            inv.fichiers += 1
            inv.entrees.append((chemin, posixpath.join(prefixe, _nom_normalise(nom)), False))
    return inv


def taille_max_archive(inventaire: InventaireDossier) -> int:
    """Majorant de la taille de l'archive : données + 1 % + en-têtes + marge.

    gzip ne grossit presque pas un fichier déjà compressé (photo, vidéo) ;
    le 1 % couvre largement ce cas défavorable.
    """
    elements = inventaire.fichiers + inventaire.dossiers
    return (
        inventaire.taille + inventaire.taille // 100
        + elements * _ENTETE_TAR + _MARGE_ARCHIVE
    )


def motif_place_locale_insuffisante(besoin: int, dossier_temp: str = "") -> str:
    """Explique pourquoi le PC ne peut pas préparer l'archive, ou ""."""
    import shutil

    dossier_temp = dossier_temp or tempfile.gettempdir()
    try:
        libre = shutil.disk_usage(dossier_temp).free
    except OSError as exc:
        return f"Impossible de lire la place libre sur ce PC ({exc})."
    if libre >= besoin:
        return ""
    return (
        f"Pas assez de place sur ce PC pour préparer l'envoi : il faut environ "
        f"{_taille_humaine(besoin)} dans {dossier_temp}, il reste "
        f"{_taille_humaine(libre)}."
    )


def commande_place_envoi_dossier(parent: str, taille_archive: int, taille: int) -> str:
    """Vérifie, AVANT l'envoi, que le serveur peut recevoir l'archive et le dossier.

    L'archive arrive dans /tmp, le dossier décompressé dans `parent` : si les
    deux sont sur le même disque, il faut la somme des deux. Lecture seule ;
    en sudo car le dossier d'une stack peut n'être lisible que par root.
    Code 3 = place insuffisante, avec un message en clair.
    """
    if not posixpath.isabs(parent or ""):
        raise ValueError("Le chemin du dossier doit être absolu.")
    ka = max(0, int(taille_archive)) // 1024 + 1
    kd = max(0, int(taille)) // 1024 + 1024
    script = (
        f"d={shlex.quote(posixpath.normpath(parent))}; ka={ka}; kd={kd}\n"
        "lt=$(df -Pk -- /tmp | awk 'NR==2{print $4}')\n"
        "ld=$(df -Pk -- \"$d\" | awk 'NR==2{print $4}')\n"
        '[ -n "$lt" ] && [ -n "$ld" ] || '
        '{ echo "Lecture de la place libre impossible sur le serveur." >&2; exit 1; }\n'
        'if [ "$(stat -c %d -- /tmp)" = "$(stat -c %d -- "$d")" ]; then\n'
        '  b=$((ka + kd))\n'
        '  [ "$lt" -ge "$b" ] || { echo "Pas assez de place sur le serveur : il faut '
        'environ $((b / 1024)) Mo (archive + dossier), il reste $((lt / 1024)) Mo." '
        ">&2; exit 3; }\n"
        "else\n"
        '  [ "$lt" -ge "$ka" ] || { echo "Pas assez de place dans l\'espace temporaire '
        'du serveur (/tmp) pour recevoir l\'archive : il faut environ $((ka / 1024)) Mo, '
        'il reste $((lt / 1024)) Mo." >&2; exit 3; }\n'
        '  [ "$ld" -ge "$kd" ] || { echo "Pas assez de place sur le disque de destination '
        'du serveur : il faut environ $((kd / 1024)) Mo, il reste $((ld / 1024)) Mo." '
        ">&2; exit 3; }\n"
        "fi\n"
    )
    return "sudo sh -c " + shlex.quote(script)


def delai_installation_dossier(taille: int) -> int:
    """Délai (s) laissé à la décompression côté serveur : 10 min + 1 s par 5 Mo.

    Le délai SSH porte sur le silence de la commande ; une décompression de
    plusieurs Go reste muette longtemps.
    """
    return 600 + max(0, int(taille)) // (5 * 1024 * 1024)


def construire_archive_envoi(entrees, cible: str, annulation=None) -> None:
    """Écrit l'archive tar.gz de `entrees` dans `cible` (thread de travail).

    Propriétaire 0 et droits neutres (755 / 644) : le serveur les réécrit de
    toute façon, mais l'archive ne transporte rien d'exécutable ni d'identité
    du PC. `annulation` (threading.Event) est consultée entre chaque fichier.
    """
    # Niveau 6 : bon compromis vitesse/taille (le 9 par défaut est lent).
    with tarfile.open(cible, "w:gz", compresslevel=6) as tar:
        for chemin, nom_archive, est_dossier in entrees:
            if annulation is not None and annulation.is_set():
                raise EnvoiAnnule()
            info = tarfile.TarInfo(nom_archive)
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            try:
                info.mtime = int(os.path.getmtime(chemin))
            except OSError:
                info.mtime = 0
            if est_dossier:
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                tar.addfile(info)
                continue
            info.type = tarfile.REGTYPE
            info.mode = 0o644
            with open(chemin, "rb") as source:
                source.seek(0, os.SEEK_END)
                info.size = source.tell()
                source.seek(0)
                tar.addfile(info, source)


def commande_envoi_dossier(
    source: str, chemin: str, taille: int = 0, stacks_dir: str = "/opt/stacks",
    disque: str = "",
) -> str:
    """Décompresse l'archive déposée en `source` pour créer le dossier `chemin`.

    Gardes REJOUÉES côté serveur : chemin réel du parent identique au chemin
    demandé (pas de lien symbolique), cible sous `<stacks_dir>/<stack>/`, cible
    ABSENTE (jamais de fusion ni de remplacement), archive ne contenant que des
    fichiers ordinaires et des dossiers, tous sous le nom attendu, sans « .. »,
    place libre suffisante (`taille` octets décompressés + 1 Mo de marge).
    Décompression dans un dossier caché `.gs-envoi.*` du même parent, puis
    propriétaire du parent, droits 755 (dossiers) / 644 (fichiers, jamais
    exécutables), et renommage final. Pas de `rm -r` : si la décompression
    échoue, le dossier partiel est laissé et son chemin est donné.
    Code de sortie : 3 = refus (rien n'a été écrit dans la stack).
    `disque` (point de montage d'un disque de données, 16/11/2026) : zone = ce
    disque, toujours monté au moment d'écrire ; pas de refus pour un conteneur
    en marche (l'appli prévient avant, c'est le choix de Yannis).
    """
    motif = _motif_zone(chemin, stacks_dir, disque)
    if motif:
        raise ValueError(motif)
    if not dossier_temporaire_envoi(posixpath.dirname(source)):
        raise ValueError("Archive temporaire d'envoi invalide.")
    nom = posixpath.basename(posixpath.normpath(chemin))
    erreur_nom = nom_fichier_envoi_valide(nom)
    if erreur_nom:
        raise ValueError("Le nom du dossier doit être un nom simple, sans barre oblique.")
    besoin_ko = max(0, int(taille)) // 1024 + 1024
    partiel = (
        'echo "Décompression interrompue : le dossier partiel $p est resté sur le '
        'serveur, rien n\'a été mis à la place prévue." >&2; exit 1'
    )
    script = (
        f"s={shlex.quote(source)}; t={shlex.quote(posixpath.normpath(chemin))}; "
        f"z={shlex.quote(_racine_zone(stacks_dir, disque))}; n={shlex.quote(nom)}; "
        f"k={besoin_ko}\n"
        '[ -f "$s" ] && [ ! -L "$s" ] || '
        '{ echo "Refus : archive déposée introuvable." >&2; exit 3; }\n'
        'd=$(dirname -- "$t"); rd=$(realpath -e -- "$d") || exit 3\n'
        'if [ "$rd" != "$d" ]; then '
        'echo "Refus : le chemin passe par un lien symbolique." >&2; exit 3; fi\n'
        + _garde_zone_sh("$t", disque)
        + 'if [ -e "$t" ] || [ -L "$t" ]; then '
        'echo "Refus : « $n » existe déjà dans ce dossier. Renommez votre dossier '
        'ou supprimez l\'existant d\'abord." >&2; exit 3; fi\n'
        'l=$(tar -tzf "$s") || { echo "Refus : archive illisible." >&2; exit 3; }\n'
        "printf '%s\\n' \"$l\" | while IFS= read -r m; do "
        'case "$m" in "$n"|"$n"/*) ;; *) exit 3;; esac; '
        'case "/$m/" in */../*|*/./*) exit 3;; esac; done || '
        '{ echo "Refus : contenu de l\'archive inattendu." >&2; exit 3; }\n'
        "if tar -tvzf \"$s\" | cut -c1 | grep -q '[^-d]'; then "
        'echo "Refus : l\'archive contient autre chose que des fichiers et des '
        'dossiers." >&2; exit 3; fi\n'
        "a=$(df -Pk -- \"$d\" | awk 'NR==2{print $4}')\n"
        'if [ "${a:-0}" -lt "$k" ]; then '
        'echo "Refus : pas assez de place libre sur le serveur." >&2; exit 3; fi\n'
        'p=$(mktemp -d -- "$d/.gs-envoi.XXXXXX") || exit 1\n'
        'tar -xzf "$s" -C "$p" --no-same-owner --no-same-permissions || { '
        + partiel + "; }\n"
        '[ -d "$p/$n" ] && [ ! -L "$p/$n" ] || { ' + partiel + "; }\n"
        'chown -R --reference="$d" -- "$p/$n" '
        '&& find "$p/$n" -type d -exec chmod 755 {} + '
        '&& find "$p/$n" -type f -exec chmod 644 {} + || { ' + partiel + "; }\n"
        'if [ -e "$t" ] || [ -L "$t" ]; then '
        'echo "Refus : « $n » est apparu entre-temps ; la copie reçue est restée '
        'dans $p." >&2; exit 1; fi\n'
        'mv -T -- "$p/$n" "$t" || { ' + partiel + "; }\n"
        'rmdir -- "$p"\n'
    )
    return "sudo sh -c " + shlex.quote(script)


def commande_point_montage_volume(nom: str) -> str:
    """Résout un volume nommé sans supposer l'emplacement de Docker."""
    if not (nom or "").strip():
        raise ValueError("Le nom du volume est vide.")
    return (
        "docker volume inspect --format '{{.Mountpoint}}' "
        + shlex.quote(nom.strip())
    )


_RACINES_SYSTEME_PROTEGEES = {
    "/",
    "/bin",
    "/boot",
    "/dev",
    "/etc",
    "/home",
    "/lib",
    "/lib64",
    "/media",
    "/mnt",
    "/opt",
    "/proc",
    "/root",
    "/run",
    "/sbin",
    "/srv",
    "/sys",
    "/tmp",
    "/usr",
    "/var",
}


# Un dossier des stacks posé sur l'une de ces racines rendrait la « zone
# autorisée » bien trop large (`/home/<n'importe qui>/…`) : on refuse alors toute
# suppression plutôt que de faire confiance au réglage. `/opt`, `/srv`, `/mnt` et
# `/media` restent admis, ce sont des emplacements de stacks plausibles.
_DOSSIERS_STACKS_REFUSES = _RACINES_SYSTEME_PROTEGEES - {"/opt", "/srv", "/mnt", "/media"}

# Lecture des montages des SEULS conteneurs en marche (`docker ps` sans `-a`),
# rejouée au moment du clic : l'état affiché par la page peut dater.
CMD_MONTAGES_EN_MARCHE = (
    'ids=$(docker ps -q --no-trunc); [ -z "$ids" ] || '
    "docker inspect --format '{{.Name}}|{{json .Mounts}}' $ids"
)


def motif_suppression_refusee(
    chemin: str, type_stockage: str = "bind", stacks_dir: str = "/opt/stacks"
) -> str:
    """Explique pourquoi un stockage ne peut pas être supprimé ici, ou "".

    Règle du 28/09/2026 (à la demande de Yannis) : la suppression d'un dossier
    de l'hôte reste un geste ACCOMPAGNÉ — mieux vaut un bouton encadré qu'un
    débutant seul dans un terminal — mais seulement À L'INTÉRIEUR du dossier
    d'une stack (`<stacks_dir>/<stack>/…`). Ailleurs, le dossier peut appartenir
    au système (`/etc/localtime`, `/var/run/docker.sock`) ou à plusieurs
    applications à la fois. Un volume Docker n'est pas concerné : c'est
    `docker volume rm`, et Docker refuse de lui-même un volume encore utilisé.
    """
    if type_stockage == "volume":
        return ""
    if not posixpath.isabs(chemin or ""):
        return "Le chemin de ce stockage n'est pas un chemin absolu : impossible de le vérifier."
    zone = chemins_serveur.propre(stacks_dir or "")
    # Règle unique (core/chemins_serveur.py, 22/12/2026) : un dossier des
    # stacks DANS le système (/usr/share/stacks, /var/lib/…) est refusé aussi,
    # pas seulement les racines elles-mêmes. Un sous-dossier de /root
    # (/root/stacks, compte SSH root) reste admis, comme dans les Réglages.
    if (not posixpath.isabs(zone) or zone in _DOSSIERS_STACKS_REFUSES
            or chemins_serveur.racine_systeme(zone, sous_root=True)):
        return (
            f"Le dossier des stacks déclaré dans les réglages (« {stacks_dir} ») "
            "n'est pas un emplacement sûr : la suppression est désactivée tant "
            "qu'il n'est pas corrigé (Réglages → Serveur)."
        )
    cible = posixpath.normpath(chemin)
    relatif = posixpath.relpath(cible, zone) if cible.startswith(zone + "/") else ""
    parties = [p for p in relatif.split("/") if p] if relatif else []
    if not parties or ".." in parties:
        return (
            "La suppression n'est proposée que pour ce qui se trouve À L'INTÉRIEUR "
            f"du dossier d'une stack ({zone}/<nom de la stack>/…). Ce stockage est "
            "en dehors : il peut appartenir au système ou être partagé par "
            "plusieurs applications, et l'effacer pourrait casser bien plus que "
            "cette application. S'il faut vraiment le supprimer, c'est un geste "
            "à faire en connaissance de cause, depuis la Console."
        )
    if len(parties) == 1:
        return (
            f"« {cible} » est le dossier de la stack elle-même : il contient sa "
            "définition (compose.yaml, .env). Le supprimer ferait disparaître "
            "l'application entière — seul ce qu'il contient peut être supprimé ici."
        )
    return ""



# ----------------------------------------------------------------------------
#  Zone « disque de données » (16/11/2026, choix de Yannis)
# ----------------------------------------------------------------------------
# Ouvert depuis Stockage → Disques sur un disque de DONNÉES monté, l'explorateur
# propose les mêmes gestes que dans une stack (envoyer un fichier ou un dossier,
# renommer, supprimer un fichier), partout À L'INTÉRIEUR du point de montage.
# Différence voulue : un conteneur en marche ne BLOQUE pas le geste ; l'appli
# liste avant confirmation les conteneurs qui utilisent l'endroit et conseille
# de les arrêter. Restent hors de portée : le point de montage lui-même,
# la suppression d'un dossier (jamais de `rm -r` hors du dossier d'une stack),
# et le disque système ou de sauvegarde (explorés en lecture seule).
# Côté serveur, chaque commande revérifie que le disque est TOUJOURS monté à
# cet endroit : démonté, le dossier vide resté à sa place appartient au disque
# système, et on y écrirait sans le savoir.
def motif_zone_disque(chemin: str, disque: str) -> str:
    """Pourquoi `chemin` ne peut pas être modifié sur ce disque de données, ou ""."""
    if not posixpath.isabs(disque or ""):
        return "Le point de montage de ce disque n'est pas un chemin absolu."
    zone = posixpath.normpath(disque)
    if zone == "/" or zone in _RACINES_SYSTEME_PROTEGEES:
        return (
            f"« {zone} » appartient au système : les modifications n'y sont pas "
            "proposées."
        )
    if not posixpath.isabs(chemin or ""):
        return "Ce chemin n'est pas un chemin absolu : impossible de le vérifier."
    cible = posixpath.normpath(chemin)
    if not cible.startswith(zone.rstrip("/") + "/"):
        return (
            f"Seul ce qui se trouve à l'intérieur de {zone} peut être modifié ici, "
            "jamais le point de montage lui-même."
        )
    return ""


def _motif_zone(chemin: str, stacks_dir: str, disque: str = "") -> str:
    """Règle de la zone d'écriture : disque de données si `disque`, sinon stack."""
    if disque:
        return motif_zone_disque(chemin, disque)
    return motif_suppression_refusee(chemin, "bind", stacks_dir)


def _racine_zone(stacks_dir: str, disque: str = "") -> str:
    """Valeur de `$z` dans les scripts : le point de montage, ou le dossier des stacks."""
    return posixpath.normpath(disque or stacks_dir)


def _garde_zone_sh(variable: str, disque: str = "") -> str:
    """Garde shell (rejouée sur le serveur) : `variable` est dans la zone `$z`.

    Stack : au moins `$z/<stack>/<élément>`. Disque : le disque est toujours
    monté sur `$z`, et l'élément est à l'intérieur (jamais `$z` lui-même)."""
    if disque:
        return (
            'mountpoint -q -- "$z" || { echo "Refus : le disque n\'est plus monté '
            'sur $z." >&2; exit 3; }\n'
            f'case "{variable}" in "$z"/?*) ;; *) '
            'echo "Refus : ce chemin n\'est pas sur ce disque." >&2; exit 3;; esac\n'
        )
    return (
        f'case "{variable}" in "$z"/*/*) ;; *) '
        'echo "Refus : ce chemin n\'est pas dans le dossier d\'une stack." >&2; '
        "exit 3;; esac\n"
    )

def _chemins_se_recouvrent(a: str, b: str) -> bool:
    """Vrai si `a` et `b` sont le même dossier ou si l'un contient l'autre."""
    a = posixpath.normpath(a).rstrip("/") or "/"
    b = posixpath.normpath(b).rstrip("/") or "/"
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def conteneurs_utilisant(
    montages, chemin: str, type_stockage: str = "bind", source: str = ""
) -> list[str]:
    """Conteneurs dont un montage touche ce stockage (triés, sans doublon).

    Volume : même nom de volume. Dossier de l'hôte : même dossier, dossier
    parent ou sous-dossier — effacer `/opt/stacks/app/data` casse aussi un
    conteneur qui monte `/opt/stacks/app` ou `/opt/stacks/app/data/pg`.
    Appelée sur les montages des conteneurs EN MARCHE (`CMD_MONTAGES_EN_MARCHE`).
    """
    noms = set()
    for montage in montages or []:
        if not montage.container or not montage.source:
            continue
        if type_stockage == "volume":
            if montage.type == "volume" and montage.source == (source or "").strip():
                noms.add(montage.container)
        elif montage.type == "bind" and posixpath.isabs(montage.source):
            if _chemins_se_recouvrent(montage.source, chemin):
                noms.add(montage.container)
    return sorted(noms, key=str.casefold)


def commande_suppression_stockage(
    chemin: str, type_stockage: str = "bind", source: str = "",
    stacks_dir: str = "/opt/stacks",
) -> str:
    """Supprime un dossier d'une stack ou un volume Docker, gardes comprises.

    Dossier : les gardes sont REJOUÉES côté serveur, dans la même commande —
    le dossier et les conteneurs ont pu changer depuis l'affichage :
      * le chemin réel (`realpath -e`) doit être le chemin demandé : un lien
        symbolique en chemin pourrait pointer n'importe où ;
      * il doit rester sous `<stacks_dir>/<stack>/` ;
      * aucun conteneur en marche ne doit monter ce dossier, un parent ou un
        sous-dossier (même règle que `conteneurs_utilisant`).
    Codes de sortie : 3 = chemin refusé, 4 = conteneur en marche.
    """
    if type_stockage == "volume":
        nom = (source or "").strip()
        if not nom or posixpath.isabs(nom):
            raise ValueError("Le nom du volume Docker est invalide.")
        return "docker volume rm -- " + shlex.quote(nom)

    motif = motif_suppression_refusee(chemin, type_stockage, stacks_dir)
    if motif:
        raise ValueError(motif)
    cible = shlex.quote(posixpath.normpath(chemin))
    zone = shlex.quote(posixpath.normpath(stacks_dir))
    script = (
        f"t={cible}; z={zone}; "
        'r=$(realpath -e -- "$t") || exit 3; '
        'if [ "$r" != "$t" ]; then '
        'echo "Refus : le chemin passe par un lien symbolique." >&2; exit 3; fi; '
        'case "$r" in "$z"/*/*) ;; *) '
        'echo "Refus : ce chemin n\'est pas dans le dossier d\'une stack." >&2; '
        "exit 3;; esac; "
        "ids=$(docker ps -q --no-trunc); "
        'if [ -n "$ids" ]; then '
        "docker inspect --format '{{range .Mounts}}{{.Source}}{{println}}{{end}}' $ids"
        ' | while IFS= read -r s; do [ -n "$s" ] || continue; '
        'case "$s/" in "$r"/*) exit 4;; esac; '
        'case "$r/" in "$s"/*) exit 4;; esac; done || { '
        'echo "Refus : un conteneur en marche utilise ce dossier. '
        'Arrêtez l\'application puis recommencez." >&2; exit 4; }; fi; '
        'rm -rf -- "$r"'
    )
    return "sudo sh -c " + shlex.quote(script)


def _corps_suppression_fichier(disque: str) -> str:
    """Gardes + `rm -f` d'UN fichier, sur les variables shell `$t` (cible) et `$z` (zone).

    Partagé par la commande d'un seul fichier et par celle d'une sélection
    (où il devient le corps d'une fonction shell, écrit une seule fois)."""
    return (
        'r=$(realpath -e -- "$t") || exit 3; '
        'if [ "$r" != "$t" ]; then '
        'echo "Refus : le chemin passe par un lien symbolique." >&2; exit 3; fi; '
        + _garde_zone_sh("$r", disque)
        + '[ -f "$r" ] || { echo "Refus : ce n\'est pas un fichier ordinaire." >&2; exit 3; }; '
        + ("" if disque else (
            "ids=$(docker ps -q --no-trunc); "
            'if [ -n "$ids" ]; then '
            "docker inspect --format '{{range .Mounts}}{{.Source}}{{println}}{{end}}' $ids"
            ' | while IFS= read -r s; do if [ "$s" = "$r" ]; then exit 4; fi; done || { '
            'echo "Refus : un conteneur en marche monte ce fichier. '
            'Arrêtez l\'application puis recommencez." >&2; exit 4; }; fi; '
        ))
        + 'rm -f -- "$r"'
    )


def _script_suppression_fichier(chemin: str, stacks_dir: str, disque: str) -> str:
    """Script (sans `sudo sh -c`) qui supprime UN fichier, gardes comprises."""
    motif = _motif_zone(chemin, stacks_dir, disque)
    if motif:
        raise ValueError(motif)
    cible = shlex.quote(posixpath.normpath(chemin))
    zone = shlex.quote(_racine_zone(stacks_dir, disque))
    return f"t={cible}; z={zone}; " + _corps_suppression_fichier(disque)


def commande_suppression_fichier(
    chemin: str, stacks_dir: str = "/opt/stacks", disque: str = ""
) -> str:
    """Supprime UN fichier ordinaire d'une stack (`rm -f`, jamais récursif).

    Né du ménage des `.bak-<horodatage>` que l'éditeur laisse à côté des fichiers
    édités. Mêmes gardes que pour un dossier, rejouées côté serveur : chemin réel
    identique au chemin demandé (pas de lien symbolique), sous
    `<stacks_dir>/<stack>/`, fichier ordinaire. Un conteneur en marche qui monte
    CE fichier (bind d'un fichier unique) bloque ; qu'il monte seulement le
    dossier parent ne gêne pas — retirer un fichier n'y casse rien.
    Codes de sortie : 3 = chemin refusé, 4 = fichier monté par un conteneur.
    `disque` (point de montage d'un disque de données, 16/11/2026) : zone = ce
    disque, toujours monté au moment d'écrire ; pas de refus pour un conteneur
    en marche (l'appli prévient avant, c'est le choix de Yannis).
    """
    return "sudo sh -c " + shlex.quote(_script_suppression_fichier(chemin, stacks_dir, disque))


def _corps_suppression_dossier_vide(disque: str) -> str:
    """Gardes + `rmdir` d'UN dossier vide, sur les variables shell `$t` et `$z`."""
    return (
        'r=$(realpath -e -- "$t") || exit 3; '
        'if [ "$r" != "$t" ]; then '
        'echo "Refus : le chemin passe par un lien symbolique." >&2; exit 3; fi; '
        + _garde_zone_sh("$r", disque)
        + '[ -d "$r" ] || { echo "Refus : ce n\'est pas un dossier." >&2; exit 3; }; '
        # `ls -A` : fichiers cachés compris. Le refus est donné en clair avant
        # que `rmdir` ne le fasse en anglais.
        '[ -z "$(ls -A -- "$r")" ] || { echo "Refus : le dossier « ${r##*/} » n\'est '
        'pas vide. Seul un dossier vide peut être supprimé ici." >&2; exit 3; }; '
        + ("" if disque else (
            "ids=$(docker ps -q --no-trunc); "
            'if [ -n "$ids" ]; then '
            "docker inspect --format '{{range .Mounts}}{{.Source}}{{println}}{{end}}' $ids"
            ' | while IFS= read -r s; do case "$s" in "$r"|"$r"/*) exit 4;; esac; done || { '
            'echo "Refus : un conteneur en marche utilise ce dossier. '
            'Arrêtez l\'application puis recommencez." >&2; exit 4; }; fi; '
        ))
        + 'rmdir -- "$r"'
    )


def _script_suppression_dossier_vide(chemin: str, stacks_dir: str, disque: str) -> str:
    """Script (sans `sudo sh -c`) qui supprime UN dossier VIDE, gardes comprises."""
    motif = _motif_zone(chemin, stacks_dir, disque)
    if motif:
        raise ValueError(motif)
    cible = shlex.quote(posixpath.normpath(chemin))
    zone = shlex.quote(_racine_zone(stacks_dir, disque))
    return f"t={cible}; z={zone}; " + _corps_suppression_dossier_vide(disque)


def commande_suppression_dossier_vide(
    chemin: str, stacks_dir: str = "/opt/stacks", disque: str = ""
) -> str:
    """Supprime UN dossier VIDE (`rmdir`, jamais `rm -r`) — 27/11/2026.

    Mêmes zones que la suppression d'un fichier (dossier d'une stack, ou disque
    de données), mêmes gardes rejouées côté serveur, plus : le dossier doit être
    vide au moment de supprimer (`rmdir` refuserait de toute façon). Règle des
    stacks : refus si un conteneur en marche monte ce dossier ou quelque chose
    dedans (le monter de nouveau recréerait un dossier root vide).
    Codes de sortie : 3 = refus, 4 = utilisé par un conteneur en marche.
    """
    return "sudo sh -c " + shlex.quote(
        _script_suppression_dossier_vide(chemin, stacks_dir, disque)
    )


def commande_suppression_elements(
    fichiers, dossiers=(), stacks_dir: str = "/opt/stacks", disque: str = ""
) -> str:
    """Supprime plusieurs fichiers et dossiers VIDES en une seule commande.

    Les gardes sont écrites UNE fois, en deux fonctions shell (`sf` fichier,
    `sd` dossier vide), puis appelées élément par élément : chacune rejoue
    toutes les gardes sur son élément. Avant (27/11/2026), le script complet
    était recopié pour chaque élément (~730 octets) : au-delà d'environ 180
    éléments, la commande dépassait la limite de 128 Ko d'un argument Linux et
    échouait (« Argument list too long »). Ici, ~40 octets par élément.

    Arrêt au premier refus : un `exit` dans une fonction termine le script, et
    un échec de `rm`/`rmdir` aussi (`|| exit`). Ce qui précède est supprimé,
    rien de ce qui suit. Jamais de `rm -r`."""
    fichiers = [posixpath.normpath(c) for c in fichiers or []]
    dossiers = [posixpath.normpath(c) for c in dossiers or []]
    if not fichiers and not dossiers:
        raise ValueError("Rien à supprimer.")
    # Contrôle anticipé côté appli, élément par élément (le serveur le rejoue).
    for chemin in fichiers + dossiers:
        motif = _motif_zone(chemin, stacks_dir, disque)
        if motif:
            raise ValueError(motif)
    if len(fichiers) + len(dossiers) == 1:
        if fichiers:
            return "sudo sh -c " + shlex.quote(
                _script_suppression_fichier(fichiers[0], stacks_dir, disque)
            )
        return "sudo sh -c " + shlex.quote(
            _script_suppression_dossier_vide(dossiers[0], stacks_dir, disque)
        )
    lignes = [f"z={shlex.quote(_racine_zone(stacks_dir, disque))}"]
    if fichiers:
        lignes.append('sf() {\nt="$1"; ' + _corps_suppression_fichier(disque) + "\n}")
    if dossiers:
        lignes.append('sd() {\nt="$1"; ' + _corps_suppression_dossier_vide(disque) + "\n}")
    lignes += [f"sf {shlex.quote(c)} || exit $?" for c in fichiers]
    lignes += [f"sd {shlex.quote(c)} || exit $?" for c in dossiers]
    return "sudo sh -c " + shlex.quote("\n".join(lignes) + "\n")


def commande_creation_dossier(
    chemin: str, stacks_dir: str = "/opt/stacks", disque: str = ""
) -> str:
    """Crée UN dossier dans le dossier affiché (`mkdir` sans `-p`) — 27/11/2026.

    Gardes REJOUÉES côté serveur, comme pour l'envoi : parent réel identique au
    parent demandé (pas de lien symbolique), cible dans la zone (stack ou disque
    de données toujours monté), cible ABSENTE. Le dossier prend le propriétaire
    du dossier parent et les droits 755 — comme un dossier envoyé.
    Code de sortie : 3 = refus.
    """
    motif = _motif_zone(chemin, stacks_dir, disque)
    if motif:
        raise ValueError(motif)
    cible = posixpath.normpath(chemin)
    nom = posixpath.basename(cible)
    if nom_fichier_envoi_valide(nom):
        raise ValueError("Le nom du dossier doit être un nom simple, sans barre oblique.")
    script = (
        f"t={shlex.quote(cible)}; z={shlex.quote(_racine_zone(stacks_dir, disque))}\n"
        'd=$(dirname -- "$t"); rd=$(realpath -e -- "$d") || exit 3\n'
        'if [ "$rd" != "$d" ]; then '
        'echo "Refus : le chemin passe par un lien symbolique." >&2; exit 3; fi\n'
        + _garde_zone_sh("$t", disque)
        + 'if [ -e "$t" ] || [ -L "$t" ]; then '
        'echo "Refus : un élément porte déjà ce nom dans ce dossier." >&2; exit 3; fi\n'
        'mkdir -- "$t" || exit 1\n'
        'chown --reference="$d" -- "$t" && chmod 755 -- "$t" || exit 1\n'
    )
    return "sudo sh -c " + shlex.quote(script)


def nom_renommage_normalise(nom: str) -> str:
    """Nom saisi pour un renommage : forme Unicode composée, sans espaces autour.

    Les espaces insécables et autres blancs Unicode en bord de saisie (copier-
    coller) sont retirés aussi : un nom qui finit par un blanc invisible est
    un piège sur le serveur.
    """
    return unicodedata.normalize("NFC", nom or "").strip()


def commande_renommage(
    chemin: str, nouveau_nom: str, stacks_dir: str = "/opt/stacks", disque: str = ""
) -> str:
    """Renomme un fichier ou un dossier d'une stack, dans le même dossier.

    Gardes REJOUÉES côté serveur, comme pour l'envoi : chemin réel identique
    au chemin demandé (pas de lien symbolique), source et cible sous
    `<stacks_dir>/<stack>/`, source fichier ordinaire ou dossier, cible
    ABSENTE (jamais d'écrasement : `mv -n`, puis contrôle), et aucun conteneur
    en marche ne monte l'élément ou quelque chose dedans — le renommer
    casserait ce montage. Qu'un conteneur monte seulement le dossier parent
    ne gêne pas.
    Codes de sortie : 3 = refus, 4 = monté par un conteneur en marche.
    `disque` (point de montage d'un disque de données, 16/11/2026) : zone = ce
    disque, toujours monté au moment d'écrire ; pas de refus pour un conteneur
    en marche (l'appli prévient avant, c'est le choix de Yannis).
    """
    nom = nom_renommage_normalise(nouveau_nom)
    erreur_nom = nom_fichier_envoi_valide(nom)
    if erreur_nom:
        raise ValueError("Le nouveau nom doit être un nom simple, sans barre oblique.")
    source = posixpath.normpath(chemin or "")
    cible = posixpath.join(posixpath.dirname(source), nom)
    for c in (source, cible):
        motif = _motif_zone(c, stacks_dir, disque)
        if motif:
            raise ValueError(motif)
    if cible == source:
        raise ValueError("Le nouveau nom est identique à l'ancien.")
    script = (
        f"s={shlex.quote(source)}; t={shlex.quote(cible)}; "
        f"z={shlex.quote(_racine_zone(stacks_dir, disque))}\n"
        'r=$(realpath -e -- "$s") || exit 3\n'
        'if [ "$r" != "$s" ]; then '
        'echo "Refus : le chemin passe par un lien symbolique." >&2; exit 3; fi\n'
        + _garde_zone_sh("$r", disque)
        + 'if [ ! -f "$r" ] && [ ! -d "$r" ]; then '
        'echo "Refus : ce n\'est ni un fichier ordinaire ni un dossier." >&2; exit 3; fi\n'
        'if [ -e "$t" ] || [ -L "$t" ]; then '
        'echo "Refus : un élément porte déjà ce nom dans ce dossier." >&2; exit 3; fi\n'
        + ("" if disque else (
            "ids=$(docker ps -q --no-trunc)\n"
            'if [ -n "$ids" ]; then\n'
            "  docker inspect --format '{{range .Mounts}}{{.Source}}{{println}}{{end}}' $ids"
            ' | while IFS= read -r m; do case "$m" in "$r"|"$r"/*) exit 4;; esac; done || { '
            'echo "Refus : un conteneur en marche utilise cet élément. '
            'Arrêtez l\'application puis recommencez." >&2; exit 4; }\n'
            "fi\n"
        ))
        + 'mv -T -n -- "$r" "$t" || exit 1\n'
        'if [ -e "$r" ]; then '
        'echo "Refus : un élément porte déjà ce nom dans ce dossier." >&2; exit 3; fi\n'
    )
    return "sudo sh -c " + shlex.quote(script)


def commande_existence_stockage(
    chemin: str, type_stockage: str = "bind", source: str = ""
) -> str:
    """Construit le contrôle utilisé pour retirer la mention « supprimé »."""
    if type_stockage == "volume":
        nom = (source or "").strip()
        if not nom or posixpath.isabs(nom):
            raise ValueError("Le nom du volume Docker est invalide.")
        return "docker volume inspect " + shlex.quote(nom)
    if not posixpath.isabs(chemin or ""):
        raise ValueError("Le chemin du stockage doit être absolu.")
    return "sudo test -e " + shlex.quote(posixpath.normpath(chemin))


def _champs_liste_stockage(sortie: str) -> list[str]:
    try:
        brut = base64.b64decode((sortie or "").strip(), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return []
    champs = brut.split("\0")
    if champs and champs[-1] == "":
        champs.pop()
    return champs


_CHAMPS_PAR_ENTREE = 6


def _enregistrements_stockage(sortie: str) -> list[list[str]]:
    """Découpe la sortie en enregistrements complets de six champs (fin incomplète ignorée)."""
    champs = _champs_liste_stockage(sortie)
    return [
        champs[i:i + _CHAMPS_PAR_ENTREE]
        for i in range(0, len(champs) - _CHAMPS_PAR_ENTREE + 1, _CHAMPS_PAR_ENTREE)
    ]


def parse_type_racine_stockage(sortie: str) -> str:
    """Retourne d (dossier), f (fichier), l (lien), x (absent), ou inconnu."""
    enregistrements = _enregistrements_stockage(sortie)
    if enregistrements and enregistrements[0][0] == "R":
        genre = enregistrements[0][5]
        return genre if genre in {"d", "f", "l", "x"} else ""
    return ""


def parse_elements_stockage(sortie: str, dossier: str, racine_type: str = "d") -> list:
    """Éléments (`core.liste_fichiers.ElementFichier`) lus par `commande_liste_stockage`.

    `dossier` : chemin listé. Si la racine n'est pas un dossier (stockage qui est
    un fichier monté), l'unique élément porte le chemin de la racine elle-même.
    Noms gardés tels que le serveur les donne (voir plus bas), triés dossiers d'abord."""
    from core import liste_fichiers as lf

    elements = []
    for genre, taille, horodatage, proprietaire, mode, nom in _enregistrements_stockage(sortie):
        if genre in {"R", "P"}:
            continue
        try:
            octets = int(taille)
        except ValueError:
            octets = 0
        try:
            instant = float(horodatage)
        except ValueError:
            instant = None
        # Nom BRUT, tel que le serveur le connaît : un nom en Unicode décomposé
        # (NFD, fréquent depuis un Mac) passé en NFC désignerait un fichier qui
        # n'existe pas (ou un autre). La forme NFC ne sert qu'aux comparaisons
        # (doublons, recherche), jamais à construire un chemin.
        chemin = (
            posixpath.normpath(dossier)
            if racine_type not in {"", "d"}
            else posixpath.normpath(posixpath.join(dossier, nom))
        )
        elements.append(lf.ElementFichier(
            nom=nom,
            genre=genre if genre in {"d", "f", "l"} else lf.GENRE_AUTRE,
            chemin=chemin,
            taille=octets,
            date=lf.date_depuis_horodatage(instant),
            horodatage=instant,
            proprietaire=unicodedata.normalize("NFC", proprietaire or "").strip(),
            droits=lf.droits_lisibles(mode),
        ))
    return lf.trier(elements)


def parse_place_stockage(sortie: str) -> str:
    """« X libres sur Y » depuis l'enregistrement `P`, ou "" si absent."""
    from core import liste_fichiers as lf

    for enregistrement in _enregistrements_stockage(sortie):
        if enregistrement[0] == "P":
            return lf.place_lisible(enregistrement[2], enregistrement[1])
    return ""


def parse_liste_stockage(sortie: str) -> list[tuple[str, int, str, str]]:
    """Vue simple (genre, octets, date JJ/MM/AAAA HH:MM, nom), dossiers d'abord."""
    return [
        (e.genre, e.taille or 0, e.date, e.nom)
        for e in parse_elements_stockage(sortie, "/")
    ]


def _taille_humaine(octets: int) -> str:
    valeur = float(max(0, octets))
    for unite in ("o", "Kio", "Mio", "Gio", "Tio"):
        if valeur < 1024 or unite == "Tio":
            return f"{valeur:.0f} {unite}" if unite == "o" else f"{valeur:.1f} {unite}"
        valeur /= 1024
    return "—"


def conteneur_nextcloud(
    application: ApplicationVue, nom_configure: str = ""
) -> str:
    """Retourne le conteneur Nextcloud réel de l'application, s'il est identifiable."""
    configure = (nom_configure or "").strip()
    if configure:
        for conteneur in application.conteneurs:
            if conteneur.name == configure:
                return conteneur.name
    for conteneur in application.conteneurs:
        image = conteneur.image.lower().split("@", 1)[0].split(":", 1)[0]
        if image.endswith("nextcloud"):
            return conteneur.name
    if application.identifiant == "stack:nextcloud":
        for conteneur in application.conteneurs:
            marqueurs = (conteneur.name, conteneur.service or "")
            if any("nextcloud" in valeur.lower() for valeur in marqueurs):
                return conteneur.name
        if len(application.conteneurs) == 1:
            return application.conteneurs[0].name
    return ""


def est_nextcloud(application: ApplicationVue, nom_configure: str = "") -> bool:
    """Reconnaît Nextcloud et garantit qu'un conteneur cible a été trouvé."""
    return bool(conteneur_nextcloud(application, nom_configure))


def conteneur_postgres(
    application: ApplicationVue, nom_configure: str = ""
) -> str:
    """Retourne le conteneur Postgres de l'application, s'il est identifiable."""
    configure = (nom_configure or "").strip()
    if configure:
        for conteneur in application.conteneurs:
            if conteneur.name == configure:
                return conteneur.name
    for conteneur in application.conteneurs:
        image = conteneur.image.lower()
        if any(marqueur in image for marqueur in ("postgres", "postgis", "timescale")):
            return conteneur.name
    return ""


def est_postgres(application: ApplicationVue, nom_configure: str = "") -> bool:
    """Reconnaît une application qui contient un serveur PostgreSQL."""
    return bool(conteneur_postgres(application, nom_configure))


class _ConstructeurArchive(QObject):
    """Construit l'archive d'un dossier à envoyer hors du thread de l'interface.

    `on_done(chemin_archive, erreur)` revient dans le thread UI ; `erreur` vaut
    "" en cas de succès, "transfert annulé" si l'envoi a été annulé. En cas
    d'échec ou d'annulation, l'archive locale est supprimée ici même.
    """

    _fini = Signal(object, object, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fini.connect(lambda on_done, chemin, erreur: on_done(chemin, erreur))
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)

    def lancer(self, entrees, annulation: threading.Event, on_done):
        descripteur, cible = tempfile.mkstemp(
            prefix="gestionnaire-envoi-", suffix=".tar.gz"
        )
        os.close(descripteur)

        def corps():
            erreur = ""
            try:
                construire_archive_envoi(entrees, cible, annulation)
                if annulation.is_set():
                    raise EnvoiAnnule()
            except EnvoiAnnule:
                erreur = "transfert annulé"
            except (OSError, tarfile.TarError) as exc:
                erreur = f"Préparation du dossier impossible : {exc}"
            if erreur:
                try:
                    os.remove(cible)
                except OSError:
                    pass
            try:
                self._fini.emit(on_done, "" if erreur else cible, erreur)
            except RuntimeError:
                # Fenêtre déjà détruite : plus personne pour recevoir le résultat.
                if not erreur:
                    try:
                        os.remove(cible)
                    except OSError:
                        pass

        self._pool.start(QRunnable.create(corps))

    def inventorier(self, dossier: str, annulation: threading.Event, on_done):
        """Parcourt le dossier local hors du thread UI ; `on_done(inventaire, erreur)`."""

        def corps():
            inventaire, erreur = None, ""
            try:
                inventaire = inventaire_dossier_local(dossier, annulation)
            except EnvoiAnnule:
                erreur = "transfert annulé"
            except OSError as exc:
                erreur = f"Lecture du dossier impossible : {exc}"
            try:
                self._fini.emit(on_done, inventaire, erreur)
            except RuntimeError:
                pass  # fenêtre déjà détruite

        self._pool.start(QRunnable.create(corps))


class ExplorateurStockage(QDialog):
    """Explorateur distant d'un stockage, avec suppression explicite de sa racine.

    Affichage commun avec l'onglet FTP / SFTP : `ui.vue_fichiers.VueFichiers`
    (tri, recherche, fil d'Ariane, raccourcis, sélection multiple, glisser-
    déposer). Les gestes restent ici, avec leurs gardes (27/11/2026) : la barre
    du haut ne garde que Remonter, Actualiser, Nouveau, Envoyer et Actions ; les
    gestes sur la sélection passent par « Actions » ou le clic droit, pour tenir
    sur un écran de 13 pouces.
    """

    def __init__(
        self,
        ssh,
        racine: str,
        parent=None,
        *,
        type_stockage: str = "bind",
        source: str = "",
        on_deleted=None,
        services=None,
        suppression: bool = True,
        zone_disque: str = "",
    ):
        super().__init__(parent)
        self._ssh = ssh
        # Point de montage d'un disque de données (Stockage → Disques, 16/11/2026) :
        # les gestes d'écriture y sont permis, avec un avertissement sur les
        # conteneurs qui utilisent l'endroit au lieu d'un refus. "" = règle des stacks.
        self._zone_disque = posixpath.normpath(zone_disque) if zone_disque else ""
        ecriture = suppression or bool(self._zone_disque)
        self._ecriture = ecriture
        self._racine = posixpath.normpath(racine)
        self._chemin = self._racine
        self._chemin_affiche = ""
        self._type_stockage = type_stockage
        self._source = source
        self._on_deleted = on_deleted
        self._services = services
        self._suppression = suppression
        config = getattr(services, "config", None)
        try:
            stacks_dir = str(config.get("stacks_dir") or "") if config is not None else ""
        except (KeyError, AttributeError):
            stacks_dir = ""
        self._stacks_dir = stacks_dir or "/opt/stacks"
        # Motif affiché à la place du bouton quand la suppression n'est pas
        # permise ici (hors du dossier d'une stack) : le dire vaut mieux qu'un
        # bouton grisé sans explication.
        self._motif_suppression = (
            motif_suppression_refusee(self._racine, type_stockage, self._stacks_dir)
            if suppression else ""
        )
        # Une fois la fenêtre fermée (WA_DeleteOnClose), ses widgets sont
        # détruits : les réponses SSH encore en vol doivent être ignorées.
        self._ferme = False
        self._generation = 0
        self._racine_chargee = False
        self._racine_type = ""
        self._telechargement_handle = None
        self._telechargement_progression = None
        self._telechargement_annule = False
        self._telechargement_temporaire = ""
        self._envoi_progression = None
        self._envoi_handle = None
        self._envoi_dossier = ""
        self._envoi_annule = False
        # Envoi d'un dossier : type d'envoi en cours, taille décompressée,
        # archive locale temporaire et drapeau d'annulation du thread qui la construit.
        self._envoi_type = "fichier"
        self._envoi_taille = 0
        self._envoi_archive_locale = ""
        self._envoi_annulation = threading.Event()
        self._envoi_inventaire = None
        self._analyse_progression = None
        self._constructeur_archive = _ConstructeurArchive(self)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("Contenu du stockage")
        adapter_dialogue_ecran(self, 900, 540, largeur_min=360, hauteur_min=260)

        # -- gestes : des QAction partagées par la barre, le menu « Actions »
        #    et le clic droit (un seul état activé/désactivé pour les trois).
        def action(texte, slot, aide):
            act = QAction(texte, self)
            act.setToolTip(aide)
            act.setEnabled(False)
            act.triggered.connect(lambda _=False: slot())
            return act

        self._act_ouvrir = action(
            "Ouvrir", self._ouvrir_selection, "Ouvre le dossier sélectionné (Entrée)."
        )
        self._act_editer = action(
            "Éditer le fichier", self._editer_fichier_selectionne,
            "Ouvre le fichier sélectionné dans l'éditeur de texte (Entrée).",
        )
        self._act_telecharger = action(
            "Télécharger…", self._telecharger_fichier_selectionne,
            "Enregistre la sélection sur ce PC (plusieurs éléments : une archive .tar.gz).",
        )
        self._act_renommer = action(
            "Renommer…", lambda: self._geste(self._renommer_selection, self._chemin_selection),
            "Renomme l'élément sélectionné, dans le même dossier (F2).",
        )
        self._act_supprimer = action(
            "Supprimer…", lambda: self._geste(self._supprimer_selection, lambda: self._chemin),
            "Supprime les fichiers sélectionnés, et les dossiers seulement s'ils sont "
            "vides (Suppr). Il n'y a pas de corbeille.",
        )
        self._act_nouveau_fichier = action(
            "Nouveau fichier texte…", self._nouveau_fichier_texte,
            "Crée un fichier texte dans le dossier affiché et l'ouvre dans l'éditeur.",
        )
        self._act_nouveau_dossier = action(
            "Nouveau dossier…", lambda: self._geste(self._nouveau_dossier, lambda: self._chemin),
            "Crée un dossier vide dans le dossier affiché.",
        )
        self._act_envoyer_fichier = action(
            "Un fichier du PC…",
            lambda: self._geste(self._envoyer_fichier, lambda: self._chemin),
            f"Envoie un fichier de ce PC dans le dossier affiché "
            f"({_taille_humaine(PLAFOND_ENVOI)} au plus). Tu peux aussi le glisser "
            "depuis l'Explorateur Windows.",
        )
        self._act_envoyer_dossier = action(
            "Un dossier du PC…",
            lambda: self._geste(self._envoyer_dossier, lambda: self._chemin),
            "Envoie un dossier complet de ce PC, sous-dossiers compris. Vous pouvez aussi "
            "le glisser depuis l'Explorateur Windows.",
        )
        for act in (self._act_renommer, self._act_supprimer, self._act_nouveau_dossier,
                    self._act_envoyer_fichier, self._act_envoyer_dossier):
            act.setVisible(ecriture)

        layout = QVBoxLayout(self)
        entete = FlowLayout()
        self._retour_btn = QPushButton("Remonter")
        apply_button_style_to_widget(self._retour_btn, "secondary")
        self._retour_btn.setToolTip("Revient au dossier parent (Retour arrière).")
        self._retour_btn.clicked.connect(self._remonter)
        entete.addWidget(self._retour_btn)
        self._actualiser_btn = QPushButton("Actualiser")
        apply_button_style_to_widget(self._actualiser_btn, "reload")
        self._actualiser_btn.setToolTip("Relit le dossier sur le serveur (F5).")
        self._actualiser_btn.clicked.connect(self._charger)
        entete.addWidget(self._actualiser_btn)
        self._nouveau_btn = QPushButton("Nouveau")
        apply_button_style_to_widget(self._nouveau_btn, "secondary")
        self._nouveau_btn.setToolTip("Crée un fichier texte ou un dossier ici.")
        menu_nouveau = QMenu(self._nouveau_btn)
        menu_nouveau.setToolTipsVisible(True)
        menu_nouveau.addAction(self._act_nouveau_fichier)
        menu_nouveau.addAction(self._act_nouveau_dossier)
        self._nouveau_btn.setMenu(menu_nouveau)
        entete.addWidget(self._nouveau_btn)
        self._envoyer_btn = QPushButton("Envoyer")
        apply_button_style_to_widget(self._envoyer_btn, "secondary")
        self._envoyer_btn.setToolTip(
            "Envoie un fichier ou un dossier de ce PC dans le dossier affiché. "
            "Vous pouvez aussi les glisser dans la liste."
        )
        menu_envoi = QMenu(self._envoyer_btn)
        menu_envoi.setToolTipsVisible(True)
        menu_envoi.addAction(self._act_envoyer_fichier)
        menu_envoi.addAction(self._act_envoyer_dossier)
        self._envoyer_btn.setMenu(menu_envoi)
        self._envoyer_btn.setEnabled(False)
        entete.addWidget(self._envoyer_btn)
        self._actions_btn = QPushButton("Actions")
        apply_button_style_to_widget(self._actions_btn, "primary")
        self._actions_btn.setToolTip(
            "Ce que l'on peut faire avec la sélection (aussi au clic droit)."
        )
        self._menu_actions = QMenu(self._actions_btn)
        self._menu_actions.setToolTipsVisible(True)
        self._menu_actions.aboutToShow.connect(
            lambda: self._remplir_menu(self._menu_actions, complet=False)
        )
        self._actions_btn.setMenu(self._menu_actions)
        self._actions_btn.setEnabled(False)
        entete.addWidget(self._actions_btn)
        layout.addLayout(entete)
        # Les widgets de la barre sont ajoutés au layout AVANT de régler leur
        # visibilité : un widget sans parent rendu visible deviendrait une fenêtre.
        self._envoyer_btn.setVisible(ecriture)

        self._vue = VueFichiers(self, colonnes=range(len(lf.TITRES_COLONNES)))
        # Alias : le code (et les tests) qui parlent de « l'arbre » restent valables.
        self._arbre = self._vue.arbre
        self._vue.ouvrir_demande.connect(self._ouvrir_entree)
        self._vue.remonter_demande.connect(self._remonter)
        self._vue.actualiser_demande.connect(
            lambda: self._actualiser_btn.isEnabled() and self._charger()
        )
        self._vue.renommer_demande.connect(lambda: self._declencher(self._act_renommer))
        self._vue.supprimer_demande.connect(lambda: self._declencher(self._act_supprimer))
        self._vue.chemin_choisi.connect(self._aller)
        self._vue.elements_deposes.connect(self._deposer)
        self._vue.menu_demande.connect(self._menu_clic_droit)
        self._vue.selection_changee.connect(self._maj_actions_fichier)
        self._vue.depot_actif(False)
        self._info = QLabel("Lecture du dossier…")
        self._info.setWordWrap(True)
        self._info.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(self._info)
        layout.addWidget(self._vue, 1)

        self._motif_label = QLabel(self._motif_suppression)
        self._motif_label.setWordWrap(True)
        self._motif_label.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(self._motif_label)
        self._motif_label.setVisible(bool(self._motif_suppression))

        pied = QHBoxLayout()
        self._supprimer_btn = QPushButton("Supprimer le stockage")
        apply_button_style_to_widget(self._supprimer_btn, "danger")
        self._supprimer_btn.setEnabled(False)
        self._supprimer_btn.clicked.connect(self._supprimer_stockage)
        pied.addWidget(self._supprimer_btn)
        # Place libre de l'endroit affiché : un rappel utile avant d'envoyer,
        # lu dans la même commande que la liste (pas de lecture en plus).
        self._place = QLabel("")
        self._place.setStyleSheet(f"color:{COLORS['text_secondary']};")
        self._place.setToolTip("Place libre sur le disque qui contient le dossier affiché.")
        pied.addWidget(self._place)
        pied.addStretch(1)
        fermer = QPushButton("Fermer")
        apply_button_style_to_widget(fermer, "secondary")
        fermer.clicked.connect(self.close)
        pied.addWidget(fermer)
        layout.addLayout(pied)
        # `suppression=False` (brique 77) : sur un point de montage, « supprimer
        # le stockage » serait un `rm -r` sur un disque entier. Le bouton existe
        # toujours (les méthodes qui le réactivent n'ont pas à le savoir), il
        # n'est simplement jamais montré.
        self._supprimer_btn.setVisible(suppression)
        self._charger()

    def closeEvent(self, event):
        self._marquer_ferme()
        super().closeEvent(event)

    def done(self, resultat):
        # Échap et accept() passent par done(), pas forcément par closeEvent.
        self._marquer_ferme()
        super().done(resultat)

    def _marquer_ferme(self):
        self._ferme = True
        self._generation += 1
        # Un transfert en cours n'a plus personne pour l'afficher : on l'arrête,
        # sa fin (`_terminer_telechargement`) nettoie le fichier temporaire.
        self._telechargement_annule = True
        if self._telechargement_handle is not None:
            self._telechargement_handle.cancel()
        # Archive d'un dossier en cours de construction : le thread s'arrête et
        # supprime lui-même son fichier temporaire.
        self._envoi_annulation.set()

    def _suppression_possible(self) -> bool:
        return self._racine_chargee and not self._motif_suppression

    def _est_dans_racine(self, chemin: str) -> bool:
        racine = self._racine.rstrip("/") or "/"
        return chemin == racine or chemin.startswith(racine.rstrip("/") + "/")

    def _actions_selection(self) -> list:
        return [
            self._act_ouvrir, self._act_editer, self._act_telecharger,
            self._act_renommer, self._act_supprimer,
        ]

    def _toutes_actions(self) -> list:
        return self._actions_selection() + [
            self._act_nouveau_fichier, self._act_nouveau_dossier,
            self._act_envoyer_fichier, self._act_envoyer_dossier,
        ]

    def _declencher(self, act):
        """Raccourci clavier : n'agit que si le geste est permis à cet instant."""
        if act.isVisible() and act.isEnabled():
            act.trigger()

    def _charger(self):
        self._generation += 1
        generation = self._generation
        if self._chemin != self._chemin_affiche:
            # Nouveau dossier : la recherche du précédent n'a plus de sens.
            self._vue.definir_recherche("")
            self._chemin_affiche = self._chemin
        self._vue.definir_chemin(self._chemin, self._racine)
        self._retour_btn.setEnabled(self._chemin != self._racine)
        self._actualiser_btn.setEnabled(False)
        for act in self._toutes_actions():
            act.setEnabled(False)
        self._nouveau_btn.setEnabled(False)
        self._envoyer_btn.setEnabled(False)
        self._actions_btn.setEnabled(False)
        self._vue.vider()
        self._place.setText("")
        self._info.setText("Lecture du dossier…")
        try:
            commande = commande_liste_stockage(self._chemin)
        except ValueError as exc:
            self._info.setText(str(exc))
            return
        a_lancer, entree = preparer_sudo(self, commande, self._ssh)
        if a_lancer is None:
            self._info.setText("Lecture annulée.")
            self._actualiser_btn.setEnabled(True)
            return
        self._ssh.run_async(
            a_lancer,
            lambda resultat, g=generation: self._afficher_resultat(resultat, g),
            input_data=entree,
        )

    def _afficher_resultat(self, resultat, generation: int):
        if generation != self._generation:
            return
        self._actualiser_btn.setEnabled(True)
        if resultat.exit_code != 0:
            self._info.setText(
                resultat.stderr.strip() or f"Lecture impossible (code {resultat.exit_code})."
            )
            return
        type_racine = parse_type_racine_stockage(resultat.stdout)
        racine_type = type_racine if self._chemin == self._racine else "d"
        entrees = parse_elements_stockage(resultat.stdout, self._chemin, racine_type)
        if self._chemin == self._racine:
            self._racine_type = type_racine or "d"
            self._racine_chargee = self._racine_type != "x"
        self._supprimer_btn.setEnabled(self._suppression_possible())
        self._act_nouveau_fichier.setEnabled(type_racine in {"", "d"})
        self._vue.remplir(entrees)
        place = parse_place_stockage(resultat.stdout)
        self._place.setText(f"Place libre ici : {place}" if place else "")
        if type_racine == "f":
            self._info.setText(
                "Ce stockage est un fichier. Sélectionnez-le ou double-cliquez dessus "
                "pour l'éditer."
            )
        elif type_racine == "l":
            self._info.setText(
                "Ce stockage est un lien symbolique. Il n'est pas suivi par sécurité."
            )
        elif type_racine == "x":
            self._info.setText("Ce stockage n'existe plus sur le serveur.")
        else:
            self._info.setText(
                f"{len(entrees)} élément(s). Double-clique un dossier pour l'ouvrir "
                "ou un fichier texte pour l'éditer ; clic droit pour les autres gestes."
                if entrees else "Ce dossier est vide."
            )
        self._maj_actions_fichier()

    def _aller(self, chemin: str):
        """Clic sur le fil d'Ariane : seulement à l'intérieur de la racine."""
        cible = posixpath.normpath(chemin or "")
        if self._est_dans_racine(cible) and cible != self._chemin and self._vue.isEnabled():
            self._chemin = cible
            self._charger()

    def _ouvrir_entree(self, item, _colonne=0):
        type_entree = item.data(0, Qt.UserRole)
        if type_entree == "f":
            self._arbre.setCurrentItem(item)
            self._editer_fichier_selectionne()
            return
        if type_entree != "d":
            return
        cible = posixpath.normpath(posixpath.join(self._chemin, item.text(0)))
        if self._est_dans_racine(cible):
            self._chemin = cible
            self._charger()

    def _ouvrir_selection(self):
        item = self._vue.item_unique()
        if item is not None:
            self._ouvrir_entree(item)

    def _selection_gerable(self) -> list:
        """Éléments sélectionnés, si tous sont des fichiers ou des dossiers."""
        selection = self._vue.selection()
        if not selection or any(e.genre not in {"d", "f"} for e in selection):
            return []
        return selection

    def _maj_actions_fichier(self, *_args):
        actif = self._vue.isEnabled() and not self._ferme
        selection = self._vue.selection()
        unique = selection[0] if len(selection) == 1 else None
        gerables = self._selection_gerable() if actif else []

        self._act_ouvrir.setEnabled(bool(unique) and actif and unique.genre == "d")
        self._act_editer.setEnabled(bool(unique) and actif and unique.genre == "f")

        if unique is not None and unique.genre == "d":
            self._act_telecharger.setText("Télécharger le dossier…")
        elif len(selection) > 1:
            self._act_telecharger.setText(f"Télécharger la sélection ({len(selection)})…")
        else:
            self._act_telecharger.setText("Télécharger…")
        self._act_telecharger.setEnabled(
            bool(gerables)
            and self._telechargement_progression is None
            and all(self._est_dans_racine(e.chemin) for e in gerables)
        )

        motifs = [self._motif_fichier(e.chemin) for e in gerables]
        motif = next((m for m in motifs if m), "")
        self._act_supprimer.setText(
            f"Supprimer la sélection ({len(selection)})…" if len(selection) > 1
            else "Supprimer…"
        )
        self._act_supprimer.setEnabled(bool(gerables) and not motif)
        self._act_supprimer.setToolTip(
            motif or "Supprime les fichiers sélectionnés, et les dossiers seulement "
            "s'ils sont vides (Suppr). Il n'y a pas de corbeille."
        )
        # Même zone autorisée que la suppression (dans une stack ou sur un
        # disque de données, jamais le stockage lui-même), fichiers ET dossiers.
        motif_unique = self._motif_fichier(unique.chemin) if unique is not None else ""
        self._act_renommer.setEnabled(
            bool(unique) and actif and unique.genre in {"d", "f"} and not motif_unique
        )
        self._act_renommer.setToolTip(
            motif_unique or "Renomme l'élément sélectionné, dans le même dossier (F2)."
        )

        motif_ici = self._motif_fichier(posixpath.join(self._chemin, "x"))
        ecriture_ici = (
            actif
            and self._racine_chargee
            and self._racine_type == "d"
            and not motif_ici
        )
        envoi_possible = ecriture_ici and self._envoi_progression is None
        self._act_envoyer_fichier.setEnabled(envoi_possible)
        self._act_envoyer_dossier.setEnabled(envoi_possible)
        self._act_nouveau_dossier.setEnabled(ecriture_ici)
        for act in (self._act_envoyer_fichier, self._act_envoyer_dossier,
                    self._act_nouveau_dossier):
            if motif_ici:
                act.setToolTip(motif_ici)
        self._vue.depot_actif(envoi_possible and self._ecriture)
        self._envoyer_btn.setEnabled(envoi_possible)
        self._nouveau_btn.setEnabled(
            actif and (self._act_nouveau_fichier.isEnabled()
                       or (self._ecriture and self._act_nouveau_dossier.isEnabled()))
        )
        self._actions_btn.setEnabled(actif and bool(selection))

    def _remplir_menu(self, menu, complet: bool = True):
        """Menu « Actions » (sélection) ou clic droit (`complet` : + dossier affiché).

        Un geste interdit ici reste visible mais grisé, avec son motif en
        infobulle : mieux vaut savoir pourquoi que chercher un bouton absent."""
        menu.clear()
        if self._vue.selection():
            for act in self._actions_selection():
                if act.isVisible() and (act.isEnabled() or act in (
                    self._act_telecharger, self._act_renommer, self._act_supprimer
                )):
                    menu.addAction(act)
        if not complet:
            if menu.isEmpty():
                vide = menu.addAction("Sélectionne d'abord un élément de la liste")
                vide.setEnabled(False)
            return
        if not menu.isEmpty():
            menu.addSeparator()
        for act in (self._act_nouveau_fichier, self._act_nouveau_dossier):
            if act.isVisible():
                menu.addAction(act)
        if self._ecriture:
            envoi = menu.addMenu("Envoyer ici")
            envoi.setToolTipsVisible(True)
            envoi.addAction(self._act_envoyer_fichier)
            envoi.addAction(self._act_envoyer_dossier)
            envoi.setEnabled(self._envoyer_btn.isEnabled())
        menu.addSeparator()
        actualiser = menu.addAction("Actualiser")
        actualiser.setEnabled(self._actualiser_btn.isEnabled())
        actualiser.triggered.connect(lambda _=False: self._charger())

    def _menu_clic_droit(self, position):
        if not self._vue.isEnabled():
            return
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        self._remplir_menu(menu, complet=True)
        menu.exec(position)
        menu.deleteLater()

    def _deposer(self, chemins):
        """Glisser-déposer depuis Windows : un fichier ou un dossier à la fois,
        par les mêmes envois (et les mêmes vérifications) que les boutons."""
        if not self._act_envoyer_fichier.isEnabled():
            motif = self._motif_fichier(posixpath.join(self._chemin, "x"))
            show_error(
                self, "Envoi impossible ici",
                motif or "Un envoi est déjà en cours, ou ce dossier n'accepte pas d'envoi.",
            )
            return
        chemins = [c for c in chemins or [] if c]
        if len(chemins) != 1:
            QMessageBox.information(
                self, "Un élément à la fois",
                "Dépose un seul fichier ou un seul dossier à la fois. Pour envoyer "
                "plusieurs fichiers d'un coup, regroupez-les dans un dossier sur votre PC "
                "puis déposez ce dossier.",
            )
            return
        local = chemins[0]
        if os.path.isdir(local):
            self._geste(
                lambda occupants: self._envoyer_dossier(occupants, local=local),
                lambda: self._chemin,
            )
        elif os.path.isfile(local):
            self._geste(
                lambda occupants: self._envoyer_fichier(occupants, local=local),
                lambda: self._chemin,
            )
        else:
            show_error(self, "Envoi refusé", "Ce n'est ni un fichier ni un dossier.")

    def _motif_fichier(self, chemin: str) -> str:
        """Pourquoi cet élément ne peut pas être modifié ici, ou ""."""
        if self._zone_disque:
            return motif_zone_disque(chemin, self._zone_disque)
        if not self._suppression or self._type_stockage == "volume":
            return "Modification indisponible pour ce stockage."
        if not self._est_dans_racine(chemin) or (
            chemin == self._racine and self._racine_type != "d"
        ):
            return "Ce fichier est le stockage lui-même : utilisez « Supprimer le stockage »."
        return motif_suppression_refusee(chemin, "bind", self._stacks_dir)

    def _chemin_selection(self) -> str:
        element = self._vue.element_unique()
        return element.chemin if element is not None else ""

    def _texte_zone(self) -> str:
        """Où le serveur revérifie que l'on écrit, pour les textes de confirmation."""
        if self._zone_disque:
            return f"sur le disque monté en {self._zone_disque} (toujours monté)"
        return "dans une stack"

    def _geste(self, action, chemin_fn):
        """Lance `action(occupants)`. Zone disque : lit d'abord, AU MOMENT DU CLIC,
        les conteneurs en marche qui utilisent l'endroit (pour les nommer dans la
        confirmation) ; règle des stacks : `occupants=None`, rien à lire."""
        if not self._zone_disque:
            action(None)
            return
        chemin = chemin_fn()
        if not chemin:
            return
        self._verrouiller_pendant_suppression(
            "Lecture des applications qui utilisent cet endroit…"
        )
        self._ssh.run_async(
            CMD_MONTAGES_EN_MARCHE,
            lambda resultat: self._occupants_lus(resultat, chemin, action),
        )

    def _occupants_lus(self, resultat, chemin: str, action):
        if self._ferme:
            return
        self._deverrouiller_apres_suppression()
        if resultat.exit_code != 0:
            occupants = "?"  # lecture impossible : on le dira, sans bloquer
        else:
            occupants = conteneurs_utilisant(parse_docker_mounts(resultat.stdout), chemin)
        action(occupants)

    @staticmethod
    def _avertissement_occupants(occupants) -> str:
        """Rappel (zone disque) : arrêter les conteneurs qui utilisent l'endroit.

        `occupants` : None (règle des stacks, rien à dire), "?" (lecture
        impossible) ou la liste des conteneurs en marche concernés."""
        if occupants is None:
            return ""
        conseil = (
            "Il est conseillé d'arrêter les conteneurs qui utilisent ce dossier "
            "avant de modifier son contenu (bouton « Arrêter » de leur fiche) : une "
            "application qui lit ou écrit pendant la modification peut planter ou "
            "laisser des fichiers incohérents."
        )
        if occupants == "?":
            return (
                "\n\nImpossible de lire quelles applications utilisent cet endroit. "
                + conseil
            )
        if not occupants:
            return "\n\nAucun conteneur en marche n'utilise cet endroit."
        liste = "\n".join(f"  •  {nom}" for nom in occupants)
        return (
            "\n\nAttention, conteneur(s) en marche qui utilisent cet endroit :\n"
            f"{liste}\n\n" + conseil
        )

    def _envoyer_fichier(self, occupants=None, local: str = ""):
        """Envoie un fichier du PC dans le dossier affiché (étape 1 : choix et garde-fous).

        `local` : fichier déjà choisi (glisser-déposer) ; sinon on le demande."""
        if self._envoi_progression is not None:
            return
        if not local:
            local, _ = QFileDialog.getOpenFileName(
                self, f"Fichier à envoyer dans {self._chemin}"
            )
        if not local:
            return
        # Nom NFC : c'est sous cette forme qu'il sera créé sur le serveur.
        nom = _nom_normalise(os.path.basename(local))
        erreur = nom_fichier_envoi_valide(nom)
        try:
            taille = os.path.getsize(local)
        except OSError as exc:
            show_error(self, "Envoi impossible", f"Fichier illisible : {exc}")
            return
        if not erreur and not os.path.isfile(local):
            erreur = "Ce n'est pas un fichier ordinaire."
        if not erreur and taille > PLAFOND_ENVOI:
            erreur = (
                f"Ce fichier fait {_taille_humaine(taille)} : l'envoi est limité à "
                f"{_taille_humaine(PLAFOND_ENVOI)}."
            )
        destination = posixpath.join(self._chemin, nom)
        if not erreur:
            erreur = self._motif_fichier(destination)
        existant = self._vue.nom_existe(nom, _nom_normalise)
        if not erreur and existant is not None and existant.genre != "f":
            erreur = f"« {nom} » existe déjà et n'est pas un fichier ordinaire."
        if erreur:
            show_error(self, "Envoi refusé", erreur)
            return
        remplace = existant is not None
        description = (
            f"Le fichier « {nom} » ({_taille_humaine(taille)}) sera envoyé dans "
            f"{self._chemin}.\n\n"
        )
        if remplace:
            description += (
                "Un fichier du même nom existe déjà : il sera REMPLACÉ. Une copie "
                f"« {nom}.bak-<date> » est conservée au préalable, et le nouveau "
                "fichier garde le propriétaire et les droits de l'ancien.\n\n"
            )
        else:
            description += (
                "Le fichier appartiendra au propriétaire du dossier, en lecture et "
                "écriture seulement (jamais exécutable).\n\n"
            )
        if self._zone_disque:
            description += (
                "Par sécurité, le serveur revérifie au dernier moment que le dossier est "
                f"{self._texte_zone()}, sans lien symbolique."
                + self._avertissement_occupants(occupants)
            )
        else:
            description += (
                "Par sécurité, le serveur revérifie au dernier moment que le dossier est "
                "dans une stack, sans lien symbolique, et qu'aucune application en marche "
                "ne monte ce fichier."
            )
        try:
            apercu = commande_envoi_fichier(
                fichier_temporaire_envoi("/tmp/gestionnaire-envoi.XXXXXX"),
                destination,
                self._stacks_dir,
                disque=self._zone_disque,
            )
        except ValueError as exc:
            show_error(self, "Envoi refusé", str(exc))
            return
        if not confirm_action(
            self, "Envoyer un fichier", description, apercu,
            danger=remplace or bool(occupants),
        ):
            return
        a_lancer, entree = preparer_sudo(self, apercu, self._ssh)
        if a_lancer is None:
            return  # mot de passe sudo refusé ou annulé avant tout envoi
        self._ouvrir_progression_envoi("fichier", 0, "Envoi du fichier en cours…")
        self._ssh.run_async(
            CMD_PREPARER_ENVOI,
            lambda resultat: self._demarrer_envoi(resultat, local, destination),
        )

    def _ouvrir_progression_envoi(self, type_envoi: str, taille: int, message: str):
        """Fenêtre de progression et verrouillage, communs aux deux envois."""
        progression = QProgressDialog(
            "Préparation de l'envoi…", "Annuler", 0, 0, self
        )
        progression.setWindowTitle("Envoi")
        progression.setMinimumDuration(0)
        progression.setAutoClose(False)
        progression.setAutoReset(False)
        progression.canceled.connect(self._annuler_envoi)
        self._envoi_progression = progression
        self._envoi_annule = False
        self._envoi_dossier = ""
        self._envoi_type = type_envoi
        self._envoi_taille = taille
        self._envoi_archive_locale = ""
        self._envoi_annulation = threading.Event()
        self._verrouiller_pendant_suppression(message)

    def _envoyer_dossier(self, occupants=None, local: str = ""):
        """Envoie un dossier complet du PC (sous-dossiers compris) dans le dossier affiché.

        Étape 1 : choix du dossier (ou `local`, déposé par glisser-déposer), puis
        analyse (taille, nombre d'éléments) dans un thread de travail — un gros
        dossier peut être long à parcourir.
        """
        if self._envoi_progression is not None or self._analyse_progression is not None:
            return
        if not local:
            local = QFileDialog.getExistingDirectory(
                self, f"Dossier à envoyer dans {self._chemin}"
            )
        if not local:
            return
        # Lus au clic, rappelés dans la confirmation (après l'analyse du dossier).
        self._occupants_envoi = occupants
        self._envoi_annulation = threading.Event()
        annulation = self._envoi_annulation
        progression = QProgressDialog("Analyse du dossier…", "Annuler", 0, 0, self)
        progression.setWindowTitle("Envoi")
        progression.setMinimumDuration(0)
        progression.setAutoClose(False)
        progression.setAutoReset(False)
        progression.canceled.connect(annulation.set)
        self._analyse_progression = progression
        self._verrouiller_pendant_suppression("Analyse du dossier en cours…")
        self._constructeur_archive.inventorier(
            local, annulation, self._inventaire_pret
        )

    def _inventaire_pret(self, inventaire, erreur: str):
        """Étape 2 : garde-fous (nom, place sur le PC) puis confirmation."""
        if self._ferme:
            return
        progression = self._analyse_progression
        self._analyse_progression = None
        if progression is not None:
            progression.close()
            progression.deleteLater()
        self._deverrouiller_apres_suppression("Rien n'a été envoyé.")
        if erreur == "transfert annulé":
            self._info.setText("Envoi annulé.")
            return
        if not erreur and inventaire is not None:
            erreur = inventaire.erreur
        if erreur or inventaire is None:
            show_error(self, "Envoi refusé", erreur or "Lecture du dossier impossible.")
            return
        nom = inventaire.nom
        destination = posixpath.join(self._chemin, nom)
        erreur = self._motif_fichier(destination)
        # Comparaison sur le nom normalisé (NFC) : c'est ce nom-là qui sera créé.
        existe = self._vue.nom_existe(nom, _nom_normalise) is not None
        if not erreur and existe:
            erreur = (
                f"« {nom} » existe déjà dans {self._chemin}. Un dossier n'est jamais "
                "fusionné ni remplacé : renommez votre dossier sur le PC, ou supprimez "
                "l'existant d'abord."
            )
        taille_archive = taille_max_archive(inventaire)
        if not erreur:
            # L'archive est préparée dans le dossier temporaire du PC.
            erreur = motif_place_locale_insuffisante(taille_archive)
        if erreur:
            show_error(self, "Envoi refusé", erreur)
            return
        description = (
            f"Le dossier « {nom} » sera envoyé dans {self._chemin}, avec tout son "
            f"contenu : {inventaire.fichiers} fichier(s), {inventaire.dossiers} "
            f"dossier(s), {_taille_humaine(inventaire.taille)}.\n\n"
        )
        if inventaire.ignores:
            description += (
                f"{inventaire.ignores} élément(s) ne seront pas envoyés : liens, "
                "raccourcis de dossier ou noms impossibles sur le serveur.\n\n"
            )
        description += (
            "Les fichiers appartiendront au propriétaire du dossier, en lecture et "
            "écriture seulement (jamais exécutables).\n\n"
            "Avant d'envoyer quoi que ce soit, l'appli vérifie que le serveur a la "
            "place de recevoir l'archive et le dossier décompressé. Au dernier "
            f"moment, le serveur revérifie que le dossier est {self._texte_zone()}, sans "
            "lien symbolique, que « " + nom + " » n'existe pas encore et qu'il reste "
            "assez de place. Le dossier n'apparaît qu'une fois complet."
            + self._avertissement_occupants(getattr(self, "_occupants_envoi", None))
        )
        try:
            verification = commande_place_envoi_dossier(
                self._chemin, taille_archive, inventaire.taille
            )
            apercu = commande_envoi_dossier(
                fichier_temporaire_envoi("/tmp/gestionnaire-envoi.XXXXXX"),
                destination,
                inventaire.taille,
                self._stacks_dir,
                disque=self._zone_disque,
            )
        except ValueError as exc:
            show_error(self, "Envoi refusé", str(exc))
            return
        if not confirm_action(
            self, "Envoyer un dossier", description, apercu,
            danger=bool(getattr(self, "_occupants_envoi", None)),
        ):
            return
        a_lancer, entree = preparer_sudo(self, verification, self._ssh)
        if a_lancer is None:
            return  # mot de passe sudo refusé ou annulé avant tout envoi
        self._ouvrir_progression_envoi(
            "dossier", inventaire.taille, "Envoi du dossier en cours…"
        )
        self._envoi_inventaire = inventaire
        if self._envoi_progression is not None:
            self._envoi_progression.setLabelText(
                "Vérification de la place libre sur le serveur…"
            )
        self._ssh.run_async(
            a_lancer,
            lambda resultat: self._place_verifiee(resultat, destination),
            input_data=entree,
        )

    def _place_verifiee(self, resultat, destination: str):
        """Étape 3 : le serveur a la place, on prépare l'archive sur le PC."""
        if self._ferme:
            return
        if resultat.exit_code != 0:
            self._terminer_envoi(
                False,
                resultat.stderr.strip()
                or f"Vérification de la place impossible (code {resultat.exit_code}).",
            )
            return
        if self._envoi_annule:
            self._terminer_envoi(False, "transfert annulé")
            return
        inventaire = self._envoi_inventaire
        if self._envoi_progression is not None:
            self._envoi_progression.setLabelText(f"Préparation de « {inventaire.nom} »…")
        self._constructeur_archive.lancer(
            inventaire.entrees,
            self._envoi_annulation,
            lambda archive, erreur_archive: self._archive_prete(
                archive, erreur_archive, destination
            ),
        )

    def _archive_prete(self, archive: str, erreur: str, destination: str):
        """L'archive du dossier est prête sur le PC : on suit le chemin d'un fichier."""
        if self._ferme:
            if archive:
                try:
                    os.remove(archive)
                except OSError:
                    pass
            return
        self._envoi_archive_locale = archive
        if erreur or not archive:
            self._terminer_envoi(False, erreur or "Préparation du dossier impossible.")
            return
        if self._envoi_annule:
            self._terminer_envoi(False, "transfert annulé")
            return
        self._ssh.run_async(
            CMD_PREPARER_ENVOI,
            lambda resultat: self._demarrer_envoi(resultat, archive, destination),
        )

    def _demarrer_envoi(self, resultat, local: str, destination: str):
        dossier = dossier_temporaire_envoi(resultat.stdout)
        self._envoi_dossier = dossier
        if resultat.exit_code != 0 or not dossier:
            self._terminer_envoi(
                False, resultat.stderr.strip() or "Le serveur n'a pas pu préparer l'envoi."
            )
            return
        if self._envoi_annule or self._ferme:
            self._terminer_envoi(False, "transfert annulé")
            return
        progression = self._envoi_progression
        if progression is not None:
            progression.setRange(0, 100)
            progression.setValue(0)
            progression.setLabelText(
                f"Envoi de {posixpath.basename(destination)}…"
            )

        def avance(fait, total):
            if total > 0 and not self._ferme and self._envoi_progression is not None:
                self._envoi_progression.setValue(min(100, int(fait * 100 / total)))

        def fini(ok, message):
            if not ok:
                self._terminer_envoi(False, message)
                return
            self._installer_envoi(destination)

        try:
            self._envoi_handle = self._ssh.sftp_put(
                local, fichier_temporaire_envoi(dossier), avance, fini
            )
        except Exception as exc:  # noqa: BLE001 - erreur présentée dans l'interface
            self._terminer_envoi(False, str(exc))

    def _installer_envoi(self, destination: str):
        """Étape 2 : le fichier est sur le serveur (dossier privé), on le met en place."""
        if self._envoi_annule or self._ferme:
            self._terminer_envoi(False, "transfert annulé")
            return
        progression = self._envoi_progression
        if progression is not None:
            progression.setRange(0, 0)
            progression.setLabelText("Mise en place sur le serveur…")
        try:
            if self._envoi_type == "dossier":
                commande = commande_envoi_dossier(
                    fichier_temporaire_envoi(self._envoi_dossier),
                    destination,
                    self._envoi_taille,
                    self._stacks_dir,
                    disque=self._zone_disque,
                )
            else:
                commande = commande_envoi_fichier(
                    fichier_temporaire_envoi(self._envoi_dossier),
                    destination,
                    self._stacks_dir,
                    disque=self._zone_disque,
                )
        except ValueError as exc:
            self._terminer_envoi(False, str(exc))
            return
        # Le mot de passe sudo a été obtenu avant l'envoi (geste explicite) :
        # `preparer_sudo` ne redemande rien ici, il le réutilise.
        a_lancer, entree = preparer_sudo(self, commande, self._ssh)
        if a_lancer is None:
            self._terminer_envoi(False, "Mot de passe sudo indisponible : rien n'a été modifié.")
            return
        self._ssh.run_async(
            a_lancer,
            lambda resultat: self._terminer_envoi(
                resultat.exit_code == 0,
                resultat.stderr.strip()
                or f"Mise en place impossible (code {resultat.exit_code}).",
                destination,
            ),
            input_data=entree,
            # Une grosse décompression reste muette longtemps : délai à sa mesure.
            timeout=(
                delai_installation_dossier(self._envoi_taille)
                if self._envoi_type == "dossier" else 60
            ),
        )

    def _annuler_envoi(self):
        if self._envoi_progression is None:
            return
        self._envoi_annule = True
        self._envoi_annulation.set()
        if self._envoi_handle is not None:
            self._envoi_handle.cancel()

    def _terminer_envoi(self, ok: bool, message: str, destination: str = ""):
        dossier = self._envoi_dossier
        self._envoi_dossier = ""
        # L'archive locale d'un dossier n'a plus d'utilité, réussite ou non.
        archive = self._envoi_archive_locale
        self._envoi_archive_locale = ""
        if archive:
            try:
                os.remove(archive)
            except OSError:
                pass
        type_envoi = self._envoi_type
        self._envoi_inventaire = None
        if dossier:
            try:
                self._ssh.run_async(commande_nettoyage_envoi(dossier), lambda _r: None)
            except ValueError:
                pass
        evenement = getattr(self._services, "evenement", None)
        if ok and callable(evenement):
            # Libellé rédigé seulement : ni commande, ni contenu, ni sortie serveur.
            evenement(
                "Applications",
                f"{'Dossier' if type_envoi == 'dossier' else 'Fichier'} "
                f"« {posixpath.basename(destination)} » envoyé "
                + ("sur un disque de données" if self._zone_disque else "dans une stack"),
                "reussite",
                "",
            )
        if self._ferme:
            return
        progression = self._envoi_progression
        self._envoi_progression = None
        self._envoi_handle = None
        annule = self._envoi_annule
        self._envoi_annule = False
        if progression is not None:
            progression.close()
            progression.deleteLater()
        if ok:
            self._deverrouiller_apres_suppression(
                "Dossier envoyé." if type_envoi == "dossier" else "Fichier envoyé."
            )
            self._charger()
            return
        self._deverrouiller_apres_suppression("Rien n'a été modifié.")
        if not annule and message != "transfert annulé":
            show_error(self, "Envoi impossible", message or "Une erreur inconnue est survenue.")

    def _supprimer_selection(self, occupants=None):
        """Supprime les fichiers sélectionnés et les dossiers VIDES (27/11/2026).

        Une seule confirmation, qui liste les éléments et montre la commande
        exacte ; chaque élément est revérifié côté serveur (zone, lien
        symbolique, conteneur en marche selon la règle, dossier vide). Jamais
        de `rm -r` : un dossier qui contient quelque chose est refusé."""
        selection = self._selection_gerable()
        if not selection:
            return
        fichiers = [e.chemin for e in selection if e.genre == "f"]
        dossiers = [e.chemin for e in selection if e.genre == "d"]
        try:
            for element in selection:
                motif = self._motif_fichier(element.chemin)
                if motif:
                    raise ValueError(motif)
            commande = commande_suppression_elements(
                fichiers, dossiers, self._stacks_dir, disque=self._zone_disque
            )
        except ValueError as exc:
            show_error(self, "Suppression refusée", str(exc))
            return
        if len(selection) == 1:
            element = selection[0]
            genre = "dossier" if element.genre == "d" else "fichier"
            titre = f"Supprimer le {genre}"
            quoi = f"Le {genre} « {element.chemin} » sera définitivement supprimé."
        else:
            titre = "Supprimer la sélection"
            noms = [f"  •  {e.nom}{'/' if e.genre == 'd' else ''}" for e in selection[:15]]
            if len(selection) > 15:
                noms.append(f"  •  … et {len(selection) - 15} autre(s)")
            quoi = (
                f"{len(selection)} éléments de {self._chemin} seront définitivement "
                "supprimés :\n" + "\n".join(noms)
            )
        if dossiers:
            quoi += (
                "\n\nUn dossier n'est supprimé que s'il est VIDE : s'il contient quelque "
                "chose, le serveur refuse et s'arrête là (ce qui précède est supprimé, "
                "rien de ce qui suit)."
            )
        verifie = (
            "Il n'y a pas de corbeille. Par sécurité, le serveur revérifie au dernier "
            f"moment, élément par élément, qu'il est bien {self._texte_zone()} et que "
            "le chemin ne passe par aucun lien symbolique."
            + self._avertissement_occupants(occupants)
            if self._zone_disque else
            "Il n'y a pas de corbeille. Par sécurité, le serveur revérifie au dernier "
            "moment, élément par élément, qu'il est bien dans une stack, que le chemin "
            "ne passe par aucun lien symbolique et qu'aucune application en marche ne "
            "l'utilise."
        )
        if not confirm_action(self, titre, quoi + "\n\n" + verifie, commande, danger=True):
            return
        a_lancer, entree = preparer_sudo(self, commande, self._ssh)
        if a_lancer is None:
            return
        self._verrouiller_pendant_suppression("Suppression en cours…")
        self._ssh.run_async(
            a_lancer,
            lambda resultat, n=len(selection): self._fin_suppression_fichier(resultat, n),
            input_data=entree,
        )

    # Ancien nom (un seul fichier) : même geste, la sélection en cours.
    _supprimer_fichier_selectionne = _supprimer_selection

    def _fin_suppression_fichier(self, resultat, nombre: int = 1):
        if self._ferme:
            return
        if resultat.exit_code != 0:
            self._deverrouiller_apres_suppression(
                "Rien n'a été supprimé." if nombre == 1
                else "Suppression arrêtée au premier refus."
            )
            detail = (
                resultat.stderr.strip()
                or f"Suppression impossible (code {resultat.exit_code})."
            )
            if nombre > 1:
                detail += (
                    "\n\nLes éléments traités avant ce refus ont été supprimés ; "
                    "la liste est relue pour le montrer."
                )
            show_error(self, "Échec de la suppression", detail)
            if nombre > 1:
                self._charger()
            return
        evenement = getattr(self._services, "evenement", None)
        if callable(evenement) and nombre > 1:
            # Libellé rédigé seulement : ni commande, ni sortie serveur.
            evenement(
                "Applications",
                f"{nombre} éléments supprimés "
                + ("sur un disque de données" if self._zone_disque else "dans une stack"),
                "reussite",
                "",
            )
        self._deverrouiller_apres_suppression()
        self._charger()

    def _nouveau_dossier(self, occupants=None):
        """Crée un dossier vide dans le dossier affiché (27/11/2026)."""
        saisie, ok = QInputDialog.getText(
            self, "Nouveau dossier", f"Nom du dossier à créer dans {self._chemin} :"
        )
        if not ok:
            return
        nom = nom_renommage_normalise(saisie)
        destination = posixpath.join(self._chemin, nom)
        try:
            if nom_fichier_envoi_valide(nom):
                raise ValueError("Le nom du dossier doit être un nom simple, sans barre oblique.")
            motif = self._motif_fichier(destination)
            if motif:
                raise ValueError(motif)
            if self._vue.nom_existe(nom, nom_renommage_normalise) is not None:
                raise ValueError(f"Un élément s'appelle déjà « {nom} » dans ce dossier.")
            commande = commande_creation_dossier(
                destination, self._stacks_dir, disque=self._zone_disque
            )
        except ValueError as exc:
            show_error(self, "Création refusée", str(exc))
            return
        if not confirm_action(
            self,
            "Nouveau dossier",
            f"Le dossier « {nom} » sera créé dans {self._chemin}. Il appartiendra au "
            "propriétaire du dossier parent.\n\n"
            "Par sécurité, le serveur revérifie au dernier moment que le dossier est "
            f"{self._texte_zone()}, sans lien symbolique, et que le nom est libre."
            + self._avertissement_occupants(occupants),
            commande,
        ):
            return
        a_lancer, entree = preparer_sudo(self, commande, self._ssh)
        if a_lancer is None:
            return
        self._verrouiller_pendant_suppression("Création du dossier…")
        self._ssh.run_async(
            a_lancer,
            lambda resultat: self._fin_nouveau_dossier(resultat, nom),
            input_data=entree,
        )

    def _fin_nouveau_dossier(self, resultat, nom: str):
        if self._ferme:
            return
        if resultat.exit_code != 0:
            self._deverrouiller_apres_suppression("Aucun dossier n'a été créé.")
            show_error(
                self,
                "Création impossible",
                resultat.stderr.strip() or f"Création impossible (code {resultat.exit_code}).",
            )
            return
        evenement = getattr(self._services, "evenement", None)
        if callable(evenement):
            evenement(
                "Applications",
                f"Dossier « {nom} » créé "
                + ("sur un disque de données" if self._zone_disque else "dans une stack"),
                "reussite",
                "",
            )
        self._deverrouiller_apres_suppression()
        self._charger()

    def _renommer_selection(self, occupants=None):
        """Renomme le fichier ou le dossier sélectionné, sans le déplacer."""
        item = self._vue.item_unique()
        if item is None or item.data(0, Qt.UserRole) not in {"f", "d"}:
            return
        type_entree = item.data(0, Qt.UserRole)
        chemin = str(item.data(0, Qt.UserRole + 1) or "")
        ancien = posixpath.basename(chemin)
        genre = "dossier" if type_entree == "d" else "fichier"
        saisie, ok = QInputDialog.getText(
            self, "Renommer", f"Nouveau nom du {genre} « {ancien} » :", text=ancien
        )
        if not ok:
            return
        nom = nom_renommage_normalise(saisie)
        if nom == ancien:
            return  # rien à faire
        destination = posixpath.join(posixpath.dirname(chemin), nom)
        try:
            motif = self._motif_fichier(chemin) or (
                self._motif_fichier(destination) if nom else ""
            )
            if motif:
                raise ValueError(motif)
            # Contrôle anticipé sur l'affichage (le serveur le rejoue) ;
            # comparaison sur le nom normalisé pour éviter les faux doublons.
            # L'élément renommé lui-même ne compte pas : passer un nom décomposé
            # (NFD) à sa forme composée (NFC) est un renommage légitime.
            existant = self._vue.nom_existe(nom, nom_renommage_normalise)
            if existant is not None and existant.chemin != chemin:
                raise ValueError(f"Un élément s'appelle déjà « {nom} » dans ce dossier.")
            commande = commande_renommage(
                chemin, nom, self._stacks_dir, disque=self._zone_disque
            )
        except ValueError as exc:
            show_error(self, "Renommage refusé", str(exc))
            return
        avertissement = (
            "\n\nAttention : si une application ou un fichier de configuration "
            "désigne ce " + genre + " par son nom, il faudra les mettre à jour."
        )
        if not confirm_action(
            self,
            "Renommer",
            f"Le {genre} « {ancien} » sera renommé en « {nom} », dans le même "
            f"dossier ({posixpath.dirname(chemin)}).\n\n"
            + (
                "Par sécurité, le serveur revérifie au dernier moment que le chemin "
                f"est {self._texte_zone()}, sans lien symbolique, et que le nouveau "
                "nom est libre."
                + avertissement
                + self._avertissement_occupants(occupants)
                if self._zone_disque else
                "Par sécurité, le serveur revérifie au dernier moment que le chemin est "
                "dans une stack, sans lien symbolique, que le nouveau nom est libre et "
                "qu'aucune application en marche n'utilise cet élément."
                + avertissement
            ),
            commande,
            danger=bool(occupants and occupants != "?"),
        ):
            return
        a_lancer, entree = preparer_sudo(self, commande, self._ssh)
        if a_lancer is None:
            return
        self._verrouiller_pendant_suppression("Renommage en cours…")
        self._ssh.run_async(
            a_lancer,
            lambda resultat: self._fin_renommage(resultat, genre, nom),
            input_data=entree,
        )

    def _fin_renommage(self, resultat, genre: str, nom: str):
        if self._ferme:
            return
        if resultat.exit_code != 0:
            self._deverrouiller_apres_suppression("Rien n'a été renommé.")
            show_error(
                self,
                "Échec du renommage",
                resultat.stderr.strip()
                or f"Renommage impossible (code {resultat.exit_code}).",
            )
            return
        evenement = getattr(self._services, "evenement", None)
        if callable(evenement):
            # Libellé rédigé seulement : ni commande, ni sortie serveur.
            evenement(
                "Applications",
                f"{genre.capitalize()} renommé en « {nom} » "
                + ("sur un disque de données" if self._zone_disque else "dans une stack"),
                "reussite",
                "",
            )
        self._deverrouiller_apres_suppression()
        self._charger()

    def _nouveau_fichier_texte(self):
        if self._racine_type and self._racine_type != "d":
            return
        nom, ok = QInputDialog.getText(
            self,
            "Nouveau fichier texte",
            f"Nom du fichier à créer dans {self._chemin} :",
        )
        if not ok:
            return
        nom = nom.strip()
        if not nom or nom in {".", ".."} or "/" in nom or "\0" in nom:
            show_error(
                self,
                "Nom de fichier invalide",
                "Indiquez un nom de fichier simple, sans barre oblique.",
            )
            return
        self._ouvrir_editeur_texte(posixpath.join(self._chemin, nom))

    def _editer_fichier_selectionne(self):
        item = self._vue.item_unique()
        if item is None or item.data(0, Qt.UserRole) != "f":
            return
        chemin = str(item.data(0, Qt.UserRole + 1) or "")
        if self._est_dans_racine(chemin):
            self._ouvrir_editeur_texte(chemin)

    def _ouvrir_editeur_texte(self, chemin: str):
        from ui.editeur_fichier import ouvrir_editeur

        ouvrir_editeur(
            self,
            self._ssh,
            chemin=chemin,
            services=self._services,
            racine_autorisee=self._racine,
        )
        self._charger()

    def _telecharger_fichier_selectionne(self):
        if self._telechargement_progression is not None:
            return
        selection = self._selection_gerable()
        if not selection or not all(self._est_dans_racine(e.chemin) for e in selection):
            return
        if len(selection) > 1:
            # Plusieurs éléments : une seule archive (plus simple et plus sûr
            # que N transferts qui peuvent s'arrêter au milieu).
            est_dossier = True
            base = posixpath.basename(self._chemin.rstrip("/")) or "selection"
            nom_propose = f"{base}-selection.tar.gz"
            titre = f"Enregistrer les {len(selection)} éléments (archive compressée)"
        else:
            est_dossier = selection[0].genre == "d"
            nom_propose = selection[0].nom + (".tar.gz" if est_dossier else "")
            titre = (
                "Enregistrer le dossier compressé" if est_dossier
                else "Enregistrer le fichier"
            )
        local, _ = QFileDialog.getSaveFileName(self, titre, nom_propose)
        if not local:
            return
        try:
            if len(selection) > 1:
                commande = commande_preparation_telechargement_multiple(
                    self._chemin, [e.nom for e in selection]
                )
            else:
                commande = commande_preparation_telechargement(
                    selection[0].chemin, est_dossier
                )
        except ValueError as exc:
            show_error(self, "Téléchargement impossible", str(exc))
            return
        a_lancer, entree = preparer_sudo(self, commande, self._ssh)
        if a_lancer is None:
            return

        progression = QProgressDialog(
            "Compression du dossier…" if est_dossier else "Préparation du fichier…",
            "Annuler",
            0,
            0,
            self,
        )
        progression.setWindowTitle("Téléchargement")
        progression.setMinimumDuration(0)
        progression.setAutoClose(False)
        progression.setAutoReset(False)
        progression.canceled.connect(self._annuler_telechargement)
        self._telechargement_progression = progression
        self._telechargement_annule = False
        self._telechargement_temporaire = ""
        self._maj_actions_fichier()
        self._ssh.run_async(
            a_lancer,
            lambda resultat: self._demarrer_transfert(resultat, local),
            input_data=entree,
        )

    def _demarrer_transfert(self, resultat, local: str):
        temporaire = chemin_temporaire_telechargement(resultat.stdout)
        self._telechargement_temporaire = temporaire
        if resultat.exit_code != 0 or not temporaire:
            message = resultat.stderr.strip() or "Le fichier n'a pas pu être préparé."
            self._terminer_telechargement(False, message)
            return
        if self._telechargement_annule or self._ferme:
            self._terminer_telechargement(False, "transfert annulé")
            return

        progression = self._telechargement_progression
        if progression is not None:
            progression.setRange(0, 100)
            progression.setValue(0)
            progression.setLabelText(
                f"Téléchargement de {os.path.basename(local)}…"
            )

        def avance(fait, total):
            if total > 0 and not self._ferme and self._telechargement_progression is not None:
                self._telechargement_progression.setValue(
                    min(100, int(fait * 100 / total))
                )

        try:
            handle = self._ssh.sftp_get(
                temporaire,
                local,
                avance,
                self._terminer_telechargement,
            )
            if self._telechargement_progression is not None:
                self._telechargement_handle = handle
        except Exception as exc:  # noqa: BLE001 - erreur présentée dans l'interface
            self._terminer_telechargement(False, str(exc))

    def _annuler_telechargement(self):
        if self._telechargement_progression is None:
            return
        self._telechargement_annule = True
        if self._telechargement_handle is not None:
            self._telechargement_handle.cancel()

    def _terminer_telechargement(self, ok: bool, message: str):
        temporaire = self._telechargement_temporaire
        self._telechargement_temporaire = ""
        if temporaire:
            self._ssh.run_async(
                "rm -f -- " + shlex.quote(temporaire),
                lambda _resultat: None,
            )
        if self._ferme:
            return
        progression = self._telechargement_progression
        self._telechargement_progression = None
        self._telechargement_handle = None
        annule = self._telechargement_annule
        self._telechargement_annule = False
        if progression is not None:
            progression.close()
            progression.deleteLater()
        self._maj_actions_fichier()
        if ok:
            self._info.setText("Fichier téléchargé sur cet ordinateur.")
        elif not annule and message != "transfert annulé":
            show_error(
                self,
                "Téléchargement impossible",
                message or "Une erreur inconnue est survenue.",
            )

    def _remonter(self):
        cible = posixpath.dirname(self._chemin)
        if self._est_dans_racine(cible):
            self._chemin = cible
            self._charger()

    def _verrouiller_pendant_suppression(self, message: str):
        for bouton in (
            self._supprimer_btn,
            self._retour_btn,
            self._actualiser_btn,
            self._nouveau_btn,
            self._envoyer_btn,
            self._actions_btn,
        ):
            bouton.setEnabled(False)
        for act in self._toutes_actions():
            act.setEnabled(False)
        # La vue entière : liste, recherche ET fil d'Ariane (pas de navigation
        # pendant qu'une opération tourne).
        self._vue.setEnabled(False)
        self._info.setText(message)

    def _deverrouiller_apres_suppression(self, message: str = ""):
        self._vue.setEnabled(True)
        self._actualiser_btn.setEnabled(True)
        self._act_nouveau_fichier.setEnabled(self._racine_type in {"", "d"})
        self._retour_btn.setEnabled(self._chemin != self._racine)
        self._supprimer_btn.setEnabled(self._suppression_possible())
        self._maj_actions_fichier()
        if message:
            self._info.setText(message)

    def _supprimer_stockage(self):
        """Étape 1 : vérifier, AU MOMENT DU CLIC, qu'aucun conteneur en marche
        n'utilise ce stockage. L'état affiché par la page peut dater."""
        if not self._suppression or not self._suppression_possible():
            return
        try:
            commande = commande_suppression_stockage(
                self._racine, self._type_stockage, self._source, self._stacks_dir
            )
        except ValueError as exc:
            show_error(self, "Suppression refusée", str(exc))
            return
        self._verrouiller_pendant_suppression(
            "Vérification : ce stockage est-il utilisé par une application en marche ?"
        )
        self._ssh.run_async(
            CMD_MONTAGES_EN_MARCHE,
            lambda resultat, c=commande: self._apres_verification_usage(resultat, c),
        )

    def _apres_verification_usage(self, resultat, commande: str):
        if self._ferme:
            return
        if resultat.exit_code != 0:
            self._deverrouiller_apres_suppression("Vérification impossible.")
            show_error(
                self,
                "Suppression annulée",
                "Impossible de vérifier si une application utilise encore ce "
                "stockage : par prudence, rien n'a été supprimé.\n\n"
                + (resultat.stderr.strip() or f"Code de retour {resultat.exit_code}."),
            )
            return
        occupants = conteneurs_utilisant(
            parse_docker_mounts(resultat.stdout),
            self._racine,
            self._type_stockage,
            self._source,
        )
        if occupants:
            self._deverrouiller_apres_suppression(
                "Suppression impossible tant que l'application tourne."
            )
            liste = "\n".join(f"  •  {nom}" for nom in occupants)
            boite = QMessageBox(self)
            boite.setIcon(QMessageBox.Information)
            boite.setWindowTitle("Arrête d'abord l'application")
            boite.setText("Ce stockage est encore utilisé par un conteneur en marche.")
            boite.setInformativeText(
                f"Conteneur(s) concerné(s) :\n{liste}\n\n"
                "Une application qui tourne lit et écrit en permanence dans son "
                "stockage. Lui retirer ses données pendant qu'elle travaille peut "
                "la faire planter, ou laisser des fichiers à moitié écrits — une "
                "base de données, par exemple, peut en sortir corrompue.\n\n"
                "Arrête d'abord l'application avec le bouton « Arrêter » de sa "
                "fiche, puis revenez ici supprimer le stockage. Au prochain "
                "démarrage, selon sa configuration, Docker recréera un dossier "
                "vide (l'application repartira de zéro) ou refusera de démarrer "
                "tant que le dossier manque."
            )
            boite.exec()
            return
        self._confirmer_suppression(commande)

    def _confirmer_suppression(self, commande: str):
        """Étape 2 : double confirmation, puis suppression (gardes rejouées)."""
        self._deverrouiller_apres_suppression()
        cible = self._source if self._type_stockage == "volume" else self._racine
        if self._type_stockage == "volume":
            description = (
                f"Le volume Docker « {cible} » et toutes ses données seront "
                "définitivement supprimés."
            )
        else:
            description = (
                f"Le dossier « {cible} » et tout son contenu seront définitivement "
                "supprimés.\n\nPar sécurité, le serveur revérifie au dernier "
                "moment que le dossier est bien dans une stack, qu'il ne passe "
                "par aucun lien symbolique et qu'aucune application en marche ne "
                "l'utilise : si l'une de ces conditions n'est plus vraie, rien "
                "n'est effacé."
            )
        if not confirm_action(
            self,
            "Supprimer le stockage",
            description,
            commande,
            danger=True,
        ):
            return
        saisie, ok = QInputDialog.getText(
            self,
            "Confirmation finale",
            "Cette opération est irréversible.\nÉcrivez Oui pour confirmer la suppression :",
        )
        if not ok or saisie.strip() != "Oui":
            return
        a_lancer, entree = preparer_sudo(self, commande, self._ssh)
        if a_lancer is None:
            return
        self._verrouiller_pendant_suppression("Suppression du stockage en cours…")
        self._ssh.run_async(a_lancer, self._fin_suppression, input_data=entree)

    def _fin_suppression(self, resultat):
        # La page doit apprendre la suppression même si la fenêtre a été fermée
        # entre-temps : c'est elle qui affiche la mention « supprimé ».
        if resultat.exit_code == 0 and callable(self._on_deleted):
            self._on_deleted(
                self._source or self._racine,
                self._type_stockage,
                self._racine,
            )
        if self._ferme:
            return
        if resultat.exit_code != 0:
            self._deverrouiller_apres_suppression("Rien n'a été supprimé.")
            detail = resultat.stderr.strip() or (
                f"Suppression impossible (code {resultat.exit_code})."
            )
            if self._type_stockage == "volume" and "in use" in detail:
                detail = (
                    "Docker refuse de supprimer un volume encore rattaché à un "
                    "conteneur — même arrêté. Il faut d'abord supprimer ce "
                    "conteneur (par exemple en retirant la stack), puis revenir "
                    "supprimer le volume.\n\n" + detail
                )
            show_error(self, "Échec de la suppression", detail)
            return
        self.accept()


class ApplicationsV1Page(QWidget):
    """Vue orientée applications, volontairement petite mais utilisable."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._config = services.config
        self._applications: list[ApplicationVue] = []
        self._stats: dict = {}
        self._mounts = []
        self._generation = 0
        self._busy = False
        self._lectures_restantes = 0
        self._selection_demandee = ""
        self._action_docker_en_cours = False
        self._actions_docker = deque()
        self._rafraichir_apres_lecture = False
        self._commande_en_cours = False
        self._boutons_commandes: list[QPushButton] = []
        self._handle_commande = None
        self._sequence_commandes: list[tuple[str, bool]] = []
        self._sequence_index = 0
        self._sequence_echec = False
        self._commandes_application_id = ""
        # (application, services déclarés) actuellement affichés dans la carte
        # des commandes : on ne la reconstruit que s'ils changent.
        self._commandes_signature = None
        self._analyse_stockage_generation = 0
        self._explorateur_stockage = None
        self._stockages_supprimes: dict[str, tuple[str, str]] = {}
        # Mini-courbes : échantillons récents par application (mémoire vive),
        # et dernière mesure de chaque conteneur pour son débit réseau.
        self._historique = HistoriqueStats()
        self._mesures_precedentes: dict[str, tuple[float, object]] = {}
        self._debits_reseau: dict[str, float] = {}
        self._generation_stats = 0
        self._lecture_stats_en_cours = False
        self._disposition_large: bool | None = None
        self._build()
        self._ssh.state_changed.connect(self._on_ssh_state)
        # Relecture de `docker stats` seule (légère), page affichée uniquement :
        # c'est ce qui nourrit les mini-courbes. Même réglage que le tableau de bord.
        self._minuteur_stats = QTimer(self)
        self._minuteur_stats.timeout.connect(self._lire_stats_auto)

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 8, 20, 16)
        layout.setSpacing(10)

        splitter = QSplitter(Qt.Horizontal)

        gauche = QWidget()
        gauche_layout = QVBoxLayout(gauche)
        gauche_layout.setContentsMargins(0, 0, 0, 0)
        gauche_layout.setSpacing(8)
        self._rafraichir_btn = QPushButton("Rafraîchir")
        apply_button_style_to_widget(self._rafraichir_btn, "secondary")
        self._rafraichir_btn.clicked.connect(self.refresh)
        gauche_layout.addWidget(self._rafraichir_btn)
        self._liste = QListWidget()
        self._liste.setMinimumWidth(170)
        self._liste.setMaximumWidth(260)
        self._liste.setIconSize(QSize(10, 10))
        self._liste.setStyleSheet(
            f"QListWidget::item {{ padding:7px 8px; font-weight:600; "
            f"color:{COLORS['text_primary']}; }}"
        )
        self._liste.currentRowChanged.connect(self._afficher_selection)
        gauche_layout.addWidget(self._liste, 1)
        splitter.addWidget(gauche)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        droite = QWidget()
        droite_layout = QVBoxLayout(droite)
        droite_layout.setContentsMargins(0, 0, 8, 0)
        droite_layout.setSpacing(10)
        scroll.setWidget(droite)

        # ---- En-tête de fiche (hors carte) : avatar, nom + état, actions ----
        self._entete = QWidget()
        self._entete_grille = QGridLayout(self._entete)
        self._entete_grille.setContentsMargins(0, 4, 0, 4)
        self._entete_grille.setHorizontalSpacing(14)
        self._entete_grille.setVerticalSpacing(10)
        self._avatar = QLabel()
        self._avatar.setFixedSize(52, 52)
        self._entete_grille.addWidget(self._avatar, 0, 0, Qt.AlignTop)
        bloc_titre = QVBoxLayout()
        bloc_titre.setSpacing(2)
        ligne_nom = QHBoxLayout()
        ligne_nom.setSpacing(10)
        self._nom = QLabel("Sélectionne une application")
        self._nom.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-size:{FONT_PT_TITRE}px; font-weight:700;"
        )
        ligne_nom.addWidget(self._nom)
        self._etat = etiquette("")
        ligne_nom.addWidget(self._etat, 0, Qt.AlignVCenter)
        ligne_nom.addStretch(1)
        bloc_titre.addLayout(ligne_nom)
        self._details = QLabel("")
        self._details.setWordWrap(True)
        self._details.setStyleSheet(f"color:{COLORS['text_secondary']};")
        bloc_titre.addWidget(self._details)
        self._entete_grille.addLayout(bloc_titre, 0, 1)
        self._entete_grille.setColumnStretch(1, 1)

        self._actions = QWidget()
        actions = QHBoxLayout(self._actions)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(8)
        # Une seule action principale (ouvrir l'appli) ; Démarrer / Arrêter ne
        # s'affichent que lorsqu'ils ont un sens (voir _afficher_selection).
        self._web_btn = self._bouton("Ouvrir l'interface web", "primary", self._ouvrir_web)
        self._start_btn = self._bouton("Démarrer", "secondary", lambda: self._agir("start"))
        self._stop_btn = self._bouton("Arrêter", "secondary", lambda: self._agir("stop"))
        self._restart_btn = self._bouton(
            "Redémarrer", "secondary", lambda: self._agir("restart")
        )
        self._plus_btn = self._bouton("Plus", "secondary", lambda: None)
        self._plus_btn.clicked.disconnect()
        menu_plus = QMenu(self._plus_btn)
        # Gestes moins fréquents, rangés dans « Plus » (QAction : même API
        # setEnabled que les anciens boutons).
        self._logs_btn = menu_plus.addAction("Voir les journaux", self._ouvrir_logs)
        self._shell_btn = menu_plus.addAction(
            "Terminal dans le conteneur", self._ouvrir_terminal
        )
        self._shell_btn.setToolTip(
            "Ouvrir une fenêtre de terminal avec un shell dans le conteneur "
            "(docker exec -it). Le mot de passe SSH, s'il y en a un, se tape dans "
            "cette fenêtre ; la session n'apparaît pas dans le journal."
        )
        menu_plus.setToolTipsVisible(True)
        menu_plus.addSeparator()
        # Lien qui survit à l'app : confié au ssh du système, dans une console.
        self._lien_console_btn = menu_plus.addAction(
            LIBELLE_LIEN_CONSOLE, self._ouvrir_lien_console
        )
        self._lien_console_btn.setToolTip(AIDE_LIEN_CONSOLE)
        self._stop_tunnel_btn = menu_plus.addAction(
            "Arrêter la redirection", self._arreter_redirections
        )
        self._plus_btn.setMenu(menu_plus)
        for bouton in (
            self._web_btn, self._start_btn, self._stop_btn, self._restart_btn, self._plus_btn
        ):
            actions.addWidget(bouton)
        droite_layout.addWidget(self._entete)

        # ---- Tuiles de tendance ----
        self._tuiles_holder = QWidget()
        self._tuiles_grille = QGridLayout(self._tuiles_holder)
        self._tuiles_grille.setContentsMargins(0, 0, 0, 0)
        self._tuiles_grille.setSpacing(12)
        self._tuile_cpu = TuileTendance("CPU", COLORS["info"])
        self._tuile_memoire = TuileTendance("Mémoire", COLORS["accent_alt"])
        self._tuile_disque = TuileTendance("Disque (E/S)", COLORS["primary_canard"])
        self._tuile_reseau = TuileTendance("Réseau (E/S)", COLORS["accent"])
        self._tuiles = (
            self._tuile_cpu, self._tuile_memoire, self._tuile_disque, self._tuile_reseau
        )
        droite_layout.addWidget(self._tuiles_holder)

        # ---- Conteneurs ----
        self._fiche = carte()
        fiche = self._fiche.layout()
        self._compte_conteneurs = etiquette("", "ok")
        fiche.addLayout(self._ligne_titre("Conteneurs Docker", self._compte_conteneurs))
        self._conteneurs = QTreeWidget()
        self._conteneurs.setHeaderLabels(
            ["Nom", "Statut", "Depuis", "CPU", "Mémoire", "Réseau (E/S)", ""]
        )
        self._conteneurs.setRootIsDecorated(False)
        self._conteneurs.setIconSize(QSize(10, 10))
        self._conteneurs.setSelectionMode(QAbstractItemView.SingleSelection)
        entete_conteneurs = self._conteneurs.header()
        entete_conteneurs.setSectionResizeMode(0, QHeaderView.Stretch)
        for colonne in range(1, 7):
            entete_conteneurs.setSectionResizeMode(colonne, QHeaderView.ResizeToContents)
        entete_conteneurs.setStretchLastSection(False)
        self._conteneurs.setMinimumHeight(90)
        # Réseau (5), Depuis (2) puis Mémoire (4) s'effacent quand la place manque.
        ColonnesSecondaires(self._conteneurs, {5: 640, 2: 540, 4: 460})
        self._conteneurs.currentItemChanged.connect(self._afficher_informations)
        fiche.addWidget(self._conteneurs)
        droite_layout.addWidget(self._fiche)

        # ---- Stockages persistants | Informations ----
        self._bas_holder = QWidget()
        self._bas_grille = QGridLayout(self._bas_holder)
        self._bas_grille.setContentsMargins(0, 0, 0, 0)
        self._bas_grille.setSpacing(12)

        self._stockage = carte()
        stockage_layout = self._stockage.layout()
        self._compte_stockages = etiquette("", "info")
        stockage_layout.addLayout(
            self._ligne_titre("Stockages persistants", self._compte_stockages)
        )
        self._stockage_info = texte_carte(
            "Volumes Docker et dossiers de l'hôte utilisés par cette application.",
            secondaire=True,
        )
        stockage_layout.addWidget(self._stockage_info)
        self._stockage_tree = QTreeWidget()
        self._stockage_tree.setHeaderLabels(
            ["Type", "Conteneur", "Source", "Dans le conteneur", "Accès"]
        )
        self._stockage_tree.setRootIsDecorated(False)
        self._stockage_tree.header().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self._stockage_tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self._stockage_tree.header().setSectionResizeMode(2, QHeaderView.Stretch)
        self._stockage_tree.header().setSectionResizeMode(3, QHeaderView.Stretch)
        self._stockage_tree.header().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self._stockage_tree.setMinimumHeight(110)
        # Conteneur (1) et Accès (4) sont secondaires : Source et Dans le conteneur
        # restent lisibles.
        ColonnesSecondaires(self._stockage_tree, {4: 600, 1: 520})
        self._stockage_tree.currentItemChanged.connect(self._maj_actions_stockage)
        stockage_layout.addWidget(self._stockage_tree)
        stockage_actions_holder = QWidget()
        stockage_actions = FlowLayout(stockage_actions_holder, marge=0, espacement=8)
        self._analyser_stockage_btn = self._bouton(
            "Analyser", "secondary", self._analyser_stockage
        )
        self._copier_stockage_btn = self._bouton(
            "Copier le chemin", "subtle", self._copier_chemin_stockage
        )
        self._voir_stockage_btn = self._bouton(
            "Voir le contenu", "secondary", self._voir_contenu_stockage
        )
        self._voir_stockage_btn.setToolTip(
            "Naviguer dans un stockage ou le supprimer"
        )
        for bouton in (
            self._voir_stockage_btn,
            self._analyser_stockage_btn,
            self._copier_stockage_btn,
        ):
            bouton.setEnabled(False)
            stockage_actions.addWidget(bouton)
        stockage_layout.addWidget(stockage_actions_holder)
        self._stockage_details = texte_carte(
            "Sélectionne un stockage pour afficher ses outils.", secondaire=True
        )
        stockage_layout.addWidget(self._stockage_details)

        self._infos = carte()
        self._infos.layout().addLayout(self._ligne_titre("Informations"))
        self._infos_grille = QGridLayout()
        self._infos_grille.setHorizontalSpacing(16)
        self._infos_grille.setVerticalSpacing(8)
        self._infos_grille.setColumnStretch(1, 1)
        self._infos_valeurs: dict[str, QLabel] = {}
        for ligne, (cle, libelle) in enumerate((
            ("conteneur", "Conteneur"), ("image", "Image"), ("ports", "Ports"),
            ("etat", "En marche depuis"), ("cree", "Créé le"), ("reseau", "Réseau"),
        )):
            titre = texte_carte(libelle, secondaire=True)
            titre.setAlignment(Qt.AlignLeft | Qt.AlignTop)
            valeur = texte_carte("—")
            valeur.setTextInteractionFlags(Qt.TextSelectableByMouse)
            valeur.setWordWrap(True)
            self._infos_grille.addWidget(titre, ligne, 0)
            self._infos_grille.addWidget(valeur, ligne, 1)
            self._infos_valeurs[cle] = valeur
            self._infos_valeurs[cle + ":titre"] = titre
        self._infos.layout().addLayout(self._infos_grille)
        self._infos.layout().addStretch(1)
        droite_layout.addWidget(self._bas_holder)

        # Disposition selon la largeur réelle de la colonne de droite.
        droite.installEventFilter(self)
        self._droite = droite
        self._adapter_disposition(large=True)

        self._commandes = carte("Commandes personnalisées")
        commandes_corps = QWidget()
        self._commandes_layout = QVBoxLayout(commandes_corps)
        self._commandes_layout.setContentsMargins(0, 0, 0, 0)
        self._commandes_layout.setSpacing(8)
        self._commandes.layout().addWidget(commandes_corps)
        self._commandes_console = ConsoleInteractive(
            interactif=bool(getattr(self._ssh, "supporte_interactif", False))
        )
        self._commandes_console.setMinimumHeight(220)
        self._commandes_console.setMaximumHeight(320)
        self._commandes_console.hide()
        self._commandes.layout().addWidget(self._commandes_console)
        self._nextcloud_page = nextcloud_mod.get_page().factory(self._services)
        # La page Nextcloud est beaucoup plus haute que la carte de commandes.
        # Une pile Qt standard imposerait sa taille aux applications ordinaires,
        # alors même qu'elle y est cachée.
        self._outils_stack = DynamicStackedWidget()
        self._outils_stack.addWidget(self._commandes)
        self._outils_stack.addWidget(self._nextcloud_page)
        droite_layout.addWidget(self._build_carte_postgres())
        droite_layout.addWidget(self._outils_stack)
        droite_layout.addStretch(1)

        splitter.addWidget(scroll)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        layout.addWidget(splitter, 1)
        self._vider_fiche("Chargement des applications…")

    def _build_carte_postgres(self) -> QWidget:
        """Renvoi vers l'onglet Postgres pour une application qui en contient un.

        La gestion Postgres n'existe qu'à UN endroit, l'onglet Postgres de la
        page App' : une seconde page embarquée ici partageait avec lui le
        conteneur mémorisé, doublait les lectures et forçait sa cible à chaque
        rafraîchissement (décision du 28/09/2026). Cette carte ne fait que
        présélectionner le bon conteneur là-bas. Elle s'affiche EN PLUS des
        outils de l'application (commandes personnalisées ou Nextcloud) : une
        appli avec sa base (Paperless, Nextcloud…) a aussi ses propres gestes.
        """
        self._carte_postgres = carte("Base de données PostgreSQL")
        self._postgres_info = texte_carte("", secondaire=True)
        self._carte_postgres.layout().addWidget(self._postgres_info)
        self._postgres_btn = self._bouton(
            "Gérer dans l'onglet Postgres  →", "primary", self._ouvrir_onglet_postgres
        )
        self._carte_postgres.layout().addWidget(self._postgres_btn, 0, Qt.AlignLeft)
        self._conteneur_postgres_cible = ""
        self._carte_postgres.hide()
        return self._carte_postgres

    def _ouvrir_onglet_postgres(self):
        if self._conteneur_postgres_cible:
            self._services.open_page(
                "apps", onglet="postgres", conteneur=self._conteneur_postgres_cible
            )

    def _maj_carte_postgres(self, conteneur: str):
        self._conteneur_postgres_cible = conteneur
        if conteneur:
            self._postgres_info.setText(
                f"Cette application embarque une base PostgreSQL (conteneur "
                f"« {conteneur} »). Bases, comptes, droits et entretien se gèrent "
                "dans l'onglet Postgres : le bouton l'ouvre avec ce conteneur "
                "déjà sélectionné. Rien n'est lu sur le serveur tant que vous n'y "
                "cliquez pas sur « Se connecter »."
            )
        self._carte_postgres.setVisible(bool(conteneur))

    @staticmethod
    def _bouton(texte, style, callback):
        bouton = QPushButton(texte)
        apply_button_style_to_widget(bouton, style)
        bouton.clicked.connect(callback)
        return bouton

    @staticmethod
    def _ligne_titre(titre: str, pilule: QLabel | None = None) -> QHBoxLayout:
        """Titre de carte + pastille de comptage facultative (« 1 actif »)."""
        ligne = QHBoxLayout()
        ligne.setSpacing(8)
        intitule = texte_carte(titre)
        intitule.setWordWrap(False)
        intitule.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-weight:700; font-size:15px; border:none;"
        )
        ligne.addWidget(intitule)
        if pilule is not None:
            ligne.addWidget(pilule, 0, Qt.AlignVCenter)
        ligne.addStretch(1)
        return ligne

    # Seuils de la colonne de droite (px) : en dessous, on empile.
    _SEUIL_ACTIONS_A_DROITE = 880
    _SEUIL_TUILES_4 = 720
    _SEUIL_BAS_COTE_A_COTE = 1000

    def eventFilter(self, objet, evenement):
        if objet is getattr(self, "_droite", None) and evenement.type() == QEvent.Resize:
            self._adapter_disposition(largeur=evenement.size().width())
        return super().eventFilter(objet, evenement)

    def _adapter_disposition(self, large: bool | None = None, largeur: int | None = None):
        """Replace en-tête, tuiles et cartes du bas selon la largeur disponible
        (écran de 13 pouces : tout s'empile proprement, rien ne déborde)."""
        if largeur is None:
            largeur = 10_000 if large else 0
        actions_a_droite = largeur >= self._SEUIL_ACTIONS_A_DROITE
        colonnes_tuiles = 4 if largeur >= self._SEUIL_TUILES_4 else 2
        cote_a_cote = largeur >= self._SEUIL_BAS_COTE_A_COTE
        cle = (actions_a_droite, colonnes_tuiles, cote_a_cote)
        if cle == self._disposition_large:
            return
        self._disposition_large = cle
        # En-tête : actions à droite du titre, ou sur leur propre ligne dessous.
        self._entete_grille.removeWidget(self._actions)
        if actions_a_droite:
            self._entete_grille.addWidget(self._actions, 0, 2, Qt.AlignRight | Qt.AlignVCenter)
        else:
            self._entete_grille.addWidget(self._actions, 1, 0, 1, 3, Qt.AlignLeft)
        # Tuiles : 4 de front, ou 2 × 2.
        for tuile in self._tuiles:
            self._tuiles_grille.removeWidget(tuile)
        for index, tuile in enumerate(self._tuiles):
            self._tuiles_grille.addWidget(tuile, index // colonnes_tuiles, index % colonnes_tuiles)
        for colonne in range(4):
            self._tuiles_grille.setColumnStretch(colonne, 1 if colonne < colonnes_tuiles else 0)
        # Stockages | Informations, ou l'un sous l'autre.
        self._bas_grille.removeWidget(self._stockage)
        self._bas_grille.removeWidget(self._infos)
        if cote_a_cote:
            self._bas_grille.addWidget(self._stockage, 0, 0)
            self._bas_grille.addWidget(self._infos, 0, 1)
            self._bas_grille.setColumnStretch(0, 2)
            self._bas_grille.setColumnStretch(1, 1)
        else:
            self._bas_grille.addWidget(self._stockage, 0, 0)
            self._bas_grille.addWidget(self._infos, 1, 0)
            self._bas_grille.setColumnStretch(0, 1)
            self._bas_grille.setColumnStretch(1, 0)

    def showEvent(self, event):
        super().showEvent(event)
        self._regler_minuteur_stats()
        self._minuteur_stats.start()
        self.refresh()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._minuteur_stats.stop()

    def _regler_minuteur_stats(self):
        try:
            secondes = int(self._config.get("refresh_seconds"))
        except (KeyError, TypeError, ValueError):
            secondes = 10
        self._minuteur_stats.setInterval(max(5, secondes) * 1000)

    def _lire_stats_auto(self):
        """Tick du minuteur : relit seulement `docker stats` (pour les courbes)."""
        if not self.isVisible() or self._busy or self._lecture_stats_en_cours:
            return
        fenetre = self.window()
        if fenetre is not None and not fenetre.isActiveWindow():
            return
        if not self._ssh.is_connected() or not self._applications:
            return
        self._lecture_stats_en_cours = True
        generation = self._generation_stats
        self._ssh.run_async(
            CMD_DOCKER_STATS, lambda result, g=generation: self._on_stats_auto(result, g),
            auto=True,
        )

    def _on_stats_auto(self, result, generation):
        self._lecture_stats_en_cours = False
        if generation != self._generation_stats or result.exit_code != 0:
            return
        self._enregistrer_stats(parse_docker_stats(result.stdout))
        self._maj_mesures(self._application_selectionnee())

    def _enregistrer_stats(self, stats: dict):
        """Garde la mesure, calcule les débits réseau par conteneur et ajoute
        un point à l'historique de chaque application."""
        maintenant = time.monotonic()
        for nom, mesure in stats.items():
            precedente = self._mesures_precedentes.get(nom)
            if precedente is not None:
                t0, m0 = precedente
                duree = maintenant - t0
                total0 = m0.net_recu + m0.net_envoye
                total1 = mesure.net_recu + mesure.net_envoye
                if duree >= 1:
                    self._debits_reseau[nom] = max(0.0, (total1 - total0) / duree)
            self._mesures_precedentes[nom] = (maintenant, mesure)
        self._stats = stats
        for application in self._applications:
            self._historique.ajouter(
                application.identifiant,
                echantillon_application(
                    maintenant, stats, [c.name for c in application.conteneurs]
                ),
            )

    def set_params(self, application_id: str = "", **_ignore):
        """Sélectionne une application, notamment depuis l'ancien lien Nextcloud."""
        if not application_id:
            return
        self._selection_demandee = application_id
        if self._selectionner_application_demandee():
            self._selection_demandee = ""

    def refresh(self):
        if self._busy or not self._ssh.is_connected():
            if not self._ssh.is_connected():
                self._vider_fiche("Serveur non connecté")
            return
        self._busy = True
        self._generation += 1
        generation = self._generation
        self._lectures_restantes = 3
        self._rafraichir_btn.setEnabled(False)
        self._ssh.run_async(
            CMD_DOCKER_PS, lambda result, g=generation: self._on_docker_ps(result, g)
        )
        self._ssh.run_async(
            CMD_DOCKER_STATS, lambda result, g=generation: self._on_docker_stats(result, g)
        )
        self._ssh.run_async(
            CMD_DOCKER_MOUNTS, lambda result, g=generation: self._on_docker_mounts(result, g)
        )

    def _on_docker_ps(self, result, generation):
        if generation != self._generation:
            return
        if result.exit_code != 0:
            self._vider_fiche("Impossible de lire les applications Docker")
            self._fin_lecture(generation)
            return
        chemin = services_perso.services_json_path(self._config)
        declares = services_perso.charger(chemin)
        self._applications = regrouper_applications(parse_docker_ps(result.stdout), declares)
        self._remplir_liste()
        self._fin_lecture(generation)

    def _on_docker_stats(self, result, generation):
        if generation != self._generation:
            return
        if result.exit_code == 0:
            self._enregistrer_stats(parse_docker_stats(result.stdout))
        else:
            self._stats = {}
        self._afficher_selection(self._liste.currentRow())
        self._fin_lecture(generation)

    def _on_docker_mounts(self, result, generation):
        if generation != self._generation:
            return
        self._mounts = parse_docker_mounts(result.stdout) if result.exit_code == 0 else []
        self._afficher_stockage(self._application_selectionnee())
        self._verifier_stockages_supprimes(generation)
        self._fin_lecture(generation)

    def _verifier_stockages_supprimes(self, generation: int):
        """Oublie la mention locale dès que le stockage existe de nouveau."""
        for source, (type_stockage, chemin) in tuple(self._stockages_supprimes.items()):
            try:
                commande = commande_existence_stockage(chemin, type_stockage, source)
            except ValueError:
                continue
            a_lancer, entree = sudo_si_disponible(commande, self._ssh)
            if a_lancer is None:
                continue
            self._ssh.run_async(
                a_lancer,
                lambda resultat, s=source, g=generation: self._fin_verification_stockage(
                    resultat, s, g
                ),
                input_data=entree,
            )

    def _fin_verification_stockage(self, resultat, source: str, generation: int):
        if generation != self._generation or resultat.exit_code != 0:
            return
        self._stockages_supprimes.pop(source, None)
        self._afficher_stockage(self._application_selectionnee())

    def _fin_lecture(self, generation):
        if generation != self._generation:
            return
        self._lectures_restantes = max(0, self._lectures_restantes - 1)
        if self._lectures_restantes == 0:
            self._busy = False
            self._rafraichir_btn.setEnabled(not self._commande_en_cours)
            self._afficher_selection(self._liste.currentRow())
            if self._rafraichir_apres_lecture:
                self._rafraichir_apres_lecture = False
                QTimer.singleShot(0, self.refresh)

    def _remplir_liste(self):
        selection = self._application_selectionnee()
        ancien_id = self._selection_demandee or (selection.identifiant if selection else "")
        # Signaux coupés pendant la reconstruction : sans cela, `clear()` émet
        # « plus de sélection », la fiche se vide et bascule sur la carte des
        # commandes, puis revient sur Nextcloud/Postgres une ligne plus loin —
        # clignotement, saut du défilement et `occ status` relancé par le
        # `showEvent` de la page Nextcloud, à chaque rafraîchissement.
        self._liste.blockSignals(True)
        try:
            self._remplir_liste_sans_signal(ancien_id)
        finally:
            self._liste.blockSignals(False)
        if self._applications:
            self._afficher_selection(self._liste.currentRow())
        else:
            self._vider_fiche("Aucune application Docker détectée")

    def _remplir_liste_sans_signal(self, ancien_id: str):
        self._liste.clear()
        for application in self._applications:
            texte, niveau = etat_application(application)
            # Une seule ligne : avec le thème global, le précédent libellé sur
            # deux lignes montait chaque entrée à 46 px (presque trois hauteurs
            # de texte) alors que le nom et l'état tiennent côte à côte.
            # Pastille d'état en icône, nom seul : l'état détaillé est dans la
            # fiche et dans l'info-bulle, la liste reste lisible d'un coup d'œil.
            item = QListWidgetItem(application.nom)
            item.setToolTip(f"{application.nom}\nÉtat : {texte}")
            item.setData(Qt.UserRole, application.identifiant)
            couleur = COLORS["success"] if niveau == "ok" else COLORS[niveau]
            item.setIcon(QIcon(pastille_pixmap(couleur)))
            self._liste.addItem(item)
            if application.identifiant == ancien_id:
                self._liste.setCurrentItem(item)
                self._selection_demandee = ""
        if self._selection_demandee:
            if self._selectionner_application_demandee():
                self._selection_demandee = ""
        if self._liste.currentRow() < 0 and self._applications:
            self._liste.setCurrentRow(0)

    def _application_selectionnee(self):
        item = self._liste.currentItem()
        identifiant = item.data(Qt.UserRole) if item else None
        return next((a for a in self._applications if a.identifiant == identifiant), None)

    def _selectionner_application_demandee(self) -> bool:
        cible = self._selection_demandee
        for index, application in enumerate(self._applications):
            correspond = application.identifiant == cible
            if cible == "stack:nextcloud":
                correspond = correspond or est_nextcloud(
                    application, str(self._config.get("nextcloud_container") or "")
                )
            if correspond:
                self._liste.setCurrentRow(index)
                return True
        return False

    def _afficher_selection(self, _row):
        application = self._application_selectionnee()
        if application is None:
            self._vider_fiche("Sélectionne une application")
            return
        texte, niveau = etat_application(application)
        self._nom.setText(application.nom)
        ratio = self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0
        self._avatar.setPixmap(avatar_application(application.nom, 52, ratio))
        self._etat.setText(texte[:1].upper() + texte[1:])
        self._etat.setStyleSheet(style_etiquette(niveau))
        self._etat.show()
        declares = len(application.services_declares)
        nb = len(application.conteneurs)
        images = sorted({c.image for c in application.conteneurs if c.image})
        sous_titre = f"{nb} conteneur{'s' if nb > 1 else ''}"
        if images:
            sous_titre += " · " + (images[0] if len(images) == 1 else f"{len(images)} images")
        if declares:
            sous_titre += f" · {declares} service(s) personnalisé(s) associé(s)"
        self._details.setText(sous_titre)
        # Compte sur les conteneurs attendus : un collecteur arrêté exprès
        # ne fait pas afficher « 1 actif sur 2 » en orange.
        attendus = conteneurs_attendus(application)
        actifs_nb = sum(1 for c in attendus if c.running)
        nb_attendus = len(attendus)
        self._compte_conteneurs.setText(
            f"{actifs_nb} actif{'s' if actifs_nb > 1 else ''}"
            + (f" sur {nb_attendus}" if actifs_nb != nb_attendus else "")
        )
        self._compte_conteneurs.setStyleSheet(
            style_etiquette("ok" if actifs_nb == nb_attendus else ("warning" if actifs_nb else ""))
        )
        selection = self._conteneurs.currentItem()
        nom_selectionne = selection.data(0, Qt.UserRole) if selection is not None else ""
        self._conteneurs.blockSignals(True)
        self._conteneurs.clear()
        for conteneur in application.conteneurs:
            item = self._ligne_conteneur(conteneur)
            if conteneur.name == nom_selectionne:
                self._conteneurs.setCurrentItem(item)
        if self._conteneurs.currentItem() is None and self._conteneurs.topLevelItemCount():
            self._conteneurs.setCurrentItem(self._conteneurs.topLevelItem(0))
        self._conteneurs.blockSignals(False)
        hauteur_selon_lignes(self._conteneurs, lignes_max=6, lignes_min=1)
        self._afficher_informations()
        self._maj_mesures(application)
        actifs = [c for c in application.conteneurs if c.running]
        # Les trois lectures Docker sont seulement informatives : elles ne
        # doivent pas bloquer les gestes utilisateur. Les commandes
        # personnalisées restent exclusives car elles partagent cette fiche et
        # sa console ; les actions Docker, elles, ont leur propre file FIFO.
        disponible = not self._commande_en_cours
        self._start_btn.setEnabled(len(actifs) < len(application.conteneurs) and disponible)
        self._stop_btn.setEnabled(bool(actifs) and disponible)
        # Démarrer n'apparaît que s'il reste un conteneur arrêté ; Arrêter que
        # s'il y en a un en marche : deux boutons grisés en permanence = bruit.
        self._start_btn.setVisible(len(actifs) < len(application.conteneurs))
        self._stop_btn.setVisible(bool(actifs))
        self._plus_btn.setEnabled(disponible)
        self._restart_btn.setEnabled(bool(actifs) and disponible)
        self._logs_btn.setEnabled(
            bool(application.conteneurs)
            and self._services.page_exists("logs")
            and disponible
        )
        self._shell_btn.setEnabled(bool(actifs) and disponible)
        web = [c for c in application.conteneurs if c.running and extract_web_ports(c.ports)]
        tunnels = [c for c in application.conteneurs if self._tunnel_actif(c.name)]
        self._web_btn.setEnabled(bool(web) and disponible)
        self._lien_console_btn.setEnabled(bool(web) and disponible)
        self._stop_tunnel_btn.setEnabled(bool(tunnels) and disponible)
        self._afficher_stockage(application)
        cible_nextcloud = conteneur_nextcloud(
            application, str(self._config.get("nextcloud_container") or "")
        )
        self._maj_carte_postgres(conteneur_postgres(
            application, str(self._config.get("postgres_container") or "")
        ))
        if cible_nextcloud:
            self._nextcloud_page.set_container(cible_nextcloud)
            self._outils_stack.setCurrentWidget(self._nextcloud_page)
        else:
            self._outils_stack.setCurrentWidget(self._commandes)
            self._afficher_commandes(application)

    def _ligne_conteneur(self, conteneur) -> QTreeWidgetItem:
        """Une ligne du tableau des conteneurs + son bouton « ⋯ »."""
        if conteneur.running:
            statut = "En marche" if conteneur.health != "unhealthy" else "En marche (malade)"
            couleur = COLORS["success"] if conteneur.health != "unhealthy" else COLORS["danger"]
        else:
            statut = "Redémarre" if conteneur.state == "restarting" else "Arrêté"
            couleur = COLORS["warning"]
        stats = self._stats.get(conteneur.name)
        debit = self._debits_reseau.get(conteneur.name)
        item = QTreeWidgetItem(
            self._conteneurs,
            [
                conteneur.name,
                statut,
                depuis_docker_fr(conteneur.status_text),
                pourcentage_lisible(stats.cpu_pct) if stats else "—",
                octets_lisibles(stats.mem_octets) if stats and stats.mem_octets else "—",
                debit_lisible(debit) if stats and debit is not None else "—",
                "",
            ],
        )
        item.setIcon(1, QIcon(pastille_pixmap(couleur)))
        item.setData(0, Qt.UserRole, conteneur.name)
        item.setToolTip(0, f"{conteneur.name}\n{conteneur.image}")
        bouton = QToolButton()
        bouton.setText("⋯")
        bouton.setToolTip("Actions sur ce conteneur")
        bouton.setPopupMode(QToolButton.InstantPopup)
        bouton.setAutoRaise(True)
        bouton.setFixedSize(32, 24)
        bouton.setStyleSheet(
            f"QToolButton {{ border:1px solid {COLORS['border']}; border-radius:6px; "
            f"padding:0px; font-size:15px; font-weight:700; "
            f"color:{COLORS['text_primary']}; background:transparent; }}"
            f"QToolButton:hover {{ background:{COLORS['bg_hover']}; }}"
            "QToolButton::menu-indicator { image:none; width:0px; }"
        )
        menu = QMenu(bouton)
        disponible = not self._commande_en_cours
        nom = conteneur.name
        action = menu.addAction("Voir les journaux", lambda n=nom: self._services.open_page("logs", container=n))
        action.setEnabled(self._services.page_exists("logs"))
        action = menu.addAction("Terminal dans ce conteneur", lambda c=conteneur: self._terminal_conteneur(c))
        action.setEnabled(conteneur.running and disponible)
        menu.addSeparator()
        action = menu.addAction("Redémarrer ce conteneur", lambda n=nom: self._agir_conteneur("restart", n))
        action.setEnabled(conteneur.running and disponible)
        if conteneur.running:
            action = menu.addAction("Arrêter ce conteneur", lambda n=nom: self._agir_conteneur("stop", n))
        else:
            action = menu.addAction("Démarrer ce conteneur", lambda n=nom: self._agir_conteneur("start", n))
        action.setEnabled(disponible)
        menu.addSeparator()
        menu.addAction("Copier le nom", lambda n=nom: QApplication.clipboard().setText(n))
        bouton.setMenu(menu)
        # Conteneur intermédiaire : centre le bouton verticalement dans la ligne.
        porteur = QWidget()
        porteur_layout = QHBoxLayout(porteur)
        porteur_layout.setContentsMargins(4, 0, 8, 0)
        porteur_layout.addWidget(bouton, 0, Qt.AlignVCenter)
        self._conteneurs.setItemWidget(item, 6, porteur)
        return item

    def _agir_conteneur(self, action: str, nom: str):
        """Démarrer / arrêter / redémarrer UN conteneur (même file d'attente
        et même confirmation que les actions sur toute l'application)."""
        if self._commande_en_cours:
            return
        commande = commande_action(action, [nom])
        libelle = _ACTIONS[action]
        if not confirm_action(
            self,
            f"{libelle} le conteneur",
            f"{libelle} le conteneur « {nom} » ?",
            commande,
            danger=action != "start",
        ):
            return
        self._actions_docker.append((commande, libelle, nom))
        self._lancer_action_docker_suivante()

    def _terminal_conteneur(self, conteneur):
        try:
            ouvrir_terminal_session(
                self._ssh, self._config, commande_shell_conteneur(conteneur.name)
            )
        except TerminalIndisponible as exc:
            show_error(self, "Terminal", str(exc))
            return
        evenement = getattr(self._services, "evenement", None)
        if evenement is not None:
            evenement("applications", f"Terminal ouvert dans {conteneur.name}", "info", "")

    def _conteneur_selectionne(self):
        application = self._application_selectionnee()
        item = self._conteneurs.currentItem() if hasattr(self, "_conteneurs") else None
        if application is None or item is None:
            return None
        nom = item.data(0, Qt.UserRole)
        return next((c for c in application.conteneurs if c.name == nom), None)

    def _afficher_informations(self, *_args):
        """Panneau Informations : détails du conteneur choisi dans le tableau."""
        if not hasattr(self, "_infos_valeurs"):
            return
        conteneur = self._conteneur_selectionne()
        application = self._application_selectionnee()
        plusieurs = application is not None and len(application.conteneurs) > 1
        self._infos_valeurs["conteneur"].setVisible(plusieurs)
        self._infos_valeurs["conteneur:titre"].setVisible(plusieurs)
        if conteneur is None:
            for cle in ("conteneur", "image", "ports", "etat", "cree", "reseau"):
                self._infos_valeurs[cle].setText("—")
            return
        self._infos_valeurs["conteneur"].setText(conteneur.name)
        self._infos_valeurs["image"].setText(conteneur.image or "—")
        self._infos_valeurs["ports"].setText(
            "\n".join(ports_lisibles(conteneur.ports)) or "Aucun port publié"
        )
        depuis = depuis_docker_fr(conteneur.status_text)
        self._infos_valeurs["etat:titre"].setText(
            "En marche depuis" if conteneur.running else "État"
        )
        self._infos_valeurs["etat"].setText(
            depuis if conteneur.running else (depuis[:1].upper() + depuis[1:])
        )
        self._infos_valeurs["cree"].setText(date_docker_fr(conteneur.created_at))
        reseaux = [r.strip() for r in conteneur.networks.split(",") if r.strip()]
        self._infos_valeurs["reseau:titre"].setText("Réseaux" if len(reseaux) > 1 else "Réseau")
        self._infos_valeurs["reseau"].setText(", ".join(reseaux) or "—")

    def _maj_mesures(self, application):
        """Tuiles de tendance : valeur du moment + courbe des dernières minutes."""
        if application is None or not hasattr(self, "_tuiles"):
            return
        series = self._historique.series(application.identifiant)
        noms = [c.name for c in application.conteneurs]
        connus = [self._stats[n] for n in noms if n in self._stats]
        minutes = max(1, round(NB_POINTS_MAX * self._minuteur_stats.interval() / 60000))
        bulle = f"Tendance des {minutes} dernières minutes (page affichée)"
        if not connus:
            for tuile in self._tuiles:
                tuile.definir("—", (), "Aucune mesure : application arrêtée")
            return
        self._tuile_cpu.definir(
            pourcentage_lisible(sum(s.cpu_pct for s in connus)), series.cpu, bulle
        )
        self._tuile_memoire.definir(
            octets_lisibles(sum(s.mem_octets for s in connus)), series.memoire, bulle
        )
        self._tuile_disque.definir(
            debit_lisible(series.disque[-1] if series.disque else None), series.disque,
            bulle + "\nLecture + écriture sur disque",
        )
        self._tuile_reseau.definir(
            debit_lisible(series.reseau[-1] if series.reseau else None), series.reseau,
            bulle + "\nRéception + envoi",
        )

    def _vider_fiche(self, message):
        self._nom.setText(message)
        self._etat.clear()
        self._etat.hide()
        self._details.clear()
        self._avatar.clear()
        self._conteneurs.clear()
        if hasattr(self, "_compte_conteneurs"):
            self._compte_conteneurs.setText("—")
            self._compte_stockages.setText("—")
            for tuile in self._tuiles:
                tuile.definir("—")
            self._afficher_informations()
        boutons = (
            getattr(self, "_start_btn", None),
            getattr(self, "_stop_btn", None),
            getattr(self, "_restart_btn", None),
            getattr(self, "_logs_btn", None),
            getattr(self, "_shell_btn", None),
            getattr(self, "_web_btn", None),
            getattr(self, "_stop_tunnel_btn", None),
            getattr(self, "_lien_console_btn", None),
        )
        for bouton in boutons:
            if bouton is not None:
                bouton.setEnabled(False)
        if hasattr(self, "_stockage_tree"):
            self._stockage_tree.clear()
        if hasattr(self, "_commandes_layout"):
            self._reconstruire_commandes([])
            self._commandes_signature = None
            self._outils_stack.setCurrentWidget(self._commandes)
        if hasattr(self, "_carte_postgres"):
            self._maj_carte_postgres("")

    def _agir(self, action: str):
        application = self._application_selectionnee()
        if application is None or self._commande_en_cours:
            return
        noms = [c.name for c in application.conteneurs]
        commande = commande_action(action, noms)
        libelle = _ACTIONS[action]
        if not confirm_action(
            self,
            f"{libelle} l'application",
            f"{libelle} « {application.nom} » et ses {len(noms)} conteneur(s) ?",
            commande,
            danger=action != "start",
        ):
            return
        self._actions_docker.append((commande, libelle, application.nom))
        self._lancer_action_docker_suivante()

    def _lancer_action_docker_suivante(self):
        """Exécute les actions Docker confirmées dans l'ordre des clics."""
        if self._action_docker_en_cours or not self._actions_docker:
            return
        commande, libelle, application_nom = self._actions_docker.popleft()
        self._action_docker_en_cours = True

        def termine(result):
            self._action_docker_en_cours = False
            if result.exit_code != 0:
                show_error(
                    self,
                    f"Échec : {libelle.lower()} {application_nom}",
                    result.stderr.strip() or f"Code de retour {result.exit_code}.",
                )
            if self._actions_docker:
                self._lancer_action_docker_suivante()
            elif self._busy:
                self._rafraichir_apres_lecture = True
            else:
                self.refresh()

        self._ssh.run_async(commande, termine)

    def _ouvrir_logs(self):
        application = self._application_selectionnee()
        if application is None:
            return
        stack = application.conteneurs[0].stack if application.conteneurs else ""
        if stack:
            self._services.open_page("logs", stack=stack)
            return
        noms = [c.name for c in application.conteneurs]
        cible = noms[0]
        if len(noms) > 1:
            cible, ok = QInputDialog.getItem(
                self, "Journaux", "Conteneur à suivre :", noms, 0, False
            )
            if not ok:
                return
        self._services.open_page("logs", container=cible)

    def _ouvrir_terminal(self):
        """Vrai terminal dans un conteneur en marche (`docker exec -it`)."""
        application = self._application_selectionnee()
        if application is None:
            return
        actifs = [c for c in application.conteneurs if c.running]
        conteneur = self._choisir_conteneur("Terminal dans le conteneur", actifs)
        if conteneur is None:
            return
        try:
            ouvrir_terminal_session(
                self._ssh, self._config, commande_shell_conteneur(conteneur.name)
            )
        except TerminalIndisponible as exc:
            show_error(self, "Terminal", str(exc))
            return
        evenement = getattr(self._services, "evenement", None)
        if evenement is not None:
            evenement("applications", f"Terminal ouvert dans {conteneur.name}", "info", "")

    def _tunnel_actif(self, conteneur: str) -> bool:
        verifier = getattr(self._ssh, "is_tunnel_active", None)
        return bool(callable(verifier) and verifier(conteneur))

    def _choisir_conteneur(self, titre: str, candidats: list[ContainerInfo]):
        if not candidats:
            return None
        if len(candidats) == 1:
            return candidats[0]
        noms = [c.name for c in candidats]
        nom, ok = QInputDialog.getItem(self, titre, "Conteneur :", noms, 0, False)
        if not ok:
            return None
        return next((c for c in candidats if c.name == nom), None)

    def _choisir_cible_web(self):
        """Conteneur et port hôte choisis, ou None si annulé.

        Partagé par l'ouverture habituelle et par le lien dans une console.
        """
        application = self._application_selectionnee()
        if application is None:
            return None
        candidats = [
            c for c in application.conteneurs if c.running and extract_web_ports(c.ports)
        ]
        conteneur = self._choisir_conteneur("Ouvrir l'application", candidats)
        if conteneur is None:
            return None
        ports = extract_web_ports(conteneur.ports)
        port = ports[0][0]
        if len(ports) > 1:
            choix = [f"{hôte} → {interne}" for hôte, interne in ports]
            valeur, ok = QInputDialog.getItem(
                self, "Ouvrir l'application", "Port hôte → conteneur :", choix, 0, False
            )
            if not ok:
                return None
            port = ports[choix.index(valeur)][0]
        return conteneur, port

    def _ouvrir_lien_console(self):
        """Lien qui reste ouvert app fermée (console à part, voir ui/lien_web_console)."""
        choix = self._choisir_cible_web()
        if choix is None:
            return
        conteneur, port = choix
        ouvrir_lien_console(self, self._ssh, self._config, self._services,
                            conteneur.name, port)

    def _ouvrir_web(self):
        choix = self._choisir_cible_web()
        if choix is None:
            return
        conteneur, port = choix
        demarrer = getattr(self._ssh, "start_tunnel", None)
        port_local = demarrer(conteneur.name, port) if callable(demarrer) else None
        if port_local is None:
            show_error(
                self,
                "Échec du tunnel",
                f"Impossible d'établir la redirection vers {conteneur.name}:{port}.",
            )
            return
        webbrowser.open(f"http://localhost:{port_local}")
        self._afficher_selection(self._liste.currentRow())

    def _arreter_redirections(self):
        application = self._application_selectionnee()
        arreter = getattr(self._ssh, "stop_tunnel", None)
        if application is None or not callable(arreter):
            return
        for conteneur in application.conteneurs:
            if self._tunnel_actif(conteneur.name):
                arreter(conteneur.name)
        self._afficher_selection(self._liste.currentRow())

    def _afficher_stockage(self, application):
        if not hasattr(self, "_stockage_tree"):
            return
        selection = self._chemin_stockage_selectionne()
        self._stockage_tree.clear()
        if application is None:
            self._maj_actions_stockage()
            return
        noms = {c.name for c in application.conteneurs}
        montages = [m for m in self._mounts if m.container in noms]
        for montage in montages:
            supprime = montage.source in self._stockages_supprimes
            item = QTreeWidgetItem(
                [
                    (
                        "Volume Docker" if montage.type == "volume" else "Dossier hôte"
                    ) + (" (supprimé)" if supprime else ""),
                    montage.container,
                    montage.source or "—",
                    montage.destination or "—",
                    (
                        "Absent — en attente de recréation"
                        if supprime
                        else ("Lecture seule" if montage.read_only else "Lecture/écriture")
                    ),
                ],
            )
            item.setData(0, Qt.UserRole, montage.source or "")
            item.setData(0, Qt.UserRole + 1, montage.type)
            item.setData(0, Qt.UserRole + 2, supprime)
            self._stockage_tree.addTopLevelItem(item)
            # Accès en pastille (texte gardé en info-bulle et pour la largeur).
            acces = item.text(4)
            niveau_acces = "warning" if supprime else ("" if montage.read_only else "info")
            porteur = QWidget()
            porteur_layout = QHBoxLayout(porteur)
            porteur_layout.setContentsMargins(4, 0, 8, 0)
            porteur_layout.addWidget(etiquette(acces, niveau_acces), 0, Qt.AlignVCenter)
            item.setToolTip(4, acces)
            item.setText(4, "")
            self._stockage_tree.setItemWidget(item, 4, porteur)
            if montage.source == selection:
                self._stockage_tree.setCurrentItem(item)
        hauteur_selon_lignes(self._stockage_tree, lignes_max=8, lignes_min=3)
        absents = sum(m.source in self._stockages_supprimes for m in montages)
        self._compte_stockages.setText(str(len(montages)))
        if montages:
            # Le nombre est déjà dans la pastille du titre : la phrase ne sert
            # plus qu'à signaler des stockages supprimés.
            texte = f"{absents} supprimé(s), pas encore recréé(s)." if absents else ""
            self._stockage_info.setText(texte)
        else:
            self._stockage_info.setText(
                "Aucun volume ou dossier persistant détecté pour cette application."
            )
        self._stockage_info.setVisible(bool(self._stockage_info.text()))
        if self._stockage_tree.currentItem() is None and montages:
            self._stockage_tree.setCurrentItem(self._stockage_tree.topLevelItem(0))
        self._maj_actions_stockage()

    def _chemin_stockage_selectionne(self) -> str:
        item = self._stockage_tree.currentItem() if hasattr(self, "_stockage_tree") else None
        return str(item.data(0, Qt.UserRole) or "") if item is not None else ""

    def _maj_actions_stockage(self, *_args):
        if not hasattr(self, "_analyser_stockage_btn"):
            return
        chemin = self._chemin_stockage_selectionne()
        item = self._stockage_tree.currentItem()
        type_stockage = str(item.data(0, Qt.UserRole + 1) or "") if item else ""
        supprime = bool(item.data(0, Qt.UserRole + 2)) if item else False
        utilisable = bool(chemin) and (
            posixpath.isabs(chemin) or type_stockage == "volume"
        ) and not supprime
        self._analyser_stockage_btn.setEnabled(utilisable)
        self._copier_stockage_btn.setEnabled(bool(chemin))
        self._voir_stockage_btn.setEnabled(utilisable)
        if not chemin:
            self._stockage_details.setText(
                "Sélectionne un stockage pour afficher ses outils."
            )
        elif supprime:
            self._stockage_details.setText(
                "Ce stockage a été supprimé, mais son montage reste déclaré. "
                "La mention disparaîtra après sa recréation et un rafraîchissement."
            )
        elif not utilisable:
            self._stockage_details.setText(
                "La source détectée n'est pas un chemin absolu : analyse indisponible."
            )

    def _copier_chemin_stockage(self):
        self._avec_chemin_stockage(self._copier_chemin_resolu)

    def _copier_chemin_resolu(self, chemin: str):
        QApplication.clipboard().setText(chemin)
        self._stockage_details.setText(f"Chemin copié : {chemin}")

    def _analyser_stockage(self):
        self._avec_chemin_stockage(self._lancer_analyse_stockage)

    def _lancer_analyse_stockage(self, chemin: str):
        selection = self._chemin_stockage_selectionne()
        try:
            commande = commande_analyse_stockage(chemin)
        except ValueError as exc:
            self._stockage_details.setText(str(exc))
            return
        a_lancer, entree = preparer_sudo(self, commande, self._ssh)
        if a_lancer is None:
            return
        self._analyse_stockage_generation += 1
        generation = self._analyse_stockage_generation
        self._analyser_stockage_btn.setEnabled(False)
        self._stockage_details.setText("Analyse en cours…")
        self._ssh.run_async(
            a_lancer,
            lambda resultat, s=selection, g=generation: self._fin_analyse_stockage(
                resultat, s, g
            ),
            input_data=entree,
        )

    def _fin_analyse_stockage(self, resultat, selection: str, generation: int):
        if generation != self._analyse_stockage_generation:
            return
        self._maj_actions_stockage()
        if selection != self._chemin_stockage_selectionne():
            return
        analyse = parse_analyse_stockage(resultat.stdout) if resultat.exit_code == 0 else None
        if analyse is None:
            detail = resultat.stderr.strip() or f"Analyse impossible (code {resultat.exit_code})."
            self._stockage_details.setText(detail)
            return
        utilise, capacite, libre, occupation = analyse
        self._stockage_details.setText(
            f"Données : {utilise} · Disque : {capacite} · Libre : {libre} · "
            f"Occupation : {occupation}"
        )

    def _voir_contenu_stockage(self):
        self._avec_chemin_stockage(self._ouvrir_explorateur_stockage)

    def _ouvrir_explorateur_stockage(self, chemin: str):
        if not posixpath.isabs(chemin):
            return
        item = self._stockage_tree.currentItem()
        type_stockage = str(item.data(0, Qt.UserRole + 1) or "") if item else ""
        source = self._chemin_stockage_selectionne()
        self._explorateur_stockage = ExplorateurStockage(
            self._ssh,
            chemin,
            self,
            type_stockage=type_stockage,
            source=source,
            on_deleted=self._apres_suppression_stockage,
            services=self._services,
        )
        self._explorateur_stockage.show()

    def _apres_suppression_stockage(
        self, source: str, type_stockage: str, chemin: str
    ):
        self._stockages_supprimes[source] = (type_stockage, chemin)
        self._afficher_stockage(self._application_selectionnee())

    def _avec_chemin_stockage(self, callback):
        """Livre un chemin hôte absolu, en résolvant les volumes nommés."""
        item = self._stockage_tree.currentItem()
        source = self._chemin_stockage_selectionne()
        if item is None or not source:
            return
        if posixpath.isabs(source):
            callback(posixpath.normpath(source))
            return
        if item.data(0, Qt.UserRole + 1) != "volume":
            self._stockage_details.setText("Le chemin de ce stockage est invalide.")
            return
        self._stockage_details.setText("Résolution du chemin du volume…")
        commande = commande_point_montage_volume(source)

        def termine(resultat, attendu=source):
            if attendu != self._chemin_stockage_selectionne():
                return
            chemin = (resultat.stdout or "").strip().splitlines()
            chemin = chemin[-1].strip() if chemin else ""
            if resultat.exit_code != 0 or not posixpath.isabs(chemin):
                self._stockage_details.setText(
                    resultat.stderr.strip() or "Impossible de trouver le chemin du volume."
                )
                return
            callback(posixpath.normpath(chemin))

        self._ssh.run_async(commande, termine)

    def _vider_commandes(self):
        while self._commandes_layout.count():
            item = self._commandes_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            elif item.layout() is not None:
                layout = item.layout()
                while layout.count():
                    enfant = layout.takeAt(0).widget()
                    if enfant is not None:
                        enfant.deleteLater()

    def _reconstruire_commandes(self, services_declares):
        self._vider_commandes()
        self._boutons_commandes = []
        utilisables = [s for s in services_declares or [] if s.boutons or s.routines]
        if not utilisables:
            self._commandes_console.hide()
            info = texte_carte(
                "Aucune commande n'est configurée pour les conteneurs de cette application.",
                secondaire=True,
            )
            self._commandes_layout.addWidget(info)
            ouvrir = self._bouton(
                "Configurer dans Mes services…",
                "secondary",
                lambda: self._services.open_page("apps", onglet="services"),
            )
            self._commandes_layout.addWidget(ouvrir, 0, Qt.AlignLeft)
            return
        for service in utilisables:
            titre = texte_carte(f"{service.nom} · {service.conteneur}")
            titre.setStyleSheet(
                f"color:{COLORS['text_primary']}; font-weight:600; border:none;"
            )
            self._commandes_layout.addWidget(titre)
            ligne_holder = QWidget()
            ligne = FlowLayout(ligne_holder, marge=0, espacement=8)
            for commande in service.boutons:
                bouton = self._bouton(
                    commande.libelle or "Commande",
                    "danger" if commande.danger else "primary",
                    lambda _=False, s=service, c=commande: self._executer_bouton(s, c),
                )
                bouton.setToolTip("Exécuter cette commande et afficher son résultat ici")
                bouton.setEnabled(not self._commande_en_cours)
                self._boutons_commandes.append(bouton)
                ligne.addWidget(bouton)
            for routine in service.routines:
                bouton = self._bouton(
                    f"↻ {routine.libelle or 'Routine'}",
                    "secondary",
                    lambda _=False, s=service, r=routine: self._executer_routine(s, r),
                )
                bouton.setToolTip("Lancer cette routine et afficher sa progression ici")
                bouton.setEnabled(not self._commande_en_cours)
                self._boutons_commandes.append(bouton)
                ligne.addWidget(bouton)
            self._commandes_layout.addWidget(ligne_holder)
        configurer = self._bouton(
            "Modifier les commandes…",
            "secondary",
            lambda: self._ouvrir_service(utilisables[0]),
        )
        configurer.setEnabled(not self._commande_en_cours)
        self._boutons_commandes.append(configurer)
        self._commandes_layout.addWidget(configurer, 0, Qt.AlignLeft)
        self._commandes_console.show()

    def _afficher_commandes(self, application):
        identifiant = application.identifiant if application else ""
        if identifiant != self._commandes_application_id and not self._commande_en_cours:
            self._commandes_application_id = identifiant
            self._commandes_console.clear()
            if application and any(
                s.boutons or s.routines for s in application.services_declares
            ):
                self._commandes_console.append_line(
                    "Le résultat de la prochaine commande apparaîtra ici."
                )
        # `_afficher_selection` est rappelée à chaque lecture Docker (liste,
        # stats, montages) : reconstruire les boutons à chaque fois les ferait
        # clignoter sous la souris. Les ServiceDef sont des dataclasses : leur
        # égalité compare bien le contenu relu de services.json.
        services = tuple(application.services_declares) if application else ()
        signature = (identifiant, services)
        if signature == self._commandes_signature:
            return
        self._commandes_signature = signature
        self._reconstruire_commandes(services)

    def _contexte_commande(self, service):
        # Même contexte que la page « Mes services » (`ServicesPage._contexte`) :
        # un bouton doit écrire au même endroit d'où qu'on le lance, y compris
        # quand les sauvegardes vont sur le disque externe.
        return {
            "conteneur": service.conteneur,
            "backup_dir": destination_sauvegarde(self._config).dir,
            "date": datetime.now().strftime("%Y%m%d-%H%M%S"),
        }

    def _rendre_commande(self, modele: str, service):
        try:
            return services_perso.render_command(modele, self._contexte_commande(service))
        except ValueError as exc:
            show_error(self, "Commande invalide", str(exc))
            return None

    def _executer_bouton(self, service, definition):
        if self._commande_en_cours or not self._ssh.is_connected():
            return
        commande = self._rendre_commande(definition.commande, service)
        if commande is None or not confirm_action(
            self,
            definition.libelle or "Commande",
            f"Exécuter « {definition.libelle} » sur « {service.nom} » ?",
            commande,
            danger=definition.danger,
        ):
            return
        # Même traitement de `sudo` que dans « Mes services » : mot de passe de
        # la session (ou demandé ici, AVANT de lancer quoi que ce soit), passé
        # par l'entrée standard — jamais une invite dans la console.
        if not amorcer_sudo(self, [commande], self._ssh):
            return
        self._demarrer_sequence(definition.libelle or "Commande", [(commande, False)])

    def _executer_routine(self, service, routine):
        if self._commande_en_cours or not self._ssh.is_connected():
            return
        etapes = []
        for modele in routine.etapes:
            if modele.strip():
                commande = self._rendre_commande(modele, service)
                if commande is None:
                    return
                etapes.append((commande, False))
        if routine.etape_finale.strip():
            commande = self._rendre_commande(routine.etape_finale, service)
            if commande is None:
                return
            etapes.append((commande, True))
        if not etapes:
            show_error(self, "Routine vide", "Cette routine n'a aucune étape.")
            return
        if not confirm_action(
            self,
            routine.libelle or "Routine",
            f"Lancer la routine « {routine.libelle} » sur « {service.nom} » ?",
            "\n".join(commande for commande, _finale in etapes),
        ):
            return
        # Mot de passe sudo demandé UNE fois, avant la première étape.
        if not amorcer_sudo(self, [commande for commande, _finale in etapes], self._ssh):
            return
        self._demarrer_sequence(routine.libelle or "Routine", etapes)

    def _demarrer_sequence(self, titre: str, etapes: list[tuple[str, bool]]):
        self._commandes_console.clear()
        self._commandes_console.show()
        self._commandes_console.append_line(f"== {titre} ==")
        self._sequence_commandes = etapes
        self._sequence_index = 0
        self._sequence_echec = False
        self._set_commande_busy(True)
        self._lancer_etape_suivante()

    def _lancer_etape_suivante(self):
        while self._sequence_index < len(self._sequence_commandes):
            commande, finale = self._sequence_commandes[self._sequence_index]
            if self._sequence_echec and not finale:
                self._commandes_console.append_line(f"— ignorée : {commande}")
                self._sequence_index += 1
                continue
            break
        if self._sequence_index >= len(self._sequence_commandes):
            bilan = "Échec" if self._sequence_echec else "Terminé avec succès"
            self._commandes_console.append_line(f"== {bilan} ==")
            self._set_commande_busy(False)
            return

        commande, _finale = self._sequence_commandes[self._sequence_index]
        self._commandes_console.append_line("")
        self._commandes_console.append_line(f"$ {commande}")
        # Le mot de passe a été amorcé avant la séquence : ceci ne demande
        # rien, sauf s'il a été oublié entre-temps (refus, déconnexion).
        a_lancer, entree = preparer_sudo(self, commande, self._ssh)
        if a_lancer is None:
            self._commandes_console.append_line("— mot de passe sudo non fourni —")
            self._terminer_etape(1)
            return
        if bool(getattr(self._ssh, "supporte_interactif", False)):
            # `input_data` et `interactif` s'excluent (CLAUDE.md, trois modes de
            # `stream`) : une commande sudo part SANS pty, le mot de passe sur
            # l'entrée standard, et la console ne propose alors aucune saisie.
            if entree is not None:
                handle = self._ssh.stream(a_lancer, input_data=entree)
            else:
                handle = self._ssh.stream(a_lancer, interactif=True)
            self._handle_commande = handle
            handle.finished.connect(
                lambda code, h=handle: self._fin_etape_flux(int(code), h)
            )
            self._commandes_console.attacher(handle, saisie=entree is None)
            return

        # Repli pour un ancien transport : le résultat reste visible, mais la
        # saisie interactive n'est logiquement pas proposée.
        self._commandes_console.set_running(True)
        self._ssh.run_async(a_lancer, self._fin_etape_non_interactive, input_data=entree)

    def _fin_etape_flux(self, code: int, handle):
        if handle is not self._handle_commande:
            return
        self._handle_commande = None
        self._commandes_console.detacher(handle)
        self._terminer_etape(code)

    def _fin_etape_non_interactive(self, resultat):
        for ligne in (resultat.stdout or "").splitlines():
            self._commandes_console.append_line(ligne)
        for ligne in (resultat.stderr or "").splitlines():
            self._commandes_console.append_line(ligne)
        self._commandes_console.set_running(False)
        self._terminer_etape(int(resultat.exit_code))

    def _terminer_etape(self, code: int):
        _commande, _finale = self._sequence_commandes[self._sequence_index]
        self._commandes_console.append_line("✔ code 0" if code == 0 else f"✖ code {code}")
        if code != 0:
            self._sequence_echec = True
        self._sequence_index += 1
        self._lancer_etape_suivante()

    def geste_en_cours(self) -> str:
        """Libellé du geste qu'une fermeture couperait (contre-relecture du lot 4, N2)."""
        return "une commande d'application (page Applications)" if self._commande_en_cours else ""

    def _set_commande_busy(self, busy: bool):
        self._commande_en_cours = busy
        self._liste.setEnabled(not busy)
        self._rafraichir_btn.setEnabled(not busy and not self._busy)
        for bouton in self._boutons_commandes:
            bouton.setEnabled(not busy)
        if busy:
            for bouton in (
                self._start_btn,
                self._stop_btn,
                self._restart_btn,
                self._logs_btn,
                self._shell_btn,
                self._web_btn,
                self._stop_tunnel_btn,
                self._lien_console_btn,
            ):
                bouton.setEnabled(False)
        else:
            self._afficher_selection(self._liste.currentRow())

    def _ouvrir_service(self, service):
        self._services.open_page(
            "apps", onglet="services", service_id=service.id, conteneur=service.conteneur
        )

    def _on_ssh_state(self, state: str):
        if state == "connecté":
            if self.isVisible():
                self.refresh()
            return
        self._generation += 1
        # Autre serveur ou coupure : courbes et débits de l'ancien n'ont plus de sens.
        self._generation_stats += 1
        self._lecture_stats_en_cours = False
        self._historique.oublier_tout()
        self._mesures_precedentes.clear()
        self._debits_reseau.clear()
        handle = self._handle_commande
        self._handle_commande = None
        if handle is not None:
            handle.stop()
            self._commandes_console.detacher(handle)
        if self._commande_en_cours:
            self._commandes_console.append_line("— connexion au serveur interrompue —")
        self._commande_en_cours = False
        self._busy = False
        self._action_docker_en_cours = False
        self._actions_docker.clear()
        self._rafraichir_apres_lecture = False
        self._rafraichir_btn.setEnabled(True)
        self._applications = []
        self._liste.clear()
        self._vider_fiche("Serveur non connecté")


def get_page():
    from ui.main_window import PageDef

    return PageDef("applications_v1", "Applications", 0, ApplicationsV1Page)
