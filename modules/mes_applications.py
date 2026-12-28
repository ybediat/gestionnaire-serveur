"""modules/mes_applications.py — la liste « Mes applications » et « Protéger… ».

Une ligne par application, d'après `core.etat_applications.Inventaire`. Ces
widgets n'exécutent rien : ils émettent des gestes, la page des sauvegardes
(`modules/backups.py`) les réalise.
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    COLORS,
    FONT_PT_CARTE,
    FONT_PT_SM,
    GAP,
    GAP_MD,
    GAP_SM,
    RADIUS,
    apply_button_style_to_widget,
)
from core import etat_applications as ea
from couverture_sauvegarde import note_pour
from ui.helpers import ZoneDefilante, adapter_dialogue_ecran, franciser_boutons, pastille

# Largeur sous laquelle les boutons d'une ligne passent sous son texte.
_LARGEUR_COMPACTE = 660


def pastille_etat(niveau: str) -> str:
    """Pastille d'un état : « à surveiller » a sa couleur, au lieu du gris de
    « rien à dire »."""
    if niveau == "warning":
        return f"<span style='color:{COLORS['warning']};'>&#9679;</span>"
    return pastille({"ok": "reussite", "danger": "probleme"}.get(niveau, "info"))


def _texte(html: str, taille: int = FONT_PT_SM, couleur: str = "text_primary") -> QLabel:
    label = QLabel(html)
    label.setTextFormat(Qt.RichText)
    label.setWordWrap(True)
    label.setStyleSheet(f"color:{COLORS[couleur]}; font-size:{taille}px; border:none;")
    return label


def _echapper(texte) -> str:
    return str(texte).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def boutons_ligne(app: ea.Application) -> list[tuple[str, str, str]]:
    """(geste, libellé, style) des boutons d'une ligne."""
    if app.genre == ea.A_PROTEGER:
        return [("proteger", "Protéger…", "primary"), ("ignorer", "Pas besoin", "subtle")]
    if app.genre == ea.INCONNUE:
        return [("preciser", "Protéger…", "primary"), ("ignorer", "Pas besoin", "subtle")]
    if app.genre == ea.A_RATTACHER:
        return [("rattacher", "Rattacher…", "primary"), ("ouvrir", "Voir", "subtle")]
    if app.genre == ea.AU_COFFRE:
        return [("coffre", "Voir le coffre", "secondary")]
    if app.genre in (ea.ORPHELINE, ea.ANCIENNE):
        return [("ouvrir", "Voir", "secondary")]
    boutons = [("sauvegarder", "Sauvegarder", "secondary")]
    if app.compte:      # la configuration du serveur ne se restaure pas d'un clic
        boutons.append(("restaurer", "Restaurer…", "secondary"))
    return boutons


