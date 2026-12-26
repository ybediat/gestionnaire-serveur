"""modules/dashboard.py — page « Tableau de bord » (brique 01).

Deux onglets : Vue d'ensemble (verdict, tuiles de tendance, applications) et
Supervision (courbes Glances, conteneurs en difficulté, fail2ban,
redémarrage). Les cartes de l'ancienne page Santé serveur sont fournies par
`modules/sante.py` (mode « intégré ») : leur logique reste là-bas.

L'ancien onglet Stockage (disques, espace Docker, volumes, montages) a
déménagé dans la page Stockage le 26/11/2026 (`modules/stockage.py`) : une
information sur un même disque à un seul endroit. Ici ne restent que les
alertes (verdict), dont le lien ouvre cette page. La partie santé, elle, reste
possédée par le tableau de bord (`sante`) : la page Stockage en reçoit l'état
physique des disques et les cartes d'espace / ménage.

Conventions respectées (voir CLAUDE.md) :
  * réseau jamais bloquant : `ps` et `stats` via `ssh.run_async`, callbacks UI ;
  * actions sensibles via `confirm_action` (commande shell exacte affichée) ;
  * styles GUSH (`get_table_style`, `COLORS`, boutons via helpers) ;
  * démontrable en `--fake` (fixtures docker_ps.txt / docker_stats.txt).

Le module expose `get_page()` : la fenêtre principale le découvre par importlib.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
import html
import time
import posixpath
import re
import webbrowser

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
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
    get_table_style,
)
from core.docker_api import (
    ContainerInfo,
    extract_web_ports,
    parse_docker_ps,
    parse_docker_stats,
)
from core import glances, services_perso
from core.journal import journal
from core.ssh import commande_groupee, separer_groupe, tracer_parties_en_echec
from custom_widgets import SegmentedSwitch, ToggleSwitch
from modules import sante as sante_mod
from modules.applications_v1 import (
    ApplicationVue,
    commande_action,
    conteneurs_attendus,
    etat_application,
    regrouper_applications,
)
from ui.bloc_evenements import BlocEvenements
from ui.lien_web_console import (
    AIDE_LIEN_CONSOLE,
    LIBELLE_LIEN_CONSOLE,
    ouvrir_lien_console,
)
from ui.helpers import (
    DynamicTabWidget,
    FlowLayout,
    GraphiqueCourbe,
    TuileTendance,
    ZoneDefilante,
    confirm_action,
    show_error,
)

# Commandes serveur (format JSON, une ligne par conteneur).
_CMD_PS = "docker ps -a --no-trunc --format '{{json .}}'"
_CMD_STATS = "docker stats --no-stream --format '{{json .}}'"
# Volumes et montages liés : lus par la page Stockage (`modules/stockage.py`).

_UNITES_MEMOIRE = {
    "b": 1,
    "kb": 1000,
    "mb": 1000**2,
    "gb": 1000**3,
    "kib": 1024,
    "mib": 1024**2,
    "gib": 1024**3,
    "tb": 1000**4,
    "tib": 1024**4,
}

# Protocoles publiés qui ne parlent pas HTTP. Une liste négative conserve les
# interfaces web sur ports personnalisés tout en évitant d'ouvrir au navigateur
# les bases, SSH, SMTP ou les brokers les plus courants.
_PORTS_NON_WEB = {
    21, 22, 25, 53, 110, 143, 465, 587, 993, 995,
    1883, 3306, 5432, 6379, 11211, 27017,
}


def _memoire_en_octets(valeur: str) -> float | None:
    """Convertit une valeur Docker telle que ``42MiB`` en octets."""
    match = re.fullmatch(r"\s*([\d.,]+)\s*([kmgt]?i?b)\s*", valeur or "", re.I)
    if not match:
        return None
    unite = match.group(2).lower()
    facteur = _UNITES_MEMOIRE.get(unite)
    if facteur is None:
        return None
    try:
        return float(match.group(1).replace(",", ".")) * facteur
    except ValueError:
        return None


def _formater_memoire(octets: float) -> str:
    if octets >= 1024**3:
        return f"{octets / 1024**3:.1f} GiB"
    if octets >= 1024**2:
        return f"{octets / 1024**2:.0f} MiB"
    if octets >= 1024:
        return f"{octets / 1024:.0f} KiB"
    return f"{octets:.0f} B"


def resume_ressources(application: ApplicationVue, stats: dict) -> tuple[str, str]:
    """CPU et mémoire cumulés pour les conteneurs d'une application."""
    connus = [stats[c.name] for c in application.conteneurs if c.name in stats]
    if not connus:
        return ("—", "—")
    cpu = f"{sum(stat.cpu_pct for stat in connus):.1f} %"
    memoires = [_memoire_en_octets(stat.mem_used) for stat in connus]
    memoires_connues = [valeur for valeur in memoires if valeur is not None]
    memoire = _formater_memoire(sum(memoires_connues)) if memoires_connues else "—"
    return cpu, memoire


def couleur_application(application: ApplicationVue) -> str:
    """Couleur synthétique : rouge, orange, vert, puis gris à l'arrêt."""
    # Conteneurs attendus seulement : le collecteur Glances arrêté exprès
    # (interrupteur de Supervision) ne colore pas l'application en orange.
    membres = conteneurs_attendus(application)
    if any(c.health == "unhealthy" for c in membres):
        return COLORS["danger"]
    if any(c.health == "starting" or c.state == "restarting" for c in membres):
        return COLORS["warning"]
    actifs = sum(1 for c in membres if c.running)
    if actifs == len(membres):
        return COLORS["success"]
    if actifs:
        return COLORS["warning"]
    return COLORS["text_light"]


def horodatage_fr(valeur: str) -> str:
    """Horodatage Glances (ISO) → « JJ/MM/AAAA HH:MM:SS » ; tel quel si illisible."""
    try:
        return datetime.strptime(str(valeur).strip(), glances.FORMAT_HORODATAGE).strftime(
            "%d/%m/%Y %H:%M:%S"
        )
    except ValueError:
        return str(valeur)


def fond_pastille(couleur: str) -> str:
    """Fond léger assorti à une couleur d'état (pastille de statut)."""
    correspondance = {
        COLORS["success"]: COLORS["success_soft"],
        COLORS["warning"]: COLORS["warning_soft"],
        COLORS["danger"]: COLORS["danger_soft"],
    }
    return correspondance.get(couleur, COLORS["bg_alt"])


def applications_a_signaler(applications: list[ApplicationVue]) -> list[tuple[str, str]]:
    """(nom, phrase) des applications qui demandent l'attention, la pire d'abord.

    Sert au bandeau d'alerte du tableau de bord : une seule ligne lisible
    plutôt que des cartes toutes colorées. Une application entièrement
    arrêtée n'est pas signalée (arrêt souvent voulu) ; une application
    partiellement active ou en mauvaise santé l'est. Un conteneur facultatif
    arrêté (collecteur d'historique de Glances) ne compte pas.
    """
    graves, moyennes = [], []
    for application in applications:
        membres = conteneurs_attendus(application)
        if not membres:
            continue
        actifs = sum(1 for c in membres if c.running)
        if any(c.health == "unhealthy" for c in membres):
            graves.append((application.nom, "est en mauvaise santé"))
        elif 0 < actifs < len(membres):
            moyennes.append((
                application.nom,
                f"tourne à moitié : {actifs} conteneur{'s' if actifs > 1 else ''} "
                f"sur {len(membres)}",
            ))
    return graves + moyennes


def textes_carte(application: ApplicationVue, stats: dict) -> dict:
    """Textes et couleur d'une carte d'application, sans Qt.

    Sert à la construction ET à la mise à jour sur place de la carte : la
    carte n'est jamais recréée pour un simple changement de données."""
    etat, niveau = etat_application(application)
    # Compte « actifs/total » sur les conteneurs attendus (même règle que la
    # couleur et l'état) : Glances sans son collecteur affiche « 1/1 ».
    attendus = conteneurs_attendus(application)
    actifs = sum(1 for c in attendus if c.running)
    total = len(attendus)
    # « partiellement active (1/2) » porte déjà son compte : pas de doublon.
    libelle = etat.split(" (")[0].capitalize()
    # Pastille orange d'un conteneur qui (re)démarre : le dire, plutôt
    # qu'un « Active » orange qui se contredit.
    if any(c.state == "restarting" for c in application.conteneurs):
        libelle = "Redémarre"
    elif niveau == "ok" and any(c.health == "starting" for c in application.conteneurs):
        libelle = "Démarre"

    cpu, memoire = resume_ressources(application, stats)

    services = [c.service for c in application.conteneurs if c.service]
    detail = ", ".join(services[:3])
    if len(services) > 3:
        detail += f" +{len(services) - 3}"
    if not detail:
        detail = application.conteneurs[0].name if application.conteneurs else "—"

    return {
        "titre": application.nom,
        "statut": f"{libelle} · {actifs}/{total}",
        "couleur": couleur_application(application),
        "ressources": f"CPU  {cpu}     Mémoire  {memoire}",
        "detail": detail,
    }


def cartes_a_reconstruire(ids_affiches: list[str], ids_nouveaux: list[str]) -> bool:
    """Vrai seulement si la liste des applications a changé (ajout, retrait
    ou nouvel ordre) : il faut alors replacer les cartes dans la grille. Sinon
    les cartes existantes sont seulement mises à jour sur place, ce qui évite
    qu'elles disparaissent puis réapparaissent à chaque rafraîchissement."""
    return list(ids_affiches) != list(ids_nouveaux)


def cartes_a_retirer_et_creer(
    ids_affiches: list[str], ids_nouveaux: list[str]
) -> tuple[list[str], list[str]]:
    """(cartes à détruire, cartes à créer) quand la liste change.

    Une application qui change seulement de place (démarrée ou arrêtée, elle
    remonte ou descend dans le tri) garde sa carte : elle est déplacée, pas
    recréée, donc rien ne clignote."""
    nouveaux = set(ids_nouveaux)
    affiches = set(ids_affiches)
    a_retirer = [i for i in ids_affiches if i not in nouveaux]
    a_creer = [i for i in ids_nouveaux if i not in affiches]
    return a_retirer, a_creer


