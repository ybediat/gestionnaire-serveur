"""modules/sauvegardes.py — page « Sauvegardes » unifiée (brique 37).

Trois entrées de la barre latérale racontaient le même sujet, découpé selon
l'ordre de construction des briques et non selon les questions de
l'utilisateur. Cette page les réunit en UNE seule entrée : un bandeau d'état
qui répond d'un coup d'œil aux trois questions (où ? / dernier exemplaire ? /
automatisation ?), puis les onglets qui suivent le récit :

  * « Sauvegarder & historique »   → page de la brique 04 (modules.backups)
  * « Automatisation & rotation »  → page de la brique 15 (modules.planificateur)
  * « Destination (disque) »       → page de la brique 10 (modules.disque)
  * « Couverture »                 → page de la brique 53 (modules.couverture_sauvegarde)

Les trois premiers modules **ne bougent pas** : leurs pages, testées et
éprouvées, sont simplement montées comme onglets — même principe pour la
Couverture (53), née plus tard mais montée à l'identique. La Restauration
reste une page séparée — c'est un choix de sûreté de la brique 20, on n'y
touche pas ; un lien discret ferme le récit vers elle.

Aucune nouvelle plomberie pour le bandeau : le composite passe aux pages un
`AppServices` décoré (`dataclasses.replace`) qui INTERCEPTE les chips `backups`
et `auto_backup` pour mettre à jour le bandeau, **puis transmet** au vrai
`set_status_chip` — l'accueil ne change pas d'un pixel.

Fonctions pures (sans Qt), testées par `tests/test_sauvegardes.py` :
`ligne_destination`, l'état du bandeau (`EtatBandeau`) et le décorateur de
services (`decorer_services`).

Le module expose `get_page()` : la fenêtre principale le découvre par importlib.
"""
from __future__ import annotations

import dataclasses

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from common_styles import COLORS, apply_title_style_to_label
from core.backup_storage import destination_sauvegarde
from custom_widgets import SafeComboBox, SegmentedSwitch
from ui.helpers import DynamicTabWidget, pastille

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
try:
    from modules import couverture_sauvegarde as _couverture_sauvegarde
except ImportError:  # pragma: no cover - dépend de la présence de la brique 53
    _couverture_sauvegarde = None

# ============================================================================
#                          FONCTIONS PURES (testables)
# ============================================================================
_DEFAUT_LIGNE = "pas encore d'information"

# Chips d'accueil que le bandeau reflète (identifiants historiques : brique 04
# pour `backups`, brique 15 pour `auto_backup` ; `destination` depuis la
# révision du 27/09/2026 de la brique 10 — l'état RÉEL du disque après un scan).
_CHIPS_SUIVIS = ("backups", "auto_backup", "destination")
_PREFIXE_CHIP_DESTINATION = "Sauvegardes : "

# Le bandeau parle le vocabulaire de la pastille (brique 24) : on y traduit les
# niveaux « GUSH » des chips (ok/warning/danger). `warning` n'a pas d'équivalent
# coloré côté pastille → neutre : mieux qu'une pastille fausse (cf. `pastille`).
_PASTILLE_NIVEAU = {
    "ok": "reussite",
    "reussite": "reussite",
    "warning": "info",
    "info": "info",
    "danger": "probleme",
    "probleme": "probleme",
}


def _pastille(niveau: str) -> str:
    """Pastille colorée pour un niveau chip/GUSH, traduit vers le vocabulaire pastille."""
    return pastille(_PASTILLE_NIVEAU.get(niveau, "info"))


def ligne_destination(destination) -> tuple[str, str]:
    """Ligne « Où ? » du bandeau : (texte, niveau) d'après la destination.

    Interne et disque externe chiffré sont sûrs (`ok`) ; le disque externe NON
    chiffré est le seul cas ⚠ (`warning`). Fonction pure : lit la destination,
    aucun SSH.
    """
    kind = getattr(destination, "kind", "interne")
    if kind == "externe_chiffre":
        return ("Disque externe chiffré", "ok")
    if kind == "externe_clair":
        return ("⚠ Disque externe NON CHIFFRÉ", "warning")
    dossier = getattr(destination, "dir", "") or ""
    return (f"Interne ({dossier})" if dossier else "Interne", "ok")


