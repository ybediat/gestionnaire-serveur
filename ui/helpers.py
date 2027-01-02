"""ui/helpers.py — briques d'interface partagées.

* confirm_action : demande de confirmation affichant la commande shell EXACTE.
* show_error     : boîte d'erreur simple.
* preparer_sudo  : transforme un `sudo …` en `sudo -S -p ''` + stdin du mot de passe.
* StreamConsole  : console monospace réutilisable (logs, occ, updates…).
* carte / texte_carte / CarteRepliable / BlocFiche / bouton_fiche : mise en page
  commune des pages (brique 21 et suivantes).
* poser_voile : voile gris superposé à un widget tant que le SSH principal
  n'est pas connecté (page Sécurité, socle de `ui/main_window.py`).
* pastille / BandeauVerdict / bouton_copier : code couleur et verdicts partagés
  par le Dépannage (31) et l'Audit (32).
* DynamicTabWidget : QTabWidget dont la taille minimale suit l'onglet actif,
  pas le plus lourd de tous (pages composites à onglets : apps.py, sauvegardes.py).

Ces éléments centralisent les conventions « actions sensibles » et « transparence
des commandes » (voir CLAUDE.md).
"""
from __future__ import annotations

import html
import math
import re
import unicodedata
from datetime import datetime

import markdown

def render_markdown(texte: str) -> str:
    """Convertit du markdown en HTML de façon centralisée (extensions gérées)."""
    if not texte:
        return ""
    return markdown.markdown(texte, extensions=['fenced_code', 'tables'])

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTextCursor,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStackedWidget,
    QToolButton,
    QToolTip,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    COLORS,
    FONT_PT,
    FONT_PT_KPI,
    FONT_PT_MOYEN,
    FONT_PT_SM,
    GAP,
    GAP_MD,
    GAP_SM,
    LISERE,
    PAD_XS,
    RADIUS,
    RADIUS_SM,
    apply_button_style_to_widget,
)
from custom_widgets import SafeTabBar
from core.glances import FORMAT_HORODATAGE
from core.ssh import ENVELOPPE_ENTREE, REPERE_FIN_SUDO

# Police à chasse fixe partagée par les consoles et les aperçus de commande
# (aperçu de `confirm_action`, détail de `show_error`, `StreamConsole`).
POLICE_MONO = QFont("Cascadia Mono", 11)
POLICE_MONO.setStyleHint(QFont.StyleHint.Monospace)

# Ombre portée discrète sous les cartes (`carte()`), pour un léger relief.
# Passer à False si un défilement saccadé ou un rendu de texte dégradé
# apparaît sur une page à longue liste de cartes (Installation, Audit) : le
# repli est une élévation par fond + bordure seule, sans QGraphicsEffect.
OMBRES_CARTES = True

# Plafond de lignes conservées dans la console (au-delà, les plus anciennes sautent).
MAX_LINES = 5000

# Détecte une commande `sudo` (éventuels espaces en tête) pour l'entrée standard.
SUDO_RE = re.compile(r"^(\s*sudo)\b")

# Début de balise HTML, pour refuser du texte riche là où il ne serait pas rendu.
# Volontairement étroit : un titre peut contenir « < 7 jours » sans être du HTML.
_BALISE_RE = re.compile(r"<[a-zA-Z/]")


def franciser_boutons(boutons) -> None:
    """« Cancel » → « Annuler » : aucun traducteur Qt n'est chargé par l'appli."""
    annuler = boutons.button(QDialogButtonBox.Cancel)
    if annuler is not None:
        annuler.setText("Annuler")


def adapter_dialogue_ecran(
    dialogue: QDialog,
    largeur: int,
    hauteur: int,
    *,
    largeur_min: int = 320,
    hauteur_min: int = 220,
    marge: int = 32,
) -> None:
    """Dimensionne un dialogue sans jamais le faire sortir de l'écran.

    Les dimensions sont exprimées en pixels logiques Qt, donc tiennent compte
    de la mise à l'échelle Windows. Le minimum demandé est lui aussi borné
    par la surface disponible : un petit portable doit toujours pouvoir
    atteindre les boutons situés en bas de la fenêtre.
    """
    ecran = dialogue.screen() or QApplication.primaryScreen()
    if ecran is None:
        dialogue.setMinimumSize(largeur_min, hauteur_min)
        dialogue.resize(largeur, hauteur)
        return
    disponible = ecran.availableGeometry()
    maximum_largeur = max(240, disponible.width() - marge)
    maximum_hauteur = max(180, disponible.height() - marge)
    dialogue.setMinimumSize(
        min(largeur_min, maximum_largeur),
        min(hauteur_min, maximum_hauteur),
    )
    dialogue.resize(
        min(largeur, maximum_largeur),
        min(hauteur, maximum_hauteur),
    )


# Largeurs et hauteur (pixels logiques) entre lesquelles une fenêtre de commande
# s'ajuste à son contenu. Au-delà, le texte défile.
_LARGEUR_COMMANDE_MIN = 480
_LARGEUR_COMMANDE_MAX = 760
_HAUTEUR_COMMANDE_MAX = 560
_HAUTEUR_ENTETE_MAX = 220
_HAUTEUR_ENTETE_SEUL_MAX = 420   # quand aucune commande n'est affichée
_MARGE_DIALOGUE = 16

# Verbes qui ouvrent les titres des confirmations. Liste fermée, pas une règle
# sur la terminaison : « Fichier de sauvegarde raté » finit aussi en « -er ».
_VERBES_ACTION = frozenset("""
abandonner activer ajouter appliquer arrêter autoriser changer copier couper créer
débannir démarrer démonter déplacer désactiver déverrouiller effacer éjecter
enregistrer envoyer exporter formater forcer importer installer interrompre
mettre monter nettoyer oublier pousser rapatrier reconstruire récupérer redémarrer
réinstaller relancer remettre remplacer renommer reprendre restaurer retirer
revenir révoquer sauvegarder supprimer terminer vérifier verrouiller vider
""".split())
# Ceux-là ne veulent rien dire seuls (« Mettre »).
_VERBES_INCOMPLETS = frozenset({"mettre", "remettre", "revenir", "forcer"})
_LIBELLE_BOUTON_MAX = 30


def libelle_confirmation(titre: str) -> str:
    """Texte du bouton qui valide : l'action elle-même plutôt que « Confirmer ».

    « Supprimer le volume » se comprend sans relire la fenêtre. Un titre trop long
    est réduit à son verbe ; un titre qui n'est pas une action donne « Confirmer ».
    """
    propre = " ".join(unicodedata.normalize("NFC", titre or "").split())
    verbe = propre.split(" ", 1)[0]
    if verbe.casefold() not in _VERBES_ACTION:
        return "Confirmer"
    if len(propre) <= _LIBELLE_BOUTON_MAX:
        return propre
    return "Confirmer" if verbe.casefold() in _VERBES_INCOMPLETS else verbe


def libelle_renoncement(titre: str) -> str:
    """Texte du bouton qui referme sans agir.

    « Annuler » prête à confusion à côté de « Abandonner le déplacement » : on
    ne sait plus lequel des deux arrête l'opération en cours.
    """
    mots = unicodedata.normalize("NFC", titre or "").split()
    arrete = mots and mots[0].casefold() in {"abandonner", "forcer", "interrompre"}
    return "Ne rien faire" if arrete else "Annuler"


def note_sans_commande(commande: str) -> str | None:
    """La note à lire si `commande` ne contient RIEN d'exécutable, sinon None.

    Un aperçu vide, ou fait seulement de commentaires (« # action locale… »),
    n'a pas sa place dans une zone de commande. Au moindre doute, None : une
    vraie commande doit toujours rester affichée telle quelle.
    """
    # Seuls l'espace et la tabulation sont retirés, comme le ferait le shell : une
    # ligne qui commence par une espace insécable n'est PAS un commentaire pour lui.
    lignes = [propre for ligne in (commande or "").splitlines()
              if (propre := ligne.strip(" \t"))]
    if any(not ligne.startswith("#") or ligne.startswith("#!") for ligne in lignes):
        return None
    textes = [ligne.lstrip("# \u00a0") for ligne in lignes]
    return "\n".join(texte[:1].upper() + texte[1:] for texte in textes if texte)


def separer_description(description: str) -> tuple[str, str]:
    """(phrase principale, suite) : seule la première est mise en avant."""
    texte = (description or "").strip()
    premier, _, suite = texte.partition("\n\n")
    # Paragraphe long : on n'appuie que sa première phrase. La majuscule exigée
    # derrière évite de couper dans un chemin, une version ou une abréviation.
    phrase = re.match(r"(.{10,}?[.?!])\s+(?=[A-ZÀ-Ý«])", premier, re.DOTALL)
    if len(premier) > 120 and phrase:
        reste = premier[phrase.end():]
        return phrase.group(1), f"{reste}\n\n{suite}" if suite else reste
    return premier, suite.strip()


def _police_commande() -> str:
    """Police à chasse fixe réellement installée.

    Sous Linux, Qt remplace une première famille absente par une police de texte
    sans essayer les suivantes : on choisit donc avant.
    """
    installees = {famille.casefold() for famille in QFontDatabase.families()}
    for famille in ("Cascadia Mono", "Consolas"):
        if famille.casefold() in installees:
            return famille
    return QFontDatabase.systemFont(QFontDatabase.FixedFont).family()


