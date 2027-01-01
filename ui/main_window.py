"""ui/main_window.py — fenêtre principale, navigation et registre des pages.

Contient tout le socle d'interface :
  * barre latérale + QStackedWidget (une entrée par page),
  * barre de statut avec l'état SSH (pastille + hôte),
  * dock « Journal » togglable, coloré selon le genre d'entrée,
  * page Accueil (connexion + chips de statut + derniers événements),
  * historique persistant des faits marquants (brique 24) : point d'entrée
    unique `AppServices.evenement`, bloc de l'Accueil et dialogue complet,
  * dialogue Réglages (config + « Tester la connexion »),
  * registre des pages : `PageDef` / `AppServices` / `MODULE_IDS`, chargé par
    importlib — un module métier absent est ignoré sans erreur.
"""
from __future__ import annotations

import html
import importlib
import os
import platform
import re
import shlex
import shutil
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from PySide6 import __version__ as PYSIDE_VERSION
from PySide6.QtCore import (
    QEvent, QPointF, QRectF, QSettings, QSize, QStringListModel, QTimer, Qt, Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QRegion,
    QShortcut,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QDockWidget,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenuBar,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

import common_styles
from common_styles import (
    COLORS,
    apply_button_style_to_widget,
    apply_title_style_to_label,
)
from custom_widgets import SafeComboBox, SafeTabBar
from core import evenements as evts_mod
from core import oubli_serveur
from core.evenements import Evenement
from core.fichiers_proteges import (
    dossier_donnees,
    protection_disponible,
    renommages_illisibles,
)
from core.backup_storage import destination_sauvegarde
from core.cles_ssh import cle_privee_chiffree, phrase_cle_correcte
from core.journal import journal
from core.redemarrage import DESTINATION_REDEMARRAGE
from core.ssh import DELAIS_RECONNEXION_AUTO, reconnexion_auto_permise
from ui.helpers import (
    NIVEAU_COLORS,
    adapter_dialogue_ecran,
    bloquer_semis_sudo,
    confirm_action,
    COMMANDE_EMPREINTES_HOTE,
    demander_confiance_cle_hote,
    demander_mot_de_passe_sudo,
    definir_mot_de_passe_sudo,
    mot_de_passe_sudo_connu,
    origine_mot_de_passe_sudo,
    oublier_mot_de_passe_sudo,
    pastille,
    poser_voile,
    semer_mot_de_passe_sudo,
    show_error,
)
from ui.icones import a_svg, icone, logo_pixmap
from ui.etat_serveur_controleur import EtatServeurControleur
from core import chemins_serveur
from ui.champ_emplacement import ChampEmplacement
from ui.redemarrage_controleur import RedemarrageControleur
from ui.reglages_application import OngletApplication
from ui.visite_guidee import TutorielDialog

# Modules métier attendus (une brique = un id). Absents en brique 00.
MODULE_IDS = [
    "dashboard",
    "logs",
    "console",
    # Page « Stockage » (26/11/2026) : disques, Docker, et l'ancienne page
    # « Fichiers » (client FTP / SFTP) en onglet. `_ALIAS_PAGES` redirige.
    "stockage",
    "apps",
    "sauvegardes",
    "restauration",
    # Coffre hors-site (restic, 19/12/2026) : page conditionnelle, visible
    # seulement une fois le coffre installé (`PageDef.visible_si`).
    "coffre",
    "coffre_recu",
    "updates",
    # « sante » n'est plus une page : ses cartes vivent dans le Tableau de
    # bord (Vue d'ensemble, Supervision) et dans la page Stockage (disques,
    # espace Docker, ménage). `_ALIAS_PAGES` redirige.
    "depannage",
    "audit",
    "securite",
    "installation",
]


# ============================================================================
#                          REGISTRE DES PAGES
# ============================================================================
@dataclass
class PageDef:
    """Descripteur d'une page. Chaque module métier expose `get_page()`."""

    page_id: str
    title: str
    order: int
    factory: Callable[["AppServices"], QWidget]
    # Page conditionnelle (coffre hors-site, 19/12/2026) : commande lue sur le
    # serveur à chaque connexion ; l'entrée de la barre latérale n'apparaît que
    # si elle répond 0. Vide = page toujours visible (toutes les autres pages).
    # Hors connexion, une page conditionnelle reste cachée.
    visible_si: str = ""


@dataclass
class AppServices:
    """Services partagés injectés à chaque page (factory)."""

    ssh: object
    config: object
    journal: object
    set_status_chip: Callable[[str, str, str], None]  # (chip_id, texte, niveau)
    open_page: Callable[..., bool]                     # open_page(page_id, **params)
    page_exists: Callable[[str], bool]
    vault: object = None                               # coffre chiffré (brique 08), None si absent
    # Historique des faits marquants (brique 24), jumeau de `set_status_chip` :
    #     evenement(source, titre, niveau="info", detail="", horodatage=None,
    #               unique=False)
    # `unique=True` déduplique sur (source, horodatage) — réconciliation d'un
    # résultat lu sur le serveur, relu à chaque lancement. Les pages doivent
    # tolérer que ce champ soit None (socle ancien, tests).
    evenement: Callable[..., None] = None
    # Orchestrateur « attente → déverrouillage → reconnexion » du redémarrage
    # piloté (brique 44) : `RedemarrageControleur` possédé par `MainWindow`
    # (propriétaire de la connexion). La carte Santé n'appelle que
    # `redemarrage.lancer(cmd, stdin, tenter_deverrouillage)` et affiche ses
    # signaux `progression`/`termine` — accès défensif comme `evenement`.
    redemarrage: object = None
    # Portillon de la Console (brique 11) : franchi UNE FOIS par session
    # applicative. Porté ici plutôt que sur `ConsolePage` elle-même parce que
    # `_rebuild_pages` (bascule de profil, brique 16) détruit et recrée les
    # pages à chaque changement de serveur — `self._services`, lui, survit
    # pour toute la durée de vie de `MainWindow`. Sans ça, changer de serveur
    # redemandait le mot de passe maître à chaque retour sur la Console, alors
    # que la session applicative n'avait pas changé.
    console_gate_franchi: bool = False
    # (Re)connexion de la connexion PRINCIPALE avec les Réglages du profil
    # actif : `reconnecter() -> bool` (False si aucun hôte n'est réglé ou si
    # la saisie du mot de passe est annulée). Sert aux parcours : brancher
    # l'appli sur le serveur qu'on vient d'installer, ou reprendre une session
    # après l'ajout au groupe docker (les groupes sont fixés à l'ouverture).
    reconnecter: Callable[[], bool] = None
    # Relit les pages conditionnelles (`PageDef.visible_si`) sans attendre la
    # prochaine connexion : un parcours qui vient d'installer de quoi faire
    # apparaître une page l'appelle. Accès défensif (peut être None).
    reverifier_pages: Callable[[], None] = None
    # Ajoute un serveur (profil) avec ses réglages, SANS basculer dessus :
    # `ajouter_serveur(valeurs) -> nom du serveur créé`. Sert à l'étape « Brancher
    # l'application » quand les Réglages suivent déjà un autre serveur : écraser
    # ce dernier mélangeait adresse de secours, clé, mots de passe en mémoire et
    # historique des deux machines (relecture du 06/12/2026).
    ajouter_serveur: Callable[[dict], str] = None
    # Date (UTC) de la dernière lecture réussie du fichier d'état du serveur
    # (`EtatServeurControleur.lu_le`), ou None : la bibliothèque des parcours
    # l'affiche dans son bandeau. Accès défensif (peut être None).
    etat_serveur_lu_le: Callable[[], object] = None
    # Les réglages rangés sur le serveur ont-ils été lus pour la connexion en
    # cours ? Le Planning attend cette lecture avant d'aligner les réglages sur
    # le programme du serveur. Accès défensif (None = pas d'état à attendre).
    etat_serveur_pret: Callable[[], bool] = None


# Couleurs des états SSH pour la pastille de la barre de statut.
_STATE_COLORS = {
    "déconnecté": COLORS["text_light"],
    "connexion": COLORS["warning"],
    "connecté": COLORS["success"],
}

# Couleurs des genres d'entrée du journal.
_KIND_COLORS = {
    "cmd": COLORS["text_primary"],
    "ok": COLORS["success_log"],
    "err": COLORS["danger"],
    "info": COLORS["text_secondary"],
    "auto": COLORS["text_secondary"],
}

# Chip id → page à ouvrir (+ paramètres `set_params`) pour le geste qui le
# corrige. Une vignette dit un problème ; le lien du bandeau de la Vue
# d'ensemble doit mener DIRECTEMENT à l'endroit qui le montre en détail.
_CHIP_DESTINATIONS = {
    "conteneurs": ("dashboard", {"onglet": "supervision"}),
    "disque": ("stockage", {"onglet": "disques"}),
    # État physique des disques (S.M.A.R.T.) : dans la carte de chaque disque,
    # onglet Disques de la page Stockage.
    "etat_disques": ("stockage", {"onglet": "disques"}),
    # Mises à jour système et micrologiciels : la vignette mène droit au cadre
    # concerné de la page Mises à jour (révision du 08/11/2026). Avant, elle
    # ouvrait Santé, qui renvoyait elle-même vers Mises à jour : deux clics
    # pour la même information.
    "firmware": ("updates", {"cadre": "firmware"}),
    "apt": ("updates", {"cadre": "systeme"}),
    "backups": ("sauvegardes", {"onglet": "applications"}),
    "auto_backup": ("sauvegardes", {"onglet": "planning"}),
    # Disque de sauvegarde configuré mais non monté (révision du 27/09/2026).
    "destination": ("sauvegardes", {"onglet": "copies"}),
}

# Couleurs des trois niveaux d'événement (brique 24). `success_log` et non
# `success` : le vert pastel des boutons est illisible en texte sur fond blanc.
# `danger` est un rouge brique volontairement peu criard — ne pas le remplacer.
# Définies dans `ui/helpers.py` depuis la brique 31 : le Dépannage et l'Audit
# affichent les mêmes pastilles que l'Accueil, et deux tables de couleurs pour
# trois niveaux auraient fini par diverger. Alias local pour ne rien réécrire.
_NIVEAU_COLORS = NIVEAU_COLORS


# Périodes proposées par le filtre du dialogue « Historique complet ».
_PERIODES = (("7 derniers jours", 7), ("30 derniers jours", 30),
             ("90 derniers jours", 90), ("Tout l'historique", 0))

# Version de l'application (dialogue « À propos »).
APP_VERSION = "1.0"

# Sélecteur de serveur (brique 16) : dernière entrée, qui ouvre la gestion des
# profils au lieu de basculer.
_ENTREE_GERER = "__gerer_les_serveurs__"
_LABEL_GERER = "Gérer les serveurs…"

# `confirm_action` affiche toujours la commande exacte. Les actions de la brique
# 16 sont purement locales : on le dit explicitement à la place d'une commande.
_ACTION_LOCALE = "# action locale (sur ce PC) — aucune commande n'est envoyée au serveur"

# Icônes émoji des entrées de la barre latérale (par page_id).
_PAGE_ICONS = {
    "accueil": "🏠",
    "dashboard": "📊",
    "logs": "📜",
    "console": "⌨️",
    "fichiers": "🗂️",
    "stockage": "🗄️",
    "apps": "📦",
    "sauvegardes": "💾",
    "restauration": "↩️",
    "coffre": "🗝️",
    "coffre_recu": "📥",
    "updates": "⬆️",
    "sante": "🩺",
    "postgres": "🐘",
    "depannage": "🔎",
    "audit": "📋",
    "services": "🧩",
    "securite": "🔒",
    "installation": "🧭",
}

# Groupes de la barre latérale (relooking 2026) : treize entrées à plat ne se
# lisent plus, on les range par intention. Les pages absentes d'un groupe
# (module ajouté plus tard) rejoignent « Agir ». L'ordre interne d'un groupe
# suit celui de ce tableau, puis `PageDef.order` pour les inconnues.
_GROUPES_NAV: list[tuple[str, tuple[str, ...]]] = [
    ("Superviser", ("dashboard", "logs")),
    ("Agir", ("apps", "stockage", "console", "updates")),
    ("Protéger", ("sauvegardes", "coffre", "coffre_recu", "restauration", "securite", "audit")),
    ("Installer", ("installation", "depannage")),
]
_GROUPE_PAR_DEFAUT = "Agir"


def ordre_navigation(page_ids: list[str]) -> list[tuple[str, list[str]]]:
    """Range les pages par groupe de navigation, groupes vides retirés.

    `page_ids` arrive déjà trié par `PageDef.order` : une page inconnue des
    groupes garde ainsi sa place relative en fin de « Agir ».
    """
    rang = {pid: i for _, pids in _GROUPES_NAV for i, pid in enumerate(pids)}
    groupe_de = {pid: nom for nom, pids in _GROUPES_NAV for pid in pids}
    ranges: dict[str, list[str]] = {nom: [] for nom, _ in _GROUPES_NAV}
    for pid in page_ids:
        ranges[groupe_de.get(pid, _GROUPE_PAR_DEFAUT)].append(pid)
    resultat = []
    for nom, _ in _GROUPES_NAV:
        pids = sorted(ranges[nom], key=lambda pid: rang.get(pid, len(rang)))
        if pids:
            resultat.append((nom, pids))
    return resultat


# Mots que l'on tape naturellement pour chercher une page (Ctrl + K) sans
# connaître son titre exact. Clés déjà normalisées (minuscules, sans accent).
_MOTS_CLES_PAGES: dict[str, tuple[str, ...]] = {
    # Le tableau de bord a absorbé l'ancienne page « Santé serveur ».
    "dashboard": ("accueil", "historique", "evenement", "connexion",
                  "conteneur", "docker", "cpu", "memoire", "reseau", "sante",
                  "temperature", "redemarrer", "ram",
                  "fail2ban", "supervision"),
    "apps": ("application", "docker", "conteneur", "stack", "dockge", "compose"),
    "sauvegardes": ("backup", "postgres", "nextcloud"),
    "coffre": ("restic", "hors-site", "chiffre", "second serveur", "versions"),
    "coffre_recu": ("restic", "hors-site", "reception", "nettoyage", "second serveur"),
    "restauration": ("restaurer", "backup"),
    "updates": ("maj", "apt", "image", "version"),
    "securite": ("ssh", "cle", "fail2ban", "pare-feu", "ufw", "coffre"),
    "audit": ("verification", "controle"),
    "installation": ("parcours", "guide", "installer"),
    "depannage": ("diagnostic", "probleme", "panne"),
    "stockage": ("disque", "disques", "smart", "montage", "monter", "demonter",
                 "fstab", "formater", "chiffrement", "luks", "usb", "volume",
                 "fichiers", "ftp", "sftp", "envoyer", "telecharger", "explorateur"),
    "console": ("terminal", "commande", "shell"),
    "logs": ("journal", "journaux"),
}


def normaliser_recherche(texte) -> str:
    """Forme de comparaison (règle commune de `core/texte.py`)."""
    from core.texte import normaliser_comparaison
    return normaliser_comparaison(texte)


def chercher_pages(requete: str, titres: dict[str, str]) -> list[str]:
    """Pages correspondant à `requete` : titre d'abord, mots-clés ensuite.

    `titres` associe page_id → titre affiché, dans l'ordre de la navigation.
    Requête vide → aucune page (la liste ne s'ouvre pas pour rien).
    """
    q = normaliser_recherche(requete)
    if not q:
        return []
    par_titre = [pid for pid, titre in titres.items() if q in normaliser_recherche(titre)]
    par_mot = [
        pid for pid in titres
        if pid not in par_titre
        and any(q in mot or mot.startswith(q) for mot in _MOTS_CLES_PAGES.get(pid, ()))
    ]
    return par_titre + par_mot


# Pages qui restent utilisables sans connexion SSH principale : Accueil (c'est
# elle qui reconnecte), Installation (connexion SSH dédiée à la cible du
# parcours, indépendante de celle-ci) et Sécurité (coffre local — cles_ssh et
# fail2ban y sont bien liés au SSH principal, mais rester bloquée en entier
# priverait de la gestion du coffre, qui marche hors connexion). Sert au voile
# gris posé sur les autres pages (`_maj_voile_deconnecte`).
# « stockage » : son onglet FTP / SFTP marche sans le serveur ; ses onglets
# Disques et Docker posent leur propre voile hors connexion.
_PAGES_SANS_CONNEXION = {"accueil", "installation", "securite", "stockage"}


# ============================================================================
#              DIAGNOSTIC « TESTER LA CONNEXION » (pur, testable)
# ============================================================================
def build_diagnostic_cmd(stacks_dir: str, backup_dir: str, backup_check: str = "") -> str:
    """Commande unique de diagnostic : uname, docker, existence des dossiers.

    Chaque résultat est préfixé (`CLÉ|valeur`) pour un parsing sans ambiguïté.
    `backup_check` : garde de la destination (disque externe). Le point de
    montage existe même disque débranché : seul le test de montage dit vrai
    (relecture du 12/12/2026).
    """
    test_backup = backup_check or f"test -d {shlex.quote(backup_dir)}"
    return (
        'echo "UNAME|$(uname -a)"; '
        'echo "DOCKER|$(docker --version 2>&1)"; '
        f"if test -d {shlex.quote(stacks_dir)}; then echo 'STACKS|1'; else echo 'STACKS|0'; fi; "
        f"if {test_backup} >/dev/null 2>&1; then echo 'BACKUP|1'; else echo 'BACKUP|0'; fi"
    )


def parse_diagnostic(output: str) -> dict:
    """Parse la sortie de `build_diagnostic_cmd` → dict tolérant.

    Clés : uname (str), docker (str), stacks (bool|None), backup (bool|None).
    """
    result = {"uname": "", "docker": "", "stacks": None, "backup": None}
    for line in output.splitlines():
        if "|" not in line:
            continue
        key, _, value = line.partition("|")
        key, value = key.strip(), value.strip()
        if key == "UNAME":
            result["uname"] = value
        elif key == "DOCKER":
            result["docker"] = value
        elif key == "STACKS":
            result["stacks"] = value == "1"
        elif key == "BACKUP":
            result["backup"] = value == "1"
    return result


def format_diagnostic(diag: dict, stacks_dir: str, backup_dir: str,
                      libelle_backup: str = "Dossier des sauvegardes",
                      etats_backup: tuple[str, str] = ("présent", "absent")) -> str:
    """Met en forme le diagnostic avec une coche/croix par élément.

    Libellés en français, sans nom de réglage interne (12/12/2026)."""
    ok, ko = "✔", "✖"
    docker_ok = "version" in (diag["docker"] or "").lower()
    return "\n".join(
        [
            f"{ok if diag['uname'] else ko} uname : {diag['uname'] or '(indisponible)'}",
            f"{ok if docker_ok else ko} docker : {diag['docker'] or '(indisponible)'}",
            f"{ok if diag['stacks'] else ko} Dossier des applications {stacks_dir} : "
            f"{'présent' if diag['stacks'] else 'absent'}",
            f"{ok if diag['backup'] else ko} {libelle_backup} {backup_dir} : "
            f"{etats_backup[0] if diag['backup'] else etats_backup[1]}",
        ]
    )


# ============================================================================
#                    BLOC « DERNIERS ÉVÉNEMENTS » (brique 24)
# ============================================================================
# Extraite dans `ui/helpers.py` (brique 31, lot F) — les pages Dépannage et
# Audit affichent les mêmes pastilles. Alias conservé : tout le fichier l'appelle
# sous ce nom depuis la brique 24.
_pastille = pastille


# `_EvenementRow` vit dans `ui/bloc_evenements.py` (partagé avec le tableau
# de bord, qui affiche désormais les derniers événements).


# ============================================================================
#                              PAGE ACCUEIL
# ============================================================================
class _StatusChip(QLabel):
    """Capsule de statut peinte directement, sans fond rectangulaire QSS.

    Fond teinté (pas plein) + bordure fine + texte dans la couleur elle-même —
    même logique de badge sobre que `pastille()`/les bandeaux d'`apps.py` et
    `sauvegardes.py`, plutôt que l'aplat saturé + texte blanc d'origine, seul
    reste « badge 2010 » repéré sur l'Accueil (12/09/2026).
    """

    clicked = Signal()

    def __init__(self, couleur: str, parent=None):
        super().__init__(parent)
        self._couleur = QColor(couleur)
        self._cliquable = False
        self.setContentsMargins(12, 4, 12, 4)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self._appliquer_couleur_texte()
        police = self.font()
        police.setWeight(QFont.Weight.DemiBold)
        self.setFont(police)

    def definir_cliquable(self, cliquable: bool):
        self._cliquable = cliquable
        self.setCursor(Qt.PointingHandCursor if cliquable else Qt.ArrowCursor)

    def mousePressEvent(self, event):
        if self._cliquable and event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def _appliquer_couleur_texte(self):
        self.setStyleSheet(
            f"QLabel {{ color: {self._couleur.name()}; background: transparent; "
            f"border: none; }}"
        )

    def set_couleur(self, couleur: str):
        nouvelle = QColor(couleur)
        if nouvelle != self._couleur:
            self._couleur = nouvelle
            self._appliquer_couleur_texte()
            self.update()

    def paintEvent(self, event):
        peintre = QPainter(self)
        peintre.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cadre = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        rayon = min(10.0, cadre.height() / 2.0)
        fond = QColor(self._couleur)
        fond.setAlpha(28)
        peintre.setPen(Qt.PenStyle.NoPen)
        peintre.setBrush(fond)
        peintre.drawRoundedRect(cadre, rayon, rayon)
        bordure = QColor(self._couleur)
        bordure.setAlpha(110)
        peintre.setPen(bordure)
        peintre.setBrush(Qt.BrushStyle.NoBrush)
        peintre.drawRoundedRect(cadre, rayon, rayon)
        peintre.end()
        super().paintEvent(event)


class _SudoConnexionDialog(QDialog):
    """Demande le mot de passe sudo lors de la connexion, avec option de ne plus demander."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Droits root (sudo)")
        self.setModal(True)
        adapter_dialogue_ecran(self, 460, 220, largeur_min=320, hauteur_min=200)
        self.ne_plus_demander = False
        self._build()
        # Le texte passe sur plusieurs lignes : la hauteur demandée plus haut
        # le coupait. On laisse la fenêtre grandir jusqu'à sa hauteur utile.
        self.layout().activate()
        utile = self.layout().totalHeightForWidth(self.width())
        if utile > self.height():
            self.resize(self.width(), utile)

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(16, 16, 16, 16)

        info = QLabel(
            "Certaines actions demandent les droits root (Docker, sauvegardes, "
            "pare-feu…).\n\n"
            "Saisissez le mot de passe sudo maintenant, ou plus tard : il sera "
            "demandé à la première action qui en a besoin."
        )
        info.setWordWrap(True)
        info.setStyleSheet(f"color: {COLORS['text_primary']}; font-size: 13px;")
        layout.addWidget(info)

        form = QFormLayout()
        form.setSpacing(8)
        self._pwd_input = QLineEdit()
        self._pwd_input.setEchoMode(QLineEdit.Password)
        form.addRow("Mot de passe sudo :", self._pwd_input)
        layout.addLayout(form)

        self._ask_checkbox = QCheckBox("Me demander à chaque connexion")
        self._ask_checkbox.setChecked(True)
        layout.addWidget(self._ask_checkbox)

        buttons = QHBoxLayout()
        self._btn_valider = QPushButton("Valider")
        apply_button_style_to_widget(self._btn_valider, "success")
        self._btn_valider.setDefault(True)
        self._btn_valider.clicked.connect(self._on_valider)

        self._btn_ignorer = QPushButton("Ignorer pour l'instant")
        apply_button_style_to_widget(self._btn_ignorer, "secondary")
        self._btn_ignorer.clicked.connect(self._on_ignorer)

        buttons.addWidget(self._btn_valider)
        buttons.addWidget(self._btn_ignorer)
        layout.addLayout(buttons)

    def _on_valider(self):
        pwd = self._pwd_input.text()
        definir_mot_de_passe_sudo(pwd)
        self.ne_plus_demander = not self._ask_checkbox.isChecked()
        self.accept()

    def _on_ignorer(self):
        self.ne_plus_demander = not self._ask_checkbox.isChecked()
        self.reject()


class DialogueMotDePasseSsh(QDialog):
    """Saisie du mot de passe SSH — remplace le `QInputDialog` nu du socle.

    Montre `user@host` (on ne tape pas un mot de passe à l'aveugle), permet de
    l'afficher, et sait porter un `motif` : après un refus du serveur, la
    re-saisie n'est plus muette. Pas de case « se souvenir » ici — la
    mémorisation reste pilotée par `remember_ssh_password` (page Sécurité) et
    appliquée au premier login réussi (`_maybe_remember_password`).
    """

    def __init__(self, parent, user: str, host: str, motif: str | None = None):
        super().__init__(parent)
        self.setWindowTitle("Mot de passe SSH")
        self.setModal(True)
        adapter_dialogue_ecran(self, 420, 180, largeur_min=320, hauteur_min=170)
        self.mot_de_passe = ""
        self._build(user, host, motif)

    def _build(self, user, host, motif):
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(16, 16, 16, 16)

        cible = f"{user}@{host}" if user and host else (host or "ce serveur")
        info = QLabel(f"Connexion à <b>{html.escape(cible)}</b>.")
        info.setWordWrap(True)
        info.setStyleSheet(f"color:{COLORS['text_primary']}; font-size:13px;")
        layout.addWidget(info)

        if motif:
            rappel = QLabel(motif)
            rappel.setWordWrap(True)
            rappel.setStyleSheet(f"color:{COLORS['warning']}; font-size:13px;")
            layout.addWidget(rappel)

        form = QFormLayout()
        form.setSpacing(8)
        self._pwd = QLineEdit()
        self._pwd.setEchoMode(QLineEdit.Password)
        self._pwd.returnPressed.connect(self._valider)
        form.addRow("Mot de passe :", self._pwd)
        layout.addLayout(form)

        self._afficher = QCheckBox("Afficher le mot de passe")
        self._afficher.toggled.connect(
            lambda on: self._pwd.setEchoMode(
                QLineEdit.Normal if on else QLineEdit.Password))
        layout.addWidget(self._afficher)

        boutons = QDialogButtonBox()
        ok = boutons.addButton("Se connecter", QDialogButtonBox.AcceptRole)
        annuler = boutons.addButton("Annuler", QDialogButtonBox.RejectRole)
        apply_button_style_to_widget(ok, "success")
        apply_button_style_to_widget(annuler, "secondary")
        boutons.accepted.connect(self._valider)
        boutons.rejected.connect(self.reject)
        layout.addWidget(boutons)
        self._pwd.setFocus()

    def _valider(self):
        self.mot_de_passe = self._pwd.text()
        self.accept()


# ============================================================================
#                            DIALOGUE RÉGLAGES
# ============================================================================
class SettingsDialog(QDialog):
    """Édite config.json et propose un test de connexion (uname -a async)."""

    def __init__(self, parent, services: AppServices, ask_password,
                 etat_mdp_ssh=None, changer_mdp_ssh=None, oublier_mdp_ssh=None,
                 oublier_serveur=None):
        super().__init__(parent)
        self._services = services
        self._ask_password = ask_password
        # Trois rappels vers `MainWindow`, qui seule tient le cache mémoire et
        # le coffre. Absents (socle plus ancien, test) → la ligne « Mot de
        # passe » se contente d'un tiret et ses boutons restent gris.
        self._etat_mdp_ssh = etat_mdp_ssh
        self._changer_mdp_ssh = changer_mdp_ssh
        self._oublier_mdp_ssh = oublier_mdp_ssh
        # « Oublier ce serveur » : `MainWindow` efface les traces, puis le
        # dialogue se ferme sans enregistrer (son formulaire est périmé) et
        # `serveur_oublie` lui dit de reconstruire les pages.
        self._oublier_serveur = oublier_serveur
        self.serveur_oublie = False
        # Import d'un export (onglet Application) : le dialogue se ferme sans
        # enregistrer (son formulaire décrit la configuration d'AVANT) et
        # `MainWindow` relance l'application.
        self.relance_demandee = False
        self._test_hook = None
        self._diag_dirs = ("", "")
        self.setWindowTitle("Réglages")
        adapter_dialogue_ecran(self, 620, 680, largeur_min=400, hauteur_min=360)
        self._build()

    @staticmethod
    def _group(title: str, form: QFormLayout) -> QGroupBox:
        box = QGroupBox(title)
        form.setSpacing(8)
        box.setLayout(form)
        return box

    def _build(self):
        config = self._services.config
        layout = QVBoxLayout(self)

        # Deux onglets : « Serveur » (ces réglages-ci, propres au profil actif —
        # brique 16) et « Application » (verrou, coffre, fichiers locaux — ce qui
        # relève de l'appli sur ce PC, pas d'un serveur donné).
        tabs = QTabWidget()
        # La molette fait défiler les réglages, pas changer d'onglet.
        tabs.setTabBar(SafeTabBar(tabs))
        layout.addWidget(tabs, 1)

        onglet_serveur = QWidget()
        serveur_layout = QVBoxLayout(onglet_serveur)
        serveur_layout.setContentsMargins(4, 8, 4, 4)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        content = QWidget()
        scroll.setWidget(content)
        groups = QVBoxLayout(content)
        groups.setSpacing(10)

        nom_profil = getattr(config, "nom_profil_actif", None)
        titre_onglet = "Serveur"
        if callable(nom_profil):
            titre_onglet = f"Serveur — {nom_profil()}"

        serveur_layout.addWidget(scroll, 1)

        # --- Connexion ---
        conn = QFormLayout()
        self._host = QLineEdit(config.get("host"))
        conn.addRow("Hôte SSH", self._host)
        self._alt_host = QLineEdit(config.get("alt_host"))
        self._alt_host.setPlaceholderText("optionnel — hôte de repli (LAN/public)")
        conn.addRow("Hôte de repli", self._alt_host)
        self._port = QSpinBox()
        self._port.setRange(1, 65535)
        self._port.setValue(int(config.get("port")))
        conn.addRow("Port", self._port)
        self._alt_port = QSpinBox()
        self._alt_port.setRange(1, 65535)
        self._alt_port.setValue(int(config.get("alt_port")))
        self._alt_port.setToolTip(
            "Port utilisé pour l'hôte de repli ci-dessus (ex. 1312 si la box "
            "redirige ce port vers le 22 interne du serveur).")
        conn.addRow("Port de repli", self._alt_port)
        self._user = QLineEdit(config.get("user"))
        conn.addRow("Utilisateur", self._user)
        key_row = QHBoxLayout()
        self._key_path = QLineEdit(config.get("key_path"))
        self._key_path.setPlaceholderText("vide → mot de passe demandé au lancement")
        browse = QPushButton("Parcourir…")
        apply_button_style_to_widget(browse, "secondary")
        browse.clicked.connect(self._pick_key)
        key_row.addWidget(self._key_path, 1)
        key_row.addWidget(browse)
        conn.addRow("Clé privée", key_row)

        # --- Mot de passe SSH ---
        # Le mot de passe lui-même n'est JAMAIS dans config.json (règle CLAUDE.md) :
        # cette ligne ne fait qu'afficher son état et rouvrir la saisie. Elle
        # existe surtout pour donner un point de configuration là où l'utilisateur
        # regarde — le reste des infos de connexion — plutôt qu'une boîte fugace
        # qui ne revenait jamais une fois un mot de passe (même faux) mémorisé.
        self._mdp_etat = QLabel()
        self._mdp_etat.setWordWrap(True)
        mdp_row = QHBoxLayout()
        self._mdp_changer_btn = QPushButton("Changer…")
        apply_button_style_to_widget(self._mdp_changer_btn, "secondary")
        self._mdp_changer_btn.clicked.connect(self._changer_mdp_ssh_clic)
        self._mdp_oublier_btn = QPushButton("Oublier")
        apply_button_style_to_widget(self._mdp_oublier_btn, "danger")
        self._mdp_oublier_btn.setToolTip(
            "Efface le mot de passe gardé en mémoire et parmi les mots de passe mémorisés. "
            "Il sera redemandé à la prochaine connexion.")
        self._mdp_oublier_btn.clicked.connect(self._oublier_mdp_ssh_clic)
        mdp_row.addWidget(self._mdp_changer_btn)
        mdp_row.addWidget(self._mdp_oublier_btn)
        mdp_row.addStretch(1)
        conn.addRow("Mot de passe", self._mdp_etat)
        conn.addRow("", mdp_row)
        self._rafraichir_etat_mdp_ssh()

        groups.addWidget(self._group("Connexion", conn))

        # --- Chemins serveur ---
        # « Parcourir le serveur… » (22/12/2026) : choisir sans taper, avec la
        # règle de core/chemins_serveur.py affichée en direct sous le champ.
        # La saisie à la main reste possible.
        paths = QFormLayout()
        ssh = self._services.ssh
        self._stacks_dir = ChampEmplacement(
            config.get("stacks_dir"), self, usage=chemins_serveur.STACKS, ssh=ssh,
            raccourcis=lambda: chemins_serveur.raccourcis(self._services.config),
            titre="Dossier des stacks")
        paths.addRow("Dossier des stacks", self._stacks_dir)
        self._backup_dir = ChampEmplacement(
            config.get("backup_dir"), self, usage=chemins_serveur.SAUVEGARDES, ssh=ssh,
            contexte=lambda: {"stacks_dir": self._stacks_dir.text().strip()},
            raccourcis=lambda: chemins_serveur.raccourcis(self._services.config),
            titre="Dossier des sauvegardes")
        paths.addRow("Dossier des sauvegardes", self._backup_dir)
        groups.addWidget(self._group("Chemins serveur", paths))

        # --- Conteneurs ---
        cont = QFormLayout()
        self._nextcloud = QLineEdit(config.get("nextcloud_container"))
        cont.addRow("Conteneur Nextcloud", self._nextcloud)
        self._postgres = QLineEdit(config.get("postgres_container"))
        cont.addRow("Conteneur Postgres", self._postgres)
        groups.addWidget(self._group("Conteneurs", cont))

        # --- Comportement ---
        # (Les chemins à archiver vivent désormais dans la SOURCE de sauvegarde,
        # brique 17 — la clé `nextcloud_backup_paths` n'est plus qu'un vestige
        # relu par la migration des sources.)
        comp = QFormLayout()
        self._warn_days = QSpinBox()
        self._warn_days.setRange(1, 365)
        self._warn_days.setValue(int(config.get("backup_warn_days")))
        self._warn_days.setToolTip(
            "Pour les sauvegardes manuelles. Une sauvegarde automatique est jugée "
            "sur ses jours programmés, avec un jour de marge."
        )
        comp.addRow("Rappel sauvegarde manuelle (jours)", self._warn_days)
        self._refresh = QSpinBox()
        self._refresh.setRange(2, 3600)
        self._refresh.setValue(int(config.get("refresh_seconds")))
        comp.addRow("Rafraîchissement auto (s)", self._refresh)
        groups.addWidget(self._group("Comportement", comp))

        # --- Mises à jour système (brique 22) ---
        apt_form = QFormLayout()
        self._apt_enabled = QCheckBox(
            "Lire les mises à jour de paquets (APT) sur ce serveur"
        )
        self._apt_enabled.setToolTip(
            "À décocher si ce serveur n'est pas sous Debian/Ubuntu : la vignette "
            "du Tableau de bord et le cadre « Système » des Mises à jour disparaissent."
        )
        self._apt_enabled.setChecked(bool(config.get("apt_check_enabled")))
        apt_form.addRow(self._apt_enabled)
        self._apt_hours = QSpinBox()
        self._apt_hours.setRange(1, 24 * 30)
        self._apt_hours.setValue(int(config.get("apt_index_warn_hours")))
        self._apt_hours.setToolTip(
            "Au-delà de ce délai, l'index APT est signalé comme datant : "
            "« 0 mise à jour » sur un index vieux de deux semaines est un mensonge."
        )
        apt_form.addRow("Index APT périmé après (h)", self._apt_hours)
        groups.addWidget(self._group("Mises à jour système", apt_form))

        # --- Droits root (sudo) ---
        # Ce cadre n'agit que sur la MÉMOIRE de la session : le mot de passe
        # sudo n'est jamais écrit sur le disque. Le raisonnement complet est
        # dans le tooltip ci-dessous — il mérite d'être lu une fois plutôt que
        # d'être pris pour une précaution arbitraire.
        sudo_box = QVBoxLayout()
        self._sudo_etat = QLabel()
        self._sudo_etat.setWordWrap(True)
        self._sudo_etat.setToolTip(
            "Pourquoi ce mot de passe n'est pas enregistré comme les autres\n\n"
            "Le critère n'est pas « c'est un mot de passe sudo », c'est : est-ce "
            "que le garder donne PLUS que ce dont on dispose déjà ?\n\n"
            "• Connexion par mot de passe (cas courant) — l'appli peut déjà avoir mémorisé "
            "le mot de passe SSH, et sur une Ubuntu ordinaire c'est le "
            "même secret que sudo. L'appli le réutilise donc directement : "
            "aucune saisie de plus, et aucun secret supplémentaire écrit "
            "quelque part.\n\n"
            "• Connexion par clé SSH — l'appli ne mémorise alors rien qui "
            "donne un shell sur le serveur. Y écrire le mot de passe sudo "
            "ferait passer celui qui l'ouvre de rien du tout à root : dans ce "
            "cas seulement, il est demandé une fois par session et vit en "
            "mémoire, le temps de la connexion."
        )
        sudo_box.addWidget(self._sudo_etat)
        self._ask_sudo_on_connect = QCheckBox(
            "Proposer de saisir le mot de passe sudo à la connexion"
        )
        self._ask_sudo_on_connect.setChecked(bool(config.get("ask_sudo_on_connect")))
        sudo_box.addWidget(self._ask_sudo_on_connect)
        sudo_row = QHBoxLayout()
        self._sudo_saisir_btn = QPushButton("Saisir le mot de passe…")
        apply_button_style_to_widget(self._sudo_saisir_btn, "secondary")
        self._sudo_saisir_btn.clicked.connect(self._saisir_sudo)
        self._sudo_oublier_btn = QPushButton("Oublier le mot de passe")
        apply_button_style_to_widget(self._sudo_oublier_btn, "danger")
        self._sudo_oublier_btn.setToolTip(
            "À utiliser si vous vous êtes trompé en le tapant : sans cela, le mauvais "
            "mot de passe reste en mémoire jusqu'à la déconnexion."
        )
        self._sudo_oublier_btn.clicked.connect(self._oublier_sudo)
        sudo_row.addWidget(self._sudo_saisir_btn)
        sudo_row.addWidget(self._sudo_oublier_btn)
        sudo_row.addStretch(1)
        sudo_box.addLayout(sudo_row)
        cadre_sudo = QGroupBox("Droits root (sudo)")
        cadre_sudo.setLayout(sudo_box)
        groups.addWidget(cadre_sudo)
        self._rafraichir_etat_sudo()

        # --- Oublier ce serveur ---
        # Pour qui recrée souvent la même machine : repart de zéro sans toucher
        # aux adresses, ports ni comptes. Action locale, rien n'est envoyé au serveur.
        oubli_box = QVBoxLayout()
        oubli_aide = QLabel(
            "Efface ce que l'appli a retenu de ce serveur : clés d'hôte, mots de "
            "passe mémorisés, historique et données locales, réglages liés à "
            "l'installation, chemins des clés privées. Les adresses, ports, "
            "comptes et chemins serveur sont conservés."
        )
        oubli_aide.setWordWrap(True)
        oubli_aide.setStyleSheet(f"color:{COLORS['text_secondary']};")
        oubli_box.addWidget(oubli_aide)
        self._oubli_btn = QPushButton("Oublier ce serveur…")
        apply_button_style_to_widget(self._oubli_btn, "danger")
        self._oubli_btn.setEnabled(self._oublier_serveur is not None)
        self._oubli_btn.clicked.connect(self._oublier_serveur_clic)
        oubli_row = QHBoxLayout()
        oubli_row.addWidget(self._oubli_btn)
        oubli_row.addStretch(1)
        oubli_box.addLayout(oubli_row)
        cadre_oubli = QGroupBox("Oublier ce serveur")
        cadre_oubli.setLayout(oubli_box)
        groups.addWidget(cadre_oubli)

        # Test de connexion.
        test_row = QHBoxLayout()
        self._test_btn = QPushButton("Tester la connexion")
        apply_button_style_to_widget(self._test_btn, "primary")
        self._test_btn.clicked.connect(self._test_connection)
        test_row.addWidget(self._test_btn)
        test_row.addStretch(1)
        serveur_layout.addLayout(test_row)

        self._test_output = QPlainTextEdit()
        self._test_output.setReadOnly(True)
        self._test_output.setFixedHeight(96)
        self._test_output.setFont(QFont("Consolas", 10))
        self._test_output.setPlaceholderText(
            "uname, docker et l'existence des dossiers s'afficheront ici."
        )
        serveur_layout.addWidget(self._test_output)

        tabs.addTab(onglet_serveur, titre_onglet)

        # --- Onglet « Application » (verrou / coffre / fichiers locaux) ---
        vault = getattr(self._services, "vault", None)
        tabs.addTab(OngletApplication(config, vault, relancer=self._relancer_apres_import),
                    "Application")

        # Boutons Enregistrer / Annuler.
        buttons = QDialogButtonBox()
        save = buttons.addButton("Enregistrer", QDialogButtonBox.AcceptRole)
        cancel = buttons.addButton("Annuler", QDialogButtonBox.RejectRole)
        apply_button_style_to_widget(save, "success")
        apply_button_style_to_widget(cancel, "secondary")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _pick_key(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choisir la clé privée SSH")
        if path:
            self._key_path.setText(path)
        self._rafraichir_etat_mdp_ssh()

    # ------------------------------------------------ mot de passe SSH
    def _rafraichir_etat_mdp_ssh(self):
        """Quatre états, sinon les boutons mentent (même principe que sudo)."""
        if self._etat_mdp_ssh is None:
            self._mdp_etat.setText("—")
            self._mdp_changer_btn.setEnabled(False)
            self._mdp_oublier_btn.setEnabled(False)
            return
        # Une clé saisie mais pas encore enregistrée compte déjà comme « par clé ».
        etat = "cle" if self._key_path.text().strip() else self._etat_mdp_ssh()
        infos = {
            "cle": ("Authentification par clé privée — aucun mot de passe.",
                    COLORS["text_secondary"], False, False),
            "coffre": ("Mémorisé (chiffré sur ce PC), réutilisé à chaque "
                       "connexion.", COLORS["success"], True, True),
            "memoire": ("Gardé en mémoire pour cette session.",
                        COLORS["success"], True, True),
            "demande": ("Demandé à chaque connexion (non enregistré).",
                        COLORS["text_secondary"], True, False),
        }
        texte, couleur, peut_changer, peut_oublier = infos.get(
            etat, ("État inconnu.", COLORS["text_secondary"], True, True))
        self._mdp_etat.setText(texte)
        self._mdp_etat.setStyleSheet(f"color:{couleur};")
        self._mdp_changer_btn.setEnabled(peut_changer)
        self._mdp_oublier_btn.setEnabled(peut_oublier)

    def _changer_mdp_ssh_clic(self):
        if self._changer_mdp_ssh is not None and self._changer_mdp_ssh(self):
            self._rafraichir_etat_mdp_ssh()

    def _oublier_mdp_ssh_clic(self):
        if self._oublier_mdp_ssh is not None:
            self._oublier_mdp_ssh()
            self._rafraichir_etat_mdp_ssh()

    # ------------------------------------------------------ droits root
    def _rafraichir_etat_sudo(self):
        """Quatre états à distinguer, sinon les boutons mentent."""
        est_root = getattr(self._services.ssh, "est_root", None)
        origine = origine_mot_de_passe_sudo()
        connu = origine is not None
        if est_root is True:
            texte = ("Le compte SSH est <b>root</b> : aucun mot de passe sudo "
                     "n'est nécessaire.")
            couleur = COLORS["text_secondary"]
        elif origine == "ssh":
            texte = ("Le <b>mot de passe de connexion SSH</b> est réutilisé pour "
                     "sudo : c'est le même compte, donc en principe le même mot "
                     "de passe — rien de plus ne vous est demandé. Si ce serveur le "
                     "refuse, il sera oublié et redemandé séparément.")
            couleur = COLORS["success"]
        elif connu:
            texte = ("Mot de passe sudo <b>saisi</b>, gardé en mémoire pour cette "
                     "session. S'il a été refusé, oubliez-le et saisissez-le à nouveau.")
            couleur = COLORS["success"]
        else:
            texte = ("Aucun mot de passe sudo en mémoire : il sera demandé à la "
                     "première action qui a besoin des droits root, et oublié à "
                     "la déconnexion.")
            couleur = COLORS["text_secondary"]
        self._sudo_etat.setText(texte)
        self._sudo_etat.setStyleSheet(f"color:{couleur};")
        self._sudo_saisir_btn.setEnabled(est_root is not True)
        self._sudo_oublier_btn.setEnabled(connu)

    # ------------------------------------------------ oublier ce serveur
    def _oublier_serveur_clic(self):
        if self._oublier_serveur is None or not self._oublier_serveur(self):
            return                       # annulé ou refusé : on reste sur les Réglages
        self.serveur_oublie = True
        self.reject()                    # rien à enregistrer : le formulaire est périmé

    def _saisir_sudo(self):
        if demander_mot_de_passe_sudo(self):
            self._rafraichir_etat_sudo()

    def _oublier_sudo(self):
        oublier_mot_de_passe_sudo()
        self._rafraichir_etat_sudo()

    def _relancer_apres_import(self):
        """Ferme les Réglages SANS enregistrer, puis `MainWindow` relance."""
        self.relance_demandee = True
        self.reject()

    def _save(self):
        stacks = self._stacks_dir.text().strip()
        backup = self._backup_dir.text().strip()
        erreurs = []
        # Règle unique des emplacements (core/chemins_serveur.py, 22/12/2026) :
        # ces chemins finissent dans des commandes `sudo`, et ni « / » ni un
        # dossier du système (/etc, /usr…) ne conviennent.
        for libelle, champ in (("Dossier des stacks", self._stacks_dir),
                               ("Dossier des sauvegardes", self._backup_dir)):
            verdict = champ.verdict()
            if not verdict.accepte:
                erreurs.append(f"{libelle} : {verdict.message}")
        if erreurs:
            show_error(self, "Réglages invalides", "\n".join(erreurs))
            return
        # Valeurs normalisées par la règle (espaces insécables, « / » final…).
        stacks = self._stacks_dir.verdict().chemin
        backup = self._backup_dir.verdict().chemin
        config = self._services.config
        try:
            config.set_plusieurs({
                "host": self._host.text().strip(),
                "alt_host": self._alt_host.text().strip(),
                "port": int(self._port.value()),
                "alt_port": int(self._alt_port.value()),
                "user": self._user.text().strip(),
                "key_path": self._key_path.text().strip(),
                "stacks_dir": stacks,
                "backup_dir": backup,
                "nextcloud_container": self._nextcloud.text().strip(),
                "postgres_container": self._postgres.text().strip(),
                "backup_warn_days": int(self._warn_days.value()),
                "refresh_seconds": int(self._refresh.value()),
                "apt_check_enabled": bool(self._apt_enabled.isChecked()),
                "apt_index_warn_hours": int(self._apt_hours.value()),
                "ask_sudo_on_connect": bool(self._ask_sudo_on_connect.isChecked()),
            })
        except OSError as exc:
            # Dossier devenu non inscriptible, disque plein… (relecture bêta
            # lot 4, M8) : la fenêtre reste ouverte, rien n'est perdu de la saisie.
            show_error(self, "Réglages non enregistrés",
                       f"Le fichier des réglages n'a pas pu être écrit ({exc}).")
            return
        journal.info("Réglages enregistrés.")
        self.accept()

    # ---------------------------------------------------- test connexion
    def _test_connection(self):
        ssh = self._services.ssh
        host = self._host.text().strip()
        if not host:
            show_error(self, "Hôte manquant", "Renseignez l'hôte SSH avant de tester.")
            return
        port = int(self._port.value())
        user = self._user.text().strip()
        key_path = self._key_path.text().strip()
        password = None
        if not key_path:
            password = self._ask_password(host, user)
            if password is None:
                return  # annulé

        self._test_output.setPlainText("Connexion en cours…")
        self._test_btn.setEnabled(False)

        def on_state(state: str):
            if state == "connecté":
                self._cleanup_hook()
                self._run_diagnostic()
            elif state.startswith("erreur"):
                self._cleanup_hook()
                self._test_output.setPlainText(f"Échec : {state}")
                self._test_btn.setEnabled(True)

        self._test_hook = on_state
        ssh.state_changed.connect(on_state)

        # Déjà connecté ? On teste directement.
        if ssh.is_connected():
            self._cleanup_hook()
            self._run_diagnostic()
        else:
            ssh.connect_to(host, port, user, key_path, password)

    def _run_diagnostic(self):
        """Lance le diagnostic (uname, docker, dossiers) avec les valeurs du formulaire."""
        stacks = self._stacks_dir.text().strip()
        backup = self._backup_dir.text().strip()
        libelle = "Dossier des sauvegardes"
        etats = ("présent", "absent")
        verif = ""
        # Sauvegardes sur un disque externe : c'est LUI que les sauvegardes
        # utilisent, pas le dossier interne du formulaire (12/12/2026). On
        # vérifie qu'il est MONTÉ, pas seulement que le dossier existe.
        destination = destination_sauvegarde(self._services.config)
        if destination.kind != "interne":
            backup = destination.dir
            libelle = "Disque de sauvegarde"
            etats = ("monté", "non monté")
            verif = destination.check_cmd or ""
        self._diag_dirs = (stacks, backup, libelle, etats)
        self._services.ssh.run_async(
            build_diagnostic_cmd(stacks, backup, verif), self._on_diagnostic
        )

    def _cleanup_hook(self):
        if self._test_hook is not None:
            try:
                self._services.ssh.state_changed.disconnect(self._test_hook)
            except (RuntimeError, TypeError):
                pass
            self._test_hook = None

    def _on_diagnostic(self, result):
        self._test_btn.setEnabled(True)
        if result.exit_code != 0 and not result.stdout.strip():
            self._test_output.setPlainText(
                f"Échec (code {result.exit_code})\n{result.stderr.strip()}"
            )
            return
        stacks, backup, libelle, etats = self._diag_dirs
        diag = parse_diagnostic(result.stdout)
        self._test_output.setPlainText(
            format_diagnostic(diag, stacks, backup, libelle, etats))

    def closeEvent(self, event):
        self._cleanup_hook()
        super().closeEvent(event)

    def done(self, code):  # noqa: D401 — surcharge Qt
        # « Enregistrer », « Annuler » et Échap ferment le dialogue SANS passer
        # par closeEvent : sans ceci, un test de connexion encore en cours
        # laissait son branchement au service SSH (qui survit au dialogue), et
        # la connexion suivante touchait des widgets détruits (27/12/2026).
        self._cleanup_hook()
        super().done(code)


# ============================================================================
#                      DIALOGUE « GÉRER LES SERVEURS »
# ============================================================================
class ProfilsDialog(QDialog):
    """Ajouter, dupliquer, renommer et supprimer des profils de serveurs.

    La bascule ne se fait PAS ici (c'est le rôle du sélecteur de la barre
    latérale) : ce dialogue ne touche qu'à la liste des serveurs connus.
    """

    def __init__(self, parent, config, vault=None):
        super().__init__(parent)
        self._config = config
        self._vault = vault
        self.setWindowTitle("Gérer les serveurs")
        adapter_dialogue_ecran(self, 560, 480, largeur_min=360, hauteur_min=300)
        self._build()
        self._remplir()

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        titre = QLabel("Serveurs connus")
        apply_title_style_to_label(titre, "section")
        layout.addWidget(titre)

        aide = QLabel(
            "Chaque serveur garde ses propres réglages, ses données locales et "
            "ses secrets. Un seul serveur est actif à la fois — la bascule se "
            "fait dans la barre latérale."
        )
        aide.setWordWrap(True)
        aide.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(aide)

        self._liste = QListWidget()
        self._liste.currentItemChanged.connect(lambda *_: self._maj_boutons())
        layout.addWidget(self._liste, 1)

        actions = QHBoxLayout()
        self._btn_ajouter = QPushButton("Ajouter…")
        apply_button_style_to_widget(self._btn_ajouter, "success")
        self._btn_ajouter.clicked.connect(lambda: self._ajouter(dupliquer=False))
        actions.addWidget(self._btn_ajouter)

        self._btn_dupliquer = QPushButton("Dupliquer l'actuel…")
        apply_button_style_to_widget(self._btn_dupliquer, "primary")
        self._btn_dupliquer.setToolTip(
            "Crée un serveur reprenant les réglages du serveur actif "
            "(ni secrets ni données locales ne sont copiés)."
        )
        self._btn_dupliquer.clicked.connect(lambda: self._ajouter(dupliquer=True))
        actions.addWidget(self._btn_dupliquer)

        self._btn_renommer = QPushButton("Renommer…")
        apply_button_style_to_widget(self._btn_renommer, "secondary")
        self._btn_renommer.clicked.connect(self._renommer)
        actions.addWidget(self._btn_renommer)

        self._btn_supprimer = QPushButton("Supprimer…")
        apply_button_style_to_widget(self._btn_supprimer, "danger")
        self._btn_supprimer.clicked.connect(self._supprimer)
        actions.addWidget(self._btn_supprimer)
        actions.addStretch(1)
        layout.addLayout(actions)

        boutons = QDialogButtonBox()
        fermer = boutons.addButton("Fermer", QDialogButtonBox.AcceptRole)
        apply_button_style_to_widget(fermer, "secondary")
        boutons.accepted.connect(self.accept)
        layout.addWidget(boutons)

    # ------------------------------------------------------------- liste
    def _remplir(self, selection: str | None = None):
        actif = self._config.profil_actif_id()
        self._liste.clear()
        for profil in self._config.profils():
            libelle = profil["nom"]
            if profil["id"] == actif:
                libelle += "   (actif)"
            hote = profil.get("host") or "hôte non défini"
            item = QListWidgetItem(f"{libelle}\n{hote}")
            item.setData(Qt.UserRole, profil["id"])
            self._liste.addItem(item)
            if profil["id"] == (selection or actif):
                self._liste.setCurrentItem(item)
        self._maj_boutons()

    def _selection(self) -> str | None:
        item = self._liste.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def _maj_boutons(self):
        profil_id = self._selection()
        actif = self._config.profil_actif_id()
        dernier = len(self._config.profils()) <= 1
        self._btn_renommer.setEnabled(profil_id is not None)
        self._btn_supprimer.setEnabled(
            profil_id is not None and profil_id != actif and not dernier
        )

    def _nom_de(self, profil_id: str) -> str:
        for profil in self._config.profils():
            if profil["id"] == profil_id:
                return profil["nom"]
        return profil_id

    # ------------------------------------------------------------ actions
    def _demander_nom(self, titre: str, valeur: str = "") -> str | None:
        nom, ok = QInputDialog.getText(self, titre, "Nom du serveur :",
                                       QLineEdit.Normal, valeur)
        return nom if ok else None

    def _ajouter(self, dupliquer: bool):
        titre = "Dupliquer le serveur actuel" if dupliquer else "Nouveau serveur"
        nom = self._demander_nom(titre)
        if nom is None:
            return
        depuis = self._config.profil_actif_id() if dupliquer else None
        try:
            nouveau = self._config.creer(nom, depuis_id=depuis)
        except ValueError as exc:
            show_error(self, "Nom invalide", str(exc))
            return
        journal.info(f"Serveur « {nom.strip()} » ajouté.")
        self._remplir(selection=nouveau)

    def _renommer(self):
        profil_id = self._selection()
        if profil_id is None:
            return
        ancien = self._nom_de(profil_id)
        nom = self._demander_nom("Renommer le serveur", ancien)
        if nom is None or nom.strip() == ancien:
            return
        try:
            self._config.renommer(profil_id, nom)
        except ValueError as exc:
            show_error(self, "Nom invalide", str(exc))
            return
        journal.info(f"Serveur « {ancien} » renommé en « {nom.strip()} ».")
        self._remplir(selection=profil_id)

    def _supprimer(self):
        profil_id = self._selection()
        if profil_id is None:
            return
        nom = self._nom_de(profil_id)
        dossier = self._config.chemin_donnees(profil_id)
        description = (
            f"Supprimer définitivement le serveur « {nom} » de l'application ?\n\n"
            "Sont effacés SUR CE PC : ses réglages, ses mots de passe mémorisés "
            "(mot de passe SSH, passphrase, historique de console) et son dossier "
            f"de données local :\n{dossier}\n\n"
            "Le serveur distant n'est pas touché : aucune commande ne lui est envoyée."
        )
        if not confirm_action(self, "Supprimer un serveur", description,
                              _ACTION_LOCALE, danger=True):
            return
        try:
            self._config.supprimer(profil_id)
        except ValueError as exc:
            show_error(self, "Suppression impossible", str(exc))
            return
        if self._vault is not None:
            try:
                self._vault.purger_profil(profil_id)
            except Exception:  # noqa: BLE001 — la purge des secrets n'est jamais bloquante
                pass
        shutil.rmtree(dossier, ignore_errors=True)
        journal.info(f"Serveur « {nom} » supprimé (réglages, secrets et données locales).")
        self._remplir()


# ============================================================================
#                     DIALOGUE « HISTORIQUE COMPLET » (brique 24)
# ============================================================================
class HistoriqueDialog(QDialog):
    """Historique complet : liste filtrable, export, effacement.

    Purement informatif comme le reste de la brique : aucune commande n'est
    envoyée au serveur, y compris par l'effacement (qui ne touche qu'un fichier
    local, d'où la mention `_ACTION_LOCALE` dans sa confirmation).
    """

    def __init__(self, parent, evenements: list[Evenement], effacer_cb):
        super().__init__(parent)
        self._evenements = list(evenements)
        self._effacer_cb = effacer_cb
        self.setWindowTitle("Historique complet")
        adapter_dialogue_ecran(self, 760, 520, largeur_min=400, hauteur_min=300)
        self._build()
        self._remplir()

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        titre = QLabel("Faits marquants enregistrés pour ce serveur")
        apply_title_style_to_label(titre, "section")
        layout.addWidget(titre)

        aide = QLabel(
            "Cet historique est écrit sur ce PC uniquement. Il ne contient ni "
            "commande ni sortie du serveur : seulement des libellés."
        )
        aide.setWordWrap(True)
        aide.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(aide)

        # --- filtres ---
        filtres = QHBoxLayout()
        self._cases: dict[str, QCheckBox] = {}
        for niveau, libelle in (("reussite", "Réussites"), ("probleme", "Problèmes"),
                                ("info", "Infos")):
            case = QCheckBox(libelle)
            case.setChecked(True)
            case.toggled.connect(lambda *_: self._remplir())
            filtres.addWidget(case)
            self._cases[niveau] = case

        filtres.addSpacing(12)
        filtres.addWidget(QLabel("Source :"))
        self._combo_source = SafeComboBox()
        self._combo_source.addItem("Toutes", "")
        for source in evts_mod.sources_presentes(self._evenements):
            self._combo_source.addItem(source, source)
        self._combo_source.activated.connect(lambda *_: self._remplir())
        filtres.addWidget(self._combo_source)

        filtres.addSpacing(12)
        filtres.addWidget(QLabel("Période :"))
        self._combo_periode = SafeComboBox()
        for libelle, jours in _PERIODES:
            self._combo_periode.addItem(libelle, jours)
        self._combo_periode.setCurrentIndex(len(_PERIODES) - 1)
        self._combo_periode.activated.connect(lambda *_: self._remplir())
        filtres.addWidget(self._combo_periode)
        filtres.addStretch(1)
        layout.addLayout(filtres)

        # --- liste ---
        self._arbre = QTreeWidget()
        self._arbre.setColumnCount(4)
        self._arbre.setHeaderLabels(["Date", "Source", "Fait", "Détail"])
        self._arbre.setRootIsDecorated(False)
        self._arbre.setAlternatingRowColors(True)
        entete = self._arbre.header()
        entete.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        entete.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        entete.setSectionResizeMode(2, QHeaderView.Interactive)
        entete.setSectionResizeMode(3, QHeaderView.Stretch)
        self._arbre.setColumnWidth(2, 300)
        layout.addWidget(self._arbre, 1)

        self._compte = QLabel()
        self._compte.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(self._compte)

        # --- boutons ---
        boutons = QHBoxLayout()
        exporter = QPushButton("Exporter…")
        apply_button_style_to_widget(exporter, "primary")
        exporter.setToolTip("Écrit la liste filtrée dans un fichier texte ou CSV sur ce PC.")
        exporter.clicked.connect(self._exporter)
        boutons.addWidget(exporter)

        effacer = QPushButton("Effacer l'historique")
        apply_button_style_to_widget(effacer, "danger")
        effacer.clicked.connect(self._effacer)
        boutons.addWidget(effacer)
        boutons.addStretch(1)

        fermer = QPushButton("Fermer")
        apply_button_style_to_widget(fermer, "secondary")
        fermer.clicked.connect(self.accept)
        boutons.addWidget(fermer)
        layout.addLayout(boutons)

    # ------------------------------------------------------------- liste
    def _filtres_actifs(self) -> list[Evenement]:
        niveaux = [n for n, case in self._cases.items() if case.isChecked()]
        source = self._combo_source.currentData()
        jours = self._combo_periode.currentData() or 0
        depuis = datetime.now() - timedelta(days=jours) if jours else None
        return evts_mod.filtrer(
            self._evenements,
            niveaux=niveaux,
            sources=[source] if source else None,
            depuis=depuis,
        )

    def _remplir(self):
        retenus = self._filtres_actifs()
        self._arbre.clear()
        for evt in retenus:
            item = QTreeWidgetItem([
                evts_mod.date_lisible(evt.horodatage),
                evt.source,
                evt.titre,
                evt.detail,
            ])
            couleur = _NIVEAU_COLORS.get(evt.niveau)
            if couleur:
                item.setForeground(2, QColor(couleur))
            item.setToolTip(0, evts_mod.LIBELLES_NIVEAU.get(evt.niveau, evt.niveau))
            self._arbre.addTopLevelItem(item)
        total = len(self._evenements)
        self._compte.setText(
            f"{len(retenus)} événement(s) affiché(s) sur {total} enregistré(s)."
        )

    # ------------------------------------------------------------ actions
    def _exporter(self):
        retenus = self._filtres_actifs()
        if not retenus:
            show_error(self, "Rien à exporter",
                       "Aucun événement ne correspond aux filtres en cours.")
            return
        defaut = f"historique-{datetime.now().strftime('%d-%m-%Y')}.txt"
        chemin, filtre = QFileDialog.getSaveFileName(
            self, "Exporter l'historique", defaut,
            "Texte (*.txt);;CSV (*.csv)",
        )
        if not chemin:
            return
        csv_demande = chemin.lower().endswith(".csv") or "csv" in (filtre or "").lower()
        contenu = (evts_mod.exporter_csv(retenus) if csv_demande
                   else evts_mod.exporter_texte(retenus))
        try:
            with open(chemin, "w", encoding="utf-8-sig", newline="") as fh:
                fh.write(contenu)
        except OSError as exc:
            show_error(self, "Export impossible", str(exc))
            return
        journal.info(f"Historique exporté ({len(retenus)} événements) : {chemin}")

    def _effacer(self):
        if not confirm_action(
            self,
            "Effacer l'historique",
            "Effacer définitivement tous les événements enregistrés pour ce "
            "serveur ?\n\nSeul l'historique local est concerné : ni les "
            "sauvegardes, ni le serveur, ni le journal de la session ne sont "
            "touchés.",
            _ACTION_LOCALE,
            danger=True,
        ):
            return
        self._effacer_cb()
        self._evenements = []
        self._combo_source.blockSignals(True)
        self._combo_source.clear()
        self._combo_source.addItem("Toutes", "")
        self._combo_source.blockSignals(False)
        self._remplir()


# ============================================================================
#                            FENÊTRE PRINCIPALE
# ============================================================================

class _DynamicStack(QStackedWidget):
    """QStackedWidget dont le minimumSizeHint ne dépend que de la page active.

    Par défaut, QStackedWidget retourne le *maximum* des hints de toutes les
    pages, ce qui gonfle la hauteur minimale de la fenêtre même quand la page
    visible est légère.  Cette sous-classe ne tient compte que de la page
    affichée et déclenche updateGeometry() à chaque changement de page.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.currentChanged.connect(lambda _idx: self.updateGeometry())

    # -- hints basés uniquement sur la page visible --------------------------
    def minimumSizeHint(self):
        w = self.currentWidget()
        if w is not None:
            return w.minimumSizeHint()
        return super().minimumSizeHint()

    def sizeHint(self):
        w = self.currentWidget()
        if w is not None:
            return w.sizeHint()
        return super().sizeHint()


class _MenuBarDeplacable(QMenuBar):
    """Barre de menu qui sert aussi de zone de déplacement de la fenêtre.

    Fenêtre sans bordure système (`Qt.FramelessWindowHint`) oblige : plus de
    barre de titre native à saisir pour glisser ou double-cliquer. Un clic sur
    une zone vide (aucune action sous le curseur) démarre un déplacement natif
    Qt (`startSystemMove`), qui préserve l'aimantation aux bords de Windows.
    Un clic sur un menu garde son comportement normal.
    """

    def __init__(self, fenetre):
        super().__init__(fenetre)
        self._fenetre = fenetre

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.actionAt(event.pos()) is None:
            handle = self.window().windowHandle()
            if handle is not None:
                handle.startSystemMove()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton and self.actionAt(event.pos()) is None:
            self._fenetre._basculer_maximise()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _PoigneeRedim(QWidget):
    """Fine bande invisible qui redimensionne la fenêtre le long d'un bord.

    Remplace la bordure système perdue avec `Qt.FramelessWindowHint`.
    `startSystemResize` est l'API Qt native (pas un bricolage manuel) : elle
    garde le curseur et l'aimantation aux bords gérés par Windows.
    """

    def __init__(self, parent, edges, curseur):
        super().__init__(parent)
        self._edges = edges
        self.setCursor(curseur)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            handle = self.window().windowHandle()
            if handle is not None:
                handle.startSystemResize(self._edges)
                event.accept()
                return
        super().mousePressEvent(event)


class _BoutonIcone(QPushButton):
    """Petit bouton dont l'icône est dessinée à la main plutôt qu'en texte.

    Deux pièges évités avec du texte/emoji stylé en feuille de style Qt : les
    caractères « boîte à outils » (🗕🗖🗙) dont le rendu dépend de la police
    système (Segoe UI Emoji les rend parfois en couleur — le `color:` de la
    feuille de style n'a alors aucun effet — parfois pas du tout) ; et un
    simple caractère (le chevron `<` du repli de la barre latérale) resté
    invisible sans qu'aucune règle de style n'explique pourquoi (constaté le
    19-20/08/2026). Dessiner directement le trait/carré/croix/chevron avec
    `QPainter` élimine ces deux catégories de bug d'un coup : la couleur est
    fixée en code, jamais tributaire d'une cascade CSS ni d'une police.
    """

    def __init__(self, symbole: str, tooltip: str, callback, taille=(32, 28),
                 couleur: str | None = None, danger: bool = False,
                 fond_survol: str | None = None):
        super().__init__()
        self._symbole = symbole
        self._danger = danger
        self._couleur = couleur or COLORS["text_primary"]
        self.setFixedSize(*taille)
        self.setToolTip(tooltip)
        self.setCursor(Qt.PointingHandCursor)
        couleur_hover = fond_survol or (COLORS["danger"] if danger else COLORS["bg_hover"])
        self.setStyleSheet(
            "QPushButton { border:none; background:transparent; }"
            f"QPushButton:hover {{ background:{couleur_hover}; }}"
        )
        self.clicked.connect(callback)

    def definir_symbole(self, symbole: str):
        self._symbole = symbole
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        survol = self.underMouse()
        couleur = "white" if (survol and self._danger) else self._couleur
        painter.setPen(QPen(QColor(couleur), 1.4))
        cx, cy, t = self.width() / 2, self.height() / 2, 5.0
        if self._symbole == "reduire":
            painter.drawLine(QPointF(cx - t, cy), QPointF(cx + t, cy))
        elif self._symbole == "agrandir":
            painter.drawRect(QRectF(cx - t, cy - t, t * 2, t * 2))
        elif self._symbole == "restaurer":
            d = 2.0
            painter.drawRect(QRectF(cx - t + d, cy - t - d, t * 2 - d, t * 2 - d))
            painter.drawRect(QRectF(cx - t - d, cy - t + d, t * 2 - d, t * 2 - d))
        elif self._symbole == "fermer":
            painter.drawLine(QPointF(cx - t, cy - t), QPointF(cx + t, cy + t))
            painter.drawLine(QPointF(cx - t, cy + t), QPointF(cx + t, cy - t))
        elif self._symbole == "chevron_gauche":
            painter.drawLine(QPointF(cx + 3, cy - 6), QPointF(cx - 3, cy))
            painter.drawLine(QPointF(cx - 3, cy), QPointF(cx + 3, cy + 6))
        elif self._symbole == "chevron_droit":
            painter.drawLine(QPointF(cx - 3, cy - 6), QPointF(cx + 3, cy))
            painter.drawLine(QPointF(cx + 3, cy), QPointF(cx - 3, cy + 6))
        painter.end()


class MainWindow(QMainWindow):
    """Fenêtre principale : navigation, pages, statut SSH, journal."""

    # Largeurs de la barre latérale (brique navigation réductible).
    _SIDEBAR_LARGE = 200
    _SIDEBAR_SMALL = 56
    _SEUIL_SIDEBAR_COMPACTE = 980
    _SEUIL_JOURNAL_COMPACT = 620
    # Épaisseur des poignées de redimensionnement (fenêtre sans bordure système).
    _MARGE_REDIM = 6
    _RAYON_FENETRE = 10

    def __init__(self, ssh, config, fake: bool = False, vault=None):
        super().__init__()
        # Fenêtre sans barre de titre Windows : les boutons réduire/agrandir/
        # fermer sont recréés dans le coin de la barre de menu
        # (`_build_barre_titre_boutons`), le déplacement et le redimensionnement
        # via `_MenuBarDeplacable` et `_PoigneeRedim` ci-dessus.
        self.setWindowFlag(Qt.FramelessWindowHint, True)
        self._build_redim_grips()
        self._ssh = ssh
        self._config = config
        self._fake = fake
        self._vault = vault
        self._password_cache: str | None = None
        # Phrase de passe d'une clé SSH protégée, gardée en mémoire vive le
        # temps de la session (jamais écrite), par chemin de clé.
        self._phrase_cle_cache: dict[str, str] = {}
        # Refus d'authentification déjà signalé pour cette session (remis à
        # faux dès qu'une connexion aboutit) : sans ce garde, une reconnexion
        # automatique en boucle empilerait les fenêtres d'avertissement.
        self._auth_refus_signale = False
        # Heures (monotonic) des coupures rattrapées automatiquement.
        self._coupures_auto: list[float] = []
        # Rang du prochain essai de reconnexion automatique, None hors séquence.
        self._essai_reconnexion_auto: int | None = None
        self._echec_reseau = False      # le dernier échec est-il un simple « injoignable » ?
        self._pages: dict[str, QWidget] = {}
        self._page_defs: dict[str, PageDef] = {}
        self._loaded_page_ids: set[str] = set()
        self._nav_buttons: dict[str, QPushButton] = {}
        self._intitules_groupes: list[QLabel] = []
        self._nav_icons: dict[str, str] = {}
        self._nav_titles: dict[str, str] = {}
        # Pages conditionnelles dont l'entrée est actuellement cachée.
        self._pages_cachees: set[str] = set()
        # Numéro de la dernière relecture des pages conditionnelles.
        self._generation_pages_cond = 0
        self._ssh_state = "déconnecté"
        self._page_id_actuelle: str | None = None
        self._etat_ssh_trace = "déconnecté"   # suivi propre à l'historique (brique 24)
        self._settings = QSettings("GestionnaireServeur", "GestionnaireServeur")
        self._sidebar_reduite = bool(self._settings.value("sidebarReduite", False, type=bool))
        self._sidebar_compacte = self._sidebar_reduite
        self._evenements: list[Evenement] = []
        self._vignettes: dict[str, tuple[str, str]] = {}
        self._charger_evenements()

        self._update_title()
        self.resize(1080, 720)

        # Brique 44 : instancié ici (et non dans modules/sante.py) parce que
        # c'est `MainWindow` qui possède la connexion persistante et sait s'y
        # reconnecter (`request_connect`, qui résout host/port/user/clé et
        # réutilise `_password_cache` — voir sa docstring). La carte Santé ne
        # fait qu'appeler `lancer()` et afficher `progression`/`termine`.
        self._redemarrage_controleur = RedemarrageControleur(
            ssh=ssh,
            config=config,
            evenement=self.evenement,
            reconnecter=self.request_connect,
            fake=fake,
            parent_widget=self,
            phrase_cle=self._phrase_cle_verifiee,
        )

        # État du serveur rangé SUR le serveur (14/12/2026) : relu à chaque
        # connexion, renvoyé à chaque changement. Voir core/etat_serveur.py.
        self._etat_serveur_controleur = EtatServeurControleur(
            config=config,
            ssh=ssh,
            parent_widget=self,
            evenement=self.evenement,
            rafraichir_pages=self._rafraichir_apres_etat_serveur,
            quand_pret=lambda: self._rafraichir_apres_etat_serveur(False),
        )

        self._services = AppServices(
            ssh=ssh,
            config=config,
            journal=journal,
            set_status_chip=self._set_status_chip,
            open_page=self._open_page,
            page_exists=self._page_exists,
            vault=vault,
            evenement=self.evenement,
            redemarrage=self._redemarrage_controleur,
            reconnecter=self.reconnecter,
            ajouter_serveur=self.ajouter_serveur,
            reverifier_pages=lambda: self._maj_pages_conditionnelles(self._ssh_state),
            etat_serveur_lu_le=lambda: self._etat_serveur_controleur.lu_le,
            etat_serveur_pret=lambda: self._etat_serveur_controleur.pret,
        )

        self.setMenuBar(_MenuBarDeplacable(self))
        self._build_ui()
        self._build_menu()
        self._build_journal_dock()
        self._build_status_bar()
        self._build_shortcuts()
        self._restore_geometry()
        self._positionner_grips()

        ssh.state_changed.connect(self._update_ssh_chip)
        ssh.state_changed.connect(self._maybe_remember_password)
        ssh.state_changed.connect(self._semer_sudo_depuis_ssh)
        ssh.state_changed.connect(self._evenement_connexion)
        ssh.state_changed.connect(self._oublier_sudo_si_deconnecte)
        ssh.state_changed.connect(self._maj_voile_deconnecte)
        ssh.state_changed.connect(self._rearmer_avertissement_auth)
        ssh.state_changed.connect(self._precharger_pages_statut)
        ssh.state_changed.connect(self._maj_actions_connexion)
        ssh.state_changed.connect(self._maj_pages_conditionnelles)
        ssh.session_perdue.connect(self._sur_session_perdue)
        injoignable = getattr(ssh, "connexion_injoignable", None)
        if injoignable is not None:  # défensif, même motif que sudo_refuse
            injoignable.connect(self._sur_connexion_injoignable)
        ssh.state_changed.connect(self._suivre_reconnexion_auto)
        # « Surveiller le retour » se grise aussi pendant une séquence de
        # redémarrage (l'état SSH est alors « déconnecté »).
        self._redemarrage_controleur.progression.connect(self._maj_actions_connexion)
        self._redemarrage_controleur.termine.connect(self._maj_actions_connexion)
        refus = getattr(ssh, "sudo_refuse", None)
        if refus is not None:      # défensif : un socle plus ancien n'a pas ce signal
            refus.connect(self._sur_refus_sudo)
        auth_refus = getattr(ssh, "auth_refusee", None)
        if auth_refus is not None:  # défensif, même motif que sudo_refuse
            auth_refus.connect(self._sur_auth_refusee)
        cle_changee = getattr(ssh, "cle_hote_changee", None)
        if cle_changee is not None:  # défensif, même motif que sudo_refuse
            cle_changee.connect(self._sur_cle_hote_changee)
        cle_inconnue = getattr(ssh, "cle_hote_inconnue", None)
        if cle_inconnue is not None:  # défensif, même motif que sudo_refuse
            # Première connexion à un serveur : empreinte montrée, accord demandé
            # (relecture sécurité du 21/12/2026).
            ssh.demander_nouvelles_cles = True
            cle_inconnue.connect(self._sur_cle_hote_inconnue)
        journal.entry.connect(self._append_journal)
        self._update_ssh_chip("déconnecté")
        self._maj_voile_deconnecte("déconnecté")
        self._maj_actions_connexion()

    def _maj_actions_connexion(self, *_):
        """Active Se connecter / Déconnecter / Surveiller selon l'état SSH."""
        etat = self._ssh_state
        connecte = etat == "connecté"
        en_cours = etat == "connexion"
        controleur = getattr(self, "_redemarrage_controleur", None)
        redemarrage = bool(controleur is not None and controleur.en_cours())
        surveiller = not connecte and not en_cours and not redemarrage
        self._action_connecter.setEnabled(not connecte and not en_cours)
        self._action_deconnecter.setEnabled(connecte)
        self._action_surveiller.setEnabled(surveiller)
        self._voile_connecter_btn.setEnabled(not en_cours)
        self._voile_surveiller_btn.setEnabled(surveiller)

    # -------------------------------------------------- titre / géométrie
    def _update_title(self):
        """Titre « Gestionnaire Serveur — <nom du profil> » (+ simulation en --fake)."""
        nom = self._config.nom_profil_actif()
        title = "Gestionnaire Serveur"
        if nom:
            title += f" — {nom}"
        if self._fake:
            title += " (simulation)"
        self.setWindowTitle(title)

    def _restore_geometry(self):
        geometry = self._settings.value("geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        state = self._settings.value("windowState")
        if state is not None:
            self.restoreState(state)

        # Une géométrie enregistrée sur un grand écran peut devenir plus grande
        # que la surface disponible après passage sur un portable ou changement
        # de mise à l'échelle Windows. On conserve la position autant que
        # possible, mais jamais au prix de bords ou boutons hors écran.
        ecran = self.screen()
        if ecran is None or self.isMaximized() or self.isFullScreen():
            return
        disponible = ecran.availableGeometry()
        largeur = min(self.width(), disponible.width())
        hauteur = min(self.height(), disponible.height())
        x = min(max(self.x(), disponible.left()), disponible.right() - largeur + 1)
        y = min(max(self.y(), disponible.top()), disponible.bottom() - hauteur + 1)
        self.setGeometry(x, y, largeur, hauteur)

    def _gestes_en_cours(self) -> list[str]:
        """Gestes en cours qu'une fermeture couperait (relecture bêta lot 4, M1).

        Cherche dans toutes les pages ET leurs onglets (pages composites) les
        widgets qui exposent `geste_en_cours()`. Une page en erreur ne bloque
        jamais la fermeture.
        """
        gestes: list[str] = []
        for page in self._pages.values():
            candidats = [page, *page.findChildren(QWidget)]
            for widget in candidats:
                lire = getattr(widget, "geste_en_cours", None)
                if not callable(lire):
                    continue
                try:
                    libelle = str(lire() or "")
                except Exception:  # noqa: BLE001
                    continue
                if libelle and libelle not in gestes:
                    gestes.append(libelle)
        return gestes

    def closeEvent(self, event):
        """Fermeture : mémorise la géométrie puis coupe les tunnels SSH.

        Les deux étapes sont indépendantes et chacune protégée : un échec de la
        persistance ne doit pas empêcher l'arrêt des tunnels, et inversement.

        Une page (ou un onglet) qui mène une opération qu'on ne coupe pas sans
        dommage l'annonce par `geste_en_cours()` : une seule question les réunit
        toutes, la même qu'à « Changer de serveur » ; « Non » annule la fermeture.
        """
        gestes = self._gestes_en_cours()
        if gestes and QMessageBox.question(
            self, "Opération en cours",
            "Fermer maintenant couperait :\n\n"
            + "\n".join(f"  • {g}" for g in gestes)
            + "\n\nAttendez la fin de l'opération, sauf si vous savez ce que vous "
            "faites. Fermer quand même ?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            event.ignore()
            return
        try:
            self._settings.setValue("geometry", self.saveGeometry())
            self._settings.setValue("windowState", self.saveState())
        except Exception:  # noqa: BLE001 — la persistance de la fenêtre n'est jamais bloquante
            pass
        # Certaines pages possèdent des connexions/flux SSH dédiés, distincts
        # du service principal attendu par main.py après la boucle Qt. Elles
        # doivent les joindre ici, tant que leurs objets sont encore vivants.
        for page in self._pages.values():
            fermer = getattr(page, "fermer_services", None)
            if callable(fermer):
                try:
                    fermer()
                except Exception:  # noqa: BLE001 — une page ne bloque jamais la fermeture
                    pass
        if hasattr(self._services.ssh, "stop_all_tunnels"):
            try:
                self._services.ssh.stop_all_tunnels()
            except Exception:  # noqa: BLE001
                pass
        super().closeEvent(event)

    # ------------------------------------------ fenêtre sans bordure système
    def _build_redim_grips(self):
        """Huit poignées invisibles (4 bords + 4 coins) autour de la fenêtre.

        `Qt.FramelessWindowHint` fait perdre la bordure de redimensionnement
        native de Windows : ces poignées la recréent via `startSystemResize`
        (voir `_PoigneeRedim`). Positionnées explicitement dans
        `_positionner_grips`, pas par un layout : elles doivent flotter
        au-dessus de tout (sidebar, barre de menu, pages).
        """
        Edge = Qt.Edge
        definitions = {
            "haut": (Edge.TopEdge, Qt.SizeVerCursor),
            "bas": (Edge.BottomEdge, Qt.SizeVerCursor),
            "gauche": (Edge.LeftEdge, Qt.SizeHorCursor),
            "droite": (Edge.RightEdge, Qt.SizeHorCursor),
            "haut_gauche": (Edge.TopEdge | Edge.LeftEdge, Qt.SizeFDiagCursor),
            "bas_droite": (Edge.BottomEdge | Edge.RightEdge, Qt.SizeFDiagCursor),
            "haut_droite": (Edge.TopEdge | Edge.RightEdge, Qt.SizeBDiagCursor),
            "bas_gauche": (Edge.BottomEdge | Edge.LeftEdge, Qt.SizeBDiagCursor),
        }
        self._grips: dict[str, _PoigneeRedim] = {
            nom: _PoigneeRedim(self, edges, curseur)
            for nom, (edges, curseur) in definitions.items()
        }

    def _positionner_grips(self):
        m = self._MARGE_REDIM
        w, h = self.width(), self.height()
        self._grips["haut"].setGeometry(m, 0, max(0, w - 2 * m), m)
        self._grips["bas"].setGeometry(m, h - m, max(0, w - 2 * m), m)
        self._grips["gauche"].setGeometry(0, m, m, max(0, h - 2 * m))
        self._grips["droite"].setGeometry(w - m, m, m, max(0, h - 2 * m))
        self._grips["haut_gauche"].setGeometry(0, 0, m, m)
        self._grips["haut_droite"].setGeometry(w - m, 0, m, m)
        self._grips["bas_gauche"].setGeometry(0, h - m, m, m)
        self._grips["bas_droite"].setGeometry(w - m, h - m, m, m)
        for grip in self._grips.values():
            grip.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._actualiser_mode_compact()
        self._positionner_grips()
        self._appliquer_forme_fenetre()

    def showEvent(self, event):
        super().showEvent(event)
        self._actualiser_journal_compact()
        self._appliquer_forme_fenetre()

    def _appliquer_forme_fenetre(self):
        """Petit arrondi en mode fenêtré, rectangle exact en plein écran."""
        maximisee = self.isMaximized() or self.isFullScreen()
        self._appliquer_arrondi_windows(not maximisee)
        if maximisee:
            self.clearMask()
            return
        chemin = QPainterPath()
        chemin.addRoundedRect(
            QRectF(self.rect()).adjusted(0, 0, -1, -1),
            self._RAYON_FENETRE,
            self._RAYON_FENETRE,
        )
        self.setMask(QRegion(chemin.toFillPolygon().toPolygon()))

    def _appliquer_arrondi_windows(self, actif: bool):
        """Demande aussi le petit arrondi natif DWM sur Windows 11.

        Le masque ci-dessus reste le repli Windows 10 et Qt ; DWM apporte une
        arête anticrénelée lorsque le système sait la composer.
        """
        if platform.system() != "Windows":
            return
        try:
            import ctypes

            DWMWA_WINDOW_CORNER_PREFERENCE = 33
            DWMWCP_DONOTROUND = 1
            DWMWCP_ROUNDSMALL = 3
            preference = ctypes.c_int(
                DWMWCP_ROUNDSMALL if actif else DWMWCP_DONOTROUND
            )
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                int(self.winId()),
                DWMWA_WINDOW_CORNER_PREFERENCE,
                ctypes.byref(preference),
                ctypes.sizeof(preference),
            )
        except (AttributeError, OSError):
            pass

    def changeEvent(self, event):
        # Icône agrandir/restaurer à jour, y compris après un double-clic sur
        # la barre de menu ou une bascule via la barre des tâches Windows.
        if event.type() == QEvent.WindowStateChange and hasattr(self, "_btn_agrandir"):
            maximisee = self.isMaximized()
            self._btn_agrandir.definir_symbole("restaurer" if maximisee else "agrandir")
            self._btn_agrandir.setToolTip("Restaurer" if maximisee else "Agrandir")
            # Windows finalise la géométrie après WindowStateChange.
            QTimer.singleShot(0, self._appliquer_forme_fenetre)
        super().changeEvent(event)

    def _basculer_maximise(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _build_barre_titre_boutons(self, menubar: QMenuBar):
        """Boutons réduire/agrandir/fermer, en remplacement de la barre système.

        Le conteneur est gardé sur `self` (`_corner_boutons`) : `setCornerWidget`
        le reparente côté C++, mais sans référence Python qui dure, le ramasse-
        miettes peut le détruire — et avec lui ses enfants, les trois boutons
        (constaté le 20/08/2026 : « libshiboken: Internal C++ object already
        deleted » au premier changement d'état de la fenêtre).
        """
        self._corner_boutons = QWidget()
        ligne = QHBoxLayout(self._corner_boutons)
        ligne.setContentsMargins(0, 0, 4, 0)
        ligne.setSpacing(2)

        self._btn_reduire = _BoutonIcone("reduire", "Réduire", self.showMinimized)
        self._btn_agrandir = _BoutonIcone("agrandir", "Agrandir", self._basculer_maximise)
        self._btn_fermer = _BoutonIcone("fermer", "Fermer", self.close, danger=True)

        # Recherche de page (Ctrl + K), juste avant les boutons de fenêtre.
        self._recherche_pages = QLineEdit()
        self._recherche_pages.setPlaceholderText("Rechercher une page…   Ctrl+K")
        self._recherche_pages.setClearButtonEnabled(True)
        self._recherche_pages.setFixedWidth(300)
        self._recherche_pages.setToolTip("Aller à une page : tapez son nom ou un mot comme « backup »")
        self._recherche_modele = QStringListModel(self._recherche_pages)
        self._recherche_completer = QCompleter(self._recherche_modele, self._recherche_pages)
        # Le filtrage (sans accent, avec mots-clés) est fait par `chercher_pages` :
        # le completer se contente d'afficher la liste déjà filtrée.
        self._recherche_completer.setCompletionMode(QCompleter.UnfilteredPopupCompletion)
        self._recherche_completer.setWidget(self._recherche_pages)
        self._recherche_completer.activated[str].connect(self._aller_a_page_cherchee)
        self._recherche_pages.textEdited.connect(self._filtrer_recherche_pages)
        self._recherche_pages.returnPressed.connect(self._valider_recherche_pages)
        ligne.addWidget(self._recherche_pages)
        ligne.addSpacing(common_styles.GAP)

        for bouton in (self._btn_reduire, self._btn_agrandir, self._btn_fermer):
            ligne.addWidget(bouton)
        menubar.setCornerWidget(self._corner_boutons, Qt.TopRightCorner)

    def _build_barre_titre_marque(self, menubar: QMenuBar):
        """Logo + nom de l'appli à gauche de la barre de titre, avant les menus.

        Même précaution que `_corner_boutons` : référence gardée sur `self`.
        """
        self._corner_marque = QWidget()
        ligne = QHBoxLayout(self._corner_marque)
        ligne.setContentsMargins(common_styles.PAD_V + 4, 0, common_styles.GAP, 0)
        ligne.setSpacing(common_styles.PAD_V + 2)
        pm = logo_pixmap(18, self.devicePixelRatioF())
        if pm is not None:
            logo = QLabel()
            logo.setPixmap(pm)
            ligne.addWidget(logo)
        nom = QLabel("Gestionnaire Serveur")
        nom.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-weight:600; "
            f"font-size:{common_styles.FONT_PT_SM}px; background:transparent;"
        )
        ligne.addWidget(nom)
        menubar.setCornerWidget(self._corner_marque, Qt.TopLeftCorner)

    # ------------------------------------------------ recherche de page
    def _titres_navigation(self) -> dict[str, str]:
        """page_id → titre, dans l'ordre de la barre latérale."""
        return {pid: self._nav_titles[pid] for pid in self._nav_buttons
                if pid not in self._pages_cachees}

    def _filtrer_recherche_pages(self, texte: str):
        titres = self._titres_navigation()
        self._recherche_modele.setStringList(
            [titres[pid] for pid in chercher_pages(texte, titres)]
        )
        if self._recherche_modele.rowCount():
            self._recherche_completer.complete()
        else:
            self._recherche_completer.popup().hide()

    def _aller_a_page_cherchee(self, titre: str):
        for pid, t in self._titres_navigation().items():
            if t == titre:
                self._select_page(pid)
                break
        # Différé : le completer réécrit le champ juste après ce signal.
        QTimer.singleShot(0, self._recherche_pages.clear)
        QTimer.singleShot(0, self._recherche_pages.clearFocus)

    def _valider_recherche_pages(self):
        """Entrée : ouvre la première page trouvée."""
        if self._recherche_completer.popup().isVisible():
            return  # l'élément choisi dans la liste passe par `activated`
        titres = self._titres_navigation()
        trouvees = chercher_pages(self._recherche_pages.text(), titres)
        if trouvees:
            self._aller_a_page_cherchee(titres[trouvees[0]])

    def _focus_recherche_pages(self):
        self._recherche_pages.setFocus(Qt.ShortcutFocusReason)
        self._recherche_pages.selectAll()

    # ---------------------------------------------------- raccourcis clavier
    def _build_shortcuts(self):
        refresh_sc = QShortcut(QKeySequence("F5"), self)
        refresh_sc.activated.connect(self._refresh_current_page)
        recherche_sc = QShortcut(QKeySequence("Ctrl+K"), self)
        recherche_sc.activated.connect(self._focus_recherche_pages)

    def _refresh_current_page(self):
        """F5 : rafraîchit la page courante si elle expose `refresh()` (contrat)."""
        widget = self._stack.currentWidget()
        refresh = getattr(widget, "refresh", None)
        if callable(refresh):
            refresh()

    # -------------------------------------------------------------- UI
    def _build_ui(self):
        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Barre latérale : en-tête fixe (titre + sélecteur de serveur), puis
        # zone de navigation défilante — la liste des pages (13 entrées) ne
        # tient plus dans la hauteur dès que la fenêtre est réduite.
        self._sidebar = QWidget()
        self._sidebar.setFixedWidth(self._SIDEBAR_LARGE)
        # Sélecteur par objectName : un `background:` sans sélecteur se
        # propageait à TOUS les enfants (dont le sélecteur de serveur, rendu
        # bleu sur bleu en thème clair).
        self._sidebar.setObjectName("barreLaterale")
        self._sidebar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._sidebar.setStyleSheet(
            f"#barreLaterale {{ background:{COLORS['sidebar_bg']}; "
            f"border-right:1px solid {COLORS['border']}; }}"
        )
        sidebar_layout = QVBoxLayout(self._sidebar)
        sidebar_layout.setContentsMargins(0, 0, 0, 0)
        sidebar_layout.setSpacing(0)

        # Réduit la barre latérale à une fine colonne d'icônes (icônes + info-
        # bulles), pour regagner de la place sur un petit écran. Icône dessinée
        # (comme les boutons de fenêtre) plutôt qu'un caractère « < » stylé :
        # ce dernier restait invisible sans raison identifiée dans la cascade
        # CSS (constaté le 20/08/2026) — `QPainter` élimine toute ambiguïté.
        self._sidebar_toggle_btn = _BoutonIcone(
            "chevron_gauche", "Réduire le menu", self._basculer_sidebar,
            taille=(24, 24), couleur=COLORS["text_secondary"],
            fond_survol=COLORS["sidebar_hover"],
        )

        # Sélecteur de serveur (brique 16) : bascule d'un profil à l'autre, plus
        # une entrée qui ouvre la gestion des serveurs.
        self._server_combo = SafeComboBox()
        self._server_combo.setToolTip("Serveur piloté par l'application")
        self._server_combo.activated.connect(self._on_server_choice)

        header = QWidget()
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(8, 10, 8, 2)
        header_layout.setSpacing(6)
        # Une seule ligne : sélecteur de serveur + bouton de repli. Le nom de
        # l'appli vit dans la barre de titre ; gagner cette hauteur laisse
        # toute la navigation visible sur un écran 13 pouces.
        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(0, 0, 0, 0)
        brand_row.setSpacing(4)
        brand_row.addWidget(self._server_combo, 1)
        brand_row.addWidget(self._sidebar_toggle_btn)
        header_layout.addLayout(brand_row)
        sidebar_layout.addWidget(header)

        nav_scroll = QScrollArea()
        nav_scroll.setWidgetResizable(True)
        nav_scroll.setStyleSheet(
            "QScrollArea { border: none; background: transparent; }"
            "QScrollArea > QWidget > QWidget { background: transparent; }"
        )
        nav_container = QWidget()
        side_layout = QVBoxLayout(nav_container)
        side_layout.setContentsMargins(8, 0, 8, 16)
        side_layout.setSpacing(1)
        side_layout.addStretch(1)
        nav_scroll.setWidget(nav_container)
        sidebar_layout.addWidget(nav_scroll, 1)

        self._side_layout = side_layout
        self._sync_server_combo()

        self._stack = _DynamicStack()
        stack_container, self._voile_deconnecte = poser_voile(self._stack)
        # Ce que l'Accueil offrait hors connexion, directement sur le voile :
        # se connecter, ou attendre le retour du serveur après un redémarrage.
        boutons_voile = QWidget()
        boutons_voile.setStyleSheet("background:transparent;")
        rangee_voile = QHBoxLayout(boutons_voile)
        rangee_voile.setContentsMargins(0, 8, 0, 0)
        rangee_voile.setSpacing(8)
        rangee_voile.addStretch(1)
        self._voile_connecter_btn = QPushButton("Se connecter")
        apply_button_style_to_widget(self._voile_connecter_btn, "primary")
        self._voile_connecter_btn.clicked.connect(self.request_connect)
        rangee_voile.addWidget(self._voile_connecter_btn)
        self._voile_surveiller_btn = QPushButton("Surveiller le retour")
        apply_button_style_to_widget(self._voile_surveiller_btn, "secondary")
        self._voile_surveiller_btn.setToolTip(
            "Relance pendant 5 minutes les sondes SSH et Dropbear, sans "
            "envoyer de nouvelle commande de redémarrage"
        )
        self._voile_surveiller_btn.clicked.connect(self.request_surveillance_retour)
        rangee_voile.addWidget(self._voile_surveiller_btn)
        rangee_voile.addStretch(1)
        self._voile_deconnecte.layout().addWidget(boutons_voile)
        # La rangée de boutons élargit la colonne : recentrer le message.
        for message in self._voile_deconnecte.findChildren(QLabel):
            message.setAlignment(Qt.AlignCenter)

        root.addWidget(self._sidebar)
        root.addWidget(stack_container, 1)
        self.setCentralWidget(central)

        self._load_pages()
        self._appliquer_etat_sidebar()

    def _load_pages(self):
        pages = self._discover_pages()
        # Enregistrer d'abord toute la navigation. Les pages métier sont ensuite
        # construites à leur première ouverture ; seul l'Accueil est indispensable
        # pour rendre la fenêtre immédiatement utilisable.
        for page_def in pages:
            self._page_defs[page_def.page_id] = page_def
            placeholder = QWidget()
            self._pages[page_def.page_id] = placeholder
            self._stack.addWidget(placeholder)
        # Boutons de navigation rangés par groupe, chaque groupe sous son intitulé.
        for nom_groupe, pids in ordre_navigation([p.page_id for p in pages]):
            self._ajouter_intitule_groupe(nom_groupe)
            for pid in pids:
                self._add_nav_button(self._page_defs[pid])
        if pages:
            # Le tableau de bord ouvre l'appli ; à défaut, la première page.
            premiere = "dashboard" if "dashboard" in self._page_defs else pages[0].page_id
            self._ensure_page_loaded(premiere)
            self._select_page(premiere, proposer=False)
        # Bascule de serveur déjà connectée : relire les pages conditionnelles.
        if getattr(self, "_ssh_state", "") == "connecté":
            self._maj_pages_conditionnelles("connecté")

    def _ensure_page_loaded(self, page_id: str) -> QWidget | None:
        if page_id in self._loaded_page_ids:
            return self._pages.get(page_id)
        page_def = self._page_defs.get(page_id)
        placeholder = self._pages.get(page_id)
        if page_def is None or placeholder is None:
            return None
        index = self._stack.indexOf(placeholder)
        try:
            widget = page_def.factory(self._services)
        except Exception as exc:  # noqa: BLE001 — une page ne bloque plus toute l'appli
            journal.err(f"Page {page_id} impossible à ouvrir : {exc}")
            widget = QLabel(f"Cette page n'a pas pu être ouverte.\n\n{exc}")
            widget.setAlignment(Qt.AlignCenter)
            widget.setWordWrap(True)
        self._stack.removeWidget(placeholder)
        placeholder.deleteLater()
        self._stack.insertWidget(index, widget)
        self._pages[page_id] = widget
        self._loaded_page_ids.add(page_id)
        if page_id == "dashboard":
            self._brancher_tableau_de_bord(widget)
        elif page_id == "stockage":
            self._brancher_page_stockage(widget)
        return widget

    def _brancher_page_stockage(self, page):
        """La page Stockage reçoit la partie santé du tableau de bord (état
        physique des disques, cartes d'espace et de ménage) : une seule
        lecture, un seul verdict, et chaque disque décrit à un seul endroit."""
        brancher = getattr(page, "brancher_sante", None)
        if not callable(brancher) or "dashboard" not in self._page_defs:
            return
        tableau = self._ensure_page_loaded("dashboard")
        brancher(getattr(tableau, "sante", None))

    def _brancher_tableau_de_bord(self, page):
        """Le tableau de bord tient le rôle de l'ancien Accueil : il reçoit les
        vignettes de statut des autres pages et les derniers événements."""
        brancher = getattr(page, "brancher_historique", None)
        if callable(brancher):
            brancher(self._ouvrir_historique)
        self._pousser_vignettes()
        self._rafraichir_evenements()

    # Pages dont les chips d'accueil (`set_status_chip`) ne se calculent QU'À
    # L'OUVERTURE (briques 06/41 pour « sante », 37 pour « sauvegardes ») :
    # sans ce préchargement, l'Accueil reste vide de toute vignette jusqu'à ce
    # que l'utilisateur clique lui-même dans ces pages (constaté le
    # 12/09/2026). `_ensure_page_loaded` construit sans changer la page
    # affichée — aucun effet visuel, juste le calcul des chips en arrière-plan.
    # Le tableau de bord porte désormais les cartes de l'ancienne page Santé.
    _PAGES_STATUT_ACCUEIL = ("dashboard", "sauvegardes")

    def _precharger_pages_statut(self, state: str):
        if state != "connecté":
            return
        for page_id in self._PAGES_STATUT_ACCUEIL:
            if page_id not in self._page_defs:
                continue
            deja_chargee = page_id in self._loaded_page_ids
            widget = self._ensure_page_loaded(page_id)
            if deja_chargee:
                continue  # déjà abonnée à state_changed : se rafraîchit seule
            # `_ensure_page_loaded` ne rend pas la page visible : son
            # `showEvent` (qui déclenche d'habitude `refresh()`) ne se
            # produit donc jamais ici — on l'appelle nous-même une fois.
            methode = getattr(widget, "refresh", None)
            if callable(methode):
                methode()

    def _discover_pages(self) -> list[PageDef]:
        # Plus de page Accueil (fondue dans le Tableau de bord le 22/11/2026) :
        # la Vue d'ensemble ouvre l'appli, voir `_load_pages`.
        pages = []
        for module_id in MODULE_IDS:
            try:
                module = importlib.import_module(f"modules.{module_id}")
            except ModuleNotFoundError:
                continue  # module pas encore écrit → ignoré silencieusement
            except Exception as exc:  # noqa: BLE001
                journal.err(f"Module {module_id} illisible : {exc}")
                continue
            get_page = getattr(module, "get_page", None)
            if get_page is None:
                continue
            try:
                page_def = get_page()
            except Exception as exc:  # noqa: BLE001
                journal.err(f"Module {module_id} : get_page a échoué ({exc})")
                continue
            pages.append(page_def)
        pages.sort(key=lambda page: page.order)
        return pages

    def _rebuild_pages(self):
        """Détruit puis recrée toutes les pages (bascule de serveur).

        Même mécanique qu'au démarrage : chaque page relit la config du profil
        désormais actif à sa construction, donc aucun module métier n'a à savoir
        qu'un profil existe.
        """
        for button in self._nav_buttons.values():
            self._side_layout.removeWidget(button)
            button.setParent(None)
            button.deleteLater()
        self._nav_buttons.clear()
        self._pages_cachees.clear()
        for intitule in self._intitules_groupes:
            self._side_layout.removeWidget(intitule)
            intitule.setParent(None)
            intitule.deleteLater()
        self._intitules_groupes.clear()
        for widget in self._pages.values():
            self._stack.removeWidget(widget)
            widget.setParent(None)
            widget.deleteLater()
        self._pages.clear()
        self._page_defs.clear()
        self._loaded_page_ids.clear()
        # Autre serveur : les vignettes de l'ancien n'ont plus de sens.
        self._vignettes = {}
        self._load_pages()

    def _rafraichir_apres_etat_serveur(self, reseau: bool = True):
        """Réglages du serveur relus et différents de la copie locale : les
        pages déjà ouvertes se mettent à jour.

        1. Toute page (onglets des pages composites compris) qui garde des
           données du profil EN MÉMOIRE les relit (`recharger_donnees_locales`) :
           sinon son prochain enregistrement réécrirait l'ancienne version,
           aussitôt renvoyée au serveur (relecture du 14/12/2026).
        2. `refresh()` (lectures sur le serveur) seulement si des réglages ont
           changé : les pages ont déjà lancé les leurs à la connexion.

        JAMAIS de reconstruction ici (constaté le 14/12/2026) : la connexion
        est ouverte et les pages ont déjà lancé leurs lectures ; détruire les
        widgets fait arriver ces réponses sur des objets supprimés. Les pages
        pas encore ouvertes, elles, se construiront avec les bonnes valeurs.
        """
        for page_id in list(self._loaded_page_ids):
            widget = self._pages.get(page_id)
            if widget is None:
                continue
            for cible in [widget, *widget.findChildren(QWidget)]:
                recharger = getattr(cible, "recharger_donnees_locales", None)
                if callable(recharger):
                    try:
                        recharger()
                    except Exception as exc:  # noqa: BLE001 - une page ne bloque pas les autres
                        journal.err(f"Page {page_id} : données locales non relues : {exc}")
            if not reseau:
                continue
            methode = getattr(widget, "refresh", None)
            if callable(methode):
                try:
                    methode()
                except Exception as exc:  # noqa: BLE001 - une page ne bloque pas les autres
                    journal.err(f"Page {page_id} non rafraîchie : {exc}")

    def _ajouter_intitule_groupe(self, nom: str):
        """Intitulé discret d'un groupe de navigation (masqué en barre réduite)."""
        intitule = QLabel(nom)
        intitule.setStyleSheet(
            f"color:{COLORS['text_light']}; font-size:{common_styles.FONT_PT_SM - 2}px; "
            f"font-weight:600; letter-spacing:0.4px; background:transparent; "
            f"padding:{common_styles.GAP}px {common_styles.PAD_V + 4}px 2px;"
        )
        # Ajout au layout AVANT de régler la visibilité (règle de parentage).
        self._side_layout.insertWidget(self._side_layout.count() - 1, intitule)
        intitule.setVisible(not self._sidebar_compacte)
        self._intitules_groupes.append(intitule)

    def _add_nav_button(self, page_def: PageDef):
        button = QPushButton()
        button.setCheckable(True)
        button.setCursor(Qt.PointingHandCursor)
        button.setStyleSheet(self._nav_button_style(False))
        button.clicked.connect(lambda _=False, pid=page_def.page_id: self._select_page(pid))
        # Insérer avant le stretch final.
        self._side_layout.insertWidget(self._side_layout.count() - 1, button)
        self._nav_buttons[page_def.page_id] = button
        self._nav_icons[page_def.page_id] = _PAGE_ICONS.get(page_def.page_id, "•")
        self._nav_titles[page_def.page_id] = page_def.title
        self._appliquer_texte_bouton(page_def.page_id)
        if page_def.visible_si:
            # Déjà dans le layout (règle de parentage) : on peut le cacher.
            button.setVisible(False)
            self._pages_cachees.add(page_def.page_id)

    def _maj_pages_conditionnelles(self, state: str):
        """Montre ou cache les pages conditionnelles (`PageDef.visible_si`).

        Connecté : une lecture par page, sans sudo, jamais bloquante ; la
        réponse n'est appliquée que si la connexion n'a pas changé entre-temps
        (numéro de génération : après un changement rapide de serveur, la
        réponse de l'ancien est ignorée).
        Sinon : toutes cachées (une page conditionnelle n'a pas de sens sans
        le serveur qui la justifie)."""
        self._generation_pages_cond += 1
        generation = self._generation_pages_cond
        for page_id, page_def in self._page_defs.items():
            if not page_def.visible_si or page_id not in self._nav_buttons:
                continue
            if state != "connecté":
                self._montrer_page_conditionnelle(page_id, False)
                continue
            ssh = self._services.ssh
            ssh.run_async(
                page_def.visible_si,
                lambda res, pid=page_id, g=generation: self._sur_page_conditionnelle(
                    pid, g, res.exit_code == 0),
            )

    def _sur_page_conditionnelle(self, page_id: str, generation: int, visible: bool):
        if generation != self._generation_pages_cond or self._ssh_state != "connecté":
            return   # réponse d'une connexion précédente
        # Le serveur dit « pas de coffre ici » : si on est justement sur la
        # page, on la quitte (sinon elle resterait à l'écran sans bouton).
        self._montrer_page_conditionnelle(page_id, visible, quitter_si_affichee=True)

    def _montrer_page_conditionnelle(self, page_id: str, visible: bool,
                                     quitter_si_affichee: bool = False):
        bouton = self._nav_buttons.get(page_id)
        if bouton is None:
            return   # pages reconstruites entre la lecture et sa réponse
        bouton.setVisible(visible)
        if visible:
            self._pages_cachees.discard(page_id)
        else:
            self._pages_cachees.add(page_id)
            # Une simple coupure ne fait pas quitter la page (son voile gris
            # suffit) ; seul un serveur connecté qui n'a pas de quoi la montrer.
            if quitter_si_affichee and getattr(self, "_page_id_actuelle", None) == page_id:
                self._select_page("dashboard", proposer=False)

    def _appliquer_texte_bouton(self, page_id: str):
        """Icône seule (+ tooltip) en barre réduite, icône + libellé sinon.

        Icône SVG teintée en blanc si `assets/icons/<page_id>.svg` existe ;
        sinon repli sur l'emoji préfixant le libellé (comportement d'origine).
        """
        button = self._nav_buttons[page_id]
        emoji_txt = self._nav_icons[page_id]
        titre = self._nav_titles[page_id]
        a_icone = a_svg(page_id)
        if a_icone:
            # Icône discrète au repos, couleur d'accent sur l'entrée active.
            teinte = COLORS["primary"] if button.isChecked() else COLORS["text_secondary"]
            button.setIcon(icone(page_id, teinte, 40))
            button.setIconSize(QSize(18, 18))
        if self._sidebar_compacte:
            button.setText("" if a_icone else emoji_txt)
            button.setToolTip(titre)
        else:
            # « && » : un « & » seul serait lu comme raccourci clavier par
            # QPushButton (« Installation & guides » s'affichait « Installation _guides »).
            titre_affiche = titre.replace("&", "&&")
            button.setText(titre_affiche if a_icone else f"{emoji_txt}  {titre_affiche}")
            button.setToolTip("")
        button.setStyleSheet(self._nav_button_style(button.isChecked()))

    def _basculer_sidebar(self):
        """Bouton flèche de l'en-tête : plie/déplie la barre latérale."""
        self._sidebar_reduite = not self._sidebar_reduite
        self._settings.setValue("sidebarReduite", self._sidebar_reduite)
        self._appliquer_etat_sidebar()

    def _actualiser_mode_compact(self):
        """Replie temporairement la navigation quand la largeur manque."""
        self._actualiser_journal_compact()
        compacte = self._sidebar_reduite or self.width() < self._SEUIL_SIDEBAR_COMPACTE
        if compacte == self._sidebar_compacte:
            return
        self._sidebar_compacte = compacte
        if hasattr(self, "_sidebar"):
            self._appliquer_etat_sidebar()

    def _appliquer_etat_sidebar(self):
        reduction_auto = self.width() < self._SEUIL_SIDEBAR_COMPACTE
        reduite = self._sidebar_reduite or reduction_auto
        self._sidebar_compacte = reduite
        self._sidebar.setFixedWidth(self._SIDEBAR_SMALL if reduite else self._SIDEBAR_LARGE)
        self._server_combo.setVisible(not reduite)
        self._sidebar_toggle_btn.definir_symbole(
            "chevron_droit" if reduite else "chevron_gauche"
        )
        self._sidebar_toggle_btn.setEnabled(not reduction_auto)
        self._sidebar_toggle_btn.setToolTip(
            "Menu réduit automatiquement sur cet écran"
            if reduction_auto
            else ("Déplier le menu" if reduite else "Réduire le menu")
        )
        for page_id in self._nav_buttons:
            self._appliquer_texte_bouton(page_id)
        for intitule in self._intitules_groupes:
            intitule.setVisible(not reduite)

    def _actualiser_journal_compact(self):
        """Libère la hauteur sur petit écran sans perdre le choix de l'utilisateur."""
        if not hasattr(self, "_journal_dock"):
            return
        compacte = self.height() < self._SEUIL_JOURNAL_COMPACT
        if compacte and not self._journal_masque_compact:
            # `isVisible()` et l'action de bascule valent encore faux pendant
            # le premier showEvent, puisque leur fenêtre parente n'est pas
            # totalement affichée. `isHidden()` reflète en revanche le choix
            # explicite restauré par QMainWindow.restoreState().
            self._journal_visible_avant_compact = not self._journal_dock.isHidden()
            if self._journal_visible_avant_compact:
                self._journal_dock.hide()
            self._journal_masque_compact = True
        elif not compacte and self._journal_masque_compact:
            if self._journal_visible_avant_compact:
                self._journal_dock.show()
            self._journal_masque_compact = False

    def _nav_button_style(self, active: bool) -> str:
        bg = COLORS["sidebar_active"] if active else "transparent"
        # Barre réduite : icône seule, centrée plutôt que collée à gauche.
        align = "center" if self._sidebar_compacte else "left"
        padding = "6px 0" if self._sidebar_compacte else "5px 10px"
        # Trait d'accent à gauche sur l'entrée active (repère Windows 11) ;
        # transparent sinon, pour que le texte ne se décale pas au changement.
        liseré = COLORS["primary"] if active else "transparent"
        return (
            f"QPushButton {{ color:{COLORS['text_primary']}; text-align:{align}; "
            f"padding:{padding}; border:none; border-left:3px solid {liseré}; "
            f"border-radius:{common_styles.RADIUS_SM}px; background:{bg}; "
            f"font-size:{common_styles.FONT_PT_SM}px; "
            f"font-family:{common_styles.UI_FONT_STACK}; "
            f"font-weight:{'600' if active else '400'}; }}"
            f"QPushButton:hover {{ background:{COLORS['sidebar_hover'] if not active else bg}; }}"
        )

    def _select_page(self, page_id: str, proposer: bool = True) -> bool:
        # `proposer=False` : page ouverte par l'appli elle-même (lancement),
        # pas par un clic — aucune question avant que la fenêtre ne s'affiche.
        if proposer:
            self._proposer_connexion(page_id)
        widget = self._ensure_page_loaded(page_id)
        if widget is None:
            return False
        self._stack.setCurrentWidget(widget)
        for pid, button in self._nav_buttons.items():
            button.setChecked(pid == page_id)
            # Style ET teinte de l'icône suivent l'état actif.
            self._appliquer_texte_bouton(pid)
        self._page_id_actuelle = page_id
        self._maj_voile_deconnecte()
        return True

    def _proposer_connexion(self, page_id: str) -> None:
        """Propose la connexion avant d'ouvrir une page qui exige le serveur.

        Une connexion déjà en cours autorise la navigation : le voile reste
        visible quelques instants puis disparaît au signal « connecté ».
        Répondre « Non » n'empêche jamais d'ouvrir la page : son voile gris
        permet tout de même de découvrir son interface hors connexion.
        """
        if page_id in _PAGES_SANS_CONNEXION:
            return
        if self._ssh_state in {"connecté", "connexion"}:
            return

        boite = QMessageBox(self)
        boite.setWindowTitle("Connexion requise")
        boite.setIcon(QMessageBox.Question)
        boite.setText("Vous n'êtes pas connecté au serveur.")
        boite.setInformativeText("Voulez-vous vous connecter maintenant ?")
        oui = boite.addButton("Oui", QMessageBox.AcceptRole)
        boite.addButton("Non", QMessageBox.RejectRole)
        boite.setDefaultButton(oui)
        boite.exec()
        if boite.clickedButton() is oui:
            self.request_connect()

    def _maj_voile_deconnecte(self, state: str | None = None):
        """Montre/cache le voile gris — appelée au changement d'état ET de page.

        Les deux évènements peuvent, seuls, rendre le voile faux : rester
        connecté mais naviguer vers une page bloquée, ou se déconnecter en
        restant sur une page exemptée (`_PAGES_SANS_CONNEXION`). Sans `state`
        (appel depuis `_select_page`), on retombe sur `self._ssh_state`, déjà
        à jour par `_update_ssh_chip` au dernier changement connu.
        """
        if state is None:
            state = self._ssh_state
        connecte = state == "connecté"
        exempt = self._page_id_actuelle in _PAGES_SANS_CONNEXION
        self._voile_deconnecte.setVisible(not connecte and not exempt)
        if self._voile_deconnecte.isVisible():
            self._voile_deconnecte.raise_()

    # ----------------------------------------------------- services API
    # Identifiants historiques (briques 03/21/07) redirigés vers l'onglet
    # correspondant de la page « App' » unifiée (brique 38). Les appels
    # `open_page("postgres")` de tout le reste de l'appli continuent de marcher.
    _ALIAS_APPS = {
        "nextcloud": "applications_v1",
        "postgres": "postgres",
        "services": "services",
    }

    # Anciennes pages fondues dans une autre : id → (page, onglet par défaut),
    # avec, en option, la carte vers laquelle faire défiler l'onglet.
    _ALIAS_PAGES = {
        # Santé : les disques sont désormais dans la page Stockage.
        "sante": ("stockage", "disques"),
        "fichiers": ("stockage", "ftp"),
        "accueil": ("dashboard", "vue"),
        # Redémarrer le serveur : la carte vit dans le Tableau de bord, onglet
        # Supervision (fusion de l'ancienne page Santé, 22/11/2026). Tout
        # renvoi vers ce geste (Mises à jour, historique) passe par cet id :
        # le jour où la carte déménage, une seule ligne à changer.
        DESTINATION_REDEMARRAGE: ("dashboard", "supervision", "redemarrage"),
        # Conteneurs en difficulté : même onglet (événements de l'historique).
        "supervision": ("dashboard", "supervision"),
        # Ancienne source d'événements du redémarrage, encore présente dans
        # l'historique déjà enregistré : elle doit mener à la même carte.
        "Redémarrer le serveur": ("dashboard", "supervision", "redemarrage"),
    }

    def _open_page(self, page_id: str, **params) -> bool:
        fusion = self._ALIAS_PAGES.get(page_id)
        if fusion is not None and fusion[0] in self._pages:
            redirection = dict(params)
            redirection.setdefault("onglet", fusion[1])
            if len(fusion) > 2:
                redirection.setdefault("carte", fusion[2])
            return self._open_page(fusion[0], **redirection)
        alias = self._ALIAS_APPS.get(page_id)
        if alias is not None and "apps" in self._pages:
            redirection = dict(params)
            redirection["onglet"] = alias
            if page_id == "nextcloud":
                redirection.setdefault("application_id", "stack:nextcloud")
            return self._open_page("apps", **redirection)
        if page_id not in self._pages:
            return False
        if not self._select_page(page_id):
            return False
        widget = self._pages[page_id]
        if params and hasattr(widget, "set_params"):
            widget.set_params(**params)
        return True

    def _page_exists(self, page_id: str) -> bool:
        fusion = self._ALIAS_PAGES.get(page_id)
        if fusion is not None:
            return fusion[0] in self._pages
        return page_id in self._pages

    def _set_status_chip(self, chip_id: str, text: str, level: str):
        """Vignette de statut d'une page (sauvegardes, mises à jour…) : gardée
        ici, montrée par le bandeau de la Vue d'ensemble du tableau de bord."""
        self._vignettes[chip_id] = (str(text), str(level))
        self._pousser_vignettes()

    def _pousser_vignettes(self):
        page = self._pages.get("dashboard") if "dashboard" in self._loaded_page_ids else None
        definir = getattr(page, "definir_vignettes", None)
        if not callable(definir):
            return
        vignettes = []
        for chip_id, (texte, niveau) in self._vignettes.items():
            destination = _CHIP_DESTINATIONS.get(chip_id)
            if destination is not None and not self._page_exists(destination[0]):
                destination = None
            vignettes.append((chip_id, texte, niveau, destination))
        definir(vignettes)

    # ------------------------------------------------ historique (brique 24)
    def _charger_evenements(self):
        """(Re)lit l'historique du profil actif. Toute erreur → historique vide."""
        try:
            self._evenements = evts_mod.charger(
                evts_mod.evenements_json_path(self._config)
            )
        except Exception as exc:  # noqa: BLE001 — une commodité ne bloque jamais
            self._evenements = []
            journal.err(f"Historique illisible : {exc}")

    def evenement(self, source: str, titre: str, niveau: str = "info",
                  detail: str = "", horodatage: str | None = None,
                  unique: bool = False) -> None:
        """Enregistre un fait marquant (point d'entrée unique, `AppServices`).

        Écriture immédiate : le fichier est minuscule, et si l'appli se ferme
        brutalement on veut quand même la trace de ce qui vient d'échouer.

        Tout est enveloppé : l'historique ne doit JAMAIS faire échouer l'action
        en cours. Une erreur d'écriture part au journal, et rien de plus.

        RAPPEL : `titre` et `detail` sont des libellés rédigés — jamais une
        commande brute ni une sortie du serveur (voir `core/evenements.py`).
        """
        try:
            evt = evts_mod.creer(source, titre, niveau, detail, horodatage)
            avant = len(self._evenements)
            ajout = evts_mod.ajouter_si_absent if unique else evts_mod.ajouter
            self._evenements = ajout(self._evenements, evt)
            if unique and len(self._evenements) == avant:
                return  # déjà connu (réconciliation) : ni écriture ni rafraîchissement
            self._evenements = evts_mod.trier(self._evenements)
            evts_mod.enregistrer(
                evts_mod.evenements_json_path(self._config), self._evenements
            )
        except Exception as exc:  # noqa: BLE001
            journal.err(f"Historique non enregistré : {exc}")
        self._rafraichir_evenements()

    def _rafraichir_evenements(self):
        """Met à jour le bloc du tableau de bord (sans effet s'il n'est pas chargé)."""
        page = self._pages.get("dashboard") if "dashboard" in self._loaded_page_ids else None
        definir = getattr(page, "definir_evenements", None)
        if not callable(definir):
            return
        try:
            jours = int(self._config.get("historique_jours_affiches"))
        except (KeyError, TypeError, ValueError):
            jours = 7
        definir(self._evenements, jours)

    def _ouvrir_historique(self):
        HistoriqueDialog(self, self._evenements, self._effacer_historique).exec()

    def _effacer_historique(self):
        """Vide l'historique du profil actif (action purement locale)."""
        self._evenements = []
        try:
            evts_mod.enregistrer(evts_mod.evenements_json_path(self._config), [])
        except Exception as exc:  # noqa: BLE001
            journal.err(f"Historique non effacé : {exc}")
            return
        journal.info("Historique des événements effacé.")
        self._rafraichir_evenements()

    def _evenement_connexion(self, state: str):
        """Trace les échecs de connexion SSH — une seule fois par transition.

        Son propre suivi d'état : `_ssh_state` est déjà à jour quand ce slot
        s'exécute (l'ordre des connexions au signal le garantit).
        """
        precedent = self._etat_ssh_trace
        self._etat_ssh_trace = state
        if state.startswith("erreur") and not precedent.startswith("erreur"):
            self.evenement("accueil", "Connexion au serveur impossible", "probleme",
                           self._config.get("host") or "")

    # ---------------------------------------------------- profils (brique 16)
    def _sync_server_combo(self):
        """Remplit le sélecteur avec les profils connus, actif sélectionné."""
        combo = self._server_combo
        combo.blockSignals(True)
        combo.clear()
        actif = self._config.profil_actif_id()
        index_actif = 0
        for index, profil in enumerate(self._config.profils()):
            combo.addItem(profil["nom"], profil["id"])
            if profil["id"] == actif:
                index_actif = index
        combo.insertSeparator(combo.count())
        combo.addItem(_LABEL_GERER, _ENTREE_GERER)
        combo.setCurrentIndex(index_actif)
        combo.blockSignals(False)

    def _on_server_choice(self, index: int):
        """Choix utilisateur dans le sélecteur : bascule ou gestion des serveurs."""
        data = self._server_combo.itemData(index)
        if data == _ENTREE_GERER:
            self._sync_server_combo()      # la ligne « Gérer… » n'est pas un choix
            self._open_profils()
            return
        if not data or data == self._config.profil_actif_id():
            return
        self._basculer(data)

    def _open_profils(self):
        """Dialogue « Gérer les serveurs… » puis remise à jour de l'interface."""
        ProfilsDialog(self, self._config, self._vault).exec()
        self._sync_server_combo()
        self._update_title()
        self._update_ssh_chip(self._ssh_state)

    def _demander_bascule(self, nom_actuel: str, nom: str,
                          connecte: bool = True) -> str | None:
        """Fenêtre du changement de serveur, à trois choix (29/12/2026).

        Remplace l'ancienne confirmation générique (avec sa zone de commande
        vide : rien n'est envoyé au serveur). Retourne « connecter » (bascule
        puis connexion aussitôt), « voir » (bascule sans se connecter, comme
        avant) ou None (Annuler / Échap : on reste sur le serveur actuel).
        `connecte` faux : seuls des suivis tournent encore, il n'y a pas de
        connexion à couper (le texte le dit).
        """
        gestes = self._gestes_en_cours()
        boite = QMessageBox(self)
        boite.setWindowTitle("Changer de serveur")
        boite.setIcon(QMessageBox.Warning if gestes else QMessageBox.Question)
        if connecte:
            boite.setText(f"Vous allez être déconnecté de « {nom_actuel} ».")
        else:
            boite.setText(f"Les suivis en cours sur « {nom_actuel} » seront arrêtés.")
        detail = "Voulez-vous :"
        if gestes:
            detail = ("ATTENTION, ce changement couperait :\n"
                      + "\n".join(f"  • {g}" for g in gestes) + "\n\n" + detail)
        boite.setInformativeText(detail)
        connecter = boite.addButton(f"Se connecter à « {nom} »", QMessageBox.AcceptRole)
        voir = boite.addButton(f"Voir « {nom} »", QMessageBox.AcceptRole)
        annuler = boite.addButton("Annuler", QMessageBox.RejectRole)
        connecter.setToolTip(f"Bascule sur « {nom} » et s'y connecte tout de suite.")
        voir.setToolTip(f"Bascule sur « {nom} » sans s'y connecter : ses pages "
                        "restent consultables hors connexion.")
        annuler.setToolTip(f"Ferme cette fenêtre et reste sur « {nom_actuel} ».")
        # Un geste serait coupé : les deux boutons de bascule passent en rouge,
        # comme une confirmation dangereuse de `confirm_action`.
        apply_button_style_to_widget(connecter, "danger" if gestes else "primary")
        apply_button_style_to_widget(voir, "danger" if gestes else "secondary")
        apply_button_style_to_widget(annuler, "secondary")
        # Un geste en cours serait coupé : on ne propose pas d'office la bascule.
        boite.setDefaultButton(annuler if gestes else connecter)
        boite.setEscapeButton(annuler)
        boite.exec()
        clique = boite.clickedButton()
        if clique is connecter:
            return "connecter"
        if clique is voir:
            return "voir"
        return None

    def _basculer(self, profil_id: str):
        """Bascule sur un autre serveur : on coupe tout, on recrée les pages.

        Connecté, on demande d'abord (`_demander_bascule`) : se connecter au
        nouveau serveur, seulement le voir, ou annuler. Déconnecté, on bascule
        sans question et sans connexion automatique : la connexion reste un
        geste explicite (bouton « Se connecter »).
        """
        nom = next((p["nom"] for p in self._config.profils() if p["id"] == profil_id),
                   profil_id)
        connecter_apres = False
        if self._ssh.is_connected() or self._ssh.has_live_streams():
            actif = self._config.profil_actif_id()
            nom_actuel = next((p["nom"] for p in self._config.profils()
                               if p["id"] == actif), "") or self._config.get("host") or "ce serveur"
            choix = self._demander_bascule(nom_actuel, nom,
                                           connecte=self._ssh.is_connected())
            if choix is None:
                self._sync_server_combo()   # revenir sur le serveur resté actif
                return
            connecter_apres = choix == "connecter"

        # Une surveillance du retour en cours vise l'ANCIEN serveur : l'arrêter
        # avant de basculer (sinon elle reconnecterait le nouveau profil en
        # sondant les adresses de l'ancien — constaté le 24/12/2026).
        self._redemarrage_controleur.abandonner()
        self._ssh.stop_all_streams()
        self._ssh.disconnect()
        self._config.activer(profil_id)
        self._password_cache = None         # les secrets sont propres à chaque serveur
        self._phrase_cle_cache.clear()
        self._auth_refus_signale = False
        journal.info(f"Bascule vers le serveur {nom}.")

        # L'historique suit le serveur : on relit celui du profil désormais actif
        # avant de reconstruire l'Accueil, sinon il afficherait celui d'avant.
        self._etat_ssh_trace = "déconnecté"
        self._charger_evenements()
        self._rebuild_pages()
        self.evenement("accueil", f"Bascule sur le serveur « {nom} »")
        self._sync_server_combo()
        self._update_title()
        self._update_ssh_chip("déconnecté")
        self._maj_voile_deconnecte("déconnecté")
        if connecter_apres:
            self.request_connect()

    # --------------------------------------------------------- connexion
    def request_connect(self) -> bool:
        """Lance une connexion. Retourne True si `connect_to` a bien été appelé.

        La valeur de retour est ignorée par le bouton « Se connecter » (le clic
        Qt ne l'inspecte pas) — elle sert au contrôleur de redémarrage (brique
        44, `ui/redemarrage_controleur.py`) : à travers la fenêtre de reboot, il
        rappelle CETTE méthode pour se reconnecter avec les mêmes identifiants
        (`_password_cache` survit déjà à une déconnexion, cf. sa docstring), et
        doit savoir si l'utilisateur a annulé la saisie du mot de passe plutôt
        que d'attendre indéfiniment un signal `state_changed` qui ne viendra
        jamais.
        """
        host = self._config.get("host")
        if not host:
            show_error(self, "Configuration manquante",
                       "Renseignez l'hôte SSH dans les Réglages avant de vous connecter.")
            return False
        port = self._config.get("port")
        user = self._config.get("user")
        key_path = self._config.get("key_path")
        password = None
        if not key_path and not self._fake:
            password = self._ensure_password(host, user)
            if password is None:
                return False
        elif key_path and not self._fake and cle_privee_chiffree(key_path):
            # Clé protégée (relecture sécurité du 21/12/2026) : `password`
            # porte alors sa phrase de passe, voir `SshService._do_connect`.
            password = self._ensure_phrase_cle(key_path)
            if password is None:
                return False
        self._ssh.connect_to(host, port, user, key_path, password)
        return True

    def request_disconnect(self):
        self._ssh.disconnect()

    # ------------------------------------- coupure subie (21/12/2026)
    def _sur_session_perdue(self) -> None:
        """La connexion est tombée toute seule : on essaie de la rouvrir.

        Quelques essais espacés (`DELAIS_RECONNEXION_AUTO`) tant que le serveur
        est injoignable ; un refus (clé, mot de passe) arrête tout de suite.

        Seule la connexion est rétablie (les pages se rafraîchissent alors comme
        après « Se connecter »). Aucune commande interrompue n'est relancée :
        on ne sait pas si le serveur l'avait déjà exécutée.
        """
        # Redémarrage piloté : la coupure est voulue, le contrôleur s'en occupe.
        if self._redemarrage_controleur.en_cours():
            return
        # Sans clé ni mot de passe en mémoire, il faudrait ouvrir une saisie que
        # personne n'a demandée : on laisse le bouton « Se connecter ».
        sans_saisie = bool(self._config.get("key_path") or self._password_cache)
        maintenant = time.monotonic()
        if not sans_saisie or not reconnexion_auto_permise(self._coupures_auto, maintenant):
            self.evenement("accueil", "Connexion au serveur perdue", "probleme")
            journal.info("Pas de reconnexion automatique : utilisez « Se connecter ».")
            return
        self._coupures_auto = [*self._coupures_auto[-9:], maintenant]
        self.evenement("accueil", "Connexion au serveur perdue, reconnexion automatique")
        self._planifier_reconnexion_auto(0)

    def _planifier_reconnexion_auto(self, essai: int) -> None:
        self._essai_reconnexion_auto = essai
        delai = DELAIS_RECONNEXION_AUTO[essai]
        journal.info(f"Reconnexion automatique dans {delai} secondes "
                     f"(essai {essai + 1} sur {len(DELAIS_RECONNEXION_AUTO)})…")
        profil = self._config.profil_actif_id()
        QTimer.singleShot(delai * 1000, lambda: self._reconnexion_auto(profil, essai))

    def _reconnexion_auto(self, profil: str, essai: int) -> None:
        """Se reconnecte, sauf si la situation a changé pendant l'attente."""
        if self._essai_reconnexion_auto != essai:
            return      # connexion ou déconnexion demandée à la main entre-temps
        if (self._config.profil_actif_id() != profil
                or self._ssh_state in ("connecté", "connexion")
                or not (self._config.get("key_path") or self._password_cache)
                or self._redemarrage_controleur.en_cours()):
            self._essai_reconnexion_auto = None
            return
        self._echec_reseau = False
        self.request_connect()

    def _sur_connexion_injoignable(self) -> None:
        self._echec_reseau = True

    def _suivre_reconnexion_auto(self, state: str) -> None:
        """Enchaîne l'essai suivant si le serveur est seulement injoignable."""
        essai = self._essai_reconnexion_auto
        if essai is None or state == "connexion":
            return
        if state.startswith("erreur") and self._echec_reseau \
                and essai + 1 < len(DELAIS_RECONNEXION_AUTO):
            self._echec_reseau = False
            self._planifier_reconnexion_auto(essai + 1)
            return
        # Connecté, refusé, déconnecté à la main, ou essais épuisés.
        self._essai_reconnexion_auto = None
        if state.startswith("erreur"):
            journal.info("Reconnexion automatique abandonnée : utilisez « Se connecter ».")

    def reconnecter(self) -> bool:
        """Ferme la connexion principale si elle est ouverte, puis la rouvre
        avec les Réglages du profil actif (voir `AppServices.reconnecter`)."""
        if not self._config.get("host"):
            return False
        if self._ssh.is_connected():
            # Comme une bascule de serveur : les suivis en direct (Logs,
            # Supervision) s'arrêtent proprement avant la coupure, au lieu
            # d'être tranchés net par la fermeture du client.
            self._ssh.stop_all_streams()
            self._ssh.disconnect()
        self._update_title()
        return self.request_connect()

    def ajouter_serveur(self, valeurs: dict) -> str:
        """Crée un serveur (profil) réglé avec `valeurs`, sans basculer dessus.

        Basculer reconstruirait toutes les pages, dont le parcours en cours :
        l'utilisateur le fait lui-même avec le sélecteur de serveur. Le nom est
        tiré de l'adresse, rendu unique si besoin. Retourne le nom choisi.
        """
        base = f"Serveur {valeurs.get('host') or 'nouveau'}"
        noms = {(p.get("nom") or "").strip().casefold() for p in self._config.profils()}
        nom, n = base, 2
        while nom.casefold() in noms:
            nom, n = f"{base} ({n})", n + 1
        profil_id = self._config.creer(nom)
        self._config.regler_profil(profil_id, valeurs)
        self._sync_server_combo()
        journal.info(f"Serveur « {nom} » ajouté depuis un parcours.")
        return nom

    def request_surveillance_retour(self) -> bool:
        """Reprend les sondes de retour sans envoyer une nouvelle commande reboot."""
        return self._redemarrage_controleur.reprendre_attente()

    def _ensure_phrase_cle(self, key_path: str) -> str | None:
        """Phrase de passe de la clé SSH protégée. None si annulé.

        Demandée une fois par session et gardée en mémoire vive seulement :
        une clé protégée reste inutilisable si quelqu'un copie le dossier de
        l'appli (relecture sécurité du 21/12/2026)."""
        if key_path in self._phrase_cle_cache:
            return self._phrase_cle_cache[key_path]
        phrase, ok = QInputDialog.getText(
            self, "Phrase de passe de la clé SSH",
            f"Phrase de passe de la clé {os.path.basename(key_path)} "
            "(retenue jusqu'à la fermeture de l'application) :",
            QLineEdit.Password,
        )
        if not ok or not phrase:
            return None
        self._phrase_cle_cache[key_path] = phrase
        return phrase

    def _phrase_cle_verifiee(self, key_path: str) -> str | None:
        """Phrase de la clé protégée, vérifiée sur la clé elle-même (sert au
        déverrouillage distant, qui n'a pas d'autre moyen de savoir qu'elle est
        fausse). Fausse → oubliée, pour être redemandée la fois suivante."""
        phrase = self._ensure_phrase_cle(key_path)
        if phrase is None:
            return None
        if not phrase_cle_correcte(key_path, phrase):
            self._phrase_cle_cache.pop(key_path, None)
            return None
        return phrase

    def _ensure_password(self, host: str, user: str, motif: str | None = None) -> str | None:
        """Retourne le mot de passe SSH. None si annulé.

        Ordre : cache mémoire → coffre déverrouillé (`ssh_password`) → saisie.
        `motif` n'est utilisé que si on arrive jusqu'à la saisie : il explique
        pourquoi (« le serveur a refusé le précédent »).
        """
        if self._password_cache is not None:
            return self._password_cache
        if self._vault is not None and self._vault.is_unlocked():
            remembered = self._vault.get_secret("ssh_password")
            if remembered:
                self._password_cache = remembered
                return remembered
        dlg = DialogueMotDePasseSsh(self, user, host, motif)
        if dlg.exec() != QDialog.Accepted:
            return None
        self._password_cache = dlg.mot_de_passe
        return dlg.mot_de_passe

    # ------------------------------------------- mot de passe SSH (Réglages)
    def etat_mot_de_passe_ssh(self) -> str:
        """État du mot de passe SSH pour la ligne « Mot de passe » des Réglages.

        Renvoie `"cle"` / `"coffre"` / `"memoire"` / `"demande"`.
        """
        if self._config.get("key_path"):
            return "cle"
        if self._password_cache:
            return "memoire"
        if self._vault is not None and self._vault.is_unlocked():
            try:
                if self._vault.get_secret("ssh_password"):
                    return "coffre"
            except Exception:  # noqa: BLE001 — lecture du coffre non bloquante
                pass
        return "demande"

    def changer_mot_de_passe_ssh(self, parent_widget) -> bool:
        """Ouvre la saisie et retient le nouveau mot de passe. True si changé.

        Persiste tout de suite dans le coffre si l'option `remember_ssh_password`
        est active et le coffre ouvert : sinon le nouveau mot de passe
        n'atteindrait le coffre qu'au prochain login réussi — précisément ce
        qu'on n'a pas quand on vient corriger un mot de passe qui échoue.
        """
        host = self._config.get("host") or ""
        user = self._config.get("user") or ""
        dlg = DialogueMotDePasseSsh(parent_widget, user, host,
                                    "Nouveau mot de passe pour ce serveur.")
        if dlg.exec() != QDialog.Accepted:
            return False
        self._password_cache = dlg.mot_de_passe or None
        self._auth_refus_signale = False
        if (self._password_cache and self._vault is not None
                and self._vault.is_unlocked()
                and self._config.get("remember_ssh_password")):
            try:
                self._vault.set_secret("ssh_password", self._password_cache)
            except Exception:  # noqa: BLE001 — persistance non bloquante
                pass
        return True

    def oublier_mot_de_passe_ssh(self) -> None:
        """Oublie le mot de passe SSH : cache mémoire ET secret du coffre.

        Blanchir le coffre est indispensable — sinon `_ensure_password` le
        relirait à la connexion suivante, et l'ancien mot de passe reviendrait
        en boucle. `remember_ssh_password` n'est pas touché : si l'option est
        cochée, un nouveau mot de passe accepté sera re-mémorisé au login
        réussi (`_maybe_remember_password`).
        """
        self._password_cache = None
        if self._vault is not None and self._vault.is_unlocked():
            try:
                self._vault.set_secret("ssh_password", "")
            except Exception:  # noqa: BLE001 — non bloquant
                pass

    def _rearmer_avertissement_auth(self, state: str) -> None:
        """Une connexion qui aboutit réarme l'avertissement de refus."""
        if state == "connecté":
            self._auth_refus_signale = False

    def _sur_auth_refusee(self) -> None:
        """Le serveur a refusé l'authentification SSH.

        En auth par mot de passe : la valeur en cache (mémoire ou coffre) est
        fausse ou périmée — on l'oublie, sinon `_ensure_password` la
        resservirait à chaque tentative sans jamais rouvrir la saisie. Message
        dit une seule fois par session ; « Ressaisir… » relance la connexion,
        qui redemande alors le mot de passe.

        En auth par clé, il n'y a rien en cache à oublier : le message d'état
        « erreur : authentification refusée » suffit, on ne double pas d'une
        fenêtre.
        """
        if self._config.get("key_path"):
            # Clé protégée : la phrase en mémoire était fausse, on la redemandera.
            self._phrase_cle_cache.pop(str(self._config.get("key_path")), None)
            return
        if self._auth_refus_signale:
            return
        self._auth_refus_signale = True
        self.oublier_mot_de_passe_ssh()
        boite = QMessageBox(self)
        boite.setWindowTitle("Mot de passe SSH refusé")
        boite.setIcon(QMessageBox.Warning)
        boite.setText("Le serveur a refusé le mot de passe SSH.")
        boite.setInformativeText(
            "Le mot de passe mémorisé a été oublié. Vous pouvez le ressaisir "
            "maintenant, ou plus tard depuis Réglages → Connexion.")
        ressaisir = boite.addButton("Ressaisir…", QMessageBox.AcceptRole)
        boite.addButton("Plus tard", QMessageBox.RejectRole)
        boite.exec()
        if boite.clickedButton() is ressaisir:
            self._auth_refus_signale = False
            self.request_connect()

    def _semer_sudo_depuis_ssh(self, state: str):
        """Réutilise le mot de passe SSH comme mot de passe sudo, à la connexion.

        Cas nominal d'une Ubuntu : ce sont les deux mots de passe du **même
        compte**. L'appli tient déjà le premier en mémoire (`_password_cache`) —
        redemander le second serait une saisie pour rien, et refuser de le
        mémoriser serait une fausse sécurité (le coffre peut déjà contenir le
        mot de passe SSH, qui est le même secret).

        En authentification par clé, `_password_cache` est vide : rien n'est
        semé, et le mot de passe sudo sera demandé une fois, en mémoire vive.
        C'est le seul cas où la retenue a un sens — là, le coffre ne contient
        rien qui donne un shell.
        """
        if state == "connecté":
            semer_mot_de_passe_sudo(self._password_cache)
            self._proposer_sudo_si_inconnu()

    def _proposer_sudo_si_inconnu(self) -> None:
        """Propose de saisir le mot de passe sudo juste après la connexion.

        Ne fait rien si l'option est décochée, si le compte est root,
        ou si un mot de passe est déjà en mémoire (semé depuis SSH ou déjà saisi).
        Le QTimer.singleShot garantit que la fenêtre est visible avant la modale.
        """
        if not self._config.get("ask_sudo_on_connect"):
            return
        if getattr(self._ssh, "est_root", None) is True:
            return
        if mot_de_passe_sudo_connu():
            return
        QTimer.singleShot(200, self._ouvrir_dialogue_sudo_connexion)

    def _ouvrir_dialogue_sudo_connexion(self) -> None:
        """Dialogue de saisie sudo au démarrage, avec case « ne plus demander »."""
        dlg = _SudoConnexionDialog(self)
        dlg.exec()
        if dlg.ne_plus_demander:
            self._config.set("ask_sudo_on_connect", False)

    def _maybe_remember_password(self, state: str):
        """Après un login réussi par mot de passe, le mémoriser si l'option est active.

        Ne fait rien sans coffre déverrouillé, sans option cochée, ou en auth par clé
        (aucun mot de passe en cache). Toute erreur d'écriture reste silencieuse.
        """
        if state != "connecté" or not self._password_cache:
            return
        if self._vault is None or not self._vault.is_unlocked():
            return
        try:
            if self._config.get("remember_ssh_password"):
                self._vault.set_secret("ssh_password", self._password_cache)
        except Exception:  # noqa: BLE001 — la persistance du secret n'est jamais bloquante
            pass

    # ----------------------------------------------------------- menu
    def _build_menu(self):
        menubar = self.menuBar()
        file_menu = menubar.addMenu("Fichier")
        # Connexion : auparavant sur la page Accueil (fondue dans le tableau de
        # bord) ; leur état suit celui de la connexion (`_maj_actions_connexion`).
        self._action_connecter = QAction("Se connecter", self)
        self._action_connecter.triggered.connect(self.request_connect)
        file_menu.addAction(self._action_connecter)
        self._action_deconnecter = QAction("Déconnecter", self)
        self._action_deconnecter.triggered.connect(self.request_disconnect)
        file_menu.addAction(self._action_deconnecter)
        self._action_surveiller = QAction("Surveiller le retour du serveur", self)
        self._action_surveiller.setToolTip(
            "Relance pendant 5 minutes les sondes SSH et Dropbear, sans "
            "envoyer de nouvelle commande de redémarrage"
        )
        self._action_surveiller.triggered.connect(self.request_surveillance_retour)
        file_menu.addAction(self._action_surveiller)
        file_menu.addSeparator()
        settings_action = QAction("Réglages…", self)
        settings_action.triggered.connect(self._open_settings)
        file_menu.addAction(settings_action)
        file_menu.addSeparator()
        quit_action = QAction("Quitter", self)
        quit_action.triggered.connect(self.close)
        file_menu.addAction(quit_action)

        self._view_menu = menubar.addMenu("Affichage")
        theme_action = QAction("Thème…", self)
        theme_action.setToolTip("Clair, sombre ou comme Windows")
        theme_action.triggered.connect(self._ouvrir_dialogue_theme)
        self._view_menu.addAction(theme_action)
        self._view_menu.addSeparator()

        help_menu = menubar.addMenu("Aide")
        tour_action = QAction("Revoir la visite guidée…", self)
        tour_action.triggered.connect(self._revoir_visite_guidee)
        help_menu.addAction(tour_action)
        about_action = QAction("À propos", self)
        about_action.triggered.connect(self._open_about)
        help_menu.addAction(about_action)

        self._build_barre_titre_marque(menubar)
        self._build_barre_titre_boutons(menubar)

    def _ouvrir_dialogue_theme(self):
        """Affichage > Thème… : enregistre le choix, redémarre si demandé."""
        from ui.dialogue_theme import DialogueTheme

        try:
            actuel = self._config.get("theme")
        except KeyError:
            actuel = "systeme"
        dialogue = DialogueTheme(self, common_styles.normaliser_mode_theme(actuel))
        if dialogue.exec() != QDialog.Accepted:
            return
        self._config.set("theme", dialogue.choix())
        if dialogue.redemarrer_demande():
            self._redemarrer_application()

    def _redemarrer_application(self, raison: str = "le nouveau thème sera appliqué.",
                                si_refus: str = ""):
        """Relance l'appli avec les mêmes options (--fake…), puis ferme celle-ci.

        La fenêtre est fermée D'ABORD (tunnels coupés, flux joints par
        `closeEvent`), la nouvelle instance n'est lancée qu'ensuite : jamais
        deux fenêtres qui pilotent le même serveur en même temps.
        `raison` complète le message si la relance échoue ; `si_refus` s'y
        ajoute quand la fenêtre reste ouverte (opération en cours).
        """
        resultat = self._relancer()
        if resultat is None:
            # Fermeture refusée (opération en cours) : l'appli reste ouverte.
            QMessageBox.information(
                self, "Redémarrage",
                f"Fermez puis rouvrez l'application quand vous voudrez : {raison}"
                f"{si_refus}",
            )
        elif not resultat:
            QMessageBox.warning(
                None, "Redémarrage",
                f"L'application n'a pas pu se relancer seule. Rouvrez-la : {raison}",
            )

    def _relancer(self, options: list[str] | None = None) -> bool | None:
        """Ferme la fenêtre puis relance l'appli ; None si la fermeture est refusée.

        `options=None` garde les options actuelles ; une liste les remplace
        (`["--fake"]` : découverte sans serveur). Détection de l'exécutable
        compilé par `commande_relance` (Nuitka ne pose pas `sys.frozen`).
        """
        from PySide6.QtCore import QProcess

        from core.fichiers_proteges import commande_relance

        programme, arguments = commande_relance(options)
        if not self.close():
            return None
        resultat = QProcess.startDetached(programme, arguments, os.getcwd())
        # PySide6 rend (succès, pid) ; d'anciennes versions un simple booléen.
        return resultat[0] if isinstance(resultat, tuple) else bool(resultat)

    def _open_settings(self):
        dialog = SettingsDialog(
            self, self._services, self._ask_password_for_test,
            etat_mdp_ssh=self.etat_mot_de_passe_ssh,
            changer_mdp_ssh=self.changer_mot_de_passe_ssh,
            oublier_mdp_ssh=self.oublier_mot_de_passe_ssh,
            oublier_serveur=self.oublier_serveur_actif,
        )
        if dialog.exec() == QDialog.Accepted:
            self._update_title()
            self._update_ssh_chip(self._ssh_state)
        if dialog.relance_demandee:
            # Relecture PR 10, F1 : si la fermeture est refusée, le coffre reste
            # refermé (il décrivait l'ancien vault.enc) jusqu'à la relance.
            self._redemarrer_application(
                "les serveurs importés apparaîtront.",
                si_refus=" D'ici là, les mots de passe mémorisés ne sont plus "
                "disponibles (le coffre est refermé) et les pages montrent encore "
                "l'état d'avant l'import.",
            )
            return
        if dialog.serveur_oublie:
            self._apres_oubli_serveur()

    # ------------------------------------------------- oublier ce serveur
    def oublier_serveur_actif(self, parent_widget) -> bool:
        """Efface les traces locales du serveur actif. True si c'est fait.

        Action locale : rien n'est envoyé au serveur. La reconstruction des
        pages se fait APRÈS la fermeture des Réglages (`_apres_oubli_serveur`).
        """
        nom = self._config.nom_profil_actif()
        profil = next((p for p in self._config.profils()
                       if p["id"] == self._config.profil_actif_id()), {})
        if oubli_serveur.coffre_bloque(self._vault):
            # Sinon le mot de passe de l'ancienne machine resterait dans le coffre.
            show_error(parent_widget, "Verrou de l'application fermé",
                       "Les mots de passe mémorisés pour ce serveur sont sous le verrou "
                       "de l'application, qui est fermé : ils ne pourraient pas être "
                       "effacés.\n\n"
                       "Ouvrez-le (Réglages → Application), puis recommencez.")
            return False

        adresses = [f"{h}:{p}" for h, p in oubli_serveur.adresses_ssh(profil)
                    + oubli_serveur.adresses_deverrouillage(profil)]
        description = (
            f"Oublier le serveur « {nom} » ?\n\n"
            "Sont effacés SUR CE PC :\n"
            "• les clés d'hôte mémorisées pour : "
            f"{', '.join(adresses) if adresses else '(aucune adresse renseignée)'} ;\n"
            "• ses mots de passe mémorisés (mot de passe SSH, passphrase, historique de console) ;\n"
            "• son historique et ses données locales ;\n"
            "• ses réglages liés à l'installation (disque de sauvegarde, jetons, "
            "déverrouillage distant…) et les chemins vers ses clés privées SSH.\n\n"
            "Sont conservés : adresses, ports, comptes, chemins serveur et préférences. "
            "Les fichiers de clés privées de ce PC ne sont pas supprimés : seul leur "
            "chemin est oublié.\n"
            "La connexion en cours sera coupée. Rien n'est envoyé au serveur maintenant ; "
            "à la prochaine connexion, l'état que l'application y a enregistré "
            "(~/.config/gestionnaire-serveur/etat.json) sera remis à zéro de la même façon."
        )
        if not confirm_action(parent_widget, "Oublier ce serveur", description,
                              _ACTION_LOCALE, danger=True):
            return False

        # Couper AVANT d'effacer : la déconnexion écrit encore dans l'historique.
        self._ssh.stop_all_streams()
        self._ssh.disconnect()
        self._password_cache = None
        oublier_mot_de_passe_sudo()

        resultat = oubli_serveur.oublier_serveur_actif(self._config, self._vault)
        self._charger_evenements()           # l'historique vient d'être vidé sur disque
        journal.info(f"Serveur « {nom} » oublié (clés d'hôte, secrets, données locales).")

        lignes = [
            f"Clés d'hôte oubliées : {len(resultat.cles_hote)}.",
            "Mots de passe mémorisés effacés." if resultat.secrets_purges
            else "Aucun mot de passe mémorisé à effacer.",
            "Données locales effacées." if resultat.donnees_locales
            else "Aucune donnée locale à effacer.",
            f"Réglages remis à zéro : {len(resultat.reglages)}.",
            "Adresses, ports et comptes conservés : reconnectez-vous quand "
            "le nouveau serveur est prêt.",
        ]
        if resultat.erreurs:
            lignes.append("\nÉtapes en échec :\n• " + "\n• ".join(resultat.erreurs))
            show_error(parent_widget, "Oubli incomplet", "\n".join(lignes))
        else:
            QMessageBox.information(parent_widget, "Serveur oublié", "\n".join(lignes))
        return True

    def _apres_oubli_serveur(self):
        """Remet l'interface au propre une fois les traces effacées.

        Même mécanique qu'une bascule de serveur : les pages relisent la config
        du profil, désormais vierge. Pas de reconnexion automatique.
        """
        self._auth_refus_signale = False
        self._etat_ssh_trace = "déconnecté"
        self._charger_evenements()
        self._rebuild_pages()
        self.evenement("accueil", "Serveur oublié : traces locales effacées", "info",
                       "clés d'hôte, secrets, données locales et réglages d'installation")
        self._sync_server_combo()
        self._update_title()
        self._update_ssh_chip("déconnecté")
        self._maj_voile_deconnecte("déconnecté")

    # ------------------------------------------- fichiers locaux (brique 18)
    def verifier_fichiers_locaux(self):
        """Messages d'après-chargement : fichiers mis de côté, stockage en clair.

        Appelé une fois au démarrage (hors `--smoke` : ce sont des modales).
        """
        mis_de_cote = renommages_illisibles()
        if mis_de_cote:
            noms = "\n".join(os.path.basename(chemin) for chemin in mis_de_cote)
            QMessageBox.information(
                self,
                "Fichiers locaux illisibles",
                "Certains fichiers de configuration n'ont pas pu être déchiffrés "
                "et ont été mis de côté (rien n'a été effacé) :\n\n"
                f"{noms}\n\n"
                "Cause la plus probable : ils viennent d'un autre PC ou d'un autre "
                "compte utilisateur, ou le trousseau du système a été vidé. La "
                "protection est liée à votre compte sur ce PC. Pour "
                "récupérer ces données, faites un « Exporter… » depuis l'ancien PC "
                "(Fichier → Réglages… → onglet « Application »), puis ici "
                "« Importer un export… » au même endroit.",
            )
        if protection_disponible():
            return
        try:
            deja_vu = self._config.get("avertissement_fichiers_clair")
        except KeyError:
            return
        if deja_vu:
            return
        QMessageBox.information(
            self,
            "Fichiers de configuration en clair",
            "Aucun trousseau du système n'est disponible : la protection des "
            "fichiers locaux ne peut pas être activée. Sous Linux, il faut une "
            "session de bureau avec un trousseau (GNOME Keyring ou KWallet). Les "
            "fichiers de configuration seront stockés en clair dans :\n\n"
            f"{dossier_donnees()}\n\n"
            "L'application fonctionne normalement. Vos mots de passe mémorisés, eux, "
            "restent chiffrés (Réglages → Application). Ce message ne sera plus "
            "affiché.",
        )
        self._config.set("avertissement_fichiers_clair", True)

    def run_post_startup(self):
        """Exécute une seule séquence ordonnée après le premier affichage."""
        self.verifier_fichiers_locaux()
        # En simulation, pas de visite automatique : la découverte sans
        # serveur est justement lancée DEPUIS la fin de la visite, la
        # rejouer serait un cercle (elle reste dans le menu Aide).
        if not self._config.get("host") and not self._fake:
            self.open_first_run_tour()

    def open_first_run_tour(self):
        """Premier lancement (host vide) : diaporama, puis accueil + Réglages (brique 61).

        Que le diaporama soit vu jusqu'au bout ou fermé en cours de route
        (Échap, croix), l'enchaînement a lieu tout pareil : le résultat de
        `exec()` n'est jamais testé.
        """
        TutorielDialog(self).exec()
        self.open_first_run_settings()

    def _revoir_visite_guidee(self):
        """Menu Aide : revoir le diaporama à tout moment, sans rouvrir les Réglages."""
        TutorielDialog(self).exec()

    def open_first_run_settings(self):
        """Premier lancement (host vide) : demander d'où part l'utilisateur.

        Demander d'emblée la connexion SSH supposait un serveur déjà en place.
        Quelqu'un qui monte son tout premier serveur n'a rien à saisir : il
        commence par le parcours « Base saine », dont la première phase se
        fait sur la machine elle-même (installer Ubuntu, activer SSH). Trois
        portes, donc :
          * pas encore de serveur → Installation & guides, sur ce parcours ;
          * déjà un serveur → les Réglages, comme avant ;
          * découvrir sans serveur → relance en mode simulation (`--fake`).
        Fermer la boîte (Échap, croix) ne fait rien : le menu Fichier et la
        page Installation & guides restent accessibles.
        """
        boite = QMessageBox(self)
        boite.setWindowTitle("Bienvenue")
        boite.setIcon(QMessageBox.Question)
        boite.setText("Par où veux-tu commencer ?")
        boite.setInformativeText(
            "• Pas encore de serveur : le parcours « Base saine » vous accompagne "
            "depuis l'installation d'Ubuntu sur la machine jusqu'à un serveur "
            "sécurisé.\n"
            "• Déjà un serveur : renseignez sa connexion SSH dans les Réglages.\n"
            "• Juste découvrir : l'appli redémarre avec un serveur simulé, "
            "rien n'est envoyé nulle part. Fermez-la pour en sortir."
        )
        pas_de_serveur = boite.addButton("Je n'ai pas encore de serveur",
                                         QMessageBox.AcceptRole)
        deja_serveur = boite.addButton("J'ai déjà un serveur", QMessageBox.AcceptRole)
        decouvrir = boite.addButton("Découvrir sans serveur", QMessageBox.ActionRole)
        boite.addButton(QMessageBox.Close)
        boite.setDefaultButton(pas_de_serveur)
        boite.exec()
        choix = boite.clickedButton()
        if choix is pas_de_serveur:
            self._ouvrir_premier_parcours()
        elif choix is deja_serveur:
            self._open_settings()
        elif choix is decouvrir:
            if self._relancer(["--fake"]) is False:
                QMessageBox.warning(
                    None, "Découverte",
                    "Le mode découverte n'a pas pu démarrer. Relancez l'appli "
                    "avec l'option --fake.",
                )

    def _ouvrir_premier_parcours(self):
        """Ouvre Installation & guides sur le parcours « Base saine », étape 1."""
        if not self._select_page("installation", proposer=False):
            return
        page = self._ensure_page_loaded("installation")
        if page is not None and hasattr(page, "lire_sans_connexion"):
            # Directement sur la première étape (« Installer Ubuntu Server »),
            # lisible sans connexion : c'est par là qu'un débutant commence.
            page.lire_sans_connexion("base_saine")

    def _open_about(self):
        QMessageBox.about(
            self,
            "À propos",
            f"Gestionnaire Serveur — version {APP_VERSION}\n\n"
            f"PySide6 {PYSIDE_VERSION}\n"
            f"Python {platform.python_version()}\n\n"
            "Pilotage d'un serveur Docker par SSH.\n"
            "Créé par Yannis Bediat et son pote Claude en 2026.",
        )

    def _ask_password_for_test(self, host: str, user: str) -> str | None:
        if self._fake:
            return ""  # le service factice ignore le mot de passe
        return self._ensure_password(host, user)

    # -------------------------------------------------------- journal dock
    def _build_journal_dock(self):
        self._journal_view = QPlainTextEdit()
        self._journal_view.setReadOnly(True)
        self._journal_view.setMaximumBlockCount(5000)
        self._journal_view.setFont(QFont("Consolas", 10))
        self._journal_view.setStyleSheet(
            f"QPlainTextEdit {{ background:{COLORS['card_bg']}; "
            f"border:none; padding:6px; }}"
        )

        # Lectures automatiques (sondage toutes les 10 s) masquables : elles
        # chassaient du dock, en un peu plus d'une heure, la trace des gestes
        # (relecture bêta lot 4, O3). Toutes les entrées sont gardées pour
        # pouvoir réafficher la vue complète quand on décoche.
        from collections import deque
        self._journal_entrees: deque = deque(maxlen=20000)
        self._journal_masquer_auto = QCheckBox("Masquer les lectures automatiques")
        self._journal_masquer_auto.setChecked(True)
        self._journal_masquer_auto.setToolTip(
            "Cache les relevés réguliers réussis (conteneurs, mémoire, réseau…). "
            "Les commandes de vos gestes et toutes les erreurs restent affichées."
        )
        self._journal_masquer_auto.toggled.connect(lambda _c: self._reafficher_journal())
        conteneur = QWidget()
        pile = QVBoxLayout(conteneur)
        pile.setContentsMargins(0, 0, 0, 0)
        pile.setSpacing(2)
        pile.addWidget(self._journal_masquer_auto)
        pile.addWidget(self._journal_view, 1)

        dock = QDockWidget("Journal", self)
        dock.setWidget(conteneur)
        dock.setAllowedAreas(Qt.BottomDockWidgetArea | Qt.RightDockWidgetArea)
        dock.setMinimumHeight(80)
        self.addDockWidget(Qt.BottomDockWidgetArea, dock)
        self.resizeDocks([dock], [220], Qt.Vertical)
        self._journal_dock = dock
        self._journal_masque_compact = False
        self._journal_visible_avant_compact = False
        # Bascule d'affichage (menu Affichage) + raccourci Ctrl+J.
        toggle = dock.toggleViewAction()
        toggle.setShortcut(QKeySequence("Ctrl+J"))
        self._view_menu.addAction(toggle)

    def _append_journal(self, kind: str, text: str):
        self._journal_entrees.append((kind, text))
        if kind == "auto" and self._journal_masquer_auto.isChecked():
            return
        self._journal_view.appendHtml(self._ligne_journal(kind, text))

    @staticmethod
    def _ligne_journal(kind: str, text: str) -> str:
        color = _KIND_COLORS.get(kind, COLORS["text_secondary"])
        return f"<span style='color:{color};'>{html.escape(text)}</span>"

    def _reafficher_journal(self):
        """Redessine le dock selon la case « Masquer les lectures automatiques »."""
        masquer = self._journal_masquer_auto.isChecked()
        lignes = [self._ligne_journal(k, t) for k, t in self._journal_entrees
                  if not (masquer and k == "auto")][-5000:]
        self._journal_view.clear()
        for ligne in lignes:
            self._journal_view.appendHtml(ligne)
        barre = self._journal_view.verticalScrollBar()
        barre.setValue(barre.maximum())

    # --------------------------------------------------------- barre statut
    def _build_status_bar(self):
        self._ssh_chip = QLabel()
        self._ssh_chip.setTextFormat(Qt.RichText)
        self.statusBar().addPermanentWidget(self._ssh_chip)

    def _oublier_sudo_si_deconnecte(self, state: str):
        """Vide le mot de passe sudo mémorisé dès qu'on quitte « connecté ».

        Couvre la déconnexion volontaire, la coupure réseau ET le changement de
        profil (qui déconnecte puis reconnecte) : sans cela, le mot de passe
        d'un serveur serait envoyé au suivant. C'est le seul point où ce cache
        est vidé, et il ne doit pas se dupliquer ailleurs.
        """
        if state != "connecté":
            oublier_mot_de_passe_sudo()

    def _sur_refus_sudo(self):
        """Le serveur a refusé le mot de passe sudo : on l'oublie aussitôt.

        Sans cela, une faute de frappe condamne la session entière — le mauvais
        mot de passe reste en mémoire et TOUTES les actions root échouent
        ensuite, sans que rien ne dise pourquoi. Ici il est effacé, dit une
        fois, et la prochaine action rouvre simplement la saisie.

        Le message n'est affiché que si quelque chose a bien été oublié :
        plusieurs commandes refusées d'affilée (un audit, une routine) ne
        donnent donc qu'un seul dialogue.
        """
        venait_du_ssh = origine_mot_de_passe_sudo() == "ssh"
        if not oublier_mot_de_passe_sudo():
            return
        # Ce serveur ne veut pas du mot de passe de connexion pour sudo : ne pas
        # le re-semer, sinon chaque action rejouerait la même tentative perdante.
        bloquer_semis_sudo()
        journal.err("↳ mot de passe sudo refusé — oublié, il sera redemandé")
        if venait_du_ssh:
            detail = (
                "Le mot de passe de connexion SSH a été réutilisé pour sudo — le "
                "cas courant, où c'est le même compte — mais ce serveur le "
                "refuse.\n\nLa prochaine action root demandera le mot de passe "
                "sudo, cette fois-ci séparément."
            )
        else:
            detail = (
                "Le serveur a refusé le mot de passe sudo : il vient d'être "
                "oublié.\n\nL'action en cours a échoué — relancez-la, la saisie "
                "sera redemandée. Vous pouvez aussi le saisir tout de suite dans "
                "Réglages → Droits root (sudo)."
            )
        show_error(self, "Mot de passe sudo refusé", detail)

    def _sur_cle_hote_inconnue(self, hostname: str, empreinte: str, perdu: bool):
        """Première connexion à un serveur : l'empreinte est montrée et la clé
        n'est retenue qu'après un « oui » (`SshService.approuver_cle_hote`)."""
        if not demander_confiance_cle_hote(self, hostname, empreinte, perdu):
            return
        self._ssh.approuver_cle_hote(hostname)
        journal.info(f"Clé d'hôte de {hostname} acceptée ({empreinte}).")
        self.request_connect()

    def _sur_cle_hote_changee(self, hostname: str, message: str):
        """La clé d'hôte a changé (TOFU) : propose d'accepter et de reconnecter.

        Refus par défaut (bouton par défaut = Non) : c'est aussi le signe rare
        d'une usurpation sur le réseau, pas seulement d'une réinstallation.
        Un « oui » efface l'entrée mémorisée (`SshService.oublier_cle_hote`,
        jamais appelé ailleurs) puis relance `request_connect()`, qui relit
        les identifiants du profil actif — pas besoin de les repasser ici.
        """
        boite = QMessageBox(self)
        boite.setWindowTitle("Clé d'hôte modifiée")
        boite.setIcon(QMessageBox.Warning)
        boite.setText(f"La clé d'hôte de « {hostname} » a changé depuis la dernière connexion.")
        empreinte = re.search(r"SHA256:[A-Za-z0-9+/]+", message or "")
        boite.setInformativeText(
            "C'est attendu si vous avez réinstallé le serveur, changé de disque ou "
            "restauré une sauvegarde système — mais c'est aussi, plus rarement, "
            "le signe d'une usurpation sur le réseau. Ne confirmez que si vous êtes "
            "sûr de la raison."
            + (f"\n\nEmpreinte de la nouvelle clé :\n{empreinte.group(0)}\n"
               "À comparer avec ce qu'affiche, sur le serveur lui-même :\n"
               f"{COMMANDE_EMPREINTES_HOTE}" if empreinte else "")
            + "\n\nAccepter la nouvelle clé et se reconnecter ?"
        )
        oui = boite.addButton("Accepter et se reconnecter", QMessageBox.YesRole)
        non = boite.addButton("Annuler", QMessageBox.NoRole)
        apply_button_style_to_widget(oui, "danger")
        apply_button_style_to_widget(non, "secondary")
        boite.setDefaultButton(non)
        boite.exec()
        if boite.clickedButton() is not oui:
            return
        self._ssh.oublier_cle_hote(hostname)
        journal.info(f"Clé d'hôte de {hostname} acceptée manuellement après changement.")
        self.evenement(
            "accueil", "Clé d'hôte du serveur acceptée après changement", "info",
            f"hôte {hostname} — reconnexion demandée",
        )
        self.request_connect()

    def _update_ssh_chip(self, state: str):
        self._ssh_state = state
        if state.startswith("erreur"):
            color = COLORS["danger"]
            label = "erreur"
            self._ssh_chip.setToolTip(state)
        else:
            color = _STATE_COLORS.get(state, COLORS["text_light"])
            label = state
            self._ssh_chip.setToolTip("")
        host = self._config.get("host") or "(hôte non défini)"
        nom = self._config.nom_profil_actif() or "(serveur sans nom)"
        self._ssh_chip.setText(
            f"<span style='color:{color};'>&#9679;</span> "
            f"SSH : {html.escape(label)} — {html.escape(nom)} ({html.escape(host)})"
        )
