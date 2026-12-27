"""ui/champ_emplacement.py — champ d'emplacement avec « Parcourir… » (22/12/2026).

Un seul widget pour tous les champs où l'on indique un emplacement :

  * côté PC : le bouton ouvre la fenêtre du système (ouvrir un fichier,
    choisir un dossier, ou « enregistrer sous ») ;
  * côté serveur : le bouton ouvre `ui.selecteur_dossier_serveur`, sur la
    connexion donnée (serveur principal ou second serveur). Sans connexion,
    le bouton est grisé et le dit ; le champ reste utilisable.

La saisie à la main reste toujours possible (coller un chemin, utilisateur
averti). Côté serveur, la ligne sous le champ affiche en direct le verdict de
`core.chemins_serveur` (refus en rouge, avertissement en orange) : on tape ou
on choisit, la règle est la même.

Le widget imite l'essentiel de `QLineEdit` (`text`, `setText`,
`setPlaceholderText`, `textChanged`) pour remplacer un champ existant sans
toucher au code qui le lit.
"""
from __future__ import annotations

import os

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from common_styles import apply_button_style_to_widget
from core import chemins_serveur as cs

COTE_PC = "pc"
COTE_SERVEUR = "serveur"

# Modes côté PC.
PC_OUVRIR = "ouvrir"            # un fichier existant (clé privée…)
PC_DOSSIER = "dossier"
PC_ENREGISTRER = "enregistrer"  # un fichier à créer (clé générée…)

AIDE_HORS_CONNEXION = ("Connectez-vous d'abord au serveur pour parcourir ses dossiers. "
                       "Vous pouvez aussi taper le chemin à la main.")


def _valeur(source):
    """Une valeur, ou le résultat d'une fonction qui la fournit au moment voulu."""
    return source() if callable(source) else source


def ssh_connecte(ssh) -> bool:
    try:
        return ssh is not None and bool(ssh.is_connected())
    except Exception:  # noqa: BLE001 — service fermé entre-temps
        return False


class ChampEmplacement(QWidget):
    textChanged = Signal(str)

    def __init__(self, texte: str = "", parent=None, *, cote: str = COTE_SERVEUR,
                 usage: str | None = None, mode: str = "", ssh=None, contexte=None,
                 raccourcis=None, depart=None, titre: str = "", filtre_pc: str = "",
                 verdict_visible: bool = True):
        super().__init__(parent)
        self._cote = cote
        self._usage = usage
        self._mode = mode or (PC_OUVRIR if cote == COTE_PC else "dossier")
        self._ssh = ssh                # service, ou fonction qui le rend
        self._contexte = contexte      # dict (reserves, stacks_dir), ou fonction
        self._raccourcis = raccourcis  # [(libellé, chemin)], ou fonction
        self._depart = depart          # dossier de départ, ou fonction
        self._titre = titre
        self._filtre_pc = filtre_pc
        self._verdict_visible = verdict_visible and cote == COTE_SERVEUR and bool(usage)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        ligne = QHBoxLayout()
        ligne.setContentsMargins(0, 0, 0, 0)
        self._edit = QLineEdit(texte or "", self)
        self._edit.textChanged.connect(self._texte_change)
        ligne.addWidget(self._edit, 1)
        libelle = "Parcourir…" if cote == COTE_PC else "Parcourir le serveur…"
        self._bouton = QPushButton(libelle, self)
        apply_button_style_to_widget(self._bouton, "secondary")
        self._bouton.clicked.connect(self._parcourir)
        ligne.addWidget(self._bouton)
        layout.addLayout(ligne)
        self._verdict = QLabel("", self)
        self._verdict.setWordWrap(True)
        self._verdict.setVisible(False)
        layout.addWidget(self._verdict)

        # Le bouton suit l'état de la connexion quand le service est donné tel quel.
        # Branché sur une MÉTHODE du widget, jamais sur un lambda : Qt coupe
        # alors le branchement tout seul quand le champ est détruit. Un lambda
        # survivait au champ (le service SSH vit plus longtemps qu'un dialogue
        # de Réglages) et chaque changement de connexion touchait ensuite un
        # bouton déjà détruit (« Internal C++ object already deleted »).
        signal = getattr(ssh, "state_changed", None) if not callable(ssh) else None
        if signal is not None:
            signal.connect(self._sur_etat_connexion)
        self.actualiser_etat()
        self._maj_verdict()

    # ------------------------------------------------- compatibilité QLineEdit
    def text(self) -> str:
        return self._edit.text()

    def setText(self, texte: str) -> None:  # noqa: N802 — nom de QLineEdit
        self._edit.setText(texte or "")

    def setPlaceholderText(self, texte: str) -> None:  # noqa: N802
        self._edit.setPlaceholderText(texte)

    def lineEdit(self) -> QLineEdit:  # noqa: N802
        return self._edit

    def setToolTip(self, texte: str) -> None:  # noqa: N802 — l'aide va sur le champ
        self._edit.setToolTip(texte)

    # ------------------------------------------------------------- état
    def ssh(self):
        return _valeur(self._ssh)

    def contexte(self) -> dict:
        return dict(_valeur(self._contexte) or {})

    def verdict(self) -> cs.Verdict:
        """Verdict de la règle pour le texte actuel (côté serveur seulement)."""
        if self._cote != COTE_SERVEUR or not self._usage:
            return cs.Verdict(cs.OK, "", self.text().strip())
        return cs.controler(self.text(), self._usage, **self.contexte())

    def actualiser_etat(self) -> None:
        """Bouton serveur grisé hors connexion, avec la raison en infobulle."""
        if self._cote != COTE_SERVEUR:
            self._bouton.setToolTip("Choisir avec la fenêtre de Windows.")
            return
        connecte = ssh_connecte(self.ssh())
        self._bouton.setEnabled(connecte)
        self._bouton.setToolTip(
            "Choisir un dossier en parcourant le serveur (lecture seule)."
            if connecte else AIDE_HORS_CONNEXION)

    def _sur_etat_connexion(self, _etat: str) -> None:
        self.actualiser_etat()

    def showEvent(self, evenement):  # noqa: N802
        self.actualiser_etat()
        super().showEvent(evenement)

    def _texte_change(self, texte: str) -> None:
        self._maj_verdict()
        self.textChanged.emit(texte)

    def _maj_verdict(self) -> None:
        if not self._verdict_visible:
            return
        texte = self.text().strip()
        verdict = self.verdict() if texte else cs.Verdict(cs.OK)
        from ui.selecteur_dossier_serveur import couleur_verdict

        self._verdict.setText(verdict.message)
        self._verdict.setStyleSheet(f"color:{couleur_verdict(verdict.niveau)};")
        self._verdict.setVisible(bool(verdict.message))

    # ---------------------------------------------------------- parcourir
    def _parcourir(self) -> None:
        if self._cote == COTE_PC:
            self._parcourir_pc()
        else:
            self._parcourir_serveur()

    def _parcourir_pc(self) -> None:
        actuel = self.text().strip()
        dossier = os.path.dirname(actuel) if actuel else ""
        titre = self._titre or "Choisir un fichier"
        if self._mode == PC_DOSSIER:
            chemin = QFileDialog.getExistingDirectory(self, titre, actuel or dossier)
        elif self._mode == PC_ENREGISTRER:
            chemin, _ = QFileDialog.getSaveFileName(self, titre, actuel, self._filtre_pc)
        else:
            chemin, _ = QFileDialog.getOpenFileName(self, titre, dossier, self._filtre_pc)
        if chemin:
            self.setText(os.path.normpath(chemin))

    def _parcourir_serveur(self) -> None:
        ssh = self.ssh()
        if not ssh_connecte(ssh):
            self.actualiser_etat()
            QMessageBox.information(self, "Parcourir le serveur", AIDE_HORS_CONNEXION)
            return
        from ui.selecteur_dossier_serveur import MODE_FICHIER, SelecteurDossierServeur

        contexte = self.contexte()
        actuel = cs.normaliser(self.text())
        depart = _valeur(self._depart) or ""
        if actuel.startswith("/") and cs.syntaxe_valide(actuel):
            # On repart du dossier déjà indiqué (son parent pour un fichier).
            depart = actuel if self._mode != MODE_FICHIER else actuel.rsplit("/", 1)[0] or "/"
        if not depart:
            depart = cs.point_de_depart(self._usage or cs.STACKS,
                                        contexte.get("stacks_dir", ""))
        fenetre = SelecteurDossierServeur(
            ssh, self._usage or cs.FICHIER, self, depart=depart, titre=self._titre,
            raccourcis=_valeur(self._raccourcis) or (), contexte=contexte,
            mode=MODE_FICHIER if self._mode == MODE_FICHIER else "dossier",
        )
        if fenetre.exec() and fenetre.chemin_choisi():
            self.setText(fenetre.chemin_choisi())


