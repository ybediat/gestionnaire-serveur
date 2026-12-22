"""Dialogue « Thème de l'interface » (menu Affichage > Thème…).

Trois choix présentés en vignettes d'aperçu : comme Windows, clair, sombre.
Le choix est enregistré dans la configuration (clé globale « theme ») et
s'applique au lancement suivant : les styles sont calculés à la construction
des widgets, les repeindre tous à chaud demanderait de reconstruire chaque
page. Le dialogue propose donc de redémarrer l'application tout de suite.
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from common_styles import (
    COLORS,
    DARK_COLORS,
    LIGHT_COLORS,
    MODES_THEME,
    apply_button_style_to_widget,
    normaliser_mode_theme,
)

_LARGEUR_APERCU, _HAUTEUR_APERCU = 132, 84


def _dessiner_fenetre(p: QPainter, zone: QRectF, palette: dict) -> None:
    """Mini-fenêtre de l'appli dans une palette : barre latérale, carte, accent."""
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(palette["bg"]))
    p.drawRect(zone)
    barre = QRectF(zone.left(), zone.top(), zone.width() * 0.28, zone.height())
    p.setBrush(QColor(palette["sidebar_bg"]))
    p.drawRect(barre)
    # Trois lignes de navigation, la première « active ».
    for i in range(3):
        ligne = QRectF(barre.left() + 6, barre.top() + 10 + i * 11, barre.width() - 12, 5)
        p.setBrush(QColor(palette["primary"] if i == 0 else palette["border"]))
        p.drawRoundedRect(ligne, 2, 2)
    # Titre de page + carte avec un bouton principal.
    gauche = barre.right() + 8
    p.setBrush(QColor(palette["text_primary"]))
    p.drawRoundedRect(QRectF(gauche, zone.top() + 9, 34, 6), 3, 3)
    carte = QRectF(gauche, zone.top() + 22, zone.right() - gauche - 8, zone.height() - 30)
    p.setBrush(QColor(palette["card_bg"]))
    p.setPen(QColor(palette["border"]))
    p.drawRoundedRect(carte, 4, 4)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(palette["text_secondary"]))
    p.drawRoundedRect(QRectF(carte.left() + 7, carte.top() + 8, carte.width() * 0.6, 4), 2, 2)
    p.drawRoundedRect(QRectF(carte.left() + 7, carte.top() + 16, carte.width() * 0.4, 4), 2, 2)
    p.setBrush(QColor(palette["primary"]))
    p.drawRoundedRect(QRectF(carte.left() + 7, carte.bottom() - 15, 30, 9), 3, 3)


def apercu_theme(mode: str, ratio: float = 2.0) -> QPixmap:
    """Vignette d'aperçu d'un mode ; « systeme » = moitié claire, moitié sombre."""
    image = QPixmap(int(_LARGEUR_APERCU * ratio), int(_HAUTEUR_APERCU * ratio))
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    zone = QRectF(0, 0, _LARGEUR_APERCU, _HAUTEUR_APERCU)
    cadre = QPainterPath()
    cadre.addRoundedRect(zone, 6, 6)
    p.setClipPath(cadre)
    if mode == "systeme":
        _dessiner_fenetre(p, zone, LIGHT_COLORS)
        # Moitié droite en sombre, coupée en diagonale.
        diagonale = QPainterPath()
        diagonale.moveTo(zone.width() * 0.62, 0)
        diagonale.lineTo(zone.width(), 0)
        diagonale.lineTo(zone.width(), zone.height())
        diagonale.lineTo(zone.width() * 0.38, zone.height())
        diagonale.closeSubpath()
        p.setClipPath(cadre.intersected(diagonale))
        _dessiner_fenetre(p, zone, DARK_COLORS)
    else:
        _dessiner_fenetre(p, zone, DARK_COLORS if mode == "sombre" else LIGHT_COLORS)
    p.end()
    return image


