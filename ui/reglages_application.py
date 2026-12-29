"""ui/reglages_application.py — onglet « Application » du dialogue Réglages.

Regroupe ce qui relève de l'**application elle-même sur ce PC**, par opposition
aux réglages du serveur actif (`config.json`, par profil) qui occupent l'autre
onglet :

* le **verrou maître** (`core/vault.Vault`) : l'activer, changer son mot de
  passe, l'oublier pour la session (`lock()`), le désactiver ;
* la préférence **« mémoriser le mot de passe SSH »**, qui n'a de sens qu'avec
  le verrou activé (elle décide juste si le secret est écrit dans le coffre) ;
* les **fichiers locaux** (brique 18) : état de la protection (trousseau du système), dossier de
  données, export chiffré par mot de passe pour migrer de PC (et son inverse,
  « Déchiffrer un export… »).

Ces trois blocs vivaient sur la page « Sécurité », qui mélangeait alors du
réglage d'app et du contrôle d'accès SSH côté serveur. La page Sécurité ne
garde désormais que les clés `authorized_keys`.
"""
from __future__ import annotations

import os
import sys

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from common_styles import COLORS, apply_button_style_to_widget
from core.fichiers_proteges import (
    cles_locales,
    contenu_zip,
    dechiffrer_export,
    dossier_donnees,
    exporter_en_clair,
    fichiers_locaux,
    importer_zip,
    nom_export_du_jour,
    proteger_existants,
    MECANISME_DPAPI,
    MECANISME_TROUSSEAU,
    mecanisme_actif,
    protection_disponible,
)
from core.cles_ssh import verrouiller_permissions_cle_privee
from core.journal import journal
from core.profils import CHAMPS_CHEMIN_CLE, rattacher_cles_importees
from custom_widgets import ToggleSwitch
from ui.helpers import FlowLayout, ZoneDefilante, adapter_dialogue_ecran, confirm_action, show_error


