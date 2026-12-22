"""modules/stockage_docker.py — onglet « Docker » de la page Stockage.

Ce qui occupait le bas de l'ancien onglet Stockage du tableau de bord, déplacé
tel quel le 26/11/2026 (page Stockage à trois onglets, choix de Yannis) :

  * l'espace pris par Docker et par les sauvegardes, puis le ménage — ces trois
    cartes restent construites et rafraîchies par la partie santé
    (`modules/sante.py`), la section ne fait que les ranger (`placer_cartes`) ;
  * les volumes Docker (tailles, suppression, nettoyage) ;
  * les montages liés des conteneurs (lecture seule).

Ce n'est pas une page (pas de `get_page()`) : la page Stockage lit `docker ps`,
`docker volume ls` et l'inspection des montages, puis appelle `definir(...)`.
Les opérations sur les volumes sont mises en file (une à la fois, boutons
jamais grisés) ; après une suppression ou un nettoyage, un seul signal
`relecture_demandee` pour toute la rafale.
"""
from __future__ import annotations

from collections import deque
import shlex

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    COLORS,
    apply_button_style_to_widget,
    apply_title_style_to_label,
    get_table_style,
)
from core.docker_api import parse_docker_volumes_size
from ui.helpers import FlowLayout, confirm_action, show_error

# Commandes serveur des opérations sur les volumes (réponses factices dans
# `FakeSshService`, inchangées depuis le tableau de bord).
CMD_TAILLES_VOLUMES = "docker system df -v"
CMD_NETTOYER_VOLUMES = "docker volume prune -f"

# Rôle Qt portant le nom du volume sur chaque ligne de l'arbre.
_ROLE_NAME = Qt.UserRole


def conteneurs_du_volume(nom_volume: str, conteneurs) -> list[str]:
    """Noms des conteneurs qui montent le volume `nom_volume`.

    `ContainerInfo.mounts` est la colonne « Mounts » de `docker ps` : noms de
    volumes séparés par des virgules. Comparaison exacte après retrait des
    blancs (un volume « data » n'appartient pas à « data2 »). Fonction pure.
    """
    cible = (nom_volume or "").strip()
    if not cible:
        return []
    noms = []
    for conteneur in conteneurs or []:
        montes = [m.strip() for m in str(getattr(conteneur, "mounts", "") or "").split(",")]
        if cible in montes:
            noms.append(conteneur.name)
    return noms


def creer_arbre(colonnes: list[str], etirees: set[int]) -> QTreeWidget:
    """Un `QTreeWidget` au style de l'appli. `etirees` : colonnes en `Stretch`,
    les autres en `ResizeToContents` (même réglage qu'au tableau de bord)."""
    arbre = QTreeWidget()
    arbre.setColumnCount(len(colonnes))
    arbre.setHeaderLabels(colonnes)
    arbre.setStyleSheet(get_table_style())
    arbre.setAlternatingRowColors(False)
    arbre.setRootIsDecorated(False)
    arbre.setSelectionMode(QAbstractItemView.SingleSelection)
    arbre.setSortingEnabled(True)
    entete = arbre.header()
    for i in range(len(colonnes)):
        mode = QHeaderView.Stretch if i in etirees else QHeaderView.ResizeToContents
        entete.setSectionResizeMode(i, mode)
    return arbre


