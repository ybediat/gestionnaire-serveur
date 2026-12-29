"""modules/services.py — page « Mes services » (brique 07).

Gérer un service installé via Dockge SANS reprogrammer l'appli : on déclare
depuis l'interface un service (nom + conteneur), ses boutons de commandes, ses
routines et sa recette de sauvegarde. Tout vit dans `services.json` (à côté de
`config.json`). La logique pure (modèle, validation, rendu) est dans
`core/services_perso.py` et testée séparément.

Conventions respectées (voir CLAUDE.md) :
  * réseau jamais bloquant : état via `ssh.run_async`, commandes via `ssh.stream`
    (routines/boutons) ou `run_async` + poll de taille (sauvegarde) ;
  * actions sensibles via `confirm_action` montrant la commande RENDUE exacte ;
  * commandes interdites bloquées à la validation (`core/services_perso.valider`) ;
  * styles GUSH (`COLORS`, boutons via helpers, `SafeComboBox`, `StreamConsole`).

Le module expose `get_page()` : la fenêtre principale le découvre par importlib.
"""
from __future__ import annotations

from collections import deque
import html
import posixpath
import shlex
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QBoxLayout,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    COLORS,
    apply_button_style_to_widget,
    apply_title_style_to_label,
    get_table_style,
)
from core.backup_storage import destination_sauvegarde
from core.docker_api import parse_docker_ps
from core.services_exemples import (
    SERVICES_EXEMPLES,
    ServiceExemple,
    etat_exemple,
    exemple_visible,
    resoudre_conteneur,
)
from core.services_perso import (
    BoutonDef,
    RoutineDef,
    SauvegardeDef,
    ServiceDef,
    charger,
    chemin_sauvegarde,
    enregistrer,
    render_command,
    services_json_path,
    valider,
)
from custom_widgets import SafeComboBox
from ui.helpers import (
    adapter_dialogue_ecran,
    FlowLayout,
    StreamConsole,
    ZoneDefilante,
    amorcer_sudo,
    confirm_action,
    preparer_sudo,
    show_error,
)
from ui.recharge_differee import RechargeDiffereeMixin

_CMD_PS = "docker ps -a --no-trunc --format '{{json .}}'"

# La commande de sauvegarde déclarée produit un fichier de destination et peut
# légitimement durer largement plus que le défaut de `run_async` (60 s) — même
# raison, même plafond que `_TIMEOUT_DUMP_STDIN` de `modules/backups.py`.
_TIMEOUT_SAUVEGARDE = 6 * 3600  # 6 h


def _first_int(text: str) -> int | None:
    try:
        return int((text or "").split()[0])
    except (ValueError, IndexError):
        return None


def _within_dir(path: str, base: str) -> bool:
    """Vrai si `path` est strictement sous `base` (garde-fou du rm de nettoyage)."""
    base = posixpath.normpath(base)
    target = posixpath.normpath(path)
    if not posixpath.isabs(base) or not posixpath.isabs(target):
        return False
    return target.startswith(base + "/")


def _slug(text: str) -> str:
    import re

    slug = re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")
    return slug or "service"


