"""Page de consultation des journaux Docker et du service SSH.

La lecture reste toujours asynchrone. Les lignes reçues sont regroupées avant
d'être rendues afin qu'un conteneur très bavard ne monopolise pas l'interface.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
import posixpath
import re
import shlex

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from common_styles import COLORS, apply_button_style_to_widget, apply_title_style_to_label
from core.docker_api import parse_docker_ps
from custom_widgets import SafeComboBox
from ui.helpers import FlowLayout, StreamConsole

_CMD_PS = "docker ps -a --no-trunc --format '{{json .}}'"
_TAILS = ["200", "1000", "5000"]
_SOURCE_DOCKER = "Conteneur Docker"
_SOURCE_STACK = "Application Docker (stack)"
_SOURCE_SSH = "Service SSH (connexions)"
_PERIODES = {
    "Toutes les lignes demandées": None,
    "5 dernières minutes": "5m",
    "Dernière heure": "1h",
    "Dernières 24 heures": "24h",
    "7 derniers jours": "168h",
}
_JOURNAL_SINCE = {
    "5m": "5 minutes ago", "1h": "1 hour ago",
    "24h": "24 hours ago", "168h": "7 days ago",
}

# CSI, OSC et autres séquences ESC courantes. Les contrôles restants sont
# retirés séparément, en conservant la tabulation qui est utile dans les logs.
_ANSI_RE = re.compile(
    r"(?:\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[P^_].*?\x1b\\|"
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-_])"
)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_MAX_PENDING_LINES = 5000
_RENDER_INTERVAL_MS = 75
_STACK_PREFIX_RE = re.compile(r"^\s*([^|]{1,100}?)\s+\|\s?(.*)$")
_PREFIX_COLORS = (
    COLORS["primary"], COLORS["success_log"], COLORS["accent_alt"],
    COLORS["warning"], COLORS["info"], COLORS["danger"],
)


def build_logs_command(
    name: str, tail: int, timestamps: bool,
    since: str | None = None, follow: bool = True,
) -> str:
    """Construit une commande ``docker logs`` sûre pour le shell distant."""
    tail = int(tail)
    if tail < 0:
        raise ValueError("tail doit être positif")
    parts = ["docker", "logs", "--tail", str(tail)]
    if timestamps:
        parts.append("--timestamps")
    if since:
        parts.extend(["--since", shlex.quote(since)])
    if follow:
        parts.append("-f")
    parts.append(shlex.quote(name))
    return " ".join(parts)


def build_ssh_logs_command(
    tail: int, since: str | None = None, follow: bool = True,
) -> str:
    """Construit la lecture du journal OpenSSH pour Debian et les autres Linux."""
    tail = int(tail)
    if tail < 0:
        raise ValueError("tail doit être positif")
    parts = [
        "journalctl", "--no-pager", "--output=short-iso",
        "--unit=ssh.service", "--unit=sshd.service", "--lines", str(tail),
    ]
    if since:
        parts.extend(["--since", shlex.quote(_JOURNAL_SINCE.get(since, since))])
    if follow:
        parts.append("-f")
    return " ".join(parts)


def build_stack_logs_command(
    stack: str,
    compose_files: list[str],
    compose_dir: str,
    tail: int,
    timestamps: bool,
    since: str | None = None,
    follow: bool = True,
) -> str:
    """Construit ``docker compose logs`` avec le contexte exact de la stack."""
    tail = int(tail)
    if tail < 0:
        raise ValueError("tail doit être positif")
    parts = ["docker", "compose", "--project-name", shlex.quote(stack)]
    if compose_dir:
        parts.extend(["--project-directory", shlex.quote(compose_dir)])
    for compose_file in compose_files:
        compose_file = compose_file.strip()
        if compose_file:
            if compose_dir and not compose_file.startswith("/"):
                compose_file = posixpath.join(compose_dir, compose_file)
            parts.extend(["-f", shlex.quote(compose_file)])
    parts.extend(["logs", "--no-color", "--tail", str(tail)])
    if timestamps:
        parts.append("--timestamps")
    if since:
        parts.extend(["--since", shlex.quote(since)])
    if follow:
        parts.append("--follow")
    return " ".join(parts)


def strip_ansi(text: str) -> str:
    """Retire les séquences terminal et contrôles invisibles d'une ligne."""
    return _CONTROL_RE.sub("", _ANSI_RE.sub("", text))


