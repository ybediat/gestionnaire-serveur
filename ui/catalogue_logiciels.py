"""ui/catalogue_logiciels.py — les morceaux d'écran du catalogue (25/12/2026).

- `VitrineCatalogue` : les logiciels en cartes, par rayon, avec les filtres ;
- `PanneauFaits` : « en bref » sur une fiche (remplace, il faut avant, accès) ;
- `BlocEtapesFiche` : la liste « À faire avant » ou « Avec <logiciel> » d'une fiche.

Aucun nom de rayon ni de logiciel ici : tout vient de `core.catalogue_logiciels`.
Ces widgets ne savent rien de SSH ni du moteur ; la page les nourrit.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QBoxLayout,
    QButtonGroup,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    COLORS,
    FONT_PT,
    FONT_PT_CARTE,
    FONT_PT_SM,
    FONT_PT_XS,
    GAP,
    GAP_LG,
    GAP_MD,
    GAP_SM,
    PAD_H,
    PAD_V,
    PAD_XS,
    RADIUS,
    apply_button_style_to_widget,
    apply_title_style_to_label,
)
from core import catalogue_logiciels as cl
from core.bibliotheque_parcours import normaliser
from custom_widgets import SafeComboBox, SegmentedSwitch
from ui.cartes import CarteCliquable, GrilleCartes
from ui.helpers import ZoneDefilante

_TOUS_LES_RAYONS = "Tous les rayons"
_LARGEUR_RAYONS = 210
_LARGEUR_TITRE_FAIT = 110


def _texte(contenu: str = "", *, couleur: str = "text_secondary", taille: int = FONT_PT_SM,
           gras: int = 400) -> QLabel:
    etiquette = QLabel(contenu)
    etiquette.setWordWrap(True)
    etiquette.setStyleSheet(
        f"color:{COLORS[couleur]}; font-size:{taille}px; font-weight:{gras}; "
        "border:none; background:transparent;"
    )
    return etiquette


# ============================================================================
#                                LA VITRINE
# ============================================================================
class CarteLogiciel(CarteCliquable):
    """Un logiciel : son nom, ce qu'il fait, et « Installé » ou un rappel court."""

    _NOM = "carteLogiciel"

    def __init__(self, fiche, parent=None):
        super().__init__(fiche.cle, fiche.logiciel.nom, parent)
        self.fiche = fiche
        v = QVBoxLayout(self)
        v.setContentsMargins(PAD_H, GAP, PAD_H, GAP)
        v.setSpacing(PAD_XS)
        v.addWidget(_texte(fiche.logiciel.nom, couleur="text_primary",
                           taille=FONT_PT_CARTE, gras=700))
        v.addWidget(_texte(fiche.logiciel.accroche))
        v.addStretch(1)
        self._pied = QLabel(" ")
        v.addWidget(self._pied)
        self.maj(False)
        self._poser_style()

    def maj(self, installe: bool) -> None:
        # Une espace plutôt que rien : toutes les cartes gardent la même hauteur.
        self._pied.setText("✓  Installé" if installe else self.fiche.logiciel.mention or " ")
        self._pied.setStyleSheet(
            f"color:{COLORS['success' if installe else 'text_secondary']}; "
            f"font-size:{FONT_PT_XS}px; font-weight:{700 if installe else 400}; "
            "border:none; background:transparent;"
        )


