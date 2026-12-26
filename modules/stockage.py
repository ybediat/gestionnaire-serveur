"""modules/stockage.py — page « Stockage » : Disques, Docker, FTP / SFTP.

Créée le 26/11/2026 à la demande de Yannis (« un vrai outil de gestion des
disques »), à la place de l'ancienne page « Fichiers ». Trois onglets :

  * « Disques »   → `modules/stockage_disques.SectionDisques` : une carte par
    disque qui dit TOUT de lui (partitions, remplissage, état physique, montage,
    démarrage) et porte ses gestes. Avant, elle vivait dans l'onglet Stockage du
    tableau de bord ; elle a déménagé ici en entier (règle de Yannis : une
    information sur un même périphérique à un seul endroit). Le tableau de bord
    ne garde que les alertes, avec un lien vers cet onglet ;
  * « Docker »    → `modules/stockage_docker.SectionDocker` : espace Docker et
    sauvegardes, ménage, volumes, montages liés ;
  * « FTP / SFTP » → l'ancienne page Fichiers (`modules/fichiers.FichiersPage`),
    client vers un AUTRE espace de fichiers, utilisable sans connexion SSH.

Lectures propres à la page (sans sudo, jamais au tic du tableau de bord) :
`docker ps`, `docker volume ls` et l'inspection des montages, à l'affichage, à
la connexion, sur « Rafraîchir » et après une opération sur les volumes. Elles
disent à la section Disques QUI utilise chaque disque et remplissent l'onglet
Docker.

L'état physique (S.M.A.R.T.) et les trois cartes d'espace / ménage restent lus
par la partie santé, qui vit dans le tableau de bord (verdict, seuils,
historique) : `brancher_sante(sante)` est appelé par la fenêtre principale juste
après la construction de la page. Aucune lecture en double.

La page est utilisable hors connexion (onglet FTP) : elle figure parmi les
pages sans voile global, et les onglets Disques et Docker posent leur propre
voile « Non connecté au serveur ».

Le module expose `get_page()` : la fenêtre principale le découvre par importlib.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from common_styles import apply_button_style_to_widget, apply_title_style_to_label
from core.docker_api import parse_docker_binds, parse_docker_ps, parse_docker_volumes
from custom_widgets import SafeComboBox, SegmentedSwitch
from modules.fichiers import FichiersPage
from modules.stockage_disques import SectionDisques
from modules.stockage_docker import SectionDocker
from ui.helpers import DynamicTabWidget, poser_voile

# Commandes de lecture (mêmes chaînes qu'au tableau de bord : leurs réponses
# factices existent déjà dans `FakeSshService`).
CMD_PS = "docker ps -a --no-trunc --format '{{json .}}'"
CMD_VOLUMES = "docker volume ls --format '{{json .}}'"
# Bind mounts : invisibles pour `docker volume ls` (ce ne sont pas des objets
# Docker, juste des chemins de l'hôte) — il faut inspecter chaque conteneur.
# Le `if` évite l'erreur de `docker inspect` sans argument et rend tout de même
# un code 0 quand la liste est vide : le callback peut alors vider l'ancien état.
CMD_BINDS = (
    'ids=$(docker ps -aq --no-trunc); if [ -n "$ids" ]; then '
    "docker inspect --format '{{.Name}}|{{json .Mounts}}' $ids; fi"
)

# (nom canonique pour set_params, titre affiché).
ONGLETS = (
    ("disques", "Disques"),
    ("docker", "Docker"),
    ("ftp", "FTP / SFTP"),
)

# Alias acceptés par set_params (anciens liens, saisie libre) → nom canonique.
ALIAS_ONGLETS = {
    "disque": "disques",
    "montages": "disques",
    "volumes": "docker",
    "fichiers": "ftp",
    "sftp": "ftp",
}


def onglet_canonique(nom) -> str | None:
    """Nom d'onglet normalisé (casse, blancs, accents courants), ou None.

    Lecture tolérante : « FTP », « ftp / sftp », « Disques » ou « volumes »
    mènent tous au bon onglet. Fonction pure.
    """
    texte = " ".join(str(nom or "").replace(" ", " ").split()).lower()
    if not texte:
        return None
    texte = texte.replace("ftp / sftp", "ftp").replace("é", "e")
    canoniques = {n for n, _t in ONGLETS}
    if texte in canoniques:
        return texte
    return ALIAS_ONGLETS.get(texte)


class StockagePage(QWidget):
    """Page « Stockage » : trois onglets."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._generation = 0
        self._attendues: set[str] = set()
        self._conteneurs = []
        self._sante = None
        self._build()
        self._ssh.state_changed.connect(self._on_ssh_state)
        self._maj_voiles(self._ssh.is_connected())

    # ------------------------------------------------------------------ UI
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 8, 20, 16)
        layout.setSpacing(10)

        entete = QHBoxLayout()
        titre = QLabel("Stockage")
        apply_title_style_to_label(titre, "main")
        entete.addWidget(titre)
        entete.addStretch(1)
        # Relit Docker (volumes, montages, conteneurs), les disques et l'état
        # physique ; ne sert qu'aux deux onglets du serveur, d'où son masquage
        # sur l'onglet FTP. « Rafraîchir » : le mot que citent les messages de
        # la partie santé (« cliquez sur Rafraîchir pour donner le mot de
        # passe sudo »).
        self._relire_btn = QPushButton("Rafraîchir")
        apply_button_style_to_widget(self._relire_btn, "reload")
        self._relire_btn.clicked.connect(lambda: self.refresh(interactif=True))
        entete.addWidget(self._relire_btn)
        layout.addLayout(entete)

        self._section_disques = SectionDisques(self._services, avec_entete=False)
        self._section_docker = SectionDocker(self._services)
        self._section_docker.relecture_demandee.connect(self._relire_docker)
        self._ftp = FichiersPage(self._services, integree=True)

        self._tabs = DynamicTabWidget()
        self._voiles = {}
        for nom, titre_onglet in ONGLETS:
            if nom == "ftp":
                self._tabs.addTab(self._ftp, titre_onglet)
                continue
            contenu = self._section_disques if nom == "disques" else self._section_docker
            zone = self._zone_defilante(contenu)
            conteneur, voile = poser_voile(zone)
            self._voiles[nom] = voile
            self._tabs.addTab(conteneur, titre_onglet)

        # Barre d'onglets native masquée au profit d'un SegmentedSwitch (même
        # motif que la page App'), remplacé par une liste sur petit écran.
        titres = [t for _n, t in ONGLETS]
        self._onglets_switch = SegmentedSwitch(titres)
        self._onglets_combo = SafeComboBox()
        self._onglets_combo.addItems(titres)
        self._tabs.tabBar().hide()
        self._onglets_switch.changed.connect(self._tabs.setCurrentIndex)
        self._onglets_combo.activated.connect(self._tabs.setCurrentIndex)
        self._tabs.currentChanged.connect(self._onglets_switch.set_index)
        self._tabs.currentChanged.connect(self._onglets_combo.setCurrentIndex)
        self._tabs.currentChanged.connect(self._maj_bouton_relire)
        layout.addWidget(self._onglets_switch, 0, Qt.AlignLeft)
        layout.addWidget(self._onglets_combo)
        layout.addWidget(self._tabs, 1)
        self._appliquer_navigation_compacte()
        self._maj_bouton_relire()

    @staticmethod
    def _zone_defilante(contenu: QWidget) -> QScrollArea:
        """Défilement vertical seulement : sous la taille minimale, l'onglet
        défile plutôt que de tout comprimer jusqu'à l'illisible."""
        zone = QScrollArea()
        zone.setWidgetResizable(True)
        zone.setFrameShape(QScrollArea.NoFrame)
        zone.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        porteur = QWidget()
        boite = QVBoxLayout(porteur)
        boite.setContentsMargins(0, 0, 0, 0)
        boite.addWidget(contenu)
        boite.addStretch(1)
        zone.setWidget(porteur)
        return zone

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._appliquer_navigation_compacte()

    def _appliquer_navigation_compacte(self):
        if not hasattr(self, "_onglets_combo"):
            return
        compacte = self.width() < 680
        self._onglets_switch.setVisible(not compacte)
        self._onglets_combo.setVisible(compacte)

    def _onglet_courant(self) -> str:
        index = self._tabs.currentIndex()
        return ONGLETS[index][0] if 0 <= index < len(ONGLETS) else ""

    def _maj_bouton_relire(self, *_):
        self._relire_btn.setVisible(self._onglet_courant() != "ftp")

    def _maj_voiles(self, connecte: bool):
        for voile in self._voiles.values():
            voile.setVisible(not connecte)
            if not connecte:
                voile.raise_()

    # --------------------------------------------------------- partie santé
    def brancher_sante(self, sante) -> None:
        """Reçoit la partie santé du tableau de bord : état physique des
        disques (signal `smart_change`) et cartes d'espace / ménage."""
        if sante is None or self._sante is sante:
            return
        self._sante = sante
        cartes = getattr(sante, "cartes", {}) or {}
        self._section_docker.placer_cartes(
            docker=cartes.get("docker"),
            sauvegardes=cartes.get("sauvegardes"),
            menage=cartes.get("menage"),
        )
        signal = getattr(sante, "smart_change", None)
        if signal is not None:
            signal.connect(self._section_disques.definir_smart)
        # Dernier état déjà lu (la page peut s'ouvrir après la lecture).
        dernier = getattr(sante, "dernier_smart", None)
        if callable(dernier):
            etat, message = dernier()
            self._section_disques.definir_smart(etat, message)

    # ------------------------------------------------------------ lectures
    def _on_ssh_state(self, state: str):
        # Toute réponse en vol appartient à l'ancienne connexion.
        self._generation += 1
        self._attendues.clear()
        connecte = state == "connecté"
        self._maj_voiles(connecte)
        if connecte:
            self._relire_docker()
        else:
            self._conteneurs = []
            self._section_disques.definir_contexte(conteneurs=[], volumes=[], binds=[])

    def showEvent(self, event):
        super().showEvent(event)
        self._relire_docker()

    def refresh(self, interactif: bool = False):
        """F5 / « Rafraîchir » : Docker et disques ; la partie santé aussi (espace,
        ménage, état physique) quand c'est un clic."""
        self._relire_docker()
        if self._ssh.is_connected():
            self._section_disques.rafraichir()
            if interactif and self._sante is not None:
                self._sante.refresh(interactif=True)

    def _relire_docker(self):
        """Trois lectures sans sudo ; une seule série en vol à la fois."""
        if self._attendues or not self._ssh.is_connected():
            return
        self._generation += 1
        generation = self._generation
        self._attendues = {"ps", "volumes", "binds"}
        self._ssh.run_async(CMD_PS, lambda r, g=generation: self._on_ps(r, g))
        self._ssh.run_async(CMD_VOLUMES, lambda r, g=generation: self._on_volumes(r, g))
        self._ssh.run_async(CMD_BINDS, lambda r, g=generation: self._on_binds(r, g))

    def _fin_lecture(self, partie: str):
        self._attendues.discard(partie)

    def _on_ps(self, result, generation: int):
        if generation != self._generation:
            return
        self._conteneurs = parse_docker_ps(result.stdout) if result.exit_code == 0 else []
        self._section_disques.definir_contexte(conteneurs=self._conteneurs)
        self._section_docker.definir(conteneurs=self._conteneurs)
        self._fin_lecture("ps")

    def _on_volumes(self, result, generation: int):
        if generation != self._generation:
            return
        volumes = parse_docker_volumes(result.stdout) if result.exit_code == 0 else []
        self._section_disques.definir_contexte(volumes=volumes)
        self._section_docker.definir(volumes=volumes)
        self._fin_lecture("volumes")

    def _on_binds(self, result, generation: int):
        if generation != self._generation:
            return
        binds = parse_docker_binds(result.stdout) if result.exit_code == 0 else []
        self._section_disques.definir_contexte(binds=binds)
        self._section_docker.definir(binds=binds)
        self._fin_lecture("binds")

    # ------------------------------------------------------------------ API
    def set_params(self, onglet=None, **params):
        """Ouvre l'onglet nommé (« disques », « docker », « ftp », alias admis)."""
        canonique = onglet_canonique(onglet)
        if canonique is None:
            return
        index = [n for n, _t in ONGLETS].index(canonique)
        self._tabs.setCurrentIndex(index)

    def closeEvent(self, event):  # noqa: N802 — nom imposé par Qt
        # Les transferts FTP en cours s'arrêtent avec la page.
        self._ftp.close()
        super().closeEvent(event)


def get_page():
    """Descripteur de page pour la fenêtre principale (registre par importlib)."""
    from ui.main_window import PageDef

    return PageDef("stockage", "Stockage", 28, StockagePage)