class _ZoneTexteServeur(QPlainTextEdit):
    """Commande ou sortie serveur en lecture seule, qui connaît sa taille utile."""

    def __init__(self, texte: str, replier: bool, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setPlainText(texte)
        # Police dans la feuille de style : celle du thème l'emporte sur setFont(),
        # et la commande s'affichait dans la police des textes.
        self.setStyleSheet(
            f"QPlainTextEdit {{ font-family:'{_police_commande()}'; font-size:{FONT_PT_SM}px; "
            f"background:{COLORS['bg_alt']}; "
            f"color:{COLORS['text_primary']}; border:1px solid {COLORS['border']}; "
            f"border-radius:{RADIUS_SM}px; padding:8px; }}"
        )
        self._hauteur_utile = 0
        self.replier(replier)

    def replier(self, oui: bool) -> None:
        self.setLineWrapMode(
            QPlainTextEdit.WidgetWidth if oui else QPlainTextEdit.NoWrap
        )

    def _bordures(self) -> int:
        # Marge du document + padding (8) + bordure (1), des deux côtés.
        return 2 * (int(self.document().documentMargin()) + 9)

    def _ascenseur(self) -> int:
        """Place d'un ascenseur, toujours réservée en largeur.

        Sans elle, un ascenseur affiché un instant rétrécit la zone, ce qui
        suffit à le rendre nécessaire : il ne repartirait plus.
        """
        return self.verticalScrollBar().sizeHint().width()

    def _lignes(self) -> list[str]:
        return self.toPlainText().replace("\t", " " * 8).split("\n")

    def largeur_utile(self) -> int:
        """Largeur qui montre la plus longue ligne sans la couper."""
        self.ensurePolished()
        mesure = self.fontMetrics()
        plus_longue = max(mesure.horizontalAdvance(ligne) for ligne in self._lignes())
        return plus_longue + self._bordures() + self._ascenseur() + 4

    def calculer_hauteur(self, largeur: int) -> int:
        """Hauteur qui montre tout le texte dans `largeur`, et la retient.

        Calculée sur le texte et non sur le widget : la fenêtre doit avoir sa
        taille AVANT d'être montrée, sinon Qt la centre d'après l'ancienne.
        """
        self.ensurePolished()
        ascenseur = 0
        option = QTextOption()
        if self.lineWrapMode() == QPlainTextEdit.NoWrap:
            option.setWrapMode(QTextOption.NoWrap)
            if self.largeur_utile() > largeur:
                ascenseur = self.horizontalScrollBar().sizeHint().height()
        else:
            option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        disponible = max(40, largeur - self._bordures() - self._ascenseur())
        # Hauteurs mesurées par le même moteur de texte que l'affichage :
        # `lineSpacing()` peut différer d'un pixel, d'où un ascenseur parasite.
        total = 0.0
        for ligne in self._lignes():
            rendu = QTextLayout(ligne, self.font())
            rendu.setTextOption(option)
            rendu.beginLayout()
            while (morceau := rendu.createLine()).isValid():
                morceau.setLineWidth(disponible)
                total += morceau.height()
            rendu.endLayout()
        self._hauteur_utile = math.ceil(total) + self._bordures() + ascenseur + 6
        self.updateGeometry()   # Qt garde sinon l'ancienne taille en cache
        return self._hauteur_utile

    def sizeHint(self) -> QSize:  # noqa: N802 — API Qt
        base = super().sizeHint()
        return QSize(base.width(), self._hauteur_utile or base.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802 — API Qt
        # Trois lignes au plus : la fenêtre peut toujours rétrécir.
        plancher = 3 * self.fontMetrics().lineSpacing() + self._bordures()
        return QSize(120, min(plancher, self._hauteur_utile or plancher))


class _DialogueAjuste(QDialog):
    """Fenêtre « explication + texte du serveur » à la taille de son contenu.

    Une commande d'une ligne tient dans une petite fenêtre ; un script entier
    l'agrandit jusqu'à un plafond, puis défile. `_ajuster()` est à appeler à la
    fin du constructeur, une fois tous les widgets posés.
    """

    def __init__(self, parent, titre: str):
        super().__init__(parent)
        self.setWindowTitle(titre)
        self.setModal(True)
        self.setSizeGripEnabled(True)
        self._view: _ZoneTexteServeur | None = None
        self._info: QLabel | None = None
        self._pile = QVBoxLayout(self)
        self._pile.setContentsMargins(*[_MARGE_DIALOGUE] * 4)
        self._pile.setSpacing(GAP)

    def _poser_entete(self, *labels: QLabel) -> None:
        """Textes du haut, défilants s'ils sont vraiment longs."""
        self._bloc_entete = QWidget()
        pile = QVBoxLayout(self._bloc_entete)
        pile.setContentsMargins(0, 0, 0, 0)
        pile.setSpacing(GAP_SM)
        for label in labels:
            label.setWordWrap(True)
            pile.addWidget(label)
        pile.addStretch(1)
        self._entete = QScrollArea()
        self._entete.setWidgetResizable(True)
        self._entete.setFrameShape(QFrame.NoFrame)
        self._entete.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._entete.setWidget(self._bloc_entete)
        self._pile.addWidget(self._entete)

    def _poser_texte(self, legende: str, texte: str, replier: bool) -> None:
        self._legende = legende
        self._info = QLabel(f"{legende} :")
        self._info.setStyleSheet(f"color:{COLORS['text_secondary']};")
        self._pile.addWidget(self._info)
        self._view = _ZoneTexteServeur(texte, replier, self)
        self._pile.addWidget(self._view, 1)

    def _poser_outils(self, ligne: QHBoxLayout) -> None:
        """« Copier », et « Retour à la ligne » si une ligne dépasse vraiment."""
        ligne.addWidget(bouton_copier(self._view.toPlainText))
        if self._view.largeur_utile() > _LARGEUR_COMMANDE_MAX - 2 * _MARGE_DIALOGUE:
            repli = QCheckBox("Retour à la ligne")
            repli.setChecked(self._view.lineWrapMode() != QPlainTextEdit.NoWrap)
            repli.toggled.connect(self._view.replier)
            ligne.addWidget(repli)
            # Commande repliée : la case n'a de sens qu'une fois dépliée.
            repli.setVisible(not self._view.isHidden())
            self._case_repli = repli

    def _regler_entete(self, largeur: int) -> None:
        plafond = _HAUTEUR_ENTETE_MAX if self._view else _HAUTEUR_ENTETE_SEUL_MAX
        voulu = self._bloc_entete.layout().totalHeightForWidth(largeur)
        self._entete.setFixedHeight(max(1, min(voulu, plafond)))

    def _ajuster(self) -> None:
        self.ensurePolished()
        marges = 2 * _MARGE_DIALOGUE
        largeur = _LARGEUR_COMMANDE_MIN
        # Zone repliée (`_replier_commande`) : elle ne dicte pas la taille.
        vue = self._view if self._view is not None and not self._view.isHidden() else None
        if vue:
            largeur = max(largeur, vue.largeur_utile() + marges)
        # Une longue explication se lit mieux un peu plus large.
        if self._bloc_entete.layout().totalHeightForWidth(largeur - marges) > 120:
            largeur = max(largeur, 600)
        largeur = max(largeur, self._pile.minimumSize().width())
        largeur = min(largeur, _LARGEUR_COMMANDE_MAX)
        # Premier passage : borne la largeur à l'écran avant de replier le texte.
        adapter_dialogue_ecran(self, largeur, _HAUTEUR_COMMANDE_MAX,
                               largeur_min=360, hauteur_min=0)
        utile = self.width() - marges
        self._regler_entete(utile)
        if vue:
            vue.calculer_hauteur(utile)
        self._pile.invalidate()
        voulu = self._pile.sizeHint().height()
        adapter_dialogue_ecran(self, largeur, min(voulu, _HAUTEUR_COMMANDE_MAX),
                               largeur_min=360, hauteur_min=0)
        if vue and voulu > self.height():
            nombre = self._view.blockCount()
            # Une seule ligne, mais immense : repliée, elle défile aussi.
            compte = f"{nombre} lignes, " if nombre > 1 else ""
            self._info.setText(f"{self._legende} ({compte}à faire défiler) :")

    def resizeEvent(self, event) -> None:  # noqa: N802 — API Qt
        super().resizeEvent(event)
        if hasattr(self, "_entete"):
            self._regler_entete(self.width() - 2 * _MARGE_DIALOGUE)


class _CommandDialog(_DialogueAjuste):
    """Confirmation d'action sensible avec aperçu de commande LISIBLE.

    Contrairement à un QMessageBox (texte rogné, non défilable, non copiable),
    la commande — qui peut être un script entier de plusieurs dizaines de lignes —
    s'affiche en entier dans une zone monospace sélectionnable et copiable. Les
    lignes trop longues sont repliées d'office : rien ne doit rester caché hors
    champ au moment de confirmer. Une action sans commande n'a pas de zone vide,
    juste une ligne d'explication.
    """

    def __init__(self, parent, titre: str, description: str, commande: str, danger: bool,
                 retour: str = "", commande_repliee: bool = False, libelle: str = ""):
        super().__init__(parent, titre)
        note = note_sans_commande(commande)
        principal, suite = separer_description(description)

        tete = QLabel(principal)
        tete.setStyleSheet(
            f"font-weight:600; font-size:{FONT_PT}px; "
            f"color:{COLORS['danger'] if danger else COLORS['text_primary']};"
        )
        labels = [tete]
        # La suite d'une action dangereuse reste en rouge, sans gras : elle porte
        # souvent l'avertissement (« ⚠ », « écraser définitivement »).
        couleur_suite = "danger" if danger else "text_primary"
        # `retour` : comment revenir en arrière (étapes à risque des parcours).
        if retour and not retour[1:2].isupper():
            retour = retour[0].lower() + retour[1:]   # après « : », pas de majuscule
        retour = f"Pour revenir en arrière : {retour}" if retour else ""
        for texte, couleur in ((suite, couleur_suite), (retour, "text_primary"),
                               (note, "text_secondary")):
            if texte:
                label = QLabel(texte)
                label.setStyleSheet(f"font-size:{FONT_PT}px; color:{COLORS[couleur]};")
                labels.append(label)
        self._poser_entete(*labels)

        row = QHBoxLayout()
        if note is None:
            self._poser_texte("Commande exécutée sur le serveur", commande, replier=True)
            if commande_repliee:
                self._replier_commande(commande)
            self._poser_outils(row)
        else:
            self._pile.addStretch(1)
        row.addStretch(1)

        cancel = QPushButton(libelle_renoncement(titre))
        apply_button_style_to_widget(cancel, "secondary")
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)

        # « & » doublé : Qt en ferait sinon un raccourci clavier.
        confirm = QPushButton(libelle_confirmation(libelle or titre).replace("&", "&&"))
        apply_button_style_to_widget(confirm, "danger" if danger else "primary")
        confirm.clicked.connect(self.accept)
        row.addWidget(confirm)
        self._pile.addLayout(row)

        # Bouton par défaut : Annuler pour une action destructive (évite le clic
        # réflexe sur Entrée), l'action sinon.
        defaut = cancel if danger else confirm
        defaut.setDefault(True)
        defaut.setFocus()
        self._ajuster()

    def _replier_commande(self, commande: str) -> None:
        """Commande repliée sous un « ▸ Voir … » (étapes à risque des parcours,
        02/01/2027) : la fenêtre dit d'abord le RISQUE ; la commande, déjà lue
        dans « Ce que l'appli va faire », reste à un clic, jamais cachée.
        Rattachée au layout avant d'être masquée (règle de parentage)."""
        utiles = [l for l in commande.splitlines() if l.strip() and not l.lstrip().startswith("#")]
        libelle = ("Voir la commande envoyée au serveur" if len(utiles) <= 1
                   else f"Voir les {len(utiles)} commandes envoyées au serveur")
        bouton = QToolButton()
        bouton.setCheckable(True)
        bouton.setAutoRaise(True)
        bouton.setCursor(Qt.PointingHandCursor)
        bouton.setStyleSheet(
            f"QToolButton {{ color:{COLORS['primary']}; border:none; padding:0; }}"
        )
        self._pile.insertWidget(self._pile.indexOf(self._info), bouton, 0, Qt.AlignLeft)

        def basculer(deplie: bool) -> None:
            bouton.setText(("▾ " if deplie else "▸ ") + libelle)
            self._info.setVisible(deplie)
            self._view.setVisible(deplie)
            case = getattr(self, "_case_repli", None)
            if case is not None:
                case.setVisible(deplie)
            if self.isVisible():
                self._ajuster()

        bouton.toggled.connect(basculer)
        basculer(False)


# Commande à taper SUR le serveur (écran, console de l'hébergeur) pour lire
# les empreintes de ses clés d'hôte et les comparer à celle montrée ici.
COMMANDE_EMPREINTES_HOTE = 'for f in /etc/ssh/ssh_host_*_key.pub; do ssh-keygen -lf "$f"; done'


def demander_confiance_cle_hote(parent, hostname: str, empreinte: str,
                                perdu: bool = False,
                                commande: str = COMMANDE_EMPREINTES_HOTE) -> bool:
    """Première connexion à un serveur : montre l'empreinte de sa clé et
    demande si on lui fait confiance (relecture sécurité du 21/12/2026).

    Avant, la première clé était retenue sans rien dire : sur un réseau où
    quelqu'un se fait passer pour le serveur, le mot de passe SSH lui partait.
    « Annuler » est le bouton par défaut. True = l'utilisateur fait confiance.
    """
    from PySide6.QtWidgets import QMessageBox

    boite = QMessageBox(parent)
    boite.setWindowTitle("Nouveau serveur : vérifier son identité")
    boite.setIcon(QMessageBox.Warning if perdu else QMessageBox.Question)
    if perdu:
        boite.setText(
            f"La liste des serveurs connus de ce PC a été perdue : l'identité de "
            f"« {hostname} » ne peut plus être vérifiée automatiquement."
        )
    else:
        boite.setText(f"Première connexion à « {hostname} » depuis ce PC.")
    # `commande` vide : serveur dont on ne connaît pas la commande (SFTP d'un
    # hébergeur, SFTPGo sur un autre port…) — l'empreinte vient alors de lui.
    comparer = (
        "Pour être sûr que c'est bien votre serveur, comparez-la avec ce "
        "qu'affiche, SUR le serveur lui-même (écran, console de l'hébergeur), "
        f"la commande :\n{commande}\n\n"
        if commande else
        "Pour être sûr que c'est bien le bon serveur, comparez-la avec l'empreinte "
        "donnée par son hébergeur ou son administrateur.\n\n"
    )
    boite.setInformativeText(
        f"Empreinte de la clé présentée :\n{empreinte}\n\n"
        + comparer +
        "Sur votre propre réseau, juste après l'installation, le risque est "
        "faible. Sur un réseau public, vérifiez avant d'accepter."
    )
    boite.setTextInteractionFlags(Qt.TextSelectableByMouse)
    oui = boite.addButton("Faire confiance et se connecter", QMessageBox.YesRole)
    non = boite.addButton("Annuler", QMessageBox.NoRole)
    apply_button_style_to_widget(oui, "primary")
    apply_button_style_to_widget(non, "secondary")
    boite.setDefaultButton(non)
    boite.exec()
    return boite.clickedButton() is oui


def confirm_action(parent, titre: str, description: str, commande: str,
                   danger: bool = False, retour: str = "",
                   commande_repliee: bool = False, libelle: str = "") -> bool:
    """Confirme une action sensible en montrant la commande exacte.

    Args:
        parent: widget parent (peut être None).
        titre: titre de la boîte.
        description: ce que fait l'action, en clair.
        commande: la commande shell (ou le script entier) qui sera lancée,
            affichée dans une zone monospace défilable et copiable. Vide ou
            faite seulement de commentaires « # … » : action locale, pas de zone.
        danger: True pour une action destructive (accent + Annuler par défaut).
        retour: comment revenir en arrière, une phrase (étapes à risque).
        commande_repliee: commande repliée sous « ▸ Voir … », quand elle a déjà
            été montrée avant le clic (parcours) : la fenêtre dit le risque.
        libelle: texte du bouton qui valide, si ce n'est pas le titre.

    Returns:
        True si l'utilisateur confirme, False sinon.
    """
    dialog = _CommandDialog(parent, titre, description, commande, danger,
                            retour=retour, commande_repliee=commande_repliee,
                            libelle=libelle)
    return dialog.exec() == QDialog.Accepted


class _DetailDialog(_DialogueAjuste):
    """Erreur dont le détail est une SORTIE SERVEUR (traceback, log, stderr).

    Un `QMessageBox` ne convient pas ici : son texte n'est pas sélectionnable,
    il n'a pas d'ascenseur, et il replie les lignes d'un traceback jusqu'à le
    rendre illisible. Or c'est exactement le texte qu'on a besoin de copier —
    pour le coller dans une recherche, sur un forum, ou ici.
    """

    def __init__(self, parent, titre: str, message: str, detail: str):
        super().__init__(parent, titre)
        entete = QLabel(message)
        entete.setTextInteractionFlags(Qt.TextSelectableByMouse)
        entete.setStyleSheet(
            f"font-weight:600; font-size:{FONT_PT}px; color:{COLORS['danger']};"
        )
        self._poser_entete(entete)

        # Non repliée : les colonnes d'une sortie de commande doivent rester droites.
        self._poser_texte("Ce que le serveur a répondu", detail, replier=False)
        # La fin d'un traceback porte l'exception : c'est ce qu'on veut voir en
        # premier, pas les cinq lignes de pile qui la précèdent.
        # StartOfLine : sans lui, une longue dernière ligne s'ouvrait par sa fin.
        self._view.moveCursor(QTextCursor.End)
        self._view.moveCursor(QTextCursor.StartOfLine)

        ligne = QHBoxLayout()
        self._poser_outils(ligne)
        ligne.addStretch(1)
        fermer = QPushButton("Fermer")
        apply_button_style_to_widget(fermer, "secondary")
        fermer.clicked.connect(self.accept)
        fermer.setDefault(True)
        ligne.addWidget(fermer)
        self._pile.addLayout(ligne)
        self._ajuster()


def show_error(parent, titre: str, detail: str) -> None:
    """Affiche une erreur, avec son détail TOUJOURS sélectionnable.

    Un détail sur plusieurs lignes (traceback, sortie de commande) passe par une
    zone monospace défilable munie d'un bouton « Copier ». Un message d'une
    phrase reste dans une boîte simple — mais sélectionnable elle aussi.

    Le détail n'est jamais tronqué ici : la ligne utile d'un traceback est la
    DERNIÈRE, une coupe par le début supprimerait justement la réponse.
    """
    detail = (detail or "").strip()
    if "\n" in detail or len(detail) > 800:
        _DetailDialog(parent, titre, titre, detail).exec()
        return
    box = QMessageBox(parent)
    box.setWindowTitle(titre)
    box.setIcon(QMessageBox.Critical)
    box.setText(titre)
    box.setInformativeText(detail)
    box.setTextInteractionFlags(Qt.TextSelectableByMouse)
    ok = box.addButton("Fermer", QMessageBox.AcceptRole)
    apply_button_style_to_widget(ok, "secondary")
    box.exec()


# Mot de passe sudo de la SESSION EN COURS, en mémoire vive, vidé dès que la
# connexion tombe ou que l'on change de profil — sans quoi le mot de passe d'un
# serveur partirait vers un autre. `origine` vaut "ssh" (réutilisé du mot de
# passe de connexion) ou "saisi".
#
# Ce qu'on n'écrit JAMAIS sur le disque, et pourquoi (règle revue le
# 27/07/2026) : le critère n'est pas « c'est un mot de passe sudo », c'est
# **est-ce que ça donne PLUS que ce dont on dispose déjà ?**
#   * connexion par mot de passe — le coffre peut déjà contenir le mot de passe
#     SSH (`remember_ssh_password`), et sur une Ubuntu ordinaire c'est le MÊME
#     secret que sudo. Refuser de mémoriser le second serait une fausse
#     sécurité : qui ouvre le coffre a déjà tout. L'appli le connaît d'ailleurs
#     déjà — elle le réutilise (`semer_mot_de_passe_sudo`) au lieu de le
#     redemander, et n'écrit donc aucun secret supplémentaire ;
#   * connexion par clé — là le coffre ne contient rien qui donne un shell. Y
#     écrire le mot de passe sudo ferait passer qui l'ouvre de rien à root :
#     saisie une fois par session, mémoire vive, point.
_MDP_SUDO: dict[str, str] = {}

# Survit à l'oubli du mot de passe : sert à ne pas re-semer indéfiniment un mot
# de passe SSH que sudo vient de refuser (sinon chaque action rejouerait la même
# tentative perdante). Remis à zéro à la déconnexion.
_SEMIS_SUDO: dict[str, bool] = {"bloque": False}


def oublier_mot_de_passe_sudo() -> bool:
    """Vide le mot de passe sudo mémorisé. À appeler à toute déconnexion.

    Retourne True s'il y avait bien quelque chose à oublier : l'appelant sait
    ainsi s'il doit prévenir l'utilisateur (« mot de passe refusé, oublié »)
    ou se taire (déconnexion ordinaire, mot de passe jamais saisi).

    Débloque aussi la réutilisation du mot de passe SSH : la déconnexion ouvre
    une session neuve, où l'on a le droit de retenter.
    """
    avait = _MDP_SUDO.get("valeur") is not None
    _MDP_SUDO.clear()
    _SEMIS_SUDO["bloque"] = False
    return avait


def mot_de_passe_sudo_connu() -> bool:
    """Un mot de passe sudo est-il en mémoire pour cette session ?"""
    return _MDP_SUDO.get("valeur") is not None


def origine_mot_de_passe_sudo() -> str | None:
    """"ssh" (réutilisé de la connexion), "saisi", ou None si aucun."""
    if _MDP_SUDO.get("valeur") is None:
        return None
    return _MDP_SUDO.get("origine", "saisi")


def definir_mot_de_passe_sudo(mot_de_passe: str) -> None:
    """Enregistre le mot de passe sudo saisi manuellement."""
    _MDP_SUDO["valeur"] = mot_de_passe
    _MDP_SUDO["origine"] = "saisi"
    _SEMIS_SUDO["bloque"] = False



def semer_mot_de_passe_sudo(mot_de_passe: str | None) -> bool:
    """Réutilise le mot de passe SSH comme mot de passe sudo (cas nominal).

    Sur une Ubuntu ordinaire, ce sont les deux mots de passe du MÊME compte :
    redemander le second alors que l'appli tient le premier en mémoire est une
    saisie pour rien. Aucun secret nouveau n'est stocké — c'est celui de la
    connexion, déjà là.

    Ne fait rien si un mot de passe sudo est déjà connu, si la connexion se
    fait par clé (aucun mot de passe SSH à réutiliser, donc `None`), ou si le
    serveur en a déjà refusé un (`bloquer_semis_sudo`). Retourne True si le mot
    de passe a bien été semé.
    """
    if not mot_de_passe or _SEMIS_SUDO["bloque"]:
        return False
    if _MDP_SUDO.get("valeur") is not None:
        return False
    _MDP_SUDO["valeur"] = mot_de_passe
    _MDP_SUDO["origine"] = "ssh"
    return True


def bloquer_semis_sudo() -> None:
    """Interdit de re-semer le mot de passe SSH jusqu'à la prochaine connexion.

    Appelée quand le serveur a refusé : sur ce serveur-là, sudo ne veut pas du
    mot de passe de connexion. Sans ce verrou, l'oubli automatique serait
    aussitôt suivi d'un nouveau semis du même mot de passe perdant.
    """
    _SEMIS_SUDO["bloque"] = True


def demander_mot_de_passe_sudo(parent, titre: str = "Mot de passe sudo") -> bool:
    """Saisie explicite du mot de passe sudo (Réglages, correction d'une faute).

    Le mot de passe remplace celui en mémoire : c'est le geste de rattrapage
    quand on s'est trompé en le tapant. Retourne False si l'utilisateur annule.
    Mémoire vive uniquement, comme partout ailleurs (voir `_MDP_SUDO`).
    """
    pwd, ok = QInputDialog.getText(
        parent, titre,
        "Mot de passe sudo du compte SSH (gardé en mémoire jusqu'à la "
        "déconnexion, jamais enregistré sur le disque) :",
        QLineEdit.Password,
    )
    if not ok:
        return False
    _MDP_SUDO["valeur"] = pwd
    _MDP_SUDO["origine"] = "saisi"
    return True


def sans_sudo(cmd: str) -> str:
    """Retire le `sudo` de tête. Sert au repli quand l'utilisateur refuse.

    Une campagne de vérifications ne doit pas s'arrêter parce qu'on n'a pas
    voulu donner le mot de passe : elle continue sans root, et les commandes
    concernées rendront « indéterminé » — ce que le moteur sait afficher.
    """
    return SUDO_RE.sub("", cmd or "", count=1).lstrip()


def amorcer_sudo(parent, commandes, ssh=None) -> bool:
    """Demande le mot de passe UNE fois avant une série de commandes.

    Sans cela, un audit de treize règles ouvrirait treize dialogues. Retourne
    False si l'utilisateur refuse : l'appelant enchaîne alors avec `sans_sudo`.

    Ne demande rien si aucune commande n'a besoin de root, si le compte est
    déjà root, ou si le mot de passe de la session est déjà connu.
    """
    if not any(SUDO_RE.match(c or "") for c in (commandes or ())):
        return True
    if ssh is not None and getattr(ssh, "est_root", None) is True:
        return True
    if _MDP_SUDO.get("valeur") is not None:
        return True
    pwd, ok = QInputDialog.getText(
        parent, "Mot de passe sudo",
        "Certaines vérifications ont besoin des droits root (journal du noyau, "
        "pare-feu, fichiers de Docker).\nMot de passe sudo, retenu jusqu'à la "
        "déconnexion :",
        QLineEdit.Password,
    )
    if not ok:
        return False
    _MDP_SUDO["valeur"] = pwd
    _MDP_SUDO["origine"] = "saisi"
    return True


def sudo_si_disponible(cmd: str, ssh=None) -> tuple[str | None, str | None]:
    """Comme `preparer_sudo`, mais n'ouvre JAMAIS de dialogue.

    Pour les LECTURES automatiques qui ont besoin de root (état fail2ban de la
    page Santé) : rafraîchir une page ne doit pas faire surgir une demande de
    mot de passe — c'est la règle arbitrée dans PLAN.md, et un dialogue modal
    ouvert tout seul bloquerait aussi bien l'utilisateur que `--fake --smoke`.

    Retourne `(None, None)` quand root serait nécessaire mais n'est pas
    disponible sans rien demander : à l'appelant d'afficher « indisponible »
    plutôt qu'un état faux. Dès que le mot de passe a été saisi une fois dans
    la session (geste explicite, bouton « Rafraîchir »), les rafraîchissements
    suivants passent tout seuls.
    """
    if SUDO_RE.match(cmd or "") is None:
        return cmd, None
    if ssh is not None and getattr(ssh, "est_root", None) is True:
        return cmd, None
    memorise = _MDP_SUDO.get("valeur")
    if memorise is None:
        return None, None
    return SUDO_RE.sub(r"\1 -S -p ''", cmd, count=1), memorise + "\n"


def preparer_sudo(parent, cmd: str, ssh=None,
                  entree_programme: str | None = None,
                  memoire: dict | None = None,
                  invite: str = "") -> tuple[str | None, str | None]:
    """Prépare l'exécution d'un éventuel `sudo` (mot de passe via l'entrée standard).

    Un seul endroit dans l'appli sait transformer `sudo …` en `sudo -S -p '' …`
    et fabriquer le stdin correspondant (console, mises à jour système, gestes
    du Dépannage et de l'Audit…).

    Retourne (commande à lancer, données stdin). `(None, None)` si l'utilisateur
    annule la saisie. Une commande sans `sudo` revient inchangée, avec `None` en
    entrée standard.

    `ssh` permet de sauter la demande quand le compte **est déjà root** : `sudo`
    reste dans la commande (c'est ce que `confirm_action` a montré, et sudo
    obéit sans rien demander à root), mais aucun mot de passe n'est réclamé.
    Si l'état est inconnu, on redemande : se tromper de ce côté-là ne coûte
    qu'une saisie inutile.

    `entree_programme` est l'entrée standard destinée **au programme lancé**, et
    non à sudo : la passphrase LUKS de la brique 10 (`cryptsetup --key-file=-`)
    est le cas type. Les deux secrets se suivent alors sur le même stdin, mot de
    passe sudo d'abord, puis un repère (`core.ssh.REPERE_FIN_SUDO`), puis
    l'entrée du programme ; le programme est lancé par un petit `sh` qui saute
    tout jusqu'au repère (`core.ssh.ENVELOPPE_ENTREE`). Ainsi, même quand sudo
    ne lit pas sa ligne (règle NOPASSWD, identifiants en cache), le mot de
    passe sudo n'arrive JAMAIS au programme — sans cela il devenait partie de
    la passphrase LUKS (relecture du 26/11/2026). Sur un compte root, sudo ne
    lit rien et `entree_programme` part seule, sans enveloppe. C'est la seule
    façon de donner root à une commande qui lit déjà un secret sur l'entrée
    standard (voir CLAUDE.md).

    Le mot de passe n'est JAMAIS mis en argument — il apparaîtrait dans `ps` et
    au journal. Il est demandé **une fois par session** et gardé en mémoire vive
    (voir `_MDP_SUDO`) : un audit qui enchaîne trois corrections ne le réclame
    pas trois fois.
    """
    if SUDO_RE.match(cmd) is None:
        return cmd, entree_programme
    if ssh is not None and getattr(ssh, "est_root", None) is True:
        return cmd, entree_programme
    # `-S` lit le mot de passe sur stdin, `-p ''` supprime l'invite affichée.
    run = SUDO_RE.sub(r"\1 -S -p ''", cmd, count=1)
    if entree_programme:
        # Deux secrets sur la même entrée : le programme ne lira que ce qui
        # suit le repère (voir la docstring et `core.ssh.ENVELOPPE_ENTREE`).
        run = SUDO_RE.sub(lambda m: f"{m.group(1)} -S -p '' {ENVELOPPE_ENTREE}",
                          cmd, count=1)
    # `memoire` : mot de passe d'un AUTRE serveur que la connexion principale
    # (second serveur du coffre hors-site, 20/12/2026), gardé dans un dict
    # fourni par l'appelant — jamais mélangé à celui du serveur principal.
    store = _MDP_SUDO if memoire is None else memoire
    memorise = store.get("valeur")
    if memorise is None:
        pwd, ok = QInputDialog.getText(
            parent, "Mot de passe sudo",
            invite or "Mot de passe sudo (retenu jusqu'à la déconnexion) :",
            QLineEdit.Password,
        )
        if not ok:
            return None, None
        store["valeur"] = memorise = pwd
        store["origine"] = "saisi"
    if entree_programme:
        return run, memorise + "\n" + REPERE_FIN_SUDO + "\n" + entree_programme
    return run, memorise + "\n"


class StreamConsole(QWidget):
    """Console monospace réutilisable pour un flux de commande.

    En-tête (libellé d'état + bouton Stop) au-dessus d'une zone de texte
    monospace en lecture seule, plafonnée à MAX_LINES lignes.

    Repliable sur demande (`activer_repli`) : seul l'en-tête reste, avec un aperçu
    de la dernière ligne reçue — la console tient alors sur une ligne tant que rien
    ne se passe. Les pages qui ne l'activent pas ne voient aucune différence.
    """

    stop_requested = Signal()
    # L'utilisateur a cliqué « Afficher / Masquer » : argument = état voulu (replié ?).
    bascule_demandee = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._running = False
        self._replie = False
        self._build()

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        header = QHBoxLayout()
        self._status = QLabel("Prêt")
        self._status.setStyleSheet(f"color:{COLORS['text_secondary']};")
        header.addWidget(self._status)
        # Aperçu de la dernière ligne, visible seulement quand la console est repliée.
        self._apercu = QLabel("")
        self._apercu.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._apercu.setStyleSheet(
            f"color:{COLORS['text_secondary']}; font-family:'Cascadia Mono','Consolas',monospace; "
            "font-size:12px; border:none; background:transparent;"
        )
        header.addWidget(self._apercu, 100)
        self._apercu.setVisible(False)
        header.addStretch(1)

        self._stop_btn = QPushButton("Stop")
        apply_button_style_to_widget(self._stop_btn, "danger")
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self.stop_requested.emit)
        header.addWidget(self._stop_btn)
        self._repli_btn = QPushButton("▾ Masquer")
        apply_button_style_to_widget(self._repli_btn, "secondary")
        self._repli_btn.clicked.connect(lambda: self.bascule_demandee.emit(not self._replie))
        header.addWidget(self._repli_btn)
        self._repli_btn.setVisible(False)
        layout.addLayout(header)

        self._view = QPlainTextEdit()
        self._view.setReadOnly(True)
        self._view.setMaximumBlockCount(MAX_LINES)
        self._view.setFont(POLICE_MONO)
        self._view.setStyleSheet(
            f"QPlainTextEdit {{ background:{COLORS['bg']}; "
            f"color:{COLORS['text_primary']}; border:1px solid {COLORS['border']}; "
            f"border-radius:6px; padding:6px; }}"
        )
        layout.addWidget(self._view, 1)

    # -------------------------------------------------------------- API
    def append_line(self, text: str) -> None:
        """Ajoute une ligne (le plafonnement des anciennes est automatique).

        Codes de terminal retirés : un QPlainTextEdit ne les rend pas.
        """
        from core.ssh import filtrer_ansi
        self._view.appendPlainText(filtrer_ansi(str(text)))
        self._maj_apercu()

    def append_lines(self, lines, follow_end: bool = True) -> None:
        """Ajoute plusieurs lignes en un rendu, avec défilement maîtrisé.

        Le regroupement évite qu'un flux très bavard provoque un recalcul du
        document Qt pour chaque ligne. Quand ``follow_end`` est faux, la
        position de lecture de l'utilisateur est conservée.
        """
        lines = list(lines)
        if not lines:
            return
        scrollbar = self._view.verticalScrollBar()
        previous = scrollbar.value()
        self._view.appendPlainText("\n".join(str(line) for line in lines))
        scrollbar.setValue(scrollbar.maximum() if follow_end else previous)
        self._maj_apercu()

    def append_prefixed_lines(self, lines, follow_end: bool = True) -> None:
        """Ajoute ``(préfixe, texte, couleur)`` en colorant chaque préfixe."""
        lines = list(lines)
        if not lines:
            return
        scrollbar = self._view.verticalScrollBar()
        previous = scrollbar.value()
        rendered = []
        for prefix, text, color in lines:
            safe_text = html.escape(str(text)).replace(" ", "&nbsp;").replace(
                "\t", "&nbsp;" * 4
            )
            if prefix:
                safe_prefix = html.escape(str(prefix)).replace(" ", "&nbsp;")
                safe_color = html.escape(str(color), quote=True)
                rendered.append(
                    f'<span style="color:{safe_color}; font-weight:600">'
                    f'{safe_prefix}</span> | {safe_text}'
                )
            else:
                rendered.append(safe_text)
        self._view.appendHtml("<br>".join(rendered))
        scrollbar.setValue(scrollbar.maximum() if follow_end else previous)
        self._maj_apercu()

    def set_stop_visible(self, visible: bool) -> None:
        """Affiche le Stop intégré ou laisse la page fournir son propre bouton."""
        self._stop_btn.setVisible(visible)

    def append_html(self, html_text: str) -> None:
        """Ajoute une ligne au format HTML (résumés colorés ✔/✖ des briques).

        Additif et sans effet de bord sur `append_line` : sert aux récapitulatifs
        par étape (couleurs `success_log` / `danger`).
        """
        self._view.appendHtml(html_text)
        self._maj_apercu()

    def replace_last_html(self, html_text: str) -> None:
        """Remplace la dernière ligne affichée (brique 23).

        Sert à recomposer une invite et sa réponse SUR LA MÊME LIGNE, pour
        relire l'échange comme dans un vrai terminal : « Continue? [Y/n] y ».
        """
        cursor = self._view.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.select(QTextCursor.BlockUnderCursor)
        cursor.removeSelectedText()
        self._view.appendHtml(html_text)
        self._maj_apercu()

    def clear(self) -> None:
        self._view.clear()
        self._maj_apercu()

    # ------------------------------------------------------------- repli
    def activer_repli(self) -> None:
        """Montre le bouton « Afficher / Masquer » (absent par défaut)."""
        self._repli_btn.setVisible(True)

    def set_repli_visible(self, visible: bool) -> None:
        """Masque le bouton sans désactiver la fonction (console placée ailleurs)."""
        self._repli_btn.setVisible(visible)

    def set_replie(self, replie: bool) -> None:
        """Replie (en-tête + aperçu) ou déplie la console. N'émet aucun signal."""
        self._replie = replie
        self._view.setVisible(not replie)
        self._apercu.setVisible(replie)
        self._repli_btn.setText("▴ Afficher" if replie else "▾ Masquer")
        self._maj_apercu()

    def est_replie(self) -> bool:
        return self._replie

    def _maj_apercu(self) -> None:
        """Dernière ligne reçue, tronquée à la largeur disponible. Rien à faire
        tant que la console est dépliée : la ligne se lit déjà dans la vue."""
        if not self._replie:
            return
        texte = self._view.document().lastBlock().text().strip()
        largeur = max(self._apercu.width(), 40)
        self._apercu.setText(
            self._apercu.fontMetrics().elidedText(texte, Qt.ElideRight, largeur)
        )
        self._apercu.setToolTip(texte)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._maj_apercu()

    def set_running(self, running: bool) -> None:
        """Active/désactive le bouton Stop et met à jour le libellé d'état."""
        self._running = running
        self._stop_btn.setEnabled(running)
        self._status.setText("En cours…" if running else "Terminé")
        color = COLORS["primary"] if running else COLORS["text_secondary"]
        self._status.setStyleSheet(f"color:{color};")

    def is_running(self) -> bool:
        return self._running