class _SectionRayon(QWidget):
    """Un rayon : son titre, ses guides en liens, sa grille de cartes."""

    def __init__(self, rayon, sur_ouvrir, parent=None):
        super().__init__(parent)
        self.rayon = rayon
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(GAP_SM)
        tete = QHBoxLayout()
        tete.setContentsMargins(0, 0, 0, 0)
        tete.setSpacing(GAP)
        self._titre = QLabel(rayon.nom)
        apply_title_style_to_label(self._titre, "section")
        tete.addWidget(self._titre)
        # `tete` n'est pas encore posée dans ce widget : le titre n'a pas de
        # parent ici, et le MONTRER (setVisible(True)) en ferait une fenêtre
        # indépendante qui clignote à l'ouverture de la page. On ne fait que
        # le cacher s'il est vide ; il devient visible avec le rayon.
        if not rayon.nom:
            self._titre.setVisible(False)
        self.guides = []
        for guide in rayon.guides:
            lien = QPushButton(guide.logiciel.nom)
            apply_button_style_to_widget(lien, "secondary")
            lien.setCursor(Qt.PointingHandCursor)
            if guide.logiciel.accroche:
                lien.setToolTip(guide.logiciel.accroche)
            lien.clicked.connect(lambda _c=False, cle=guide.cle: sur_ouvrir(cle))
            tete.addWidget(lien)
            self.guides.append((guide.cle, lien))
        tete.addStretch(1)
        v.addLayout(tete)
        self.grille = GrilleCartes(self, colonnes_fixes=True)
        for fiche in rayon.fiches:
            carte = CarteLogiciel(fiche, parent=self.grille)
            carte.ouvrir.connect(sur_ouvrir)
            self.grille.ajouter(carte)
        v.addWidget(self.grille)
        self.grille.setVisible(bool(rayon.fiches))

    def montrer(self, vu) -> None:
        """`vu` : ce rayon après filtrage (`cl.filtrer`), ou None s'il disparaît."""
        gardees = {f.cle for f in (*vu.fiches, *vu.guides)} if vu is not None else set()
        for carte in self.grille.elements():
            carte.filtree = carte.cle not in gardees
        for cle, lien in self.guides:
            lien.setVisible(cle in gardees)
        self.grille.setVisible(vu is not None and bool(vu.fiches))
        self.grille.poser()
        self.setVisible(vu is not None)