class _DialogueMotsDePasse(QDialog):
    """Petit dialogue de N champs masqués (activation / changement de mot de passe)."""

    def __init__(self, parent, titre: str, labels: list[str]):
        super().__init__(parent)
        self.setWindowTitle(titre)
        adapter_dialogue_ecran(self, 420, 220, largeur_min=320, hauteur_min=180)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self._edits: list[QLineEdit] = []
        for label in labels:
            edit = QLineEdit()
            edit.setEchoMode(QLineEdit.Password)
            form.addRow(label, edit)
            self._edits.append(edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox()
        ok = buttons.addButton("Valider", QDialogButtonBox.AcceptRole)
        cancel = buttons.addButton("Annuler", QDialogButtonBox.RejectRole)
        apply_button_style_to_widget(ok, "success")
        apply_button_style_to_widget(cancel, "secondary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _values(self) -> list[str]:
        return [edit.text() for edit in self._edits]

    @classmethod
    def demander(cls, parent, titre: str, labels: list[str]) -> list[str] | None:
        dialog = cls(parent, titre, labels)
        if dialog.exec() == QDialog.Accepted:
            return dialog._values()
        return None


def _carte() -> QFrame:
    card = QFrame()
    card.setStyleSheet(
        f"QFrame {{ background:{COLORS['card_bg']}; border:1px solid "
        f"{COLORS['border']}; border-radius:8px; }}"
    )
    return card


class OngletApplication(QWidget):
    """Onglet « Application » : verrou, mémo mot de passe SSH, fichiers locaux."""

    def __init__(self, config, vault, relancer=None):
        super().__init__()
        self._config = config
        self._vault = vault
        # Rappel du dialogue Réglages : le fermer SANS enregistrer puis relancer
        # l'application (après un import). Absent (test) : message seul.
        self._relancer = relancer
        self._build()
        self._refresh_etat()

    # ------------------------------------------------------------------ UI
    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = ZoneDefilante()
        outer.addWidget(scroll)
        layout = scroll.nouveau_contenu(marges=(4, 4, 4, 4), espacement=12)

        layout.addWidget(self._carte_verrou())
        layout.addWidget(self._carte_memo_ssh())
        layout.addWidget(self._carte_fichiers())
        layout.addStretch(1)

    def _carte_verrou(self) -> QWidget:
        card = _carte()
        v = QVBoxLayout(card)
        v.setContentsMargins(16, 12, 16, 12)
        v.setSpacing(10)

        row = QHBoxLayout()
        caption = QLabel("Verrou de l'application")
        caption.setStyleSheet(f"color:{COLORS['text_secondary']}; border:none;")
        row.addWidget(caption)
        self._state_label = QLabel("—")
        self._state_label.setStyleSheet(
            f"color:{COLORS['text_primary']}; font-weight:700; border:none;"
        )
        row.addWidget(self._state_label)
        row.addStretch(1)
        v.addLayout(row)

        aide = QLabel(
            "Le verrou protège l'ouverture de l'application par un mot de passe "
            "maître (l'appli donne un accès root au serveur). Il est optionnel. "
            "Une fois activé, vous pouvez mémoriser le mot de passe SSH, chiffré "
            "sur ce PC, au lieu de le retaper à chaque lancement.\n\n"
            "Le mot de passe maître n'est jamais stocké en clair et n'est pas "
            "récupérable : si vous l'oubliez pour de bon, il faudra désactiver le "
            "verrou (vous perdrez les mots de passe mémorisés)."
        )
        aide.setWordWrap(True)
        aide.setStyleSheet(f"color:{COLORS['text_light']}; border:none;")
        v.addWidget(aide)

        # Quatre boutons : en une seule rangée ils imposaient leur largeur à tout
        # l'onglet (texte et boutons rognés à droite) ; ils passent à la ligne.
        buttons = FlowLayout(espacement=8)
        self._enable_btn = QPushButton("Activer le verrou")
        apply_button_style_to_widget(self._enable_btn, "success")
        self._enable_btn.clicked.connect(self._enable)
        buttons.addWidget(self._enable_btn)

        self._change_btn = QPushButton("Changer le mot de passe")
        apply_button_style_to_widget(self._change_btn, "secondary")
        self._change_btn.clicked.connect(self._change)
        buttons.addWidget(self._change_btn)

        self._oublier_btn = QPushButton("Oublier le mot de passe")
        apply_button_style_to_widget(self._oublier_btn, "secondary")
        self._oublier_btn.setToolTip(
            "Referme le verrou pour cette session sans rien supprimer : les "
            "secrets redeviennent illisibles jusqu'à votre prochaine saisie du "
            "mot de passe maître. Évite d'avoir à désactiver le verrou et "
            "relancer l'application."
        )
        self._oublier_btn.clicked.connect(self._oublier)
        buttons.addWidget(self._oublier_btn)

        self._disable_btn = QPushButton("Désactiver le verrou")
        apply_button_style_to_widget(self._disable_btn, "danger")
        self._disable_btn.clicked.connect(self._disable)
        buttons.addWidget(self._disable_btn)
        v.addLayout(buttons)
        return card

    def _carte_memo_ssh(self) -> QWidget:
        card = _carte()
        v = QVBoxLayout(card)
        v.setContentsMargins(16, 12, 16, 12)

        row = QHBoxLayout()
        self._ssh_toggle = ToggleSwitch(checked=False)
        self._ssh_toggle.toggled.connect(self._on_remember_toggled)
        row.addWidget(self._ssh_toggle)
        label = QLabel("Mémoriser le mot de passe SSH (chiffré)")
        label.setStyleSheet("border:none;")
        row.addWidget(label)
        row.addStretch(1)
        v.addLayout(row)

        self._ssh_hint = QLabel()
        self._ssh_hint.setWordWrap(True)
        self._ssh_hint.setStyleSheet(f"color:{COLORS['text_light']}; border:none;")
        v.addWidget(self._ssh_hint)
        return card

    def _carte_fichiers(self) -> QWidget:
        """Section « Fichiers locaux » (brique 18) : état, dossier, export."""
        card = _carte()
        v = QVBoxLayout(card)
        v.setContentsMargins(16, 12, 16, 12)
        v.setSpacing(10)

        row = QHBoxLayout()
        caption = QLabel("Fichiers locaux")
        caption.setStyleSheet(f"color:{COLORS['text_secondary']}; border:none;")
        row.addWidget(caption)
        protege = protection_disponible()
        # Libellé selon le mécanisme réellement utilisé (trousseau, DPAPI en
        # repli sous Windows, ou rien : fichiers en clair).
        mecanisme = mecanisme_actif() if protege else None
        if mecanisme == MECANISME_TROUSSEAU:
            libelle = ("protégés par le Gestionnaire d'identifiants Windows"
                       if sys.platform == "win32"
                       else "protégés par le trousseau du système")
        elif mecanisme == MECANISME_DPAPI:
            libelle = "protégés par votre compte Windows (DPAPI)"
        else:
            libelle = "stockés en clair (aucun trousseau disponible)"
        etat = QLabel(libelle)
        etat.setStyleSheet(
            f"color:{COLORS['success'] if protege else COLORS['warning']}; "
            f"font-weight:700; border:none;"
        )
        row.addWidget(etat)
        row.addStretch(1)
        v.addLayout(row)

        chemin_row = QHBoxLayout()
        chemin = QLabel(dossier_donnees())
        chemin.setWordWrap(True)
        chemin.setTextInteractionFlags(
            chemin.textInteractionFlags() | Qt.TextSelectableByMouse
        )
        chemin.setStyleSheet(f"color:{COLORS['text_light']}; border:none;")
        chemin_row.addWidget(chemin, 1)
        ouvrir = QPushButton("Ouvrir le dossier")
        apply_button_style_to_widget(ouvrir, "secondary")
        ouvrir.clicked.connect(self._ouvrir_dossier)
        chemin_row.addWidget(ouvrir)
        v.addLayout(chemin_row)

        self._inclure_cles = QCheckBox("Inclure mes clés privées SSH")
        self._inclure_cles.setChecked(False)   # décochée par défaut : voir l'aide
        self._inclure_cles.setStyleSheet("border:none;")
        v.addWidget(self._inclure_cles)

        export_row = FlowLayout(espacement=8)
        exporter = QPushButton("Exporter…")
        apply_button_style_to_widget(exporter, "danger")
        exporter.clicked.connect(self._exporter)
        export_row.addWidget(exporter)
        importer = QPushButton("Importer un export…")
        apply_button_style_to_widget(importer, "secondary")
        importer.clicked.connect(self._importer)
        export_row.addWidget(importer)
        v.addLayout(export_row)

        aide = QLabel(
            "L'export sert à changer de PC : la protection étant liée à votre session "
            "Windows, les fichiers ne seraient pas lisibles ailleurs — l'export "
            "les déchiffre donc, mais le fichier obtenu est protégé par un mot de "
            "passe que vous choisissez (jamais mémorisé nulle part). Sur le nouveau PC : "
            "« Importer un export… » avec ce mot de passe écrit directement les "
            "fichiers dans le dossier de données (plus besoin de dézipper à la "
            "main) ; l'application redémarre ensuite d'elle-même pour ouvrir les "
            "serveurs importés — les fichiers sont re-protégés automatiquement.\n\n"
            "Sans le mot de passe, le fichier exporté ne se lit pas : traite-le "
            "quand même comme un document sensible et efface-le une fois la "
            "migration faite.\n\n"
            "Les clés privées SSH ne sont PAS dans l'export par défaut : une clé "
            "privée en clair ouvre un shell sur votre serveur, c'est bien plus "
            "dangereux que la cartographie. Sans elles, la connexion ne "
            "fonctionnera pas sur le nouveau PC tant que vous ne les aurez pas "
            "recopiées à la main (elles vivent dans « ~/.ssh/gestionnaire_serveur », "
            "et pour celles créées avant le 27/12/2026 dans « cles/ » du dossier "
            "de données et « ~/.ssh/id_gestionnaire »). Cochez la case pour "
            "les emporter dans l'export lors d'une migration volontaire."
        )
        aide.setWordWrap(True)
        aide.setStyleSheet(f"color:{COLORS['text_light']}; border:none;")
        v.addWidget(aide)
        return card

    # ------------------------------------------------------------- état
    def _chemins_cles_profils(self) -> list[str]:
        """Les chemins de clé de ce PC (`CHAMPS_CHEMIN_CLE`) de CHAQUE profil (brique 66).

        Quelqu'un qui change de PC emmène tous ses serveurs, pas seulement
        l'actif. Doublons éliminés ; chemins vides et fichiers absents sont
        écartés par `cles_locales`.
        """
        vus: list[str] = []
        for profil in self._config.profils():
            for champ in CHAMPS_CHEMIN_CLE:
                chemin = str(profil.get(champ) or "").strip()
                if chemin and chemin not in vus:
                    vus.append(chemin)
        return vus

    def _refresh_etat(self):
        # Libellé de la case « inclure mes clés » : nombre réel de fichiers
        # détectés (tous profils).
        try:
            n = len(cles_locales(self._chemins_cles_profils()))
        except Exception:  # noqa: BLE001
            n = 0
        self._inclure_cles.setText(
            f"Inclure mes clés privées SSH ({n} fichier{'s' if n > 1 else ''})"
            if n else "Inclure mes clés privées SSH (aucune détectée)"
        )
        self._inclure_cles.setEnabled(n > 0)

        enabled = self._vault is not None and self._vault.is_enabled()
        unlocked = self._vault is not None and self._vault.is_unlocked()
        if self._vault is None:
            self._state_label.setText("indisponible")
        elif not enabled:
            self._state_label.setText("désactivé")
        else:
            self._state_label.setText("activé — ouvert" if unlocked
                                      else "activé — fermé")
        self._state_label.setStyleSheet(
            f"color:{COLORS['success'] if enabled else COLORS['text_secondary']}; "
            f"font-weight:700; border:none;"
        )

        self._enable_btn.setEnabled(self._vault is not None and not enabled)
        self._change_btn.setEnabled(enabled)
        self._oublier_btn.setEnabled(unlocked)
        self._disable_btn.setEnabled(enabled)

        # Toggle « mémoriser » : actif seulement si le verrou est ouvert.
        remember = bool(self._config.get("remember_ssh_password")) and unlocked
        self._ssh_toggle.blockSignals(True)
        self._ssh_toggle.setChecked(remember)
        self._ssh_toggle.blockSignals(False)
        self._ssh_toggle.setEnabled(unlocked)
        self._ssh_hint.setText(
            "Le mot de passe sera mémorisé, chiffré, à la prochaine connexion SSH réussie."
            if unlocked
            else "Activez d'abord le verrou pour pouvoir mémoriser le mot de passe SSH."
        )

    # ------------------------------------------------- actions du verrou
    def _enable(self):
        if self._vault is None:
            return
        values = _DialogueMotsDePasse.demander(
            self, "Activer le verrou", ["Nouveau mot de passe", "Confirmation"]
        )
        if values is None:
            return
        nouveau, confirmation = values
        if not nouveau:
            show_error(self, "Mot de passe vide", "Choisissez un mot de passe maître.")
            return
        if nouveau != confirmation:
            show_error(self, "Confirmation", "Les deux mots de passe diffèrent.")
            return
        self._vault.enable(nouveau)
        journal.info("Verrou de l'application activé.")
        self._refresh_etat()

    def _change(self):
        if self._vault is None:
            return
        values = _DialogueMotsDePasse.demander(
            self, "Changer le mot de passe",
            ["Mot de passe actuel", "Nouveau mot de passe", "Confirmation"],
        )
        if values is None:
            return
        actuel, nouveau, confirmation = values
        if not nouveau:
            show_error(self, "Mot de passe vide", "Choisissez un nouveau mot de passe.")
            return
        if nouveau != confirmation:
            show_error(self, "Confirmation", "Les deux mots de passe diffèrent.")
            return
        if not self._vault.change_password(actuel, nouveau):
            show_error(self, "Mot de passe incorrect", "Le mot de passe actuel est faux.")
            return
        journal.info("Mot de passe maître changé.")
        self._refresh_etat()

    def _oublier(self):
        """Referme le coffre pour la session (`vault.lock()`), sans rien effacer.

        Avant, oublier le mot de passe maître en cours de session imposait de
        désactiver le verrou, fermer l'appli et la rouvrir.
        """
        if self._vault is None or not self._vault.is_unlocked():
            return
        if not confirm_action(
            self, "Oublier le mot de passe maître",
            "Refermer le verrou pour cette session ? Les secrets mémorisés "
            "(mot de passe SSH…) redeviendront illisibles jusqu'à votre prochaine "
            "saisie du mot de passe maître.\n\n"
            "Le verrou reste activé : aucun fichier n'est supprimé.",
            "# action locale — la clé de déchiffrement est retirée de la mémoire",
        ):
            return
        self._vault.lock()
        journal.info("Verrou refermé (mot de passe maître oublié pour la session).")
        self._refresh_etat()

    def _disable(self):
        if self._vault is None:
            return
        if not confirm_action(
            self,
            "Désactiver le verrou",
            "Désactiver le verrou et supprimer les secrets mémorisés "
            "(dont le mot de passe SSH) ?",
            "# suppression de vault.meta et vault.enc, sur ce PC",
            danger=True,
        ):
            return
        self._vault.disable()
        self._config.set("remember_ssh_password", False)
        journal.info("Verrou de l'application désactivé.")
        self._refresh_etat()

    # ------------------------------------------------- mémo mot de passe SSH
    def _on_remember_toggled(self, checked: bool):
        self._config.set("remember_ssh_password", bool(checked))
        if not checked and self._vault is not None and self._vault.is_unlocked():
            try:
                self._vault.set_secret("ssh_password", "")
            except Exception:  # noqa: BLE001 — non bloquant
                pass
        self._refresh_etat()

    # ------------------------------------------------- fichiers locaux
    def _ouvrir_dossier(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(dossier_donnees()))

    def _exporter(self):
        """Export chiffré par mot de passe des fichiers locaux déchiffrés."""
        fichiers = fichiers_locaux()
        if not fichiers:
            show_error(self, "Rien à exporter",
                       "Aucun fichier local n'a encore été créé.")
            return
        liste = "\n".join(relatif for _, relatif in fichiers)
        cles = cles_locales(self._chemins_cles_profils())
        inclure = self._inclure_cles.isChecked()

        if inclure and cles:
            bloc = "\n".join(f"  {cible}" for _, cible in cles)
            detail_cles = (
                f"\n\nET tes clés privées SSH ({len(cles)} fichier(s)) :\n{bloc}\n"
                "⚠ Une clé privée dans cet export ouvre un shell sur votre "
                "serveur : traite ce fichier comme un mot de passe, et efface-le "
                "dès la migration faite."
            )
        elif cles:
            detail_cles = (
                f"\n\nPAS vos clés privées SSH ({len(cles)} fichier(s) détecté(s)) : "
                "sur le nouveau PC, la connexion ne fonctionnera pas tant que vous "
                "ne les aurez pas recopiées à la main (elles vivent dans "
                "« ~/.ssh/gestionnaire_serveur », ou pour les plus anciennes dans "
                "« cles/ » et « ~/.ssh/id_gestionnaire »). Cochez « Inclure mes clés "
                "privées SSH » pour les emporter."
            )
        else:
            detail_cles = (
                "\n\nAucune clé privée SSH locale détectée : ce profil se "
                "connecte sans doute par mot de passe."
            )
        description = (
            "Écrire une copie de vos fichiers de configuration dans un export "
            "protégé par un mot de passe (à choisir juste après), pour migrer "
            "vers un autre PC.\n\n"
            "Il contiendra (les mots de passe mémorisés restent en plus chiffrés par "
            f"votre mot de passe maître) :\n{liste}{detail_cles}"
        )
        if not confirm_action(self, "Exporter", description,
                              "# action locale (sur ce PC) — aucune commande n'est "
                              "envoyée au serveur", danger=True):
            return
        values = _DialogueMotsDePasse.demander(
            self, "Mot de passe de l'export", ["Mot de passe", "Confirmation"]
        )
        if values is None:
            return
        mot_de_passe, confirmation = values
        if not mot_de_passe:
            show_error(self, "Mot de passe vide",
                       "Choisissez un mot de passe pour protéger l'export.")
            return
        if mot_de_passe != confirmation:
            show_error(self, "Confirmation", "Les deux mots de passe diffèrent.")
            return
        defaut = os.path.join(os.path.expanduser("~"), nom_export_du_jour())
        chemin, _ = QFileDialog.getSaveFileName(
            self, "Enregistrer l'export", defaut, "Export chiffré (*.gs-export)"
        )
        if not chemin:
            return
        try:
            inclus = exporter_en_clair(chemin, cles=cles if inclure else None,
                                       mot_de_passe=mot_de_passe)
        except OSError as exc:
            show_error(self, "Export impossible", str(exc))
            return
        journal.info(f"Export chiffré de {len(inclus)} fichier(s) vers {chemin}.")
        QMessageBox.information(
            self, "Export terminé",
            f"{len(inclus)} fichier(s) exportés (chiffrés) dans :\n{chemin}\n\n"
            "Sur le nouveau PC : « Importer un export… » avec ce mot de passe."
            + ("" if inclure else
               "\n\nLes clés privées SSH ne sont PAS dans cet export."),
        )

    def _importer(self):
        """Déchiffre un export et écrit son contenu dans le dossier de données.

        Plus de dézippage à la main : `importer_zip` écrit directement, puis
        `proteger_existants` reprotège aussitôt ce qui vient d'arriver en clair.
        Un fichier déjà présent sur ce PC (même nom relatif) serait écrasé —
        `confirm_action` le montre AVANT d'écrire quoi que ce soit.
        """
        chemin, _ = QFileDialog.getOpenFileName(
            self, "Choisir l'export chiffré", os.path.expanduser("~"),
            "Export chiffré (*.gs-export);;Tous les fichiers (*)"
        )
        if not chemin:
            return
        try:
            with open(chemin, "rb") as fh:
                contenu = fh.read()
        except OSError as exc:
            show_error(self, "Lecture impossible", str(exc))
            return
        values = _DialogueMotsDePasse.demander(
            self, "Mot de passe de l'export", ["Mot de passe"]
        )
        if values is None:
            return
        (mot_de_passe,) = values
        zip_bytes = dechiffrer_export(contenu, mot_de_passe)
        if zip_bytes is None:
            show_error(self, "Déchiffrement impossible",
                       "Mot de passe incorrect, ou fichier non reconnu.")
            return
        noms = contenu_zip(zip_bytes)
        if noms is None:
            show_error(self, "Fichier corrompu",
                       "Le contenu déchiffré n'est pas un export valide.")
            return

        # Dossier de la configuration EN COURS, pas `dossier_donnees()` : en
        # `--fake` c'est `simulation/`, et l'import ne doit jamais écrire dans
        # la vraie configuration pendant une démonstration (relecture PR 10, F3).
        dossier = self._dossier_import()
        existants = {relatif for _, relatif in fichiers_locaux(dossier)}
        ecrases = sorted(existants & set(noms))
        liste = "\n".join(noms)
        if ecrases:
            bloc = "\n".join(f"  {nom}" for nom in ecrases)
            detail = (
                f"\n\n⚠ ÉCRASERA {len(ecrases)} fichier(s) déjà présents sur ce "
                f"PC (remplacés par le contenu de l'export) :\n{bloc}"
            )
        else:
            detail = "\n\nAucun fichier existant sur ce PC ne sera écrasé."
        description = (
            "Écrire le contenu de cet export directement dans le dossier de "
            f"données de l'application :\n{liste}{detail}\n\n"
            "Les Réglages se fermeront ensuite SANS enregistrer (les "
            "modifications des autres onglets seront abandonnées), puis "
            "l'application redémarrera."
        )
        if not confirm_action(self, "Importer un export", description,
                              "# action locale (sur ce PC) — aucune commande n'est "
                              "envoyée au serveur", danger=bool(ecrases)):
            return
        try:
            ecrits = importer_zip(zip_bytes, dossier)
        except (OSError, ValueError) as exc:
            show_error(self, "Import impossible", str(exc))
            return
        proteger_existants(dossier)
        # 28/12/2026 — profil importé « vide » au lancement suivant : la fenêtre
        # en cours gardait en mémoire la configuration d'AVANT l'import, et le
        # moindre enregistrement (« Enregistrer » de ces Réglages, un thème…)
        # réécrivait ce config.json vierge par-dessus celui qu'on venait
        # d'importer. Le coffre, lui, n'était pas réécrit : d'où un mot de
        # passe maître demandé sur une application sans serveur.
        # 1) la mémoire reprend ce qui est sur le disque ; 2) le coffre de la
        # session est refermé (sa clé est celle de l'ancien vault.enc) ;
        # 3) l'application redémarre, seule façon sûre que chaque page relise
        # tout.
        try:
            self._config.load()
        except Exception as exc:  # noqa: BLE001 — l'import est déjà écrit
            journal.err(f"Relecture de la configuration importée impossible : {exc}")
        if self._vault is not None:
            self._vault.lock()
        cles_corrigees = self._rattacher_cles(ecrits, dossier)
        journal.info(f"Import de {len(ecrits)} fichier(s) depuis {chemin}.")
        detail_cles = (
            f"\n\n{cles_corrigees} chemin(s) de clé SSH remis sur les clés "
            "importées (le chemin de l'ancien PC n'existe pas ici)."
            if cles_corrigees else ""
        )
        if self._relancer is None:
            QMessageBox.information(
                self, "Import terminé",
                f"{len(ecrits)} fichier(s) écrits dans le dossier de données."
                f"{detail_cles}\n\nRedémarrez l'application pour que les "
                "serveurs importés apparaissent.",
            )
            return
        QMessageBox.information(
            self, "Import terminé",
            f"{len(ecrits)} fichier(s) écrits dans le dossier de données."
            f"{detail_cles}\n\nL'application va redémarrer pour ouvrir les "
            "serveurs importés.",
        )
        self._relancer()

    def _dossier_import(self) -> str:
        """Dossier où l'import écrit : celui du config.json en cours."""
        try:
            return os.path.dirname(os.path.abspath(self._config.path))
        except (AttributeError, TypeError):
            return dossier_donnees()

    def _rattacher_cles(self, ecrits: list[str], dossier: str) -> int:
        """Clés privées arrivées par l'import : protégées, puis citées par les
        profils dont le chemin (celui de l'ancien PC) n'existe pas ici.
        Retourne le nombre de chemins corrigés. Jamais bloquant."""
        racine = dossier
        cles = [os.path.join(racine, *relatif.split("/"))
                for relatif in ecrits if relatif.startswith("cles/")]
        privees = [c for c in cles if not c.lower().endswith(".pub")]
        for cle in privees:
            try:
                verrouiller_permissions_cle_privee(cle)
            except (OSError, ValueError) as exc:
                journal.err(f"Protection de la clé importée {os.path.basename(cle)} "
                            f"impossible : {exc}")
        if not privees:
            return 0
        try:
            corrections = rattacher_cles_importees(
                self._config.profils(), privees, os.path.isfile)
            for profil_id, valeurs in corrections.items():
                self._config.regler_profil(profil_id, valeurs)
        except (OSError, KeyError) as exc:
            journal.err(f"Chemins des clés importées non corrigés : {exc}")
            return 0
        return sum(len(v) for v in corrections.values())
