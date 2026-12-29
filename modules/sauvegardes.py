"""modules/sauvegardes.py — page « Sauvegardes » (brique 37, refaite le 28/12/2026).

Un en-tête répond aux questions de l'utilisateur (mes applications sont-elles
protégées ? quand est la prochaine ? y a-t-il un problème ?), puis trois onglets :

  * « Mes applications »    → modules.backups (liste, fiche, versions)
  * « Planning »            → modules.planificateur (et la fiche lue sur le serveur)
  * « Où vont les copies »  → modules.disque (disque, second serveur)

La Restauration reste une page séparée (choix de sûreté de la brique 20), comme
le coffre hors-site ; des liens y mènent.

Le composite passe aux pages un `AppServices` décoré (`dataclasses.replace`) qui
INTERCEPTE les chips `backups`, `auto_backup` et `destination` pour l'en-tête,
**puis transmet** au vrai `set_status_chip`.

Fonctions pures (sans Qt), testées par `tests/test_sauvegardes.py` :
`ligne_destination`, l'état de l'en-tête (`EtatBandeau`), `nom_onglet` et le
décorateur de services (`decorer_services`).

Le module expose `get_page()` : la fenêtre principale le découvre par importlib.
"""
from __future__ import annotations

import dataclasses
import html

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    COLORS,
    FONT_PT_MOYEN,
    GAP_MD,
    GAP_SM,
    PAD_XS,
    RADIUS,
    apply_button_style_to_widget,
    apply_title_style_to_label,
)
from core import etat_applications
from core.backup_storage import destination_sauvegarde
from custom_widgets import SafeComboBox, SegmentedSwitch
from modules.mes_applications import pastille_etat
from ui.helpers import DynamicTabWidget

# Imports défensifs des trois pages embarquées : un module absent → onglet
# absent, la page vit avec ce qu'elle a (même esprit que le registre de
# main_window). Ce ne sont PAS des erreurs de construction que l'on masque —
# une factory qui explose doit remonter (le smoke test est là pour ça).
try:
    from modules import backups as _backups
except ImportError:  # pragma: no cover - dépend de la présence de la brique 04
    _backups = None
try:
    from modules import planificateur as _planificateur
except ImportError:  # pragma: no cover - dépend de la présence de la brique 15
    _planificateur = None
try:
    from modules import disque as _disque
except ImportError:  # pragma: no cover - dépend de la présence de la brique 10
    _disque = None
# ============================================================================
#                          FONCTIONS PURES (testables)
# ============================================================================
_DEFAUT_LIGNE = "pas encore d'information"

# Chips d'accueil que le bandeau reflète (identifiants historiques : brique 04
# pour `backups`, brique 15 pour `auto_backup` ; `destination` depuis la
# révision du 27/09/2026 de la brique 10 — l'état RÉEL du disque après un scan).
_CHIPS_SUIVIS = ("backups", "auto_backup", "destination")
_PREFIXE_CHIP_DESTINATION = "Sauvegardes : "

def ligne_destination(destination) -> tuple[str, str]:
    """Ligne « Où ? » du bandeau : (texte, niveau) d'après la destination.

    Disque externe chiffré : `ok` ; NON chiffré : ⚠ (`warning`) ; interne :
    `info`, car la panne du serveur emporterait aussi ces sauvegardes. Fonction
    pure : lit la destination, aucun SSH.
    """
    kind = getattr(destination, "kind", "interne")
    if kind == "externe_chiffre":
        return ("Disque externe chiffré", "ok")
    if kind == "externe_clair":
        return ("⚠ Disque externe NON CHIFFRÉ", "warning")
    dossier = getattr(destination, "dir", "") or ""
    ou = f" ({dossier})" if dossier else ""
    return (f"Copies gardées sur le serveur lui-même{ou} : une panne de ce serveur "
            "les emporterait", "info")


