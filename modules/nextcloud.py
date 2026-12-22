"""modules/nextcloud.py — page « Nextcloud » (brique 03).

Pilotage de Nextcloud par ses commandes `occ` exécutées dans le conteneur :
statut, mode maintenance, routine post-mise à jour, commandes courantes, champ
libre. C'est la brique qui a motivé le projet : après une mise à jour de l'image
Nextcloud, il fallait se connecter en SSH pour repasser en maintenance et lancer
`occ db:add-missing-indices` — on veut ça en un clic.

Conventions respectées (voir CLAUDE.md) :
  * réseau jamais bloquant : statut via `ssh.run_async`, sorties verbeuses via
    `ssh.stream` (signaux `line_received` / `finished` livrés dans le thread UI) ;
  * actions sensibles via `confirm_action` (commande shell exacte affichée) ;
  * styles GUSH (`COLORS`, boutons via helpers, `ToggleSwitch`, `StreamConsole`) ;
  * chaque commande passe par SshService → tracée au journal automatiquement ;
  * démontrable en `--fake` (fixtures occ_*.txt / occ_status.json).

Trois fonctions pures (sans Qt), testées par `tests/test_nextcloud.py` :
  * `build_occ_cmd`   — CONTRAT FERME, importé par la brique 04 (sauvegardes) ;
  * `parse_occ_status`— parsing tolérant du JSON de `occ status` ;
  * `post_update_steps` / `planned_execution` — séquence de la routine.

Le module expose `get_page()` : la fenêtre principale le découvre par importlib.
"""
from __future__ import annotations

import html
import json
import shlex
from dataclasses import dataclass, field

from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from common_styles import COLORS, apply_button_style_to_widget
from custom_widgets import ToggleSwitch
from ui.helpers import StreamConsole, confirm_action, show_error


# ============================================================================
#                          FONCTIONS PURES (testables)
# ============================================================================
def build_occ_cmd(config, args: list[str], conteneur: str = "") -> str:
    """Construit la commande `occ` à exécuter dans le conteneur Nextcloud.

    → `docker exec -u www-data <nextcloud_container> php occ <args…>`

    Le nom du conteneur vient de `conteneur` lorsqu'il est fourni, sinon de la
    config ; chaque argument est quoté façon POSIX (`shlex.quote`, puisque la
    commande s'exécute sur le serveur Linux),
    ce qui neutralise espaces et métacaractères. CONTRAT FERME : la brique 04
    l'importe pour passer Nextcloud en maintenance pendant les sauvegardes.
    """
    container = (conteneur or str(config.get("nextcloud_container") or "")).strip()
    quoted_args = " ".join(shlex.quote(str(a)) for a in args)
    base = f"docker exec -u www-data {shlex.quote(container)} php occ"
    return f"{base} {quoted_args}".rstrip()


def parse_occ_status(output: str) -> dict:
    """Parse la sortie de `occ status --output=json` de façon tolérante.

    `occ` peut afficher des avertissements AVANT le JSON (ex. « Nextcloud or one
    of the apps require upgrade… »). On cherche donc le premier `{` et on décode
    à partir de là (`raw_decode` ignore un éventuel bruit après l'objet).

    Retourne un dict : `installed` (bool|None), `version` (str), `maintenance`
    (bool|None). Les champs valent None si le statut est illisible.
    """
    inconnu = {"installed": None, "version": "", "maintenance": None}
    if not output:
        return dict(inconnu)
    brace = output.find("{")
    if brace == -1:
        return dict(inconnu)
    try:
        data, _ = json.JSONDecoder().raw_decode(output[brace:])
    except (json.JSONDecodeError, ValueError):
        return dict(inconnu)
    if not isinstance(data, dict):
        return dict(inconnu)
    return {
        "installed": bool(data["installed"]) if "installed" in data else None,
        "version": str(data.get("versionstring") or data.get("version") or ""),
        "maintenance": bool(data["maintenance"]) if "maintenance" in data else None,
    }


