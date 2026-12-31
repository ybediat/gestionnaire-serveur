"""modules/updates.py — page « Mises à jour » (briques 05 et 22).

Deux cadres nettement distincts, et c'est le sujet de la page :

* **Conteneurs Docker** (brique 05) — met à jour une stack Dockge (pull des
  images + recréation) en un clic, avec la sortie en direct, et signale quelles
  images ont une mise à jour disponible ;
* **Système (paquets Ubuntu)** (brique 22) — état APT lu SANS sudo (donc à tout
  moment, sans mot de passe), liste détaillée à la demande, et trois gestes
  sudo : actualiser l'index, tout mettre à jour, sécurité seulement.

Sans le second cadre, « tout est à jour » ne voulait dire que « les conteneurs
sont à jour » — ambiguïté qui motive la brique 22. La logique APT pure vit dans
`core/apt.py` (testée par `tests/test_apt.py`).

Indépendance assumée (voir PLAN.md) : l'appli passe par SSH, sans dépendre de
Dockge ni de NPM — elle peut donc les mettre à jour eux aussi sans se couper la
branche.

Conventions respectées (voir CLAUDE.md) :
  * réseau jamais bloquant : inventaire via `ssh.run_async`, mise à jour via
    `ssh.stream` (pull + up -d streamés dans une `StreamConsole`), détection
    séquentielle en arrière-plan ;
  * action sensible (mise à jour, prune) via `confirm_action` montrant la
    commande exacte ; `system prune`/`volume prune` jamais utilisés ;
  * styles GUSH ; démontrable en `--fake`.

La logique pure (inventaire, digests, commandes) vit dans `core/updates.py` et
est testée par `tests/test_updates.py`.
"""
from __future__ import annotations

import html
import posixpath
import webbrowser
from datetime import datetime

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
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
    LISERE,
    PAD_XS,
    RADIUS,
    apply_button_style_to_widget,
    apply_title_style_to_label,
    get_table_style,
)
from core import apt, fwupd
from core.redemarrage import DESTINATION_REDEMARRAGE
from core.texte import normaliser_comparaison
from core import edition_fichier
from core.version_epinglee import (
    ChangementImpossible,
    est_majeure,
    etiquette_cible,
    bloc_service,
    peut_changer_seul,
    preparer_changement,
    ressemble_a_une_base,
    saut_majeur,
    separer_image,
)
from core.docker_api import extract_web_ports, parse_docker_ps
from core.updates import (
    build_compose_pull_cmd,
    build_compose_config_cmd,
    build_compose_up_cmd,
    build_apt_policy_buildx_cmd,
    build_buildx_version_cmd,
    buildx_est_absent,
    build_compose_update_cmd,
    build_find_stacks_cmd,
    build_index_digest_cmd,
    build_inspect_digests_batch_cmd,
    build_install_buildx_cmd,
    build_latest_version_cmd,
    build_runtime_image_ids_batch_cmd,
    compare_digests,
    compare_pinned_with_latest,
    raison_echec_latest,
    verdict_version_epinglee,
    compare_runtime_image,
    image_majeur_suivant,
    image_tag_latest_cible,
    merge_stacks,
    paquet_buildx,
    parse_index_digest,
    parse_latest_version,
    parse_local_images_state,
    logiciels_stack,
    parse_compose_images_par_service,
    parse_compose_services,
    StackInfo,
    base_a_tag_flottant,
    parse_runtime_image_ids,
    stack_update_status,
    statuts_par_image,
    unique_images,
    unique_pinned_images,
)
from ui.console_interactive import ConsoleInteractive
from custom_widgets import SafeComboBox, SegmentedSwitch
from ui.helpers import (
    BandeauEtat,
    CarteRepliable,
    DynamicTabWidget,
    avatar_application,
    etiquette,
    FlowLayout,
    StreamConsole,
    ZoneDefilante,
    confirm_action,
    texte_carte,
    hauteur_selon_lignes,
    preparer_sudo,
    show_error,
)

# Commandes serveur (mêmes options de `ps` que le tableau de bord).
_CMD_PS = "docker ps -a --no-trunc --format '{{json .}}'"
_CMD_DANGLING = "docker image ls -f dangling=true --format '{{.ID}} {{.Size}}'"
_CMD_PRUNE_IMAGES = "docker image prune -f"

# Nombre maximal d'appels registre en vol simultanément. Reste sous
# `MAX_COMMANDES` (6) de `core/file_ssh.py` pour laisser de la marge aux autres
# commandes (inventaire, APT/fwupd…).
_MAX_CONCURRENT_CHECKS = 4

# Statuts dont le badge nomme les images concernées (stack à plusieurs images).
_STATUTS_NOMMES = (
    "maj_dispo", "recreation_requise", "non_suivi", "epingle_non_verifie",
    "epingle_maj_dispo", "epingle_correctif_dispo", "epingle_majeure_dispo",
    "epingle_latest_differe", "epingle_sans_latest", "epingle_quota",
    "epingle_echec", "epingle_absent_local",
)
# Statuts dont l'infobulle rappelle le tag `latest` qu'on a essayé de lire.
_STATUTS_AVEC_CIBLE = ("epingle_sans_latest", "epingle_quota", "epingle_echec")
# Statuts dont l'infobulle montre le numéro lu sur `:latest`.
_STATUTS_AVEC_NUMERO = (
    "epingle_maj_dispo", "epingle_correctif_dispo", "epingle_majeure_dispo",
    "epingle_republiee",
)

# Pastille d'une application : (texte, niveau d'étiquette) selon le statut agrégé de la stack.
_MAJ_BADGE = {
    "maj_dispo": ("mise à jour disponible", "warning"),
    "recreation_requise": ("téléchargée · à redémarrer", "warning"),
    # Images épinglées comparées à `:latest` : on n'accuse que sur preuve d'un
    # numéro de version plus grand (`core.updates.verdict_version_epinglee`).
    "epingle_maj_dispo": ("épinglé · version plus récente disponible", "warning"),
    "epingle_correctif_dispo": ("épinglé · correctif disponible pour cette version", "warning"),
    "epingle_majeure_dispo": ("épinglé · nouvelle version majeure", "info"),
    "epingle_latest_differe": ("épinglé · version plus récente au numéro inconnu", ""),
    "epingle_republiee": ("épinglé · même version (republiée)", "ok"),
    "epingle_a_jour": ("épinglé · dernière version", "ok"),
    # Raisons distinctes d'une comparaison qui n'a pas eu lieu (le tag
    # `latest` visé est rappelé dans l'infobulle).
    "epingle_non_verifie": ("épinglé · pas encore vérifié", "warning"),
    "epingle_sans_latest": ("épinglé · rien à comparer, à vérifier soi-même", "warning"),
    "epingle_quota": ("épinglé · Docker Hub a limité les requêtes, réessayer plus tard", ""),
    "epingle_echec": ("épinglé · site des images injoignable, réessayer plus tard", ""),
    "epingle_absent_local": ("épinglé · image pas présente sur le serveur", ""),
    "a_jour": ("à jour", "ok"),
    # Tag qui n'est pas un numéro de version (`java25`, `alpine`) : personne
    # ne peut le surveiller, ni le registre ni la comparaison à `:latest`.
    "non_suivi": ("épinglé — à vérifier soi-même", "warning"),
    "inconnu": ("impossible à vérifier", ""),
}

# Cadre « Système » (brique 22).
_SYS_HEADERS = ["Paquet", "Version actuelle", "Version cible", "Dépôt"]

# Cadre « Micrologiciels » (brique 43).
_FW_HEADERS = ["Appareil", "Version actuelle", "Version cible", "Redémarrage"]

# Niveaux → couleur de TEXTE : `success_log` et non `success`, ce dernier étant
# un vert pastel fait pour des fonds de bouton (illisible en lettres).
_NIVEAU_TEXTE = {
    "ok": COLORS["success_log"],
    "warning": COLORS["warning"],
    "danger": COLORS["danger"],
}


# Onglets de la page, dans l'ordre d'affichage : (nom pour set_params, titre).
# Le système d'abord : c'est la mise à jour la plus fréquente.
_ONGLETS = (
    ("systeme", "Système"),
    ("docker", "Applications"),
    ("firmware", "Micrologiciels"),
)

# Statuts Docker « à jour » : liseré vert quand TOUTES les applications en sont,
# après une vérification (avant, on ne sait rien : liseré neutre).
_STATUTS_A_JOUR = ("a_jour", "epingle_a_jour", "epingle_republiee")

# Statuts Docker qui comptent comme « quelque chose à faire » dans le sélecteur.
_STATUTS_A_FAIRE = (
    "maj_dispo", "recreation_requise", "epingle_maj_dispo", "epingle_correctif_dispo",
)


# Avertissements sur les bases de données, repris dans la confirmation.
_AVIS_BASE_FLOTTANTE = (
    "Base sans numéro de version : la mise à jour peut changer de version majeure "
    "et rendre ses données illisibles. Sauvegardez-les d'abord."
)
_AVIS_BASE_MAJEURE = (
    "Ne changez pas de version majeure d'une base sans migrer ses données."
)


def _lien_etat(actif: bool, feminin: bool) -> QLabel:
    """« ● en cours » ou « ○ arrêté(e) »."""
    arret = "○ arrêtée" if feminin else "○ arrêté"
    etat = QLabel("● en cours" if actif else arret)
    etat.setStyleSheet(
        f"color:{COLORS['success_log' if actif else 'text_light']}; "
        f"font-size:{FONT_PT_SM}px; border:none;"
    )
    return etat


def _pastille_maj(texte: str, niveau: str, bulle: str) -> QLabel:
    """Pastille d'état de mise à jour.

    Un libellé court tient sur une ligne, ajusté au texte. Un long prend toute
    la largeur : un retour à la ligne dans une pastille ajustée coupait son texte.
    """
    pastille = etiquette(texte[0].upper() + texte[1:], niveau)
    pastille.setToolTip(bulle)
    if len(texte) > 60:
        pastille.setWordWrap(True)
        # `etiquette()` fige la taille : il faut la libérer pour que le texte
        # sur plusieurs lignes ne soit pas rogné.
        pastille.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    return pastille


def _texte_secondaire(texte: str) -> QLabel:
    lab = QLabel(texte)
    lab.setWordWrap(True)
    lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
    lab.setStyleSheet(
        f"color:{COLORS['text_secondary']}; font-size:{FONT_PT_SM}px; border:none;"
    )
    return lab


def _avis_base(logiciel, niveau: str) -> str:
    """Avertissement à afficher pour une base de données, "" sinon."""
    if base_a_tag_flottant(logiciel.image):
        return _AVIS_BASE_FLOTTANTE
    if logiciel.role == "base de données" and niveau == "info":
        return _AVIS_BASE_MAJEURE
    return ""


class _LigneApplication(QFrame):
    """Carte d'une application : avatar, nom, état et bouton.

    Une application faite de plusieurs logiciels se déplie : une ligne par
    logiciel (rôle, version, état, bouton pour lui seul). Le bouton de la carte
    les met tous à jour.
    """

    demande = Signal(str, str)     # (nom de l'application, service ou "" pour tout)
    depliee = Signal(str, bool)    # (nom, dépliée ?) — retenu d'un rendu à l'autre
    # (nom de l'application, service) : passer l'image épinglée à la version
    # proposée (core/version_epinglee.py).
    version_demandee = Signal(str, str)
    compose_demande = Signal(str)  # nom de l'application : ouvrir son compose

    def __init__(self, stack, texte: str, niveau: str, bulle: str, a_faire: bool,
                 logiciels=(), ouverte: bool = False, avis: str = "",
                 risque: bool = False, cibles=None, parent=None):
        """`logiciels` : tuples (LogicielStack, texte, niveau, bulle, a_faire).

        `cibles` : {service: (nouvelle étiquette, majeure ?)} des logiciels
        épinglés qu'on sait passer seuls à une version plus récente. Leur bouton « Mettre à
        jour » (qui retéléchargerait la même étiquette) devient « Passer en … ».
        """
        super().__init__(parent)
        cibles = dict(cibles or {})
        self.setObjectName("ligneApplication")
        lisere = COLORS["warning"] if a_faire else COLORS["border"]
        self.setStyleSheet(
            f"QFrame#ligneApplication {{ background:{COLORS['card_bg']}; "
            f"border:1px solid {COLORS['border']}; "
            f"border-left:{LISERE}px solid {lisere}; border-radius:{RADIUS}px; }}"
        )
        self.boutons: list[QPushButton] = []
        self._nom = stack.name
        self._nombre = len(logiciels)
        boite = QVBoxLayout(self)
        boite.setContentsMargins(GAP_MD, GAP_SM, GAP_MD, GAP_SM)
        boite.setSpacing(GAP_SM)
        rangee = QHBoxLayout()
        rangee.setSpacing(GAP_MD)
        boite.addLayout(rangee)

        avatar = QLabel()
        avatar.setPixmap(avatar_application(stack.name, 40, self.devicePixelRatioF()))
        avatar.setStyleSheet("border:none; background:transparent;")
        rangee.addWidget(avatar, 0, Qt.AlignVCenter)

        textes = QVBoxLayout()
        textes.setSpacing(PAD_XS)
        titre = QHBoxLayout()
        titre.setSpacing(GAP_SM)
        nom = QLabel(stack.name)
        nom.setStyleSheet(f"font-size:{FONT_PT_CARTE}px; font-weight:600; border:none;")
        titre.addWidget(nom)
        titre.addWidget(_lien_etat(stack.running, feminin=True))
        titre.addStretch(1)
        textes.addLayout(titre)
        if not logiciels:
            textes.addWidget(_texte_secondaire(" · ".join(stack.images) or "—"))
        if texte:
            pastille = _pastille_maj(texte, niveau, bulle)
            textes.addWidget(
                pastille, 0, Qt.Alignment() if pastille.wordWrap() else Qt.AlignLeft
            )
        if avis:
            textes.addWidget(_texte_secondaire(avis))
        rangee.addLayout(textes, 1)

        if logiciels:
            self.bascule = QPushButton()
            apply_button_style_to_widget(self.bascule, "subtle")
            self.bascule.setCheckable(True)
            self.bascule.setCursor(Qt.PointingHandCursor)
            rangee.addWidget(self.bascule, 0, Qt.AlignVCenter)

        if stack.compose_file:
            compose = QPushButton("Modifier le compose…")
            apply_button_style_to_widget(compose, "subtle")
            libelle = f"Ouvrir le compose de « {stack.name} » dans l'éditeur"
            compose.setToolTip(
                f"{libelle} (pour changer une version à la main, par exemple). "
                "Une copie de l'ancien fichier est gardée à côté."
            )
            compose.setAccessibleName(libelle)
            compose.setProperty("cible", f"{stack.name}/:compose")
            compose.clicked.connect(lambda: self.compose_demande.emit(self._nom))
            self.boutons.append(compose)
            rangee.addWidget(compose, 0, Qt.AlignVCenter)

        # Application d'un seul logiciel épinglé : la carte porte son bouton.
        seul = next(iter(cibles.items()), None) if not logiciels else None
        if seul:
            self.bouton = self._bouton_version(seul[0], *seul[1])
        else:
            self.bouton = self._bouton(
                "Tout mettre à jour" if logiciels else "Mettre à jour",
                a_faire and not risque, ""
            )
        rangee.addWidget(self.bouton, 0, Qt.AlignVCenter)

        if not logiciels:
            return
        self._detail = QWidget()
        lignes = QVBoxLayout(self._detail)
        lignes.setContentsMargins(0, 0, 0, 0)
        lignes.setSpacing(0)
        for logiciel, txt, niv, info, maj in logiciels:
            lignes.addWidget(self._ligne_logiciel(
                logiciel, txt, niv, info, maj, cibles.get(logiciel.service)
            ))
        boite.addWidget(self._detail)
        self.bascule.setChecked(ouverte)
        self._appliquer_bascule(ouverte)
        self.bascule.toggled.connect(self._appliquer_bascule)
        self.bascule.clicked.connect(
            lambda etat: self.depliee.emit(self._nom, etat)
        )

    def _bouton(self, texte: str, en_avant: bool, service: str) -> QPushButton:
        bouton = QPushButton(texte)
        apply_button_style_to_widget(bouton, "success" if en_avant else "secondary")
        bouton.clicked.connect(lambda: self.demande.emit(self._nom, service))
        # Plusieurs boutons au même libellé : l'infobulle et le nom lu par un
        # lecteur d'écran disent lequel.
        cible = f"le logiciel « {service} » de " if service else ""
        libelle = f"Mettre à jour {cible}« {self._nom} »"
        bouton.setToolTip(libelle)
        bouton.setAccessibleName(libelle)
        bouton.setProperty("cible", f"{self._nom}/{service}")
        self.boutons.append(bouton)
        return bouton

    def _bouton_version(self, service: str, etiquette_cible: str,
                        majeure: bool = False) -> QPushButton:
        """« Passer en 1.37.2… » : réécrit l'étiquette puis met à jour.

        Une version majeure n'est pas mise en avant : elle demande de lire les
        notes de version d'abord, ce n'est pas un geste de routine.
        """
        bouton = QPushButton(f"Passer en {etiquette_cible}…")
        apply_button_style_to_widget(bouton, "secondary" if majeure else "success")
        bouton.clicked.connect(lambda: self.version_demandee.emit(self._nom, service))
        libelle = (
            f"Passer le logiciel « {service} » de « {self._nom} » en version "
            f"{etiquette_cible}"
        )
        bouton.setToolTip(
            f"{libelle} : l'étiquette est changée dans le compose (ou le .env), "
            "puis ce logiciel est mis à jour. « Mettre à jour » seul "
            "retéléchargerait la même version."
        )
        bouton.setAccessibleName(libelle)
        bouton.setProperty("cible", f"{self._nom}/{service}")
        self.boutons.append(bouton)
        return bouton

    def _ligne_logiciel(self, logiciel, texte, niveau, bulle, a_faire,
                        cible=None) -> QWidget:
        ligne = QFrame()
        ligne.setObjectName("ligneLogiciel")
        ligne.setStyleSheet(
            f"QFrame#ligneLogiciel {{ border:none; "
            f"border-top:1px solid {COLORS['border']}; }}"
        )
        rangee = QHBoxLayout(ligne)
        # Aligné sous le nom de l'application (largeur de l'avatar + écart).
        rangee.setContentsMargins(40 + GAP_MD, GAP_SM, 0, GAP_SM)
        rangee.setSpacing(GAP_MD)
        textes = QVBoxLayout()
        textes.setSpacing(PAD_XS)
        titre = QHBoxLayout()
        titre.setSpacing(GAP_SM)
        nom = QLabel(logiciel.service)
        nom.setStyleSheet("font-weight:600; border:none;")
        titre.addWidget(nom)
        if logiciel.role:
            titre.addWidget(_texte_secondaire(logiciel.role))
        titre.addWidget(_lien_etat(logiciel.running, feminin=False))
        titre.addStretch(1)
        textes.addLayout(titre)
        textes.addWidget(_texte_secondaire(logiciel.image or "—"))
        if texte:
            pastille = _pastille_maj(texte, niveau, bulle)
            textes.addWidget(
                pastille, 0, Qt.Alignment() if pastille.wordWrap() else Qt.AlignLeft
            )
        flottante = base_a_tag_flottant(logiciel.image)
        avis = _avis_base(logiciel, niveau)
        if avis:
            textes.addWidget(_texte_secondaire(avis))
        rangee.addLayout(textes, 1)
        rangee.addWidget(
            self._bouton_version(logiciel.service, *cible) if cible else
            self._bouton("Mettre à jour", a_faire and not flottante, logiciel.service),
            0, Qt.AlignVCenter
        )
        return ligne

    def _appliquer_bascule(self, ouverte: bool) -> None:
        fleche = "▾" if ouverte else "▸"
        self.bascule.setText(f"{fleche} {self._nombre} logiciels")
        self._detail.setVisible(ouverte)

    def definir_actif(self, actif: bool) -> None:
        for bouton in self.boutons:
            bouton.setEnabled(actif)