# ============================================================================
#                        MISE EN PAGE COMMUNE (brique 21)
# ============================================================================
# Jusqu'ici chaque page refaisait sa carte et son panneau repliable à la main :
# le style de `QFrame` est recopié trois fois dans `modules/securite.py`, et le
# couple bouton ▸/▾ + corps masqué existe en double dans `modules/restauration.py`
# et `modules/backups.py`. Les pages Postgres (21), Dépannage (31), Audit (32) et
# le panneau Clés SSH (33) en redemandent : on centralise ici.
#
# Volontairement PAS `common_styles.get_card_frame_style()` : cette fonction ne
# fixe que la police, pas la carte bordée que l'appli affiche réellement. Le style
# repris ci-dessous est celui déjà à l'écran (`card_bg` + bordure + rayon 8).

# Marges intérieures d'une carte, identiques partout.
_CARTE_MARGES = (16, 14, 16, 14)
_CARTE_ESPACEMENT = 12


def _appliquer_ombre_carte(cadre: QFrame) -> None:
    """Ombre portée très douce sous une carte (léger relief 2026).

    Sans effet si `OMBRES_CARTES` est faux. `QGraphicsDropShadowEffect` est du
    Qt pur — aucune dépendance — mais il remplace l'effet éventuel déjà posé sur
    le widget, ce qui est acceptable ici : une carte n'en porte pas d'autre.
    """
    if not OMBRES_CARTES:
        return
    ombre = QGraphicsDropShadowEffect(cadre)
    ombre.setBlurRadius(18)
    ombre.setXOffset(0)
    ombre.setYOffset(2)
    teinte = QColor(COLORS["text_light"])
    teinte.setAlpha(45)
    ombre.setColor(teinte)
    cadre.setGraphicsEffect(ombre)


def carte(titre: str = "") -> QFrame:
    """Crée une carte (cadre arrondi) avec son `QVBoxLayout` déjà posé.

    Le contenu s'ajoute par `carte.layout().addWidget(...)`.

    PIÈGE À CONNAÎTRE : `QLabel` hérite de `QFrame`, donc le sélecteur `QFrame`
    de la feuille de style ci-dessous donne aussi une bordure aux libellés
    enfants. Utiliser `texte_carte()` pour les créer — il pose le `border:none`
    qui va bien.

    Args:
        titre: si non vide, un intitulé en gras est ajouté en tête de la carte.
    """
    cadre = QFrame()
    # Sélecteur `QFrame` (et non `QFrame#carte`) conservé volontairement : le
    # code existant compte dessus (voir le piège documenté ci-dessus et
    # `texte_carte`). On ne touche ici qu'au rayon (jeton) et à l'ombre.
    cadre.setStyleSheet(
        f"QFrame {{ background:{COLORS['card_bg']}; border:1px solid "
        f"{COLORS['border']}; border-radius:{RADIUS}px; }}"
    )
    _appliquer_ombre_carte(cadre)
    boite = QVBoxLayout(cadre)
    boite.setContentsMargins(*_CARTE_MARGES)
    boite.setSpacing(_CARTE_ESPACEMENT)
    if titre:
        intitule = texte_carte(titre)
        intitule.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-weight:700; border:none;"
        )
        boite.addWidget(intitule)
    return cadre


