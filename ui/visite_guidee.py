"""ui/visite_guidee.py — diaporama illustré du premier lancement (brique 61).

Diaporama modal : une diapositive par page principale (image ou repli emoji +
titre + texte sur ses outils clés), navigable Précédent/Suivant — même réflexe
que `FenetreFiche` (modules/installation.py, brique 42) : une notion à la fois,
jamais un pavé.

Contenu (`DIAPOSITIVES`) et moteur (`TutorielDialog`) volontairement dans le
même fichier : la liste est courte, pas de raison de la séparer comme
`diagnostics.py`/`core/diagnostic.py` (qui, eux, portent beaucoup de logique).
Étendre la liste (nouvelle page, image enfin prête) ne touche jamais au moteur.
"""
from __future__ import annotations

import html
import os
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from common_styles import COLORS, apply_button_style_to_widget, apply_title_style_to_label
from core.fichiers_proteges import chemin_ressource
from ui.helpers import adapter_dialogue_ecran

_DOSSIER_IMAGES = ("assets", "visite_guidee")
_HAUTEUR_IMAGE = 280


@dataclass
class Diapositive:
    """Une page du diaporama : image (optionnelle) + titre + texte.

    `emoji` prend le relais quand `image` est vide ou introuvable sur disque —
    jamais d'exception : une image pas encore fournie ne doit jamais empêcher
    d'afficher la diapositive.
    """

    titre: str
    texte: str
    image: str = ""   # nom de fichier sous assets/visite_guidee/
    emoji: str = ""


