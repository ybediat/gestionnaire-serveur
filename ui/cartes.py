"""ui/cartes.py — cartes cliquables et leur grille (bibliothèque et catalogue).

Sorties de `modules/installation.py` le 25/12/2026 pour que la bibliothèque des
parcours et le catalogue de logiciels montrent exactement les mêmes cartes.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QGridLayout, QSizePolicy, QWidget

from common_styles import COLORS, GAP, RADIUS
from core.bibliotheque_parcours import colonnes_grille


def style_carte(nom: str, mise_en_avant: bool) -> str:
    """Carte cliquable : liseré d'accent au survol et au focus clavier."""
    bordure = COLORS["primary"] if mise_en_avant else COLORS["border"]
    return (
        f"#{nom} {{ background:{COLORS['card_bg']}; border:1px solid {bordure}; "
        f"border-radius:{RADIUS}px; }}"
        f"#{nom} QLabel {{ border:none; background:transparent; }}"
    )


class CarteCliquable(QFrame):
    """Une carte entièrement cliquable, et activable au clavier (Tab puis Entrée
    ou Espace) : elle émet `ouvrir(cle)`. Le contenu est à la classe fille."""

    ouvrir = Signal(str)
    _NOM = "carteBiblio"

    def __init__(self, cle: str, titre: str, parent=None):
        super().__init__(parent)
        self.cle = cle
        self.filtree = False            # masquée par la recherche
        self._mise_en_avant = False
        self.setObjectName(self._NOM)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(titre)
        self.setToolTip(f"Ouvrir « {titre} »")
        # Hauteur libre : les cartes d'une même rangée prennent la même hauteur.
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

    def _poser_style(self) -> None:
        self.setStyleSheet(style_carte(self._NOM, self._mise_en_avant or self.hasFocus()))

    def mousePressEvent(self, event) -> None:  # noqa: N802 — nom imposé par Qt
        if event.button() == Qt.LeftButton:
            event.accept()
            self.ouvrir.emit(self.cle)
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 — nom imposé par Qt
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.ouvrir.emit(self.cle)
            return
        super().keyPressEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802 — nom imposé par Qt
        self._mise_en_avant = True
        self._poser_style()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 — nom imposé par Qt
        self._mise_en_avant = False
        self._poser_style()
        super().leaveEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802 — nom imposé par Qt
        super().focusInEvent(event)
        self._poser_style()

    def focusOutEvent(self, event) -> None:  # noqa: N802 — nom imposé par Qt
        super().focusOutEvent(event)
        self._poser_style()


class GrilleCartes(QWidget):
    """Grille de cartes dont le nombre de colonnes suit la largeur disponible
    (`core.bibliotheque_parcours.colonnes_grille`) ; les cartes filtrées par la
    recherche sortent de la grille sans laisser de trou.

    `colonnes_fixes` : garder autant de colonnes qu'il en tient même s'il y a
    moins de cartes, pour que les grilles empilées s'alignent entre elles."""

    def __init__(self, parent=None, *, colonnes_fixes: bool = False):
        super().__init__(parent)
        self._grille = QGridLayout(self)
        self._grille.setContentsMargins(0, 0, 0, 0)
        self._grille.setSpacing(GAP)
        self._cartes: list = []
        self._cle = None
        self._colonnes_fixes = colonnes_fixes
        self._vides: list[QWidget] = []

    def ajouter(self, carte) -> None:
        self._cartes.append(carte)
        self._grille.addWidget(carte, 0, len(self._cartes) - 1)

    def elements(self) -> list:
        return list(self._cartes)

    def poser(self, force: bool = False) -> None:
        visibles = [c for c in self._cartes if not c.filtree]
        colonnes = colonnes_grille(
            self.width(), 99 if self._colonnes_fixes else len(visibles))
        cle = (colonnes, tuple(c.cle for c in visibles))
        if cle == self._cle and not force:
            return
        self._cle = cle
        for carte in self._cartes:
            self._grille.removeWidget(carte)
        for i in range(self._grille.columnCount()):
            self._grille.setColumnStretch(i, 0)
        for rang, carte in enumerate(visibles):
            self._grille.addWidget(carte, rang // colonnes, rang % colonnes)
        for i in range(colonnes):
            self._grille.setColumnStretch(i, 1)
        if self._colonnes_fixes:
            self._combler(range(len(visibles), colonnes))
        for carte in self._cartes:
            carte.setVisible(not carte.filtree)

    def _combler(self, colonnes) -> None:
        """Un vide dans chaque colonne sans carte : Qt supprime sinon son
        espacement, et les cartes ne s'alignent plus d'une grille à l'autre."""
        for vide in self._vides:
            self._grille.removeWidget(vide)
            vide.deleteLater()
        self._vides = []
        for colonne in colonnes:
            vide = QWidget(self)
            self._grille.addWidget(vide, 0, colonne)
            vide.setVisible(True)
            self._vides.append(vide)

    def resizeEvent(self, event) -> None:  # noqa: N802 — nom imposé par Qt
        super().resizeEvent(event)
        self.poser()
