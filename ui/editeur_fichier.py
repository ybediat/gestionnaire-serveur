"""ui/editeur_fichier.py — le dialogue « Éditer un fichier du serveur » (brique 70).

La Console refuse `nano` (programme plein écran, illisible dans un
`QPlainTextEdit`) : voici l'alternative. Un chemin, un contenu, deux boutons.
Toute la logique — scripts, gardes, analyse des réponses — vit dans
`core/edition_fichier.py`, testée sans Qt ; ce fichier ne fait que l'habiller et
enchaîner deux `run_async`.

Trois portes d'entrée l'ouvrent : le bouton de la page Console, le bouton
« Écrire ce fichier sur le serveur… » d'un bloc à coller de parcours, et
l'explorateur d'un stockage d'application. Dans ce dernier cas,
`racine_autorisee` empêche le champ de chemin de sortir du stockage parcouru.
Pour un parcours, `contenu_propose` porte le texte du bloc, déjà substitué.

Ajouts du 30/12/2026 : numéros de ligne, recherche (Ctrl+F), aller à la ligne
(Ctrl+G), bouton « Vérifier » (validation sans enregistrer, erreur ramenée à sa
ligne), « Versions précédentes… » (les copies `.bak`), caractères pièges collés
depuis une page web, fusion quand le fichier a changé pendant l'édition, et
« Redémarrer la stack » après l'enregistrement d'un compose ou de son `.env`.
`ouvrir_editeur` renvoie désormais True si le fichier a été enregistré, et
accepte `aller_a` (numéro de ligne ou texte à trouver) pour ouvrir au bon
endroit.

Deux règles de conduite, décidées avec Yannis le 06/09/2026 :

* **on avertit, on ne bloque pas** — l'éditeur est le prolongement de la
  Console, qui assume le « zéro friction » (brique 11). Un fichier délicat
  affiche un bandeau, jamais un refus ;
* **on n'écrase jamais en douce** — si le fichier existe déjà, c'est SON contenu
  qui s'affiche, pas celui que le parcours propose ; le remplacer demande un
  clic explicite.
"""
from __future__ import annotations

import posixpath

from PySide6.QtCore import QRect, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeySequence,
    QPainter,
    QShortcut,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFormat,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    COLORS,
    FONT_PT_SM,
    GAP_SM,
    PAD_V,
    PAD_XS,
    RADIUS_PILL,
    RADIUS_SM,
    apply_button_style_to_widget,
)
from core.edition_fichier import (
    ErreurEdition,
    LectureFichier,
    MAX_SAUVEGARDES,
    analyser_ecriture,
    analyser_lecture,
    build_ecriture_cmd,
    build_lecture_cmd,
    analyser_projet_stack,
    build_projet_stack_cmd,
    build_redemarrage_stack_cmd,
    build_verification_cmd,
    caracteres_pieges,
    chemin_sauvegarde,
    contenu_ecrit,
    corriger_pieges,
    date_sauvegarde,
    empreinte,
    fusionner,
    horodatage,
    ligne_erreur,
    motif_prudence,
    nom_validateur,
    normaliser,
    resume_diff,
    resume_ecriture,
    resume_pieges,
    resume_verification,
    sauvegardes_recentes_d_abord,
    valider_chemin,
)
from ui.helpers import adapter_dialogue_ecran, confirm_action, preparer_sudo, show_error


# Police à chasse fixe posée dans la feuille de style : le thème impose sa
# police à tous les widgets, un simple `setFont` serait écrasé (même constat
# que `ui/explications.py`) et l'indentation d'un YAML deviendrait illisible.
_POLICE_CODE = (
    "font-family:'Consolas', 'Cascadia Mono', 'DejaVu Sans Mono', 'Courier New', "
    f"monospace; font-size:{FONT_PT_SM}px;"
)


def _unites_utf16(texte: str) -> int:
    """Longueur de `texte` comptée comme Qt la compte (unités UTF-16)."""
    return len(texte.encode("utf-16-le")) // 2


def _couleur(nom: str, alpha: int = 255) -> QColor:
    couleur = QColor(COLORS[nom])
    couleur.setAlpha(alpha)
    return couleur


class _MargeNumeros(QWidget):
    """Colonne des numéros de ligne, peinte par la zone d'édition."""

    def __init__(self, zone: "_ZoneEdition"):
        super().__init__(zone)
        self._zone = zone

    def sizeHint(self) -> QSize:  # noqa: N802 - API Qt
        return QSize(self._zone.largeur_marge(), 0)

    def paintEvent(self, event) -> None:  # noqa: N802 - API Qt
        self._zone.peindre_marge(event)


class _ZoneEdition(QPlainTextEdit):
    """Zone de texte avec indentation de type éditeur de code.

    Numéros de ligne dans une marge, ligne courante surlignée, et des
    « surlignages nommés » (ligne visée, ligne en erreur, caractères pièges,
    résultat de recherche) posés en `extraSelections` : chacun se remplace sans
    effacer les autres.
    """

    LARGEUR_INDENTATION = 4

    def __init__(self, parent=None):
        super().__init__(parent)
        self._surlignages: dict[str, list] = {}
        self._marge = _MargeNumeros(self)
        self.blockCountChanged.connect(self._maj_largeur_marge)
        self.updateRequest.connect(self._maj_marge)
        self.cursorPositionChanged.connect(self._poser_surlignages)
        self._maj_largeur_marge()
        self._poser_surlignages()

    # -------------------------------------------------- texte exact
    def texte(self) -> str:
        """Le texte EXACT de la zone.

        `toPlainText()` remplace en silence les espaces insécables par des
        espaces ordinaires : un fichier qui en contient paraissait modifié dès
        l'ouverture, et l'enregistrement les changeait sans le dire. Le texte
        brut garde chaque caractère ; seuls les séparateurs de paragraphe de Qt
        redeviennent des sauts de ligne.
        """
        return (
            self.document().toRawText()
            .replace("\u2029", "\n")
            .replace("\u2028", "\n")
        )

    def remplacer_tout(self, texte: str) -> None:
        """Remplace le contenu en restant annulable (Ctrl+Z), contrairement
        à `setPlainText` qui vide l'historique d'annulation."""
        curseur = QTextCursor(self.document())
        curseur.beginEditBlock()
        curseur.select(QTextCursor.Document)
        curseur.insertText(texte)
        curseur.endEditBlock()

    # -------------------------------------------------- numéros de ligne
    def largeur_marge(self) -> int:
        chiffres = max(2, len(str(max(1, self.blockCount()))))
        return self.fontMetrics().horizontalAdvance("9") * chiffres + 2 * PAD_XS + GAP_SM

    def _maj_largeur_marge(self, *_args) -> None:
        self.setViewportMargins(self.largeur_marge(), 0, 0, 0)

    def _maj_marge(self, rect, dy) -> None:
        if dy:
            self._marge.scroll(0, dy)
        else:
            self._marge.update(0, rect.y(), self._marge.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self._maj_largeur_marge()

    def resizeEvent(self, event) -> None:  # noqa: N802 - API Qt
        super().resizeEvent(event)
        cadre = self.contentsRect()
        self._marge.setGeometry(
            QRect(cadre.left(), cadre.top(), self.largeur_marge(), cadre.height())
        )

    def peindre_marge(self, event) -> None:
        peintre = QPainter(self._marge)
        peintre.fillRect(event.rect(), _couleur("bg_alt"))
        peintre.setFont(self.font())
        courant = self.textCursor().blockNumber()
        bloc = self.firstVisibleBlock()
        haut = round(
            self.blockBoundingGeometry(bloc).translated(self.contentOffset()).top()
        )
        bas = haut + round(self.blockBoundingRect(bloc).height())
        hauteur = self.fontMetrics().height()
        while bloc.isValid() and haut <= event.rect().bottom():
            if bloc.isVisible() and bas >= event.rect().top():
                peintre.setPen(_couleur(
                    "text_primary" if bloc.blockNumber() == courant else "text_secondary"
                ))
                peintre.drawText(
                    0, haut, self._marge.width() - PAD_XS - GAP_SM // 2, hauteur,
                    Qt.AlignRight, str(bloc.blockNumber() + 1),
                )
            bloc = bloc.next()
            haut = bas
            bas = haut + round(self.blockBoundingRect(bloc).height())
        peintre.end()

    # -------------------------------------------------- surlignages
    def surligner(self, cle: str, selections: list) -> None:
        """Remplace le surlignage nommé `cle` (liste vide = l'effacer)."""
        if selections:
            self._surlignages[cle] = selections
        else:
            self._surlignages.pop(cle, None)
        self._poser_surlignages()

    def selection_ligne(self, numero: int, couleur: QColor):
        """Surlignage pleine largeur de la ligne `numero` (à partir de 0)."""
        bloc = self.document().findBlockByNumber(numero)
        if not bloc.isValid():
            return None
        selection = QTextEdit.ExtraSelection()
        selection.format.setBackground(couleur)
        selection.format.setProperty(QTextFormat.FullWidthSelection, True)
        selection.cursor = QTextCursor(bloc)
        return selection

    def selection_caracteres(self, numero: int, colonne: int, longueur: int,
                             fmt: QTextCharFormat):
        """Surlignage de `longueur` caractères Python à partir de `colonne`."""
        bloc = self.document().findBlockByNumber(numero)
        if not bloc.isValid():
            return None
        texte = bloc.text()
        debut = bloc.position() + _unites_utf16(texte[:colonne])
        fin = bloc.position() + _unites_utf16(texte[:colonne + longueur])
        curseur = QTextCursor(self.document())
        curseur.setPosition(debut)
        curseur.setPosition(max(fin, debut + 1), QTextCursor.KeepAnchor)
        selection = QTextEdit.ExtraSelection()
        selection.format = fmt
        selection.cursor = curseur
        return selection

    def _poser_surlignages(self) -> None:
        selections = []
        if not self.isReadOnly() and self.isEnabled():
            ligne = self.selection_ligne(
                self.textCursor().blockNumber(), _couleur("primary_soft", 90)
            )
            if ligne is not None:
                selections.append(ligne)
        # Ordre de pose = ordre de priorité à l'affichage : le dernier gagne.
        for cle in ("cible", "erreur", "pieges", "recherche"):
            selections.extend(self._surlignages.get(cle, ()))
        self.setExtraSelections(selections)

    def aller_a_ligne(self, numero: int, cle: str = "", couleur: QColor | None = None,
                      colonne: int = 0) -> bool:
        """Place le curseur sur la ligne `numero` (à partir de 0) et la centre."""
        bloc = self.document().findBlockByNumber(numero)
        if not bloc.isValid():
            return False
        curseur = QTextCursor(bloc)
        curseur.setPosition(bloc.position() + _unites_utf16(bloc.text()[:colonne]))
        self.setTextCursor(curseur)
        self.centerCursor()
        if cle:
            selection = self.selection_ligne(numero, couleur or _couleur("primary_soft"))
            self.surligner(cle, [selection] if selection is not None else [])
        return True

    @staticmethod
    def _desindenter_ligne(texte: str) -> str:
        if texte.startswith("\t"):
            return texte[1:]

        espaces = len(texte) - len(texte.lstrip(" "))
        if not espaces:
            return texte
        retrait = min(espaces, _ZoneEdition.LARGEUR_INDENTATION)
        return texte[retrait:]

    def _modifier_lignes_selectionnees(self, desindenter: bool) -> None:
        curseur = self.textCursor()
        debut = min(curseur.anchor(), curseur.position())
        fin = max(curseur.anchor(), curseur.position())

        premier = self.document().findBlock(debut)
        dernier = self.document().findBlock(fin)
        # Une sélection qui finit exactement au début de la ligne suivante ne
        # doit pas modifier cette ligne supplémentaire.
        if fin > debut and dernier.position() == fin:
            dernier = dernier.previous()

        lignes = []
        bloc = premier
        while bloc.isValid():
            lignes.append(bloc.text())
            if bloc == dernier:
                break
            bloc = bloc.next()

        if desindenter:
            nouvelles = [self._desindenter_ligne(ligne) for ligne in lignes]
        else:
            prefixe = " " * self.LARGEUR_INDENTATION
            nouvelles = [prefixe + ligne for ligne in lignes]

        remplacement = "\n".join(nouvelles)
        position_premiere_ligne = premier.position()
        position_fin_derniere_ligne = dernier.position() + len(dernier.text())
        edition = QTextCursor(self.document())
        edition.beginEditBlock()
        edition.setPosition(position_premiere_ligne)
        edition.setPosition(position_fin_derniere_ligne, QTextCursor.KeepAnchor)
        edition.insertText(remplacement)
        edition.endEditBlock()

        # Conserver les lignes touchées sélectionnées rend les Tab successifs
        # naturels, comme dans un éditeur de code.
        selection = self.textCursor()
        selection.setPosition(position_premiere_ligne)
        selection.setPosition(
            position_premiere_ligne + len(remplacement), QTextCursor.KeepAnchor
        )
        self.setTextCursor(selection)

    def _desindenter_ligne_courante(self) -> None:
        curseur = self.textCursor()
        bloc = curseur.block()
        texte = bloc.text()
        nouveau = self._desindenter_ligne(texte)
        retrait = len(texte) - len(nouveau)
        if not retrait:
            return

        position = curseur.position()
        edition = QTextCursor(self.document())
        edition.beginEditBlock()
        edition.setPosition(bloc.position())
        edition.setPosition(bloc.position() + retrait, QTextCursor.KeepAnchor)
        edition.removeSelectedText()
        edition.endEditBlock()
        curseur.setPosition(max(bloc.position(), position - retrait))
        self.setTextCursor(curseur)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - API Qt
        modificateurs = event.modifiers()
        retour_tab = event.key() == Qt.Key_Backtab or (
            event.key() == Qt.Key_Tab
            and bool(modificateurs & Qt.ShiftModifier)
        )
        tab = event.key() == Qt.Key_Tab and not retour_tab
        raccourci_systeme = bool(
            modificateurs
            & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)
        )

        if (tab or retour_tab) and not raccourci_systeme:
            curseur = self.textCursor()
            if curseur.hasSelection():
                self._modifier_lignes_selectionnees(retour_tab)
            elif retour_tab:
                self._desindenter_ligne_courante()
            else:
                largeur = self.LARGEUR_INDENTATION
                nombre = largeur - (curseur.positionInBlock() % largeur)
                curseur.insertText(" " * nombre)
                self.setTextCursor(curseur)
            event.accept()
            return

        super().keyPressEvent(event)


