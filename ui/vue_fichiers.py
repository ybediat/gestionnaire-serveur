"""ui/vue_fichiers.py — affichage commun des listes de fichiers (27/11/2026).

Utilisé par les deux explorateurs de l'appli : celui du serveur
(`modules/applications_v1.ExplorateurStockage`) et l'onglet FTP / SFTP
(`modules/fichiers.py`). `VueFichiers` ne fait AUCUN geste lui-même : elle
affiche, trie, filtre et signale (« ouvrir », « remonter », « supprimer »,
« éléments déposés »…). Chaque explorateur décide si le geste est permis et le
fait avec ses propres gardes — les règles ne sont pas les mêmes (sudo et zone
d'écriture côté serveur, client FTP de l'autre côté).

Ce qu'elle apporte aux deux :
  * fil d'Ariane cliquable, borné à la racine de l'explorateur ;
  * tri par colonne, dossiers toujours en tête ;
  * recherche dans le dossier affiché (sans accents, casse ni espaces insécables) ;
  * raccourcis : Entrée ouvrir, Retour arrière remonter, F5 actualiser,
    F2 renommer, Suppr supprimer, Ctrl+F rechercher ; aucun ne contourne la
    confirmation de l'explorateur, ils ne font qu'émettre le signal ;
  * sélection multiple, menu au clic droit (construit par l'explorateur) ;
  * glisser-déposer depuis l'Explorateur Windows ;
  * colonnes secondaires masquées quand la place manque (écran 13 pouces).

Compatibilité : chaque ligne garde le genre en `Qt.UserRole` et le chemin
complet en `Qt.UserRole + 1`, comme l'ancien arbre de l'explorateur du serveur.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QStyle,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from common_styles import COLORS, GAP, apply_button_style_to_widget
from core import liste_fichiers as lf
from ui.helpers import FlowLayout

# Largeur de la liste (px) sous laquelle une colonne secondaire disparaît.
# Ordre de disparition : Droits, puis Propriétaire, puis Type. Nom, Taille et
# Modification restent toujours visibles.
SEUILS_COLONNES = {
    lf.COL_DROITS: 820,
    lf.COL_PROPRIETAIRE: 700,
    lf.COL_TYPE: 560,
}


class _Ligne(QTreeWidgetItem):
    """Ligne de la liste, porteuse de son `ElementFichier`, triée dossiers d'abord."""

    def __init__(self, element: lf.ElementFichier, icone):
        super().__init__([
            element.nom,
            lf.LIBELLES_GENRE.get(element.genre, "Autre"),
            "—" if element.est_dossier else lf.taille_lisible(element.taille),
            element.date or "—",
            element.proprietaire,
            element.droits,
        ])
        self.element = element
        if icone is not None:
            self.setIcon(lf.COL_NOM, icone)
        self.setData(lf.COL_NOM, Qt.UserRole, element.genre)
        self.setData(lf.COL_NOM, Qt.UserRole + 1, element.chemin)
        self.setTextAlignment(lf.COL_TAILLE, Qt.AlignRight | Qt.AlignVCenter)
        if element.date:
            self.setToolTip(lf.COL_DATE, element.date)

    def __lt__(self, autre):  # noqa: D401 — comparaison utilisée par Qt pour trier
        arbre = self.treeWidget()
        colonne = arbre.sortColumn() if arbre is not None else lf.COL_NOM
        decroissant = (
            arbre is not None
            and arbre.header().sortIndicatorOrder() == Qt.DescendingOrder
        )
        a = self.element
        b = getattr(autre, "element", None)
        if b is None:
            return super().__lt__(autre)
        if a.est_dossier != b.est_dossier:
            # En ordre décroissant, Qt inverse le résultat : on inverse aussi
            # pour que les dossiers restent en tête dans les deux sens.
            return a.est_dossier != decroissant
        return lf.cle_tri(a, colonne) < lf.cle_tri(b, colonne)


