"""ui/explications.py — Les widgets qui expliquent une commande ou un fichier (12/10/2026).

Trois outils de la page Installation (et de la fiche en lecture), branchés sur la
logique pure de `core/decorticage.py` :

* `VueCommande` : la commande à l'identique, chaque mot connu en bleu ; son
  explication s'affiche **au survol** (ou au clic) dans une infobulle ;
* `VueFichier` : un fichier écrit sur le serveur, **en clair**, les lignes
  expliquées surlignées ; l'explication s'affiche au survol de la ligne ;
* `infobulle_lien` : la définition du lexique au survol d'un lien `lexique:`,
  sans avoir à cliquer.

Chaque vue a son pendant « à lire » (`tableau_explications`), déplié par un
`Depliant` : pour qui préfère lire d'un trait, ou navigue au clavier.
"""
from __future__ import annotations

import html

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QTextFormat
from PySide6.QtWidgets import (
    QLabel,
    QPlainTextEdit,
    QTextBrowser,
    QTextEdit,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from common_styles import COLORS, RADIUS_SM
from core.decorticage import decortiquer, expliquer_lignes, mots_expliques
from core.lexique import definition as definition_lexique
from ui.helpers import render_markdown

# Largeur des infobulles : sans elle, une explication de deux phrases
# s'étalerait sur une seule ligne de toute la largeur de l'écran.
_LARGEUR_INFOBULLE = 380
_POLICE_CODE = "Consolas"
# Taille en pixels, fixée dans la feuille de style : le thème de l'application
# impose sa police à tous les widgets, un simple `setFont` serait écrasé.
_TAILLE_CODE_PX = 13


def html_infobulle(texte_md: str) -> str:
    """Markdown → HTML d'infobulle, à largeur bornée (table : Qt la respecte)."""
    return (
        f"<table width='{_LARGEUR_INFOBULLE}'><tr><td>"
        f"{render_markdown(texte_md)}</td></tr></table>"
    )


def montrer_infobulle(widget: QWidget, texte_md: str) -> None:
    """Affiche `texte_md` en infobulle sous la souris (ou la masque si vide)."""
    if texte_md:
        QToolTip.showText(QCursor.pos(), html_infobulle(texte_md), widget)
    else:
        QToolTip.hideText()


def infobulle_lien(url: QUrl, widget: QWidget) -> None:
    """Survol d'un lien : la définition du lexique pour un `lexique:terme`.

    Branché sur le signal `highlighted` d'un QTextBrowser (ou `linkHovered`
    d'un QLabel). Les autres liens (web, `fiche:`, `tunnel:`) n'ont pas
    d'infobulle : leur texte dit déjà où ils mènent.
    """
    if url.scheme() == "lexique":
        defi = definition_lexique(url.path())
        montrer_infobulle(widget, defi or "")
    else:
        QToolTip.hideText()


def _police_code() -> QFont:
    police = QFont(_POLICE_CODE)
    police.setPixelSize(_TAILLE_CODE_PX)
    return police


def _hauteur_lignes(nb_lignes: int, plafond: int) -> int:
    """Hauteur d'une vue de code pour `nb_lignes` : lignes + marges du document,
    de la bordure et du padding de `_style_code`."""
    pas = QFontMetrics(_police_code()).lineSpacing()
    # +1 px par ligne : le bloc d'un QPlainTextEdit est un peu plus haut que
    # l'interligne de la police (constaté sur l'aperçu du 13/10/2026).
    return min((pas + 1) * max(1, nb_lignes) + 36, plafond)


def _style_code() -> str:
    return (
        f"font-family:'{_POLICE_CODE}'; font-size:{_TAILLE_CODE_PX}px; "
        f"background:{COLORS['bg_alt']}; color:{COLORS['text_primary']}; "
        f"border:1px solid {COLORS['border']}; border-radius:{RADIUS_SM}px; padding:6px;"
    )


# ============================================================================
#                      UNE COMMANDE, MOT À MOT
# ============================================================================
class VueCommande(QTextBrowser):
    """Une commande affichée à l'identique, mots connus en bleu (sans soulignement).

    Chaque mot expliqué devient un lien interne `mot:<n>` : survolé, son
    explication s'affiche en infobulle ; cliqué, aussi (pour un écran tactile
    ou un survol trop bref). Le texte reste sélectionnable et copiable.
    """

    def __init__(self, shell: str, propres: tuple[tuple[str, str], ...] = (), parent=None):
        super().__init__(parent)
        self._decoupage = decortiquer(shell, propres)
        self.setOpenLinks(False)
        self.setLineWrapMode(QTextEdit.NoWrap)
        self.setFont(_police_code())
        self.setStyleSheet(f"QTextBrowser {{ {_style_code()} }}")
        self.document().setDefaultStyleSheet(
            f"a {{ color:{COLORS['primary']}; text-decoration:none; }}"
            f"pre {{ margin:0; font-family:'{_POLICE_CODE}'; font-size:{_TAILLE_CODE_PX}px; }}"
        )
        morceaux = []
        for i, (mot, explication) in enumerate(self._decoupage):
            texte = html.escape(mot)
            morceaux.append(f"<a href='mot:{i}'>{texte}</a>" if explication else texte)
        self.setHtml(f"<pre>{''.join(morceaux)}</pre>")
        self.setFixedHeight(_hauteur_lignes(shell.count("\n") + 1, 160))
        self.highlighted.connect(self._survol)
        self.anchorClicked.connect(self._survol)

    def mots_expliques(self) -> list[tuple[str, str]]:
        """Pour le tableau « Décortiquer » : les mots expliqués, sans doublon."""
        return mots_expliques(self._decoupage)

    def _survol(self, url: QUrl) -> None:
        if url.scheme() != "mot":
            QToolTip.hideText()
            return
        try:
            mot, explication = self._decoupage[int(url.path())]
        except (ValueError, IndexError):
            return
        montrer_infobulle(self, f"**`{mot}`** — {explication}")


# ============================================================================
#                      UN FICHIER, LIGNE PAR LIGNE
# ============================================================================
class VueFichier(QPlainTextEdit):
    """Un fichier en clair, lignes expliquées surlignées, explication au survol.

    En lecture seule ; le texte reste sélectionnable. La hauteur suit le
    contenu jusqu'à un plafond, au-delà la vue défile.
    """

    _HAUTEUR_MAX = 420

    def __init__(self, contenu: str, annotations: tuple[tuple[str, str], ...] = (),
                 parent=None):
        super().__init__(parent)
        self._lignes = expliquer_lignes(contenu, annotations)
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.setFont(_police_code())
        self.setStyleSheet(f"QPlainTextEdit {{ {_style_code()} }}")
        self.setPlainText(contenu.rstrip("\n"))
        self.viewport().setMouseTracking(True)
        self._surligner()
        self.setFixedHeight(_hauteur_lignes(len(self._lignes), self._HAUTEUR_MAX))

    def lignes_expliquees(self) -> list[tuple[str, str]]:
        """Pour le tableau « Expliquer les lignes » : (ligne, explication)."""
        return [(l.strip(), e) for l, e in self._lignes if e]

    def _surligner(self) -> None:
        """Fond discret sur chaque ligne expliquée : « survolez-moi »."""
        selections = []
        # Teinte du bleu de l'application, très légère : même couleur que les mots
        # expliqués d'une commande, lisible en thème clair comme sombre.
        fond = QColor(COLORS["primary"])
        fond.setAlpha(38)
        bloc = self.document().begin()
        for _ligne, explication in self._lignes:
            if not bloc.isValid():
                break
            if explication:
                sel = QTextEdit.ExtraSelection()
                sel.format.setBackground(fond)
                sel.format.setProperty(QTextFormat.FullWidthSelection, True)
                sel.cursor = self.textCursor()
                sel.cursor.setPosition(bloc.position())
                selections.append(sel)
            bloc = bloc.next()
        self.setExtraSelections(selections)

    def mouseMoveEvent(self, event) -> None:
        # Les événements souris du viewport arrivent ici (QAbstractScrollArea).
        bloc = self.cursorForPosition(event.position().toPoint()).blockNumber()
        explication = self._lignes[bloc][1] if 0 <= bloc < len(self._lignes) else ""
        if explication:
            QToolTip.showText(event.globalPosition().toPoint(),
                              html_infobulle(explication), self.viewport())
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)


