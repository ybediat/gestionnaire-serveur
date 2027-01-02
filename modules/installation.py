"""modules/installation.py — page « Installation serveur » (brique 12).

Assistant pas à pas qui déroule un **parcours** (voir `core/parcours.py`) sur un
serveur **cible**, via une connexion SSH **dédiée** — indépendante de la connexion
principale de l'appli : on peut installer un serveur neuf pendant que l'appli reste
branchée sur l'ancien.

La page est le seul endroit « avec UI » de l'assistant : elle confirme les étapes
sensibles (`confirm_action`), demande le mot de passe sudo une fois par session
(dialogue masqué), et fournit les **actions spéciales** (ici la démo `demo_locale`;
la brique 13 y branchera la génération de clé SSH). Tout le reste est piloté par le
moteur `DeroulementParcours`, sans UI.

En `--fake`, la connexion cible utilise `FakeParcoursSsh` (fake à état) : le
parcours entier se déroule sans serveur, les pastilles passant d'orange à vert.
"""
from __future__ import annotations

import html
import os
import re
import unicodedata
import shlex
import tempfile
import webbrowser
from pathlib import Path

from core.backup_storage import destination_sauvegarde
from core.fuseau import fuseau_du_pc

from PySide6.QtCore import Qt, QSize, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QFont,
    QGuiApplication,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QBoxLayout,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    BORDURE_ACCENT,
    COLORS,
    FONT_PT_CARTE,
    FONT_PT_MOYEN,
    FONT_PT_SECTION,
    FONT_PT_XS,
    GAP_LG,
    GAP_MD,
    GAP_SM,
    GAP_XL,
    PAD_XS,
    TAILLE_ICONE_CARTE,
    FONT_PT,
    FONT_PT_SM,
    GAP,
    PAD_H,
    PAD_V,
    RADIUS,
    RADIUS_PILL,
    RADIUS_SM,
    _button_style,
    apply_button_style_to_widget,
    apply_title_style_to_label,
)
from core import authelia, chemins_serveur, pangolin, reseaux
from core import choix_voie as cv
from core import bibliotheque_parcours as bp
from core import catalogue_logiciels as cl
from core import etat_parcours as ep
from core.bibliotheque_parcours import hote_normalise
from ui.etat_parcours_magasin import MagasinEtatParcours
from core.lexique import definition as definition_lexique
from core.cles_ssh import (
    ErreurCles,
    FICHIER_CLES_TUNNEL,
    cle_deja_presente,
    decouper_ligne,
    dossier_cles_application,
    essai_connexion_cle,
    generer_paire_ed25519,
    lire_publique_existante,
    motif_cle_publique,
)
from core.fichiers_proteges import dossier_donnees
from core import apercu_speciales as ap
from core import backup_sources
from core.backup_distant import (
    DOSSIER_DISTANT_DEFAUT,
    UTILISATEUR_DISTANT_DEFAUT,
    CMD_LIRE_CLES_HOTE,
    DOSSIER_TEST_LIAISON,
    MARQUEUR_RRSYNC_ANCIEN,
    CibleDistante,
    build_ecrire_known_hosts_cmd,
    build_push_cmd,
    phrase_retention_a_reposer,
    construire_script_compte_distant,
    contenu_known_hosts,
    empreinte_sha256,
    expliquer_echec_ssh,
    lire_cles_hote,
    hote_connexion_est_local,
    normaliser_dossier_distant,
    normaliser_hote_distant,
)
from core.mediatheque import mediatheque_deplacee as _mediatheque_deplacee
from core.parcours import (
    BlocAColler,
    nom_conteneur_postgres,
    DeroulementParcours,
    Etat,
    analyser_lien_tunnel,
    charger_tous_les_parcours,
    chemin_donnees_application,
    choisir_service_tunnel,
    est_en_place,
    etapes_de_la_voie,
    pages_fiche,
    reecrire_sudo,
)
# Le compte de tunnel et ses options de restriction sont définis par le parcours
# qui les installe : la page ne fait que les appliquer (une seule vérité).
from parcours.postgresql import (
    CLE_TUNNEL_REPLICA,
    COMPTE_TUNNEL,
    NOM_CLE_TUNNEL_CLIENT,
    OPTIONS_CLE_TUNNEL,
    SPEC_BACKUP_POSTGRES_METIER,
)
# Port dédié et chemin de dépôt de clé du dropbear-initramfs (brique 45) : mêmes
# constantes que le CHECK de l'étape `dropbear_cle`, une seule vérité également.
from parcours.base_saine import DROPBEAR_AUTHORIZED_KEYS, DROPBEAR_DOSSIER, PORT_DROPBEAR
# Sources de sauvegarde déclarées à l'installation (brique 47) : mêmes
# constantes que les composes qui les justifient, une seule vérité également.
from parcours.docker_apps import (
    SPEC_BACKUP_DOCKGE,
    SPEC_BACKUP_SFTPGO,
    SPEC_BACKUP_UPTIME_KUMA,
)
from parcours.catalogue import (
    SPEC_BACKUP_NEXTCLOUD,
    SPEC_BACKUP_OPENCLOUD,
    SPEC_BACKUP_SFTP,
)
from parcours.acces_services import (
    SPEC_BACKUP_AUTHELIA,
    SPEC_BACKUP_NPM,
    SPEC_BACKUP_PANGOLIN,
)
from parcours.sauvegarde_distante import CHEMIN_CLE
from core import kuma
from core.docker_api import parse_docker_ps
from core.parcours_fake import FakeParcoursSsh
from core.presentation_etape import (
    PASTILLE_CONFIRMATION,
    PASTILLE_FACULTATIVE,
    Enchainement,
    agencement,
    barre_action,
    chapitres,
    constat_a_montrer,
    etape_cible_du_chapitre,
    est_resolue,
    onglet_du_moment,
    pastilles_etape,
    prochain_arret,
    segments_chapitres,
    situation_etape,
    texte_lecture,
    titre_sans_numero,
)
from core.ssh import FakeSshService, _Runnable, make_ssh_service
from modules.catalogue_parcours import CatalogueParcours
from modules.coffre_parcours import ActionsCoffre
from custom_widgets import SafeTabBar, SegmentedSwitch
from ui.cartes import CarteCliquable, GrilleCartes
from ui.champ_emplacement import ChampEmplacement, demander_emplacement

# Dossier de réception choisi avant la règle unique des emplacements (22/12/2026),
# qui refuse désormais espaces, accents et dossiers cachés.
EXPLICATION_DOSSIER_DISTANT_REFUSE = (
    "Le dossier de réception enregistré n'est plus accepté : les chemins du serveur "
    "n'admettent plus ni espace, ni accent, ni dossier caché. La copie de chaque nuit "
    "continue d'arriver dans l'ancien dossier tant que cette étape n'est pas refaite. "
    "Choisissez un nouveau dossier (étape « Choisir le dossier de réception sur le "
    "second serveur »), puis refaites la création du compte restreint : les nouvelles copies iront dans le nouveau dossier, et les anciennes "
    "resteront dans l'ancien, sans plus être nettoyées par la durée de conservation. "
    "Déplacez-les ou supprimez-les vous-même sur le second serveur quand le nouveau "
    "dossier a reçu une première copie."
)
from ui.explications import (
    Depliant,
    VueCommande,
    VueFichier,
    bloc_lisible,
    infobulle_lien,
    tableau_explications,
)
from ui.helpers import (
    DynamicStackedWidget,
    FlowLayout,
    StreamConsole,
    ZoneDefilante,
    adapter_dialogue_ecran,
    confirm_action,
    demander_confiance_cle_hote,
    show_error,
    BarreProgressionChapitres,
    CarteRepliable,
    _appliquer_ombre_carte,
    bouton_copier,
    render_markdown,
)

# Écran d'étape (24/12/2026) : largeurs fixes du rail des étapes et du panneau
# Lexique quand il est à droite, largeur maximale de la colonne de lecture
# (~65-85 caractères par ligne), hauteur du lexique quand il est sous la lecture.
# Les seuils de largeur, eux, vivent dans `core.presentation_etape` (testés).
_LARGEUR_RAIL = 280
# Largeur du bandeau de la bibliothèque à partir de laquelle « État lu sur le
# serveur le … » s'écrit en clair (en dessous : dans la bulle de la ligne).
_LARGEUR_ETAT_LU = 1000
_LARGEUR_LEXIQUE = 300
_LARGEUR_LECTURE = 760
_HAUTEUR_LEXIQUE_BAS = 170

# Onglets de lecture d'une étape, dans l'ordre d'affichage.
_ONGLET_POURQUOI, _ONGLET_COMMANDES, _ONGLET_BLOCS, _ONGLET_PLUS_LOIN, _ONGLET_ECHEC = range(5)
# Noms de la règle `onglet_du_moment` (core/presentation_etape.py).
_NOMS_ONGLETS = {
    _ONGLET_POURQUOI: "pourquoi", _ONGLET_COMMANDES: "commandes", _ONGLET_BLOCS: "blocs",
    _ONGLET_PLUS_LOIN: "plus_loin", _ONGLET_ECHEC: "echec",
}

# Un bouton par rôle de la barre d'action (voir `core.presentation_etape.Bouton`).
_ROLES_BARRE = (
    "arreter_enchainement", "arreter", "decocher", "passer", "ne_plus_ignorer",
    "echec_manuelle", "copier_bilan", "connecter",
    "lire_aide", "verifier", "executer", "reessayer", "cocher", "suivant",
    "voir_app", "ouvrir_parcours", "retour_fiche",      # fiches du catalogue
)
# Style Qt de chaque style de bouton de la barre : un seul bouton plein.
_STYLE_BOUTON_BARRE = {
    "principal": "primary",
    "succes": "vert",
    "secondaire": "secondary",
    "discret": "subtle",
}


def _style_bouton_vert() -> str:
    """Bouton principal vert (étape en place → « Étape suivante »). Le style
    « success » du thème est devenu l'accent bleu (relooking 2026) : on refait
    ici un aplat de réussite avec la même fabrique et les couleurs du thème."""
    return _button_style(
        COLORS["success"], COLORS["on_status"],
        COLORS["success_hover"], COLORS["success_pressed"],
    )
# Libellé du bouton principal « Étape suivante : … » : élidé au-delà (px).
_LARGEUR_MAX_SUIVANT = 300

def _style_carte(nom: str) -> str:
    """Style d'une carte, ciblé par NOM d'objet.

    Le sélecteur `#nom` (et non `QFrame`) évite que le cadre et le fond ne
    descendent sur les enfants qui héritent de QFrame — un QTextBrowser en est
    un, et il hériterait sinon de la bordure de la carte.
    """
    return (
        f"#{nom} {{ background:{COLORS['card_bg']}; "
        f"border:1px solid {COLORS['border']}; border-radius:8px; }}"
    )


# États considérés comme « résolus » : l'enchaînement les saute.
_RESOLUS = frozenset(
    {Etat.DEJA_FAIT, Etat.REUSSIE, Etat.COCHEE, Etat.NON_CONCERNEE, Etat.PASSEE}
)

# Couleur de la pastille par état (COLORS uniquement — jamais de couleur en dur).
_COULEUR_ETAT = {
    Etat.NON_VERIFIEE: COLORS["text_light"],
    Etat.NON_CONCERNEE: COLORS["text_secondary"],
    Etat.PASSEE: COLORS["text_secondary"],
    Etat.DEJA_FAIT: COLORS["success"],
    Etat.REUSSIE: COLORS["success"],
    Etat.COCHEE: COLORS["success"],
    Etat.A_FAIRE: COLORS["warning"],
    Etat.EN_COURS: COLORS["info"],
    Etat.ECHOUEE: COLORS["danger"],
}

_LIBELLE_ETAT = {
    Etat.NON_VERIFIEE: "non vérifiée",
    Etat.NON_CONCERNEE: "non concernée",
    Etat.PASSEE: "ignorée",
    Etat.DEJA_FAIT: "déjà en place",
    Etat.REUSSIE: "réussie",
    Etat.COCHEE: "faite",
    Etat.A_FAIRE: "à faire",
    Etat.EN_COURS: "en cours…",
    Etat.ECHOUEE: "échec",
}

# Serveur visé par une étape, dans un parcours à deux serveurs (rail, surtitre).
_LIBELLE_CIBLE = {"primaire": "Serveur principal", "locale": "Ce PC"}

# Icône de l'état : la couleur ne porte pas seule le sens (daltonisme, écran terne).
_ICONE_ETAT = {
    Etat.NON_VERIFIEE: "○",
    Etat.NON_CONCERNEE: "–",
    Etat.PASSEE: "–",
    Etat.DEJA_FAIT: "✓",
    Etat.REUSSIE: "✓",
    Etat.COCHEE: "✓",
    Etat.A_FAIRE: "○",
    Etat.EN_COURS: "↻",
    Etat.ECHOUEE: "!",
}

# Légende du code couleur, en info-bulle sur chaque pastille (liste des étapes
# ET rangée de titre du détail) : sans elle, le sens d'un point orange ou bleu
# n'est écrit nulle part à l'écran.
_LEGENDE_PASTILLE = (
    "État de l'étape :\n"
    f"{_ICONE_ETAT[Etat.NON_VERIFIEE]} gris clair — {_LIBELLE_ETAT[Etat.NON_VERIFIEE]}\n"
    f"{_ICONE_ETAT[Etat.PASSEE]} gris — {_LIBELLE_ETAT[Etat.NON_CONCERNEE]} / {_LIBELLE_ETAT[Etat.PASSEE]}\n"
    f"{_ICONE_ETAT[Etat.REUSSIE]} vert — {_LIBELLE_ETAT[Etat.DEJA_FAIT]} / {_LIBELLE_ETAT[Etat.REUSSIE]} / {_LIBELLE_ETAT[Etat.COCHEE]}\n"
    f"{_ICONE_ETAT[Etat.A_FAIRE]} orange — {_LIBELLE_ETAT[Etat.A_FAIRE]}\n"
    f"{_ICONE_ETAT[Etat.EN_COURS]} bleu — {_LIBELLE_ETAT[Etat.EN_COURS]}\n"
    f"{_ICONE_ETAT[Etat.ECHOUEE]} rouge — {_LIBELLE_ETAT[Etat.ECHOUEE]}"
)


def _style_pastille_liste(pastille, etat) -> None:
    """Pastille d'une ligne de la liste : icône + couleur (la couleur ne porte
    plus seule le sens)."""
    pastille.setText(_ICONE_ETAT.get(etat, "○"))
    pastille.setStyleSheet(
        f"color:{_COULEUR_ETAT[etat]}; font-size:{FONT_PT}px; font-weight:700; "
        "border:none; background:transparent;"
    )


def _style_badge_etat(etat) -> str:
    """Style « badge » (bordure + texte de la même couleur que la pastille).

    Utilisé pour l'état affiché à côté du titre de l'étape sélectionnée : une
    simple mention en texte gris passait facilement inaperçue.
    """
    couleur = _COULEUR_ETAT[etat]
    return (
        f"color:{couleur}; border:1px solid {couleur}; border-radius:4px; "
        f"padding:1px {GAP_SM}px; font-weight:600; font-size:11px;"
    )


# Jetons qui dépendent des champs optionnels de la connexion des parcours : le
# domaine racine, et la racine des données volumineuses (voir `core/parcours.py`).
_JETON_DOMAINE = "__DOMAINE__"
_JETONS_DONNEES = re.compile(r"__(?:\w+_DATA_DIR|NAVIDROME_MUSIC_DIR|MEDIATHEQUE_DIR)__")


def besoins_champs_optionnels(parcours) -> set[str]:
    """Champs optionnels de la connexion utiles à `parcours` : {"domaine", "donnees"}.

    Fonction PURE : on cherche les jetons dans tout le texte du parcours
    (`repr` d'une dataclass reprend chaque champ, étapes comprises).
    """
    texte = repr(parcours)
    besoins = set()
    if _JETON_DOMAINE in texte:
        besoins.add("domaine")
    if _JETONS_DONNEES.search(texte):
        besoins.add("donnees")
    return besoins


def connexion_preremplie(lire) -> dict | None:
    """Valeurs à proposer dans la carte « Serveur principal » (M8, 22/12/2026).

    `lire(cle)` lit la config du serveur actif. Si l'utilisateur n'a encore
    rien enregistré pour Installation & guides (`install_host` vide), on
    propose le serveur de l'application (Réglages) : hôte, port, compte et
    chemin de clé. Jamais de mot de passe. Rien à proposer (None) si une
    connexion dédiée existe déjà ou si les Réglages n'ont pas d'hôte.
    """
    def texte(cle):
        return unicodedata.normalize("NFKC", str(lire(cle) or "")).strip()

    if texte("install_host"):
        return None
    hote = texte("host")
    if not hote:
        return None
    try:
        port = int(texte("port") or 22)
    except ValueError:
        port = 22
    return {
        "host": hote,
        "port": str(port),
        "user": texte("user"),
        "key": texte("key_path"),
    }


def _etat_bandeau(etat: str) -> str:
    """État de `SshService.etat_change` → état du bandeau de connexion."""
    if etat == "connecté":
        return "connecte"
    if etat == "connexion":
        return "connexion"
    if etat.startswith("erreur"):
        return "erreur"
    return "deconnecte"


def niveau_pastille_serveur(connecte: bool, hote_parcours, hote_appli) -> str:
    """Couleur de la pastille serveur de l'écran d'étape (fonction pure).

    « deconnecte » (gris) ; « meme » (vert) : le parcours vise le serveur de
    l'application ; « autre » (orange) : il vise une autre machine — permis
    (installer un serveur neuf pendant que l'appli reste sur l'ancien), mais à
    voir d'un coup d'œil. L'appli sans serveur configuré ne compte pas comme
    « autre ».
    """
    if not connecte:
        return "deconnecte"
    appli = hote_normalise(hote_appli)
    if appli and hote_normalise(hote_parcours) != appli:
        return "autre"
    return "meme"


def doit_revenir_a_preparer(
    *,
    primaire_connecte: bool,
    parcours_multicible: bool,
    second_connecte: bool,
    parcours_id: str = "",
) -> bool:
    """Décide si la page doit (re)passer sur la bibliothèque des parcours
    (ex-écran « Préparer », remplacé le 24/12/2026) plutôt que de laisser
    afficher — ou continuer d'afficher — l'écran « Dérouler ».

    Fonction PURE, sans Qt : logique décidée avec Yannis le 27/08/2026 (brique
    lisibilité, point 5), testée directement par pytest.

    Deux cas, et deux seulement :
    - le serveur Primaire n'est plus connecté (coupure, redémarrage du serveur,
      mot de passe sudo refusé qui a fait tomber la session…) — aucun geste
      du Déroulé n'est alors possible, y rester ne ferait qu'échouer en
      silence ;
    - le parcours choisi est multi-cible (réplica, second serveur de
      sauvegarde…) et le second serveur n'est PAS déjà connecté. « déjà
      connecté » compte : si les deux liaisons sont déjà en place, rebondir
      vers Préparer serait un aller-retour pour rien.
      Exception : pour "postgresql", l'installation du primaire n'exige pas
      que le réplica soit connecté dès le départ.

    Aucun parcours ne redémarre le serveur lui-même (invariant de
    `parcours/base_saine.py`, verrouillé par ses tests) : une perte de
    connexion est donc TOUJOURS un accident, jamais une étape volontaire — la
    fonction n'a pas à faire de cas particulier pour une coupure « attendue ».
    """
    if not primaire_connecte:
        return True
    if parcours_id == "postgresql":
        return False
    return parcours_multicible and not second_connecte


# Fichier de clés du compte de tunnel (parcours « postgresql »). Une seule
# vérité depuis la brique 63 : le chemin vit dans `core/cles_ssh.py`, où la
# page Sécurité en a besoin comme cible administrable.
CIBLE_CLE_TUNNEL = FICHIER_CLES_TUNNEL


# Style des QTextBrowser pédagogiques (police + fond). Posé sur le WIDGET, pas
# dans `_MARKDOWN_CSS` : `QTextDocument` ignore la règle `body` pour le corps du
# texte, qui retombe alors sur la feuille de style globale — `get_text_edit_style()`
# (common_styles.py) impose Consolas 11px à QTextEdit, dont QTextBrowser hérite.
# Sans ce style ICI, tout le texte pédagogique s'affichait dans la police du
# terminal (constaté le 27/08/2026, sur signalement de Yannis : page « brouillon »).
_STYLE_ZONE_MARKDOWN = (
    "QTextBrowser { background:transparent; border:none; "
    "font-family:'Segoe UI Variable','Segoe UI',sans-serif; font-size:14px; }"
)

_MARKDOWN_CSS = f"""
body {{
  color: {COLORS['text_primary']};
  font-size: 14px;
  line-height: 1.6;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
}}
h1 {{
  color: {COLORS['text_primary']};
  font-size: 24px;
  font-weight: 700;
  margin-top: 16px;
  margin-bottom: 12px;
  border-bottom: 1px solid {COLORS['border']};
  padding-bottom: 6px;
}}
h2 {{
  color: {COLORS['text_primary']};
  font-size: 19px;
  font-weight: 700;
  margin-top: 18px;
  margin-bottom: 10px;
  border-bottom: 1px solid {COLORS['border']};
  padding-bottom: 4px;
}}
h3 {{
  color: {COLORS['text_primary']};
  font-size: 16px;
  font-weight: 600;
  margin-top: 14px;
  margin-bottom: 8px;
}}
p {{
  margin-top: 6px;
  margin-bottom: 10px;
}}
ul, ol {{
  margin-top: 6px;
  margin-bottom: 10px;
}}
li {{
  margin-top: 0px;
  margin-bottom: 0px;
}}
blockquote {{
  color: {COLORS['text_secondary']};
  background-color: {COLORS['bg_alt']};
  border-left: 4px solid {COLORS['info']};
  margin-top: 10px;
  margin-bottom: 12px;
  padding: 8px 14px;
}}
code {{
  color: {COLORS['text_primary']};
  background-color: {COLORS['bg_alt']};
  font-family: Consolas, "Courier New", monospace;
  font-size: 13px;
  padding: 2px 4px;
}}
pre {{
  color: {COLORS['text_primary']};
  background-color: {COLORS['bg_alt']};
  border: 1px solid {COLORS['border']};
  margin-top: 12px;
  margin-bottom: 14px;
  padding: 12px;
}}
table {{
  border-collapse: collapse;
  margin-top: 12px;
  margin-bottom: 14px;
}}
th {{
  font-weight: 600;
  background-color: {COLORS['bg_alt']};
}}
td, th {{
  border: 1px solid {COLORS['border']};
  padding: 6px 10px;
}}
a {{
  color: {COLORS['info']};
  text-decoration: none;
}}
hr {{
  border: none;
  border-top: 1px solid {COLORS['border']};
  margin-top: 16px;
  margin-bottom: 16px;
}}
"""


def _texte_pedagogique() -> QTextBrowser:
    """Zone de texte markdown SANS ascenseur propre : sa hauteur suit le document.

    Toute la colonne de détail vit dans une unique zone de défilement ; un texte
    qui défilerait à l'intérieur (double ascenseur, hauteurs plafonnées au
    jugé) est exactement ce qu'on veut éviter. La hauteur est recalée à chaque
    changement de taille du document — nouveau contenu, ou reflow quand la
    colonne change de largeur.
    """
    zone = QTextBrowser()
    zone.setOpenExternalLinks(True)
    zone.setFrameShape(QFrame.NoFrame)
    zone.setStyleSheet(_STYLE_ZONE_MARKDOWN)
    zone.document().setDefaultStyleSheet(_MARKDOWN_CSS)
    zone.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    zone.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    zone.document().documentLayout().documentSizeChanged.connect(
        lambda taille, z=zone: z.setFixedHeight(int(taille.height()) + 10)
    )
    return zone


class _LabelElide(QLabel):
    """Étiquette d'une ligne, élidée (« … ») à la largeur disponible, texte
    complet en info-bulle. Ne réclame aucune largeur : une barre d'une ligne
    tient ainsi sur un petit écran sans ascenseur horizontal."""

    def __init__(self, texte: str = "", parent=None):
        super().__init__(parent)
        self._complet = ""
        self._info_bulle = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(40)
        self.set_texte(texte)

    def set_texte(self, texte: str, info_bulle: str = "") -> None:
        self._complet = texte or ""
        self._info_bulle = info_bulle
        self._elider()

    def setText(self, texte: str) -> None:  # noqa: N802 — nom imposé par Qt
        self.set_texte(texte)

    def texte_complet(self) -> str:
        return self._complet

    def _elider(self) -> None:
        largeur = max(self.width(), 40)
        affiche = self.fontMetrics().elidedText(self._complet, Qt.ElideRight, largeur)
        super().setText(affiche)
        bulle = self._info_bulle or (self._complet if affiche != self._complet else "")
        self.setToolTip(bulle)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elider()


class _ColonneLaterale(QWidget):
    """Colonne latérale (rail, lexique) : sa largeur voulue, sans l'imposer.

    Une largeur FIXE empêchait la fenêtre de rétrécir d'un coup sous le seuil
    qui la fait disparaître (fenêtre accrochée à une moitié d'écran : la
    largeur minimale du mode « large » l'emportait, et le mode ne changeait
    jamais). Ici la colonne veut sa largeur, peut céder un peu en passant le
    seuil, et `_appliquer_agencement` la retire juste après.
    """

    def __init__(self, largeur: int):
        super().__init__()
        self._largeur = largeur
        self.setMaximumWidth(largeur)

    def sizeHint(self) -> QSize:
        return QSize(self._largeur, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        # Aucune largeur minimale : la page peut toujours rétrécir.
        return QSize(0, super().minimumSizeHint().height())


class _PageDerouler(QWidget):
    """Page « Dérouler » : prévient la page quand sa taille change, pour garder
    le tiroir des étapes (enfant superposé, hors layout) bien placé."""

    def __init__(self, sur_redimensionnement):
        super().__init__()
        self._sur_redimensionnement = sur_redimensionnement

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sur_redimensionnement()


class _DialogueAuthelia(QDialog):
    """Les seules données qu'un humain doit choisir pour installer Authelia."""

    def __init__(self, parent=None, domaine_defaut: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Installer Authelia")
        self.setModal(True)
        adapter_dialogue_ecran(self, 560, 520, largeur_min=360, hauteur_min=300)

        layout = QVBoxLayout(self)
        intro = QLabel(
            "L'application va générer les secrets, valider la configuration, déployer "
            "Authelia et installer les snippets NPM. Aucun fichier existant ne "
            "sera écrasé."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QFormLayout()
        self.domaine = QLineEdit()
        self.domaine.setPlaceholderText("exemple.fr")
        self.portail = QLineEdit()
        self.portail.setPlaceholderText("auth.exemple.fr")
        self.utilisateur = QLineEdit()
        self.utilisateur.setPlaceholderText("yannis")
        self.nom = QLineEdit()
        self.nom.setPlaceholderText("Yannis")
        self.email = QLineEdit()
        self.email.setPlaceholderText("vous@exemple.fr")
        self.mot_de_passe = QLineEdit()
        self.mot_de_passe.setEchoMode(QLineEdit.Password)
        self.confirmation = QLineEdit()
        self.confirmation.setEchoMode(QLineEdit.Password)
        form.addRow("Domaine racine", self.domaine)
        form.addRow("Portail Authelia", self.portail)
        form.addRow("Identifiant", self.utilisateur)
        form.addRow("Nom affiché", self.nom)
        form.addRow("Adresse e-mail", self.email)
        form.addRow("Mot de passe", self.mot_de_passe)
        form.addRow("Confirmer", self.confirmation)
        layout.addLayout(form)

        self.erreur = QLabel("")
        self.erreur.setWordWrap(True)
        self.erreur.setStyleSheet(f"color:{COLORS['danger']};")
        layout.addWidget(self.erreur)

        boutons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        boutons.button(QDialogButtonBox.Ok).setText("Continuer")
        boutons.button(QDialogButtonBox.Cancel).setText("Annuler")
        boutons.accepted.connect(self._accepter)
        boutons.rejected.connect(self.reject)
        layout.addWidget(boutons)

        self.domaine.textChanged.connect(self._proposer_portail)
        self._portail_auto = True
        self.portail.textEdited.connect(lambda _t: setattr(self, "_portail_auto", False))
        # Domaine déclaré sur l'écran de connexion : préremplit le formulaire
        # (et donc, via le signal ci-dessus, le portail) — voir _DialoguePangolin,
        # même mécanique. Champ modifiable, vide si rien n'a été déclaré.
        if domaine_defaut:
            self.domaine.setText(domaine_defaut)

    def _proposer_portail(self, domaine: str) -> None:
        if self._portail_auto:
            self.portail.setText(f"auth.{domaine.strip()}" if domaine.strip() else "")

    def _accepter(self) -> None:
        try:
            authelia.valider_parametres(
                self.domaine.text(), self.portail.text(), self.utilisateur.text(),
                self.nom.text(), self.email.text(),
            )
            authelia.valider_mot_de_passe(
                self.mot_de_passe.text(), self.confirmation.text(),
            )
        except authelia.ErreurAuthelia as exc:
            self.erreur.setText(str(exc))
            return
        self.accept()

    def valeurs(self):
        params = authelia.valider_parametres(
            self.domaine.text(), self.portail.text(), self.utilisateur.text(),
            self.nom.text(), self.email.text(),
        )
        return params, self.mot_de_passe.text()


class _DialoguePangolin(QDialog):
    """Les paramètres indispensables de la recette Pangolin Community."""

    def __init__(self, parent=None, domaine_defaut: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Installer Pangolin")
        self.setModal(True)
        adapter_dialogue_ecran(self, 560, 520, largeur_min=360, hauteur_min=300)
        layout = QVBoxLayout(self)
        intro = QLabel(
            "Cette stack remplacera NPM, Authelia et le WireGuard installés par l'application. "
            "Le DNS du tableau de bord doit déjà pointer vers ce serveur."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        self.domaine = QLineEdit()
        self.domaine.setPlaceholderText("exemple.fr")
        self.tableau = QLineEdit()
        self.tableau.setPlaceholderText("pangolin.exemple.fr")
        self.email = QLineEdit()
        self.email.setPlaceholderText("admin@exemple.fr")
        form.addRow("Domaine racine", self.domaine)
        form.addRow("Tableau de bord", self.tableau)
        form.addRow("E-mail Let's Encrypt", self.email)
        layout.addLayout(form)
        self.erreur = QLabel("")
        self.erreur.setWordWrap(True)
        self.erreur.setStyleSheet(f"color:{COLORS['danger']};")
        layout.addWidget(self.erreur)
        boutons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        boutons.button(QDialogButtonBox.Ok).setText("Continuer")
        boutons.button(QDialogButtonBox.Cancel).setText("Annuler")
        boutons.accepted.connect(self._accepter)
        boutons.rejected.connect(self.reject)
        layout.addWidget(boutons)
        self._tableau_auto = True
        self.domaine.textChanged.connect(self._proposer_tableau)
        self.tableau.textEdited.connect(lambda _t: setattr(self, "_tableau_auto", False))
        # Domaine déclaré sur l'écran de connexion (brique « domaine
        # d'installation ») : préremplit le formulaire (et donc, via le signal
        # ci-dessus, le tableau de bord) pour ne pas le retaper — le champ
        # reste modifiable, et vide si rien n'a été déclaré (comportement
        # inchangé : placeholder « exemple.fr » à titre d'exemple).
        if domaine_defaut:
            self.domaine.setText(domaine_defaut)

    def _proposer_tableau(self, domaine: str) -> None:
        if self._tableau_auto:
            self.tableau.setText(f"pangolin.{domaine.strip()}" if domaine.strip() else "")

    def _accepter(self) -> None:
        try:
            pangolin.valider_parametres(
                self.domaine.text(), self.tableau.text(), self.email.text()
            )
        except pangolin.ErreurPangolin as exc:
            self.erreur.setText(str(exc))
            return
        self.accept()

    def valeurs(self):
        return pangolin.valider_parametres(
            self.domaine.text(), self.tableau.text(), self.email.text()
        )


# Dépôt de la clé publique de CE PC sur le compte SSH (étape « Installer une
# clé SSH ») : la clé arrive par l'entrée standard. Partagé par l'action et
# l'aperçu de sa fenêtre de confirmation.
DEPOT_CLE_PC = (
    "mkdir -p ~/.ssh && chmod 700 ~/.ssh && "
    "cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
)


def construire_depot_cle_tunnel(ligne: str) -> str:
    """Commande qui autorise une ligne de clé (déjà restreinte) sur `pgtunnel`.

    Fonction PURE, donc testable : c'est la seule façon de vérifier le quotage,
    et il est piégeux. La ligne contient `permitopen="127.0.0.1:5432"` — des
    guillemets **doubles** — qui refermeraient trop tôt un `sh -c "…"`. D'où le
    double `shlex.quote` : l'un pour l'argument de `printf`, l'autre pour le
    script entier. Illisible à l'œil, mais l'étape est de type `speciale` : cette
    commande n'est jamais affichée, seul son résultat l'est.

    `>>` et non un réécriture du fichier : plusieurs postes clients peuvent avoir
    leur clé, et on ne veut jamais effacer celle du voisin.
    """
    script = (
        f"install -d -m 700 -o {COMPTE_TUNNEL} -g {COMPTE_TUNNEL} "
        f"/home/{COMPTE_TUNNEL}/.ssh && "
        f"printf '%s\\n' {shlex.quote(ligne)} >> {CIBLE_CLE_TUNNEL} && "
        f"chown {COMPTE_TUNNEL}:{COMPTE_TUNNEL} {CIBLE_CLE_TUNNEL} && "
        f"chmod 600 {CIBLE_CLE_TUNNEL}"
    )
    return f"sudo sh -c {shlex.quote(script)}"


# Options posées devant la clé du PC dans l'authorized_keys de l'initramfs.
OPTIONS_CLE_DROPBEAR = (
    'no-port-forwarding,no-agent-forwarding,no-X11-forwarding,'
    'command="/bin/cryptroot-unlock"'
)


def restreindre_cle_dropbear(ligne_publique: str) -> str:
    """Ajoute `OPTIONS_CLE_DROPBEAR` devant la clé, sauf si la ligne porte déjà
    des options (on ne les écrase jamais : elles ont été choisies à la main)."""
    ligne = (ligne_publique or "").strip()
    if not ligne.startswith(("ssh-", "ecdsa-", "sk-")):
        return ligne
    return f"{OPTIONS_CLE_DROPBEAR} {ligne}"


def construire_depot_cle_dropbear(ligne_publique: str) -> str:
    """Commande qui ajoute la clé PUBLIQUE du PC dans l'initramfs (brique 45).

    Même construction que `construire_depot_cle_tunnel` juste au-dessus : un seul
    `sudo`, la clé en ARGUMENT via `printf` (jamais sur stdin — stdin est réservé
    au mot de passe sudo que `sudo -S` y lit). `>>` et non une réécriture : on ne
    veut jamais effacer une clé déjà présente dans l'initramfs. Rien de secret
    ici : une clé PUBLIQUE est faite pour être publiée, contrairement au mot de
    passe sudo qui protège cette écriture côté serveur.

    Relecture sécurité du 21/12/2026 : la clé est RESTREINTE au seul
    déverrouillage (forme recommandée par le README de dropbear-initramfs de
    Debian). Si la clé privée du PC fuite, elle ne donne plus un shell root dans
    l'initramfs ni de redirection de ports, seulement l'invite de la passphrase.
    L'application lance déjà `cryptroot-unlock` sans pseudo-terminal, c'est donc
    sans effet pour elle. `no-pty` n'est pas mis : une saisie à la main depuis
    un terminal (ssh -p … root@serveur) reste possible.
    """
    script = (
        f"install -d -m 700 {DROPBEAR_DOSSIER} && "
        f"printf '%s\\n' {shlex.quote(restreindre_cle_dropbear(ligne_publique))} >> {DROPBEAR_AUTHORIZED_KEYS} && "
        f"chmod 600 {DROPBEAR_AUTHORIZED_KEYS}"
    )
    return f"sudo sh -c {shlex.quote(script)}"


class FenetreFiche(QWidget):
    """Fenêtre compagnon NON-MODALE : lire une fiche à côté de l'installation.

    Ouverte par un lien `fiche:<id>` d'un parcours (jumeau des liens `lexique:`),
    elle laisse **faire le parcours d'installation en parallèle de son
    explication**. Un `QWidget` de fenêtre (`Qt.Window`) parenté à la page :
    déplaçable (2ᵉ écran possible), avec sa propre entrée dans la barre des tâches,
    et fermée avec l'appli.

    **Lecture seule** — aucun moteur, aucune connexion SSH, aucune commande
    exécutable. La fiche est lue **page par page** (une étape = une page, plus une
    page d'introduction : `pages_fiche`), avec des boutons **Précédent / Suivant**
    en bas : un pavé de texte entier serait décourageant.

    Une **seule** instance est réutilisée : un nouveau lien remplace son contenu
    et la ramène au premier plan, au lieu d'empiler des fenêtres. Elle est
    autonome pour le lexique (les `lexique:` cliqués DANS la fiche s'affichent
    ici même) et pour les renvois `fiche:` (elle bascule alors de fiche).
    """

    def __init__(self, page: "InstallationPage"):
        super().__init__(page, Qt.Window)
        self._page = page
        self._pages: list[tuple[str, str]] = []   # (titre_page, markdown)
        self._i = 0                                # page courante
        self.setWindowTitle("Guide")
        adapter_dialogue_ecran(self, 560, 520, largeur_min=360, hauteur_min=300)

        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 12)
        v.setSpacing(8)

        # Document de lecture : contrairement aux zones de la page (qui suivent la
        # hauteur du document), la fenêtre a sa propre taille — on garde donc
        # l'ascenseur vertical du QTextBrowser.
        self._doc = QTextBrowser()
        self._doc.setOpenLinks(False)          # tous les liens passent par _on_lien
        self._doc.setFrameShape(QFrame.NoFrame)
        self._doc.document().setDefaultStyleSheet(_MARKDOWN_CSS)
        self._doc.setStyleSheet(_STYLE_ZONE_MARKDOWN)
        self._doc.anchorClicked.connect(self._on_lien)
        self._doc.highlighted.connect(lambda url: infobulle_lien(url, self._doc))
        v.addWidget(self._doc, 1)

        # Lexique interne (autonome) : un terme cliqué dans la fiche s'affiche ici,
        # sans dépendre du panneau de la fenêtre principale.
        self._carte_lexique = CarteRepliable("Lexique", deplie=True)
        self._lexique_expl = _texte_pedagogique()
        self._lexique_expl.setOpenLinks(False)
        self._lexique_expl.anchorClicked.connect(self._on_lien)
        self._lexique_expl.highlighted.connect(
            lambda url: infobulle_lien(url, self._lexique_expl)
        )
        self._carte_lexique.ajouter(self._lexique_expl)
        self._carte_lexique.setVisible(False)
        v.addWidget(self._carte_lexique)

        # Barre de navigation : Précédent | position | Suivant.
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
        self._btn_suiv.clicked.connect(lambda: self._aller(1))
        barre.addWidget(self._btn_suiv)
        v.addLayout(barre)

    def afficher(self, parcours, jetons: dict[str, str]) -> None:
        """Charge une fiche à la première page et met la fenêtre au premier plan."""
        self.setWindowTitle(f"Guide — {parcours.titre}")
        self._pages = pages_fiche(parcours, jetons)
        self._i = 0
        self._rendre_page()
        self.show()
        self.raise_()
        self.activateWindow()

    def _rendre_page(self) -> None:
        if not self._pages:
            return
        self._i = max(0, min(self._i, len(self._pages) - 1))
        _titre, corps = self._pages[self._i]
        self._doc.setHtml(render_markdown(corps))
        self._doc.verticalScrollBar().setValue(0)
        self._carte_lexique.setVisible(False)   # une définition appartient à SA page

        nb_etapes = len(self._pages) - 1         # hors page d'introduction
        if self._i == 0:
            self._lbl_pos.setText("Introduction")
        else:
            self._lbl_pos.setText(f"Étape {self._i} / {nb_etapes}")
        self._btn_prec.setEnabled(self._i > 0)
        self._btn_suiv.setEnabled(self._i < len(self._pages) - 1)

    def _aller(self, delta: int) -> None:
        nouveau = self._i + delta
        if 0 <= nouveau < len(self._pages):
            self._i = nouveau
            self._rendre_page()

    def _on_lien(self, url) -> None:
        scheme = url.scheme()
        if scheme == "lexique":
            self._montrer_definition(url.path())
        elif scheme == "fiche":
            self._page._ouvrir_fiche(url.path())   # bascule vers une autre fiche
        elif scheme == "tunnel":
            self._page._ouvrir_par_tunnel(url.path())   # redirection SSH + navigateur
        else:
            QDesktopServices.openUrl(url)

    def _montrer_definition(self, terme: str) -> None:
        defi = definition_lexique(terme) or f"_Définition à écrire : « {terme} »._"
        self._carte_lexique.set_titre(f"Lexique — {terme}")
        self._lexique_expl.setHtml(render_markdown(defi))
        self._carte_lexique.setVisible(True)
        self._carte_lexique.set_deplie(True)


# Overhead vertical (px) que la QSS de `QListWidget::item` (common_styles.py)
# retire à l'espace réellement disponible pour le widget d'une ligne :
# `padding: 5px 8px` (5+5) + `margin: 1px 2px` (1+1) = 12. À ajuster si cette
# règle QSS change — sinon `_ListeSommaire` recommence à rogner ses lignes.
_MARGE_ITEM_LISTE = 12


class _ListeSommaire(QListWidget):
    """Sommaire des étapes dont les lignes (widgets custom, voir `_ligne_etape`)
    suivent la largeur de la colonne.

    Par défaut, un `QListWidgetItem` garde le `sizeHint` calculé à sa création
    (largeur intégrale du titre) : un titre un peu long imposait sa largeur à
    toute la liste, d'où un ascenseur horizontal et des titres tronqués au lieu
    de passer à la ligne (rapporté par Yannis le 27/08/2026). Recalé à chaque
    redimensionnement — au premier affichage ET quand l'utilisateur déplace le
    splitter sommaire/détail.

    PIÈGE 1 : `widget.sizeHint()` est la taille « naturelle » du widget — sur
    une seule ligne, comme si le mot-clé n'était pas encore contraint — et ne
    tient PAS compte de la largeur qu'on vient de fixer avec `setFixedWidth`.
    Une ligne à deux lignes de titre (le badge « optionnelle » suffit à en
    provoquer une) se retrouvait donc tronquée dans une hauteur d'une seule
    ligne (rapporté par Yannis le 28/08/2026). `heightForWidth(largeur)` est le
    bon appel : lui seul redemande sa hauteur au layout POUR cette largeur, et
    donc au `QLabel` du titre (`setWordWrap(True)`), qui sait recalculer son
    nombre de lignes.

    PIÈGE 2, une fois le premier corrigé : le `sizeHint` d'un item est la
    hauteur de la RANGÉE entière, `padding`/`margin` QSS compris
    (`QListWidget::item`, `common_styles.py` : `padding: 5px 8px; margin: 1px
    2px;`, soit `_MARGE_ITEM_LISTE` = 12 px de haut en bas) — alors que
    `heightForWidth` ne donne que la hauteur dont le WIDGET a besoin. Sans
    rajouter cette marge, la rangée restait 12 px trop courte pour son propre
    contenu, qui se retrouvait rogné pile au même endroit qu'avant le premier
    correctif (même symptôme, cause différente — vérifié en comparant
    `item.sizeHint()` à la taille réelle du widget affiché).
    """

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        largeur = max(self.viewport().width() - 4, 100)
        for i in range(self.count()):
            item = self.item(i)
            widget = self.itemWidget(item)
            if widget is None:
                continue
            widget.setFixedWidth(largeur)
            hauteur = widget.heightForWidth(largeur)
            if hauteur <= 0:
                hauteur = widget.sizeHint().height()
            item.setSizeHint(QSize(largeur, max(hauteur + _MARGE_ITEM_LISTE, 40)))


class _LabelCliquable(_LabelElide):
    """Libellé élidé qui réagit au clic : le rappel du serveur, dans la barre
    de l'écran d'étape, ouvre la connexion des parcours."""

    clique = Signal()

    def __init__(self, texte: str = "", parent=None):
        super().__init__(texte, parent)
        self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, event) -> None:  # noqa: N802 — nom imposé par Qt
        if event.button() == Qt.LeftButton:
            self.clique.emit()
        super().mousePressEvent(event)


def _style_pastille_avancement(avancement: str) -> str:
    """« En cours » / « Fait » / « Pas commencé » : fond doux, texte franc."""
    fond, texte = {
        bp.EN_COURS: ("primary_soft", "primary"),
        bp.FAIT: ("success_soft", "success"),
    }.get(avancement, ("bg_alt", "text_secondary"))
    return (
        f"background:{COLORS[fond]}; color:{COLORS[texte]}; border:none; "
        f"border-radius:{RADIUS_PILL}px; padding:1px {GAP_SM}px; "
        f"font-size:{FONT_PT_XS}px; font-weight:600;"
    )


def _style_mention_discrete() -> str:
    return (
        f"background:{COLORS['bg_alt']}; color:{COLORS['text_secondary']}; "
        f"border:1px solid {COLORS['border']}; border-radius:{RADIUS_PILL}px; "
        f"padding:0px {PAD_V}px; font-size:{FONT_PT_XS}px;"
    )


class _CarteParcours(CarteCliquable):
    """Une carte de la bibliothèque des parcours (24/12/2026) : titre sans
    numéro, accroche, avancement, barre par chapitre, nombre d'étapes.

    Toute la carte est cliquable, et activable au clavier (Tab puis Entrée ou
    Espace) : elle émet `ouvrir(parcours_id)`, la page ouvre l'écran d'étape.
    """

    # « Vérifier » (cartes de « Monter son serveur ») : la page vérifie tout le parcours.
    verifier = Signal(str)

    def __init__(self, parcours, *, numero: int = 0, deux_serveurs: bool = False,
                 avec_verifier: bool = False, parent=None):
        titre = bp.titre_carte(parcours)
        super().__init__(parcours.parcours_id, titre, parent)
        self.parcours = parcours
        self.parcours_id = parcours.parcours_id

        v = QVBoxLayout(self)
        v.setContentsMargins(PAD_H, GAP, PAD_H, GAP)
        v.setSpacing(PAD_V)

        tete = QHBoxLayout()
        tete.setSpacing(GAP_SM)
        if numero:
            # Rang dans « Monter son serveur » : l'ordre conseillé reste lisible
            # alors que le titre n'a plus son numéro.
            cote = TAILLE_ICONE_CARTE
            badge = QLabel(str(numero))
            badge.setAlignment(Qt.AlignCenter)
            badge.setFixedSize(cote, cote)
            badge.setStyleSheet(
                f"background:{COLORS['primary_soft']}; color:{COLORS['primary']}; "
                f"border-radius:{cote // 2}px; font-weight:700; font-size:{FONT_PT_SM}px;"
            )
            tete.addWidget(badge, 0, Qt.AlignTop)
        self._lbl_titre = QLabel(titre)
        self._lbl_titre.setWordWrap(True)
        self._lbl_titre.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-size:{FONT_PT_CARTE}px; font-weight:700;"
        )
        tete.addWidget(self._lbl_titre, 1)
        v.addLayout(tete)

        self._lbl_accroche = QLabel(bp.accroche(parcours))
        self._lbl_accroche.setWordWrap(True)
        self._lbl_accroche.setStyleSheet(
            f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_SM}px;"
        )
        v.addWidget(self._lbl_accroche)
        # La barre et le pied restent en bas : alignés d'une carte à l'autre.
        v.addStretch(1)

        self._barre = BarreProgressionChapitres()
        v.addWidget(self._barre)

        pied = QHBoxLayout()
        pied.setSpacing(PAD_V)
        # Élidée : « 8/21 en place · vérifié le … » ne doit jamais élargir la carte.
        self._lbl_mention = _LabelElide()
        self._lbl_mention.setStyleSheet(
            f"color:{COLORS['text_light']}; font-size:{FONT_PT_XS}px;"
        )
        pied.addWidget(self._lbl_mention, 1)
        # Avancement en bas, pas à côté du titre : sur une carte étroite, il
        # forçait le titre sur trois lignes.
        self._pastille = QLabel()
        pied.addWidget(self._pastille)
        self._pastille.setVisible(False)
        if deux_serveurs:
            serveurs = QLabel("2 serveurs")
            serveurs.setToolTip("Ce parcours agit aussi sur un second serveur.")
            serveurs.setStyleSheet(_style_mention_discrete())
            pied.addWidget(serveurs)
        self._btn_verifier = None
        if avec_verifier:
            # Discret : la carte reste d'abord un lien vers le parcours.
            self._btn_verifier = QPushButton("Vérifier")
            apply_button_style_to_widget(self._btn_verifier, "subtle")
            self._btn_verifier.setCursor(Qt.PointingHandCursor)
            self._btn_verifier.setToolTip(
                "Vérifier tout ce parcours sur le serveur (lecture seule) : ce qui est "
                "déjà en place, ce qui reste à faire."
            )
            self._btn_verifier.clicked.connect(lambda: self.verifier.emit(self.parcours_id))
            pied.addWidget(self._btn_verifier)
        v.addLayout(pied)
        self._poser_style()

    def maj(self, resume) -> None:
        """Avancement connu (`core.bibliotheque_parcours.resume_parcours`)."""
        libelle = bp.LIBELLE_AVANCEMENT.get(resume.avancement, "")
        self._pastille.setText(libelle)
        self._pastille.setStyleSheet(_style_pastille_avancement(resume.avancement))
        self._pastille.setVisible(bool(libelle))
        self._barre.set_segments(list(resume.segments))
        # Date de la vérification rangée sur le serveur : à la suite, élidée sur
        # une carte étroite (en bulle alors).
        if resume.verifie_le:
            self._lbl_mention.set_texte(
                f"{resume.mention} · vérifié le {resume.verifie_le}",
                f"{resume.mention}, d'après la vérification du {resume.verifie_le}",
            )
        else:
            self._lbl_mention.set_texte(resume.mention)

    def set_compacte(self, compacte: bool) -> None:
        """Page étroite : l'accroche se retire, la carte garde l'essentiel."""
        self._lbl_accroche.setVisible(not compacte)


class _PastilleFiche(QPushButton):
    """Une fiche d'usage, en pastille légère : son titre, l'accroche en bulle.
    Pas d'avancement : une fiche se lit, elle ne se « termine » pas."""

    def __init__(self, parcours, parent=None):
        super().__init__(bp.titre_carte(parcours), parent)
        self.parcours = parcours
        self.parcours_id = parcours.parcours_id
        self.filtree = False
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(bp.accroche(parcours))
        self.setStyleSheet(
            f"QPushButton {{ background:{COLORS['bg_alt']}; color:{COLORS['text_primary']}; "
            f"border:1px solid {COLORS['border']}; border-radius:{RADIUS_PILL}px; "
            f"padding:{PAD_XS}px {GAP_MD}px; font-size:{FONT_PT_SM}px; }}"
            f"QPushButton:hover {{ border-color:{COLORS['primary']}; color:{COLORS['primary']}; }}"
            f"QPushButton:focus {{ border-color:{COLORS['border_focus']}; }}"
        )


# Étapes qui coupent la connexion SSH par mot de passe (parcours Base saine).
# Juste avant de les exécuter, la page REFAIT un essai de connexion avec la clé
# de CE PC (revue sécurité du 10/11/2026) : l'étape « clé SSH » peut être au
# vert sans que ce PC ait été testé dans cette session (« Tout vérifier », clé
# posée lors d'une session précédente…). Si l'essai échoue, rien n'est exécuté.
_ETAPES_COUPANT_LE_MOT_DE_PASSE = frozenset({"durcir_sshd"})


class InstallationPage(QWidget):
    """Page de l'assistant d'installation."""

    # Résultat du test de clé SSH, marshalé depuis un thread → thread UI
    # (etape_id, ok, message). Voir _action_installer_cle_ssh.
    _resultat_cle = Signal(str, bool, str)

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._config = services.config
        # Détection du mode simulation : en --fake, le service principal de l'appli
        # est un FakeSshService. La connexion cible reste néanmoins DÉDIÉE.
        self._fake = isinstance(services.ssh, FakeSshService)
        # Actions du parcours « Coffre hors-site » (modules/coffre_parcours.py).
        self._actions_coffre = ActionsCoffre(self)
        # Moteur dont la fenêtre de confirmation attend son aperçu (lecture
        # serveur en cours) : un second clic pendant ce temps est ignoré.
        self._apercu_en_attente = None
        # Aperçu d'étape spéciale demandé dans l'onglet « Ce que l'appli va
        # faire » : jeton de l'onglet affiché (une réponse tardive est jetée).
        self._apercu_onglet = None

        self._parcours_charges = charger_tous_les_parcours()  # [(Parcours, etat, checks)]
        self._ssh = None                # service dédié (créé à la connexion)
        self._ssh_reel = None           # service réel réutilisé entre parcours
        self._ssh_second = None        # service dédié réplica (créé à la connexion)
        self._ssh_second_reel = None   # service réel réplica réutilisé entre parcours
        self._engine: DeroulementParcours | None = None
        # Vrai quand l'utilisateur a ouvert Dérouler SANS connexion, pour lire
        # le parcours (06/12/2026) : quelqu'un qui n'a pas encore de serveur doit
        # pouvoir lire « Installer Ubuntu Server » et « Première connexion », qui
        # se font justement avant toute connexion. Tant qu'il est vrai, le
        # retour automatique sur Préparer (perte de connexion) ne s'applique pas.
        self._lecture_sans_connexion = False
        # Mot de passe sudo par serveur cible (mémoire seulement). Le primaire et
        # le second serveur ont chacun leur compte Ubuntu, donc leur propre mot
        # de passe sudo : les confondre donnait « sudo: Authentication failed »
        # sur le réplica.
        self._sudo_pw_par_cible: dict[str, str] = {}
        # Secret refusé par sudo, par cible. Tant que le champ de connexion
        # contient encore exactement cette valeur, il ne doit plus être ressemé
        # automatiquement dans le moteur.
        self._sudo_refuse_par_cible: dict[str, str] = {}
        self._fenetre_fiche: FenetreFiche | None = None  # compagnon « Guide » (réutilisée)

        self._pastilles: dict[str, QLabel] = {}   # etape_id → pastille
        # Un chapitre de la liste : (Chapitre, en-tête QListWidgetItem ou None),
        # pour le compteur « 1/2 » et la barre segmentée (voir _maj_chapitres).
        self._chapitres_liste: list = []
        self._items: dict[str, QListWidgetItem] = {}
        self._row_to_etape: dict[int, object] = {}  # ligne de liste → Etape (les en-têtes de chapitre décalent les numéros)
        self._etape_courante: str | None = None
        self._enchainer_actif = False
        self._enchainer_attente: str | None = None
        self._enchainer_rang = 0        # « Enchaînement · étape i sur n »
        self._enchainer_total = 0
        # Dernière ligne utile reçue par étape : la raison courte d'un échec,
        # montrée dans la barre d'action (etape_id → texte).
        self._raison_echec: dict[str, str] = {}
        self._cles_en_test: dict[str, str] = {}   # etape_id → chemin clé privée
        # Étapes qui coupent le mot de passe, en attente du nouvel essai de clé
        # (voir `_lancer_execution`).
        self._coupures_en_attente: set[str] = set()

        # Bibliothèque des parcours (24/12/2026) : plus de sélecteur, le parcours
        # courant est celui qu'on a ouvert depuis une carte ("" : aucun encore).
        self._catalogue = {charge[0].parcours_id: charge[0] for charge in self._parcours_charges}
        self._parcours_id_courant = ""
        # Les parcours présentés en catalogue : une vitrine, une fiche par logiciel.
        self._cat = CatalogueParcours(self)
        # Ce que la page a appris pendant la session, par parcours (moteurs
        # successifs) : la progression des cartes (`resume_parcours`).
        self._etats_memoire: dict[str, dict] = {}
        # Parcours pour lesquels domaine / racine des données ont déjà été
        # demandés avant le premier geste, et ceux où le second serveur l'a été.
        self._optionnels_demandes: set[str] = set()
        self._second_demande: set[str] = set()
        # État des connexions des parcours, pour le bandeau ("connexion",
        # "erreur", "deconnecte" ; « connecté » se lit sur le service).
        self._etat_primaire = "deconnecte"
        self._etat_second = "deconnecte"
        self._reprise = None
        self._fermer_dialogue_si_connecte = False
        # État des parcours rangé sur le serveur (24/12/2026) : profil si les
        # parcours visent le serveur de l'appli, sinon le fichier de l'autre
        # serveur (voir ui/etat_parcours_magasin.py).
        self._magasin = MagasinEtatParcours(
            self._config, self, getattr(services, "etat_serveur_lu_le", None)
        )
        self._magasin.change.connect(self._planifier_maj_etat_range)
        # « Tout vérifier » en cours : (parcours_id, valeurs rangées avant, changements).
        self._verification_globale = None
        # « Vérifier » d'une carte : parcours à vérifier dès que son moteur existe.
        self._verifier_apres_moteur = ""
        # Commande qui tourne, par étape : (rang, total, légende) — « Commande
        # 2 sur 3 · … » et la barre déterminée de la barre d'action.
        self._commande_en_cours: dict[str, tuple[int, int, str]] = {}

        self._resultat_cle.connect(self._on_resultat_cle)
        self._build()
        self._viser_magasin()
        self._rafraichir_bibliotheque()

    # ======================================================================
    #                              CONSTRUCTION UI
    # ======================================================================
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 8, 16, 12)
        layout.setSpacing(10)

        # Titre de la page et recherche, sur une ligne (bibliothèque seulement).
        self._tete_page = QWidget()
        tete = QHBoxLayout(self._tete_page)
        tete.setContentsMargins(0, 0, 0, 0)
        tete.setSpacing(GAP)
        self._btn_bibliotheque = QPushButton("‹ Parcours")
        apply_button_style_to_widget(self._btn_bibliotheque, "secondary")
        self._btn_bibliotheque.setToolTip("Revenir à la bibliothèque des parcours")
        self._btn_bibliotheque.clicked.connect(self._fermer_catalogue)
        tete.addWidget(self._btn_bibliotheque)
        self._btn_bibliotheque.setVisible(False)
        titre = QLabel("Installation & guides")
        apply_title_style_to_label(titre, "main")
        tete.addWidget(titre)
        tete.addStretch(1)
        self._recherche = QLineEdit()
        self._recherche.setPlaceholderText("Chercher un parcours ou une fiche…")
        self._recherche.setClearButtonEnabled(True)
        self._recherche.setMinimumWidth(180)
        self._recherche.setMaximumWidth(360)
        self._recherche.textChanged.connect(self._filtrer_bibliotheque)
        tete.addWidget(self._recherche, 1)
        layout.addWidget(self._tete_page)
        self._titre_page = titre
        self._layout_page = layout

        # Deux écrans : la bibliothèque des parcours (bandeau de connexion +
        # cartes, 24/12/2026, remplace « Préparer ») et l'écran d'étape
        # « Dérouler ». Le dialogue de connexion d'abord : il porte les champs
        # (hôte, compte…) que les deux écrans lisent.
        self._dialogue_connexion = self._build_dialogue_connexion()
        self._stack_principal = DynamicStackedWidget()
        self._page_bibliotheque = self._build_page_bibliotheque()
        self._page_derouler = self._build_page_derouler()
        self._stack_principal.addWidget(self._page_bibliotheque)
        self._stack_principal.addWidget(self._page_derouler)
        layout.addWidget(self._stack_principal, 1)
        # Sur « Dérouler », le titre de la page s'efface : la barre du parcours
        # porte déjà le titre du parcours, et la lecture gagne une ligne.
        self._stack_principal.currentChanged.connect(self._placer_titre_page)
        self._placer_titre_page()

        self._maj_disponibilite()

    def _placer_titre_page(self, _index: int = 0) -> None:
        """Titre et recherche : sur la bibliothèque et le catalogue, masqués sur
        « Dérouler ». Le même champ cherche dans l'une ou dans l'autre."""
        catalogue = self._cat.ouverte
        self._btn_bibliotheque.setVisible(catalogue)
        self._titre_page.setText("Catalogue" if catalogue else "Installation & guides")
        self._recherche.setPlaceholderText(
            "Un logiciel, un besoin, ou ce qu'il remplace : Spotify, Doodle…" if catalogue
            else "Chercher un parcours, un logiciel ou une fiche…"
        )
        self._recherche.setToolTip(
            "Cherche dans tout le catalogue : nom, usage, et ce que le logiciel remplace."
            if catalogue else
            "Cherche dans le titre et la présentation de chaque parcours, sans tenir "
            "compte des accents ni des majuscules."
        )
        self._tete_page.setVisible(
            self._stack_principal.currentWidget() is not self._page_derouler
        )

    # ======================================================================
    #             BIBLIOTHÈQUE DES PARCOURS (écran d'accueil de la page)
    # ======================================================================
    def _build_page_bibliotheque(self) -> QWidget:
        """Bibliothèque des parcours (24/12/2026, maquette validée par Yannis).

        En haut, hors défilement, le bandeau de connexion (sur quel serveur les
        parcours s'exécutent). Dessous, dans une zone qui défile : la carte
        « Reprendre », « Monter son serveur » (les trois parcours du chemin
        conseillé, reliés par des flèches), puis « Ajouter des services »,
        « Protéger ses données » et les fiches d'usage. Un clic sur une carte
        ouvre l'écran d'étape du parcours. Toute la disposition découle de la
        largeur (`_appliquer_agencement_bibliotheque`).
        """
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(GAP)
        self._bandeau = self._build_bandeau()
        v.addWidget(self._bandeau)

        self._zone_biblio = ZoneDefilante()
        # Sous le même bandeau de connexion : la bibliothèque, ou le catalogue.
        self._pile_biblio = DynamicStackedWidget()
        self._pile_biblio.addWidget(self._zone_biblio)
        self._pile_biblio.addWidget(self._cat.construire_vitrine())
        v.addWidget(self._pile_biblio, 1)
        contenu = self._zone_biblio.nouveau_contenu(marges=(0, 0, 0, GAP), espacement=GAP_LG)

        rangees = bp.ranger_parcours(
            [charge[0] for charge in self._parcours_charges], fake=self._fake
        )
        # Une seule carte pour tous les parcours présentés en catalogue.
        rangees = cl.regrouper_familles(rangees, self._cat.vitrine_parcours)
        self._cartes_biblio: list = []      # toutes les cartes (avancement à jour)
        self._carte_reprendre = self._build_carte_reprendre()
        contenu.addWidget(self._carte_reprendre)
        self._carte_reprendre.setVisible(False)
        contenu.addWidget(self._build_section_monter(rangees[bp.FAMILLE_MONTER]))

        # Page étroite : un sélecteur à trois onglets, une seule famille visible.
        self._familles_onglets = (bp.FAMILLE_AJOUTER, bp.FAMILLE_PROTEGER, bp.FAMILLE_FICHES)
        self._switch_familles = SegmentedSwitch(
            [bp.TITRE_FAMILLE[f] for f in self._familles_onglets], style="underline"
        )
        self._switch_familles.changed.connect(
            lambda _i: self._appliquer_agencement_bibliotheque()
        )
        contenu.addWidget(self._switch_familles)

        self._sections: dict[str, QWidget] = {}
        self._rangee_sections = QBoxLayout(QBoxLayout.LeftToRight)
        self._rangee_sections.setSpacing(GAP_XL)
        for famille, etirement in ((bp.FAMILLE_AJOUTER, 3), (bp.FAMILLE_PROTEGER, 2)):
            section = self._build_section(famille, rangees[famille])
            self._rangee_sections.addWidget(section, etirement, Qt.AlignTop)
        contenu.addLayout(self._rangee_sections)
        contenu.addWidget(self._build_section(bp.FAMILLE_FICHES, rangees[bp.FAMILLE_FICHES]))

        self._lbl_aucun_resultat = QLabel()
        self._lbl_aucun_resultat.setWordWrap(True)
        self._lbl_aucun_resultat.setStyleSheet(
            f"color:{COLORS['text_secondary']}; font-size:{FONT_PT}px;"
        )
        contenu.addWidget(self._lbl_aucun_resultat)
        self._lbl_aucun_resultat.setVisible(False)
        contenu.addStretch(1)
        return page

    def _titre_section(self, texte: str, sous_titre: str = "") -> QWidget:
        bloc = QWidget()
        v = QVBoxLayout(bloc)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        titre = QLabel(texte)
        apply_title_style_to_label(titre, "section")
        v.addWidget(titre)
        if sous_titre:
            sous = QLabel(sous_titre)
            sous.setWordWrap(True)
            sous.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_SM}px;")
            v.addWidget(sous)
        return bloc

    def _build_section_monter(self, parcours_liste) -> QWidget:
        """« Monter son serveur » : les trois parcours dans l'ordre conseillé,
        en une rangée reliée par des flèches (page large) ou en trois cartes
        compactes, sans accroche (page étroite)."""
        section = QWidget()
        v = QVBoxLayout(section)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(GAP_SM)
        v.addWidget(self._titre_section(
            bp.TITRE_FAMILLE[bp.FAMILLE_MONTER],
            "Le chemin conseillé, dans l'ordre : chaque parcours s'appuie sur le précédent.",
        ))
        rangee = QHBoxLayout()
        rangee.setSpacing(PAD_V)
        self._cartes_monter: list = []
        self._fleches_monter: list = []
        for rang, parcours in enumerate(parcours_liste):
            if rang:
                fleche = QLabel("→")
                fleche.setStyleSheet(
                    f"color:{COLORS['text_light']}; font-size:{FONT_PT_SECTION}px; font-weight:700;"
                )
                fleche.setAlignment(Qt.AlignCenter)
                rangee.addWidget(fleche)
                self._fleches_monter.append(fleche)
            carte = _CarteParcours(
                parcours, numero=bp.numero_dans_famille(parcours.parcours_id) or rang + 1,
                deux_serveurs=bp.est_multicible(parcours), avec_verifier=True, parent=section,
            )
            carte.ouvrir.connect(self._ouvrir_parcours)
            carte.verifier.connect(self._verifier_depuis_carte)
            rangee.addWidget(carte, 1)
            self._cartes_monter.append(carte)
            self._cartes_biblio.append(carte)
        v.addLayout(rangee)
        self._section_monter = section
        # La section n'a pas encore de parent : la montrer ici (setVisible(True))
        # en ferait une fenêtre indépendante qui clignote. On ne fait que la
        # cacher si elle est vide ; l'appelant l'ajoute ensuite à la page.
        if not parcours_liste:
            section.setVisible(False)
        return section

    def _build_section(self, famille: str, parcours_liste) -> QWidget:
        """Une famille : titre, puis une grille de cartes — ou, pour les fiches
        d'usage, des pastilles légères qui passent à la ligne."""
        section = QWidget()
        v = QVBoxLayout(section)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(GAP_SM)
        sous_titre = {
            bp.FAMILLE_AJOUTER: "Une fois le serveur monté : des logiciels à déployer, à la carte.",
            bp.FAMILLE_PROTEGER: "Une copie de vos sauvegardes hors de ce serveur.",
            bp.FAMILLE_FICHES: "À lire quand le serveur tourne : publier, surveiller, reprendre "
                               "après un incident.",
        }.get(famille, "")
        section.entete = self._titre_section(bp.TITRE_FAMILLE[famille], sous_titre)
        v.addWidget(section.entete)
        if famille == bp.FAMILLE_FICHES:
            conteneur = QWidget()
            flux = FlowLayout(conteneur, espacement=GAP_SM, centrer=False)
            elements = []
            for parcours in parcours_liste:
                pastille = _PastilleFiche(parcours, parent=conteneur)
                pastille.clicked.connect(
                    lambda _c=False, pid=parcours.parcours_id: self._ouvrir_parcours(pid)
                )
                flux.addWidget(pastille)
                elements.append(pastille)
            v.addWidget(conteneur)
            section.grille = None
            section.elements = elements
        else:
            grille = GrilleCartes(section)
            for parcours in parcours_liste:
                carte = _CarteParcours(
                    parcours, deux_serveurs=bp.est_multicible(parcours), parent=grille
                )
                carte.ouvrir.connect(self._ouvrir_parcours)
                grille.ajouter(carte)
                self._cartes_biblio.append(carte)
            v.addWidget(grille)
            section.grille = grille
            section.elements = grille.elements()
        # Pas encore de parent : cacher seulement (voir _build_section_monter).
        if not parcours_liste:
            section.setVisible(False)
        self._sections[famille] = section
        return section

    def _build_carte_reprendre(self) -> QFrame:
        """Carte « Reprendre » : le dernier parcours ouvert sur ce serveur et sa
        prochaine étape, en aplat d'accent. Masquée s'il n'y a rien à reprendre."""
        cadre = QFrame()
        cadre.setObjectName("carteReprendre")
        cadre.setStyleSheet(
            f"#carteReprendre {{ background:{COLORS['primary']}; border:none; "
            f"border-radius:{RADIUS}px; }}"
            f"#carteReprendre QLabel {{ color:{COLORS['on_primary']}; background:transparent; "
            "border:none; }"
        )
        h = QHBoxLayout(cadre)
        h.setContentsMargins(GAP_LG, GAP, PAD_H, GAP)
        h.setSpacing(GAP)
        colonne = QVBoxLayout()
        colonne.setSpacing(1)
        surtitre = QLabel("Reprendre là où vous en étiez")
        surtitre.setStyleSheet(f"font-size:{FONT_PT_XS}px; font-weight:600;")
        colonne.addWidget(surtitre)
        self._lbl_reprendre_titre = _LabelElide()
        self._lbl_reprendre_titre.setStyleSheet(f"font-size:{FONT_PT_MOYEN}px; font-weight:700;")
        colonne.addWidget(self._lbl_reprendre_titre)
        self._lbl_reprendre_etape = _LabelElide()
        self._lbl_reprendre_etape.setStyleSheet(f"font-size:{FONT_PT_SM}px;")
        colonne.addWidget(self._lbl_reprendre_etape)
        h.addLayout(colonne, 1)
        self._btn_reprendre = QPushButton("Reprendre")
        apply_button_style_to_widget(self._btn_reprendre, "secondary")
        self._btn_reprendre.clicked.connect(self._reprendre)
        h.addWidget(self._btn_reprendre, 0, Qt.AlignVCenter)
        return cadre

    # ------------------------------------------------------------ bandeau
    def _build_bandeau(self) -> QFrame:
        """Bandeau de connexion, toujours visible sur la bibliothèque : sur quel
        serveur les parcours s'exécutent. Deux lignes au plus (un parcours à
        deux serveurs ouvert) ; le texte vient de `bp.bandeau_connexion`."""
        cadre = QFrame()
        cadre.setObjectName("bandeauConnexion")
        v = QVBoxLayout(cadre)
        v.setContentsMargins(PAD_H, PAD_XS, PAD_V, PAD_XS)
        v.setSpacing(0)
        self._lignes_bandeau: list = []
        for rang in range(2):
            ligne = QWidget()
            h = QHBoxLayout(ligne)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(GAP_SM)
            point = QLabel("●")
            h.addWidget(point)
            texte = _LabelElide()
            texte.setStyleSheet(f"color:{COLORS['text_primary']}; font-size:{FONT_PT_SM}px;")
            h.addWidget(texte, 1)
            bouton = QPushButton()
            apply_button_style_to_widget(bouton, "secondary")
            bouton.clicked.connect(lambda _c=False, r=rang: self._sur_bouton_bandeau(r))
            h.addWidget(bouton)
            bouton.setVisible(False)
            if rang == 0:
                # « État lu sur le serveur le … » : discret, à droite (page large).
                self._lbl_etat_lu = QLabel()
                self._lbl_etat_lu.setStyleSheet(
                    f"color:{COLORS['text_light']}; font-size:{FONT_PT_XS}px;"
                )
                h.addWidget(self._lbl_etat_lu)
                self._btn_autre_serveur = QPushButton("Autre serveur…")
                apply_button_style_to_widget(self._btn_autre_serveur, "subtle")
                self._btn_autre_serveur.setToolTip(
                    "Viser un autre serveur pour les parcours (par exemple une machine "
                    "neuve), sans changer celui du reste de l'appli."
                )
                self._btn_autre_serveur.clicked.connect(
                    lambda: self._ouvrir_dialogue_connexion("primaire")
                )
                h.addWidget(self._btn_autre_serveur)
            v.addWidget(ligne)
            self._lignes_bandeau.append((ligne, point, texte, bouton))
        return cadre

    def _etat_connexion_principale(self) -> str:
        return "connecte" if self.is_connected() else self._etat_primaire

    def _maj_bandeau(self) -> None:
        if not hasattr(self, "_lignes_bandeau"):
            return
        multicible = bool(self._parcours_id_courant) and self._est_multicible()
        nom = getattr(self._config, "nom_profil_actif", lambda: "")() or ""
        bandeau = bp.bandeau_connexion(
            etat=self._etat_connexion_principale(),
            hote=self._in_host.text().strip(),
            user=self._in_user.text().strip() or "root",
            nom_profil=nom,
            hote_appli=self._config.get("host") or "",
            user_appli=self._config.get("user") or "",
            port=self._in_port.text().strip(),
            port_appli=self._config.get("port") or 22,
            multicible=multicible,
            etat_second="connecte" if self._second_connecte() else self._etat_second,
            hote_second=self._in_second_host.text().strip(),
            user_second=self._in_second_user.text().strip() or "root",
        )
        niveaux = {ligne.niveau for ligne in bandeau.lignes}
        if "erreur" in niveaux:
            fond, bord = COLORS["danger_soft"], COLORS["danger"]
        elif "autre" in niveaux:
            fond, bord = COLORS["warning_soft"], COLORS["warning"]
        else:
            fond, bord = COLORS["bg_alt"], COLORS["border"]
        self._bandeau.setStyleSheet(
            f"#bandeauConnexion {{ background:{fond}; border:1px solid {bord}; "
            f"border-radius:{RADIUS}px; }}"
            "#bandeauConnexion QLabel { background:transparent; border:none; }"
        )
        couleur = {
            "meme": COLORS["success"], "autre": COLORS["warning"],
            "erreur": COLORS["danger"], "connexion": COLORS["info"],
        }
        for rang, (widget, point, texte, bouton) in enumerate(self._lignes_bandeau):
            if rang >= len(bandeau.lignes):
                widget.setVisible(False)
                continue
            ligne = bandeau.lignes[rang]
            point.setStyleSheet(
                f"color:{couleur.get(ligne.niveau, COLORS['text_light'])}; font-size:{FONT_PT}px;"
            )
            texte.set_texte(ligne.texte, ligne.texte)
            bouton.setText(ligne.libelle_bouton)
            bouton.setProperty("role_bandeau", ligne.bouton)
            bouton.setVisible(bool(ligne.bouton and ligne.libelle_bouton))
            widget.setVisible(True)
        self._btn_autre_serveur.setText(bandeau.libelle_autre or "Autre serveur…")
        self._btn_autre_serveur.setVisible(bool(bandeau.libelle_autre))
        # État des parcours : d'où il vient, et quand il a été lu. Toujours en
        # bulle sur la première ligne ; en clair quand le bandeau a la place.
        statut = self._magasin.statut()
        self._lbl_etat_lu.setText(statut)
        self._lbl_etat_lu.setVisible(bool(statut) and self._bandeau.width() >= _LARGEUR_ETAT_LU)
        if bandeau.lignes:
            texte = self._lignes_bandeau[0][2]
            texte.setToolTip("\n".join(t for t in (bandeau.lignes[0].texte, statut) if t))

    def _sur_bouton_bandeau(self, rang: int) -> None:
        role = self._lignes_bandeau[rang][3].property("role_bandeau")
        if role == "revenir":
            self._revenir_serveur_appli()
        elif role == "second":
            self._ouvrir_dialogue_connexion("second")
        else:
            self._ouvrir_dialogue_connexion("primaire")

    def _revenir_serveur_appli(self) -> None:
        """« Revenir à <serveur> » : la connexion des parcours reprend celle du
        reste de l'application (Réglages), puis se connecte. Aucun mot de passe
        n'est recopié : sans clé, le dialogue de connexion reste le recours."""
        if self._refuser_reconnexion_pendant_operation():
            return
        valeurs = connexion_preremplie(
            lambda cle: "" if cle == "install_host" else self._config.get(cle)
        )
        if valeurs is None:
            self._ouvrir_dialogue_connexion("primaire")
            return
        self._in_host.setText(valeurs["host"])
        self._in_port.setText(valeurs["port"])
        self._in_user.setText(valeurs["user"])
        self._in_key.setText(valeurs["key"])
        self._in_pass.clear()
        self._se_connecter()

    # ------------------------------------------------- dialogue de connexion
    def _build_dialogue_connexion(self) -> QDialog:
        """Dialogue « Connexion des parcours » : les cartes Serveur principal
        (avec domaine et racine des données quand le parcours s'en sert) et
        Second serveur, mêmes widgets et même logique qu'avant (pré-remplissage,
        Se connecter, Tester). Non bloquant (`open`) : les états de connexion
        arrivent pendant qu'il est ouvert."""
        dialogue = QDialog(self)
        dialogue.setWindowTitle("Connexion des parcours")
        v = QVBoxLayout(dialogue)
        v.setSpacing(GAP)
        intro = QLabel(
            "Les parcours ont leur propre connexion. Par défaut, c'est le serveur du "
            "reste de l'appli ; vous pouvez en viser un autre (une machine neuve, par "
            "exemple) sans rien changer ailleurs."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_SM}px;")
        v.addWidget(intro)
        self._lbl_dialogue_message = QLabel()
        self._lbl_dialogue_message.setWordWrap(True)
        self._lbl_dialogue_message.setStyleSheet(
            f"background:{COLORS['warning_soft']}; color:{COLORS['text_primary']}; "
            f"border-left:{BORDURE_ACCENT}px solid {COLORS['warning']}; border-radius:{RADIUS_SM}px; "
            f"padding:{PAD_V}px {GAP}px;"
        )
        v.addWidget(self._lbl_dialogue_message)
        self._lbl_dialogue_message.setVisible(False)

        self._zone_dialogue = ZoneDefilante()
        contenu = self._zone_dialogue.nouveau_contenu(espacement=GAP_MD)
        self._carte_primaire = self._build_carte_primaire()
        contenu.addWidget(self._carte_primaire)
        self._carte_second = self._build_carte_second()
        contenu.addWidget(self._carte_second)
        self._carte_second.setVisible(False)
        contenu.addStretch(1)
        v.addWidget(self._zone_dialogue, 1)

        boutons = QDialogButtonBox()
        fermer = boutons.addButton("Fermer", QDialogButtonBox.RejectRole)
        apply_button_style_to_widget(fermer, "secondary")
        boutons.rejected.connect(dialogue.reject)
        v.addWidget(boutons)
        dialogue.finished.connect(self._apres_dialogue_connexion)
        adapter_dialogue_ecran(dialogue, 820, 640, largeur_min=520, hauteur_min=360)
        return dialogue

    def _ouvrir_dialogue_connexion(self, cible: str = "primaire", message: str = "") -> None:
        """Ouvre la connexion des parcours, sur le serveur principal ou le second.
        `message` : pourquoi on l'ouvre (champ manquant, second serveur attendu)."""
        self._maj_visibilite_second()
        courant = self._parcours_courant()
        if courant is not None:
            self._maj_champs_optionnels(courant[0])
        else:
            self._maj_champs_optionnels(None)
        self._lbl_dialogue_message.setText(message)
        self._lbl_dialogue_message.setVisible(bool(message))
        self._fermer_dialogue_si_connecte = not message or cible == "second"
        dialogue = self._dialogue_connexion
        if not dialogue.isVisible():
            dialogue.open()
        dialogue.raise_()
        if cible == "second" and self._carte_second.isVisible():
            self._zone_dialogue.ensureWidgetVisible(self._carte_second)
            champ = self._in_second_host if not self._in_second_host.text().strip() \
                else self._btn_second_connecter
        else:
            self._zone_dialogue.verticalScrollBar().setValue(0)
            champ = self._in_host if not self._in_host.text().strip() else self._btn_connecter
        champ.setFocus()

    def _fermer_dialogue_apres_connexion(self) -> None:
        """Connexion réussie depuis le dialogue : il se referme de lui-même s'il
        n'attend plus rien (second serveur encore à connecter, champ demandé)."""
        dialogue = getattr(self, "_dialogue_connexion", None)
        if dialogue is None or not dialogue.isVisible() or not self._fermer_dialogue_si_connecte:
            return
        if self._est_multicible() and not self._second_connecte() \
                and self._parcours_id_courant != "postgresql":
            return
        dialogue.accept()

    def _apres_dialogue_connexion(self, _code: int = 0) -> None:
        self._enregistrer_champs_optionnels()
        self._maj_bandeau()
        self._rafraichir_bibliotheque()

    def _enregistrer_champs_optionnels(self) -> None:
        """Domaine et racine des données, enregistrés à la fermeture du dialogue
        (avant : seulement à « Se connecter »). Le moteur lit ces valeurs à sa
        construction : changées pendant un parcours, il est reconstruit."""
        domaine = self._in_domaine.text().strip().lower().rstrip(".")
        externe = self._data_externe.isChecked()
        racine = self._in_apps_data_root.text().strip()
        try:
            chemin_donnees_application(externe, racine, "opencloud", "/opt/stacks/opencloud/data")
        except ValueError as exc:
            show_error(self, "Racine des données invalide", str(exc))
            return
        avant = (
            (self._config.get("install_domaine") or "").strip(),
            bool(self._config.get("install_apps_data_external")),
            (self._config.get("install_apps_data_root") or "").strip(),
        )
        apres = (domaine, bool(externe and racine), racine)
        if avant == apres:
            return
        self._config.set("install_domaine", apres[0])
        self._config.set("install_apps_data_external", apres[1])
        self._config.set("install_apps_data_root", apres[2])
        if self._engine is not None and not self._operation_en_cours():
            self._construire_moteur()

    def _maj_visibilite_second(self) -> None:
        """La carte Second serveur n'apparaît que pour un parcours qui en a besoin."""
        if hasattr(self, "_carte_second"):
            self._carte_second.setVisible(self._est_multicible())

    def _demander_champs_optionnels(self) -> bool:
        """Avant le premier geste d'un parcours qui se sert du domaine ou d'une
        racine de données, et si l'information manque : ouvre la connexion des
        parcours sur ces champs (une fois par parcours et par session). Vrai si
        le dialogue s'est ouvert — le geste attend alors d'être relancé."""
        courant = self._parcours_courant()
        if courant is None:
            return False
        parcours = courant[0]
        manque = bp.champs_optionnels_a_demander(
            besoins_champs_optionnels(parcours),
            domaine=self._config.get("install_domaine") or "",
            racine_donnees=self._config.get("install_apps_data_root") or "",
            deja_demande=parcours.parcours_id in self._optionnels_demandes,
        )
        self._optionnels_demandes.add(parcours.parcours_id)
        if not manque:
            return False
        noms = [nom for cle, nom in (
            ("domaine", "votre nom de domaine"),
            ("donnees", "l'emplacement des données volumineuses"),
        ) if cle in manque]
        self._ouvrir_dialogue_connexion("primaire", (
            f"Ce parcours se sert de {' et de '.join(noms)}. Renseignez-les dans la carte "
            "« Serveur principal » (ou laissez vide si vous n'en avez pas), fermez cette "
            "fenêtre, puis relancez votre geste."
        ))
        return True

    def _proposer_second_serveur(self) -> None:
        """Parcours à deux serveurs ouvert, principal connecté, second absent :
        propose de le connecter (une fois par parcours et par session)."""
        pid = self._parcours_id_courant
        if (not pid or pid in self._second_demande or pid == "postgresql"
                or not self.is_connected() or not self._est_multicible()
                or self._second_connecte()
                or self._stack_principal.currentWidget() is not self._page_derouler):
            return
        self._second_demande.add(pid)
        self._ouvrir_dialogue_connexion("second", (
            "Ce parcours agit aussi sur un second serveur : connectez-le pour pouvoir "
            "exécuter ses étapes. Vous pouvez aussi fermer cette fenêtre et lire le "
            "parcours d'abord."
        ))

    # ----------------------------------------------------- cartes : contenu
    def _resume(self, parcours):
        """Où en est un parcours : l'état rangé sur le serveur, remplacé par ce
        que la page a constaté pendant la session."""
        pid = parcours.parcours_id
        if pid == cl.ID_VITRINE:
            return self._cat.resume()
        return bp.resume_parcours(
            parcours, self._etats_affiches_parcours(pid),
            self._magasin.voie(parcours),
            verifie_le=ep.date_verification(self._magasin.etat(), pid),
        )

    # ------------------------------------------- état rangé sur le serveur
    def _etats_session(self, parcours_id: str) -> dict:
        """Ce que la session a constaté : le moteur du parcours ouvert, sinon
        la mémoire des moteurs précédents."""
        if (self._engine is not None and parcours_id == self._parcours_id_courant
                and self._engine.parcours.parcours_id == parcours_id):
            return {e.etape_id: self._engine.etat(e.etape_id) for e in self._engine.parcours.etapes}
        return self._etats_memoire.get(parcours_id) or {}

    def _etats_affiches_parcours(self, parcours_id: str) -> dict:
        return ep.etats_affiches(self._magasin.etat(), parcours_id,
                                 self._etats_session(parcours_id))

    def _etat_affiche(self, etape_id: str):
        """État montré pour une étape du parcours ouvert : constaté pendant la
        session, sinon le souvenir de la dernière vérification rangée."""
        etat = self._engine.etat(etape_id) if self._engine is not None else None
        if etat is not None and etat != Etat.NON_VERIFIEE:
            return etat
        valeur = ep.valeurs_rangees(self._magasin.etat(), self._parcours_id_courant).get(etape_id)
        rappel = ep.etat_depuis_valeur(valeur)
        if rappel is None and self._cat.mode_fiche():
            # « Pas installé » ne se range pas : le constat de la session le dit,
            # même si le moteur a changé depuis « Vérifier ce qui est installé ».
            rappel = self._etats_memoire.get(self._parcours_id_courant, {}).get(etape_id)
        return rappel or etat or Etat.NON_VERIFIEE

    def _vient_du_souvenir(self, etape_id: str) -> bool:
        etat = self._engine.etat(etape_id) if self._engine is not None else Etat.NON_VERIFIEE
        return etat == Etat.NON_VERIFIEE and etape_id in ep.valeurs_rangees(
            self._magasin.etat(), self._parcours_id_courant)

    def _date_souvenir(self) -> str:
        """« JJ/MM/AAAA » si une étape affichée vient de la vérification rangée."""
        parcours = self._parcours_courant()
        if parcours is None:
            return ""
        if not any(self._vient_du_souvenir(e.etape_id)
                   for e in self._etapes_affichees(parcours[0])):
            return ""
        return ep.date_verification(self._magasin.etat(), self._parcours_id_courant)

    def _noter_constat(self, parcours_id: str, etape_id: str, etat) -> None:
        """Un constat du moteur (vérification, exécution, geste) : rangé."""
        valeur = ep.valeur_rangee(etat)
        if valeur is None:
            return
        verification = self._verification_globale
        if verification is not None and verification[0] == parcours_id:
            verification[2][etape_id] = valeur
        self._magasin.noter(parcours_id, {etape_id: valeur}, ep.maintenant_iso())

    def _viser_magasin(self) -> None:
        cible_changee = self._magasin.viser(
            self._in_host.text(), self._in_user.text(), self._ssh, self.is_connected(),
            port=self._in_port.text(),
        )
        if cible_changee:
            # Ce que la session a constaté valait pour l'ANCIEN serveur.
            self._etats_memoire.clear()
            self._cat.oublier_verification()

    def recharger_donnees_locales(self) -> None:
        """Le profil a été relu sur le serveur (autre PC) : état réaffiché."""
        self._magasin.recharger()

    def _planifier_maj_etat_range(self) -> None:
        """Plusieurs changements d'un coup (« Tout vérifier ») : un seul rafraîchissement."""
        if getattr(self, "_maj_etat_prevue", False):
            return
        self._maj_etat_prevue = True

        def faire():
            self._maj_etat_prevue = False
            self._maj_etat_range()

        QTimer.singleShot(0, faire)

    def _maj_etat_range(self) -> None:
        if not hasattr(self, "_cartes_biblio"):
            return
        self._rafraichir_bibliotheque()
        if not self._parcours_id_courant:
            return
        self._suivre_voie_rangee()
        for eid, pastille in self._pastilles.items():
            _style_pastille_liste(pastille, self._etat_affiche(eid))
        self._maj_progression_affichee()
        if self._etape_courante:
            self._cat.maj_fiche()
            self._maj_detail_boutons()

    def _suivre_voie_rangee(self) -> None:
        """La voie rangée sur le serveur visé arrive (lecture terminée après la
        construction du moteur, ou autre PC) : le moteur et la liste la suivent.
        Jamais pendant une commande ou un enchaînement."""
        courant = self._parcours_courant()
        if courant is None or self._engine is None or self._engine.parcours is not courant[0]:
            return
        parcours = courant[0]
        voie = self._magasin.voie(parcours)
        if (parcours.embranchement is None or voie == self._engine.voie
                or self._operation_en_cours() or self._enchainer_actif):
            return
        self._engine.choisir_voie(voie)
        self._maj_carte_voie(parcours)
        self._rendre_etapes(parcours)

    def _maj_progression_affichee(self) -> None:
        """« X/N en place » d'après l'état affiché (souvenir compris)."""
        parcours = self._parcours_courant()
        if parcours is None:
            return
        if self._engine is not None and self._cat.fiche is None:
            visibles = self._engine.etapes_visibles()
        else:
            visibles = self._etapes_affichees(parcours[0])
        etats = [self._etat_affiche(e.etape_id) for e in visibles]
        total = sum(1 for e in etats if e != Etat.NON_CONCERNEE)
        fait = sum(1 for e in etats if est_en_place(e))
        self._maj_progression(fait, total)

    def _verifier_depuis_carte(self, parcours_id: str) -> None:
        """« Vérifier » d'une carte : ouvre le parcours et vérifie toutes ses
        étapes (lecture seule) ; sans connexion, propose d'abord de se connecter."""
        if not self.is_connected():
            self._ouvrir_dialogue_connexion("primaire", (
                "Connectez-vous au serveur pour vérifier ce parcours."
            ))
            return
        self._verifier_apres_moteur = parcours_id
        self._ouvrir_parcours(parcours_id)
        if self._engine is not None and self._parcours_id_courant == parcours_id:
            self._verifier_apres_moteur = ""
            self._tout_verifier()

    def _rafraichir_bibliotheque(self) -> None:
        if not hasattr(self, "_cartes_biblio"):
            return
        for carte in self._cartes_biblio:
            carte.maj(self._resume(carte.parcours))
        self._cat.maj_vitrine()
        self._maj_carte_reprendre()
        self._maj_bandeau()

    def _maj_carte_reprendre(self) -> None:
        try:
            repere = self._config.get("parcours_reprise")
        except KeyError:
            repere = None
        voies = {pid: self._magasin.voie(p) for pid, p in self._catalogue.items()}
        etats = {pid: self._etats_affiches_parcours(pid) for pid in self._catalogue}
        self._reprise = bp.carte_reprendre(
            repere, self._in_host.text().strip(), self._catalogue, etats, voies
        )
        reprise = self._reprise
        recherche = bool(self._recherche.text().strip())
        if reprise is None or recherche:
            self._carte_reprendre.setVisible(False)
            return
        self._lbl_reprendre_titre.set_texte(reprise.titre, reprise.titre)
        if reprise.etape_titre:
            ligne = f"Prochaine étape : {reprise.etape_titre} · {reprise.mention}"
        else:
            ligne = reprise.mention
        self._lbl_reprendre_etape.set_texte(ligne, ligne)
        self._carte_reprendre.setVisible(True)

    def _reprendre(self) -> None:
        if self._reprise is not None:
            self._ouvrir_parcours(self._reprise.parcours_id, self._reprise.etape_id)

    def _memoriser_reprise(self) -> None:
        """Retient, dans le profil, le parcours ouvert et l'étape lue (carte
        « Reprendre ») — seulement quand une connexion vise un serveur."""
        if not self._parcours_id_courant or not self.is_connected():
            return
        if self._cat.fiche is None and cl.est_catalogue(
                self._catalogue.get(self._parcours_id_courant)):
            return      # vérification du catalogue : aucune fiche n'est lue
        repere = bp.repere_reprise(
            self._in_host.text().strip(), self._parcours_id_courant, self._etape_courante or ""
        )
        try:
            if self._config.get("parcours_reprise") == repere:
                return
            self._config.set("parcours_reprise", repere)
        except KeyError:
            return

    def _memoriser_etat(self, parcours_id: str, etape_id: str, etat) -> None:
        self._etats_memoire.setdefault(parcours_id, {})[etape_id] = etat
        if self._stack_principal.currentWidget() is self._page_bibliotheque:
            self._planifier_rafraichissement()

    def _planifier_rafraichissement(self) -> None:
        """« Tout vérifier » émet un état par étape : un seul rafraîchissement."""
        if getattr(self, "_rafraichissement_prevu", False):
            return
        self._rafraichissement_prevu = True

        def faire():
            self._rafraichissement_prevu = False
            self._rafraichir_bibliotheque()

        QTimer.singleShot(0, faire)

    # ------------------------------------------------- recherche, agencement
    def _filtrer_bibliotheque(self, *_args) -> None:
        requete = self._recherche.text()
        # Tenue à jour même cachée : « Spotify » tapé dans la bibliothèque, puis
        # un clic sur la carte du catalogue, y montre déjà Navidrome.
        self._cat.vitrine.chercher(requete)
        if self._cat.ouverte:
            return
        trouves = 0
        for section in [*self._sections.values()]:
            for element in section.elements:
                element.filtree = not bp.correspond(element.parcours, requete)
                trouves += not element.filtree
        for carte in self._cartes_monter:
            carte.filtree = not bp.correspond(carte.parcours, requete)
            trouves += not carte.filtree
        self._lbl_aucun_resultat.setText(
            f"Aucun parcours ni aucune fiche ne correspond à « {requete.strip()} »."
        )
        self._lbl_aucun_resultat.setVisible(trouves == 0)
        self._maj_carte_reprendre()
        self._appliquer_agencement_bibliotheque()

    def _appliquer_agencement_bibliotheque(self) -> None:
        """Une seule règle, la largeur (`bp.agencement_bibliotheque`) : rangée
        fléchée ou cartes compactes pour « Monter son serveur », sections
        empilées ou sélecteur à trois onglets pour les autres familles. Pendant
        une recherche, toutes les familles qui ont un résultat restent visibles."""
        if not hasattr(self, "_rangee_sections"):
            return
        self._cat.agencer_vitrine(self.width())
        ag = bp.agencement_bibliotheque(self.width())
        recherche = bool(self._recherche.text().strip())
        self._maj_bandeau()

        monter_visibles = [c for c in self._cartes_monter if not c.filtree]
        for carte in self._cartes_monter:
            carte.set_compacte(not ag.monter_en_ligne)
            carte.setVisible(not carte.filtree)
        complet = len(monter_visibles) == len(self._cartes_monter)
        for fleche in self._fleches_monter:
            fleche.setVisible(ag.monter_en_ligne and complet)
        self._section_monter.setVisible(bool(monter_visibles))

        onglets = not ag.sections_empilees and not recherche
        self._switch_familles.setVisible(onglets)
        direction = QBoxLayout.LeftToRight if ag.sections_empilees else QBoxLayout.TopToBottom
        if self._rangee_sections.direction() != direction:
            self._rangee_sections.setDirection(direction)
        choisi = self._switch_familles.current_index()
        for rang, famille in enumerate(self._familles_onglets):
            section = self._sections.get(famille)
            if section is None:
                continue
            a_des_elements = any(not e.filtree for e in section.elements)
            visible = (rang == choisi) if onglets else a_des_elements
            section.setVisible(visible and bool(section.elements))
            section.entete.setVisible(not onglets)
            if section.grille is not None:
                section.grille.poser()
            else:
                for element in section.elements:
                    element.setVisible(not element.filtree)

    def _build_carte_primaire(self) -> QWidget:
        """Carte « Serveur Primaire » : connexion dédiée."""
        cadre = QFrame()
        cadre.setObjectName("carteCible")
        cadre.setStyleSheet(_style_carte("carteCible"))
        grid = QGridLayout(cadre)
        grid.setContentsMargins(14, 10, 14, 10)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

        entete = QHBoxLayout()
        titre = QLabel("Serveur principal")
        apply_title_style_to_label(titre, "section")
        entete.addWidget(titre)
        legende = QLabel("— connexion dédiée, indépendante des Réglages")
        legende.setStyleSheet(f"color:{COLORS['text_light']}; font-size:11px;")
        entete.addWidget(legende)
        entete.addStretch(1)
        tete = QVBoxLayout()
        tete.setSpacing(2)
        tete.addLayout(entete)
        # Mention discrète quand les champs viennent du serveur de l'application :
        # on aide à remplir, on n'impose rien, et on dit d'où ça vient pour ne pas
        # lancer un parcours sur le mauvais serveur. Placée sous le titre, près
        # des champs qu'elle décrit.
        self._lbl_prerempli = QLabel()
        self._lbl_prerempli.setWordWrap(True)
        self._lbl_prerempli.setStyleSheet(f"color:{COLORS['text_light']}; font-size:11px;")
        tete.addWidget(self._lbl_prerempli)
        self._lbl_prerempli.setVisible(False)
        grid.addLayout(tete, 0, 0, 1, 4)

        grid.addWidget(QLabel("Hôte / IP"), 1, 0)
        self._in_host = QLineEdit(self._config.get("install_host"))
        self._in_host.setPlaceholderText("192.168.1.50")
        grid.addWidget(self._in_host, 1, 1)

        grid.addWidget(QLabel("Port"), 1, 2)
        self._in_port = QLineEdit(str(self._config.get("install_port")))
        self._in_port.setMaximumWidth(80)
        grid.addWidget(self._in_port, 1, 3)

        grid.addWidget(QLabel("Utilisateur"), 2, 0)
        self._in_user = QLineEdit(self._config.get("install_user"))
        self._in_user.setPlaceholderText("utilisateur non-root créé à l'installation")
        grid.addWidget(self._in_user, 2, 1)

        grid.addWidget(QLabel("Mot de passe"), 2, 2)
        self._in_pass = QLineEdit()
        self._in_pass.setEchoMode(QLineEdit.Password)
        self._in_pass.setPlaceholderText("si pas de clé (mémoire seulement)")
        grid.addWidget(self._in_pass, 2, 3)

        grid.addWidget(QLabel("Clé privée"), 3, 0)
        ligne_cle = QHBoxLayout()
        self._in_key = QLineEdit(self._config.get("install_key_path"))
        self._in_key.setPlaceholderText("optionnel — chemin d'une clé SSH privée")
        ligne_cle.addWidget(self._in_key, 1)
        btn_parcourir = QPushButton("Parcourir…")
        apply_button_style_to_widget(btn_parcourir, "secondary")
        btn_parcourir.clicked.connect(self._choisir_cle)
        ligne_cle.addWidget(btn_parcourir)
        grid.addLayout(ligne_cle, 3, 1, 1, 3)

        # Pré-remplissage depuis le serveur de l'application (M8).
        self._prerempli: dict | None = None
        for champ in (self._in_host, self._in_port, self._in_user, self._in_key):
            champ.textChanged.connect(self._maj_mention_prerempli)
        self._appliquer_preremplissage()

        self._lbl_domaine = QLabel("Nom de domaine")
        grid.addWidget(self._lbl_domaine, 4, 0)
        self._in_domaine = QLineEdit(self._config.get("install_domaine"))
        self._in_domaine.setPlaceholderText(
            "optionnel — domaine racine (ex. exemple.fr), repris par les recettes qui en ont besoin"
        )
        grid.addWidget(self._in_domaine, 4, 1, 1, 3)

        self._data_externe = QCheckBox(
            "Stocker les données volumineuses hors du dossier des stacks"
        )
        self._data_externe.setChecked(
            bool(self._config.get("install_apps_data_external"))
        )
        self._data_externe.setToolTip(
            "Déplace uniquement les données volumineuses ; les Compose et "
            "configurations restent dans le dossier des stacks."
        )
        grid.addWidget(self._data_externe, 5, 0, 1, 4)

        self._lbl_apps_data_root = QLabel("Racine des données")
        grid.addWidget(self._lbl_apps_data_root, 6, 0)
        # « Parcourir le serveur… » (22/12/2026) : actif dès que « Se connecter »
        # a réussi (le champ est dans le formulaire de connexion lui-même).
        # Règle DONNEES de core/chemins_serveur.py : ni dossier du système, ni
        # /home ou /var seuls ; la saisie à la main reste possible avant.
        self._in_apps_data_root = ChampEmplacement(
            self._config.get("install_apps_data_root") or "", self,
            usage=chemins_serveur.DONNEES, ssh=lambda: getattr(self, "_ssh", None),
            raccourcis=[("/mnt", "/mnt"), ("/srv", "/srv"), ("/opt", "/opt")],
            depart="/mnt", titre="Racine des données",
        )
        self._in_apps_data_root.setPlaceholderText("ex. /mnt/data")
        self._in_apps_data_root.setToolTip(
            "Le nom de la stack est ajouté automatiquement : /mnt/data devient "
            "/mnt/data/opencloud, /mnt/data/nextcloud, etc."
        )
        self._in_apps_data_root.setEnabled(self._data_externe.isChecked())
        self._data_externe.toggled.connect(self._in_apps_data_root.setEnabled)
        grid.addWidget(self._in_apps_data_root, 6, 1, 1, 3)

        barre = QHBoxLayout()
        self._lbl_conn = QLabel("Déconnecté")
        self._lbl_conn.setStyleSheet(f"color:{COLORS['text_secondary']};")
        barre.addWidget(self._lbl_conn)
        barre.addStretch(1)

        self._btn_connecter = QPushButton("Se connecter (serveur principal)")
        apply_button_style_to_widget(self._btn_connecter, "primary")
        self._btn_connecter.clicked.connect(self._se_connecter)
        barre.addWidget(self._btn_connecter)

        self._btn_tester = QPushButton("Tester")
        apply_button_style_to_widget(self._btn_tester, "secondary")
        self._btn_tester.clicked.connect(self._tester)
        barre.addWidget(self._btn_tester)
        grid.addLayout(barre, 7, 0, 1, 4)
        # Quand la carte est plus haute que son contenu (deux colonnes), la place
        # en trop va sous les champs au lieu d'écarter les lignes entre elles.
        grid.setRowStretch(8, 1)

        return cadre

    def _build_carte_second(self) -> QWidget:
        """Carte « Second serveur » (cible #2 des parcours multi-serveurs)."""
        cadre = QFrame()
        cadre.setObjectName("carteSecond")
        cadre.setStyleSheet(_style_carte("carteSecond"))
        grid = QGridLayout(cadre)
        grid.setContentsMargins(14, 10, 14, 10)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

        entete = QHBoxLayout()
        titre = QLabel("Second serveur")
        apply_title_style_to_label(titre, "section")
        entete.addWidget(titre)
        legende = QLabel("— pour les parcours qui installent sur deux serveurs")
        legende.setStyleSheet(f"color:{COLORS['text_light']}; font-size:11px;")
        entete.addWidget(legende)
        entete.addStretch(1)
        grid.addLayout(entete, 0, 0, 1, 4)

        grid.addWidget(QLabel("Hôte / IP"), 1, 0)
        self._in_second_host = QLineEdit(self._config.get("install_second_host"))
        self._in_second_host.setPlaceholderText("192.168.1.51")
        grid.addWidget(self._in_second_host, 1, 1)

        grid.addWidget(QLabel("Port"), 1, 2)
        self._in_second_port = QLineEdit(str(self._config.get("install_second_port")))
        self._in_second_port.setMaximumWidth(80)
        grid.addWidget(self._in_second_port, 1, 3)

        grid.addWidget(QLabel("Utilisateur"), 2, 0)
        self._in_second_user = QLineEdit(self._config.get("install_second_user"))
        self._in_second_user.setPlaceholderText("utilisateur non-root sur le second serveur")
        grid.addWidget(self._in_second_user, 2, 1)

        grid.addWidget(QLabel("Mot de passe"), 2, 2)
        self._in_second_pass = QLineEdit()
        self._in_second_pass.setEchoMode(QLineEdit.Password)
        self._in_second_pass.setPlaceholderText("si pas de clé (mémoire seulement)")
        grid.addWidget(self._in_second_pass, 2, 3)

        grid.addWidget(QLabel("Clé privée"), 3, 0)
        ligne_cle = QHBoxLayout()
        self._in_second_key = QLineEdit(self._config.get("install_second_key_path"))
        self._in_second_key.setPlaceholderText("optionnel — chemin d'une clé SSH privée")
        ligne_cle.addWidget(self._in_second_key, 1)
        btn_parcourir = QPushButton("Parcourir…")
        apply_button_style_to_widget(btn_parcourir, "secondary")
        btn_parcourir.clicked.connect(self._choisir_cle_second)
        ligne_cle.addWidget(btn_parcourir)
        grid.addLayout(ligne_cle, 3, 1, 1, 3)

        barre = QHBoxLayout()
        self._lbl_second_conn = QLabel("Déconnecté")
        self._lbl_second_conn.setStyleSheet(f"color:{COLORS['text_secondary']};")
        barre.addWidget(self._lbl_second_conn)
        barre.addStretch(1)

        self._btn_second_connecter = QPushButton("Se connecter (second serveur)")
        apply_button_style_to_widget(self._btn_second_connecter, "primary")
        self._btn_second_connecter.clicked.connect(self._se_connecter_second)
        barre.addWidget(self._btn_second_connecter)

        self._btn_second_tester = QPushButton("Tester")
        apply_button_style_to_widget(self._btn_second_tester, "secondary")
        self._btn_second_tester.clicked.connect(self._tester_second)
        barre.addWidget(self._btn_second_tester)
        grid.addLayout(barre, 4, 0, 1, 4)
        # Ligne vide élastique en bas : en onglet, la carte prend la hauteur de
        # la carte Primaire (plus haute) et le surplus allait à la ligne de
        # titre, d'où un grand blanc au-dessus du formulaire.
        grid.setRowStretch(5, 1)

        return cadre

    def _build_page_derouler(self) -> QWidget:
        """Écran « Dérouler » : une étape à la fois, lue comme une page.

        Refait le 24/12/2026 d'après la maquette validée par Yannis (la lecture
        d'une étape tombait à deux lignes sur un 13 pouces, écrasée sous sept
        cartes repliables, le ruban et la console) :

        - en haut, UNE ligne : retour au parcours, titre, progression segmentée
          par chapitre (cliquable), serveur visé, actions de parcours ;
        - à gauche, le rail des étapes quand la page est large — sinon le MÊME
          rail, dans un tiroir ouvert par « Étapes N/M » ;
        - au centre, la lecture : surtitre, grand titre, pastilles, essentiel en
          tête, puis des onglets (Pourquoi / Ce que l'appli va faire / Aller plus
          loin / Si ça échoue) au lieu des cartes empilées ;
        - en bas, hors défilement, la barre d'action (toujours visible), puis
          l'activité du serveur repliée sur une ligne.

        Un seul mécanisme d'adaptation : la largeur (`_appliquer_agencement`,
        règle pure `core.presentation_etape.agencement`).
        """
        page = _PageDerouler(self._placer_tiroir)
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(GAP)
        self._barre_haut = self._build_barre_haut()
        v.addWidget(self._barre_haut)
        v.addWidget(self._build_info())

        corps = QHBoxLayout()
        corps.setContentsMargins(0, 0, 0, 0)
        corps.setSpacing(GAP_XL)
        # Colonne du rail (page large) : accueille `self._rail`, qui part dans le
        # tiroir quand la page rétrécit — un seul widget, jamais deux listes.
        self._colonne_rail = _ColonneLaterale(_LARGEUR_RAIL)
        self._slot_rail = QVBoxLayout(self._colonne_rail)
        self._slot_rail.setContentsMargins(0, 0, 0, 0)
        corps.addWidget(self._colonne_rail)
        # « En bref » d'une fiche du catalogue : à droite sur une page large,
        # sous le texte d'introduction sinon (un seul panneau, déplacé).
        self._faits, self._bloc_avant, self._bloc_apres = self._cat.construire_fiche()
        corps.addWidget(self._build_colonne_centre(), 1)
        self._colonne_faits = _ColonneLaterale(_LARGEUR_LEXIQUE)
        self._slot_faits_droite = QVBoxLayout(self._colonne_faits)
        self._slot_faits_droite.setContentsMargins(0, 0, 0, 0)
        self._slot_faits_droite.addStretch(1)
        corps.addWidget(self._colonne_faits)
        self._colonne_faits.setVisible(False)
        # Colonne du lexique (page très large) : montrée seulement quand une
        # définition est ouverte, pour ne pas voler de largeur à la lecture.
        self._colonne_lexique = _ColonneLaterale(_LARGEUR_LEXIQUE)
        self._slot_lexique_droite = QVBoxLayout(self._colonne_lexique)
        self._slot_lexique_droite.setContentsMargins(0, 0, 0, 0)
        self._slot_lexique_droite.addStretch(1)
        corps.addWidget(self._colonne_lexique)
        v.addLayout(corps, 1)

        self._rail = self._build_rail()
        self._slot_rail.addWidget(self._rail)
        self._panneau_lexique = self._build_panneau_lexique()
        self._slot_lexique_bas.addWidget(self._panneau_lexique)
        self._panneau_lexique.setVisible(False)
        self._lexique_ouvert = False
        self._colonne_lexique.setVisible(False)
        # Le tiroir est un enfant de la page posé par-dessus (hors layout), créé
        # caché : il n'apparaît qu'au clic sur « Étapes ».
        self._tiroir = self._build_tiroir(page)
        return page

    # ------------------------------------------------- message d'information
    def _build_info(self) -> QFrame:
        """Bandeau d'information fermable, sous la barre du parcours (bilan de
        « Tout vérifier ») : dans la page, jamais en fenêtre."""
        cadre = QFrame()
        cadre.setObjectName("infoParcours")
        cadre.setStyleSheet(
            f"#infoParcours {{ background:{COLORS['primary_soft']}; border:1px solid "
            f"{COLORS['primary']}; border-radius:{RADIUS}px; }}"
            "#infoParcours QLabel { background:transparent; border:none; }"
        )
        h = QHBoxLayout(cadre)
        h.setContentsMargins(PAD_H, PAD_XS, PAD_V, PAD_XS)
        h.setSpacing(PAD_V)
        self._lbl_info = QLabel()
        self._lbl_info.setWordWrap(True)
        # Largeur minimale explicite : un long message passe à la ligne au lieu
        # d'élargir la fenêtre.
        self._lbl_info.setMinimumWidth(80)
        self._lbl_info.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._lbl_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._lbl_info.setStyleSheet(f"color:{COLORS['text_primary']}; font-size:{FONT_PT_SM}px;")
        h.addWidget(self._lbl_info, 1)
        fermer = QPushButton("×")
        apply_button_style_to_widget(fermer, "subtle")
        fermer.setToolTip("Fermer ce message")
        fermer.setAccessibleName("Fermer ce message")
        fermer.clicked.connect(self._masquer_info)
        h.addWidget(fermer, 0, Qt.AlignTop)
        self._info = cadre
        cadre.setVisible(False)
        return cadre

    def _montrer_info(self, texte: str) -> None:
        self._lbl_info.setText(texte)
        self._info.setVisible(bool(texte))

    def _masquer_info(self) -> None:
        if hasattr(self, "_info"):
            self._info.setVisible(False)

    # ------------------------------------------------------------ barre du haut
    def _build_barre_haut(self) -> QWidget:
        """Barre du parcours, sur une ligne. On change de parcours en revenant
        à la bibliothèque (« ‹ Parcours »), qui montre aussi le serveur visé."""
        barre = QWidget()
        h = QHBoxLayout(barre)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(GAP)

        self._btn_preparer = QPushButton("‹ Parcours")
        apply_button_style_to_widget(self._btn_preparer, "secondary")
        self._btn_preparer.setToolTip("Revenir à la bibliothèque des parcours")
        self._btn_preparer.clicked.connect(self._retour_ecran_etape)
        h.addWidget(self._btn_preparer)

        self._lbl_titre_parcours = _LabelElide()
        self._lbl_titre_parcours.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-size:{FONT_PT_CARTE}px; font-weight:700;"
        )
        h.addWidget(self._lbl_titre_parcours, 2)

        # Progression : un segment par chapitre, vert = fait, courant mis en
        # avant ; un clic mène à la première étape non faite du chapitre.
        self._barre_progression = BarreProgressionChapitres(cliquable=True)
        self._barre_progression.setMinimumWidth(80)
        self._barre_progression.chapitre_clique.connect(self._aller_chapitre)
        h.addWidget(self._barre_progression, 3, Qt.AlignVCenter)

        # Élidé : « 8/21 en place · d'après la vérification du … » ne doit pas
        # empêcher la fenêtre de rétrécir (texte complet en bulle).
        self._lbl_prog = _LabelElide("—")
        self._lbl_prog.setMinimumWidth(90)
        self._lbl_prog.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_SM}px;")
        h.addWidget(self._lbl_prog, 2)

        # Page étroite : le rail n'est plus là, ce bouton l'ouvre en tiroir (et
        # porte le compte, à la place du libellé ci-dessus).
        self._btn_etapes = QPushButton("Étapes")
        apply_button_style_to_widget(self._btn_etapes, "secondary")
        self._btn_etapes.setToolTip("Afficher la liste des étapes")
        self._btn_etapes.clicked.connect(self._basculer_tiroir)
        h.addWidget(self._btn_etapes)

        # Rappel du serveur visé : la connexion du parcours est DÉDIÉE et peut
        # viser une autre machine que le reste de l'appli (pastille orange alors).
        self._pastille_connexion = QLabel("●")
        h.addWidget(self._pastille_connexion)
        self._lbl_connexion_derouler = _LabelCliquable("Déconnecté")
        self._lbl_connexion_derouler.clique.connect(
            lambda: self._ouvrir_dialogue_connexion("primaire")
        )
        self._lbl_connexion_derouler.setMaximumWidth(200)
        self._lbl_connexion_derouler.setStyleSheet(
            f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_SM}px;"
        )
        h.addWidget(self._lbl_connexion_derouler, 1)

        self._btn_tout = QPushButton("Tout vérifier")
        apply_button_style_to_widget(self._btn_tout, "secondary")
        self._btn_tout.clicked.connect(self._tout_verifier)
        h.addWidget(self._btn_tout)
        self._btn_enchainer = QPushButton("Enchaîner")
        apply_button_style_to_widget(self._btn_enchainer, "secondary")
        self._btn_enchainer.setToolTip(
            "Exécuter les étapes restantes l'une après l'autre ; l'enchaînement "
            "s'arrête sur une étape à faire vous-même ou en cas d'échec."
        )
        self._btn_enchainer.clicked.connect(self._enchainer)
        h.addWidget(self._btn_enchainer)

        self._btn_menu = QPushButton("…")
        apply_button_style_to_widget(self._btn_menu, "secondary")
        self._btn_menu.setToolTip("Autres actions sur ce parcours")
        self._menu_parcours = QMenu(self._btn_menu)
        self._btn_menu.clicked.connect(self._ouvrir_menu_parcours)
        h.addWidget(self._btn_menu)
        return barre

    def _ouvrir_menu_parcours(self) -> None:
        """Menu « ⋯ » : rempli à l'ouverture, selon le parcours et la largeur."""
        menu = self._menu_parcours
        menu.clear()
        if not self._btn_tout.isVisible():
            # Page étroite : ces deux actions ont quitté la barre du haut.
            action = menu.addAction("Tout vérifier", self._tout_verifier)
            action.setEnabled(self._btn_tout.isEnabled())
            action = menu.addAction("Enchaîner les étapes restantes", self._enchainer)
            action.setEnabled(self._btn_enchainer.isEnabled())
            menu.addSeparator()
        courant = self._parcours_courant()
        parcours = courant[0] if courant is not None else None
        if parcours is not None and parcours.embranchement is not None:
            choisie = parcours.embranchement.voie(self._voie_affichee(parcours))
            if choisie is not None:
                menu.addAction("Changer de voie…", lambda: self._choisir_voie(""))
        if parcours is not None:
            menu.addAction("Présentation du parcours", self._montrer_presentation)
            menu.addAction(
                "Lire en fiche…", lambda pid=parcours.parcours_id: self._ouvrir_fiche(pid)
            )
        menu.exec(self._btn_menu.mapToGlobal(self._btn_menu.rect().bottomLeft()))

    # ------------------------------------------------------------- rail, tiroir
    def _build_rail(self) -> QWidget:
        """Rail des étapes : chapitres repliés (pastille + compteur), le chapitre
        courant déplié en sous-liste. C'est la liste de navigation de la page :
        `_liste` reste la seule source de l'étape sélectionnée."""
        rail = QWidget()
        v = QVBoxLayout(rail)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)

        self._liste = _ListeSommaire()
        self._liste.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._liste.currentRowChanged.connect(self._selectionner_ligne)
        # Un clic sur l'en-tête d'un chapitre y mène (première étape non faite).
        self._liste.itemClicked.connect(self._sur_clic_rail)
        v.addWidget(self._liste, 1)
        return rail

    def _build_tiroir(self, page: QWidget) -> QFrame:
        """Tiroir « Étapes » (page étroite) : panneau superposé, fermable (×, Échap,
        ou en choisissant une étape)."""
        tiroir = QFrame(page)
        tiroir.setObjectName("tiroirEtapes")
        tiroir.setStyleSheet(
            f"#tiroirEtapes {{ background:{COLORS['card_bg']}; "
            f"border:1px solid {COLORS['border']}; border-radius:{RADIUS}px; }}"
        )
        tiroir.hide()
        _appliquer_ombre_carte(tiroir)
        v = QVBoxLayout(tiroir)
        v.setContentsMargins(12, 10, 12, 12)
        v.setSpacing(8)
        tete = QHBoxLayout()
        titre = QLabel("Étapes du parcours")
        titre.setStyleSheet(f"color:{COLORS['text_primary']}; font-weight:700;")
        tete.addWidget(titre, 1)
        fermer = QPushButton("×")
        apply_button_style_to_widget(fermer, "subtle")
        fermer.setToolTip("Fermer (Échap)")
        fermer.clicked.connect(self._fermer_tiroir)
        tete.addWidget(fermer)
        v.addLayout(tete)
        self._slot_tiroir = QVBoxLayout()
        self._slot_tiroir.setContentsMargins(0, 0, 0, 0)
        v.addLayout(self._slot_tiroir, 1)
        QShortcut(QKeySequence(Qt.Key_Escape), tiroir, self._fermer_tiroir,
                  context=Qt.WidgetWithChildrenShortcut)
        return tiroir

    def _placer_tiroir(self) -> None:
        """Le tiroir couvre la gauche de l'écran, sous la barre du haut."""
        if not hasattr(self, "_tiroir") or not hasattr(self, "_page_derouler"):
            return
        page = self._page_derouler
        haut = self._barre_haut.geometry().bottom() + GAP
        largeur = min(_LARGEUR_RAIL + 60, max(page.width() - 24, 200))
        self._tiroir.setGeometry(0, haut, largeur, max(page.height() - haut, 120))

    def _basculer_tiroir(self) -> None:
        if self._tiroir.isVisible():
            self._fermer_tiroir()
            return
        self._placer_tiroir()
        self._tiroir.show()
        self._tiroir.raise_()
        self._liste.setFocus()

    def _fermer_tiroir(self) -> None:
        if hasattr(self, "_tiroir") and self._tiroir.isVisible():
            self._tiroir.hide()

    # ---------------------------------------------------------- colonne centrale
    def _build_colonne_centre(self) -> QWidget:
        col = QWidget()
        v = QVBoxLayout(col)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)

        self._scroll_area = QScrollArea()
        self._scroll_area.setWidgetResizable(True)
        self._scroll_area.setFrameShape(QFrame.NoFrame)
        self._scroll_area.setStyleSheet("QScrollArea { background:transparent; }")
        self._scroll_area.setWidget(self._build_lecture())

        # Activité du serveur dépliée : au-dessus de la barre d'action, dans un
        # séparateur pour qu'on choisisse sa hauteur. Repliée, elle tient sur une
        # ligne SOUS la barre (voir `_appliquer_repli_console`).
        self._console_haut = QWidget()
        self._lay_console_haut = QVBoxLayout(self._console_haut)
        self._lay_console_haut.setContentsMargins(0, 0, 0, 0)
        self._split_lecture = QSplitter(Qt.Vertical)
        self._split_lecture.addWidget(self._scroll_area)
        self._split_lecture.addWidget(self._console_haut)
        self._split_lecture.setCollapsible(0, False)
        self._split_lecture.setCollapsible(1, False)
        self._split_lecture.setStretchFactor(0, 3)
        self._split_lecture.setStretchFactor(1, 2)
        v.addWidget(self._split_lecture, 1)

        # Lexique sous la lecture (page moins large que SEUIL_LEXIQUE_A_DROITE).
        self._slot_lexique_bas = QVBoxLayout()
        self._slot_lexique_bas.setContentsMargins(0, 0, 0, 0)
        v.addLayout(self._slot_lexique_bas)

        v.addWidget(self._build_barre_action())

        self._zone_console_bas = QWidget()
        self._lay_console_bas = QVBoxLayout(self._zone_console_bas)
        self._lay_console_bas.setContentsMargins(4, 0, 4, 0)
        v.addWidget(self._zone_console_bas)

        self._console = StreamConsole()
        # Le moteur ne sait pas interrompre une commande lancée : pas de « Stop »
        # qui ne ferait rien (il restait grisé en permanence).
        self._console.set_stop_visible(False)
        self._lay_console_bas.addWidget(self._console)
        self._console_haut.setVisible(False)

        # Console repliée au repos : une ligne (état + dernière ligne reçue) tant
        # que rien ne se passe, dépliée d'elle-même dès qu'une commande tourne.
        # Voir `_montrer_console_auto` / `_planifier_repli` / `_appliquer_repli_console`.
        self._console.activer_repli()
        self._console.bascule_demandee.connect(self._on_bascule_console)
        self._console_replie = True          # état voulu
        self._console_epinglee = False       # dépliée à la main, ou après un échec : on n'y touche pas
        self._console_ouverte_auto = False   # dépliée par l'appli : elle la replie après coup
        self._hauteur_console = 0            # hauteur dépliée, à restaurer
        self._timer_repli = QTimer(self)
        self._timer_repli.setSingleShot(True)
        self._timer_repli.timeout.connect(self._replier_si_inactif)
        QTimer.singleShot(0, self._appliquer_repli_console)
        return col

    def _build_lecture(self) -> QWidget:
        """Contenu défilant : la page de lecture de l'étape (largeur bornée)."""
        contenu = QWidget()
        lv = QVBoxLayout(contenu)
        lv.setContentsMargins(4, 4, 12, 12)
        lv.setSpacing(GAP)

        # ── Choix de voie (parcours à embranchement). Trois éléments, en tête de
        # lecture, calculés par core/choix_voie.py :
        # - le CARREFOUR, tant qu'aucune voie n'est choisie pour ce serveur : la
        #   question, puis une carte par voie (jamais de choix fait d'office ;
        #   la détection met seulement une voie en avant) ;
        # - le RAPPEL « Voie : X · Changer de voie », une fois la voie choisie,
        #   visible à toutes les largeurs (le rail, lui, passe en tiroir) ;
        # - l'ALERTE, quand le serveur montre une autre voie que celle retenue.
        self._carte_voie = QFrame()
        self._carte_voie.setObjectName("carrefourVoies")
        self._carte_voie.setStyleSheet(
            f"#carrefourVoies {{ background:{COLORS['card_bg']}; border:1px solid "
            f"{COLORS['border']}; border-radius:{RADIUS}px; }}"
            "#carrefourVoies QLabel { background:transparent; border:none; }"
        )
        v_carrefour = QVBoxLayout(self._carte_voie)
        v_carrefour.setContentsMargins(PAD_H, PAD_H, PAD_H, PAD_H)
        v_carrefour.setSpacing(GAP)
        surtitre = QLabel("Avant d'aller plus loin")
        surtitre.setStyleSheet(
            f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_XS}px; font-weight:600;"
        )
        v_carrefour.addWidget(surtitre)
        titre_carrefour = QLabel("Choisissez votre voie")
        titre_carrefour.setWordWrap(True)
        titre_carrefour.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-size:{FONT_PT_SECTION}px; font-weight:700;"
        )
        v_carrefour.addWidget(titre_carrefour)
        self._voie_question = _texte_pedagogique()
        self._voie_question.anchorClicked.connect(self._on_lien_clique)
        self._voie_question.highlighted.connect(
            lambda url: infobulle_lien(url, self._voie_question)
        )
        v_carrefour.addWidget(self._voie_question)
        # Les cartes passent à la ligne d'elles-mêmes : trois de front sur une
        # lecture large, empilées sur un petit écran.
        self._conteneur_voies = QWidget()
        self._voie_boutons = FlowLayout(
            self._conteneur_voies, marge=0, espacement=GAP, centrer=False
        )
        v_carrefour.addWidget(self._conteneur_voies)
        note = QLabel(
            "Vous pourrez changer de voie plus tard : ce choix ne modifie rien sur le serveur."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_SM}px;")
        v_carrefour.addWidget(note)
        lv.addWidget(self._carte_voie)
        self._carte_voie.setVisible(False)

        self._rangee_voie = QWidget()
        h_voie = QHBoxLayout(self._rangee_voie)
        h_voie.setContentsMargins(0, 0, 0, 0)
        h_voie.setSpacing(GAP_SM)
        self._lbl_voie_retenue = QLabel("")
        self._lbl_voie_retenue.setTextFormat(Qt.RichText)
        self._lbl_voie_retenue.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-size:{FONT_PT_SM}px;"
        )
        h_voie.addWidget(self._lbl_voie_retenue)
        btn_changer = QPushButton("Changer de voie")
        apply_button_style_to_widget(btn_changer, "subtle")
        btn_changer.setToolTip("Revenir au choix de la voie (rien ne change sur le serveur)")
        btn_changer.clicked.connect(lambda: self._choisir_voie(""))
        h_voie.addWidget(btn_changer)
        h_voie.addStretch(1)
        lv.addWidget(self._rangee_voie)
        self._rangee_voie.setVisible(False)

        self._alerte_voie = QFrame()
        self._alerte_voie.setObjectName("alerteVoie")
        self._alerte_voie.setStyleSheet(
            f"#alerteVoie {{ background:{COLORS['warning_soft']}; border:1px solid "
            f"{COLORS['warning']}; border-radius:{RADIUS}px; }}"
            "#alerteVoie QLabel { background:transparent; border:none; }"
        )
        h_alerte = QHBoxLayout(self._alerte_voie)
        h_alerte.setContentsMargins(PAD_H, PAD_XS, PAD_V, PAD_XS)
        h_alerte.setSpacing(PAD_V)
        self._lbl_alerte_voie = QLabel("")
        self._lbl_alerte_voie.setWordWrap(True)
        self._lbl_alerte_voie.setMinimumWidth(80)
        self._lbl_alerte_voie.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._lbl_alerte_voie.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-size:{FONT_PT_SM}px;"
        )
        h_alerte.addWidget(self._lbl_alerte_voie, 1)
        self._btn_alerte_voie = QPushButton("Prendre cette voie")
        apply_button_style_to_widget(self._btn_alerte_voie, "secondary")
        self._btn_alerte_voie.clicked.connect(
            lambda: self._choisir_voie(self._voie_detectee)
        )
        h_alerte.addWidget(self._btn_alerte_voie, 0, Qt.AlignVCenter)
        lv.addWidget(self._alerte_voie)
        self._alerte_voie.setVisible(False)
        self._voie_detectee = ""

        # ── En-tête : surtitre (chapitre · étape N sur M), grand titre, pastilles.
        self._lbl_situation = QLabel("")
        self._lbl_situation.setWordWrap(True)
        self._lbl_situation.setStyleSheet(
            f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_SM}px; font-weight:600;"
        )
        lv.addWidget(self._lbl_situation)
        self._detail_titre = QLabel("Sélectionnez une étape")
        self._detail_titre.setWordWrap(True)
        self._detail_titre.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lv.addWidget(self._detail_titre)
        self._taille_titre = 0

        rangee = QWidget()
        flux = FlowLayout(rangee, marge=0, espacement=6)
        self._detail_etat = QLabel("")
        self._detail_etat.setToolTip(_LEGENDE_PASTILLE)
        flux.addWidget(self._detail_etat)
        self._pastilles_etape = []
        for _ in range(3):
            chip = QLabel("")
            flux.addWidget(chip)
            chip.setVisible(False)
            self._pastilles_etape.append(chip)
        for etiquette in (self._detail_etat, *self._pastilles_etape):
            etiquette.setMinimumHeight(22)
            etiquette.setAlignment(Qt.AlignVCenter)
        lv.addWidget(rangee)
        self._rangee_pastilles = rangee

        # ── Bilan (réussie / déjà en place) : la phrase complète, en encadré de
        # réussite, en tête de lecture. Remplace la fenêtre surgissante d'avant :
        # le rappel qu'on ne veut pas manquer est sous les yeux, et copiable
        # (« Copier le bilan » dans la barre d'action).
        self._encadre_bilan = QFrame()
        self._encadre_bilan.setObjectName("encadreBilan")
        self._encadre_bilan.setStyleSheet(
            f"#encadreBilan {{ background:{COLORS['success_soft']}; border:none; "
            f"border-left:{BORDURE_ACCENT}px solid {COLORS['success']}; border-radius:{RADIUS}px; }}"
        )
        vb = QVBoxLayout(self._encadre_bilan)
        vb.setContentsMargins(14, 8, 12, 8)
        vb.setSpacing(2)
        self._bilan_titre = QLabel("")
        self._bilan_titre.setStyleSheet(
            f"color:{COLORS['success']}; font-weight:700; font-size:{FONT_PT_SM}px; "
            "border:none; background:transparent;"
        )
        vb.addWidget(self._bilan_titre)
        self._carte_bilan_expl = _texte_pedagogique()
        vb.addWidget(self._carte_bilan_expl)
        # Avant / après (Etape.constat) : rempli par `_maj_constat`, caché sinon.
        self._bilan_constat = QWidget()
        self._bilan_constat.setStyleSheet("background:transparent;")
        self._bilan_constat_lay = QVBoxLayout(self._bilan_constat)
        self._bilan_constat_lay.setContentsMargins(0, 6, 0, 2)
        self._bilan_constat_lay.setSpacing(4)
        vb.addWidget(self._bilan_constat)
        self._bilan_constat.setVisible(False)
        lv.addWidget(self._encadre_bilan)
        self._encadre_bilan.setVisible(False)

        # ── Tête de lecture : l'essentiel (ou, sans essentiel, l'explication),
        # sans cadre, un peu plus grand que le reste.
        self._essentiel_expl = _texte_pedagogique()
        self._essentiel_expl.setStyleSheet(
            _STYLE_ZONE_MARKDOWN.replace("font-size:14px", f"font-size:{FONT_PT_MOYEN}px")
        )
        lv.addWidget(self._essentiel_expl)

        # ── Fiche du catalogue : « en bref », puis ce qu'il faut faire avant.
        self._slot_faits_texte = QVBoxLayout()
        self._slot_faits_texte.setContentsMargins(0, 0, 0, 0)
        self._slot_faits_texte.addWidget(self._faits)
        lv.addLayout(self._slot_faits_texte)
        self._faits.setVisible(False)
        lv.addWidget(self._bloc_avant)
        self._bloc_avant.setVisible(False)

        # ── Onglets à la place des cartes repliables empilées. Barre d'onglets +
        # pile dont la hauteur suit l'onglet affiché : pas de défilement dans le
        # défilement, la page entière défile.
        # SafeTabBar : la molette fait défiler la page, pas changer d'onglet.
        self._onglets = SafeTabBar()
        self._onglets.setExpanding(False)
        self._onglets.setUsesScrollButtons(True)
        self._onglets.setDrawBase(False)
        self._pile_onglets = DynamicStackedWidget()
        self._detail_expl_carte = _texte_pedagogique()
        self._cmds_container = QWidget()
        v_cmds = QVBoxLayout(self._cmds_container)
        v_cmds.setContentsMargins(0, 0, 0, 0)
        v_cmds.setSpacing(4)
        self._blocs_container = QWidget()
        v_blocs = QVBoxLayout(self._blocs_container)
        v_blocs.setContentsMargins(0, 0, 0, 0)
        v_blocs.setSpacing(6)
        self._plus_loin_expl = _texte_pedagogique()
        self._carte_echec_expl = _texte_pedagogique()
        # Un onglet = une clé (`_ONGLET_*`), qui est aussi le rang de sa page dans
        # la pile. Les onglets sans contenu ne sont pas créés (voir `_poser_onglets`).
        for rang, contenu_onglet in enumerate((
            self._detail_expl_carte,
            self._cmds_container,
            self._blocs_container,
            self._plus_loin_expl,
            self._carte_echec_expl,
        )):
            # Chaque page est enveloppée : sa hauteur (celle de son contenu) passe
            # alors par un layout, que la pile sait lire.
            enveloppe = QWidget()
            ve = QVBoxLayout(enveloppe)
            ve.setContentsMargins(0, GAP, 0, 0)
            ve.addWidget(contenu_onglet)
            ve.addStretch(1)
            self._pile_onglets.addWidget(enveloppe)
            assert rang == self._pile_onglets.count() - 1
        self._onglets.currentChanged.connect(self._sur_onglet)
        # Étape lancée depuis cette page : son résultat choisit l'onglet
        # (« Aller plus loin » ou « Si ça échoue »), pas un « Tout vérifier ».
        self._execution_suivie: str | None = None
        self._onglets_poses: list[tuple[int, str]] = []   # (clé, libellé) affichés
        self._onglets_contenu: dict[int, str] = {}        # rempli par `_maj_detail`
        lv.addWidget(self._onglets)
        lv.addWidget(self._pile_onglets)
        # ── Fiche du catalogue : les compléments du logiciel.
        lv.addWidget(self._bloc_apres)
        self._bloc_apres.setVisible(False)
        lv.addStretch(1)

        # Tous les textes pédagogiques passent leurs liens par la page : les
        # `lexique:` ouvrent le panneau, le web part vers le navigateur.
        for zone in (
            self._essentiel_expl,
            self._detail_expl_carte,
            self._plus_loin_expl,
            self._carte_echec_expl,
            self._carte_bilan_expl,
        ):
            self._brancher_lexique(zone)
            # Sans marge de document : le texte s'aligne sur le titre de l'étape.
            zone.document().setDocumentMargin(0)

        # Largeur de lecture bornée (~65-85 caractères par ligne), calée à gauche.
        contenu.setMaximumWidth(_LARGEUR_LECTURE)
        enveloppe = QWidget()
        h_enveloppe = QHBoxLayout(enveloppe)
        h_enveloppe.setContentsMargins(0, 0, 0, 0)
        h_enveloppe.addWidget(contenu, 1)
        # Fiche du catalogue, sans rail : la lecture se cale à gauche, sinon elle
        # sauterait d'un bord à l'autre entre une fiche et ses compléments.
        self._cale_lecture = QWidget()
        self._cale_lecture.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        h_enveloppe.addWidget(self._cale_lecture)
        self._cale_lecture.setVisible(False)
        return enveloppe

    def _poser_onglets(self, onglets: list[tuple[int, str]]) -> None:
        """Recrée la barre d'onglets si la liste (clé, libellé) a changé.

        Plutôt que masquer des onglets (`setTabVisible`) : un onglet masqué
        laissait un trou à sa place dans la barre stylée (constaté le 24/12/2026).
        """
        if onglets == self._onglets_poses:
            return
        self._onglets_poses = list(onglets)
        self._onglets.blockSignals(True)
        while self._onglets.count():
            self._onglets.removeTab(0)
        for cle, libelle in onglets:
            self._onglets.setTabData(self._onglets.addTab(libelle), cle)
        self._onglets.blockSignals(False)
        self._onglets.setVisible(bool(onglets))
        self._pile_onglets.setVisible(bool(onglets))

    def _cles_onglets(self) -> list[int]:
        return [cle for cle, _libelle in self._onglets_poses]

    def _sur_onglet(self, rang: int) -> None:
        if rang >= 0:
            self._pile_onglets.setCurrentIndex(self._onglets.tabData(rang))

    def _choisir_onglet(self, moment: str = "ouverture") -> None:
        """Onglet affiché selon le moment (`onglet_du_moment`) : ouverture →
        « Pourquoi », exécution → « Ce que l'appli va faire », réussite →
        « Aller plus loin », échec → « Si ça échoue »."""
        cles = self._cles_onglets()
        if not cles:
            return
        noms = [_NOMS_ONGLETS[c] for c in cles]
        actuel = self._onglets.tabData(self._onglets.currentIndex())
        nom = onglet_du_moment(moment, noms, _NOMS_ONGLETS.get(actuel))
        cible = cles[noms.index(nom)]
        self._onglets.setCurrentIndex(cles.index(cible))
        self._pile_onglets.setCurrentIndex(cible)

    def _montrer_onglet(self, cle: int) -> None:
        """Ouvre un onglet sur demande (« Lire l'aide ») et le fait voir."""
        cles = self._cles_onglets()
        if cle not in cles:
            return
        self._onglets.setCurrentIndex(cles.index(cle))
        QTimer.singleShot(0, lambda: self._scroll_area.ensureWidgetVisible(self._onglets, 0, 40))

    # ------------------------------------------------------------ barre d'action
    def _build_barre_action(self) -> QFrame:
        """Barre d'action collée en bas : « ‹ », ce que fait le bouton (une
        ligne élidée, texte complet en info-bulle), les boutons selon l'état —
        un seul bouton plein —, « › ». Contenu décidé par la règle pure
        `core.presentation_etape.barre_action`."""
        barre = QFrame()
        barre.setObjectName("barreAction")
        self._barre_action = barre
        self._couleur_barre = ""
        h = QHBoxLayout(barre)
        h.setContentsMargins(8, 6, 8, 6)
        h.setSpacing(8)
        self._lay_barre_action = h

        self._btn_precedent = QPushButton("‹")
        apply_button_style_to_widget(self._btn_precedent, "secondary")
        self._btn_precedent.setToolTip("Étape précédente")
        self._btn_precedent.setFixedWidth(36)
        self._btn_precedent.clicked.connect(self._etape_precedente)
        h.addWidget(self._btn_precedent)

        self._lbl_icone_barre = QLabel("")
        self._lbl_icone_barre.setFixedWidth(18)
        self._lbl_icone_barre.setAlignment(Qt.AlignCenter)
        h.addWidget(self._lbl_icone_barre)
        self._lbl_resume = _LabelElide("")
        self._lbl_resume.setStyleSheet(f"color:{COLORS['text_primary']}; border:none; background:transparent;")
        h.addWidget(self._lbl_resume, 1)
        self._progres_barre = QProgressBar()
        self._progres_barre.setRange(0, 0)          # indéterminée tant que le moteur ne compte pas
        self._progres_barre.setTextVisible(False)
        self._progres_barre.setFixedSize(72, 6)
        h.addWidget(self._progres_barre)
        self._progres_barre.setVisible(False)

        self._boutons_barre: dict[str, QPushButton] = {}
        self._style_boutons_barre: dict[str, str] = {}
        for role in _ROLES_BARRE:
            bouton = QPushButton("")
            bouton.clicked.connect(lambda _=False, r=role: self._sur_bouton_barre(r))
            h.addWidget(bouton)
            bouton.setVisible(False)
            self._boutons_barre[role] = bouton

        self._btn_suivant = QPushButton("›")
        apply_button_style_to_widget(self._btn_suivant, "secondary")
        self._btn_suivant.setToolTip("Étape suivante")
        self._btn_suivant.setFixedWidth(36)
        self._btn_suivant.clicked.connect(self._etape_suivante)
        h.addWidget(self._btn_suivant)
        self._maj_style_barre(COLORS["primary"])
        return barre

    def _maj_style_barre(self, couleur: str) -> None:
        if couleur == self._couleur_barre:
            return
        self._couleur_barre = couleur
        self._barre_action.setStyleSheet(
            f"#barreAction {{ background:{COLORS['card_bg']}; "
            f"border:1px solid {COLORS['border']}; border-left:{BORDURE_ACCENT}px solid {couleur}; "
            f"border-radius:{RADIUS}px; }}"
        )

    def _sur_bouton_barre(self, role: str) -> None:
        if self._cat.sur_bouton(role):
            return
        if role == "passer":
            self._passer_courante()
        elif role == "ne_plus_ignorer":
            self._ne_plus_ignorer_courante()
        elif role == "connecter":
            # La connexion DES PARCOURS (barre du haut) : le serveur principal
            # d'abord, puis le second si le parcours en vise deux.
            self._ouvrir_dialogue_connexion(
                "second" if self.is_connected() and self._est_multicible() else "primaire")
        elif role == "echec_manuelle":
            self._signaler_echec_manuelle()
        elif role == "verifier":
            self._verifier_courante()
        elif role in ("executer", "reessayer"):
            self._executer_courante()
        elif role == "cocher":
            self._cocher_manuelle(True)
        elif role == "decocher":
            self._cocher_manuelle(False)
        elif role == "arreter":
            self._arreter_courante()
        elif role == "suivant":
            self._etape_suivante()
        elif role == "copier_bilan":
            self._copier_bilan()
        elif role == "lire_aide":
            self._montrer_onglet(_ONGLET_ECHEC)
        elif role == "arreter_enchainement":
            self._stop_enchainement(
                "Enchaînement arrêté à votre demande : l'étape en cours, s'il y en a "
                "une, va jusqu'au bout."
            )

    def _copier_bilan(self) -> None:
        etape = self._etape_courante_obj()
        if etape is None or not etape.bilan:
            return
        QGuiApplication.clipboard().setText(self._substituer(etape, etape.bilan))
        bouton = self._boutons_barre["copier_bilan"]
        bouton.setText("Copié ✓")
        QTimer.singleShot(1500, lambda: bouton.setText("Copier le bilan"))

    # ---------------------------------------------------------------- lexique
    def _build_panneau_lexique(self) -> QFrame:
        """Panneau Lexique (brique 35), unique et réutilisé : à droite de la
        lecture sur une page très large, sinon juste au-dessus de la barre
        d'action. Fermable ; jamais de dialogue modal."""
        cadre = QFrame()
        cadre.setObjectName("panneauLexique")
        cadre.setStyleSheet(
            f"#panneauLexique {{ background:{COLORS['bg_alt']}; "
            f"border:1px solid {COLORS['border']}; border-left:{BORDURE_ACCENT}px solid {COLORS['info']}; "
            f"border-radius:{RADIUS}px; }}"
        )
        v = QVBoxLayout(cadre)
        v.setContentsMargins(12, 6, 8, 8)
        v.setSpacing(2)
        tete = QHBoxLayout()
        self._lbl_lexique_titre = QLabel("Lexique")
        self._lbl_lexique_titre.setStyleSheet(
            f"color:{COLORS['info']}; font-weight:700; border:none; background:transparent;"
        )
        tete.addWidget(self._lbl_lexique_titre, 1)
        fermer = QPushButton("×")
        apply_button_style_to_widget(fermer, "subtle")
        fermer.setToolTip("Fermer le lexique")
        fermer.clicked.connect(self._fermer_lexique)
        tete.addWidget(fermer)
        v.addLayout(tete)
        # Défilement propre (la définition peut être longue) : ce panneau n'est
        # jamais dans la zone de lecture qui défile, pas de double ascenseur.
        self._lexique_expl = QTextBrowser()
        self._lexique_expl.setFrameShape(QFrame.NoFrame)
        self._lexique_expl.setStyleSheet(_STYLE_ZONE_MARKDOWN)
        self._lexique_expl.document().setDefaultStyleSheet(_MARKDOWN_CSS)
        self._lexique_expl.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._brancher_lexique(self._lexique_expl)
        # Hauteur bornée à la définition : une définition courte ne réserve pas
        # un grand panneau vide au-dessus de la barre d'action.
        self._lexique_expl.document().documentLayout().documentSizeChanged.connect(
            lambda taille: self._lexique_expl.setMaximumHeight(int(taille.height()) + 12)
        )
        v.addWidget(self._lexique_expl, 1)
        return cadre

    def _montrer_presentation(self) -> None:
        """Présentation du parcours (sa description, montrée autrefois sur
        « Préparer »), dans le panneau du lexique : rien ne cache la lecture."""
        courant = self._parcours_courant()
        if courant is None:
            return
        parcours = courant[0]
        self._lbl_lexique_titre.setText(f"Présentation — {titre_sans_numero(parcours.titre)}")
        self._lexique_expl.setHtml(render_markdown(parcours.description))
        self._lexique_ouvert = True
        self._appliquer_agencement()

    def _fermer_lexique(self) -> None:
        self._lexique_ouvert = False
        self._appliquer_agencement()

    # ======================================================================
    #                    AGENCEMENT : UNE SEULE RÈGLE, LA LARGEUR
    # ======================================================================
    def _appliquer_agencement(self) -> None:
        """Rail ou tiroir, lexique à droite ou en bas, barre du haut complète
        ou compacte, taille du titre : tout découle de la largeur de la page
        (`core.presentation_etape.agencement`). Appelée à chaque
        redimensionnement et quand le lexique s'ouvre ou se ferme."""
        if not hasattr(self, "_rail"):
            return
        ag = agencement(self.width())
        # Fiche d'un logiciel : ni rail ni progression, ses étapes sont listées
        # dans la page. Guide du catalogue : le déroulé, sans gestes groupés.
        catalogue = self._cat.fiche is not None
        fiche = self._cat.mode_fiche()

        # Rail : colonne de gauche, ou tiroir.
        if ag.rail and self._rail.parent() is not self._colonne_rail:
            self._slot_tiroir.removeWidget(self._rail)
            self._slot_rail.addWidget(self._rail)
            self._fermer_tiroir()
        elif not ag.rail and self._rail.parent() is self._colonne_rail:
            self._slot_rail.removeWidget(self._rail)
            self._slot_tiroir.addWidget(self._rail)
        self._colonne_rail.setVisible(ag.rail and not fiche)
        self._btn_etapes.setVisible(not ag.rail and not fiche)
        self._lbl_prog.setVisible(ag.rail and not fiche)
        self._barre_progression.setVisible(not fiche)
        self._cale_lecture.setVisible(fiche)
        self._btn_precedent.setVisible(not fiche)
        self._btn_suivant.setVisible(not fiche)

        # Barre du haut : sur une page étroite, deux actions passent dans « ⋯ ».
        # Jamais « Enchaîner » dans un catalogue : il installerait tout le menu.
        self._btn_tout.setVisible(ag.barre_complete and not catalogue)
        self._btn_enchainer.setVisible(ag.barre_complete and not catalogue)
        self._btn_menu.setVisible(not catalogue)

        # « En bref » d'une fiche : à droite dès que la page a sa largeur de rail.
        if ag.rail and self._faits.parent() is not self._colonne_faits:
            self._slot_faits_texte.removeWidget(self._faits)
            self._slot_faits_droite.insertWidget(0, self._faits)
        elif not ag.rail and self._faits.parent() is self._colonne_faits:
            self._slot_faits_droite.removeWidget(self._faits)
            self._slot_faits_texte.addWidget(self._faits)
        self._faits.set_compact(not ag.rail)
        self._colonne_faits.setVisible(ag.rail and self._cat.sur_principale())

        # Lexique : à droite (page très large) ou au-dessus de la barre d'action.
        panneau = self._panneau_lexique
        if ag.lexique_a_droite and panneau.parent() is not self._colonne_lexique:
            self._slot_lexique_bas.removeWidget(panneau)
            self._slot_lexique_droite.insertWidget(0, panneau, 1)
        elif not ag.lexique_a_droite and panneau.parent() is self._colonne_lexique:
            self._slot_lexique_droite.removeWidget(panneau)
            self._slot_lexique_bas.addWidget(panneau)
        panneau.setMaximumHeight(16777215 if ag.lexique_a_droite else _HAUTEUR_LEXIQUE_BAS)
        panneau.setVisible(self._lexique_ouvert)
        self._colonne_lexique.setVisible(ag.lexique_a_droite and self._lexique_ouvert)

        if ag.taille_titre != self._taille_titre:
            self._taille_titre = ag.taille_titre
            self._detail_titre.setStyleSheet(
                f"color:{COLORS['text_primary']}; font-size:{ag.taille_titre}px; "
                "font-weight:700;"
            )
        self._placer_tiroir()

    # ======================================================================
    #                        CONSOLE REPLIÉE AU REPOS
    # ======================================================================
    def _appliquer_repli_console(self) -> None:
        """Pose la console selon l'état voulu (`_console_replie`).

        Repliée : une ligne (état, dernière ligne reçue, « Afficher ») sous la
        barre d'action ; la lecture garde toute la hauteur. Dépliée : au-dessus
        de la barre, à la hauteur d'avant le repli, ou 40 % de la colonne la
        première fois."""
        replie = self._console_replie
        if replie and self._console.parent() is not self._zone_console_bas:
            self._lay_console_haut.removeWidget(self._console)
            self._lay_console_bas.addWidget(self._console)
        elif not replie and self._console.parent() is not self._console_haut:
            self._lay_console_bas.removeWidget(self._console)
            self._lay_console_haut.addWidget(self._console)
        self._console.set_replie(replie)
        self._console.setMinimumHeight(0 if replie else 110)
        self._console_haut.setVisible(not replie)
        self._zone_console_bas.setVisible(replie)
        if not replie:
            total = sum(self._split_lecture.sizes()) or 600
            haut = self._hauteur_console or total * 2 // 5
            self._split_lecture.setSizes([max(total - haut, 120), haut])

    def _poser_repli(self, replie: bool) -> None:
        if replie == self._console_replie:
            return
        if replie and self._console.parent() is self._console_haut:
            # Retient la hauteur choisie, pour la rendre à la prochaine ouverture.
            self._hauteur_console = self._split_lecture.sizes()[1]
        self._console_replie = replie
        self._appliquer_repli_console()

    def _on_bascule_console(self, replie: bool) -> None:
        """Clic sur « Afficher / Masquer » : l'utilisateur décide, l'appli n'y touche plus
        (déplier = épingler ; replier = rendre la main à l'automatisme)."""
        self._timer_repli.stop()
        self._console_epinglee = not replie
        self._console_ouverte_auto = False
        self._poser_repli(replie)

    def _montrer_console_auto(self, epingler: bool = False) -> None:
        """Déplie la console parce qu'il se passe quelque chose (commande lancée,
        sortie reçue, échec). `epingler` : ne pas la replier seule ensuite."""
        self._timer_repli.stop()
        if epingler:
            self._console_epinglee = True
        if self._console_replie:
            self._console_ouverte_auto = True
            self._poser_repli(False)

    def _planifier_repli(self) -> None:
        """Étape terminée sans échec : on laisse lire la sortie quelques secondes,
        puis la console repart sur une ligne — sauf si l'utilisateur l'a dépliée."""
        if self._console_replie or self._console_epinglee or not self._console_ouverte_auto:
            return
        self._timer_repli.start(4000)

    def _replier_si_inactif(self) -> None:
        if self._console_epinglee or self._operation_en_cours() or self._enchainer_actif:
            return
        self._console_ouverte_auto = False
        self._poser_repli(True)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._appliquer_agencement_bibliotheque()
        self._appliquer_agencement()

    # ======================================================================
    #                            PARCOURS / SÉLECTION
    # ======================================================================
    def _parcours_courant(self):
        """(Parcours, etat, checks) du parcours ouvert, ou None (aucun encore)."""
        for charge in self._parcours_charges:
            if charge[0].parcours_id == self._parcours_id_courant:
                return charge
        return None

    # ------------------------------------------------- contrat set_params
    def set_params(self, parcours_id: str = "", logiciel: str = "", **_ignore):
        """Ouvre un parcours donné (lien « Guide » d'une autre page, brique 25).

        `main_window._open_page` appelle cette méthode quand une page ouvre
        Installation & guides sur une fiche précise
        (`open_page("installation", parcours_id="usage_npm")`). Id inconnu →
        aucun changement, jamais d'erreur. Le parcours s'ouvre sur l'écran
        d'étape — en lecture tant que la connexion n'est pas prête.

        `logiciel` : pour un parcours présenté en catalogue, la fiche à ouvrir
        (« paperless » depuis la page Services) ; inconnu → le catalogue.
        """
        cle = f"{parcours_id}/{logiciel}"
        if logiciel and any(f.cle == cle for f in self._cat.fiches):
            self._cat.ouvrir_fiche(cle)
        elif parcours_id in self._catalogue or parcours_id == cl.ID_VITRINE:
            self._ouvrir_parcours(parcours_id)

    def _ouvrir_parcours(self, parcours_id: str, etape_id: str = "") -> None:
        """Clic sur une carte (ou « Reprendre ») : l'écran d'étape du parcours,
        à `etape_id` si donnée, sinon là où on en était. Un parcours présenté en
        catalogue ouvre le catalogue, ou la fiche de cette étape."""
        if self._cat.ouvrir_lien(parcours_id, etape_id):
            return
        # Quitter le catalogue AVANT : la liste des étapes se construit selon la
        # fiche ouverte. Refusé (une commande tourne) : on y reste.
        fiche, ouverte = self._cat.fiche, self._cat.ouverte
        self._cat.quitter()
        if not self._choisir_parcours(parcours_id):
            self._cat.fiche, self._cat.ouverte = fiche, ouverte
            return
        parcours = self._catalogue[parcours_id]
        if etape_id and any(e.etape_id == etape_id for e in parcours.etapes):
            self._etape_courante = etape_id
        self._cliquer_derouler()
        if etape_id:
            self._selectionner(etape_id)
        self._memoriser_reprise()
        self._proposer_second_serveur()

    def _choisir_parcours(self, parcours_id: str) -> bool:
        """Rend `parcours_id` courant (l'ancien changement de sélecteur).
        Faux si l'id est inconnu ou si une commande tourne encore."""
        if parcours_id not in self._catalogue:
            return False
        if parcours_id == self._parcours_id_courant:
            return True
        # Une commande d'installation déjà lancée continue côté serveur. Ne
        # permettons pas de remplacer son moteur et de mélanger ses signaux avec
        # un autre parcours tant qu'elle n'a pas atteint un état terminal.
        if self._operation_en_cours():
            show_error(
                self,
                "Opération en cours",
                "Attendez la fin de la commande en cours avant de changer de parcours.",
            )
            return False
        self._parcours_id_courant = parcours_id
        parcours = self._catalogue[parcours_id]
        self._etape_courante = None
        self._masquer_info()
        self._verification_globale = None
        self._maj_champs_optionnels(parcours)
        self._voie_detectee = ""
        self._maj_carte_voie(parcours)
        self._maj_visibilite_second()

        # Changer de parcours réinitialise le moteur
        self._engine = None
        self._console.clear()
        if self.is_connected():
            if self._fake:
                # Chaque parcours factice porte ses propres marqueurs/fixtures.
                # Une connexion créée pour le parcours précédent ne doit pas
                # être réutilisée après un changement de parcours.
                if self._ssh_second is not None:
                    self._ssh_second.disconnect()
                    self._ssh_second = None
                self._se_connecter()
            else:
                self._construire_moteur()
        else:
            self._afficher_etapes_vierges(parcours)
        self._maj_disponibilite()
        return True

    # ======================================================================
    #                               CONNEXION
    # ======================================================================
    def is_connected(self) -> bool:
        """Le socle « connecté » = **primaire connecté**, et rien de plus.

        Un parcours multi-cible (réplica, second serveur de sauvegarde…) ne
        réclame PLUS les deux connexions d'emblée : on peut installer et piloter
        le primaire avec une seule connexion. La seconde n'est exigée qu'au
        moment d'exécuter une étape dont `cible` n'est pas `"primaire"` (garde-fou
        `_verifier_cible_prete`) — sans quoi toute la partie installation
        resterait bloquée faute d'un second serveur.
        """
        ssh = getattr(self, "_ssh", None)
        return ssh is not None and ssh.is_connected()

    def _second_connecte(self) -> bool:
        ssh_second = getattr(self, "_ssh_second", None)
        return ssh_second is not None and ssh_second.is_connected()

    def _verifier_cible_prete(self, etape) -> bool:
        """Vrai si la cible de l'étape est connectée ; sinon prévient et renvoie False.

        Seules les étapes dont `cible` n'est pas `"primaire"` peuvent manquer de
        connexion (le primaire est le socle de `is_connected`). On invite alors
        à connecter le second serveur dans l'onglet dédié, plutôt que d'échouer
        sans explication.
        """
        if getattr(etape, "cible", "primaire") != "primaire" and not self._second_connecte():
            self._ouvrir_dialogue_connexion("second", (
                "Cette étape s'exécute sur le second serveur : renseignez-le puis "
                "connectez-vous, avant de relancer l'étape."
            ))
            return False
        return True

    # ------------------------------------------------------------------
    #   Pré-remplissage de la connexion depuis le serveur de l'application
    # ------------------------------------------------------------------
    def _champs_connexion(self) -> dict:
        return {
            "host": self._in_host.text().strip(),
            "port": self._in_port.text().strip(),
            "user": self._in_user.text().strip(),
            "key": self._in_key.text().strip(),
        }

    def _appliquer_preremplissage(self) -> None:
        """Propose le serveur des Réglages tant que rien n'est enregistré ici.

        Ne touche aux champs que s'ils sont encore vides ou encore égaux à la
        proposition précédente : dès que l'utilisateur a saisi autre chose, on
        n'y touche plus. Ne se connecte jamais, ne recopie aucun mot de passe.
        """
        valeurs = connexion_preremplie(self._config.get)
        actuels = self._champs_connexion()
        vierges = not actuels["host"] and not actuels["user"] and not actuels["key"]
        if valeurs is None or not (vierges or actuels == self._prerempli):
            self._maj_mention_prerempli()
            return
        self._prerempli = valeurs
        self._in_host.setText(valeurs["host"])
        self._in_port.setText(valeurs["port"])
        self._in_user.setText(valeurs["user"])
        self._in_key.setText(valeurs["key"])
        self._maj_mention_prerempli()

    def _maj_mention_prerempli(self, *_args) -> None:
        lbl = getattr(self, "_lbl_prerempli", None)
        if lbl is None:
            return
        repris = (
            self._prerempli is not None
            and not (self._config.get("install_host") or "").strip()
            and self._champs_connexion() == self._prerempli
        )
        if repris:
            v = self._prerempli
            compte = f"{v['user']}@" if v["user"] else ""
            nom = getattr(self._config, "nom_profil_actif", lambda: "")() or ""
            serveur = f"« {nom} » " if nom else ""
            lbl.setText(
                f"Repris du serveur de l'application {serveur}"
                f"({compte}{v['host']}:{v['port']}). Modifiez ces champs pour viser "
                "un autre serveur. Rien n'est lancé tant que vous n'avez pas cliqué "
                "sur « Se connecter »."
            )
        lbl.setVisible(repris)

    def showEvent(self, event):  # noqa: N802 — nom imposé par Qt
        super().showEvent(event)
        # Les Réglages ont pu changer depuis : la proposition suit, tant que
        # l'utilisateur ne l'a pas modifiée.
        if hasattr(self, "_in_host"):
            self._appliquer_preremplissage()
        self._rafraichir_bibliotheque()

    def _choisir_cle(self):
        chemin, _ = QFileDialog.getOpenFileName(self, "Choisir une clé privée SSH (serveur principal)")
        if chemin:
            self._in_key.setText(chemin)

    def _choisir_cle_second(self):
        chemin, _ = QFileDialog.getOpenFileName(self, "Choisir une clé privée SSH (second serveur)")
        if chemin:
            self._in_second_key.setText(chemin)

    def _service_pour_parcours(self):
        """Service SSH dédié pour le serveur Primaire (fake à état en simulation)."""
        courant = self._parcours_courant()
        if self._fake:
            # Simulation : TOUJOURS le faux à état, même avant d'avoir ouvert un
            # parcours (bandeau de la bibliothèque, 24/12/2026) — jamais une
            # vraie connexion SSH en --fake. Sans parcours, aucun marqueur.
            fake_etat, fake_checks = (courant[1], courant[2]) if courant is not None else ([], [])
            service = FakeParcoursSsh(fake_etat, fake_checks, self._config)
            self._brancher_service_primaire(service)
            return service
        if self._ssh_reel is None:
            # Connexion strictement dédiée : ne jamais lui transmettre la config
            # du profil principal, dont `alt_host` pourrait rediriger une
            # installation vers un autre serveur.
            self._ssh_reel = make_ssh_service(False, None)
            self._brancher_service_primaire(self._ssh_reel)
        return self._ssh_reel

    def _service_pour_parcours_second(self):
        """Service SSH dédié pour le second serveur (fake à état en simulation)."""
        courant = self._parcours_courant()
        if self._fake:
            # Simulation : TOUJOURS le faux à état, même avant d'avoir ouvert un
            # parcours (bandeau de la bibliothèque, 24/12/2026) — jamais une
            # vraie connexion SSH en --fake. Sans parcours, aucun marqueur.
            fake_etat, fake_checks = (courant[1], courant[2]) if courant is not None else ([], [])
            service = FakeParcoursSsh(fake_etat, fake_checks, self._config)
            self._brancher_service_secondaire(service)
            return service
        if self._ssh_second_reel is None:
            self._ssh_second_reel = make_ssh_service(False, None)
            self._brancher_service_secondaire(self._ssh_second_reel)
        return self._ssh_second_reel
    def _brancher_service_primaire(self, service) -> None:
        """Branche une seule fois les signaux d'une connexion dédiée."""
        service.state_changed.connect(self._on_etat_connexion)
        sudo_refuse = getattr(service, "sudo_refuse", None)
        if sudo_refuse is not None:
            sudo_refuse.connect(lambda: self._sur_refus_sudo("primaire"))
        auth_refusee = getattr(service, "auth_refusee", None)
        if auth_refusee is not None:
            auth_refusee.connect(lambda: self._sur_refus_auth("primaire"))
        cle_changee = getattr(service, "cle_hote_changee", None)
        if cle_changee is not None:
            cle_changee.connect(
                lambda hostname, message, s=service:
                self._sur_cle_hote_changee("primaire", s, hostname, message)
            )
        cle_inconnue = getattr(service, "cle_hote_inconnue", None)
        if cle_inconnue is not None:
            # Première connexion : empreinte montrée, accord demandé (21/12/2026).
            service.demander_nouvelles_cles = True
            cle_inconnue.connect(
                lambda hostname, empreinte, perdu, s=service:
                self._sur_cle_hote_inconnue("primaire", s, hostname, empreinte, perdu)
            )

    def _brancher_service_secondaire(self, service) -> None:
        service.state_changed.connect(self._on_etat_connexion_second)
        sudo_refuse = getattr(service, "sudo_refuse", None)
        if sudo_refuse is not None:
            sudo_refuse.connect(
                lambda: self._sur_refus_sudo(self._cible_secondaire() or "second")
            )
        auth_refusee = getattr(service, "auth_refusee", None)
        if auth_refusee is not None:
            auth_refusee.connect(lambda: self._sur_refus_auth("second"))
        cle_changee = getattr(service, "cle_hote_changee", None)
        if cle_changee is not None:
            cle_changee.connect(
                lambda hostname, message, s=service:
                self._sur_cle_hote_changee("second", s, hostname, message)
            )
        cle_inconnue = getattr(service, "cle_hote_inconnue", None)
        if cle_inconnue is not None:
            # Première connexion : empreinte montrée, accord demandé (21/12/2026).
            service.demander_nouvelles_cles = True
            cle_inconnue.connect(
                lambda hostname, empreinte, perdu, s=service:
                self._sur_cle_hote_inconnue("second", s, hostname, empreinte, perdu)
            )

    def geste_en_cours(self) -> str:
        """Libellé du geste qu'une fermeture couperait, "" s'il n'y en a pas.

        Lu par la fenêtre principale avant de fermer ou de changer de serveur
        (relecture bêta lot 4, M1)."""
        return "une étape d'installation" if self._operation_en_cours() else ""

    def _operation_en_cours(self) -> bool:
        return bool(
            self._engine is not None
            and any(
                self._engine.etat(e.etape_id) == Etat.EN_COURS
                for e in self._engine.parcours.etapes
            )
        )

    def _refuser_reconnexion_pendant_operation(self) -> bool:
        if not self._operation_en_cours():
            return False
        show_error(
            self,
            "Opération en cours",
            "Attendez la fin de la commande en cours avant de changer de connexion.",
        )
        return True
    def _se_connecter(self):
        if self._refuser_reconnexion_pendant_operation():
            return
        host = self._in_host.text().strip()
        if not host:
            show_error(self, "Hôte manquant", "Renseignez l'hôte ou l'IP du serveur principal.")
            return
        try:
            port = int(self._in_port.text().strip() or "22")
        except ValueError:
            show_error(self, "Port invalide", "Le port doit être un nombre.")
            return
        if not 1 <= port <= 65535:
            show_error(self, "Port invalide", "Le port doit être compris entre 1 et 65535.")
            return
        user = self._in_user.text().strip() or "root"
        key_path = self._in_key.text().strip()
        password = self._in_pass.text() or None

        data_externe = self._data_externe.isChecked()
        data_racine = self._in_apps_data_root.text().strip()
        try:
            # Une seule validation suffit : toutes les recettes ajoutent ensuite
            # un identifiant de stack constant et sûr à cette même racine.
            chemin_donnees_application(
                data_externe, data_racine, "opencloud", "/opt/stacks/opencloud/data"
            )
        except ValueError as exc:
            show_error(self, "Racine des données invalide", str(exc))
            return

        self._config.set("install_host", host)
        self._config.set("install_port", port)
        self._config.set("install_user", self._in_user.text().strip())
        self._config.set("install_key_path", key_path)
        self._config.set("install_domaine", self._in_domaine.text().strip().lower().rstrip("."))
        self._config.set(
            "install_apps_data_external", bool(data_externe and data_racine)
        )
        self._config.set("install_apps_data_root", data_racine)
        # La connexion est désormais enregistrée : plus une simple proposition.
        self._maj_mention_prerempli()

        nouveau_service = self._service_pour_parcours()
        ancien_service = self._ssh
        if ancien_service is not None and ancien_service is not nouveau_service:
            ancien_service.disconnect()
        self._ssh = nouveau_service
        if self._ssh.is_connected():
            self._ssh.disconnect()
        self._lbl_conn.setText("Connexion…")
        self._lbl_conn.setStyleSheet(f"color:{COLORS['warning']};")
        self._ssh.connect_to(host, port, user, key_path, password)

    def _se_connecter_second(self):
        if self._refuser_reconnexion_pendant_operation():
            return
        host = self._in_second_host.text().strip()
        if not host:
            show_error(self, "Hôte manquant", "Renseignez l'hôte ou l'IP du second serveur.")
            return
        try:
            port = int(self._in_second_port.text().strip() or "22")
        except ValueError:
            show_error(self, "Port invalide", "Le port doit être un nombre.")
            return
        if not 1 <= port <= 65535:
            show_error(self, "Port invalide", "Le port doit être compris entre 1 et 65535.")
            return
        user = self._in_second_user.text().strip() or "root"
        key_path = self._in_second_key.text().strip()
        password = self._in_second_pass.text() or None

        self._config.set("install_second_host", host)
        self._config.set("install_second_port", port)
        self._config.set("install_second_user", user)
        self._config.set("install_second_key_path", key_path)

        nouveau_service = self._service_pour_parcours_second()
        ancien_service = self._ssh_second
        if ancien_service is not None and ancien_service is not nouveau_service:
            ancien_service.disconnect()
        self._ssh_second = nouveau_service
        if self._ssh_second.is_connected():
            self._ssh_second.disconnect()
        self._lbl_second_conn.setText("Connexion…")
        self._lbl_second_conn.setStyleSheet(f"color:{COLORS['warning']};")
        self._ssh_second.connect_to(host, port, user, key_path, password)

    def _on_etat_connexion(self, etat: str):
        self._btn_connecter.setEnabled(etat != "connexion")
        self._viser_magasin()
        # « Parcourir le serveur… » de la racine des données suit la connexion.
        self._in_apps_data_root.actualiser_etat()
        self._etat_primaire = _etat_bandeau(etat)
        if etat == "connecté":
            self._lbl_conn.setText("Connecté")
            self._lbl_conn.setStyleSheet(f"color:{COLORS['success']};")
            if self.is_connected():
                self._construire_moteur()
        elif etat.startswith("erreur"):
            self._lbl_conn.setText(etat)
            self._lbl_conn.setStyleSheet(f"color:{COLORS['danger']};")
            self._sudo_pw_par_cible.pop("primaire", None)
            self._cat.verification_finie(self._parcours_id_courant, "connexion au serveur perdue")
        elif etat == "déconnecté":
            self._lbl_conn.setText("Déconnecté")
            self._lbl_conn.setStyleSheet(f"color:{COLORS['text_secondary']};")
            self._sudo_pw_par_cible.pop("primaire", None)
        else:
            self._lbl_conn.setText(etat.capitalize())
        self._maj_disponibilite()
        if etat == "connecté":
            self._fermer_dialogue_apres_connexion()
            self._memoriser_reprise()
            self._rafraichir_bibliotheque()
            self._proposer_second_serveur()

    def _on_etat_connexion_second(self, etat: str):
        self._etat_second = _etat_bandeau(etat)
        self._btn_second_connecter.setEnabled(etat != "connexion")
        if etat == "connecté":
            self._lbl_second_conn.setText("Connecté")
            self._lbl_second_conn.setStyleSheet(f"color:{COLORS['success']};")
            # Le primaire est le socle du moteur : si celui-ci existe déjà, on se
            # contente de brancher le SSH du second serveur (progression préservée) ;
            # sinon (second serveur connecté en premier) on le construira à la
            # connexion primaire.
            if self._engine is not None:
                self._engine.definir_ssh(
                    self._cible_secondaire() or "second",
                    self._ssh_second,
                    user=self._in_second_user.text().strip() or "root",
                    host=self._in_second_host.text().strip(),
                )
            elif self.is_connected():
                self._construire_moteur()
        elif etat.startswith("erreur"):
            self._lbl_second_conn.setText(etat)
            self._lbl_second_conn.setStyleSheet(f"color:{COLORS['danger']};")
            self._sudo_pw_par_cible.pop(self._cible_secondaire() or "second", None)
            if self._engine is not None:
                self._engine.retirer_ssh(self._cible_secondaire() or "second")
        elif etat == "déconnecté":
            self._lbl_second_conn.setText("Déconnecté")
            self._lbl_second_conn.setStyleSheet(f"color:{COLORS['text_secondary']};")
            self._sudo_pw_par_cible.pop(self._cible_secondaire() or "second", None)
            if self._engine is not None:
                self._engine.retirer_ssh(self._cible_secondaire() or "second")
        else:
            self._lbl_second_conn.setText(etat.capitalize())
        self._maj_disponibilite()
        if etat == "connecté":
            self._fermer_dialogue_apres_connexion()

    def _sur_refus_auth(self, cible: str) -> None:
        """Ne ressert pas automatiquement un secret SSH que le serveur a refusé."""
        champ = self._in_pass if cible == "primaire" else self._in_second_pass
        champ.clear()

    def _sur_refus_sudo(self, cible: str) -> None:
        """Oublie immédiatement un mot de passe sudo refusé par une cible."""
        refuse = self._sudo_pw_par_cible.pop(cible, "")
        self._sudo_refuse_par_cible[cible] = refuse
        if self._engine is not None:
            self._engine.oublier_sudo(cible)
        show_error(
            self,
            "Mot de passe sudo refusé",
            "Le serveur a refusé le mot de passe sudo. Il a été oublié ; "
            "la prochaine action protégée le redemandera.",
        )

    def _sur_cle_hote_inconnue(self, cible: str, service, hostname: str,
                               empreinte: str, perdu: bool) -> None:
        """Première connexion à ce serveur : empreinte montrée, clé retenue
        seulement après un « oui » (relecture sécurité du 21/12/2026)."""
        if not demander_confiance_cle_hote(self, hostname, empreinte, perdu):
            return
        service.approuver_cle_hote(hostname)
        reconnexion = self._se_connecter if cible == "primaire" else self._se_connecter_second
        QTimer.singleShot(0, reconnexion)

    def _sur_cle_hote_changee(self, cible: str, service, hostname: str, _message: str) -> None:
        """Demande explicitement l'autorisation de remplacer une clé TOFU."""
        boite = QMessageBox(self)
        boite.setWindowTitle("Clé d'hôte modifiée")
        boite.setIcon(QMessageBox.Warning)
        boite.setText(f"La clé d'hôte de « {hostname} » a changé.")
        boite.setInformativeText(
            "C'est attendu après une réinstallation, mais peut aussi signaler "
            "une usurpation. N'acceptez que si vous connaissez la raison.\n\n"
            "Accepter la nouvelle clé et se reconnecter ?"
        )
        oui = boite.addButton("Accepter et se reconnecter", QMessageBox.YesRole)
        non = boite.addButton("Annuler", QMessageBox.NoRole)
        apply_button_style_to_widget(oui, "danger")
        apply_button_style_to_widget(non, "secondary")
        boite.setDefaultButton(non)
        boite.exec()
        if boite.clickedButton() is not oui:
            return
        service.oublier_cle_hote(hostname)
        reconnexion = self._se_connecter if cible == "primaire" else self._se_connecter_second
        # L'état d'erreur de la première tentative est déjà en file Qt ; la
        # reconnexion part au tour de boucle suivant pour que son état gagne.
        QTimer.singleShot(0, reconnexion)

    def _tester(self):
        if self._ssh is None or not self._ssh.is_connected():
            show_error(self, "Non connecté", "Connectez-vous d'abord au serveur principal.")
            return

        def apres(res):
            qui = (res.stdout or res.stderr or "").strip() or "(réponse vide)"
            self._console.append_line(f"Test de connexion (serveur principal) — whoami : {qui}")

        self._ssh.run_async("whoami", apres)

    def _tester_second(self):
        if self._ssh_second is None or not self._ssh_second.is_connected():
            show_error(self, "Non connecté", "Connectez-vous d'abord au second serveur.")
            return

        def apres(res):
            qui = (res.stdout or res.stderr or "").strip() or "(réponse vide)"
            self._console.append_line(f"Test de connexion (second serveur) — whoami : {qui}")

        self._ssh_second.run_async("whoami", apres)

    # ======================================================================
    #                          MOTEUR & RENDU DES ÉTAPES
    # ======================================================================
    def _cible_secondaire(self) -> str:
        """Nom de la cible non-primaire du parcours actif (`"replica"`, `"distant"`…).

        Un parcours multi-cible n'en utilise jamais qu'UNE (jamais deux cibles
        non-primaires différentes en même temps) : c'est elle qui reçoit la
        seconde connexion de l'onglet « Second serveur ». Chaîne vide si le
        parcours actif n'est pas multi-cible.
        """
        courant = self._parcours_courant()
        if courant is None:
            return ""
        for e in courant[0].etapes:
            cible = getattr(e, "cible", "primaire")
            if cible != "primaire":
                return cible
        return ""

    def _maj_champs_optionnels(self, parcours) -> None:
        """Montre le domaine et la racine des données seulement si le parcours
        choisi s'en sert (06/12/2026).

        Sur Base saine, avant même d'avoir installé Ubuntu, « Nom de domaine »
        et « Racine des données » ne voulaient rien dire pour un débutant. Les
        valeurs déjà saisies sont gardées, simplement masquées.
        """
        besoins = besoins_champs_optionnels(parcours)
        for widget in (self._lbl_domaine, self._in_domaine):
            widget.setVisible("domaine" in besoins)
        for widget in (self._data_externe, self._lbl_apps_data_root,
                       self._in_apps_data_root):
            widget.setVisible("donnees" in besoins)

    def _est_multicible(self) -> bool:
        return bool(self._cible_secondaire())

    def _construire_moteur(self):
        courant = self._parcours_courant()
        if courant is None or self._ssh is None:
            return
        parcours, _etat, _checks = courant
        cible2 = self._cible_secondaire() or "second"

        user_dict = {
            "primaire": self._in_user.text().strip() or "root",
            cible2: getattr(self, "_in_second_user", self._in_user).text().strip() or "root",
        }
        host_dict = {
            "primaire": self._in_host.text().strip(),
            cible2: getattr(self, "_in_second_host", self._in_host).text().strip(),
        }
        ssh_dict = {
            "primaire": self._ssh,
        }
        if self._second_connecte():
            ssh_dict[cible2] = self._ssh_second

        self._engine = DeroulementParcours(
            parcours,
            ssh_dict,
            self._config,
            user=user_dict,
            host=host_dict,
            actions={
                "demo_locale": self._action_demo_locale,
                "installer_cle_ssh": self._action_installer_cle_ssh,
                "installer_cle_tunnel": self._action_installer_cle_tunnel,
                # Clé du RÉPLICA (lue sur le second serveur), distincte de la clé
                # d'un poste client ci-dessus — les confondre a coûté un accès SSH.
                "autoriser_cle_replica": self._action_autoriser_cle_replica,
                "poser_cle_dropbear": self._action_poser_cle_dropbear,
                # Déclarer une sauvegarde (brique 47) : une méthode partagée,
                # une spec par appli — voir `_action_declarer_backup`.
                "declarer_backup_dockge": lambda e, t: self._action_declarer_backup(
                    e, t, SPEC_BACKUP_DOCKGE),
                "declarer_backup_uptime_kuma": lambda e, t: self._action_declarer_backup(
                    e, t, SPEC_BACKUP_UPTIME_KUMA),
                "declarer_backup_sftpgo": lambda e, t: self._action_declarer_backup(
                    e, t, SPEC_BACKUP_SFTPGO),
                "declarer_backup_sftp": lambda e, t: self._action_declarer_backup(
                    e, t, SPEC_BACKUP_SFTP),
                "declarer_backup_npm": lambda e, t: self._action_declarer_backup(
                    e, t, SPEC_BACKUP_NPM),
                "declarer_backup_postgres_metier": lambda e, t: self._action_declarer_backup(
                    e, t, SPEC_BACKUP_POSTGRES_METIER),
                "declarer_backup_nextcloud": lambda e, t: self._action_declarer_backup(
                    e, t, SPEC_BACKUP_NEXTCLOUD),
                "declarer_backup_opencloud": lambda e, t: self._action_declarer_backup(
                    e, t, SPEC_BACKUP_OPENCLOUD),
                # Réplication vers un second serveur (brique 59).
                "choisir_dossier_backup_distant": self._action_choisir_dossier_backup_distant,
                "choisir_retention_backup_distant": self._action_choisir_retention_backup_distant,
                "choisir_adresse_backup_distant": self._action_choisir_adresse_backup_distant,
                "installer_compte_backup_distant": self._action_installer_compte_backup_distant,
                "verifier_liaison_backup_distant": self._action_verifier_liaison_backup_distant,
                "activer_backup_distant": self._action_activer_backup_distant,
                # Supervision AutoKuma → Uptime Kuma (brique 65).
                "generer_moniteurs_kuma": self._action_generer_moniteurs_kuma,
                "brancher_appli": self._action_brancher_appli,
                "reconnecter_appli": self._action_reconnecter_appli,
                # SSO Authelia : formulaire, staging, validation et test fail-closed.
                "installer_authelia": self._action_installer_authelia,
                "verifier_protection_authelia": self._action_verifier_protection_authelia,
                "installer_pangolin": self._action_installer_pangolin,
                # Coffre hors-site (restic) : actions dans leur propre module,
                # système indépendant de la copie rsync ci-dessus.
                **self._actions_coffre.actions(),
            },
            demander_sudo=self._demander_sudo,
            # Voie du serveur VISÉ par les parcours (pas forcément celui de l'appli).
            voie=self._magasin.voie(parcours),
            # Aperçu des commandes des étapes spéciales sensibles, montré par
            # la fenêtre de confirmation (`core/apercu_speciales.py`).
            # Table des méthodes : `ap.APERCUS_PAGE` (le test vérifie qu'elles existent).
            apercus={
                **{action_id: getattr(self, methode)
                   for action_id, methode in ap.APERCUS_PAGE.items()},
                **self._actions_coffre.apercus(),
            },
        )
        # Clé publique de CE PC, cherchée par le check « clé SSH » de Base saine
        # (jeton `__CLE_PC__`). Sans clé sur ce PC, le défaut du moteur ne
        # correspond à aucune ligne : l'étape reste à faire.
        self._engine.definir_jeton("__CLE_PC__", self._motif_cle_du_pc())
        self._engine.etat_change.connect(self._on_etat_change)
        self._engine.etat_change.connect(
            lambda eid, etat, pid=parcours.parcours_id: self._memoriser_etat(pid, eid, etat)
        )
        # État rangé sur le serveur : les constats y partent ; les déclarations
        # d'une session précédente (« C'est fait » sans check, « Ignorer ») sont
        # reprises par le moteur. Le reste n'est qu'affiché : il se revérifie.
        self._engine.etat_constate.connect(
            lambda eid, etat, pid=parcours.parcours_id: self._noter_constat(pid, eid, etat)
        )
        self._engine.verification_terminee.connect(
            lambda m=self._engine: self._sur_verification_terminee(m)
        )
        self._engine.commande_progression.connect(self._sur_commande_progression)
        self._engine.phase_change.connect(
            lambda *_a, m=self._engine: m is self._engine and self._maj_detail_boutons()
        )
        self._engine.verification_interrompue.connect(
            lambda motif, m=self._engine: self._sur_verification_interrompue(m, motif)
        )
        valeurs = ep.valeurs_rangees(self._magasin.etat(), parcours.parcours_id)
        self._engine.amorcer({
            eid: ep.etat_depuis_valeur(v) for eid, v in valeurs.items()
            if v in ep.VALEURS_A_AMORCER
        })
        self._engine.sortie.connect(self._on_sortie)
        self._engine.progression.connect(self._on_progression)
        self._rendre_etapes(parcours)
        if self._verifier_apres_moteur == parcours.parcours_id:
            # « Vérifier » demandé depuis une carte avant que le moteur existe.
            self._verifier_apres_moteur = ""
            # Le catalogue enchaîne les siens sans rien demander entre deux.
            QTimer.singleShot(0, self._cat.relancer_verification if self._cat.en_verification
                              else self._tout_verifier)
        # Regarder (sans sudo, lecture seule) si une voie est déjà installée sur
        # ce serveur : mise en avant dans le carrefour, ou alerte si ce n'est pas
        # la voie retenue (choix d'un essai précédent, par exemple).
        self._voie_detectee = ""
        if parcours.embranchement is not None:
            moteur = self._engine
            self._engine.detecter_voie(
                lambda v, m=moteur: self._sur_voie_detectee(m, v)
            )

    # ------------------------------------------------------------ voies
    def _voie_affichee(self, parcours) -> str:
        """Voie du parcours affiché : celle du moteur s'il existe, sinon celle
        retenue sur le serveur visé (liste montrée avant connexion)."""
        if self._engine is not None and self._engine.parcours is parcours:
            return self._engine.voie
        return self._magasin.voie(parcours)

    def _etapes_affichees(self, parcours) -> list:
        """Tronc commun + étapes de la voie choisie (toutes, sans embranchement).
        Même règle que le moteur (`core.parcours.etapes_de_la_voie`), utilisable
        avant la connexion, quand le moteur n'existe pas encore."""
        fiche = self._cat.etapes(parcours)
        if fiche is not None:
            return fiche
        return etapes_de_la_voie(parcours, self._voie_affichee(parcours))

    def _maj_carte_voie(self, parcours) -> None:
        """Carrefour tant qu'aucune voie n'est choisie ; ensuite le rappel
        « Voie : X · Changer de voie » et, si le serveur montre une autre voie
        que celle retenue, l'alerte qui le dit (voir core/choix_voie.py)."""
        emb = parcours.embranchement
        voie = self._voie_affichee(parcours)
        choisie = emb.voie(voie) if emb is not None else None
        self._carte_voie.setVisible(emb is not None and choisie is None)
        self._rangee_voie.setVisible(choisie is not None)
        alerte = cv.alerte_autre_voie(parcours, voie, self._voie_detectee)
        self._lbl_alerte_voie.setText(alerte)
        self._alerte_voie.setVisible(bool(alerte))
        if emb is None:
            return
        while self._voie_boutons.count():
            item = self._voie_boutons.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        if choisie is not None:
            titre = html.escape(choisie.titre)
            self._lbl_voie_retenue.setText(f"Voie : <b>{titre}</b>")
            return
        self._voie_question.setHtml(render_markdown(emb.question))
        for carte in cv.cartes_carrefour(parcours, self._voie_detectee):
            self._voie_boutons.addWidget(self._carte_voie_widget(carte))

    def _carte_voie_widget(self, carte) -> QWidget:
        """Une carte du carrefour : badge, titre, résumé, nombre d'étapes, bouton."""
        cadre = QFrame(self._conteneur_voies)
        cadre.setObjectName("carteVoie")
        bord = COLORS["primary"] if carte.en_avant else COLORS["border"]
        # Bordure doublée pour la carte mise en avant (moitié du liseré d'accent).
        epaisseur = BORDURE_ACCENT // 2 if carte.en_avant else 1
        cadre.setStyleSheet(
            f"#carteVoie {{ background:{COLORS['card_bg']}; border:{epaisseur}px solid "
            f"{bord}; border-radius:{RADIUS}px; }}"
            "#carteVoie QLabel { background:transparent; border:none; }"
        )
        cadre.setMinimumWidth(220)
        cadre.setMaximumWidth(320)
        cadre.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        v = QVBoxLayout(cadre)
        v.setContentsMargins(PAD_H, PAD_H, PAD_H, PAD_H)
        v.setSpacing(GAP_SM)
        if carte.badge:
            badge = QLabel(carte.badge)
            fond = COLORS["success_soft"] if carte.badge.startswith("Déjà") else COLORS["primary_soft"]
            texte = COLORS["success"] if carte.badge.startswith("Déjà") else COLORS["primary"]
            badge.setStyleSheet(
                f"QLabel {{ background:{fond}; color:{texte}; border-radius:{RADIUS_SM}px; "
                f"padding:{PAD_XS // 2}px {PAD_V}px; font-size:{FONT_PT_XS}px; font-weight:700; }}"
            )
            v.addWidget(badge, 0, Qt.AlignLeft)
        titre = QLabel(carte.titre)
        titre.setWordWrap(True)
        titre.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-size:{FONT_PT_CARTE}px; font-weight:700;"
        )
        v.addWidget(titre)
        if carte.resume:
            resume = QLabel(render_markdown(carte.resume))
            resume.setTextFormat(Qt.RichText)
            resume.setWordWrap(True)
            resume.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_SM}px;")
            v.addWidget(resume)
        v.addStretch(1)
        nombre = QLabel(f"{carte.nb_etapes} étapes")
        nombre.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_XS}px;")
        v.addWidget(nombre)
        bouton = QPushButton(carte.libelle_bouton)
        apply_button_style_to_widget(bouton, "primary" if carte.en_avant else "secondary")
        bouton.clicked.connect(lambda _=False, vid=carte.voie_id: self._choisir_voie(vid))
        v.addWidget(bouton)
        return cadre

    def _sur_voie_detectee(self, moteur, voie_id: str) -> None:
        # Réponse d'un moteur remplacé entre-temps (changement de parcours) : ignorée.
        if moteur is not self._engine:
            return
        self._voie_detectee = voie_id
        self._maj_carte_voie(moteur.parcours)

    def _choisir_voie(self, voie_id: str) -> None:
        """Choisit (ou, avec "", rouvre le choix de) la voie du parcours affiché."""
        courant = self._parcours_courant()
        if courant is None:
            return
        parcours = courant[0]
        if parcours.embranchement is None:
            return
        if self._operation_en_cours():
            show_error(
                self,
                "Opération en cours",
                "Attendez la fin de la commande en cours avant de changer de voie.",
            )
            return
        # Entre deux étapes d'un « Tout installer », aucune n'est EN_COURS : sans
        # cet arrêt, l'enchaînement continuerait sur la NOUVELLE voie.
        if self._enchainer_actif:
            self._stop_enchainement("Enchaînement arrêté : la voie a changé.")
        # Rangée pour le serveur VISÉ par les parcours (`MagasinEtatParcours`).
        self._magasin.choisir_voie(parcours, voie_id)
        if self._engine is not None and self._engine.parcours is parcours:
            self._engine.choisir_voie(voie_id)
        self._maj_carte_voie(parcours)
        self._rendre_etapes(parcours)

    def _afficher_etapes_vierges(self, parcours):
        """Affiche la liste des étapes avant connexion (toutes « non vérifiées »)."""
        self._rendre_etapes(parcours)

    def _rendre_etapes(self, parcours):
        self._liste.blockSignals(True)
        self._liste.clear()
        self._pastilles.clear()
        self._items.clear()
        self._row_to_etape = {}
        self._lbl_titre_parcours.setText(titre_sans_numero(parcours.titre))

        row_idx = 0
        derniere_section = None

        visibles = self._etapes_affichees(parcours)
        chaps = chapitres(visibles)
        chapitre_de = {eid: i for i, c in enumerate(chaps) for eid in c.etape_ids}
        self._chapitres_liste = [[c, None] for c in chaps]

        for numero, etape in enumerate(visibles, start=1):

            # En-tête de chapitre (seulement quand il change) : cliquable, il
            # mène à la première étape non faite du chapitre (`_sur_clic_rail`).
            if etape.section and etape.section != derniere_section:
                derniere_section = etape.section

                item_sec = QListWidgetItem(etape.section)
                item_sec.setFlags(Qt.ItemIsEnabled)
                item_sec.setData(Qt.UserRole, chapitre_de[etape.etape_id])
                item_sec.setToolTip("Aller à ce chapitre")
                self._liste.addItem(item_sec)
                self._chapitres_liste[chapitre_de[etape.etape_id]][1] = item_sec
                row_idx += 1

            item = QListWidgetItem()

            widget = self._ligne_etape(etape, numero)

            taille = widget.sizeHint()
            taille.setHeight(max(taille.height(), 40))
            item.setSizeHint(taille)

            self._liste.addItem(item)
            self._liste.setItemWidget(item, widget)

            self._items[etape.etape_id] = item
            self._row_to_etape[row_idx] = etape
            row_idx += 1

        # Restaurer la sélection précédente
        item_cible = self._items.get(self._etape_courante)

        if item_cible is None:
            for i in range(self._liste.count()):
                item = self._liste.item(i)
                if item.flags() & Qt.ItemIsSelectable:
                    item_cible = item
                    break

        if item_cible is not None:
            self._liste.setCurrentItem(item_cible)

        self._liste.blockSignals(False)

        self._selectionner_ligne(self._liste.currentRow())
        self._emettre_progression_initiale(parcours)
        self._maj_chapitres()

    def _ligne_etape(self, etape, numero: int) -> QWidget:
        """Une étape du rail : numéro, icône d'état, titre, puis en petit le
        serveur visé (parcours à deux serveurs) et « à la main » / « facultative »."""
        ligne = QWidget()

        h = QHBoxLayout(ligne)
        h.setContentsMargins(6, 4, 6, 4)
        h.setSpacing(8)

        # Numéro d'étape (position dans le parcours, en-têtes de chapitre exclues).
        # Largeur fixe : les nombres ne font pas bouger la pastille à côté.
        lbl_numero = QLabel(str(numero))
        lbl_numero.setStyleSheet(f"color:{COLORS['text_light']}; font-size:11px;")
        lbl_numero.setFixedWidth(18)
        lbl_numero.setAlignment(Qt.AlignRight | Qt.AlignTop)
        h.addWidget(lbl_numero)

        # Pastille d'état
        pastille = QLabel()
        etat = self._etat_affiche(etape.etape_id)
        pastille.setFixedWidth(16)
        pastille.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        _style_pastille_liste(pastille, etat)
        pastille.setToolTip(_LEGENDE_PASTILLE)
        self._pastilles[etape.etape_id] = pastille
        h.addWidget(pastille)

        bloc = QWidget()
        v = QVBoxLayout(bloc)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(1)

        titre = QLabel(self._cat.presentee(etape).titre)
        titre.setWordWrap(True)
        titre.setStyleSheet(f"color:{COLORS['text_primary']}; font-weight:500;")
        v.addWidget(titre)

        sous_titre = getattr(etape, "sous_titre", None)
        if sous_titre:
            resume = QLabel(sous_titre)
            resume.setWordWrap(True)
            resume.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_XS}px;")
            v.addWidget(resume)

        mentions = []
        if self._est_multicible():
            mentions.append(_LIBELLE_CIBLE.get(getattr(etape, "cible", "primaire"), "Second serveur"))
        if etape.type == "manuelle":
            mentions.append("à la main")
        if etape.optionnelle:
            mentions.append("facultative")
        if mentions:
            lbl = QLabel(" · ".join(mentions))
            lbl.setWordWrap(True)
            lbl.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_XS}px;")
            v.addWidget(lbl)

        h.addWidget(bloc, 1)
        return ligne

    def _etape_par_ligne(self, row: int):
        return self._row_to_etape.get(row)

    def _selectionner_ligne(self, row: int):
        etape = self._etape_par_ligne(row)
        if etape is None:
            return

        self._etape_courante = etape.etape_id
        self._maj_detail(etape)
        # Le rail déplie le chapitre de l'étape lue ; la barre segmentée suit.
        self._maj_chapitres()
        self._fermer_tiroir()
        self._memoriser_reprise()

    def _selectionner(self, etape_id: str):
        item = self._items.get(etape_id)
        if item is not None:
            self._liste.setCurrentItem(item)

    def _sur_clic_rail(self, item) -> None:
        rang = item.data(Qt.UserRole)
        if isinstance(rang, int):
            self._aller_chapitre(rang)

    def _aller_chapitre(self, rang: int) -> None:
        """Chapitre cliqué (rail ou barre segmentée) : sa première étape non faite."""
        if not 0 <= rang < len(self._chapitres_liste):
            return
        chapitre = self._chapitres_liste[rang][0]
        self._selectionner(etape_cible_du_chapitre(chapitre, self._etats_connus()))

    def _etats_connus(self) -> dict:
        """État de chaque étape affichée selon le moteur ({} sans moteur)."""
        if self._engine is None:
            return {}
        return {
            eid: self._engine.etat(eid)
            for chapitre, _entete in self._chapitres_liste
            for eid in chapitre.etape_ids
        }

    # ======================================================================
    #                          LEXIQUE (brique 35)
    # ======================================================================
    def _brancher_lexique(self, zone: QTextBrowser) -> None:
        """Fait passer les liens de la zone par la page.

        `setOpenLinks(False)` coupe TOUTE navigation automatique — sans quoi un
        clic sur `lexique:terme` serait traité comme une navigation interne et
        remplacerait le contenu de la zone par du vide. Les liens web repartent
        vers le navigateur externe, comme avant, via `_on_lien_clique`.
        """
        zone.setOpenLinks(False)
        zone.anchorClicked.connect(self._on_lien_clique)
        # Au survol, la définition s'affiche déjà en infobulle (12/10/2026) :
        # le clic reste pour la garder ouverte dans le panneau Lexique.
        zone.highlighted.connect(lambda url, z=zone: infobulle_lien(url, z))

    def _on_lien_clique(self, url) -> None:
        scheme = url.scheme()
        if scheme == "lexique":
            self._montrer_definition(url.path())
        elif scheme == "fiche":
            self._ouvrir_fiche(url.path())
        elif scheme == "tunnel":
            self._ouvrir_par_tunnel(url.path())
        else:
            QDesktopServices.openUrl(url)

    def _ouvrir_fiche(self, parcours_id: str) -> None:
        """Ouvre une fiche dans la fenêtre compagnon (lien `fiche:<id>`).

        La fenêtre est non-modale et réutilisée : on lit la fiche à côté du
        parcours d'installation, sans en changer. Id inconnu → ignoré proprement
        (le test anti-lien-mort attrape les liens livrés).
        """
        charge = next(
            (c for c in self._parcours_charges if c[0].parcours_id == parcours_id), None
        )
        if charge is None or self._cat.ouvrir_lien(parcours_id):
            return      # lien vers le catalogue : il s'ouvre lui-même
        if self._fenetre_fiche is None:
            self._fenetre_fiche = FenetreFiche(self)
        self._fenetre_fiche.afficher(charge[0], self._jetons_lecture())

    def _ouvrir_par_tunnel(self, chemin: str) -> None:
        """Lien `tunnel:<conteneur>/<port>` : redirection SSH + navigateur (06/09/2026).

        Rend inutile l'aller-retour « je note l'adresse → Tableau de bord → clic
        droit → je reviens » quand on pilote le serveur depuis ailleurs que son
        réseau local : le parcours ouvre lui-même l'interface dont il parle.

        La redirection passe **de préférence par la connexion de l'application**
        (voir `choisir_service_tunnel`) : elle survit à la fermeture du parcours
        et se referme depuis le Tableau de bord. La connexion dédiée du parcours
        prend le relais quand elle vise un autre serveur, ou quand l'appli n'est
        pas connectée.
        """
        cible = analyser_lien_tunnel(chemin)
        if cible is None:
            return  # lien mal formé : ignoré (le test anti-lien-mort les attrape)
        nom, port = cible

        ssh_app = getattr(self._services, "ssh", None)
        ssh_parcours = self._ssh
        choix = choisir_service_tunnel(
            self._peut_tunneler(ssh_app),
            getattr(ssh_app, "ip_lan", "") or "",
            self._peut_tunneler(ssh_parcours),
            getattr(ssh_parcours, "ip_lan", "") or "",
        )
        if choix is None:
            show_error(
                self,
                "Aucune connexion SSH",
                "Pour ouvrir cette interface par une redirection SSH, il faut être "
                "connecté au serveur — soit avec la connexion de l'application "
                "(en haut de la fenêtre), soit avec celle de ce parcours.",
            )
            return
        ssh = ssh_app if choix == "app" else ssh_parcours

        # Déjà ouverte ? On la réutilise plutôt que d'en empiler une seconde.
        port_local = None
        if ssh.is_tunnel_active(nom):
            port_local = ssh.get_active_tunnel_port(nom)
        if port_local is None:
            port_local = ssh.start_tunnel(nom, port)
        if port_local is None:
            show_error(
                self,
                "Échec de la redirection",
                f"Impossible d'ouvrir une redirection vers le port {port} du serveur.",
            )
            return
        webbrowser.open(f"http://localhost:{port_local}")

    @staticmethod
    def _peut_tunneler(ssh) -> bool:
        """Un service connecté ET capable d'ouvrir un tunnel.

        Accès défensif : `FakeParcoursSsh` (mode `--fake`) n'expose pas toute
        l'API d'un service réel — un `getattr` manquant ne doit pas casser un
        clic, seulement écarter ce service du choix.
        """
        if ssh is None or not getattr(ssh, "is_connected", lambda: False)():
            return False
        return all(
            callable(getattr(ssh, nom, None))
            for nom in ("start_tunnel", "is_tunnel_active", "get_active_tunnel_port")
        )

    def _jetons_lecture(self) -> dict[str, str]:
        """Jetons de substitution pour la LECTURE d'une fiche (hors moteur).

        On s'appuie sur le bandeau de connexion et la config pour que la fiche se
        lise naturellement même sans moteur actif. `__ALEA__` n'a pas de sens en
        lecture (aucun secret n'est généré) : un simple repère visuel.
        """
        host = self._in_host.text().strip()
        user = self._in_user.text().strip() or "root"
        domaine = self._in_domaine.text().strip()
        stacks_dir = str(self._config.get("stacks_dir") or "").rstrip("/")
        data_externe = self._data_externe.isChecked()
        data_racine = self._in_apps_data_root.text().strip()

        def donnees(application: str, sous_dossier: str) -> str:
            return chemin_donnees_application(
                data_externe,
                data_racine,
                application,
                f"{stacks_dir}/{application}/{sous_dossier}",
            )
        return {
            "__USER__": user,
            "__HOST__": host or "votre-serveur",
            "__STACKS_DIR__": stacks_dir,
            # Dossier des sauvegardes EFFECTIF (disque externe compris), 12/12/2026.
            "__BACKUP_DIR__": str(destination_sauvegarde(self._config).dir or "").rstrip("/"),
            "__OPENCLOUD_DATA_DIR__": donnees("opencloud", "data"),
            "__NEXTCLOUD_DATA_DIR__": donnees("nextcloud", "data"),
            "__SFTPGO_DATA_DIR__": donnees("sftpgo", "donnees"),
            "__SFTP_DATA_DIR__": donnees("sftp", "data"),
            "__NAVIDROME_MUSIC_DIR__": donnees("navidrome", "music"),
            # Médiathèque du parcours *arr : même règle que dans le moteur.
            # Déplacée depuis la page Stockage (26/11/2026) : son nouveau chemin.
            "__MEDIATHEQUE_DIR__": _mediatheque_deplacee(self._config) or chemin_donnees_application(
                data_externe, data_racine, "mediatheque", f"{stacks_dir}/mediatheque"
            ),
            "__MARIADB_DATA_DIR__": donnees("mariadb", "data"),
            "__REDIS_DATA_DIR__": donnees("redis", "data"),
            "__MONGODB_DATA_DIR__": donnees("mongodb", "data"),
            "__INFLUXDB_DATA_DIR__": donnees("influxdb", "data"),
            "__DOMAINE__": domaine or "exemple.fr",
            # Même lecture que le moteur : le fuseau de ce PC (core/fuseau.py).
            "__FUSEAU__": fuseau_du_pc(),
            "__ALEA__": "…",
            "__ALEA_2__": "…",
            "__POSTGRES_CONTAINER__": nom_conteneur_postgres(self._config),
        }

    def _montrer_definition(self, terme: str) -> None:
        """Affiche la définition d'un terme dans le panneau Lexique.

        Terme inconnu → « définition à écrire », jamais une erreur : un lien
        mort est un appel à contribution (le test anti-lien-mort attrape ceux
        des parcours livrés ; celui-ci couvre le reste, sans casser la lecture).
        """
        defi = definition_lexique(terme)
        if defi is None:
            defi = f"_Définition à écrire : « {terme} »._"
        self._lbl_lexique_titre.setText(f"Lexique — {terme}")
        self._lexique_expl.setHtml(render_markdown(defi))
        self._lexique_ouvert = True
        self._appliquer_agencement()

    # ======================================================================
    #                          DÉTAIL DE L'ÉTAPE
    # ======================================================================
    def _maj_detail_cmds(self, etape) -> int:
        """Reconstruit l'onglet « Ce que l'appli va faire » ; rend le nombre de
        commandes (0 : pas d'onglet).

        Commandes numérotées, leur légende en titre (jamais en monospace : on
        distingue d'un coup d'œil ce qui se lit de ce qui s'exécute), puis le
        code. Le bouton copie la forme « humaine » (`sudo` simple, après
        substitution) : jamais de secret dedans par construction.
        """
        layout = self._cmds_container.layout()
        # Un aperçu d'étape spéciale encore en lecture vise l'ancien contenu.
        self._apercu_onglet = None
        while layout.count():
            child = layout.takeAt(0)
            if child.widget() is not None:
                child.widget().deleteLater()
            elif child.layout() is not None:
                while child.layout().count():
                    sous = child.layout().takeAt(0)
                    if sous.widget() is not None:
                        sous.widget().deleteLater()
                child.layout().deleteLater()

        if etape.type == "speciale":
            # Plus de fenêtre pour ces étapes (02/01/2027) : l'aperçu de leurs
            # commandes se lit ici, avant de cliquer sur « Exécuter ».
            if etape.action_id not in ap.ACTIONS_AVEC_APERCU:
                return 0
            self._ajouter_apercu_speciale(layout, etape)
            return 1
        if etape.type == "manuelle" or not etape.commandes:
            return 0

        if self._engine is not None:
            lignes = self._engine.commandes_affichees(etape)
        else:
            lignes = [c.shell for c in etape.commandes]

        # « Copier » ne prend plus une rangée à lui : il se pose, compact, à droite
        # de la légende de la première commande (voir `_rangee_avec_copier`).
        copier = bouton_copier(lambda l=lignes: "\n".join(l),
                               info_bulle="Copier les commandes, pour les taper soi-même")
        copier.setFixedHeight(28)
        copier.setStyleSheet(
            copier.styleSheet() + "QPushButton { padding:2px 10px; font-size:13px; }"
        )

        numeroter = len(lignes) > 1
        for rang, (cmd_obj, ligne) in enumerate(zip(etape.commandes, lignes)):
            if rang:
                layout.addSpacing(PAD_H)  # chaque commande, avec ses explications, à part
            texte_legende = self._substituer(etape, cmd_obj.legende)
            if numeroter:
                texte_legende = f"**{rang + 1}.** {texte_legende or 'Commande'}"
            legende = self._label_legende(texte_legende) if texte_legende else None
            copier_ici = copier if rang == 0 else None
            if cmd_obj.fichier:
                self._ajouter_fichier_ecrit(layout, etape, cmd_obj, ligne, legende, copier_ici)
            else:
                self._ajouter_commande(layout, cmd_obj, ligne, legende, copier_ici,
                                       etape=etape)
        return len(lignes)

    def _ajouter_apercu_speciale(self, layout, etape) -> None:
        """Onglet « Ce que l'appli va faire » d'une étape spéciale.

        Ses commandes sont fabriquées au moment d'agir, d'après des réglages ou
        une clé lue sur un serveur : l'aperçu (`core/apercu_speciales.py`) fait
        cette LECTURE, sans sudo, seulement quand on le demande. Jusqu'au
        31/12/2026 il n'était visible que dans la fenêtre de confirmation ;
        depuis le 02/01/2027, ces étapes n'ont plus de fenêtre (pas de risque
        d'accès) et l'aperçu se lit ici, avant d'exécuter."""
        intro = self._label_legende(
            "Cette étape fabrique ses commandes au moment d'agir, d'après des "
            "réglages ou une clé lus sur le serveur. L'aperçu les montre dans "
            "l'ordre ; le préparer ne fait qu'une lecture."
        )
        layout.addWidget(intro)
        bouton = QPushButton("Afficher les commandes de cette étape")
        apply_button_style_to_widget(bouton, "secondary")
        layout.addWidget(bouton, 0, Qt.AlignLeft)
        jeton = object()
        self._apercu_onglet = jeton
        etape_id = etape.etape_id

        def montrer(texte):
            # Réponse arrivée après un changement d'étape ou une reconstruction
            # de l'onglet : elle ne concerne plus ce qu'on regarde.
            if self._apercu_onglet is not jeton or self._etape_courante != etape_id:
                return
            if texte is None:
                texte = (
                    "# Les commandes de cette étape sont construites pendant son "
                    "exécution :\n# elles s'afficheront dans la console, et le panneau "
                    "Journal les garde\n# (sans les mots de passe)."
                )
            bouton.setVisible(False)
            layout.addWidget(bloc_lisible(texte))

        def cliquer():
            bouton.setEnabled(False)
            bouton.setText("Lecture sur le serveur…")
            moteur = self._engine
            if moteur is None:
                montrer(None)
                return
            try:
                moteur.preparer_apercu(etape, montrer)
            except Exception:  # noqa: BLE001 — aperçu impossible : on le dit
                montrer(None)

        bouton.clicked.connect(cliquer)

    # ── Outils d'explication (12/10/2026, ui/explications.py) ─────────────
    @staticmethod
    def _rangee_avec_copier(layout, gauche, copier) -> None:
        """Une rangée « texte à gauche, Copier à droite » ; sans bouton, le texte seul."""
        if copier is None:
            if gauche is not None:
                layout.addWidget(gauche)
            return
        rangee = QHBoxLayout()
        rangee.setContentsMargins(0, 0, 0, 0)
        rangee.setSpacing(GAP)
        if gauche is not None:
            rangee.addWidget(gauche, 1)
        else:
            rangee.addStretch(1)
        rangee.addWidget(copier, 0, Qt.AlignTop)
        layout.addLayout(rangee)

    def _ajouter_commande(self, layout, cmd_obj, ligne: str, legende, copier=None,
                          etape=None) -> None:
        """Une commande, mots connus en bleu (explication au survol).

        Juste dessous, sa légende ; puis un dépliant « Décortiquer » qui donne
        les mêmes explications en tableau.

        Commande-script (`Commande.lisible`, 31/12/2026) : c'est sa version
        commentée, ligne par ligne, qui s'affiche d'emblée ; la commande exacte,
        un seul bloc `sudo sh -c '…'` hérissé de `'"'"'` (une apostrophe
        dans un texte entre apostrophes), passe dans un dépliant. Avant, c'était
        l'inverse : le bloc illisible en premier, l'explication repliée. Ce qui
        s'exécute et ce que « Copier » copie ne changent pas.
        """
        vue = VueCommande(ligne, cmd_obj.decortique)
        # La légende (« ce que fait cette commande ») passe AVANT le code : c'est
        # la phrase à comprendre, la commande n'en est que l'écriture.
        self._rangee_avec_copier(layout, legende, copier)
        if cmd_obj.lisible:
            texte = (self._substituer(etape, cmd_obj.lisible) if etape is not None
                     else cmd_obj.lisible)
            if ligne.lstrip().startswith("sudo "):
                # La version lisible ne répète pas `sudo` : le dire une fois.
                texte = ("# Lancé en administrateur (sudo), d'un seul bloc :\n"
                         + texte)
            layout.addWidget(bloc_lisible(texte))
            layout.addWidget(Depliant("Voir la commande exacte envoyée au serveur", vue))
            return
        layout.addWidget(vue)
        if vue.mots_expliques():
            layout.addWidget(Depliant("Décortiquer cette commande — ou survolez les mots en bleu",
                                      tableau_explications(vue.mots_expliques())))

    def _ajouter_fichier_ecrit(self, layout, etape, cmd_obj, ligne: str, legende,
                               copier=None) -> None:
        """Un fichier écrit sur le serveur : en clair, lignes expliquées au survol.

        La commande qui l'écrit (heredoc sous `sudo sh -c`) reste disponible,
        repliée : c'est elle qui s'exécute, et le bouton « Copier » du bloc la
        copie toujours telle quelle.
        """
        chemin = self._substituer(etape, cmd_obj.fichier)
        entete = QLabel(
            f"Fichier écrit sur le serveur : <code>{html.escape(chemin)}</code>"
        )
        entete.setTextFormat(Qt.RichText)
        entete.setWordWrap(True)
        entete.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-weight:500; border:none; background:transparent;"
        )
        self._rangee_avec_copier(layout, entete, copier)
        if legende is not None:
            layout.addWidget(legende)
        vue = VueFichier(self._substituer(etape, cmd_obj.contenu_fichier),
                         tuple((self._substituer(etape, fragment),
                                self._substituer(etape, texte))
                               for fragment, texte in cmd_obj.annotations))
        layout.addWidget(vue)
        if vue.lignes_expliquees():
            indice = QLabel("Survolez une ligne surlignée pour son explication.")
            indice.setStyleSheet(
                f"color:{COLORS['text_secondary']}; font-size:11px; border:none; background:transparent;"
            )
            layout.addWidget(indice)
            layout.addWidget(Depliant("Expliquer toutes les lignes",
                                      tableau_explications(vue.lignes_expliquees())))
        layout.addWidget(Depliant("Voir la commande qui écrit ce fichier",
                                  bloc_lisible(ligne)))

    def _label_legende(self, texte: str) -> QLabel:
        """La légende d'une commande : une ligne, liens du lexique actifs.

        Rendue en markdown (le guide l'a toujours promis) : un lien `lexique:`
        s'ouvre au clic et montre sa définition au survol, comme dans les
        textes de l'étape.
        """
        html_legende = render_markdown(texte).strip()
        if html_legende.startswith("<p>") and html_legende.endswith("</p>"):
            html_legende = html_legende[3:-4]  # pas de marge de paragraphe
        label = QLabel(html_legende)
        label.setTextFormat(Qt.RichText)
        label.setWordWrap(True)
        label.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-size:{FONT_PT}px; border:none; background:transparent;"
        )
        label.linkActivated.connect(lambda lien: self._on_lien_clique(QUrl(lien)))
        label.linkHovered.connect(lambda lien, l=label: infobulle_lien(QUrl(lien), l))
        return label

    def _maj_constat(self, etape, affiche) -> bool:
        """Remplit l'avant / après du bilan (lecture `Etape.constat` jouée par le
        moteur avant et après les commandes). Vrai s'il y a quelque chose à montrer.

        C'est le moment d'apprendre : la console a défilé trop vite pour être
        lue, ici tout est à l'arrêt, côte à côte, avec la commande qui permet
        de revoir la même chose seul, plus tard, sur son serveur."""
        self._vider_layout(self._bilan_constat_lay)
        moteur = self._engine
        constats = moteur.constat(etape.etape_id) if moteur is not None else {}
        if moteur is None or not constat_a_montrer(etape, affiche, constats):
            self._bilan_constat.setVisible(False)
            return False
        lay = self._bilan_constat_lay
        titre = QLabel("Ce qui a changé sur votre serveur")
        titre.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-weight:700; font-size:{FONT_PT_SM}px; "
            "border:none; background:transparent;"
        )
        lay.addWidget(titre)
        commande = QLabel(f"Lu avec : <code>{html.escape(moteur.constat_affiche(etape))}</code>")
        commande.setTextFormat(Qt.RichText)
        commande.setWordWrap(True)
        commande.setTextInteractionFlags(Qt.TextSelectableByMouse)
        commande.setStyleSheet(
            f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_SM}px; border:none; background:transparent;"
        )
        lay.addWidget(commande)
        # Avant au-dessus d'après, sur toute la largeur : côte à côte, les
        # lignes étaient coupées dès 1024 px (essai du 02/01/2027), et l'œil
        # compare aussi bien deux blocs alignés l'un sous l'autre.
        rangee = QVBoxLayout()
        rangee.setSpacing(4)
        lay.addLayout(rangee)
        for cle, nom in (("avant", "Avant"), ("apres", "Après")):
            colonne = QVBoxLayout()
            colonne.setSpacing(2)
            rangee.addLayout(colonne, 1)
            etiquette = QLabel(nom)
            etiquette.setStyleSheet(
                f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_XS}px; font-weight:600; "
                "border:none; background:transparent;"
            )
            colonne.addWidget(etiquette)
            colonne.addWidget(bloc_lisible(texte_lecture(constats.get(cle))))
        lecture = self._substituer(etape, etape.constat_lecture)
        if lecture:
            texte = _texte_pedagogique()
            lay.addWidget(texte)
            texte.setHtml(render_markdown(lecture))
        self._bilan_constat.setVisible(True)
        return True

    def _vider_layout(self, layout) -> None:
        """Supprime récursivement les widgets d'un layout de détail."""
        while layout.count():
            child = layout.takeAt(0)
            if child.widget() is not None:
                child.widget().deleteLater()
            elif child.layout() is not None:
                self._vider_layout(child.layout())
                child.layout().deleteLater()

    def _bloc_substitue(self, etape, bloc: BlocAColler) -> BlocAColler:
        if self._engine is not None:
            return self._engine.blocs_affiches(etape)[etape.blocs.index(bloc)]
        return bloc

    def _maj_detail_blocs(self, etape) -> int:
        """Onglet « À coller » : les textes que l'utilisateur doit copier/coller
        lui-même. Rend le nombre de blocs (0 : pas d'onglet)."""
        layout = self._blocs_container.layout()
        self._vider_layout(layout)

        if not etape.blocs:
            return 0

        blocs = self._engine.blocs_affiches(etape) if self._engine else list(etape.blocs)

        for bloc in blocs:
            ligne = QHBoxLayout()
            ligne.setContentsMargins(0, 0, 0, 0)
            titre = bloc.titre
            if bloc.destination:
                titre += f" — {bloc.destination}"
            lbl = QLabel(titre)
            lbl.setWordWrap(True)
            lbl.setStyleSheet(f"color:{COLORS['text_primary']}; font-weight:500;")
            ligne.addWidget(lbl, 1)
            ligne.addWidget(
                bouton_copier(
                    lambda contenu=bloc.contenu: contenu,
                    info_bulle=f"Copier {bloc.titre}",
                )
            )
            # Brique 70 : quand l'étape a nommé un chemin, on sait écrire le
            # fichier nous-mêmes plutôt que d'envoyer l'utilisateur ouvrir une
            # session SSH pour un `uploads.ini` de trois lignes.
            if bloc.chemin_serveur:
                ecrire = QPushButton("Écrire ce fichier sur le serveur…")
                apply_button_style_to_widget(ecrire, "secondary")
                ecrire.setToolTip(f"Ouvrir {bloc.chemin_serveur} dans l'éditeur intégré")
                ecrire.clicked.connect(
                    lambda _=False, c=bloc.chemin_serveur, t=bloc.contenu:
                    self._ouvrir_editeur_bloc(c, t)
                )
                ligne.addWidget(ecrire)
            layout.addLayout(ligne)

            if bloc.explication:
                exp = QLabel(bloc.explication)
                exp.setWordWrap(True)
                exp.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:11px;")
                layout.addWidget(exp)

            # Même vue que les fichiers écrits : lignes expliquées au survol.
            view = VueFichier(bloc.contenu, bloc.annotations)
            layout.addWidget(view)
            if view.lignes_expliquees():
                layout.addWidget(Depliant("Expliquer toutes les lignes",
                                          tableau_explications(view.lignes_expliquees())))
        return len(blocs)

    def _ouvrir_editeur_bloc(self, chemin: str, contenu: str) -> None:
        """Éditeur intégré (brique 70) sur la connexion DU PARCOURS.

        C'est le serveur où les étapes s'exécutent : utiliser celle de
        l'application écrirait le fichier ailleurs quand le parcours vise une
        autre machine (installation d'un second serveur, brique 59).
        """
        from ui.editeur_fichier import ouvrir_editeur

        if self._ssh is None or not self._ssh.is_connected():
            show_error(
                self, "Parcours non connecté",
                "Connectez ce parcours au serveur (en haut de la page) avant "
                "d'écrire un fichier dessus.",
            )
            return
        ouvrir_editeur(
            self, self._ssh, chemin=chemin, contenu_propose=contenu,
            services=self._services,
        )

    def _substituer(self, etape, texte: str) -> str:
        """Substitution des jetons d'une étape, tolérante à l'absence de moteur."""
        if not texte:
            return ""
        return self._engine.texte_substitue(etape, texte) if self._engine else texte

    def _maj_detail(self, etape):
        """Remplit la page de lecture pour l'étape sélectionnée."""
        if self._cat.fiche is not None:
            # Fiche du catalogue : le nom du logiciel en titre, le retour adapté.
            etape = self._cat.presentee(etape)
            self._lbl_titre_parcours.setText(self._cat.titre_barre())
        self._btn_preparer.setText(self._cat.libelle_retour())
        self._btn_preparer.setToolTip(
            "Revenir à la bibliothèque des parcours" if self._cat.fiche is None
            else "Revenir à la page précédente")
        self._cat.maj_fiche()
        self._appliquer_agencement()
        self._detail_titre.setText(etape.titre)

        expl = self._substituer(etape, etape.explication)
        essentiel = self._substituer(etape, etape.essentiel)
        plus_loin = self._substituer(etape, etape.aller_plus_loin)

        # Tête de lecture : l'essentiel ; un parcours qui n'en a pas met son
        # explication en tête, et l'onglet « Pourquoi » disparaît.
        self._essentiel_expl.setHtml(render_markdown(essentiel or expl))
        pourquoi = expl if essentiel else ""
        if pourquoi:
            self._detail_expl_carte.setHtml(render_markdown(pourquoi))
        if plus_loin:
            self._plus_loin_expl.setHtml(render_markdown(plus_loin))

        n_cmds = self._maj_detail_cmds(etape)
        n_blocs = self._maj_detail_blocs(etape)
        # Onglets de contenu ; « Si ça échoue » s'y ajoute dans `_maj_detail_boutons`.
        self._onglets_contenu = {}
        if pourquoi:
            self._onglets_contenu[_ONGLET_POURQUOI] = "Pourquoi"
        if n_cmds:
            # Étape spéciale : ses commandes ne se comptent qu'une fois lues.
            self._onglets_contenu[_ONGLET_COMMANDES] = (
                "Ce que l'appli va faire" if etape.type == "speciale"
                else f"Ce que l'appli va faire · {n_cmds}")
        if n_blocs:
            self._onglets_contenu[_ONGLET_BLOCS] = f"À coller · {n_blocs}"
        if plus_loin:
            self._onglets_contenu[_ONGLET_PLUS_LOIN] = "Aller plus loin"

        self._maj_situation(etape)
        self._maj_detail_boutons()
        # Chaque étape s'ouvre sur « Pourquoi », quel que soit son état.
        self._choisir_onglet("ouverture")
        # Chaque étape se lit depuis son début.
        self._scroll_area.verticalScrollBar().setValue(0)

    def _maj_situation(self, etape) -> None:
        """Surtitre (chapitre · étape N sur M) et pastilles « qui agit / quelle prudence »."""
        parcours = self._parcours_courant()
        situation = (
            situation_etape(self._etapes_affichees(parcours[0]), etape.etape_id)
            if parcours is not None else None
        )
        texte = situation.texte() if situation else ""
        if texte and self._est_multicible():
            texte += " · " + _LIBELLE_CIBLE.get(getattr(etape, "cible", "primaire"), "Second serveur")
        if self._cat.mode_fiche():
            texte = ""      # « étape 2 sur 3 » n'a pas de sens sur une fiche
        self._lbl_situation.setText(texte)
        self._lbl_situation.setVisible(bool(texte))
        libelles = pastilles_etape(etape)
        if self._cat.fiche is not None:
            # Tout est au choix dans un catalogue : inutile de le redire.
            libelles = tuple(x for x in libelles if x != PASTILLE_FACULTATIVE)
        for rang, chip in enumerate(self._pastilles_etape):
            if rang >= len(libelles):
                chip.setVisible(False)
                continue
            mise_en_garde = libelles[rang] == PASTILLE_CONFIRMATION
            couleur = COLORS["warning"] if mise_en_garde else COLORS["text_secondary"]
            chip.setText(libelles[rang])
            chip.setStyleSheet(
                f"color:{couleur}; border:1px solid {couleur if mise_en_garde else COLORS['border']}; "
                f"border-radius:{RADIUS_PILL}px; padding:1px {GAP_SM}px; font-size:{FONT_PT_XS}px;"
            )
            chip.setVisible(True)

    def _signe_etat(self, etat) -> tuple[str, str, str]:
        """(icône, couleur, mot) d'un état, pour les lignes d'une fiche."""
        return (_ICONE_ETAT.get(etat, "○"), _COULEUR_ETAT[etat],
                _LIBELLE_ETAT.get(etat, "").capitalize())

    def _maj_detail_boutons(self):
        """Tout ce qui suit l'état de l'étape affichée : pastille d'état, encadré
        du bilan, onglet « Si ça échoue », barre d'action."""
        etape = self._etape_courante_obj()
        if etape is None:
            return
        etat = self._engine.etat(etape.etape_id) if self._engine else Etat.NON_VERIFIEE
        # Badge et bilan : l'état affiché (souvenir de la dernière vérification
        # compris, et dit comme tel) ; la barre d'action, elle, suit le moteur.
        affiche = self._etat_affiche(etape.etape_id)
        mot = _LIBELLE_ETAT.get(affiche, "—").capitalize()
        if self._cat.sur_principale():
            # Sur la fiche d'un logiciel, on parle du logiciel, pas d'une étape.
            # Un logiciel à déployer soi-même (étape manuelle sans contrôle) ne
            # se « vérifie » pas : on le coche une fois installé.
            a_cocher = etape.type == "manuelle" and not (etape.check or etape.condition)
            mot = ("Installé" if est_en_place(affiche)
                   else "Pas installé" if affiche == Etat.A_FAIRE
                   else "À cocher une fois installé" if a_cocher and affiche == Etat.NON_VERIFIEE
                   else "Pas encore vérifié" if affiche == Etat.NON_VERIFIEE else mot)
        libelle = f"{_ICONE_ETAT.get(affiche, '')} {mot}"
        if self._vient_du_souvenir(etape.etape_id):
            date = ep.date_verification(self._magasin.etat(), self._parcours_id_courant)
            libelle += f" · d'après la vérification du {date}" if date else " · d'après la dernière vérification"
        self._detail_etat.setText(libelle.strip())
        self._detail_etat.setStyleSheet(_style_badge_etat(affiche))
        # SQLite ou PostgreSQL dans le catalogue : rien à installer d'ici, donc
        # ni « à faire » ni pastille « à faire vous-même ».
        lecture = self._cat.sur_principale() and not self._cat.fiche.logiciel.a_installer
        self._rangee_pastilles.setVisible(not lecture)

        # L'aide existe dès que l'étape en a une (pas seulement une fois échouée) :
        # on préfère savoir que ce recours existe avant d'en avoir besoin.
        aide_echec = self._substituer(etape, etape.aide_echec)
        if aide_echec:
            self._carte_echec_expl.setHtml(render_markdown(aide_echec))
        onglets = dict(self._onglets_contenu)
        if aide_echec:
            onglets[_ONGLET_ECHEC] = "Si ça échoue"
        avant = self._onglets.tabData(self._onglets.currentIndex()) \
            if self._onglets.count() else None
        self._poser_onglets(sorted(onglets.items()))

        bilan = self._substituer(etape, etape.bilan)
        avec_constat = self._maj_constat(etape, affiche)
        montrer_bilan = est_en_place(affiche) and (bool(bilan) or avec_constat)
        self._encadre_bilan.setVisible(montrer_bilan)
        if montrer_bilan:
            self._bilan_titre.setText(
                "Déjà en place — pour mémoire" if affiche == Etat.DEJA_FAIT
                else "C'est fait" if affiche == Etat.COCHEE else "C'est en place"
            )
            self._carte_bilan_expl.setVisible(bool(bilan))
            if bilan:
                self._carte_bilan_expl.setHtml(render_markdown(bilan))

        # Onglets recréés : garder celui qu'on lisait s'il existe encore.
        cles = self._cles_onglets()
        if avant in cles:
            self._onglets.setCurrentIndex(cles.index(avant))
            self._pile_onglets.setCurrentIndex(avant)
        elif cles:
            self._choisir_onglet()
        self._maj_barre_action(etape, etat, bilan, bool(aide_echec))

    def _maj_barre_action(self, etape, etat, bilan: str, aide_echec: bool) -> None:
        """La barre collée en bas : contenu donné par `barre_action` (règle pure),
        la page ne fait que montrer les boutons demandés, dans l'ordre."""
        # `_pret()` et pas seulement la connexion primaire : en lecture d'un
        # parcours à deux serveurs dont le second est coupé, aucun geste.
        connecte = self._pret() and self._engine is not None
        # Étape qui s'exécute (peut-être pas celle affichée) : « Arrêter » la vise.
        en_execution = self._engine.etape_en_execution() if self._engine is not None else None
        ligne_suivante = -1 if self._cat.mode_fiche() else self._ligne_relative(1)
        suivante = self._etape_par_ligne(ligne_suivante) if ligne_suivante >= 0 else None
        enchainement = None
        if self._enchainer_actif and self._engine is not None:
            enchainement = Enchainement(
                max(self._enchainer_rang, 1),
                max(self._enchainer_total, 1),
                prochain_arret(
                    self._engine.etapes_visibles(), self._etats_connus(),
                    self._enchainer_attente or self._etape_courante, self._second_connecte(),
                ),
            )
        barre = barre_action(
            etape,
            etat,
            legendes=[self._substituer(etape, c.legende) for c in etape.commandes],
            titre_suivante=self._cat.presentee(suivante).titre if suivante is not None else None,
            connecte=connecte,
            suivante_lisible=not self._bloque_sans_connexion(),
            enchainement=enchainement,
            bilan=bilan,
            aide_echec=aide_echec,
            raison=self._raison_echec.get(etape.etape_id, ""),
            commande=self._commande_en_cours.get(etape.etape_id) if etat == Etat.EN_COURS else None,
            arret=self._engine.etat_arret(en_execution) if en_execution else "",
            en_cours_ailleurs=(self._engine.parcours_etape_titre(en_execution)
                               if en_execution and en_execution != etape.etape_id else ""),
        )
        barre = self._cat.barre(barre)

        couleur = {
            "en_place": COLORS["success"],
            "echouee": COLORS["danger"],
            "en_cours": COLORS["info"],
            "enchainement": COLORS["info"],
            "sans_connexion": COLORS["text_light"],
            "terminee": COLORS["text_secondary"],
        }.get(barre.mode, COLORS["primary"])
        self._maj_style_barre(couleur)
        self._lbl_icone_barre.setText(barre.icone)
        self._lbl_icone_barre.setStyleSheet(
            f"color:{couleur}; font-size:{FONT_PT_MOYEN}px; font-weight:800; "
            "border:none; background:transparent;"
        )
        self._lbl_resume.set_texte(barre.resume, barre.detail)
        # Barre déterminée quand le moteur dit « commande k sur n », sinon
        # indéterminée (sondes, action spéciale).
        commande = self._commande_en_cours.get(etape.etape_id) if etat == Etat.EN_COURS else None
        if commande is not None:
            self._progres_barre.setRange(0, commande[1])
            self._progres_barre.setValue(commande[0])
        else:
            self._progres_barre.setRange(0, 0)
        self._progres_barre.setVisible(barre.mode in ("en_cours", "enchainement"))

        # Boutons demandés, dans l'ordre demandé, juste avant « › ».
        for bouton in self._boutons_barre.values():
            bouton.setVisible(False)
        position = self._lay_barre_action.indexOf(self._btn_suivant)
        for demande in barre.boutons:
            bouton = self._boutons_barre[demande.role]
            self._lay_barre_action.removeWidget(bouton)
            position = self._lay_barre_action.indexOf(self._btn_suivant)
            self._lay_barre_action.insertWidget(position, bouton)
            libelle = demande.libelle
            if demande.role == "suivant":
                libelle = bouton.fontMetrics().elidedText(
                    libelle, Qt.ElideRight, _LARGEUR_MAX_SUIVANT)
                bouton.setToolTip(demande.libelle)
            if demande.role != "copier_bilan" or bouton.text() != "Copié ✓":
                bouton.setText(libelle)
            style = _STYLE_BOUTON_BARRE[demande.style]
            if self._style_boutons_barre.get(demande.role) != style:
                self._style_boutons_barre[demande.role] = style
                if style == "vert":
                    bouton.setStyleSheet(_style_bouton_vert())
                else:
                    apply_button_style_to_widget(bouton, style)
            bouton.setEnabled(demande.actif)
            if demande.info:
                bouton.setToolTip(demande.info)
            bouton.setVisible(True)
        self._btn_precedent.setEnabled(self._ligne_relative(-1) >= 0)
        self._btn_suivant.setEnabled(ligne_suivante >= 0 and not self._bloque_sans_connexion())

    def _etape_courante_obj(self):
        if self._etape_courante is None:
            return None
        return self._etape_par_id(self._etape_courante)

    def _etape_par_id(self, etape_id: str):
        parcours = self._parcours_courant()
        if parcours is None:
            return None
        for etape in parcours[0].etapes:
            if etape.etape_id == etape_id:
                return etape
        return None

    # ======================================================================
    #                         ACTIONS SUR UNE ÉTAPE
    # ======================================================================
    def _verifier_courante(self):
        etape = self._etape_courante_obj()
        if etape and self._engine and self._demander_champs_optionnels():
            return
        if etape and self._engine and self._verifier_cible_prete(etape):
            self._engine.verifier(etape.etape_id)

    def _executer_courante(self):
        etape = self._etape_courante_obj()
        if not etape or not self._engine:
            return
        if self._demander_champs_optionnels():
            return
        self.executer_etape(etape)

    def executer_etape(self, etape, avant_execution: bool = True) -> None:
        """Exécute `etape` comme un clic sur « Exécuter » : cible connectée,
        fenêtre de confirmation si elle est `sensible`, puis `_lancer_execution`
        (qui protège aussi la coupure du mot de passe SSH).

        Partagé avec le complément du catalogue (`CatalogueParcours`), qui
        passe `avant_execution=False` : il ne doit pas réarmer son propre
        enchaînement (relecture du 31/12/2026 : il contournait la cible et la
        protection du mot de passe)."""
        if not self._verifier_cible_prete(etape):
            return
        moteur = self._engine

        def lancer():
            if moteur is None or moteur is not self._engine:
                return
            if avant_execution:
                self._cat.avant_execution()
            self._lancer_execution(etape)

        if etape.sensible:
            self._confirmer_sensible(etape, lancer)
            return
        lancer()

    def _lancer_execution(self, etape) -> None:
        """Exécute l'étape ; pour une étape qui coupe le mot de passe SSH,
        réessaie d'abord la clé de CE PC (hors thread UI).

        Le résultat de l'essai revient par `_resultat_cle` →
        `_on_resultat_cle`, qui lance alors l'exécution ou marque l'échec.
        Déjà faite (mot de passe déjà coupé) : rien à protéger, le moteur
        constatera seul qu'il n'y a rien à faire."""
        etape_id = etape.etape_id
        if (
            etape_id not in _ETAPES_COUPANT_LE_MOT_DE_PASSE
            or self._engine.etat(etape_id) == Etat.DEJA_FAIT
        ):
            self._engine.executer(etape_id)
            return
        priv = self._cle_privee_du_pc()
        if not priv:
            self._engine.marquer_echouee(
                etape_id,
                "Aucune clé SSH sur ce PC : le mot de passe n'a PAS été coupé. "
                "Reprenez l'étape « Installer une clé SSH » depuis ce PC.",
            )
            return
        if self._fake:
            self._engine.emettre_sortie(
                etape_id,
                "Mode simulation : nouvel essai de connexion par la clé de ce PC "
                "simulé (succès).",
            )
            self._engine.executer(etape_id)
            return
        self._engine.emettre_sortie(
            etape_id,
            "Avant de couper le mot de passe : nouvel essai de connexion avec la "
            f"clé de ce PC ({priv})…",
        )
        self._coupures_en_attente.add(etape_id)
        self._tester_cle_async(etape_id, priv)

    def _arreter_courante(self) -> None:
        """« Arrêter » : plus de commande suivante, celle qui tourne est arrêtée
        par son flux (jamais de commande d'arrêt envoyée au serveur). Vise
        l'étape QUI S'EXÉCUTE, même si la page en affiche une autre."""
        if self._engine is None:
            return
        etape_id = self._engine.etape_en_execution()
        if etape_id and self._engine.arreter(etape_id):
            self._console.append_line("— Arrêt demandé : la commande en cours est interrompue.")
            self._maj_detail_boutons()

    def _sur_commande_progression(self, etape_id: str, rang: int, total: int, legende: str) -> None:
        if self._signal_perime():
            return
        self._commande_en_cours[etape_id] = (rang, total, legende)
        # Toujours : « Arrêter » vise l'étape qui s'exécute, même affichée ailleurs.
        self._maj_detail_boutons()

    def _passer_courante(self):
        etape = self._etape_courante_obj()
        if etape and self._engine:
            self._engine.passer(etape.etape_id)

    def _ne_plus_ignorer_courante(self):
        etape = self._etape_courante_obj()
        if etape and self._engine and self._engine.etat(etape.etape_id) == Etat.PASSEE:
            # Comme « Décocher » : la déclaration quitte aussi l'état rangé, avant
            # le moteur, pour que la pastille ne reprenne pas l'ancien souvenir.
            self._magasin.noter(self._parcours_id_courant,
                                {etape.etape_id: ep.RETIRER}, ep.maintenant_iso())
            self._engine.ne_plus_ignorer(etape.etape_id)

    def _bloque_sans_connexion(self) -> bool:
        """Vrai si la lecture sans connexion s'arrête à l'étape affichée.

        Sans connexion, on peut lire les étapes manuelles du début (« Installer
        Ubuntu Server », « Première connexion SSH ») ; au-delà, chaque étape agit
        sur le serveur. « › » est donc grisé dès que l'étape suivante n'est
        plus manuelle, et la barre d'action dit comment continuer. Connecté, rien de tout
        cela ne s'affiche : qui a déjà son serveur ne le voit jamais.
        """
        if self._pret() and self._engine is not None:
            return False
        if self._cat.fiche is not None:
            return False        # un catalogue se feuillette sans serveur
        ligne = self._ligne_relative(1)
        suivante = self._etape_par_ligne(ligne) if ligne >= 0 else None
        return suivante is not None and suivante.type != "manuelle"

    def _ligne_relative(self, delta: int) -> int:
        """Ligne de l'étape précédente/suivante (hors en-têtes de section), ou -1.

        `_row_to_etape` (rempli par `_rendre_etapes`) ne contient QUE les lignes
        d'étape — les en-têtes de section en sont absents. Une simple appartenance
        au dict suffit donc à les sauter.
        """
        row = self._liste.currentRow()
        if row < 0:
            return -1
        nouveau = row + delta
        while 0 <= nouveau < self._liste.count() and nouveau not in self._row_to_etape:
            nouveau += delta
        return nouveau if nouveau in self._row_to_etape else -1

    def _etape_precedente(self):
        cible = self._ligne_relative(-1)
        if cible >= 0:
            self._liste.setCurrentRow(cible)

    def _etape_suivante(self):
        cible = self._ligne_relative(1)
        if cible >= 0:
            self._liste.setCurrentRow(cible)

    def _cocher_manuelle(self, coche: bool):
        etape = self._etape_courante_obj()
        if etape and self._engine and etape.type == "manuelle":
            if not coche:
                # « Décocher » : la déclaration quitte aussi l'état rangé (avant le
                # moteur, pour que la pastille ne reprenne pas l'ancien souvenir).
                self._magasin.noter(self._parcours_id_courant,
                                    {etape.etape_id: ep.RETIRER}, ep.maintenant_iso())
            self._engine.cocher_manuelle(etape.etape_id, coche)

    def _signaler_echec_manuelle(self):
        etape = self._etape_courante_obj()
        if etape and self._engine and etape.type == "manuelle":
            self._engine.marquer_echouee(etape.etape_id, "")

    def _confirmer_sensible(self, etape, si_oui, si_non=None) -> bool:
        """Fenêtre de confirmation d'une étape `sensible`, avec ce qu'elle
        enverra au serveur, puis `si_oui()` ou `si_non()`.

        L'aperçu vient du moteur (`preparer_apercu`) : tout de suite pour une
        étape ordinaire, après une courte LECTURE serveur pour une étape
        `speciale` dont les commandes dépendent de réglages ou d'une clé
        publique (la console le dit). Si la page a changé de parcours ou
        d'étape entre-temps, la réponse arrivée trop tard est jetée (et
        `si_non()` appelé).

        Renvoie False, sans rien appeler, si une autre fenêtre de confirmation
        est déjà en préparation : l'appelant le dit (« Enchaîner » s'arrête au
        lieu de rester figé, relecture du 31/12/2026).

        Plus jamais « aucune commande envoyée au serveur » pour une étape qui
        en envoie (31/12/2026) : sans aperçu, la fenêtre dit que les commandes
        sont construites pendant l'exécution et où les relire. C'est aussi le
        cas si la fabrication de l'aperçu échoue : le verrou est toujours
        libéré, jamais une page qui n'ouvre plus aucune fenêtre."""
        moteur = self._engine
        if moteur is None:
            return False
        if self._apercu_en_attente is moteur:
            self._console.append_line(
                "— Une fenêtre de confirmation est déjà en préparation : attendez-la.")
            return False
        self._apercu_en_attente = moteur
        etape_au_clic = self._etape_courante
        reponse = {"recue": False}

        def montrer(texte):
            if reponse["recue"]:
                return              # un seul rappel compte
            reponse["recue"] = True
            if self._apercu_en_attente is moteur:
                self._apercu_en_attente = None
            if moteur is not self._engine:
                return
            if self._etape_courante != etape_au_clic:
                # Une fenêtre pour une étape qu'on ne regarde plus serait
                # trompeuse : on n'exécute rien et on le dit.
                self._console.append_line(
                    f"— Confirmation de « {etape.titre} » abandonnée : vous avez "
                    "changé d'étape pendant sa préparation. Rien n'a été envoyé.")
                if si_non is not None:
                    si_non()
                return
            if texte is not None and not texte.strip():
                # Étape ordinaire sans commande : c'est alors vrai.
                texte = "# aucune commande envoyée au serveur"
                consigne = "Cette étape modifie le serveur."
            elif texte is None:
                texte = (
                    "# Les commandes de cette étape sont construites pendant son "
                    "exécution : elles s'afficheront dans la console, et le panneau "
                    "Journal les garde (sans les mots de passe)."
                )
                consigne = "Cette étape modifie le serveur."
            else:
                consigne = (
                    "Cette étape modifie le serveur. Vérifiez les commandes avant de continuer."
                    if etape.type == "speciale" or texte.count("\n") else
                    "Cette étape modifie le serveur. Vérifiez la commande avant de continuer."
                )
            # Étape à risque (02/01/2027) : la fenêtre dit d'abord CE risque et
            # le retour arrière ; la commande, déjà montrée dans « Ce que l'appli
            # va faire », est repliée dessous, à un clic.
            consequence = self._substituer(etape, getattr(etape, "consequence", ""))
            retour = self._substituer(etape, getattr(etape, "retour", ""))
            if consequence:
                consigne = consequence
            if confirm_action(self, f"{etape.titre} ?", consigne, texte,
                              danger=etape.sensible, retour=retour,
                              commande_repliee=bool(consequence), libelle=etape.titre):
                si_oui()
            elif si_non is not None:
                si_non()

        try:
            moteur.preparer_apercu(etape, montrer)
        except Exception:  # noqa: BLE001
            if reponse["recue"]:
                raise           # erreur APRÈS la fenêtre (dans si_oui) : pas la nôtre
            # Fabrication de l'aperçu impossible : la fenêtre s'ouvre quand même.
            montrer(None)
            return True
        if not reponse["recue"]:
            self._console.append_line(
                f"— Préparation de la confirmation de « {etape.titre} » "
                "(lecture sur le serveur)…")
        return True

    # ======================================================================
    #                        TOUT VÉRIFIER / ENCHAÎNER
    # ======================================================================
    def _tout_verifier(self):
        if self._engine:
            if self._demander_champs_optionnels():
                return
            if self._est_multicible() and not self._second_connecte():
                self._ouvrir_dialogue_connexion("second", (
                    "Connectez le second serveur avant de vérifier toutes les étapes."
                ))
                return
            self._lancer_verification()

    def _lancer_verification(self, etape_ids=None) -> None:
        """Vérifie toutes les étapes du parcours courant, sans rien demander
        (aussi utilisé par « Vérifier ce qui est installé » du catalogue, qui
        peut n'en demander que quelques-unes : `etape_ids`)."""
        if self._engine is None:
            return
        self._console.append_line("— Vérification de toutes les étapes…")
        self._masquer_info()
        pid = self._parcours_id_courant
        self._verification_globale = (
            pid, ep.valeurs_rangees(self._magasin.etat(), pid), {}
        )
        if etape_ids is None:
            self._engine.verifier_tout()
        else:
            self._engine.verifier_tout(etape_ids)

    def _sur_verification_terminee(self, moteur) -> None:
        """Fin de « Tout vérifier » : ce qui a bougé, dans la page (pas de popup)."""
        verification, self._verification_globale = self._verification_globale, None
        if moteur is not self._engine or verification is None:
            return
        pid, avant, changements = verification
        if pid != self._parcours_id_courant or self._cat.verification_finie(pid):
            return
        apres = ep.valeurs_rangees(ep.appliquer({pid: {"etapes": avant}}, pid, changements), pid)
        titres = {e.etape_id: e.titre for e in moteur.parcours.etapes}
        total = sum(1 for e in moteur.etapes_visibles()
                    if moteur.etat(e.etape_id) != Etat.NON_CONCERNEE)
        self._montrer_info(ep.bilan_verification(
            avant, apres, titres, total, enregistre=self._magasin.enregistre()))

    def _sur_verification_interrompue(self, moteur, motif: str) -> None:
        """« Tout vérifier » arrêté par une panne : dit dans la page, et rien
        n'a été rangé pour les étapes qui restaient."""
        verification, self._verification_globale = self._verification_globale, None
        if moteur is not self._engine or verification is None:
            return
        if (verification[0] != self._parcours_id_courant
                or self._cat.verification_finie(verification[0], motif)):
            return
        self._montrer_info(ep.bilan_interruption(motif))

    def _enchainer(self):
        if not self._engine:
            return
        if self._demander_champs_optionnels():
            return
        self._enchainer_actif = True
        # Compteur « étape i sur n » de la barre d'action : n = ce qui restait à
        # faire au départ, i avance à chaque étape lancée.
        self._enchainer_total = sum(
            1 for e in self._engine.etapes_visibles()
            if not est_resolue(self._engine.etat(e.etape_id))
        )
        self._enchainer_rang = 0
        self._btn_enchainer.setEnabled(False)
        self._console.append_line("— Enchaînement des étapes restantes…")
        self._avancer_enchainement()

    def _avancer_enchainement(self):
        if not self._enchainer_actif or not self._engine:
            return
        for etape in self._engine.etapes_visibles():
            etat = self._engine.etat(etape.etape_id)
            if etat in _RESOLUS:
                continue
            self._selectionner(etape.etape_id)
            if etape.type == "manuelle":
                return self._stop_enchainement(
                    f"En attente : l'étape « {etape.titre} » est à faire vous-même."
                )
            if getattr(etape, "cible", "primaire") != "primaire" and not self._second_connecte():
                return self._stop_enchainement(
                    "En attente : connectez le second serveur (écran « Parcours ») "
                    f"pour l'étape « {etape.titre} »."
                )
            if etape.sensible:
                if not self._confirmer_sensible(
                    etape,
                    lambda: self._lancer_enchainee(etape),
                    # Déjà arrêté à la main pendant la préparation : rien à redire.
                    lambda: self._enchainer_actif and self._stop_enchainement(
                        "Enchaînement interrompu (confirmation refusée ou abandonnée)."),
                ):
                    # Une autre fenêtre est déjà en préparation : s'arrêter
                    # plutôt que rester figé sans rien dire.
                    return self._stop_enchainement(
                        "Enchaînement arrêté : une fenêtre de confirmation était déjà "
                        "en préparation. Relancez-le une fois celle-ci fermée.")
                return
            self._lancer_enchainee(etape)
            return
        self._stop_enchainement("Toutes les étapes sont en place.")

    def _lancer_enchainee(self, etape) -> None:
        if not self._enchainer_actif or self._engine is None:
            return
        self._enchainer_attente = etape.etape_id
        self._enchainer_rang += 1
        self._maj_detail_boutons()
        self._lancer_execution(etape)

    def _stop_enchainement(self, message: str):
        self._enchainer_actif = False
        self._enchainer_attente = None
        self._btn_enchainer.setEnabled(self.is_connected() and self._engine is not None)
        self._console.append_line(f"— {message}")
        self._planifier_repli()
        self._maj_detail_boutons()

    # ======================================================================
    #                       SIGNAUX DU MOTEUR (thread UI)
    # ======================================================================
    def _on_etat_change(self, etape_id: str, etat):
        if self._signal_perime():
            return
        pastille = self._pastilles.get(etape_id)
        if pastille is not None:
            _style_pastille_liste(pastille, self._etat_affiche(etape_id))
        if etat == Etat.EN_COURS:
            # Nouvel essai : la raison de l'échec précédent ne vaut plus.
            self._raison_echec.pop(etape_id, None)
        else:
            self._commande_en_cours.pop(etape_id, None)
        self._maj_chapitres()
        # La console suit l'action : dépliée dès qu'une commande tourne, laissée
        # ouverte après un échec, repliée quelques secondes après un succès.
        if etat == Etat.EN_COURS:
            self._montrer_console_auto()
        elif etat == Etat.ECHOUEE:
            self._montrer_console_auto(epingler=True)
        elif etat in (Etat.REUSSIE, Etat.NON_CONCERNEE, Etat.PASSEE):
            self._planifier_repli()
        self._cat.sur_etat(etape_id, etat)
        if etape_id == self._etape_courante:
            self._maj_detail_boutons()
            # Réussite ou échec qu'on vient de provoquer : le bilan est en tête de
            # lecture, on y ramène (pas sur DEJA_FAIT, qui arrive en masse à
            # « Tout vérifier » pendant qu'on lit).
            # L'onglet suit l'exécution lancée ici : « Ce que l'appli va faire »
            # pendant, « Aller plus loin » (ou « Si ça échoue ») à la fin.
            if etat == Etat.EN_COURS:
                self._execution_suivie = etape_id
                self._choisir_onglet("execution")
            elif self._execution_suivie == etape_id:
                if etat == Etat.ECHOUEE:
                    self._choisir_onglet("echec")
                elif etat in (Etat.REUSSIE, Etat.DEJA_FAIT, Etat.NON_CONCERNEE):
                    self._choisir_onglet("reussite")
                # Fin (ou annulation) de l'exécution suivie : on ne suit plus.
                self._execution_suivie = None
            if etat in (Etat.REUSSIE, Etat.ECHOUEE):
                QTimer.singleShot(0, lambda: self._scroll_area.verticalScrollBar().setValue(0))
        elif etape_id == self._execution_suivie and etat != Etat.EN_COURS:
            # L'étape suivie a fini pendant qu'on en lisait une autre : on ne la
            # suit plus, sinon un « Tout vérifier » ultérieur sur elle changerait
            # l'onglet comme si on venait de l'exécuter.
            self._execution_suivie = None
        # Pilotage de l'enchaînement : n'agir que sur un état TERMINAL de l'étape
        # attendue (EN_COURS est transitoire).
        if self._enchainer_actif and etape_id == self._enchainer_attente:
            if etat in (Etat.REUSSIE, Etat.DEJA_FAIT, Etat.NON_CONCERNEE):
                self._enchainer_attente = None
                self._avancer_enchainement()
            elif etat in (Etat.ECHOUEE, Etat.A_FAIRE):
                etape = self._etape_par_id(etape_id)
                self._stop_enchainement(
                    f"Enchaînement arrêté sur « {etape.titre if etape else etape_id} » "
                    f"({_LIBELLE_ETAT.get(etat)})."
                )

    def _on_sortie(self, etape_id: str, texte: str):
        if self._signal_perime():
            return
        for ligne in texte.splitlines() or [texte]:
            self._console.append_line(ligne)
            # Dernière ligne utile : la « raison courte » d'un échec, dans la barre.
            if ligne.strip():
                self._raison_echec[etape_id] = ligne.strip()[:200]
        # Une sortie arrive : message d'erreur, mot de passe refusé… à ne pas rater.
        self._montrer_console_auto()
        if etape_id == self._etape_courante and self._engine is not None \
                and self._engine.etat(etape_id) == Etat.ECHOUEE:
            self._maj_detail_boutons()

    def _on_progression(self, fait: int, total: int):
        if self._signal_perime():
            return
        # Le compte du moteur ignore le souvenir rangé : recompté à l'affichage.
        self._maj_progression_affichee()

    def _signal_perime(self) -> bool:
        """Vrai si le signal vient d'un moteur remplacé depuis (changement de
        parcours ou reconnexion pendant un « Tout vérifier ») : il ne doit plus
        toucher à l'écran du parcours courant. Sa mémoire des états, elle, reste
        juste (voir `_memoriser_etat`, branché avec l'identifiant du parcours)."""
        emetteur = self.sender()
        return isinstance(emetteur, DeroulementParcours) and emetteur is not self._engine

    def _emettre_progression_initiale(self, parcours):
        if self._engine is not None:
            # Moteur déjà là (reconnexion) : son compte, pas celui d'avant.
            self._maj_progression_affichee()
            return
        self._maj_progression_affichee()

    def _maj_progression(self, fait: int, total: int) -> None:
        texte = f"{fait}/{total} en place"
        date = self._date_souvenir()
        if date:
            texte += f" · d'après la vérification du {date}"
        self._lbl_prog.setText(texte)
        self._btn_etapes.setText(f"Étapes {fait}/{total}")
        self._btn_etapes.setToolTip(f"Afficher la liste des étapes ({texte})")
        self._maj_chapitres()

    def _maj_chapitres(self) -> None:
        """Rail (en-têtes « ✓/○ Chapitre x/y », chapitre courant seul déplié) et
        barre segmentée, recalculés d'après les états du moteur — la source de
        vérité — à chaque changement d'état ou d'étape."""
        affiches = {eid: self._etat_affiche(eid)
                    for chapitre, _entete in self._chapitres_liste for eid in chapitre.etape_ids}
        segments = segments_chapitres(
            [c for c, _e in self._chapitres_liste], affiches, self._etape_courante
        )
        for (chapitre, entete), seg in zip(self._chapitres_liste, segments):
            if entete is not None:
                complet = seg.fait == seg.total
                entete.setText(
                    f"{'✓' if complet else '○'}  {chapitre.titre}  ·  {seg.fait}/{seg.total}"
                )
                police = entete.font()
                police.setWeight(QFont.Bold if seg.courant else QFont.DemiBold)
                entete.setFont(police)
                couleur = (COLORS["success"] if complet
                           else COLORS["text_primary"] if seg.courant
                           else COLORS["text_secondary"])
                entete.setForeground(QBrush(QColor(couleur)))
            # Un chapitre sans en-tête (étapes d'avant le premier) reste déplié.
            for eid in chapitre.etape_ids:
                item = self._items.get(eid)
                if item is not None:
                    self._liste.setRowHidden(
                        self._liste.row(item), entete is not None and not seg.courant
                    )
        self._barre_progression.set_segments(
            [(s.titre, s.fait, s.total, s.courant) for s in segments]
        )

    # ======================================================================
    #                    SUDO & ACTIONS SPÉCIALES (UI)
    # ======================================================================
    def _demander_sudo(self, cible: str = "primaire") -> str | None:
        """Mot de passe sudo du serveur `cible`, une fois par cible et par session.

        Le moteur appelle ce callback avec la cible de l'étape (`"primaire"` ou,
        pour un parcours multi-serveurs, `"replica"`/`"distant"`…). Chaque serveur
        a son compte Ubuntu : réutiliser le mot de passe du primaire sur le
        réplica échouait (« sudo: Authentication failed »).

        Cas nominal (même compte Ubuntu) : le mot de passe **de connexion** EST
        le mot de passe sudo — s'il a été saisi dans la méthode de connexion, on
        le réutilise sans redemander (aucun secret nouveau). En connexion par
        clé, ce champ est vide : on demande alors une fois.
        """
        if self._sudo_pw_par_cible.get(cible) is not None:
            return self._sudo_pw_par_cible[cible]

        champ = self._in_pass if cible == "primaire" else getattr(self, "_in_second_pass", None)
        seed = champ.text() if champ is not None else ""
        if seed and seed != self._sudo_refuse_par_cible.get(cible):
            self._sudo_pw_par_cible[cible] = seed
            self._sudo_refuse_par_cible.pop(cible, None)
            return seed

        ou = "du second serveur" if cible != "primaire" else "du serveur principal"
        pw, ok = QInputDialog.getText(
            self,
            "Mot de passe sudo",
            f"Mot de passe sudo {ou} (pour les commandes sudo).\n"
            "Il reste en mémoire, n'est jamais écrit ni journalisé.",
            QLineEdit.Password,
        )
        if not ok:
            return None
        self._sudo_pw_par_cible[cible] = pw
        self._sudo_refuse_par_cible.pop(cible, None)
        return pw

    def _action_demo_locale(self, engine, etape):
        """Action spéciale de démonstration : affiche un message, puis réussit.

        Illustre le registre d'actions du moteur (brique 12). La brique 13 y
        branchera la vraie génération/poussée de clé SSH.
        """
        engine.emettre_sortie(
            etape.etape_id,
            "Action spéciale « demo_locale » exécutée sur le PC (aucune commande "
            "serveur). C'est ici que le parcours « Base saine » génère et teste la clé SSH.",
        )
        engine.marquer_reussie(etape.etape_id)

    # ------------------------------------ déclarer une sauvegarde (brique 47)
    def _action_declarer_backup(self, engine, etape, spec):
        """Déclare `spec` comme source de sauvegarde — effet 100 % LOCAL sur ce
        PC (`backup_sources.json` du profil actif), aucune commande serveur.

        Une seule méthode partagée par les 8 `action_id` `declarer_backup_*`
        (docker_apps.py, postgresql.py, catalogue.py) : `spec` varie, la
        logique non. Idempotente via `core.backup_sources.declarer_source` :
        une réinstallation, ou revisiter le parcours, n'écrase jamais une
        source que l'utilisateur a modifiée depuis la page Sauvegardes.
        `comptes=[]` : aucune des sources déclarées ici ne référence de
        compte pg_accounts (compte vide = rôle par défaut du conteneur).
        """
        try:
            ajoutee = backup_sources.declarer_source(self._config, [], spec)
        except Exception as exc:  # noqa: BLE001
            engine.marquer_echouee(etape.etape_id, f"Déclaration impossible : {exc}")
            return
        if ajoutee:
            engine.emettre_sortie(
                etape.etape_id,
                f"« {spec.libelle} » ajoutée : page Sauvegardes → Mes applications.",
            )
        else:
            engine.emettre_sortie(
                etape.etape_id,
                f"Source « {spec.libelle} » déjà déclarée — inchangée.",
            )
        engine.marquer_reussie(etape.etape_id)

    # ------------------------------------- brancher l'appli (06/12/2026)
    def _action_brancher_appli(self, engine, etape):
        """Recopie la connexion de ce parcours dans les Réglages, puis connecte.

        Base saine se termine sur un serveur prêt, que l'application connaît
        déjà (hôte, port, utilisateur, clé de la carte « Serveur Primaire ») :
        les faire retaper dans les Réglages était un piège pour un débutant.
        Effet LOCAL seulement (config), aucune commande serveur. En `--fake`,
        rien n'est écrit.

        Trois cas (relecture du 06/12/2026) :
          * Réglages vides ou déjà sur ce serveur → mis à jour (clé comprise,
            même vide : l'ancienne ne doit pas survivre), puis connexion ;
            rien n'est rouvert si tout est déjà identique et connecté ;
          * Réglages sur un AUTRE serveur → on propose de l'AJOUTER comme
            nouveau serveur, sans basculer : écraser l'autre gardait son
            adresse de secours, ses mots de passe en mémoire et son historique.
        """
        host = self._in_host.text().strip()
        user = self._in_user.text().strip()
        cle = (self._config.get("install_key_path") or "").strip()
        try:
            port = int(self._in_port.text().strip() or 22)
        except ValueError:
            port = 22
        if not host or not user:
            engine.marquer_echouee(
                etape.etape_id,
                "Hôte ou utilisateur vide dans la connexion des parcours : rien à recopier.")
            return
        if self._fake:
            engine.emettre_sortie(
                etape.etape_id,
                "Simulation : les Réglages ne sont pas modifiés.")
            engine.marquer_reussie(etape.etape_id)
            return
        actuel = hote_normalise(self._config.get("host"))
        secours = hote_normalise(self._config.get("alt_host"))
        cible = hote_normalise(host)

        if actuel and cible not in (actuel, secours):
            self._brancher_comme_nouveau_serveur(engine, etape, host, port, user, cle)
            return
        if actuel and cible == secours and cible != actuel:
            # Même machine, jointe par son adresse de secours : rien à changer.
            engine.emettre_sortie(
                etape.etape_id,
                "Les Réglages suivent déjà ce serveur (adresse de secours) : "
                "rien à changer.")
            engine.marquer_reussie(etape.etape_id)
            return

        try:
            port_actuel = int(self._config.get("port") or 22)
        except (TypeError, ValueError):
            port_actuel = 22
        identique = (
            actuel == cible
            and (self._config.get("user") or "").strip() == user
            and port_actuel == port
            and (self._config.get("key_path") or "").strip() == cle
        )
        if identique and self._services.ssh.is_connected():
            # « Tout exécuter » rejoue cette étape : ne pas couper la connexion
            # principale (et ses suivis en direct) pour rien.
            engine.emettre_sortie(
                etape.etape_id,
                "Les Réglages suivent déjà ce serveur : rien à changer.")
            engine.marquer_reussie(etape.etape_id)
            return
        if not actuel:
            # Premier serveur : aucune adresse de secours héritée.
            self._config.set("alt_host", "")
        self._config.set("host", host)
        self._config.set("port", port)
        self._config.set("user", user)
        # Toujours écrite, même vide : sinon la clé d'avant restait en place
        # alors que le message annonçait « sans clé ».
        self._config.set("key_path", cle)
        self._config.save()
        engine.emettre_sortie(
            etape.etape_id,
            f"Réglages : {user}@{host}:{port}"
            + (f", clé {cle}" if cle else ", sans clé (mot de passe demandé)") + ".")
        reconnecter = getattr(self._services, "reconnecter", None)
        if reconnecter is not None and reconnecter():
            engine.emettre_sortie(
                etape.etape_id, "Connexion principale en cours : le Tableau de "
                "bord va afficher ce serveur.")
        engine.marquer_reussie(etape.etape_id)

    def _brancher_comme_nouveau_serveur(self, engine, etape, host, port, user, cle):
        """Les Réglages suivent un autre serveur : proposer d'ajouter celui-ci."""
        actuel = (self._config.get("host") or "").strip()
        ajouter = getattr(self._services, "ajouter_serveur", None)
        reponse = QMessageBox.question(
            self, "Brancher l'application",
            f"L'application suit déjà le serveur « {actuel} ».\n\n"
            f"Ajouter « {host} » comme un nouveau serveur ? L'autre reste tel "
            "quel ; vous passerez de l'un à l'autre avec le sélecteur de "
            "serveur, en haut de la fenêtre.",
        )
        if reponse != QMessageBox.Yes or ajouter is None:
            engine.emettre_sortie(etape.etape_id, "Réglages laissés tels quels.")
            engine.marquer_reussie(etape.etape_id)
            return
        valeurs = {
            "host": host, "port": port, "user": user, "key_path": cle,
            # La connexion des parcours retrouvera ce serveur après la bascule
            # (pages recréées).
            "install_host": host, "install_port": port, "install_user": user,
            "install_key_path": cle,
        }
        try:
            nom = ajouter(valeurs)
        except (KeyError, ValueError) as exc:
            engine.marquer_echouee(etape.etape_id, f"Serveur non ajouté : {exc}")
            return
        engine.emettre_sortie(
            etape.etape_id,
            f"Serveur « {nom} » ajouté. Choisissez-le dans le sélecteur de serveur "
            "(en haut de la fenêtre) pour que le Tableau de bord le suive.")
        engine.marquer_reussie(etape.etape_id)

    def _action_reconnecter_appli(self, engine, etape):
        """Rouvre la connexion principale (groupes Unix relus à l'ouverture).

        Après `usermod -aG docker`, seules les NOUVELLES sessions SSH voient le
        groupe : sans reconnexion, le Tableau de bord reste vide. Ce geste se
        faisait à la main ; l'application le fait ici. Aucun effet si les
        Réglages n'ont pas encore de serveur (on le dit), ni s'ils suivent un
        AUTRE serveur que celui du parcours : le rouvrir ne servirait à rien et
        couperait ses suivis en direct.
        """
        if self._fake:
            engine.emettre_sortie(etape.etape_id, "Simulation : rien à rouvrir.")
            engine.marquer_reussie(etape.etape_id)
            return
        reconnecter = getattr(self._services, "reconnecter", None)
        reglages = (self._config.get("host") or "").strip()
        if reconnecter is None or not reglages:
            engine.emettre_sortie(
                etape.etape_id,
                "Aucun serveur dans les Réglages : terminez « Base saine » par son "
                "étape « Brancher l'application sur ce serveur », ou renseignez les "
                "Réglages, puis revenez ici.")
            engine.marquer_echouee(etape.etape_id, "")
            return
        cible = hote_normalise(self._in_host.text())
        if cible and cible not in (hote_normalise(reglages),
                                   hote_normalise(self._config.get("alt_host"))):
            engine.emettre_sortie(
                etape.etape_id,
                f"L'application suit un autre serveur (« {reglages} ») : rien à "
                "rouvrir pour celui-ci. Choisissez-le dans le sélecteur de serveur "
                "(en haut de la fenêtre) quand vous voudrez le suivre.")
            engine.marquer_reussie(etape.etape_id)
            return
        if reconnecter():
            engine.emettre_sortie(etape.etape_id, "Connexion principale rouverte.")
            engine.marquer_reussie(etape.etape_id)
        else:
            engine.marquer_echouee(
                etape.etape_id,
                "Reconnexion annulée : l'application est déconnectée. "
                "Reconnectez-la depuis l'Accueil.")

    # ------------------------------------------------------- clé SSH (brique 13)
    def _action_installer_cle_ssh(self, engine, etape):
        """Génère/pousse une clé SSH puis la teste par une VRAIE 2e connexion.

        Ordre anti-verrouillage (brique 13) : c'est le succès de cette 2e connexion
        par clé qui autorise moralement l'étape suivante (couper le mot de passe).
        La session courante reste ouverte pendant tout le test.

        En `--fake` : aucune écriture sur un vrai serveur ni dans le vrai `~/.ssh`
        (la clé va dans un dossier temporaire), la 2e connexion est simulée, et le
        marqueur d'état `cle_ok` est posé directement.
        """
        try:
            priv, pub = self._generer_ou_lire_cle()
        except Exception as exc:  # noqa: BLE001
            engine.marquer_echouee(etape.etape_id, f"Génération de la clé impossible : {exc}")
            return
        engine.emettre_sortie(etape.etape_id, f"Clé Ed25519 prête sur le PC : {priv}")

        # Le check de l'étape cherchera désormais CETTE clé (clé tout juste créée).
        engine.definir_jeton("__CLE_PC__", motif_cle_publique(pub))

        if self._fake:
            self._ssh.poser_marqueur("cle_ok")
            self._config.set("install_key_path", priv)
            engine.emettre_sortie(
                etape.etape_id,
                "Mode simulation : dépôt de la clé et seconde connexion simulés "
                "(succès). Aucune écriture sur un vrai serveur.",
            )
            engine.marquer_reussie(etape.etape_id)
            return

        # Réel : déposer la clé publique (fichiers de l'utilisateur → sans sudo),
        # la clé passant par stdin (input_data) — jamais en argument.
        self._cles_en_test[etape.etape_id] = priv
        depot = DEPOT_CLE_PC

        def apres_depot(res):
            if res.exit_code != 0:
                detail = (res.stderr or "").strip() or f"code {res.exit_code}"
                engine.marquer_echouee(etape.etape_id, f"Dépôt de la clé échoué : {detail}")
                return
            engine.emettre_sortie(etape.etape_id, "Clé déposée ; test d'une seconde connexion…")
            self._tester_cle_async(etape.etape_id, priv)

        engine.emettre_sortie(
            etape.etape_id,
            "Dépôt de la clé publique sur le serveur (elle arrive par l'entrée "
            f"standard, elle n'est donc pas dans la ligne ci-dessous) :\n$ {depot}",
        )
        self._ssh.run_async(depot, apres_depot, input_data=pub + "\n")

    def _dossier_cle_gestionnaire(self) -> Path:
        """Dossier des NOUVELLES clés : `~/.ssh/gestionnaire_serveur`, ou un
        dossier temporaire en `--fake` (jamais le vrai `~/.ssh` en simulation)."""
        return (
            Path(tempfile.gettempdir()) / "gestionnaire_serveur_cles"
            if self._fake
            else Path(dossier_cles_application())
        )

    def _chemin_cle_existante(self, nom: str, ancien: Path) -> str:
        """Clé `nom` déjà présente sur ce PC → son chemin, sinon "".

        Cherche le dossier neuf, puis `ancien` : l'emplacement des versions
        d'avant le 27/12/2026 (`~/.ssh` pour `id_gestionnaire`, `cles/` du
        programme pour `pgtunnel`). Une clé ancienne est réutilisée là où elle
        est, jamais déplacée : les profils citent son chemin. En `--fake`, seul
        le dossier temporaire compte."""
        dossiers = [self._dossier_cle_gestionnaire()]
        if not self._fake:
            dossiers.append(ancien)
        return cle_deja_presente(nom, [str(d) for d in dossiers])

    def _cle_privee_du_pc(self) -> str:
        """Chemin de la clé privée que CE PC utiliserait pour le parcours, sans
        rien créer → "" s'il n'en a pas.

        Même ordre que `_generer_ou_lire_cle` : la clé choisie dans la
        connexion si elle et son `.pub` existent, sinon `id_gestionnaire`."""
        choisie = self._in_key.text().strip()
        if choisie and os.path.isfile(choisie) and os.path.isfile(choisie + ".pub"):
            return choisie
        return self._chemin_cle_existante("id_gestionnaire", Path.home() / ".ssh")

    def _motif_cle_du_pc(self) -> str:
        """« type corps » de la clé publique de CE PC, ou "" (le moteur garde
        alors son défaut, qui ne correspond à aucune clé)."""
        return motif_cle_publique(lire_publique_existante(self._cle_privee_du_pc()))

    def _generer_ou_lire_cle(self) -> tuple[str, str]:
        """Retourne (chemin_clé_privée, clé_publique). Génère si absente.

        Le check de l'étape cherche le « type corps » de cette clé publique
        (jeton `__CLE_PC__`), pas son commentaire, commun à toutes les clés de
        l'application.
        """
        # BYO : si le bandeau pointe déjà une clé privée existante, on la réutilise.
        choisie = self._in_key.text().strip()
        if choisie and os.path.isfile(choisie):
            pub_path = choisie + ".pub"
            if os.path.isfile(pub_path):
                return choisie, Path(pub_path).read_text(encoding="utf-8").strip()

        # Une seule clé par PC, réutilisée pour chaque serveur : un second
        # serveur reçoit la même moitié publique, rien n'est recréé ni écrasé.
        chemin = (
            self._chemin_cle_existante("id_gestionnaire", Path.home() / ".ssh")
            or str(self._dossier_cle_gestionnaire() / "id_gestionnaire")
        )
        # La fabrication elle-même vit dans `core/cles_ssh` depuis la brique 33 :
        # la page Sécurité génère des paires aussi, et il ne doit y avoir qu'une
        # seule façon d'en créer une (Ed25519, 0600, jamais d'écrasement). Elle
        # crée aussi le dossier `~/.ssh/gestionnaire_serveur` avec ses droits.
        return generer_paire_ed25519(chemin, "gestionnaire-serveur", reutiliser=True)

    def _tester_cle_async(self, etape_id: str, priv: str):
        """Ouvre une seconde connexion authentifiée par la clé, hors thread UI."""
        host = self._in_host.text().strip()
        try:
            port = int(self._in_port.text().strip() or "22")
        except ValueError:
            port = 22
        user = self._in_user.text().strip() or "root"

        def work():
            ok, message = self._essai_connexion_cle(host, port, user, priv)
            self._resultat_cle.emit(etape_id, ok, message)

        QThreadPool.globalInstance().start(_Runnable(work))

    @staticmethod
    def _essai_connexion_cle(host, port, user, priv) -> tuple[bool, str]:
        """Tente une connexion paramiko par clé, dans un client jetable.

        Implémentation partagée avec la page Sécurité (brique 33) ; seul le
        message de succès est propre au parcours, où c'est la SECONDE connexion
        qui autorise l'étape suivante.
        """
        return essai_connexion_cle(
            host, port, user, priv,
            message_succes="Seconde connexion par clé réussie.",
        )

    # ------------------------------------- clé du compte de tunnel (parcours postgresql)
    def _action_installer_cle_tunnel(self, engine, etape):
        """Crée puis autorise la clé dédiée de ce PC sur le compte `pgtunnel`.

        La paire vit dans `~/.ssh/gestionnaire_serveur/pgtunnel` (ou dans
        `<dossier du programme>/cles/pgtunnel` si une version d'avant le
        27/12/2026 l'y a créée : elle y reste et sert toujours). Elle est créée
        au premier passage puis réutilisée, sans sélecteur de fichier et sans
        jamais écraser une clé privée existante. La privée reste sur ce PC ;
        seule la moitié publique est déposée sur le serveur.

        La ligne publique part en ARGUMENT, jamais sur stdin : `sudo -S` y attend
        son mot de passe (CLAUDE.md). Ce n'est pas un secret — une clé publique
        est faite pour être publiée.
        """
        chemin_attendu = self._chemin_cle_tunnel_client()
        existait = chemin_attendu.is_file()
        try:
            chemin_prive, texte = generer_paire_ed25519(
                str(chemin_attendu), NOM_CLE_TUNNEL_CLIENT, reutiliser=True
            )
        except (ErreurCles, OSError) as exc:
            message = f"Impossible de créer la clé dédiée {chemin_attendu} : {exc}"
            engine.marquer_echouee(etape.etape_id, message)
            if not self._fake:
                show_error(self, "Génération de la clé impossible", message)
            return

        # Le chemin est injecté dans une commande montrée à l'utilisateur. Les
        # slashs restent compris par OpenSSH sous Windows et évitent les `\` qui
        # seraient pénibles à recopier ; le gabarit PostgreSQL le met entre guillemets.
        chemin_prive_affiche = Path(chemin_prive).as_posix()

        def _memoriser_cle_essai():
            """Réinjecte la clé dédiée dans l'étape d'essai du tunnel (`-i …`).
            Seulement pour l'accès client (`cle_tunnel`) : la clé du réplica
            (`autoriser_cle_tunnel`) n'a rien à faire dans cette commande."""
            if etape.etape_id == "cle_tunnel":
                engine.definir_jeton("__CLE_TUNNEL_CLIENT__", chemin_prive_affiche)

        _options, type_cle, blob, _commentaire = decouper_ligne(texte.strip())
        ligne = f"{OPTIONS_CLE_TUNNEL} {type_cle} {blob} {NOM_CLE_TUNNEL_CLIENT}"

        if self._fake:
            self._ssh.poser_marqueur("tunnel_cle_ok")
            engine.emettre_sortie(
                etape.etape_id,
                "Mode simulation : dépôt de la clé restreinte simulé (succès).\n"
                f"Clé locale {'réutilisée' if existait else 'créée'} : {chemin_prive_affiche}\n"
                f"Ligne qui aurait été écrite : {ligne}",
            )
            _memoriser_cle_essai()
            engine.marquer_reussie(etape.etape_id)
            return

        depot = construire_depot_cle_tunnel(ligne)

        cmd, mdp = depot, None
        if (self._in_user.text().strip() or "root") != "root":
            mdp = self._demander_sudo("primaire")
            if mdp is None:
                engine.marquer_echouee(etape.etape_id, "Mot de passe sudo requis — clé non déposée.")
                return
            cmd = reecrire_sudo(depot)

        def apres(res):
            if res.exit_code != 0:
                detail = (res.stderr or "").strip() or f"code {res.exit_code}"
                engine.marquer_echouee(etape.etape_id, f"Dépôt de la clé échoué : {detail}")
                return
            engine.emettre_sortie(
                etape.etape_id,
                f"Clé locale {'réutilisée' if existait else 'créée'} : {chemin_prive_affiche}\n"
                f"Clé « {NOM_CLE_TUNNEL_CLIENT} » autorisée pour {COMPTE_TUNNEL}, restreinte à "
                f"127.0.0.1:5432. Pour la révoquer : supprimer sa ligne de "
                f"{CIBLE_CLE_TUNNEL}.",
            )
            _memoriser_cle_essai()
            engine.marquer_reussie(etape.etape_id)

        engine.emettre_sortie(
            etape.etape_id,
            f"Dépôt de la clé restreinte pour {COMPTE_TUNNEL} :\n$ {depot}",
        )
        self._ssh.run_async(cmd, apres, input_data=mdp)

    def _action_autoriser_cle_replica(self, engine, etape):
        """Autorise la clé du RÉPLICA sur le compte `pgtunnel` du primaire.

        À ne pas confondre avec `_action_installer_cle_tunnel` juste au-dessus,
        qui crée la clé d'un poste **client** dans le dossier `cles` du programme.
        Ici la clé vit sur le **second serveur**
        (`CLE_TUNNEL_REPLICA`, générée par l'étape précédente) : il faut la lire
        par SSH sur le réplica avant de la déposer sur le primaire — même motif
        que `_action_installer_compte_backup_distant` (brique 59), le moteur
        n'ayant aucun moyen de faire transiter une valeur d'une connexion à
        l'autre.

        Corrige l'incident du 29/08/2026 : l'étape réutilisait l'action du poste
        client, si bien qu'une clé du PC était autorisée à la place de celle du
        réplica. Le tunnel se faisait refuser indéfiniment, et sa boucle de
        reconnexion finissait par faire bannir l'adresse par fail2ban.
        """
        if self._fake:
            self._ssh.poser_marqueur("tunnel_cle_ok")
            engine.emettre_sortie(
                etape.etape_id,
                "Mode simulation : lecture de la clé sur le réplica et dépôt sur "
                "le primaire simulés (succès).",
            )
            engine.marquer_reussie(etape.etape_id)
            return

        if not self._second_connecte():
            engine.marquer_echouee(
                etape.etape_id,
                "Second serveur non connecté : impossible d'y lire la clé du tunnel. "
                "Connectez-le dans l'onglet « Second serveur », puis relancez.",
            )
            return

        # Lecture sur le RÉPLICA : la clé est dans un dossier root (700), donc sudo.
        cible_replica = self._cible_secondaire() or "second"
        lecture, mdp_lecture = f"sudo cat {CLE_TUNNEL_REPLICA}.pub", None
        if (self._in_second_user.text().strip() or "root") != "root":
            mdp_lecture = self._demander_sudo(cible_replica)
            if mdp_lecture is None:
                engine.marquer_echouee(
                    etape.etape_id, "Mot de passe sudo du réplica requis — clé non lue."
                )
                return
            lecture = reecrire_sudo(lecture)

        def apres_lecture(res):
            if res.exit_code != 0 or not (res.stdout or "").strip():
                detail = (res.stderr or "").strip() or "sortie vide"
                engine.marquer_echouee(
                    etape.etape_id,
                    f"Lecture de la clé publique impossible sur le réplica ({detail}). "
                    "L'étape « Générer la clé du tunnel » a-t-elle réussi ?",
                )
                return
            decoupe = decouper_ligne(res.stdout.strip())
            if decoupe is None:
                engine.marquer_echouee(
                    etape.etape_id, "Clé publique lue sur le réplica invalide."
                )
                return
            _options, type_cle, blob, _commentaire = decoupe
            self._deposer_cle_replica(engine, etape, f"{OPTIONS_CLE_TUNNEL} {type_cle} {blob} pg-replica-tunnel")

        engine.emettre_sortie(
            etape.etape_id, f"Lecture de la clé du tunnel sur le réplica ({CLE_TUNNEL_REPLICA}.pub)…"
        )
        self._ssh_second.run_async(lecture, apres_lecture, input_data=mdp_lecture)

    def _deposer_cle_replica(self, engine, etape, ligne: str) -> None:
        """Second temps de `_action_autoriser_cle_replica` : dépôt sur le PRIMAIRE."""
        depot = construire_depot_cle_tunnel(ligne)

        cmd, mdp = depot, None
        if (self._in_user.text().strip() or "root") != "root":
            mdp = self._demander_sudo("primaire")
            if mdp is None:
                engine.marquer_echouee(
                    etape.etape_id, "Mot de passe sudo du primaire requis — clé non déposée."
                )
                return
            cmd = reecrire_sudo(depot)

        def apres(res):
            if res.exit_code != 0:
                detail = (res.stderr or "").strip() or f"code {res.exit_code}"
                engine.marquer_echouee(etape.etape_id, f"Dépôt de la clé échoué : {detail}")
                return
            engine.emettre_sortie(
                etape.etape_id,
                f"Clé du réplica autorisée pour {COMPTE_TUNNEL} sur le primaire, "
                f"restreinte à 127.0.0.1:5432. Pour la révoquer : supprimer sa ligne "
                f"de {CIBLE_CLE_TUNNEL}.",
            )
            engine.marquer_reussie(etape.etape_id)

        engine.emettre_sortie(
            etape.etape_id, f"Dépôt de la clé du réplica sur le primaire :\n$ {depot}"
        )
        self._ssh.run_async(cmd, apres, input_data=mdp)

    # ---------------------- réplication vers un second serveur (brique 59)
    def _action_choisir_dossier_backup_distant(self, engine, etape):
        """Demande où B recevra les sauvegardes et mémorise le choix localement."""
        actuel = str(
            self._config.get("backup_remote_dir") or DOSSIER_DISTANT_DEFAUT
        ).strip()
        question = (
            "Dossier qui recevra les sauvegardes sur le second serveur.\n"
            "Si vous ne savez pas quoi choisir, laissez la valeur proposée."
        )
        try:
            normaliser_dossier_distant(actuel)
        except ValueError:
            # Valeur d'une installation antérieure, acceptée par l'ancienne règle
            # (espaces, accents…) : on dit ce que devient l'existant.
            question = f"{EXPLICATION_DOSSIER_DISTANT_REFUSE}\n\n{question}"
        while True:
            # « Parcourir le serveur… » sur la connexion au SECOND serveur
            # (22/12/2026) ; grisé tant qu'il n'est pas connecté. Règle :
            # core/chemins_serveur.py, usage RECEPTION_SECOND.
            dossier = demander_emplacement(
                self,
                "Destination sur le second serveur",
                question,
                actuel or DOSSIER_DISTANT_DEFAUT,
                usage=chemins_serveur.RECEPTION_SECOND,
                ssh=lambda: getattr(self, "_ssh_second", None),
                raccourcis=[("/srv", "/srv"), ("/mnt", "/mnt"), ("/opt", "/opt")],
            )
            ok = dossier is not None
            if not ok:
                engine.marquer_echouee(
                    etape.etape_id, "Choix du dossier annulé — aucun réglage modifié."
                )
                return
            try:
                dossier = normaliser_dossier_distant(dossier)
            except ValueError as exc:
                show_error(self, "Dossier distant invalide", str(exc))
                actuel = dossier
                continue
            break

        self._config.set("backup_remote_dir", dossier)
        engine.emettre_sortie(
            etape.etape_id,
            f"Les sauvegardes seront reçues dans {dossier} sur le second serveur.",
        )
        engine.marquer_reussie(etape.etape_id)

    def _action_choisir_retention_backup_distant(self, engine, etape):
        """Règle purement locale (`backup_remote_retention_jours`), comme le
        choix du dossier ci-dessus : aucune commande serveur ici, la valeur
        n'est pipeline vers B qu'à la (re)création du compte restreint
        (`_apres_lecture_chemin_cle_distant`, qui la relit à chaque exécution).

        Rejouer cette seule étape puis « Créer le compte restreint » suffit à
        changer la rétention plus tard : `crontab -u … -` REMPLACE tout le
        crontab du compte à chaque passage, il n'y a donc jamais deux lignes de
        purge concurrentes ni de résidu de l'ancienne valeur.
        """
        actuel = int(self._config.get("backup_remote_retention_jours") or 30)
        jours, ok = QInputDialog.getInt(
            self,
            "Durée de conservation sur le second serveur",
            "Nombre de jours de sauvegardes à garder sur le second serveur avant "
            "suppression automatique.\nIndépendant de la rétention locale (page "
            "Sauvegardes → Où vont les copies) : un petit conteneur sauvegardé "
            "quotidiennement peut se contenter de quelques jours ici.",
            actuel,
            1,
            3650,
        )
        if not ok:
            engine.marquer_echouee(
                etape.etape_id, "Choix de la durée de conservation annulé — aucun réglage modifié."
            )
            return
        self._config.set("backup_remote_retention_jours", jours)
        engine.emettre_sortie(
            etape.etape_id,
            f"Les sauvegardes reçues sur le second serveur seront conservées {jours} jour(s).",
        )
        # Compte déjà créé avec une autre durée : la purge de B ne change
        # qu'en rejouant la création du compte.
        rappel = phrase_retention_a_reposer(self._config)
        if rappel:
            engine.emettre_sortie(etape.etape_id, rappel)
        engine.marquer_reussie(etape.etape_id)

    def _action_choisir_adresse_backup_distant(self, engine, etape):
        """Choisit l'adresse de B joignable depuis A, distincte de la connexion UI."""
        hote_connexion = self._in_second_host.text().strip()
        port_connexion = self._port_second_ou_defaut()

        if hote_connexion_est_local(hote_connexion):
            deja = str(self._config.get("backup_remote_host") or "").strip()
            if hote_connexion_est_local(deja):
                deja = ""
            while True:
                hote, ok = QInputDialog.getText(
                    self,
                    "Adresse publique du second serveur",
                    "Le second serveur est connecté ici par une adresse locale.\n"
                    "Indiquez l'adresse publique ou le nom de domaine que le serveur "
                    "principal devra utiliser.",
                    QLineEdit.Normal,
                    deja,
                )
                if not ok:
                    engine.marquer_echouee(
                        etape.etape_id, "Choix de l'adresse publique annulé."
                    )
                    return
                try:
                    hote = normaliser_hote_distant(hote)
                except ValueError as exc:
                    show_error(self, "Adresse distante invalide", str(exc))
                    deja = hote
                    continue
                break

            try:
                port_actuel = int(self._config.get("backup_remote_port") or port_connexion)
            except (TypeError, ValueError):
                port_actuel = port_connexion
            port, ok = QInputDialog.getInt(
                self,
                "Port SSH public",
                "Port SSH accessible depuis Internet (celui redirigé par votre box) :",
                port_actuel,
                1,
                65535,
            )
            if not ok:
                engine.marquer_echouee(
                    etape.etape_id, "Choix du port public annulé — aucun réglage modifié."
                )
                return
        else:
            try:
                hote = normaliser_hote_distant(hote_connexion)
            except ValueError as exc:
                engine.marquer_echouee(etape.etape_id, f"Adresse distante invalide : {exc}")
                return
            port = port_connexion

        self._config.set("backup_remote_host", hote)
        self._config.set("backup_remote_port", port)
        engine.emettre_sortie(
            etape.etape_id,
            f"Le serveur principal enverra les sauvegardes vers {hote}:{port}.",
        )
        engine.marquer_reussie(etape.etape_id)

    def _action_installer_compte_backup_distant(self, engine, etape):
        """Lit la clé PUBLIQUE générée sur A puis crée le compte restreint sur B.

        Contrairement à `_action_installer_cle_tunnel` (qui lit une clé PRÉSENTE
        sur ce PC Windows), la clé ici vit sur le serveur primaire (étape
        `cle_locale` du parcours) : il faut la lire par SSH avant de l'injecter
        dans le script exécuté sur le second serveur — d'où une action spéciale
        plutôt qu'une étape `commandes` ordinaire, qui n'a aucun moyen de faire
        transiter une valeur d'une connexion SSH à l'autre.
        """
        if not str(self._config.get("backup_remote_host") or "").strip():
            engine.marquer_echouee(
                etape.etape_id,
                "Adresse de sauvegarde manquante — relancez l'étape précédente.",
            )
            return

        if self._fake:
            self._ssh.poser_marqueur("cle_locale_ok")
            service_b = getattr(self, "_ssh_second", None) or self._ssh
            service_b.poser_marqueur("compte_distant_ok")
            # La clé vit sur le compte SSH du PRIMAIRE (pas sur backupdrop).
            self._config.set(
                "backup_remote_key_path", "/home/admin/.backup-distant/id_backup"
            )
            self._config.set(
                "backup_remote_dir",
                normaliser_dossier_distant(self._config.get("backup_remote_dir")),
            )
            engine.emettre_sortie(
                etape.etape_id,
                "Mode simulation : lecture de la clé sur le primaire, création "
                "du compte restreint et mémorisation de l'identité du second "
                "serveur simulées (succès).",
            )
            engine.marquer_reussie(etape.etape_id)
            return

        if not self._second_connecte():
            engine.marquer_echouee(etape.etape_id, "Second serveur non connecté.")
            return

        def apres_lecture_pub(res):
            if res.exit_code != 0 or not (res.stdout or "").strip():
                detail = (res.stderr or "").strip() or "sortie vide"
                engine.marquer_echouee(
                    etape.etape_id,
                    f"Lecture de la clé publique impossible sur le primaire ({detail}).",
                )
                return
            cle_pub = res.stdout.strip()
            self._ssh.run_async(
                f"readlink -f {CHEMIN_CLE}",
                lambda res2: self._apres_lecture_chemin_cle_distant(engine, etape, cle_pub, res2),
            )

        engine.emettre_sortie(etape.etape_id, "Lecture de la clé publique sur le primaire…")
        self._ssh.run_async(f"cat {CHEMIN_CLE}.pub", apres_lecture_pub)

    def _apercu_compte_backup_distant(self, etape, rappel) -> None:
        """Aperçu de `_action_installer_compte_backup_distant` pour la fenêtre
        de confirmation : relit la clé PUBLIQUE et son chemin sur le primaire
        (lectures seules, comme l'action le fera), puis rappelle avec les
        commandes exactes (`core/apercu_speciales.py`)."""
        if not str(self._config.get("backup_remote_host") or "").strip():
            rappel(ap.formater([], (
                "Adresse de sauvegarde manquante : l'étape s'arrêtera sans rien "
                "envoyer. Relancez l'étape précédente.",)))
            return
        compte = str(self._config.get("backup_remote_user") or UTILISATEUR_DISTANT_DEFAUT)
        jours = int(self._config.get("backup_remote_retention_jours") or 30)
        try:
            dossier = normaliser_dossier_distant(self._config.get("backup_remote_dir"))
        except ValueError as exc:
            rappel(ap.formater([], (f"Dossier distant refusé ({exc}) : l'étape "
                                    "s'arrêtera sans rien modifier.",)))
            return

        def fabriquer(cle_pub: str, chemin_resolu: str) -> str:
            decoupe = decouper_ligne(cle_pub.strip()) if cle_pub.strip() else None
            ligne = f"{decoupe[1]} {decoupe[2]} backup-distant" if decoupe else None
            try:
                return ap.apercu_compte_backup_distant(
                    CHEMIN_CLE, ligne, chemin_resolu.strip() or None, compte, dossier, jours)
            except ValueError as exc:
                return ap.formater([], (f"Compte restreint impossible à préparer ({exc}) : "
                                        "l'étape s'arrêtera sans rien modifier.",))

        if self._fake:
            rappel(f"# {ap.NOTE_SIMULATION}\n"
                   + fabriquer(ap.CLE_EXEMPLE_ED25519, "/home/admin/.backup-distant/id_backup"))
            return

        def apres_pub(res):
            cle_pub = res.stdout if res.exit_code == 0 else ""
            self._ssh.run_async(
                f"readlink -f {CHEMIN_CLE}",
                lambda res2: ap.rappeler(rappel, lambda: fabriquer(
                    cle_pub, res2.stdout if res2.exit_code == 0 else "")),
                timeout=ap.DELAI_LECTURE_APERCU,
            )

        self._ssh.run_async(f"cat {CHEMIN_CLE}.pub", apres_pub, timeout=ap.DELAI_LECTURE_APERCU)

    # ------------------------------------------------------------------
    # Aperçus des étapes spéciales (fenêtre de confirmation, 31/12/2026).
    # Table : `ap.APERCUS_PAGE`. Chaque aperçu reprend les commandes de son
    # action (mêmes fonctions, mêmes constantes) sans rien écrire nulle part.
    # ------------------------------------------------------------------
    def _rappel_apercu(self, rappel, texte: str) -> None:
        """Ajoute la mention du mode simulation, puis rappelle."""
        rappel((f"# {ap.NOTE_SIMULATION}\n" if self._fake else "") + texte)

    def _apercu_installer_cle_ssh(self, etape, rappel) -> None:
        priv = self._cle_privee_du_pc()
        notes = []
        if priv:
            entree = f"clé publique de ce PC ({Path(priv).as_posix()}.pub)"
        else:
            entree = "clé publique de ce PC, créée au lancement"
            notes.append("Ce PC n'a pas encore de clé : elle sera créée sur ce PC, "
                         f"dans {self._dossier_cle_gestionnaire().as_posix()}.")
        notes.append("Ensuite, une seconde connexion depuis ce PC vérifie que la clé "
                     "ouvre bien le serveur (aucune autre commande).")
        self._rappel_apercu(rappel, ap.formater(
            [ap.Envoi(ap.SERVEUR, DEPOT_CLE_PC, entree=entree)], tuple(notes)))

    def _apercu_poser_cle_dropbear(self, etape, rappel) -> None:
        priv = (self._config.get("install_key_path") or "").strip()
        pub_path = priv + ".pub" if priv else ""
        if not priv or not os.path.isfile(pub_path):
            self._rappel_apercu(rappel, ap.formater([], (
                "Aucune clé SSH connue sur ce PC : l'étape s'arrêtera sans rien "
                "envoyer. Réalisez d'abord « Installer une clé SSH ».",)))
            return
        pub = Path(pub_path).read_text(encoding="utf-8").strip()
        self._rappel_apercu(rappel, ap.formater(
            [ap.Envoi(ap.SERVEUR, construire_depot_cle_dropbear(pub))]))

    def _chemin_cle_tunnel_client(self) -> Path:
        """Clé dédiée du tunnel PostgreSQL de ce PC (existante, sinon celle à créer)."""
        return Path(
            self._chemin_cle_existante(NOM_CLE_TUNNEL_CLIENT, Path(dossier_donnees()) / "cles")
            or self._dossier_cle_gestionnaire() / NOM_CLE_TUNNEL_CLIENT
        )

    def _apercu_installer_cle_tunnel(self, etape, rappel) -> None:
        chemin = self._chemin_cle_tunnel_client()
        decoupe = decouper_ligne(lire_publique_existante(str(chemin)) or "") if chemin.is_file() else None
        notes = ()
        if decoupe:
            _options, type_cle, blob, _commentaire = decoupe
            cle = f"{type_cle} {blob}"
        else:
            cle = "‹clé publique créée sur ce PC›"
            notes = (f"La clé dédiée sera d'abord créée sur ce PC ({chemin.as_posix()}) ; "
                     "sa partie publique prendra la place de ‹ › ci-dessous.",)
        ligne = f"{OPTIONS_CLE_TUNNEL} {cle} {NOM_CLE_TUNNEL_CLIENT}"
        self._rappel_apercu(rappel, ap.formater(
            [ap.Envoi(ap.PRINCIPAL, construire_depot_cle_tunnel(ligne))], notes))

    def _apercu_autoriser_cle_replica(self, etape, rappel) -> None:
        # La clé du réplica n'est lisible qu'avec sudo : elle n'est pas relue
        # avant la fenêtre (une lecture automatique ne demande rien).
        ligne = f"{OPTIONS_CLE_TUNNEL} ‹clé publique lue sur le réplica› pg-replica-tunnel"
        self._rappel_apercu(rappel, ap.formater([
            ap.Envoi(ap.SECOND, f"sudo cat {CLE_TUNNEL_REPLICA}.pub"),
            ap.Envoi(ap.PRINCIPAL, construire_depot_cle_tunnel(ligne)),
        ], ("La clé lue sur le second serveur (le réplica) prendra la place de ‹ › "
            "ci-dessous.",)))

    def _apercu_verifier_liaison_backup_distant(self, etape, rappel) -> None:
        _cible, script = self._script_test_liaison_distante()
        if script is None and self._fake:
            # L'action simulée réussit sans réglages : on ne prédit pas d'arrêt.
            self._rappel_apercu(rappel, ap.formater([], (
                "Liaison non configurée dans cette simulation : le test sera simulé.",)))
            return
        if script is None:
            self._rappel_apercu(rappel, ap.formater([], (
                "Liaison non configurée : l'étape s'arrêtera sans rien envoyer.",)))
            return
        self._rappel_apercu(rappel, ap.formater(
            [ap.Envoi(ap.PRINCIPAL, script)],
            ("Un petit fichier de test (la date du jour) est créé sur le principal, "
             "envoyé au second serveur par rsync, puis effacé du principal.",)))

    def _apercu_generer_moniteurs_kuma(self, etape, rappel) -> None:
        """Relit l'inventaire Docker (lecture seule, sans sudo), comme l'action,
        pour montrer le script exact. Le jeton Push, tiré au sort au lancement,
        est remplacé par une mention."""
        stacks_dir = str(self._config.get("stacks_dir") or "/opt/stacks").rstrip("/")
        dossier = f"{stacks_dir}/autokuma/monitors"
        host_lan = getattr(self._ssh, "ip_lan", "") or self._in_host.text().strip()
        lecture = ap.Envoi(ap.SERVEUR, "docker ps -a --no-trunc --format '{{json .}}'")
        if not host_lan:
            self._rappel_apercu(rappel, ap.formater([lecture], (
                "Adresse du serveur inconnue : l'étape s'arrêtera après cette lecture.",)))
            return
        moteur = self._engine

        def fabriquer(res) -> str:
            if res.exit_code != 0:
                return ap.formater([lecture], (
                    "Inventaire Docker illisible : l'étape s'arrêtera après cette lecture.",))
            fichiers = kuma.moniteurs_depuis_conteneurs(parse_docker_ps(res.stdout), hote=host_lan)
            jeton = "JETON_TIRE_AU_SORT_AU_LANCEMENT"
            notes = [f"{len(fichiers)} moniteur(s) HTTP, un par conteneur qui publie un port."]
            if kuma.url_push(self._config) is None:
                fichiers["sauvegarde.json"] = kuma.moniteur_push("Sauvegarde automatique", jeton)
                notes.append(f"Premier passage : moniteur « Sauvegarde automatique » en plus, "
                             f"{jeton} sera remplacé par un jeton tiré au sort.")
            return ap.formater(
                [lecture, ap.Envoi(ap.SERVEUR, kuma.build_ecriture_moniteurs_cmd(dossier, fichiers))],
                tuple(notes))

        def apres_ps(res):
            if moteur is not self._engine:
                rappel(None)
                return
            # `ap.rappeler` : une sortie inattendue donne une fenêtre sans
            # aperçu, jamais une page qui attend pour rien.
            ap.rappeler(lambda texte: rappel(None) if texte is None
                        else self._rappel_apercu(rappel, texte),
                        lambda: fabriquer(res))

        self._ssh.run_async(lecture.commande, apres_ps, timeout=ap.DELAI_LECTURE_APERCU)

    def _port_second_ou_defaut(self) -> int:
        try:
            return int(self._in_second_port.text().strip() or "22")
        except ValueError:
            return 22

    def _apres_lecture_chemin_cle_distant(self, engine, etape, cle_pub, res):
        if res.exit_code != 0 or not (res.stdout or "").strip():
            engine.marquer_echouee(
                etape.etape_id, "Résolution du chemin de la clé impossible sur le primaire."
            )
            return
        chemin_cle = res.stdout.strip()
        self._config.set("backup_remote_key_path", chemin_cle)
        engine.emettre_sortie(etape.etape_id, f"Clé privée sur le primaire : {chemin_cle}")

        decoupe = decouper_ligne(cle_pub)
        if decoupe is None:
            engine.marquer_echouee(etape.etape_id, "Clé publique lue sur le primaire invalide.")
            return
        _options, type_cle, blob, _commentaire = decoupe
        ligne_cle = f"{type_cle} {blob} backup-distant"

        compte = str(self._config.get("backup_remote_user") or UTILISATEUR_DISTANT_DEFAUT)
        try:
            dossier = normaliser_dossier_distant(self._config.get("backup_remote_dir"))
        except ValueError as exc:
            engine.marquer_echouee(
                etape.etape_id,
                f"Dossier distant refusé : {exc}\n{EXPLICATION_DOSSIER_DISTANT_REFUSE}",
            )
            return
        jours = int(self._config.get("backup_remote_retention_jours") or 30)
        script = construire_script_compte_distant(compte, dossier, ligne_cle, jours)

        cmd, mdp = script, None
        if (self._in_second_user.text().strip() or "root") != "root":
            # Le script tourne sur le SECOND serveur : c'est SON mot de passe sudo
            # qu'il faut, pas celui du primaire (même méprise que l'incident du
            # 29/08/2026 sur le réplica PostgreSQL).
            mdp = self._demander_sudo(self._cible_secondaire() or "second")
            if mdp is None:
                engine.marquer_echouee(etape.etape_id, "Mot de passe sudo requis — compte non créé.")
                return
            cmd = reecrire_sudo(script)

        def apres(res3):
            if res3.exit_code != 0:
                detail = (res3.stderr or "").strip() or f"code {res3.exit_code}"
                engine.marquer_echouee(etape.etape_id, f"Création du compte échouée : {detail}")
                return
            # La purge posée sur B suit désormais cette durée (voir
            # `backup_distant._retention`).
            self._config.set("backup_remote_retention_posee", jours)
            engine.emettre_sortie(
                etape.etape_id,
                f"Compte « {compte} » créé sur le second serveur, restreint à rsync "
                f"vers {dossier}. Rétention posée : {jours} jours (indépendante du primaire), "
                "les 3 copies les plus récentes de chaque source étant toujours gardées.",
            )
            if MARQUEUR_RRSYNC_ANCIEN in (res3.stdout or ""):
                # rrsync trop ancien pour `-no-del` : la liaison marche, mais
                # une clé volée sur le primaire pourrait effacer ce qui est reçu.
                engine.emettre_sortie(
                    etape.etape_id,
                    "Attention : la version de rsync du second serveur est trop "
                    "ancienne pour interdire les suppressions. La copie fonctionne, "
                    "mais une clé volée sur le serveur principal pourrait effacer les "
                    "sauvegardes reçues. Mettez rsync à jour sur le second serveur, "
                    "puis rejouez cette étape.",
                )
            # Le compte est prêt : il reste à faire connaître au primaire
            # l'identité (clé d'hôte) du second serveur.
            self._memoriser_identite_second(engine, etape, chemin_cle)

        engine.emettre_sortie(etape.etape_id, "Création du compte restreint sur le second serveur…")
        self._ssh_second.run_async(cmd, apres, input_data=mdp)

    def _memoriser_identite_second(self, engine, etape, chemin_cle):
        """Épingle la clé d'hôte du second serveur dans le known_hosts DÉDIÉ
        de la réplication, sur le primaire (voir `core/backup_distant.py`).

        Les clés sont lues par la connexion de l'APPLI au second serveur, dont
        l'identité est déjà vérifiée par l'appli : le primaire n'a donc plus à
        faire confiance à ce qu'il reçoit à sa première connexion, et un
        ancien `~/.ssh/known_hosts` (serveur réinstallé) n'intervient plus.
        Rejouer l'étape remplace simplement le fichier : c'est le geste prévu
        quand le second serveur a été réinstallé.
        """

        def apres_lecture(res):
            cles = lire_cles_hote(res.stdout if res.exit_code == 0 else "")
            if not cles:
                engine.marquer_echouee(
                    etape.etape_id,
                    "Impossible de lire l'identité SSH du second serveur "
                    "(/etc/ssh/ssh_host_*_key.pub). Le compte est créé, mais la "
                    "liaison ne pourra pas être vérifiée sans elle.",
                )
                return

            def apres_ecriture(res2):
                if res2.exit_code != 0:
                    detail = (res2.stderr or "").strip() or f"code {res2.exit_code}"
                    engine.marquer_echouee(
                        etape.etape_id,
                        "Impossible d'enregistrer l'identité du second serveur sur "
                        f"le serveur principal ({detail}).",
                    )
                    return
                empreintes = ", ".join(
                    f"{type_cle} {empreinte_sha256(blob)}" for type_cle, blob in cles
                )
                engine.emettre_sortie(
                    etape.etape_id,
                    "Identité du second serveur mémorisée sur le serveur principal "
                    f"({empreintes}).",
                )
                engine.marquer_reussie(etape.etape_id)

            self._ssh.run_async(
                build_ecrire_known_hosts_cmd(chemin_cle),
                apres_ecriture,
                input_data=contenu_known_hosts(cles),
            )

        engine.emettre_sortie(
            etape.etape_id, "Lecture de l'identité SSH du second serveur…"
        )
        self._ssh_second.run_async(CMD_LIRE_CLES_HOTE, apres_lecture)

    def _script_test_liaison_distante(self):
        """(cible, script) du test de liaison rsync, ou (cible, None) si la
        liaison n'est pas configurée. Partagé par l'action et l'aperçu de sa
        fenêtre de confirmation : les deux montrent le même script."""
        cible = CibleDistante(
            host=str(self._config.get("backup_remote_host") or ""),
            port=int(self._config.get("backup_remote_port") or 22),
            user=str(self._config.get("backup_remote_user") or UTILISATEUR_DISTANT_DEFAUT),
            dir=str(self._config.get("backup_remote_dir") or DOSSIER_DISTANT_DEFAUT),
            key_path=str(self._config.get("backup_remote_key_path") or ""),
            retention_jours=int(self._config.get("backup_remote_retention_jours") or 30),
        )
        if not cible.host or not cible.key_path:
            return cible, None
        # `build_push_cmd` passe la source par `shlex.quote` : un `~` littéral
        # (non développé entre guillemets, CLAUDE.md) casserait le test. On
        # part donc du chemin de clé, déjà résolu en ABSOLU par `readlink -f`
        # à l'étape précédente, plutôt que d'écrire un nouveau `~/...`.
        dossier_test = cible.key_path.rsplit("/", 1)[0] + "/" + DOSSIER_TEST_LIAISON
        # Identité du second serveur vérifiée (StrictHostKeyChecking=yes, comme
        # tout envoi) : le known_hosts dédié vient d'être écrit à l'étape
        # précédente, aucune clé n'est apprise à la volée.
        push_cmd = build_push_cmd(cible, [dossier_test])
        d = shlex.quote(dossier_test)
        # Nom horodaté : avec `rrsync -no-overwrite`, un `test.txt` déjà reçu
        # serait ignoré et l'écriture ne serait plus vraiment testée. Sur le
        # second serveur, la rétention n'en garde que les 3 plus récents ;
        # « Voir le contenu » et « Récupérer » ignorent ce dossier.
        # Pas de `rm -r` (interdit, CLAUDE.md) : un seul fichier connu, puis
        # `rmdir` du dossier vide. Le ménage se fait même si l'envoi échoue,
        # et le code de rsync est conservé pour le diagnostic.
        script = (
            f'mkdir -p {d} && f={d}/"test-$(date +%Y%m%d-%H%M%S).txt" && '
            f'date > "$f" && {{ {push_cmd}; code=$?; '
            f'rm -f "$f"; rmdir {d} 2>/dev/null; exit $code; }}'
        )
        return cible, script

    def _action_verifier_liaison_backup_distant(self, engine, etape):
        """Rejoue `build_push_cmd` avec un fichier de test, depuis le primaire.

        `rsync` s'y connecte lui-même comme un client : pas besoin de rouvrir de
        connexion vers le second serveur pour vérifier — exactement ce que fera
        le script cron. `type="speciale"` (et non `"commandes"`) pour la même
        raison que l'étape précédente : la commande dépend de réglages connus
        seulement à l'exécution (`backup_remote_*`), que le système de jetons
        `__X__` du moteur — volontairement fermé, il ne connaît aucun parcours
        en particulier — ne peut pas fournir.
        """
        if self._fake:
            self._ssh.poser_marqueur("liaison_distante_ok")
            engine.emettre_sortie(
                etape.etape_id, "Mode simulation : test de la liaison simulé (succès)."
            )
            engine.marquer_reussie(etape.etape_id)
            return

        cible, script = self._script_test_liaison_distante()
        if script is None:
            engine.marquer_echouee(
                etape.etape_id,
                "Liaison non configurée (étape précédente non terminée) — rien à tester.",
            )
            return


        def apres(res):
            if res.exit_code != 0:
                brut = (res.stderr or "").strip() or (res.stdout or "").strip()
                # Message rédigé si le cas est connu (identité changée, clé
                # refusée, port fermé…) ; sinon la sortie brute de rsync.
                detail = expliquer_echec_ssh(brut, cible) or brut or f"code {res.exit_code}"
                engine.marquer_echouee(etape.etape_id, f"Liaison échouée : {detail}")
                return
            engine.emettre_sortie(
                etape.etape_id,
                f"Poussée d'un fichier de test réussie vers {cible.user}@{cible.host}:{cible.dir}.",
            )
            engine.marquer_reussie(etape.etape_id)

        engine.emettre_sortie(etape.etape_id, "Envoi d'un fichier de test vers le second serveur…")
        self._ssh.run_async(script, apres, timeout=60)

    def _action_activer_backup_distant(self, engine, etape):
        """Bascule LOCALE pure (`backup_remote_enabled`) : aucune commande serveur.

        Même famille que `_action_declarer_backup` : un effet uniquement sur ce
        PC, qui fait entrer le bloc de push dans le script généré par
        `modules/planificateur.py` et dans le bouton « Pousser maintenant » de
        `modules/disque.py`.
        """
        self._config.set("backup_remote_enabled", True)
        engine.emettre_sortie(
            etape.etape_id,
            "Réplication hors-site activée : le bouton « Pousser maintenant » "
            "réplique désormais vers le second serveur.",
        )
        # Le script de nuit est figé à son installation : il n'enverra rien
        # tant que la planification n'a pas été réinstallée (page Sauvegardes
        # auto, qui le signale aussi dans son bandeau).
        engine.emettre_sortie(
            etape.etape_id,
            "Pour que la sauvegarde automatique envoie aussi sa copie, ouvrez la "
            "page Sauvegardes → Planning et cliquez sur « Installer / mettre à jour la "
            "planification ».",
        )
        engine.marquer_reussie(etape.etape_id)

    # --------------------------------------------------------- SSO Authelia
    def _action_installer_authelia(self, engine, etape):
        """Installe une recette bornée sans jamais mettre un secret dans argv.

        Les fichiers transitent par stdin vers un dossier temporaire appartenant
        au compte SSH. Ils sont validés là, puis une unique opération sudo les
        installe dans le dossier définitif. Une installation étrangère est
        toujours laissée intacte.
        """
        if self._fake:
            self._ssh.poser_marqueur("authelia_ok")
            backup_sources.declarer_source(self._config, [], SPEC_BACKUP_AUTHELIA)
            engine.emettre_sortie(
                etape.etape_id,
                "Mode simulation : installation et validation d'Authelia simulées.",
            )
            engine.marquer_reussie(etape.etape_id)
            return

        stacks = str(self._config.get("stacks_dir") or "/opt/stacks").rstrip("/")
        cible = f"{stacks}/authelia"
        npm = f"{stacks}/npm"
        q_cible = shlex.quote(cible)
        q_npm = shlex.quote(npm)
        preflight = (
            "docker info >/dev/null 2>&1 && "
            "docker network inspect coffre >/dev/null 2>&1 && "
            "docker inspect nginx-proxy-manager >/dev/null 2>&1 && "
            f"test -d {q_npm}/data"
        )

        def apres_preflight(res):
            if res.exit_code != 0:
                engine.marquer_echouee(
                    etape.etape_id,
                    "Prérequis absent : Docker, la famille de réseau coffre et la stack NPM "
                    "doivent être installés avant Authelia.",
                )
                return
            statut = (
                f"if [ -e {q_cible} ]; then "
                f"if [ -f {q_cible}/{authelia.MARQUEUR_OPPELA} ]; then "
                "printf GERE; else printf INCONNU; fi; else printf ABSENT; fi"
            )
            self._ssh.run_async(statut, apres_statut)

        def apres_statut(res):
            etat = (res.stdout or "").strip()
            if res.exit_code != 0:
                engine.marquer_echouee(etape.etape_id, "Impossible d'examiner le dossier Authelia.")
                return
            if etat == "INCONNU":
                engine.marquer_echouee(
                    etape.etape_id,
                    f"Le dossier {cible} existe mais n'a pas été créé par l'application. "
                    "Il est laissé entièrement intact.",
                )
                return
            if etat == "GERE":
                engine.emettre_sortie(
                    etape.etape_id,
                    "Installation existante, faite par l'application : aucun secret ni fichier de "
                    "configuration ne sera régénéré. Reprise des contrôles…",
                )
                self._finaliser_authelia(engine, etape, cible, npm)
                return

            dialogue = _DialogueAuthelia(
                self, domaine_defaut=(self._config.get("install_domaine") or "").strip()
            )
            if dialogue.exec() != QDialog.Accepted:
                engine.marquer_echouee(etape.etape_id, "Installation annulée — rien n'a été écrit.")
                return
            params, mot_de_passe = dialogue.valeurs()
            apercu = (
                f"docker pull {authelia.AUTHELIA_IMAGE}\n"
                f"# hachage du mot de passe (Argon2) — secret sur l'entrée standard\n"
                f"# validation dans un dossier temporaire\n"
                f"# installation nouvelle dans {cible}\n"
                f"# snippets persistants dans {npm}/data/nginx/snippets\n"
                f"docker compose -f {cible}/compose.yaml up -d"
            )
            if not confirm_action(
                self,
                "Installer Authelia",
                "L'application va créer une nouvelle stack, sans écraser de dossier existant.",
                apercu,
                danger=False,
            ):
                engine.marquer_echouee(etape.etape_id, "Installation annulée — rien n'a été écrit.")
                return

            engine.emettre_sortie(etape.etape_id, f"Téléchargement de {authelia.AUTHELIA_IMAGE}…")

            def apres_pull(pull):
                if pull.exit_code != 0:
                    detail = (pull.stderr or pull.stdout or "échec du téléchargement").strip()
                    engine.marquer_echouee(etape.etape_id, detail)
                    return
                self._generer_hash_authelia(
                    engine, etape, mot_de_passe,
                    lambda digest: self._stager_authelia(
                        engine, etape, params, digest, cible, npm,
                    ),
                )

            self._ssh.run_async(
                f"docker pull {authelia.AUTHELIA_IMAGE}", apres_pull, timeout=600,
            )

        self._ssh.run_async(preflight, apres_preflight)

    def _generer_hash_authelia(self, engine, etape, mot_de_passe: str, suite) -> None:
        """Hache le mot de passe via l'image épinglée, secret passé sur stdin.

        `run_async(input_data=…)` : pas de pseudo-terminal, donc aucun écho ni
        mode canonique pour altérer un octet du secret (la version à `-it` avec
        réponses aux invites corrompait certains mots de passe — une majuscule
        suffisait). `commande_hash_argon2()` lit ensuite la ligne sur stdin
        depuis un `sh` jetable et passe la valeur à `authelia --password` DANS
        le conteneur : rien de sensible dans la commande loguée ni dans un `ps`
        de l'hôte.
        """
        # D'abord sur CE PC (relecture sécurité du 21/12/2026) : le mot de
        # passe ne part pas du tout vers le serveur, seul son hash y va.
        local = authelia.hash_argon2_local(mot_de_passe)
        if local:
            engine.emettre_sortie(etape.etape_id, "Hash Argon2 calculé sur ce PC (valeur masquée).")
            suite(local)
            return

        def apres(res):
            if res.exit_code != 0:
                detail = (res.stderr or res.stdout or "").strip()
                engine.marquer_echouee(
                    etape.etape_id,
                    f"La génération du hash Argon2 a échoué : {detail}"
                    if detail else "La génération du hash Argon2 a échoué.",
                )
                return
            try:
                digest = authelia.extraire_hash_argon2(res.stdout or "")
            except authelia.ErreurAuthelia as exc:
                engine.marquer_echouee(etape.etape_id, str(exc))
                return
            engine.emettre_sortie(etape.etape_id, "Hash Argon2 généré (valeur masquée).")
            suite(digest)

        self._ssh.run_async(
            authelia.commande_hash_argon2(), apres, timeout=120,
            input_data=mot_de_passe + "\n",
        )

    def _stager_authelia(self, engine, etape, params, digest, cible: str, npm: str) -> None:
        fichiers = authelia.fichiers_installation(params, digest)

        def apres_mktemp(res):
            temp = (res.stdout or "").strip()
            if res.exit_code != 0 or not temp.startswith("/tmp/oppela-authelia."):
                engine.marquer_echouee(etape.etape_id, "Création du staging distant impossible.")
                return
            dossiers = (
                f"install -d -m 700 {shlex.quote(temp + '/config')} "
                f"{shlex.quote(temp + '/config/secrets')} "
                f"{shlex.quote(temp + '/npm-snippets')}"
            )

            def apres_dossiers(res2):
                if res2.exit_code != 0:
                    self._nettoyer_staging_authelia(
                        temp,
                        lambda: engine.marquer_echouee(
                            etape.etape_id, "Préparation du staging impossible."
                        ),
                    )
                    return
                self._envoyer_fichiers_authelia(
                    engine, etape, temp, list(fichiers.items()),
                    lambda: self._valider_staging_authelia(
                        engine, etape, temp, cible, npm,
                    ),
                )

            self._ssh.run_async(dossiers, apres_dossiers)

        self._ssh.run_async("mktemp -d /tmp/oppela-authelia.XXXXXX", apres_mktemp)

    def _envoyer_fichiers_authelia(self, engine, etape, temp, restants, suite):
        if not restants:
            suite()
            return
        relatif, contenu = restants.pop(0)
        chemin = f"{temp}/{relatif}"
        commande = f"umask 077; cat > {shlex.quote(chemin)}"

        def apres(res):
            if res.exit_code != 0:
                self._nettoyer_staging_authelia(
                    temp,
                    lambda: engine.marquer_echouee(
                        etape.etape_id, f"Transfert sécurisé échoué : {relatif}."
                    ),
                )
                return
            self._envoyer_fichiers_authelia(engine, etape, temp, restants, suite)

        self._ssh.run_async(
            commande, apres, input_data=contenu,
            resume=f"transfert sécurisé du fichier Authelia {relatif}",
        )

    def _valider_staging_authelia(self, engine, etape, temp: str, cible: str, npm: str) -> None:
        q_temp = shlex.quote(temp)
        validation = (
            f"docker compose -f {q_temp}/compose.yaml config --quiet && "
            "docker run --rm "
            f"-v {q_temp}/config:/config:ro "
            f"-v {q_temp}/config/secrets:/run/secrets:ro "
            "-e AUTHELIA_IDENTITY_VALIDATION_RESET_PASSWORD_JWT_SECRET_FILE=/run/secrets/JWT_SECRET "
            "-e AUTHELIA_SESSION_SECRET_FILE=/run/secrets/SESSION_SECRET "
            "-e AUTHELIA_STORAGE_ENCRYPTION_KEY_FILE=/run/secrets/STORAGE_ENCRYPTION_KEY "
            f"{authelia.AUTHELIA_IMAGE} authelia config validate "
            "--config /config/configuration.yml"
        )

        def apres_validation(res):
            if res.exit_code != 0:
                detail = (res.stderr or res.stdout or "configuration refusée").strip()
                self._nettoyer_staging_authelia(
                    temp,
                    lambda: engine.marquer_echouee(
                        etape.etape_id, f"Validation Authelia échouée : {detail}"
                    ),
                )
                return
            engine.emettre_sortie(etape.etape_id, "Compose et configuration validés avant déploiement.")
            self._installer_staging_authelia(engine, etape, temp, cible, npm)

        self._ssh.run_async(validation, apres_validation, timeout=180)

    def _installer_staging_authelia(self, engine, etape, temp: str, cible: str, npm: str) -> None:
        mdp = None
        if (self._in_user.text().strip() or "root") != "root":
            mdp = self._demander_sudo("primaire")
            if mdp is None:
                engine.marquer_echouee(etape.etape_id, "Mot de passe sudo requis — rien n'a été installé.")
                return
        nouveau = f"{cible}.oppela-new-{os.urandom(5).hex()}"
        qt, qc, qtmp = map(shlex.quote, (nouveau, cible, temp))
        script = (
            "set -eu; "
            f"test ! -e {qc}; test ! -e {qt}; "
            f"install -d -m 700 {qt}/config {qt}/config/secrets {qt}/npm-snippets; "
            f"install -m 644 {qtmp}/compose.yaml {qt}/compose.yaml; "
            f"install -m 600 {qtmp}/config/configuration.yml {qtmp}/config/users_database.yml {qt}/config/; "
            f"install -m 600 {qtmp}/config/secrets/JWT_SECRET {qtmp}/config/secrets/SESSION_SECRET {qtmp}/config/secrets/STORAGE_ENCRYPTION_KEY {qt}/config/secrets/; "
            f"install -m 600 {qtmp}/{authelia.MARQUEUR_OPPELA} {qt}/{authelia.MARQUEUR_OPPELA}; "
            f"install -m 644 {qtmp}/npm-snippets/proxy.conf {qtmp}/npm-snippets/authelia-location.conf {qtmp}/npm-snippets/authelia-authrequest.conf {qt}/npm-snippets/; "
            f"mv {qt} {qc}"
        )
        cmd = f"sudo sh -c {shlex.quote(script)}"
        if mdp is not None:
            cmd = reecrire_sudo(cmd)

        def apres(res):
            if res.exit_code != 0:
                self._nettoyer_staging_authelia(temp)
                engine.marquer_echouee(
                    etape.etape_id,
                    "Installation atomique refusée ou échouée ; aucun dossier existant "
                    "n'a été remplacé.",
                )
                return
            self._nettoyer_staging_authelia(
                temp, lambda: self._finaliser_authelia(engine, etape, cible, npm)
            )

        self._ssh.run_async(
            cmd, apres, input_data=mdp,
            resume=f"installation atomique de la nouvelle stack dans {cible}",
            timeout=120,
        )

    def _nettoyer_staging_authelia(self, temp: str, suite=None) -> None:
        """Supprime uniquement les fichiers connus d'un staging au nom vérifié."""
        if not re.fullmatch(r"/tmp/oppela-authelia\.[A-Za-z0-9]+", temp or ""):
            if suite is not None:
                suite()
            return
        relatifs = (
            "compose.yaml", authelia.MARQUEUR_OPPELA,
            "config/configuration.yml", "config/users_database.yml",
            "config/secrets/JWT_SECRET", "config/secrets/SESSION_SECRET",
            "config/secrets/STORAGE_ENCRYPTION_KEY",
            "npm-snippets/proxy.conf", "npm-snippets/authelia-location.conf",
            "npm-snippets/authelia-authrequest.conf",
        )
        fichiers = " ".join(shlex.quote(f"{temp}/{r}") for r in relatifs)
        dossiers = " ".join(shlex.quote(f"{temp}/{r}") for r in (
            "config/secrets", "config", "npm-snippets", "",
        ))
        commande = f"rm -f {fichiers}; rmdir {dossiers} 2>/dev/null || true"
        self._ssh.run_async(
            commande,
            lambda _res: suite() if suite is not None else None,
            resume="nettoyage du staging temporaire Authelia",
        )

    def _finaliser_authelia(self, engine, etape, cible: str, npm: str) -> None:
        """Migre l'ancien login, installe les snippets, démarre et valide."""
        mdp = None
        if (self._in_user.text().strip() or "root") != "root":
            mdp = self._demander_sudo("primaire")
            if mdp is None:
                engine.marquer_echouee(etape.etape_id, "Mot de passe sudo requis pour les snippets NPM.")
                return
        src = shlex.quote(f"{cible}/npm-snippets")
        dest = shlex.quote(f"{npm}/data/nginx/snippets")
        config_dir = shlex.quote(f"{cible}/config")
        configuration = shlex.quote(f"{cible}/config/configuration.yml")
        sauvegarde = shlex.quote(f"{cible}/config/configuration.yml.oppela-login-v1")
        marqueur = shlex.quote(f"{cible}/{authelia.MARQUEUR_OPPELA}")
        validation_migration = (
            "docker run --rm "
            f"-v {config_dir}:/config:ro "
            f"-v {config_dir}/secrets:/run/secrets:ro "
            "-e AUTHELIA_IDENTITY_VALIDATION_RESET_PASSWORD_JWT_SECRET_FILE=/run/secrets/JWT_SECRET "
            "-e AUTHELIA_SESSION_SECRET_FILE=/run/secrets/SESSION_SECRET "
            "-e AUTHELIA_STORAGE_ENCRYPTION_KEY_FILE=/run/secrets/STORAGE_ENCRYPTION_KEY "
            f"{authelia.AUTHELIA_IMAGE} authelia config validate "
            "--config /config/configuration.yml"
        )
        # Migration bornée de la toute première recette de l'application : elle avait
        # silencieusement mis le login en minuscules alors que la recherche
        # Authelia était sensible à la casse. On n'intervient pas si la personne
        # a déjà ajouté son propre bloc `search`.
        migration = (
            f"if ! grep -q '^recette_login=2$' {marqueur}; then "
            f"if ! grep -q '^[[:space:]]*search:' {configuration}; then "
            f"cp -p {configuration} {sauvegarde}; "
            f"sed -i '/^  file:$/a\\    search:\\n      email: true\\n      case_insensitive: true' {configuration}; "
            f"if ! {validation_migration}; then mv -f {sauvegarde} {configuration}; exit 1; fi; "
            f"rm -f {sauvegarde}; "
            "fi; "
            f"printf '\\nrecette_login=2\\n' >> {marqueur}; "
            "fi; "
        )
        script = (
            migration + f"install -d -m 755 {dest}; "
            f"install -m 644 {src}/proxy.conf {src}/authelia-location.conf "
            f"{src}/authelia-authrequest.conf {dest}/"
        )
        cmd = f"sudo sh -c {shlex.quote(script)}"
        if mdp is not None:
            cmd = reecrire_sudo(cmd)

        def apres_snippets(res):
            if res.exit_code != 0:
                engine.marquer_echouee(etape.etape_id, "Installation des snippets NPM échouée.")
                return
            deploy = (
                f"docker compose -f {shlex.quote(cible + '/compose.yaml')} up -d && "
                "for i in $(seq 1 30); do "
                "test \"$(docker inspect -f '{{.State.Health.Status}}' authelia 2>/dev/null)\" = healthy && break; "
                "sleep 2; done && "
                "test \"$(docker inspect -f '{{.State.Health.Status}}' authelia 2>/dev/null)\" = healthy && "
                "docker exec authelia authelia config validate --config /config/configuration.yml && "
                "docker inspect -f '{{json .NetworkSettings.Networks}}' authelia | grep -q '\"coffre\"' && "
                "docker inspect -f '{{json .NetworkSettings.Networks}}' nginx-proxy-manager | grep -q '\"coffre\"' && "
                "docker exec nginx-proxy-manager nginx -t"
            )

            def apres_deploy(res2):
                if res2.exit_code != 0:
                    detail = (res2.stderr or res2.stdout or "contrôle final échoué").strip()
                    engine.marquer_echouee(etape.etape_id, detail)
                    return
                backup_sources.declarer_source(self._config, [], SPEC_BACKUP_AUTHELIA)
                engine.emettre_sortie(
                    etape.etape_id,
                    "Authelia est sain, sa configuration est valide, les deux conteneurs "
                    "partagent la famille de réseau coffre et la configuration Nginx est valide.",
                )
                engine.marquer_reussie(etape.etape_id)

            self._ssh.run_async(deploy, apres_deploy, timeout=180)

        self._ssh.run_async(
            cmd, apres_snippets, input_data=mdp,
            resume=f"installation des snippets Authelia dans {npm}/data/nginx/snippets",
        )

    def _action_verifier_protection_authelia(self, engine, etape):
        """Échoue si une URL censée être protégée répond directement en anonyme."""
        if self._fake:
            engine.emettre_sortie(
                etape.etape_id,
                "Mode simulation : redirection anonyme vers Authelia confirmée.",
            )
            engine.marquer_reussie(etape.etape_id)
            return
        url, ok = QInputDialog.getText(
            self,
            "Tester la protection Authelia",
            "Adresse HTTPS complète d'un service protégé :",
        )
        if not ok:
            engine.marquer_echouee(etape.etape_id, "Test annulé.")
            return
        try:
            url = authelia.valider_url_protegee(url)
        except authelia.ErreurAuthelia as exc:
            engine.marquer_echouee(etape.etape_id, str(exc))
            return
        stacks = str(self._config.get("stacks_dir") or "/opt/stacks").rstrip("/")
        config = shlex.quote(f"{stacks}/authelia/config/configuration.yml")
        lire_portail = (
            f"sed -n \"s/^[[:space:]]*authelia_url:[[:space:]]*['\\\"]https:\\/\\/\\([^'\\\"]*\\)['\\\"].*/\\1/p\" "
            f"{config} | head -n 1"
        )

        def apres_portail(res):
            portail = (res.stdout or "").strip().lower()
            if res.exit_code != 0 or not portail:
                engine.marquer_echouee(etape.etape_id, "Portail introuvable dans configuration.yml.")
                return

            def apres_curl(res2):
                entetes = (res2.stdout or "") + "\n" + (res2.stderr or "")
                if res2.exit_code == 0 and authelia.redirection_est_protegee(entetes, portail):
                    engine.emettre_sortie(
                        etape.etape_id,
                        f"Accès anonyme redirigé vers {portail} : protection active.",
                    )
                    engine.marquer_reussie(etape.etape_id)
                    return
                engine.marquer_echouee(
                    etape.etape_id,
                    "Le service ne redirige pas clairement un visiteur anonyme vers "
                    "Authelia. Il peut être non protégé ; vérifiez NPM avant de continuer.",
                )

            self._ssh.run_async(
                f"curl -sSkD - -o /dev/null --max-time 20 {shlex.quote(url)}",
                apres_curl, timeout=30,
            )

        self._ssh.run_async(lire_portail, apres_portail)

    # ----------------------------------------- Pangolin (voie du parcours d'accès)
    def _action_installer_pangolin(self, engine, etape):
        """Installe la recette officielle adaptée, sans écraser une stack étrangère."""
        if self._fake:
            self._ssh.poser_marqueur("pangolin_ok")
            backup_sources.declarer_source(self._config, [], SPEC_BACKUP_PANGOLIN)
            engine.emettre_sortie(etape.etape_id, "Mode simulation : Pangolin est sain.")
            engine.marquer_reussie(etape.etape_id)
            return

        stacks = str(self._config.get("stacks_dir") or "/opt/stacks").rstrip("/")
        cible = f"{stacks}/pangolin"
        qc = shlex.quote(cible)
        statut = (
            f"if [ -e {qc} ]; then "
            f"if [ -f {qc}/{pangolin.MARQUEUR_OPPELA} ]; then printf GERE; "
            "else printf INCONNU; fi; else printf ABSENT; fi"
        )

        def apres_statut(res):
            etat = (res.stdout or "").strip()
            if res.exit_code != 0:
                engine.marquer_echouee(etape.etape_id, "Impossible d'examiner la stack Pangolin.")
                return
            if etat == "INCONNU":
                engine.marquer_echouee(
                    etape.etape_id,
                    f"Le dossier {cible} existe sans le marqueur de l'application : il reste intact.",
                )
                return
            if etat == "GERE":
                self._verifier_pangolin(engine, etape, cible, "")
                return
            motif_incompatibles = "|".join(
                re.escape(nom) for nom in pangolin.INCOMPATIBILITES_INSTALLATION
            )
            # Seuls les conteneurs EN MARCHE bloquent (`docker ps`, sans `-a`, et
            # plus de refus sur la seule présence d'un dossier) : depuis le
            # parcours à voies (12/10/2026), changer d'avis passe par l'étape
            # « Quitter l'ancienne voie », qui ARRÊTE Authelia et wg-easy sans
            # rien supprimer — leurs stacks restent, pour pouvoir revenir.
            conflits = (
                "if docker ps --format '{{.Names}} {{.Image}}' | "
                f"grep -Eiq {shlex.quote(motif_incompatibles)}; then "
                "printf LOGICIEL; exit 1; fi; "
                "if ss -H -lntu | awk '{print $5}' | "
                "grep -Eq ':(80|443|51820|21820)$'; then printf PORT; exit 1; fi; "
                "printf OK"
            )
            self._ssh.run_async(conflits, apres_conflits)

        def apres_conflits(res):
            raison = (res.stdout or "").strip()
            if res.exit_code != 0:
                messages = {
                    "LOGICIEL": "Authelia ou wg-easy tourne encore : arrêtez l'ancienne "
                    "voie d'abord (étape « Quitter l'ancienne voie »).",
                    "PORT": "Au moins un port requis (80, 443, 51820 ou 21820) est occupé.",
                }
                engine.marquer_echouee(
                    etape.etape_id,
                    messages.get(raison, "Le contrôle des incompatibilités a échoué."),
                )
                return
            dialogue = _DialoguePangolin(
                self, domaine_defaut=(self._config.get("install_domaine") or "").strip()
            )
            if dialogue.exec() != QDialog.Accepted:
                engine.marquer_echouee(etape.etape_id, "Installation annulée — rien n'a été écrit.")
                return
            params = dialogue.valeurs()
            if not confirm_action(
                self,
                "Installer Pangolin",
                "L'application va installer Pangolin, Gerbil et Traefik sur les ports publics requis.",
                (
                    f"# stack nouvelle : {cible}\n"
                    f"# tableau de bord : https://{params.tableau_de_bord}\n"
                    "# ports : 80/tcp, 443/tcp+udp, 51820/udp, 21820/udp\n"
                    f"docker compose -f {cible}/compose.yaml up -d"
                ),
                danger=False,
            ):
                engine.marquer_echouee(etape.etape_id, "Installation annulée — rien n'a été écrit.")
                return
            self._stager_pangolin(engine, etape, params, cible)

        self._ssh.run_async(statut, apres_statut)

    def _stager_pangolin(self, engine, etape, params, cible: str) -> None:
        fichiers = pangolin.fichiers_installation(params)

        def apres_mktemp(res):
            temp = (res.stdout or "").strip()
            if res.exit_code != 0 or not temp.startswith("/tmp/oppela-pangolin."):
                engine.marquer_echouee(etape.etape_id, "Création du staging Pangolin impossible.")
                return
            dossiers = " ".join(shlex.quote(f"{temp}/{r}") for r in (
                "config/traefik/logs", "config/letsencrypt",
            ))

            def apres_dossiers(res2):
                if res2.exit_code != 0:
                    self._nettoyer_staging_pangolin(temp)
                    engine.marquer_echouee(etape.etape_id, "Préparation du staging impossible.")
                    return
                self._envoyer_fichiers_pangolin(
                    engine, etape, temp, list(fichiers.items()),
                    lambda: self._valider_staging_pangolin(
                        engine, etape, temp, cible, params.tableau_de_bord,
                    ),
                )

            self._ssh.run_async(f"install -d -m 700 {dossiers}", apres_dossiers)

        self._ssh.run_async("mktemp -d /tmp/oppela-pangolin.XXXXXX", apres_mktemp)

    def _envoyer_fichiers_pangolin(self, engine, etape, temp, restants, suite):
        if not restants:
            suite()
            return
        relatif, contenu = restants.pop(0)

        def apres(res):
            if res.exit_code != 0:
                self._nettoyer_staging_pangolin(temp)
                engine.marquer_echouee(etape.etape_id, f"Transfert sécurisé échoué : {relatif}.")
                return
            self._envoyer_fichiers_pangolin(engine, etape, temp, restants, suite)

        self._ssh.run_async(
            f"umask 077; cat > {shlex.quote(temp + '/' + relatif)}",
            apres, input_data=contenu,
            resume=f"transfert sécurisé du fichier Pangolin {relatif}",
        )

    def _valider_staging_pangolin(
        self, engine, etape, temp: str, cible: str, tableau_de_bord: str
    ) -> None:
        commande = f"docker compose -f {shlex.quote(temp + '/compose.yaml')} config --quiet"

        def apres(res):
            if res.exit_code != 0:
                detail = (res.stderr or res.stdout or "compose refusé").strip()
                self._nettoyer_staging_pangolin(temp)
                engine.marquer_echouee(etape.etape_id, f"Validation Pangolin échouée : {detail}")
                return
            self._installer_staging_pangolin(
                engine, etape, temp, cible, tableau_de_bord,
            )

        self._ssh.run_async(commande, apres)

    def _installer_staging_pangolin(
        self, engine, etape, temp: str, cible: str, tableau_de_bord: str
    ) -> None:
        mdp = None
        if (self._in_user.text().strip() or "root") != "root":
            mdp = self._demander_sudo("primaire")
            if mdp is None:
                self._nettoyer_staging_pangolin(temp)
                engine.marquer_echouee(etape.etape_id, "Mot de passe sudo requis.")
                return
        nouveau = f"{cible}.oppela-new-{os.urandom(5).hex()}"
        qt, qc, qtmp = map(shlex.quote, (nouveau, cible, temp))
        script = (
            "set -eu; "
            f"test ! -e {qc}; test ! -e {qt}; "
            f"install -d -m 700 {qt}/config/traefik/logs {qt}/config/letsencrypt; "
            f"install -m 644 {qtmp}/compose.yaml {qt}/compose.yaml; "
            f"install -m 600 {qtmp}/config/config.yml {qt}/config/config.yml; "
            f"install -m 644 {qtmp}/config/traefik/traefik_config.yml "
            f"{qtmp}/config/traefik/dynamic_config.yml {qt}/config/traefik/; "
            f"install -m 600 {qtmp}/{pangolin.MARQUEUR_OPPELA} "
            f"{qt}/{pangolin.MARQUEUR_OPPELA}; mv {qt} {qc}"
        )
        cmd = f"sudo sh -c {shlex.quote(script)}"
        if mdp is not None:
            cmd = reecrire_sudo(cmd)

        def apres(res):
            self._nettoyer_staging_pangolin(temp)
            if res.exit_code != 0:
                engine.marquer_echouee(
                    etape.etape_id,
                    "Installation atomique échouée ; aucun dossier existant n'a été remplacé.",
                )
                return
            self._verifier_pangolin(engine, etape, cible, tableau_de_bord)

        self._ssh.run_async(
            cmd, apres, input_data=mdp,
            resume=f"installation atomique de Pangolin dans {cible}", timeout=120,
        )

    def _verifier_pangolin(self, engine, etape, cible: str, tableau_de_bord: str) -> None:
        compose = shlex.quote(f"{cible}/compose.yaml")
        commande = (
            "(" + reseaux.commande_creer_familles() + ") && "
            f"docker compose -f {compose} pull && docker compose -f {compose} up -d && "
            "for i in $(seq 1 75); do "
            "test \"$(docker inspect -f '{{.State.Health.Status}}' pangolin 2>/dev/null)\" = healthy && "
            "test \"$(docker inspect -f '{{.State.Running}}' gerbil 2>/dev/null)\" = true && "
            "test \"$(docker inspect -f '{{.State.Running}}' traefik 2>/dev/null)\" = true && break; "
            "sleep 2; done && "
            "test \"$(docker inspect -f '{{.State.Health.Status}}' pangolin 2>/dev/null)\" = healthy && "
            "test \"$(docker inspect -f '{{.State.Running}}' gerbil 2>/dev/null)\" = true && "
            "test \"$(docker inspect -f '{{.State.Running}}' traefik 2>/dev/null)\" = true && "
            "docker exec traefik traefik version >/dev/null"
        )

        def apres(res):
            if res.exit_code != 0:
                detail = (res.stderr or res.stdout or "contrôle final échoué").strip()
                engine.marquer_echouee(etape.etape_id, detail)
                return
            backup_sources.declarer_source(self._config, [], SPEC_BACKUP_PANGOLIN)
            if tableau_de_bord:
                self._afficher_initialisation_pangolin(
                    engine, etape, tableau_de_bord,
                )
                return
            engine.emettre_sortie(etape.etape_id, "Installation Pangolin existante contrôlée.")
            engine.marquer_reussie(etape.etape_id)

        self._ssh.run_async(commande, apres, timeout=900)

    def _afficher_initialisation_pangolin(self, engine, etape, tableau_de_bord: str) -> None:
        """Montre le jeton initial comme l'installateur officiel, sans exposer tous les logs."""
        commande = (
            "docker logs pangolin 2>&1 | "
            "grep -A 4 -m 1 -E '=== SETUP TOKEN (GENERATED|EXISTS) ===' || true"
        )

        def apres(res):
            jeton = pangolin.extraire_jeton_initial(res.stdout or "")
            url = f"https://{tableau_de_bord}/auth/initial-setup"
            if jeton:
                engine.emettre_sortie(
                    etape.etape_id,
                    f"Pangolin est sain. Initialisation : {url}\nJeton temporaire : {jeton}",
                )
            else:
                engine.emettre_sortie(
                    etape.etape_id,
                    f"Pangolin est sain. Initialisation : {url}\n"
                    "Le jeton n'a pas été retrouvé ; ouvrez les logs du conteneur pangolin dans Dockge.",
                )
            engine.marquer_reussie(etape.etape_id)

        self._ssh.run_async(
            commande, apres, timeout=30,
            resume="lecture bornée du jeton initial Pangolin",
        )

    def _nettoyer_staging_pangolin(self, temp: str) -> None:
        if not re.fullmatch(r"/tmp/oppela-pangolin\.[A-Za-z0-9]+", temp or ""):
            return
        relatifs = (
            "compose.yaml", pangolin.MARQUEUR_OPPELA, "config/config.yml",
            "config/traefik/traefik_config.yml", "config/traefik/dynamic_config.yml",
        )
        fichiers = " ".join(shlex.quote(f"{temp}/{r}") for r in relatifs)
        dossiers = " ".join(shlex.quote(f"{temp}/{r}") for r in (
            "config/traefik/logs", "config/traefik", "config/letsencrypt", "config", "",
        ))
        self._ssh.run_async(
            f"rm -f {fichiers}; rmdir {dossiers} 2>/dev/null || true",
            lambda _res: None, resume="nettoyage du staging temporaire Pangolin",
        )

    # ------------------------------------------- supervision AutoKuma (brique 65)
    def _action_generer_moniteurs_kuma(self, engine, etape):
        """Écrit les moniteurs statiques d'AutoKuma depuis l'inventaire du serveur.

        Lit `docker ps` (même commande que le Tableau de bord,
        `core.docker_api.parse_docker_ps`), en tire un moniteur HTTP par
        conteneur qui publie un port (`core.kuma.moniteurs_depuis_conteneurs`) et
        écrit tout ça en UNE commande (`core.kuma.build_ecriture_moniteurs_cmd`)
        qui redémarre AutoKuma pour une prise en compte immédiate — sans quoi
        rien ne garantit QUAND AutoKuma relit son dossier.

        Idempotente et rejouable À VOLONTÉ (après avoir installé une application
        depuis le Catalogue, par exemple) : aucun `check` — les étapes
        `speciale` n'en ont de toute façon jamais, le moteur l'ignore
        (`core/parcours.py`). Sans `commandes` statiques non plus, l'engin ne
        demande donc jamais seul le mot de passe sudo pour cette étape : c'est
        cette méthode qui l'obtient elle-même, comme les autres actions
        spéciales qui écrivent sur le serveur.

        Le moniteur PUSH de la sauvegarde automatique n'est écrit QU'À LA
        PREMIÈRE génération (`core.kuma.url_push` encore vide) : une fois
        `kuma_push_url` connue — posée ici ou collée à la main depuis
        l'interface de Kuma (repli si le jeton n'est pas réglable par fichier
        statique, voir la brique 65) — les relances suivantes ne rafraîchissent
        que les moniteurs HTTP, sans jamais l'écraser.
        """
        if self._fake:
            self._config.set(
                "kuma_push_url",
                "http://127.0.0.1:3001/api/push/0123456789abcdef0123456789abcdef",
            )
            engine.emettre_sortie(
                etape.etape_id,
                "Mode simulation : génération des moniteurs simulée (succès). "
                "Aucune écriture sur un vrai serveur.",
            )
            engine.marquer_reussie(etape.etape_id)
            return

        stacks_dir = str(self._config.get("stacks_dir") or "/opt/stacks").rstrip("/")
        dossier = f"{stacks_dir}/autokuma/monitors"
        host_lan = getattr(self._ssh, "ip_lan", "") or self._in_host.text().strip()
        # Les moniteurs visent le serveur par son adresse LAN
        # (`core.kuma.moniteurs_depuis_conteneurs`) : sans elle, il n'y a rien
        # à écrire. On le dit au lieu de produire des moniteurs vides.
        if not host_lan:
            engine.marquer_echouee(
                etape.etape_id,
                "Adresse du serveur inconnue : impossible de composer l'URL des "
                "moniteurs. Renseignez l'hôte de la connexion, puis relancez.",
            )
            return

        def apres_ps(res):
            if res.exit_code != 0:
                detail = (res.stderr or "").strip() or f"code {res.exit_code}"
                engine.marquer_echouee(
                    etape.etape_id, f"Lecture de l'inventaire Docker impossible : {detail}"
                )
                return
            containers = parse_docker_ps(res.stdout)
            fichiers = kuma.moniteurs_depuis_conteneurs(containers, hote=host_lan)

            push_url = kuma.url_push(self._config)
            premiere_generation = push_url is None
            if premiere_generation:
                token = kuma.jeton_push()
                # Le battement de cœur part du script de sauvegarde, qui tourne
                # SUR le serveur ; Kuma n'y écoute que sur 127.0.0.1 (parcours
                # Docker) : l'IP LAN ne répondrait pas.
                push_url = f"http://127.0.0.1:3001/api/push/{token}"
                fichiers["sauvegarde.json"] = kuma.moniteur_push(
                    "Sauvegarde automatique", token
                )

            script = kuma.build_ecriture_moniteurs_cmd(dossier, fichiers)
            cmd, mdp = script, None
            if (self._in_user.text().strip() or "root") != "root":
                mdp = self._demander_sudo("primaire")
                if mdp is None:
                    engine.marquer_echouee(
                        etape.etape_id, "Mot de passe sudo requis — moniteurs non générés."
                    )
                    return
                cmd = reecrire_sudo(script)

            def apres_ecriture(res2):
                if res2.exit_code != 0:
                    detail = (res2.stderr or "").strip() or f"code {res2.exit_code}"
                    engine.marquer_echouee(
                        etape.etape_id, f"Écriture des moniteurs échouée : {detail}"
                    )
                    return
                if premiere_generation:
                    self._config.set("kuma_push_url", push_url)
                engine.emettre_sortie(
                    etape.etape_id,
                    f"{len(fichiers)} moniteur(s) écrit(s) dans {dossier}, AutoKuma "
                    "redémarré. Ouvrez Uptime Kuma depuis le Tableau de bord (clic "
                    "droit sur uptime-kuma) pour les voir apparaître."
                    + (
                        " Battement de cœur de la sauvegarde automatique réglé (page "
                        "Sauvegardes → Planning)."
                        if premiere_generation
                        else ""
                    ),
                )
                engine.marquer_reussie(etape.etape_id)

            engine.emettre_sortie(
                etape.etape_id, f"Écriture de {len(fichiers)} moniteur(s) dans {dossier}…"
            )
            self._ssh.run_async(cmd, apres_ecriture, input_data=mdp, timeout=60)

        engine.emettre_sortie(etape.etape_id, "Lecture de l'inventaire des conteneurs…")
        self._ssh.run_async("docker ps -a --no-trunc --format '{{json .}}'", apres_ps)

    # ------------------------------------- clé dropbear-initramfs (brique 45)
    def _action_poser_cle_dropbear(self, engine, etape):
        """Dépose la clé PUBLIQUE de `cle_ssh` dans l'initramfs (dropbear).

        Contrat d'intégration avec la brique 44 (jumelle appli) : au succès, cette
        action renseigne les QUATRE clés `dropbear_*` du profil actif — c'est ce
        qui fait passer la carte Santé « Redémarrer le serveur » de
        « déverrouillage non configuré » à « prêt »
        (`core.deverrouillage.deverrouillage_configure` exige `port > 0 and
        key_path`).

        Aucune clé n'est générée ici : celle de `cle_ssh` est réutilisée telle
        quelle — `requiert=("cle_ssh",)` sur l'étape le garantit avant même que ce
        code ne s'exécute. Seule la clé PUBLIQUE voyage : ce n'est pas un secret,
        contrairement au mot de passe sudo qui protège l'écriture côté serveur
        (celui-ci suit la discipline stdin habituelle de `preparer_sudo`/
        `_demander_sudo`, jamais en argument, jamais au journal).
        """
        priv = (self._config.get("install_key_path") or "").strip()
        if not priv:
            engine.marquer_echouee(
                etape.etape_id,
                "Aucune clé SSH connue — réalisez d'abord l'étape « Installer "
                "une clé SSH », plus haut dans ce parcours.",
            )
            return

        if self._fake:
            # Comme installer_cle_ssh en --fake : aucune écriture réelle, le
            # marqueur du check est posé directement, et la config de profil
            # (factice ici, un simple dict) est renseignée normalement.
            self._ssh.poser_marqueur("dropbear_cle_ok")
            self._config.set("dropbear_key_path", priv)
            self._config.set("dropbear_port", PORT_DROPBEAR)
            self._config.set("dropbear_host", self._in_host.text().strip())
            self._config.set("dropbear_user", "root")
            engine.emettre_sortie(
                etape.etape_id,
                "Mode simulation : dépôt de la clé dans l'initramfs simulé "
                "(succès). Aucune écriture sur un vrai serveur.",
            )
            engine.marquer_reussie(etape.etape_id)
            return

        pub_path = priv + ".pub"
        if not os.path.isfile(pub_path):
            engine.marquer_echouee(
                etape.etape_id,
                f"Clé publique introuvable ({pub_path}) — réalisez d'abord "
                "l'étape « Installer une clé SSH ».",
            )
            return
        pub = Path(pub_path).read_text(encoding="utf-8").strip()

        depot = construire_depot_cle_dropbear(pub)
        cmd, mdp = depot, None
        if (self._in_user.text().strip() or "root") != "root":
            mdp = self._demander_sudo("primaire")
            if mdp is None:
                engine.marquer_echouee(etape.etape_id, "Mot de passe sudo requis — clé non déposée.")
                return
            cmd = reecrire_sudo(depot)

        def apres(res):
            if res.exit_code != 0:
                detail = (res.stderr or "").strip() or f"code {res.exit_code}"
                engine.marquer_echouee(etape.etape_id, f"Dépôt de la clé échoué : {detail}")
                return
            self._config.set("dropbear_key_path", priv)
            self._config.set("dropbear_port", PORT_DROPBEAR)
            self._config.set("dropbear_host", self._in_host.text().strip())
            self._config.set("dropbear_user", "root")
            engine.emettre_sortie(
                etape.etape_id,
                "Clé publique déposée dans l'initramfs. Le profil pointe "
                "maintenant vers ce point d'accès pour le déverrouillage "
                "distant (Tableau de bord → onglet Supervision → « Redémarrer "
                "le serveur »).",
            )
            engine.marquer_reussie(etape.etape_id)

        engine.emettre_sortie(
            etape.etape_id,
            f"Dépôt de la clé publique dans l'initramfs :\n$ {depot}",
        )
        self._ssh.run_async(cmd, apres, input_data=mdp)

    def _on_resultat_cle(self, etape_id: str, ok: bool, message: str):
        """Réception (thread UI) du résultat du test de clé."""
        if self._engine is None:
            self._coupures_en_attente.discard(etape_id)
            return
        self._engine.emettre_sortie(etape_id, message)
        if etape_id in self._coupures_en_attente:
            # Nouvel essai avant de couper le mot de passe (`_lancer_execution`).
            self._coupures_en_attente.discard(etape_id)
            if ok:
                self._engine.executer(etape_id)
            else:
                self._engine.marquer_echouee(
                    etape_id,
                    "La clé de ce PC n'ouvre pas le serveur : le mot de passe n'a "
                    "PAS été coupé.",
                )
            return
        if ok:
            priv = self._cles_en_test.get(etape_id)
            if priv:
                self._config.set("install_key_path", priv)
                self._in_key.setText(priv)
            self._engine.marquer_reussie(etape_id)
        else:
            self._engine.marquer_echouee(etape_id, "")
        self._cles_en_test.pop(etape_id, None)

    # ======================================================================
    #                    NAVIGATION PRÉPARER / DÉROULER
    # ======================================================================
    def _aller_bibliotheque(self) -> None:
        """Retour à la bibliothèque — manuel (« ‹ Parcours ») ou automatique
        (voir `_maj_disponibilite`). Ne touche à rien d'autre : connexions
        restent ouvertes, rail et lecture restent construits tels quels,
        cachés dans `_stack_principal`."""
        self._fermer_tiroir()
        self._pile_biblio.setCurrentIndex(1 if self._cat.ouverte else 0)
        self._stack_principal.setCurrentWidget(self._page_bibliotheque)
        self._placer_titre_page()
        self._rafraichir_bibliotheque()
        self._appliquer_agencement_bibliotheque()

    def _retour_ecran_etape(self) -> None:
        """« ‹ » de l'écran d'étape : la fiche dont on lit un complément, le
        catalogue, ou la bibliothèque."""
        if not self._cat.retour():
            self._aller_bibliotheque()

    def _fermer_catalogue(self) -> None:
        self._cat.quitter()
        self._recherche.clear()
        self._aller_bibliotheque()
        self._filtrer_bibliotheque()

    def _aller_derouler(self) -> None:
        self._stack_principal.setCurrentWidget(self._page_derouler)
        self._maj_pastille_connexion()
        self._appliquer_agencement()

    def _cliquer_derouler(self) -> None:
        """Ouvre le parcours courant sur l'écran d'étape (ex-bouton « Dérouler
        le parcours ▶ » de Préparer).

        Prêt (connecté) : s'assure que le moteur existe, puis ouvre Dérouler.
        Pas prêt : ouvre Dérouler en LECTURE — étapes visibles, explications
        lisibles, aucun geste possible (Vérifier / Exécuter restent grisés,
        voir `_maj_detail_boutons`). C'est ce qui permet à un débutant de lire
        les étapes « Avant de commencer » sans avoir encore de serveur.
        """
        if self._pret():
            self._lecture_sans_connexion = False
            if self._engine is None:
                self._construire_moteur()
        else:
            self._lecture_sans_connexion = True
        self._aller_derouler()
        if self._liste.currentRow() < 0 and self._row_to_etape:
            self._liste.setCurrentRow(min(self._row_to_etape))
        self._maj_disponibilite()

    def lire_sans_connexion(self, parcours_id: str) -> None:
        """Ouvre `parcours_id` directement sur Dérouler, en lecture si besoin.

        Porte d'entrée du premier lancement « Je n'ai pas encore de serveur »
        (`MainWindow.open_first_run_settings`) : la première étape du parcours
        s'affiche d'emblée, sans passer par la bibliothèque.
        """
        self.set_params(parcours_id=parcours_id)
        if self._stack_principal.currentWidget() is not self._page_derouler:
            self._cliquer_derouler()

    def _pret(self) -> bool:
        """Vrai si les connexions demandées par le parcours choisi sont en place."""
        return not doit_revenir_a_preparer(
            primaire_connecte=self.is_connected(),
            parcours_multicible=self._est_multicible(),
            second_connecte=self._second_connecte(),
            parcours_id=self._parcours_id_courant,
        )

    def _maj_pastille_connexion(self) -> None:
        """Rappel, dans la barre du parcours, du serveur sur lequel les commandes
        partent. Orange quand ce n'est pas celui du reste de l'application : la
        connexion du parcours est dédiée, et dérouler sur le mauvais serveur ne
        doit pas passer inaperçu."""
        user = self._in_user.text().strip() or "root"
        host = self._in_host.text().strip()
        niveau = niveau_pastille_serveur(
            self.is_connected(), host, self._config.get("host") or ""
        )
        couleur = {"meme": COLORS["success"], "autre": COLORS["warning"]}.get(
            niveau, COLORS["text_light"])
        self._pastille_connexion.setStyleSheet(f"color:{couleur};")
        if niveau == "deconnecte":
            self._lbl_connexion_derouler.set_texte(
                "Non connecté", "Lecture seule : cliquez ici pour vous connecter."
            )
            return
        txt = f"{user}@{host}"
        bulle = f"Les commandes de ce parcours partent sur {txt}."
        if niveau == "autre":
            bulle += (
                " Attention : ce n'est pas le serveur auquel le reste de l'application "
                f"est connecté ({self._config.get('host')})."
            )
        if self._est_multicible():
            user_r = getattr(self, "_in_second_user", self._in_user).text().strip() or "root"
            host_r = getattr(self, "_in_second_host", self._in_host).text().strip()
            second = f"{user_r}@{host_r}" if self._second_connecte() else "non connecté"
            txt += f" · second : {second}"
            bulle += f" Second serveur : {second}."
        bulle += " Cliquez pour changer de serveur."
        self._lbl_connexion_derouler.set_texte(txt, bulle)

    # ======================================================================
    #                            DISPONIBILITÉ UI
    # ======================================================================
    def _maj_disponibilite(self):
        self._viser_magasin()
        pret = self._pret()
        if pret:
            # Connexion établie pendant la lecture : on repasse en mode normal.
            self._lecture_sans_connexion = False
        connecte_avec_moteur = pret and self._engine is not None
        toutes_cibles = not self._est_multicible() or self._second_connecte()
        self._btn_tout.setEnabled(connecte_avec_moteur and toutes_cibles)
        self._btn_enchainer.setEnabled(connecte_avec_moteur and not self._enchainer_actif)
        self._maj_pastille_connexion()
        self._maj_visibilite_second()
        self._maj_bandeau()
        self._maj_detail_boutons()

        # Perte de connexion (ou parcours multi-cible pas encore prêt) pendant
        # qu'on regarde Dérouler : on repasse sur la bibliothèque, dont le
        # bandeau dit quoi faire (demandé par Yannis le 27/08/2026, brique
        # lisibilité, point 5). Rien n'est perdu : rail et lecture restent
        # construits, cachés dans `_stack_principal` — rouvrir la carte du
        # parcours y ramène tel quel, à la même étape.
        if (self._stack_principal.currentWidget() is self._page_derouler and not pret
                and not self._lecture_sans_connexion):
            self._aller_bibliotheque()

    def fermer_services(self) -> None:
        """Arrête et joint les connexions dédiées à la fermeture de l'app."""
        services = (
            self._ssh,
            self._ssh_second,
            self._ssh_reel,
            self._ssh_second_reel,
        )
        deja_vus: set[int] = set()
        for service in services:
            if service is None or id(service) in deja_vus:
                continue
            deja_vus.add(id(service))
            try:
                stop = getattr(service, "stop_all_streams", None)
                if callable(stop):
                    stop()
                attendre = getattr(service, "attendre_fin_des_flux", None)
                if callable(attendre):
                    attendre()
                service.disconnect()
            except Exception:  # noqa: BLE001 — la fermeture doit aller à son terme
                pass


def get_page():
    """Descripteur de page (découvert par importlib dans main_window)."""
    from ui.main_window import PageDef

    return PageDef("installation", "Installation & guides", 80, InstallationPage)