class _Arbre(QTreeWidget):
    """Liste avec raccourcis clavier et dépôt de fichiers venus de Windows."""

    touche_ouvrir = Signal()
    touche_remonter = Signal()
    touche_renommer = Signal()
    touche_supprimer = Signal()
    deposes = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.depot_actif = True
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DropOnly)

    def keyPressEvent(self, event):  # noqa: N802 — nom imposé par Qt
        touche = event.key()
        if touche in (Qt.Key_Return, Qt.Key_Enter):
            self.touche_ouvrir.emit()
        elif touche == Qt.Key_Backspace:
            self.touche_remonter.emit()
        elif touche == Qt.Key_F2:
            self.touche_renommer.emit()
        elif touche == Qt.Key_Delete:
            self.touche_supprimer.emit()
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    # Glisser-déposer : seuls les fichiers LOCAUX (Explorateur Windows) sont pris.
    def _accepte(self, event) -> bool:
        return self.depot_actif and event.mimeData().hasUrls() and any(
            u.isLocalFile() for u in event.mimeData().urls()
        )

    def dragEnterEvent(self, event):  # noqa: N802
        if self._accepte(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):  # noqa: N802
        if self._accepte(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):  # noqa: N802
        if not self._accepte(event):
            event.ignore()
            return
        chemins = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        event.acceptProposedAction()
        if chemins:
            self.deposes.emit(chemins)


class _ChampRecherche(QLineEdit):
    """Champ de recherche : Échap l'efface (puis ferme la fenêtre si déjà vide)."""

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() == Qt.Key_Escape and self.text():
            self.clear()
            event.accept()
            return
        super().keyPressEvent(event)


