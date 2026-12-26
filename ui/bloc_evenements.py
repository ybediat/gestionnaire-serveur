"""ui/bloc_evenements.py — bloc « Derniers événements » (brique 24).

Autrefois sur la page Accueil, aujourd'hui en bas de la Vue d'ensemble du
tableau de bord : une ligne de synthèse sur la période, les dix derniers
faits marquants (cliquables vers leur page) et « Tout l'historique… ».
"""
from __future__ import annotations

import html
from datetime import datetime, timedelta

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from common_styles import COLORS, RADIUS_SM, apply_button_style_to_widget, apply_title_style_to_label
from core import evenements as evts_mod
from core.evenements import Evenement
from ui.helpers import NIVEAU_COLORS, pastille

# Nombre d'événements montrés (le reste est dans le dialogue « historique »).
NB_EVENEMENTS = 10


class _EvenementRow(QWidget):
    """Une ligne d'événement (tableau de bord) : pastille, date, titre, détail.

    Cliquable seulement si la page d'origine existe — inutile de faire miroiter
    une navigation vers un module pas encore écrit.
    """

    clicked = Signal()

    # Largeur de la colonne date, répétée ici pour aligner l'indentation du
    # détail (deuxième ligne) sous le titre plutôt que sous la pastille.
    _LARGEUR_DATE = 130
    _ESPACEMENT = 8

    def __init__(self, evt: Evenement, maintenant: datetime, cliquable: bool):
        super().__init__()
        self._cliquable = cliquable
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(2)

        # Titre sur sa propre ligne, seul widget à retour à la ligne face à la
        # date (largeur fixe) : deux labels en `wordWrap` qui se partagent une
        # même QHBoxLayout par un facteur d'étirement ne se répartissent PAS
        # correctement la largeur disponible — un excédent de place peut rester
        # inutilisé sur la droite pendant que les deux textes se tassent quand
        # même sur plusieurs lignes (constaté le 25/08/2026 par Yannis : les
        # textes de l'Accueil se tronquaient un fois sur deux). Le détail
        # descend donc sur sa propre ligne plutôt que de partager celle du
        # titre — chacun reçoit alors TOUTE la largeur de la carte pour
        # s'étaler, comme `_summary` (dashboard.py) ou `binds_caption`
        # (même page) qui n'ont jamais eu ce problème.
        ligne_titre = QHBoxLayout()
        ligne_titre.setContentsMargins(0, 0, 0, 0)
        ligne_titre.setSpacing(self._ESPACEMENT)

        date = QLabel(f"{pastille(evt.niveau)} "
                      f"{html.escape(evts_mod.date_lisible(evt.horodatage, maintenant))}")
        date.setTextFormat(Qt.RichText)
        date.setMinimumWidth(self._LARGEUR_DATE)
        date.setStyleSheet(f"color:{COLORS['text_secondary']};")
        ligne_titre.addWidget(date)

        # Le texte vient d'un libellé rédigé par la page appelante, mais il peut
        # contenir un nom de conteneur exotique : on échappe, comme le journal.
        titre = QLabel(html.escape(evt.titre))
        titre.setTextFormat(Qt.RichText)
        titre.setWordWrap(True)
        titre.setStyleSheet(f"color:{NIVEAU_COLORS.get(evt.niveau, COLORS['text_primary'])};")
        ligne_titre.addWidget(titre, 1)

        layout.addLayout(ligne_titre)

        if evt.detail:
            detail = QLabel(html.escape(evt.detail))
            detail.setTextFormat(Qt.RichText)
            detail.setWordWrap(True)
            detail.setStyleSheet(f"color:{COLORS['text_light']};")
            detail.setContentsMargins(self._LARGEUR_DATE + self._ESPACEMENT, 0, 0, 0)
            layout.addWidget(detail)

        if cliquable:
            self.setCursor(Qt.PointingHandCursor)
            self.setToolTip(f"Ouvrir la page « {evt.source} »")
            # Seule affordance de clic avant ceci : le curseur (rien au survol
            # tant que la souris ne bouge pas). `WA_StyledBackground` est
            # nécessaire : un QWidget nu ignore `background-color` en QSS.
            self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            self.setStyleSheet(
                f"_EvenementRow {{ border-radius: {RADIUS_SM}px; }}"
                f"_EvenementRow:hover {{ background-color: {COLORS['bg_hover']}; }}"
            )

    def mouseReleaseEvent(self, event):
        if self._cliquable and event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)



class BlocEvenements(QWidget):
    """Titre + « Tout l'historique… », synthèse de la période, dernières lignes.

    `services` sert à savoir si la page d'origine d'un événement existe et à
    l'ouvrir ; `ouvrir_historique` est appelée par le bouton.
    """

    def __init__(self, services, ouvrir_historique=None, parent=None):
        super().__init__(parent)
        self._services = services
        self._ouvrir_historique = ouvrir_historique
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        entete = QHBoxLayout()
        titre = QLabel("Derniers événements")
        apply_title_style_to_label(titre, "section")
        entete.addWidget(titre)
        entete.addStretch(1)
        self._historique_btn = QPushButton("Tout l'historique…")
        apply_button_style_to_widget(self._historique_btn, "secondary")
        self._historique_btn.clicked.connect(self._on_historique)
        entete.addWidget(self._historique_btn)
        layout.addLayout(entete)

        self._resume = QLabel()
        self._resume.setTextFormat(Qt.RichText)
        layout.addWidget(self._resume)

        self._lignes = QWidget()
        self._lignes_layout = QVBoxLayout(self._lignes)
        self._lignes_layout.setContentsMargins(0, 0, 0, 0)
        self._lignes_layout.setSpacing(0)
        layout.addWidget(self._lignes)
        self.definir([], 7)

    def brancher_historique(self, ouvrir_historique) -> None:
        self._ouvrir_historique = ouvrir_historique

    def _on_historique(self):
        if self._ouvrir_historique is not None:
            self._ouvrir_historique()

    def definir(self, evenements: list[Evenement], jours: int) -> None:
        """Remplit la synthèse et les dernières lignes (appelé à chaque ajout)."""
        while self._lignes_layout.count():
            item = self._lignes_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        jours = max(1, int(jours or 7))
        maintenant = datetime.now()
        nb_info, nb_ok, nb_ko = evts_mod.resume(evenements, maintenant - timedelta(days=jours))
        self._resume.setText(
            f"<b>{jours} jours</b> : "
            f"{pastille('reussite')} {nb_ok} réussite{'s' if nb_ok > 1 else ''} · "
            f"{pastille('probleme')} {nb_ko} problème{'s' if nb_ko > 1 else ''} · "
            f"{pastille('info')} {nb_info} info"
        )
        self._resume.setVisible(bool(evenements))

        if not evenements:
            vide = QLabel(
                "Aucun événement pour l'instant. Les sauvegardes, mises à jour "
                "et incidents apparaîtront ici."
            )
            vide.setWordWrap(True)
            vide.setStyleSheet(f"color:{COLORS['text_light']};")
            self._lignes_layout.addWidget(vide)
            return

        for evt in evenements[:NB_EVENEMENTS]:
            cliquable = bool(evt.source) and self._services.page_exists(evt.source)
            ligne = _EvenementRow(evt, maintenant, cliquable)
            if cliquable:
                ligne.clicked.connect(
                    lambda source=evt.source: self._services.open_page(source)
                )
            self._lignes_layout.addWidget(ligne)