class DialogueTheme(QDialog):
    """Choix du thème. Après `exec()` accepté : `choix()` et `redemarrer_demande()`."""

    def __init__(self, parent, mode_actuel: str):
        super().__init__(parent)
        self.setWindowTitle("Thème de l'interface")
        self._mode_actuel = normaliser_mode_theme(mode_actuel)
        self._redemarrer = False

        racine = QVBoxLayout(self)
        racine.setContentsMargins(20, 18, 20, 16)
        racine.setSpacing(14)
        intro = QLabel("Choisissez l'apparence de l'application.")
        intro.setStyleSheet(f"color:{COLORS['text_secondary']};")
        racine.addWidget(intro)

        ligne = QHBoxLayout()
        ligne.setSpacing(12)
        self._groupe = QButtonGroup(self)
        self._groupe.setExclusive(True)
        for mode, libelle in MODES_THEME.items():
            vignette = QPushButton()
            vignette.setCheckable(True)
            vignette.setIcon(QIcon(apercu_theme(mode, self.devicePixelRatioF())))
            vignette.setIconSize(QSize(_LARGEUR_APERCU, _HAUTEUR_APERCU))
            vignette.setFixedSize(_LARGEUR_APERCU + 16, _HAUTEUR_APERCU + 16)
            vignette.setCursor(Qt.CursorShape.PointingHandCursor)
            vignette.setToolTip(libelle)
            # Vignette choisie : cadre épais à la couleur d'accent.
            vignette.setStyleSheet(
                f"QPushButton {{ background:{COLORS['card_bg']}; border:2px solid {COLORS['border']}; "
                f"border-radius:10px; padding:0px; }}"
                f"QPushButton:hover {{ border-color:{COLORS['border_hover']}; }}"
                f"QPushButton:checked {{ border:2px solid {COLORS['primary']}; "
                f"background:{COLORS['primary_soft']}; }}"
            )
            vignette.setProperty("mode", mode)
            self._groupe.addButton(vignette)
            colonne = QVBoxLayout()
            colonne.setSpacing(6)
            colonne.addWidget(vignette, 0, Qt.AlignHCenter)
            texte = QLabel(libelle)
            texte.setAlignment(Qt.AlignHCenter)
            texte.setStyleSheet(f"color:{COLORS['text_primary']}; font-weight:600;")
            colonne.addWidget(texte)
            ligne.addLayout(colonne)
            if mode == self._mode_actuel:
                vignette.setChecked(True)
        racine.addLayout(ligne)

        note = QLabel(
            "Le nouveau thème s'applique au prochain lancement de l'application. "
            "En redémarrant maintenant, le mot de passe maître vous sera redemandé "
            "si le verrou est activé."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:12px;")
        racine.addWidget(note)

        boutons = QHBoxLayout()
        boutons.addStretch(1)
        annuler = QPushButton("Annuler")
        apply_button_style_to_widget(annuler, "subtle")
        annuler.clicked.connect(self.reject)
        self._enregistrer = QPushButton("Enregistrer")
        apply_button_style_to_widget(self._enregistrer, "secondary")
        self._enregistrer.clicked.connect(lambda: self._valider(False))
        self._redemarrer_btn = QPushButton("Enregistrer et redémarrer")
        apply_button_style_to_widget(self._redemarrer_btn, "primary")
        self._redemarrer_btn.clicked.connect(lambda: self._valider(True))
        for bouton in (annuler, self._enregistrer, self._redemarrer_btn):
            boutons.addWidget(bouton)
        racine.addLayout(boutons)

        self._groupe.buttonToggled.connect(lambda *_: self._maj_boutons())
        self._maj_boutons()

    def choix(self) -> str:
        bouton = self._groupe.checkedButton()
        return str(bouton.property("mode")) if bouton is not None else self._mode_actuel

    def redemarrer_demande(self) -> bool:
        return self._redemarrer

    def _maj_boutons(self):
        # Rien à enregistrer tant que le choix est celui déjà en place.
        change = self.choix() != self._mode_actuel
        self._enregistrer.setEnabled(change)
        self._redemarrer_btn.setEnabled(change)

    def _valider(self, redemarrer: bool):
        self._redemarrer = redemarrer
        self.accept()
