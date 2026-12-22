from __future__ import annotations

from PySide6.QtCore import QThread, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
)

from common_styles import COLORS, apply_button_style_to_widget
from core.vault import CORRUPT_VAULT, UNLOCKED, WRONG_PASSWORD
from ui.helpers import adapter_dialogue_ecran


class _UnlockThread(QThread):
    """Exécute les deux dérivations scrypt sans figer le dialogue Qt."""

    def __init__(self, vault, password: str, parent=None):
        super().__init__(parent)
        self._vault = vault
        self._password = password
        self.result = CORRUPT_VAULT

    def run(self):
        try:
            detailed = getattr(self._vault, "unlock_detailed", None)
            if callable(detailed):
                self.result = detailed(self._password)
            else:  # compatibilité avec les faux coffres de certains tests
                self.result = UNLOCKED if self._vault.unlock(self._password) else WRONG_PASSWORD
        except Exception:  # noqa: BLE001 — transformé en erreur lisible dans le dialogue
            self.result = CORRUPT_VAULT
        finally:
            self._password = ""


class UnlockDialog(QDialog):
    """Dialogue de déverrouillage esthétique pour le mot de passe maître."""

    unlocked = Signal()

    def __init__(self, vault, parent=None):
        super().__init__(parent)
        self._vault = vault
        self._failed_attempts = 0
        self._loader: MainWindowLoader | None = None
        self._unlock_thread: _UnlockThread | None = None
        self._load_failed = False

        self.setWindowTitle("Application verrouillée")
        # Masquer le bouton d'aide pour une boîte de dialogue plus propre.
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        adapter_dialogue_ecran(self, 420, 280, largeur_min=320, hauteur_min=240)

        # Style de base adapté aux couleurs de l'application
        self.setStyleSheet(
            f"QDialog {{ background-color: {COLORS['card_bg']}; }}"
            f"QLabel {{ color: {COLORS['text_primary']}; font-family: 'Segoe UI Variable', 'Segoe UI', system-ui, sans-serif; }}"
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 28, 32, 28)
        layout.setSpacing(12)

        # Titre
        self._title = QLabel("Gestionnaire Serveur")
        self._title.setStyleSheet(
            f"font-size: 16px; font-weight: 700; color: {COLORS['primary']};"
        )
        self._title.setAlignment(Qt.AlignCenter)
        layout.addWidget(self._title)

        # Icône / Emoticône cadenas
        self._icon_lbl = QLabel("🔒")
        self._icon_lbl.setStyleSheet("font-size: 26px;")
        self._icon_lbl.setAlignment(Qt.AlignCenter)
        layout.addWidget(self._icon_lbl)

        # Description
        self._desc_lbl = QLabel("Saisissez le mot de passe maître pour déverrouiller :")
        self._desc_lbl.setStyleSheet(f"font-size: 12px; color: {COLORS['text_secondary']};")
        self._desc_lbl.setAlignment(Qt.AlignCenter)
        layout.addWidget(self._desc_lbl)

        # Champ de mot de passe
        self._pwd_input = QLineEdit()
        self._pwd_input.setEchoMode(QLineEdit.Password)
        self._pwd_input.setPlaceholderText("Mot de passe maître")
        self._pwd_input.setMinimumHeight(32)
        self._pwd_input.returnPressed.connect(self._on_submit)
        layout.addWidget(self._pwd_input)

        # Label de statut (erreur ou chargement)
        self._status_lbl = QLabel("")
        self._status_lbl.setStyleSheet("font-size: 11px; font-weight: 600;")
        self._status_lbl.setAlignment(Qt.AlignCenter)
        layout.addWidget(self._status_lbl)

        # Boutons
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(12)
        btn_layout.addStretch(1)

        self._btn_quit = QPushButton("Quitter")
        apply_button_style_to_widget(self._btn_quit, "secondary")
        self._btn_quit.clicked.connect(self.reject)
        btn_layout.addWidget(self._btn_quit)

        self._btn_unlock = QPushButton("Déverrouiller")
        apply_button_style_to_widget(self._btn_unlock, "primary")
        self._btn_unlock.setDefault(True)
        self._btn_unlock.clicked.connect(self._on_submit)
        btn_layout.addWidget(self._btn_unlock)

        btn_layout.addStretch(1)
        layout.addLayout(btn_layout)

        self._pwd_input.setFocus()

    def set_loader(self, loader: MainWindowLoader):
        self._loader = loader
        loader.dialog = self

    def show_loading(self):
        self._status_lbl.setText("Ouverture de l'application…")
        self._status_lbl.setStyleSheet(f"color: {COLORS['warning']};")
        self._pwd_input.setEnabled(False)
        self._btn_unlock.setEnabled(False)
        self._btn_quit.setEnabled(False)

    def show_load_error(self, message: str):
        self._load_failed = True
        self._status_lbl.setText(message)
        self._status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
        self._btn_unlock.setText("Réessayer l'ouverture")
        self._btn_unlock.setEnabled(True)
        self._btn_quit.setEnabled(True)

    def _on_submit(self):
        if self._load_failed and self._loader:
            self._load_failed = False
            self._btn_unlock.setText("Déverrouiller")
            self._loader.on_unlocked()
            return
        if self._unlock_thread is not None:
            return
        pwd = self._pwd_input.text()
        if not pwd:
            self._status_lbl.setText("Saisissez votre mot de passe maître.")
            self._status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            return
        self._pwd_input.clear()
        self._status_lbl.setText("Vérification…")
        self._status_lbl.setStyleSheet(f"color: {COLORS['warning']};")
        self._pwd_input.setEnabled(False)
        self._btn_unlock.setEnabled(False)
        self._btn_quit.setEnabled(False)
        thread = _UnlockThread(self._vault, pwd, self)
        self._unlock_thread = thread
        thread.finished.connect(self._on_unlock_finished)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _on_unlock_finished(self):
        thread = self._unlock_thread
        result = thread.result if thread is not None else CORRUPT_VAULT
        self._unlock_thread = None
        if result == UNLOCKED:
            self._status_lbl.setText("Déverrouillé avec succès.")
            self._status_lbl.setStyleSheet(f"color: {COLORS['success_log']};")
            self._pwd_input.setEnabled(False)
            self._btn_unlock.setEnabled(False)
            self.unlocked.emit()
            if self._loader and self._loader.loaded:
                self.accept()
            elif not self._loader:
                self.accept()
            else:
                self.show_loading()
            return
        if result == CORRUPT_VAULT:
            self._status_lbl.setText(
                "Les mots de passe mémorisés sont incomplets ou illisibles. Aucun secret n'a été modifié."
            )
            self._status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            self._btn_quit.setEnabled(True)
            return

        self._failed_attempts += 1
        delay_ms = min(400 * (2 ** min(self._failed_attempts - 1, 3)), 3000)
        self._status_lbl.setText(
            f"Mot de passe incorrect. Nouvel essai dans {delay_ms / 1000:g} s."
        )
        self._status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
        QTimer.singleShot(delay_ms, self._allow_retry)

    def _allow_retry(self):
        self._pwd_input.setEnabled(True)
        self._btn_unlock.setEnabled(True)
        self._btn_quit.setEnabled(True)
        self._pwd_input.setFocus()

    def reject(self):
        # Détruire un QThread actif ferait planter Qt. La vérification dure
        # peu et ne peut donc pas être interrompue par la fermeture du dialogue.
        if self._unlock_thread is not None:
            return
        super().reject()