# ============================================================================
#                                  PAGE
# ============================================================================
class ServicesPage(RechargeDiffereeMixin, QWidget):
    """Page Mes services : liste à gauche, panneau du service à droite, console."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._config = services.config

        self._path = services_json_path(self._config)
        self._items: list[ServiceDef] = charger(self._path)

        self._busy = False
        self._operation_queue = deque()
        self._handle = None
        self._action_buttons: list[QPushButton] = []
        self._status_dot: QLabel | None = None
        # Ligne sélectionnée : ("service", ServiceDef) ou ("exemple", ServiceExemple).
        self._current: ServiceDef | ServiceExemple | None = None
        self._current_kind: str | None = None
        # Modèle de la liste : lignes ordonnées (services déclarés puis exemples).
        self._rows: list[tuple[str, object]] = []

        # État conteneurs (pastille + éditeur).
        self._container_status: dict[str, bool] = {}
        self._container_names: list[str] = []
        self._containers: list = []   # liste complète (pour la détection des exemples)

        # État de la routine en cours.
        self._routine_steps: list[tuple[str, bool]] = []
        self._routine_i = 0
        self._routine_failed = False
        self._routine_results: list[tuple[str, int | None]] = []

        # État de la sauvegarde en cours (poll de taille).
        self._poll_timer: QTimer | None = None
        self._poll_dest: str | None = None
        self._backup_dest: str | None = None

        self._build()
        self._ssh.state_changed.connect(self._on_ssh_state)
        self._refresh_service_list()

    # ------------------------------------------------------------------ UI
    def _build(self):
        # TOUTE la page défile : liste, fiche et console gardaient chacune une
        # petite part de hauteur (fiche et liste avec leur propre barre, console
        # à 100 px), illisibles sur un petit écran.
        enveloppe = QVBoxLayout(self)
        enveloppe.setContentsMargins(0, 0, 0, 0)
        zone = ZoneDefilante()
        enveloppe.addWidget(zone)
        layout = zone.nouveau_contenu(marges=(20, 8, 20, 16), espacement=10)

        # Corps : liste (gauche) + panneau (droite).
        self._body = QBoxLayout(QBoxLayout.LeftToRight)
        self._body.setSpacing(12)
        self._body.addWidget(self._build_left(), 0)
        self._body.addWidget(self._build_right(), 1)
        layout.addLayout(self._body)

        # Console partagée.
        self._console = StreamConsole()
        self._console.stop_requested.connect(self._stop)
        self._console.setMinimumHeight(140)   # dans une page défilante : sinon elle s'écrase
        layout.addWidget(self._console)
        self._appliquer_agencement()

    def _build_left(self) -> QWidget:
        holder = QWidget()
        self._left_holder = holder
        holder.setMinimumWidth(240)
        holder.setMaximumWidth(240)
        v = QVBoxLayout(holder)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)

        self._list = QListWidget()
        self._list.setMinimumHeight(170)
        self._list.setStyleSheet(get_table_style())
        self._list.currentRowChanged.connect(self._on_selection_changed)
        v.addWidget(self._list, 1)

        buttons_holder = QWidget()
        buttons = FlowLayout(buttons_holder, marge=0, espacement=6)
        self._add_btn = QPushButton("Ajouter")
        apply_button_style_to_widget(self._add_btn, "success")
        self._add_btn.clicked.connect(self._add_service)
        buttons.addWidget(self._add_btn)

        self._edit_btn = QPushButton("Modifier")
        apply_button_style_to_widget(self._edit_btn, "secondary")
        self._edit_btn.clicked.connect(self._edit_service)
        buttons.addWidget(self._edit_btn)

        self._del_btn = QPushButton("Supprimer")
        apply_button_style_to_widget(self._del_btn, "danger")
        self._del_btn.clicked.connect(self._delete_service)
        buttons.addWidget(self._del_btn)
        v.addWidget(buttons_holder)
        return holder

    def _build_right(self) -> QWidget:
        self._right_holder = QWidget()
        self._right_layout = QVBoxLayout(self._right_holder)
        self._right_layout.setContentsMargins(0, 0, 0, 0)
        self._right_layout.setSpacing(10)

        # Pas de défilement propre : la page entière défile.
        self._right_holder.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        return self._right_holder

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._appliquer_agencement()

    def _appliquer_agencement(self):
        """Empile la liste et la fiche quand la page devient étroite."""
        if not hasattr(self, "_body"):
            return
        compacte = self.width() < 500
        direction = QBoxLayout.TopToBottom if compacte else QBoxLayout.LeftToRight
        if self._body.direction() != direction:
            self._body.setDirection(direction)
        if compacte:
            self._left_holder.setMinimumWidth(0)
            self._left_holder.setMaximumWidth(16777215)
            self._left_holder.setMinimumHeight(140)
            self._left_holder.setMaximumHeight(220)
        else:
            self._left_holder.setMinimumWidth(240)
            self._left_holder.setMaximumWidth(240)
            self._left_holder.setMinimumHeight(0)
            self._left_holder.setMaximumHeight(16777215)

    # ------------------------------------------------- cycle de vie de la page
    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_containers()

    def refresh(self):
        """F5 (contrat de `main_window`, relayé par App') : relit l'état des conteneurs."""
        self._refresh_containers()

    def recharger_donnees_locales(self):
        """Relit les données du profil gardées en mémoire (état du serveur
        relu à la connexion, 14/12/2026) : sinon le prochain enregistrement
        de cette page réécrirait l'ancienne version. Aucune lecture réseau."""
        if self._busy:
            # Relue à la fin de l'opération (RechargeDiffereeMixin).
            self._noter_recharge_differee()
            return  # une routine en cours s'appuie sur la liste actuelle
        self._items = charger(self._path)
        self._refresh_service_list()

    def set_params(self, service_id: str = "", conteneur: str = "", **_ignore):
        """Sélectionne un service depuis la vue Applications unifiée."""
        for index, (genre, valeur) in enumerate(self._rows):
            if genre != "service":
                continue
            if (service_id and valeur.id == service_id) or (
                conteneur and valeur.conteneur == conteneur
            ):
                self._list.setCurrentRow(index)
                return

    def _on_ssh_state(self, state: str):
        if state == "connecté":
            self._refresh_containers()
        else:
            self._operation_queue.clear()

    def _refresh_containers(self):
        if not self._ssh.is_connected():
            return
        self._ssh.run_async(_CMD_PS, self._on_ps)

    def _on_ps(self, result):
        if result.exit_code != 0:
            return
        exemples_avant = [e.id for e in self._exemples_visibles()]
        containers = parse_docker_ps(result.stdout)
        self._containers = containers
        self._container_status = {c.name: c.running for c in containers}
        self._container_names = [c.name for c in containers if c.name]
        self._update_status_dot()
        # Les modèles des parcours n'apparaissent qu'une fois leur conteneur
        # détecté. Une actualisation Docker peut donc ajouter ou retirer des
        # lignes ; les exemples pédagogiques historiques restent toujours là.
        exemples_apres = [e.id for e in self._exemples_visibles()]
        if exemples_apres != exemples_avant:
            self._refresh_service_list()
        elif self._current_kind == "exemple":
            self._rebuild_right()

    # ------------------------------------------------- liste des services
    def _exemples_visibles(self) -> list[ServiceExemple]:
        """Exemples non encore matérialisés (id absent des services déclarés)."""
        pris = {s.id for s in self._items}
        return [
            e for e in SERVICES_EXEMPLES
            if e.id not in pris and exemple_visible(self._containers, e)
        ]

    def _refresh_service_list(self):
        row = self._list.currentRow()
        self._rows = [("service", s) for s in self._items]
        self._rows += [("exemple", e) for e in self._exemples_visibles()]
        self._list.blockSignals(True)
        self._list.clear()
        for kind, obj in self._rows:
            if kind == "service":
                item = QListWidgetItem(obj.nom or obj.id, self._list)
            else:
                item = QListWidgetItem(f"{obj.nom}  (exemple)", self._list)
                item.setForeground(Qt.gray)
        self._list.blockSignals(False)
        if self._rows:
            self._list.setCurrentRow(min(max(row, 0), len(self._rows) - 1))
        else:
            self._on_selection_changed(-1)

    def _on_selection_changed(self, row: int):
        if 0 <= row < len(self._rows):
            self._current_kind, self._current = self._rows[row]
        else:
            self._current_kind, self._current = None, None
        # Modifier / Supprimer ne valent que pour un service déclaré.
        est_service = self._current_kind == "service"
        self._edit_btn.setEnabled(est_service and not self._busy)
        self._del_btn.setEnabled(est_service and not self._busy)
        self._rebuild_right()

    def _selected(self) -> ServiceDef | None:
        """Service déclaré sélectionné (None si c'est un exemple ou rien)."""
        return self._current if self._current_kind == "service" else None

    # ------------------------------------------------- panneau de droite
    def _rebuild_right(self):
        _clear_layout(self._right_layout)
        self._action_buttons = []
        self._status_dot = None

        if self._current_kind == "exemple":
            self._build_exemple_panel(self._current)
            return

        service = self._current
        if service is None:
            hint = QLabel("Sélectionnez un service, ou cliquez « Ajouter » pour en créer un.")
            hint.setStyleSheet(f"color:{COLORS['text_light']};")
            hint.setWordWrap(True)
            self._right_layout.addWidget(hint)
            self._right_layout.addStretch(1)
            return

        # En-tête : nom + conteneur cible avec pastille d'état.
        header = QHBoxLayout()
        name = QLabel(service.nom or service.id)
        apply_title_style_to_label(name, "section")
        header.addWidget(name)
        header.addStretch(1)
        self._status_dot = QLabel("●")
        header.addWidget(self._status_dot)
        header.addWidget(QLabel(service.conteneur))
        self._right_layout.addLayout(header)
        self._update_status_dot()

        # Boutons de commandes.
        if service.boutons:
            box = QGroupBox("Commandes")
            grid = QGridLayout(box)
            for i, bouton in enumerate(service.boutons):
                btn = QPushButton(bouton.libelle or "(sans libellé)")
                apply_button_style_to_widget(btn, "danger" if bouton.danger else "primary")
                btn.clicked.connect(
                    lambda _=False, b=bouton: self._run_bouton(service, b)
                )
                grid.addWidget(btn, i // 2, i % 2)
                self._action_buttons.append(btn)
            self._right_layout.addWidget(box)

        # Routines.
        if service.routines:
            box = QGroupBox("Routines")
            v = QVBoxLayout(box)
            for routine in service.routines:
                btn = QPushButton(routine.libelle or "(routine sans libellé)")
                apply_button_style_to_widget(btn, "primary")
                btn.clicked.connect(
                    lambda _=False, r=routine: self._run_routine(service, r)
                )
                v.addWidget(btn)
                self._action_buttons.append(btn)
            self._right_layout.addWidget(box)

        # Sauvegarde.
        if service.sauvegarde is not None:
            box = QGroupBox("Sauvegarde")
            v = QVBoxLayout(box)
            btn = QPushButton("Sauvegarder maintenant")
            apply_button_style_to_widget(btn, "success")
            btn.clicked.connect(lambda: self._run_sauvegarde(service))
            v.addWidget(btn)
            self._action_buttons.append(btn)
            self._right_layout.addWidget(box)

        self._right_layout.addStretch(1)
        self._apply_busy_to_actions()

    # ------------------------------------------------- panneau d'un exemple
    def _build_exemple_panel(self, exemple: ServiceExemple):
        etat = etat_exemple(self._containers, exemple)
        installe = etat in ("actif", "arrete")

        # En-tête : nom + pastille d'état.
        header = QHBoxLayout()
        name = QLabel(f"{exemple.nom}  (exemple)")
        apply_title_style_to_label(name, "section")
        header.addWidget(name)
        header.addStretch(1)
        dot = QLabel("●")
        couleur = COLORS["success"] if etat == "actif" else COLORS["text_light"]
        dot.setStyleSheet(f"color:{couleur};")
        dot.setToolTip(
            {"actif": "conteneur en cours", "arrete": "conteneur arrêté",
             "absent": "non installé"}[etat]
        )
        header.addWidget(dot)
        self._right_layout.addLayout(header)

        # Description pédagogique.
        desc = QLabel(exemple.description)
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color:{COLORS['text_secondary']};")
        self._right_layout.addWidget(desc)

        # Aperçu (illustratif) des gestes fournis par l'exemple.
        apercu = QGroupBox("Ce que cet exemple fournit")
        v = QVBoxLayout(apercu)
        for bouton in exemple.boutons:
            v.addWidget(QLabel(f"•  {bouton.libelle}"))
        if exemple.sauvegarde is not None:
            v.addWidget(QLabel("•  Recette de sauvegarde (export officiel)"))
        self._right_layout.addWidget(apercu)

        if installe:
            use = QPushButton("Utiliser cet exemple")
            apply_button_style_to_widget(use, "success")
            use.clicked.connect(lambda: self._use_exemple(exemple))
            use.setEnabled(not self._busy)
            self._right_layout.addWidget(use)
        else:
            info = QLabel(
                f"« {exemple.nom} » n'est pas installé sur le serveur. "
                "Installez-le d'abord, puis revenez ici pour l'ajouter à vos services."
            )
            info.setWordWrap(True)
            info.setStyleSheet(
                f"background:{COLORS['bg_alt']}; color:{COLORS['text_light']}; "
                f"border:1px solid {COLORS['border']}; border-radius:6px; padding:8px;"
            )
            self._right_layout.addWidget(info)
            if exemple.parcours_installation and self._services.page_exists("installation"):
                ouvrir = QPushButton("Voir comment l'installer  →")
                apply_button_style_to_widget(ouvrir, "secondary")
                ouvrir.clicked.connect(
                    lambda: self._services.open_page(
                        "installation", parcours_id=exemple.parcours_installation,
                        # Fiche du logiciel si le parcours est présenté en catalogue.
                        logiciel=exemple.id,
                    )
                )
                self._right_layout.addWidget(ouvrir)

        self._right_layout.addStretch(1)

    def _use_exemple(self, exemple: ServiceExemple):
        """Matérialise l'exemple en service déclaré (éditable) dans services.json."""
        conteneur = resoudre_conteneur(
            self._containers, exemple.stack, exemple.service_principal
        )
        if conteneur is None:
            show_error(
                self,
                "Conteneur introuvable",
                f"Aucun conteneur de la stack « {exemple.stack} » n'a été trouvé. "
                "Vérifie que l'application est bien installée et démarrée.",
            )
            return
        service = exemple.materialiser(conteneur)
        erreurs = valider([*self._items, service])
        if erreurs:
            show_error(self, "Exemple invalide", "\n".join(f"• {e}" for e in erreurs))
            return
        self._items.append(service)
        self._save_and_refresh(select=service)
        evenement = getattr(self._services, "evenement", None)
        if callable(evenement):
            evenement("services", f"Service « {service.nom} » ajouté depuis un exemple",
                      "reussite")

    def _update_status_dot(self):
        if self._status_dot is None or self._current_kind != "service" or self._current is None:
            return
        running = self._container_status.get(self._current.conteneur)
        if running is True:
            color = COLORS["success"]
            tip = "conteneur en cours"
        elif running is False:
            color = COLORS["text_light"]
            tip = "conteneur arrêté"
        else:
            color = COLORS["text_light"]
            tip = "état inconnu"
        self._status_dot.setStyleSheet(f"color:{color};")
        self._status_dot.setToolTip(tip)

    # ------------------------------------------------- contexte de rendu
    def _contexte(self, service: ServiceDef, fichier: str | None = None) -> dict[str, str]:
        backup_dir = destination_sauvegarde(self._config).dir
        contexte = {
            "conteneur": service.conteneur,
            "backup_dir": backup_dir,
            "date": datetime.now().strftime("%Y%m%d-%H%M%S"),
        }
        if fichier is not None:
            contexte["fichier"] = fichier
        return contexte

    def _rendre(self, template: str, service: ServiceDef, fichier: str | None = None) -> str | None:
        """Rend une commande ; affiche une erreur et retourne None si variable inconnue."""
        try:
            return render_command(template, self._contexte(service, fichier))
        except ValueError as exc:
            show_error(self, "Commande invalide", str(exc))
            return None

    # ------------------------------------------------- exécution d'un bouton
    def _run_bouton(self, service: ServiceDef, bouton: BoutonDef):
        if not self._require_connected():
            return
        cmd = self._rendre(bouton.commande, service)
        if cmd is None:
            return
        if not confirm_action(
            self,
            bouton.libelle or "Commande",
            f"Exécuter « {bouton.libelle} » sur « {service.nom} » ?",
            cmd,
            danger=bouton.danger,
        ):
            return
        # Une commande déclarée peut légitimement commencer par `sudo` (geste
        # système d'un service maison) : sans ce passage, elle resterait bloquée
        # sur une invite de mot de passe que personne ne peut remplir.
        a_lancer, entree = preparer_sudo(self, cmd, self._ssh)
        if a_lancer is None:
            return
        def demarrer():
            self._console.clear()
            self._console.append_line(f"▶ {bouton.libelle}")
            self._begin_op()
            self._stream_cmd(
                a_lancer,
                lambda code: self._on_single_done(code, bouton.libelle),
                input_data=entree,
            )

        self._mettre_operation_en_file(demarrer)

    def _on_single_done(self, code: int, titre: str):
        self._resume_ligne(titre, code)
        self._end_op()

    # ------------------------------------------------- exécution d'une routine
    def _run_routine(self, service: ServiceDef, routine: RoutineDef):
        if not self._require_connected():
            return
        steps: list[tuple[str, bool]] = []
        for etape in routine.etapes:
            if etape.strip():
                rendu = self._rendre(etape, service)
                if rendu is None:
                    return
                steps.append((rendu, False))
        if routine.etape_finale.strip():
            rendu = self._rendre(routine.etape_finale, service)
            if rendu is None:
                return
            steps.append((rendu, True))
        if not steps:
            show_error(self, "Routine vide", "Cette routine n'a aucune étape.")
            return

        apercu = "\n".join(cmd for cmd, _ in steps)
        if not confirm_action(
            self,
            routine.libelle or "Routine",
            f"Lancer la routine « {routine.libelle} » sur « {service.nom} » ?",
            apercu,
        ):
            return
        # Mot de passe sudo demandé UNE fois pour toute la routine, avant de
        # commencer : une invite au milieu d'une séquence déjà entamée serait
        # au mieux surprenante. Refus = rien n'est lancé.
        if not amorcer_sudo(self, [cmd for cmd, _ in steps], self._ssh):
            return

        def demarrer():
            self._routine_steps = steps
            self._routine_i = 0
            self._routine_failed = False
            self._routine_results = []
            self._console.clear()
            self._console.append_line(f"== Routine : {routine.libelle} ==")
            self._begin_op()
            self._run_routine_step()

        self._mettre_operation_en_file(demarrer)

    def _run_routine_step(self):
        steps = self._routine_steps
        while self._routine_i < len(steps):
            cmd, is_final = steps[self._routine_i]
            if self._routine_failed and not is_final:
                self._routine_results.append((cmd, None))  # ignorée
                self._routine_i += 1
                continue
            break
        if self._routine_i >= len(steps):
            self._finish_routine()
            return
        cmd, _is_final = steps[self._routine_i]
        self._console.append_line("")
        self._console.append_line(f"▶ {cmd}")
        a_lancer, entree = preparer_sudo(self, cmd, self._ssh)
        if a_lancer is None:
            self._routine_failed = True
            self._on_routine_step_done(1)
            return
        self._stream_cmd(a_lancer, self._on_routine_step_done, input_data=entree)

    def _on_routine_step_done(self, code: int):
        cmd, is_final = self._routine_steps[self._routine_i]
        self._routine_results.append((cmd, code))
        if code != 0 and not is_final:
            self._routine_failed = True
        self._routine_i += 1
        self._run_routine_step()

    def _finish_routine(self):
        self._console.append_line("")
        self._console.append_html("<b>Résumé</b>")
        echec = False
        for cmd, code in self._routine_results:
            if code is None:
                self._console.append_html(
                    f"<span style='color:{COLORS['text_secondary']};'>— {html.escape(cmd)} (ignorée)</span>"
                )
            elif code == 0:
                self._console.append_html(
                    f"<span style='color:{COLORS['success_log']};'>✔ {html.escape(cmd)}</span>"
                )
            else:
                echec = True
                self._console.append_html(
                    f"<span style='color:{COLORS['danger']};'>✖ {html.escape(cmd)} (code {code})</span>"
                )
        self._end_op()
        if echec:
            show_error(
                self,
                "Routine",
                "Une étape a échoué (voir le résumé). L'étape finale a tout de même été tentée.",
            )

    # ------------------------------------------------- sauvegarde
    def _run_sauvegarde(self, service: ServiceDef):
        if not self._require_connected() or service.sauvegarde is None:
            return
        extension = service.sauvegarde.extension
        dest = chemin_sauvegarde(self._config, service, extension)
        cmd = self._rendre(service.sauvegarde.commande, service, fichier=dest)
        if cmd is None:
            return
        subdir = posixpath.dirname(dest)
        mkdir = f"mkdir -p {shlex.quote(subdir)}"
        destination = destination_sauvegarde(self._config)
        avertissement = (destination.avert + "\n\n") if destination.avert else ""
        if not confirm_action(
            self,
            "Sauvegarder",
            avertissement + f"Sauvegarder « {service.nom} » dans {destination.dir} ?",
            f"{mkdir}\n{cmd}",
        ):
            return
        # `mkdir` reste sans sudo : le dossier de sauvegarde doit appartenir à
        # l'utilisateur SSH (même prérequis que la brique 15). Seule la commande
        # déclarée peut demander root.
        a_lancer, entree = preparer_sudo(self, cmd, self._ssh)
        if a_lancer is None:
            return
        def demarrer():
            self._console.clear()
            self._console.append_line(f"▶ Sauvegarde de {service.nom}")
            self._backup_dest = dest
            self._begin_op()

            def apres_mkdir(result):
                if result.exit_code != 0:
                    self._end_op()
                    show_error(
                        self, "Dossier de sauvegarde indisponible",
                        result.stderr.strip()
                        or "Impossible de préparer le dossier de sauvegarde.",
                    )
                    return
                self._start_backup_cmd(a_lancer, dest, entree)

            def apres_garde(result):
                if result.exit_code != 0:
                    self._end_op()
                    show_error(
                        self, "Stockage indisponible",
                        result.stderr.strip()
                        or "Le stockage principal n'est pas disponible.",
                    )
                    return
                self._ssh.run_async(mkdir, apres_mkdir)

            if destination.check_cmd:
                self._ssh.run_async(destination.check_cmd, apres_garde)
            else:
                self._ssh.run_async(mkdir, apres_mkdir)

        self._mettre_operation_en_file(demarrer)

    def _start_backup_cmd(self, cmd: str, dest: str, input_data: str | None = None):
        self._start_size_poll(dest)
        self._ssh.run_async(
            cmd, self._on_backup_done, timeout=_TIMEOUT_SAUVEGARDE, input_data=input_data
        )

    def _on_backup_done(self, result):
        self._stop_size_poll()
        dest = self._backup_dest or ""
        code = result.exit_code
        self._ssh.run_async(
            f"stat -c %s {shlex.quote(dest)}",
            lambda r, c=code, d=dest: self._on_backup_size(r, c, d),
        )

    def _on_backup_size(self, result, code: int, dest: str):
        size = _first_int(result.stdout) if result.exit_code == 0 else None
        self._ssh.run_async(
            f"ls -lh {shlex.quote(dest)}",
            lambda r, c=code, s=size, d=dest: self._on_backup_ls(r, c, s, d),
        )

    def _on_backup_ls(self, result, code: int, size: int | None, dest: str):
        if result.exit_code == 0 and result.stdout.strip():
            self._console.append_line(result.stdout.strip())
        ok = code == 0 and size is not None and size > 0
        if ok:
            self._console.append_html(
                f"<span style='color:{COLORS['success_log']};'>✔ Sauvegarde terminée</span>"
            )
        else:
            self._console.append_html(
                f"<span style='color:{COLORS['danger']};'>✖ Sauvegarde échouée (code {code})</span>"
            )
        self._end_op()
        if not ok:
            self._offer_delete_failed(dest)

    def _offer_delete_failed(self, dest: str):
        backup_dir = destination_sauvegarde(self._config).dir
        if not dest or not _within_dir(dest, backup_dir):
            return
        cmd = f"rm {shlex.quote(dest)}"
        if confirm_action(
            self,
            "Fichier de sauvegarde raté",
            f"Supprimer le fichier incomplet « {posixpath.basename(dest)} » ?",
            cmd,
            danger=True,
        ):
            self._ssh.run_async(cmd, lambda _r: None)

    # -------------------------------------------------- poll de taille
    def _start_size_poll(self, dest: str):
        self._poll_dest = dest
        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll_tick)
        self._releve_en_vol = False
        self._poll_tick()
        self._poll_timer.start(2000)

    def _poll_tick(self):
        # Serveur lent : on attend la réponse au lieu d'empiler les relevés.
        if self._poll_dest and not self._releve_en_vol:
            self._releve_en_vol = True
            self._ssh.run_async(
                f"stat -c %s {shlex.quote(self._poll_dest)}", self._on_poll_size,
                auto=True,
            )

    def _on_poll_size(self, result):
        self._releve_en_vol = False
        if result.exit_code == 0:
            n = _first_int(result.stdout)
            if n is not None:
                self._console.append_line(f"… {n} octets")

    def _stop_size_poll(self):
        if self._poll_timer is not None:
            self._poll_timer.stop()
            self._poll_timer = None
        self._poll_dest = None

    # ------------------------------------------------- primitives de flux
    def geste_en_cours(self) -> str:
        """Libellé du geste qu'une fermeture couperait, "" s'il n'y en a pas.

        Lu par la fenêtre principale avant de fermer ou de changer de serveur
        (relecture bêta lot 4, M1)."""
        return "une commande de « Mes services »" if self._handle is not None else ""

    def _stream_cmd(self, cmd: str, on_finished, input_data: str | None = None):
        # `input_data` (mot de passe sudo) ouvre le flux SANS pty : sans quoi le
        # terminal ré-afficherait le mot de passe écrit avant que sudo n'ait
        # coupé l'écho (voir core/ssh.py, trois modes de `stream`).
        handle = self._ssh.stream(cmd, input_data=input_data)
        self._handle = handle
        handle.line_received.connect(self._console.append_line)
        handle.finished.connect(
            lambda code, h=handle: self._on_stream_finished(code, h, on_finished)
        )

    def _on_stream_finished(self, code: int, handle, on_finished):
        if handle is not self._handle:
            return
        self._handle = None
        on_finished(code)

    def _stop(self):
        handle = self._handle
        if handle is not None:
            handle.stop()

    def _resume_ligne(self, titre: str, code: int):
        if code == 0:
            self._console.append_html(
                f"<span style='color:{COLORS['success_log']};'>✔ {html.escape(titre)} (code 0)</span>"
            )
        else:
            self._console.append_html(
                f"<span style='color:{COLORS['danger']};'>✖ {html.escape(titre)} (code {code})</span>"
            )

    # ------------------------------------------------- édition des services
    def _add_service(self):
        editor = ServiceEditor(self, self._container_names, autres=self._items)
        if editor.exec() == QDialog.Accepted and editor.result_service is not None:
            self._items.append(editor.result_service)
            self._save_and_refresh(select=editor.result_service)

    def _edit_service(self):
        service = self._selected()
        if service is None:
            return
        autres = [s for s in self._items if s is not service]
        editor = ServiceEditor(self, self._container_names, autres=autres, service=service)
        if editor.exec() == QDialog.Accepted and editor.result_service is not None:
            index = self._items.index(service)
            self._items[index] = editor.result_service
            self._save_and_refresh(select=editor.result_service)

    def _delete_service(self):
        service = self._selected()
        if service is None:
            return
        if not confirm_action(
            self,
            "Supprimer le service",
            f"Supprimer le service « {service.nom} » de la liste ?",
            f"# retrait de {service.id} de services.json, sur ce PC",
            danger=True,
        ):
            return
        self._items.remove(service)
        self._save_and_refresh()

    def _save_and_refresh(self, select: ServiceDef | None = None):
        try:
            enregistrer(self._path, self._items)
        except OSError as exc:
            show_error(self, "Enregistrement impossible", str(exc))
            return
        self._refresh_service_list()
        if select is not None and select in self._items:
            self._list.setCurrentRow(self._items.index(select))

    # ------------------------------------------------- état commun
    def _begin_op(self):
        self._busy = True
        self._console.set_running(True)
        self._apply_busy_to_actions()

    def _end_op(self):
        self._busy = False
        self._console.set_running(False)
        self._apply_busy_to_actions()
        if self._operation_queue:
            suivante = self._operation_queue.popleft()
            # Réserve immédiatement le créneau : un clic arrivant avant le
            # prochain tour de boucle doit rejoindre la file, pas doubler
            # l'opération déjà extraite.
            self._busy = True

            def lancer_suivante():
                self._busy = False
                if not self._ssh.is_connected():
                    return
                suivante()

            QTimer.singleShot(0, lancer_suivante)

    def _mettre_operation_en_file(self, demarrer):
        """Lance une opération, ou la conserve jusqu'à la fin de la précédente."""
        if self._busy:
            self._operation_queue.append(demarrer)
            return
        demarrer()

    def _apply_busy_to_actions(self):
        # Les actions distantes sont sérialisées par `_operation_queue` : les
        # boutons peuvent donc rester accessibles sans mélanger deux sorties
        # dans la console. Les gestes locaux sur services.json restent eux aussi
        # disponibles pendant une commande distante.
        for btn in self._action_buttons:
            btn.setEnabled(True)
        self._add_btn.setEnabled(True)
        # Modifier / Supprimer ne valent que pour un service déclaré.
        est_service = self._current_kind == "service"
        self._edit_btn.setEnabled(est_service)
        self._del_btn.setEnabled(est_service)

    def _require_connected(self) -> bool:
        if self._ssh.is_connected():
            return True
        show_error(
            self,
            "Non connecté",
            "Connectez-vous au serveur (menu Fichier → Se connecter) avant d'agir sur un service.",
        )
        return False


def _clear_layout(layout):
    """Vide un layout (widgets ET sous-layouts) en profondeur."""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()
        else:
            child = item.layout()
            if child is not None:
                _clear_layout(child)


# ============================================================================
#                              ÉDITEUR DE SERVICE
# ============================================================================
_BTN_COLS = ["Libellé", "Commande", "Danger"]


class ServiceEditor(QDialog):
    """Dialogue d'ajout / modification d'un service déclaré."""

    def __init__(self, parent, container_names, autres, service=None):
        super().__init__(parent)
        self._autres = list(autres)
        self._original = service
        self.result_service: ServiceDef | None = None
        self._routine_rows: list[_RoutineRow] = []

        self.setWindowTitle("Modifier le service" if service else "Ajouter un service")
        adapter_dialogue_ecran(self, 700, 700, largeur_min=400, hauteur_min=360)
        self._build(container_names)
        if service is not None:
            self._populate(service)

    # ------------------------------------------------------------------ UI
    def _build(self, container_names):
        outer = QVBoxLayout(self)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        layout = QVBoxLayout(content)
        layout.setSpacing(10)

        # Identité.
        form = QFormLayout()
        self._nom_edit = QLineEdit()
        form.addRow("Nom", self._nom_edit)
        self._conteneur_combo = SafeComboBox()
        self._conteneur_combo.setEditable(True)
        self._conteneur_combo.addItems(container_names)
        self._conteneur_combo.setCurrentText("")
        form.addRow("Conteneur", self._conteneur_combo)
        layout.addLayout(form)

        # Boutons.
        layout.addWidget(self._build_boutons_box())

        # Routines.
        layout.addWidget(self._build_routines_box())

        # Sauvegarde.
        layout.addWidget(self._build_sauvegarde_box())

        # Avertissement.
        warn = QLabel(
            "⚠ Ces commandes s'exécutent en root sur le serveur. Vérifiez-les avant "
            "d'enregistrer."
        )
        warn.setWordWrap(True)
        warn.setStyleSheet(
            f"background:{COLORS['bg_alt']}; color:{COLORS['danger']}; "
            f"border:1px solid {COLORS['border']}; border-radius:6px; padding:8px;"
        )
        layout.addWidget(warn)
        layout.addStretch(1)

        # Boutons OK / Annuler.
        buttons = QDialogButtonBox()
        save = buttons.addButton("Enregistrer", QDialogButtonBox.AcceptRole)
        cancel = buttons.addButton("Annuler", QDialogButtonBox.RejectRole)
        apply_button_style_to_widget(save, "success")
        apply_button_style_to_widget(cancel, "secondary")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

    def _build_boutons_box(self) -> QWidget:
        box = QGroupBox("Boutons de commandes")
        v = QVBoxLayout(box)
        self._boutons_table = QTableWidget(0, len(_BTN_COLS))
        self._boutons_table.setHorizontalHeaderLabels(_BTN_COLS)
        self._boutons_table.setStyleSheet(get_table_style())
        self._boutons_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self._boutons_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        v.addWidget(self._boutons_table)

        row = QHBoxLayout()
        add = QPushButton("Ajouter un bouton")
        apply_button_style_to_widget(add, "secondary")
        add.clicked.connect(lambda: self._add_bouton_row())
        row.addWidget(add)
        rem = QPushButton("Supprimer la ligne")
        apply_button_style_to_widget(rem, "secondary")
        rem.clicked.connect(self._remove_bouton_row)
        row.addWidget(rem)
        row.addStretch(1)
        v.addLayout(row)
        return box

    def _build_routines_box(self) -> QWidget:
        box = QGroupBox("Routines")
        v = QVBoxLayout(box)
        self._routines_holder = QVBoxLayout()
        v.addLayout(self._routines_holder)
        add = QPushButton("Ajouter une routine")
        apply_button_style_to_widget(add, "secondary")
        add.clicked.connect(lambda: self._add_routine_row())
        v.addWidget(add)
        return box

    def _build_sauvegarde_box(self) -> QWidget:
        box = QGroupBox("Recette de sauvegarde (optionnelle)")
        v = QVBoxLayout(box)
        self._sav_check = QCheckBox("Définir une recette de sauvegarde")
        self._sav_check.toggled.connect(self._toggle_sauvegarde)
        v.addWidget(self._sav_check)

        form = QFormLayout()
        self._sav_cmd = QLineEdit()
        self._sav_cmd.setPlaceholderText(
            "docker exec {conteneur} tar cf - /data | gzip > {fichier}"
        )
        form.addRow("Commande", self._sav_cmd)
        self._sav_ext = QLineEdit(".tar.gz")
        form.addRow("Extension", self._sav_ext)
        v.addLayout(form)

        hint = QLabel("La commande doit contenir {fichier} (destination gérée par l'appli).")
        hint.setStyleSheet(f"color:{COLORS['text_light']};")
        hint.setWordWrap(True)
        v.addWidget(hint)

        self._sav_widgets = (self._sav_cmd, self._sav_ext)
        self._toggle_sauvegarde(False)
        return box

    def _toggle_sauvegarde(self, checked: bool):
        for widget in self._sav_widgets:
            widget.setEnabled(checked)

    # ------------------------------------------------- lignes dynamiques
    def _add_bouton_row(self, bouton: BoutonDef | None = None):
        table = self._boutons_table
        row = table.rowCount()
        table.insertRow(row)
        table.setItem(row, 0, QTableWidgetItem(bouton.libelle if bouton else ""))
        table.setItem(row, 1, QTableWidgetItem(bouton.commande if bouton else ""))
        holder = QWidget()
        h = QHBoxLayout(holder)
        h.setContentsMargins(0, 0, 0, 0)
        h.setAlignment(Qt.AlignCenter)
        check = QCheckBox()
        check.setChecked(bool(bouton.danger) if bouton else False)
        h.addWidget(check)
        table.setCellWidget(row, 2, holder)

    def _remove_bouton_row(self):
        row = self._boutons_table.currentRow()
        if row >= 0:
            self._boutons_table.removeRow(row)

    def _add_routine_row(self, routine: RoutineDef | None = None):
        row = _RoutineRow(routine, self._remove_routine_row)
        self._routine_rows.append(row)
        self._routines_holder.addWidget(row)

    def _remove_routine_row(self, row: "_RoutineRow"):
        if row in self._routine_rows:
            self._routine_rows.remove(row)
        self._routines_holder.removeWidget(row)
        row.deleteLater()

    # ------------------------------------------------- pré-remplissage
    def _populate(self, service: ServiceDef):
        self._nom_edit.setText(service.nom)
        self._conteneur_combo.setCurrentText(service.conteneur)
        for bouton in service.boutons:
            self._add_bouton_row(bouton)
        for routine in service.routines:
            self._add_routine_row(routine)
        if service.sauvegarde is not None:
            self._sav_check.setChecked(True)
            self._sav_cmd.setText(service.sauvegarde.commande)
            self._sav_ext.setText(service.sauvegarde.extension)

    # ------------------------------------------------- lecture / validation
    def _collect(self) -> ServiceDef:
        boutons = []
        table = self._boutons_table
        for row in range(table.rowCount()):
            libelle = table.item(row, 0).text().strip() if table.item(row, 0) else ""
            commande = table.item(row, 1).text().strip() if table.item(row, 1) else ""
            holder = table.cellWidget(row, 2)
            danger = False
            if holder is not None:
                check = holder.findChild(QCheckBox)
                danger = check.isChecked() if check else False
            if libelle or commande:
                boutons.append(BoutonDef(libelle, commande, danger))

        routines = []
        for row in self._routine_rows:
            routine = row.to_routine()
            if routine is not None:
                routines.append(routine)

        sauvegarde = None
        if self._sav_check.isChecked():
            sauvegarde = SauvegardeDef(
                self._sav_cmd.text().strip(),
                self._sav_ext.text().strip() or ".tar.gz",
            )

        nom = self._nom_edit.text().strip()
        if self._original is not None:
            id_service = self._original.id
        else:
            id_service = self._unique_slug(_slug(nom))

        return ServiceDef(
            id=id_service,
            nom=nom,
            conteneur=self._conteneur_combo.currentText().strip(),
            boutons=boutons,
            routines=routines,
            sauvegarde=sauvegarde,
        )

    def _unique_slug(self, base: str) -> str:
        pris = {s.id for s in self._autres}
        if base not in pris:
            return base
        i = 2
        while f"{base}-{i}" in pris:
            i += 1
        return f"{base}-{i}"

    def _on_accept(self):
        service = self._collect()
        erreurs = valider([*self._autres, service])
        if erreurs:
            show_error(self, "Corrige les erreurs", "\n".join(f"• {e}" for e in erreurs))
            return
        self.result_service = service
        self.accept()


class _RoutineRow(QWidget):
    """Édition d'une routine : libellé + étapes (une par ligne) + étape finale."""

    def __init__(self, routine: RoutineDef | None, on_remove):
        super().__init__()
        self._on_remove = on_remove
        v = QVBoxLayout(self)
        v.setContentsMargins(6, 6, 6, 6)

        top = QHBoxLayout()
        self._libelle = QLineEdit(routine.libelle if routine else "")
        self._libelle.setPlaceholderText("Libellé de la routine")
        top.addWidget(self._libelle, 1)
        remove = QPushButton("Supprimer")
        apply_button_style_to_widget(remove, "danger")
        remove.clicked.connect(lambda: self._on_remove(self))
        top.addWidget(remove)
        v.addLayout(top)

        v.addWidget(QLabel("Étapes (une commande par ligne)"))
        self._etapes = QPlainTextEdit("\n".join(routine.etapes) if routine else "")
        self._etapes.setFixedHeight(70)
        v.addWidget(self._etapes)

        finale_row = QHBoxLayout()
        finale_row.addWidget(QLabel("Étape finale (toujours exécutée)"))
        self._finale = QLineEdit(routine.etape_finale if routine else "")
        finale_row.addWidget(self._finale, 1)
        v.addLayout(finale_row)

        line = QLabel()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background:{COLORS['border']};")
        v.addWidget(line)

    def to_routine(self) -> RoutineDef | None:
        libelle = self._libelle.text().strip()
        etapes = [e.strip() for e in self._etapes.toPlainText().splitlines() if e.strip()]
        finale = self._finale.text().strip()
        if not libelle and not etapes and not finale:
            return None  # ligne totalement vide → ignorée
        return RoutineDef(libelle, etapes, finale)


def get_page():
    """Descripteur de page pour la fenêtre principale (registre par importlib)."""
    from ui.main_window import PageDef

    return PageDef("services", "Mes services", 55, ServicesPage)