class ListeApplications(QWidget):
    """Le tableau des applications. `geste(nom, clé de la ligne)` à chaque clic."""

    geste = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._inventaire: ea.Inventaire | None = None
        self._empreinte = None
        self._compact = False
        self._actif = True
        self._boutons: list[QPushButton] = []
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(GAP_SM)
        self._message = _texte("Connectez-vous au serveur pour voir vos applications.",
                               couleur="text_secondary")
        self._layout.addWidget(self._message)
        self._corps: QWidget | None = None

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Hors du calcul de disposition en cours, et seulement si la forme change.
        if self._compact != (self.width() < _LARGEUR_COMPACTE):
            QTimer.singleShot(0, self, self._rendre)

    def montrer(self, inventaire: ea.Inventaire | None, message: str = ""):
        """`None` : rien à montrer, seulement `message`."""
        self._inventaire = inventaire
        self._message.setText(_echapper(message))
        self._message.setVisible(bool(message))
        self._rendre()

    def activer(self, actif: bool):
        self._actif = actif
        for bouton in self._boutons:
            if bouton.property("bloquable"):
                bouton.setEnabled(actif)

    def _rendre(self):
        """Ne reconstruit que si quelque chose a changé (sinon clignotement)."""
        compact = self._compact = self.width() < _LARGEUR_COMPACTE
        empreinte = (compact, repr(self._inventaire))
        if empreinte == self._empreinte:
            return
        self._empreinte = empreinte
        if self._corps is not None:
            self._layout.removeWidget(self._corps)
            self._corps.hide()
            self._corps.deleteLater()
            self._corps = None
        self._boutons = []
        if self._inventaire is None:
            return
        self._corps = QWidget(self)
        corps = QVBoxLayout(self._corps)
        corps.setContentsMargins(0, 0, 0, 0)
        corps.setSpacing(GAP_SM)
        for app in self._inventaire.applications:
            corps.addWidget(self._ligne(app, compact))
        ecartees = self._ligne_ecartees()
        if ecartees is not None:
            corps.addWidget(ecartees)
        self._layout.addWidget(self._corps)
        self.activer(self._actif)

    def _bouton(self, geste: str, texte: str, style: str, cle: str) -> QPushButton:
        bouton = QPushButton(texte)
        apply_button_style_to_widget(bouton, style)
        bouton.setProperty("bloquable", geste not in ("ouvrir", "coffre"))
        bouton.clicked.connect(lambda _c=False: self.geste.emit(geste, cle))
        self._boutons.append(bouton)
        return bouton

    def _ligne(self, app: ea.Application, compact: bool) -> QWidget:
        cadre = QFrame()
        cadre.setObjectName("ligneApplication")
        cadre.setStyleSheet(
            f"QFrame#ligneApplication {{ background:{COLORS['card_bg']}; "
            f"border:1px solid {COLORS['border']}; border-radius:{RADIUS}px; }}")
        grille = QGridLayout(cadre)
        grille.setContentsMargins(GAP_MD, GAP_SM, GAP_MD, GAP_SM)
        grille.setHorizontalSpacing(GAP_MD)
        grille.setVerticalSpacing(2)

        nom = f"<b>{_echapper(app.libelle)}</b>"
        if app.genre in (ea.DECLAREE, ea.A_RATTACHER, ea.ORPHELINE, ea.ANCIENNE):
            # Le nom ouvre la fiche de l'application.
            nom = (f"<a href='#' style='color:{COLORS['primary']}; "
                   f"text-decoration:none;'>{nom}&nbsp;›</a>")
        titre = _texte(nom, FONT_PT_CARTE)
        titre.linkActivated.connect(lambda _l: self.geste.emit("ouvrir", app.cle))
        grille.addWidget(titre, 0, 0, Qt.AlignTop)
        detail = _echapper(app.contenu)
        if app.avertissement:
            detail += (f"<br><span style='color:{COLORS['warning']};'>"
                       f"{_echapper(app.avertissement)}</span>")
        contenu = _texte(detail, couleur="text_secondary")
        contenu.setToolTip("Conteneurs : " + ", ".join(app.conteneurs) if app.conteneurs else "")
        grille.addWidget(contenu, 1, 0, Qt.AlignTop)

        if app.genre in (ea.A_PROTEGER, ea.INCONNUE):
            grille.addWidget(_texte(f"{pastille('probleme')} <b>Aucune sauvegarde</b>"),
                             0, 1, 2, 2, Qt.AlignVCenter)
        else:
            for colonne, (entete, (texte, niveau)) in enumerate(
                    (("Sur ce serveur", app.local), ("Second serveur", app.distant)), start=1):
                grille.addWidget(_texte(entete, couleur="text_secondary"), 0, colonne,
                                 Qt.AlignTop)
                rond = pastille_etat(niveau)
                mot = _echapper(texte)
                if niveau == "warning":
                    mot = f"<span style='color:{COLORS['warning']};'>{mot}</span>"
                grille.addWidget(_texte(f"{rond} {mot}"), 1, colonne, Qt.AlignTop)

        gestes = QHBoxLayout()
        gestes.setSpacing(GAP_SM)
        if not compact:
            gestes.addStretch(1)
        for geste, texte, style in boutons_ligne(app):
            gestes.addWidget(self._bouton(geste, texte, style, app.cle))
        if compact:
            gestes.addStretch(1)
            grille.addLayout(gestes, 2, 0, 1, 3)
        else:
            grille.addLayout(gestes, 0, 3, 2, 1)
            grille.setColumnMinimumWidth(3, 240)
        for colonne, poids in ((0, 4), (1, 3), (2, 3)):
            grille.setColumnStretch(colonne, poids)
        return cadre

    def _ligne_ecartees(self) -> QWidget | None:
        inv = self._inventaire
        morceaux = []
        if inv.ecartees:
            morceaux.append("Écartées par vous : " + ", ".join(sorted(inv.ecartees)))
        if inv.sans_donnees:
            morceaux.append("Sans données à sauvegarder : " + ", ".join(sorted(inv.sans_donnees)))
        if not morceaux:
            return None
        holder = QWidget()
        rangee = QHBoxLayout(holder)
        rangee.setContentsMargins(GAP_MD, 0, 0, 0)
        rangee.addWidget(_texte("<br>".join(_echapper(m) for m in morceaux),
                                couleur="text_secondary"), 1)
        if inv.ecartees:
            rangee.addWidget(self._bouton("reafficher", "Réafficher", "subtle", ""))
        return holder


