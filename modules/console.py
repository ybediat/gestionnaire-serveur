"""modules/console.py — page « Console » (briques 11 et 23).

Un terminal intégré à l'appli : taper n'importe quelle commande et la lancer sur
le serveur, sans ouvrir de session SSH à côté du programme. Toute la sortie
(stdout + stderr + code retour) s'affiche dans une `ConsoleInteractive`
réutilisable par les autres pages.

Choix (validés avec l'utilisateur) :
  * exécution « une commande → un résultat » via `ssh.run_async` — jamais de
    blocage UI, et chaque commande est déjà tracée au journal automatiquement ;
  * ZÉRO friction : aucune commande n'est bloquée ni confirmée. On assume que
    les opérations sensibles exigeront de toute façon le mot de passe `sudo` ;
  * portillon d'accès UNE FOIS par session : si un mot de passe maître est
    configuré (coffre, brique 08), on le redemande la première fois qu'on ouvre
    la console. Sans mot de passe maître : accès direct ;
  * historique chiffré des 100 dernières commandes, rangé au même endroit que
    les autres secrets (`core/console_history.py` → coffre). Rappel ↑/↓.

`sudo` : `run_async` n'ouvre pas de pseudo-terminal, un `sudo …` interactif
attendrait donc son mot de passe indéfiniment. On le détecte, on demande le mot
de passe dans une boîte, et on l'injecte par l'ENTRÉE STANDARD (`sudo -S`, via le
paramètre `input_data` déjà prévu par `SshService.run`) : il ne passe jamais en
argument, n'apparaît ni dans le journal ni dans `ps`.

**Mode interactif (brique 23).** Quand le service SSH le permet
(`ssh.supporte_interactif`), l'exécution passe par `ssh.stream(cmd,
interactif=True)` : la sortie s'affiche AU FIL DE L'EAU et une commande qui pose
une question (`Continue? [Y/n]`, mot de passe `sudo`, `ssh-keygen`) peut recevoir
sa réponse. En simulation (`--fake`), `supporte_interactif` vaut False et la page
garde EXACTEMENT son comportement d'origine, zone de saisie masquée : simuler un
dialogue demanderait des fixtures scénarisées, ce que la brique 23 refuse
explicitement. La bascule se fait sur cette capacité — jamais sur un `isinstance`
ni sur l'option `--fake`.

En mode interactif, on n'empile PAS les deux mécanismes sudo : `sudo` demande son
mot de passe lui-même par le pty, donc pas de `-S` et pas de saisie d'avance.

Le module expose `get_page()` : la fenêtre principale le découvre par importlib.
Aucune modification de `main.py` n'est nécessaire.
"""
from __future__ import annotations

import html
import re
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QBoxLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    COLORS,
    apply_button_style_to_widget,
    apply_title_style_to_label,
)
from core.console_history import ConsoleHistory
from core.terminal_externe import TerminalIndisponible, ouvrir_terminal_session
from ui.console_interactive import ConsoleInteractive, invite_demande_secret
from ui.helpers import FlowLayout, preparer_sudo

_SEUIL_COMMANDE_COMPACTE = 1000

# Plafond de temps d'une commande (s). Généreux : le modèle une-commande lit la
# sortie jusqu'à la fin, une commande qui ne rend rien pendant ce délai échoue.
_CMD_TIMEOUT = 300

# Nombre d'essais du mot de passe maître au portillon (comme le verrou de main).
_GATE_ATTEMPTS = 3

# Programmes « plein écran » : ils pilotent l'écran par séquences ANSI de
# repositionnement, qu'un QPlainTextEdit ne sait pas rendre. On AVERTIT avant de
# lancer (la brique 11 refuse explicitement de bloquer une commande).
_PLEIN_ECRAN = frozenset({
    "htop", "top", "atop", "btop", "glances", "nano", "vim", "vi", "nvim",
    "emacs", "less", "more", "man", "watch", "tmux", "screen", "mc", "ncdu",
})

# Préfixes à sauter pour trouver le vrai programme lancé (`sudo -u x htop`,
# `FOO=1 nano …`). Volontairement court : on cherche un avertissement utile,
# pas une analyse de shell.
_PREFIXES_SAUTES = frozenset({"sudo", "doas", "env", "nohup", "time"})
_AFFECTATION_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

# Options de ces préfixes qui prennent une VALEUR : sans ça, `sudo -u postgres
# vim …` ferait examiner « postgres » au lieu de « vim ».
_OPTIONS_A_VALEUR = frozenset({"-u", "-g", "-p", "-C", "-h", "-r", "-t", "-T"})