# ============================================================================
#                      LA VERSION « À LIRE »
# ============================================================================
def tableau_explications(couples: list[tuple[str, str]]) -> QLabel:
    """Tableau à deux colonnes : `code` | explication. Texte sélectionnable."""
    lignes = "".join(
        f"<tr><td style='padding:2px 10px 2px 0; white-space:nowrap;'>"
        f"<code>{html.escape(code)}</code></td>"
        f"<td style='padding:2px 0;'>{render_markdown(texte)}</td></tr>"
        for code, texte in couples
    )
    label = QLabel(f"<table>{lignes}</table>")
    label.setTextFormat(Qt.RichText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    # Sans bordure : dans une carte, le thème encadrerait sinon chaque QLabel.
    label.setStyleSheet(
        f"color:{COLORS['text_primary']}; border:none; background:transparent;"
    )
    return label


def bloc_lisible(texte: str) -> QPlainTextEdit:
    """La version lisible d'une commande-script, en monospace, commentaires compris."""
    vue = QPlainTextEdit()
    vue.setReadOnly(True)
    vue.setLineWrapMode(QPlainTextEdit.NoWrap)
    vue.setFont(_police_code())
    vue.setStyleSheet(f"QPlainTextEdit {{ {_style_code()} }}")
    vue.setPlainText(texte.strip("\n"))
    vue.setFixedHeight(_hauteur_lignes(texte.strip("\n").count("\n") + 1, 420))
    return vue


class Depliant(QWidget):
    """Un petit bouton « ▸ libellé » qui montre ou cache un contenu, replié au départ.

    Le contenu est rattaché au layout AVANT d'être masqué (règle de parentage
    du projet) : il ne peut pas surgir en fenêtre indépendante.
    """

    def __init__(self, libelle: str, contenu: QWidget, parent=None):
        super().__init__(parent)
        self._libelle = libelle
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        self._bouton = QToolButton()
        self._bouton.setCheckable(True)
        self._bouton.setAutoRaise(True)
        self._bouton.setCursor(Qt.PointingHandCursor)
        self._bouton.setStyleSheet(
            f"QToolButton {{ color:{COLORS['primary']}; border:none; padding:0; }}"
        )
        self._bouton.toggled.connect(self._basculer)
        v.addWidget(self._bouton, 0, Qt.AlignLeft)
        self._contenu = contenu
        v.addWidget(contenu)
        contenu.setVisible(False)
        self._basculer(False)

    def _basculer(self, deplie: bool) -> None:
        self._bouton.setText(("▾ " if deplie else "▸ ") + self._libelle)
        self._contenu.setVisible(deplie)