class SectionDocker(QWidget):
    """Espace Docker, ménage, volumes et montages liés."""

    # Une suppression ou un nettoyage a pu changer volumes et montages : la
    # page Stockage relit tout une fois la file d'opérations vide.
    relecture_demandee = Signal()

    def __init__(self, services, parent=None):
        super().__init__(parent)
        self._services = services
        self._ssh = services.ssh
        self._conteneurs = []
        self._volumes = []
        self._binds = []
        self._vol_sizes: dict = {}
        self._volume_operation_running = False
        self._volume_operations = deque()
        self._volume_refresh_needed = False
        # Numéro de connexion : une opération partie sous une connexion
        # précédente (peut-être un autre serveur) ne déclenche plus rien.
        self._session_generation = 0
        self._build()
        self._ssh.state_changed.connect(self._on_ssh_state)

    # ------------------------------------------------------------------ UI
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # Emplacement des cartes de la partie santé (espace Docker, espace des
        # sauvegardes, ménage) : remplies par `placer_cartes`.
        self._rangee_espace = QHBoxLayout()
        self._rangee_espace.setSpacing(10)
        layout.addLayout(self._rangee_espace)
        self._place_menage = QVBoxLayout()
        self._place_menage.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(self._place_menage)

        titre_volumes = QLabel("Volumes Docker")
        apply_title_style_to_label(titre_volumes, "h2")
        titre_volumes.setStyleSheet(
            f"color:{COLORS['text_light']}; font-weight:bold; margin-top:8px;"
        )
        layout.addWidget(titre_volumes)

        self._vol_tree = creer_arbre(
            ["Nom", "Driver", "Point de montage", "Utilisé par", "Taille"], etirees={0, 2, 3}
        )
        self._vol_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self._vol_tree.customContextMenuRequested.connect(self._show_vol_context_menu)
        self._vol_tree.itemSelectionChanged.connect(self._update_vol_actions_enabled)
        self._vol_tree.setMinimumHeight(220)
        layout.addWidget(self._vol_tree, 2)

        # FlowLayout : les boutons passent à la ligne sur un petit écran.
        actions_widget = QWidget()
        actions = FlowLayout(actions_widget, marge=0, espacement=8)

        self._vol_size_btn = QPushButton("Calculer les tailles")
        apply_button_style_to_widget(self._vol_size_btn, "primary")
        self._vol_size_btn.clicked.connect(self._action_calc_sizes)
        actions.addWidget(self._vol_size_btn)

        self._vol_rm_btn = QPushButton("Supprimer (Prudence)")
        apply_button_style_to_widget(self._vol_rm_btn, "danger")
        self._vol_rm_btn.clicked.connect(self._action_rm_volume)
        actions.addWidget(self._vol_rm_btn)

        self._vol_prune_btn = QPushButton("Nettoyer volumes inutilisés")
        apply_button_style_to_widget(self._vol_prune_btn, "warning")
        self._vol_prune_btn.clicked.connect(self._action_prune_volumes)
        actions.addWidget(self._vol_prune_btn)

        layout.addWidget(actions_widget)

        titre_binds = QLabel("Montages liés (bind mounts)")
        apply_title_style_to_label(titre_binds, "h2")
        titre_binds.setStyleSheet(
            f"color:{COLORS['text_light']}; font-weight:bold; margin-top:8px;"
        )
        layout.addWidget(titre_binds)

        legende = QLabel(
            "Répertoires ou fichiers de l'hôte montés directement dans un "
            "conteneur — lecture seule ici. Le disque qui porte chaque chemin "
            "est indiqué dans l'onglet Disques."
        )
        legende.setWordWrap(True)
        legende.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:12px;")
        layout.addWidget(legende)

        self._binds_tree = creer_arbre(
            ["Conteneur", "Source (hôte)", "Destination", "Accès"], etirees={1, 2}
        )
        self._binds_tree.setMinimumHeight(180)
        layout.addWidget(self._binds_tree, 1)

        self._update_vol_actions_enabled()

    def placer_cartes(self, docker=None, sauvegardes=None, menage=None):
        """Range les cartes de la partie santé (construites et rafraîchies par
        elle). Ajoutées au layout : elles changent de parent AVANT d'être
        rendues visibles (règle de parentage)."""
        if docker is not None:
            self._rangee_espace.addWidget(docker, 3)
            docker.show()
        if sauvegardes is not None:
            self._rangee_espace.addWidget(sauvegardes, 1)
            sauvegardes.show()
        if menage is not None:
            self._place_menage.addWidget(menage)
            menage.show()

    # ------------------------------------------------------------ données
    def _on_ssh_state(self, state: str):
        # Toute opération en file appartient à l'ancienne connexion.
        self._session_generation += 1
        self._volume_operations.clear()
        self._volume_operation_running = False
        self._volume_refresh_needed = False
        self._vol_size_btn.setText("Calculer les tailles")
        if state != "connecté":
            self._vol_sizes = {}
            self.definir(conteneurs=[], volumes=[], binds=[])

    def definir(self, conteneurs=None, volumes=None, binds=None):
        """Nouvelles lectures (None = inchangé), puis arbres redessinés."""
        if conteneurs is not None:
            self._conteneurs = list(conteneurs)
        if volumes is not None:
            self._volumes = list(volumes)
        if binds is not None:
            self._binds = list(binds)
            self._rebuild_binds_tree()
        if conteneurs is not None or volumes is not None:
            self._rebuild_vol_tree()

    # ------------------------------------------------------------ volumes
    def _rebuild_vol_tree(self):
        selected = self._selected_volume_name()
        self._vol_tree.clear()
        for vol in self._volumes:
            item = QTreeWidgetItem(self._vol_tree)
            item.setText(0, vol.name)
            item.setText(1, vol.driver)
            item.setText(2, vol.mountpoint)
            utilisateurs = conteneurs_du_volume(vol.name, self._conteneurs)
            item.setText(3, ", ".join(utilisateurs) if utilisateurs else "—")
            item.setText(4, self._vol_sizes.get(vol.name, "—"))
            item.setData(0, _ROLE_NAME, vol.name)
        if selected:
            for i in range(self._vol_tree.topLevelItemCount()):
                item = self._vol_tree.topLevelItem(i)
                if item.data(0, _ROLE_NAME) == selected:
                    self._vol_tree.setCurrentItem(item)
                    break

    def _selected_volume_name(self):
        items = self._vol_tree.selectedItems()
        if not items:
            return None
        return items[0].data(0, _ROLE_NAME)

    def _update_vol_actions_enabled(self):
        self._vol_rm_btn.setEnabled(self._selected_volume_name() is not None)

    def _action_calc_sizes(self):
        if self._volume_operation_running or self._volume_operations:
            self._vol_size_btn.setText("Calcul en attente…")
        self._enqueue_volume_operation(
            CMD_TAILLES_VOLUMES,
            self._on_sizes,
            on_start=lambda: self._vol_size_btn.setText("Calcul en cours…"),
        )

    def _on_sizes(self, result):
        self._vol_size_btn.setText("Calculer les tailles")
        if result.exit_code == 0:
            self._vol_sizes = parse_docker_volumes_size(result.stdout)
            self._rebuild_vol_tree()
        else:
            show_error(self, "Erreur taille", "Impossible de calculer les tailles des volumes.")

    def _action_rm_volume(self):
        name = self._selected_volume_name()
        if not name:
            return
        cmd = f"docker volume rm {shlex.quote(name)}"
        if not confirm_action(
            self,
            "Supprimer le volume",
            f"Voulez-vous VRAIMENT supprimer le volume « {name} » ?\n(Cela effacera "
            "définitivement ses données si aucun conteneur ne l'utilise)",
            cmd,
            danger=True,
        ):
            return

        def on_done(result):
            if result.exit_code != 0:
                show_error(
                    self,
                    f"Échec : supprimer {name}",
                    result.stderr.strip() or f"Code de retour {result.exit_code}.",
                )
        self._enqueue_volume_operation(cmd, on_done, refresh_needed=True)

    def _action_prune_volumes(self):
        # `docker volume prune` seul : l'exception admise côté appli (CLAUDE.md).
        cmd = CMD_NETTOYER_VOLUMES
        if not confirm_action(
            self,
            "Nettoyer les volumes",
            "Voulez-vous supprimer TOUS les volumes locaux qui ne sont utilisés par "
            "aucun conteneur ?",
            cmd,
            danger=True,
        ):
            return

        def on_done(result):
            if result.exit_code != 0:
                show_error(
                    self,
                    "Échec du nettoyage",
                    result.stderr.strip() or f"Code de retour {result.exit_code}.",
                )
        self._enqueue_volume_operation(cmd, on_done, refresh_needed=True)

    def _enqueue_volume_operation(self, cmd, on_done, *, on_start=None, refresh_needed=False):
        """Sérialise calcul et mutations des volumes sans griser leurs boutons."""
        self._volume_operations.append((cmd, on_done, on_start, refresh_needed))
        self._run_next_volume_operation()

    def _run_next_volume_operation(self):
        if self._volume_operation_running or not self._volume_operations:
            return
        cmd, on_done, on_start, refresh_needed = self._volume_operations.popleft()
        self._volume_operation_running = True
        session_generation = getattr(self, "_session_generation", 0)
        self._volume_refresh_needed = self._volume_refresh_needed or refresh_needed
        if on_start is not None:
            on_start()

        def termine(result):
            if session_generation != getattr(self, "_session_generation", 0):
                return
            self._volume_operation_running = False
            on_done(result)
            if self._volume_operations:
                self._run_next_volume_operation()
            elif self._volume_refresh_needed:
                # Un seul rafraîchissement final pour toute la rafale d'actions.
                self._volume_refresh_needed = False
                self._demander_relecture()

        self._ssh.run_async(cmd, termine)

    def _demander_relecture(self):
        self.relecture_demandee.emit()

    def _show_vol_context_menu(self, pos):
        item = self._vol_tree.itemAt(pos)
        if item is None:
            return
        self._vol_tree.setCurrentItem(item)
        menu = QMenu(self._vol_tree)
        menu.addAction("Supprimer", self._action_rm_volume)
        menu.exec(self._vol_tree.viewport().mapToGlobal(pos))

    # ------------------------------------------------------ montages liés
    def _rebuild_binds_tree(self):
        self._binds_tree.clear()
        for b in self._binds:
            item = QTreeWidgetItem(self._binds_tree)
            item.setText(0, b.container)
            item.setText(1, b.source)
            item.setText(2, b.destination)
            item.setText(3, "Lecture seule" if b.read_only else "Lecture/écriture")
            item.setToolTip(1, b.source)
            item.setToolTip(2, b.destination)