@dataclass
class OccStep:
    """Une étape de la routine post-mise à jour.

    `always=True` marque une étape « finally » : tentée même si une étape
    précédente a échoué (c'est le cas de la sortie de maintenance, pour ne
    jamais laisser Nextcloud coupé).
    """

    label: str
    args: list[str] = field(default_factory=list)
    always: bool = False


def post_update_steps() -> list[OccStep]:
    """Séquence de la routine post-mise à jour, dans l'ordre d'exécution."""
    return [
        OccStep("Passage en mode maintenance", ["maintenance:mode", "--on"]),
        OccStep("Ajout des index manquants", ["db:add-missing-indices"]),
        OccStep("Sortie du mode maintenance", ["maintenance:mode", "--off"], always=True),
    ]


def planned_execution(steps: list[OccStep], fail_at: int | None) -> list[str]:
    """Étapes réellement exécutées si l'étape d'indice `fail_at` échoue.

    `fail_at=None` → aucune n'échoue, toutes s'exécutent. Sinon : toutes les
    étapes jusqu'à `fail_at` inclus, puis on saute les suivantes SAUF celles
    marquées `always` (la sortie de maintenance reste tentée). Fonction pure :
    c'est elle qui verrouille la garantie « maintenance off toujours tenté ».
    """
    executed: list[str] = []
    failed = False
    for i, step in enumerate(steps):
        if not failed:
            executed.append(step.label)
            if fail_at is not None and i == fail_at:
                failed = True
        elif step.always:
            executed.append(step.label)
    return executed


# ============================================================================
#                                  PAGE
# ============================================================================
_AIDE = (
    "Flux conseillé : mettre à jour l'image Nextcloud via la page « Mises à jour » "
    "(ou Dockge), puis lancer ici la routine post-mise à jour.\n"
    "Elle passe en maintenance, ajoute les index manquants, puis ressort de "
    "maintenance — l'opération qu'on faisait à la main en SSH."
)