def ligne_ou(destination, ligne_chip: tuple[str, str]) -> tuple[str, str]:
    """Ligne « Où ? » : l'état constaté par la page Destination (chip
    `destination`, après un vrai scan) prime sur la configuration seule — un
    disque configuré mais NON MONTÉ ne doit jamais s'afficher en vert. Tant
    qu'aucun scan n'a eu lieu, repli sur `ligne_destination`.
    """
    texte, niveau = ligne_chip
    if getattr(destination, "kind", "interne") == "interne":
        return ligne_destination(destination)
    if texte and texte != _DEFAUT_LIGNE:
        if texte.startswith(_PREFIXE_CHIP_DESTINATION):
            texte = texte[len(_PREFIXE_CHIP_DESTINATION):]
        return texte, niveau
    return ligne_destination(destination)


class EtatBandeau:
    """Petit état de l'en-tête : dernier (texte, niveau) reçu par chip suivi.

    Tant qu'aucun chip n'est passé, chaque ligne vaut « pas encore
    d'information ». `maj` n'agit que pour les chips suivis (`backups`,
    `auto_backup`) et renvoie `True` dans ce cas ; un chip inconnu (`sante`…)
    passe au travers sans effet.
    """

    def __init__(self):
        self._lignes = {chip: (_DEFAUT_LIGNE, "info") for chip in _CHIPS_SUIVIS}

    def maj(self, chip_id: str, texte: str, niveau: str) -> bool:
        if chip_id in self._lignes:
            self._lignes[chip_id] = (texte, niveau)
            return True
        return False

    def ligne(self, chip_id: str) -> tuple[str, str]:
        return self._lignes[chip_id]


def decorer_services(services, intercepteur):
    """Copie des services dont `set_status_chip` intercepte puis TRANSMET.

    Le relais appelle d'abord `intercepteur(chip_id, texte, niveau)` (pour le
    bandeau), puis TOUJOURS le `set_status_chip` d'origine (interceptés ou non).
    `dataclasses.replace` laisse tous les autres champs (`ssh`, `evenement`…)
    intacts.
    """
    original = services.set_status_chip

    def relais(chip_id, texte, niveau):
        intercepteur(chip_id, texte, niveau)
        original(chip_id, texte, niveau)

    return dataclasses.replace(services, set_status_chip=relais)


# ============================================================================
#                                  PAGE
# ============================================================================
# (nom d'onglet pour set_params, titre affiché, module embarqué).
def _onglets(services):
    return (
        ("applications", "Mes applications", _backups),
        ("planning", "Planning", _planificateur),
        ("copies", "Où vont les copies", _disque),
    )


# Noms d'avant le 28/12/2026, encore acceptés dans les liens.
_ANCIENS_ONGLETS = {
    "historique": "applications",
    "couverture": "applications",
    "automatisation": "planning",
    "destination": "copies",
}


def nom_onglet(nom) -> str:
    """Nom actuel d'un onglet, ancien nom compris."""
    propre = str(nom or "").strip().lower()
    return _ANCIENS_ONGLETS.get(propre, propre)