def texte_carte(texte: str = "", secondaire: bool = False) -> QLabel:
    """Crée un libellé destiné à vivre DANS une carte.

    Retour à la ligne, texte sélectionnable (on doit pouvoir copier un chemin ou
    un nom de conteneur sans le retaper) et surtout `border:none`, sans quoi le
    sélecteur `QFrame` de la carte lui dessine un cadre.
    """
    label = QLabel(texte)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    couleur = COLORS["text_secondary"] if secondaire else COLORS["text_primary"]
    label.setStyleSheet(f"color:{couleur}; border:none;")
    return label


def poser_voile(widget: QWidget, message: str = "Non connecté au serveur") -> tuple[QWidget, QWidget]:
    """Superpose un voile gris translucide à `widget` (ex. un tableau qui devient
    trompeur une fois vidé — plutôt qu'une zone simplement vide).

    Retourne `(conteneur, voile)` : le conteneur remplace `widget` dans le layout
    appelant, `voile` s'active ensuite avec `.setVisible(...)` — aucun `resizeEvent`
    à maintenir, les deux widgets vivent dans la même cellule d'un `QGridLayout`
    et sont donc redimensionnés ensemble.

    Couleur dérivée de COLORS["text_light"] (déjà le gris discret de l'appli)
    plutôt qu'un gris en dur, pour rester cohérent entre thèmes clair/sombre.
    Un `QWidget` nu ne peint pas le fond de sa feuille de style sans
    `WA_StyledBackground` (même piège que le `segmentedSwitch` de
    `custom_widgets.py`) — d'où l'objectName ciblé par la QSS.
    """
    conteneur = QWidget()
    grille = QGridLayout(conteneur)
    grille.setContentsMargins(0, 0, 0, 0)
    grille.addWidget(widget, 0, 0)

    gris = QColor(COLORS["text_light"])
    voile = QWidget()
    voile.setObjectName("voileDeconnecte")
    voile.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    voile.setStyleSheet(
        f"#voileDeconnecte {{ background-color: rgba({gris.red()}, "
        f"{gris.green()}, {gris.blue()}, 210); }}"
    )
    boite = QVBoxLayout(voile)
    boite.setAlignment(Qt.AlignCenter)
    # border:none : sans lui, un `poser_voile` posé DANS une `carte()` hérite de
    # la bordure arrondie de celle-ci (QLabel est un QFrame — même piège que
    # documenté sur `carte()`, contré ici comme dans `texte_carte()`).
    label = QLabel(message)
    label.setStyleSheet(
        "color:white; font-size:16px; font-weight:600; "
        "background:transparent; border:none;"
    )
    boite.addWidget(label)
    grille.addWidget(voile, 0, 0)
    voile.hide()
    return conteneur, voile


class CarteRepliable(QWidget):
    """Carte précédée d'un bouton ▸/▾ qui la déplie.

    Reprend l'apparence du panneau pédagogique de la page Restauration, qui est
    celle que l'utilisateur connaît déjà. Le corps n'est pas détruit quand on
    replie : il est seulement masqué, donc l'état des widgets qu'il contient
    (sélection d'un tableau, texte saisi) survit au repli.

    Le titre est du **texte brut** : l'en-tête est un `QPushButton`, qui n'a
    jamais su rendre du HTML et afficherait les balises telles quelles. Pour
    montrer un verdict coloré devant le titre, passer par `niveau=` /
    `set_niveau()`, qui alimentent un `QLabel` riche placé avant le bouton.

    Usage :
        volet = CarteRepliable("Bases")
        volet.ajouter(mon_tableau)

        volet = CarteRepliable("Rotation des logs — à améliorer", niveau="probleme")

        volet = CarteRepliable("Commandes", indice="3 — sensible")
    """

    replie_change = Signal(bool)

    def __init__(self, titre: str, deplie: bool = False, niveau: str = "",
                 indice: str = "", parent=None):
        super().__init__(parent)
        self._titre = ""
        boite = QVBoxLayout(self)
        boite.setContentsMargins(0, 0, 0, 0)
        boite.setSpacing(6)

        # En-tête = pastille (texte riche) + bouton (texte brut). Les deux ne
        # peuvent pas être le même widget : un QPushButton ne colore pas une
        # partie de son libellé, et un QLabel ne se coche pas.
        entete = QHBoxLayout()
        entete.setContentsMargins(0, 0, 0, 0)
        entete.setSpacing(4)

        self._pastille = QLabel()
        self._pastille.setTextFormat(Qt.RichText)
        self._pastille.setStyleSheet("border:none; background:transparent;")
        self._pastille.setVisible(False)
        entete.addWidget(self._pastille)

        self._bouton = QPushButton()
        self._bouton.setCheckable(True)
        self._bouton.setCursor(Qt.PointingHandCursor)
        self._bouton.setStyleSheet(
            f"QPushButton {{ text-align:left; border:none; background:transparent; "
            f"color:{COLORS['primary']}; font-weight:600; font-size:14px; "
            f"padding:6px 4px; border-radius:{RADIUS_SM}px; }}"
            f"QPushButton:hover {{ background:{COLORS['bg_hover']}; }}"
        )
        self._bouton.toggled.connect(self._on_toggled)
        entete.addWidget(self._bouton, 1)

        # Indice : ce que contient la carte, lisible SANS la déplier — ex.
        # « 3 sections », « 3 — sensible ». Sans lui, un bandeau replié ne dit
        # rien de ce qu'il cache (page Installation, brique lisibilité,
        # 27/08/2026). Vide par défaut : les cartes existantes n'affichent rien.
        self._indice = QLabel()
        self._indice.setStyleSheet(f"color:{COLORS['text_light']}; font-size:12px;")
        self._indice.setVisible(False)
        entete.addWidget(self._indice)
        boite.addLayout(entete)

        self.set_indice(indice)

        self._corps = carte()
        boite.addWidget(self._corps)

        self.set_niveau(niveau)
        self.set_titre(titre)   # passe par la garde « texte brut »
        # setChecked(False) n'émet pas `toggled` : on pose l'état initial à la main.
        self._bouton.setChecked(deplie)
        self._on_toggled(deplie)

    # -------------------------------------------------------------- API
    def ajouter(self, widget: QWidget) -> None:
        """Ajoute un widget au corps de la carte."""
        self._corps.layout().addWidget(widget)

    def ajouter_layout(self, layout) -> None:
        """Ajoute une disposition (ligne de boutons…) au corps de la carte."""
        self._corps.layout().addLayout(layout)

    def corps(self) -> QVBoxLayout:
        """Disposition du corps, pour les cas que `ajouter*` ne couvre pas."""
        return self._corps.layout()

    def set_titre(self, titre: str) -> None:
        """Change l'intitulé, en **texte brut** (ex. y afficher un décompte).

        Une balise dans le titre lève : `QPushButton` ne rend pas le HTML, il
        l'affiche. Le défaut est purement visuel, donc invisible aux tests et
        aux relectures — le transformer en erreur franche le fait tomber dès le
        `--fake --smoke`, qui construit toutes les pages.
        """
        if _BALISE_RE.search(titre or ""):
            raise ValueError(
                "Le titre d'une CarteRepliable est du texte brut : un QPushButton "
                "afficherait la balise. Pour une pastille de verdict, utiliser "
                "set_niveau() ou l'argument niveau=."
            )
        self._titre = titre
        self._on_toggled(self._bouton.isChecked())

    def set_niveau(self, niveau: str) -> None:
        """Pastille de couleur devant le titre. Chaîne vide = aucune pastille."""
        self._pastille.setText(pastille(niveau) if niveau else "")
        self._pastille.setVisible(bool(niveau))

    def set_indice(self, indice: str) -> None:
        """Texte discret en bout d'en-tête. Chaîne vide = aucun indice affiché."""
        self._indice.setText(indice or "")
        self._indice.setVisible(bool(indice))

    def set_deplie(self, deplie: bool) -> None:
        self._bouton.setChecked(deplie)

    def est_deplie(self) -> bool:
        return self._bouton.isChecked()

    # ----------------------------------------------------------- interne
    def _on_toggled(self, deplie: bool) -> None:
        self._corps.setVisible(deplie)
        self._bouton.setText(("▾ " if deplie else "▸ ") + self._titre)
        self.replie_change.emit(deplie)


class BarreProgressionChapitres(QWidget):
    """Barre de progression découpée en segments (un par chapitre d'un parcours).

    Chaque segment a une largeur proportionnelle à son nombre d'étapes et se remplit
    au fur et à mesure ; au survol, une infobulle donne « Chapitre : fait/total ».
    Remplace la barre unique : elle dit AUSSI où sont les chapitres terminés.

    Écran d'étape refait le 24/12/2026 : un segment peut être marqué **courant**
    (4e valeur de `set_segments`, dessiné plus épais, liseré d'accent) et, avec
    `cliquable=True`, un clic sur un segment émet `chapitre_clique(rang)` — la
    page y mène à la première étape non faite du chapitre.
    """

    chapitre_clique = Signal(int)

    _HAUTEUR = 6
    _ECART = 3

    def __init__(self, parent=None, cliquable: bool = False):
        super().__init__(parent)
        # (titre, fait, total, courant)
        self._segments: list[tuple[str, int, int, bool]] = []
        self._rangs: list[int] = []    # rang d'origine de chaque segment gardé
        self._cliquable = cliquable
        # Cliquable : une zone de clic plus haute que le trait dessiné.
        self._epaisseur = self._HAUTEUR + 4 if cliquable else self._HAUTEUR
        self.setFixedHeight(self._epaisseur + 8 if cliquable else self._HAUTEUR)
        if cliquable:
            self.setCursor(Qt.PointingHandCursor)

    def set_segments(self, segments) -> None:
        """`segments` : (titre, fait, total) ou (titre, fait, total, courant)."""
        self._segments, self._rangs = [], []
        for rang, seg in enumerate(segments):
            titre, fait, total = seg[0], seg[1], seg[2]
            courant = bool(seg[3]) if len(seg) > 3 else False
            if total > 0:
                self._segments.append((titre, fait, total, courant))
                self._rangs.append(rang)
        self.update()

    def _rectangles(self) -> list[QRectF]:
        total = sum(s[2] for s in self._segments)
        if not total:
            return []
        libre = max(1.0, self.width() - self._ECART * (len(self._segments) - 1))
        haut = (self.height() - self._epaisseur) / 2
        rects, x = [], 0.0
        for seg in self._segments:
            largeur = libre * seg[2] / total
            rects.append(QRectF(x, haut, largeur, self._epaisseur))
            x += largeur + self._ECART
        return rects

    def paintEvent(self, _event) -> None:
        peintre = QPainter(self)
        peintre.setRenderHint(QPainter.Antialiasing)
        for (_t, fait, n, courant), rect in zip(self._segments, self._rectangles()):
            # Segment non courant : trait plus fin, centré dans la même bande.
            if self._cliquable and not courant:
                rect = rect.adjusted(0, 2, 0, -2)
            rayon = rect.height() / 2
            peintre.setPen(Qt.NoPen)
            peintre.setBrush(QColor(COLORS["primary_soft"] if courant else COLORS["border"]))
            peintre.drawRoundedRect(rect, rayon, rayon)
            if fait:
                rempli = QRectF(rect)
                rempli.setWidth(max(rect.height(), rect.width() * min(fait, n) / n))
                peintre.setBrush(QColor(COLORS["success"]))
                peintre.drawRoundedRect(rempli, rayon, rayon)
            if courant:
                peintre.setPen(QPen(QColor(COLORS["primary"]), 1.5))
                peintre.setBrush(Qt.NoBrush)
                peintre.drawRoundedRect(rect.adjusted(0.75, 0.75, -0.75, -0.75), rayon, rayon)
        peintre.end()

    def _rang_sous(self, x: float) -> int:
        for rang, rect in zip(self._rangs, self._rectangles()):
            if rect.left() <= x <= rect.right() + self._ECART:
                return rang
        return -1

    def mousePressEvent(self, evenement) -> None:
        if self._cliquable and evenement.button() == Qt.LeftButton:
            rang = self._rang_sous(evenement.position().x())
            if rang >= 0:
                self.chapitre_clique.emit(rang)
                return
        super().mousePressEvent(evenement)

    def event(self, evenement) -> bool:
        if evenement.type() == QEvent.ToolTip:
            x = evenement.pos().x()
            for (titre, fait, n, _c), rect in zip(self._segments, self._rectangles()):
                if rect.left() <= x <= rect.right() + self._ECART:
                    suite = " — cliquer pour y aller" if self._cliquable else ""
                    QToolTip.showText(
                        evenement.globalPos(),
                        f"{titre or 'Début du parcours'} : {fait}/{n}{suite}", self,
                    )
                    return True
            QToolTip.hideText()
            return True
        return super().event(evenement)


class BlocFiche(QLabel):
    """Bloc de texte pédagogique, masqué par défaut, déplié par un bouton « ? ».

    Le texte est du markdown : c'est le format dans lequel les fiches sont
    rédigées (`postgres_fiches.py`, `diagnostics.py`…). Ce composant n'embarque
    AUCUN contenu — il le reçoit. La règle de la brique 21 est que le contenu
    pédagogique est de la donnée, jamais du texte noyé dans un widget.
    """

    def __init__(self, texte: str = "", parent=None):
        super().__init__(parent)
        self.setTextFormat(Qt.RichText)
        self.setWordWrap(True)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.setStyleSheet(
            f"background:{COLORS['bg_alt']}; color:{COLORS['text_secondary']}; "
            f"border:1px solid {COLORS['border']}; border-radius:6px; padding:8px;"
        )
        self.setVisible(False)
        self.set_fiche(texte)

    def set_fiche(self, texte: str) -> None:
        """Remplace le contenu de la fiche (sans changer sa visibilité)."""
        self.setText(render_markdown(texte or ""))


def bouton_fiche(bloc: BlocFiche, info_bulle: str = "") -> QPushButton:
    """Petit bouton « ? » qui déplie/replie la fiche passée en argument.

    Convention de la brique 21 : toute action qui modifie quelque chose porte, à
    côté d'elle, le bouton qui explique POURQUOI on la ferait.
    """
    bouton = QPushButton("?")
    bouton.setCheckable(True)
    bouton.setFixedWidth(28)
    bouton.setCursor(Qt.PointingHandCursor)
    bouton.setToolTip(info_bulle or "Afficher l'explication")
    apply_button_style_to_widget(bouton, "secondary")
    bouton.toggled.connect(bloc.setVisible)
    return bouton


# ============================================================================
#              CODE COULEUR ET VERDICTS PARTAGÉS (briques 31/32)
# ============================================================================
# Trois composants extraits de code déjà écrit — c'est le lot F de la brique 31,
# dont la 32 se sert tel quel :
#   * `pastille` était privée dans `ui/main_window.py` (bloc « Derniers
#     événements ») ;
#   * `BandeauVerdict` généralise `_afficher_verdict` de `modules/restauration.py` ;
#   * `bouton_copier` extrait le motif presse-papiers du dialogue de
#     `confirm_action` ci-dessus, qui l'utilise désormais lui aussi.
#
# PIÈGE VÉRIFIÉ DANS CE PROJET : pour du TEXTE coloré, c'est `success_log` et
# non `success` — le vert pastel des boutons est illisible sur fond blanc (voir
# `modules/sante.py`). Et comme `QLabel` hérite de `QFrame`, tout libellé posé
# dans une carte a besoin de `border:none` (c'est ce que fait `texte_carte`).

# Les trois niveaux de la brique 24, et rien d'autre. Un quatrième (ambre
# « avertissement ») est explicitement refusé : trois couleurs se lisent d'un
# coup d'œil, quatre se discutent à chaque appel.
NIVEAU_COLORS = {
    "info": COLORS["text_secondary"],
    "reussite": COLORS["success_log"],
    "probleme": COLORS["danger"],
}

# Niveaux « GUSH » historiques du verdict de la page Restauration. Conservés
# pour que `BandeauVerdict` accepte les deux vocabulaires sans que la brique 20
# ait à être réécrite.
_VERDICT_COLORS = {
    "ok": COLORS["success"],
    "warning": COLORS["warning"],
    "danger": COLORS["danger"],
    **NIVEAU_COLORS,
}

# Fond doux associé à chaque couleur d'état (bandeau de verdict).
_FONDS_DOUX = {
    COLORS["success"]: COLORS["success_soft"],
    COLORS["success_log"]: COLORS["success_soft"],
    COLORS["warning"]: COLORS["warning_soft"],
    COLORS["danger"]: COLORS["danger_soft"],
}