class MainWindowLoader:
    """Orchestre la création de la fenêtre *après* le déverrouillage."""

    def __init__(self, fake: bool, config, vault, smoke: bool = False):
        self.fake = fake
        self.config = config
        self.vault = vault
        self.smoke = smoke
        self.window = None
        self.ssh = None
        self.loaded = False
        self.unlock_pending = False
        self.loading = False
        self.dialog: UnlockDialog | None = None

    def load(self):
        if self.loading or self.loaded:
            return
        self.loading = True
        try:
            # Imports différés : le portillon du coffre reste léger et s'affiche vite.
            from core.fichiers_proteges import proteger_existants
            from core.ssh import make_ssh_service
            from ui.main_window import MainWindow

            proteger_existants()
            self.ssh = make_ssh_service(self.fake, self.config)
            self.window = MainWindow(self.ssh, self.config, fake=self.fake, vault=self.vault)
            self.loaded = True
        except Exception as exc:  # noqa: BLE001 — le dialogue doit rester actionnable
            self.loading = False
            try:
                from core.journal import journal

                journal.err(f"Ouverture de l'application impossible : {exc}")
            except Exception:  # noqa: BLE001 — le message visuel reste prioritaire
                pass
            if self.dialog:
                self.dialog.show_load_error(f"Ouverture impossible : {exc}")
            return

        if self.dialog:
            if self.unlock_pending:
                self.dialog.accept()
        if self.unlock_pending:
            self.show_main_window()

    def on_unlocked(self):
        if self.loaded:
            self.show_main_window()
        else:
            self.unlock_pending = True
            if self.dialog:
                self.dialog.show_loading()
            # Laisser Qt repeindre le statut avant la construction des widgets.
            QTimer.singleShot(0, self.load)

    def show_main_window(self):
        if self.window:
            self.window.show()
            # Connexion auto en fake si besoin
            if self.fake:
                self.ssh.connect_to(
                    self.config.get("host"),
                    self.config.get("port"),
                    self.config.get("user"),
                    self.config.get("key_path"),
                )
            # Tâches de premier lancement
            if not self.smoke:
                QTimer.singleShot(0, self.window.run_post_startup)