class CarteApplication(QFrame):
    """Carte sélectionnable d'une application Docker.

    Construite une fois ; `mettre_a_jour` change ensuite ses textes sans
    toucher aux widgets (pas de clignotement)."""

    clicked = Signal(str)
    double_clicked = Signal(str)

    def __init__(self, application: ApplicationVue, stats: dict, parent=None):
        super().__init__(parent)
        self.application_id = application.identifiant
        self._couleur = ""
        self._selectionnee = False
        self.setObjectName("carteApplication")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedWidth(270)
        # Le contenu naturel tient autour de 90 px (titre et pastille sur la
        # même ligne) : un plancher de 96 évite la bande vide en bas.
        self.setMinimumHeight(96)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

        boite = QVBoxLayout(self)
        boite.setContentsMargins(14, 12, 14, 12)
        boite.setSpacing(7)

        # Ligne de titre : nom à gauche, pastille d'état à droite. La couleur
        # ne vit plus que dans cette pastille (plus de bordure colorée).
        entete = QHBoxLayout()
        entete.setSpacing(common_styles.PAD_V + 2)
        self._titre = QLabel()
        self._titre.setWordWrap(True)
        self._titre.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-size:{common_styles.FONT_PT}px; "
            "font-weight:600; border:none; background:transparent;"
        )
        entete.addWidget(self._titre, 1)

        # Pastille d'état : son style dépend de la couleur, posé dans mettre_a_jour.
        self._statut = QLabel()
        entete.addWidget(self._statut, 0, Qt.AlignTop)
        boite.addLayout(entete)

        self._ressources = QLabel()
        self._ressources.setStyleSheet(
            f"color:{COLORS['text_secondary']}; border:none; background:transparent;"
        )
        boite.addWidget(self._ressources)

        self._sous_titre = QLabel()
        self._sous_titre.setWordWrap(True)
        self._sous_titre.setStyleSheet(
            f"color:{COLORS['text_light']}; font-size:11px; "
            "border:none; background:transparent;"
        )
        boite.addWidget(self._sous_titre)
        boite.addStretch(1)

        for enfant in self.findChildren(QLabel):
            enfant.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setToolTip("Double-cliquer pour ouvrir la fiche de l'application")
        self.mettre_a_jour(application, stats)
        self.set_selectionnee(False)

    @staticmethod
    def _poser_texte(label: QLabel, texte: str) -> None:
        # Ne touche au label que si le texte change : pas de relayout inutile.
        if label.text() != texte:
            label.setText(texte)

    def mettre_a_jour(self, application: ApplicationVue, stats: dict) -> None:
        """Met à jour les textes de la carte sans la reconstruire."""
        textes = textes_carte(application, stats)
        self._poser_texte(self._titre, textes["titre"])
        self._poser_texte(self._statut, textes["statut"])
        self._poser_texte(self._ressources, textes["ressources"])
        self._poser_texte(self._sous_titre, textes["detail"])
        # La feuille de style de la pastille n'est reposée que si la couleur
        # change (un setStyleSheet force un nouveau calcul du style).
        if textes["couleur"] != self._couleur:
            self._couleur = textes["couleur"]
            self._statut.setStyleSheet(
                f"color:{self._couleur}; background:{fond_pastille(self._couleur)}; "
                f"font-size:{common_styles.FONT_PT_SM - 2}px; font-weight:600; border:none; "
                f"border-radius:{common_styles.RADIUS_PILL}px; padding:2px 8px;"
            )

    def set_selectionnee(self, selectionnee: bool):
        # Rien à faire si l'état ne change pas (sauf au premier passage, où le
        # style n'a pas encore été posé).
        if selectionnee == self._selectionnee and self.styleSheet():
            return
        self._selectionnee = selectionnee
        # Carte neutre ; la sélection se voit par un trait d'accent plus épais.
        bordure = COLORS["primary"] if selectionnee else COLORS["border"]
        epaisseur = 2 if selectionnee else 1
        self.setStyleSheet(
            f"QFrame#carteApplication {{ background:{COLORS['card_bg']}; "
            f"border:{epaisseur}px solid {bordure}; "
            f"border-radius:{common_styles.RADIUS}px; }}"
            f"QFrame#carteApplication:hover {{ border-color:"
            f"{COLORS['primary'] if selectionnee else COLORS['border_hover']}; }}"
        )

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.application_id)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.double_clicked.emit(self.application_id)
        super().mouseDoubleClickEvent(event)