class SauvegardesPage(QWidget):
    """Page « Sauvegardes » : en-tête d'état + trois onglets composites."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._config = services.config
        self._etat = EtatBandeau()
        self._noms_onglets: list[str] = []   # index d'onglet → nom (set_params)
        self._pages_onglets: dict[str, QWidget] = {}   # nom → widget (pour refresh())
        self._build()

    # ------------------------------------------------------------------ UI
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 8, 20, 16)
        layout.setSpacing(10)

        title = QLabel("Sauvegardes")
        apply_title_style_to_label(title, "main")
        layout.addWidget(title)

        layout.addWidget(self._build_bandeau())

        # Onglets construits À LA CRÉATION (pas de chargement paresseux : le
        # smoke test doit tout construire). Les pages reçoivent les services
        # décorés pour que leurs chips alimentent le bandeau.
        self._tabs = DynamicTabWidget()
        services_decores = decorer_services(self._services, self._intercepter_chip)
        titres_onglets: list[str] = []
        for nom, titre, module in _onglets(self._services):
            page = self._construire_onglet(module, services_decores)
            if page is not None:
                self._tabs.addTab(page, titre)
                self._noms_onglets.append(nom)
                titres_onglets.append(titre)
                self._pages_onglets[nom] = page
        applications = self._pages_onglets.get("applications")
        if applications is not None:
            # « Protéger… » enchaîne sur l'installation du planning.
            applications.planning = self._pages_onglets.get("planning")
            applications.annoncer = self._annoncer
        planning = self._pages_onglets.get("planning")
        if planning is not None:
            planning.apres_reprise = self._relire_onglets
            copies = self._pages_onglets.get("copies")
            if copies is not None:
                copies.planning = planning     # changement d'emplacement à appliquer
        # La ligne « Où ? » se recalcule à chaque changement d'onglet. Les pages
        # embarquées se rafraîchissent déjà seules via leur `showEvent` quand
        # leur onglet devient visible : rien à ajouter de ce côté.
        self._tabs.currentChanged.connect(lambda _i: self._rendre_ligne_ou())
        # Barre d'onglets native masquée au profit d'un SegmentedSwitch.
        self._onglets_switch = SegmentedSwitch(titres_onglets)
        self._onglets_combo = SafeComboBox()
        self._onglets_combo.addItems(titres_onglets)
        self._tabs.tabBar().hide()
        self._onglets_switch.changed.connect(self._tabs.setCurrentIndex)
        self._onglets_combo.activated.connect(self._tabs.setCurrentIndex)
        self._tabs.currentChanged.connect(self._onglets_switch.set_index)
        self._tabs.currentChanged.connect(self._onglets_combo.setCurrentIndex)
        layout.addWidget(self._onglets_switch, 0, Qt.AlignLeft)
        layout.addWidget(self._onglets_combo)
        layout.addWidget(self._tabs, 1)
        self._appliquer_navigation_compacte()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._appliquer_navigation_compacte()
        self._ajuster_entete()

    def _ajuster_entete(self):
        """Garde les textes de l'en-tête entiers quand la fenêtre est étroite.

        Un QLabel à retour à la ligne se laisse écraser par les onglets : sa
        hauteur est refixée d'après sa largeur, une fois la mise en page faite.
        """
        QTimer.singleShot(0, self, self._fixer_hauteurs)

    def _fixer_hauteurs(self):
        for lab in (self._phrase, self._ligne_auto, self._ligne_ou):
            lab.setMinimumHeight(max(0, lab.heightForWidth(lab.width())))

    def _appliquer_navigation_compacte(self):
        if not hasattr(self, "_onglets_combo"):
            return
        compacte = self.width() < 680
        self._onglets_switch.setVisible(not compacte)
        self._onglets_combo.setVisible(compacte)

    @staticmethod
    def _construire_onglet(module, services):
        """Instancie la page d'un module (None si le module ou sa fabrique manque).

        On NE masque PAS une erreur de construction : seule l'absence de module
        (import défensif) ou de `get_page` donne un onglet absent.
        """
        if module is None:
            return None
        get_page = getattr(module, "get_page", None)
        if get_page is None:
            return None
        return get_page().factory(services)

    def _build_bandeau(self) -> QWidget:
        box = QFrame()
        box.setObjectName("enteteSauvegardes")
        box.setStyleSheet(
            f"QFrame#enteteSauvegardes {{ background:{COLORS['bg_alt']}; "
            f"border:1px solid {COLORS['border']}; border-radius:{RADIUS}px; }}"
        )
        v = QVBoxLayout(box)
        v.setContentsMargins(GAP_MD, GAP_SM, GAP_MD, GAP_SM)
        v.setSpacing(PAD_XS)
        haut = QHBoxLayout()
        self._phrase = QLabel()
        self._phrase.setStyleSheet(f"font-size:{FONT_PT_MOYEN}px; font-weight:600;")
        haut.addWidget(self._phrase, 1)
        # La page Restauration a un ordre supérieur : on vérifie donc
        # `page_exists` AU CLIC, pas ici.
        self._restore_link = QPushButton("Restaurer…")
        apply_button_style_to_widget(self._restore_link, "secondary")
        self._restore_link.clicked.connect(self._ouvrir_restauration)
        haut.addWidget(self._restore_link, 0, Qt.AlignTop)
        v.addLayout(haut)
        self._ligne_auto = QLabel()
        self._ligne_ou = QLabel()
        v.addWidget(self._ligne_auto)
        v.addWidget(self._ligne_ou)
        for lab in (self._phrase, self._ligne_auto, self._ligne_ou):
            lab.setTextFormat(Qt.RichText)
            lab.setWordWrap(True)
        self._annoncer(None)
        self._rendre_ligne_ou()
        self._rendre_ligne_auto()
        return box

    # ------------------------------------------------- rendu de l'en-tête
    def _annoncer(self, inventaire):
        """Phrase principale, d'après l'inventaire de « Mes applications »."""
        if inventaire is None:
            texte, niveau = "État des sauvegardes pas encore lu", "info"
        else:
            texte, niveau = etat_applications.phrase(inventaire)
        self._phrase.setText(f"{pastille_etat(niveau)} {html.escape(texte)}")
        self._ajuster_entete()

    def _rendre_ligne_ou(self):
        """La destination, seulement quand elle mérite l'attention."""
        if destination_sauvegarde is None:
            self._ligne_ou.setVisible(False)
            return
        texte, niveau = ligne_ou(
            destination_sauvegarde(self._config), self._etat.ligne("destination")
        )
        self._ligne_ou.setText(f"{pastille_etat(niveau)} {html.escape(texte)}")
        self._ligne_ou.setVisible(niveau != "ok")
        self._ajuster_entete()

    def _rendre_ligne_auto(self):
        texte, niveau = self._etat.ligne("auto_backup")
        if texte == _DEFAUT_LIGNE:
            texte = "Planning pas encore lu"
        self._ligne_auto.setText(f"{pastille_etat(niveau)} {html.escape(texte)}")
        self._ajuster_entete()

    def _relire_onglets(self):
        """Le Planning vient de reprendre les réglages du serveur : les deux
        autres onglets les gardaient en mémoire."""
        for nom in ("applications", "copies"):
            page = self._pages_onglets.get(nom)
            for methode in ("recharger_donnees_locales", "refresh"):
                geste = getattr(page, methode, None)
                if callable(geste):
                    geste()
        self._rendre_ligne_ou()

    def _intercepter_chip(self, chip_id, texte, niveau):
        """Espionne les chips des pages embarquées pour nourrir le bandeau."""
        if self._etat.maj(chip_id, texte, niveau):
            if chip_id == "destination":
                self._rendre_ligne_ou()
            elif chip_id == "auto_backup":
                self._rendre_ligne_auto()
                # Le seuil de retard suit les jours programmés, relus dans la
                # crontab après le listing : le verdict est à refaire.
                recalculer = getattr(
                    self._pages_onglets.get("applications"), "recalculer_etat", None
                )
                if callable(recalculer):
                    recalculer()

    def _ouvrir_restauration(self):
        if self._services.page_exists("restauration"):
            self._services.open_page("restauration")

    # ------------------------------------------------- cycle de vie / API
    def showEvent(self, event):
        super().showEvent(event)
        # La destination peut avoir changé (Réglages, page Disque) : on recalcule.
        self._rendre_ligne_ou()

    def refresh(self):
        """Relance les onglets qui alimentent le bandeau (chips `backups` et
        `auto_backup`).

        N'a d'utilité que si la page est préchargée SANS être affichée
        (chip d'accueil à la connexion, cf. `main_window._precharger_pages_statut`) :
        chaque onglet se rafraîchit déjà seul via son propre `showEvent` dès
        qu'il devient réellement visible.
        """
        # « copies » : son scan émet le chip qui dit si le disque de
        # sauvegarde est bien monté — l'alerte doit être là dès la connexion.
        for nom in ("applications", "planning", "copies"):
            methode = getattr(self._pages_onglets.get(nom), "refresh", None)
            if callable(methode):
                methode()

    def set_params(self, onglet=None, application=None, **_ignore):
        """Sélectionne l'onglet nommé (`applications`/`planning`/`copies`, anciens
        noms compris) et, si elle est donnée, ouvre la fiche d'une application.

        Appelé par `open_page(page_id, **params)` de main_window."""
        nom = nom_onglet(onglet or ("applications" if application else ""))
        if nom in self._noms_onglets:
            self._tabs.setCurrentIndex(self._noms_onglets.index(nom))
        if application and "applications" in self._pages_onglets:
            self._pages_onglets["applications"].ouvrir_application(application)


def get_page():
    """Descripteur de la page (découvert par importlib dans main_window)."""
    from ui.main_window import PageDef

    return PageDef("sauvegardes", "Sauvegardes", 40, SauvegardesPage)
