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
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QFont, QFontMetrics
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
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    COLORS,
    FONT_PT,
    FONT_PT_SM,
    GAP,
    RADIUS,
    RADIUS_PILL,
    apply_button_style_to_widget,
    apply_title_style_to_label,
)
from core import authelia, chemins_serveur, pangolin, reseaux
from core.lexique import definition as definition_lexique
from core.cles_ssh import (
    ErreurCles,
    FICHIER_CLES_TUNNEL,
    decouper_ligne,
    essai_connexion_cle,
    generer_paire_ed25519,
    lire_publique_existante,
    motif_cle_publique,
)
from core.fichiers_proteges import dossier_donnees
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
    memoriser_voie,
    pages_fiche,
    reecrire_sudo,
    voie_memorisee,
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
from core.presentation_etape import chapitres, pastilles_etape, ruban_action, situation_etape
from core.ssh import FakeSshService, _Runnable, make_ssh_service
from modules.coffre_parcours import ActionsCoffre
from custom_widgets import SafeComboBox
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
    bouton_copier,
    render_markdown,
    carte,
)

# Largeur (px) de fenêtre à partir de laquelle masquer le sommaire libère assez
# de place pour y loger la console plutôt que de la laisser sous le détail
# (voir InstallationPage._appliquer_agencement).
_SEUIL_GRAND_ECRAN = 1400

# Largeur (px) en dessous de laquelle les cartes Serveur Primaire / Second
# serveur (page Préparer) repassent en onglets plutôt que de rester empilées
# l'une au-dessus de l'autre — sous ce seuil, les deux cartes empilées ne
# tiennent plus avec le reste de la page sans provoquer un ascenseur vertical
# gênant (voir InstallationPage._appliquer_agencement_connexions).
_SEUIL_PETIT_ECRAN_PREPARER = 1200

# Sous cette largeur utile, les connexions et la carte du parcours sont
# empilées. Leur juxtaposition est la principale contrainte horizontale de
# l'écran Préparer.
_SEUIL_PREPARER_EN_COLONNE = 980

# Groupes du sélecteur de parcours (brique 25), dans l'ordre d'affichage. Une
# catégorie sans aucun parcours chargé n'affiche pas son sous-titre.
_CATEGORIES = [
    ("installation", "Installer un serveur"),
    ("usage", "Apprendre à s'en servir"),
]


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
    Etat.PASSEE: "passée",
    Etat.DEJA_FAIT: "déjà en place",
    Etat.REUSSIE: "réussie",
    Etat.COCHEE: "faite",
    Etat.A_FAIRE: "à faire",
    Etat.EN_COURS: "en cours…",
    Etat.ECHOUEE: "échec",
}

# Ligne ajoutée au ruban quand la lecture sans connexion s'arrête (voir
# `InstallationPage._bloque_sans_connexion`) : jamais affichée une fois connecté.
_CONSIGNE_SANS_CONNEXION = (
    "Pour continuer : revenez sur « ◀ Préparer », renseignez l'adresse du "
    "serveur et connectez-vous."
)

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
        f"padding:1px 8px; font-weight:600; font-size:11px;"
    )


def _compter_sections(markdown_texte: str) -> int:
    """Nombre de titres (`#`, `##`…) dans un texte markdown.

    Sert d'indice sur un bandeau replié (« 3 sections ») : le lecteur sait ce
    qu'il ouvre sans avoir à cliquer pour le découvrir. Compte réel sur le
    texte de l'étape, pas un chiffre inventé — si la rédaction change, l'indice
    suit tout seul.
    """
    return len(re.findall(r"^#{1,6}\s", markdown_texte or "", flags=re.MULTILINE))


def _indice_sections(markdown_texte: str) -> str:
    """Libellé d'indice pour un bandeau — vide si rien à annoncer (0 ou 1 titre :
    un texte d'une seule section n'a rien à gagner à dire « 1 section »)."""
    n = _compter_sections(markdown_texte)
    return f"{n} sections" if n >= 2 else ""


# Jetons qui dépendent des champs optionnels de l'écran Préparer : le domaine
# racine, et la racine des données volumineuses (voir `core/parcours.py`).
_JETON_DOMAINE = "__DOMAINE__"
_JETONS_DONNEES = re.compile(r"__(?:\w+_DATA_DIR|NAVIDROME_MUSIC_DIR|MEDIATHEQUE_DIR)__")


def besoins_champs_optionnels(parcours) -> set[str]:
    """Champs optionnels de Préparer utiles à `parcours` : {"domaine", "donnees"}.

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


def hote_normalise(hote) -> str:
    """Adresse comparable : sans espaces (même insécables), casse, point final
    ni crochets IPv6. « Serveur.Local. » et « serveur.local » sont le même hôte.
    """
    texte = unicodedata.normalize("NFKC", str(hote or "")).strip()
    return texte.strip("[]").rstrip(".").casefold()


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


def doit_revenir_a_preparer(
    *,
    primaire_connecte: bool,
    parcours_multicible: bool,
    second_connecte: bool,
    parcours_id: str = "",
) -> bool:
    """Décide si la page doit (re)passer sur l'écran « Préparer » plutôt que
    de laisser afficher — ou continuer d'afficher — l'écran « Dérouler ».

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


def _construire_bandeau_verrouille(titre: str) -> tuple[QFrame, QTextBrowser]:
    """Bandeau « L'essentiel » : toujours affiché, jamais replié, donc sans bouton ▸/▾.

    Le premier bloc de lecture de l'étape : texte un peu plus grand que le reste,
    filet d'accent à gauche plutôt qu'une carte comme les autres — c'est ce qu'on
    lit avant tout, il doit se distinguer des cartes qu'on déplie.
    """
    cadre = QFrame()
    cadre.setObjectName("bandeauEssentiel")
    cadre.setStyleSheet(
        f"#bandeauEssentiel {{ background:{COLORS['bg_alt']}; border:none; "
        f"border-left:4px solid {COLORS['primary']}; border-radius:{RADIUS}px; }}"
    )
    v = QVBoxLayout(cadre)
    v.setContentsMargins(14, 8, 12, 8)
    v.setSpacing(2)
    lbl_titre = QLabel(titre)
    lbl_titre.setStyleSheet(
        f"color:{COLORS['primary']}; font-weight:700; font-size:{FONT_PT_SM - 1}px; "
        "border:none; background:transparent;"
    )
    v.addWidget(lbl_titre)
    zone = _texte_pedagogique()
    zone.setStyleSheet(_STYLE_ZONE_MARKDOWN.replace("font-size:14px", "font-size:15px"))
    v.addWidget(zone)
    return cadre, zone


class _BilanDialog(QDialog):
    """Bilan d'une étape juste terminée, en popup — texte sélectionnable et
    copiable (bouton dédié).

    La carte repliable « Ce qui vient de se passer », en bas de la colonne de
    détail, se rate facilement — c'est justement là que vivent les rappels
    qu'on ne veut pas manquer (ex. étape Homepage d'`acces_services` : compose
    écrit mais pas déployé, deux gestes restent à faire à la main). Le popup
    s'impose, la carte reste pour qui veut la retrouver plus tard.
    """

    def __init__(self, parent, titre_etape: str, bilan_md: str):
        super().__init__(parent)
        self.setWindowTitle(f"Étape terminée — {titre_etape}")
        self.setModal(True)
        self.setSizeGripEnabled(True)
        adapter_dialogue_ecran(self, 560, 420, largeur_min=320, hauteur_min=220)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        entete = QLabel(titre_etape)
        entete.setWordWrap(True)
        entete.setTextInteractionFlags(Qt.TextSelectableByMouse)
        entete.setStyleSheet(
            f"font-weight:600; font-size:13px; color:{COLORS['text_primary']};"
        )
        layout.addWidget(entete)

        vue = QTextBrowser()
        vue.setOpenExternalLinks(True)
        vue.document().setDefaultStyleSheet(_MARKDOWN_CSS)
        vue.setHtml(render_markdown(bilan_md))
        vue.setStyleSheet(
            f"QTextBrowser {{ background:{COLORS['bg_alt']}; "
            f"color:{COLORS['text_primary']}; border:1px solid {COLORS['border']}; "
            f"border-radius:6px; padding:8px; }}"
        )
        layout.addWidget(vue, 1)

        ligne = QHBoxLayout()
        ligne.addWidget(bouton_copier(lambda: bilan_md))
        ligne.addStretch(1)
        fermer = QPushButton("Fermer")
        apply_button_style_to_widget(fermer, "secondary")
        fermer.clicked.connect(self.accept)
        fermer.setDefault(True)
        ligne.addWidget(fermer)
        layout.addLayout(ligne)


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