class UpdatesPage(QWidget):
    """Page Mises à jour : inventaire des stacks, mise à jour streamée, détection."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._config = services.config

        self._containers = []
        self._stacks = []
        # Verdict propre à (stack, image). Un même tag peut être exécuté avec
        # deux image IDs différents dans deux stacks.
        self._digest_cache: dict[tuple[str, str], str] = {}
        self._digest_cache_majeure: dict[str, bool] = {}  # {image: une MAJ majeure existe}
        self._busy = False                        # une MAJ ou une vérification tourne
        self._handle = None                       # StreamHandle de la MAJ en cours
        self._docker_operation_generation = 0
        # Tous les callbacks APT/fwupd portent cette génération. Elle change
        # à chaque transition SSH afin qu'un retour du profil précédent ne
        # puisse jamais repeindre la page ni alimenter une commande sur le suivant.
        self._session_generation = 0

        # File de vérification des images (tag courant), exécutée avec un
        # parallélisme borné (_MAX_CONCURRENT_CHECKS).
        self._check_queue: list[str] = []
        self._check_i = 0
        self._check_done = 0
        self._check_in_flight = 0
        self._check_generation = 0
        self._check_cache_temp: dict[tuple[str, str], str] = {}
        self._registry_cache_temp: dict[str, tuple[str, str]] = {}
        self._local_images_temp: dict[str, tuple[str, str]] = {}
        self._runtime_queue: list[tuple[object, str, list[str]]] = []
        self._inventory_generation = 0
        self._inventory_enrich_queue: list[object] = []
        # Puis la sonde « majeur suivant » (voir
        # core.updates.image_majeur_suivant) — même parallélisme borné,
        # seulement sur les images qui s'y prêtent.
        self._check_queue_majeure: list[tuple[str, str]] = []  # [(image, majeur_suivant)]
        self._check_i_majeure = 0
        self._check_done_majeure = 0
        self._check_in_flight_majeure = 0
        # Et enfin la sonde « épinglé vs :latest » (pour prévenir quand une
        # version épinglée n'est plus la dernière publiée).
        self._check_queue_epingles: list[tuple[str, str]] = []  # [(image, image_latest)]
        self._check_i_epingles = 0
        self._check_done_epingles = 0
        self._check_in_flight_epingles = 0
        self._pinned_cache_temp: dict[str, str] = {}
        self._pinned_latest_version: dict[str, str] = {}
        # Numéro de version déjà lu pour un digest de `:latest`, gardé pour la
        # session : chaque lecture peut coûter des téléchargements Docker Hub.
        # Un digest désigne toujours la même image, quel que soit le serveur.
        self._version_par_digest: dict[str, str] = {}
        self._buildx_paquet: str | None = None    # paquet proposé si buildx manque

        # Cadre « Système » (brique 22) : état APT, liste des paquets, flux.
        self._apt_etat = apt.EtatApt()
        self._apt_paquets: list[apt.PaquetApt] = []
        self._apt_busy = False
        self._apt_handle = None
        self._apt_libelle = ""
        self._apt_interrompu = False
        self._apt_verifier_dpkg = False
        self._apt_reparation_necessaire = False
        self._apt_audit_a_relancer = False

        # Cadre « Micrologiciels » (brique 43) : état firmware, flux.
        self._fwupd_etat = fwupd.EtatFwupd()
        self._fwupd_busy = False
        self._fwupd_handle = None
        self._fwupd_libelle = ""

        self._build()
        self._ssh.state_changed.connect(self._on_ssh_state)

        # Quitter l'appli stoppe un flux de mise à jour éventuel.
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._stop)
            app.aboutToQuit.connect(self._apt_stop)
            app.aboutToQuit.connect(self._fwupd_stop)

    # ------------------------------------------------------------------ UI
    def _build(self):
        # Trois onglets au lieu de trois cadres empilés (demande du 29/12/2026) :
        # empilés, il fallait faire défiler deux consoles vides pour atteindre
        # les paquets Ubuntu, alors que c'est le geste le plus fréquent. Le
        # système vient donc en PREMIER. Chaque onglet a sa propre zone
        # défilante : sur un 13 pouces, seul son contenu défile, le sélecteur
        # reste en place.
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 8, 20, 16)
        outer.setSpacing(GAP)

        entete = QHBoxLayout()
        title = QLabel("Mises à jour")
        apply_title_style_to_label(title, "main")
        entete.addWidget(title)
        entete.addStretch(1)
        # Lien vers la fiche d'usage NPM (brique 25) — seulement si la page existe.
        if self._services.page_exists("installation"):
            guide = QPushButton("Guide : publier un service avec NPM")
            apply_button_style_to_widget(guide, "secondary")
            guide.clicked.connect(
                lambda: self._services.open_page(
                    "installation", parcours_id="usage_npm"
                )
            )
            entete.addWidget(guide)
        outer.addLayout(entete)

        # Onglets construits à la création (le test fumée doit tout construire).
        # Barre native masquée au profit d'un SegmentedSwitch, remplacé par une
        # liste déroulante sous 680 px (même principe que la page Sauvegardes).
        self._tabs = DynamicTabWidget()
        self._zones: dict[str, ZoneDefilante] = {}
        for nom, titre in _ONGLETS:
            zone = ZoneDefilante()
            self._zones[nom] = zone
            layout = zone.nouveau_contenu(marges=(0, GAP_SM, 0, 0), espacement=GAP)
            {"systeme": self._build_systeme_box,
             "docker": self._build_docker_box,
             "firmware": self._build_firmware_box}[nom](layout, zone)
            layout.addStretch(1)
            self._tabs.addTab(zone, titre)
        self._tabs.tabBar().hide()
        titres = [titre for _nom, titre in _ONGLETS]
        self._onglets_switch = SegmentedSwitch(titres)
        self._onglets_combo = SafeComboBox()
        self._onglets_combo.addItems(titres)
        self._onglets_switch.changed.connect(self._choisir_onglet)
        self._onglets_combo.activated.connect(self._choisir_onglet)
        self._tabs.currentChanged.connect(self._onglets_switch.set_index)
        self._tabs.currentChanged.connect(self._onglets_combo.setCurrentIndex)
        outer.addWidget(self._onglets_switch, 0, Qt.AlignLeft)
        outer.addWidget(self._onglets_combo)
        outer.addWidget(self._tabs, 1)
        self._appliquer_navigation_compacte()

        self._update_actions_enabled()
        self._apt_set_controls_enabled(True)   # « sécurité seulement » reste éteint
        self._fwupd_set_controls_enabled(True)  # « mettre à jour » reste éteint si 0

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._appliquer_navigation_compacte()

    def _appliquer_navigation_compacte(self):
        if not hasattr(self, "_onglets_combo"):
            return
        compacte = self.width() < 680
        self._onglets_switch.setVisible(not compacte)
        self._onglets_combo.setVisible(compacte)

    def _choisir_onglet(self, index: int) -> None:
        """Relais du sélecteur : un onglet masqué (APT ou fwupd éteint) reste fermé.

        `QTabWidget.setCurrentIndex` accepte un onglet caché, et les flèches du
        clavier passent sur la ligne cachée de la liste déroulante.
        """
        if 0 <= index < self._tabs.count() and self._tabs.isTabVisible(index):
            self._tabs.setCurrentIndex(index)
        else:
            # Remet le sélecteur sur l'onglet réellement affiché.
            self._onglets_switch.set_index(self._tabs.currentIndex())
            self._onglets_combo.setCurrentIndex(self._tabs.currentIndex())

    def _index_onglet(self, nom: str) -> int:
        for i, (cle, _titre) in enumerate(_ONGLETS):
            if cle == nom:
                return i
        return -1

    def _montrer_onglet(self, nom: str, visible: bool) -> None:
        """Montre ou cache un onglet (réglage « vérifier APT / fwupd » éteint)."""
        i = self._index_onglet(nom)
        if i < 0 or self._tabs.isTabVisible(i) == bool(visible):
            return
        self._tabs.setTabVisible(i, bool(visible))
        self._onglets_switch.set_segment_visible(i, bool(visible))
        self._onglets_combo.view().setRowHidden(i, not visible)
        if not visible and self._tabs.currentIndex() == i:
            for j in range(self._tabs.count()):
                if self._tabs.isTabVisible(j):
                    self._tabs.setCurrentIndex(j)
                    break

    def _compter_onglet(self, nom: str, nombre: int) -> None:
        """« Système · 12 » : le sélecteur dit où il y a quelque chose à faire."""
        i = self._index_onglet(nom)
        if i < 0:
            return
        titre = _ONGLETS[i][1]
        texte = f"{titre} · {nombre}" if nombre > 0 else titre
        self._onglets_switch.set_segment_text(i, texte)
        self._onglets_combo.setItemText(i, texte)

    @staticmethod
    def _bloc_console(console: QWidget, zone: ZoneDefilante) -> QWidget:
        """Console masquée tant qu'aucune opération n'y a écrit.

        Une console vide de 280 px occupait la moitié de l'écran pour rien.
        Elle apparaît au premier texte reçu (et la page défile jusqu'à elle),
        puis reste visible pour qu'on puisse relire la sortie.
        """
        bloc = QWidget()
        boite = QVBoxLayout(bloc)
        boite.setContentsMargins(0, GAP_SM, 0, 0)
        boite.setSpacing(PAD_XS)
        titre = QLabel("Déroulement")
        titre.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-weight:600; "
            f"font-size:{FONT_PT_CARTE}px;"
        )
        boite.addWidget(titre)
        boite.addWidget(console, 1)
        bloc.setVisible(False)
        vue = console.findChild(QPlainTextEdit)

        def _au_texte():
            if bloc.isHidden() and vue is not None and not vue.document().isEmpty():
                bloc.setVisible(True)
                QTimer.singleShot(0, lambda: zone.ensureWidgetVisible(bloc, 0, 0))

        if vue is not None:
            vue.textChanged.connect(_au_texte)
        return bloc

    @staticmethod
    def _note(texte: str) -> QLabel:
        """Petit texte d'explication en bas d'onglet, discret."""
        note = QLabel(texte)
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{COLORS['text_light']}; font-size:{FONT_PT_SM}px;")
        return note

    def _build_docker_box(self, layout: QVBoxLayout, zone: ZoneDefilante) -> None:
        """Onglet « Applications » (conteneurs Docker), comportement inchangé."""
        self._docker_bandeau = BandeauEtat()
        self._summary = self._docker_bandeau.resume
        self._summary.setText("Chargement…")
        self._lastcheck_label = self._docker_bandeau.ajouter_detail()
        self._lastcheck_label.setText("Mises à jour non vérifiées.")

        self._check_btn = QPushButton("Vérifier les mises à jour")
        apply_button_style_to_widget(self._check_btn, "secondary")
        self._check_btn.clicked.connect(self._check_updates)
        self._docker_bandeau.ajouter_bouton(self._check_btn)

        self._reload_btn = QPushButton("Rafraîchir")
        apply_button_style_to_widget(self._reload_btn, "reload")
        self._reload_btn.clicked.connect(self.refresh)
        self._docker_bandeau.ajouter_bouton(self._reload_btn)
        layout.addWidget(self._docker_bandeau)

        # Bandeau « plugin buildx absent » — masqué tant que la sonde n'a rien
        # trouvé à redire. Sans lui, un serveur sans buildx affichait « ? »
        # partout sans jamais dire pourquoi ni quoi faire.
        self._buildx_bar = QHBoxLayout()
        self._buildx_label = QLabel()
        self._buildx_label.setWordWrap(True)
        self._buildx_label.setStyleSheet(f"color:{COLORS['warning']};")
        self._buildx_bar.addWidget(self._buildx_label, 1)
        self._buildx_btn = QPushButton("Installer le plugin buildx")
        apply_button_style_to_widget(self._buildx_btn, "warning")
        self._buildx_btn.clicked.connect(self._installer_buildx)
        self._buildx_bar.addWidget(self._buildx_btn)
        self._buildx_label.setVisible(False)
        self._buildx_btn.setVisible(False)
        layout.addLayout(self._buildx_bar)

        # Une carte par application, chacune avec son propre bouton : plus
        # besoin de sélectionner une ligne avant d'agir.
        liste = QWidget()
        self._liste = QVBoxLayout(liste)
        self._liste.setContentsMargins(0, 0, 0, 0)
        self._liste.setSpacing(GAP_SM)
        self._lignes: list[_LigneApplication] = []
        # Cartes dépliées ou repliées à la main : gardé d'un rendu à l'autre.
        self._depliees: dict[str, bool] = {}
        layout.addWidget(liste)

        # Console de la mise à jour (pull + up -d).
        self._console = StreamConsole()
        self._console.stop_requested.connect(self._stop)
        self._console.setMinimumHeight(160)
        layout.addWidget(self._bloc_console(self._console, zone))

        # Explications repliées : utiles une fois, encombrantes ensuite.
        savoir = CarteRepliable("À savoir : applications épinglées et Dockge")
        # Voir core.updates.image_tag_suivi : certaines images sont épinglées
        # sur une version exacte qui ne sera jamais republiée — la détection
        # ne peut PAS les voir bouger. Sans ce rappel, un badge « à jour »
        # silencieux ferait croire à une surveillance qui n'existe pas.
        savoir.ajouter(texte_carte(
            "Une application « épinglée » reste sur la version choisie à "
            "l'installation. L'appli vous signale quand une version plus récente "
            "existe (le numéro est dans l'infobulle), sans jamais l'installer "
            "d'elle-même. Avant de changer, lisez ce qu'apporte la nouvelle "
            "version : une version majeure (le premier chiffre change) peut casser "
            "des réglages. « À vérifier soi-même » : la version n'est pas un "
            "numéro, rien ne peut la surveiller ; regardez de temps en temps sur "
            "le site de l'application.",
            secondaire=True,
        ))
        savoir.ajouter(texte_carte(
            "Vous pouvez aussi faire ces mises à jour dans Dockge, notamment celles "
            "des applications épinglées : il suffit d'y changer le numéro de "
            "version de l'application, puis de la redéployer.",
            secondaire=True,
        ))
        dockge_row = QHBoxLayout()
        self._dockge_btn = QPushButton("Ouvrir Dockge dans le navigateur")
        apply_button_style_to_widget(self._dockge_btn, "secondary")
        self._dockge_btn.setToolTip(
            "Ouvre une redirection SSH vers le port publié de Dockge, lorsqu'il est détecté."
        )
        self._dockge_btn.clicked.connect(self._ouvrir_dockge)
        self._dockge_btn.setEnabled(False)
        dockge_row.addWidget(self._dockge_btn)
        dockge_row.addStretch(1)
        ligne_dockge = QWidget()
        ligne_dockge.setLayout(dockge_row)
        dockge_row.setContentsMargins(0, 0, 0, 0)
        savoir.ajouter(ligne_dockge)
        layout.addWidget(savoir)

    # ============================================ onglet système (brique 22)
    def _build_systeme_box(self, layout: QVBoxLayout, zone: ZoneDefilante) -> None:
        """Onglet « Système » (paquets Ubuntu) : lecture sans sudo, gestes sudo."""
        self._sys_bandeau = BandeauEtat()
        self._sys_resume = self._sys_bandeau.resume
        self._sys_resume.setText("Chargement…")
        self._sys_index = self._sys_bandeau.ajouter_detail()
        self._sys_index.setText("—")

        self._sys_all_btn = QPushButton("Tout mettre à jour")
        apply_button_style_to_widget(self._sys_all_btn, "success")
        self._sys_all_btn.setToolTip(
            "Installe toutes les mises à jour en attente. Les fichiers de "
            "configuration modifiés à la main sont conservés (--force-confold) : "
            "aucune question ne peut bloquer la commande."
        )
        self._sys_all_btn.clicked.connect(self._apt_upgrade_tout)
        self._sys_bandeau.ajouter_bouton(self._sys_all_btn)
        layout.addWidget(self._sys_bandeau)

        actions = FlowLayout(espacement=GAP_SM)
        self._sys_index_btn = QPushButton("Actualiser l'index")
        apply_button_style_to_widget(self._sys_index_btn, "secondary")
        self._sys_index_btn.setToolTip(
            "sudo apt-get update — relit la liste des paquets disponibles, "
            "sans rien installer."
        )
        self._sys_index_btn.clicked.connect(self._apt_actualiser_index)
        actions.addWidget(self._sys_index_btn)

        self._sys_secu_btn = QPushButton("Sécurité seulement")
        apply_button_style_to_widget(self._sys_secu_btn, "secondary")
        self._sys_secu_btn.setToolTip(
            "N'installe que les paquets issus d'un dépôt « -security ». "
            "Les versions affichées dans la simulation sont épinglées. "
            "Les fichiers de configuration modifiés à la main sont conservés "
            "(--force-confold)."
        )
        self._sys_secu_btn.clicked.connect(self._apt_upgrade_securite)
        actions.addWidget(self._sys_secu_btn)

        self._sys_liste_btn = QPushButton("Voir la liste")
        apply_button_style_to_widget(self._sys_liste_btn, "secondary")
        self._sys_liste_btn.setToolTip(
            "Simule la mise à jour, sans sudo, pour lister les paquets concernés."
        )
        self._sys_liste_btn.clicked.connect(self._apt_charger_liste)
        actions.addWidget(self._sys_liste_btn)

        self._sys_reparer_btn = QPushButton("Réparer dpkg")
        apply_button_style_to_widget(self._sys_reparer_btn, "danger")
        self._sys_reparer_btn.setToolTip(
            "Reprend la configuration des paquets laissés incomplets. Ce bouton "
            "n'apparaît qu'après un diagnostic dpkg positif."
        )
        self._sys_reparer_btn.clicked.connect(self._apt_reparer_dpkg)
        self._sys_reparer_btn.setVisible(False)
        actions.addWidget(self._sys_reparer_btn)

        self._sys_audit_btn = QPushButton("Revérifier dpkg")
        apply_button_style_to_widget(self._sys_audit_btn, "secondary")
        self._sys_audit_btn.setToolTip(
            "Relance le diagnostic en lecture seule après un contrôle impossible."
        )
        self._sys_audit_btn.clicked.connect(self._apt_auditer_manuellement)
        self._sys_audit_btn.setVisible(False)
        actions.addWidget(self._sys_audit_btn)

        # Renvoi vers le geste qui termine une mise à jour noyau : la carte
        # « Redémarrer le serveur » du Tableau de bord (onglet Supervision).
        # Ce bouton n'agit pas sur le serveur, il change seulement de page ;
        # visible uniquement quand le serveur réclame un redémarrage.
        self._sys_redemarrer_btn = QPushButton("Aller redémarrer le serveur")
        apply_button_style_to_widget(self._sys_redemarrer_btn, "warning")
        self._sys_redemarrer_btn.setToolTip(
            "Ouvrez le Tableau de bord, onglet Supervision, sur la carte "
            "« Redémarrer le serveur ». Rien n'est lancé sans votre confirmation."
        )
        self._sys_redemarrer_btn.clicked.connect(self._aller_redemarrer)
        self._sys_redemarrer_btn.setVisible(False)
        actions.addWidget(self._sys_redemarrer_btn)
        layout.addLayout(actions)

        self._sys_tree = QTreeWidget()
        self._sys_tree.setColumnCount(len(_SYS_HEADERS))
        self._sys_tree.setHeaderLabels(_SYS_HEADERS)
        self._sys_tree.setStyleSheet(get_table_style())
        self._sys_tree.setRootIsDecorated(False)
        self._sys_tree.setSelectionMode(QAbstractItemView.NoSelection)
        self._sys_tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, self._sys_tree.columnCount()):
            self._sys_tree.header().setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self._sys_tree.setVisible(False)   # chargée à la demande
        self._sys_tree.setMinimumHeight(140)
        layout.addWidget(self._sys_tree)

        self._sys_console = ConsoleInteractive(interactif=self._apt_interactif())
        self._sys_console.definir_garde_interruption(
            self._apt_confirmer_interruption,
            self._apt_interruption_demandee,
        )
        # 100 px ne laissaient en pratique que quelques lignes après l'en-tête
        # et la zone de réponse. Une mise à jour devient impossible à relire.
        self._sys_console.setMinimumHeight(280)
        layout.addWidget(self._bloc_console(self._sys_console, zone))

        layout.addWidget(self._note(
            "Paquets du système d'exploitation du serveur, indépendants des "
            "applications Docker. La lecture ne demande aucun mot de passe ; "
            "les actions en demandent un, à saisir dans la console comme lors "
            "d'une mise à jour manuelle."
        ))

    # ========================================== onglet micrologiciels (brique 43)
    def _build_firmware_box(self, layout: QVBoxLayout, zone: ZoneDefilante) -> None:
        """Onglet « Micrologiciels » (firmware) : lecture sans sudo, 2 gestes sudo."""
        self._fw_bandeau = BandeauEtat()
        self._fw_resume = self._fw_bandeau.resume
        self._fw_resume.setText("Chargement…")
        self._fw_meta = self._fw_bandeau.ajouter_detail()
        self._fw_meta.setText("—")

        self._fw_update_btn = QPushButton("Mettre à jour les firmwares")
        apply_button_style_to_widget(self._fw_update_btn, "success")
        self._fw_update_btn.setToolTip(
            "sudo fwupdmgr update -y --no-reboot-check — applique les mises à jour "
            "en attente. fwupd ne redémarre jamais le serveur : à faire vous-même."
        )
        self._fw_update_btn.clicked.connect(self._fwupd_update)
        self._fw_bandeau.ajouter_bouton(self._fw_update_btn)
        layout.addWidget(self._fw_bandeau)

        actions = FlowLayout(espacement=GAP_SM)
        self._fw_refresh_btn = QPushButton("Actualiser les métadonnées")
        apply_button_style_to_widget(self._fw_refresh_btn, "secondary")
        self._fw_refresh_btn.setToolTip(
            "sudo fwupdmgr refresh --force — télécharge la liste des firmwares "
            "disponibles depuis LVFS, sans rien installer."
        )
        self._fw_refresh_btn.clicked.connect(self._fwupd_refresh_metadata)
        actions.addWidget(self._fw_refresh_btn)
        layout.addLayout(actions)

        self._fw_tree = QTreeWidget()
        self._fw_tree.setColumnCount(len(_FW_HEADERS))
        self._fw_tree.setHeaderLabels(_FW_HEADERS)
        self._fw_tree.setStyleSheet(get_table_style())
        self._fw_tree.setRootIsDecorated(False)
        self._fw_tree.setSelectionMode(QAbstractItemView.NoSelection)
        self._fw_tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, self._fw_tree.columnCount()):
            self._fw_tree.header().setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self._fw_tree.setVisible(False)   # affiché dès qu'il y a des appareils
        self._fw_tree.setMinimumHeight(140)
        layout.addWidget(self._fw_tree)

        self._fw_console = StreamConsole()
        self._fw_console.stop_requested.connect(self._fwupd_stop)
        self._fw_console.setMinimumHeight(160)
        layout.addWidget(self._bloc_console(self._fw_console, zone))

        # Un seul fait utile à rappeler, dit calmement (règle de ton des briques
        # 28/29 : le risque énoncé une fois, sans dramatiser). Le vrai point n'est
        # pas « c'est dangereux » mais « c'est l'appli qui ne redémarre pas ».
        layout.addWidget(self._note(
            "Firmwares des appareils du serveur (BIOS/UEFI, disques, contrôleurs), "
            "gérés par fwupd/LVFS. La lecture ne demande aucun mot de passe. Les "
            "mises à jour qui l'exigent s'appliquent au prochain redémarrage du "
            "serveur, que vous déclenchez vous-même : l'application ne redémarre "
            "jamais le serveur."
        ))

    # ------------------------------------------------- cycle de vie de la page
    def set_params(self, cadre: str = "", **_ignore):
        """Ouverture ciblée (vignette du Tableau de bord, recherche…).

        `cadre` = « systeme », « docker » (alias « applications ») ou « firmware ».
        """
        nom = (cadre or "").strip().lower()
        nom = {"applications": "docker", "conteneurs": "docker",
               "micrologiciels": "firmware"}.get(nom, nom)
        i = self._index_onglet(nom)
        if i >= 0 and self._tabs.isTabVisible(i):
            self._tabs.setCurrentIndex(i)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def _on_ssh_state(self, state: str):
        self._session_generation += 1
        if state == "connecté":
            self.refresh()
        else:
            # Les verdicts appartiennent au serveur/profil qui les a produits.
            self._check_generation += 1
            self._check_in_flight = 0
            self._check_in_flight_majeure = 0
            self._check_in_flight_epingles = 0
            self._inventory_generation += 1
            self._docker_operation_generation += 1
            self._digest_cache.clear()
            self._digest_cache_majeure.clear()
            self._pinned_latest_version.clear()
            self._containers = []
            self._stacks = []
            self._inventory_enrich_queue = []
            self._buildx_paquet = None
            self._buildx_label.setVisible(False)
            self._buildx_btn.setVisible(False)
            handle = self._handle
            self._handle = None
            if handle is not None:
                handle.stop()
                self._console.append_line("— connexion interrompue —")
                self._console.set_running(False)
            self._busy = False
            self._version_coupee()

            apt_handle = self._apt_handle
            self._apt_handle = None
            if apt_handle is not None:
                apt_handle.stop()
                self._sys_console.detacher(apt_handle)
                self._sys_console.append_line("— connexion interrompue —")
            self._apt_busy = False
            self._apt_etat = apt.EtatApt()
            self._apt_paquets = []
            self._apt_reparation_necessaire = False
            self._apt_audit_a_relancer = False
            self._sys_tree.clear()
            self._sys_tree.setVisible(False)
            self._sys_resume.setText("Non connecté au serveur.")
            self._sys_index.setText("—")
            self._sys_bandeau.definir_niveau("")
            self._compter_onglet("systeme", 0)

            fw_handle = self._fwupd_handle
            self._fwupd_handle = None
            if fw_handle is not None:
                fw_handle.stop()
                self._fw_console.append_line("— connexion interrompue —")
                self._fw_console.set_running(False)
            self._fwupd_busy = False
            self._fwupd_etat = fwupd.EtatFwupd()
            self._fw_tree.clear()
            self._fw_tree.setVisible(False)
            self._fw_resume.setText("Non connecté au serveur.")
            self._fw_meta.setText("—")
            self._fw_bandeau.definir_niveau("")
            self._compter_onglet("firmware", 0)

            self._lastcheck_label.setText("Mises à jour non vérifiées.")
            self._rebuild_tree()
            self._update_summary()
            self._set_controls_enabled(False)
            self._apt_set_controls_enabled(False)
            self._fwupd_set_controls_enabled(False)
            self._dockge_btn.setEnabled(False)

    # -------------------------------------------------------- inventaire
    def refresh(self):
        """Recharge l'inventaire Docker et l'état système/firmware (3 cadres)."""
        self._apt_refresh()
        self._fwupd_refresh()
        if self._busy or not self._ssh.is_connected():
            return
        self._inventory_generation += 1
        generation = self._inventory_generation
        self._ssh.run_async(
            _CMD_PS, lambda result, g=generation: self._on_ps(result, g)
        )

    def _on_ps(self, result, generation: int):
        if generation != self._inventory_generation:
            return
        if result.exit_code != 0:
            self._summary.setText("Impossible de lister les conteneurs (voir le journal).")
            return
        self._containers = parse_docker_ps(result.stdout)
        stacks_dir = str(self._config.get("stacks_dir"))
        self._ssh.run_async(
            build_find_stacks_cmd(stacks_dir),
            lambda r, g=generation: self._on_find(r, g),
        )

    def _on_find(self, result, generation: int):
        if generation != self._inventory_generation:
            return
        find_out = result.stdout if result.exit_code == 0 else ""
        stacks_dir = str(self._config.get("stacks_dir"))
        self._stacks = merge_stacks(self._containers, find_out, stacks_dir)
        self._inventory_enrich_queue = [s for s in self._stacks if not s.containers]
        self._enrichir_stack_suivante(generation)

    def _enrichir_stack_suivante(self, generation: int):
        """Lit le compose des stacks sans conteneur, une à la fois."""
        if generation != self._inventory_generation:
            return
        if not self._inventory_enrich_queue:
            self._finaliser_inventaire()
            return
        stack = self._inventory_enrich_queue.pop(0)
        if not stack.compose_file or not stack.compose_dir:
            self._enrichir_stack_suivante(generation)
            return
        cmd = build_compose_config_cmd(
            stack.compose_file, stack.compose_dir, stack.name
        )
        self._ssh.run_async(
            cmd,
            lambda r, st=stack, g=generation: self._on_stack_config(r, st, g),
        )

    def _on_stack_config(self, result, stack, generation: int):
        if generation != self._inventory_generation:
            return
        if result.exit_code == 0:
            services, images = parse_compose_services(result.stdout)
            stack.services = services
            stack.images = images
            stack.images_services = parse_compose_images_par_service(result.stdout)
        self._enrichir_stack_suivante(generation)

    def _finaliser_inventaire(self):
        self._rebuild_tree()
        self._update_summary()
        self._dockge_btn.setEnabled(
            self._dockge_container() is not None and not self._operation_active()
        )

    def _dockge_container(self):
        """Conteneur Dockge actif avec un port publié, ou None."""
        for container in self._containers:
            identifiants = {container.name.lower(), container.stack.lower(), container.service.lower()}
            if "dockge" in identifiants and container.running and extract_web_ports(container.ports):
                return container
        return None

    def _ouvrir_dockge(self):
        """Ouvre Dockge via la même redirection SSH que le tableau de bord."""
        if not self._require_connected():
            return
        container = self._dockge_container()
        if container is None:
            show_error(
                self, "Dockge inaccessible",
                "Aucun conteneur Dockge actif avec un port publié n'a été détecté.",
            )
            return
        ports = extract_web_ports(container.ports)
        # Le port interne officiel de Dockge est 5001 ; sinon repli sur le
        # premier port publié, comme le tableau de bord.
        remote_port = next(
            (hote for hote, interne in ports if interne == 5001), ports[0][0]
        )
        local_port = self._ssh.start_tunnel(container.name, remote_port)
        if local_port is None:
            show_error(
                self, "Dockge inaccessible",
                f"Impossible d'établir la redirection SSH vers le port {remote_port}.",
            )
            return
        webbrowser.open(f"http://localhost:{local_port}")

    def _rebuild_tree(self):
        """Reconstruit les cartes : les applications à mettre à jour en tête."""
        # Le bouton qui a le focus clavier le retrouve après reconstruction.
        courant = QApplication.focusWidget()
        focus = next(
            (b.property("cible") for l in self._lignes for b in l.boutons
             if b is courant), None,
        )
        for ligne in self._lignes:
            self._liste.removeWidget(ligne)
            ligne.hide()
            ligne.deleteLater()
        self._lignes = []

        verifie = bool(self._digest_cache)
        a_faire = 0
        a_jour = 0
        cartes = []
        for stack in self._stacks:
            status = stack_update_status(stack, self._digest_cache)
            a_faire += status in _STATUTS_A_FAIRE
            a_jour += status in _STATUTS_A_JOUR
            text, niveau = _MAJ_BADGE.get(status, _MAJ_BADGE["inconnu"])
            # Rien de vérifié : huit pastilles « inconnu » ne diraient rien.
            if status == "inconnu" and not verifie:
                text = ""
            # La sonde « majeur suivant » (core.updates.image_majeur_suivant)
            # est purement informative : elle ne prend le pas sur rien, elle
            # s'ajoute seulement quand le tag courant est déjà à jour — sinon
            # « MAJ dispo » ou « épinglé » restent le message prioritaire.
            if status in ("a_jour", "epingle_a_jour") and any(
                self._digest_cache_majeure.get(img) for img in stack.images
            ):
                text = f"{text} · version majeure suivante disponible"
                niveau = "info"
            # Quelles images ? Nommées dans la pastille quand la stack en a
            # plusieurs ; le détail complet va dans l'infobulle.
            couples = statuts_par_image(stack, self._digest_cache)
            services = logiciels_stack(stack)
            logiciels = []
            if len(services) > 1:
                logiciels = [self._etat_logiciel(stack, l, verifie) for l in services]
                concernes = [l for l, *_reste, maj in logiciels if maj]
                nombre = len(concernes)
                if nombre:
                    images = len({l.image for l in concernes})
                    pluriel = "s" if images > 1 else ""
                    # Une image partagée par deux services : une seule mise à
                    # jour, qui concerne les deux.
                    text = (
                        f"{images} mise{pluriel} à jour, {nombre} logiciels concernés"
                        if images < nombre else
                        f"{nombre} mise{pluriel} à jour sur {len(logiciels)} logiciels"
                    )
                    niveau = "warning"
            elif status in _STATUTS_NOMMES:
                concernees = [img for img, s in couples if s == status]
                if len(stack.images) > 1 and concernees:
                    text = f"{text} : {', '.join(concernees)}"
            bulle = "\n".join(
                f"{img} — {self._libelle_image(img, s)}" for img, s in couples
            )
            cartes.append((
                status not in _STATUTS_A_FAIRE, normaliser_comparaison(stack.name), stack,
                text, niveau, bulle if verifie else "", logiciels,
                _avis_base(services[0], niveau) if len(services) == 1 else "",
                any(base_a_tag_flottant(l.image) for l in services),
                self._cibles_version(stack, services),
            ))

        for (calme, _cle, stack, text, niveau, bulle, logiciels, avis, risque,
             cibles) in sorted(cartes, key=lambda c: c[:2]):
            ligne = _LigneApplication(
                stack, text, niveau, bulle, a_faire=not calme, logiciels=logiciels,
                ouverte=self._depliees.get(stack.name, not calme),
                avis=avis, risque=risque, cibles=cibles,
            )
            ligne.demande.connect(self._maj_demandee)
            ligne.version_demandee.connect(self._changer_version)
            ligne.compose_demande.connect(self._editer_compose)
            ligne.depliee.connect(self._depliees.__setitem__)
            self._liste.addWidget(ligne)
            self._lignes.append(ligne)

        if focus:
            for ligne in self._lignes:
                for bouton in ligne.boutons:
                    if bouton.property("cible") == focus:
                        bouton.setFocus()

        self._compter_onglet("docker", a_faire)
        if a_faire:
            niveau = "warning"
        elif self._stacks and a_jour == len(self._stacks):
            niveau = "ok"
        else:
            niveau = ""
        self._docker_bandeau.definir_niveau(niveau)
        self._update_actions_enabled()

    def _libelle_image(self, image: str, statut: str) -> str:
        """Statut d'une image, avec le numéro ou le tag comparé quand il aide."""
        lib = _MAJ_BADGE.get(statut, _MAJ_BADGE["inconnu"])[0]
        if statut in _STATUTS_AVEC_NUMERO and image in self._pinned_latest_version:
            return f"{lib} (dernière : {self._pinned_latest_version[image]})"
        if statut in _STATUTS_AVEC_CIBLE and (cible := image_tag_latest_cible(image)):
            return f"{lib} (version comparée : {cible})"
        return lib

    def _cibles_version(self, stack, services) -> dict[str, tuple[str, bool]]:
        """{service: (nouvelle étiquette, majeure ?)} des logiciels qu'on sait faire monter.

        Il faut un statut qui le justifie (core.version_epinglee.peut_changer_seul :
        jamais une base de données en version majeure) et le numéro lu sur
        `latest` par la sonde ; l'étiquette garde la forme de l'actuelle.
        """
        cibles = {}
        for logiciel in services:
            image = logiciel.image
            if not image:
                continue
            seul = StackInfo(stack.name, "", "", images=[image])
            statut = stack_update_status(seul, self._digest_cache)
            dernier = self._pinned_latest_version.get(image, "")
            # Le nom exact de l'image ne suffit pas (`bitnami/mongodb`…) :
            # nom du service et mots du dépôt comptent aussi.
            role = logiciel.role
            if ressemble_a_une_base(logiciel.service, image):
                role = "base de données"
            cible = ""
            if dernier and peut_changer_seul(role, statut):
                cible = etiquette_cible(separer_image(image)[1], dernier)
            elif (
                statut in ("a_jour", "epingle_a_jour")
                and self._digest_cache_majeure.get(image)
                and peut_changer_seul(role, "epingle_majeure_dispo")
            ):
                # Étiquette « majeure seule » (`dockge:1`) à jour, et la sonde a
                # trouvé `dockge:2` : c'est la seule façon d'y passer.
                suivant = image_majeur_suivant(image)
                cible = separer_image(suivant)[1] if suivant else ""
            tag = separer_image(image)[1]
            base = role == "base de données"
            if cible and base and est_majeure(tag, cible, base=True, image=image):
                # MySQL 8.0 → 8.4 : « même majeure » pour la sonde, pas pour
                # les fichiers de données.
                cible = ""
            if cible and saut_majeur(tag, cible) > 1:
                # Nextcloud (et d'autres) refusent de sauter une majeure : il
                # faut passer par chacune, à la main.
                cible = ""
            if cible:
                cibles[logiciel.service] = (cible, est_majeure(tag, cible))
        return cibles

    def _etat_logiciel(self, stack, logiciel, verifie: bool):
        """(logiciel, texte, niveau, bulle, à mettre à jour) pour sa ligne."""
        seul = StackInfo(stack.name, "", "", images=[logiciel.image] if logiciel.image else [])
        statut = stack_update_status(seul, self._digest_cache)
        texte, niveau = _MAJ_BADGE.get(statut, _MAJ_BADGE["inconnu"])
        if statut == "inconnu" and (not verifie or not logiciel.image):
            texte = ""
        if statut in ("a_jour", "epingle_a_jour") and self._digest_cache_majeure.get(
            logiciel.image
        ):
            texte = f"{texte} · version majeure suivante disponible"
            niveau = "info"
        bulle = self._libelle_image(logiciel.image, statut) if verifie else ""
        return logiciel, texte, niveau, bulle, statut in _STATUTS_A_FAIRE

    def _update_summary(self):
        total = len(self._stacks)
        actives = sum(1 for s in self._stacks if s.running)
        arretees = total - actives
        self._summary.setText(
            f"{total} application{'s' if total > 1 else ''} · "
            f"{actives} en cours · {arretees} arrêtée{'s' if arretees > 1 else ''}"
        )

    # ------------------------------------------------------------- les cartes
    def _update_actions_enabled(self):
        libre = not self._operation_active()
        for ligne in self._lignes:
            ligne.definir_actif(libre)

    def _maj_demandee(self, name: str, service: str):
        for stack in self._stacks:
            if stack.name == name:
                self._update_stack(stack, service)
                return

    # ------------------------------------------- versions épinglées (compose)
    def _stack_nommee(self, name: str):
        return next((s for s in self._stacks if s.name == name), None)

    @staticmethod
    def _fichiers_compose(stack) -> list[str]:
        return [f.strip() for f in (stack.compose_file or "").split(",") if f.strip()]

    def _editer_compose(self, name: str):
        """Ouvre le compose de l'application dans l'éditeur de fichiers (brique 70).

        L'éditeur garde ses propres règles : copie de l'ancien fichier, refus si le
        fichier a changé entre-temps, contrôle par `docker compose config`. Le
        changement ne prend effet qu'une fois l'application recréée (mise à jour,
        ou redémarrage proposé par l'éditeur s'il le propose).
        """
        stack = self._stack_nommee(name)
        if stack is None or self._operation_active() or not self._require_connected():
            return
        fichiers = self._fichiers_compose(stack)
        if not fichiers:
            show_error(
                self, "Fichier compose introuvable",
                f"Aucun fichier de déploiement (compose) connu pour l'application « {name} ».",
            )
            return
        from ui.editeur_fichier import ouvrir_editeur

        ouvrir_editeur(self, self._ssh, chemin=fichiers[0], services=self._services)
        self.refresh()

    def _changer_version(self, name: str, service: str):
        """« Passer en X… » : lire, vérifier le registre, confirmer, écrire, mettre à jour.

        Enchaînement asynchrone (l'interface ne bloque jamais) ; `self._busy`
        tient les autres boutons pendant les lectures. Chaque étape vérifie que
        la page n'est pas passée à autre chose (`_version_gen`).
        """
        stack = self._stack_nommee(name)
        if stack is None or self._operation_active() or not self._require_connected():
            return
        logiciel = next((l for l in logiciels_stack(stack) if l.service == service), None)
        cible, _majeure = self._cibles_version(
            stack, [logiciel] if logiciel else []
        ).get(service, ("", False))
        fichiers = self._fichiers_compose(stack)
        if not cible or not fichiers:
            show_error(
                self, "Changement de version",
                "La version proposée n'est plus connue : revérifiez les mises à jour.",
            )
            return
        self._version_gen = getattr(self, "_version_gen", 0) + 1
        contexte = {
            "gen": self._version_gen, "stack": stack, "logiciel": logiciel,
            "cible": cible, "a_lire": list(fichiers), "composes": [],
            "env": None, "lectures": {},
        }
        self._busy = True
        self._set_controls_enabled(False)
        self._update_actions_enabled()
        self._version_texte_avant = self._lastcheck_label.text()
        self._lastcheck_label.setText(
            f"Préparation du passage de « {service} » en {cible}…"
        )
        self._version_lire_suivant(contexte)

    def _version_abandon(self, titre: str = "", message: str = ""):
        self._busy = False
        self._set_controls_enabled(True)
        self._update_actions_enabled()
        self._lastcheck_label.setText(getattr(self, "_version_texte_avant", ""))
        if message:
            show_error(self, titre or "Changement de version", message)

    def _version_perime(self, contexte) -> bool:
        """Réponse à ignorer ? Une connexion perdue libère aussi la page."""
        if contexte["gen"] != getattr(self, "_version_gen", 0):
            return True
        if not self._ssh.is_connected():
            chemin = contexte.pop("ecriture_en_cours", "")
            self._version_abandon(message=(
                f"La connexion a été perdue pendant l'écriture de {chemin} : le "
                "fichier a pu être modifié ou non. Une fois reconnecté, vérifiez-le "
                "avec « Modifier le compose… »."
            ) if chemin else "")
            return True
        return False

    def _version_lire(self, contexte, chemin: str, sudo: bool, suite):
        """Lit un fichier par le script de l'éditeur (empreinte, droits, contenu)."""
        try:
            cmd = edition_fichier.build_lecture_cmd(chemin, sudo=sudo)
        except edition_fichier.ErreurEdition as exc:
            self._version_abandon(message=str(exc))
            return
        entree = None
        if sudo:
            cmd, entree = preparer_sudo(self, cmd, self._ssh)
            if cmd is None:
                self._version_abandon()
                return

        def lu(resultat):
            if self._version_perime(contexte):
                return
            lecture = edition_fichier.analyser_lecture(resultat.stdout)
            if lecture.etat == "illisible" and not sudo:
                self._version_lire(contexte, chemin, True, suite)
                return
            # Encodage douteux (latin-1…) : la réécriture remplacerait des
            # caractères (un mot de passe du .env, par exemple).
            if lecture.etat not in ("ok", "absent") or lecture.binaire \
                    or lecture.encodage_douteux:
                self._version_abandon(message=(
                    f"Impossible de lire {chemin} sur le serveur. Utilisez "
                    "« Modifier le compose… » pour le changer à la main."
                ))
                return
            contexte["lectures"][chemin] = (lecture, sudo)
            suite(lecture)

        self._ssh.run_async(cmd, lu, input_data=entree, resume=f"lecture de {chemin}")

    def _version_lire_suivant(self, contexte):
        if not contexte["a_lire"]:
            self._version_preparer(contexte)
            return
        chemin = contexte["a_lire"].pop(0)

        def suite(lecture):
            if lecture.etat == "ok":
                contexte["composes"].append((chemin, lecture.contenu))
            self._version_lire_suivant(contexte)

        self._version_lire(contexte, chemin, False, suite)

    def _version_preparer(self, contexte):
        logiciel = contexte["logiciel"]
        try:
            changement = preparer_changement(
                logiciel.image, contexte["cible"], contexte["composes"],
                contexte["env"], service=logiciel.service,
            )
        except ChangementImpossible as exc:
            self._version_abandon(message=(
                f"{exc}\n\nUtilisez « Modifier le compose… » sur la carte de "
                "l'application."
            ))
            return
        if changement.variable and contexte["env"] is None:
            # L'étiquette vient d'une variable : lire le .env (fichier absent = vide).
            chemin_env = posixpath.join(contexte["stack"].compose_dir, ".env")

            def suite(lecture):
                contenu = lecture.contenu if lecture.etat == "ok" else ""
                contexte["env"] = (chemin_env, contenu)
                self._version_preparer(contexte)

            self._version_lire(contexte, chemin_env, False, suite)
            return
        contexte["changement"] = changement
        # L'étiquette existe-t-elle sur le registre ? Sinon le `pull` échouerait
        # APRÈS avoir réécrit le compose.
        self._ssh.run_async(
            build_index_digest_cmd(changement.image_apres),
            lambda r, c=contexte: self._version_registre(r, c),
        )

    def _version_registre(self, resultat, contexte):
        if self._version_perime(contexte):
            return
        changement = contexte["changement"]
        if resultat.exit_code != 0 or not parse_index_digest(resultat.stdout):
            raison = raison_echec_latest(f"{resultat.stdout}\n{resultat.stderr}")
            message = {
                "epingle_sans_latest": (
                    f"L'étiquette {changement.image_apres} n'existe pas sur le "
                    "registre : l'éditeur du compose vous laissera choisir la bonne."
                ),
                "epingle_quota": (
                    "Docker Hub a limité les requêtes : réessayez dans quelques "
                    "minutes."
                ),
            }.get(raison, (
                f"Impossible de vérifier que {changement.image_apres} existe sur le "
                "registre (réseau ou registre injoignable). Rien n'a été modifié."
            ))
            self._version_abandon(message=message)
            return
        self._version_confirmer(contexte)

    def _version_confirmer(self, contexte):
        stack, logiciel = contexte["stack"], contexte["logiciel"]
        changement = contexte["changement"]
        tag_avant = separer_image(changement.image_avant)[1]
        # Seuls les services dont la ligne `image:` change sont téléchargés et
        # recréés : jamais toute l'application (une base en `latest` à côté
        # pourrait sinon changer de version majeure au passage).
        services = list(changement.services)
        contexte["services"] = services
        textes_compose = "\n".join(t for _c, t in contexte["composes"])
        bases = [
            nom for nom in services
            if ressemble_a_une_base(nom, logiciel.image, bloc_service(textes_compose, nom))
        ]
        majeure = est_majeure(
            tag_avant, contexte["cible"], base=bool(bases), image=logiciel.image
        )
        contexte["bases"] = bases
        # Revérifié ici, sur l'étiquette réellement visée et avec les volumes du
        # compose : le bouton ne savait que le nom de l'image.
        if majeure and bases:
            self._version_abandon(message=(
                f"« {', '.join(bases)} » ressemble à une base de données, et "
                f"{tag_avant} → {contexte['cible']} change de version majeure : ses "
                "données pourraient ne plus être relues. Faites une sauvegarde, lisez "
                "la procédure de mise à niveau, puis utilisez « Modifier le compose… »."
            ))
            return
        ts = edition_fichier.horodatage()
        contexte["ts"] = ts
        fichier = changement.fichiers[0]
        apercu = [
            f"# {fichier.chemin}",
            edition_fichier.resume_diff(fichier.avant, fichier.apres),
            f"# copie de l'ancien fichier : "
            f"{edition_fichier.chemin_sauvegarde(fichier.chemin, ts)}",
            "",
        ]
        notes = []
        note = self._update_note(stack.name)
        if note:
            notes.append(note)
        if changement.digest_retire:
            notes.append(
                "L'empreinte @sha256 qui figeait l'image est retirée : elle "
                "désignait l'ancienne version."
            )
        arretes = [
            l.service for l in logiciels_stack(stack)
            if not l.running and l.service in services
        ]
        if arretes:
            notes.append(f"Sera aussi démarré (arrêté pour l'instant) : {', '.join(arretes)}.")
        apercu += [f"# {ligne}" for n in notes for ligne in n.splitlines()]
        apercu += [
            build_compose_pull_cmd(stack.compose_file, stack.compose_dir, services, stack.name),
            build_compose_up_cmd(stack.compose_file, stack.compose_dir, services, stack.name),
        ]
        qui = (
            f"le logiciel « {services[0]} » est mis" if len(services) == 1 else
            f"les logiciels {', '.join(f'« {n} »' for n in services)} sont mis"
        )
        texte = (
            f"Passer « {logiciel.service} » de « {stack.name} » de "
            f"{changement.image_avant} à {changement.image_apres} ?\n\n"
            f"L'étiquette est réécrite dans le fichier ci-dessous, puis {qui} à "
            "jour (téléchargement, puis redémarrage)."
        )
        if bases:
            texte += (
                "\n\nC'est une base de données : faites une sauvegarde avant, "
                "et lisez les notes de version."
            )
        elif majeure:
            texte += (
                "\n\nNouvelle version majeure : lisez les notes de version "
                "avant (réglages qui changent, migration…)."
            )
        if not confirm_action(
            self, "Changer de version", texte, "\n".join(apercu), danger=True,
        ):
            self._version_abandon()
            return
        self._version_ecrire(
            contexte, fichier.chemin, fichier.apres, contexte["lectures"][fichier.chemin],
            lambda bilan: self._version_ecrit(contexte, bilan),
        )

    def _version_ecrire(self, contexte, chemin: str, contenu: str, lecture_sudo,
                        suite, sha_attendu: str | None = None):
        """Écrit par le script de l'éditeur (empreinte, copie, contrôle compose)."""
        lecture, sudo_lecture = lecture_sudo
        existait = lecture.etat == "ok"
        # Compose d'une stack Dockge : souvent à root. sudo seulement s'il le faut.
        if existait:
            libre = lecture.inscriptible and lecture.dossier_inscriptible
        else:
            libre = lecture.inscriptible     # « absent » : dossier inscriptible ?
        sudo = sudo_lecture or not libre
        validateur = edition_fichier.validateur_pour(chemin)
        try:
            cmd = edition_fichier.build_ecriture_cmd(
                chemin, contenu, edition_fichier.horodatage(),
                sha_attendu=lecture.sha if sha_attendu is None else sha_attendu,
                existait=existait, sudo=sudo,
                validateur=validateur.identifiant if validateur else "",
            )
        except edition_fichier.ErreurEdition as exc:
            self._version_abandon(message=str(exc))
            return
        entree = None
        if sudo:
            cmd, entree = preparer_sudo(self, cmd, self._ssh)
            if cmd is None:
                self._version_abandon()
                return

        def ecrit(resultat):
            if self._version_perime(contexte):
                return
            contexte.pop("ecriture_en_cours", None)
            if resultat.exit_code != 0:
                erreur = (resultat.stderr or "").strip()
                if "CHANGE|" in erreur:
                    raison = f"{chemin} a changé depuis sa lecture : rien n'a été écrit."
                elif "VALIDATION|" in erreur:
                    raison = (
                        f"Docker Compose refuse le fichier modifié : {chemin} "
                        "n'a pas été touché."
                    )
                else:
                    raison = f"L'écriture de {chemin} a échoué (code {resultat.exit_code})."
                self._version_abandon(message=(
                    f"{raison}\n\nUtilisez « Modifier le compose… » pour le "
                    "changer à la main."
                ))
                return
            suite(edition_fichier.analyser_ecriture(resultat.stdout))

        contexte["ecriture_en_cours"] = chemin
        self._ssh.run_async(
            cmd, ecrit, input_data=entree,
            # La commande contient le fichier (un .env porte des mots de passe).
            resume=edition_fichier.resume_ecriture(chemin, contenu),
        )

    def _version_ecrit(self, contexte, bilan):
        """Fichier réécrit : la mise à jour des seuls services concernés suit.

        Le passage est retenu jusqu'au résultat (`_on_update_finished`) : en cas
        d'échec, la personne doit savoir que le fichier dit déjà la nouvelle
        version, où est l'ancien, et pouvoir le remettre.
        """
        fichier = contexte["changement"].fichiers[0]
        lecture, sudo = contexte["lectures"][fichier.chemin]
        self._version_en_cours = {
            "contexte": contexte, "fichier": fichier, "sauvegarde": bilan.sauvegarde,
            "lecture": (lecture, sudo),
        }
        self._busy = False
        self._run_update(contexte["stack"], contexte["services"])

    def _version_coupee(self) -> None:
        """Connexion perdue pendant un passage de version : le dire, l'oublier.

        La fin du flux ne reviendra pas (`_handle` remis à None) : sans ce
        message, la personne ignorerait que le fichier dit déjà la nouvelle
        version ; et l'oublier évite qu'une mise à jour ordinaire, plus tard,
        propose de « revenir » sur ce vieux passage.
        """
        passage = getattr(self, "_version_en_cours", None)
        self._version_en_cours = None
        if not passage:
            return
        contexte, fichier = passage["contexte"], passage["fichier"]
        copie = passage["sauvegarde"] or "une copie .bak à côté du fichier"
        self._evenement(
            f"Passage de {contexte['logiciel'].service}@{contexte['stack'].name} en "
            f"{contexte['cible']} interrompu (connexion perdue)", "probleme",
            "Le fichier porte déjà la nouvelle étiquette ; l'ancien est gardé à côté.",
        )
        show_error(
            self, "Changement de version interrompu",
            f"La connexion a été perdue pendant la mise à jour. {fichier.chemin} dit "
            f"déjà {contexte['cible']} ; l'ancien fichier est gardé dans {copie}.\n\n"
            "Une fois reconnecté, relancez la mise à jour de l'application, ou "
            "remettez l'ancien fichier avec « Modifier le compose… ».",
        )

    def _version_resultat(self, code: int) -> bool:
        """Après pull/up d'un passage de version. True si le cas est traité ici."""
        passage = getattr(self, "_version_en_cours", None)
        self._version_en_cours = None
        if not passage:
            return False
        contexte, fichier = passage["contexte"], passage["fichier"]
        stack, logiciel = contexte["stack"], contexte["logiciel"]
        tag_avant = separer_image(contexte["changement"].image_avant)[1]
        quoi = f"{logiciel.service}@{stack.name}"
        if code == 0:
            self._evenement(
                f"Version de {quoi} changée : {tag_avant} → {contexte['cible']}",
                "reussite",
                "L'étiquette a été réécrite (copie de l'ancien fichier gardée à côté).",
            )
            self._version_evenement_fait = True
            return False   # suite habituelle (images orphelines)
        self._evenement(
            f"Échec du passage de {quoi} en {contexte['cible']}", "probleme",
            "Le fichier porte déjà la nouvelle étiquette ; l'ancien est gardé à côté.",
        )
        copie = passage["sauvegarde"] or "une copie .bak à côté du fichier"
        texte = (
            f"La mise à jour a échoué (code {code}). Voir la console et le journal.\n\n"
            f"Attention : {fichier.chemin} dit déjà {contexte['cible']}. L'ancien "
            f"fichier est gardé dans {copie}.\n\n"
            f"Remettre l'ancien fichier, puis relancer {', '.join(contexte['services'])} "
            f"avec l'ancienne version ({tag_avant}) ?\n\n"
            "⚠ Si la nouvelle version a démarré avant d'échouer, elle a pu convertir "
            "ses données : l'ancienne risque alors de ne plus les relire."
        )
        if contexte.get("bases"):
            texte += (
                " C'est une base de données : en cas de doute, restaurez plutôt la "
                "sauvegarde faite avant (page Restauration)."
            )
        apercu = [
            f"# {fichier.chemin}",
            edition_fichier.resume_diff(fichier.apres, fichier.avant),
            "",
            build_compose_pull_cmd(
                stack.compose_file, stack.compose_dir, contexte["services"], stack.name
            ),
            build_compose_up_cmd(
                stack.compose_file, stack.compose_dir, contexte["services"], stack.name
            ),
        ]
        if not confirm_action(
            self, "Revenir à l'ancienne version", texte, "\n".join(apercu), danger=True,
        ):
            return True
        self._version_gen = getattr(self, "_version_gen", 0) + 1
        contexte["gen"] = self._version_gen
        self._busy = True
        self._set_controls_enabled(False)
        self._update_actions_enabled()
        self._version_texte_avant = self._lastcheck_label.text()

        def remis(_bilan):
            self._evenement(
                f"Ancien fichier remis pour {quoi} ({tag_avant})", "info",
                "Après l'échec du passage à une nouvelle version.",
            )
            self._busy = False
            self._run_update(stack, contexte["services"])

        # L'empreinte attendue est celle du fichier tel qu'on l'a écrit : s'il a
        # bougé depuis, on ne l'écrase pas.
        self._version_ecrire(
            contexte, fichier.chemin, fichier.avant, passage["lecture"], remis,
            sha_attendu=edition_fichier.empreinte(fichier.apres),
        )
        return True

    # ------------------------------------------------------- mise à jour
    def _update_stack(self, stack, service: str = ""):
        if self._operation_active() or not self._require_connected():
            return
        # Une mise à jour ordinaire ne reprend jamais un ancien passage de version.
        self._version_en_cours = None
        if not stack.compose_file or not stack.compose_dir:
            show_error(
                self,
                "Fichier compose introuvable",
                f"Aucun fichier de déploiement (compose) connu pour l'application « {stack.name} ».",
            )
            return

        pull = build_compose_pull_cmd(
            stack.compose_file, stack.compose_dir, service, stack.name
        )
        up = build_compose_up_cmd(
            stack.compose_file, stack.compose_dir, service, stack.name
        )

        preview_lines: list[str] = []
        note = self._update_note(stack.name)
        # `up -d` démarre ce qui était arrêté : le dire avant.
        arretes = [
            l.service for l in logiciels_stack(stack)
            if not l.running and (not service or l.service == service)
        ]
        if arretes:
            note = "\n".join(filter(None, (
                note, f"Sera aussi démarré (arrêté pour l'instant) : {', '.join(arretes)}."
            )))
        for logiciel in logiciels_stack(stack):
            if service and logiciel.service != service:
                continue
            majeure = self._digest_cache_majeure.get(logiciel.image)
            avis = _avis_base(logiciel, "info" if majeure else "")
            if avis:
                note = "\n".join(filter(None, (note, f"{logiciel.service} : {avis}")))
        if note:
            preview_lines += [f"# {line}" for line in note.splitlines()]
            preview_lines.append("")
        preview_lines += [pull, up]

        cible = f"le service « {service} » de " if service else ""
        if not confirm_action(
            self,
            "Mettre à jour",
            f"Mettre à jour {cible}l'application « {stack.name} » "
            "(téléchargement de la nouvelle version, puis redémarrage) ?",
            "\n".join(preview_lines),
            danger=True,
        ):
            return
        self._run_update(stack, service)

    def _update_note(self, name: str) -> str:
        """Rappel spécifique affiché dans la confirmation, selon la stack."""
        low = name.lower()
        postgres = str(self._config.get("postgres_container")).lower()
        if low == "postgres" or (postgres and postgres in low):
            return (
                "Base de données : les services qui utilisent Postgres seront "
                "coupés pendant le redémarrage."
            )
        if low in ("npm", "dockge"):
            return (
                "Sûr depuis ici : l'appli ne dépend ni de Dockge ni de NPM "
                "(elle passe par SSH), la mise à jour ne se coupe pas la branche."
            )
        return ""

    def _run_update(self, stack, service):
        """`service` : "" (toute l'appli), un nom, ou une liste de noms."""
        cmd = build_compose_update_cmd(
            stack.compose_file, stack.compose_dir, service, stack.name
        )
        noms = [service] if isinstance(service, str) else list(service)
        noms = [n for n in noms if n]
        images_ciblees = {
            c.image for c in stack.containers
            if c.image and (not noms or c.service in noms)
        }
        for image in images_ciblees or set(stack.images):
            self._digest_cache.pop((stack.name, image), None)
            self._digest_cache_majeure.pop(image, None)
        self._lastcheck_label.setText(
            "Une mise à jour est en cours : les résultats seront à revérifier."
        )
        self._busy = True
        self._docker_operation_generation += 1
        operation = self._docker_operation_generation
        self._set_controls_enabled(False)
        self._apt_set_controls_enabled(False)
        self._fwupd_set_controls_enabled(False)
        self._console.clear()
        cible = f"{'+'.join(noms)}@{stack.name}" if noms else stack.name
        self._update_cible = cible          # libellé retenu pour l'historique (brique 24)
        self._console.append_line(f"== Mise à jour de {cible} ==")
        self._console.set_running(True)

        handle = self._ssh.stream(cmd)
        self._handle = handle
        handle.line_received.connect(self._console.append_line)
        handle.finished.connect(
            lambda code, h=handle, op=operation: self._on_update_finished(code, h, op)
        )

    def _on_update_finished(self, code: int, handle, operation: int):
        if handle is not self._handle:
            return  # fin d'un flux déjà remplacé
        self._handle = None
        self._busy = False
        libelle = "réussite" if code == 0 else "échec"
        self._console.append_line(f"— terminé (code {code}, {libelle}) —")
        self._console.set_running(False)
        self._set_controls_enabled(True)
        self._apt_set_controls_enabled(True)
        self._fwupd_set_controls_enabled(True)
        self.refresh()
        self._version_evenement_fait = False
        if self._version_resultat(code):
            return
        cible = getattr(self, "_update_cible", "") or "l'application"
        if not self._version_evenement_fait:   # un passage de version a déjà le sien
            self._evenement(
                f"Application {cible} mise à jour" if code == 0
                else f"Échec de la mise à jour de {cible}",
                "reussite" if code == 0 else "probleme",
            )
        if code == 0:
            # Une MAJ réussie laisse souvent des images orphelines : on propose de nettoyer.
            self._ssh.run_async(
                _CMD_DANGLING,
                lambda r, op=operation: self._on_dangling_after_update(r, op),
            )
        else:
            show_error(
                self,
                "Mise à jour",
                f"La mise à jour a échoué (code {code}). Voir la console et le journal.",
            )

    def _on_dangling_after_update(self, result, operation: int):
        if operation != self._docker_operation_generation or self._operation_active():
            return
        if result.exit_code != 0:
            return
        images = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        if not images:
            return
        preview = "# images orphelines :\n" + "\n".join(images) + f"\n\n{_CMD_PRUNE_IMAGES}"
        if confirm_action(
            self,
            "Images orphelines",
            f"La mise à jour a laissé {len(images)} image(s) orpheline(s). Les supprimer ?",
            preview,
            danger=True,
        ):
            self._ssh.run_async(_CMD_PRUNE_IMAGES, self._on_prune_finished)

    def _on_prune_finished(self, result):
        if result.exit_code != 0:
            show_error(
                self, "Nettoyage des images",
                f"Le nettoyage a échoué (code {result.exit_code}). Consulte le journal.",
            )
            self._evenement("Échec du nettoyage des images Docker", "probleme")
            return
        self._evenement("Images Docker orphelines supprimées", "reussite")
        self.refresh()

    def _stop(self):
        """Stoppe le flux de mise à jour en cours (idempotent)."""
        handle = self._handle
        if handle is not None:
            handle.stop()

    # ------------------------------------------- détection des MAJ (séquentiel)
    def _check_updates(self):
        if self._operation_active() or not self._require_connected():
            return
        images = unique_images(self._stacks)
        pinned = unique_pinned_images(self._stacks)
        if not images and not pinned:
            show_error(
                self,
                "Vérifier les mises à jour",
                "Aucune image à vérifier pour le moment (inventaire vide ?).",
            )
            return
        self._check_queue = images
        self._check_i = 0
        self._check_done = 0
        self._check_in_flight = 0
        self._check_generation += 1
        generation = self._check_generation
        self._check_cache_temp = {}
        self._registry_cache_temp = {}
        self._local_images_temp = {}
        self._pinned_cache_temp = {}
        self._pinned_latest_version.clear()
        self._digest_cache.clear()
        self._digest_cache_majeure.clear()
        self._rebuild_tree()
        self._runtime_queue = []
        for stack in self._stacks:
            for image in stack.images:
                if image not in images:
                    continue
                containers = [c.name for c in stack.containers if c.image == image and c.name]
                self._runtime_queue.append((stack, image, containers))
        self._check_queue_majeure = [
            (img, suivant) for img in images if (suivant := image_majeur_suivant(img))
        ]
        self._check_i_majeure = 0
        self._check_done_majeure = 0
        self._check_in_flight_majeure = 0
        self._check_queue_epingles = pinned
        self._check_i_epingles = 0
        self._check_done_epingles = 0
        self._check_in_flight_epingles = 0
        self._busy = True
        self._set_controls_enabled(False)
        self._apt_set_controls_enabled(False)
        self._fwupd_set_controls_enabled(False)
        # Sonde à chaque campagne : une commande instantanée, toujours juste —
        # y compris si le plugin vient d'être installé depuis un autre terminal.
        self._lastcheck_label.setText("Vérification du plugin buildx…")
        self._ssh.run_async(
            build_buildx_version_cmd(),
            lambda r, g=generation: self._on_buildx_probe(r, g),
        )

    # ------------------------------------------------------- sonde buildx
    def _on_buildx_probe(self, result, generation: int):
        """Plugin présent → campagne. Absent → on le dit, on ne devine pas."""
        if generation != self._check_generation:
            return
        if result.exit_code == 0:
            self._buildx_label.setVisible(False)
            self._buildx_btn.setVisible(False)
            local_targets = list(
                dict.fromkeys(
                    self._check_queue + [img for img, _ in self._check_queue_epingles]
                )
            )
            self._lastcheck_label.setText(
                f"Lecture des images locales ({len(local_targets)})…"
            )
            self._ssh.run_async(
                build_inspect_digests_batch_cmd(local_targets),
                lambda r, g=generation: self._on_inspect_batch(r, g),
            )
            return
        self._busy = False
        self._set_controls_enabled(True)
        self._apt_set_controls_enabled(True)
        self._fwupd_set_controls_enabled(True)
        self._lastcheck_label.setText("Vérification impossible.")
        sortie = "\n".join(
            morceau for morceau in (result.stdout, result.stderr) if morceau
        )
        if not buildx_est_absent(sortie):
            self._buildx_label.setText(
                "La sonde Docker buildx a échoué, mais sa sortie ne permet pas "
                "d'affirmer que le plugin est absent. Vérifiez le journal, les "
                "droits Docker et la connexion au serveur."
            )
            self._buildx_label.setVisible(True)
            self._buildx_btn.setVisible(False)
            self._evenement(
                "Vérification Docker impossible", "probleme",
                "la sonde buildx a échoué pour une raison indéterminée",
            )
            return
        self._buildx_label.setText(
            "Le plugin « buildx » de Docker n'est pas installé sur le serveur : "
            "impossible de comparer les images locales à celles du registre. "
            "Les autres fonctions de la page ne sont pas concernées."
        )
        self._buildx_label.setVisible(True)
        self._buildx_btn.setVisible(False)   # rétabli si un paquet est trouvé
        self._evenement(
            "Vérification des mises à jour impossible", "info",
            "le plugin buildx de Docker n'est pas installé sur le serveur",
        )
        self._ssh.run_async(
            build_apt_policy_buildx_cmd(),
            lambda r, g=generation: self._on_buildx_policy(r, g),
        )

    def _on_buildx_policy(self, result, generation: int):
        """Choisit le paquet à proposer — ou explique qu'il n'y en a pas."""
        if generation != self._check_generation:
            return
        self._buildx_paquet = (
            paquet_buildx(result.stdout) if result.exit_code == 0 else None
        )
        if self._buildx_paquet is None:
            self._buildx_label.setText(
                self._buildx_label.text() + "\n"
                "Aucun paquet buildx n'est disponible dans les dépôts du serveur. "
                "Actualise l'index APT (cadre Système ci-dessous) ; si ça ne suffit "
                "pas, c'est que le dépôt officiel Docker n'est pas configuré."
            )
            return
        self._buildx_btn.setText(f"Installer {self._buildx_paquet}")
        self._buildx_btn.setVisible(True)
        self._buildx_btn.setEnabled(not self._operation_active())

    def _installer_buildx(self):
        """Geste explicite : confirmation, mot de passe sudo, flux en direct."""
        paquet = self._buildx_paquet
        if paquet is None or self._operation_active() or not self._require_connected():
            return
        cmd = build_install_buildx_cmd(paquet)
        if not confirm_action(
            self,
            "Installer le plugin buildx",
            f"Installer le paquet « {paquet} » sur le serveur ?\n\n"
            "Il ajoute la commande « docker buildx », que cette page utilise pour "
            "demander au registre le dernier état d'une image. Aucun conteneur "
            "n'est touché, rien n'est redémarré.",
            cmd,
        ):
            return
        a_lancer, entree = preparer_sudo(self, cmd, self._ssh)
        if a_lancer is None:
            return  # saisie annulée

        self._busy = True
        self._set_controls_enabled(False)
        self._apt_set_controls_enabled(False)
        self._fwupd_set_controls_enabled(False)
        self._buildx_btn.setEnabled(False)
        self._console.clear()
        self._console.append_line(f"== Installation de {paquet} ==")
        self._console.set_running(True)
        handle = self._ssh.stream(a_lancer, input_data=entree)
        self._handle = handle
        handle.line_received.connect(self._console.append_line)
        handle.finished.connect(
            lambda code, h=handle: self._on_buildx_install_finished(code, h)
        )

    def _on_buildx_install_finished(self, code: int, handle):
        if handle is not self._handle:
            return  # fin d'un flux déjà remplacé
        self._handle = None
        self._busy = False
        libelle = "réussite" if code == 0 else "échec"
        self._console.append_line(f"— terminé (code {code}, {libelle}) —")
        self._console.set_running(False)
        self._set_controls_enabled(True)
        self._apt_set_controls_enabled(True)
        self._fwupd_set_controls_enabled(True)
        self._buildx_btn.setEnabled(True)
        self._evenement(
            "Plugin buildx installé" if code == 0 else "Échec de l'installation du plugin buildx",
            "reussite" if code == 0 else "probleme",
        )
        if code != 0:
            show_error(
                self, "Installer le plugin buildx",
                f"L'installation a échoué (code {code}). Voir la console et le journal.",
            )
            return
        self._buildx_label.setVisible(False)
        self._buildx_btn.setVisible(False)
        self._check_updates()   # la sonde repassera, et cette fois elle trouvera

    def _on_inspect_batch(self, result, generation: int):
        if generation != self._check_generation:
            return
        self._local_images_temp = (
            parse_local_images_state(result.stdout) if result.exit_code == 0 else {}
        )
        self._check_next(generation)

    def _check_next(self, generation: int):
        if generation != self._check_generation:
            return
        total = len(self._check_queue)
        if self._check_done >= total:
            if self._check_in_flight == 0:
                self._finish_check(generation)
            return
        while (
            generation == self._check_generation
            and self._check_in_flight < _MAX_CONCURRENT_CHECKS
            and self._check_i < total
        ):
            image = self._check_queue[self._check_i]
            self._check_i += 1
            self._check_in_flight += 1
            self._lastcheck_label.setText(
                f"Vérification… {self._check_done}/{total} "
                f"({self._check_in_flight} en cours) : {image}"
            )
            local_id, repo_digests = self._local_images_temp.get(image, ("", ""))
            self._ssh.run_async(
                build_index_digest_cmd(image),
                lambda r, img=image, lid=local_id, rd=repo_digests, g=generation:
                    self._on_manifest(r, img, lid, rd, g),
            )

    def _on_manifest(
        self, result, image: str, local_id: str, repo_digests: str, generation: int
    ):
        if generation != self._check_generation:
            return
        if result.exit_code == 0:
            remote = parse_index_digest(result.stdout) or ""
            status = compare_digests(repo_digests, remote)
        else:
            # registre privé, réseau, buildx absent, format… → jamais bloquant,
            # et surtout jamais « maj_dispo » : « ? » est la réponse honnête.
            status = "inconnu"
        self._registry_cache_temp[image] = (status, local_id)
        self._check_done += 1
        self._check_in_flight = max(0, self._check_in_flight - 1)
        self._lastcheck_label.setText(
            f"Vérification… {self._check_done}/{len(self._check_queue)}"
        )
        self._check_next(generation)

    def _finish_check(self, generation: int):
        """Fin registre → contrôle groupé des image IDs réellement exécutés."""
        cibles: list[str] = []
        for _stack, image, containers in self._runtime_queue:
            registre, _local_id = self._registry_cache_temp.get(image, ("inconnu", ""))
            if containers and registre == "a_jour":
                for name in containers:
                    if name not in cibles:
                        cibles.append(name)
        if not cibles:
            self._apply_runtime_results({})
            self._check_i_majeure = 0
            self._check_done_majeure = 0
            self._check_in_flight_majeure = 0
            self._check_majeure_next(generation)
            return
        self._lastcheck_label.setText(
            f"Vérification des conteneurs ({len(cibles)})…"
        )
        self._ssh.run_async(
            build_runtime_image_ids_batch_cmd(cibles),
            lambda r, g=generation: self._on_runtime_batch(r, g),
        )

    def _on_runtime_batch(self, result, generation: int):
        if generation != self._check_generation:
            return
        runtime_ids = (
            parse_runtime_image_ids(result.stdout) if result.exit_code == 0 else {}
        )
        self._apply_runtime_results(runtime_ids)
        self._check_i_majeure = 0
        self._check_done_majeure = 0
        self._check_in_flight_majeure = 0
        self._check_majeure_next(generation)

    def _apply_runtime_results(self, runtime_ids: dict[str, str]):
        for stack, image, containers in self._runtime_queue:
            registre, local_id = self._registry_cache_temp.get(image, ("inconnu", ""))
            # Une stack totalement arrêtée n'a aucun conteneur à comparer : le
            # verdict registre/local reste néanmoins valable pour l'image déclarée.
            if not containers or registre != "a_jour":
                self._check_cache_temp[(stack.name, image)] = registre
                continue
            ids = [runtime_ids[name] for name in containers if name in runtime_ids]
            self._check_cache_temp[(stack.name, image)] = compare_runtime_image(
                "a_jour", local_id, ids
            )

    def _check_majeure_next(self, generation: int):
        if generation != self._check_generation:
            return
        total = len(self._check_queue_majeure)
        if self._check_done_majeure >= total:
            if self._check_in_flight_majeure == 0:
                self._check_i_epingles = 0
                self._check_done_epingles = 0
                self._check_in_flight_epingles = 0
                self._check_epingles_next(generation)
            return
        while (
            generation == self._check_generation
            and self._check_in_flight_majeure < _MAX_CONCURRENT_CHECKS
            and self._check_i_majeure < total
        ):
            image, suivant = self._check_queue_majeure[self._check_i_majeure]
            self._check_i_majeure += 1
            self._check_in_flight_majeure += 1
            self._lastcheck_label.setText(
                f"Recherche d'une nouvelle version majeure… "
                f"{self._check_done_majeure}/{total} "
                f"({self._check_in_flight_majeure} en cours) : {image}"
            )
            self._ssh.run_async(
                build_index_digest_cmd(suivant),
                lambda r, img=image, g=generation: self._on_majeure_probe(r, img, g),
            )

    def _on_majeure_probe(self, result, image: str, generation: int):
        if generation != self._check_generation:
            return
        # Un échec (réseau, tag inexistant…) veut dire « pas de MAJ majeure
        # détectée », jamais « erreur » : sonde muette par nature, non bloquante.
        self._digest_cache_majeure[image] = bool(
            result.exit_code == 0 and parse_index_digest(result.stdout)
        )
        self._check_done_majeure += 1
        self._check_in_flight_majeure = max(0, self._check_in_flight_majeure - 1)
        self._lastcheck_label.setText(
            f"Recherche d'une nouvelle version majeure… "
            f"{self._check_done_majeure}/{len(self._check_queue_majeure)}"
        )
        self._check_majeure_next(generation)

    def _check_epingles_next(self, generation: int):
        if generation != self._check_generation:
            return
        total = len(self._check_queue_epingles)
        while (
            generation == self._check_generation
            and self._check_in_flight_epingles < _MAX_CONCURRENT_CHECKS
            and self._check_i_epingles < total
        ):
            image, cible_latest = self._check_queue_epingles[self._check_i_epingles]
            self._check_i_epingles += 1
            _local_id, repo_digests = self._local_images_temp.get(image, ("", ""))
            if not repo_digests:
                # Image jamais téléchargée (stack arrêtée) ou construite sur
                # place : rien de local à comparer.
                self._pinned_cache_temp[image] = "epingle_absent_local"
                self._check_done_epingles += 1
                continue
            self._check_in_flight_epingles += 1
            self._lastcheck_label.setText(
                f"Vérification des images épinglées… "
                f"{self._check_done_epingles}/{total} "
                f"({self._check_in_flight_epingles} en cours) : {image}"
            )
            self._ssh.run_async(
                build_index_digest_cmd(cible_latest),
                lambda r, img=image, cible=cible_latest, rd=repo_digests, g=generation:
                    self._on_epingle_probe(r, img, cible, rd, g),
            )
        if (
            generation == self._check_generation
            and self._check_done_epingles >= total
            and self._check_in_flight_epingles == 0
        ):
            self._finish_all(generation)

    def _on_epingle_probe(
        self,
        result,
        image: str,
        cible_latest: str,
        repo_digests: str,
        generation: int,
    ):
        if generation != self._check_generation:
            return
        remote = (
            (parse_index_digest(result.stdout) or "")
            if result.exit_code == 0
            else ""
        )
        if remote:
            statut = compare_pinned_with_latest(repo_digests, remote)
        elif result.exit_code != 0:
            statut = raison_echec_latest(f"{result.stdout}\n{result.stderr}")
        else:
            statut = "epingle_echec"   # réponse illisible
        self._pinned_cache_temp[image] = statut
        self._check_done_epingles += 1
        self._lastcheck_label.setText(
            f"Vérification des images épinglées… "
            f"{self._check_done_epingles}/{len(self._check_queue_epingles)}"
        )
        if statut == "epingle_differe":
            # Un digest différent ne prouve rien : le verdict attend le numéro
            # de version de `:latest` (déjà lu dans la session, ou à lire).
            if remote in self._version_par_digest:
                self._conclure_epingle(image, self._version_par_digest[remote])
            elif cible_latest:
                self._ssh.run_async(
                    build_latest_version_cmd(cible_latest, remote),
                    lambda r, img=image, rd=remote, g=generation:
                        self._on_epingle_version(r, img, rd, g),
                )
                return
            else:
                self._conclure_epingle(image, "")
        self._check_in_flight_epingles = max(0, self._check_in_flight_epingles - 1)
        self._check_epingles_next(generation)

    def _on_epingle_version(self, result, image: str, remote: str, generation: int):
        if generation != self._check_generation:
            return
        ver = parse_latest_version(result.stdout) if result.exit_code == 0 else ""
        if remote:
            # Même un échec est retenu : relire coûterait encore des
            # téléchargements Docker Hub pour la même réponse.
            self._version_par_digest[remote] = ver
        self._conclure_epingle(image, ver)
        self._check_in_flight_epingles = max(0, self._check_in_flight_epingles - 1)
        self._check_epingles_next(generation)

    def _conclure_epingle(self, image: str, version_latest: str):
        """Verdict final d'une image épinglée dont `:latest` a un autre digest."""
        if version_latest:
            self._pinned_latest_version[image] = version_latest
        self._pinned_cache_temp[image] = verdict_version_epinglee(image, version_latest)

    def _finish_all(self, generation: int):
        if generation != self._check_generation:
            return
        for stack in self._stacks:
            for image in stack.images:
                if image in self._pinned_cache_temp:
                    self._check_cache_temp[(stack.name, image)] = (
                        self._pinned_cache_temp[image]
                    )
        self._digest_cache = dict(self._check_cache_temp)
        self._busy = False
        self._set_controls_enabled(True)
        self._apt_set_controls_enabled(True)
        self._fwupd_set_controls_enabled(True)
        stamp = datetime.now().strftime("%d/%m/%Y %H:%M")
        self._lastcheck_label.setText(f"Dernière vérification : {stamp}")
        self._rebuild_tree()
        images_dispo = {
            image for (_stack, image), statut in self._digest_cache.items()
            if statut == "maj_dispo"
        }
        if images_dispo:
            self._evenement(
                f"{len(images_dispo)} image(s) ont une mise à jour disponible", "info",
                f"sur {len(self._registry_cache_temp)} image(s) vérifiée(s)",
            )
        epingles_dispo = {
            image for (_stack, image), statut in self._digest_cache.items()
            if statut in ("epingle_maj_dispo", "epingle_correctif_dispo")
        }
        if epingles_dispo:
            self._evenement(
                f"{len(epingles_dispo)} image(s) épinglée(s) ont une version plus récente",
                "info",
            )
        epingles_majeures = {
            image for (_stack, image), statut in self._digest_cache.items()
            if statut == "epingle_majeure_dispo"
        }
        if epingles_majeures:
            self._evenement(
                f"{len(epingles_majeures)} image(s) épinglée(s) ont une nouvelle version "
                "majeure (non appliquée automatiquement — lisez les notes de version)",
                "info",
            )
        majeures = sum(1 for trouve in self._digest_cache_majeure.values() if trouve)
        if majeures:
            self._evenement(
                f"{majeures} image(s) ont une version majeure plus récente "
                "(non appliquée automatiquement — lisez les notes de version)",
                "info",
            )

    # ==================================== mises à jour système (brique 22)
    def _apt_actif(self) -> bool:
        return bool(self._config.get("apt_check_enabled"))

    def _apt_interactif(self) -> bool:
        """Le transport réel sait recevoir les réponses ; le fake reste déterministe."""
        return bool(getattr(self._ssh, "supporte_interactif", False))

    def _apt_refresh(self):
        """Relit l'état APT (lecture seule, aucun sudo, aucune invite)."""
        if not self._apt_actif():
            self._montrer_onglet("systeme", False)
            return
        self._montrer_onglet("systeme", True)
        if self._ssh.is_connected():
            generation = self._session_generation
            self._ssh.run_async(
                apt.build_etat_cmd(),
                lambda r, g=generation: self._on_apt_etat(r, g),
            )

    def _on_apt_etat(self, result, generation: int | None = None):
        if generation is not None and generation != self._session_generation:
            return
        if result.exit_code != 0:
            self._apt_etat = apt.EtatApt()
            self._sys_resume.setText(
                f"<b style='color:{COLORS['warning']};'>Lecture de l'état APT "
                "impossible</b>"
            )
            self._sys_index.setStyleSheet(f"color:{COLORS['warning']};")
            self._sys_index.setText(
                "Index APT indisponible : la commande distante a échoué. "
                "Consultez le journal puis réessayez."
            )
            self._sys_bandeau.definir_niveau("warning")
            self._compter_onglet("systeme", 0)
            self._apt_set_controls_enabled(not self._apt_busy)
            return
        etat = apt.parse_etat(result.stdout)
        self._apt_etat = etat
        niveau = apt.niveau_chip(etat)
        self._sys_bandeau.definir_niveau(niveau)
        self._compter_onglet("systeme", max(etat.total, 0))
        # Des mises à jour de sécurité attendent : leur bouton passe en avant
        # (brique 22), sinon il reste discret à côté de « Tout mettre à jour ».
        apply_button_style_to_widget(
            self._sys_secu_btn, "warning" if etat.securite > 0 else "secondary"
        )
        couleur = _NIVEAU_TEXTE.get(niveau, COLORS["text_secondary"])
        # Même vignette d'accueil que celle posée par Santé (même texte) : sans
        # ça, elle afficherait encore « 12 paquets » juste après la mise à jour.
        chip = getattr(self._services, "set_status_chip", None)
        if chip is not None:
            chip("apt", f"Système : {apt.resume_court(etat)}", niveau)

        if etat.outil_absent:
            texte = ("Information indisponible : le paquet "
                     "« update-notifier-common » n'est pas installé sur ce serveur.")
            couleur = COLORS["text_secondary"]
        else:
            texte = apt.resume_court(etat).capitalize()
        morceaux = [f"<b style='color:{couleur};'>{html.escape(texte)}</b>"]
        if etat.reboot:
            paquets = ", ".join(etat.reboot_paquets) or "paquet non précisé"
            morceaux.append(
                f"<span style='color:{COLORS['danger']};'>redémarrage requis</span> "
                f"<span style='color:{COLORS['text_light']};'>"
                f"({html.escape(paquets)})</span>"
            )
        self._sys_resume.setText("&nbsp;&nbsp;·&nbsp;&nbsp;".join(morceaux))
        # Le bouton de renvoi suit l'état lu : présent tant que le serveur
        # attend son redémarrage, et seulement si la carte existe.
        self._sys_redemarrer_btn.setVisible(
            bool(etat.reboot) and self._services.page_exists(DESTINATION_REDEMARRAGE)
        )

        seuil = float(self._config.get("apt_index_warn_hours"))
        ligne = f"Index APT du {apt.index_lisible(etat)}"
        if apt.index_perime(etat, seuil):
            ligne += ("  —  cet index date : les compteurs ci-dessus peuvent être "
                      "faux. Commence par « Actualiser l'index ».")
            self._sys_index.setStyleSheet(f"color:{COLORS['warning']};")
        else:
            self._sys_index.setStyleSheet(f"color:{COLORS['text_secondary']};")
        self._sys_index.setText(ligne)
        self._apt_set_controls_enabled(not self._apt_busy)

    def _apt_set_controls_enabled(self, enabled: bool):
        enabled = bool(
            enabled and self._ssh.is_connected()
            and not self._busy and not self._fwupd_busy
        )
        self._sys_index_btn.setEnabled(enabled)
        self._sys_liste_btn.setEnabled(enabled)
        dpkg_incertain = (
            self._apt_reparation_necessaire or self._apt_audit_a_relancer
        )
        self._sys_all_btn.setEnabled(enabled and not dpkg_incertain)
        # « sécurité seulement » n'a de sens que s'il y a des paquets de sécurité.
        self._sys_secu_btn.setEnabled(
            enabled and not dpkg_incertain and self._apt_etat.securite > 0
        )
        self._sys_reparer_btn.setEnabled(
            enabled and self._apt_reparation_necessaire
        )
        self._sys_audit_btn.setEnabled(enabled and self._apt_audit_a_relancer)

    # ------------------------------------------------------- liste détaillée
    def _apt_charger_liste(self):
        if self._operation_active() or not self._require_connected():
            return
        generation = self._session_generation
        self._ssh.run_async(
            apt.build_liste_cmd(),
            lambda r, g=generation: self._on_apt_liste(r, g),
        )

    def _on_apt_liste(self, result, generation: int | None = None):
        if generation is not None and generation != self._session_generation:
            return
        if result.exit_code != 0:
            self._apt_paquets = []
            self._sys_tree.clear()
            self._sys_tree.setVisible(False)
            self._apt_set_controls_enabled(not self._apt_busy)
            show_error(
                self, "Liste des mises à jour",
                f"La simulation APT a échoué (code {result.exit_code}). "
                "Aucune conclusion n'est tirée sur les paquets en attente. "
                "Consulte le journal.",
            )
            return
        self._apt_paquets = apt.parse_liste(result.stdout)
        self._sys_tree.clear()
        for paquet in self._apt_paquets:
            item = QTreeWidgetItem(self._sys_tree)
            item.setText(0, paquet.nom)
            item.setText(1, paquet.version_actuelle or "—")
            item.setText(2, paquet.version_cible)
            item.setText(3, paquet.depot)
            if paquet.securite:
                brosse = QBrush(QColor(COLORS["danger"]))
                for col in range(len(_SYS_HEADERS)):
                    item.setForeground(col, brosse)
                item.setToolTip(3, "Mise à jour de sécurité")
        hauteur_selon_lignes(self._sys_tree)
        self._sys_tree.setVisible(True)
        if not self._apt_paquets:
            self._sys_console.append_line(
                "Aucun paquet en attente d'après la simulation."
            )

    def _apt_paquets_securite(self) -> list[apt.PaquetApt]:
        return [p for p in self._apt_paquets if p.securite]

    # ------------------------------------------------------- les trois gestes
    def _apt_actualiser_index(self):
        self._apt_lancer(
            apt.build_update_cmd(),
            "Actualiser l'index APT",
            "Relire la liste des paquets disponibles ? Rien n'est installé ni "
            "supprimé : seule la liste locale est rafraîchie.",
            "Index APT actualisé",
        )

    def _apt_upgrade_tout(self):
        self._apt_lancer(
            apt.build_upgrade_cmd(interactif=self._apt_interactif()),
            "Tout mettre à jour",
            "Installer toutes les mises à jour système en attente ?\n\n"
            "Les fichiers de configuration que vous avez modifiés à la main sont "
            "CONSERVÉS (--force-confold). Si APT devait supprimer un paquet, "
            "la commande s'arrêterait sans rien supprimer (--no-remove). "
            "Un redémarrage peut être requis "
            "ensuite : l'application vous le dira, sans jamais le faire elle-même.",
            "Mises à jour système appliquées",
            danger=True,
            verifier_dpkg=True,
        )

    def _apt_upgrade_securite(self):
        paquets = self._apt_paquets_securite()
        if not paquets:
            show_error(
                self, "Mises à jour de sécurité",
                "La liste des paquets n'est pas chargée, ou aucun paquet ne vient "
                "d'un dépôt « -security ». Cliquez d'abord sur « Voir la liste ».",
            )
            return
        try:
            cmd = apt.build_upgrade_securite_cmd(
                paquets, interactif=self._apt_interactif()
            )
        except ValueError as exc:
            # Les noms viennent du serveur : on refuse plutôt que de composer.
            show_error(self, "Liste de paquets refusée", str(exc))
            return
        self._apt_lancer(
            cmd,
            "Mettre à jour (sécurité seulement)",
            f"Installer uniquement les {len(paquets)} paquet(s) de sécurité "
            "aux versions affichées ?\n\n"
            "APT peut ajouter ou mettre à jour leurs dépendances indispensables, "
            "mais ne lance pas une mise à jour globale et ne supprimera aucun paquet.",
            "Mises à jour de sécurité appliquées",
            danger=True,
            verifier_dpkg=True,
        )

    def _apt_reparer_dpkg(self):
        self._apt_lancer(
            apt.build_reparation_dpkg_cmd(interactif=self._apt_interactif()),
            "Réparer l'état de dpkg",
            "Reprendre la configuration des paquets laissés incomplets ?\n\n"
            "Cette action ne met pas tout le système à jour. Elle termine les "
            "configurations interrompues avec les mêmes garde-fous sur les "
            "fichiers de configuration locaux.",
            "État de dpkg réparé",
            danger=True,
            verifier_dpkg=True,
        )

    def _apt_lancer(self, cmd: str, titre: str, description: str,
                    libelle_evenement: str, danger: bool = False,
                    verifier_dpkg: bool = False):
        """Confirmation puis flux interactif, avec audit final si nécessaire."""
        if self._operation_active() or not self._require_connected():
            return
        if not confirm_action(self, titre, description, cmd, danger=danger):
            return
        interactif = self._apt_interactif()
        if interactif:
            # Comme dans une vraie session SSH : `sudo` pose lui-même sa question
            # dans le pty et l'utilisateur répond dans ConsoleInteractive. Le
            # serveur coupe l'écho ; le widget masque aussi la frappe localement.
            a_lancer, entree = cmd, None
        else:
            # Repli du service factice/dégradé : pas de pty, donc préparation
            # historique du sudo par stdin et frontend Debconf non interactif.
            a_lancer, entree = preparer_sudo(self, cmd, self._ssh)
            if a_lancer is None:
                return  # saisie annulée

        self._apt_busy = True
        self._apt_libelle = libelle_evenement
        self._apt_interrompu = False
        self._apt_verifier_dpkg = verifier_dpkg
        self._apt_reparation_necessaire = False
        self._apt_audit_a_relancer = False
        self._sys_reparer_btn.setVisible(False)
        self._sys_audit_btn.setVisible(False)
        self._apt_set_controls_enabled(False)
        self._set_controls_enabled(False)
        self._fwupd_set_controls_enabled(False)
        # Une liste éventuellement ouverte n'est plus la priorité pendant le
        # flux et sera obsolète à sa fin. La masquer libère sa hauteur pour les
        # messages APT et les questions interactives.
        self._sys_tree.setVisible(False)
        self._sys_console.clear()
        self._sys_console.append_line(f"== {titre} ==")
        if interactif:
            self._sys_console.append_line(
                "La console reste disponible : si sudo ou un paquet pose une "
                "question, saisissez votre réponse dans le champ ci-dessous."
            )

        handle = self._ssh.stream(
            a_lancer, input_data=entree, interactif=interactif
        )
        self._apt_handle = handle
        generation = self._session_generation
        handle.finished.connect(
            lambda code, h=handle, g=generation: self._on_apt_finished(code, h, g)
        )
        self._sys_console.attacher(handle)

    def _on_apt_finished(self, code: int, handle, generation: int | None = None):
        if (generation is not None and generation != self._session_generation
                or handle is not self._apt_handle):
            return  # fin d'un flux déjà remplacé
        self._apt_handle = None
        interrompu = self._apt_interrompu
        libelle = "interrompu" if interrompu else ("réussite" if code == 0 else "échec")
        self._sys_console.append_line(f"— terminé (code {code}, {libelle}) —")
        self._sys_console.detacher(handle)
        self._sys_tree.setVisible(False)      # la liste chargée n'est plus à jour
        self._apt_paquets = []
        if interrompu:
            titre_evenement = f"Interrompu : {self._apt_libelle.lower()}"
            niveau_evenement = "probleme"
        elif code == 0:
            titre_evenement = self._apt_libelle
            niveau_evenement = "reussite"
        else:
            titre_evenement = f"Échec : {self._apt_libelle.lower()}"
            niveau_evenement = "probleme"
        self._evenement(titre_evenement, niveau_evenement)
        if code != 0 and not interrompu:
            show_error(
                self, "Mises à jour système",
                f"La commande a échoué (code {code}). Voir la console et le journal.",
            )
        # Relecture de l'état : les compteurs retombent, et le chip
        # « redémarrage requis » peut apparaître.
        callback_generation = self._session_generation
        self._ssh.run_async(
            apt.build_etat_cmd(),
            lambda r, g=callback_generation: self._on_apt_etat_apres(r, g),
        )
        if self._apt_verifier_dpkg:
            self._sys_console.append_line(
                "Vérification de l'intégrité de dpkg après l'opération…"
            )
            self._ssh.run_async(
                apt.build_audit_dpkg_cmd(),
                lambda r, g=callback_generation: self._on_apt_audit(r, g),
            )
        else:
            self._apt_busy = False
            self._apt_set_controls_enabled(True)
            self._set_controls_enabled(True)
            self._fwupd_set_controls_enabled(True)

    def _on_apt_audit(self, result, generation: int | None = None):
        if generation is not None and generation != self._session_generation:
            return
        self._apt_busy = False
        sortie = "\n".join(
            morceau.strip() for morceau in (result.stdout, result.stderr)
            if morceau and morceau.strip()
        )
        if result.exit_code != 0:
            self._apt_audit_a_relancer = True
            self._sys_audit_btn.setVisible(True)
            self._sys_console.append_html(
                f"<span style='color:{COLORS['danger']}'>Le contrôle dpkg a "
                f"échoué (code {result.exit_code}). Consulte le journal avant "
                "toute nouvelle mise à jour.</span>"
            )
            show_error(
                self, "Contrôle de dpkg impossible",
                f"dpkg --audit a échoué (code {result.exit_code}). "
                "Aucune réparation automatique n'a été tentée.",
            )
        elif sortie:
            self._apt_audit_a_relancer = False
            self._sys_audit_btn.setVisible(False)
            self._apt_reparation_necessaire = True
            self._sys_reparer_btn.setVisible(True)
            self._sys_console.append_html(
                f"<span style='color:{COLORS['danger']}'>dpkg signale des "
                "paquets incomplets. Utilisez « Réparer dpkg » après avoir lu "
                "le diagnostic ci-dessous.</span>"
            )
            self._sys_console.append_line(sortie)
            self._evenement(
                "État dpkg incomplet après une mise à jour", "probleme"
            )
        else:
            self._apt_audit_a_relancer = False
            self._sys_audit_btn.setVisible(False)
            self._apt_reparation_necessaire = False
            self._sys_reparer_btn.setVisible(False)
            self._sys_console.append_html(
                f"<span style='color:{COLORS['success_log']}'>"
                "Contrôle dpkg réussi : aucun paquet incomplet.</span>"
            )
        self._apt_set_controls_enabled(True)
        self._set_controls_enabled(True)
        self._fwupd_set_controls_enabled(True)

    def _aller_redemarrer(self):
        """Ouvre la carte « Redémarrer le serveur » (aucune commande envoyée)."""
        self._services.open_page(DESTINATION_REDEMARRAGE)

    def _apt_auditer_manuellement(self):
        if self._operation_active() or not self._require_connected():
            return
        self._apt_busy = True
        self._apt_set_controls_enabled(False)
        self._set_controls_enabled(False)
        self._fwupd_set_controls_enabled(False)
        self._sys_console.append_line("Nouvelle vérification de l'état de dpkg…")
        generation = self._session_generation
        self._ssh.run_async(
            apt.build_audit_dpkg_cmd(),
            lambda r, g=generation: self._on_apt_audit(r, g),
        )

    def _on_apt_etat_apres(self, result, generation: int | None = None):
        if generation is not None and generation != self._session_generation:
            return
        self._on_apt_etat(result, generation)
        if self._apt_etat.reboot:
            paquets = ", ".join(self._apt_etat.reboot_paquets)
            self._sys_console.append_html(
                f"<span style='color:{COLORS['danger']};'>Un redémarrage du "
                f"serveur est requis pour terminer ({html.escape(paquets)}). "
                "Vous pouvez le déclencher depuis le Tableau de bord → onglet "
                "Supervision → « Redémarrer le serveur » (bouton « Aller "
                "redémarrer le serveur » ci-dessus) : l'application suivra la "
                "reconnexion. À faire en connaissance de cause.</span>"
            )
            self._evenement("Redémarrage du serveur requis", "info",
                            "après une mise à jour système")

    def _apt_confirmer_interruption(self, mode: str) -> bool:
        if mode == "ctrl_c":
            return confirm_action(
                self,
                "Interrompre la mise à jour",
                "Demander proprement à APT de s'arrêter ? Une interruption "
                "pendant la configuration d'un paquet peut laisser dpkg dans "
                "un état incomplet. Un diagnostic sera lancé juste après.",
                "Ctrl-C",
                danger=True,
            )
        return confirm_action(
            self,
            "Forcer l'arrêt de la mise à jour",
            "Fermer brutalement le canal SSH ? Essayez d'abord Ctrl-C. Cette "
            "fermeture ne garantit pas que le processus distant soit déjà "
            "arrêté et peut laisser dpkg dans un état incomplet.",
            "Fermeture forcée du canal SSH",
            danger=True,
        )

    def _apt_interruption_demandee(self, mode: str) -> None:
        self._apt_interrompu = True
        texte = (
            "Interruption propre demandée ; attente de l'arrêt d'APT…"
            if mode == "ctrl_c"
            else "Arrêt forcé demandé ; l'état de dpkg sera contrôlé ensuite…"
        )
        self._sys_console.append_line(texte)

    def _apt_stop(self):
        """Ferme le flux lors de la sortie globale, sans ouvrir de dialogue tardif."""
        handle = self._apt_handle
        if handle is not None:
            handle.stop()

    # ==================================== micrologiciels firmware (brique 43)
    def _fwupd_actif(self) -> bool:
        return bool(self._config.get("fwupd_check_enabled"))

    def _fwupd_refresh(self):
        """Relit l'état firmware (lecture seule, aucun sudo, aucune invite)."""
        if not self._fwupd_actif():
            self._montrer_onglet("firmware", False)
            return
        self._montrer_onglet("firmware", True)
        if self._ssh.is_connected():
            generation = self._session_generation
            self._ssh.run_async(
                fwupd.build_etat_cmd(),
                lambda r, g=generation: self._on_fwupd_etat(r, g),
            )

    def _on_fwupd_etat(self, result, generation: int | None = None):
        if generation is not None and generation != self._session_generation:
            return
        etat = fwupd.parse_etat(result.stdout)
        self._fwupd_etat = etat
        if result.exit_code != 0 or not etat.lecture_valide:
            self._fw_resume.setText(
                f"<b style='color:{COLORS['warning']};'>Lecture de l'état "
                "firmware impossible</b>"
            )
            self._fw_meta.setStyleSheet(f"color:{COLORS['warning']};")
            self._fw_meta.setText(
                "Aucun verdict n'est affiché : la commande fwupd a échoué "
                "ou sa réponse est illisible. Consultez le journal puis réessayez."
            )
            self._fwupd_remplir_liste(etat)
            self._fw_bandeau.definir_niveau("warning")
            self._compter_onglet("firmware", 0)
            self._fwupd_set_controls_enabled(not self._fwupd_busy)
            return
        niveau = fwupd.niveau_chip(etat)
        self._fw_bandeau.definir_niveau(niveau)
        self._compter_onglet("firmware", max(etat.total, 0))
        couleur = _NIVEAU_TEXTE.get(niveau, COLORS["text_secondary"])
        # Vignette d'accueil « Firmware », jumelle de celle posée par Santé, et
        # comme elle absente si fwupd n'est pas installé.
        chip = getattr(self._services, "set_status_chip", None)
        if chip is not None and not etat.outil_absent:
            chip("firmware", f"Firmware : {fwupd.resume_court(etat)}", niveau)

        if etat.outil_absent:
            texte = "fwupd n'est pas installé sur ce serveur."
            couleur = COLORS["text_secondary"]
        else:
            texte = fwupd.resume_court(etat).capitalize()
        morceaux = [f"<b style='color:{couleur};'>{html.escape(texte)}</b>"]
        if etat.redemarrage_requis:
            morceaux.append(
                f"<span style='color:{COLORS['warning']};'>"
                "redémarrage requis pour appliquer</span>"
            )
        self._fw_resume.setText("&nbsp;&nbsp;·&nbsp;&nbsp;".join(morceaux))

        if etat.outil_absent:
            self._fw_meta.setText("")
        else:
            seuil = float(self._config.get("fwupd_metadata_warn_days"))
            ligne = f"Métadonnées LVFS du {fwupd.metadata_lisible(etat)}"
            if fwupd.metadata_perime(etat, seuil):
                ligne += ("  —  elles datent : la liste peut être incomplète. "
                          "Commence par « Actualiser les métadonnées ».")
                self._fw_meta.setStyleSheet(f"color:{COLORS['warning']};")
            else:
                self._fw_meta.setStyleSheet(f"color:{COLORS['text_secondary']};")
            self._fw_meta.setText(ligne)

        self._fwupd_remplir_liste(etat)
        self._fwupd_set_controls_enabled(not self._fwupd_busy)

    def _fwupd_remplir_liste(self, etat: fwupd.EtatFwupd):
        self._fw_tree.clear()
        for appareil in etat.appareils:
            item = QTreeWidgetItem(self._fw_tree)
            item.setText(0, appareil.nom)
            item.setText(1, appareil.version_actuelle or "—")
            item.setText(2, appareil.version_cible or "—")
            if appareil.redemarrage:
                item.setText(3, "oui")
                item.setForeground(3, QBrush(QColor(COLORS["warning"])))
                item.setToolTip(3, "S'applique au prochain redémarrage du serveur.")
            else:
                item.setText(3, "non")
        hauteur_selon_lignes(self._fw_tree)
        self._fw_tree.setVisible(bool(etat.appareils))

    def _fwupd_set_controls_enabled(self, enabled: bool):
        enabled = bool(
            enabled and self._ssh.is_connected()
            and not self._busy and not self._apt_busy
        )
        self._fw_refresh_btn.setEnabled(enabled)
        # « Mettre à jour » n'a de sens que s'il y a au moins un appareil.
        self._fw_update_btn.setEnabled(enabled and self._fwupd_etat.total > 0)

    def _fwupd_refresh_metadata(self):
        self._fwupd_lancer(
            fwupd.build_refresh_cmd(),
            "Actualiser les métadonnées",
            "Télécharger depuis LVFS la liste à jour des firmwares disponibles ? "
            "Rien n'est installé : seule la liste locale est rafraîchie.",
            "Métadonnées firmware actualisées",
        )

    def _fwupd_update(self):
        n = self._fwupd_etat.total
        self._fwupd_lancer(
            fwupd.build_update_cmd(),
            "Mettre à jour les firmwares",
            f"Installer les mises à jour de firmware des {n} appareil(s) en "
            "attente ?\n\n"
            "Celles qui l'exigent s'appliqueront au prochain redémarrage du "
            "serveur : fwupd ne le redémarre pas (--no-reboot-check), à vous de "
            "le faire quand ça vous arrange.",
            "Firmwares mis à jour",
        )

    def _fwupd_lancer(self, cmd: str, titre: str, description: str,
                      libelle_evenement: str, danger: bool = False):
        """Confirmation → mot de passe sudo → flux en direct. Commun aux 2 gestes."""
        if self._operation_active() or not self._require_connected():
            return
        if not confirm_action(self, titre, description, cmd, danger=danger):
            return
        a_lancer, entree = preparer_sudo(self, cmd, self._ssh)
        if a_lancer is None:
            return  # saisie annulée

        self._fwupd_busy = True
        self._fwupd_libelle = libelle_evenement
        self._fwupd_set_controls_enabled(False)
        self._set_controls_enabled(False)
        self._apt_set_controls_enabled(False)
        self._fw_console.clear()
        self._fw_console.append_line(f"== {titre} ==")
        self._fw_console.set_running(True)

        handle = self._ssh.stream(a_lancer, input_data=entree)
        self._fwupd_handle = handle
        handle.line_received.connect(self._fw_console.append_line)
        generation = self._session_generation
        handle.finished.connect(
            lambda code, h=handle, g=generation: self._on_fwupd_finished(code, h, g)
        )

    def _on_fwupd_finished(self, code: int, handle, generation: int | None = None):
        if (generation is not None and generation != self._session_generation
                or handle is not self._fwupd_handle):
            return  # fin d'un flux déjà remplacé
        self._fwupd_handle = None
        self._fwupd_busy = False
        libelle = "réussite" if code == 0 else "échec"
        self._fw_console.append_line(f"— terminé (code {code}, {libelle}) —")
        self._fw_console.set_running(False)
        self._fwupd_set_controls_enabled(True)
        self._set_controls_enabled(True)
        self._apt_set_controls_enabled(True)
        etait_maj = self._fwupd_libelle == "Firmwares mis à jour"
        redemarrage = etait_maj and code == 0 and self._fwupd_etat.redemarrage_requis
        self._evenement(
            self._fwupd_libelle if code == 0 else f"Échec : {self._fwupd_libelle.lower()}",
            "reussite" if code == 0 else "probleme",
            source="firmware",
        )
        if code != 0:
            show_error(
                self, "Micrologiciels",
                f"La commande a échoué (code {code}). Voir la console et le journal.",
            )
        if redemarrage:
            self._fw_console.append_html(
                f"<span style='color:{COLORS['text_secondary']};'>Une ou plusieurs "
                "mises à jour s'appliqueront au prochain redémarrage du serveur, "
                "à déclencher vous-même : l'application ne le redémarre pas.</span>"
            )
            self._evenement("Redémarrage requis pour appliquer un firmware", "info",
                            source="firmware")
        # Relecture de l'état (les compteurs retombent après une mise à jour).
        callback_generation = self._session_generation
        self._ssh.run_async(
            fwupd.build_etat_cmd(),
            lambda r, g=callback_generation: self._on_fwupd_etat(r, g),
        )

    def _fwupd_stop(self):
        handle = self._fwupd_handle
        if handle is not None:
            handle.stop()

    # --------------------------------------------------- historique (brique 24)
    def _evenement(self, titre: str, niveau: str, detail: str = "",
                   source: str = "updates"):
        """Trace un fait marquant, si le socle fournit l'historique (accès défensif)."""
        evenement = getattr(self._services, "evenement", None)
        if evenement is not None:
            evenement(source, titre, niveau, detail)

    # ------------------------------------------------------------ état commun
    def geste_en_cours(self) -> str:
        """Libellé du geste qu'une fermeture couperait, "" s'il n'y en a pas.

        Lu par la fenêtre principale avant de fermer ou de changer de serveur
        (relecture bêta lot 4, M1)."""
        if self._apt_handle is not None:
            return "la mise à jour du système (une coupure peut laisser des paquets à moitié installés)"
        if self._fwupd_handle is not None:
            return "la mise à jour du micrologiciel"
        if self._handle is not None:
            return "la mise à jour d'une application"
        return ""

    def _operation_active(self) -> bool:
        """Une action distante exclusive est-elle déjà en cours ?"""
        return bool(self._busy or self._apt_busy or self._fwupd_busy)

    def _set_controls_enabled(self, enabled: bool):
        enabled = bool(
            enabled and self._ssh.is_connected()
            and not self._apt_busy and not self._fwupd_busy
        )
        self._reload_btn.setEnabled(enabled)
        self._check_btn.setEnabled(enabled)
        self._dockge_btn.setEnabled(enabled and self._dockge_container() is not None)
        if enabled:
            self._update_actions_enabled()
        else:
            for ligne in self._lignes:
                ligne.definir_actif(False)

    def _require_connected(self) -> bool:
        if self._ssh.is_connected():
            return True
        show_error(
            self,
            "Non connecté",
            "Connectez-vous au serveur (menu Fichier → Se connecter) avant de mettre à jour.",
        )
        return False


def get_page():
    """Descripteur de page pour la fenêtre principale (registre par importlib)."""
    from ui.main_window import PageDef

    return PageDef("updates", "Mises à jour", 50, UpdatesPage)
