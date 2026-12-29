"""modules/emplacements_ui.py — affichage de « Où vont les copies ».

Une ligne par emplacement (`core.emplacements_sauvegarde`), et les deux fenêtres
qui posent une seule question : que faire du contenu d'un disque, et où iront
les copies quand on en retire un. Rien n'est lancé ici : la page garde les
gestes et leurs gardes.
"""
from __future__ import annotations

import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    COLORS,
    FONT_PT,
    FONT_PT_SM,
    FONT_PT_XS,
    GAP,
    GAP_MD,
    GAP_SM,
    PAD_XS,
    RADIUS,
    apply_button_style_to_widget,
)
from core import emplacements_sauvegarde as es
from core import montages
from core.emplacements_sauvegarde import Choix, Emplacement
from ui.helpers import FlowLayout, ZoneDefilante, adapter_dialogue_ecran, franciser_boutons

# Gestes annexes d'une ligne, en plus de ceux de `es`.
CHANGER_DOSSIER = "changer_dossier"
DEMARRAGE = "demarrage"

_COULEURS = {"ok": "text_secondary", "info": "text_secondary",
             "warning": "warning", "danger": "danger"}


def libelle(texte: str, couleur: str = "text_primary", taille: int = FONT_PT) -> QLabel:
    """Texte à retour à la ligne, sans le cadre que lui donnerait sa carte."""
    label = QLabel(texte)
    label.setTextFormat(Qt.RichText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    label.setStyleSheet(
        f"color:{COLORS[couleur]}; font-size:{taille}px; border:none; background:transparent;")
    return label


def _cadre(fond: str = "card_bg", trait: str = "border", epaisseur: int = 1) -> QFrame:
    cadre = QFrame()
    cadre.setObjectName("ligneEmplacement")
    cadre.setStyleSheet(
        f"QFrame#ligneEmplacement {{ background:{COLORS[fond]}; "
        f"border:{epaisseur}px solid {COLORS[trait]}; border-radius:{RADIUS}px; }}")
    return cadre


class ListeEmplacements(QWidget):
    """Les emplacements possibles ; celui qui sert est encadré et étiqueté."""

    geste = Signal(str, str)            # (geste, clé de l'emplacement)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._boite = QVBoxLayout(self)
        self._boite.setContentsMargins(0, 0, 0, 0)
        self._boite.setSpacing(GAP_SM)
        self._boutons: list[QPushButton] = []
        self._actif = True
        self._affiche = None              # dernier contenu dessiné

    def afficher(self, lignes: list[Emplacement], attente: str = ""):
        """Remplace les lignes ; `attente` : phrase à la place d'une liste vide."""
        if self._affiche == (lignes, attente):
            return    # relecture sans changement : ni clignotement, ni clic perdu
        self._affiche = (lignes, attente)
        while self._boite.count():
            ancien = self._boite.takeAt(0).widget()
            if ancien is not None:
                ancien.hide()
                ancien.deleteLater()
        self._boutons = []
        if not lignes and attente:
            self._boite.addWidget(libelle(html.escape(attente), "text_secondary"))
        for ligne in lignes:
            self._boite.addWidget(self._ligne(ligne))
        self.activer(self._actif)

    def activer(self, actif: bool):
        """Grise tous les gestes pendant une opération."""
        self._actif = actif
        for bouton in self._boutons:
            bouton.setEnabled(actif)

    def _ligne(self, e: Emplacement) -> QWidget:
        if e.pris:
            cadre = _cadre("bg_alt")
        elif e.utilise:
            cadre = _cadre(trait="danger" if e.niveau == "danger" else "success", epaisseur=2)
        else:
            cadre = _cadre()
        grille = QGridLayout(cadre)
        grille.setContentsMargins(GAP_MD, GAP_SM, GAP_MD, GAP_SM)
        grille.setHorizontalSpacing(GAP_MD)
        grille.setVerticalSpacing(PAD_XS)
        titre = f"<b>{html.escape(e.titre)}</b>"
        if e.precision:
            titre += f", {html.escape(e.precision)}"
        if e.utilise:
            titre += (f"&nbsp;&nbsp;<span style='color:{COLORS['success']}; "
                      f"font-size:{FONT_PT_XS}px;'><b>UTILISÉ</b></span>")
        grille.addWidget(libelle(titre, "text_secondary" if e.pris else "text_primary"), 0, 0)
        grille.addWidget(libelle(html.escape(e.etat), _COULEURS[e.niveau], FONT_PT_SM), 1, 0)
        grille.setColumnStretch(0, 1)
        if e.geste:
            style = "success" if e.geste == es.REMETTRE else "secondary"
            grille.addWidget(self._bouton(es.LIBELLES[e.geste], e.geste, e.cle, style),
                             0, 1, 2, 1, Qt.AlignVCenter | Qt.AlignRight)
        # Réglages de cette ligne-là, plus discrets que son geste principal.
        annexes = []
        if e.cle == es.DOSSIER:
            annexes.append(("Changer de dossier…", CHANGER_DOSSIER))
        if e.demarrage:
            annexes.append((LIBELLES_DEMARRAGE.get(e.demarrage, ""), DEMARRAGE))
        annexes = [(texte, geste) for texte, geste in annexes if texte]
        if annexes:
            rangee = QWidget(cadre)
            flux = FlowLayout(rangee, marge=0, espacement=GAP_SM)
            for texte, geste in annexes:
                flux.addWidget(self._lien(texte, geste, e.cle))
            grille.addWidget(rangee, 2, 0, 1, 2)
        return cadre

    def _bouton(self, texte: str, geste: str, cle: str, style: str) -> QPushButton:
        bouton = QPushButton(texte)
        apply_button_style_to_widget(bouton, style)
        bouton.clicked.connect(lambda _c=False: self.geste.emit(geste, cle))
        self._boutons.append(bouton)
        return bouton

    def _lien(self, texte: str, geste: str, cle: str) -> QPushButton:
        bouton = QPushButton(texte)
        bouton.setCursor(Qt.PointingHandCursor)
        bouton.setFlat(True)
        bouton.setStyleSheet(
            f"QPushButton {{ color:{COLORS['primary']}; border:none; background:transparent; "
            f"font-size:{FONT_PT_SM}px; text-align:left; padding:0; }}"
            f"QPushButton:hover {{ text-decoration:underline; }}"
            f"QPushButton:disabled {{ color:{COLORS['disabled_text']}; }}")
        bouton.clicked.connect(lambda _c=False: self.geste.emit(geste, cle))
        self._boutons.append(bouton)
        return bouton


# Textes des gestes « au démarrage ».
LIBELLES_DEMARRAGE = {
    montages.GESTE_RENDRE_AUTOMATIQUE: "Le remonter automatiquement au démarrage…",
    montages.GESTE_OUVRIR_AUTO: "L'ouvrir automatiquement au démarrage…",
    montages.GESTE_REPARER_OUVERTURE: "Réparer l'ouverture au démarrage…",
    montages.GESTE_CORRIGER_DEMARRAGE: "Corriger la ligne de démarrage…",
}


class DialogueChoix(QDialog):
    """Une question, des réponses expliquées, « Continuer… » ou « Annuler »."""

    def __init__(self, parent, titre: str, question: str, choix: list[Choix],
                 defaut: str = "", note: str = ""):
        super().__init__(parent)
        self.setWindowTitle(titre)
        boite = QVBoxLayout(self)
        boite.setSpacing(GAP)
        zone = ZoneDefilante()
        corps = zone.nouveau_contenu(marges=(0, 0, GAP_SM, 0), espacement=GAP_SM)
        corps.addWidget(libelle(f"<b>{html.escape(titre)}</b>"))
        corps.addWidget(libelle(html.escape(question)))
        self._groupe = QButtonGroup(self)
        self._radios: dict[str, QRadioButton] = {}
        for c in choix:
            cadre = _cadre("bg_alt" if c.refus else "card_bg")
            interieur = QVBoxLayout(cadre)
            interieur.setContentsMargins(GAP_MD, GAP_SM, GAP_MD, GAP_SM)
            interieur.setSpacing(PAD_XS)
            radio = QRadioButton(c.titre)
            radio.setEnabled(not c.refus)
            self._groupe.addButton(radio)
            self._radios[c.cle] = radio
            interieur.addWidget(radio)
            interieur.addWidget(libelle(html.escape(c.refus or c.detail),
                                        "text_secondary", FONT_PT_SM))
            corps.addWidget(cadre)
        if note:
            corps.addWidget(libelle(html.escape(note), "text_secondary", FONT_PT_SM))
        corps.addStretch(1)
        boite.addWidget(zone, 1)
        self._boutons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self._boutons.button(QDialogButtonBox.Ok).setText("Continuer…")
        franciser_boutons(self._boutons)
        apply_button_style_to_widget(
            self._boutons.button(QDialogButtonBox.Cancel), "secondary")
        self._boutons.accepted.connect(self.accept)
        self._boutons.rejected.connect(self.reject)
        boite.addWidget(self._boutons)
        if defaut in self._radios and self._radios[defaut].isEnabled():
            self._radios[defaut].setChecked(True)
        self._groupe.buttonToggled.connect(lambda *_a: self._maj())
        self._maj()
        adapter_dialogue_ecran(self, 600, 470, largeur_min=360, hauteur_min=300)

    def _maj(self):
        self._boutons.button(QDialogButtonBox.Ok).setEnabled(bool(self.choisi()))

    def choisi(self) -> str:
        return next((cle for cle, r in self._radios.items() if r.isChecked()), "")

    @classmethod
    def demander(cls, *args, **options) -> str:
        """Clé du choix retenu, "" si la fenêtre est annulée."""
        dialogue = cls(*args, **options)
        return dialogue.choisi() if dialogue.exec() == QDialog.Accepted else ""