# Contenu : suit l'ordre dans lequel on utilise réellement l'appli, pas
# l'ordre de la barre latérale — d'un serveur vierge (Installation, en
# position 2) à son administration au quotidien, en terminant par l'Audit
# et la Sécurité. Voir briques/61-visite-guidee.md « Contenu initial » pour
# la liste complète des pages ; celle-ci la couvre presque en entier
# (Console et Logs exceptées, plus techniques que formatrices). S'étend
# sans toucher au moteur, comme un parcours (`parcours/*.py`) — les images
# manquantes sont remplacées par l'emoji le temps d'être fournies.
#
# Mise en forme : une phrase d'accroche, une ligne vide, puis des puces
# « •  » — UNE par ligne, jamais coupée à la main. `_texte_en_html` les
# transforme en liste <ul><li> : le rendu reflue tout seul à la largeur
# réelle de la fenêtre, avec l'indentation pendante quand une puce passe
# sur deux lignes.
DIAPOSITIVES: list[Diapositive] = [
    Diapositive(
        titre="Bienvenue sur Gestionnaire Serveur",
        texte=(
            "Piloter votre serveur Docker par SSH, sans rien taper en console —"
            " du tout premier branchement sur un serveur vierge jusqu'à son"
            " administration au jour le jour.\n"
            "\n"
            "•  Chaque action montre la commande exacte avant de l'exécuter\n"
            "•  Le journal, en bas, trace tout ce qui part vers le serveur\n"
            "•  Cette visite suit l'ordre où vous vous en servirez : d'abord installer"
            " et sécuriser, puis les pages du quotidien"
        ),
        image="accueil.png",
        emoji="👋",
    ),
    Diapositive(
        titre="Installation & guides",
        texte=(
            "Si le serveur est vierge, commencez ici : d'un Ubuntu tout neuf à"
            " un serveur Docker sécurisé, étape par étape.\n"
            "\n"
            "•  Se branche sur le serveur à installer par une connexion à part :"
            " l'appli peut rester connectée à un autre serveur pendant l'opération\n"
            "•  Chaque étape dit pourquoi, montre la commande exacte, et vérifie"
            " d'abord si c'est déjà fait — relancer un parcours est sans risque\n"
            "•  L'ordre des étapes est pensé pour ne jamais vous couper l'accès au"
            " serveur\n"
            "•  Au-delà de l'installation : des fiches d'usage (publier un service"
            " avec NPM…) et un catalogue de logiciels à déployer"
        ),
        image="installationetguide.png",
        emoji="🧭",
    ),
    Diapositive(
        titre="Tableau de bord",
        texte=(
            "Deux onglets : la vue d'ensemble et la supervision fine du"
            " serveur.\n"
            "\n"
            "•  Vue d'ensemble : un verdict en une phrase (ce qui demande votre"
            " attention), des tuiles de tendance (mémoire, disque, charge…) et"
            " les applications avec leur état, leur CPU et leur RAM\n"
            "•  Démarrer, arrêter ou redémarrer le conteneur retenu, voir ses logs,"
            " ou l'ouvrir dans le navigateur par un tunnel SSH (« Ouvrir l'interface web »)\n"
            "•  Supervision : charge, mémoire, disque et processus en direct (avec"
            " Glances), conteneurs en difficulté, fail2ban, et le redémarrage du"
            " serveur"
        ),
        image="dashboard.png",
        emoji="📊",
    ),
    Diapositive(
        titre="App'",
        texte=(
            "Trois onglets pour les logiciels que vous hébergez.\n"
            "\n"
            "•  Applications : les conteneurs groupés par projet Compose, avec"
            " les gestes du quotidien — et la fiche Nextcloud (mode maintenance,"
            " commandes occ) directement dedans quand cette stack est sélectionnée\n"
            "•  Postgres : bases, connexions en cours, entretien geste par geste\n"
            "•  Mes services : vos propres boutons et routines décrits à la main,"
            " plus des exemples intégrés (Paperless…) à essayer avant de construire"
            " les vôtres"
        ),
        image="apps.png",
        emoji="📦",
    ),
    Diapositive(
        titre="Stockage",
        texte=(
            "Trois onglets pour tout ce qui garde des données.\n"
            "\n"
            "•  Disques : une carte par disque qui dit tout de lui — remplissage,"
            " état physique (S.M.A.R.T.), montage et remontage au démarrage — avec"
            " les gestes qui vont avec (monter, démonter, rendre permanent,"
            " préparer ou formater, explorer)\n"
            "•  Docker : espace pris par Docker et par les sauvegardes, ménage,"
            " volumes et dossiers montés dans les conteneurs\n"
            "•  FTP / SFTP : déposer ou récupérer des fichiers sur un autre espace"
            " (hébergement, NAS, autre serveur)"
        ),
        image="stockage.png",
        emoji="🗄️",
    ),
    Diapositive(
        titre="Sauvegardes",
        texte=(
            "Une phrase dit combien de vos applications sont protégées, puis trois onglets.\n"
            "\n"
            "•  Mes applications : une ligne par application, celles sans sauvegarde en premier ;"
            " « Protéger… » s'occupe du reste\n"
            "•  Planning : ce qui est vraiment programmé sur le serveur, les jours, l'heure et"
            " le nombre de versions gardées\n"
            "•  Où vont les copies : disque dédié, second serveur ou coffre hors-site\n"
            "\n"
            "La restauration a sa propre page, à part par sécurité."
        ),
        image="sauvegardes.png",
        emoji="💾",
    ),
    Diapositive(
        titre="Restauration",
        texte=(
            "Une sauvegarde qu'on ne peut pas restaurer ne sert à rien — deux"
            " façons de le vérifier, à des niveaux de risque très différents.\n"
            "\n"
            "•  Test de restauration : rejoue une sauvegarde dans une stack isolée,"
            " sans jamais toucher à la production — à faire régulièrement, sans risque\n"
            "•  Restauration réelle : écrase la production après un incident,"
            " verrouillée par une sauvegarde de sécurité obligatoire, une double"
            " confirmation et la saisie manuelle de RESTAURER\n"
            "•  Jamais automatique : ni cron, ni routine, seulement un clic explicite\n"
            "•  Après une restauration réelle, l'appli rappelle toujours d'aller"
            " vérifier soi-même que le service fonctionne"
        ),
        image="restauration.png",
        emoji="↩️",
    ),
    Diapositive(
        titre="Mises à jour",
        texte=(
            "Trois onglets, avec le nombre de mises à jour en attente — et jamais de redémarrage sans vous.\n"
            "\n"
            "•  Système (Ubuntu), en premier : l'état se lit sans mot de passe ; « Tout mettre à jour », « Sécurité seulement » ou « Actualiser l'index »\n"
            "•  Applications (Docker) : « Vérifier les mises à jour » cherche une version plus récente de chaque application ; une carte par application, avec son bouton de mise à jour ; si elle réunit plusieurs logiciels, la carte se déplie pour les mettre à jour un par un\n"
            "•  Les applications épinglées sur une version précise sont signalées quand une nouvelle version existe, sans jamais être installées d'elles-mêmes\n"
            "•  Micrologiciels : le firmware du matériel (BIOS, disques…), via fwupd"
        ),
        image="updates.png",
        emoji="⬆️",
    ),
    Diapositive(
        titre="Dépannage",
        texte=(
            "Partez de ce que vous constatez, pas de ce que vous soupçonnez.\n"
            "\n"
            "•  Choisissez un symptôme (service muet, disque plein, serveur lent…) : la page enchaîne les vérifications qui s'y rapportent\n"
            "•  Aucune vérification ne modifie le serveur ; « Tout vérifier » lance un bilan complet, utile même quand tout va bien\n"
            "•  Chaque résultat est expliqué : la commande, la réponse du serveur, comment la lire, et un geste si une piste se confirme\n"
            "•  « Copier le rapport » met tout en forme pour le coller sur un forum"
        ),
        image="depannage.png",
        emoji="🔎",
    ),
    Diapositive(
        titre="Audit",
        texte=(
            "Voisine du Dépannage, mais elle pose une autre question : le"
            " serveur va bien, qu'est-ce qui le fera tomber plus tard ?\n"
            "\n"
            "•  Passe en revue les bonnes pratiques : politique de redémarrage,"
            " rotation des logs, certificats qui ne se renouvellent plus, clés SSH"
            " oubliées…\n"
            "•  Ne modifie jamais le serveur : un audit complet se lance sans"
            " réfléchir, même en production\n"
            "•  Les corrections passent par une confirmation explicite — parfois"
            " seulement affichées, jamais appliquées à votre place\n"
            "•  Pas de note sur 100 : les règles se comptent, elles ne se"
            " pondèrent pas"
        ),
        image="audit.png",
        emoji="📋",
    ),
    Diapositive(
        titre="Sécurité",
        texte=(
            "Le contrôle des clés SSH autorisées sur le serveur — qui peut s'y"
            " connecter, et comment.\n"
            "\n"
            "•  Liste, ajoute ou révoque les clés du compte de connexion, du"
            " tunnel Postgres et du déverrouillage distant, cible par cible\n"
            "•  Des garde-fous anti-verrouillage : impossible de révoquer la clé"
            " de la session en cours, ni la toute dernière clé restante\n"
            "•  La confirmation montre le fichier authorized_keys complet, pas"
            " une commande — le seul endroit de l'appli qui fonctionne ainsi\n"
            "•  Le verrou maître, les mots de passe mémorisés et les réglages de l'appli sur"
            " ce PC sont dans Réglages → Application, pas ici"
        ),
        image="securite.png",
        emoji="🔒",
    ),
]


