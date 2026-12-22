"""ui/avancement.py — barre d'avancement d'un long travail sur le serveur.

Trois états : pourcentage connu, volume connu seulement, ou simple activité
(barre qui défile) avec le temps écoulé : l'écran n'est jamais figé.
"""
from __future__ import annotations

import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QProgressBar, QVBoxLayout, QWidget

from common_styles import GAP, get_progressbar_style
from core import avancement as av
from core.coffre_restic import taille_lisible
from ui.helpers import texte_carte


class BarreAvancement(QWidget):
    """À poser dans un layout ; invisible tant que rien ne tourne."""

    def __init__(self, parent=None):
        super().__init__(parent)
        disposition = QVBoxLayout(self)
        disposition.setContentsMargins(0, 0, 0, 0)
        disposition.setSpacing(GAP)
        self._texte = texte_carte("")
        self._barre = QProgressBar(self)
        self._barre.setStyleSheet(get_progressbar_style())
        self._barre.setTextVisible(False)
        disposition.addWidget(self._texte)
        disposition.addWidget(self._barre)
        self._activite = ""
        self._debut = 0.0
        self._minuteur = QTimer(self)
        self._minuteur.setInterval(1000)
        self._minuteur.timeout.connect(self._maj_ecoule)
        self.setVisible(False)

    def activite(self, texte: str) -> None:
        """Étape sans mesure : barre qui défile et temps écoulé."""
        self._activite = texte
        self._debut = time.monotonic()
        self._barre.setRange(0, 0)
        self._maj_ecoule()
        self._minuteur.start()
        self.setVisible(True)

    def _maj_ecoule(self) -> None:
        secondes = int(time.monotonic() - self._debut)
        self._texte.setText(f"{self._activite} (depuis {secondes // 60} min {secondes % 60:02d} s)")

    def montrer(self, avance: av.Avance) -> None:
        if not avance.mesuree:
            self.activite(av.phrase(avance, taille_lisible))
            return
        self._minuteur.stop()
        self._texte.setText(av.phrase(avance, taille_lisible))
        if avance.pourcent is None:
            self._barre.setRange(0, 0)
        else:
            self._barre.setRange(0, 100)
            self._barre.setValue(avance.pourcent)
        self.setVisible(True)

    def ligne(self, texte: str) -> bool:
        """Vrai si la ligne reçue était une mesure (à ne pas mettre en console)."""
        avance = av.lire_avance(texte)
        if avance is not None:
            self.montrer(avance)
        return avance is not None or str(texte).startswith(av.MARQUE)

    def arreter(self) -> None:
        self._minuteur.stop()
        self.setVisible(False)