class DashboardPage(QWidget):
    """Vue rapide des applications Docker, verdict et supervision."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._config = services.config
        self._busy = False                 # un cycle ps/stats est-il en cours ?
        self._refresh_generation = 0
        self._refresh_pending: set[str] = set()
        self._session_generation = 0
        # Les sondes de lecture ne doivent pas rendre les actions indisponibles.
        # Les actions Docker demandées par l'utilisateur restent en revanche
        # séquentielles : un clic supplémentaire est mis en file et sera lancé
        # quand l'action précédente aura rendu la main.
        self._action_running = False
        self._action_queue = deque()
        self._refresh_after_busy = False
        self._stats: dict = {}             # dernières stats connues {nom: ContainerStats}
        self._containers: list[ContainerInfo] = []
        self._applications: list[ApplicationVue] = []
        self._application_selectionnee_id = ""
        self._cartes: dict[str, CarteApplication] = {}

        # Supervision avancée via Glances (marge dashboard) : "" tant qu'aucun
        # conteneur Glances n'a été repéré dans `docker ps` (voir core/glances.py).
        self._glances_conteneur = ""
        self._glances_historique: list[dict] = []
        # Historique du collecteur serveur : lu EN ENTIER une fois (~2,5 Mo),
        # puis seulement ses derniers points à chaque rafraîchissement (~6 Ko).
        # `_lecture_historique_en_cours` évite d'empiler une 2e lecture complète
        # derrière une première encore en route.
        self._historique_serveur_complet = False
        self._lecture_historique_en_cours = False
        # Historique en mémoire de Glances 5 : lu une fois quand le collecteur
        # est absent ou coupé (voir `_charger_historique_glances`), puis relu
        # quand des relevés en direct ont été manqués (`_combler_trou_glances`).
        self._historique_glances_lu = False
        self._combler_trou_glances = False
        # Interrupteur du collecteur : vrai pendant qu'on aligne l'interrupteur
        # sur l'état réel (pas une demande de l'utilisateur), et pendant qu'un
        # start/stop demandé est en route.
        self._maj_interrupteur = False
        self._interrupteur_en_cours = False
        self._glances_busy = False
        self._glances_busy_generation: int | None = None
        # Collecteur optionnel (brique 75) : présent, le tableau de bord arrête
        # de sonder Glances lui-même et relit ce que le conteneur écrit — une
        # seule source, y compris pour les tuiles/arbres (voir
        # `_maj_glances_detection`).
        self._collecteur_historique_conteneur = ""
        # Fenêtre d'historique affichée dans les courbes (brique 76) : "1 h"
        # tant qu'on ne sait pas si le collecteur existe (c'est ce que couvre
        # de toute façon le sondage direct local, ~50 min) ; `None` force la
        # première mise à jour de disponibilité à s'exécuter au moins une fois.
        self._fenetre_secondes = glances.FENETRES_HISTORIQUE[0][1]
        self._fenetres_dispo: bool | None = None
        self._fenetre_initialisee = False

        self._build()

        # Auto-rafraîchissement périodique, suspendu quand la page est masquée.
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._auto_tick)
        self._apply_refresh_interval()
        self._timer.start()

        # Rafraîchit dès que la connexion SSH s'établit.
        self._ssh.state_changed.connect(self._on_ssh_state)

    def _on_ssh_state(self, state: str):
        if state != "connecté":
            # Avant tout changement (coupure, autre serveur) : les relevés pas
            # encore copiés vont dans le fichier du serveur qu'on quitte.
            self._enregistrer_historique_local(force=True)
        # Invalide tous les callbacks encore en vol. C'est indispensable lors
        # d'un changement de profil : une réponse de l'ancien serveur ne doit
        # jamais repeupler le tableau de bord du nouveau.
        self._refresh_generation += 1
        self._session_generation += 1
        self._busy = False
        self._refresh_pending.clear()
        self._glances_busy = False
        self._glances_busy_generation = None
        self._historique_serveur_complet = False
        self._lecture_historique_en_cours = False
        self._historique_glances_lu = False
        self._combler_trou_glances = False
        self._interrupteur_en_cours = False
        # Une opération mise en file pour un serveur ne doit jamais être
        # rejouée sur le profil auquel on vient de se connecter.
        self._action_queue.clear()
        self._action_running = False
        self._refresh_after_busy = False
        if state == "connecté":
            # Force une redétection propre (connexion ou changement de profil) :
            # l'historique local pourrait sinon rester celui d'un autre serveur.
            self._glances_conteneur = ""
            self._glances_historique = []
            self._collecteur_historique_conteneur = ""
            self._fenetre_secondes = glances.FENETRES_HISTORIQUE[0][1]
            self._fenetres_dispo = None
            self._fenetre_initialisee = False
            self._switch_periode.set_index(0)
            self._hist_memoire.clear()
            self._reseau_avant = None
            self._hist_reseau.clear()
            self._lecture_reseau_en_cours = False
            # La partie « santé » se relit seule à la connexion (son propre
            # abonnement) : un affichage de la page juste après n'a pas à la
            # relancer une seconde fois.
            self._sante_lue_a = time.monotonic()
            self.refresh(avec_sante=False)
            return

        self._containers = []
        self._applications = []
        self._stats = {}
        self._application_selectionnee_id = ""
        self._rebuild_cards()
        self._summary.setText("Non connecté.")
        self._allumage = ""
        self._hist_memoire.clear()
        self._reseau_avant = None
        self._hist_reseau.clear()
        self._sante_memoire_lue = self._sante_disques_lus = False
        self._sante_lue_a = None
        self._maj_visibilite_tuiles(glances_present=False)
        self._glances_absent_label.setVisible(True)
        self._glances_contenu.setVisible(False)

    # ------------------------------------------------------------------ UI
    @staticmethod
    def _creer_arbre(colonnes: list[str], etirees: set[int], racine_visible: bool = False) -> QTreeWidget:
        """Un `QTreeWidget` stylé GUSH — factorise ce que conteneurs/volumes/binds
        répétaient à l'identique. `etirees` : indices de colonnes en `Stretch`,
        les autres en `ResizeToContents`."""
        arbre = QTreeWidget()
        arbre.setColumnCount(len(colonnes))
        arbre.setHeaderLabels(colonnes)
        arbre.setStyleSheet(get_table_style())
        arbre.setAlternatingRowColors(False)
        arbre.setRootIsDecorated(racine_visible)
        arbre.setSelectionMode(QAbstractItemView.SingleSelection)
        arbre.setSortingEnabled(True)
        header = arbre.header()
        for i in range(len(colonnes)):
            mode = QHeaderView.Stretch if i in etirees else QHeaderView.ResizeToContents
            header.setSectionResizeMode(i, mode)
        return arbre

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 8, 20, 16)
        layout.setSpacing(12)

        # Santé serveur fusionnée (relooking 2026) : la logique de l'ancienne
        # page (lectures, seuils, historique, ménage, redémarrage) vit toujours
        # dans `modules/sante.py`. Ses cartes sont rangées dans nos onglets ;
        # le widget lui-même reste caché (parent posé AVANT de le cacher).
        self._sante = sante_mod.SantePage(self._services, integree=True)
        self._sante.setParent(self)
        self._sante.hide()
        self._allumage = ""
        self._hist_memoire: deque[float] = deque(maxlen=60)
        # Débit réseau du serveur (tuile « Réseau ») : dernière lecture des
        # compteurs, courbe des derniers débits, lecture en route.
        self._reseau_avant = None
        self._hist_reseau: deque[float] = deque(maxlen=60)
        self._lecture_reseau_en_cours = False
        # Vignettes de statut des autres pages (sauvegardes, mises à jour…),
        # reçues de la fenêtre principale : (id, texte, niveau, destination).
        self._vignettes: list = []
        self._sante_memoire_lue = False
        self._sante_disques_lus = False
        self._dernier_point: dict = {}

        title = QLabel("Tableau de bord")
        apply_title_style_to_label(title, "main")
        layout.addWidget(title)

        # Bandeau récapitulatif + bouton de rafraîchissement.
        top = QHBoxLayout()
        self._summary = QLabel("Chargement…")
        # Le compte de conteneurs grandit avec le nombre de services installés
        # (constaté le 17/08/2026) : sans retour à la ligne, cette phrase finit
        # par imposer sa largeur à toute la page.
        self._summary.setWordWrap(True)
        self._summary.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:13px;")
        # Facteur 1 : le résumé prend la largeur libre au lieu de se replier
        # sur deux lignes à côté d'un espace vide.
        top.addWidget(self._summary, 1)

        self._reload_btn = QPushButton("Rafraîchir")
        apply_button_style_to_widget(self._reload_btn, "secondary")
        # Clic = geste explicite : la partie santé peut demander le mot de passe sudo.
        self._reload_btn.clicked.connect(lambda: self.refresh(interactif=True))
        top.addWidget(self._reload_btn)
        layout.addLayout(top)

        # Onglets plutôt qu'un splitter empilé : chaque onglet a TOUTE la
        # hauteur de la page — même motif que `sauvegardes.py`
        # (`DynamicTabWidget`). L'onglet Stockage est devenu la page Stockage.
        self._tabs = DynamicTabWidget()
        # Barre d'onglets native masquée au profit d'un SegmentedSwitch, plus
        # cohérent avec le reste de l'appli — branché dans les deux sens.
        self._onglets_switch = SegmentedSwitch(["Vue d'ensemble", "Supervision"])
        self._tabs.tabBar().hide()
        self._onglets_switch.changed.connect(self._tabs.setCurrentIndex)
        self._tabs.currentChanged.connect(self._onglets_switch.set_index)
        layout.addWidget(self._onglets_switch, 0, Qt.AlignLeft)
        layout.addWidget(self._tabs, 1)

        # ------------------ VUE RAPIDE DES APPLICATIONS ------------------
        containers_widget = QWidget()
        containers_layout = QVBoxLayout(containers_widget)
        containers_layout.setContentsMargins(0, 0, 0, 0)
        containers_layout.setSpacing(10)

        # L'aide, les tuiles Glances et les cartes défilent ENSEMBLE ; seule la
        # barre d'actions (sur l'application sélectionnée) reste fixe en bas.
        # Quand les cartes étaient seules dans la zone défilante, l'aide et les
        # tuiles leur laissaient une centaine de pixels sur un petit écran.
        self._cartes_scroll = ZoneDefilante()
        vue = self._cartes_scroll.nouveau_contenu(espacement=10)
        containers_layout.addWidget(self._cartes_scroll, 1)

        # Bandeau d'alerte : la (ou les) application(s) qui demandent
        # l'attention, en une phrase. Masqué quand tout va bien.
        # Bandeau de verdict : TOUT ce qui demande l'attention (applications,
        # mémoire, disques, état physique, conteneurs en difficulté), chaque
        # ligne étant un lien vers l'endroit qui le montre en détail.
        self._bandeau_alerte = QLabel("")
        self._bandeau_alerte.setWordWrap(True)
        self._bandeau_alerte.setTextFormat(Qt.RichText)
        self._bandeau_alerte.setOpenExternalLinks(False)
        self._bandeau_alerte.linkActivated.connect(self._lien_bandeau)
        vue.addWidget(self._bandeau_alerte)
        self._bandeau_alerte.setVisible(False)
        self._application_alerte_id = ""

        # Rangée de mesures Glances (marge dashboard) : masquée tant qu'aucun
        # conteneur Glances n'est détecté. FlowLayout pour rester responsive —
        # les 4 tuiles s'enchaînent puis passent à la ligne selon la largeur.
        # Tuiles de tendance (même langage que la fiche App') : mémoire et
        # disque système toujours (lus par la partie santé), charge et
        # température seulement quand Glances est détecté.
        self._glances_strip = QWidget()
        self._tuiles_grille = QGridLayout(self._glances_strip)
        self._tuiles_grille.setContentsMargins(0, 0, 0, 0)
        self._tuiles_grille.setSpacing(12)
        self._tuile_charge = TuileTendance("Charge (5 min)", COLORS["info"])
        self._tuile_memoire = TuileTendance("Mémoire", COLORS["accent_alt"])
        self._tuile_disque = TuileTendance("Disque système", COLORS["primary_canard"])
        # Réseau : PAS via Glances (08/12/2026). Glances n'est pas sur le réseau
        # de l'hôte et ne voit que les interfaces de SON conteneur (constaté sur
        # le vrai serveur : `lo` et `eth0` du conteneur) — la courbe « Débit
        # réseau » de Supervision est donc retirée. La tuile lit les compteurs
        # du serveur lui-même (`/proc/net/dev`, voir `refresh`), en
        # direct seulement : rien n'est historisé.
        self._tuile_reseau = TuileTendance("Réseau", COLORS["accent"])
        self._tuile_capteurs = TuileTendance("Température", COLORS["danger"])
        self._tuiles = (self._tuile_charge, self._tuile_memoire, self._tuile_disque,
                        self._tuile_reseau, self._tuile_capteurs)
        self._tuiles_glances = (self._tuile_charge, self._tuile_capteurs)
        self._colonnes_tuiles = 0
        self._glances_visible = False
        # Parent posé tout de suite (grille) : une tuile sans parent jamais
        # affichée compte comme « cachée » pour Qt et serait oubliée.
        for index, tuile in enumerate(self._tuiles):
            self._tuiles_grille.addWidget(tuile, 0, index)
        vue.addWidget(self._glances_strip)
        self._maj_visibilite_tuiles(glances_present=False)

        self._cartes_widget = QWidget()
        self._cartes_widget.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.MinimumExpanding)
        # Les cartes se partagent toute la largeur (plus de vide à droite) :
        # recalculé à chaque redimensionnement, voir `_ajuster_largeur_cartes`.
        self._cartes_widget.installEventFilter(self)
        self._cartes_layout = FlowLayout(self._cartes_widget, marge=2, espacement=12, centrer=False)
        vue.addWidget(self._cartes_widget)

        # Derniers événements (ancienne page Accueil) : sous les applications.
        # La fenêtre principale les pousse (`definir_evenements`) et branche
        # « Tout l'historique… » (`brancher_historique`).
        self._bloc_evenements = BlocEvenements(self._services)
        vue.addSpacing(8)
        vue.addWidget(self._bloc_evenements)
        vue.addStretch(1)  # le vide éventuel va sous les événements, pas entre

        # Barre d'actions sur l'application sélectionnée. FlowLayout (et non une
        # grille à colonnes figées) : les boutons s'enchaînent horizontalement
        # et passent à la ligne dès qu'ils ne tiennent plus dans la largeur
        # réellement disponible, plutôt que de tronquer ou d'imposer une
        # largeur minimale à toute la page (constaté le 17/08/2026, même
        # famille de bug que l'Installation/Apps/Sauvegardes ; revu le
        # 19/08/2026 pour une vraie adaptation à la largeur, pas seulement un
        # nombre de colonnes réduit).
        #
        # Relooking 2026 : une seule action en aplat (Ouvrir l'interface web), les autres en
        # bouton secondaire ou discret. Le rouge/vert/ambre des boutons pleins
        # disparaît : Arrêter reste discret et passe toujours par
        # `confirm_action`, qui montre la commande exacte.
        actions_widget = QWidget()
        actions_widget.setObjectName("barreCommandes")
        actions_widget.setAttribute(Qt.WA_StyledBackground, True)
        actions_widget.setStyleSheet(
            f"#barreCommandes {{ background:{COLORS['card_bg']}; "
            f"border:1px solid {COLORS['border']}; "
            f"border-radius:{common_styles.RADIUS}px; }}"
        )
        actions = FlowLayout(actions_widget, marge=common_styles.PAD_V + 2, espacement=6)

        # Nom de l'application choisie, en tête de la barre.
        self._label_selection = QLabel("Choisissez une application")
        self._label_selection.setStyleSheet(
            f"color:{COLORS['text_secondary']}; font-weight:600; "
            f"padding:{common_styles.PAD_V}px {common_styles.PAD_V}px;"
        )
        actions.addWidget(self._label_selection)

        self._open_web_btn = QPushButton("Ouvrir l'interface web")
        apply_button_style_to_widget(self._open_web_btn, "primary")
        self._open_web_btn.clicked.connect(self._action_open_web)
        actions.addWidget(self._open_web_btn)

        self._restart_btn = QPushButton("Redémarrer")
        apply_button_style_to_widget(self._restart_btn, "secondary")
        self._restart_btn.clicked.connect(self._action_restart)
        actions.addWidget(self._restart_btn)

        self._start_btn = QPushButton("Démarrer")
        apply_button_style_to_widget(self._start_btn, "subtle")
        self._start_btn.clicked.connect(self._action_start)
        actions.addWidget(self._start_btn)

        self._stop_btn = QPushButton("Arrêter")
        apply_button_style_to_widget(self._stop_btn, "subtle")
        self._stop_btn.clicked.connect(self._action_stop)
        actions.addWidget(self._stop_btn)

        self._logs_btn = QPushButton("Voir les logs")
        apply_button_style_to_widget(self._logs_btn, "secondary")
        self._logs_btn.clicked.connect(self._action_logs)
        actions.addWidget(self._logs_btn)
        # Visible seulement si la page Logs (brique 02) est présente. Après
        # `addWidget` : un bouton encore sans parent qu'on rend visible
        # s'affiche une fraction de seconde comme fenêtre indépendante.
        self._logs_btn.setVisible(self._services.page_exists("logs"))

        # Gestes rares rangés dans un menu « Plus » : la barre tient sur une
        # ligne même sur un écran 13 pouces. Des QAction gardent la même API
        # que les anciens boutons (setEnabled, setToolTip).
        self._plus_btn = QPushButton("Plus")
        apply_button_style_to_widget(self._plus_btn, "subtle")
        menu_plus = QMenu(self._plus_btn)
        menu_plus.setToolTipsVisible(True)
        self._hosts_btn = menu_plus.addAction("Accès local (hosts)")
        self._hosts_btn.setToolTip(
            "Joindre les services par leur domaine depuis ce PC, "
            "sans passer par la box (fichier hosts local)."
        )
        self._hosts_btn.triggered.connect(self._action_hosts)
        # Lien qui survit à l'app : confié au ssh du système, dans une console.
        self._lien_console_btn = menu_plus.addAction(LIBELLE_LIEN_CONSOLE)
        self._lien_console_btn.setToolTip(AIDE_LIEN_CONSOLE)
        self._lien_console_btn.triggered.connect(self._action_lien_console)
        self._stop_tunnel_btn = menu_plus.addAction("Arrêter la redirection")
        self._stop_tunnel_btn.triggered.connect(self._action_stop_tunnel)
        self._plus_btn.setMenu(menu_plus)
        actions.addWidget(self._plus_btn)

        containers_layout.addWidget(actions_widget)

        self._tabs.addTab(containers_widget, "Vue d'ensemble")


        # ------------------ VOLET SUPERVISION (Glances) ------------------
        # Toujours présent (pas de segment qui apparaît/disparaît — `SegmentedSwitch`
        # a une liste fixe) : masqué par un message tant que Glances n'est pas
        # détecté, exactement comme la carte fail2ban de `modules/sante.py`.
        supervision_scroll = QScrollArea()
        supervision_scroll.setWidgetResizable(True)
        supervision_scroll.setFrameShape(QScrollArea.NoFrame)
        supervision_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # Gardée pour `set_params(carte=…)` : un renvoi (Mises à jour → « Aller
        # redémarrer le serveur ») amène la carte voulue sous les yeux.
        self._supervision_scroll = supervision_scroll

        supervision_widget = QWidget()
        supervision_scroll.setWidget(supervision_widget)
        supervision_layout = QVBoxLayout(supervision_widget)
        supervision_layout.setContentsMargins(0, 0, 0, 0)
        supervision_layout.setSpacing(10)

        self._glances_absent_label = QLabel(
            "Glances n'est pas détecté sur ce serveur : cet onglet reste vide "
            "tant qu'aucun conteneur Glances n'apparaît dans la liste ci-contre."
        )
        self._glances_absent_label.setWordWrap(True)
        self._glances_absent_label.setStyleSheet(f"color:{COLORS['text_light']};")
        supervision_layout.addWidget(self._glances_absent_label)

        self._glances_contenu = QWidget()
        contenu_layout = QVBoxLayout(self._glances_contenu)
        contenu_layout.setContentsMargins(0, 0, 0, 0)
        contenu_layout.setSpacing(14)
        self._glances_contenu.setVisible(False)

        def _bloc_courbe(titre: str) -> tuple[QWidget, GraphiqueCourbe]:
            bloc = QWidget()
            bloc_layout = QVBoxLayout(bloc)
            bloc_layout.setContentsMargins(0, 0, 0, 0)
            bloc_layout.setSpacing(4)
            libelle = QLabel(titre)
            libelle.setStyleSheet(f"color:{COLORS['text_secondary']}; font-weight:600;")
            bloc_layout.addWidget(libelle)
            courbe = GraphiqueCourbe()
            bloc_layout.addWidget(courbe)
            return bloc, courbe

        # Fenêtre d'historique affichée (brique 76) : toujours visible (même
        # sans collecteur, où seul « 1 h » a un sens) — les segments plus
        # longs se grisent plutôt que de disparaître, cohérent avec le reste
        # de l'appli (carte fail2ban grisée, page Disque sans sudo…).
        fenetre_row = QWidget()
        fenetre_layout = QHBoxLayout(fenetre_row)
        fenetre_layout.setContentsMargins(0, 0, 0, 0)
        fenetre_layout.setSpacing(10)
        libelle_fenetre = QLabel("Historique affiché")
        libelle_fenetre.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:12px;")
        fenetre_layout.addWidget(libelle_fenetre)
        self._switch_periode = SegmentedSwitch(
            [libelle for libelle, _secondes in glances.FENETRES_HISTORIQUE],
            style="underline",
        )
        self._switch_periode.changed.connect(self._on_periode_changee)
        fenetre_layout.addWidget(self._switch_periode)
        fenetre_layout.addStretch(1)
        # Interrupteur du collecteur : visible seulement s'il est installé
        # (en marche ou arrêté). Il suit l'état RÉEL du conteneur, relu à
        # chaque rafraîchissement : un collecteur relancé sans le vouloir
        # (Dockge, étape rejouée) le fait repasser sur « activé ».
        self._libelle_interrupteur = QLabel("Garder l'historique sur le serveur")
        self._libelle_interrupteur.setStyleSheet(
            f"color:{COLORS['text_secondary']}; font-size:12px;"
        )
        self._interrupteur_collecteur = ToggleSwitch(checked=True)
        infobulle_interrupteur = (
            "Activé : le serveur note son état toutes les 20 secondes et garde "
            "environ 3 jours, même application fermée.\n"
            "Coupé : plus aucune écriture sur le disque du serveur ; les courbes "
            "ne couvrent que la dernière heure (mémoire de Glances, puis relevés "
            "en direct). L'historique déjà noté est conservé.\n"
            "Une relance de toute la pile Glances (depuis Dockge, ou en rejouant "
            "l'étape du parcours) le réactive : l'interrupteur le montrera."
        )
        self._libelle_interrupteur.setToolTip(infobulle_interrupteur)
        self._interrupteur_collecteur.setToolTip(infobulle_interrupteur)
        self._interrupteur_collecteur.toggled.connect(self._on_interrupteur_collecteur)
        fenetre_layout.addWidget(self._libelle_interrupteur)
        fenetre_layout.addWidget(self._interrupteur_collecteur)
        contenu_layout.addWidget(fenetre_row)
        self._libelle_interrupteur.setVisible(False)
        self._interrupteur_collecteur.setVisible(False)

        # Visible seulement si le collecteur serveur (brique 75) est détecté :
        # c'est lui qui porte de vrais horodatages ; sans lui, l'historique
        # reste local et ne dit rien d'utile sur « depuis quand ».
        self._label_periode_historique = QLabel("")
        self._label_periode_historique.setStyleSheet(
            f"color:{COLORS['text_light']}; font-size:12px;"
        )
        self._label_periode_historique.setVisible(False)
        contenu_layout.addWidget(self._label_periode_historique)

        bloc_charge, self._courbe_charge = _bloc_courbe("Charge moyenne (5 min)")
        contenu_layout.addWidget(bloc_charge)
        # Mémoire vive (+ swap s'il existe) : vient de Glances comme les autres
        # courbes, donc survit à la fermeture de l'appli quand le collecteur
        # tourne (la tuile « Mémoire » de la Vue d'ensemble, elle, ne garde
        # que les dernières minutes).
        bloc_memoire, self._courbe_memoire = _bloc_courbe("Mémoire vive")
        contenu_layout.addWidget(bloc_memoire)
        bloc_disque, self._courbe_disque = _bloc_courbe("Débit disque")
        contenu_layout.addWidget(bloc_disque)
        bloc_temperature, self._courbe_temperature = _bloc_courbe("Température maximale")
        contenu_layout.addWidget(bloc_temperature)

        proc_title = QLabel("Processus les plus gourmands")
        proc_title.setStyleSheet(f"color:{COLORS['text_secondary']}; font-weight:600;")
        contenu_layout.addWidget(proc_title)
        self._proc_tree = self._creer_arbre(["Processus", "CPU %", "RAM %"], etirees={0})
        self._proc_tree.setMinimumHeight(140)
        contenu_layout.addWidget(self._proc_tree)
        # Pas de tableau S.M.A.R.T. ici (retiré le 16/11/2026, brique 79) : le
        # Glances posé par le parcours n'a ni le plugin `smart` ni accès aux
        # disques, le tableau n'a jamais rien affiché.
        # À la place, un renvoi vers la carte qui lit `smartctl`.
        renvoi_smart = QLabel("L'état physique des disques se lit dans la page Stockage, onglet Disques.")
        renvoi_smart.setStyleSheet(f"color:{COLORS['text_secondary']};")
        contenu_layout.addWidget(renvoi_smart)

        supervision_layout.addWidget(self._glances_contenu)
        # Venu de Santé : ce qui se surveille dans la durée, puis, à part en
        # bas, le seul geste lourd (redémarrer la machine).
        supervision_layout.addWidget(self._sante.cartes["conteneurs"])
        supervision_layout.addWidget(self._sante.cartes["f2b"])
        supervision_layout.addWidget(self._sante.cartes["redemarrage"])
        supervision_layout.addStretch(1)

        self._tabs.addTab(supervision_scroll, "Supervision")

        self._update_actions_enabled()

        self._sante.alertes_changees.connect(self._maj_bandeau_alerte)
        self._sante.memoire_lue.connect(self._on_memoire)
        self._sante.disques_lus.connect(self._on_disques)
        self._sante.allumage_lu.connect(self._on_allumage)

    # -------------------------------------------------- partie santé
    _ONGLETS = {"vue": 0, "supervision": 1}

    @property
    def sante(self):
        """Partie santé (lectures, seuils, historique) : la page Stockage en
        reçoit l'état physique des disques et les cartes d'espace / ménage."""
        return self._sante

    def set_params(self, onglet: str = "", carte: str = "", **_ignore):
        """Ouvre un onglet (« vue », « supervision ») : sert aux anciens liens
        vers Santé serveur et aux vignettes de l'Accueil. « stockage » (ancien
        onglet) ouvre désormais la page Stockage, onglet Disques.

        `carte` (« redemarrage », « conteneurs », « f2b ») fait défiler
        l'onglet Supervision jusqu'à cette carte : le bouton « Redémarrer le
        serveur » est tout en bas, sous les courbes, et resterait invisible."""
        cle = " ".join(str(onglet or "").split()).lower()
        if cle == "stockage":
            self._services.open_page("stockage", onglet="disques")
            return
        index = self._ONGLETS.get(cle)
        if index is not None:
            self._tabs.setCurrentIndex(index)
        widget_carte = self._sante.cartes.get(str(carte or "").strip())
        if widget_carte is not None and cle == "supervision":
            # Différé : juste après le changement d'onglet, la mise en page
            # n'est pas encore faite et le défilement viserait à côté.
            QTimer.singleShot(
                0, lambda: self._supervision_scroll.ensureWidgetVisible(widget_carte)
            )

    def _on_memoire(self, utilise: int, total: int, pct: int, niveau: str):
        self._sante_memoire_lue = True
        self._hist_memoire.append(float(pct))
        self._tuile_memoire.definir(
            f"{pct} %", list(self._hist_memoire),
            "Mémoire vive utilisée (relue à chaque rafraîchissement)",
            detail=f"{utilise / 1024:.1f} / {total / 1024:.1f} Go".replace(".", ","),
            niveau=niveau,
        )
        self._maj_bandeau_alerte()

    def _on_disques(self, disques: list):
        self._sante_disques_lus = True
        systeme = next((d for d in disques if d.target == "/"), None)
        if systeme is None and disques:
            systeme = max(disques, key=lambda d: d.pct)
        if systeme is None:
            return
        self._tuile_disque.definir_jauge(
            f"{systeme.pct} %", systeme.pct, sante_mod.disk_level(systeme.pct),
            detail=f"{sante_mod.taille_df_fr(systeme.avail)} libres sur "
                   f"{sante_mod.taille_df_fr(systeme.size)}",
            info_bulle=f"Remplissage de {systeme.target} — détail dans la page Stockage",
        )
        self._maj_bandeau_alerte()

    def _on_allumage(self, texte: str):
        self._allumage = texte
        self._update_summary()

    def _maj_visibilite_tuiles(self, glances_present: bool):
        self._glances_visible = glances_present
        for tuile in self._tuiles_glances:
            tuile.setVisible(glances_present)
        self._colonnes_tuiles = 0  # force le recalcul de la grille
        self._ajuster_tuiles()

    _TUILE_LARGEUR_MIN = 170

    def _ajuster_tuiles(self):
        """Tuiles visibles sur autant de colonnes que la largeur le permet."""
        if not hasattr(self, "_tuiles"):
            return
        # Visibilité d'après l'état voulu, pas `isHidden()` : avant le premier
        # affichage de la page, Qt considère encore tout le monde caché.
        visibles = [t for t in self._tuiles
                    if self._glances_visible or t not in self._tuiles_glances]
        if not visibles:
            return
        zone = getattr(self, "_cartes_widget", None)
        largeur = (zone.width() if zone is not None else 0) or self.width()
        colonnes = max(1, min(len(visibles), (largeur + 12) // (self._TUILE_LARGEUR_MIN + 12)))
        if colonnes < len(visibles):
            # Rangées équilibrées : 5 tuiles sur 4 colonnes laisseraient une
            # orpheline ; on préfère 3 + 2.
            rangees = -(-len(visibles) // colonnes)
            colonnes = -(-len(visibles) // rangees)
        if colonnes == self._colonnes_tuiles:
            return
        self._colonnes_tuiles = colonnes
        for tuile in self._tuiles:
            self._tuiles_grille.removeWidget(tuile)
        for index, tuile in enumerate(visibles):
            self._tuiles_grille.addWidget(tuile, index // colonnes, index % colonnes)
        for colonne in range(len(self._tuiles)):
            self._tuiles_grille.setColumnStretch(colonne, 1 if colonne < colonnes else 0)

    def _apply_refresh_interval(self):
        try:
            seconds = int(self._config.get("refresh_seconds"))
        except (KeyError, TypeError, ValueError):
            seconds = 10
        self._timer.setInterval(max(2, seconds) * 1000)

    # -------------------------------------------------- rafraîchissement
    def showEvent(self, event):
        """Rafraîchit dès que la page redevient visible."""
        super().showEvent(event)
        self._apply_refresh_interval()
        # Santé relue au plus toutes les 5 min en revenant sur la page
        # (relecture bêta lot 4, O1) : `docker system df` parcourt tous les
        # volumes et `du` tout le disque de sauvegarde, à chaque aller-retour.
        self.refresh(avec_sante=self._sante_a_relire())

    # Délai sous lequel un retour sur la page ne relit pas la partie santé.
    _DELAI_RELECTURE_SANTE_S = 300

    def _sante_a_relire(self) -> bool:
        """Vrai si la santé n'a pas été lue depuis `_DELAI_RELECTURE_SANTE_S`."""
        lue = getattr(self, "_sante_lue_a", None)
        return lue is None or time.monotonic() - lue >= self._DELAI_RELECTURE_SANTE_S

    def _auto_tick(self):
        """Tick du minuteur : ignoré si la page est masquée ou la fenêtre inactive."""
        if not self.isVisible():
            return
        window = self.window()
        if window is not None and not window.isActiveWindow():
            return
        # Sondage léger : Docker + Glances, et la mémoire pour sa mini-courbe.
        # Le reste de la partie santé (disques, S.M.A.R.T., fail2ban…) change
        # lentement : relu à l'ouverture de la page et sur « Rafraîchir ».
        self.refresh(avec_sante=False, avec_memoire=True)

    def refresh(self, avec_sante: bool = True, interactif: bool = False,
                avec_memoire: bool = False):
        """Lance `docker ps` puis `docker stats` (volumes et montages liés : page Stockage).

        `avec_sante` : relance aussi toutes les lectures de la partie santé
        (ouverture de la page, clic « Rafraîchir », préchargement à la connexion).
        `interactif` : clic explicite, la partie santé peut demander sudo.
        """
        if avec_sante and self._ssh.is_connected():
            self._sante_lue_a = time.monotonic()
            self._sante.refresh(interactif=interactif)
        if self._busy or not self._ssh.is_connected():
            return
        self._refresh_generation += 1
        generation = self._refresh_generation
        self._busy = True
        self._refresh_pending = {"ps"}
        # Une seule commande pour `docker ps`, les compteurs réseau et (au
        # sondage automatique) la mémoire : 1 canal SSH au lieu de 3
        # (relecture bêta lot 4, O2). Chaque partie garde son code de retour.
        parties = [_CMD_PS]
        lire_reseau = not self._lecture_reseau_en_cours
        if lire_reseau:
            self._lecture_reseau_en_cours = True
            parties.append(glances.CMD_RESEAU_HOTE)
        if avec_memoire:
            parties.append(sante_mod.build_free_cmd())
        session = self._session_generation

        def recu(result, g=generation):
            morceaux = separer_groupe(result, len(parties))
            # Partie en échec (docker refusé, arrêté…) : sa commande et son
            # message vont au Journal, où renvoie la page.
            tracer_parties_en_echec(parties, result, morceaux)
            self._on_ps(morceaux[0], g)
            rang = 1
            if lire_reseau:
                self._on_reseau_hote(morceaux[rang], session)
                rang += 1
            if avec_memoire and session == self._session_generation:
                self._sante.memoire_recue(morceaux[rang])

        self._ssh.run_async(commande_groupee(parties), recu, auto=True)

    # ------------------------------------------- débit réseau du serveur
    def _on_reseau_hote(self, result, session: int) -> None:
        if session != self._session_generation:
            return
        self._lecture_reseau_en_cours = False
        if result.exit_code != 0:
            return  # lecture ratée : on garde la dernière valeur affichée
        lecture = glances.parser_reseau_hote(result.stdout)
        debit = glances.debit_reseau_hote(self._reseau_avant, lecture)
        if lecture is not None:
            self._reseau_avant = lecture
        if debit is None:
            return  # première lecture (ou serveur redémarré) : rien à comparer
        recu, envoye = debit
        self._hist_reseau.append(recu + envoye)
        self._tuile_reseau.definir(
            glances.formater_kbps(recu + envoye), list(self._hist_reseau),
            "Débit de la carte réseau du serveur, entre deux rafraîchissements",
            detail=f"↓ {glances.formater_kbps(recu)} · ↑ {glances.formater_kbps(envoye)}",
        )

    def _finish_refresh_part(self, generation: int, part: str) -> None:
        if generation != self._refresh_generation:
            return
        self._refresh_pending.discard(part)
        if self._refresh_pending:
            return
        self._busy = False
        self._run_deferred_refresh()

    def _on_ps(self, result, generation: int):
        if generation != self._refresh_generation:
            return
        if result.exit_code != 0:
            self._containers = []
            self._applications = []
            self._stats = {}
            self._application_selectionnee_id = ""
            self._glances_conteneur = ""
            self._collecteur_historique_conteneur = ""
            self._maj_visibilite_tuiles(glances_present=False)
            self._glances_absent_label.setVisible(True)
            self._glances_contenu.setVisible(False)
            self._rebuild_cards()
            self._summary.setText("Impossible de lister les conteneurs (voir le journal).")
            self._finish_refresh_part(generation, "ps")
            return
        self._containers = parse_docker_ps(result.stdout)
        try:
            chemin = services_perso.services_json_path(self._config)
            declares = services_perso.charger(chemin)
        except Exception:
            declares = []
        self._applications = regrouper_applications(self._containers, declares)
        self._rebuild_cards()
        self._update_summary()
        self._maj_glances_detection(generation)
        # Les stats arrivent ensuite : l'UI affiche déjà les états.
        self._refresh_pending.add("stats")
        self._ssh.run_async(
            _CMD_STATS, lambda result, g=generation: self._on_stats(result, g),
            auto=True,
        )
        self._finish_refresh_part(generation, "ps")

    def _on_stats(self, result, generation: int):
        if generation != self._refresh_generation:
            return
        if result.exit_code != 0:
            self._stats = {}
        else:
            self._stats = parse_docker_stats(result.stdout)
        self._rebuild_cards()
        self._finish_refresh_part(generation, "stats")

    def _refresh_after_actions(self):
        """Rafraîchit après une action, ou juste après la sonde en cours."""
        if self._busy:
            self._refresh_after_busy = True
            return
        self.refresh(avec_sante=False)

    def _run_deferred_refresh(self):
        if not self._refresh_after_busy:
            return
        self._refresh_after_busy = False
        QTimer.singleShot(0, lambda: self.refresh(avec_sante=False))

    # ------------------------------------------------------------- cartes
    def _rebuild_cards(self):
        """Met les cartes à jour, en conservant l'application sélectionnée.

        Les cartes ne sont reconstruites que si la liste des applications a
        changé ; sinon chacune met seulement ses textes à jour (avant, tout
        était détruit puis recréé à chaque relevé `ps` ET `stats`, d'où le
        clignotement)."""
        ids = [application.identifiant for application in self._applications]
        if self._application_selectionnee_id not in ids:
            self._application_selectionnee_id = ""

        if not cartes_a_reconstruire(list(self._cartes), ids):
            for application in self._applications:
                carte = self._cartes[application.identifiant]
                carte.mettre_a_jour(application, self._stats)
                carte.set_selectionnee(
                    application.identifiant == self._application_selectionnee_id
                )
            self._maj_bandeau_alerte()
            self._update_actions_enabled()
            return

        # La liste a changé : les cartes des applications toujours présentes
        # sont GARDÉES et seulement replacées dans le nouvel ordre (une
        # application démarrée ou arrêtée change de place dans le tri) ; seules
        # les cartes des applications disparues sont détruites.
        a_retirer, _a_creer = cartes_a_retirer_et_creer(list(self._cartes), ids)
        # On vide la grille sans détruire les widgets : ils y sont remis juste après.
        while self._cartes_layout.count():
            self._cartes_layout.takeAt(0)
        for identifiant in a_retirer:
            carte = self._cartes.pop(identifiant)
            # Cachée tout de suite : sinon elle resterait peinte à son ancienne
            # place, par-dessus les autres, jusqu'à sa destruction différée.
            carte.hide()
            carte.deleteLater()

        cartes: dict[str, CarteApplication] = {}
        for application in self._applications:
            carte = self._cartes.get(application.identifiant)
            if carte is None:
                # Parent posé dès la construction (règle de parentage).
                carte = CarteApplication(application, self._stats, self._cartes_widget)
                carte.clicked.connect(self._selectionner_application)
                carte.double_clicked.connect(self._ouvrir_fiche_application)
            else:
                carte.mettre_a_jour(application, self._stats)
            carte.set_selectionnee(
                application.identifiant == self._application_selectionnee_id
            )
            cartes[application.identifiant] = carte
            self._cartes_layout.addWidget(carte)
        # Même ordre que la grille : c'est lui que compare `cartes_a_reconstruire`.
        self._cartes = cartes
        self._ajuster_largeur_cartes()
        self._cartes_widget.adjustSize()
        self._maj_bandeau_alerte()
        self._update_actions_enabled()

    # Largeur mini d'une carte et espacement (celui du FlowLayout des cartes).
    _CARTE_LARGEUR_MIN = 230
    _CARTES_ESPACEMENT = 12

    def eventFilter(self, objet, evenement):
        if objet is getattr(self, "_cartes_widget", None) and evenement.type() == QEvent.Resize:
            self._ajuster_largeur_cartes()
            self._ajuster_tuiles()
        return super().eventFilter(objet, evenement)

    def _ajuster_largeur_cartes(self):
        """Autant de colonnes que la largeur le permet, cartes de même largeur."""
        cartes = list(getattr(self, "_cartes", {}).values())
        if not cartes:
            return
        dispo = self._cartes_widget.width() - 4  # marge=2 de chaque côté
        pas = self._CARTE_LARGEUR_MIN + self._CARTES_ESPACEMENT
        colonnes = max(1, min(len(cartes), (dispo + self._CARTES_ESPACEMENT) // pas))
        largeur = max(
            self._CARTE_LARGEUR_MIN // 2,
            (dispo - self._CARTES_ESPACEMENT * (colonnes - 1)) // colonnes,
        )
        for carte in cartes:
            if carte.width() != largeur:
                carte.setFixedWidth(largeur)

    _LIGNES_VERDICT_MAX = 4

    def _maj_bandeau_alerte(self):
        """Verdict : applications à signaler + points d'attention de la partie
        santé, le plus grave d'abord, chacun en lien vers son détail."""
        if not hasattr(self, "_sante"):
            return
        lignes: list[tuple[str, str, str]] = []  # (niveau, html, lien)
        for nom, phrase in applications_a_signaler(self._applications):
            identifiant = next((a.identifiant for a in self._applications if a.nom == nom), "")
            niveau = "danger" if phrase.startswith("est en mauvaise") else "warning"
            lignes.append((niveau, f"<b>{html.escape(nom)}</b> {html.escape(phrase)}",
                           f"app:{identifiant}"))
        for niveau, texte, onglet in self._sante.alertes():
            lignes.append((niveau, html.escape(texte), f"onglet:{onglet}"))
        # Sauvegardes, mises à jour, micrologiciels : ce que disaient les
        # vignettes de l'ancien Accueil, avec un lien vers l'endroit qui règle.
        for chip_id, texte, niveau, _destination in self._vignettes_utiles():
            if niveau in ("warning", "danger"):
                lignes.append((niveau, html.escape(texte), f"vignette:{chip_id}"))
        lignes.sort(key=lambda l: 0 if l[0] == "danger" else 1)

        if not lignes:
            # « Tout va bien » seulement quand mémoire ET disques ont été lus :
            # avant, ce serait rassurer sans rien savoir.
            if self._sante_memoire_lue and self._sante_disques_lus and self._applications:
                # Les vignettes au vert, en petit : ce qui a été vérifié.
                verts = " · ".join(html.escape(t) for _i, t, n, _d in self._vignettes_utiles()
                                   if n == "ok")
                suite = (f"<br><span style='color:{COLORS['text_secondary']};'>{verts}</span>"
                         if verts else "")
                self._bandeau_alerte.setText(
                    "<b>Tout va bien.</b> Applications, mémoire et disques sont dans le vert."
                    + suite
                )
                self._style_bandeau(COLORS["success"])
                self._bandeau_alerte.setVisible(True)
            else:
                self._bandeau_alerte.setVisible(False)
            self._application_alerte_id = ""
            return

        lien = f"color:{COLORS['text_primary']}; text-decoration:none;"
        visibles = lignes[: self._LIGNES_VERDICT_MAX]
        if len(lignes) == 1:
            entete = ""
        else:
            entete = f"<b>{len(lignes)} points demandent ton attention</b><br>"
        corps = "<br>".join(
            f"<span style='color:{COLORS['danger'] if n == 'danger' else COLORS['warning']};'>●</span>"
            f"&nbsp;<a href='{cible}' style='{lien}'>{texte}</a>"
            for n, texte, cible in visibles
        )
        reste = len(lignes) - len(visibles)
        if reste:
            corps += f"<br>… et {reste} autre{'s' if reste > 1 else ''}."
        self._bandeau_alerte.setText(entete + corps)
        grave = any(n == "danger" for n, _t, _c in lignes)
        self._style_bandeau(COLORS["danger"] if grave else COLORS["warning"])
        self._bandeau_alerte.setVisible(True)
        premiere_app = next((c for _n, _t, c in lignes if c.startswith("app:")), "")
        self._application_alerte_id = premiere_app[4:]

    # Vignettes déjà dites par la partie santé (ses propres alertes, plus
    # précises) : ne pas les répéter dans le verdict.
    _VIGNETTES_DEJA_DITES = ("conteneurs", "disque", "etat_disques")

    def definir_vignettes(self, vignettes) -> None:
        """Vignettes de statut des autres pages, reprises par le verdict."""
        self._vignettes = list(vignettes)
        self._maj_bandeau_alerte()

    def definir_evenements(self, evenements, jours: int) -> None:
        self._bloc_evenements.definir(evenements, jours)

    def brancher_historique(self, ouvrir_historique) -> None:
        self._bloc_evenements.brancher_historique(ouvrir_historique)

    def _vignettes_utiles(self):
        return [v for v in self._vignettes if v[0] not in self._VIGNETTES_DEJA_DITES]

    def _style_bandeau(self, couleur: str):
        style = (
            f"color:{COLORS['text_primary']}; background:{fond_pastille(couleur)}; "
            f"border:1px solid {COLORS['border']}; border-left:4px solid {couleur}; "
            f"border-radius:{common_styles.RADIUS}px; "
            f"padding:{common_styles.PAD_V + 2}px {common_styles.PAD_H - 2}px;"
        )
        # Appelé à chaque relevé `ps` et `stats` : Qt ignore un texte identique
        # mais recalcule TOUJOURS une feuille de style reposée.
        if self._bandeau_alerte.styleSheet() != style:
            self._bandeau_alerte.setStyleSheet(style)

    def _lien_bandeau(self, cible: str):
        """Lien du verdict : sélectionne l'application, ou ouvre l'onglet concerné."""
        genre, _, valeur = str(cible).partition(":")
        if genre == "app" and valeur:
            self._tabs.setCurrentIndex(0)
            self._selectionner_application(valeur)
        elif genre == "onglet":
            self.set_params(onglet=valeur)
        elif genre == "vignette":
            destination = next((d for i, _t, _n, d in self._vignettes if i == valeur), None)
            if destination is not None:
                page_id, params = destination
                self._services.open_page(page_id, **params)

    def _update_summary(self):
        applications = len(self._applications)
        total = len(self._containers)
        actifs = sum(1 for c in self._containers if c.running)
        arretes = total - actifs
        malades = sum(1 for c in self._containers if c.health == "unhealthy")
        texte = (
            f"{applications} application{'s' if applications > 1 else ''} · "
            f"{total} conteneur{'s' if total > 1 else ''} · "
            f"{actifs} actif{'s' if actifs > 1 else ''} · "
            f"{arretes} arrêté{'s' if arretes > 1 else ''}"
        )
        if malades:
            texte += f" · {malades} en mauvaise santé"
        if getattr(self, "_allumage", ""):
            texte += f" · serveur allumé depuis {self._allumage}"
        self._summary.setText(texte)

    # --------------------------------------- supervision Glances (marge)
    def _maj_glances_detection(self, generation: int):
        """Cherche un conteneur Glances (et son collecteur optionnel, brique
        75) dans la liste déjà obtenue par `docker ps` (brique 01) : AUCUN
        appel dédié, donc aucun coût quand ils sont absents, et une détection
        qui se corrige toute seule si l'un apparaît/disparaît (renommage,
        arrêt) — pas d'état à faire vieillir.
        """
        conteneur = glances.detecter_conteneur(self._containers)
        collecteur = glances.detecter_collecteur(self._containers)
        if conteneur != self._glances_conteneur:
            self._glances_conteneur = conteneur
            if conteneur and not collecteur and not self._glances_historique:
                self._glances_historique = glances.charger_historique(
                    glances.historique_json_path(self._config)
                )
            self._maj_visibilite_tuiles(glances_present=bool(conteneur))
            self._glances_absent_label.setVisible(not conteneur)
            self._glances_contenu.setVisible(bool(conteneur))
        self._collecteur_historique_conteneur = collecteur
        self._maj_interrupteur_collecteur(glances.etat_collecteur(self._containers))
        self._label_periode_historique.setVisible(bool(collecteur))
        self._maj_disponibilite_fenetres(bool(collecteur))
        if not collecteur:
            # Collecteur disparu : s'il revient, son fichier sera relu en entier.
            self._historique_serveur_complet = False
        else:
            # Collecteur (re)venu : s'il repart un jour, Glances sera relu.
            self._historique_glances_lu = False
        if conteneur and not collecteur and not self._historique_glances_lu:
            self._charger_historique_glances(conteneur)
        if collecteur and not self._lecture_historique_en_cours:
            # Le collecteur est la source unique : plus de sondage direct de
            # Glances tant qu'il est détecté (tuiles, courbes ET arbres
            # processus viennent tous du même fichier).
            increment = self._historique_serveur_complet
            self._lecture_historique_en_cours = True
            self._ssh.run_async(
                glances.commande_lecture_historique_serveur(
                    self._dossier_historique_serveur(), complet=not increment
                ),
                lambda result, s=self._session_generation, inc=increment:
                    self._on_historique_serveur(result, s, inc),
                auto=True,
            )
        elif conteneur and not self._glances_busy:
            self._glances_busy = True
            self._glances_busy_generation = generation
            self._ssh.run_async(
                glances.build_snapshot_cmd(conteneur),
                lambda result, g=generation: self._on_glances_snapshot(result, g),
                auto=True,
            )

    # Copie locale de l'historique Glances : réécrite au plus toutes les 5 min
    # (et à la fermeture), plus à chaque relevé de 10 s (relecture bêta lot 4, O4).
    _DELAI_ECRITURE_HISTORIQUE_S = 300

    def _enregistrer_historique_local(self, force: bool = False) -> None:
        """Sans `force` : l'historique vient de changer, écriture si le délai
        est passé. Avec `force` : écrit ce qui n'a pas encore été écrit."""
        if not force:
            self._historique_modifie = True
        if not getattr(self, "_historique_modifie", False):
            return
        derniere = getattr(self, "_historique_ecrit_a", None)
        maintenant = time.monotonic()
        if (not force and derniere is not None
                and maintenant - derniere < self._DELAI_ECRITURE_HISTORIQUE_S):
            return
        if not self._glances_historique:
            return
        try:
            glances.enregistrer_historique(
                glances.historique_json_path(self._config), self._glances_historique
            )
        except OSError as exc:
            journal.err(f"Historique local des relevés non enregistré : {exc}")
            return
        self._historique_ecrit_a = maintenant
        self._historique_modifie = False

    def fermer_services(self) -> None:
        """Fermeture de l'appli : dernière copie locale de l'historique."""
        self._enregistrer_historique_local(force=True)

    def _charger_historique_glances(self, conteneur: str) -> None:
        """Sans collecteur : charge ce que Glances 5 garde en mémoire (les ~50
        dernières minutes en sont retenues),
        pour que les courbes ne repartent pas de zéro à chaque connexion."""
        self._historique_glances_lu = True
        # Mode figé AU LANCEMENT : un relevé en direct peut redemander une
        # relecture pendant que celle-ci est en route. Lu au retour, le drapeau
        # serait consommé par la mauvaise lecture, et la suivante écraserait
        # les relevés en direct (et leur température).
        combler = self._combler_trou_glances
        self._combler_trou_glances = False
        self._ssh.run_async(
            glances.build_historique_glances_cmd(conteneur),
            lambda result, s=self._session_generation, c=combler:
                self._on_historique_glances(result, s, c),
        )

    def _on_historique_glances(self, result, session: int, combler: bool = False) -> None:
        if session != self._session_generation or self._collecteur_historique_conteneur:
            return  # autre serveur, ou le collecteur a repris la main entre-temps
        if result.exit_code != 0:
            return  # Glances injoignable : les relevés en direct suffiront
        importes = glances.points_depuis_historique_glances(result.stdout)
        if not importes:
            return
        if combler:
            # Relecture après des relevés manqués : seuls les trous sont
            # bouchés, les relevés en direct (avec température) restent.
            self._glances_historique = glances.combler_trous(
                self._glances_historique, importes
            )
        else:
            self._glances_historique = glances.inserer_historique_glances(
                self._glances_historique, importes
            )
        self._enregistrer_historique_local()
        self._rendre_courbes()

    # ------------------------------------- interrupteur du collecteur serveur
    def _maj_interrupteur_collecteur(self, etat: str) -> None:
        """Aligne l'interrupteur sur l'état réel du collecteur ("" = absent)."""
        present = bool(etat)
        self._libelle_interrupteur.setVisible(present)
        self._interrupteur_collecteur.setVisible(present)
        if not present or self._interrupteur_en_cours:
            return
        self._maj_interrupteur = True
        try:
            self._interrupteur_collecteur.setChecked(etat == "marche")
        finally:
            self._maj_interrupteur = False

    def _on_interrupteur_collecteur(self, active: bool) -> None:
        if self._maj_interrupteur or self._interrupteur_en_cours:
            return
        cmd = glances.commande_interrupteur_collecteur(active)
        if active:
            titre = "Reprendre l'historique serveur"
            description = (
                "Relancer le collecteur : le serveur notera de nouveau son état "
                "toutes les 20 secondes. La période où il était coupé restera vide."
            )
        else:
            titre = "Mettre en pause l'historique serveur"
            description = (
                "Arrêter le collecteur : plus aucune écriture sur le disque du "
                "serveur. Glances continue de tourner et l'historique déjà noté "
                "est conservé. Les courbes ne couvriront plus que la dernière heure."
            )
        if not confirm_action(self, titre, description, cmd, danger=False):
            # Annulé : l'interrupteur revient où il était.
            self._maj_interrupteur = True
            try:
                self._interrupteur_collecteur.setChecked(not active)
            finally:
                self._maj_interrupteur = False
            return
        self._interrupteur_en_cours = True
        session = self._session_generation

        def on_done(result):
            if session != self._session_generation:
                return
            self._interrupteur_en_cours = False
            if result.exit_code != 0:
                show_error(
                    self,
                    "Échec : " + titre[0].lower() + titre[1:],
                    result.stderr.strip() or f"Code de retour {result.exit_code}.",
                )
            else:
                evenement = getattr(self._services, "evenement", None)
                if evenement is not None:
                    evenement(
                        "supervision",
                        "Historique serveur relancé" if active
                        else "Historique serveur mis en pause",
                        "info", "",
                    )
            # L'état réel (relu par `docker ps`) remet l'interrupteur à sa place.
            self._refresh_after_actions()

        self._ssh.run_async(cmd, on_done)

    def _maj_disponibilite_fenetres(self, dispo: bool) -> None:
        """Grise/dégrise les fenêtres 12h/1j/3j (brique 76) selon que le
        collecteur serveur existe — sans lui, l'historique local ne couvre
        qu'environ 50 min (`core.glances.MAX_POINTS`), donc rien au-delà de
        « 1 h » n'a de sens. Ne fait rien si la disponibilité n'a pas changé
        (appelée à chaque rafraîchissement, ~10 s)."""
        if dispo == self._fenetres_dispo:
            return
        self._fenetres_dispo = dispo
        infobulle = "" if dispo else "Nécessite le collecteur d'historique serveur (parcours Docker, étape Glances)."
        for i in range(1, len(glances.FENETRES_HISTORIQUE)):
            self._switch_periode.set_segment_enabled(i, dispo, infobulle)
        if dispo and not self._fenetre_initialisee:
            # Premier collecteur détecté : plusieurs jours d'historique existent
            # déjà quelque part — autant en montrer plus qu'une heure d'emblée,
            # sans présumer que l'utilisateur ira le choisir lui-même.
            self._fenetre_initialisee = True
            self._switch_periode.set_index(2)  # « 1 j »
            self._fenetre_secondes = glances.FENETRES_HISTORIQUE[2][1]
        elif not dispo:
            self._switch_periode.set_index(0)
            self._fenetre_secondes = glances.FENETRES_HISTORIQUE[0][1]

    def _on_periode_changee(self, index: int) -> None:
        if not (0 <= index < len(glances.FENETRES_HISTORIQUE)):
            return
        self._fenetre_secondes = glances.FENETRES_HISTORIQUE[index][1]
        self._rendre_courbes()

    def _dossier_historique_serveur(self) -> str:
        stacks_dir = str(self._config.get("stacks_dir") or "/opt/stacks")
        return posixpath.join(stacks_dir, "glances/historique")

    def _on_historique_serveur(self, result, session: int, increment: bool):
        # Filtré par SESSION (connexion / profil) et non par rafraîchissement :
        # la lecture complète peut durer plus d'un tour sur une ligne lente, et
        # la jeter à chaque nouveau tour empêcherait de jamais la terminer.
        if session != self._session_generation:
            return
        self._lecture_historique_en_cours = False
        if result.exit_code != 0:
            return  # fichier pas encore écrit par le conteneur, ou coupure — on réessaiera
        points, dernier = glances.parser_fichier_historique_serveur(result.stdout)
        if increment:
            points, trou = glances.fusionner_points(self._glances_historique, points)
            if trou:
                # Des points ont pu être manqués (veille du PC…) : relecture complète au prochain tour.
                self._historique_serveur_complet = False
        else:
            self._historique_serveur_complet = True
        self._glances_historique = points
        if points:
            self._appliquer_point(points[-1])
        self._appliquer_dernier(dernier)
        self._rendre_courbes()

    def _on_glances_snapshot(self, result, generation: int):
        if generation != self._refresh_generation:
            if generation == self._glances_busy_generation:
                self._glances_busy = False
                self._glances_busy_generation = None
            return
        self._glances_busy = False
        self._glances_busy_generation = None
        if result.exit_code != 0:
            return  # instantané raté : on garde le dernier connu, pas de fausse alerte
        snapshot = glances.parser_snapshot(result.stdout)
        if not snapshot.ok:
            return
        point = glances.point_depuis_snapshot(snapshot)
        # Relevés manqués depuis le dernier point (page masquée, fenêtre en
        # arrière-plan, veille) : la mémoire de Glances sera relue au prochain
        # rafraîchissement pour boucher le trou (18/12/2026, demande de Yannis).
        # Seuil : au moins 3 rafraîchissements, pour qu'un réglage lent ne
        # déclenche pas une relecture à chaque fois.
        seuil = max(glances.ECART_RELEVES_MANQUES, 3 * self._timer.interval() // 1000)
        if (not self._collecteur_historique_conteneur
                and glances.releves_manques(self._glances_historique, datetime.now(), seuil)):
            self._historique_glances_lu = False
            self._combler_trou_glances = True
        self._appliquer_point(point)
        self._appliquer_dernier(glances.dernier_depuis_snapshot(snapshot))
        self._glances_historique = glances.ajouter_point(self._glances_historique, point)
        self._enregistrer_historique_local()
        self._rendre_courbes()

    # Les deux chemins (sondage direct OU lecture du fichier du collecteur)
    # convergent ici : mêmes widgets remplis de la même façon, quelle que soit
    # la source — `_appliquer_point` lit le schéma compact (`point_depuis_snapshot`),
    # `_appliquer_dernier` le schéma « dernier » (`dernier_depuis_snapshot`).
    def _appliquer_point(self, point: dict):
        """Dernier point Glances : retenu, les tuiles sont remplies (avec leur
        courbe) dans `_rendre_courbes`, une fois l'historique à jour."""
        self._dernier_point = dict(point)

    def _remplir_tuiles_glances(self):
        point = self._dernier_point
        if not point:
            return
        # Tendance de la dernière heure, quelle que soit la fenêtre des grandes courbes.
        recents = glances.filtrer_historique_recent(self._glances_historique, 3600)[-60:]
        bulle = "Tendance de la dernière heure (Glances)"

        temperature = point.get("temperature_max", 0.0)
        if point.get("temperature_label"):
            self._tuile_capteurs.definir(
                f"{temperature:.0f} °C",
                [p["temperature_max"] for p in glances.points_avec(recents, "temperature_max")],
                bulle, detail=glances.libelle_capteur(point["temperature_label"]),
                niveau=glances.niveau_temperature(temperature),
            )
        else:
            self._tuile_capteurs.definir("—", (), "Aucun capteur remonté par Glances")

        charge_pct = point.get("charge_pct", 0.0)
        self._tuile_charge.definir(
            f"{charge_pct:.0f} %", [p.get("charge_pct", 0.0) for p in recents], bulle,
            detail=f"load average {point.get('charge_min5', 0.0):.2f}".replace(".", ","),
            niveau=glances.niveau_charge(charge_pct / 100),
        )

    def _appliquer_dernier(self, dernier: dict):
        self._proc_tree.clear()
        for proc in dernier.get("processus", [])[:5]:
            self._proc_tree.addTopLevelItem(QTreeWidgetItem([
                str(proc.get("nom", "?")),
                f"{proc.get('cpu_pct', 0.0):.1f}",
                f"{proc.get('mem_pct', 0.0):.1f}",
            ]))
        # Un collecteur déjà installé peut encore écrire une clé `disques_smart`
        # (toujours vide) dans « dernier » : elle est simplement ignorée.

    def _rendre_courbes(self):
        self._remplir_tuiles_glances()
        # Fenêtre choisie (brique 76) : filtre par rapport au DERNIER point de
        # l'historique complet, pas à l'heure du PC — sinon une coupure de
        # plusieurs heures ferait disparaître tout l'historique reçu du serveur.
        historique = glances.filtrer_historique_recent(
            self._glances_historique, self._fenetre_secondes
        )
        horodatages = [p.get("horodatage", "") for p in historique]

        if self._collecteur_historique_conteneur and historique:
            self._label_periode_historique.setText(
                f"Du {horodatage_fr(horodatages[0])} au {horodatage_fr(horodatages[-1])}"
            )

        charges_pct = [p.get("charge_pct", 0.0) for p in historique]
        self._courbe_charge.definir(
            [(charges_pct, COLORS["primary"])],
            format_valeur=lambda v: f"{v:.0f} %",
            plancher_amplitude=20.0,  # évite qu'un bruit de 2-3 % ne s'étire sur toute la hauteur
            horodatages=horodatages,
        )

        # Mémoire : un collecteur pas encore mis à jour n'en écrit pas → `None`
        # (courbe interrompue) plutôt qu'une plongée à 0 %. Même axe de temps
        # que les autres courbes. Le swap n'apparaît que si le serveur en a.
        memoire = [self._mesure(p, "memoire_pct") for p in historique]
        series_memoire = [(memoire, COLORS["accent_alt"])]
        legende_memoire = [("mémoire vive", COLORS["accent_alt"])]
        if any("swap_pct" in p for p in historique):
            series_memoire.append(
                ([self._mesure(p, "swap_pct") for p in historique], COLORS["warning"])
            )
            legende_memoire.append(("swap", COLORS["warning"]))
        self._courbe_memoire.definir(
            series_memoire,
            legende=legende_memoire if len(series_memoire) > 1 else None,
            format_valeur=lambda v: f"{v:.0f} %",
            plancher_amplitude=20.0,
            horodatages=horodatages,
        )

        # Plancher à 128 Ko/s : un disque calme ne doit pas s'afficher comme un
        # pic dramatique — voir la docstring de `GraphiqueCourbe.definir`.
        # `miroir=True` : lecture et écriture ne se croisent jamais (l'une
        # monte, l'autre descend) et ne peuvent plus se cacher l'une l'autre.
        # La courbe de débit disque
        # est celle où le recouvrement des deux lignes se voyait le plus
        # (constaté par Yannis — une pointe de lecture masquait l'écriture).
        lecture_hist = [p.get("disque_lecture_kbps", 0.0) for p in historique]
        ecriture_hist = [p.get("disque_ecriture_kbps", 0.0) for p in historique]
        self._courbe_disque.definir(
            [(lecture_hist, COLORS["primary_canard"]), (ecriture_hist, COLORS["accent_alt"])],
            legende=[("lecture", COLORS["primary_canard"]), ("écriture", COLORS["accent_alt"])],
            format_valeur=glances.formater_kbps,
            plancher_amplitude=128.0,
            horodatages=horodatages,
            miroir=True,
        )

        # Température : l'historique lu dans la mémoire de Glances n'en a pas
        # (Glances ne la garde pas) → `None` sur ces points. MÊME axe de temps
        # que les courbes du dessus (18/12/2026, constaté par Yannis : avec ses
        # seuls points, 4 minutes de relevés s'étalaient sur toute la largeur,
        # sous des courbes couvrant 1 h).
        self._courbe_temperature.definir(
            [([self._mesure(p, "temperature_max") for p in historique], COLORS["danger"])],
            format_valeur=lambda v: f"{v:.0f} °C",
            plancher_amplitude=10.0,
            horodatages=horodatages,
        )

    @staticmethod
    def _mesure(point: dict, cle: str) -> float | None:
        """Valeur numérique de `cle` dans un point, None si absente (mêmes
        règles que `glances.points_avec`)."""
        return float(point[cle]) if glances.points_avec([point], cle) else None

    def _selectionner_application(self, application_id: str):
        self._application_selectionnee_id = application_id
        for identifiant, carte in self._cartes.items():
            carte.set_selectionnee(identifiant == application_id)
        self._update_actions_enabled()

    def _ouvrir_fiche_application(self, application_id: str):
        self._selectionner_application(application_id)
        self._services.open_page(
            "apps", onglet="applications_v1", application_id=application_id
        )

    def _selected_application(self) -> ApplicationVue | None:
        return next(
            (
                application
                for application in self._applications
                if application.identifiant == self._application_selectionnee_id
            ),
            None,
        )

    # --------------------------------------------------------- actions
    def _update_actions_enabled(self):
        application = self._selected_application()
        membres = list(application.conteneurs) if application else []
        actifs = [conteneur for conteneur in membres if conteneur.running]
        # `_busy` ne concerne que les sondes de lecture du tableau de bord. Le
        # service SSH sait ouvrir plusieurs canaux et mettre les suivants en
        # attente ; il n'y a donc aucune raison de bloquer les gestes utilisateur
        # pendant `docker ps`, `docker stats` ou la collecte Glances.
        disponible = application is not None
        # Nom de l'application en tête de la barre (absent des doublures de test).
        label = getattr(self, "_label_selection", None)
        if label is not None:
            label.setText(application.nom if application else "Choisissez une application")
            style = (
                f"color:{COLORS['text_primary' if application else 'text_light']}; "
                f"font-weight:600; padding:{common_styles.PAD_V}px {common_styles.PAD_V}px;"
            )
            # Appelé à chaque relevé : style reposé seulement s'il change.
            if label.styleSheet() != style:
                label.setStyleSheet(style)
        self._start_btn.setEnabled(disponible and len(actifs) < len(membres))
        self._stop_btn.setEnabled(disponible and bool(actifs))
        self._restart_btn.setEnabled(disponible and bool(actifs))
        self._logs_btn.setEnabled(disponible and bool(membres))

        web = [c for c in actifs if web_port_candidates(extract_web_ports(c.ports))]
        tunnels = [c for c in membres if self._tunnel_actif(c.name)]
        self._open_web_btn.setEnabled(disponible and bool(web))
        # Absent des doublures de test : même prudence que `_label_selection`.
        lien_console = getattr(self, "_lien_console_btn", None)
        if lien_console is not None:
            lien_console.setEnabled(disponible and bool(web))
        self._stop_tunnel_btn.setEnabled(disponible and bool(tunnels))
        if len(tunnels) == 1:
            port_loc = self._ssh.get_active_tunnel_port(tunnels[0].name)
            self._stop_tunnel_btn.setToolTip(
                f"Redirection active sur localhost:{port_loc}"
            )
        elif len(tunnels) > 1:
            self._stop_tunnel_btn.setToolTip(
                f"{len(tunnels)} redirections actives pour cette application"
            )
        else:
            self._stop_tunnel_btn.setToolTip("")

    def _action_start(self):
        self._run_action("start", "Démarrer", danger=False)

    def _action_stop(self):
        self._run_action("stop", "Arrêter", danger=True)

    def _action_restart(self):
        self._run_action("restart", "Redémarrer", danger=True)

    def _run_action(self, verb: str, label: str, danger: bool):
        application = self._selected_application()
        if application is None:
            return
        noms = [conteneur.name for conteneur in application.conteneurs]
        cmd = commande_action(verb, noms)
        if not confirm_action(
            self,
            f"{label} l'application",
            f"{label} « {application.nom} » et ses {len(noms)} conteneur(s) ?",
            cmd,
            danger=danger,
        ):
            return

        self._action_queue.append((cmd, label, application.nom))
        self._run_next_action()

    def _run_next_action(self):
        """Exécute les actions Docker utilisateur dans leur ordre de clic."""
        if self._action_running or not self._action_queue:
            return
        cmd, label, application_nom = self._action_queue.popleft()
        self._action_running = True
        session_generation = getattr(self, "_session_generation", 0)

        def on_done(result):
            if session_generation != getattr(self, "_session_generation", 0):
                return
            self._action_running = False
            if result.exit_code != 0:
                show_error(
                    self,
                    f"Échec : {label.lower()} {application_nom}",
                    result.stderr.strip() or f"Code de retour {result.exit_code}.",
                )
            if self._action_queue:
                self._run_next_action()
            else:
                self._refresh_after_actions()

        self._ssh.run_async(cmd, on_done)

    def _action_logs(self):
        application = self._selected_application()
        if application is None:
            return
        stack = application.conteneurs[0].stack if application.conteneurs else ""
        if stack:
            self._services.open_page("logs", stack=stack)
            return
        conteneur = self._choisir_conteneur(
            "Voir les logs", list(application.conteneurs)
        )
        if conteneur is not None:
            self._services.open_page("logs", container=conteneur.name)

    def _choisir_cible_web(self):
        """Conteneur et paire de ports web choisis, ou None si annulé.

        Partagé par l'ouverture habituelle et par le lien dans une console.
        """
        application = self._selected_application()
        if application is None:
            return None
        candidats = [
            c
            for c in application.conteneurs
            if c.running and web_port_candidates(extract_web_ports(c.ports))
        ]
        info = self._choisir_conteneur("Ouvrir l'application", candidats)
        if info is None:
            return None
        web_ports = web_port_candidates(extract_web_ports(info.ports))

        selected_pair = select_web_port(self, info.name, web_ports)
        if selected_pair is None:
            return None  # Annulation par l'utilisateur
        return info, selected_pair

    def _action_lien_console(self):
        """Lien qui reste ouvert app fermée (console à part, voir ui/lien_web_console)."""
        choix = self._choisir_cible_web()
        if choix is None:
            return
        info, paire = choix
        ouvrir_lien_console(self, self._ssh, self._config, self._services,
                            info.name, paire[0], web_scheme(*paire))

    def _action_open_web(self):
        choix = self._choisir_cible_web()
        if choix is None:
            return
        info, selected_pair = choix
        remote_port = selected_pair[0]
        local_port = self._ssh.start_tunnel(info.name, remote_port)
        if local_port is not None:
            scheme = web_scheme(*selected_pair)
            url = f"{scheme}://localhost:{local_port}"
            webbrowser.open(url)
            self._update_actions_enabled()
        else:
            show_error(
                self,
                "Échec du tunnel",
                f"Impossible d'établir le tunnel SSH vers le port {remote_port}.",
            )

    def _action_hosts(self):
        """Ouvre l'utilitaire d'accès local (fichier hosts de CE PC).

        Import différé : le dialogue ne sert qu'au clic, et il touche la machine
        locale, pas le serveur — inutile de le charger avec la page.
        """
        from ui.dialogue_hosts import DialogueHosts

        DialogueHosts(self, self._services, self._containers).exec()

    def _action_stop_tunnel(self):
        application = self._selected_application()
        if application and hasattr(self._ssh, "stop_tunnel"):
            for conteneur in application.conteneurs:
                if self._tunnel_actif(conteneur.name):
                    self._ssh.stop_tunnel(conteneur.name)
            self._update_actions_enabled()

    def _tunnel_actif(self, conteneur: str) -> bool:
        verifier = getattr(self._ssh, "is_tunnel_active", None)
        return bool(callable(verifier) and verifier(conteneur))

    def _choisir_conteneur(self, titre: str, candidats: list[ContainerInfo]):
        if not candidats:
            return None
        if len(candidats) == 1:
            return candidats[0]
        noms = [conteneur.name for conteneur in candidats]
        choix, ok = QInputDialog.getItem(
            self, titre, "Conteneur :", noms, 0, False
        )
        if not ok:
            return None
        return next((c for c in candidats if c.name == choix), None)

    # ---------------------------------------------------- volumes


def select_web_port(
    parent: QWidget, container_name: str, web_ports: list[tuple[int, int]]
) -> tuple[int, int] | None:
    """Propose un choix de port si le conteneur en expose plusieurs (ex. 80, 443, 81)."""
    if not web_ports:
        return None
    if len(web_ports) == 1:
        return web_ports[0]

    # Déterminer un port par défaut suggéré (préférer les ports spécifiques hors 80/443)
    default_idx = 0
    for idx, (host_port, _container_port) in enumerate(web_ports):
        if host_port not in (80, 443):
            default_idx = idx
            break

    items = [
        f"Port {h_port} (serveur:{h_port} ➔ conteneur:{c_port})"
        for h_port, c_port in web_ports
    ]

    item, ok = QInputDialog.getItem(
        parent,
        "Choix du port web",
        f"Plusieurs ports sont exposés.\nChoisissez le port de l'interface web pour « {container_name} » :",
        items,
        default_idx,
        False,
    )

    if ok and item:
        idx = items.index(item)
        return web_ports[idx]
    return None


def web_port_candidates(web_ports: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Écarte les protocoles notoirement non web, sans imposer de whitelist."""
    return [
        pair
        for pair in web_ports
        if pair[0] not in _PORTS_NON_WEB and pair[1] not in _PORTS_NON_WEB
    ]


def web_scheme(host_port: int, container_port: int) -> str:
    """Déduit le protocole usuel sans confondre un port TLS publié autrement."""
    tls_ports = {443, 8443, 9443}
    return "https" if host_port in tls_ports or container_port in tls_ports else "http"


def get_page():
    """Descripteur de page pour la fenêtre principale (registre par importlib)."""
    from ui.main_window import PageDef

    return PageDef("dashboard", "Tableau de bord", 10, DashboardPage)