class ComboParcours(SafeComboBox):
    """SafeComboBox dont le menu déroulant s'élargit au texte le plus long.

    Un `QComboBox` stylé (feuille GUSH globale) bascule Qt sur un popup « liste »
    calé sur la largeur du champ fermé — volontairement borné (voir
    `_build_carte_parcours`) pour ne pas imposer sa largeur à toute la carte.
    Sans ce correctif, un titre de parcours plus long que le champ fermé serait
    coupé DANS le menu déroulant aussi, pas seulement dans le champ (constaté le
    19/08/2026). Même correctif que `MultiSelectComboBox.showPopup`
    (`custom_widgets.py`, copié depuis GUSH — à ne pas modifier ici), reproduit ici
    pour ce combo à sélection simple.
    """

    def showPopup(self) -> None:
        fm = QFontMetrics(self.view().font())
        plus_large = max(
            (fm.horizontalAdvance(self.itemText(i)) for i in range(self.count())),
            default=0,
        )
        self.view().setMinimumWidth(max(plus_large + 50, self.width()))
        super().showPopup()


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

        self._titre_dans_bloc = False   # titre de la page : en haut de page, ou dans la colonne des étapes
        self._pastilles: dict[str, QLabel] = {}   # etape_id → pastille
        # Un chapitre de la liste : (Chapitre, en-tête QListWidgetItem ou None),
        # pour le compteur « 1/2 » et la barre segmentée (voir _maj_chapitres).
        self._chapitres_liste: list = []
        self._items: dict[str, QListWidgetItem] = {}
        self._row_to_etape: dict[int, object] = {}  # ligne de liste → Etape (les en-têtes de chapitre décalent les numéros)
        self._etape_courante: str | None = None
        # Dernière étape pour laquelle « Si ça échoue » a été rendue — permet de
        # la replier au changement d'étape sans jamais la refermer sous
        # l'utilisateur pendant qu'il regarde encore une même étape en échec
        # (voir _maj_detail_boutons).
        self._etape_echec_derniere: str | None = None
        self._enchainer_actif = False
        self._enchainer_attente: str | None = None
        self._cles_en_test: dict[str, str] = {}   # etape_id → chemin clé privée
        # Étapes qui coupent le mot de passe, en attente du nouvel essai de clé
        # (voir `_lancer_execution`).
        self._coupures_en_attente: set[str] = set()

        self._sommaire_visible = True             # bouton ◀/▶ : colonne des étapes
        self._tailles_sommaire_ouvert: list[int] | None = None  # tailles à restaurer
        self._fil_donnees: dict | None = None      # fil d'Ariane (sommaire masqué)

        # Deux écrans (Préparer / Dérouler, brique lisibilité du 27/08/2026) : le
        # sélecteur de parcours vit dans l'un ou l'autre selon l'écran affiché
        # (voir _placer_combo), jamais les deux à la fois — c'est le MÊME widget.
        self._combo_sur_derouler = False
        # Empilées (grand écran) ou en onglets (petit écran) — voir
        # _appliquer_agencement_connexions.
        self._connexions_empilees = True

        self._resultat_cle.connect(self._on_resultat_cle)
        self._build()
        self._peupler_parcours()

    # ======================================================================
    #                              CONSTRUCTION UI
    # ======================================================================
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 8, 16, 12)
        layout.setSpacing(10)

        titre = QLabel("Installation & guides")
        apply_title_style_to_label(titre, "main")
        layout.addWidget(titre)
        self._titre_page = titre
        self._layout_page = layout

        # Deux écrans (brique lisibilité, 27/08/2026, point 1 + 5) : « Préparer »
        # choisit le serveur et le parcours, « Dérouler » affiche les étapes.
        # Avant cette brique, les deux vivaient dans la même page — la zone de
        # connexion, plafonnée à 210 px, restait en permanence au-dessus des
        # étapes même une fois le travail commencé. `_build_page_preparer` DOIT
        # être construite avant `_build_page_derouler` : elle crée `self._combo`,
        # que la seconde ne fait qu'accueillir dans un slot vide (voir
        # `_placer_combo`).
        self._stack_principal = DynamicStackedWidget()
        self._page_preparer = self._build_page_preparer()
        self._page_derouler = self._build_page_derouler()
        self._stack_principal.addWidget(self._page_preparer)
        self._stack_principal.addWidget(self._page_derouler)
        layout.addWidget(self._stack_principal, 1)
        # Sur « Dérouler », le titre quitte la page pour la tête de la colonne des
        # étapes : la colonne de détail démarre ainsi tout en haut (voir
        # `_placer_titre_page`). Sur « Préparer », il reste en haut de la page.
        self._stack_principal.currentChanged.connect(self._placer_titre_page)

        self._maj_disponibilite()

    def _placer_titre_page(self, _index: int = 0) -> None:
        """Titre de la page : au-dessus de tout sur « Préparer », en tête de la
        colonne des étapes (avec « Préparer / serveur ») sur « Dérouler »."""
        sur_derouler = self._stack_principal.currentWidget() is self._page_derouler
        if sur_derouler == self._titre_dans_bloc:
            return
        if sur_derouler:
            self._layout_page.removeWidget(self._titre_page)
            self._lay_bloc_entete.insertWidget(0, self._titre_page)
        else:
            self._lay_bloc_entete.removeWidget(self._titre_page)
            self._layout_page.insertWidget(0, self._titre_page)
        self._titre_dans_bloc = sur_derouler

    def _build_page_preparer(self) -> QWidget:
        """Écran « Préparer » : serveur(s) cible(s) + choix du parcours.

        Point de départ de la page, et celui où l'on revient — manuellement via
        « ◀ Préparer », ou automatiquement (voir `doit_revenir_a_preparer`) —
        chaque fois que Dérouler ne peut plus rien faire.
        """
        page = QWidget()
        exterieur = QVBoxLayout(page)
        exterieur.setContentsMargins(0, 0, 0, 0)
        scroll = ZoneDefilante()
        exterieur.addWidget(scroll)
        v = scroll.nouveau_contenu(espacement=12)

        self._corps_preparer = QBoxLayout(QBoxLayout.TopToBottom)
        self._corps_preparer.setSpacing(12)
        self._corps_preparer.addWidget(self._build_connexions(), 1)
        self._corps_preparer.addWidget(self._build_carte_parcours(), 1)
        v.addLayout(self._corps_preparer, 1)

        self._lbl_pret_preparer = QLabel("")
        self._lbl_pret_preparer.setWordWrap(True)
        self._lbl_pret_preparer.setStyleSheet(
            f"color:{COLORS['text_secondary']}; font-size:12px;"
        )
        v.addWidget(self._lbl_pret_preparer)
        self._btn_derouler = QPushButton("Dérouler le parcours ▶")
        apply_button_style_to_widget(self._btn_derouler, "primary")
        self._btn_derouler.clicked.connect(self._cliquer_derouler)
        v.addWidget(self._btn_derouler, 0, Qt.AlignRight)
        return page

    def _appliquer_agencement_preparer(self) -> None:
        if not hasattr(self, "_corps_preparer"):
            return
        direction = (
            QBoxLayout.LeftToRight
            if self.width() >= _SEUIL_PREPARER_EN_COLONNE
            else QBoxLayout.TopToBottom
        )
        if self._corps_preparer.direction() != direction:
            self._corps_preparer.setDirection(direction)

    def _build_connexions(self) -> QWidget:
        """Cartes de connexion : empilées (grand écran) ou en onglets (petit
        écran, sous `_SEUIL_PETIT_ECRAN_PREPARER`) — voir
        `_appliquer_agencement_connexions`, appelée au premier agencement puis à
        chaque redimensionnement.

        Les deux cartes restent des widgets UNIQUES, simplement déplacées entre
        les deux conteneurs — jamais reconstruites : leurs champs (hôte, clé…)
        doivent survivre au changement d'agencement.
        """
        self._carte_primaire = self._build_carte_primaire()
        self._carte_second = self._build_carte_second()

        self._page_connexions_empile = QWidget()
        self._layout_connexions_empile = QVBoxLayout(self._page_connexions_empile)
        self._layout_connexions_empile.setContentsMargins(0, 0, 0, 0)
        self._layout_connexions_empile.setSpacing(12)
        self._layout_connexions_empile.addWidget(self._carte_primaire, 0)
        self._layout_connexions_empile.addWidget(self._carte_second, 0)
        # Hauteur NATURELLE des cartes (formulaires à rangées fixes) : sans ce
        # ressort, les deux se partageaient tout l'espace vertical dispo, et le
        # second caché laissait le Primaire s'étirer sur toute la colonne
        # (constaté le 27/08/2026).
        self._layout_connexions_empile.addStretch(1)

        self._tabs_connexion = QTabWidget()

        self._stack_connexions = QStackedWidget()
        self._stack_connexions.addWidget(self._page_connexions_empile)
        self._stack_connexions.addWidget(self._tabs_connexion)
        self._appliquer_agencement_connexions()
        return self._stack_connexions

    def _appliquer_agencement_connexions(self) -> None:
        """Empile Primaire/Second (grand écran) ou les range en onglets (petit
        écran) ; dans les deux cas, cache le second serveur si le parcours
        actif n'en a pas besoin — repris à l'identique de l'ancien
        `_changer_parcours`, juste étendu aux deux agencements.
        """
        # NOTE : `QWidget.setParent()` — appelé sous le capot par `addWidget()`
        # dès que le widget change réellement de parent — masque le widget
        # comme effet de bord (« the widget becomes invisible as part of
        # changing its parent », doc Qt) ; sans `setVisible(True)` explicite
        # après coup, une carte déplacée reste invisible malgré un parent et
        # une taille corrects (constaté le 27/08/2026, page vide sans erreur).
        petit = self.width() < _SEUIL_PETIT_ECRAN_PREPARER
        if petit and self._connexions_empilees:
            self._layout_connexions_empile.removeWidget(self._carte_primaire)
            self._layout_connexions_empile.removeWidget(self._carte_second)
            self._tabs_connexion.addTab(self._carte_primaire, "Serveur principal")
            self._tabs_connexion.addTab(self._carte_second, "Second serveur")
            self._carte_primaire.setVisible(True)
            self._carte_second.setVisible(True)  # visibilité de l'ONGLET corrigée plus bas
            self._stack_connexions.setCurrentWidget(self._tabs_connexion)
            self._connexions_empilees = False
        elif not petit and self._connexions_empilees is False:
            self._tabs_connexion.removeTab(self._tabs_connexion.indexOf(self._carte_second))
            self._tabs_connexion.removeTab(self._tabs_connexion.indexOf(self._carte_primaire))
            # `insertWidget`, pas `addWidget` : le ressort posé à la construction
            # (`addStretch`) reste en fin de liste — l'ajouter APRÈS lui aurait
            # poussé les cartes sous l'espace vide au lieu de l'inverse.
            self._layout_connexions_empile.insertWidget(0, self._carte_primaire, 0)
            self._layout_connexions_empile.insertWidget(1, self._carte_second, 0)
            self._carte_primaire.setVisible(True)
            self._carte_second.setVisible(True)  # visibilité du WIDGET corrigée plus bas
            self._stack_connexions.setCurrentWidget(self._page_connexions_empile)
            self._connexions_empilees = True

        # `self._combo` n'existe pas encore lors du tout premier appel (fait
        # depuis `_build_connexions`, avant `_build_carte_parcours`) : le second
        # serveur reste alors caché par défaut, `_changer_parcours` corrige
        # l'affichage dès que le sélecteur se peuple, l'instant suivant.
        multicible = self._est_multicible() if hasattr(self, "_combo") else False
        if self._connexions_empilees:
            self._carte_second.setVisible(multicible)
        else:
            idx = self._tabs_connexion.indexOf(self._carte_second)
            self._tabs_connexion.setTabVisible(idx, multicible)
            if not multicible:
                self._tabs_connexion.setCurrentIndex(0)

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

    def _build_carte_parcours(self) -> QWidget:
        """Carte « Parcours » (Préparer, à droite des connexions) : sélecteur +
        description.

        Le sélecteur (`self._combo`) déménage sur Dérouler dès qu'on y navigue
        (voir `_placer_combo`) — `_layout_slot_combo_preparer` reste alors un
        emplacement vide plutôt qu'un trou disgracieux dans la carte.
        """
        cadre = QFrame()
        cadre.setObjectName("carteParcours")
        cadre.setStyleSheet(_style_carte("carteParcours"))
        v = QVBoxLayout(cadre)
        v.setContentsMargins(14, 10, 14, 10)
        v.setSpacing(6)

        titre = QLabel("Choisir un parcours")
        apply_title_style_to_label(titre, "section")
        v.addWidget(titre)

        self._combo = ComboParcours()
        # Par défaut, un QComboBox se dimensionne sur son item le PLUS LARGE
        # (ex. « 1 - Base saine (Ubuntu → serveur sécurisé) ») : un long titre de
        # parcours suffit à imposer sa largeur à toute la carte. Bornée à une
        # longueur de contenu raisonnable (élargie le 19/08/2026, 20 → 28, pour
        # moins tronquer les titres moyens) ; le texte affiché s'élide tout seul
        # au-delà, le menu déroulant lui s'élargit au titre le plus long
        # (`ComboParcours.showPopup` ci-dessus — même défaut que le bouton de
        # connexion juste à côté, constaté le 17/08/2026).
        self._combo.setSizeAdjustPolicy(SafeComboBox.AdjustToMinimumContentsLengthWithIcon)
        self._combo.setMinimumContentsLength(28)
        self._combo.currentIndexChanged.connect(self._changer_parcours)

        self._layout_slot_combo_preparer = QVBoxLayout()
        self._layout_slot_combo_preparer.setContentsMargins(0, 0, 0, 0)
        self._layout_slot_combo_preparer.addWidget(self._combo)
        v.addLayout(self._layout_slot_combo_preparer)

        # Fond transparent (la carte fournit cadre et couleur) et hauteur qui suit
        # le texte : sans cela, la description défilait dans la page qui défile.
        self._desc = _texte_pedagogique()
        # La description d'un parcours peut elle aussi lier le lexique.
        self._brancher_lexique(self._desc)
        v.addWidget(self._desc)
        # Le texte a une hauteur bornée à son contenu : sans ce ressort final,
        # la place restante de la carte allait au titre (QLabel extensible), d'où
        # un grand vide entre « Choisir un parcours » et le sélecteur.
        v.addStretch(1)
        return cadre

    def _build_page_derouler(self) -> QWidget:
        """Écran « Dérouler » : sommaire + détail de l'étape sélectionnée.

        L'ancien bandeau de connexion (plafonné, toujours affiché) laisse place
        à une simple pastille de rappel : sur QUEL serveur les commandes
        partent. Nécessaire précisément parce que cette connexion est dédiée et
        peut viser une machine différente de celle du reste de l'appli — sans
        ce rappel, dérouler un parcours sur le mauvais serveur passerait
        inaperçu (brique lisibilité, 27/08/2026, point 1).
        """
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)

        # Retour à « Préparer » + rappel du serveur visé : une rangée qui vit en
        # tête de la colonne des étapes (voir `_build_corps`), et non plus sous le
        # titre de la page, où elle volait une ligne à la lecture. Sommaire masqué,
        # elle passe en tête de la colonne de détail (`_appliquer_agencement`) :
        # on ne perd jamais l'accès à « Préparer ».
        self._bloc_entete = QWidget()
        self._lay_bloc_entete = QVBoxLayout(self._bloc_entete)
        self._lay_bloc_entete.setContentsMargins(0, 0, 0, 0)
        self._lay_bloc_entete.setSpacing(6)
        self._ligne_connexion = QWidget()
        entete = QHBoxLayout(self._ligne_connexion)
        entete.setContentsMargins(0, 0, 0, 0)
        self._btn_preparer = QPushButton("◀ Préparer")
        apply_button_style_to_widget(self._btn_preparer, "secondary")
        self._btn_preparer.clicked.connect(self._aller_preparer)
        entete.addWidget(self._btn_preparer)

        self._pastille_connexion = QLabel("●")
        entete.addWidget(self._pastille_connexion)
        self._lbl_connexion_derouler = QLabel("Déconnecté")
        self._lbl_connexion_derouler.setStyleSheet(f"color:{COLORS['text_secondary']};")
        entete.addWidget(self._lbl_connexion_derouler)
        entete.addStretch(1)
        self._lay_bloc_entete.addWidget(self._ligne_connexion)

        v.addWidget(self._build_corps(), 1)
        return page

    def _build_corps(self) -> QWidget:
        split = QSplitter(Qt.Horizontal)
        self._split_corps = split

        # -- Colonne gauche : sélecteur de parcours, actions globales, liste --
        self._page_sommaire = QWidget()
        vg = QVBoxLayout(self._page_sommaire)
        vg.setContentsMargins(0, 0, 0, 0)
        vg.setSpacing(8)

        self._slot_connexion_gauche = QVBoxLayout()
        self._slot_connexion_gauche.setContentsMargins(0, 0, 0, 0)
        vg.addLayout(self._slot_connexion_gauche)
        self._slot_connexion_gauche.addWidget(self._bloc_entete)
        self._connexion_a_gauche = True

        # Sélecteur de parcours : vit ICI tant qu'on est sur Dérouler (voir
        # `_placer_combo`) — changer de parcours ne demande plus de repasser
        # par Préparer (Yannis, 27/08/2026, point 5). Slot vide par défaut : le
        # combo est construit par `_build_carte_parcours`, appelée avant nous.
        self._layout_slot_combo_derouler = QVBoxLayout()
        self._layout_slot_combo_derouler.setContentsMargins(0, 0, 0, 0)
        vg.addLayout(self._layout_slot_combo_derouler)

        # Actions de PARCOURS (portent sur toutes les étapes), pas d'ÉTAPE : leur
        # place est ici, avec le sélecteur, pas dans le détail d'une étape
        # précise — regroupées à l'origine dans `_build_barre_globale`, qui
        # vivait hors de cette colonne et ne se repliait donc pas avec elle.
        ligne_globale = QHBoxLayout()
        self._btn_tout = QPushButton("Tout vérifier")
        apply_button_style_to_widget(self._btn_tout, "secondary")
        self._btn_tout.clicked.connect(self._tout_verifier)
        ligne_globale.addWidget(self._btn_tout)
        self._btn_enchainer = QPushButton("Enchaîner")
        apply_button_style_to_widget(self._btn_enchainer, "primary")
        self._btn_enchainer.clicked.connect(self._enchainer)
        ligne_globale.addWidget(self._btn_enchainer)
        vg.addLayout(ligne_globale)

        self._lbl_prog = QLabel("—")
        self._lbl_prog.setStyleSheet(f"color:{COLORS['text_secondary']};")
        # Rangée du compteur : la flèche qui masque le sommaire se range à son
        # extrémité droite (`_btn_sommaire`, ajoutée plus bas).
        self._ligne_prog = QHBoxLayout()
        self._ligne_prog.setContentsMargins(0, 0, 0, 0)
        self._ligne_prog.addWidget(self._lbl_prog)
        self._ligne_prog.addStretch(1)
        vg.addLayout(self._ligne_prog)

        # Barre de progression (remplace le seul texte « X/Y étape(s) en place » —
        # peu visible en tête de colonne, rapporté par Yannis le 27/08/2026). Pas
        # de pourcentage affiché dessus : le texte au-dessus donne déjà le compte
        # exact, la barre n'apporte qu'un repère visuel.
        self._barre_progression = BarreProgressionChapitres()
        vg.addWidget(self._barre_progression)

        # ── Choix de voie (parcours à embranchement, 12/10/2026) ──────────
        # Au-dessus de la liste : tant qu'aucune voie n'est choisie, la carte
        # pose la question et propose un bouton par voie ; une fois choisie, elle
        # se replie sur « Voie : X » et un bouton « Changer de voie ». Masquée
        # pour les parcours sans embranchement.
        self._carte_voie = CarteRepliable("Choisir votre voie", deplie=True)
        self._voie_question = _texte_pedagogique()
        self._voie_question.anchorClicked.connect(self._on_lien_clique)
        self._voie_question.highlighted.connect(
            lambda url: infobulle_lien(url, self._voie_question)
        )
        self._carte_voie.ajouter(self._voie_question)
        self._voie_boutons = QVBoxLayout()
        self._voie_boutons.setContentsMargins(0, 0, 0, 0)
        self._voie_boutons.setSpacing(GAP)
        self._carte_voie.ajouter_layout(self._voie_boutons)
        self._lbl_voie = QLabel()
        self._lbl_voie.setWordWrap(True)
        self._lbl_voie.setStyleSheet("border:none; background:transparent;")
        self._carte_voie.ajouter(self._lbl_voie)
        self._btn_changer_voie = QPushButton("Changer de voie")
        apply_button_style_to_widget(self._btn_changer_voie, "secondary")
        self._btn_changer_voie.clicked.connect(lambda: self._choisir_voie(""))
        self._carte_voie.ajouter(self._btn_changer_voie)
        vg.addWidget(self._carte_voie)
        self._carte_voie.setVisible(False)
        self._voie_detectee = ""

        self._liste = _ListeSommaire()
        self._liste.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._liste.currentRowChanged.connect(self._selectionner_ligne)
        vg.addWidget(self._liste, 1)

        # ── Lexique (brique 35) ─────────────────────────────────────────
        # Sous la liste des étapes : cette colonne a de la place à revendre,
        # et la définition reste lisible à côté du texte qui la mentionne au
        # lieu de pousser la colonne de lecture vers le bas. Panneau unique,
        # réutilisé : cliquer un lien `lexique:terme` dans n'importe quelle
        # zone pédagogique l'affiche ici. Pas de dialogue modal.
        self._carte_lexique = CarteRepliable("Lexique", deplie=True)
        self._lexique_expl = _texte_pedagogique()
        self._carte_lexique.ajouter(self._lexique_expl)
        self._carte_lexique.setVisible(False)
        vg.addWidget(self._carte_lexique)

        # -- Page « console » : la même colonne, quand le sommaire est masqué sur
        # un grand écran (voir _appliquer_agencement). Vide tant que la console
        # n'y a pas été déplacée.
        self._page_console = QWidget()
        self._page_console_layout = QVBoxLayout(self._page_console)
        self._page_console_layout.setContentsMargins(0, 0, 0, 0)

        self._gauche_stack = QStackedWidget()
        self._gauche_stack.addWidget(self._page_sommaire)
        self._gauche_stack.addWidget(self._page_console)
        split.addWidget(self._gauche_stack)

        # -- Colonne droite : détail de l'étape sélectionnée -------------------
        self._droite = droite = QWidget()
        self._vd_layout = vd = QVBoxLayout(droite)
        vd.setContentsMargins(0, 0, 0, 0)
        vd.setSpacing(8)

        # Titre et état sur UNE ligne : une rangée de moins volée à l'explication.
        # Slot de la rangée « Préparer / serveur » quand le sommaire est masqué.
        self._slot_connexion_droite = QVBoxLayout()
        self._slot_connexion_droite.setContentsMargins(0, 0, 0, 0)
        vd.addLayout(self._slot_connexion_droite)

        # Rangée d'orientation, au-dessus du titre : OÙ on en est (chapitre · étape
        # N sur M, core/presentation_etape.py), l'ÉTAT (icône + texte, plus
        # seulement une couleur), puis qui agit et avec quelle prudence — « L'appli
        # le fait », « À faire vous-même », « Demande confirmation ». Une seule
        # rangée qui passe à la ligne si elle ne tient pas : l'en-tête fait deux
        # lignes (rangée + titre) au lieu de trois. Étiquettes créées une fois,
        # montrées ou masquées à chaque étape (`_maj_situation`).
        self._rangee_pastilles = QWidget()
        flux_etat = FlowLayout(self._rangee_pastilles, marge=0, espacement=6)
        self._lbl_situation = QLabel("")
        self._lbl_situation.setStyleSheet(
            f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_SM - 1}px; "
            "font-weight:600; padding-right:6px;"
        )
        flux_etat.addWidget(self._lbl_situation)
        self._detail_etat = QLabel("")
        self._detail_etat.setStyleSheet(f"color:{COLORS['text_secondary']};")
        self._detail_etat.setToolTip(_LEGENDE_PASTILLE)
        flux_etat.addWidget(self._detail_etat)
        self._pastilles_etape = []
        for _ in range(3):
            chip = QLabel("")
            flux_etat.addWidget(chip)
            chip.setVisible(False)
            self._pastilles_etape.append(chip)
        # Même hauteur, texte centré : les éléments de la rangée restent alignés.
        for etiquette in (self._lbl_situation, self._detail_etat, *self._pastilles_etape):
            etiquette.setMinimumHeight(22)
            etiquette.setAlignment(Qt.AlignVCenter)
        vd.addWidget(self._rangee_pastilles)

        ligne_titre = QHBoxLayout()
        self._btn_sommaire = QPushButton("◀")
        self._btn_sommaire.setFixedWidth(32)
        self._btn_sommaire.setToolTip("Masquer le sommaire des étapes")
        apply_button_style_to_widget(self._btn_sommaire, "secondary")
        # Le style « secondary » partagé prévoit un padding pensé pour un texte
        # de bouton normal (5px 14px) : sur ce bouton carré de 32px, il ne
        # laisse quasiment aucune largeur au glyphe, qui disparaît (rapporté
        # comme « carré blanc sans logo »). Padding resserré pour CE bouton
        # seulement — common_styles.py (projet GUSH) n'est pas touché.
        self._btn_sommaire.setStyleSheet(
            self._btn_sommaire.styleSheet()
            + "QPushButton { padding: 4px 0px; font-size: 14px; font-weight: 600; }"
        )
        self._btn_sommaire.clicked.connect(self._basculer_sommaire)
        self._btn_sommaire.setFixedHeight(26)
        self._ligne_prog.addWidget(self._btn_sommaire)
        self._ligne_titre = ligne_titre
        self._detail_titre = QLabel("Sélectionnez une étape")
        apply_title_style_to_label(self._detail_titre, "section")
        # Titre de l'étape LUE : plus affirmé que le style "section" par défaut
        # (rapporté trop pâle par Yannis le 27/08/2026 — il se distinguait à peine
        # du reste de la colonne alors que c'est le repère principal de lecture).
        self._detail_titre.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-size:17px; font-weight:700;"
        )
        ligne_titre.addWidget(self._detail_titre)

        # Fil d'Ariane (sommaire masqué) : « précédente | actuelle | suivante ».
        # Le sommaire masqué fait perdre le repère qu'offrait la liste — ce fil
        # le remplace sans reprendre toute la largeur. Titre courant jamais
        # tronqué (voir _ajuster_fil_ariane) : c'est la seule information que
        # cette rangée ne peut pas se permettre de perdre.
        self._fil_ariane = QWidget()
        self._fil_layout = fil = QHBoxLayout(self._fil_ariane)
        fil.setContentsMargins(0, 0, 0, 0)
        fil.setSpacing(6)

        self._fil_bloc_prec = QWidget()
        hp = QHBoxLayout(self._fil_bloc_prec)
        hp.setContentsMargins(0, 0, 0, 0)
        hp.setSpacing(4)
        self._fil_prec = QLabel()
        self._fil_prec.setStyleSheet(f"color:{COLORS['text_light']}; font-size:12px;")
        hp.addWidget(self._fil_prec)
        self._fil_prec_opt = QLabel("(optionnelle)")
        self._fil_prec_opt.setStyleSheet(f"color:{COLORS['text_light']}; font-size:10px;")
        hp.addWidget(self._fil_prec_opt)
        sep_prec = QLabel("│")
        sep_prec.setStyleSheet(f"color:{COLORS['border']};")
        hp.addWidget(sep_prec)
        fil.addWidget(self._fil_bloc_prec)

        self._fil_actuelle = QLabel()
        self._fil_actuelle.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-weight:600; font-size:13px;"
        )
        fil.addWidget(self._fil_actuelle)
        self._fil_actuelle_opt = QLabel("(optionnelle)")
        self._fil_actuelle_opt.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:10px;")
        fil.addWidget(self._fil_actuelle_opt)

        self._fil_bloc_suiv = QWidget()
        hs = QHBoxLayout(self._fil_bloc_suiv)
        hs.setContentsMargins(0, 0, 0, 0)
        hs.setSpacing(4)
        self._fil_sep_suiv = sep_suiv = QLabel("│")
        sep_suiv.setStyleSheet(f"color:{COLORS['border']};")
        hs.addWidget(sep_suiv)
        self._fil_suiv = QLabel()
        self._fil_suiv.setStyleSheet(f"color:{COLORS['text_light']}; font-size:12px;")
        hs.addWidget(self._fil_suiv)
        self._fil_suiv_opt = QLabel("(optionnelle)")
        self._fil_suiv_opt.setStyleSheet(f"color:{COLORS['text_light']}; font-size:10px;")
        hs.addWidget(self._fil_suiv_opt)
        fil.addWidget(self._fil_bloc_suiv)

        self._fil_ariane.setVisible(False)
        ligne_titre.addWidget(self._fil_ariane)

        ligne_titre.addStretch(1)
        vd.addLayout(ligne_titre)

        self._scroll_area = QScrollArea()
        self._scroll_area.setWidgetResizable(True)
        self._scroll_area.setFrameShape(QFrame.NoFrame)
        self._scroll_area.setStyleSheet("QScrollArea { background:transparent; }")
        
        contenu_scroll = QWidget()
        v_scroll = QVBoxLayout(contenu_scroll)
        v_scroll.setContentsMargins(0, 0, 0, 0)
        v_scroll.setSpacing(10)

        # ── Bloc 1 : essentiel (toujours visible si rempli, jamais replié) ──
        self._carte_essentiel, self._essentiel_expl = _construire_bandeau_verrouille(
            "L'essentiel"
        )
        self._carte_essentiel.setVisible(False)
        v_scroll.addWidget(self._carte_essentiel)

        # ── Bloc 2a : explication seule (parcours sans `essentiel`) ──────
        # Pas de bandeau ici : ce chemin n'a rien à replier, c'est tout le
        # texte de l'étape d'un bloc — un cadre autour n'ajouterait rien.
        self._explication_native = _texte_pedagogique()
        self._explication_native.setVisible(False)
        v_scroll.addWidget(self._explication_native)

        # ── Bloc 2 : ce qui va se passer (commandes), juste après l'essentiel ─
        # Remonté au-dessus de « En détail » : au moment d'appuyer sur « Exécuter »,
        # la commande doit être sous les yeux, pas au bout d'un long texte.
        # Pas de zone de défilement propre : toute la colonne défile déjà, un
        # second ascenseur au milieu serait une gêne. Chaque commande garde son
        # ascenseur HORIZONTAL (monospace sans retour à la ligne). L'indice
        # (nombre de commandes, « — sensible ») est posé par `_maj_detail_cmds`,
        # seul endroit qui connaît le contenu réel de l'étape affichée.
        self._carte_commandes = CarteRepliable("Ce qui va se passer", deplie=True)
        self._cmds_container = QWidget()
        v_cmds = QVBoxLayout(self._cmds_container)
        v_cmds.setContentsMargins(0, 0, 0, 0)
        v_cmds.setSpacing(4)
        self._carte_commandes.ajouter(self._cmds_container)
        self._carte_commandes.setVisible(False)
        v_scroll.addWidget(self._carte_commandes)

        # ── Bloc 2b : détail en carte repliable (si essentiel présent) ───
        self._carte_detail = CarteRepliable("En détail", deplie=True)
        self._detail_expl_carte = _texte_pedagogique()
        self._carte_detail.ajouter(self._detail_expl_carte)
        self._carte_detail.setVisible(False)
        v_scroll.addWidget(self._carte_detail)

        # ── Bloc 3 : pour aller plus loin (replié par défaut) ────────────
        self._carte_plus_loin = CarteRepliable("Pour aller plus loin", deplie=False)
        self._plus_loin_expl = _texte_pedagogique()
        self._carte_plus_loin.ajouter(self._plus_loin_expl)
        self._carte_plus_loin.setVisible(False)
        v_scroll.addWidget(self._carte_plus_loin)

        self._carte_blocs = CarteRepliable("À coller manuellement", deplie=True)
        self._blocs_container = QWidget()
        v_blocs = QVBoxLayout(self._blocs_container)
        v_blocs.setContentsMargins(0, 0, 0, 0)
        v_blocs.setSpacing(6)
        self._carte_blocs.ajouter(self._blocs_container)
        self._carte_blocs.setVisible(False)
        v_scroll.addWidget(self._carte_blocs)

        # ── Bloc 5 : aide en cas d'échec ─────────────────────────────────
        # Visible et repliée dès que l'étape a une aide (pas seulement si elle
        # a déjà échoué) : « on sait que ce recours existe » vaut mieux que de
        # le découvrir la première fois en pleine panne. `_maj_detail_boutons`
        # la déplie automatiquement sur ECHOUEE — décision prise avec Yannis
        # le 27/08/2026 (brique lisibilité, point 3).
        self._carte_echec = CarteRepliable("Si ça échoue", deplie=False, niveau="probleme")
        self._carte_echec_expl = _texte_pedagogique()
        self._carte_echec.ajouter(self._carte_echec_expl)
        self._carte_echec.setVisible(False)
        v_scroll.addWidget(self._carte_echec)

        # ── Bloc 6 : bilan (succès / déjà fait) ─────────────────────────
        self._carte_bilan = CarteRepliable(
            "Ce qui vient de se passer", deplie=True, niveau="reussite"
        )
        self._carte_bilan_expl = _texte_pedagogique()
        self._carte_bilan.ajouter(self._carte_bilan_expl)
        self._carte_bilan.setVisible(False)
        v_scroll.addWidget(self._carte_bilan)

        v_scroll.addStretch(1)

        # Tous les textes pédagogiques passent leurs liens par la page : les
        # `lexique:` ouvrent le panneau, le web part vers le navigateur — y
        # compris ceux du panneau lui-même (renvois entre définitions).
        for zone in (
            self._essentiel_expl,
            self._explication_native,
            self._detail_expl_carte,
            self._plus_loin_expl,
            self._carte_echec_expl,
            self._carte_bilan_expl,
            self._lexique_expl,
        ):
            self._brancher_lexique(zone)

        # Largeur de lecture bornée : sur un grand écran, la colonne de détail
        # peut dépasser 1100 px et étirer les lignes de texte bien au-delà du
        # confortable (~65-85 caractères) — constaté le 27/08/2026. `contenu_scroll`
        # est plafonné et casé à gauche dans un conteneur qui, lui, prend toute
        # la largeur disponible (sinon la zone de défilement le recentrerait).
        contenu_scroll.setMaximumWidth(820)
        enveloppe = QWidget()
        h_enveloppe = QHBoxLayout(enveloppe)
        h_enveloppe.setContentsMargins(0, 0, 0, 0)
        h_enveloppe.addWidget(contenu_scroll, 1)
        self._scroll_area.setWidget(enveloppe)

        barre_widget = QWidget()
        barre = FlowLayout(barre_widget, marge=0, espacement=8)

        self._btn_precedent = QPushButton("◀ Précédent")
        apply_button_style_to_widget(self._btn_precedent, "secondary")
        self._btn_precedent.setToolTip("Accéder à l'étape précédente")
        self._btn_precedent.clicked.connect(self._etape_precedente)
        barre.addWidget(self._btn_precedent)

        self._chk_manuelle = QCheckBox("C'est fait")
        self._chk_manuelle.toggled.connect(self._cocher_manuelle)
        barre.addWidget(self._chk_manuelle)

        # Seul moyen, pour une étape manuelle, d'atteindre Etat.ECHOUEE : sans
        # lui, `aide_echec` ne s'affiche JAMAIS sur ce type d'étape — `executer()`
        # (core/parcours.py) court-circuite les étapes manuelles avant d'atteindre
        # `_exec_verification`, seul autre chemin vers ECHOUEE. Réversible en
        # cochant « C'est fait » ensuite, comme pour toute étape.
        self._btn_echec_manuelle = QPushButton("Ça n'a pas marché")
        apply_button_style_to_widget(self._btn_echec_manuelle, "secondary")
        self._btn_echec_manuelle.clicked.connect(self._signaler_echec_manuelle)
        barre.addWidget(self._btn_echec_manuelle)

        self._btn_verifier = QPushButton("Vérifier")
        apply_button_style_to_widget(self._btn_verifier, "secondary")
        self._btn_verifier.clicked.connect(self._verifier_courante)
        barre.addWidget(self._btn_verifier)

        self._btn_executer = QPushButton("Exécuter")
        apply_button_style_to_widget(self._btn_executer, "primary")
        self._btn_executer.clicked.connect(self._executer_courante)
        barre.addWidget(self._btn_executer)

        self._btn_passer = QPushButton("Passer")
        apply_button_style_to_widget(self._btn_passer, "secondary")
        self._btn_passer.clicked.connect(self._passer_courante)
        barre.addWidget(self._btn_passer)

        self._btn_suivant = QPushButton("Suivant ▶")
        apply_button_style_to_widget(self._btn_suivant, "secondary")
        self._btn_suivant.setToolTip("Accéder à l'étape suivante")
        self._btn_suivant.clicked.connect(self._etape_suivante)
        barre.addWidget(self._btn_suivant)

        # La console n'est plus plafonnée : Yannis l'a jugée trop importante
        # pour rester cachée à un moment, un logiciel qui sert à APPRENDRE
        # gagne à montrer ce que le serveur répond (27/08/2026, brique
        # lisibilité). Elle vit dans un `QSplitter` avec le bas de la colonne
        # (barre d'action + console) : l'utilisateur choisit lui-même combien
        # de place elle prend, et `setCollapsible(1, False)` l'empêche de
        # disparaître en glissant la poignée à fond.
        self._bas_droite = QWidget()
        self._v_bas_droite = QVBoxLayout(self._bas_droite)
        self._v_bas_droite.setContentsMargins(0, 0, 0, 0)
        self._v_bas_droite.setSpacing(8)

        # Ruban d'action : ce que le bouton va faire, en mots, collé aux boutons.
        # Les commandes elles-mêmes sont dans la zone défilante, souvent hors
        # écran au moment d'appuyer sur « Exécuter » ; leurs `legende` (une phrase
        # chacune) voyagent donc jusqu'ici. Rempli par `_maj_ruban`.
        self._ruban = QFrame()
        self._ruban.setObjectName("rubanAction")
        # Titre et texte : l'un sous l'autre, ou sur UNE ligne quand ils y tiennent
        # (`_agencer_zone_action`) — une ligne de moins à l'écran.
        v_ruban = QBoxLayout(QBoxLayout.TopToBottom, self._ruban)
        self._lay_ruban = v_ruban
        v_ruban.setContentsMargins(12, 6, 12, 6)
        v_ruban.setSpacing(6)
        self._ruban_titre = QLabel("")
        self._ruban_titre.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-weight:700; border:none; background:transparent;"
        )
        v_ruban.addWidget(self._ruban_titre, 0, Qt.AlignTop)
        self._ruban_texte = QLabel("")
        self._ruban_texte.setTextFormat(Qt.RichText)
        self._ruban_texte.setWordWrap(True)
        self._ruban_texte.setStyleSheet(
            f"color:{COLORS['text_primary']}; border:none; background:transparent;"
        )
        v_ruban.addWidget(self._ruban_texte, 1)

        # Ruban et boutons forment une « zone d'action » : l'un sous l'autre, ou
        # côte à côte quand le ruban tient sur une ligne ET que la largeur le permet.
        self._zone_action = QWidget()
        self._lay_action = QBoxLayout(QBoxLayout.TopToBottom, self._zone_action)
        self._lay_action.setContentsMargins(0, 0, 0, 0)
        self._lay_action.setSpacing(8)
        self._lay_action.addWidget(self._ruban, 1)
        self._lay_action.addWidget(barre_widget, 0)
        self._barre_actions = barre_widget
        self._largeur_ruban = 0       # largeur naturelle du ruban sur une ligne
        self._v_bas_droite.addWidget(self._zone_action)
        self._couleur_ruban = ""
        self._maj_style_ruban(COLORS["primary"])

        self._principal_courant = ""   # bouton mis en avant (voir _maj_ruban)
        self._carte_prioritaire = None  # carte montée en tête de détail (voir _placer_carte_prioritaire)
        self._v_scroll = v_scroll

        self._console = StreamConsole()
        self._console.setMinimumHeight(110)
        self._v_bas_droite.addWidget(self._console, 1)

        # Console repliée au repos : une ligne (état + dernière ligne reçue) tant
        # que rien ne se passe, dépliée d'elle-même dès qu'une commande tourne.
        # Voir `_montrer_console_auto` / `_planifier_repli` / `_appliquer_repli_console`.
        self._console.activer_repli()
        self._console.bascule_demandee.connect(self._on_bascule_console)
        self._console_replie = True          # état voulu (hors mode « console à gauche »)
        self._console_epinglee = False       # dépliée à la main, ou après un échec : on n'y touche pas
        self._console_ouverte_auto = False   # dépliée par l'appli : elle la replie après coup
        self._hauteur_console = 0            # hauteur dépliée, à restaurer
        self._timer_repli = QTimer(self)
        self._timer_repli.setSingleShot(True)
        self._timer_repli.timeout.connect(self._replier_si_inactif)

        self._split_droite = QSplitter(Qt.Vertical)
        self._split_droite.addWidget(self._scroll_area)
        self._split_droite.addWidget(self._bas_droite)
        self._split_droite.setCollapsible(0, False)
        self._split_droite.setCollapsible(1, False)
        self._split_droite.setStretchFactor(0, 3)
        self._split_droite.setStretchFactor(1, 2)
        # Proportion de départ explicite : sans elle, un QSplitter se répartit
        # selon le sizeHint de ses enfants — celui de la console (StreamConsole)
        # dépasse largement celui d'un ScrollArea vide, qui se retrouve écrasé
        # à l'ouverture (constaté le 27/08/2026). Valeurs en ratio, pas en
        # pixels réels : Qt les met à l'échelle de la largeur disponible.
        self._split_droite.setSizes([620, 260])
        vd.addWidget(self._split_droite, 1)
        # Les tailles réelles n'existent qu'une fois la page affichée.
        QTimer.singleShot(0, self._appliquer_repli_console)
        split.addWidget(droite)

        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 5)
        return split

    # ======================================================================
    #                        SOMMAIRE (bouton ◀/▶) / AGENCEMENT
    # ======================================================================
    def _basculer_sommaire(self) -> None:
        """Bouton ☰ : montre/masque la colonne des étapes (voir _appliquer_agencement)."""
        if self._sommaire_visible:
            self._tailles_sommaire_ouvert = self._split_corps.sizes()
        self._sommaire_visible = not self._sommaire_visible
        self._appliquer_agencement()

    def _appliquer_agencement(self) -> None:
        """Replace liste/console selon l'état du sommaire × la largeur de la fenêtre.

        Sommaire visible : agencement d'origine (liste | détail + console, cette
        dernière dans le `QSplitter` vertical `_split_droite`). Masqué sur un
        grand écran (largeur ≥ `_SEUIL_GRAND_ECRAN`) : la console quitte ce
        splitter pour prendre la colonne ENTIÈRE que le sommaire libère plutôt
        que de rester tassée sous le détail — elle montre déjà ce que le
        sommaire ferait perdre en repère (les commandes en cours), et ça rend
        au détail (texte + code) toute la hauteur, qui lui manque plus que la
        largeur. Masqué sur un écran étroit : la console reste sous le détail
        (toujours visible, jamais réduite à zéro — `setCollapsible(1, False)`),
        seule la colonne des étapes disparaît.

        Appelée au clic du bouton ◀/▶, et — tant que le sommaire reste masqué —
        à chaque redimensionnement (`resizeEvent`) pour basculer automatiquement
        en franchissant le seuil.
        """
        grand_ecran = self.width() >= _SEUIL_GRAND_ECRAN
        console_a_gauche = (not self._sommaire_visible) and grand_ecran

        if console_a_gauche and self._console.parent() is not self._page_console:
            self._v_bas_droite.removeWidget(self._console)
            self._page_console_layout.addWidget(self._console, 1)
            # Le bas de la colonne de droite (barre d'action) n'a plus besoin
            # que de sa hauteur naturelle : tout le reste revient au détail.
            total = sum(self._split_droite.sizes()) or 1000
            self._split_droite.setSizes([total, 1])
            self._appliquer_repli_console()
        elif not console_a_gauche and self._console.parent() is not self._bas_droite:
            self._page_console_layout.removeWidget(self._console)
            self._v_bas_droite.addWidget(self._console, 1)
            self._appliquer_repli_console()

        self._gauche_stack.setCurrentWidget(
            self._page_console if console_a_gauche else self._page_sommaire
        )

        if self._sommaire_visible:
            self._split_corps.setSizes(self._tailles_sommaire_ouvert or [300, 700])
        elif console_a_gauche:
            total = sum(self._split_corps.sizes()) or 1000
            self._split_corps.setSizes([total // 3, total - total // 3])
        else:
            self._split_corps.setSizes([0, sum(self._split_corps.sizes())])

        # « Préparer » suit la colonne qui reste visible.
        if self._sommaire_visible != self._connexion_a_gauche:
            ancien, nouveau = (
                (self._slot_connexion_droite, self._slot_connexion_gauche)
                if self._sommaire_visible
                else (self._slot_connexion_gauche, self._slot_connexion_droite)
            )
            ancien.removeWidget(self._bloc_entete)
            nouveau.addWidget(self._bloc_entete)
            self._connexion_a_gauche = self._sommaire_visible
            # La flèche du sommaire suit : à droite du compteur d'étapes quand la
            # colonne est là, en tête de la colonne de détail quand elle est masquée
            # (c'est alors le seul moyen de la rouvrir).
            if self._sommaire_visible:
                self._ligne_titre.removeWidget(self._btn_sommaire)
                self._ligne_prog.addWidget(self._btn_sommaire)
            else:
                self._ligne_prog.removeWidget(self._btn_sommaire)
                self._ligne_titre.insertWidget(0, self._btn_sommaire)

        self._btn_sommaire.setText("◀" if self._sommaire_visible else "▶")
        self._btn_sommaire.setToolTip(
            "Masquer le sommaire des étapes"
            if self._sommaire_visible
            else "Afficher le sommaire des étapes"
        )

        # Titre discret (sommaire visible, la liste donne déjà le contexte) ou
        # fil d'Ariane (sommaire masqué, voir _ajuster_fil_ariane).
        self._detail_titre.setVisible(self._sommaire_visible)
        self._fil_ariane.setVisible(not self._sommaire_visible)
        self._ajuster_fil_ariane()

    # ======================================================================
    #                        CONSOLE REPLIÉE AU REPOS
    # ======================================================================
    def _appliquer_repli_console(self) -> None:
        """Pose la console selon l'état voulu (`_console_replie`) et sa place.

        Repliée : seul son en-tête reste (état, dernière ligne, Stop), la zone de
        lecture récupère le reste de la colonne. Dépliée : hauteur d'avant le repli,
        ou 40 % de la colonne la première fois. Dans la colonne de gauche (sommaire
        masqué sur grand écran), elle a toute la place : jamais repliée là.
        """
        a_gauche = self._console.parent() is self._page_console
        replie = self._console_replie and not a_gauche
        self._console.set_repli_visible(not a_gauche)
        self._console.set_replie(replie)
        self._console.setMinimumHeight(0 if (replie or a_gauche) else 110)
        poignee = self._split_droite.handle(1)
        if poignee is not None:
            poignee.setEnabled(not replie)
        if a_gauche:
            return
        total = sum(self._split_droite.sizes()) or 1000
        if replie:
            self._split_droite.setSizes([total, 0])
        else:
            haut = self._hauteur_console or total * 2 // 5
            self._split_droite.setSizes([total - haut, haut])

    def _poser_repli(self, replie: bool) -> None:
        if replie == self._console_replie:
            return
        if replie and self._console.parent() is self._bas_droite:
            # Retient la hauteur choisie, pour la rendre à la prochaine ouverture.
            self._hauteur_console = self._split_droite.sizes()[1]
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
        self._appliquer_agencement_preparer()
        self._appliquer_agencement_connexions()
        self._agencer_zone_action()
        if not self._sommaire_visible:
            self._appliquer_agencement()

    # ======================================================================
    #                            PARCOURS / SÉLECTION
    # ======================================================================
    def _peupler_parcours(self):
        """Remplit le sélecteur en GROUPANT par catégorie (brique 25).

        Deux sous-titres non sélectionnables séparent l'installation d'un serveur
        des fiches d'usage, au lieu d'une liste plate où « Base saine » et
        « Publier un service avec NPM » se mélangeraient. L'id du parcours est porté
        par la donnée de l'item (`currentData`) : les en-têtes décalent les index,
        donc on ne se repère plus jamais par le numéro de ligne.
        """
        self._combo.blockSignals(True)
        self._combo.clear()
        premier_selectionnable = -1
        for cat_id, cat_titre in _CATEGORIES:
            groupe = [c for c in self._parcours_charges
                      if getattr(c[0], "categorie", "installation") == cat_id]
            if not groupe:
                continue
            self._ajouter_entete_combo(cat_titre)
            for parcours, _etat, _checks in groupe:
                self._combo.addItem(parcours.titre, parcours.parcours_id)
                if premier_selectionnable < 0:
                    premier_selectionnable = self._combo.count() - 1
        self._combo.blockSignals(False)

        if premier_selectionnable >= 0:
            self._combo.setCurrentIndex(premier_selectionnable)  # → _changer_parcours
        else:
            self._desc.setHtml(render_markdown("_Aucun parcours disponible._"))

    def _ajouter_entete_combo(self, titre: str):
        """Ajoute un sous-titre de groupe non sélectionnable dans le sélecteur."""
        self._combo.addItem(titre)
        idx = self._combo.count() - 1
        self._combo.setItemData(idx, None)
        item = self._combo.model().item(idx)
        if item is not None:
            item.setEnabled(False)
            font = item.font()
            font.setWeight(QFont.DemiBold)
            item.setFont(font)

    def _parcours_courant(self):
        pid = self._combo.currentData()
        if pid is None:
            return None
        for charge in self._parcours_charges:
            if charge[0].parcours_id == pid:
                return charge
        return None

    # ------------------------------------------------- contrat set_params
    def set_params(self, parcours_id: str = "", **_ignore):
        """Sélectionne un parcours donné (lien « Guide » d'une autre page, brique 25).

        `main_window._open_page` appelle cette méthode quand une page ouvre
        Installation & guides sur une fiche précise
        (`open_page("installation", parcours_id="usage_npm")`). Id inconnu →
        aucun changement, jamais d'erreur.

        Envoie directement sur Dérouler si tout est déjà prêt (connexion(s)
        déjà établie(s) pour ce parcours) — sinon laisse sur Préparer, où la
        connexion manquante est visible.
        """
        if not parcours_id:
            return
        for i in range(self._combo.count()):
            if self._combo.itemData(i) == parcours_id:
                self._combo.setCurrentIndex(i)  # → _changer_parcours
                break
        else:
            return
        if not doit_revenir_a_preparer(
            primaire_connecte=self.is_connected(),
            parcours_multicible=self._est_multicible(),
            second_connecte=self._second_connecte(),
            parcours_id=parcours_id,
        ):
            self._aller_derouler()

    def _changer_parcours(self, _idx):
        # Une commande d'installation déjà lancée continue côté serveur. Ne
        # permettons pas de remplacer son moteur et de mélanger ses signaux avec
        # un autre parcours tant qu'elle n'a pas atteint un état terminal.
        if self._operation_en_cours():
            ancien_id = self._engine.parcours.parcours_id
            self._combo.blockSignals(True)
            for i in range(self._combo.count()):
                if self._combo.itemData(i) == ancien_id:
                    self._combo.setCurrentIndex(i)
                    break
            self._combo.blockSignals(False)
            show_error(
                self,
                "Opération en cours",
                "Attendez la fin de la commande en cours avant de changer de parcours.",
            )
            return
        courant = self._parcours_courant()
        if courant is None:
            return
        parcours, _etat, _checks = courant
        self._desc.setHtml(render_markdown(parcours.description))
        self._maj_champs_optionnels(parcours)
        self._voie_detectee = ""
        self._maj_carte_voie(parcours)

        # Empile/onglets + visibilité du second serveur selon le parcours actif.
        self._appliquer_agencement_connexions()

        # Changer de parcours réinitialise le moteur
        self._engine = None
        self._console.clear()
        if self.is_connected():
            if self._fake:
                # Chaque parcours factice porte ses propres marqueurs/fixtures.
                # Une connexion créée pour le parcours précédent ne doit pas
                # être réutilisée après un changement de sélection.
                if self._ssh_second is not None:
                    self._ssh_second.disconnect()
                    self._ssh_second = None
                self._se_connecter()
            else:
                self._construire_moteur()
        else:
            self._afficher_etapes_vierges(parcours)
            # En lecture sans connexion, le détail suit le nouveau parcours.
            if self._lecture_sans_connexion and self._row_to_etape:
                self._liste.setCurrentRow(min(self._row_to_etape))
        self._maj_disponibilite()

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
            show_error(
                self,
                "Second serveur non connecté",
                "Cette étape s'exécute sur le second serveur. Renseignez-le puis "
                "connectez-vous dans l'onglet « Second serveur » (en haut à gauche).",
            )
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
        if self._fake and courant is not None:
            _parcours, fake_etat, fake_checks = courant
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
        if self._fake and courant is not None:
            _parcours, fake_etat, fake_checks = courant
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
        # « Parcourir le serveur… » de la racine des données suit la connexion.
        self._in_apps_data_root.actualiser_etat()
        if etat == "connecté":
            self._lbl_conn.setText("Connecté")
            self._lbl_conn.setStyleSheet(f"color:{COLORS['success']};")
            if self.is_connected():
                self._construire_moteur()
        elif etat.startswith("erreur"):
            self._lbl_conn.setText(etat)
            self._lbl_conn.setStyleSheet(f"color:{COLORS['danger']};")
            self._sudo_pw_par_cible.pop("primaire", None)
        elif etat == "déconnecté":
            self._lbl_conn.setText("Déconnecté")
            self._lbl_conn.setStyleSheet(f"color:{COLORS['text_secondary']};")
            self._sudo_pw_par_cible.pop("primaire", None)
        else:
            self._lbl_conn.setText(etat.capitalize())
        self._maj_disponibilite()

    def _on_etat_connexion_second(self, etat: str):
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
            voie=voie_memorisee(self._config, parcours),
        )
        # Clé publique de CE PC, cherchée par le check « clé SSH » de Base saine
        # (jeton `__CLE_PC__`). Sans clé sur ce PC, le défaut du moteur ne
        # correspond à aucune ligne : l'étape reste à faire.
        self._engine.definir_jeton("__CLE_PC__", self._motif_cle_du_pc())
        self._engine.etat_change.connect(self._on_etat_change)
        self._engine.sortie.connect(self._on_sortie)
        self._engine.progression.connect(self._on_progression)
        self._rendre_etapes(parcours)
        # Aucune voie choisie : regarder (sans sudo, lecture seule) si l'une est
        # déjà installée sur ce serveur, pour la signaler dans la carte de choix.
        if parcours.embranchement is not None and not self._engine.voie:
            moteur = self._engine
            self._engine.detecter_voie(
                lambda v, m=moteur: self._sur_voie_detectee(m, v)
            )

    # ------------------------------------------------------------ voies
    def _voie_affichee(self, parcours) -> str:
        """Voie du parcours affiché : celle du moteur s'il existe, sinon celle
        mémorisée dans le profil (liste montrée avant connexion)."""
        if self._engine is not None and self._engine.parcours is parcours:
            return self._engine.voie
        return voie_memorisee(self._config, parcours)

    def _etapes_affichees(self, parcours) -> list:
        """Tronc commun + étapes de la voie choisie (toutes, sans embranchement).
        Même règle que le moteur (`core.parcours.etapes_de_la_voie`), utilisable
        avant la connexion, quand le moteur n'existe pas encore."""
        return etapes_de_la_voie(parcours, self._voie_affichee(parcours))

    def _maj_carte_voie(self, parcours) -> None:
        """(Re)construit la carte de choix selon l'état : question + boutons tant
        qu'aucune voie n'est choisie, « Voie : X » + « Changer de voie » ensuite."""
        emb = parcours.embranchement
        self._carte_voie.setVisible(emb is not None)
        if emb is None:
            return
        while self._voie_boutons.count():
            item = self._voie_boutons.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        voie = self._voie_affichee(parcours)
        choisie = emb.voie(voie)
        self._voie_question.setVisible(choisie is None)
        self._lbl_voie.setVisible(choisie is not None)
        self._btn_changer_voie.setVisible(choisie is not None)
        if choisie is not None:
            self._carte_voie.set_titre("Votre voie")
            self._lbl_voie.setText(
                f"<b>{choisie.titre}</b> — seules ses étapes sont affichées. "
                "Changer de voie ne modifie rien sur le serveur."
            )
            return
        self._carte_voie.set_titre("Choisir votre voie")
        self._voie_question.setHtml(render_markdown(emb.question))
        # La voie mise en avant (déjà installée, sinon recommandée) vient en
        # PREMIER. L'ordre de `emb.voies`, lui, reste celui de la détection
        # (la voie modulaire avant le VPN seul, puisqu'elle contient wg-easy) :
        # deux besoins différents, qu'on ne mélange pas.
        en_avant = self._voie_detectee or emb.recommandee
        for v in sorted(emb.voies, key=lambda v: v.voie_id != en_avant):
            texte = v.titre
            if v.voie_id == self._voie_detectee:
                texte += " — déjà installée sur ce serveur"
            elif v.voie_id == emb.recommandee and not self._voie_detectee:
                texte += " (recommandée)"
            bouton = QPushButton(texte)
            apply_button_style_to_widget(bouton, "primary" if v.voie_id == en_avant else "secondary")
            bouton.clicked.connect(lambda _=False, vid=v.voie_id: self._choisir_voie(vid))
            self._voie_boutons.addWidget(bouton)
            # Le résumé (pour qui, ce que ça demande) est ce qui aide à choisir :
            # visible sous le bouton, pas caché dans une infobulle.
            if v.resume:
                resume = QLabel(render_markdown(v.resume))
                resume.setTextFormat(Qt.RichText)
                resume.setWordWrap(True)
                resume.setStyleSheet(
                    f"color:{COLORS['text_secondary']}; border:none; background:transparent;"
                )
                self._voie_boutons.addWidget(resume)

    def _sur_voie_detectee(self, moteur, voie_id: str) -> None:
        # Réponse d'un moteur remplacé entre-temps (changement de parcours) : ignorée.
        if moteur is not self._engine or not voie_id:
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
        memoriser_voie(self._config, parcours, voie_id)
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

        row_idx = 0
        derniere_section = None

        visibles = self._etapes_affichees(parcours)
        chaps = chapitres(visibles)
        chapitre_de = {eid: i for i, c in enumerate(chaps) for eid in c.etape_ids}
        self._chapitres_liste = [[c, None] for c in chaps]

        for numero, etape in enumerate(visibles, start=1):

            # N'affiche une section que lorsqu'elle change
            if etape.section and etape.section != derniere_section:
                derniere_section = etape.section

                item_sec = QListWidgetItem(etape.section)
                item_sec.setFlags(Qt.NoItemFlags)

                font = item_sec.font()
                font.setCapitalization(QFont.SmallCaps)
                font.setWeight(QFont.DemiBold)
                item_sec.setFont(font)

                item_sec.setForeground(QBrush(QColor(COLORS["text_secondary"])))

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
        ligne = QWidget()

        h = QHBoxLayout(ligne)
        h.setContentsMargins(6, 4, 6, 4)
        h.setSpacing(8)

        # Numéro d'étape (position dans le parcours, en-têtes de chapitre exclues) :
        # repère demandé par Yannis le 27/08/2026, absent jusqu'ici — rien ne disait
        # « vous en êtes à l'étape 7 sur 20 » avant de dérouler la liste entière.
        # `font-variant-numeric` (chiffres tabulaires) n'existe pas dans le CSS
        # que le moteur de style Qt comprend — `[Qt-WARNING] Unknown property
        # font-variant-numeric` dans la console, rapporté par Yannis le
        # 28/08/2026. Une largeur fixe suffit à empêcher les nombres de faire
        # bouger la pastille juste à côté, sans avoir besoin de vrais chiffres
        # tabulaires.
        lbl_numero = QLabel(str(numero))
        lbl_numero.setStyleSheet(f"color:{COLORS['text_light']}; font-size:11px;")
        lbl_numero.setFixedWidth(16)
        lbl_numero.setAlignment(Qt.AlignRight | Qt.AlignTop)
        h.addWidget(lbl_numero)

        # Pastille d'état
        pastille = QLabel()
        etat = self._engine.etat(etape.etape_id) if self._engine else Etat.NON_VERIFIEE
        pastille.setFixedWidth(16)
        pastille.setAlignment(Qt.AlignCenter)
        _style_pastille_liste(pastille, etat)
        pastille.setToolTip(_LEGENDE_PASTILLE)
        self._pastilles[etape.etape_id] = pastille
        h.addWidget(pastille)

        # Badge multicible
        cible = getattr(etape, "cible", "primaire")
        if self._est_multicible():
            txt_badge = {"primaire": "[Serveur principal]", "locale": "[Ce PC]"}.get(
                cible, "[Second serveur]")
            badge = QLabel(txt_badge)
            col_badge = COLORS["info"] if cible == "primaire" else COLORS["warning"]
            badge.setStyleSheet(
                f"color:{col_badge}; font-weight:bold; font-size:11px;"
            )
            h.addWidget(badge)

        # Bloc texte (titre + éventuel sous-titre)
        bloc = QWidget()
        v = QVBoxLayout(bloc)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(1)

        titre = QLabel(etape.titre)
        titre.setWordWrap(True)
        titre.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-weight:500;"
        )
        v.addWidget(titre)

        sous_titre = getattr(etape, "sous_titre", None)
        if sous_titre:
            resume = QLabel(sous_titre)
            resume.setWordWrap(True)
            resume.setStyleSheet(
                f"color:{COLORS['text_secondary']}; font-size:11px;"
            )
            v.addWidget(resume)

        h.addWidget(bloc, 1)

        # Étiquette de droite : qui agit (« à la main » = geste à faire soi-même,
        # sinon l'appli s'en charge) et le caractère facultatif de l'étape.
        etiquettes = []
        if etape.type == "manuelle":
            etiquettes.append("à la main")
        if etape.optionnelle:
            etiquettes.append("optionnelle")
        if etiquettes:
            opt = QLabel(" · ".join(etiquettes))
            opt.setStyleSheet(
                f"color:{COLORS['text_light']}; font-size:11px;"
            )
            h.addWidget(opt)

        return ligne


    def _etape_par_ligne(self, row: int):
        return self._row_to_etape.get(row)


    def _selectionner_ligne(self, row: int):
        etape = self._etape_par_ligne(row)
        if etape is None:
            return

        self._etape_courante = etape.etape_id
        self._maj_detail(etape)


    def _selectionner(self, etape_id: str):
        item = self._items.get(etape_id)
        if item is not None:
            self._liste.setCurrentItem(item)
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
        if charge is None:
            return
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
        Le panneau vit dans la colonne sommaire : si elle est masquée, la rouvrir
        d'abord — sinon la définition s'afficherait dans un widget réduit à 0
        pixel de large, invisible.
        """
        if not self._sommaire_visible:
            self._basculer_sommaire()
        defi = definition_lexique(terme)
        if defi is None:
            defi = f"_Définition à écrire : « {terme} »._"
        self._carte_lexique.set_titre(f"Lexique — {terme}")
        self._lexique_expl.setHtml(render_markdown(defi))
        self._carte_lexique.setVisible(True)
        self._carte_lexique.set_deplie(True)

    # ======================================================================
    #                          DÉTAIL DE L'ÉTAPE
    # ======================================================================
    def _maj_detail_cmds(self, etape):
        """Reconstruit le bloc « Commandes exécutées » pour l'étape affichée.

        Une rangée par commande (monospace) suivie de sa légende quand elle en a
        une — la légende n'est jamais en monospace : on distingue d'un coup d'œil
        ce qui s'exécute de ce qui se lit. Le bouton copie la forme « humaine »
        (`sudo` simple, après substitution) : jamais de secret dedans par
        construction.
        """
        layout = self._cmds_container.layout()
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

        if etape.type in ("manuelle", "speciale") or not etape.commandes:
            self._carte_commandes.setVisible(False)
            return

        if self._engine is not None:
            lignes = self._engine.commandes_affichees(etape)
        else:
            lignes = [c.shell for c in etape.commandes]

        # Le nombre et le caractère « sensible » vivent maintenant dans l'indice
        # du bandeau (« 3 — sensible ») : plus besoin de le répéter en label ici.
        indice = str(len(lignes))
        if etape.sensible:
            indice += " — sensible"
        self._carte_commandes.set_indice(indice)

        # « Copier » ne prend plus une rangée à lui : il se pose, compact, à droite
        # de la légende de la première commande (voir `_rangee_avec_copier`).
        copier = bouton_copier(lambda l=lignes: "\n".join(l),
                               info_bulle="Copier les commandes, pour les taper soi-même")
        copier.setFixedHeight(28)
        copier.setStyleSheet(
            copier.styleSheet() + "QPushButton { padding:2px 10px; font-size:13px; }"
        )

        for rang, (cmd_obj, ligne) in enumerate(zip(etape.commandes, lignes)):
            if rang:
                layout.addSpacing(GAP)  # chaque commande, avec ses explications, à part
            legende = (
                self._label_legende(self._substituer(etape, cmd_obj.legende))
                if cmd_obj.legende else None
            )
            copier_ici = copier if rang == 0 else None
            if cmd_obj.fichier:
                self._ajouter_fichier_ecrit(layout, etape, cmd_obj, ligne, legende, copier_ici)
            else:
                self._ajouter_commande(layout, cmd_obj, ligne, legende, copier_ici)

        self._carte_commandes.setVisible(True)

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

    def _ajouter_commande(self, layout, cmd_obj, ligne: str, legende, copier=None) -> None:
        """Une commande, mots connus en bleu (explication au survol).

        Juste dessous, sa légende ; puis un dépliant « Décortiquer » qui donne
        les mêmes explications en tableau ; pour une commande-script, il montre
        plutôt sa version lisible, ligne par ligne et commentée
        (`Commande.lisible`).
        """
        vue = VueCommande(ligne, cmd_obj.decortique)
        # La légende (« ce que fait cette commande ») passe AVANT le code : c'est
        # la phrase à comprendre, la commande n'en est que l'écriture.
        self._rangee_avec_copier(layout, legende, copier)
        layout.addWidget(vue)
        if cmd_obj.lisible:
            layout.addWidget(Depliant("Lire ce script ligne par ligne",
                                      bloc_lisible(cmd_obj.lisible)))
        elif vue.mots_expliques():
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

    def _maj_detail_blocs(self, etape):
        """Affiche les textes que l'utilisateur doit copier/coller manuellement."""
        layout = self._blocs_container.layout()
        self._vider_layout(layout)

        if not etape.blocs:
            self._carte_blocs.setVisible(False)
            return

        blocs = self._engine.blocs_affiches(etape) if self._engine else list(etape.blocs)
        # Le titre du bandeau porte déjà « À coller manuellement » : plus besoin
        # de le répéter en label ici, l'indice donne le compte.
        self._carte_blocs.set_indice(str(len(blocs)))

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

        self._carte_blocs.setVisible(True)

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
        self._detail_titre.setText(etape.titre)
        self._maj_fil_ariane_donnees(etape)

        expl = self._substituer(etape, etape.explication)
        essentiel = self._substituer(etape, etape.essentiel)
        plus_loin = self._substituer(etape, etape.aller_plus_loin)

        if essentiel:
            self._carte_essentiel.setVisible(True)
            self._essentiel_expl.setHtml(render_markdown(essentiel))
            self._explication_native.setVisible(False)
            self._carte_detail.setVisible(True)
            self._carte_detail.set_indice(_indice_sections(expl))
            self._detail_expl_carte.setHtml(render_markdown(expl))
        else:
            self._carte_essentiel.setVisible(False)
            self._carte_detail.setVisible(False)
            self._explication_native.setVisible(True)
            self._explication_native.setHtml(render_markdown(expl))

        if plus_loin:
            self._carte_plus_loin.setVisible(True)
            self._carte_plus_loin.set_indice(_indice_sections(plus_loin))
            self._plus_loin_expl.setHtml(render_markdown(plus_loin))
            # Le pli choisi par l'utilisateur est conservé d'une étape à l'autre :
            # qui lit « Pour aller plus loin » veut le garder ouvert.
        else:
            self._carte_plus_loin.setVisible(False)

        self._maj_detail_cmds(etape)
        self._maj_detail_blocs(etape)
        self._maj_situation(etape)
        self._maj_detail_boutons()
        # Chaque étape se lit depuis son début (la hauteur réelle des textes n'est
        # connue qu'après le prochain passage de la boucle d'événements).
        self._scroll_area.verticalScrollBar().setValue(0)

    def _maj_situation(self, etape) -> None:
        """Chapitre · étape N sur M, et pastilles « qui agit / quelle prudence »."""
        parcours = self._parcours_courant()
        situation = (
            situation_etape(self._etapes_affichees(parcours[0]), etape.etape_id)
            if parcours is not None else None
        )
        self._lbl_situation.setText(situation.texte() if situation else "")
        self._lbl_situation.setVisible(situation is not None)
        libelles = pastilles_etape(etape)
        for rang, chip in enumerate(self._pastilles_etape):
            if rang >= len(libelles):
                chip.setVisible(False)
                continue
            mise_en_garde = libelles[rang] == "Demande confirmation"
            couleur = COLORS["warning"] if mise_en_garde else COLORS["text_secondary"]
            chip.setText(libelles[rang])
            chip.setStyleSheet(
                f"color:{couleur}; border:1px solid {couleur if mise_en_garde else COLORS['border']}; "
                f"border-radius:{RADIUS_PILL}px; padding:1px 8px; font-size:{FONT_PT_SM - 2}px;"
            )
            chip.setVisible(True)

    def _maj_detail_boutons(self):
        etape = self._etape_courante_obj()
        if etape is None:
            return
        etat = self._engine.etat(etape.etape_id) if self._engine else Etat.NON_VERIFIEE
        self._detail_etat.setText(f"{_ICONE_ETAT.get(etat, '')} {_LIBELLE_ETAT.get(etat, '—').capitalize()}".strip())
        self._detail_etat.setStyleSheet(_style_badge_etat(etat))
        # `_pret()` et pas seulement la connexion primaire : en lecture d'un
        # parcours à deux serveurs dont le second est coupé, aucun geste.
        connecte = self._pret() and self._engine is not None
        manuelle = etape.type == "manuelle"
        manuelle_verifiable = manuelle and bool(etape.condition or etape.check)
        en_cours = etat == Etat.EN_COURS

        self._chk_manuelle.setVisible(manuelle)
        self._btn_echec_manuelle.setVisible(manuelle and bool(etape.aide_echec))
        self._btn_verifier.setVisible((not manuelle) or manuelle_verifiable)
        self._btn_executer.setVisible(not manuelle)
        self._btn_passer.setVisible(not manuelle and etape.optionnelle)
        self._btn_precedent.setEnabled(self._ligne_relative(-1) >= 0)
        self._btn_suivant.setEnabled(
            self._ligne_relative(1) >= 0 and not self._bloque_sans_connexion())

        if manuelle:
            # Sans moteur (lecture sans connexion), « C'est fait » reste cochable
            # pour suivre la consigne du ruban, sans être retenu ; « Ça n'a pas
            # marché » n'aurait aucun effet : grisé (l'aide reste lisible).
            self._btn_echec_manuelle.setEnabled(self._engine is not None)
            self._chk_manuelle.blockSignals(True)
            self._chk_manuelle.setChecked(etat == Etat.COCHEE)
            self._chk_manuelle.blockSignals(False)
            self._btn_verifier.setEnabled(connecte and manuelle_verifiable and not en_cours)
        else:
            self._btn_verifier.setEnabled(connecte and not en_cours)
            self._btn_executer.setEnabled(connecte and not en_cours)
            self._btn_passer.setEnabled(connecte and not en_cours)

        aide_echec = self._substituer(etape, etape.aide_echec)
        bilan = self._substituer(etape, etape.bilan)

        # Visible dès que l'étape a une aide (pas seulement une fois échouée) :
        # on préfère qu'elle sache que ce recours existe avant d'en avoir besoin.
        # Repliée par défaut à chaque CHANGEMENT d'étape, dépliée d'elle-même sur
        # ECHOUEE — mais jamais refermée de force tant qu'on reste sur la même
        # étape (un nouvel essai qui repasse par EN_COURS ne doit pas escamoter
        # la carte que l'utilisateur regarde encore, ni son éventuel repli
        # manuel avant un nouvel échec).
        nouvelle_etape = self._etape_echec_derniere != etape.etape_id
        self._etape_echec_derniere = etape.etape_id
        if aide_echec:
            self._carte_echec.setVisible(True)
            self._carte_echec_expl.setHtml(render_markdown(aide_echec))
            if etat == Etat.ECHOUEE:
                self._carte_echec.set_deplie(True)
            elif nouvelle_etape:
                self._carte_echec.set_deplie(False)
        else:
            self._carte_echec.setVisible(False)
            
        if etat in (Etat.REUSSIE, Etat.DEJA_FAIT) and bilan:
            self._carte_bilan.setVisible(True)
            texte_bilan = bilan
            if etat == Etat.DEJA_FAIT:
                texte_bilan = "> Déjà en place sur ce serveur — pour mémoire :\n\n" + texte_bilan
            self._carte_bilan_expl.setHtml(render_markdown(texte_bilan))
            self._carte_bilan.set_titre(
                "Déjà en place" if etat == Etat.DEJA_FAIT else "Ce qui vient de se passer"
            )
        else:
            self._carte_bilan.setVisible(False)

        # L'écran suit l'état : le résultat (réussite) ou le recours (échec) passe
        # en tête de détail au lieu de dormir tout en bas de la colonne.
        if etat == Etat.ECHOUEE and aide_echec:
            self._placer_carte_prioritaire(self._carte_echec)
        elif etat in (Etat.REUSSIE, Etat.DEJA_FAIT) and bilan:
            self._placer_carte_prioritaire(self._carte_bilan)
        else:
            self._placer_carte_prioritaire(None)
        self._maj_ruban(etape, etat)

    def _placer_carte_prioritaire(self, carte) -> None:
        """Monte `carte` (échec ou bilan) en tête du détail ; `None` les remet à leur
        place naturelle, en bas. Ne touche à rien si la disposition est déjà bonne
        (cet appel suit chaque changement d'état : pas de scintillement)."""
        if carte is self._carte_prioritaire:
            return
        self._carte_prioritaire = carte
        v = self._v_scroll
        for c in (self._carte_echec, self._carte_bilan):
            v.removeWidget(c)
        if carte is not None:
            v.insertWidget(0, carte)
        # Dernier élément du layout = le ressort ; les cartes se rangent avant lui.
        for c in (self._carte_echec, self._carte_bilan):
            if c is not carte:
                v.insertWidget(v.count() - 1, c)

    def _maj_ruban(self, etape, etat) -> None:
        """Ruban « Exécuter va : … » et bouton mis en avant, selon l'état.

        Étape à faire : « Exécuter » est le bouton principal. Étape terminée,
        c'est « Étape suivante » — le geste suivant de l'utilisateur, plus un
        bouton qui relancerait ce qui est déjà fait.
        """
        ligne_suivante = self._ligne_relative(1)
        suivante = self._etape_par_ligne(ligne_suivante) if ligne_suivante >= 0 else None
        ruban = ruban_action(
            etape,
            etat,
            [self._substituer(etape, c.legende) for c in etape.commandes],
            suivante.titre if suivante is not None else None,
        )
        self._ruban_titre.setText(ruban.titre)
        lignes_ruban = list(ruban.lignes)
        if self._bloque_sans_connexion():
            # Seulement hors connexion : la suite exige le serveur.
            lignes_ruban.append(_CONSIGNE_SANS_CONNEXION)
        lignes = [html.escape(ligne) for ligne in lignes_ruban]
        if len(lignes) > 1:
            lignes = [f"• {ligne}" for ligne in lignes]
        self._ruban_texte.setText("<br>".join(lignes))
        self._ruban_texte.setVisible(bool(lignes))
        # Largeur qu'aurait le ruban sur UNE ligne (marge de sécurité pour le gras
        # du titre) ; 0 s'il y a plusieurs lignes : il reste alors empilé.
        if len(lignes_ruban) <= 1:
            police = self._ruban_texte.fontMetrics()
            self._largeur_ruban = (
                police.horizontalAdvance(ruban.titre) * 11 // 10
                + police.horizontalAdvance(lignes_ruban[0] if lignes_ruban else "")
                + 6 + 24 + 4 + 8
            )
        else:
            self._largeur_ruban = 0
        if etat == Etat.ECHOUEE:
            self._maj_style_ruban(COLORS["danger"])
        elif est_en_place(etat):
            self._maj_style_ruban(COLORS["success"])
        else:
            self._maj_style_ruban(COLORS["primary"])

        if ruban.principal != self._principal_courant:
            self._principal_courant = ruban.principal
            apply_button_style_to_widget(
                self._btn_executer, "primary" if ruban.principal == "executer" else "secondary"
            )
            apply_button_style_to_widget(
                self._btn_suivant, "primary" if ruban.principal == "suivant" else "secondary"
            )
        self._btn_suivant.setText(
            "Étape suivante ▶" if ruban.principal == "suivant" else "Suivant ▶"
        )
        self._btn_executer.setText(
            "Exécuter (avec confirmation)" if etape.sensible else "Exécuter"
        )
        self._agencer_zone_action()

    def _agencer_zone_action(self) -> None:
        """Ruban sur une ligne si le titre et le texte y tiennent ; côte à côte avec
        les boutons si, en plus, la largeur le permet. Sinon, tout empilé.

        Rappelé à chaque changement d'étape ET de taille de fenêtre : c'est la
        largeur réelle de la colonne qui décide, pas un seuil d'écran.
        """
        dispo = self._bas_droite.width()
        une_ligne = 0 < self._largeur_ruban <= dispo
        boutons = [
            b.sizeHint().width()
            for b in self._barre_actions.findChildren(QPushButton)
            if b.isVisibleTo(self._barre_actions)
        ] + [
            c.sizeHint().width()
            for c in self._barre_actions.findChildren(QCheckBox)
            if c.isVisibleTo(self._barre_actions)
        ]
        largeur_boutons = sum(boutons) + 8 * max(len(boutons) - 1, 0)
        cote_a_cote = une_ligne and self._largeur_ruban + largeur_boutons + 8 <= dispo

        self._lay_ruban.setDirection(
            QBoxLayout.LeftToRight if une_ligne else QBoxLayout.TopToBottom
        )
        self._ruban_texte.setAlignment(Qt.AlignVCenter if une_ligne else Qt.AlignTop)
        self._lay_action.setDirection(
            QBoxLayout.LeftToRight if cote_a_cote else QBoxLayout.TopToBottom
        )
        # Un FlowLayout annonce comme taille souhaitée celle de son plus large
        # bouton : à côté du ruban, il faut lui réserver toute la rangée.
        self._barre_actions.setMinimumWidth(largeur_boutons if cote_a_cote else 0)
        self._lay_action.setAlignment(
            self._barre_actions, Qt.AlignVCenter if cote_a_cote else Qt.Alignment()
        )

    def _maj_style_ruban(self, couleur: str) -> None:
        if couleur == self._couleur_ruban:
            return
        self._couleur_ruban = couleur
        self._ruban.setStyleSheet(
            f"#rubanAction {{ background:{COLORS['bg_alt']}; "
            f"border:1px solid {COLORS['border']}; border-left:4px solid {couleur}; "
            f"border-radius:{RADIUS}px; }}"
        )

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
        if etape and self._engine and self._verifier_cible_prete(etape):
            self._engine.verifier(etape.etape_id)

    def _executer_courante(self):
        etape = self._etape_courante_obj()
        if not etape or not self._engine:
            return
        if not self._verifier_cible_prete(etape):
            return
        if etape.sensible and not self._confirmer_sensible(etape):
            return
        self._lancer_execution(etape)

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

    def _passer_courante(self):
        etape = self._etape_courante_obj()
        if etape and self._engine:
            self._engine.passer(etape.etape_id)

    def _bloque_sans_connexion(self) -> bool:
        """Vrai si la lecture sans connexion s'arrête à l'étape affichée.

        Sans connexion, on peut lire les étapes manuelles du début (« Installer
        Ubuntu Server », « Première connexion SSH ») ; au-delà, chaque étape agit
        sur le serveur. « Suivant » est donc grisé dès que l'étape suivante n'est
        plus manuelle, et le ruban dit comment continuer. Connecté, rien de tout
        cela ne s'affiche : qui a déjà son serveur ne le voit jamais.
        """
        if self._pret() and self._engine is not None:
            return False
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

    def _maj_fil_ariane_donnees(self, etape) -> None:
        """Prépare « précédente | actuelle | suivante » (mode sommaire masqué).

        Calculé à chaque étape sélectionnée, indépendamment de la visibilité du
        sommaire : le fil est déjà prêt si le sommaire est masqué ensuite sans
        reprendre une étape.
        """
        ligne_prec = self._ligne_relative(-1)
        ligne_suiv = self._ligne_relative(1)
        etape_prec = self._etape_par_ligne(ligne_prec) if ligne_prec >= 0 else None
        etape_suiv = self._etape_par_ligne(ligne_suiv) if ligne_suiv >= 0 else None

        self._fil_donnees = {
            "prec": (etape_prec.titre, etape_prec.optionnelle) if etape_prec else None,
            "actuelle": (etape.titre, etape.optionnelle),
            "suiv": (etape_suiv.titre, etape_suiv.optionnelle) if etape_suiv else None,
        }
        self._ajuster_fil_ariane()

    def _ajuster_fil_ariane(self) -> None:
        """Fait tenir le fil d'Ariane dans la largeur disponible.

        Le titre de l'étape ACTUELLE n'est jamais tronqué — c'est la seule
        information que cette rangée ne peut pas se permettre de perdre. En
        cas de manque de place, l'ordre de repli est : 1) l'étape précédente
        disparaît en premier (elle est déjà passée) ; 2) la fin du titre de
        l'étape suivante est tronquée ; 3) si ça ne suffit toujours pas,
        l'étape suivante disparaît à son tour.

        Largeurs calculées par `QFontMetrics` plutôt que via `sizeHint()` des
        widgets : plusieurs bascules de visibilité/texte s'enchaînent ici sans
        repasser par la boucle d'événements, et `sizeHint()` d'un widget à
        layout peut alors répondre une valeur pas encore à jour (constaté en
        test : un bloc laissait passer le calcul « ça tient » puis se
        retrouvait quand même masqué). Le calcul arithmétique n'a pas ce
        problème.
        """
        donnees = self._fil_donnees
        if not donnees:
            return

        prec, actuelle, suiv = donnees["prec"], donnees["actuelle"], donnees["suiv"]
        titre_actuelle, opt_actuelle = actuelle

        self._fil_actuelle.setText(titre_actuelle)
        self._fil_actuelle_opt.setVisible(opt_actuelle)

        if prec is None:
            self._fil_bloc_prec.setVisible(False)
        else:
            self._fil_prec.setText(prec[0])
            self._fil_prec_opt.setVisible(prec[1])
            self._fil_bloc_prec.setVisible(True)

        if suiv is None:
            self._fil_bloc_suiv.setVisible(False)
        else:
            self._fil_suiv.setText(suiv[0])
            self._fil_suiv_opt.setVisible(suiv[1])
            self._fil_bloc_suiv.setVisible(True)

        if not self._fil_ariane.isVisible():
            return  # sommaire visible : rien à ajuster tant que ce n'est pas montré

        largeur_ligne = self._droite.width() or self.width()
        reserve = (self._btn_sommaire.width() or 32) + self._detail_etat.sizeHint().width() + 32
        disponible = max(largeur_ligne - reserve, 0)

        espace = self._fil_layout.spacing()
        largeur_sep = QFontMetrics(self._fil_sep_suiv.font()).horizontalAdvance("│")

        def largeur_texte(label: QLabel, texte: str) -> int:
            return QFontMetrics(label.font()).horizontalAdvance(texte)

        largeur_actuelle = largeur_texte(self._fil_actuelle, titre_actuelle)
        if opt_actuelle:
            largeur_actuelle += espace + largeur_texte(self._fil_actuelle_opt, "(optionnelle)")

        largeur_prec = 0
        if prec is not None:
            largeur_prec = largeur_texte(self._fil_prec, prec[0])
            if prec[1]:
                largeur_prec += self._fil_bloc_prec.layout().spacing() + largeur_texte(
                    self._fil_prec_opt, "(optionnelle)"
                )
            largeur_prec += self._fil_bloc_prec.layout().spacing() + largeur_sep

        def largeur_bloc_suiv(texte: str, avec_badge: bool) -> int:
            l = largeur_sep + self._fil_bloc_suiv.layout().spacing() + largeur_texte(self._fil_suiv, texte)
            if avec_badge:
                l += self._fil_bloc_suiv.layout().spacing() + largeur_texte(
                    self._fil_suiv_opt, "(optionnelle)"
                )
            return l

        largeur_suiv = largeur_bloc_suiv(suiv[0], suiv[1]) if suiv is not None else 0

        total = largeur_actuelle
        if prec is not None:
            total += espace + largeur_prec
        if suiv is not None:
            total += espace + largeur_suiv

        if total <= disponible:
            return  # tout tient

        # 1) l'étape précédente cède la place en premier.
        if prec is not None:
            self._fil_bloc_prec.setVisible(False)
            total_sans_prec = largeur_actuelle + (espace + largeur_suiv if suiv is not None else 0)
            if total_sans_prec <= disponible:
                return

        # 2) on tronque la fin du titre de l'étape suivante.
        if suiv is not None:
            place_bloc = disponible - largeur_actuelle - espace
            place_texte = place_bloc - largeur_sep - self._fil_bloc_suiv.layout().spacing()
            fm = QFontMetrics(self._fil_suiv.font())
            if place_texte > fm.horizontalAdvance("…"):
                self._fil_suiv.setText(fm.elidedText(suiv[0], Qt.ElideRight, place_texte))
                self._fil_suiv_opt.setVisible(False)
                return

            # 3) toujours pas de place : l'étape suivante disparaît aussi.
            self._fil_bloc_suiv.setVisible(False)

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
            self._engine.cocher_manuelle(etape.etape_id, coche)

    def _signaler_echec_manuelle(self):
        etape = self._etape_courante_obj()
        if etape and self._engine and etape.type == "manuelle":
            self._engine.marquer_echouee(etape.etape_id, "")

    def _confirmer_sensible(self, etape) -> bool:
        cmds = "\n".join(self._engine.commandes_affichees(etape))
        return confirm_action(
            self,
            f"Confirmer : {etape.titre}",
            "Cette étape modifie le serveur. Vérifiez la commande avant de continuer.",
            cmds or "(aucune commande)",
            danger=etape.sensible,
        )

    # ======================================================================
    #                        TOUT VÉRIFIER / ENCHAÎNER
    # ======================================================================
    def _tout_verifier(self):
        if self._engine:
            if self._est_multicible() and not self._second_connecte():
                show_error(
                    self,
                    "Second serveur non connecté",
                    "Connectez le second serveur avant de vérifier toutes les étapes.",
                )
                return
            self._console.append_line("— Vérification de toutes les étapes…")
            self._engine.verifier_tout()

    def _enchainer(self):
        if not self._engine:
            return
        self._enchainer_actif = True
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
                    f"En attente : cochez l'étape manuelle « {etape.titre} »."
                )
            if getattr(etape, "cible", "primaire") != "primaire" and not self._second_connecte():
                return self._stop_enchainement(
                    "En attente : connectez le second serveur (onglet « Second serveur ») "
                    f"pour l'étape « {etape.titre} »."
                )
            if etape.sensible and not self._confirmer_sensible(etape):
                return self._stop_enchainement("Enchaînement interrompu (confirmation refusée).")
            self._enchainer_attente = etape.etape_id
            self._lancer_execution(etape)
            return
        self._stop_enchainement("Toutes les étapes sont en place.")

    def _stop_enchainement(self, message: str):
        self._enchainer_actif = False
        self._enchainer_attente = None
        self._btn_enchainer.setEnabled(self.is_connected() and self._engine is not None)
        self._console.append_line(f"— {message}")
        self._planifier_repli()

    # ======================================================================
    #                       SIGNAUX DU MOTEUR (thread UI)
    # ======================================================================
    def _on_etat_change(self, etape_id: str, etat):
        pastille = self._pastilles.get(etape_id)
        if pastille is not None:
            _style_pastille_liste(pastille, etat)
        self._maj_chapitres()
        # La console suit l'action : dépliée dès qu'une commande tourne, laissée
        # ouverte après un échec, repliée quelques secondes après un succès.
        if etat == Etat.EN_COURS:
            self._montrer_console_auto()
        elif etat == Etat.ECHOUEE:
            self._montrer_console_auto(epingler=True)
        elif etat in (Etat.REUSSIE, Etat.NON_CONCERNEE, Etat.PASSEE):
            self._planifier_repli()
        if etape_id == self._etape_courante:
            self._maj_detail_boutons()
            # Réussite ou échec qu'on vient de provoquer : le résultat est en tête
            # de détail, on y ramène la lecture (pas sur DEJA_FAIT, qui arrive en
            # masse à « Tout vérifier » pendant qu'on lit).
            if etat in (Etat.REUSSIE, Etat.ECHOUEE):
                QTimer.singleShot(0, lambda: self._scroll_area.verticalScrollBar().setValue(0))
        # Popup du bilan : seulement sur une REUSSIE « fraîche » (executer() ou
        # une action spéciale via marquer_reussie — jamais verifier()/DEJA_FAIT,
        # qui ne mène jamais à cet état) et hors enchaînement, où elle
        # empilerait une boîte de dialogue par étape réussie. La carte repliable
        # reste le rappel permanent ; le popup est le rappel qu'on ne rate pas.
        if etat == Etat.REUSSIE and not self._enchainer_actif:
            self._afficher_bilan_popup(etape_id)
        # Pilotage de l'enchaînement : n'agir que sur un état TERMINAL de l'étape
        # attendue (EN_COURS est transitoire).
        if self._enchainer_actif and etape_id == self._enchainer_attente:
            if etat in (Etat.REUSSIE, Etat.DEJA_FAIT, Etat.NON_CONCERNEE):
                self._enchainer_attente = None
                self._avancer_enchainement()
            elif etat in (Etat.ECHOUEE, Etat.A_FAIRE):
                self._stop_enchainement(
                    f"Enchaînement arrêté sur « {etape_id} » ({_LIBELLE_ETAT.get(etat)})."
                )

    def _afficher_bilan_popup(self, etape_id: str) -> None:
        etape = self._etape_par_id(etape_id)
        if etape is None or not etape.bilan:
            return
        texte = self._substituer(etape, etape.bilan)
        _BilanDialog(self, etape.titre, texte).exec()

    def _on_sortie(self, etape_id: str, texte: str):
        for ligne in texte.splitlines() or [texte]:
            self._console.append_line(ligne)
        # Une sortie arrive : message d'erreur, mot de passe refusé… à ne pas rater.
        self._montrer_console_auto()

    def _on_progression(self, fait: int, total: int):
        self._maj_progression(fait, total)

    def _emettre_progression_initiale(self, parcours):
        if self._engine is not None:
            return  # le moteur émettra sa propre progression
        self._maj_progression(0, len(self._etapes_affichees(parcours)))

    def _maj_progression(self, fait: int, total: int) -> None:
        self._lbl_prog.setText(f"{fait}/{total} étape(s) en place")
        self._maj_chapitres()

    def _maj_chapitres(self) -> None:
        """Compteur « fait/total » de chaque chapitre (en-têtes de la liste) et
        segments de la barre de progression. Recalculé d'après les états du moteur
        — la source de vérité — à chaque changement."""
        segments = []
        for chapitre, entete in self._chapitres_liste:
            fait = sum(
                1 for eid in chapitre.etape_ids
                if self._engine is not None and est_en_place(self._engine.etat(eid))
            )
            total = len(chapitre.etape_ids)
            segments.append((chapitre.titre, fait, total))
            if entete is not None:
                entete.setText(f"{chapitre.titre} · {fait}/{total}")
        self._barre_progression.set_segments(segments)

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
                f"Source « {spec.libelle} » déclarée : page Sauvegardes → "
                "Sources de sauvegarde.",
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
                "Hôte ou utilisateur vide sur l'écran Préparer : rien à recopier.")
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
            # Préparer retrouvera ce serveur après la bascule (pages recréées).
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
        depot = (
            "mkdir -p ~/.ssh && chmod 700 ~/.ssh && "
            "cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
        )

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
        """Dossier de `id_gestionnaire` : `~/.ssh`, ou un dossier temporaire en
        `--fake` (jamais le vrai `~/.ssh` en simulation)."""
        return (
            Path(tempfile.gettempdir()) / "gestionnaire_serveur_cles"
            if self._fake
            else Path.home() / ".ssh"
        )

    def _cle_privee_du_pc(self) -> str:
        """Chemin de la clé privée que CE PC utiliserait pour le parcours, sans
        rien créer → "" s'il n'en a pas.

        Même ordre que `_generer_ou_lire_cle` : la clé choisie dans la
        connexion si elle et son `.pub` existent, sinon `id_gestionnaire`."""
        choisie = self._in_key.text().strip()
        if choisie and os.path.isfile(choisie) and os.path.isfile(choisie + ".pub"):
            return choisie
        defaut = self._dossier_cle_gestionnaire() / "id_gestionnaire"
        return str(defaut) if defaut.is_file() else ""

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

        base = self._dossier_cle_gestionnaire()
        base.mkdir(parents=True, exist_ok=True)
        # La fabrication elle-même vit dans `core/cles_ssh` depuis la brique 33 :
        # la page Sécurité génère des paires aussi, et il ne doit y avoir qu'une
        # seule façon d'en créer une (Ed25519, 0600, jamais d'écrasement).
        return generer_paire_ed25519(
            str(base / "id_gestionnaire"), "gestionnaire-serveur", reutiliser=True
        )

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

        La paire vit dans `<dossier du programme>/cles/pgtunnel`. Elle est créée
        au premier passage puis réutilisée, sans sélecteur de fichier et sans
        jamais écraser une clé privée existante. La privée reste sur ce PC ;
        seule la moitié publique est déposée sur le serveur.

        La ligne publique part en ARGUMENT, jamais sur stdin : `sudo -S` y attend
        son mot de passe (CLAUDE.md). Ce n'est pas un secret — une clé publique
        est faite pour être publiée.
        """
        base = (
            Path(tempfile.gettempdir()) / "gestionnaire_serveur_cles"
            if self._fake
            else Path(dossier_donnees()) / "cles"
        )
        chemin_attendu = base / NOM_CLE_TUNNEL_CLIENT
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
            "Sauvegardes → Destination) : un petit conteneur sauvegardé "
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

        cible = CibleDistante(
            host=str(self._config.get("backup_remote_host") or ""),
            port=int(self._config.get("backup_remote_port") or 22),
            user=str(self._config.get("backup_remote_user") or UTILISATEUR_DISTANT_DEFAUT),
            dir=str(self._config.get("backup_remote_dir") or DOSSIER_DISTANT_DEFAUT),
            key_path=str(self._config.get("backup_remote_key_path") or ""),
            retention_jours=int(self._config.get("backup_remote_retention_jours") or 30),
        )
        if not cible.host or not cible.key_path:
            engine.marquer_echouee(
                etape.etape_id,
                "Liaison non configurée (étape précédente non terminée) — rien à tester.",
            )
            return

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
            "page Sauvegardes auto et cliquez sur « Installer / mettre à jour la "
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
                        "Sauvegardes → Automatisation & rotation)."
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
    def _placer_combo(self, sur_derouler: bool) -> None:
        """Déplace le sélecteur de parcours entre la carte « Parcours » (Préparer)
        et le sommaire (Dérouler) — jamais les deux à la fois, c'est le MÊME
        widget (voir `_combo_sur_derouler`)."""
        if sur_derouler == self._combo_sur_derouler:
            return
        ancien = (
            self._layout_slot_combo_derouler
            if self._combo_sur_derouler
            else self._layout_slot_combo_preparer
        )
        nouveau = (
            self._layout_slot_combo_derouler
            if sur_derouler
            else self._layout_slot_combo_preparer
        )
        ancien.removeWidget(self._combo)
        nouveau.addWidget(self._combo)
        self._combo_sur_derouler = sur_derouler

    def _aller_preparer(self) -> None:
        """Retour sur Préparer — manuel (bouton) ou automatique (voir
        `_maj_disponibilite`). Ne touche à rien d'autre : connexions restent
        ouvertes, sommaire et détail restent construits tels quels, cachés
        dans `_stack_principal`."""
        self._placer_combo(sur_derouler=False)
        self._stack_principal.setCurrentWidget(self._page_preparer)

    def _aller_derouler(self) -> None:
        self._placer_combo(sur_derouler=True)
        self._stack_principal.setCurrentWidget(self._page_derouler)
        self._maj_pastille_connexion()

    def _cliquer_derouler(self) -> None:
        """Bouton « Dérouler le parcours ▶ » / « Lire le parcours ▶ ».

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
        s'affiche d'emblée, sans passer par la carte de connexion.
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
            parcours_id=self._combo.currentData() if hasattr(self, "_combo") else "",
        )

    def _maj_pastille_connexion(self) -> None:
        """Rappel, en tête de Dérouler, du serveur sur lequel les commandes
        partent — seul repère restant depuis que la carte de connexion (avec
        son hôte/IP en toutes lettres) est repassée sur Préparer."""
        if not self.is_connected():
            self._pastille_connexion.setStyleSheet(f"color:{COLORS['text_light']};")
            self._lbl_connexion_derouler.setText("Déconnecté")
            return
        self._pastille_connexion.setStyleSheet(f"color:{COLORS['success']};")
        user = self._in_user.text().strip() or "root"
        host = self._in_host.text().strip()
        if self._est_multicible():
            user_r = getattr(self, "_in_second_user", self._in_user).text().strip() or "root"
            host_r = getattr(self, "_in_second_host", self._in_host).text().strip()
            second = (
                f"{user_r}@{host_r}" if self._second_connecte() else "non connecté"
            )
            txt = f"{user}@{host} (serveur principal) · second : {second}"
        else:
            txt = f"{user}@{host}"
        self._lbl_connexion_derouler.setText(txt)

    # ======================================================================
    #                            DISPONIBILITÉ UI
    # ======================================================================
    def _maj_disponibilite(self):
        pret = self._pret()
        if pret:
            # Connexion établie pendant la lecture : on repasse en mode normal.
            self._lecture_sans_connexion = False
        connecte_avec_moteur = pret and self._engine is not None
        toutes_cibles = not self._est_multicible() or self._second_connecte()
        self._btn_tout.setEnabled(connecte_avec_moteur and toutes_cibles)
        self._btn_enchainer.setEnabled(connecte_avec_moteur and not self._enchainer_actif)
        # Toujours cliquable : sans connexion, il ouvre le parcours en lecture.
        self._btn_derouler.setEnabled(True)
        self._btn_derouler.setText(
            "Dérouler le parcours ▶" if pret else "Lire le parcours sans connexion ▶")
        self._maj_pastille_connexion()
        self._appliquer_agencement_connexions()
        self._maj_detail_boutons()

        # Perte de connexion (ou parcours multi-cible pas encore prêt) pendant
        # qu'on regarde Dérouler : on repasse sur Préparer, seul endroit d'où
        # on peut agir (demandé par Yannis le 27/08/2026, brique lisibilité,
        # point 5). Rien n'est perdu : sommaire et détail restent construits,
        # cachés dans `_stack_principal` — un « Dérouler le parcours » y
        # ramène tel quel, à la même étape.
        if (self._stack_principal.currentWidget() is self._page_derouler and not pret
                and not self._lecture_sans_connexion):
            self._aller_preparer()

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