def ligne_ou(destination, ligne_chip: tuple[str, str]) -> tuple[str, str]:
    """Ligne « Où ? » : l'état constaté par la page Destination (chip
    `destination`, après un vrai scan) prime sur la configuration seule — un
    disque configuré mais NON MONTÉ ne doit jamais s'afficher en vert. Tant
    qu'aucun scan n'a eu lieu, repli sur `ligne_destination`.
    """
    texte, niveau = ligne_chip
    if texte and texte != _DEFAUT_LIGNE:
        if texte.startswith(_PREFIXE_CHIP_DESTINATION):
            texte = texte[len(_PREFIXE_CHIP_DESTINATION):]
        return texte, niveau
    return ligne_destination(destination)


class EtatBandeau:
    """Petit état du bandeau : dernier (texte, niveau) reçu par chip suivi.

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
        ("historique", "Sauvegarder & historique", _backups),
        ("automatisation", "Automatisation & rotation", _planificateur),
        ("destination", "Destination (disque)", _disque),
        ("couverture", "Couverture", _couverture_sauvegarde),
    )


class SauvegardesPage(QWidget):
    """Page « Sauvegardes » : bandeau d'état + trois onglets composites."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._config = services.config
        self._etat = EtatBandeau()
        self._noms_onglets: list[str] = []   # index d'onglet → nom (set_params)
        self._pages_onglets: dict[str, QWidget] = {}   # nom → widget (pour refresh())
        self._detail_voulu: bool | None = None   # None = automatique (selon la hauteur)
        self._niveau_ou = "info"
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

    def _appliquer_navigation_compacte(self):
        if not hasattr(self, "_onglets_combo"):
            return
        compacte = self.width() < 680
        self._onglets_switch.setVisible(not compacte)
        self._onglets_combo.setVisible(compacte)
        self._appliquer_bandeau_detail()

    # Hauteur sous laquelle le bandeau se réduit à sa ligne de pastilles : sur un
    # écran de 11 pouces, ses trois lignes de détail mangeaient près d'un tiers
    # de la fenêtre, au détriment de l'onglet qu'on vient travailler.
    _HAUTEUR_BANDEAU_DETAILLE = 620

    def _bandeau_detail_visible(self) -> bool:
        """Choix explicite de l'utilisateur, sinon selon la hauteur disponible."""
        if self._detail_voulu is not None:
            return self._detail_voulu
        return self.height() >= self._HAUTEUR_BANDEAU_DETAILLE

    def _basculer_detail(self):
        self._detail_voulu = not self._bandeau_detail_visible()
        self._appliquer_bandeau_detail()

    def _appliquer_bandeau_detail(self):
        if not hasattr(self, "_detail_zone"):
            return
        visible = self._bandeau_detail_visible()
        self._detail_zone.setVisible(visible)
        self._detail_btn.setText("Masquer le détail" if visible else "Détail")
        self._resume.setVisible(not visible)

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
        box = QWidget()
        box.setStyleSheet(
            f"background:{COLORS['bg_alt']}; border:1px solid {COLORS['border']}; "
            f"border-radius:8px;"
        )
        v = QVBoxLayout(box)
        v.setContentsMargins(12, 8, 12, 8)
        v.setSpacing(4)

        # Les trois lignes de détail (une par question) : repliables.
        self._detail_zone = QWidget()
        detail = QVBoxLayout(self._detail_zone)
        detail.setContentsMargins(0, 0, 0, 0)
        detail.setSpacing(4)
        self._ligne_ou = QLabel()
        self._ligne_dernier = QLabel()
        self._ligne_auto = QLabel()
        for lab in (self._ligne_ou, self._ligne_dernier, self._ligne_auto):
            lab.setTextFormat(Qt.RichText)
            lab.setWordWrap(True)
            detail.addWidget(lab)

        # Résumé replié : les trois pastilles et leur question, sur une ligne
        # (deux si la fenêtre est étroite). Les pastilles suffisent à voir si
        # tout va bien ; le détail se déplie d'un clic.
        self._resume = QLabel()
        self._resume.setTextFormat(Qt.RichText)
        self._resume.setWordWrap(True)

        # Ligne d'actions : le détail se déplie, et le lien discret vers la
        # Restauration referme le récit. La page Restauration a un ordre
        # supérieur : elle n'est pas encore enregistrée au moment où celle-ci
        # se construit — on vérifie donc `page_exists` AU CLIC, pas ici.
        liens = QHBoxLayout()
        liens.setContentsMargins(0, 0, 0, 0)
        liens.setSpacing(12)
        self._detail_btn = QPushButton()
        self._restore_link = QPushButton("Restaurer une sauvegarde  →")
        for bouton in (self._detail_btn, self._restore_link):
            bouton.setCursor(Qt.PointingHandCursor)
            bouton.setStyleSheet(
                f"QPushButton {{ text-align:left; border:none; background:transparent; "
                f"color:{COLORS['primary']}; font-weight:600; padding:2px 0; }}"
            )
        self._detail_btn.clicked.connect(self._basculer_detail)
        self._restore_link.clicked.connect(self._ouvrir_restauration)
        liens.addWidget(self._detail_btn)
        liens.addWidget(self._restore_link)
        liens.addStretch(1)

        v.addWidget(self._resume)
        v.addWidget(self._detail_zone)
        v.addLayout(liens)

        self._rendre_ligne_ou()
        self._rendre_lignes_chips()
        self._appliquer_bandeau_detail()
        return box

    # ------------------------------------------------- rendu du bandeau
    def _rendre_ligne_ou(self):
        if destination_sauvegarde is not None:
            texte, niveau = ligne_ou(
                destination_sauvegarde(self._config), self._etat.ligne("destination")
            )
        else:
            texte, niveau = ("indisponible", "info")
        self._ligne_ou.setText(f"{_pastille(niveau)} <b>Où&nbsp;?</b>  {texte}")
        self._niveau_ou = niveau
        self._rendre_resume()

    def _rendre_lignes_chips(self):
        txt_b, niv_b = self._etat.ligne("backups")
        txt_a, niv_a = self._etat.ligne("auto_backup")
        self._ligne_dernier.setText(
            f"{_pastille(niv_b)} <b>Dernier exemplaire&nbsp;?</b>  {txt_b}"
        )
        self._ligne_auto.setText(
            f"{_pastille(niv_a)} <b>Automatisation&nbsp;?</b>  {txt_a}"
        )
        self._rendre_resume()

    def _rendre_resume(self):
        """Ligne repliée : une pastille par question, sans le texte du détail."""
        if not hasattr(self, "_resume"):
            return
        niv_b = self._etat.ligne("backups")[1]
        niv_a = self._etat.ligne("auto_backup")[1]
        self._resume.setText(
            f"{_pastille(self._niveau_ou)} <b>Où&nbsp;?</b> &nbsp;&nbsp; "
            f"{_pastille(niv_b)} <b>Dernier exemplaire&nbsp;?</b> &nbsp;&nbsp; "
            f"{_pastille(niv_a)} <b>Automatisation&nbsp;?</b>"
        )

    def _intercepter_chip(self, chip_id, texte, niveau):
        """Espionne les chips des pages embarquées pour nourrir le bandeau."""
        if self._etat.maj(chip_id, texte, niveau):
            self._rendre_lignes_chips()
            if chip_id == "destination":
                self._rendre_ligne_ou()
            elif chip_id == "auto_backup":
                # Le seuil de retard suit les jours programmés, relus dans la
                # crontab après le listing : le verdict est à refaire.
                recalculer = getattr(
                    self._pages_onglets.get("historique"), "recalculer_etat", None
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
        # « destination » : son scan émet le chip qui dit si le disque de
        # sauvegarde est bien monté — l'alerte doit être là dès la connexion.
        for nom in ("historique", "automatisation", "destination"):
            methode = getattr(self._pages_onglets.get(nom), "refresh", None)
            if callable(methode):
                methode()

    def set_params(self, onglet=None, **_ignore):
        """Sélectionne l'onglet nommé (`historique`/`automatisation`/`destination`).

        Appelé par `open_page(page_id, **params)` de main_window s'il est présent.
        Personne ne s'en sert aujourd'hui : c'est la porte pour plus tard.
        """
        if onglet and onglet in self._noms_onglets:
            self._tabs.setCurrentIndex(self._noms_onglets.index(onglet))


def get_page():
    """Descripteur de la page (découvert par importlib dans main_window)."""
    from ui.main_window import PageDef

    return PageDef("sauvegardes", "Sauvegardes", 40, SauvegardesPage)