class VueFichiers(QWidget):
    """Liste de fichiers commune aux explorateurs (voir le docstring du module)."""

    ouvrir_demande = Signal(object)      # QTreeWidgetItem double-cliqué / Entrée
    remonter_demande = Signal()
    actualiser_demande = Signal()
    renommer_demande = Signal()
    supprimer_demande = Signal()
    chemin_choisi = Signal(str)          # clic sur un maillon du fil d'Ariane
    elements_deposes = Signal(list)      # chemins locaux glissés depuis Windows
    menu_demande = Signal(QPoint)        # clic droit (position écran)
    selection_changee = Signal()

    def __init__(self, parent=None, colonnes=None):
        super().__init__(parent)
        self._colonnes = set(colonnes or (lf.COL_NOM, lf.COL_TYPE, lf.COL_TAILLE, lf.COL_DATE))
        self._colonnes.add(lf.COL_NOM)
        self._chemin = ""
        self._racine = "/"
        icones = self.style()
        self._icones = {
            lf.GENRE_DOSSIER: icones.standardIcon(QStyle.SP_DirIcon),
            lf.GENRE_FICHIER: icones.standardIcon(QStyle.SP_FileIcon),
            lf.GENRE_LIEN: icones.standardIcon(QStyle.SP_FileLinkIcon),
        }

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(GAP // 2)

        # -- fil d'Ariane + recherche sur une ligne (la recherche passe dessous
        #    si la place manque : FlowLayout).
        haut = QWidget(self)
        self._ligne_haut = QHBoxLayout(haut)
        self._ligne_haut.setContentsMargins(0, 0, 0, 0)
        self._ligne_haut.setSpacing(GAP)
        fil = QWidget(haut)
        self._fil = FlowLayout(fil, marge=0, espacement=2)
        self._ligne_haut.addWidget(fil, 1)
        self._recherche = _ChampRecherche(haut)
        self._recherche.setPlaceholderText("Rechercher…")
        self._recherche.setClearButtonEnabled(True)
        self._recherche.setToolTip(
            "Filtre la liste du dossier affiché (majuscules et accents ignorés). "
            "Raccourci : Ctrl+F ; Échap pour effacer."
        )
        self._recherche.setMinimumWidth(180)
        self._recherche.setMaximumWidth(260)
        self._recherche.textChanged.connect(self._filtrer)
        self._ligne_haut.addWidget(self._recherche, 0, Qt.AlignTop)
        layout.addWidget(haut)

        # -- la liste
        self.arbre = _Arbre(self)
        self.arbre.setHeaderLabels(list(lf.TITRES_COLONNES))
        self.arbre.setRootIsDecorated(False)
        self.arbre.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.arbre.setSortingEnabled(True)
        self.arbre.sortByColumn(lf.COL_NOM, Qt.AscendingOrder)
        self.arbre.setUniformRowHeights(True)
        entete = self.arbre.header()
        entete.setSectionResizeMode(lf.COL_NOM, QHeaderView.Stretch)
        for colonne in range(1, len(lf.TITRES_COLONNES)):
            entete.setSectionResizeMode(colonne, QHeaderView.ResizeToContents)
        entete.setToolTip("Cliquez sur un titre de colonne pour trier la liste.")
        self.arbre.setContextMenuPolicy(Qt.CustomContextMenu)
        self.arbre.customContextMenuRequested.connect(self._clic_droit)
        self.arbre.itemDoubleClicked.connect(lambda item, _c: self.ouvrir_demande.emit(item))
        self.arbre.itemSelectionChanged.connect(self.selection_changee)
        self.arbre.touche_ouvrir.connect(self._ouvrir_courant)
        self.arbre.touche_remonter.connect(self.remonter_demande)
        self.arbre.touche_renommer.connect(self.renommer_demande)
        self.arbre.touche_supprimer.connect(self.supprimer_demande)
        self.arbre.deposes.connect(self.elements_deposes)
        self.arbre.installEventFilter(self)
        layout.addWidget(self.arbre, 1)

        # -- « rien ne correspond » (filtre) : sous la liste, caché par défaut.
        self._aucun = QLabel("", self)
        self._aucun.setWordWrap(True)
        self._aucun.setStyleSheet(f"color:{COLORS['text_secondary']};")
        self._aucun.setVisible(False)
        layout.addWidget(self._aucun)

        # Raccourcis valables partout dans la vue (liste ET champ de recherche).
        for touches, slot in (
            (QKeySequence.Refresh, self.actualiser_demande.emit),
            (QKeySequence.Find, self.focaliser_recherche),
        ):
            raccourci = QShortcut(touches, self)
            raccourci.setContext(Qt.WidgetWithChildrenShortcut)
            raccourci.activated.connect(slot)

        self._appliquer_colonnes()

    # ------------------------------------------------------------ colonnes
    def definir_colonnes(self, colonnes) -> None:
        """Colonnes montrées (le Nom l'est toujours) ; les autres restent masquées."""
        self._colonnes = set(colonnes) | {lf.COL_NOM}
        self._appliquer_colonnes()

    def colonnes(self) -> set:
        return set(self._colonnes)

    def _appliquer_colonnes(self) -> None:
        largeur = self.arbre.width()
        for colonne in range(len(lf.TITRES_COLONNES)):
            voulue = colonne in self._colonnes
            seuil = SEUILS_COLONNES.get(colonne, 0)
            self.arbre.setColumnHidden(colonne, not voulue or largeur < seuil)

    def eventFilter(self, objet, evenement):  # noqa: N802
        if objet is self.arbre and evenement.type() == QEvent.Resize:
            self._appliquer_colonnes()
        return False

    # ------------------------------------------------------------- contenu
    def remplir(self, elements) -> None:
        """Remplace la liste ; le tri et la recherche en cours sont conservés."""
        self.arbre.setSortingEnabled(False)
        self.arbre.clear()
        for element in elements:
            self.arbre.addTopLevelItem(_Ligne(element, self._icones.get(element.genre)))
        self.arbre.setSortingEnabled(True)
        self._filtrer(self._recherche.text())

    def vider(self) -> None:
        self.arbre.clear()
        self._aucun.setVisible(False)

    def elements(self) -> list:
        """Tous les éléments affichés (filtrés ou non), dans l'ordre de la liste."""
        return [
            self.arbre.topLevelItem(i).element
            for i in range(self.arbre.topLevelItemCount())
        ]

    def element_de(self, item):
        return getattr(item, "element", None)

    def selection(self) -> list:
        """Éléments sélectionnés ET visibles (un élément masqué par la recherche
        ne doit jamais être supprimé « en douce »)."""
        return [
            item.element for item in self.arbre.selectedItems()
            if not item.isHidden() and hasattr(item, "element")
        ]

    def element_unique(self):
        """L'élément sélectionné s'il est seul, sinon None."""
        selection = self.selection()
        return selection[0] if len(selection) == 1 else None

    def item_unique(self):
        """La ligne sélectionnée si elle est seule (compatibilité item Qt), sinon None."""
        items = [i for i in self.arbre.selectedItems() if not i.isHidden()]
        return items[0] if len(items) == 1 else None

    def nom_existe(self, nom: str, normaliser=None) -> lf.ElementFichier | None:
        """Élément de ce dossier qui porte déjà `nom` (comparaison normalisée)."""
        forme = normaliser or (lambda n: n)
        cible = forme(nom)
        return next((e for e in self.elements() if forme(e.nom) == cible), None)

    def depot_actif(self, actif: bool) -> None:
        """Le glisser-déposer n'est accepté que si l'explorateur sait envoyer ici."""
        self.arbre.depot_actif = bool(actif)

    # -------------------------------------------------------- fil d'Ariane
    def definir_chemin(self, chemin: str, racine: str = "/") -> None:
        """Reconstruit le fil d'Ariane de `racine` à `chemin`."""
        self._chemin, self._racine = chemin, racine
        while self._fil.count():
            item = self._fil.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        maillons = lf.fil_ariane(chemin, racine)
        parent = self._fil.parentWidget()
        for index, (libelle, cible) in enumerate(maillons):
            if index:
                separateur = QLabel("›", parent)
                separateur.setStyleSheet(f"color:{COLORS['text_secondary']};")
                self._fil.addWidget(separateur)
            if index == len(maillons) - 1:
                # Le dossier affiché : pas un bouton, on y est déjà.
                courant = QLabel(libelle, parent)
                courant.setTextInteractionFlags(Qt.TextSelectableByMouse)
                courant.setToolTip(cible)
                courant.setStyleSheet(f"color:{COLORS['text_primary']}; font-weight:600;")
                self._fil.addWidget(courant)
                continue
            bouton = QPushButton(libelle, parent)
            apply_button_style_to_widget(bouton, "subtle")
            bouton.setToolTip(f"Aller dans {cible}")
            bouton.clicked.connect(lambda _=False, c=cible: self.chemin_choisi.emit(c))
            self._fil.addWidget(bouton)

    # ----------------------------------------------------------- recherche
    def focaliser_recherche(self) -> None:
        self._recherche.setFocus(Qt.ShortcutFocusReason)
        self._recherche.selectAll()

    def recherche(self) -> str:
        return self._recherche.text()

    def definir_recherche(self, texte: str) -> None:
        self._recherche.setText(texte)

    def _filtrer(self, texte: str) -> None:
        visibles = 0
        for i in range(self.arbre.topLevelItemCount()):
            item = self.arbre.topLevelItem(i)
            garde = lf.correspond(item.text(lf.COL_NOM), texte)
            item.setHidden(not garde)
            visibles += garde
        total = self.arbre.topLevelItemCount()
        filtre = bool(lf.normaliser_recherche(texte))
        self._aucun.setVisible(filtre and total > 0 and visibles == 0)
        if filtre and visibles == 0:
            self._aucun.setText(f"Aucun élément de ce dossier ne correspond à « {texte.strip()} ».")
        self.selection_changee.emit()

    def nombre_visibles(self) -> int:
        return sum(
            not self.arbre.topLevelItem(i).isHidden()
            for i in range(self.arbre.topLevelItemCount())
        )

    # ------------------------------------------------------------- gestes
    def _ouvrir_courant(self) -> None:
        item = self.item_unique()
        if item is not None:
            self.ouvrir_demande.emit(item)

    def _clic_droit(self, position) -> None:
        item = self.arbre.itemAt(position)
        # Clic droit sur une ligne non sélectionnée : elle devient LA sélection,
        # comme dans l'Explorateur Windows. Sur le vide : on désélectionne.
        if item is None:
            self.arbre.clearSelection()
        elif not item.isSelected():
            self.arbre.setCurrentItem(item)
        self.menu_demande.emit(self.arbre.viewport().mapToGlobal(position))