class _BarreRecherche(QFrame):
    """Rechercher / remplacer dans la zone (Ctrl+F, F3, Échap pour fermer)."""

    def __init__(self, zone: _ZoneEdition, parent=None):
        super().__init__(parent)
        self._zone = zone
        self.setObjectName("barreRecherche")
        self.setStyleSheet(
            f"QFrame#barreRecherche {{ border:1px solid {COLORS['border']}; "
            f"border-radius:{RADIUS_SM}px; background:{COLORS['bg_alt']}; }}"
        )
        ligne = QHBoxLayout(self)
        ligne.setContentsMargins(PAD_XS, PAD_XS, PAD_XS, PAD_XS)
        ligne.setSpacing(GAP_SM)

        self.champ = QLineEdit(self)
        self.champ.setPlaceholderText("Rechercher")
        self.champ.setClearButtonEnabled(True)
        self.champ.returnPressed.connect(lambda: self.chercher())
        self.champ.textChanged.connect(self._effacer_bilan)
        ligne.addWidget(self.champ, 2)

        precedent = QPushButton("Précédent", self)
        apply_button_style_to_widget(precedent, "subtle")
        precedent.setToolTip("Occurrence précédente (Maj+F3)")
        precedent.clicked.connect(lambda: self.chercher(arriere=True))
        ligne.addWidget(precedent)
        suivant = QPushButton("Suivant", self)
        apply_button_style_to_widget(suivant, "subtle")
        suivant.setToolTip("Occurrence suivante (Entrée ou F3)")
        suivant.clicked.connect(lambda: self.chercher())
        ligne.addWidget(suivant)

        self.remplacement = QLineEdit(self)
        self.remplacement.setPlaceholderText("Remplacer par")
        self.remplacement.returnPressed.connect(self.remplacer)
        ligne.addWidget(self.remplacement, 2)
        self._btn_remplacer = QPushButton("Remplacer", self)
        apply_button_style_to_widget(self._btn_remplacer, "subtle")
        self._btn_remplacer.setToolTip(
            "Remplace l'occurrence sélectionnée puis passe à la suivante."
        )
        self._btn_remplacer.clicked.connect(self.remplacer)
        ligne.addWidget(self._btn_remplacer)
        self._btn_tout = QPushButton("Tout remplacer", self)
        apply_button_style_to_widget(self._btn_tout, "subtle")
        self._btn_tout.setToolTip(
            "Remplace toutes les occurrences en une fois (Ctrl+Z annule)."
        )
        self._btn_tout.clicked.connect(self.tout_remplacer)
        ligne.addWidget(self._btn_tout)

        self.casse = QCheckBox("Respecter la casse", self)
        self.casse.setToolTip("Sans cette case, « Image » trouve aussi « image ».")
        ligne.addWidget(self.casse)

        self._bilan = QLabel(self)
        self._bilan.setStyleSheet(
            f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_SM}px;"
        )
        ligne.addWidget(self._bilan)

        fermer = QPushButton("✕", self)
        apply_button_style_to_widget(fermer, "subtle")
        fermer.setToolTip("Fermer la recherche (Échap)")
        fermer.setAccessibleName("Fermer la recherche")
        fermer.clicked.connect(self.fermer)
        ligne.addWidget(fermer)

        echap = QShortcut(QKeySequence(Qt.Key_Escape), self)
        echap.setContext(Qt.WidgetWithChildrenShortcut)
        echap.activated.connect(self.fermer)

    def _drapeaux(self, arriere: bool = False):
        drapeaux = QTextDocument.FindFlag(0)
        if self.casse.isChecked():
            drapeaux |= QTextDocument.FindCaseSensitively
        if arriere:
            drapeaux |= QTextDocument.FindBackward
        return drapeaux

    def _effacer_bilan(self, *_args) -> None:
        self._bilan.setText("")
        self._zone.surligner("recherche", [])

    def ouvrir(self) -> None:
        selection = self._zone.textCursor().selectedText()
        if selection and "\u2029" not in selection:
            self.champ.setText(selection)
        self.setVisible(True)
        self.champ.setFocus()
        self.champ.selectAll()

    def fermer(self) -> None:
        self._zone.surligner("recherche", [])
        self.setVisible(False)
        self._zone.setFocus()

    def chercher(self, arriere: bool = False) -> bool:
        """Occurrence suivante (ou précédente), en repartant du début au bout."""
        texte = self.champ.text()
        if not texte:
            return False
        drapeaux = self._drapeaux(arriere)
        if not self._zone.find(texte, drapeaux):
            curseur = self._zone.textCursor()
            curseur.movePosition(QTextCursor.End if arriere else QTextCursor.Start)
            self._zone.setTextCursor(curseur)
            if not self._zone.find(texte, drapeaux):
                self._bilan.setText("Introuvable")
                self._zone.surligner("recherche", [])
                return False
            self._bilan.setText("Reprise depuis la fin" if arriere else "Reprise depuis le début")
        else:
            self._bilan.setText("")
        self._surligner_toutes(texte)
        return True

    def _surligner_toutes(self, texte: str) -> None:
        fmt = QTextCharFormat()
        fmt.setBackground(_couleur("warning_soft"))
        selections = []
        curseur = QTextCursor(self._zone.document())
        while True:
            curseur = self._zone.document().find(texte, curseur, self._drapeaux())
            if curseur.isNull() or len(selections) >= 500:
                break
            selection = QTextEdit.ExtraSelection()
            selection.format = fmt
            selection.cursor = QTextCursor(curseur)
            selections.append(selection)
        self._zone.surligner("recherche", selections)

    def _selection_correspond(self) -> bool:
        choisi = self._zone.textCursor().selectedText()
        cherche = self.champ.text()
        if self.casse.isChecked():
            return choisi == cherche
        return choisi.casefold() == cherche.casefold()

    def remplacer(self) -> None:
        if self._zone.isReadOnly() or not self.champ.text():
            return
        if self._selection_correspond():
            self._zone.textCursor().insertText(self.remplacement.text())
        self.chercher()

    def tout_remplacer(self) -> int:
        texte = self.champ.text()
        if self._zone.isReadOnly() or not texte:
            return 0
        document = self._zone.document()
        edition = QTextCursor(document)
        edition.beginEditBlock()
        nombre = 0
        curseur = QTextCursor(document)
        while True:
            curseur = document.find(texte, curseur, self._drapeaux())
            if curseur.isNull():
                break
            curseur.insertText(self.remplacement.text())
            nombre += 1
        edition.endEditBlock()
        self._zone.surligner("recherche", [])
        self._bilan.setText(
            f"{nombre} remplacement(s)" if nombre else "Introuvable"
        )
        return nombre