class VitrineCatalogue(QWidget):
    """Tous les logiciels, rangés par rayon. Page large : les rayons en colonne
    à gauche ; page étroite : dans une liste déroulante."""

    ouvrir = Signal(str)             # clé de la fiche
    verifier = Signal()              # « Vérifier ce qui est installé »

    def __init__(self, rayons, parent=None):
        super().__init__(parent)
        self._rayons = list(rayons)
        self._etats: dict = {}
        self._requete = ""
        self._rayon = ""
        self._filtre = cl.TOUS
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(GAP)

        # ── Ligne des filtres : état, rayon (page étroite), compte, vérifier.
        outils = QHBoxLayout()
        outils.setContentsMargins(0, 0, 0, 0)
        outils.setSpacing(GAP)
        self._switch = SegmentedSwitch([libelle for _c, libelle in cl.FILTRES])
        self._switch.changed.connect(self._sur_filtre)
        outils.addWidget(self._switch)
        noms = [r.nom for r in self._rayons if r.nom]
        self._combo = SafeComboBox()
        self._combo.addItem(_TOUS_LES_RAYONS, "")
        for nom in noms:
            self._combo.addItem(nom, nom)
        self._combo.setAccessibleName("Rayon")
        self._combo.activated.connect(lambda _i: self.choisir_rayon(self._combo.currentData()))
        outils.addWidget(self._combo)
        self._lbl_compte = _texte()
        self._lbl_compte.setWordWrap(False)
        # Le compte cède la place sur une page étroite au lieu de la forcer.
        self._lbl_compte.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        outils.addWidget(self._lbl_compte, 1)
        self._btn_verifier = QPushButton("Vérifier ce qui est installé")
        apply_button_style_to_widget(self._btn_verifier, "secondary")
        self._btn_verifier.setToolTip(
            "Regarde sur le serveur quels logiciels sont déjà en place. Rien n'est modifié.\n"
            "Un logiciel à déployer vous-même se marque avec « C'est fait » sur sa fiche."
        )
        self._btn_verifier.clicked.connect(self.verifier)
        outils.addWidget(self._btn_verifier)
        v.addLayout(outils)

        # ── Les rayons à gauche, les cartes à droite.
        corps = QHBoxLayout()
        corps.setContentsMargins(0, 0, 0, 0)
        corps.setSpacing(GAP_LG)
        self._colonne = QWidget()
        self._colonne.setMaximumWidth(_LARGEUR_RAYONS)
        self._colonne.setMinimumWidth(_LARGEUR_RAYONS)
        vc = QVBoxLayout(self._colonne)
        vc.setContentsMargins(0, 0, 0, 0)
        vc.setSpacing(PAD_XS)
        self._groupe = QButtonGroup(self)
        self._boutons_rayon: dict[str, QPushButton] = {}
        total = sum(len(r.fiches) for r in self._rayons)
        for nom, nombre in [("", total)] + [
                (r.nom, len(r.fiches)) for r in self._rayons if r.nom]:
            bouton = QPushButton(f"{nom or _TOUS_LES_RAYONS}  ·  {nombre}")
            bouton.setCheckable(True)
            bouton.setCursor(Qt.PointingHandCursor)
            bouton.setStyleSheet(
                f"QPushButton {{ text-align:left; background:transparent; border:none; "
                f"border-radius:{RADIUS}px; padding:{PAD_V}px {GAP_MD}px; "
                f"color:{COLORS['text_primary']}; font-size:{FONT_PT}px; }}"
                f"QPushButton:hover {{ background:{COLORS['bg_alt']}; }}"
                f"QPushButton:focus {{ border:1px solid {COLORS['border_focus']}; }}"
                f"QPushButton:checked {{ background:{COLORS['primary_soft']}; "
                f"color:{COLORS['primary']}; font-weight:700; }}"
            )
            bouton.clicked.connect(lambda _c=False, n=nom: self.choisir_rayon(n))
            self._groupe.addButton(bouton)
            vc.addWidget(bouton)
            self._boutons_rayon[normaliser(nom)] = bouton
        vc.addStretch(1)
        corps.addWidget(self._colonne)

        self._zone = ZoneDefilante()
        contenu = self._zone.nouveau_contenu(marges=(0, 0, GAP_SM, GAP), espacement=GAP_LG)
        self._sections = []
        for rayon in self._rayons:
            section = _SectionRayon(rayon, self.ouvrir.emit)
            contenu.addWidget(section)
            self._sections.append(section)
        self._lbl_vide = _texte(taille=FONT_PT)
        contenu.addWidget(self._lbl_vide)
        self._lbl_vide.setVisible(False)
        contenu.addStretch(1)
        corps.addWidget(self._zone, 1)
        v.addLayout(corps, 1)
        self.choisir_rayon("")

    # ------------------------------------------------------------ contenu
    def maj(self, etats: dict, compte: str) -> None:
        """États affichés de chaque parcours, et la phrase du compte."""
        self._etats = etats
        self._lbl_compte.setText(compte)
        self._lbl_compte.setToolTip(compte)
        for section in self._sections:
            for carte in section.grille.elements():
                carte.maj(cl.est_installe(carte.fiche, etats))
        self._appliquer()

    def chercher(self, requete: str) -> None:
        self._requete = requete
        self._appliquer()

    def choisir_rayon(self, nom: str) -> None:
        self._rayon = nom or ""
        bouton = self._boutons_rayon.get(normaliser(self._rayon))
        if bouton is not None:
            bouton.setChecked(True)
        self._combo.setCurrentIndex(max(self._combo.findData(self._rayon), 0))
        self._appliquer()
        self._zone.verticalScrollBar().setValue(0)

    def agencer(self, large: bool) -> None:
        self._colonne.setVisible(large)
        self._combo.setVisible(not large)

    def _sur_filtre(self, rang: int) -> None:
        self._filtre = cl.FILTRES[rang][0]
        self._appliquer()

    def _appliquer(self) -> None:
        # Une recherche porte sur tout le catalogue, quel que soit le rayon ouvert.
        rayon = "" if self._requete.strip() else self._rayon
        vus = {r.nom: r for r in cl.filtrer(
            self._rayons, self._etats, requete=self._requete, rayon=rayon,
            filtre=self._filtre)}
        for section in self._sections:
            section.montrer(vus.get(section.rayon.nom))
        if self._requete.strip():
            vide = f"Aucun logiciel ne correspond à « {self._requete.strip()} »."
        elif self._filtre == cl.INSTALLES:
            vide = ("Aucun logiciel repéré ici. « Vérifier ce qui est installé » "
                    "regarde sur le serveur.")
        else:
            vide = "Tout est déjà installé ici."
        self._lbl_vide.setText(vide)
        self._lbl_vide.setVisible(not vus)


# ============================================================================
#                                LA FICHE
# ============================================================================
def _style_cadre(nom: str) -> str:
    return (f"#{nom} {{ background:{COLORS['card_bg']}; border:1px solid {COLORS['border']}; "
            f"border-radius:{RADIUS}px; }}")