def commande_plein_ecran(cmd: str) -> str:
    """Nom du programme plein écran lancé par `cmd`, ou "" s'il n'y en a pas.

    Saute les préfixes usuels (`sudo`, affectations d'environnement) et leurs
    options, puis compare le nom de base au catalogue. Ne cherche PAS à analyser
    un pipeline : un faux négatif n'a aucune conséquence, un faux positif
    afficherait un avertissement de trop.
    """
    sauter_valeur = False
    for mot in (cmd or "").split():
        if sauter_valeur:
            sauter_valeur = False
            continue
        if _AFFECTATION_RE.match(mot):
            continue
        if mot.startswith("-"):
            sauter_valeur = mot in _OPTIONS_A_VALEUR
            continue
        base = mot.rsplit("/", 1)[-1]
        if base in _PREFIXES_SAUTES:
            continue
        return base if base in _PLEIN_ECRAN else ""
    return ""


# Parmi les programmes plein écran, ceux qui sont des ÉDITEURS : pour eux, il
# existe désormais une réponse dans l'appli (brique 70), pas seulement un refus.
_EDITEURS = frozenset({"nano", "vim", "vi", "nvim", "emacs"})


def chemin_edite(cmd: str) -> str:
    """Chemin absolu passé à un éditeur (`sudo nano /etc/hosts` → `/etc/hosts`).

    Volontairement naïve, comme `commande_plein_ecran` : on cherche à pré-remplir
    un champ, pas à analyser un shell. Rien trouvé → "" (l'éditeur s'ouvre alors
    sur un champ vide, ce qui n'a rien de grave).
    """
    for mot in reversed((cmd or "").split()):
        if mot.startswith("/"):
            return mot
    return ""


class _CommandEdit(QLineEdit):
    """Champ de saisie avec rappel d'historique par les flèches ↑ / ↓.

    L'historique (du plus ancien au plus récent) est fourni à la demande par
    `history_getter` : le champ ne le mémorise pas, il navigue dedans comme un
    shell. Toute frappe « normale » réinitialise la navigation.
    """

    def __init__(self, history_getter):
        super().__init__()
        self._history_getter = history_getter
        self._nav_index: int | None = None  # None = pas en navigation

    def reset_nav(self) -> None:
        self._nav_index = None

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key_Up:
            self._navigate(-1)
            return
        if key == Qt.Key_Down:
            self._navigate(1)
            return
        # Toute autre touche (frappe utilisateur) sort du mode navigation.
        self._nav_index = None
        super().keyPressEvent(event)

    def _navigate(self, step: int) -> None:
        history = self._history_getter()
        if not history:
            return
        if self._nav_index is None:
            self._nav_index = len(history)  # on part de la « ligne courante » vide
        index = max(0, min(self._nav_index + step, len(history)))
        self._nav_index = index
        if index == len(history):
            self.clear()  # revenu en bas : ligne vierge
        else:
            self.setText(history[index])
            self.end(False)  # curseur en fin de ligne


