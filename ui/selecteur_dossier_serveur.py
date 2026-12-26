"""ui/selecteur_dossier_serveur.py — choisir un dossier du serveur sans le taper (22/12/2026).

Petite fenêtre construite sur `ui.vue_fichiers.VueFichiers` (l'affichage commun
de l'explorateur du serveur et du FTP : fil d'Ariane, tri, recherche).

Ce qu'elle fait, et ce qu'elle ne fait pas :
  * LECTURE SEULE : elle ne crée, ne renomme et ne supprime rien sur le
    serveur. Un « nouveau sous-dossier » se tape dans une case, il sera créé
    par l'étape qui suit (comme quand on tapait le chemin à la main) ;
  * mêmes règles que la saisie à la main : `core.chemins_serveur.controler`
    grise les dossiers interdits pour l'usage, avec la raison en infobulle,
    et désactive « Choisir » tant que l'emplacement retenu est refusé ;
  * jamais de mot de passe demandé tout seul : la liste est lue avec les
    droits root seulement s'ils sont déjà disponibles (`sudo_si_disponible`),
    sinon avec ceux du compte SSH. Le bouton « Lire avec les droits root… »
    est le geste explicite qui les demande ;
  * raccourcis à gauche (dossier des applications, disques montés…), fournis
    par l'appelant.

Mode « fichier » (éditeur de fichier) : les fichiers sont montrés et c'est un
fichier qu'on choisit.
"""
from __future__ import annotations

import posixpath

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from common_styles import COLORS, GAP, apply_button_style_to_widget
from core import chemins_serveur as cs
from core import liste_fichiers as lf
from ui.helpers import adapter_dialogue_ecran, preparer_sudo, sudo_si_disponible
from ui.vue_fichiers import VueFichiers

MODE_DOSSIER = "dossier"
MODE_FICHIER = "fichier"


def couleur_verdict(niveau: str) -> str:
    """Couleur du thème pour un niveau de verdict."""
    return {cs.REFUSER: COLORS["danger"], cs.AVERTIR: COLORS["warning"]}.get(
        niveau, COLORS["text_secondary"])