class _DialogueVersions(QDialog):
    """Les copies `.bak` du fichier : les comparer, en reprendre une.

    Lecture seule : « Reprendre cette version » remet son texte dans l'éditeur,
    rien n'est écrit. L'enregistrement passe ensuite par le chemin habituel
    (diff, confirmation, nouvelle copie de sécurité de la version actuelle).
    """

    def __init__(self, parent, ssh, sauvegardes, texte_actuel: str,
                 sudo: bool = False, racine_autorisee: str = ""):
        super().__init__(parent)
        self._ssh = ssh
        self._texte_actuel = texte_actuel
        self._sudo = sudo
        self._racine = racine_autorisee
        self._contenus: dict[str, str] = {}
        self._en_cours = ""
        self.contenu_choisi: str | None = None

        self.setWindowTitle("Versions précédentes")
        self.setModal(True)
        self.setSizeGripEnabled(True)
        adapter_dialogue_ecran(self, 820, 520, largeur_min=420, hauteur_min=300)

        layout = QVBoxLayout(self)
        aide = QLabel(
            "Chaque enregistrement garde une copie de la version remplacée. "
            "Choisissez-en une pour voir ce qui la sépare du texte affiché dans "
            "l'éditeur : « - » ce que vous avez maintenant, « + » ce que cette "
            "version contenait."
        )
        aide.setWordWrap(True)
        aide.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(aide)

        separation = QSplitter(Qt.Horizontal, self)
        self._liste = QListWidget(separation)
        for chemin in sauvegardes_recentes_d_abord(sauvegardes):
            element = QListWidgetItem(date_sauvegarde(chemin) or chemin)
            element.setData(Qt.UserRole, chemin)
            element.setToolTip(chemin)
            self._liste.addItem(element)
        self._liste.currentItemChanged.connect(self._choisir)
        self._diff = QPlainTextEdit(separation)
        self._diff.setReadOnly(True)
        self._diff.setLineWrapMode(QPlainTextEdit.NoWrap)
        self._diff.setFont(QFont("Consolas", 10))
        self._diff.setStyleSheet(f"QPlainTextEdit {{ {_POLICE_CODE} }}")
        separation.addWidget(self._liste)
        separation.addWidget(self._diff)
        separation.setStretchFactor(1, 3)
        layout.addWidget(separation, 1)

        self._etat = QLabel(self)
        self._etat.setWordWrap(True)
        self._etat.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(self._etat)

        bas = QHBoxLayout()
        bas.addStretch(1)
        self._btn_reprendre = QPushButton("Reprendre cette version dans l'éditeur", self)
        apply_button_style_to_widget(self._btn_reprendre, "primary")
        self._btn_reprendre.setToolTip(
            "Remplace le texte de l'éditeur par cette version. Rien n'est écrit "
            "sur le serveur avant « Enregistrer »."
        )
        self._btn_reprendre.setEnabled(False)
        self._btn_reprendre.clicked.connect(self._reprendre)
        bas.addWidget(self._btn_reprendre)
        fermer = QPushButton("Fermer", self)
        apply_button_style_to_widget(fermer, "secondary")
        fermer.clicked.connect(self.reject)
        bas.addWidget(fermer)
        layout.addLayout(bas)

        if self._liste.count():
            self._liste.setCurrentRow(0)
        else:
            self._etat.setText("Aucune copie trouvée à côté de ce fichier.")

    def _choisir(self, element, _precedent=None) -> None:
        self._btn_reprendre.setEnabled(False)
        if element is None:
            return
        chemin = element.data(Qt.UserRole)
        if chemin in self._contenus:
            self._afficher(chemin)
            return
        try:
            cmd = build_lecture_cmd(chemin, sudo=self._sudo,
                                    racine_autorisee=self._racine)
        except ErreurEdition as exc:
            self._etat.setText(str(exc))
            return
        entree = None
        if self._sudo:
            cmd, entree = preparer_sudo(self, cmd, self._ssh)
            if cmd is None:
                return
        self._en_cours = chemin
        self._diff.setPlainText("")
        self._etat.setText(f"Lecture de la version du {date_sauvegarde(chemin)}…")
        self._ssh.run_async(
            cmd, lambda r, c=chemin: self._apres_lecture(r, c),
            input_data=entree, resume=f"lecture de {chemin}",
        )

    def _apres_lecture(self, resultat, chemin: str) -> None:
        if chemin != self._en_cours:
            return  # une autre version a été choisie entre-temps
        lecture = analyser_lecture(resultat.stdout if resultat.exit_code == 0 else "")
        if lecture.etat == "illisible" and not self._sudo:
            # Une copie faite par un enregistrement en root est en 600.
            reponse = QMessageBox.question(
                self, "Droits insuffisants",
                "Cette copie appartient à root (elle a été faite par un "
                "enregistrement avec les droits root). La relire avec les droits "
                "root (sudo) ?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
            )
            if reponse == QMessageBox.Yes:
                self._sudo = True
                element = self._liste.currentItem()
                if element is not None and element.data(Qt.UserRole) == chemin:
                    self._choisir(element)
                return
        if lecture.etat != "ok" or lecture.binaire or lecture.encodage_douteux:
            self._etat.setText("Cette copie n'a pas pu être lue.")
            return
        self._contenus[chemin] = normaliser(lecture.contenu)[0]
        self._afficher(chemin)

    def _afficher(self, chemin: str) -> None:
        contenu = self._contenus[chemin]
        identique = contenu_ecrit(contenu) == contenu_ecrit(self._texte_actuel)
        self._diff.setPlainText(
            "(identique au texte affiché dans l'éditeur)" if identique
            else resume_diff(self._texte_actuel, contenu, limite=400)
        )
        self._etat.setText(f"Version du {date_sauvegarde(chemin)} — {chemin}")
        self._btn_reprendre.setEnabled(not identique)

    def _reprendre(self) -> None:
        element = self._liste.currentItem()
        if element is None:
            return
        chemin = element.data(Qt.UserRole)
        if chemin not in self._contenus:
            return
        self.contenu_choisi = self._contenus[chemin]
        self.accept()


