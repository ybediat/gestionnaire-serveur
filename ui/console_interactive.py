"""Console de flux interactive réutilisable.

Le transport interactif vit dans :mod:`core.ssh`. Ce widget ajoute la petite
interface commune nécessaire aux pages : sortie streamée, réponse, masquage
local des secrets et interruption. Il ne connaît aucune commande métier.
"""
from __future__ import annotations

import html
import re
from collections.abc import Callable

from PySide6.QtWidgets import (
    QBoxLayout,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from common_styles import COLORS, apply_button_style_to_widget
from core.ssh import filtrer_ansi
from ui.helpers import FlowLayout, StreamConsole


_MOTS_SECRET = (
    "password",
    "mot de passe",
    "passphrase",
    "pass phrase",
    "passwd",
    "api key",
    "clé api",
    "cle api",
    "access key",
    "clé d'accès",
    "cle d'acces",
    "verification code",
    "code de vérification",
    "code de verification",
    "authentication code",
    "code d'authentification",
    "code d’authentification",
    "recovery code",
    "code de récupération",
    "code de recuperation",
    "one-time password",
)

# Les termes courts exigent des limites de mots : rechercher simplement "pin"
# masquerait aussi une réponse à une invite contenant par exemple "spinning".
_TERMES_SECRET_RE = re.compile(
    r"\b(?:pin|otp|2fa|mfa|passcode|secret|token|jeton)\b",
    re.IGNORECASE,
)


def invite_demande_secret(texte: str) -> bool:
    """L'invite réclame-t-elle probablement un secret à masquer localement ?"""
    bas = (texte or "").casefold()
    return any(mot in bas for mot in _MOTS_SECRET) or bool(
        _TERMES_SECRET_RE.search(bas)
    )


class ConsoleInteractive(QWidget):
    """Affichage d'un flux et zone de réponse attachée à un ``StreamHandle``.

    Le contenu des réponses ne quitte jamais ce widget autrement que par
    ``StreamHandle.send`` : il n'est ni signalé, ni journalisé, ni mémorisé.
    """

    def __init__(self, interactif: bool = True, parent=None):
        super().__init__(parent)
        self._interactif = bool(interactif)
        self._handle = None
        self._invite = ""
        self._saisie = True
        self._confirmer_interruption: Callable[[str], bool] | None = None
        self._notifier_interruption: Callable[[str], None] | None = None
        self._build()

    def definir_garde_interruption(
        self,
        confirmer: Callable[[str], bool] | None = None,
        notifier: Callable[[str], None] | None = None,
    ) -> None:
        """Personnalise l'arrêt pour une commande qui exige des précautions.

        ``mode`` vaut ``"ctrl_c"`` pour l'interruption propre ou ``"stop"``
        pour la fermeture brutale du canal. Sans garde, le comportement reste
        celui de la console générale.
        """
        self._confirmer_interruption = confirmer
        self._notifier_interruption = notifier

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self._console = StreamConsole()
        self._console.stop_requested.connect(self._stop)
        layout.addWidget(self._console, 1)

        self._reply_row = QWidget()
        # Une seule ligne quand la place suffit ; sinon le champ garde toute la
        # largeur et les boutons passent dessous (`_adapter_reponse`) — une
        # rangée figée les faisait sortir du cadre quand la fenêtre est étroite.
        self._reply_box = QBoxLayout(QBoxLayout.LeftToRight, self._reply_row)
        self._reply_box.setContentsMargins(0, 0, 0, 0)
        self._reply_box.setSpacing(6)
        saisie_holder = QWidget()
        saisie = QHBoxLayout(saisie_holder)
        saisie.setContentsMargins(0, 0, 0, 0)
        saisie.setSpacing(8)
        self._reply_boutons = QWidget()
        reply = FlowLayout(self._reply_boutons, marge=0, espacement=8)

        saisie.addWidget(QLabel("Réponse"))
        self._reply_edit = QLineEdit()
        self._reply_edit.setPlaceholderText(
            "Réponse à envoyer à la commande en cours (Entrée pour valider)…"
        )
        self._reply_edit.returnPressed.connect(self._send_reply)
        saisie.addWidget(self._reply_edit, 1)

        self._mask_chk = QCheckBox("Masquer ma saisie")
        self._mask_chk.setToolTip(
            "Le serveur n'affiche déjà plus ce que vous tapez quand il demande un "
            "mot de passe ; cette case le masque aussi sur VOTRE écran."
        )
        self._mask_chk.toggled.connect(self._apply_mask)
        reply.addWidget(self._mask_chk)

        self._send_btn = QPushButton("Envoyer")
        apply_button_style_to_widget(self._send_btn, "primary")
        self._send_btn.clicked.connect(self._send_reply)
        reply.addWidget(self._send_btn)

        self._ctrlc_btn = QPushButton("Interrompre (Ctrl-C)")
        apply_button_style_to_widget(self._ctrlc_btn, "warning")
        self._ctrlc_btn.setToolTip(
            "Envoie Ctrl-C au programme. À utiliser quand une commande attend "
            "une réponse qu'on ne sait pas donner."
        )
        self._ctrlc_btn.clicked.connect(self._send_ctrl_c)
        reply.addWidget(self._ctrlc_btn)

        self._reply_box.addWidget(saisie_holder, 1)
        self._reply_box.addWidget(self._reply_boutons)
        layout.addWidget(self._reply_row)
        self._reply_row.setVisible(self._interactif)
        self._set_reply_enabled(False)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._adapter_reponse()

    def _adapter_reponse(self) -> None:
        """Bascule la zone de réponse sur deux lignes seulement si elle ne tient pas."""
        if not hasattr(self, "_reply_boutons"):
            return
        boutons = [
            self._reply_boutons.layout().itemAt(i).widget()
            for i in range(self._reply_boutons.layout().count())
        ]
        larges = sum(b.sizeHint().width() for b in boutons) + 8 * (len(boutons) - 1)
        # 80 px de libellé + 240 px de champ : en dessous, la saisie serait écrasée.
        etroit = self.width() < larges + 320 + 6
        direction = QBoxLayout.TopToBottom if etroit else QBoxLayout.LeftToRight
        if self._reply_box.direction() != direction:
            self._reply_box.setDirection(direction)
        if etroit:
            self._reply_boutons.setMinimumWidth(0)
            self._reply_boutons.setMaximumWidth(16777215)
        else:
            self._reply_boutons.setFixedWidth(larges)

    def attacher(self, handle, saisie: bool = True) -> None:
        """Attache et affiche un flux déjà lancé par la page appelante.

        ``saisie=False`` pour un flux lancé avec ``input_data`` (commande sudo) :
        il tourne sans pty et n'accepte aucune réponse, la zone reste grisée.
        """
        self._handle = handle
        self._invite = ""
        self._saisie = bool(saisie)
        handle.line_received.connect(self._on_ligne)
        handle.invite_recue.connect(self._on_invite)
        self.set_running(True)
        self._set_reply_enabled(self._interactif and self._saisie)
        # Ne pas voler le focus au bouton qui vient de lancer la commande.
        # `_on_invite` le déplacera vers la saisie seulement si le programme
        # écrit réellement une question sans retour à la ligne.

    def detacher(self, handle) -> bool:
        """Termine l'affichage si ``handle`` est bien le flux courant."""
        if handle is not self._handle:
            return False
        self._handle = None
        self.set_running(False)
        self._set_reply_enabled(False)
        return True

    def _on_ligne(self, texte: str) -> None:
        self.append_line(filtrer_ansi(texte))

    def _on_invite(self, texte: str) -> None:
        self._invite = filtrer_ansi(texte)
        self.append_html(
            f"<span style='color:{COLORS['warning']}'>"
            f"{html.escape(self._invite)}</span>"
        )
        if not self._saisie:
            return
        self._mask_chk.setChecked(invite_demande_secret(self._invite))
        self._set_reply_enabled(True)
        self._reply_edit.setFocus()

    def _send_reply(self) -> None:
        handle = self._handle
        if handle is None or not self._reply_edit.isEnabled():
            return
        texte = self._reply_edit.text()
        if not handle.send(texte):
            self.append_html(
                f"<span style='color:{COLORS['danger']}'>"
                "— la commande n'accepte plus de saisie —</span>"
            )
            return
        echo = "•" * len(texte) if self._mask_chk.isChecked() else html.escape(texte)
        self.replace_last_html(
            f"<span style='color:{COLORS['warning']}'>{html.escape(self._invite)}</span>"
            f"<span style='color:{COLORS['primary']}'> {echo}</span>"
        )
        self._reply_edit.clear()

    def _apply_mask(self, masquer: bool) -> None:
        self._reply_edit.setEchoMode(
            QLineEdit.Password if masquer else QLineEdit.Normal
        )

    def _send_ctrl_c(self) -> None:
        handle = self._handle
        if handle is None or not self._interruption_autorisee("ctrl_c"):
            return
        if handle.send_ctrl_c():
            self._interruption_notifiee("ctrl_c")
            self.append_html(
                f"<span style='color:{COLORS['warning']}'>^C</span>"
            )

    def _stop(self) -> None:
        handle = self._handle
        if handle is not None and self._interruption_autorisee("stop"):
            self._interruption_notifiee("stop")
            handle.stop()

    def _interruption_autorisee(self, mode: str) -> bool:
        confirmer = self._confirmer_interruption
        return confirmer is None or bool(confirmer(mode))

    def _interruption_notifiee(self, mode: str) -> None:
        notifier = self._notifier_interruption
        if notifier is not None:
            notifier(mode)

    def _set_reply_enabled(self, enabled: bool) -> None:
        for widget in (
            self._reply_edit, self._send_btn, self._ctrlc_btn, self._mask_chk
        ):
            widget.setEnabled(enabled)
        if not enabled:
            self._reply_edit.clear()
            self._mask_chk.setChecked(False)

    # L'API d'affichage de StreamConsole est relayée pour que les pages n'aient
    # pas à connaître le widget interne.
    def append_line(self, texte: str) -> None:
        self._console.append_line(texte)

    def append_html(self, texte: str) -> None:
        self._console.append_html(texte)

    def replace_last_html(self, texte: str) -> None:
        self._console.replace_last_html(texte)

    def clear(self) -> None:
        self._console.clear()

    def set_running(self, running: bool) -> None:
        self._console.set_running(running)

    def is_running(self) -> bool:
        return self._console.is_running()