def demander_emplacement(parent, titre: str, question: str, texte: str = "",
                         **options) -> str | None:
    """Remplace `QInputDialog.getText` pour un emplacement : la question, un
    `ChampEmplacement` (avec « Parcourir… » et le verdict en direct) et
    Valider / Annuler. Retourne le chemin normalisé, ou None si annulé.

    « Valider » reste grisé tant que la règle refuse le chemin : l'appelant
    n'a plus qu'à faire ses contrôles propres au serveur (point déjà pris…).
    `options` : mêmes paramètres nommés que `ChampEmplacement`.
    """
    from PySide6.QtWidgets import QDialog, QDialogButtonBox

    from ui.helpers import adapter_dialogue_ecran

    dialogue = QDialog(parent)
    dialogue.setWindowTitle(titre)
    adapter_dialogue_ecran(dialogue, 620, 200, largeur_min=360, hauteur_min=160)
    disposition = QVBoxLayout(dialogue)
    libelle = QLabel(question, dialogue)
    libelle.setWordWrap(True)
    disposition.addWidget(libelle)
    options.setdefault("titre", titre)
    champ = ChampEmplacement(texte, dialogue, **options)
    disposition.addWidget(champ)
    disposition.addStretch(1)
    boutons = QDialogButtonBox(dialogue)
    valider = boutons.addButton("Valider", QDialogButtonBox.AcceptRole)
    annuler = boutons.addButton("Annuler", QDialogButtonBox.RejectRole)
    apply_button_style_to_widget(valider, "primary")
    apply_button_style_to_widget(annuler, "secondary")
    boutons.accepted.connect(dialogue.accept)
    boutons.rejected.connect(dialogue.reject)
    disposition.addWidget(boutons)

    def suivre(_texte=""):
        verdict = champ.verdict()
        valider.setEnabled(verdict.accepte and bool(champ.text().strip()))
        valider.setToolTip("" if verdict.accepte else verdict.message)

    champ.textChanged.connect(suivre)
    suivre()
    champ.lineEdit().setFocus()
    champ.lineEdit().selectAll()
    if dialogue.exec() != QDialog.Accepted:
        return None
    return champ.verdict().chemin or champ.text().strip()