class EditeurFichier(QDialog):
    """Ouvre, modifie et réécrit un fichier texte du serveur."""

    def __init__(
        self,
        parent,
        ssh,
        chemin: str = "",
        contenu_propose: str = "",
        services=None,
        racine_autorisee: str = "",
        aller_a: int | str | None = None,
    ):
        super().__init__(parent)
        self._ssh = ssh
        # Où poser le curseur à la première ouverture : numéro de ligne (à
        # partir de 1) ou texte à trouver (ex. « image: vaultwarden/server »).
        self._aller_a = aller_a
        self._services = services
        self._contenu_propose = contenu_propose or ""
        self._racine_autorisee = (
            posixpath.normpath(racine_autorisee)
            if posixpath.isabs(racine_autorisee or "")
            else ""
        )

        # État de la session d'édition, remis à zéro à chaque ouverture.
        self._chemin = ""          # chemin réellement ouvert (validé)
        self._sha = ""             # empreinte vue à l'ouverture (garde n°1)
        self._existait = False
        self._sudo = False         # cette session passe-t-elle par root ?
        self._reference = ""       # contenu tel qu'il est sur le serveur
        self._dossier_inscriptible = False
        self._proprietaire = True
        self._nb_sauvegardes = 0
        self._sauvegardes: list[str] = []
        self._nb_liens = 1
        self._validateur = ""
        self._validateur_disponible = False
        self._charge = False
        # Au moins un enregistrement réussi pendant cette ouverture : c'est ce
        # que `ouvrir_editeur` renvoie à la page qui a ouvert l'éditeur.
        self.a_enregistre = False
        self._busy = False
        self._operation_id = 0
        self._titre_base = "Éditer un fichier du serveur"

        self.setWindowTitle(self._titre_base)
        self.setModal(True)
        self.setSizeGripEnabled(True)
        adapter_dialogue_ecran(self, 880, 620, largeur_min=400, hauteur_min=320)
        self._build()

        if chemin:
            self._champ_chemin.setText(chemin)
            self._ouvrir()

    # ------------------------------------------------------------ interface
    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        ligne = QHBoxLayout()
        ligne.addWidget(QLabel("Chemin sur le serveur"))
        # « Parcourir le serveur… » (22/12/2026) : choisir le fichier dans un
        # sélecteur en lecture seule ; la saisie à la main reste possible.
        # Règle FICHIER de core/chemins_serveur.py (un fichier du système n'est
        # qu'un avertissement, affiché sous le champ).
        from core import chemins_serveur
        from ui.champ_emplacement import ChampEmplacement

        config = getattr(self._services, "config", None)
        if self._racine_autorisee:
            # Éditeur borné à un dossier : le sélecteur part de là.
            raccourcis = [("Dossier autorisé", self._racine_autorisee)]
        elif config is not None:
            raccourcis = chemins_serveur.raccourcis(config) + [("/etc", "/etc")]
        else:
            raccourcis = [("/opt/stacks", "/opt/stacks"), ("/srv", "/srv"), ("/etc", "/etc")]
        self._champ_chemin = ChampEmplacement(
            "", self, usage=chemins_serveur.FICHIER, mode="fichier", ssh=self._ssh,
            raccourcis=raccourcis, depart=self._racine_autorisee or raccourcis[0][1],
            titre="Choisir le fichier à ouvrir")
        self._champ_chemin.setPlaceholderText("/opt/stacks/wordpress/uploads.ini")
        self._champ_chemin.lineEdit().returnPressed.connect(self._ouvrir)
        self._champ_chemin.textChanged.connect(self._actualiser_commandes)
        ligne.addWidget(self._champ_chemin, 1)
        self._btn_ouvrir = QPushButton("Ouvrir")
        apply_button_style_to_widget(self._btn_ouvrir, "primary")
        # `clicked` livre un booléen : sans le lambda, il arriverait dans
        # `sudo` — un piège classique, et ici il ferait demander root d'emblée.
        self._btn_ouvrir.clicked.connect(lambda: self._ouvrir())
        ligne.addWidget(self._btn_ouvrir)
        layout.addLayout(ligne)

        self._etat = QLabel(
            "Indiquez un chemin absolu, puis « Ouvrir ». Un fichier qui n'existe "
            "pas encore sera créé à l'enregistrement."
        )
        self._etat.setWordWrap(True)
        self._etat.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(self._etat)

        self._prudence = QLabel()
        self._prudence.setWordWrap(True)
        self._prudence.setVisible(False)
        self._prudence.setStyleSheet(
            f"color:{COLORS['warning']}; border:1px solid {COLORS['warning']}; "
            "border-radius:6px; padding:8px; font-weight:500;"
        )
        layout.addWidget(self._prudence)

        # Caractères pièges (espaces insécables, guillemets typographiques…) :
        # signalés sous le chemin, corrigés d'un clic, jamais en douce.
        self._bandeau_pieges = QFrame(self)
        self._bandeau_pieges.setObjectName("bandeauPieges")
        self._bandeau_pieges.setStyleSheet(
            f"QFrame#bandeauPieges {{ border:1px solid {COLORS['warning']}; "
            f"border-radius:{RADIUS_SM}px; background:{COLORS['warning_soft']}; }}"
        )
        ligne_pieges = QHBoxLayout(self._bandeau_pieges)
        ligne_pieges.setContentsMargins(PAD_XS * 2, PAD_XS, PAD_XS, PAD_XS)
        self._texte_pieges = QLabel(self._bandeau_pieges)
        self._texte_pieges.setWordWrap(True)
        self._texte_pieges.setStyleSheet(f"color:{COLORS['text_primary']};")
        ligne_pieges.addWidget(self._texte_pieges, 1)
        self._btn_pieges = QPushButton("Corriger", self._bandeau_pieges)
        apply_button_style_to_widget(self._btn_pieges, "warning")
        self._btn_pieges.setToolTip(
            "Remplace ces caractères par leur équivalent simple (espace, ' ou \", "
            "-) dans l'éditeur. Ctrl+Z annule ; rien n'est écrit avant « Enregistrer »."
        )
        self._btn_pieges.clicked.connect(self._corriger_pieges)
        ligne_pieges.addWidget(self._btn_pieges)
        layout.addWidget(self._bandeau_pieges)
        self._bandeau_pieges.setVisible(False)
        self._pieges = []
        self._minuterie_pieges = QTimer(self)
        self._minuterie_pieges.setSingleShot(True)
        self._minuterie_pieges.setInterval(300)
        self._minuterie_pieges.timeout.connect(self._actualiser_pieges)

        self._zone = _ZoneEdition(self)
        self._zone.setFont(QFont("Consolas", 10))
        self._zone.setLineWrapMode(QPlainTextEdit.NoWrap)
        self._zone.setTabChangesFocus(False)
        self._zone.setEnabled(False)
        self._zone.textChanged.connect(self._actualiser_commandes)
        self._zone.textChanged.connect(self._texte_modifie)
        self._zone.setStyleSheet(
            f"QPlainTextEdit {{ {_POLICE_CODE} background:{COLORS['card_bg']}; "
            f"color:{COLORS['text_primary']}; border:1px solid {COLORS['border']}; "
            f"border-radius:{RADIUS_SM}px; padding:{PAD_V}px; }}"
        )
        layout.addWidget(self._zone, 1)

        self._recherche = _BarreRecherche(self._zone, self)
        layout.addWidget(self._recherche)
        self._recherche.setVisible(False)

        # Raccourcis du dialogue (le bouton Enregistrer porte déjà Ctrl+S).
        for touches, action in (
            (QKeySequence.Find, self._ouvrir_recherche),
            (QKeySequence("Ctrl+H"), self._ouvrir_recherche),
            (QKeySequence("F3"), lambda: self._recherche_suivante(False)),
            (QKeySequence("Shift+F3"), lambda: self._recherche_suivante(True)),
            (QKeySequence("Ctrl+G"), self._demander_ligne),
        ):
            raccourci = QShortcut(touches, self)
            raccourci.activated.connect(action)

        bas = QHBoxLayout()
        self._badge_validateur = QLabel()
        self._badge_validateur.setVisible(False)
        bas.addWidget(self._badge_validateur)

        self._btn_verifier = QPushButton("Vérifier")
        apply_button_style_to_widget(self._btn_verifier, "secondary")
        self._btn_verifier.setToolTip(
            "Fait contrôler le texte affiché par le serveur, sans rien enregistrer."
        )
        self._btn_verifier.setVisible(False)
        self._btn_verifier.clicked.connect(lambda: self._verifier())
        bas.addWidget(self._btn_verifier)

        self._btn_versions = QPushButton("Versions précédentes…")
        apply_button_style_to_widget(self._btn_versions, "secondary")
        self._btn_versions.setToolTip(
            "Compare le texte avec les copies gardées à chaque enregistrement, "
            "et permet d'en reprendre une."
        )
        self._btn_versions.setVisible(False)
        self._btn_versions.clicked.connect(self._ouvrir_versions)
        bas.addWidget(self._btn_versions)

        self._btn_proposer = QPushButton("Insérer le contenu proposé")
        apply_button_style_to_widget(self._btn_proposer, "secondary")
        self._btn_proposer.setToolTip(
            "Remplace ce qui est affiché par le contenu proposé par le parcours."
        )
        self._btn_proposer.setVisible(False)
        self._btn_proposer.clicked.connect(self._inserer_proposition)
        bas.addWidget(self._btn_proposer)
        bas.addStretch(1)

        self._btn_appliquer = QPushButton("Redémarrer la stack")
        apply_button_style_to_widget(self._btn_appliquer, "success")
        self._btn_appliquer.setToolTip(
            "Applique le fichier enregistré : « docker compose up -d » dans son "
            "dossier. Seuls les conteneurs dont la configuration a changé sont "
            "recréés ; une nouvelle image est téléchargée si besoin."
        )
        self._btn_appliquer.setVisible(False)
        self._btn_appliquer.clicked.connect(self._redemarrer_stack)
        bas.addWidget(self._btn_appliquer)

        self._btn_enregistrer = QPushButton("Enregistrer")
        apply_button_style_to_widget(self._btn_enregistrer, "primary")
        self._btn_enregistrer.setEnabled(False)
        self._btn_enregistrer.setShortcut("Ctrl+S")
        self._btn_enregistrer.clicked.connect(lambda: self._enregistrer())
        bas.addWidget(self._btn_enregistrer)

        self._btn_fermer = QPushButton("Fermer")
        apply_button_style_to_widget(self._btn_fermer, "secondary")
        self._btn_fermer.clicked.connect(self.reject)
        bas.addWidget(self._btn_fermer)
        layout.addLayout(bas)

    def _dire(self, texte: str) -> None:
        self._etat.setText(texte)

    def _actualiser_badge_validateur(self) -> None:
        if not self._charge:
            self._badge_validateur.setVisible(False)
            return
        nom = nom_validateur(self._validateur)
        if self._validateur_disponible:
            couleur = COLORS["success_log"]
            texte = "● Validateur disponible"
            if nom:
                texte += f" — {nom}"
            aide = (
                f"{nom} contrôlera le fichier temporaire avant son remplacement."
            )
        else:
            couleur = COLORS["warning"]
            texte = "● Validateur indisponible"
            if nom:
                texte += f" — {nom}"
                aide = (
                    f"Le contrôle {nom} n'est pas installé ou accessible sur le "
                    "serveur. Cela n'empêchera pas l'enregistrement."
                )
            else:
                aide = (
                    "Aucun contrôle automatique n'est prévu pour ce type de "
                    "fichier. Cela n'empêchera pas l'enregistrement."
                )
        self._badge_validateur.setText(texte)
        self._badge_validateur.setToolTip(aide)
        self._badge_validateur.setStyleSheet(
            f"color:{couleur}; border:1px solid {couleur}; "
            f"border-radius:{RADIUS_PILL}px; padding:{PAD_XS // 2}px {GAP_SM}px; "
            "font-weight:600;"
        )
        self._badge_validateur.setVisible(True)

    def _est_modifie(self) -> bool:
        if not self._charge:
            return False
        contenu, _ = normaliser(self._zone.texte())
        return contenu_ecrit(contenu) != contenu_ecrit(self._reference)

    def _chemin_affiche_est_ouvert(self) -> bool:
        if not self._chemin:
            return False
        try:
            return valider_chemin(self._champ_chemin.text()) == self._chemin
        except ErreurEdition:
            return False

    def _actualiser_commandes(self, *_args) -> None:
        modifie = self._est_modifie()
        self.setWindowTitle(self._titre_base + (" • modifié" if modifie else ""))
        self._btn_ouvrir.setEnabled(not self._busy)
        self._btn_fermer.setEnabled(not self._busy)
        self._btn_proposer.setEnabled(not self._busy)
        self._btn_verifier.setVisible(
            self._charge and bool(self._validateur) and self._validateur_disponible
        )
        self._btn_verifier.setEnabled(
            not self._busy and self._chemin_affiche_est_ouvert()
        )
        self._btn_versions.setVisible(self._charge and bool(self._sauvegardes))
        self._btn_versions.setEnabled(not self._busy)
        self._btn_appliquer.setEnabled(
            not self._busy and not modifie and self._chemin_affiche_est_ouvert()
        )
        self._btn_enregistrer.setEnabled(
            not self._busy
            and self._charge
            and modifie
            and self._chemin_affiche_est_ouvert()
        )

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._champ_chemin.setEnabled(not busy)
        self._zone.setReadOnly(busy)
        self._actualiser_commandes()

    def _commencer_operation(self) -> int | None:
        if self._busy:
            return None
        self._operation_id += 1
        self._set_busy(True)
        return self._operation_id

    def _operation_courante(self, operation_id: int) -> bool:
        return self._busy and operation_id == self._operation_id

    def _confirmer_perte_modifications(self, action: str) -> bool:
        if not self._est_modifie():
            return True
        reponse = QMessageBox.question(
            self,
            "Modifications non enregistrées",
            f"Le texte affiché a été modifié. {action} fera perdre ces "
            "changements. Continuer sans enregistrer ?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        return reponse == QMessageBox.Yes

    def _peut_fermer(self) -> bool:
        if self._busy:
            QMessageBox.information(
                self,
                "Opération en cours",
                "Attendez la fin de la lecture ou de l'enregistrement avant de fermer.",
            )
            return False
        return self._confirmer_perte_modifications("Fermer l'éditeur")

    def reject(self) -> None:
        if self._peut_fermer():
            super().reject()

    def closeEvent(self, event) -> None:
        if self._peut_fermer():
            event.accept()
        else:
            event.ignore()

    # -------------------------------------------------------------- lecture
    def _ouvrir(self, sudo: bool = False) -> None:
        """Lit le fichier (une seule commande) et remplit la zone d'édition."""
        if self._busy or not self._connecte():
            return
        try:
            chemin = valider_chemin(self._champ_chemin.text())
            if self._racine_autorisee and not self._est_dans_racine(chemin):
                raise ErreurEdition(
                    "Depuis cet explorateur, le fichier doit rester dans le stockage "
                    f"« {self._racine_autorisee} »."
                )
            cmd = build_lecture_cmd(
                chemin,
                sudo=sudo,
                racine_autorisee=self._racine_autorisee,
            )
        except ErreurEdition as exc:
            show_error(self, "Chemin invalide", str(exc))
            return

        if not self._confirmer_perte_modifications("Ouvrir un fichier"):
            return

        entree = None
        if sudo:
            cmd, entree = preparer_sudo(self, cmd, self._ssh)
            if cmd is None:
                return

        operation_id = self._commencer_operation()
        if operation_id is None:
            return
        self._dire(f"Lecture de {chemin}…")
        self._ssh.run_async(
            cmd,
            lambda r, op=operation_id, c=chemin, s=sudo: self._apres_lecture(
                r, op, c, s
            ),
            input_data=entree,
        )

    def _apres_lecture(
        self, resultat, operation_id: int, chemin: str, sudo: bool
    ) -> None:
        if not self._operation_courante(operation_id):
            return
        self._set_busy(False)
        if resultat.exit_code != 0:
            self._dire("Lecture impossible.")
            show_error(
                self, "Lecture impossible",
                resultat.stderr or "Le serveur n'a rien répondu.",
            )
            return

        lecture = analyser_lecture(resultat.stdout)
        if lecture.etat == "dossier":
            self._dire("Ce chemin est un dossier.")
            show_error(
                self, "Ce n'est pas un fichier",
                f"{chemin} est un dossier. Indiquez le fichier lui-même, "
                "par exemple en ajoutant « /compose.yaml » au bout.",
            )
            return
        if lecture.etat == "trop_gros":
            self._dire("Fichier trop gros.")
            show_error(
                self, "Fichier trop gros",
                f"{chemin} pèse {lecture.taille // 1024} Kio. Cet éditeur est "
                "fait pour la configuration, pas pour les données : au-delà de "
                "256 Kio, il vaut mieux passer par une vraie session SSH.",
            )
            return
        if lecture.etat == "illisible":
            self._dire("Lecture refusée par le serveur.")
            self._proposer_root(
                f"{chemin} ne vous est pas lisible : il appartient sans doute "
                "à root."
            )
            return
        if lecture.etat == "lien":
            self._dire("Ce chemin est un lien symbolique.")
            cible = lecture.cible_lien or "une cible introuvable"
            show_error(
                self, "Lien symbolique non modifié",
                f"{chemin} pointe vers {cible}. Le remplacer ici casserait "
                "le lien : ouvrez directement sa cible pour la modifier sans "
                "changer la structure du serveur.",
            )
            return
        if lecture.etat == "hors_racine":
            self._dire("Chemin hors du stockage autorisé.")
            show_error(
                self,
                "Sortie du stockage refusée",
                f"Le chemin réel est « {lecture.chemin_reel or chemin} ». Un lien "
                "symbolique dans l'arborescence le fait sortir du stockage autorisé.",
            )
            return
        if lecture.etat == "racine_inaccessible":
            self._dire("Stockage autorisé inaccessible.")
            if not sudo:
                self._proposer_root(
                    "Le chemin réel du stockage n'est pas accessible avec les "
                    "droits actuels."
                )
                return
            show_error(
                self,
                "Stockage inaccessible",
                "Le serveur n'a pas pu résoudre le chemin réel du stockage. "
                "Vérifiez qu'il existe et que ses dossiers sont accessibles.",
            )
            return
        if lecture.etat == "erreur":
            self._dire("Réponse inattendue du serveur.")
            show_error(
                self, "Réponse inattendue",
                "Le serveur n'a pas répondu comme prévu à la lecture. "
                f"Voici ce qu'il a dit :\n\n{resultat.stdout[:2000]}",
            )
            return
        if lecture.etat == "absent":
            if not lecture.inscriptible and not sudo:
                self._proposer_root(
                    f"{chemin} n'existe pas — ou son dossier ne vous est pas "
                    "accessible."
                )
                return
            self._adopter_chemin(chemin, sudo)
            self._ouvrir_absent(lecture)
            return
        if lecture.binaire or lecture.encodage_douteux:
            quoi = ("des octets qui n'ont rien de textuel" if lecture.binaire
                    else "un encodage qui n'est pas de l'UTF-8")
            self._dire("Fichier non éditable ici.")
            show_error(
                self, "Ce fichier n'est pas un fichier texte",
                f"{chemin} contient {quoi}. L'ouvrir puis l'enregistrer "
                "l'abîmerait : cet éditeur ne s'y risque pas.",
            )
            return
        self._adopter_chemin(chemin, sudo)
        self._ouvrir_existant(lecture)

    def _adopter_chemin(self, chemin: str, sudo: bool) -> None:
        self._chemin = chemin
        self._sudo = sudo
        if self._champ_chemin.text() != chemin:
            self._champ_chemin.setText(chemin)

    def _ouvrir_absent(self, lecture: LectureFichier) -> None:
        """Le fichier n'existe pas : on prépare sa création."""
        self._existait = False
        self._sha = ""
        self._reference = ""
        self._dossier_inscriptible = lecture.inscriptible
        self._proprietaire = True
        self._nb_sauvegardes = 0
        self._sauvegardes = []
        self._nb_liens = 1
        self._validateur = lecture.validateur
        self._validateur_disponible = lecture.validateur_disponible
        self._installer_contenu(self._contenu_propose)
        if self._contenu_propose:
            self._dire(
                "Ce fichier n'existe pas encore : le contenu proposé est "
                "pré-rempli ci-dessous. Relisez-le, ajustez-le, puis enregistrez."
            )
        else:
            self._dire(
                "Ce fichier n'existe pas encore. Il sera créé à l'enregistrement, "
                "avec les droits du dossier qui l'accueille."
            )

    def _adopter_lecture(self, lecture: LectureFichier, contenu: str) -> None:
        """Retient l'état du fichier tel que le serveur vient de le décrire
        (sans toucher au texte affiché)."""
        self._existait = True
        self._sha = lecture.sha
        self._reference = contenu
        self._dossier_inscriptible = lecture.dossier_inscriptible
        self._proprietaire = lecture.proprietaire
        self._nb_sauvegardes = lecture.nb_sauvegardes
        self._sauvegardes = list(lecture.sauvegardes)
        self._nb_liens = lecture.nb_liens
        self._validateur = lecture.validateur
        self._validateur_disponible = lecture.validateur_disponible

    def _ouvrir_existant(self, lecture: LectureFichier) -> None:
        contenu, avait_crlf = normaliser(lecture.contenu)
        self._adopter_lecture(lecture, contenu)
        self._installer_contenu(contenu)
        self._aller_a_cible()
        # Le contenu proposé ne s'impose jamais à un fichier qui existe : on
        # offre le geste, on ne le fait pas.
        self._btn_proposer.setVisible(bool(self._contenu_propose))

        details = [f"{lecture.taille} octets"]
        if self._sudo:
            details.append("ouvert avec les droits root")
        elif (
            not lecture.inscriptible
            or not lecture.dossier_inscriptible
            or not lecture.proprietaire
        ):
            details.append(
                "les droits actuels ne permettent pas son remplacement atomique "
                "(l'enregistrement proposera les droits root)"
            )
        if lecture.nb_sauvegardes:
            details.append(
                f"{lecture.nb_sauvegardes} sauvegarde(s) .bak à proximité"
            )
        if lecture.nb_liens > 1:
            details.append(f"{lecture.nb_liens} liens physiques vers le même fichier")
        if avait_crlf:
            details.append("fins de ligne Windows ramenées au format Linux")
        self._dire(f"{self._chemin} — " + ", ".join(details) + ".")

    def _installer_contenu(self, contenu: str) -> None:
        self._charge = True
        self._btn_appliquer.setVisible(False)
        self._zone.setPlainText(contenu)
        self._zone.setEnabled(True)
        self._actualiser_pieges()
        self._actualiser_prudence()
        self._actualiser_badge_validateur()
        self._actualiser_commandes()

    def _actualiser_prudence(self) -> None:
        avertissements = []
        motif = motif_prudence(self._chemin)
        if motif:
            avertissements.append(motif)
        if self._nb_liens > 1:
            avertissements.append(
                f"Ce fichier possède {self._nb_liens} liens physiques. "
                "L'écriture atomique remplacera ce chemin uniquement ; les autres "
                "liens continueront à pointer vers l'ancienne version."
            )
        self._prudence.setText(
            "⚠ " + "\n\n".join(avertissements) if avertissements else ""
        )
        self._prudence.setVisible(bool(avertissements))

    def _inserer_proposition(self) -> None:
        if not confirm_action(
            self, "Remplacer le contenu affiché",
            "Le contenu actuel du fichier sera remplacé dans l'éditeur par celui "
            "que propose le parcours. Rien n'est encore écrit sur le serveur : "
            "vous pourrez relire avant d'enregistrer.",
            self._contenu_propose,
        ):
            return
        self._zone.remplacer_tout(self._contenu_propose)

    def _proposer_root(self, motif: str) -> None:
        """Propose de recommencer la lecture avec les droits root."""
        reponse = QMessageBox.question(
            self, "Droits insuffisants",
            f"{motif}\n\nVoulez-vous réessayer avec les droits root (sudo) ?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
        )
        if reponse == QMessageBox.Yes:
            self._ouvrir(sudo=True)

    # ------------------------------------------------------------- écriture
    def _enregistrer(
        self,
        *,
        ignorer_validation: bool = False,
        confirmer: bool = True,
        contenu_impose: str | None = None,
    ) -> None:
        if self._busy or not self._chemin or not self._connecte():
            return
        if not self._chemin_affiche_est_ouvert():
            show_error(
                self,
                "Ouvrez d'abord ce chemin",
                "Le chemin affiché n'est pas celui du texte chargé. Cliquez sur "
                "« Ouvrir » avant de l'enregistrer, ou remettez le chemin précédent.",
            )
            return
        contenu, avait_crlf = normaliser(
            self._zone.texte() if contenu_impose is None else contenu_impose
        )
        if contenu_ecrit(contenu) == contenu_ecrit(self._reference):
            QMessageBox.information(
                self, "Rien à enregistrer",
                "Le fichier est identique à ce que le serveur contient déjà.",
            )
            return

        if not self._sudo and (
            not self._dossier_inscriptible or not self._proprietaire
        ):
            raison = (
                "Le fichier appartient à un autre compte ; une écriture normale "
                "changerait silencieusement son propriétaire."
                if not self._proprietaire else
                "Le dossier n'autorise pas la création de la sauvegarde ni le "
                "remplacement atomique du fichier."
            )
            reponse = QMessageBox.question(
                self, "Droits insuffisants",
                f"{raison} Enregistrer avec les droits root (sudo) ?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
            )
            if reponse != QMessageBox.Yes:
                return
            self._sudo = True
            self._enregistrer(
                ignorer_validation=ignorer_validation,
                confirmer=confirmer,
                contenu_impose=contenu,
            )
            return

        ts = horodatage()
        try:
            cmd = build_ecriture_cmd(
                self._chemin, contenu, ts, sha_attendu=self._sha,
                existait=self._existait,
                sudo=self._sudo,
                racine_autorisee=self._racine_autorisee,
                validateur=self._validateur,
                ignorer_validation=ignorer_validation,
            )
        except ErreurEdition as exc:
            show_error(self, "Enregistrement refusé", str(exc))
            return

        description = [
            f"Écrire {self._chemin} sur le serveur."
            if self._existait else f"Créer {self._chemin} sur le serveur.",
        ]
        if self._existait:
            description.append(
                f"Une copie de l'ancien fichier est gardée sous "
                f"{chemin_sauvegarde(self._chemin, ts)}. L'éditeur conserve "
                f"les {MAX_SAUVEGARDES} versions les plus récentes."
            )
            if self._nb_sauvegardes >= MAX_SAUVEGARDES:
                description.append(
                    f"Il y a déjà {self._nb_sauvegardes} sauvegardes : les plus "
                    "anciennes seront retirées après l'enregistrement."
                )
        if avait_crlf:
            description.append(
                "Les fins de ligne Windows sont ramenées au format Linux."
            )
        motif = motif_prudence(self._chemin)
        avertissement_liens = self._nb_liens > 1
        if motif:
            description.append("⚠ " + motif)
        if avertissement_liens:
            description.append(
                f"⚠ Ce chemin partage actuellement son contenu avec "
                f"{self._nb_liens - 1} autre(s) lien(s) physique(s). Ceux-ci "
                "garderont l'ancienne version."
            )
        description.append("Voici ce qui change :")

        if confirmer and not confirm_action(
            self, "Enregistrer le fichier", "\n\n".join(description),
            resume_diff(self._reference, contenu),
            danger=bool(motif) or avertissement_liens,
        ):
            return

        entree = None
        if self._sudo:
            cmd, entree = preparer_sudo(self, cmd, self._ssh)
            if cmd is None:
                return

        operation_id = self._commencer_operation()
        if operation_id is None:
            return
        self._dire("Enregistrement…")
        self._ssh.run_async(
            cmd,
            lambda r, op=operation_id, c=self._chemin: self._apres_ecriture(
                r, contenu, op, c
            ),
            input_data=entree,
            # La commande CONTIENT le fichier (heredoc imposé par `sudo -S`) :
            # sans ce résumé, un `.env` afficherait ses mots de passe au journal.
            resume=resume_ecriture(self._chemin, contenu),
        )

    def _apres_ecriture(
        self, resultat, contenu: str, operation_id: int, chemin: str
    ) -> None:
        if not self._operation_courante(operation_id):
            return
        self._set_busy(False)
        if chemin != self._chemin:
            self._dire("Réponse d'enregistrement obsolète ignorée.")
            return
        if resultat.exit_code == 0:
            existait_avant = self._existait
            self._reference = contenu
            self._sha = empreinte(contenu)
            self._existait = True
            self._dossier_inscriptible = True
            self._proprietaire = True
            self._nb_liens = 1
            bilan = analyser_ecriture(resultat.stdout)
            if bilan.validateur == self._validateur:
                if bilan.validation == "ok":
                    self._validateur_disponible = True
                elif bilan.validation == "indisponible":
                    self._validateur_disponible = False
            sauvegarde_creee = bool(bilan.sauvegarde) or existait_avant
            self._nb_sauvegardes = max(
                0,
                self._nb_sauvegardes
                + int(sauvegarde_creee)
                - bilan.sauvegardes_supprimees,
            )
            # Même rotation que le script : les plus anciennes partent d'abord.
            if bilan.sauvegarde:
                self._sauvegardes.append(bilan.sauvegarde)
            if bilan.sauvegardes_supprimees:
                self._sauvegardes = sauvegardes_recentes_d_abord(self._sauvegardes)[
                    : max(0, len(self._sauvegardes) - bilan.sauvegardes_supprimees)
                ]
            self.a_enregistre = True
            self._zone.surligner("erreur", [])
            self._btn_proposer.setVisible(bool(self._contenu_propose))
            detail = (
                f" Sauvegarde : {bilan.sauvegarde}." if bilan.sauvegarde else ""
            )
            if self._est_fichier_de_stack():
                self._btn_appliquer.setVisible(True)
                detail += (
                    " Les conteneurs tournent encore avec l'ancienne "
                    "configuration : « Redémarrer la stack » l'applique."
                )
            self._dire(f"{self._chemin} enregistré.{detail}")
            self._actualiser_prudence()
            self._actualiser_badge_validateur()
            self._actualiser_commandes()
            self._tracer(sauvegarde_creee)
            if bilan.sauvegardes_non_supprimees:
                QMessageBox.warning(
                    self, "Fichier enregistré, nettoyage incomplet",
                    "Le fichier et sa nouvelle sauvegarde sont bien enregistrés, "
                    f"mais {bilan.sauvegardes_non_supprimees} ancienne(s) copie(s) "
                    "n'ont pas pu être retirées. Vérifiez les droits du dossier.",
                )
            return

        erreur = resultat.stderr or ""
        self._dire("Enregistrement échoué.")
        echec_validation = analyser_ecriture(erreur)
        if echec_validation.validation == "echec":
            nom = nom_validateur(echec_validation.validateur) or "Le validateur"
            details = "\n".join(
                ligne
                for ligne in erreur.splitlines()
                if not ligne.startswith("VALIDATION|")
            ).strip()
            message = (
                f"{nom} refuse cette configuration. Le fichier actuel n'a pas "
                "été remplacé.\n\n"
            )
            ligne = self._marquer_ligne_erreur(echec_validation.validateur, details)
            if ligne:
                message += f"L'erreur porte sur la ligne {ligne}, surlignée dans l'éditeur.\n\n"
            if details:
                message += f"Détail du contrôle :\n{details[:2000]}\n\n"
            message += "Enregistrer quand même, sans refaire la validation ?"
            reponse = QMessageBox.question(
                self,
                "Configuration invalide",
                message,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reponse == QMessageBox.Yes:
                self._enregistrer(
                    ignorer_validation=True,
                    confirmer=False,
                    contenu_impose=contenu,
                )
            else:
                self._dire("Configuration à corriger — rien n'a été écrit.")
            return
        if "CHANGE|" in erreur:
            # Rien n'a été écrit. Au lieu de « rouvrez-le » (qui jetait le texte
            # modifié), on relit la version du serveur et on y reporte les
            # changements de l'utilisateur.
            self._resoudre_changement(contenu)
            return
        if "ERREUR|dossier absent" in erreur:
            show_error(
                self, "Dossier introuvable",
                f"Le dossier qui doit contenir {self._chemin} n'existe pas. "
                "L'éditeur ne crée pas d'arborescence : créez le dossier "
                "d'abord (la Console sait le faire).",
            )
            return
        if "HORS_RACINE|" in erreur or "racine autorisee inaccessible" in erreur:
            show_error(
                self,
                "Sortie du stockage refusée",
                "Le chemin réel a quitté le stockage autorisé pendant "
                "l'édition. Rien n'a été remplacé.",
            )
            return
        if not self._sudo and (
            "ERREUR|sauvegarde impossible" in erreur
            or "ERREUR|metadonnees impossibles" in erreur
            or "ERREUR|temporaire impossible" in erreur
        ):
            reponse = QMessageBox.question(
                self, "Droits insuffisants",
                "La sauvegarde ou les attributs Unix n'ont pas pu être préservés "
                "avec les droits actuels. "
                "Réessayer l'enregistrement avec les droits root (sudo) ?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
            )
            if reponse == QMessageBox.Yes:
                self._sudo = True
                self._enregistrer()
            return
        if not self._sudo and "ermission" in erreur:
            reponse = QMessageBox.question(
                self, "Droits insuffisants",
                "Le serveur a refusé l'écriture faute de droits. Réessayer avec "
                "les droits root (sudo) ?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
            )
            if reponse == QMessageBox.Yes:
                self._sudo = True
                self._enregistrer()
            return
        show_error(self, "Enregistrement échoué", erreur or "Le serveur n'a rien dit.")

    def _tracer(self, sauvegarde_creee: bool) -> None:
        """Historique (brique 24) : le fait, jamais le contenu."""
        evenement = getattr(self._services, "evenement", None)
        if evenement is None:
            return
        detail = (
            "Une copie de l'ancienne version a été gardée à côté du "
            f"fichier (rotation à {MAX_SAUVEGARDES} versions)."
            if sauvegarde_creee else
            "Le fichier, qui n'existait pas, a été créé."
        )
        evenement(
            "Fichier", f"Fichier modifié : {self._chemin}", "reussite", detail,
        )

    # ------------------------------------------------- aides à l'édition
    def _texte_modifie(self) -> None:
        # La ligne visée / en erreur ne vaut que pour le texte d'alors.
        self._zone.surligner("cible", [])
        self._zone.surligner("erreur", [])
        self._minuterie_pieges.start()

    def _actualiser_pieges(self) -> None:
        if not self._charge:
            self._pieges = []
            self._zone.surligner("pieges", [])
            self._bandeau_pieges.setVisible(False)
            return
        self._pieges = caracteres_pieges(self._zone.texte(), self._chemin)
        fmt = QTextCharFormat()
        fmt.setBackground(_couleur("warning_soft"))
        fmt.setUnderlineStyle(QTextCharFormat.WaveUnderline)
        fmt.setUnderlineColor(_couleur("warning"))
        selections = [
            sel for sel in (
                self._zone.selection_caracteres(p.ligne, p.colonne, p.longueur, fmt)
                for p in self._pieges[:500]
            ) if sel is not None
        ]
        self._zone.surligner("pieges", selections)
        if self._pieges:
            self._texte_pieges.setText(
                "⚠ Caractères pièges, souvent collés depuis une page web : "
                f"{resume_pieges(self._pieges)}. Ils sont invisibles ou "
                "ressemblent à s'y méprendre au bon caractère, mais un programme "
                "ne les comprend pas."
            )
        self._bandeau_pieges.setVisible(bool(self._pieges))

    def _corriger_pieges(self) -> None:
        if self._zone.isReadOnly() or not self._pieges:
            return
        ligne = self._zone.textCursor().blockNumber()
        self._zone.remplacer_tout(corriger_pieges(self._zone.texte(), self._chemin))
        self._zone.aller_a_ligne(ligne)
        self._actualiser_pieges()
        self._dire(
            "Caractères pièges remplacés dans l'éditeur. Relisez, puis enregistrez "
            "(Ctrl+Z annule)."
        )

    def _aller_a_cible(self) -> None:
        """Pose le curseur sur `aller_a`, une seule fois (première ouverture)."""
        cible, self._aller_a = self._aller_a, None
        if cible is None or cible == "":
            return
        lignes = self._zone.texte().split("\n")
        if isinstance(cible, int):
            numero, colonne = cible - 1, 0
        else:
            # Recherche normalisée : casse, espaces insécables et espaces en
            # trop ne doivent pas faire rater la ligne.
            def norm(texte: str) -> str:
                return " ".join(
                    texte.replace("\u00a0", " ").replace("\u202f", " ").split()
                ).casefold()

            aiguille = norm(str(cible))
            numero, colonne = -1, 0
            for index, ligne in enumerate(lignes):
                if aiguille and aiguille in norm(ligne):
                    numero = index
                    colonne = len(ligne) - len(ligne.lstrip())
                    break
        if 0 <= numero < len(lignes):
            self._zone.aller_a_ligne(numero, "cible", _couleur("primary_soft"), colonne)
            self._zone.setFocus()

    def _marquer_ligne_erreur(self, validateur: str, sortie: str) -> int | None:
        """Surligne la ligne citée par le validateur ; renvoie son numéro."""
        numero = ligne_erreur(validateur, sortie)
        if numero is None or numero > self._zone.blockCount():
            return None
        self._zone.aller_a_ligne(numero - 1, "erreur", _couleur("danger_soft"))
        return numero

    def _ouvrir_recherche(self) -> None:
        if self._charge:
            self._recherche.ouvrir()

    def _recherche_suivante(self, arriere: bool) -> None:
        if not self._charge:
            return
        if self._recherche.isVisible() and self._recherche.champ.text():
            self._recherche.chercher(arriere=arriere)
        else:
            self._recherche.ouvrir()

    def _demander_ligne(self) -> None:
        if not self._charge:
            return
        total = self._zone.blockCount()
        numero, ok = QInputDialog.getInt(
            self, "Aller à la ligne", f"Numéro de ligne (1 à {total}) :",
            self._zone.textCursor().blockNumber() + 1, 1, total,
        )
        if ok:
            self._zone.aller_a_ligne(numero - 1, "cible", _couleur("primary_soft"))
            self._zone.setFocus()

    def _ouvrir_versions(self) -> None:
        if self._busy or not self._sauvegardes or not self._connecte():
            return
        dialogue = _DialogueVersions(
            self, self._ssh, self._sauvegardes,
            normaliser(self._zone.texte())[0],
            sudo=self._sudo, racine_autorisee=self._racine_autorisee,
        )
        if dialogue.exec() == QDialog.Accepted and dialogue.contenu_choisi is not None:
            self._zone.remplacer_tout(dialogue.contenu_choisi)
            self._dire(
                "Ancienne version reprise dans l'éditeur. Rien n'est encore écrit : "
                "relisez, puis « Enregistrer » (la version actuelle sera gardée en "
                "copie, comme à chaque enregistrement)."
            )

    # ------------------------------------------------------- vérification
    def _verifier(self) -> None:
        """Fait valider le texte affiché, sans rien enregistrer."""
        if self._busy or not self._charge or not self._connecte():
            return
        if not self._chemin_affiche_est_ouvert():
            return
        contenu, _ = normaliser(self._zone.texte())
        try:
            cmd = build_verification_cmd(
                self._chemin, contenu, self._validateur,
                sudo=self._sudo, racine_autorisee=self._racine_autorisee,
            )
        except ErreurEdition as exc:
            show_error(self, "Vérification impossible", str(exc))
            return
        entree = None
        if self._sudo:
            cmd, entree = preparer_sudo(self, cmd, self._ssh)
            if cmd is None:
                return
        operation_id = self._commencer_operation()
        if operation_id is None:
            return
        self._dire("Vérification…")
        self._ssh.run_async(
            cmd,
            lambda r, op=operation_id: self._apres_verification(r, op),
            input_data=entree,
            resume=resume_verification(self._chemin),
        )

    def _apres_verification(self, resultat, operation_id: int) -> None:
        if not self._operation_courante(operation_id):
            return
        self._set_busy(False)
        nom = nom_validateur(self._validateur) or "Le contrôle"
        bilan = analyser_ecriture(resultat.stdout)
        if resultat.exit_code == 0 and bilan.validation == "ok":
            self._dire(f"✓ {nom} accepte ce texte. Rien n'a été enregistré.")
            return
        if resultat.exit_code == 0 and bilan.validation == "indisponible":
            self._validateur_disponible = False
            self._actualiser_badge_validateur()
            self._actualiser_commandes()
            self._dire(f"{nom} n'est plus disponible sur le serveur : rien n'a été vérifié.")
            return
        erreur = resultat.stderr or ""
        echec = analyser_ecriture(erreur)
        if echec.validation == "echec":
            details = "\n".join(
                l for l in erreur.splitlines() if not l.startswith("VALIDATION|")
            ).strip()
            ligne = self._marquer_ligne_erreur(echec.validateur, details)
            self._dire(
                f"{nom} refuse ce texte"
                + (f" (ligne {ligne}, surlignée)" if ligne else "")
                + ". Rien n'a été enregistré."
            )
            show_error(
                self, "Configuration refusée",
                f"{nom} refuse ce texte"
                + (f" : l'erreur porte sur la ligne {ligne}." if ligne else ".")
                + (f"\n\nDétail du contrôle :\n{details[:2000]}" if details else ""),
            )
            return
        self._dire("Vérification impossible.")
        show_error(self, "Vérification impossible", erreur or "Le serveur n'a rien dit.")

    # ------------------------------------------- appliquer : redémarrer la stack
    def _est_fichier_de_stack(self) -> bool:
        """Un compose, ou le `.env` d'un dossier qui a un compose."""
        return self._validateur == "compose" or (
            self._validateur == "env_compose" and self._validateur_disponible
        )

    def _redemarrer_stack(self) -> None:
        """Premier temps : sous quel projet Compose tourne la stack ?

        Lecture seule, sans confirmation. Le second temps (`_confirmer_redemarrage`)
        construit la commande avec le projet et les fichiers réels : un simple
        `cd dossier && up -d` créerait un SECOND projet pour une stack lancée sous
        un autre nom (Portainer, `-p`) et oublierait ses fichiers de surcharge.
        """
        if self._busy or not self._chemin or not self._connecte():
            return
        if self._est_modifie():
            return  # le texte affiché n'est pas celui du serveur
        try:
            lecture = build_projet_stack_cmd(self._chemin)
        except ErreurEdition as exc:
            show_error(self, "Redémarrage impossible", str(exc))
            return
        operation_id = self._commencer_operation()
        if operation_id is None:
            return
        self._dire("Recherche du projet Docker Compose de cette stack…")
        self._ssh.run_async(
            lecture,
            lambda r, op=operation_id: self._confirmer_redemarrage(r, op),
        )

    def _confirmer_redemarrage(self, resultat, operation_id: int) -> None:
        if not self._operation_courante(operation_id):
            return
        self._set_busy(False)
        projet, fichiers = "", ""
        if resultat.exit_code == 0:
            try:
                projet, fichiers = analyser_projet_stack(resultat.stdout)
            except ErreurEdition as exc:
                self._dire("Redémarrage non lancé.")
                show_error(self, "Plusieurs projets dans ce dossier", str(exc))
                return
        try:
            cmd = build_redemarrage_stack_cmd(self._chemin, projet, fichiers)
        except ErreurEdition as exc:
            show_error(self, "Redémarrage impossible", str(exc))
            return
        dossier = posixpath.dirname(self._chemin)
        cible = (
            f"au projet « {projet} » (dossier {dossier})" if projet
            else f"aux conteneurs de {dossier}"
        )
        if not confirm_action(
            self, "Redémarrer la stack",
            f"Appliquer le fichier enregistré {cible}. Docker Compose recrée "
            "seulement les conteneurs dont la configuration a changé (courte "
            "coupure du service), télécharge la nouvelle image si l'étiquette a "
            "changé, puis attend jusqu'à 2 minutes qu'ils tournent.",
            cmd,
        ):
            self._dire("Redémarrage annulé : le fichier est enregistré, les conteneurs n'ont pas changé.")
            return
        operation_id = self._commencer_operation()
        if operation_id is None:
            return
        self._dire("Redémarrage de la stack… (le téléchargement d'une image peut prendre quelques minutes)")
        self._ssh.run_async(
            cmd,
            lambda r, op=operation_id, d=dossier: self._apres_redemarrage(r, op, d),
            timeout=900,
        )

    def _apres_redemarrage(self, resultat, operation_id: int, dossier: str) -> None:
        if not self._operation_courante(operation_id):
            return
        self._set_busy(False)
        evenement = getattr(self._services, "evenement", None)
        nom = posixpath.basename(self._chemin)
        if resultat.exit_code == 0:
            self._btn_appliquer.setVisible(False)
            self._dire(
                f"Stack redémarrée avec le nouveau {nom}. Vérifiez que le service "
                "répond comme prévu."
            )
            if evenement is not None:
                evenement(
                    "Fichier", f"Stack redémarrée : {dossier}", "reussite",
                    f"Appliqué après modification de {nom}.",
                )
            return
        self._dire("Le redémarrage de la stack a échoué.")
        if evenement is not None:
            evenement(
                "Fichier", f"Redémarrage de la stack échoué : {dossier}", "probleme",
                f"Après modification de {nom}. Le fichier enregistré reste en "
                "place ; sa version précédente est dans les copies .bak.",
            )
        show_error(
            self, "Redémarrage échoué",
            "Docker Compose n'a pas pu appliquer le fichier. Le fichier enregistré "
            "reste en place ; « Versions précédentes… » permet de reprendre "
            "l'ancien si besoin.\n\n"
            + ((resultat.stderr or resultat.stdout or "Le serveur n'a rien dit.")[-2000:]),
        )

    # --------------------------------- le fichier a changé pendant l'édition
    def _resoudre_changement(self, mien: str) -> None:
        """Relit le fichier du serveur pour y reporter le texte de l'utilisateur."""
        try:
            cmd = build_lecture_cmd(
                self._chemin, sudo=self._sudo,
                racine_autorisee=self._racine_autorisee,
            )
        except ErreurEdition as exc:
            show_error(self, "Le fichier a changé entre-temps", str(exc))
            return
        entree = None
        if self._sudo:
            cmd, entree = preparer_sudo(self, cmd, self._ssh)
            if cmd is None:
                self._dire("Le fichier a changé sur le serveur ; rien n'a été écrit.")
                return
        operation_id = self._commencer_operation()
        if operation_id is None:
            return
        self._dire("Le fichier a changé sur le serveur : relecture de sa version actuelle…")
        self._ssh.run_async(
            cmd,
            lambda r, op=operation_id, m=mien: self._apres_relecture_changement(r, op, m),
            input_data=entree,
        )

    def _apres_relecture_changement(self, resultat, operation_id: int, mien: str) -> None:
        if not self._operation_courante(operation_id):
            return
        self._set_busy(False)
        titre = "Le fichier a changé entre-temps"
        lecture = (
            analyser_lecture(resultat.stdout) if resultat.exit_code == 0
            else LectureFichier(etat="erreur")
        )
        if lecture.etat == "absent":
            self._existait = False
            self._sha = ""
            self._reference = ""
            self._sauvegardes = []
            self._nb_sauvegardes = 0
            self._actualiser_commandes()
            self._dire("Le fichier a été supprimé sur le serveur. Votre texte est conservé.")
            QMessageBox.information(
                self, titre,
                f"{self._chemin} a été supprimé sur le serveur pendant que vous "
                "l'éditiez. Rien n'a été écrit. Votre texte reste affiché : "
                "« Enregistrer » recréera le fichier.",
            )
            return
        if lecture.etat != "ok" or lecture.binaire or lecture.encodage_douteux:
            self._dire("Le fichier a changé sur le serveur ; rien n'a été écrit.")
            show_error(
                self, titre,
                f"{self._chemin} a été modifié depuis son ouverture et sa nouvelle "
                "version n'a pas pu être relue. Rien n'a été écrit. Votre texte "
                "reste affiché : copiez-le avant de rouvrir le fichier.",
            )
            return

        serveur = normaliser(lecture.contenu)[0]
        base = self._reference
        self._adopter_lecture(lecture, serveur)
        self._actualiser_prudence()
        self._actualiser_badge_validateur()
        if contenu_ecrit(serveur) == contenu_ecrit(mien):
            self._actualiser_commandes()
            self._dire("Le serveur contient déjà exactement votre texte : rien à enregistrer.")
            return

        fusion = fusionner(base, mien, serveur)
        if fusion is not None:
            self._zone.remplacer_tout(fusion)
            self._actualiser_commandes()
            self._dire(
                "Vos changements ont été reportés sur la version actuelle du "
                "serveur. Relisez, puis enregistrez."
            )
            QMessageBox.information(
                self, titre,
                f"{self._chemin} a été modifié sur le serveur pendant que vous "
                "l'éditiez (par un autre programme ou une autre session). Rien "
                "n'a été écrit.\n\nVos changements portaient sur d'autres lignes : "
                "ils ont été reportés sur la nouvelle version, sans toucher aux "
                "siens. Relisez le texte, puis enregistrez ; la confirmation "
                "montrera exactement ce qui change.",
            )
            return

        boite = QMessageBox(self)
        boite.setIcon(QMessageBox.Warning)
        boite.setWindowTitle(titre)
        boite.setText(
            f"{self._chemin} a été modifié sur le serveur pendant que vous "
            "l'éditiez, aux mêmes endroits que vous. Rien n'a été écrit."
        )
        boite.setInformativeText(
            "• Garder mon texte : il reste affiché ; à l'enregistrement, la "
            "confirmation montrera aussi les changements du serveur qui seront "
            "remplacés (lignes « - »).\n"
            "• Prendre la version du serveur : elle remplace votre texte dans "
            "l'éditeur ; Ctrl+Z rend votre texte tant que l'éditeur reste ouvert."
        )
        garder = boite.addButton("Garder mon texte", QMessageBox.AcceptRole)
        prendre = boite.addButton("Prendre la version du serveur", QMessageBox.ActionRole)
        apply_button_style_to_widget(garder, "primary")
        apply_button_style_to_widget(prendre, "secondary")
        boite.setDefaultButton(garder)
        boite.exec()
        if boite.clickedButton() is prendre:
            # Pas de presse-papiers : pour un `.env`, les mots de passe
            # finiraient dans l'historique de Windows (Win+V). Le remplacement
            # reste annulable.
            self._zone.remplacer_tout(serveur)
            self._dire(
                "Version du serveur affichée. Ctrl+Z rend votre texte."
            )
        else:
            self._dire(
                "Votre texte est conservé ; il remplacera la version actuelle du "
                "serveur à l'enregistrement."
            )
        self._actualiser_commandes()

    # ------------------------------------------------------------- commodités
    def _connecte(self) -> bool:
        if self._ssh is not None and self._ssh.is_connected():
            return True
        show_error(
            self, "Pas connecté",
            "Connectez-vous au serveur avant d'ouvrir un fichier.",
        )
        return False

    def _est_dans_racine(self, chemin: str) -> bool:
        racine = self._racine_autorisee.rstrip("/") or "/"
        cible = posixpath.normpath(chemin)
        return cible == racine or cible.startswith(racine.rstrip("/") + "/")


def ouvrir_editeur(
    parent,
    ssh,
    chemin: str = "",
    contenu_propose: str = "",
    services=None,
    racine_autorisee: str = "",
    aller_a: int | str | None = None,
) -> bool:
    """Ouvre le dialogue. Point d'entrée unique de toutes les portes d'accès.

    Renvoie True si le fichier a été enregistré au moins une fois : la page
    appelante peut alors se rafraîchir (ex. revérifier une version). `aller_a`
    ouvre au bon endroit : numéro de ligne (à partir de 1) ou texte cherché.
    """
    dialogue = EditeurFichier(
        parent,
        ssh,
        chemin,
        contenu_propose,
        services,
        racine_autorisee,
        aller_a,
    )
    dialogue.setAttribute(Qt.WA_DeleteOnClose, False)
    dialogue.exec()
    return dialogue.a_enregistre