class PanneauFaits(QFrame):
    """« En bref » : ce que le logiciel remplace, ce qu'il demande, où l'ouvrir."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("panneauFaits")
        self.setStyleSheet(_style_cadre("panneauFaits"))
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(PAD_H, GAP, PAD_H, GAP)
        self._layout.setSpacing(GAP)
        self._lignes = []
        for _ in range(3):
            ligne = QWidget()
            v = QBoxLayout(QBoxLayout.TopToBottom, ligne)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(1)
            titre = _texte(taille=FONT_PT_XS)
            valeur = _texte(couleur="text_primary", taille=FONT_PT, gras=600)
            v.addWidget(titre)
            v.addWidget(valeur, 1)
            self._layout.addWidget(ligne)
            self._lignes.append((ligne, titre, valeur))
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)

    def set_compact(self, compact: bool) -> None:
        """Page étroite : titre et valeur sur la même ligne, le panneau est au
        milieu du texte et ne doit pas en repousser la suite hors de l'écran."""
        for ligne, titre, _valeur in self._lignes:
            ligne.layout().setDirection(
                QBoxLayout.LeftToRight if compact else QBoxLayout.TopToBottom)
            titre.setMinimumWidth(_LARGEUR_TITRE_FAIT if compact else 0)
            titre.setMaximumWidth(_LARGEUR_TITRE_FAIT if compact else 16777215)
        self._layout.setSpacing(PAD_XS if compact else GAP)

    def poser(self, faits) -> None:
        for rang, (ligne, titre, valeur) in enumerate(self._lignes):
            if rang < len(faits):
                titre.setText(faits[rang][0])
                valeur.setText(faits[rang][1])
            ligne.setVisible(rang < len(faits))


class BlocEtapesFiche(QFrame):
    """Une liste courte dans la fiche : titre, puis une ligne par étape (état,
    nom, une phrase, « Ouvrir »). Sert aux préalables et aux compléments."""

    ouvrir = Signal(str)             # etape_id

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("blocEtapesFiche")
        self.setStyleSheet(_style_cadre("blocEtapesFiche"))
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(PAD_H, GAP, PAD_H, GAP)
        self._layout.setSpacing(GAP)
        self._titre = _texte(couleur="text_primary", taille=FONT_PT, gras=700)
        self._layout.addWidget(self._titre)
        self._cle = None
        self._etats: dict[str, QLabel] = {}
        self._case: QCheckBox | None = None

    def foulee_cochee(self) -> bool:
        """La case « Faire dans la foulée », si elle est proposée et cochée."""
        return self._case is not None and self._case.isChecked()

    def poser(self, titre: str, lignes) -> None:
        """`lignes` : (etape_id, nom, phrase, (icône, couleur, mot d'état), foulée ?).
        Les lignes ne sont refaites que si la liste change : un état qui bouge
        ne fait pas clignoter le bloc, ni ne décoche la case."""
        cle = (titre, tuple((eid, nom, foulee) for eid, nom, _p, _e, foulee in lignes))
        if cle != self._cle:
            self._cle = cle
            self._refaire(titre, lignes)
        for eid, _nom, _phrase, (icone, couleur, mot), _foulee in lignes:
            etiquette = self._etats[eid]
            etiquette.setText(icone)
            etiquette.setToolTip(mot)
            etiquette.setStyleSheet(
                f"color:{couleur}; font-size:{FONT_PT}px; font-weight:700; "
                "border:none; background:transparent;"
            )

    def _refaire(self, titre: str, lignes) -> None:
        while self._layout.count() > 1:
            widget = self._layout.takeAt(1).widget()
            if widget is not None:
                widget.setVisible(False)
                widget.deleteLater()
        self._titre.setText(titre)
        self._etats, self._case = {}, None
        for eid, nom, phrase, _etat, foulee in lignes:
            ligne = QWidget()
            h = QHBoxLayout(ligne)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(GAP_SM)
            etat = QLabel()
            etat.setFixedWidth(GAP_LG)
            etat.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
            h.addWidget(etat, 0, Qt.AlignTop)
            self._etats[eid] = etat
            colonne = QVBoxLayout()
            colonne.setSpacing(1)
            colonne.addWidget(_texte(nom, couleur="text_primary", taille=FONT_PT, gras=600))
            if phrase:
                colonne.addWidget(_texte(phrase))
            if foulee:
                self._case = QCheckBox("Le faire dans la foulée de l'installation")
                self._case.setChecked(True)
                colonne.addWidget(self._case)
            h.addLayout(colonne, 1)
            bouton = QPushButton("Ouvrir")
            apply_button_style_to_widget(bouton, "secondary")
            bouton.setAccessibleName(f"Ouvrir : {nom}")
            bouton.clicked.connect(lambda _c=False, e=eid: self.ouvrir.emit(e))
            h.addWidget(bouton, 0, Qt.AlignVCenter)
            self._layout.addWidget(ligne)