def _texte_en_html(texte: str) -> str:
    """Convertit le texte d'une diapo (accroche + puces « •  ») en HTML.

    Un `QLabel` en texte brut ne sait pas indenter la 2ᵉ ligne d'une puce
    trop longue : elle repart à la marge et se lit mal, et un texte
    pré-coupé à la main se tasse à gauche dès que la fenêtre est large.
    Une vraie liste <ul><li> reflue à la largeur réelle et garde
    l'indentation pendante.
    """
    blocs: list[str] = []
    puces: list[str] = []

    def _vider_puces() -> None:
        if puces:
            items = "".join(f"<li>{p}</li>" for p in puces)
            blocs.append(f"<ul style='margin:2px 0; -qt-list-indent:1;'>{items}</ul>")
            puces.clear()

    for ligne in texte.split("\n"):
        nue = ligne.strip()
        if nue.startswith("•"):
            puces.append(html.escape(nue.lstrip("•").strip()))
        elif not nue:
            _vider_puces()
        else:
            _vider_puces()
            blocs.append(f"<p style='margin:0 0 8px;'>{html.escape(nue)}</p>")
    _vider_puces()
    return "".join(blocs)


class TutorielDialog(QDialog):
    """Diaporama modal : Précédent / Suivant, Terminer sur la dernière page."""

    def __init__(self, parent, diapositives: list[Diapositive] | None = None):
        super().__init__(parent)
        self._diapositives = diapositives if diapositives is not None else DIAPOSITIVES
        self._i = 0
        self.setWindowTitle("Visite guidée")
        # Le texte est rendu en HTML (`_texte_en_html`) : la liste <ul><li>
        # reflue à n'importe quelle largeur ET indente la 2ᵉ ligne d'une puce
        # longue. La fenêtre n'a donc plus à être calibrée au caractère près —
        # juste assez large pour l'image (280 px de haut) et une accroche
        # confortable. Voir briques/61-visite-guidee.md.
        adapter_dialogue_ecran(self, 880, 620, largeur_min=400, hauteur_min=420)
        self._build()
        self._rendre()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(14)

        self._image = QLabel()
        self._image.setAlignment(Qt.AlignCenter)
        self._image.setMinimumHeight(_HAUTEUR_IMAGE)
        layout.addWidget(self._image)

        self._titre = QLabel()
        apply_title_style_to_label(self._titre, "section")
        self._titre.setAlignment(Qt.AlignCenter)
        layout.addWidget(self._titre)

        # Aligné à GAUCHE (et non centré comme le titre) : les textes portent
        # une phrase d'accroche puis des puces, qu'un centrage rendrait
        # illisibles — une puce se lit à sa marge, pas au milieu. Rendu en
        # RichText (`_texte_en_html`) : les puces refluent à la largeur réelle.
        self._texte = QLabel()
        self._texte.setTextFormat(Qt.RichText)
        self._texte.setWordWrap(True)
        self._texte.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self._texte.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(self._texte, 1)

        barre = QHBoxLayout()
        self._btn_prec = QPushButton("◀ Précédent")
        apply_button_style_to_widget(self._btn_prec, "secondary")
        self._btn_prec.clicked.connect(lambda: self._aller(-1))
        barre.addWidget(self._btn_prec)
        barre.addStretch(1)
        self._lbl_pos = QLabel("")
        self._lbl_pos.setStyleSheet(f"color:{COLORS['text_secondary']}; font-weight:600;")
        barre.addWidget(self._lbl_pos)
        barre.addStretch(1)
        self._btn_suiv = QPushButton("Suivant ▶")
        apply_button_style_to_widget(self._btn_suiv, "primary")
        self._btn_suiv.clicked.connect(self._suivant_ou_terminer)
        barre.addWidget(self._btn_suiv)
        layout.addLayout(barre)

    def _rendre(self) -> None:
        diapo = self._diapositives[self._i]
        self._titre.setText(diapo.titre)
        self._texte.setText(_texte_en_html(diapo.texte))
        self._lbl_pos.setText(f"{self._i + 1} / {len(self._diapositives)}")
        self._btn_prec.setEnabled(self._i > 0)
        dernier = self._i == len(self._diapositives) - 1
        self._btn_suiv.setText("Terminer" if dernier else "Suivant ▶")

        pixmap = self._pixmap(diapo)
        if pixmap is not None:
            self._image.setPixmap(pixmap)
        else:
            self._image.setFont(QFont("Segoe UI Emoji", 64))
            self._image.setText(diapo.emoji)

    def _pixmap(self, diapo: Diapositive) -> QPixmap | None:
        if not diapo.image:
            return None
        chemin = chemin_ressource(*_DOSSIER_IMAGES, diapo.image)
        if not os.path.exists(chemin):
            return None
        pixmap = QPixmap(chemin)
        if pixmap.isNull():
            return None
        return pixmap.scaledToHeight(_HAUTEUR_IMAGE, Qt.SmoothTransformation)

    def _aller(self, delta: int) -> None:
        nouveau = self._i + delta
        if 0 <= nouveau < len(self._diapositives):
            self._i = nouveau
            self._rendre()

    def _suivant_ou_terminer(self) -> None:
        if self._i == len(self._diapositives) - 1:
            self.accept()
        else:
            self._aller(1)