class SelecteurDossierServeur(QDialog):
    """Fenêtre modale : `exec()` puis `chemin_choisi()` si acceptée."""

    def __init__(self, ssh, usage: str, parent=None, *, depart: str = "",
                 titre: str = "", raccourcis=(), contexte: dict | None = None,
                 mode: str = MODE_DOSSIER):
        super().__init__(parent)
        self._ssh = ssh
        self._usage = usage
        self._mode = mode
        self._contexte = dict(contexte or {})
        self._chemin = cs.propre(depart or "/")
        self._generation = 0
        self._ferme = False
        self._avec_root = False       # la dernière lecture a-t-elle eu les droits root ?
        self._choisi = ""
        # Le dossier affiché est en fait un fichier ou un lien symbolique : il ne
        # peut pas être retenu (un lien vers /etc passerait la règle, qui ne
        # voit que le texte du chemin).
        self._pas_un_dossier = False
        # Premier affichage sur un dossier qui n'existe pas encore (valeur tapée
        # puis « Parcourir ») : on remonte au parent et on garde le nom en
        # « nouveau sous-dossier », plutôt qu'une liste vide.
        self._premier_affichage = True
        self.setWindowTitle(titre or ("Choisir un fichier sur le serveur"
                                      if mode == MODE_FICHIER else
                                      "Choisir un dossier sur le serveur"))
        adapter_dialogue_ecran(self, 820, 520, largeur_min=420, hauteur_min=320)
        self._build(list(raccourcis))
        self._charger()

    # ------------------------------------------------------------ interface
    def _build(self, raccourcis) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(GAP)

        # -- barre du haut : Remonter, Actualiser, droits root
        barre = QHBoxLayout()
        self._remonter_btn = QPushButton("Remonter", self)
        self._remonter_btn.setToolTip("Aller dans le dossier parent (Retour arrière).")
        self._remonter_btn.clicked.connect(self._remonter)
        self._actualiser_btn = QPushButton("Actualiser", self)
        self._actualiser_btn.setToolTip("Relire le dossier affiché (F5).")
        self._actualiser_btn.clicked.connect(lambda: self._charger())
        self._root_btn = QPushButton("Lire avec les droits root…", self)
        self._root_btn.setToolTip(
            "Certains dossiers ne se lisent qu'avec les droits root et paraissent "
            "vides sans eux. Le mot de passe sudo est demandé une fois, puis gardé "
            "en mémoire jusqu'à la fermeture de l'application.")
        self._root_btn.clicked.connect(self._lire_avec_root)
        self._root_btn.setVisible(False)
        for bouton in (self._remonter_btn, self._actualiser_btn, self._root_btn):
            apply_button_style_to_widget(bouton, "secondary")
            barre.addWidget(bouton)
        barre.addStretch(1)
        layout.addLayout(barre)

        # -- raccourcis | liste
        separation = QSplitter(Qt.Horizontal, self)
        self._raccourcis = QListWidget(separation)
        self._raccourcis.setToolTip("Emplacements utiles : un clic pour y aller.")
        for libelle, chemin in raccourcis:
            if not chemin:
                continue
            item = QListWidgetItem(libelle, self._raccourcis)
            item.setData(Qt.UserRole, cs.propre(chemin))
            item.setToolTip(chemin)
        self._raccourcis.itemClicked.connect(
            lambda item: self._aller(item.data(Qt.UserRole)))
        self._raccourcis.setVisible(self._raccourcis.count() > 0)
        droite = QWidget(separation)
        colonne = QVBoxLayout(droite)
        colonne.setContentsMargins(0, 0, 0, 0)
        self._vue = VueFichiers(droite, colonnes=(lf.COL_NOM, lf.COL_DATE))
        self._vue.ouvrir_demande.connect(self._ouvrir)
        self._vue.remonter_demande.connect(self._remonter)
        self._vue.actualiser_demande.connect(lambda: self._charger())
        self._vue.chemin_choisi.connect(self._aller)
        self._vue.selection_changee.connect(self._maj_choix)
        colonne.addWidget(self._vue, 1)
        self._info = QLabel("", droite)
        self._info.setWordWrap(True)
        self._info.setStyleSheet(f"color:{COLORS['text_secondary']};")
        colonne.addWidget(self._info)
        separation.addWidget(self._raccourcis)
        separation.addWidget(droite)
        separation.setStretchFactor(1, 1)
        separation.setSizes([170, 630])
        layout.addWidget(separation, 1)

        # -- emplacement retenu
        form = QFormLayout()
        self._sous_dossier = QLineEdit(self)
        self._sous_dossier.setPlaceholderText("facultatif — il sera créé à l'étape suivante")
        self._sous_dossier.setToolTip(
            "Nom d'un dossier qui n'existe pas encore, à ajouter sous le dossier "
            "retenu. Rien n'est créé maintenant.")
        self._sous_dossier.textChanged.connect(self._maj_choix)
        if self._mode == MODE_DOSSIER:
            form.addRow("Nouveau sous-dossier", self._sous_dossier)
        else:
            self._sous_dossier.setVisible(False)
        self._retenu = QLabel("", self)
        self._retenu.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._retenu.setStyleSheet(f"color:{COLORS['text_primary']}; font-weight:600;")
        form.addRow("Emplacement retenu", self._retenu)
        layout.addLayout(form)
        self._verdict = QLabel("", self)
        self._verdict.setWordWrap(True)
        self._verdict.setVisible(False)
        layout.addWidget(self._verdict)

        # -- boutons
        boutons = QHBoxLayout()
        boutons.addStretch(1)
        self._annuler_btn = QPushButton("Annuler", self)
        apply_button_style_to_widget(self._annuler_btn, "secondary")
        self._annuler_btn.clicked.connect(self.reject)
        self._choisir_btn = QPushButton(
            "Choisir ce fichier" if self._mode == MODE_FICHIER else "Choisir ce dossier", self)
        apply_button_style_to_widget(self._choisir_btn, "primary")
        self._choisir_btn.clicked.connect(self._accepter)
        self._choisir_btn.setDefault(True)
        boutons.addWidget(self._annuler_btn)
        boutons.addWidget(self._choisir_btn)
        layout.addLayout(boutons)

    # ----------------------------------------------------------- navigation
    def _aller(self, chemin: str) -> None:
        self._chemin = cs.propre(chemin or "/")
        self._charger()

    def _remonter(self) -> None:
        if self._chemin != "/":
            self._aller(posixpath.dirname(self._chemin))

    def _ouvrir(self, item) -> None:
        element = self._vue.element_de(item)
        if element is None:
            return
        if element.est_dossier:
            self._aller(element.chemin)
        elif self._mode == MODE_FICHIER and element.genre == lf.GENRE_FICHIER:
            self._accepter()

    def _charger(self, sudo_demande: bool = False) -> None:
        """Lit le dossier affiché. Root seulement s'il est déjà disponible, ou
        si l'utilisateur vient de cliquer « Lire avec les droits root… »."""
        from modules.applications_v1 import commande_liste_stockage

        self._generation += 1
        generation = self._generation
        self._vue.definir_chemin(self._chemin, "/")
        self._vue.vider()
        self._pas_un_dossier = False
        self._remonter_btn.setEnabled(self._chemin != "/")
        self._info.setText("Lecture du dossier…")
        self._maj_choix()
        try:
            commande = commande_liste_stockage(self._chemin)
        except ValueError as exc:
            self._info.setText(str(exc))
            return
        if sudo_demande:
            a_lancer, entree = preparer_sudo(self, commande, self._ssh)
            if a_lancer is None:
                self._info.setText("Lecture avec les droits root annulée.")
                return
        else:
            a_lancer, entree = sudo_si_disponible(commande, self._ssh)
        self._avec_root = a_lancer is not None
        if a_lancer is None:
            a_lancer, entree = cs.commande_sans_root(commande), None
        self._ssh.run_async(
            a_lancer, lambda r, g=generation: self._afficher(r, g), input_data=entree)

    def _lire_avec_root(self) -> None:
        self._charger(sudo_demande=True)

    def _afficher(self, resultat, generation: int) -> None:
        if self._ferme or generation != self._generation:
            return
        from modules.applications_v1 import (
            parse_elements_stockage,
            parse_place_stockage,
            parse_type_racine_stockage,
        )

        self._root_btn.setVisible(not self._avec_root)
        if resultat.exit_code != 0:
            self._info.setText("Lecture impossible : vérifiez la connexion au serveur, "
                               "puis « Actualiser ».")
            return
        genre = parse_type_racine_stockage(resultat.stdout)
        premier, self._premier_affichage = self._premier_affichage, False
        if (genre == "x" and premier and self._mode == MODE_DOSSIER
                and self._chemin != "/"):
            nom = posixpath.basename(self._chemin)
            self._sous_dossier.setText(nom)
            self._aller(posixpath.dirname(self._chemin))
            return
        if genre == "x":
            self._info.setText("Ce dossier n'existe pas (encore) sur le serveur.")
            return
        if genre in {"f", "l"}:
            self._pas_un_dossier = True
            self._info.setText("Ce n'est pas un dossier." if genre == "f" else
                               "C'est un lien symbolique : choisissez le dossier réel.")
            self._maj_choix()
            return
        elements = parse_elements_stockage(resultat.stdout, self._chemin, "d")
        if self._mode == MODE_DOSSIER:
            elements = [e for e in elements if e.est_dossier]
        else:
            elements = [e for e in elements if e.genre in (lf.GENRE_DOSSIER, lf.GENRE_FICHIER)]
        self._vue.remplir(elements)
        self._griser_interdits()
        place = parse_place_stockage(resultat.stdout)
        morceaux = []
        if not elements:
            morceaux.append("Aucun sous-dossier ici." if self._mode == MODE_DOSSIER
                            else "Ce dossier est vide.")
        else:
            morceaux.append("Double-cliquez sur un dossier pour l'ouvrir.")
        if place:
            morceaux.append(f"Place libre ici : {place}.")
        if not self._avec_root:
            morceaux.append("Lu sans les droits root : un dossier protégé peut paraître vide.")
        self._info.setText(" ".join(morceaux))
        self._maj_choix()

    def _griser_interdits(self) -> None:
        """Dossiers refusés pour l'usage : texte grisé et raison en infobulle."""
        gris = QBrush(QColor(COLORS["disabled_text"]))
        interdit = self.style().standardIcon(QStyle.SP_BrowserStop)
        arbre = self._vue.arbre
        for i in range(arbre.topLevelItemCount()):
            item = arbre.topLevelItem(i)
            element = self._vue.element_de(item)
            if element is None or not element.est_dossier or self._mode == MODE_FICHIER:
                continue
            verdict = cs.controler(element.chemin, self._usage, **self._contexte)
            if verdict.niveau == cs.REFUSER:
                # Reste navigable (on peut traverser /var pour aller dans /var/stacks),
                # mais ne peut pas être retenu.
                # Icône « interdit » en plus de la couleur : le thème peut
                # imposer la couleur du texte des lignes.
                item.setIcon(lf.COL_NOM, interdit)
                for colonne in range(arbre.columnCount()):
                    item.setForeground(colonne, gris)
                    item.setToolTip(colonne, verdict.message)

    # --------------------------------------------------------------- choix
    def _cible(self) -> tuple[str, str]:
        """(emplacement retenu, phrase d'erreur) d'après la sélection."""
        element = self._vue.element_unique()
        if self._mode == MODE_FICHIER:
            if element is not None and element.genre == lf.GENRE_FICHIER:
                return element.chemin, ""
            return "", "Sélectionnez un fichier."
        if element is not None and element.est_dossier:
            base = element.chemin
        elif self._pas_un_dossier:
            return "", "Cet emplacement n'est pas un dossier (fichier ou lien symbolique)."
        else:
            base = self._chemin
        try:
            return cs.joindre_sous_dossier(base, self._sous_dossier.text()), ""
        except ValueError as exc:
            return "", str(exc)

    def _maj_choix(self) -> None:
        cible, erreur = self._cible()
        self._retenu.setText(cible or "—")
        if erreur:
            verdict = cs.Verdict(cs.REFUSER, erreur)
        else:
            verdict = cs.controler(cible, self._usage, **self._contexte)
        self._verdict.setVisible(bool(verdict.message))
        self._verdict.setText(verdict.message)
        self._verdict.setStyleSheet(f"color:{couleur_verdict(verdict.niveau)};")
        self._choisir_btn.setEnabled(verdict.accepte)
        self._choisir_btn.setToolTip(verdict.message if not verdict.accepte else "")
        self._choisi = verdict.chemin if verdict.accepte else ""

    def _accepter(self) -> None:
        self._maj_choix()
        if self._choisi:
            self.accept()

    def chemin_choisi(self) -> str:
        return self._choisi

    def done(self, code: int) -> None:  # noqa: D401 — surcharge Qt
        self._ferme = True
        super().done(code)
