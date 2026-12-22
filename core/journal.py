"""core/journal.py — bus Qt du journal de bord.

Toute commande exécutée sur le serveur est tracée ici (commande, code retour,
durée). Le dock « Journal » de la fenêtre principale s'abonne au signal `entry`
pour afficher les lignes colorées. `SshService` loggue automatiquement — les
modules métier n'ont en principe qu'à ajouter des `info` de contexte.

Singleton module-level : `from core.journal import journal`.
"""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal

# Genres d'entrée reconnus. Le dock choisit la couleur d'après ce champ.
# « auto » : lecture automatique réussie (sondage du Tableau de bord…), que le
# dock peut masquer (relecture bêta lot 4, O3). Une erreur reste « err ».
KINDS = ("cmd", "ok", "err", "info", "auto")


class Journal(QObject):
    """Bus de signaux du journal. Une seule instance partagée (`journal`)."""

    # (kind, texte) — kind ∈ KINDS
    entry = Signal(str, str)

    def log(self, kind: str, text: str) -> None:
        """Émet une entrée de journal. `kind` hors KINDS est ramené à 'info'."""
        if kind not in KINDS:
            kind = "info"
        self.entry.emit(kind, text)

    # Raccourcis lisibles pour les appelants.
    def cmd(self, text: str) -> None:
        self.log("cmd", text)

    def ok(self, text: str) -> None:
        self.log("ok", text)

    def err(self, text: str) -> None:
        self.log("err", text)

    def info(self, text: str) -> None:
        self.log("info", text)


# Instance unique partagée par toute l'application.
journal = Journal()