class NextcloudPage(QWidget):
    """Panneau Nextcloud : statut, maintenance, routine, commandes occ."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._config = services.config
        # La vue Applications peut détecter une instance dont le nom diffère
        # du réglage global. Dans ce cas toutes les commandes de CETTE page
        # doivent suivre le conteneur effectivement sélectionné.
        self._conteneur = ""
        self._conteneur_operation = ""
        self._generation_statut = 0
        self._busy = False                 # une opération occ est-elle en cours ?
        self._handle = None                # StreamHandle du flux courant (None sinon)

        # État de la routine séquentielle (voir _run_routine_step).
        self._routine: list[OccStep] = []
        self._routine_i = 0
        self._routine_results: dict[str, int] = {}
        self._routine_failed = False

        self._build()
        self._ssh.state_changed.connect(self._on_ssh_state)

    def set_container(self, conteneur: str):
        """Cible explicitement une instance détectée par la vue Applications."""
        nouveau = (conteneur or "").strip()
        if nouveau == self._conteneur:
            return
        self._conteneur = nouveau
        self._generation_statut += 1
        if self.isVisible() and self._ssh.is_connected():
            self.refresh_status()

    def _occ_cmd(self, args: list[str], conteneur: str = "") -> str:
        return build_occ_cmd(self._config, args, conteneur or self._conteneur)

    # ------------------------------------------------------------------ UI
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 8, 20, 16)
        layout.setSpacing(12)

        entete = QHBoxLayout()
        entete.addStretch(1)
        # Lien vers la fiche d'usage (brique 25) — seulement si la page existe.
        if self._services.page_exists("installation"):
            guide = QPushButton("Guide : premiers pas dans Nextcloud")
            apply_button_style_to_widget(guide, "secondary")
            guide.clicked.connect(
                lambda: self._services.open_page(
                    "installation", parcours_id="usage_nextcloud"
                )
            )
            entete.addWidget(guide)
        layout.addLayout(entete)

        # Bandeau d'aide.
        aide = QLabel(_AIDE)
        aide.setWordWrap(True)
        aide.setStyleSheet(
            f"background:{COLORS['bg_alt']}; color:{COLORS['text_secondary']}; "
            f"border:1px solid {COLORS['border']}; border-radius:6px; padding:8px;"
        )
        layout.addWidget(aide)

        # Le reste défile : sur un petit écran, la page (surtout une fois montée
        # comme onglet de « App' », brique 38) ne doit pas forcer la fenêtre à
        # dépasser la hauteur de l'écran (constaté le 20/08/2026 — même remède
        # que postgres.py/services.py/backups.py/planificateur.py).
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        corps_widget = QWidget()
        corps = QVBoxLayout(corps_widget)
        corps.setContentsMargins(0, 0, 0, 0)
        corps.setSpacing(12)
        scroll.setWidget(corps_widget)
        layout.addWidget(scroll, 1)

        corps.addWidget(self._build_status_card())
        corps.addWidget(self._build_actions_row())

        # Console partagée (routine, commandes courantes, champ libre).
        self._console = StreamConsole()
        self._console.stop_requested.connect(self._stop)
        corps.addWidget(self._console, 1)

        corps.addWidget(self._build_free_row())

        self._update_enabled()

    def _build_status_card(self) -> QWidget:
        card = QFrame()
        card.setStyleSheet(
            f"QFrame {{ background:{COLORS['card_bg']}; border:1px solid "
            f"{COLORS['border']}; border-radius:8px; }}"
        )
        grid = QGridLayout(card)
        grid.setContentsMargins(16, 12, 16, 12)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)

        def caption(text: str) -> QLabel:
            lab = QLabel(text)
            lab.setStyleSheet(f"color:{COLORS['text_secondary']}; border:none;")
            return lab

        grid.addWidget(caption("Version"), 0, 0)
        self._version_label = QLabel("—")
        self._version_label.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-weight:600; border:none;"
        )
        grid.addWidget(self._version_label, 0, 1)

        grid.addWidget(caption("Installé"), 1, 0)
        self._installed_label = QLabel("—")
        self._installed_label.setStyleSheet(
            f"color:{COLORS['text_primary']}; border:none;"
        )
        grid.addWidget(self._installed_label, 1, 1)

        grid.addWidget(caption("Mode maintenance"), 2, 0)
        maint_row = QHBoxLayout()
        self._maint_toggle = ToggleSwitch(checked=False)
        self._maint_toggle.toggled.connect(self._on_maintenance_toggled)
        maint_row.addWidget(self._maint_toggle)
        self._maint_label = QLabel("inconnu")
        self._maint_label.setStyleSheet(f"color:{COLORS['text_secondary']}; border:none;")
        maint_row.addWidget(self._maint_label)
        maint_row.addStretch(1)
        grid.addLayout(maint_row, 2, 1)

        grid.addItem(_h_spacer(), 0, 2)

        self._reload_btn = QPushButton("Rafraîchir")
        apply_button_style_to_widget(self._reload_btn, "reload")
        self._reload_btn.clicked.connect(self.refresh_status)
        grid.addWidget(self._reload_btn, 0, 3, 3, 1)

        return card

    def _build_actions_row(self) -> QWidget:
        holder = QWidget()
        outer = QVBoxLayout(holder)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)

        # Bouton principal : routine post-mise à jour.
        self._routine_btn = QPushButton("Routine post-mise à jour")
        apply_button_style_to_widget(self._routine_btn, "primary")
        self._routine_btn.clicked.connect(self._run_post_update)
        outer.addWidget(self._routine_btn)

        # Commandes courantes. Grille 2 colonnes (et non une rangée) : 4 boutons
        # alignés sur une seule ligne imposaient ~1300 px de largeur minimale à
        # toute la page — bien au-delà d'un écran de portable (constaté le
        # 17/08/2026, même famille de bug que l'Accueil/Installation/Apps).
        grid = QGridLayout()
        grid.setSpacing(8)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        self._indices_btn = QPushButton("Ajouter les index manquants")
        apply_button_style_to_widget(self._indices_btn, "secondary")
        self._indices_btn.clicked.connect(
            lambda: self._run_single(
                ["db:add-missing-indices"], "Ajouter les index manquants"
            )
        )
        grid.addWidget(self._indices_btn, 0, 0)

        self._scan_btn = QPushButton("Scanner les fichiers")
        apply_button_style_to_widget(self._scan_btn, "secondary")
        self._scan_btn.clicked.connect(
            lambda: self._run_single(
                ["files:scan", "--all"],
                "Scanner tous les fichiers",
                warn="Réindexe TOUS les fichiers de TOUS les utilisateurs. "
                "L'opération peut être longue.",
            )
        )
        grid.addWidget(self._scan_btn, 0, 1)

        self._upgrade_btn = QPushButton("Mettre à niveau (upgrade)")
        apply_button_style_to_widget(self._upgrade_btn, "warning")
        self._upgrade_btn.clicked.connect(
            lambda: self._run_single(
                ["upgrade"],
                "Mettre Nextcloud à niveau",
                warn="À lancer seulement après une montée de version de l'image "
                "Nextcloud. Applique les migrations de base de données.",
            )
        )
        grid.addWidget(self._upgrade_btn, 1, 0)

        self._appupdate_btn = QPushButton("Mettre à jour les applis")
        apply_button_style_to_widget(self._appupdate_btn, "secondary")
        self._appupdate_btn.clicked.connect(
            lambda: self._run_single(
                ["app:update", "--all"], "Mettre à jour toutes les applis"
            )
        )
        grid.addWidget(self._appupdate_btn, 1, 1)

        outer.addLayout(grid)
        return holder

    def _build_free_row(self) -> QWidget:
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        row.addWidget(QLabel("occ"))
        self._free_edit = QLineEdit()
        self._free_edit.setPlaceholderText("ex. : config:list system")
        self._free_edit.returnPressed.connect(self._run_free)
        row.addWidget(self._free_edit, 1)

        self._free_btn = QPushButton("Exécuter")
        apply_button_style_to_widget(self._free_btn, "primary")
        self._free_btn.clicked.connect(self._run_free)
        row.addWidget(self._free_btn)
        return holder

    # ------------------------------------------------- cycle de vie de la page
    def showEvent(self, event):
        super().showEvent(event)
        self.refresh_status()

    def _on_ssh_state(self, state: str):
        if state == "connecté":
            self.refresh_status()

    # ------------------------------------------------------------ statut
    def refresh_status(self):
        """Recharge la carte statut (async, non bloquant). Ignoré si déconnecté."""
        if not self._ssh.is_connected():
            return
        cmd = self._occ_cmd(["status", "--output=json"])
        self._generation_statut += 1
        generation = self._generation_statut
        self._ssh.run_async(
            cmd, lambda result, g=generation: self._on_status(result, g)
        )

    def _on_status(self, result, generation=None):
        if generation is not None and generation != self._generation_statut:
            return
        if result.exit_code != 0:
            self._version_label.setText("indisponible")
            self._maint_label.setText("inconnu")
            self._set_toggle_silently(False, enabled=False)
            return
        status = parse_occ_status(result.stdout)
        self._version_label.setText(status["version"] or "inconnue")
        installed = status["installed"]
        self._installed_label.setText(
            "oui" if installed else ("non" if installed is not None else "—")
        )
        maintenance = status["maintenance"]
        if maintenance is None:
            self._maint_label.setText("inconnu")
            self._set_toggle_silently(False, enabled=False)
        else:
            self._maint_label.setText("activé" if maintenance else "désactivé")
            self._set_toggle_silently(maintenance, enabled=not self._busy)

    def _set_toggle_silently(self, checked: bool, enabled: bool):
        """Aligne le toggle sur l'état serveur sans déclencher de confirmation."""
        self._maint_toggle.blockSignals(True)
        self._maint_toggle.setChecked(checked)
        self._maint_toggle.blockSignals(False)
        self._maint_toggle.setEnabled(enabled)

    def _on_maintenance_toggled(self, checked: bool):
        """Bascule utilisateur du toggle → confirmation → occ maintenance:mode."""
        want_on = bool(checked)
        args = ["maintenance:mode", "--on" if want_on else "--off"]
        cmd = self._occ_cmd(args)
        action = "activer" if want_on else "désactiver"
        if not confirm_action(
            self,
            "Mode maintenance",
            f"Voulez-vous {action} le mode maintenance de Nextcloud ?",
            cmd,
            danger=want_on,
        ):
            # Annulé : on remet le toggle dans son état précédent, sans réémettre.
            self._set_toggle_silently(not want_on, enabled=True)
            return

        self._maint_toggle.setEnabled(False)

        def on_done(result):
            if result.exit_code != 0:
                show_error(
                    self,
                    "Échec du mode maintenance",
                    result.stderr.strip() or f"Code de retour {result.exit_code}.",
                )
            self.refresh_status()

        self._ssh.run_async(cmd, on_done)

    # ------------------------------------------------- routine post-MAJ
    def _run_post_update(self):
        if self._busy or not self._require_connected():
            return
        steps = post_update_steps()
        apercu = "\n".join(self._occ_cmd(s.args) for s in steps)
        if not confirm_action(
            self,
            "Routine post-mise à jour",
            "Lancer la routine : maintenance ON → ajout des index → maintenance OFF ?",
            apercu,
        ):
            return

        self._routine = steps
        self._routine_i = 0
        self._routine_results = {}
        self._routine_failed = False

        self._console.clear()
        self._console.append_line("== Routine post-mise à jour ==")
        self._begin_op()
        self._run_routine_step()

    def _run_routine_step(self):
        steps = self._routine
        # Sauter les étapes déjà dépassées / non-« always » après un échec.
        while self._routine_i < len(steps):
            step = steps[self._routine_i]
            if self._routine_failed and not step.always:
                self._routine_results.setdefault(step.label, None)  # ignorée
                self._routine_i += 1
                continue
            break
        if self._routine_i >= len(steps):
            self._finish_routine()
            return

        step = steps[self._routine_i]
        self._console.append_line("")
        self._console.append_line(f"▶ {step.label}")
        # Une routine commencée sur A doit se terminer sur A, même si
        # l'utilisateur sélectionne une autre application pendant son exécution.
        cmd = self._occ_cmd(step.args, self._conteneur_operation)
        self._stream_cmd(cmd, self._on_routine_step_done)

    def _on_routine_step_done(self, code: int):
        step = self._routine[self._routine_i]
        self._routine_results[step.label] = code
        if code != 0 and not step.always:
            self._routine_failed = True
        self._routine_i += 1
        self._run_routine_step()

    def _finish_routine(self):
        self._console.append_line("")
        self._console.append_html("<b>Résumé</b>")
        echec = False
        for step in self._routine:
            code = self._routine_results.get(step.label)
            if code is None:
                self._console.append_html(
                    f"<span style='color:{COLORS['text_secondary']};'>— {html.escape(step.label)} (ignorée)</span>"
                )
            elif code == 0:
                self._console.append_html(
                    f"<span style='color:{COLORS['success_log']};'>✔ {html.escape(step.label)}</span>"
                )
            else:
                echec = True
                self._console.append_html(
                    f"<span style='color:{COLORS['danger']};'>✖ {html.escape(step.label)} (code {code})</span>"
                )
        self._end_op()
        self.refresh_status()
        if echec:
            show_error(
                self,
                "Routine post-mise à jour",
                "Une étape a échoué (voir le résumé et le journal). La sortie de "
                "maintenance a tout de même été tentée.",
            )

    # ------------------------------------------------- commandes courantes
    def _run_single(self, args: list[str], titre: str, warn: str | None = None):
        if self._busy or not self._require_connected():
            return
        cmd = self._occ_cmd(args)
        description = warn or f"Exécuter « occ {' '.join(args)} » ?"
        danger = args[:1] == ["upgrade"]
        if not confirm_action(self, titre, description, cmd, danger=danger):
            return
        self._console.clear()
        self._console.append_line(f"▶ {titre}")
        self._begin_op()
        self._stream_cmd(cmd, lambda code: self._on_single_done(code, titre))

    def _run_free(self):
        if self._busy or not self._require_connected():
            return
        saisie = self._free_edit.text().strip()
        if not saisie:
            return
        try:
            args = shlex.split(saisie)
        except ValueError as exc:
            show_error(self, "Commande occ invalide", str(exc))
            return
        if not args:
            return
        cmd = self._occ_cmd(args)
        if not confirm_action(
            self, "Commande occ libre", f"Exécuter « occ {saisie} » ?", cmd
        ):
            return
        self._console.clear()
        self._console.append_line(f"▶ occ {saisie}")
        self._begin_op()
        self._stream_cmd(cmd, lambda code: self._on_single_done(code, f"occ {saisie}"))

    def _on_single_done(self, code: int, titre: str):
        if code == 0:
            self._console.append_html(
                f"<span style='color:{COLORS['success_log']};'>✔ {html.escape(titre)} (code 0)</span>"
            )
        else:
            self._console.append_html(
                f"<span style='color:{COLORS['danger']};'>✖ {html.escape(titre)} (code {code})</span>"
            )
            show_error(
                self,
                "Échec de la commande",
                f"« {titre} » s'est terminée avec le code {code} (voir le journal).",
            )
        self._end_op()
        self.refresh_status()

    # ------------------------------------------------- primitives de flux
    def geste_en_cours(self) -> str:
        """Libellé du geste qu'une fermeture couperait, "" s'il n'y en a pas.

        Lu par la fenêtre principale avant de fermer ou de changer de serveur
        (relecture bêta lot 4, M1)."""
        return "une commande Nextcloud" if self._handle is not None else ""

    def _stream_cmd(self, cmd: str, on_finished):
        """Streame `cmd` dans la console ; appelle `on_finished(code)` à la fin."""
        handle = self._ssh.stream(cmd)
        self._handle = handle
        handle.line_received.connect(self._console.append_line)
        handle.finished.connect(
            lambda code, h=handle: self._on_stream_finished(code, h, on_finished)
        )

    def _on_stream_finished(self, code: int, handle, on_finished):
        # Ignore la fin d'un flux déjà remplacé (sécurité).
        if handle is not self._handle:
            return
        self._handle = None
        on_finished(code)

    def _stop(self):
        handle = self._handle
        if handle is not None:
            handle.stop()

    def _begin_op(self):
        self._busy = True
        self._conteneur_operation = self._conteneur
        self._console.set_running(True)
        self._update_enabled()

    def _end_op(self):
        self._busy = False
        self._conteneur_operation = ""
        self._console.set_running(False)
        self._update_enabled()

    def _require_connected(self) -> bool:
        if self._ssh.is_connected():
            return True
        show_error(
            self,
            "Non connecté",
            "Connectez-vous au serveur (menu Fichier → Se connecter) avant d'agir sur Nextcloud.",
        )
        return False

    def _update_enabled(self):
        busy = self._busy
        for btn in (
            self._routine_btn,
            self._indices_btn,
            self._scan_btn,
            self._upgrade_btn,
            self._appupdate_btn,
            self._free_btn,
        ):
            btn.setEnabled(not busy)
        self._free_edit.setEnabled(not busy)
        # Le toggle reste piloté par le statut : désactivé tant qu'une op tourne.
        if busy:
            self._maint_toggle.setEnabled(False)


def _h_spacer():
    from PySide6.QtWidgets import QSpacerItem, QSizePolicy

    return QSpacerItem(20, 0, QSizePolicy.Expanding, QSizePolicy.Minimum)


def get_page():
    """Descripteur de page pour la fenêtre principale (registre par importlib)."""
    from ui.main_window import PageDef

    return PageDef("nextcloud", "Nextcloud", 30, NextcloudPage)