def pastille(niveau: str) -> str:
    """Pastille ronde colorée du niveau, en HTML (rendu dans un QLabel riche).

    `niveau` ∈ `info` / `reussite` / `probleme` (brique 24). Un niveau inconnu
    retombe sur le gris : une pastille de couleur inattendue vaudrait mieux que
    rien, mais une pastille FAUSSE vaudrait moins.
    """
    couleur = NIVEAU_COLORS.get(niveau, COLORS["text_secondary"])
    return f"<span style='color:{couleur};'>&#9679;</span>"


class BandeauVerdict(QLabel):
    """Bandeau de conclusion encadré, coloré par le niveau. Masqué par défaut.

    Généralisation de `_afficher_verdict` de `modules/restauration.py` : même
    apparence (fond `bg_alt`, bordure épaisse de la couleur du niveau), même
    règle — le bandeau ne s'affiche QUE lorsqu'il y a quelque chose à conclure.
    Un bandeau vide en permanence apprendrait à l'œil à ne plus le voir.

    Accepte les deux vocabulaires de niveau : `ok`/`warning`/`danger` (brique 20)
    et `info`/`reussite`/`probleme` (brique 24).
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWordWrap(True)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.setVisible(False)

    def afficher(self, niveau: str, lignes) -> None:
        """Affiche le verdict. `lignes` : une chaîne ou une liste de chaînes."""
        if isinstance(lignes, str):
            lignes = [lignes]
        couleur = _VERDICT_COLORS.get(niveau, COLORS["text_secondary"])
        # Fond teinté doux du niveau + liseré gauche coloré (encart « callout »
        # actuel) au lieu d'un cadre épais de 2 px tout autour.
        fond = _FONDS_DOUX.get(couleur, COLORS["bg_alt"])
        self.setText("\n".join(str(ligne) for ligne in lignes))
        self.setStyleSheet(
            f"background:{fond}; color:{COLORS['text_primary']}; "
            f"border:1px solid {COLORS['border']}; border-left:{LISERE}px solid {couleur}; "
            f"border-radius:{RADIUS_SM}px; padding:10px 12px;"
        )
        self.setVisible(True)

    def masquer(self) -> None:
        """Cache le bandeau et oublie son contenu (relance d'un diagnostic)."""
        self.setText("")
        self.setVisible(False)

class BandeauEtat(QFrame):
    """En-tête d'état avec actions : une phrase, ses détails, des boutons à droite.

    Même famille que `BandeauVerdict` (liseré gauche coloré par le niveau, mêmes
    couleurs `_VERDICT_COLORS`), mais toujours visible et capable de porter des
    boutons : c'est l'en-tête d'un onglet (page Mises à jour). Niveau vide →
    liseré neutre (rien de connu, ou rien à signaler).
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("bandeauEtat")
        rangee = QHBoxLayout(self)
        rangee.setContentsMargins(GAP_MD + LISERE, GAP_MD, GAP_MD, GAP_MD)
        rangee.setSpacing(GAP_MD)
        self._textes = QVBoxLayout()
        self._textes.setSpacing(PAD_XS)
        self.resume = self._label()
        self.resume.setStyleSheet(
            f"font-size:{FONT_PT_MOYEN}px; font-weight:600; border:none; "
            "background:transparent;"
        )
        self._textes.addWidget(self.resume)
        rangee.addLayout(self._textes, 1)
        self._boutons = QHBoxLayout()
        self._boutons.setSpacing(GAP_SM)
        rangee.addLayout(self._boutons)
        self.definir_niveau("")

    @staticmethod
    def _label() -> QLabel:
        lab = QLabel()
        lab.setTextFormat(Qt.RichText)
        lab.setWordWrap(True)
        lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
        return lab

    def ajouter_detail(self) -> QLabel:
        """Ligne de détail sous la phrase (couleur réglable par l'appelant)."""
        lab = self._label()
        lab.setStyleSheet(f"color:{COLORS['text_secondary']}; border:none;")
        self._textes.addWidget(lab)
        return lab

    def ajouter_bouton(self, bouton) -> None:
        self._boutons.addWidget(bouton, 0, Qt.AlignVCenter)

    def definir_niveau(self, niveau: str) -> None:
        """`ok` / `warning` / `danger` (ou `reussite` / `probleme`) ; vide = neutre."""
        couleur = _VERDICT_COLORS.get(niveau, COLORS["border"]) if niveau else COLORS["border"]
        self.setStyleSheet(
            f"QFrame#bandeauEtat {{ background:{COLORS['card_bg']}; "
            f"border:1px solid {COLORS['border']}; border-left:{LISERE}px solid {couleur}; "
            f"border-radius:{RADIUS}px; }}"
        )


def bouton_copier(fournisseur, libelle: str = "Copier",
                  info_bulle: str = "") -> QPushButton:
    """Bouton « Copier » qui met dans le presse-papiers ce que rend `fournisseur`.

    `fournisseur` est appelé AU MOMENT DU CLIC, pas à la construction : le
    rapport d'un diagnostic n'existe pas encore quand le bouton est posé, et
    capturer un texte figé donnerait un presse-papiers périmé.

    Le libellé bascule en « Copié ✓ » pendant 1,2 s — un retour visuel est
    indispensable, rien d'autre à l'écran ne prouve que le clic a fonctionné.
    """
    bouton = QPushButton(libelle)
    apply_button_style_to_widget(bouton, "secondary")
    if info_bulle:
        bouton.setToolTip(info_bulle)

    def copier():
        try:
            texte = fournisseur() or ""
        except Exception:  # noqa: BLE001 — un bouton ne fait jamais tomber la page
            texte = ""
        QApplication.clipboard().setText(str(texte))
        bouton.setText("Copié ✓")
        QTimer.singleShot(1200, lambda: bouton.setText(libelle))

    bouton.clicked.connect(copier)
    return bouton


class DynamicTabWidget(QTabWidget):
    """QTabWidget dont le minimumSizeHint/sizeHint ne dépendent que de l'onglet actif.

    Un `QTabWidget` classique retourne le *maximum* des tailles minimales de
    TOUS ses onglets, même ceux masqués — même défaut que `QStackedWidget`
    (voir `_DynamicStack` dans `ui/main_window.py`, brique de la page
    principale). Dans une page composite à onglets (`apps.py`, `sauvegardes.py`),
    l'onglet le plus lourd (ex. Nextcloud) imposait alors sa largeur même en
    regardant l'onglet le plus léger — et empêchait la fenêtre de rétrécir sous
    un écran de portable (constaté le 17/08/2026, même famille de bug que
    l'Accueil et Installation).

    Si l'appelant masque la barre native (`tabBar().hide()` — pour la remplacer
    par un `SegmentedSwitch` externe), la taille de cette barre n'est plus
    comptée : sinon la page réserverait une bande vide fantôme, à la place
    exacte d'une barre qui ne s'affiche plus.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        # Barre qui ignore la molette (31/12/2026) : ces pages défilent, et la
        # barre native changeait d'onglet quand le curseur passait dessus.
        # Posée avant tout addTab, comme l'exige Qt.
        self.setTabBar(SafeTabBar(self))
        self.currentChanged.connect(lambda _idx: self.updateGeometry())

    def _taille(self, hint_page: QSize, hint_barre: QSize) -> QSize:
        marge = 2 * self.style().pixelMetric(QStyle.PM_DefaultFrameWidth, widget=self)
        return QSize(
            max(hint_page.width(), hint_barre.width()) + marge,
            hint_page.height() + hint_barre.height() + marge,
        )

    def _hint_barre(self, minimum: bool) -> QSize:
        if self.tabBar().isHidden():
            return QSize(0, 0)
        return self.tabBar().minimumSizeHint() if minimum else self.tabBar().sizeHint()

    def minimumSizeHint(self):
        w = self.currentWidget()
        if w is None:
            return super().minimumSizeHint()
        # minimumSizeHint (pas sizeHint) de la barre d'onglets : avec plusieurs
        # onglets à libellé long (« Planning »…), la largeur
        # PLEINE de la barre dépassait 800 px. Sa largeur minimale, elle,
        # respecte les boutons de défilement ◀▶ que Qt affiche déjà tout seul
        # quand la barre ne tient pas — c'est ce qu'on veut ici.
        return self._taille(w.minimumSizeHint(), self._hint_barre(minimum=True))

    def sizeHint(self):
        w = self.currentWidget()
        if w is None:
            return super().sizeHint()
        return self._taille(w.sizeHint(), self._hint_barre(minimum=False))


class DynamicStackedWidget(QStackedWidget):
    """Pile dont les dimensions suggerees suivent seulement la page visible.

    Qt calcule normalement celles d'un ``QStackedWidget`` avec la plus grande
    de toutes ses pages. Une grande page cachee ne doit pas etirer les autres.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.currentChanged.connect(lambda _idx: self.updateGeometry())

    def minimumSizeHint(self):
        widget = self.currentWidget()
        return widget.minimumSizeHint() if widget is not None else super().minimumSizeHint()

    def sizeHint(self):
        widget = self.currentWidget()
        return widget.sizeHint() if widget is not None else super().sizeHint()


class FlowLayout(QLayout):
    """Enchaîne ses widgets horizontalement et passe à la ligne s'ils ne tiennent
    plus dans la largeur réellement disponible (au lieu d'une grille à nombre de
    colonnes figé, qui tronque ou déborde sous cette largeur — constaté sur les
    barres d'actions de l'Accueil, Installation, App' et Sauvegardes).

    Recette standard de Qt (Flow Layout Example), adaptée en français : pas de
    minimumSize sur la largeur (elle peut descendre à celle du plus large
    widget), la hauteur suit `heightForWidth` puisque le nombre de lignes en
    dépend.
    """

    def __init__(self, parent=None, marge: int = 0, espacement: int = 8,
                 centrer: bool = True):
        super().__init__(parent)
        if parent is not None:
            self.setContentsMargins(marge, marge, marge, marge)
        self.setSpacing(espacement)
        self._items: list = []
        # Centrage vertical dans la ligne : un libellé (« Source ») s'aligne
        # sur le milieu de la liste déroulante voisine au lieu de son haut.
        # À désactiver pour des cartes de hauteurs différentes (alignées en haut).
        self._centrer = centrer

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientations(Qt.Orientation(0))

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arranger(QRect(0, 0, width, 0), test_seul=True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arranger(rect, test_seul=False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        taille = QSize()
        for item in self._items:
            taille = taille.expandedTo(item.minimumSize())
        marges = self.contentsMargins()
        taille += QSize(
            marges.left() + marges.right(), marges.top() + marges.bottom()
        )
        return taille

    def _arranger(self, rect: QRect, test_seul: bool) -> int:
        marges = self.contentsMargins()
        effectif = rect.adjusted(
            marges.left(), marges.top(), -marges.right(), -marges.bottom()
        )
        x, y = effectif.x(), effectif.y()
        hauteur_ligne = 0
        espacement = self.spacing()
        ligne: list = []  # (item, x, taille) de la ligne en cours

        def poser_ligne():
            # Placement différé : la hauteur de la ligne n'est connue qu'à sa fin.
            if test_seul:
                return
            for item_l, x_l, taille_l in ligne:
                decalage = (hauteur_ligne - taille_l.height()) // 2 if self._centrer else 0
                item_l.setGeometry(QRect(QPoint(x_l, y + decalage), taille_l))

        for item in self._items:
            widget = item.widget()
            if widget is not None and not widget.isVisibleTo(widget.parentWidget()):
                continue
            taille = item.sizeHint()
            prochain_x = x + taille.width() + espacement
            if prochain_x - espacement > effectif.right() + 1 and hauteur_ligne > 0:
                poser_ligne()
                ligne = []
                x = effectif.x()
                y += hauteur_ligne + espacement
                prochain_x = x + taille.width() + espacement
                hauteur_ligne = 0

            ligne.append((item, x, taille))
            x = prochain_x
            hauteur_ligne = max(hauteur_ligne, taille.height())
        poser_ligne()

        return y + hauteur_ligne - rect.y() + marges.bottom()


class ZoneDefilante(QScrollArea):
    """Zone défilante des pages : défile en HAUTEUR, jamais en largeur.

    Remplace les `QScrollArea` écrits à la main page par page (réglages
    différents d'une page à l'autre : cadre, barre horizontale, fond). Le
    contenu épouse la largeur visible ; c'est à lui de s'y adapter
    (`ColonnesAdaptatives`, `FlowLayout`, labels `setWordWrap`). La barre
    horizontale reste un filet de sécurité, pas un confort : si elle apparaît,
    `contenu_depasse()` le dit, et le garde-fou de `tests/test_responsive_ui.py`
    échoue.

    Usage :
        zone = ZoneDefilante()
        layout = zone.nouveau_contenu(marges=(20, 8, 20, 16), espacement=10)
        layout.addWidget(...)
        enveloppe.addWidget(zone)
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        # Le thème pose une bordure sur QScrollArea : on la retire aussi en QSS.
        self.setStyleSheet("QScrollArea { border:none; }")

    def nouveau_contenu(self, marges=(0, 0, 0, 0), espacement: int = 10) -> QVBoxLayout:
        """Pose un widget de contenu et renvoie son `QVBoxLayout` à remplir."""
        contenu = QWidget()
        self.setWidget(contenu)
        layout = QVBoxLayout(contenu)
        layout.setContentsMargins(*marges)
        layout.setSpacing(espacement)
        return layout

    def contenu_depasse(self) -> bool:
        """Vrai si le contenu réclame plus de largeur que la zone visible."""
        contenu = self.widget()
        if contenu is None:
            return False
        return contenu.minimumSizeHint().width() > self.viewport().width()


def hauteur_selon_lignes(arbre, lignes_max: int = 10, lignes_min: int = 3) -> None:
    """Donne à un tableau plat la hauteur de ses lignes, bornée à `lignes_max`.

    La hauteur est FIXÉE : la taille préférée d'un `QTreeWidget` (≈ 190 px)
    laisserait sinon un grand vide sous une ou deux lignes.

    Dans une page qui défile, un tableau à hauteur fixe défile LUI AUSSI : deux
    barres verticales l'une dans l'autre, et la molette « s'accroche » au
    tableau. Ici il montre toutes ses lignes jusqu'à `lignes_max` ; au-delà
    seulement, il défile (une longue liste de paquets, par exemple). À rappeler
    après chaque remplissage.
    """
    lignes = min(max(arbre.topLevelItemCount(), lignes_min), lignes_max)
    hauteur_ligne = arbre.sizeHintForRow(0) if arbre.topLevelItemCount() else -1
    if hauteur_ligne <= 0:
        hauteur_ligne = 28
    entete = 0 if arbre.isHeaderHidden() else max(arbre.header().height(), 28)
    arbre.setFixedHeight(
        entete + lignes * hauteur_ligne + 2 * arbre.frameWidth() + 4
    )


class HauteurListeAuContenu(QObject):
    """Garde une `QListWidget` à la hauteur de tous ses éléments (libellés à la
    ligne compris), pour qu'elle ne défile pas dans une page qui défile déjà.

    Se recale à chaque redimensionnement : la hauteur d'un élément dépend de la
    largeur à laquelle son texte passe à la ligne. Pour une courte liste fixe
    (symptômes, domaines) ; une liste longue garde son propre défilement.
    """

    def __init__(self, liste):
        super().__init__(liste)
        self._liste = liste
        liste.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        liste.installEventFilter(self)
        self.appliquer()

    def appliquer(self) -> None:
        liste = self._liste
        hauteur = sum(max(liste.sizeHintForRow(i), 0) for i in range(liste.count()))
        hauteur += 2 * liste.frameWidth() + 4
        if liste.height() != hauteur or liste.minimumHeight() != hauteur:
            liste.setFixedHeight(hauteur)

    def eventFilter(self, objet, evenement):
        if objet is self._liste and evenement.type() == QEvent.Resize:
            self.appliquer()
        return False


class ColonnesSecondaires(QObject):
    """Masque les colonnes d'un tableau quand sa largeur ne suffit plus.

    `seuils` associe un numéro de colonne à la largeur du tableau SOUS laquelle
    elle disparaît (Image, Uptime… : ce qu'on lit en second). Un tableau à huit
    colonnes dans un panneau de 500 px défilait en largeur ; il garde ainsi les
    colonnes qui comptent. S'attache au tableau (il en devient le parent) et se
    réapplique à chaque redimensionnement : rien à rappeler.
    """

    def __init__(self, arbre, seuils: dict[int, int]):
        super().__init__(arbre)
        self._arbre = arbre
        self._seuils = dict(seuils)
        arbre.installEventFilter(self)
        self.appliquer()

    def appliquer(self) -> None:
        largeur = self._arbre.width()
        for colonne, seuil in self._seuils.items():
            self._arbre.setColumnHidden(colonne, largeur < seuil)

    def eventFilter(self, objet, evenement):
        if objet is self._arbre and evenement.type() == QEvent.Resize:
            self.appliquer()
        return False


class ColonnesAdaptatives(QWidget):
    """Panneaux côte à côte, qui s'empilent quand la largeur ne suffit plus.

    Remplace un `QHBoxLayout` de panneaux : celui-ci additionne leurs largeurs
    minimales et impose la somme à toute la page, qui défile alors en largeur
    (page Sauvegardes, constaté sur un écran de 11 pouces). Ici le seuil n'est
    pas un nombre magique : on passe en colonne unique dès que la largeur
    disponible est inférieure à la somme des largeurs minimales des panneaux.

    `hauteur_min` ne vaut qu'en mode côte à côte (pour que les panneaux ne
    soient pas écrasés dans un onglet court) ; empilés, ils gardent leur
    hauteur naturelle.
    """

    def __init__(self, espacement: int = 10, hauteur_min: int = 0, parent=None):
        super().__init__(parent)
        self._boite = QBoxLayout(QBoxLayout.LeftToRight, self)
        self._boite.setContentsMargins(0, 0, 0, 0)
        self._boite.setSpacing(espacement)
        # Sans cela le layout fixe la largeur minimale du widget à la somme des
        # panneaux, et la pile ne pourrait jamais descendre en dessous.
        self._boite.setSizeConstraint(QLayout.SetNoConstraint)
        self._hauteur_min = hauteur_min
        self._etirements: list[int] = []
        self._cote_a_cote = True

    def ajouter(self, widget: QWidget, etirement: int = 1) -> None:
        self._etirements.append(etirement)
        self._boite.addWidget(widget, etirement)

    def cote_a_cote(self) -> bool:
        return self._cote_a_cote

    def _panneaux(self) -> list[QWidget]:
        return [
            self._boite.itemAt(i).widget()
            for i in range(self._boite.count())
            if self._boite.itemAt(i).widget() is not None
            and not self._boite.itemAt(i).widget().isHidden()
        ]

    @staticmethod
    def _largeur_min(panneau: QWidget) -> int:
        """Largeur minimale réelle : un `setMinimumWidth` explicite n'entre pas
        dans `minimumSizeHint()`."""
        return max(panneau.minimumWidth(), panneau.minimumSizeHint().width(), 0)

    def _largeur_requise(self) -> int:
        panneaux = self._panneaux()
        return (
            sum(self._largeur_min(p) for p in panneaux)
            + self._boite.spacing() * max(0, len(panneaux) - 1)
        )

    def _ajuster(self) -> None:
        cote_a_cote = self.width() >= self._largeur_requise()
        if cote_a_cote == self._cote_a_cote:
            return
        self._cote_a_cote = cote_a_cote
        self._boite.setDirection(
            QBoxLayout.LeftToRight if cote_a_cote else QBoxLayout.TopToBottom
        )
        # Empilés, un coefficient d'étirement se lirait comme une part de HAUTEUR.
        for i, etirement in enumerate(self._etirements):
            self._boite.setStretch(i, etirement if cote_a_cote else 0)
        self.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._ajuster()

    def showEvent(self, event):
        super().showEvent(event)
        self._ajuster()

    def minimumSizeHint(self) -> QSize:
        largeur = max((self._largeur_min(p) for p in self._panneaux()), default=0)
        hauteur = self._boite.minimumSize().height()
        if self._cote_a_cote:
            hauteur = max(hauteur, self._hauteur_min)
        return QSize(largeur, hauteur)


# Couleurs de niveau ok/warning/danger pour une VALEUR affichée en tuile —
# distinct de `NIVEAU_COLORS` (info/reussite/probleme, brique 24) : une mesure
# instantanée (charge, température) n'est pas un événement historisé.
_NIVEAU_MESURE_COLOR = {
    "ok": COLORS["success_log"],
    "warning": COLORS["warning"],
    "danger": COLORS["danger"],
}


class TuileMesure(QFrame):
    """Petite tuile compacte (icône + libellé + valeur), pour une rangée de
    mesures ponctuelles au-dessus d'un contenu principal.

    Pensée pour vivre dans une `FlowLayout` : largeur minimale fixe, les
    tuiles s'enchaînent puis passent à la ligne selon la largeur réellement
    disponible — responsive sans grille à colonnes figées.
    """

    LARGEUR_MIN = 168

    def __init__(self, emoji: str, titre: str, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(self.LARGEUR_MIN)
        self.setStyleSheet(
            f"QFrame {{ background:{COLORS['card_bg']}; border:1px solid "
            f"{COLORS['border']}; border-radius:{RADIUS}px; }}"
        )
        _appliquer_ombre_carte(self)

        v = QVBoxLayout(self)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(2)

        haut = QHBoxLayout()
        haut.setSpacing(6)
        if emoji:  # emoji facultatif : le tableau de bord n'en met plus
            icone_lbl = QLabel(emoji)
            icone_lbl.setStyleSheet("border:none; font-size:15px;")
            haut.addWidget(icone_lbl)
        titre_lbl = QLabel(titre)
        titre_lbl.setStyleSheet(f"color:{COLORS['text_secondary']}; border:none; font-size:12px;")
        haut.addWidget(titre_lbl)
        haut.addStretch(1)
        v.addLayout(haut)

        self._valeur = QLabel("—")
        self._valeur.setStyleSheet(
            f"color:{COLORS['text_primary']}; border:none; "
            f"font-size:{FONT_PT_KPI}px; font-weight:600;"
        )
        v.addWidget(self._valeur)

        self._detail = QLabel("")
        self._detail.setWordWrap(True)
        self._detail.setStyleSheet(f"color:{COLORS['text_secondary']}; border:none; font-size:11px;")
        v.addWidget(self._detail)

    def definir(self, valeur: str, detail: str = "", niveau: str = "") -> None:
        """Met à jour la tuile. `niveau` ∈ '' / 'ok' / 'warning' / 'danger'."""
        couleur = _NIVEAU_MESURE_COLOR.get(niveau, COLORS["text_primary"])
        self._valeur.setStyleSheet(
            f"color:{couleur}; border:none; font-size:{FONT_PT_KPI}px; font-weight:600;"
        )
        self._valeur.setText(valeur)
        self._detail.setText(detail)


def _chemin_lisse(points: list[tuple[float, float]]) -> QPainterPath:
    """Relie des points par des courbes de Bézier cubiques lissées.

    Une ligne brisée point à point (`lineTo`) fait ressembler une mesure
    bruitée à une chaîne de montagnes dentelée ; cette version passe par
    chaque point mais arrondit les coudes.

    Lissage monotone (18/12/2026, constaté par Yannis : un « crochet » qui
    revenait en arrière sur la charge) : l'ancienne Catmull-Rom supposait des
    points à intervalles réguliers ; après un écart de 159 s suivi d'un écart
    de 3 s, ses points de contrôle débordaient et la courbe reculait dans le
    temps. Ici, les points de contrôle restent entre les deux abscisses (le
    tracé avance toujours vers la droite) et les pentes de `pentes_monotones`
    empêchent de dépasser les valeurs mesurées. Attention : en mode miroir,
    l'axe des y écran est inversé, ce qui ne change rien à la monotonie.
    """
    chemin = QPainterPath()
    if not points:
        return chemin
    chemin.moveTo(*points[0])
    if len(points) == 1:
        return chemin
    pentes = pentes_monotones(points)
    for i in range(len(points) - 1):
        (x1, y1), (x2, y2) = points[i], points[i + 1]
        tiers = (x2 - x1) / 3
        if tiers <= 0:
            chemin.lineTo(x2, y2)
            continue
        chemin.cubicTo(
            x1 + tiers, y1 + pentes[i] * tiers,
            x2 - tiers, y2 - pentes[i + 1] * tiers,
            x2, y2,
        )
    return chemin


# ============================================================================
#         AXE DE TEMPS DES COURBES (logique pure, testée sans Qt)
# ============================================================================
# Paliers « ronds » pour l'écart entre deux graduations horaires — jamais un
# nombre de secondes arbitraire, toujours une durée qui se lit d'un coup d'œil.
_PALIERS_HORAIRES = (
    60, 300, 600, 900, 1800, 3600, 2 * 3600, 3 * 3600, 6 * 3600,
    12 * 3600, 24 * 3600, 2 * 24 * 3600, 3 * 24 * 3600,
)


def _pas_horaire_lisible(span_secondes: float) -> int:
    """Écart « rond » (secondes) visant environ 5 graduations sur la fenêtre."""
    if span_secondes <= 0:
        return _PALIERS_HORAIRES[0]
    cible = span_secondes / 5
    for palier in _PALIERS_HORAIRES:
        if palier >= cible:
            return palier
    return _PALIERS_HORAIRES[-1]


def _parser_horodatages(horodatages) -> list[datetime] | None:
    """Chaînes `FORMAT_HORODATAGE` → `datetime`, ou `None` si une seule est
    invalide — l'appelant retombe alors sur l'ancien espacement par index
    plutôt que d'échouer."""
    if not horodatages:
        return None
    resultat = []
    for h in horodatages:
        try:
            resultat.append(datetime.strptime(h, FORMAT_HORODATAGE))
        except (TypeError, ValueError):
            return None
    return resultat


# Nombre d'écarts pris de chaque côté pour juger si un écart est un trou.
_VOISINS_TROU = 10


def _segments_sans_trou(horodatages: list[datetime]) -> list[tuple[int, int]]:
    """Découpe une série en tranches d'indices `[debut, fin)` contiguës dans le
    temps : la courbe ne doit pas relier deux points séparés par un trou de
    mesure (appli fermée, page masquée) comme si de rien n'était.

    Un écart est un trou s'il dépasse 5× l'écart médian de SES VOISINS (les
    `_VOISINS_TROU` écarts de chaque côté), avec un minimum de 60 s. Pas la
    médiane de toute la fenêtre (18/12/2026, constaté par Yannis) : une même
    série mêle des points lus dans la mémoire de Glances (~50 s d'écart) et
    des relevés en direct (~4 s) ; la médiane globale montait à 50 s, le
    seuil à 250 s, et un trou de 2 min 39 entre deux relevés en direct
    était relié par une longue ligne droite."""
    n = len(horodatages)
    if n < 2:
        return [(0, n)]
    ecarts = [
        (horodatages[i + 1] - horodatages[i]).total_seconds() for i in range(n - 1)
    ]
    segments = []
    debut = 0
    for i, ecart in enumerate(ecarts):
        voisins = (
            ecarts[max(0, i - _VOISINS_TROU):i] + ecarts[i + 1:i + 1 + _VOISINS_TROU]
        )
        mediane = sorted(voisins)[len(voisins) // 2] if voisins else ecart
        if ecart > max(mediane * 5, 60.0):
            segments.append((debut, i + 1))
            debut = i + 1
    segments.append((debut, n))
    return segments


def _paquets_par_segment(longueur: int, cible: int) -> list[tuple[int, int]]:
    """Regroupe `longueur` indices en au plus `cible` paquets `[debut, fin)`
    de tailles quasi égales — un point affiché par paquet (moyenné), pour ne
    jamais dessiner plus de détail que l'écran n'en affiche."""
    if longueur <= 0:
        return []
    if cible <= 0 or longueur <= cible:
        return [(i, i + 1) for i in range(longueur)]
    pas = longueur / cible
    paquets = []
    for i in range(cible):
        debut = int(i * pas)
        fin = min(longueur, max(debut + 1, int((i + 1) * pas)))
        if debut >= fin:
            continue
        paquets.append((debut, fin))
    if paquets and paquets[-1][1] < longueur:
        paquets[-1] = (paquets[-1][0], longueur)
    return paquets


def _sous_segments_mesures(valeurs: list, s: int, e: int) -> list[tuple[int, int]]:
    """Découpe `[s, e)` aux valeurs `None` (point sans cette mesure) : la courbe
    s'interrompt là où la mesure manque au lieu d'inventer un zéro."""
    resultat = []
    debut = None
    for i in range(s, e):
        if valeurs[i] is None:
            if debut is not None:
                resultat.append((debut, i))
                debut = None
        elif debut is None:
            debut = i
    if debut is not None:
        resultat.append((debut, e))
    return resultat


def preparer_serie_temporelle(
    horodatages: list[datetime], valeurs: list, cible_points: int,
) -> list[list[tuple[float, float]]]:
    """Une série alignée sur `horodatages` → des segments de `(fraction, valeur)`,
    `fraction` ∈ [0, 1] entre le premier et le dernier horodatage de TOUTE la
    série (indépendant de la largeur réelle du widget : l'appelant Qt calcule
    `x = zone.left() + fraction * zone.width()`).

    Coupe aux trous (`_segments_sans_trou`) et aux valeurs `None` (mesure
    absente de ce point : la température n'existe pas dans l'historique lu
    dans Glances), puis réduit chaque segment à `cible_points` au maximum
    (`_paquets_par_segment`, moyenne par paquet) — sans quoi un historique de
    plusieurs jours à 20 s d'écart dessine des dizaines de milliers de points
    en dents de scie superposées (constaté sur le débit disque : la courbe
    semblait « remplie » à tort).
    """
    n = len(horodatages)
    if n == 0:
        return []
    if n == 1:
        return [[(0.0, valeurs[0])]] if valeurs[0] is not None else []
    debut_epoque = horodatages[0].timestamp()
    total = horodatages[-1].timestamp() - debut_epoque or 1.0

    resultat = []
    for (s_trou, e_trou) in _segments_sans_trou(horodatages):
        for (s, e) in _sous_segments_mesures(valeurs, s_trou, e_trou):
            longueur = e - s
            cible_segment = max(2, round(cible_points * longueur / n))
            segment = []
            for (ds, de) in _paquets_par_segment(longueur, cible_segment):
                gs, ge = s + ds, s + de
                taille = ge - gs
                epoque_moy = sum(h.timestamp() for h in horodatages[gs:ge]) / taille
                valeur_moy = sum(valeurs[gs:ge]) / taille
                segment.append(((epoque_moy - debut_epoque) / total, valeur_moy))
            if segment:
                resultat.append(segment)
    return resultat


def derniere_mesure(horodatages: list[datetime] | None, valeurs: list) -> tuple[float, float] | None:
    """`(fraction, valeur)` du dernier point qui porte une mesure, ou None.
    Sert au point de fin de courbe : sans axe de temps (ou sans horodatage
    valide), la fraction vaut 1.0 (bord droit, ancien comportement)."""
    for i in range(len(valeurs) - 1, -1, -1):
        if valeurs[i] is None:
            continue
        if not horodatages or len(horodatages) != len(valeurs) or len(horodatages) < 2:
            return 1.0, valeurs[i]
        debut = horodatages[0].timestamp()
        total = horodatages[-1].timestamp() - debut or 1.0
        return (horodatages[i].timestamp() - debut) / total, valeurs[i]
    return None


def pentes_monotones(points: list[tuple[float, float]]) -> list[float]:
    """Pente (dy/dx) en chaque point pour un lissage SANS dépassement
    (méthode de Fritsch-Carlson) : entre deux mesures, la courbe ne monte
    jamais au-dessus de la plus haute ni ne descend sous la plus basse, et un
    plateau reste plat. Deux points de même abscisse → pente nulle."""
    n = len(points)
    if n < 2:
        return [0.0] * n
    deltas = []
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        dx = x2 - x1
        deltas.append((y2 - y1) / dx if dx > 0 else 0.0)
    pentes = [deltas[0]] + [
        0.0 if deltas[i - 1] * deltas[i] <= 0 else (deltas[i - 1] + deltas[i]) / 2
        for i in range(1, n - 1)
    ] + [deltas[-1]]
    for i, delta in enumerate(deltas):
        if delta == 0:
            pentes[i] = pentes[i + 1] = 0.0
            continue
        a, b = pentes[i] / delta, pentes[i + 1] / delta
        if a < 0:
            pentes[i], a = 0.0, 0.0
        if b < 0:
            pentes[i + 1], b = 0.0, 0.0
        carre = a * a + b * b
        if carre > 9:
            t = 3 / carre ** 0.5
            pentes[i] = t * a * delta
            pentes[i + 1] = t * b * delta
    return pentes


def graduations_temporelles(
    debut: datetime, fin: datetime,
) -> list[tuple[float, str, bool]]:
    """Graduations de l'axe du temps entre `debut` et `fin` : liste de
    `(fraction, libellé, changement_de_jour)`. Au passage à minuit, le
    libellé devient la date (`JJ/MM`) au lieu de l'heure — c'est ce qui
    marque « l'axe de changement de jour » sans avoir à lire chaque étiquette
    une à une."""
    total = (fin - debut).total_seconds()
    if total <= 0:
        return [(0.0, debut.strftime("%H:%M"), False)]
    pas = _pas_horaire_lisible(total)
    debut_epoque = debut.timestamp()
    fin_epoque = fin.timestamp()
    epoque = (int(debut_epoque) // pas + 1) * pas
    graduations = []
    jour_precedent = debut.date()
    while epoque <= fin_epoque:
        instant = datetime.fromtimestamp(epoque)
        changement_jour = instant.date() != jour_precedent
        libelle = instant.strftime("%d/%m") if changement_jour else instant.strftime("%H:%M")
        graduations.append(((epoque - debut_epoque) / total, libelle, changement_jour))
        jour_precedent = instant.date()
        epoque += pas
    return graduations


class GraphiqueCourbe(QWidget):
    """Petite courbe de tendance maison (`QPainter`, sans dépendance externe) :
    une ou plusieurs séries de valeurs récentes tracées dans le widget, avec
    une échelle de valeurs (graduations) — sans quoi une courbe ne dit rien de
    la GRANDEUR de ce qu'elle montre.

    Axe de temps réel (brique 76) : `horodatages` place chaque point selon son
    heure réelle plutôt qu'à intervalle régulier — un trou (appli restée
    fermée) ne doit pas s'afficher comme un court instant sans histoire, et un
    historique de plusieurs jours (collecteur, brique 75) est réduit à ce que
    l'écran peut vraiment montrer (`preparer_serie_temporelle`) plutôt que de
    dessiner des dizaines de milliers de points en dents de scie.

    Mode `miroir` (brique 76) — pour une PAIRE de débits qui vont l'un contre
    l'autre (réception/émission, lecture/écriture) : la 1ʳᵉ série monte depuis
    une ligne centrale, la 2ᵉ descend en symétrie. Les deux ne se CROISENT
    jamais par construction, donc chacune garde son aplat propre sans jamais
    pouvoir cacher l'autre — contrairement à deux lignes superposées sur le
    même axe, où une pointe de lecture pouvait recouvrir la ligne d'écriture
    (constaté par Yannis : « on ne comprend pas ce qu'elle désigne »).
    Sans ce mode : lignes seules, sans aplat — à plusieurs séries qui se
    croisent VRAIMENT (cas non mirroté), un aplat mélangerait leurs zones en
    un tissage confus.
    """

    # Nombre de graduations (0 inclus) : 4 = lisible sans surcharger une
    # courbe de la hauteur d'une tuile.
    _NB_GRADUATIONS = 4
    _MARGE_GAUCHE = 46  # réservée aux libellés de graduation

    def __init__(self, parent=None, hauteur: int = 130):
        super().__init__(parent)
        self.setMinimumHeight(hauteur)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._series: list[tuple[list[float], str]] = []
        self._legende: list[tuple[str, str]] = []
        self._format_valeur = lambda v: f"{v:.0f}"
        self._plancher_amplitude = 0.0
        self._horodatages: list[datetime] | None = None
        self._miroir = False
        self._marge = self._MARGE_GAUCHE  # recalculée à chaque peinture

    def definir(self, series: list[tuple[list[float], str]],
                legende: list[tuple[str, str]] | None = None,
                format_valeur=None, plancher_amplitude: float = 0.0,
                horodatages: list[str] | None = None, miroir: bool = False) -> None:
        """`series` : [(valeurs, couleur_hex), ...] ; une valeur `None` = mesure
        absente de ce point (la courbe s'interrompt, l'axe de temps reste celui
        de toute la série). `legende` : [(libellé, couleur_hex), ...].
        `format_valeur` : fonction valeur → texte pour les graduations de l'axe
        (ex. `core.glances.formater_kbps`) ; par défaut un entier brut.
        `plancher_amplitude` : écart mini entre le haut et le bas de l'échelle —
        sans lui, un débit qui ne fait que du bruit proche de zéro (quelques
        octets) s'étire quand même sur toute la hauteur du widget et se lit
        comme un pic dramatique alors qu'il ne se passe presque rien.
        `horodatages` : un `core.glances.FORMAT_HORODATAGE` par point, MÊME
        longueur que chaque série — active l'axe de temps réel ; absent (ou
        d'une longueur qui ne correspond pas), l'ancien espacement régulier
        par index reste utilisé.
        `miroir` : voir la docstring de la classe — ignoré si `series` n'a
        pas exactement 2 éléments.
        """
        self._series = series
        self._legende = legende or []
        self._plancher_amplitude = max(0.0, plancher_amplitude)
        if format_valeur is not None:
            self._format_valeur = format_valeur
        self._horodatages = _parser_horodatages(horodatages)
        self._miroir = bool(miroir) and len(series) == 2
        self.update()

    # Nombre de points affichés visé par pixel de largeur — au-delà, les
    # points surnuméraires sont moyennés par paquet (`preparer_serie_temporelle`).
    _PIXELS_PAR_POINT = 2

    def _axe_temps_utilisable(self, zone_largeur: float) -> bool:
        if not self._horodatages or zone_largeur <= 0:
            return False
        n = len(self._horodatages)
        return n >= 2 and all(len(valeurs) == n for valeurs, _ in self._series)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor(COLORS["card_bg"]))

        petite_police = QFont(self.font())
        petite_police.setPointSizeF(max(7.5, self.font().pointSizeF() - 3))
        painter.setFont(petite_police)

        # Marge gauche à la mesure du plus long libellé de graduation : avec
        # « 1.3 Mo/s », 46 px fixes tronquaient le début du texte.
        valeurs_axe = [abs(v) for valeurs, _ in self._series for v in valeurs if v is not None]
        pic_axe = max(valeurs_axe + [self._plancher_amplitude, 0.0]) * 1.1
        largeur_libelle = max(
            painter.fontMetrics().horizontalAdvance(self._format_valeur(x))
            for x in (pic_axe, pic_axe / 3, 0.0)
        )
        self._marge = max(self._MARGE_GAUCHE, largeur_libelle + 14)
        axe_temps = self._axe_temps_utilisable(self.width() - self._marge - 8)
        bas_reserve = 6
        if self._legende:
            bas_reserve += 16
        if axe_temps:
            bas_reserve += 14
        zone = self.rect().adjusted(self._marge, 8, -8, -bas_reserve)

        # `None` = mesure absente de ce point (courbe interrompue, pas de zéro).
        toutes_valeurs = [v for valeurs, _ in self._series for v in valeurs if v is not None]
        if not toutes_valeurs or zone.width() <= 0 or zone.height() <= 0:
            painter.setPen(QColor(COLORS["text_light"]))
            painter.drawText(self.rect(), Qt.AlignCenter, "Pas encore de mesure")
            painter.end()
            return

        if axe_temps:
            self._peindre_axe_temps(painter, zone)

        if self._miroir:
            self._peindre_miroir(painter, zone, axe_temps)
        else:
            self._peindre_normal(painter, zone, axe_temps, toutes_valeurs)

        if self._legende:
            x_legende = zone.left()
            y_legende = self.height() - 6
            for libelle, couleur in self._legende:
                painter.setPen(QColor(couleur))
                painter.drawText(x_legende, y_legende, "●")
                painter.setPen(QColor(COLORS["text_secondary"]))
                painter.drawText(x_legende + 12, y_legende, libelle)
                x_legende += 12 + painter.fontMetrics().horizontalAdvance(libelle) + 16

        painter.end()

    # ---------------------------------------------------------- axe du temps
    def _peindre_axe_temps(self, painter: QPainter, zone: QRect) -> None:
        """Étiquettes heure:minute + ligne marquée à chaque changement de jour."""
        debut, fin = self._horodatages[0], self._horodatages[-1]
        y_haut = zone.top()
        y_bas = zone.bottom()
        y_texte = y_bas + 4
        for fraction, libelle, changement_jour in graduations_temporelles(debut, fin):
            x = zone.left() + fraction * zone.width()
            if changement_jour:
                painter.setPen(QPen(QColor(COLORS["text_secondary"]), 1, Qt.DashLine))
                painter.drawLine(int(x), y_haut, int(x), y_bas)
                painter.setPen(QColor(COLORS["text_primary"]))
            else:
                painter.setPen(QPen(QColor(COLORS["border"]), 1, Qt.SolidLine))
                painter.drawLine(int(x), y_bas, int(x), y_bas + 3)
                painter.setPen(QColor(COLORS["text_light"]))
            painter.drawText(int(x) - 24, y_texte, 48, 14, Qt.AlignCenter, libelle)

    # ------------------------------------------------------- rendu « normal »
    def _peindre_normal(self, painter: QPainter, zone: QRect,
                         axe_temps: bool, toutes_valeurs: list[float]) -> None:
        vmax = max(toutes_valeurs)
        vmin = min(0.0, min(toutes_valeurs))
        # Plancher d'amplitude : sans lui, un débit qui ne fait que du bruit
        # proche de zéro s'étire quand même sur toute la hauteur du widget et
        # se lit comme un pic dramatique alors qu'il ne se passe presque rien.
        if (vmax - vmin) < self._plancher_amplitude:
            vmax = vmin + self._plancher_amplitude
        # Un plafond légèrement au-dessus du pic évite qu'une courbe plate à sa
        # valeur maximale colle au bord haut, illisible.
        vmax = vmax + (vmax - vmin) * 0.08 if vmax > vmin else vmax + 1.0
        amplitude = (vmax - vmin) or 1.0
        echelle = zone.height() / amplitude

        # Graduations + grille : c'est l'ÉCHELLE DE VALEUR qui manquait — sans
        # elle, une courbe ne dit rien de la grandeur de ce qu'elle montre.
        couleur_grille = QColor(COLORS["border"])
        for i in range(self._NB_GRADUATIONS + 1):
            fraction = i / self._NB_GRADUATIONS
            valeur = vmin + fraction * amplitude
            y = zone.bottom() - fraction * zone.height()
            painter.setPen(QPen(couleur_grille, 1, Qt.DashLine))
            painter.drawLine(zone.left(), int(y), zone.right(), int(y))
            painter.setPen(QColor(COLORS["text_light"]))
            painter.drawText(
                0, int(y) - 7, self._marge - 8, 14,
                Qt.AlignRight | Qt.AlignVCenter, self._format_valeur(valeur),
            )

        # Pas d'aplat sous la courbe : à plusieurs séries qui se croisent
        # (lecture/écriture), les zones remplies se mélangeaient en un
        # tissage confus — la ligne seule + le point de fin suffisent, et
        # restent lisibles même quand deux courbes se superposent.
        for valeurs, couleur in self._series:
            fin = self._fin_serie(valeurs, axe_temps)
            if fin is None:
                continue
            for points in self._points_serie(valeurs, zone, vmin, echelle, axe_temps,
                                               zone.bottom):
                painter.setPen(QPen(QColor(couleur), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                # Pinceau vidé à chaque tracé (13/12/2026, constaté par Yannis
                # sur la courbe mémoire) : le point de fin de la série
                # PRÉCÉDENTE laisse son pinceau plein actif, et `drawPath`
                # remplissait alors la série suivante (le swap) en refermant
                # son chemin du dernier point au premier — une grande zone
                # violette en diagonale à travers tout le graphique.
                painter.setBrush(Qt.NoBrush)
                painter.drawPath(_chemin_lisse(points))

            fraction_fin, valeur_fin = fin
            dernier_x = zone.left() + fraction_fin * zone.width()
            dernier_y = zone.bottom() - (valeur_fin - vmin) * echelle
            painter.setBrush(QColor(couleur))
            painter.setPen(Qt.NoPen)
            painter.drawEllipse(QPoint(int(dernier_x), int(dernier_y)), 3, 3)
            # La valeur courante en texte n'est affichée que pour une série
            # UNIQUE : à plusieurs séries, deux libellés proches se chevauchent
            # (le repli reste la légende + les graduations de l'axe).
            if len(self._series) == 1:
                painter.setPen(QColor(couleur))
                painter.drawText(
                    int(dernier_x) - 60, int(dernier_y) - 18, 58, 14,
                    Qt.AlignRight | Qt.AlignVCenter, self._format_valeur(valeur_fin),
                )

    # -------------------------------------------------------- rendu « miroir »
    def _peindre_miroir(self, painter: QPainter, zone: QRect, axe_temps: bool) -> None:
        (valeurs_haut, couleur_haut), (valeurs_bas, couleur_bas) = self._series
        pic = max([abs(v) for v in valeurs_haut + valeurs_bas if v is not None] or [0.0])
        if pic < self._plancher_amplitude:
            pic = self._plancher_amplitude
        pic = pic * 1.08 if pic > 0 else 1.0
        demi_hauteur = zone.height() / 2
        centre_y = zone.top() + demi_hauteur
        echelle = demi_hauteur / pic

        couleur_grille = QColor(COLORS["border"])
        # Demi-hauteur courte : 2 graduations par côté, sinon les libellés
        # (dupliqués en haut et en bas) se chevauchent.
        nb = self._NB_GRADUATIONS if demi_hauteur >= 70 else 2
        for i in range(nb + 1):
            fraction = i / nb
            valeur = fraction * pic
            libelle = self._format_valeur(valeur)
            for signe in ((1,) if i == 0 else (1, -1)):
                y = centre_y - signe * fraction * demi_hauteur
                epaisseur = 1.5 if i == 0 else 1
                painter.setPen(QPen(couleur_grille, epaisseur, Qt.SolidLine if i == 0 else Qt.DashLine))
                painter.drawLine(zone.left(), int(y), zone.right(), int(y))
                painter.setPen(QColor(COLORS["text_light"]))
                painter.drawText(
                    0, int(y) - 7, self._marge - 8, 14,
                    Qt.AlignRight | Qt.AlignVCenter, libelle,
                )

        for (valeurs, couleur, signe) in (
            (valeurs_haut, couleur_haut, 1), (valeurs_bas, couleur_bas, -1),
        ):
            fin = self._fin_serie(valeurs, axe_temps)
            if fin is None:
                continue
            for points in self._points_serie(
                valeurs, zone, 0.0, signe * echelle, axe_temps, lambda: centre_y,
            ):
                # Aplat propre entre la courbe et la ligne centrale : les deux
                # séries ne se croisent JAMAIS (l'une monte, l'autre descend),
                # donc leurs aplats ne peuvent jamais se mélanger ni se cacher
                # l'un l'autre — contrairement à deux lignes superposées.
                aplat = QPainterPath(_chemin_lisse(points))
                aplat.lineTo(points[-1][0], centre_y)
                aplat.lineTo(points[0][0], centre_y)
                aplat.closeSubpath()
                couleur_aplat = QColor(couleur)
                couleur_aplat.setAlpha(55)
                painter.setPen(Qt.NoPen)
                painter.setBrush(couleur_aplat)
                painter.drawPath(aplat)

                painter.setPen(QPen(QColor(couleur), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                painter.setBrush(Qt.NoBrush)
                painter.drawPath(_chemin_lisse(points))

            fraction_fin, valeur_fin = fin
            dernier_x = zone.left() + fraction_fin * zone.width()
            dernier_y = centre_y - signe * valeur_fin * echelle
            painter.setBrush(QColor(couleur))
            painter.setPen(Qt.NoPen)
            painter.drawEllipse(QPoint(int(dernier_x), int(dernier_y)), 3, 3)

    # ------------------------------------------------------- points à tracer
    def _points_serie(self, valeurs: list[float], zone: QRect, base: float,
                       echelle: float, axe_temps: bool, y_reference) -> list[list[tuple[float, float]]]:
        """Une série de valeurs → des segments de points écran, coupés aux
        trous quand l'axe de temps est actif ; sinon un unique segment espacé
        régulièrement par index (ancien comportement, utilisé en repli)."""
        if axe_temps:
            cible = max(20, int(zone.width() // self._PIXELS_PAR_POINT))
            segments = preparer_serie_temporelle(self._horodatages, valeurs, cible)
            reference = y_reference()
            return [
                [
                    (zone.left() + fraction * zone.width(), reference - (v - base) * echelle)
                    for fraction, v in segment
                ]
                for segment in segments
                if len(segment) >= 2
            ]
        mesures = [v for v in valeurs if v is not None]
        pas = zone.width() / (len(mesures) - 1)
        reference = y_reference()
        return [[
            (zone.left() + i * pas, reference - (v - base) * echelle)
            for i, v in enumerate(mesures)
        ]]

    def _fin_serie(self, valeurs: list, axe_temps: bool) -> tuple[float, float] | None:
        """`(fraction, valeur)` du point de fin d'une série, ou None si elle a
        moins de 2 mesures (rien à tracer). Avec l'axe de temps, le point se
        pose à l'heure de la dernière MESURE, pas forcément au bord droit
        (une série partielle, comme la température, s'arrête où elle s'arrête)."""
        if sum(1 for v in valeurs if v is not None) < 2:
            return None
        return derniere_mesure(self._horodatages if axe_temps else None, valeurs)



# ---------------------------------------------------------------------------
#  Fiche d'application (page App') : mini-courbe, tuile de tendance, avatar,
#  étiquette d'état
# ---------------------------------------------------------------------------

class MiniCourbe(QWidget):
    """Courbe de tendance SANS axe (sparkline) : la forme de l'évolution
    récente, pas une mesure à lire. La valeur exacte est écrite à côté, dans
    la tuile. Ligne lissée + aplat dégradé de la même couleur, qui s'efface
    vers le bas. Moins de deux points : rien n'est dessiné (pas de faux plat).
    """

    def __init__(self, couleur: str, parent=None, hauteur: int = 34):
        super().__init__(parent)
        self._couleur = QColor(couleur)
        self._valeurs: list[float] = []
        self.setFixedHeight(hauteur)
        self.setMinimumWidth(60)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def definir(self, valeurs) -> None:
        self._valeurs = [float(v) for v in valeurs]
        self.update()

    def paintEvent(self, _event):
        if len(self._valeurs) < 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        zone = QRectF(self.rect()).adjusted(1, 3, -1, -1)
        # Échelle sur l'étendue RÉELLE de la série : une sparkline montre la
        # forme de l'évolution (la mémoire qui grimpe de 150 à 160 Mio doit se
        # voir), la valeur exacte est écrite au-dessus.
        haut = max(self._valeurs)
        bas = min(self._valeurs)
        etendue = haut - bas
        if etendue <= max(abs(haut), 1e-9) * 0.005:
            # Série quasi constante : ligne au tiers bas, pas collée au plafond.
            etendue = max(abs(haut), 1.0) * 3
            bas = haut - etendue / 3
        pas = zone.width() / (len(self._valeurs) - 1)
        points = [
            (zone.left() + i * pas, zone.bottom() - (v - bas) / etendue * zone.height())
            for i, v in enumerate(self._valeurs)
        ]
        ligne = _chemin_lisse(points)
        aplat = QPainterPath(ligne)
        aplat.lineTo(points[-1][0], zone.bottom())
        aplat.lineTo(points[0][0], zone.bottom())
        aplat.closeSubpath()
        degrade = QLinearGradient(0, zone.top(), 0, zone.bottom())
        haut_couleur = QColor(self._couleur)
        haut_couleur.setAlpha(80)
        bas_couleur = QColor(self._couleur)
        bas_couleur.setAlpha(0)
        degrade.setColorAt(0, haut_couleur)
        degrade.setColorAt(1, bas_couleur)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(degrade)
        p.drawPath(aplat)
        stylo = QPen(self._couleur, 1.8)
        stylo.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(stylo)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(ligne)
        p.end()


class TuileTendance(QFrame):
    """Tuile « mesure + tendance » : libellé, grande valeur, mini-courbe.

    Une couleur par mesure (CPU, mémoire…), reprise par la pastille du titre
    et par la courbe, pour qu'on relie l'une à l'autre d'un coup d'œil.
    """

    LARGEUR_MIN = 150

    def __init__(self, titre: str, couleur: str, parent=None):
        super().__init__(parent)
        self.setObjectName("tuileTendance")
        self.setMinimumWidth(self.LARGEUR_MIN)
        self.setStyleSheet(
            f"#tuileTendance {{ background:{COLORS['card_bg']}; border:1px solid "
            f"{COLORS['border']}; border-radius:{RADIUS}px; }}"
        )
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 10, 14, 8)
        v.setSpacing(0)
        haut = QHBoxLayout()
        haut.setSpacing(6)
        puce = QLabel()
        puce.setFixedSize(8, 8)
        puce.setStyleSheet(f"background:{couleur}; border:none; border-radius:4px;")
        haut.addWidget(puce, 0, Qt.AlignVCenter)
        libelle = QLabel(titre)
        libelle.setStyleSheet(f"color:{COLORS['text_secondary']}; border:none; font-size:12px;")
        haut.addWidget(libelle)
        haut.addStretch(1)
        v.addLayout(haut)
        self._valeur = QLabel("—")
        self._valeur.setStyleSheet(
            f"color:{COLORS['text_primary']}; border:none; "
            f"font-size:{FONT_PT_KPI}px; font-weight:600;"
        )
        v.addWidget(self._valeur)
        self._detail = QLabel("")
        self._detail.setStyleSheet(f"color:{COLORS['text_secondary']}; border:none; font-size:11px;")
        v.addWidget(self._detail)
        self._detail.setVisible(False)
        self._courbe = MiniCourbe(couleur, self, hauteur=30)
        v.addWidget(self._courbe)
        # Variante « jauge » (remplissage d'un disque…) : barre fine à la
        # place de la courbe, pour une mesure qui évolue trop lentement pour
        # qu'une tendance de quelques minutes dise quelque chose.
        self._jauge = _JaugeFine(self)
        v.addSpacing(8)
        v.addWidget(self._jauge)
        # Ressort final : contenu calé en haut, quelle que soit la variante
        # (courbe ou jauge), pour que les titres des tuiles restent alignés.
        v.addStretch(1)
        self._jauge.setVisible(False)
        self._couleur = couleur

    def definir(self, valeur: str, serie=(), info_bulle: str = "", detail: str = "",
                niveau: str = "") -> None:
        self._valeur.setText(valeur)
        # Le chiffre ne se colore que s'il demande l'attention (vert = bruit).
        couleur = _NIVEAU_MESURE_COLOR[niveau] if niveau in ("warning", "danger") \
            else COLORS["text_primary"]
        self._valeur.setStyleSheet(
            f"color:{couleur}; border:none; "
            f"font-size:{FONT_PT_KPI}px; font-weight:600;"
        )
        self._detail.setText(detail)
        self._detail.setVisible(bool(detail))
        self._courbe.definir(serie)
        self.setToolTip(info_bulle)

    def definir_jauge(self, valeur: str, pct: float, niveau: str = "", detail: str = "",
                      info_bulle: str = "") -> None:
        """Valeur + barre de remplissage colorée selon le niveau (ok/warning/danger)."""
        self.definir(valeur, (), info_bulle, detail, niveau)
        self._courbe.setVisible(False)
        self._jauge.setVisible(True)
        couleur = {"warning": COLORS["warning"], "danger": COLORS["danger"]}.get(niveau, self._couleur)
        self._jauge.definir(pct, couleur)


class _JaugeFine(QWidget):
    """Barre de remplissage fine, peinte (rainure + remplissage arrondis)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(6)
        self._pct = 0.0
        self._couleur = QColor(COLORS["primary"])

    def definir(self, pct: float, couleur: str) -> None:
        self._pct = max(0.0, min(100.0, float(pct)))
        self._couleur = QColor(couleur)
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        zone = QRectF(self.rect())
        rayon = zone.height() / 2
        p.setBrush(QColor(COLORS["bg_alt"]))
        p.drawRoundedRect(zone, rayon, rayon)
        if self._pct > 0:
            plein = QRectF(zone.left(), zone.top(), max(zone.height(), zone.width() * self._pct / 100),
                           zone.height())
            p.setBrush(self._couleur)
            p.drawRoundedRect(plein, rayon, rayon)
        p.end()


class CamembertDisque(QWidget):
    """Anneau d'un disque : une part par partition, espacée des autres, et dans
    chaque part l'espace utilisé puis l'espace libre (deux couleurs en tout).

    Une part dont l'occupation est inconnue (non montée, chiffrée fermée,
    swap) est grise ; l'espace hors partitions, pâle. Le survol d'une part
    donne son détail. `parts` : objets à `libelle`, `taille`, `utilise`
    (None = inconnu) et `genre` (voir `core.montages.PartCamembert`) ;
    `taille_lisible` : octets → texte (« 46,5 Go »).
    """

    DIAMETRE = 132
    EPAISSEUR = 20
    _HAUTEUR_LEGENDE = 22
    _ECART_DEGRES = 3.0

    def __init__(self, parts, taille_lisible, parent=None):
        super().__init__(parent)
        self._parts = [p for p in parts if p.taille > 0]
        self._taille_lisible = taille_lisible
        self._arcs: list[tuple[float, float, object]] = []  # (début, étendue, part)
        self.setFixedSize(self.DIAMETRE + 8, self.DIAMETRE + 8 + self._HAUTEUR_LEGENDE)
        self.setMouseTracking(True)

    # Couleurs lues à chaque peinture : le thème est déjà posé à la construction.
    @staticmethod
    def _couleurs():
        inconnu = QColor(COLORS["text_light"])
        inconnu.setAlphaF(0.45)
        return {
            "utilise": QColor(COLORS["primary"]),
            "libre": QColor(COLORS["border_hover"]),
            "inconnu": inconnu,
            "non_alloue": QColor(COLORS["bg_alt"]),
        }

    def _anneau(self) -> QRectF:
        marge = 4 + self.EPAISSEUR / 2
        return QRectF(marge, marge, self.DIAMETRE + 8 - 2 * marge, self.DIAMETRE + 8 - 2 * marge)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        couleurs = self._couleurs()
        zone = self._anneau()
        total = sum(part.taille for part in self._parts)
        self._arcs = []
        if total > 0:
            ecart = self._ECART_DEGRES if len(self._parts) > 1 else 0.0
            # Départ en haut (90°), sens des aiguilles d'une montre (angles < 0).
            debut = 90.0
            for part in self._parts:
                etendue = 360.0 * part.taille / total
                visible = max(0.8, etendue - ecart)
                self._arcs.append((debut, etendue, part))
                morceaux = []
                if getattr(part, "genre", "") == "non_alloue":
                    morceaux.append((visible, couleurs["non_alloue"]))
                elif part.utilise is None:
                    morceaux.append((visible, couleurs["inconnu"]))
                else:
                    plein = visible * min(1.0, part.utilise / part.taille)
                    morceaux.append((plein, couleurs["utilise"]))
                    morceaux.append((visible - plein, couleurs["libre"]))
                angle = debut - ecart / 2
                for longueur, couleur in morceaux:
                    if longueur <= 0.05:
                        continue
                    stylo = QPen(couleur, self.EPAISSEUR)
                    stylo.setCapStyle(Qt.PenCapStyle.FlatCap)
                    p.setPen(stylo)
                    p.drawArc(zone, int(angle * 16), int(-longueur * 16))
                    angle -= longueur
                debut -= etendue
        # Au centre : la taille du disque.
        p.setPen(QColor(COLORS["text_primary"]))
        police = QFont(self.font())
        police.setBold(True)
        p.setFont(police)
        p.drawText(zone, Qt.AlignCenter, self._taille_lisible(total) if total else "—")
        # Légende sous l'anneau : les deux couleurs (plus « inconnu » si besoin).
        police.setBold(False)
        police.setPointSizeF(max(7.0, police.pointSizeF() - 1.5))
        p.setFont(police)
        # Seulement les couleurs présentes dans l'anneau.
        hors = [part for part in self._parts if getattr(part, "genre", "") == "non_alloue"]
        connues = [part for part in self._parts if part not in hors and part.utilise is not None]
        entrees = []
        if connues:
            entrees += [("Utilisé", couleurs["utilise"]), ("Libre", couleurs["libre"])]
        if len(connues) + len(hors) < len(self._parts):
            entrees.append(("Inconnu", couleurs["inconnu"]))
        if hors:
            entrees.append(("Non alloué", couleurs["non_alloue"]))
        x = 4.0
        y = self.DIAMETRE + 8 + 6
        mesure = p.fontMetrics()
        for texte, couleur in entrees:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(couleur)
            p.drawRoundedRect(QRectF(x, y + 2, 9, 9), 2, 2)
            p.setPen(QColor(COLORS["text_secondary"]))
            p.drawText(QPointF(x + 13, y + 10), texte)
            x += 13 + mesure.horizontalAdvance(texte) + 12
        p.end()

    def texte_part(self, part) -> str:
        """Détail d'une part, pour l'infobulle."""
        taille = self._taille_lisible(part.taille)
        if getattr(part, "genre", "") == "non_alloue":
            return f"Espace hors partitions : {taille}"
        if part.utilise is None:
            return f"{part.libelle} : {taille}, occupation inconnue (non lue ou non montée)"
        libre = self._taille_lisible(max(0, part.taille - part.utilise))
        return (f"{part.libelle} : {self._taille_lisible(part.utilise)} utilisés sur "
                f"{taille} ({part.pourcentage} %), {libre} libres")

    def part_sous(self, point) -> object | None:
        """Part sous un point du widget (None hors de l'anneau)."""
        import math

        zone = self._anneau()
        dx = point.x() - zone.center().x()
        dy = zone.center().y() - point.y()
        distance = math.hypot(dx, dy)
        rayon = zone.width() / 2
        if abs(distance - rayon) > self.EPAISSEUR / 2 + 2:
            return None
        angle = math.degrees(math.atan2(dy, dx))  # 0 à droite, sens trigonométrique
        for debut, etendue, part in self._arcs:
            # Distance angulaire parcourue depuis le début de la part, dans le
            # sens des aiguilles d'une montre, ramenée dans [0, 360).
            parcouru = (debut - angle) % 360.0
            if parcouru < etendue:
                return part
        return None

    def mouseMoveEvent(self, event):
        part = self.part_sous(event.position())
        if part is None:
            QToolTip.hideText()
        else:
            QToolTip.showText(event.globalPosition().toPoint(), self.texte_part(part), self)
        super().mouseMoveEvent(event)


# Teintes des avatars : couleurs de la palette, choisies par le nom de
# l'application (stable d'un lancement à l'autre, contrairement à hash()).
_TEINTES_AVATAR = ("primary", "info", "accent_alt", "primary_canard", "accent", "success")


def initiales_application(nom: str) -> str:
    """« Nextcloud » → « N » ; « paperless-ngx » → « PN » ; vide → « ? »."""
    mots = [m for m in re.split(r"[\s_.\-]+", str(nom or "").strip()) if m]
    if not mots:
        return "?"
    if len(mots) == 1:
        return mots[0][0].upper()
    return (mots[0][0] + mots[1][0]).upper()


def teinte_application(nom: str) -> str:
    """Couleur d'avatar stable pour un nom (somme des codes, normalisée en minuscules)."""
    cle = sum(ord(c) for c in str(nom or "").strip().lower())
    return COLORS[_TEINTES_AVATAR[cle % len(_TEINTES_AVATAR)]]


def avatar_application(nom: str, taille: int = 52, ratio: float = 1.0) -> QPixmap:
    """Carré arrondi teinté avec les initiales : identité visuelle d'une
    application sans télécharger de logo (aucun accès Internet requis)."""
    cote = int(taille * ratio)
    image = QPixmap(cote, cote)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    couleur = QColor(teinte_application(nom))
    degrade = QLinearGradient(0, 0, taille, taille)
    degrade.setColorAt(0, couleur.lighter(118))
    degrade.setColorAt(1, couleur.darker(112))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(degrade)
    p.drawRoundedRect(QRectF(0, 0, taille, taille), taille * 0.24, taille * 0.24)
    police = QFont(p.font())
    police.setPixelSize(int(taille * 0.42))
    police.setBold(True)
    p.setFont(police)
    p.setPen(QColor("#ffffff"))
    p.drawText(QRectF(0, 0, taille, taille), Qt.AlignmentFlag.AlignCenter, initiales_application(nom))
    p.end()
    return image


# Niveau → (couleur du texte, fond doux) des étiquettes d'état.
def _couleurs_etiquette(niveau: str) -> tuple[str, str]:
    return {
        "ok": (COLORS["success_log"], COLORS["success_soft"]),
        "warning": (COLORS["warning"], COLORS["warning_soft"]),
        "danger": (COLORS["danger"], COLORS["danger_soft"]),
        "info": (COLORS["primary"], COLORS["primary_soft"]),
    }.get(niveau, (COLORS["text_secondary"], COLORS["bg_alt"]))


def style_etiquette(niveau: str) -> str:
    """QSS d'une étiquette en pilule (« Active », « Lecture/écriture »…)."""
    texte, fond = _couleurs_etiquette(niveau)
    return (f"QLabel {{ color:{texte}; background:{fond}; border:none; "
            f"border-radius:9px; padding:2px 9px; font-size:12px; font-weight:600; }}")


def etiquette(texte: str, niveau: str = "", parent=None) -> QLabel:
    """Petite pilule colorée ; `niveau` ∈ ok / warning / danger / info / ''."""
    label = QLabel(texte, parent)
    label.setStyleSheet(style_etiquette(niveau))
    label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return label


def pastille_pixmap(couleur: str, taille: int = 10, ratio: float = 2.0) -> QPixmap:
    """Rond plein, à poser en icône d'un élément de liste ou de tableau."""
    cote = int(taille * ratio)
    image = QPixmap(cote, cote)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(couleur))
    p.drawEllipse(QRectF(1, 1, taille - 2, taille - 2))
    p.end()
    return image