class ConsolePage(QWidget):
    """Console SSH intégrée : saisie, exécution asynchrone, historique chiffré."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._vault = getattr(services, "vault", None)
        self._history = ConsoleHistory(self._vault)

        # Mode interactif (brique 23) : capacité DÉCLARÉE par le service SSH.
        self._interactif = bool(getattr(self._ssh, "supporte_interactif", False))
        self._handle = None         # StreamHandle du flux en cours
        self._debut = 0.0           # horodatage de départ (durée affichée)

        self._build()

    # ---------------------------------------------------------- portillon
    # Porté par `services` (survit à `_rebuild_pages`, brique 16) plutôt que
    # par une variable d'instance : sinon changer de serveur recréait la page
    # et redemandait le mot de passe maître à chaque retour sur la Console.
    @property
    def _gate_passed(self) -> bool:
        return bool(getattr(self._services, "console_gate_franchi", False))

    @_gate_passed.setter
    def _gate_passed(self, value: bool) -> None:
        self._services.console_gate_franchi = value

    # ------------------------------------------------------------------ UI
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 8, 20, 16)
        layout.setSpacing(12)

        title = QLabel("Console")
        apply_title_style_to_label(title, "main")
        layout.addWidget(title)

        self._note = QLabel("")
        self._note.setStyleSheet(f"color:{COLORS['text_secondary']};")
        self._note.setWordWrap(True)
        layout.addWidget(self._note)

        # La saisie reste large ; les actions passent dessous quand la page se
        # rétrécit, au lieu d'imposer la largeur cumulée de tous les boutons.
        self._commande_layout = QBoxLayout(QBoxLayout.LeftToRight)
        self._commande_layout.setSpacing(8)

        saisie = QWidget()
        row = QHBoxLayout(saisie)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        prompt = QLabel("$")
        prompt.setStyleSheet(f"color:{COLORS['text_secondary']}; font-weight:700;")
        row.addWidget(prompt)

        self._edit = _CommandEdit(self._history.commands)
        self._edit.setPlaceholderText("Commande à exécuter sur le serveur (↑/↓ pour l'historique)…")
        self._edit.returnPressed.connect(self._execute)
        row.addWidget(self._edit, 1)

        self._commande_layout.addWidget(saisie, 1)

        actions = QWidget()
        actions_layout = FlowLayout(actions, marge=0, espacement=8)

        self._run_btn = QPushButton("Exécuter")
        apply_button_style_to_widget(self._run_btn, "primary")
        self._run_btn.clicked.connect(self._execute)
        actions_layout.addWidget(self._run_btn)

        self._clear_btn = QPushButton("Effacer")
        apply_button_style_to_widget(self._clear_btn, "secondary")
        self._clear_btn.clicked.connect(self._clear_output)
        actions_layout.addWidget(self._clear_btn)

        # Brique 70 : la réponse au refus de `nano` est au même endroit que le
        # refus lui-même. Sans ce bouton, l'avertissement « plein écran » ne
        # laisse d'autre issue qu'une session SSH ouverte à côté de l'appli.
        self._edit_btn = QPushButton("Éditer un fichier…")
        apply_button_style_to_widget(self._edit_btn, "secondary")
        self._edit_btn.setToolTip(
            "Ouvrir un fichier texte du serveur dans un éditeur intégré "
            "(remplace nano, que cette console ne peut pas afficher)."
        )
        # Lambda obligatoire : `clicked` livrerait son booléen dans `chemin`.
        self._edit_btn.clicked.connect(lambda: self._ouvrir_editeur())
        actions_layout.addWidget(self._edit_btn)

        # Vrai shell pour ce que la console ne sait pas faire (`cd` persistant,
        # programmes plein écran) : fenêtre de terminal à part, client `ssh` du système.
        self._term_btn = QPushButton("Ouvrir un terminal")
        apply_button_style_to_widget(self._term_btn, "secondary")
        self._term_btn.setToolTip(
            "Ouvrir une vraie fenêtre de terminal connectée au serveur "
            "(cd, nano, htop…). Le mot de passe, s'il y en a un, se tape dans "
            "cette fenêtre ; la session n'apparaît pas dans le journal."
        )
        self._term_btn.clicked.connect(lambda: self._ouvrir_terminal_externe())
        actions_layout.addWidget(self._term_btn)

        self._commande_layout.addWidget(actions)
        layout.addLayout(self._commande_layout)

        # Sortie et réponses : composant partagé, prêt à être réutilisé par les
        # mises à jour système semi-automatiques.
        self._console = ConsoleInteractive(interactif=self._interactif)
        layout.addWidget(self._console, 1)

        self._refresh_note()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        direction = (
            QBoxLayout.TopToBottom
            if self.width() < _SEUIL_COMMANDE_COMPACTE
            else QBoxLayout.LeftToRight
        )
        self._commande_layout.setDirection(direction)

    # ------------------------------------------------- cycle de vie de la page
    def showEvent(self, event):
        """Portillon à la première ouverture de la console dans la session."""
        super().showEvent(event)
        if not self._gate_passed:
            self._try_gate()

    def _try_gate(self):
        if self._ensure_access():
            # Le coffre vient peut-être d'être ouvert : relire l'historique.
            self._history.reload()
            self._edit.setFocus()
        self._refresh_note()

    def _ensure_access(self) -> bool:
        """Vérifie le portillon. True si l'accès est ouvert pour la session.

        Sans mot de passe maître configuré, l'accès est direct. Sinon on le
        redemande une fois (jusqu'à `_GATE_ATTEMPTS` essais) et on s'appuie sur
        `vault.unlock` pour le vérifier — ce qui ouvre aussi le coffre, donc
        l'historique devient persistant.
        """
        if self._gate_passed:
            return True
        vault = self._vault
        if vault is None or not vault.is_enabled():
            self._gate_passed = True  # rien à protéger : on compte sur sudo
            return True
        for i in range(_GATE_ATTEMPTS):
            restants = _GATE_ATTEMPTS - i
            label = (
                "Mot de passe maître pour accéder à la console :"
                if i == 0
                else f"Mot de passe incorrect. Essais restants : {restants}."
            )
            pwd, ok = QInputDialog.getText(
                self, "Console verrouillée", label, QLineEdit.Password
            )
            if not ok:
                return False  # annulé : la console reste inaccessible
            if vault.unlock(pwd):
                self._gate_passed = True
                return True
        return False

    # ----------------------------------------------------------- exécution
    def _execute(self):
        """Lance la commande saisie (après portillon), sans jamais bloquer l'UI."""
        if not self._ensure_access():
            self._refresh_note()
            return

        cmd = self._edit.text().strip()
        if not cmd:
            return
        if not self._ssh.is_connected():
            self._append_error("— non connecté au serveur —")
            return
        if not self._avertir_plein_ecran(cmd):
            return

        if self._interactif:
            self._executer_en_flux(cmd)
        else:
            self._executer_une_commande(cmd)

    def _avertir_plein_ecran(self, cmd: str) -> bool:
        """Avertit si la commande a besoin d'un vrai terminal. True = on continue.

        On AVERTIT, on ne bloque pas : la brique 11 pose qu'aucune commande
        n'est interdite depuis la console. C'est l'utilisateur qui tranche.
        """
        programme = commande_plein_ecran(cmd)
        if not programme:
            return True
        boite = QMessageBox(self)
        boite.setWindowTitle("Commande plein écran")
        boite.setIcon(QMessageBox.Warning)
        boite.setText(f"« {programme} » a besoin d'un vrai terminal.")
        boite.setInformativeText(
            "Ce programme dessine son affichage par déplacements du curseur, que "
            "cette console ne sait pas rendre : la sortie sera illisible. Pour "
            "l'utiliser, passez par un client SSH.\n\n"
            "Vous pouvez quand même lancer la commande — « Interrompre (Ctrl-C) » "
            "reste disponible."
            if self._interactif else
            "Ce programme dessine son affichage par déplacements du curseur, que "
            "cette console ne sait pas rendre : la sortie sera illisible. Pour "
            "l'utiliser, passez par un client SSH."
        )
        lancer = boite.addButton("Lancer quand même", QMessageBox.AcceptRole)
        # S'il s'agit d'un éditeur, l'appli sait faire le travail (brique 70) :
        # on propose le geste au lieu de renvoyer l'utilisateur vers un client
        # SSH — c'est le seul cas où l'avertissement a une vraie alternative.
        editer = None
        if programme in _EDITEURS:
            editer = boite.addButton("Éditer ici", QMessageBox.ActionRole)
            apply_button_style_to_widget(editer, "primary")
        annuler = boite.addButton("Annuler", QMessageBox.RejectRole)
        apply_button_style_to_widget(lancer, "warning")
        apply_button_style_to_widget(annuler, "secondary")
        boite.setDefaultButton(editer or annuler)
        boite.exec()
        if editer is not None and boite.clickedButton() is editer:
            self._ouvrir_editeur(chemin_edite(cmd))
            return False
        return boite.clickedButton() is lancer

    def _ouvrir_editeur(self, chemin: str = "") -> None:
        """Ouvre l'éditeur de fichiers intégré (brique 70)."""
        from ui.editeur_fichier import ouvrir_editeur

        ouvrir_editeur(self, self._ssh, chemin=chemin, services=self._services)

    def _amorcer(self, cmd: str):
        """Partie commune aux deux modes : historique, échos, état occupé."""
        self._history.add(cmd)
        self._edit.reset_nav()
        self._edit.clear()
        self._append_prompt(cmd)
        self._set_busy(True)

    # ------------------------------------------- mode « une commande » (11)
    def _executer_une_commande(self, cmd: str):
        # `sudo` non interactif → mot de passe par l'entrée standard (`sudo -S`).
        to_run, input_data = self._prepare_sudo(cmd)
        if to_run is None:
            return  # saisie du mot de passe sudo annulée
        self._amorcer(cmd)
        self._ssh.run_async(
            to_run, self._on_done, timeout=_CMD_TIMEOUT, input_data=input_data
        )

    def _prepare_sudo(self, cmd: str) -> tuple[str | None, str | None]:
        """Prépare un éventuel `sudo` — logique commune dans `ui.helpers` (brique 22)."""
        return preparer_sudo(self, cmd, self._ssh)

    def _on_done(self, result):
        """Callback (thread UI) : affiche la sortie et le code retour."""
        for line in result.stdout.splitlines():
            self._console.append_line(line)
        for line in result.stderr.splitlines():
            self._append_error(line)
        self._append_code(result.exit_code, result.duration)
        self._history.set_last_code(result.exit_code)
        self._set_busy(False)
        self._edit.setFocus()

    # ---------------------------------------------- mode interactif (23)
    def _executer_en_flux(self, cmd: str):
        """Flux avec pty : sortie au fil de l'eau et saisie en cours de route.

        Aucun `sudo -S` ici, et aucun mot de passe demandé d'avance : `sudo` le
        réclame lui-même par le pty, et coupe l'écho pour le faire. Empiler les
        deux mécanismes ferait saisir le mot de passe deux fois.
        """
        self._amorcer(cmd)
        self._debut = time.monotonic()
        handle = self._ssh.stream(cmd, interactif=True)
        self._handle = handle
        handle.finished.connect(lambda code, h=handle: self._on_flux_fini(code, h))
        self._console.attacher(handle)

    def _on_flux_fini(self, code: int, handle):
        if handle is not self._handle:
            return  # fin d'un flux déjà remplacé
        self._handle = None
        self._console.detacher(handle)
        self._append_code(code, time.monotonic() - self._debut)
        self._history.set_last_code(code)
        self._set_busy(False)
        self._edit.setFocus()

    # ------------------------------------------------------------- affichage
    def _append_prompt(self, cmd: str):
        self._console.append_html(
            f"<span style='color:#7dd3fc'>$ {html.escape(cmd)}</span>"
        )

    def _append_error(self, text: str):
        self._console.append_html(
            f"<span style='color:{COLORS['danger']}'>{html.escape(text)}</span>"
        )

    def _append_code(self, code: int, duration: float):
        color = COLORS["success_log"] if code == 0 else COLORS["danger"]
        libelle = "réussite" if code == 0 else "échec"
        self._console.append_html(
            f"<span style='color:{color}'>↳ code {code} ({libelle}) en {duration:.2f} s</span>"
        )

    def _clear_output(self):
        self._console.clear()

    def _set_busy(self, busy: bool):
        """Désactive la saisie pendant l'exécution (évite deux lancements croisés)."""
        self._edit.setEnabled(not busy)
        self._run_btn.setEnabled(not busy)
        # L'éditeur suit la saisie : sans ça, il resterait ouvrable alors que le
        # portillon du coffre n'est pas franchi (`_refresh_note` passe par ici).
        self._edit_btn.setEnabled(not busy)
        # Même portillon : le terminal externe donne un shell complet.
        self._term_btn.setEnabled(not busy)

    def _ouvrir_terminal_externe(self) -> None:
        """Ouvre un terminal connecté à la cible de la session en cours."""
        if not self._ensure_access():
            self._refresh_note()
            return
        try:
            ouvrir_terminal_session(self._ssh, self._services.config)
        except TerminalIndisponible as exc:
            QMessageBox.warning(self, "Terminal", str(exc))
            return
        evenement = getattr(self._services, "evenement", None)
        if evenement is not None:
            evenement("console", "Terminal externe ouvert", "info", "")

    def _refresh_note(self):
        """Met à jour la ligne d'aide selon l'accès et la persistance."""
        if self._vault is not None and self._vault.is_enabled() and not self._gate_passed:
            self._note.setText(
                "Console verrouillée : saisissez le mot de passe maître pour y accéder."
            )
            self._set_busy(True)
            return
        self._set_busy(False)
        if self._history.is_persistent():
            texte = ("Historique chiffré des 100 dernières commandes (verrou de l'application ouvert). "
                     "Flèches ↑/↓ pour rappeler une commande.")
        else:
            texte = ("Historique en mémoire pour cette session (verrou de l'application "
                     "non ouvert). Flèches ↑/↓ pour rappeler une commande.")
        if self._interactif:
            texte += (" La sortie s'affiche au fil de l'eau : une commande qui pose "
                      "une question peut recevoir sa réponse ci-dessous.")
        else:
            texte += (" Saisie interactive indisponible en simulation : la commande "
                      "s'exécute contre les fixtures et sa sortie s'affiche d'un bloc.")
        self._note.setText(texte)


def get_page():
    """Descripteur de page pour la fenêtre principale (registre par importlib)."""
    from ui.main_window import PageDef

    return PageDef("console", "Console", 25, ConsolePage)