# Horodatage ISO 8601 placé en tête de ligne par le serveur :
#   * `docker logs --timestamps` → « 2026-12-06T00:11:59.123456789Z message »
#     (UTC, nanosecondes) ;
#   * `docker compose logs --timestamps` → même chose, mais après le préfixe
#     « service-1  | » ;
#   * `journalctl --output=short-iso` → « 2026-12-06T01:11:59+0100 hôte … »
#     (heure du serveur, décalage sans deux-points).
# Le préfixe compose est facultatif ; le décalage aussi (sans lui, on ne sait
# pas de quel fuseau il s'agit : on affiche l'heure telle quelle).
_HORODATAGE_RE = re.compile(
    r"^(?P<prefixe>[^|]{1,100}?\s+\|\s?)?"
    r"(?P<date>\d{4}-\d{2}-\d{2})[T ](?P<heure>\d{2}:\d{2}:\d{2})"
    r"(?:[.,]\d+)?(?P<fuseau>Z|[+-]\d{2}:?\d{2})?(?:\s|$)"
)


def horodater_ligne(ligne: str) -> str:
    """Réécrit l'horodatage ISO de tête en « JJ/MM/AAAA HH:MM:SS », heure de ce PC.

    Sans cette réécriture, la page affichait soit rien (Docker n'ajoute l'heure
    qu'avec `--timestamps`), soit un horodatage UTC en nanosecondes peu lisible.
    Une ligne sans horodatage reconnu est rendue telle quelle."""
    m = _HORODATAGE_RE.match(ligne)
    if not m:
        return ligne
    try:
        instant = datetime.strptime(f"{m['date']} {m['heure']}", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return ligne
    fuseau = m["fuseau"]
    if fuseau:
        if fuseau == "Z":
            decalage = timedelta(0)
        else:
            chiffres = fuseau[1:].replace(":", "")
            decalage = timedelta(hours=int(chiffres[:2]), minutes=int(chiffres[2:]))
            if fuseau[0] == "-":
                decalage = -decalage
        # Conversion vers le fuseau de ce PC (Europe/Paris), comme ailleurs
        # dans l'appli : l'heure ne dépend plus du réglage du serveur.
        instant = instant.replace(tzinfo=timezone(decalage)).astimezone()
    texte = f"{instant:%d/%m/%Y %H:%M:%S} {ligne[m.end():]}".rstrip()
    return f"{m['prefixe'] or ''}{texte}"


class LogsPage(QWidget):
    """Journaux Docker/SSH, en historique ou en suivi direct."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._handle = None
        self._pending_follow: str | None = None
        self._pending_stack: str | None = None
        self._autostart_stack = False
        self._containers = []
        self._stacks: dict[str, list] = {}
        self._refresh_generation = 0
        self._stop_requested = False
        self._active_follow = False
        self._active_stack = False
        self._prefix_colors: dict[str, str] = {}
        # Réécriture de l'horodatage de tête au format JJ/MM/AAAA HH:MM:SS,
        # fixée au lancement de chaque lecture (voir horodater_ligne).
        self._horodater = False
        self._paused = False
        self._pending_lines: deque[str] = deque(maxlen=_MAX_PENDING_LINES)
        self._dropped_lines = 0

        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(_RENDER_INTERVAL_MS)
        self._render_timer.timeout.connect(self._flush_lines)

        self._build()
        self._ssh.state_changed.connect(self._on_ssh_state)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._stop)

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 8, 20, 16)
        layout.setSpacing(10)
        title = QLabel("Logs")
        apply_title_style_to_label(title, "main")
        layout.addWidget(title)

        source_box = QWidget()
        source_row = FlowLayout(source_box, marge=0, espacement=8)
        source_row.addWidget(QLabel("Source"))
        self._source_combo = SafeComboBox()
        self._source_combo.addItems([_SOURCE_DOCKER, _SOURCE_STACK, _SOURCE_SSH])
        self._source_combo.activated.connect(self._on_source_changed)
        source_row.addWidget(self._source_combo)
        self._container_label = QLabel("Conteneur")
        source_row.addWidget(self._container_label)
        self._container_combo = SafeComboBox()
        self._container_combo.setMinimumWidth(220)
        self._container_combo.activated.connect(self._on_container_changed)
        source_row.addWidget(self._container_combo)
        self._stack_combo = SafeComboBox()
        self._stack_combo.setMinimumWidth(220)
        self._stack_combo.setVisible(False)
        self._stack_combo.activated.connect(self._on_container_changed)
        source_row.addWidget(self._stack_combo)
        layout.addWidget(source_box)

        options_box = QWidget()
        options = FlowLayout(options_box, marge=0, espacement=8)
        options.addWidget(QLabel("Lignes initiales"))
        self._tail_combo = SafeComboBox()
        self._tail_combo.addItems(_TAILS)
        self._tail_combo.setCurrentText("1000")
        options.addWidget(self._tail_combo)
        options.addWidget(QLabel("Période"))
        self._period_combo = SafeComboBox()
        self._period_combo.addItems(list(_PERIODES))
        options.addWidget(self._period_combo)
        # Coché d'office : sans `--timestamps`, Docker ne met aucune heure
        # sur les lignes (seule l'application peut en écrire une, à sa façon).
        self._ts_check = QCheckBox("Date et heure")
        self._ts_check.setChecked(True)
        options.addWidget(self._ts_check)
        self._follow_check = QCheckBox("Suivre en direct")
        self._follow_check.setChecked(True)
        options.addWidget(self._follow_check)
        self._follow_btn = QPushButton("Afficher")
        apply_button_style_to_widget(self._follow_btn, "success")
        self._follow_btn.clicked.connect(self._start)
        options.addWidget(self._follow_btn)
        layout.addWidget(options_box)

        # Commandes de lecture regroupées (Stop, Pause, défilement) : Stop
        # passait seul sur sa ligne dès que la rangée d'options débordait.
        display_box = QWidget()
        display = FlowLayout(display_box, marge=0, espacement=8)
        self._stop_btn = QPushButton("Stop")
        apply_button_style_to_widget(self._stop_btn, "secondary")
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self._stop)
        display.addWidget(self._stop_btn)
        self._pause_btn = QPushButton("Pause affichage")
        apply_button_style_to_widget(self._pause_btn, "secondary")
        self._pause_btn.setCheckable(True)
        self._pause_btn.setEnabled(False)
        self._pause_btn.toggled.connect(self._set_paused)
        display.addWidget(self._pause_btn)
        self._autoscroll_check = QCheckBox("Défilement automatique")
        self._autoscroll_check.setChecked(True)
        display.addWidget(self._autoscroll_check)
        self._pending_label = QLabel("")
        display.addWidget(self._pending_label)
        layout.addWidget(display_box)

        self._console = StreamConsole()
        self._console.set_stop_visible(False)
        layout.addWidget(self._console, 1)
        self._set_connected(self._ssh.is_connected())

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_containers()

    def _on_ssh_state(self, state: str):
        connected = state == "connecté"
        self._set_connected(connected)
        if connected:
            self._refresh_containers()
            return
        self._refresh_generation += 1
        if self._handle is not None:
            self._stop_requested = False
            self._handle.stop()
        if state == "connexion":
            self._console.append_line("— connexion au serveur… —")
        elif state.startswith("erreur:"):
            self._console.append_line(f"— {state} —")
        else:
            self._console.append_line("— connexion au serveur perdue —")

    def _set_connected(self, connected: bool):
        self._follow_btn.setEnabled(connected)
        if not connected:
            self._stop_btn.setEnabled(False)

    def _refresh_containers(self):
        if not self._ssh.is_connected():
            return
        self._refresh_generation += 1
        generation = self._refresh_generation
        self._ssh.run_async(_CMD_PS, lambda result, g=generation: self._on_ps(result, g))

    def _on_ps(self, result, generation: int):
        if generation != self._refresh_generation or not self._ssh.is_connected():
            return
        if result.exit_code != 0:
            if self._handle is None:
                detail = (result.stderr or "erreur inconnue").strip()
                self._console.append_line(f"— impossible de charger les conteneurs : {detail} —")
            return
        self._containers = parse_docker_ps(result.stdout)
        names = [c.name for c in self._containers if c.name]
        self._stacks = {}
        for container in self._containers:
            if container.stack:
                self._stacks.setdefault(container.stack, []).append(container)
        self._populate_containers(names)
        self._populate_stacks(list(self._stacks))
        if not names and self._handle is None:
            self._console.append_line("— aucun conteneur Docker trouvé —")
        if self._autostart_stack and self._source_combo.currentText() == _SOURCE_STACK:
            self._autostart_stack = False
            if self._pending_stack in self._stacks:
                self._start()
            else:
                self._console.append_line("— la stack demandée n’existe plus —")
                self._pending_stack = None

    def _populate_containers(self, names: list[str]):
        current = self._container_combo.currentText()
        target = self._pending_follow or current
        names = list(dict.fromkeys(names))
        if target and target not in names:
            names.insert(0, target)
        self._container_combo.blockSignals(True)
        self._container_combo.clear()
        self._container_combo.addItems(names)
        if target:
            index = self._container_combo.findText(target)
            if index >= 0:
                self._container_combo.setCurrentIndex(index)
        self._container_combo.blockSignals(False)

    def _populate_stacks(self, names: list[str]):
        current = self._stack_combo.currentText()
        target = self._pending_stack or current
        names = sorted(set(names), key=str.casefold)
        if target and target not in names:
            names.insert(0, target)
        self._stack_combo.blockSignals(True)
        self._stack_combo.clear()
        self._stack_combo.addItems(names)
        if target:
            self._stack_combo.setCurrentText(target)
        self._stack_combo.blockSignals(False)

    def _on_source_changed(self, _index: int):
        self._stop()
        docker = self._source_combo.currentText() == _SOURCE_DOCKER
        stack = self._source_combo.currentText() == _SOURCE_STACK
        if not stack:
            self._autostart_stack = False
        self._container_label.setVisible(docker or stack)
        self._container_label.setText("Conteneur" if docker else "Application / stack")
        self._container_combo.setVisible(docker)
        self._stack_combo.setVisible(stack)
        self._ts_check.setVisible(docker or stack)
        if docker or stack:
            self._refresh_containers()

    def _on_container_changed(self, _index: int):
        self._stop()

    def set_params(
        self, container: str | None = None, stack: str | None = None, **_ignored
    ):
        if stack:
            self._source_combo.setCurrentText(_SOURCE_STACK)
            self._on_source_changed(0)
            self._pending_stack = stack
            if self._stack_combo.findText(stack) < 0:
                self._stack_combo.addItem(stack)
            self._stack_combo.setCurrentText(stack)
            self._autostart_stack = True
            self._refresh_containers()
            return
        if not container:
            return
        self._source_combo.setCurrentText(_SOURCE_DOCKER)
        self._on_source_changed(0)
        self._pending_follow = container
        if self._container_combo.findText(container) < 0:
            self._container_combo.addItem(container)
        self._container_combo.setCurrentText(container)
        self._refresh_containers()
        self._start()

    def _start(self):
        docker = self._source_combo.currentText() == _SOURCE_DOCKER
        stack_mode = self._source_combo.currentText() == _SOURCE_STACK
        name = self._container_combo.currentText().strip()
        stack_name = self._stack_combo.currentText().strip()
        if docker and not name:
            self._console.append_line("— choisissez un conteneur —")
            return
        if stack_mode and not stack_name:
            self._console.append_line("— choisissez une application / stack —")
            return
        if not self._ssh.is_connected():
            self._console.append_line("— non connecté au serveur —")
            return
        self._stop()
        self._reset_display()
        self._pending_follow = None
        self._pending_stack = None
        self._stop_requested = False
        tail = int(self._tail_combo.currentText())
        since = _PERIODES[self._period_combo.currentText()]
        follow = self._follow_check.isChecked()
        self._active_follow = follow
        self._active_stack = stack_mode
        self._prefix_colors.clear()
        # journalctl donne toujours l'heure (`short-iso`) : on la reformate
        # dans tous les cas ; pour Docker, seulement si l'option est cochée.
        self._horodater = self._ts_check.isChecked() or not (docker or stack_mode)
        if docker:
            cmd = build_logs_command(name, tail, self._ts_check.isChecked(), since, follow)
        elif stack_mode:
            members = self._stacks.get(stack_name, [])
            sample = members[0] if members else None
            compose_files = sample.compose_file.split(",") if sample else []
            compose_dir = sample.compose_dir if sample else ""
            cmd = build_stack_logs_command(
                stack_name, compose_files, compose_dir, tail,
                self._ts_check.isChecked(), since, follow,
            )
        else:
            cmd = build_ssh_logs_command(tail, since, follow)
        handle = self._ssh.stream(cmd)
        self._handle = handle
        handle.line_received.connect(self._on_line)
        handle.finished.connect(lambda code, h=handle: self._on_finished(code, h))
        self._console.set_running(True)
        self._stop_btn.setEnabled(True)
        self._pause_btn.setEnabled(True)

    def _reset_display(self):
        self._render_timer.stop()
        self._pending_lines.clear()
        self._dropped_lines = 0
        self._pending_label.clear()
        self._paused = False
        self._pause_btn.blockSignals(True)
        self._pause_btn.setChecked(False)
        self._pause_btn.setText("Pause affichage")
        self._pause_btn.blockSignals(False)
        self._console.clear()

    def _stop(self):
        if self._handle is not None:
            self._stop_requested = True
            self._handle.stop()

    def _on_line(self, line: str):
        if len(self._pending_lines) == self._pending_lines.maxlen:
            self._dropped_lines += 1
        line = strip_ansi(line)
        if self._horodater:
            line = horodater_ligne(line)
        self._pending_lines.append(line)
        if self._paused:
            self._update_pending_label()
        elif not self._render_timer.isActive():
            self._render_timer.start()

    def _set_paused(self, paused: bool):
        self._paused = paused
        self._pause_btn.setText("Reprendre l’affichage" if paused else "Pause affichage")
        if paused:
            self._render_timer.stop()
            self._update_pending_label()
        else:
            self._flush_lines()

    def _update_pending_label(self):
        count = len(self._pending_lines)
        suffix = f", {self._dropped_lines} ignorées" if self._dropped_lines else ""
        self._pending_label.setText(f"{count} lignes en attente{suffix}" if count else "")

    def _flush_lines(self):
        if self._paused or not self._pending_lines:
            return
        lines = list(self._pending_lines)
        self._pending_lines.clear()
        if self._dropped_lines:
            lines.insert(0, f"— {self._dropped_lines} lignes ignorées pendant la pause —")
            self._dropped_lines = 0
        follow_end = self._autoscroll_check.isChecked()
        if self._active_stack:
            rendered = []
            for line in lines:
                match = _STACK_PREFIX_RE.match(line)
                if not match:
                    rendered.append(("", line, ""))
                    continue
                prefix, text = match.groups()
                if prefix not in self._prefix_colors:
                    index = len(self._prefix_colors) % len(_PREFIX_COLORS)
                    self._prefix_colors[prefix] = _PREFIX_COLORS[index]
                rendered.append((prefix, text, self._prefix_colors[prefix]))
            self._console.append_prefixed_lines(rendered, follow_end=follow_end)
        else:
            self._console.append_lines(lines, follow_end=follow_end)
        self._pending_label.clear()

    def _on_finished(self, code: int, handle):
        if handle is not self._handle:
            return
        if self._paused:
            self._paused = False
            self._pause_btn.blockSignals(True)
            self._pause_btn.setChecked(False)
            self._pause_btn.blockSignals(False)
        self._flush_lines()
        if self._stop_requested:
            message = "— suivi arrêté —"
        elif not self._ssh.is_connected():
            message = "— connexion perdue : suivi interrompu —"
        elif code == 0 and not self._active_follow:
            message = "— fin de l’historique —"
        elif code == 0:
            message = "— suivi terminé par le serveur —"
        else:
            message = f"— lecture des journaux terminée en erreur (code {code}) —"
        self._console.append_line(message)
        self._console.set_running(False)
        self._stop_btn.setEnabled(False)
        self._pause_btn.setEnabled(False)
        self._pause_btn.setText("Pause affichage")
        self._pending_label.clear()
        self._handle = None
        self._stop_requested = False


def get_page():
    from ui.main_window import PageDef

    return PageDef("logs", "Logs", 20, LogsPage)