# ============================================================================
#                               « PROTÉGER… »
# ============================================================================
@dataclass
class ChoixProtection:
    sources: list
    planifier: bool
    maintenant: bool
    second_serveur: bool


class DialogueProteger(QDialog):
    """Quoi protéger, et comment, en une seule fenêtre."""

    def __init__(self, parent, applications: list[ea.Application], horaire: str,
                 copie_possible: bool):
        super().__init__(parent)
        self.setWindowTitle("Protéger mes applications")
        layout = QVBoxLayout(self)
        layout.setSpacing(GAP)
        zone = ZoneDefilante()
        liste = zone.nouveau_contenu(marges=(0, 0, GAP_SM, 0), espacement=GAP_SM)
        liste.addWidget(_texte("Applications à sauvegarder :"))
        self._cases: list[tuple[QCheckBox, ea.Application]] = []
        for app in applications:
            case = QCheckBox(f"{app.libelle} ({app.contenu})")
            case.setChecked(True)
            case.toggled.connect(self._maj)
            liste.addWidget(case)
            note = note_pour(app.ident)
            if note:
                liste.addWidget(_texte(_echapper(note), couleur="warning"))
            self._cases.append((case, app))
        liste.addStretch(1)
        layout.addWidget(zone, 1)

        self._planifier = QCheckBox(f"Sauvegarder automatiquement : {horaire}")
        self._planifier.setChecked(True)
        self._planifier.setToolTip("Jours et heure se changent dans l'onglet Planning.")
        layout.addWidget(self._planifier)
        self._second = QCheckBox("Copier aussi sur le second serveur")
        self._second.setChecked(copie_possible)
        layout.addWidget(self._second)
        self._second.setVisible(copie_possible)
        self._maintenant = QCheckBox("Faire une première sauvegarde tout de suite")
        self._maintenant.setChecked(True)
        layout.addWidget(self._maintenant)
        layout.addWidget(_texte(
            "Certaines applications s'arrêtent quelques instants pendant leur copie. "
            "Chaque commande vous est montrée avant d'être lancée.",
            couleur="text_secondary"))

        self._boutons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self._boutons.button(QDialogButtonBox.Ok).setText("Protéger")
        franciser_boutons(self._boutons)
        self._boutons.accepted.connect(self.accept)
        self._boutons.rejected.connect(self.reject)
        layout.addWidget(self._boutons)
        adapter_dialogue_ecran(self, 560, 460, largeur_min=360, hauteur_min=300)
        self._maj()

    def _maj(self):
        self._boutons.button(QDialogButtonBox.Ok).setEnabled(
            any(c.isChecked() for c, _a in self._cases))

    def choix(self) -> ChoixProtection:
        return ChoixProtection(
            [app.source for case, app in self._cases if case.isChecked()],
            self._planifier.isChecked(), self._maintenant.isChecked(),
            self._second.isChecked(),
        )
