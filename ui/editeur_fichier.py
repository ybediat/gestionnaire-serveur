"""ui/editeur_fichier.py — le dialogue « Éditer un fichier du serveur » (brique 70).

La Console refuse `nano` (programme plein écran, illisible dans un
`QPlainTextEdit`) : voici l'alternative. Un chemin, un contenu, deux boutons.
Toute la logique — scripts, gardes, analyse des réponses — vit dans
`core/edition_fichier.py`, testée sans Qt ; ce fichier ne fait que l'habiller et
enchaîner deux `run_async`.

Trois portes d'entrée l'ouvrent : le bouton de la page Console, le bouton
« Écrire ce fichier sur le serveur… » d'un bloc à coller de parcours, et
l'explorateur d'un stockage d'application. Dans ce dernier cas,
`racine_autorisee` empêche le champ de chemin de sortir du stockage parcouru.
Pour un parcours, `contenu_propose` porte le texte du bloc, déjà substitué.

Deux règles de conduite, décidées avec Yannis le 06/09/2026 :

* **on avertit, on ne bloque pas** — l'éditeur est le prolongement de la
  Console, qui assume le « zéro friction » (brique 11). Un fichier délicat
  affiche un bandeau, jamais un refus ;
* **on n'écrase jamais en douce** — si le fichier existe déjà, c'est SON contenu
  qui s'affiche, pas celui que le parcours propose ; le remplacer demande un
  clic explicite.
"""
from __future__ import annotations

import posixpath

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QTextCursor
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from common_styles import COLORS, apply_button_style_to_widget
from core.edition_fichier import (
    ErreurEdition,
    LectureFichier,
    MAX_SAUVEGARDES,
    analyser_ecriture,
    analyser_lecture,
    build_ecriture_cmd,
    build_lecture_cmd,
    chemin_sauvegarde,
    contenu_ecrit,
    empreinte,
    horodatage,
    motif_prudence,
    nom_validateur,
    normaliser,
    resume_diff,
    resume_ecriture,
    valider_chemin,
)
from ui.helpers import adapter_dialogue_ecran, confirm_action, preparer_sudo, show_error


class _ZoneEdition(QPlainTextEdit):
    """Zone de texte avec indentation de type éditeur de code."""

    LARGEUR_INDENTATION = 4

    @staticmethod
    def _desindenter_ligne(texte: str) -> str:
        if texte.startswith("\t"):
            return texte[1:]

        espaces = len(texte) - len(texte.lstrip(" "))
        if not espaces:
            return texte
        retrait = min(espaces, _ZoneEdition.LARGEUR_INDENTATION)
        return texte[retrait:]

    def _modifier_lignes_selectionnees(self, desindenter: bool) -> None:
        curseur = self.textCursor()
        debut = min(curseur.anchor(), curseur.position())
        fin = max(curseur.anchor(), curseur.position())

        premier = self.document().findBlock(debut)
        dernier = self.document().findBlock(fin)
        # Une sélection qui finit exactement au début de la ligne suivante ne
        # doit pas modifier cette ligne supplémentaire.
        if fin > debut and dernier.position() == fin:
            dernier = dernier.previous()

        lignes = []
        bloc = premier
        while bloc.isValid():
            lignes.append(bloc.text())
            if bloc == dernier:
                break
            bloc = bloc.next()

        if desindenter:
            nouvelles = [self._desindenter_ligne(ligne) for ligne in lignes]
        else:
            prefixe = " " * self.LARGEUR_INDENTATION
            nouvelles = [prefixe + ligne for ligne in lignes]

        remplacement = "\n".join(nouvelles)
        position_premiere_ligne = premier.position()
        position_fin_derniere_ligne = dernier.position() + len(dernier.text())
        edition = QTextCursor(self.document())
        edition.beginEditBlock()
        edition.setPosition(position_premiere_ligne)
        edition.setPosition(position_fin_derniere_ligne, QTextCursor.KeepAnchor)
        edition.insertText(remplacement)
        edition.endEditBlock()

        # Conserver les lignes touchées sélectionnées rend les Tab successifs
        # naturels, comme dans un éditeur de code.
        selection = self.textCursor()
        selection.setPosition(position_premiere_ligne)
        selection.setPosition(
            position_premiere_ligne + len(remplacement), QTextCursor.KeepAnchor
        )
        self.setTextCursor(selection)

    def _desindenter_ligne_courante(self) -> None:
        curseur = self.textCursor()
        bloc = curseur.block()
        texte = bloc.text()
        nouveau = self._desindenter_ligne(texte)
        retrait = len(texte) - len(nouveau)
        if not retrait:
            return

        position = curseur.position()
        edition = QTextCursor(self.document())
        edition.beginEditBlock()
        edition.setPosition(bloc.position())
        edition.setPosition(bloc.position() + retrait, QTextCursor.KeepAnchor)
        edition.removeSelectedText()
        edition.endEditBlock()
        curseur.setPosition(max(bloc.position(), position - retrait))
        self.setTextCursor(curseur)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - API Qt
        modificateurs = event.modifiers()
        retour_tab = event.key() == Qt.Key_Backtab or (
            event.key() == Qt.Key_Tab
            and bool(modificateurs & Qt.ShiftModifier)
        )
        tab = event.key() == Qt.Key_Tab and not retour_tab
        raccourci_systeme = bool(
            modificateurs
            & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)
        )

        if (tab or retour_tab) and not raccourci_systeme:
            curseur = self.textCursor()
            if curseur.hasSelection():
                self._modifier_lignes_selectionnees(retour_tab)
            elif retour_tab:
                self._desindenter_ligne_courante()
            else:
                largeur = self.LARGEUR_INDENTATION
                nombre = largeur - (curseur.positionInBlock() % largeur)
                curseur.insertText(" " * nombre)
                self.setTextCursor(curseur)
            event.accept()
            return

        super().keyPressEvent(event)


class EditeurFichier(QDialog):
    """Ouvre, modifie et réécrit un fichier texte du serveur."""

    def __init__(
        self,
        parent,
        ssh,
        chemin: str = "",
        contenu_propose: str = "",
        services=None,
        racine_autorisee: str = "",
    ):
        super().__init__(parent)
        self._ssh = ssh
        self._services = services
        self._contenu_propose = contenu_propose or ""
        self._racine_autorisee = (
            posixpath.normpath(racine_autorisee)
            if posixpath.isabs(racine_autorisee or "")
            else ""
        )

        # État de la session d'édition, remis à zéro à chaque ouverture.
        self._chemin = ""          # chemin réellement ouvert (validé)
        self._sha = ""             # empreinte vue à l'ouverture (garde n°1)
        self._existait = False
        self._sudo = False         # cette session passe-t-elle par root ?
        self._reference = ""       # contenu tel qu'il est sur le serveur
        self._dossier_inscriptible = False
        self._proprietaire = True
        self._nb_sauvegardes = 0
        self._nb_liens = 1
        self._validateur = ""
        self._validateur_disponible = False
        self._charge = False
        self._busy = False
        self._operation_id = 0
        self._titre_base = "Éditer un fichier du serveur"

        self.setWindowTitle(self._titre_base)
        self.setModal(True)
        self.setSizeGripEnabled(True)
        adapter_dialogue_ecran(self, 880, 620, largeur_min=400, hauteur_min=320)
        self._build()

        if chemin:
            self._champ_chemin.setText(chemin)
            self._ouvrir()

    # ------------------------------------------------------------ interface
    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        ligne = QHBoxLayout()
        ligne.addWidget(QLabel("Chemin sur le serveur"))
        # « Parcourir le serveur… » (22/12/2026) : choisir le fichier dans un
        # sélecteur en lecture seule ; la saisie à la main reste possible.
        # Règle FICHIER de core/chemins_serveur.py (un fichier du système n'est
        # qu'un avertissement, affiché sous le champ).
        from core import chemins_serveur
        from ui.champ_emplacement import ChampEmplacement

        config = getattr(self._services, "config", None)
        if self._racine_autorisee:
            # Éditeur borné à un dossier : le sélecteur part de là.
            raccourcis = [("Dossier autorisé", self._racine_autorisee)]
        elif config is not None:
            raccourcis = chemins_serveur.raccourcis(config) + [("/etc", "/etc")]
        else:
            raccourcis = [("/opt/stacks", "/opt/stacks"), ("/srv", "/srv"), ("/etc", "/etc")]
        self._champ_chemin = ChampEmplacement(
            "", self, usage=chemins_serveur.FICHIER, mode="fichier", ssh=self._ssh,
            raccourcis=raccourcis, depart=self._racine_autorisee or raccourcis[0][1],
            titre="Choisir le fichier à ouvrir")
        self._champ_chemin.setPlaceholderText("/opt/stacks/wordpress/uploads.ini")
        self._champ_chemin.lineEdit().returnPressed.connect(self._ouvrir)
        self._champ_chemin.textChanged.connect(self._actualiser_commandes)
        ligne.addWidget(self._champ_chemin, 1)
        self._btn_ouvrir = QPushButton("Ouvrir")
        apply_button_style_to_widget(self._btn_ouvrir, "primary")
        # `clicked` livre un booléen : sans le lambda, il arriverait dans
        # `sudo` — un piège classique, et ici il ferait demander root d'emblée.
        self._btn_ouvrir.clicked.connect(lambda: self._ouvrir())
        ligne.addWidget(self._btn_ouvrir)
        layout.addLayout(ligne)

        self._etat = QLabel(
            "Indiquez un chemin absolu, puis « Ouvrir ». Un fichier qui n'existe "
            "pas encore sera créé à l'enregistrement."
        )
        self._etat.setWordWrap(True)
        self._etat.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(self._etat)

        self._prudence = QLabel()
        self._prudence.setWordWrap(True)
        self._prudence.setVisible(False)
        self._prudence.setStyleSheet(
            f"color:{COLORS['warning']}; border:1px solid {COLORS['warning']}; "
            "border-radius:6px; padding:8px; font-weight:500;"
        )
        layout.addWidget(self._prudence)

        self._zone = _ZoneEdition()
        self._zone.setFont(QFont("Consolas", 10))
        self._zone.setLineWrapMode(QPlainTextEdit.NoWrap)
        self._zone.setTabChangesFocus(False)
        self._zone.setEnabled(False)
        self._zone.textChanged.connect(self._actualiser_commandes)
        self._zone.setStyleSheet(
            f"QPlainTextEdit {{ background:{COLORS['card_bg']}; "
            f"color:{COLORS['text_primary']}; border:1px solid {COLORS['border']}; "
            "border-radius:6px; padding:6px; }"
        )
        layout.addWidget(self._zone, 1)

        bas = QHBoxLayout()
        self._badge_validateur = QLabel()
        self._badge_validateur.setVisible(False)
        bas.addWidget(self._badge_validateur)

        self._btn_proposer = QPushButton("Insérer le contenu proposé")
        apply_button_style_to_widget(self._btn_proposer, "secondary")
        self._btn_proposer.setToolTip(
            "Remplace ce qui est affiché par le contenu proposé par le parcours."
        )
        self._btn_proposer.setVisible(False)
        self._btn_proposer.clicked.connect(self._inserer_proposition)
        bas.addWidget(self._btn_proposer)
        bas.addStretch(1)

        self._btn_enregistrer = QPushButton("Enregistrer")
        apply_button_style_to_widget(self._btn_enregistrer, "primary")
        self._btn_enregistrer.setEnabled(False)
        self._btn_enregistrer.setShortcut("Ctrl+S")
        self._btn_enregistrer.clicked.connect(lambda: self._enregistrer())
        bas.addWidget(self._btn_enregistrer)

        self._btn_fermer = QPushButton("Fermer")
        apply_button_style_to_widget(self._btn_fermer, "secondary")
        self._btn_fermer.clicked.connect(self.reject)
        bas.addWidget(self._btn_fermer)
        layout.addLayout(bas)

    def _dire(self, texte: str) -> None:
        self._etat.setText(texte)

    def _actualiser_badge_validateur(self) -> None:
        if not self._charge:
            self._badge_validateur.setVisible(False)
            return
        nom = nom_validateur(self._validateur)
        if self._validateur_disponible:
            couleur = COLORS["success_log"]
            texte = "● Validateur disponible"
            if nom:
                texte += f" — {nom}"
            aide = (
                f"{nom} contrôlera le fichier temporaire avant son remplacement."
            )
        else:
            couleur = COLORS["warning"]
            texte = "● Validateur indisponible"
            if nom:
                texte += f" — {nom}"
                aide = (
                    f"Le contrôle {nom} n'est pas installé ou accessible sur le "
                    "serveur. Cela n'empêchera pas l'enregistrement."
                )
            else:
                aide = (
                    "Aucun contrôle automatique n'est prévu pour ce type de "
                    "fichier. Cela n'empêchera pas l'enregistrement."
                )
        self._badge_validateur.setText(texte)
        self._badge_validateur.setToolTip(aide)
        self._badge_validateur.setStyleSheet(
            f"color:{couleur}; border:1px solid {couleur}; border-radius:9px; "
            "padding:3px 8px; font-weight:600;"
        )
        self._badge_validateur.setVisible(True)

    def _est_modifie(self) -> bool:
        if not self._charge:
            return False
        contenu, _ = normaliser(self._zone.toPlainText())
        return contenu_ecrit(contenu) != contenu_ecrit(self._reference)

    def _chemin_affiche_est_ouvert(self) -> bool:
        if not self._chemin:
            return False
        try:
            return valider_chemin(self._champ_chemin.text()) == self._chemin
        except ErreurEdition:
            return False

    def _actualiser_commandes(self, *_args) -> None:
        modifie = self._est_modifie()
        self.setWindowTitle(self._titre_base + (" • modifié" if modifie else ""))
        self._btn_ouvrir.setEnabled(not self._busy)
        self._btn_fermer.setEnabled(not self._busy)
        self._btn_proposer.setEnabled(not self._busy)
        self._btn_enregistrer.setEnabled(
            not self._busy
            and self._charge
            and modifie
            and self._chemin_affiche_est_ouvert()
        )

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._champ_chemin.setEnabled(not busy)
        self._zone.setReadOnly(busy)
        self._actualiser_commandes()

    def _commencer_operation(self) -> int | None:
        if self._busy:
            return None
        self._operation_id += 1
        self._set_busy(True)
        return self._operation_id

    def _operation_courante(self, operation_id: int) -> bool:
        return self._busy and operation_id == self._operation_id

    def _confirmer_perte_modifications(self, action: str) -> bool:
        if not self._est_modifie():
            return True
        reponse = QMessageBox.question(
            self,
            "Modifications non enregistrées",
            f"Le texte affiché a été modifié. {action} fera perdre ces "
            "changements. Continuer sans enregistrer ?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        return reponse == QMessageBox.Yes

    def _peut_fermer(self) -> bool:
        if self._busy:
            QMessageBox.information(
                self,
                "Opération en cours",
                "Attendez la fin de la lecture ou de l'enregistrement avant de fermer.",
            )
            return False
        return self._confirmer_perte_modifications("Fermer l'éditeur")

    def reject(self) -> None:
        if self._peut_fermer():
            super().reject()

    def closeEvent(self, event) -> None:
        if self._peut_fermer():
            event.accept()
        else:
            event.ignore()

    # -------------------------------------------------------------- lecture
    def _ouvrir(self, sudo: bool = False) -> None:
        """Lit le fichier (une seule commande) et remplit la zone d'édition."""
        if self._busy or not self._connecte():
            return
        try:
            chemin = valider_chemin(self._champ_chemin.text())
            if self._racine_autorisee and not self._est_dans_racine(chemin):
                raise ErreurEdition(
                    "Depuis cet explorateur, le fichier doit rester dans le stockage "
                    f"« {self._racine_autorisee} »."
                )
            cmd = build_lecture_cmd(
                chemin,
                sudo=sudo,
                racine_autorisee=self._racine_autorisee,
            )
        except ErreurEdition as exc:
            show_error(self, "Chemin invalide", str(exc))
            return

        if not self._confirmer_perte_modifications("Ouvrir un fichier"):
            return

        entree = None
        if sudo:
            cmd, entree = preparer_sudo(self, cmd, self._ssh)
            if cmd is None:
                return

        operation_id = self._commencer_operation()
        if operation_id is None:
            return
        self._dire(f"Lecture de {chemin}…")
        self._ssh.run_async(
            cmd,
            lambda r, op=operation_id, c=chemin, s=sudo: self._apres_lecture(
                r, op, c, s
            ),
            input_data=entree,
        )

    def _apres_lecture(
        self, resultat, operation_id: int, chemin: str, sudo: bool
    ) -> None:
        if not self._operation_courante(operation_id):
            return
        self._set_busy(False)
        if resultat.exit_code != 0:
            self._dire("Lecture impossible.")
            show_error(
                self, "Lecture impossible",
                resultat.stderr or "Le serveur n'a rien répondu.",
            )
            return

        lecture = analyser_lecture(resultat.stdout)
        if lecture.etat == "dossier":
            self._dire("Ce chemin est un dossier.")
            show_error(
                self, "Ce n'est pas un fichier",
                f"{chemin} est un dossier. Indiquez le fichier lui-même, "
                "par exemple en ajoutant « /compose.yaml » au bout.",
            )
            return
        if lecture.etat == "trop_gros":
            self._dire("Fichier trop gros.")
            show_error(
                self, "Fichier trop gros",
                f"{chemin} pèse {lecture.taille // 1024} Kio. Cet éditeur est "
                "fait pour la configuration, pas pour les données : au-delà de "
                "256 Kio, il vaut mieux passer par une vraie session SSH.",
            )
            return
        if lecture.etat == "illisible":
            self._dire("Lecture refusée par le serveur.")
            self._proposer_root(
                f"{chemin} ne vous est pas lisible : il appartient sans doute "
                "à root."
            )
            return
        if lecture.etat == "lien":
            self._dire("Ce chemin est un lien symbolique.")
            cible = lecture.cible_lien or "une cible introuvable"
            show_error(
                self, "Lien symbolique non modifié",
                f"{chemin} pointe vers {cible}. Le remplacer ici casserait "
                "le lien : ouvrez directement sa cible pour la modifier sans "
                "changer la structure du serveur.",
            )
            return
        if lecture.etat == "hors_racine":
            self._dire("Chemin hors du stockage autorisé.")
            show_error(
                self,
                "Sortie du stockage refusée",
                f"Le chemin réel est « {lecture.chemin_reel or chemin} ». Un lien "
                "symbolique dans l'arborescence le fait sortir du stockage autorisé.",
            )
            return
        if lecture.etat == "racine_inaccessible":
            self._dire("Stockage autorisé inaccessible.")
            if not sudo:
                self._proposer_root(
                    "Le chemin réel du stockage n'est pas accessible avec les "
                    "droits actuels."
                )
                return
            show_error(
                self,
                "Stockage inaccessible",
                "Le serveur n'a pas pu résoudre le chemin réel du stockage. "
                "Vérifiez qu'il existe et que ses dossiers sont accessibles.",
            )
            return
        if lecture.etat == "erreur":
            self._dire("Réponse inattendue du serveur.")
            show_error(
                self, "Réponse inattendue",
                "Le serveur n'a pas répondu comme prévu à la lecture. "
                f"Voici ce qu'il a dit :\n\n{resultat.stdout[:2000]}",
            )
            return
        if lecture.etat == "absent":
            if not lecture.inscriptible and not sudo:
                self._proposer_root(
                    f"{chemin} n'existe pas — ou son dossier ne vous est pas "
                    "accessible."
                )
                return
            self._adopter_chemin(chemin, sudo)
            self._ouvrir_absent(lecture)
            return
        if lecture.binaire or lecture.encodage_douteux:
            quoi = ("des octets qui n'ont rien de textuel" if lecture.binaire
                    else "un encodage qui n'est pas de l'UTF-8")
            self._dire("Fichier non éditable ici.")
            show_error(
                self, "Ce fichier n'est pas un fichier texte",
                f"{chemin} contient {quoi}. L'ouvrir puis l'enregistrer "
                "l'abîmerait : cet éditeur ne s'y risque pas.",
            )
            return
        self._adopter_chemin(chemin, sudo)
        self._ouvrir_existant(lecture)

    def _adopter_chemin(self, chemin: str, sudo: bool) -> None:
        self._chemin = chemin
        self._sudo = sudo
        if self._champ_chemin.text() != chemin:
            self._champ_chemin.setText(chemin)

    def _ouvrir_absent(self, lecture: LectureFichier) -> None:
        """Le fichier n'existe pas : on prépare sa création."""
        self._existait = False
        self._sha = ""
        self._reference = ""
        self._dossier_inscriptible = lecture.inscriptible
        self._proprietaire = True
        self._nb_sauvegardes = 0
        self._nb_liens = 1
        self._validateur = lecture.validateur
        self._validateur_disponible = lecture.validateur_disponible
        self._installer_contenu(self._contenu_propose)
        if self._contenu_propose:
            self._dire(
                "Ce fichier n'existe pas encore : le contenu proposé est "
                "pré-rempli ci-dessous. Relisez-le, ajustez-le, puis enregistrez."
            )
        else:
            self._dire(
                "Ce fichier n'existe pas encore. Il sera créé à l'enregistrement, "
                "avec les droits du dossier qui l'accueille."
            )

    def _ouvrir_existant(self, lecture: LectureFichier) -> None:
        contenu, avait_crlf = normaliser(lecture.contenu)
        self._existait = True
        self._sha = lecture.sha
        self._reference = contenu
        self._dossier_inscriptible = lecture.dossier_inscriptible
        self._proprietaire = lecture.proprietaire
        self._nb_sauvegardes = lecture.nb_sauvegardes
        self._nb_liens = lecture.nb_liens
        self._validateur = lecture.validateur
        self._validateur_disponible = lecture.validateur_disponible
        self._installer_contenu(contenu)
        # Le contenu proposé ne s'impose jamais à un fichier qui existe : on
        # offre le geste, on ne le fait pas.
        self._btn_proposer.setVisible(bool(self._contenu_propose))

        details = [f"{lecture.taille} octets"]
        if self._sudo:
            details.append("ouvert avec les droits root")
        elif (
            not lecture.inscriptible
            or not lecture.dossier_inscriptible
            or not lecture.proprietaire
        ):
            details.append(
                "les droits actuels ne permettent pas son remplacement atomique "
                "(l'enregistrement proposera les droits root)"
            )
        if lecture.nb_sauvegardes:
            details.append(
                f"{lecture.nb_sauvegardes} sauvegarde(s) .bak à proximité"
            )
        if lecture.nb_liens > 1:
            details.append(f"{lecture.nb_liens} liens physiques vers le même fichier")
        if avait_crlf:
            details.append("fins de ligne Windows ramenées au format Linux")
        self._dire(f"{self._chemin} — " + ", ".join(details) + ".")

    def _installer_contenu(self, contenu: str) -> None:
        self._charge = True
        self._zone.setPlainText(contenu)
        self._zone.setEnabled(True)
        self._actualiser_prudence()
        self._actualiser_badge_validateur()
        self._actualiser_commandes()

    def _actualiser_prudence(self) -> None:
        avertissements = []
        motif = motif_prudence(self._chemin)
        if motif:
            avertissements.append(motif)
        if self._nb_liens > 1:
            avertissements.append(
                f"Ce fichier possède {self._nb_liens} liens physiques. "
                "L'écriture atomique remplacera ce chemin uniquement ; les autres "
                "liens continueront à pointer vers l'ancienne version."
            )
        self._prudence.setText(
            "⚠ " + "\n\n".join(avertissements) if avertissements else ""
        )
        self._prudence.setVisible(bool(avertissements))

    def _inserer_proposition(self) -> None:
        if not confirm_action(
            self, "Remplacer le contenu affiché",
            "Le contenu actuel du fichier sera remplacé dans l'éditeur par celui "
            "que propose le parcours. Rien n'est encore écrit sur le serveur : "
            "vous pourrez relire avant d'enregistrer.",
            self._contenu_propose,
        ):
            return
        self._zone.setPlainText(self._contenu_propose)

    def _proposer_root(self, motif: str) -> None:
        """Propose de recommencer la lecture avec les droits root."""
        reponse = QMessageBox.question(
            self, "Droits insuffisants",
            f"{motif}\n\nVoulez-vous réessayer avec les droits root (sudo) ?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
        )
        if reponse == QMessageBox.Yes:
            self._ouvrir(sudo=True)

    # ------------------------------------------------------------- écriture
    def _enregistrer(
        self,
        *,
        ignorer_validation: bool = False,
        confirmer: bool = True,
        contenu_impose: str | None = None,
    ) -> None:
        if self._busy or not self._chemin or not self._connecte():
            return
        if not self._chemin_affiche_est_ouvert():
            show_error(
                self,
                "Ouvrez d'abord ce chemin",
                "Le chemin affiché n'est pas celui du texte chargé. Cliquez sur "
                "« Ouvrir » avant de l'enregistrer, ou remettez le chemin précédent.",
            )
            return
        contenu, avait_crlf = normaliser(
            self._zone.toPlainText() if contenu_impose is None else contenu_impose
        )
        if contenu_ecrit(contenu) == contenu_ecrit(self._reference):
            QMessageBox.information(
                self, "Rien à enregistrer",
                "Le fichier est identique à ce que le serveur contient déjà.",
            )
            return

        if not self._sudo and (
            not self._dossier_inscriptible or not self._proprietaire
        ):
            raison = (
                "Le fichier appartient à un autre compte ; une écriture normale "
                "changerait silencieusement son propriétaire."
                if not self._proprietaire else
                "Le dossier n'autorise pas la création de la sauvegarde ni le "
                "remplacement atomique du fichier."
            )
            reponse = QMessageBox.question(
                self, "Droits insuffisants",
                f"{raison} Enregistrer avec les droits root (sudo) ?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
            )
            if reponse != QMessageBox.Yes:
                return
            self._sudo = True
            self._enregistrer(
                ignorer_validation=ignorer_validation,
                confirmer=confirmer,
                contenu_impose=contenu,
            )
            return

        ts = horodatage()
        try:
            cmd = build_ecriture_cmd(
                self._chemin, contenu, ts, sha_attendu=self._sha,
                existait=self._existait,
                sudo=self._sudo,
                racine_autorisee=self._racine_autorisee,
                validateur=self._validateur,
                ignorer_validation=ignorer_validation,
            )
        except ErreurEdition as exc:
            show_error(self, "Enregistrement refusé", str(exc))
            return

        description = [
            f"Écrire {self._chemin} sur le serveur."
            if self._existait else f"Créer {self._chemin} sur le serveur.",
        ]
        if self._existait:
            description.append(
                f"Une copie de l'ancien fichier est gardée sous "
                f"{chemin_sauvegarde(self._chemin, ts)}. L'éditeur conserve "
                f"les {MAX_SAUVEGARDES} versions les plus récentes."
            )
            if self._nb_sauvegardes >= MAX_SAUVEGARDES:
                description.append(
                    f"Il y a déjà {self._nb_sauvegardes} sauvegardes : les plus "
                    "anciennes seront retirées après l'enregistrement."
                )
        if avait_crlf:
            description.append(
                "Les fins de ligne Windows sont ramenées au format Linux."
            )
        motif = motif_prudence(self._chemin)
        avertissement_liens = self._nb_liens > 1
        if motif:
            description.append("⚠ " + motif)
        if avertissement_liens:
            description.append(
                f"⚠ Ce chemin partage actuellement son contenu avec "
                f"{self._nb_liens - 1} autre(s) lien(s) physique(s). Ceux-ci "
                "garderont l'ancienne version."
            )
        description.append("Voici ce qui change :")

        if confirmer and not confirm_action(
            self, "Enregistrer le fichier", "\n\n".join(description),
            resume_diff(self._reference, contenu),
            danger=bool(motif) or avertissement_liens,
        ):
            return

        entree = None
        if self._sudo:
            cmd, entree = preparer_sudo(self, cmd, self._ssh)
            if cmd is None:
                return

        operation_id = self._commencer_operation()
        if operation_id is None:
            return
        self._dire("Enregistrement…")
        self._ssh.run_async(
            cmd,
            lambda r, op=operation_id, c=self._chemin: self._apres_ecriture(
                r, contenu, op, c
            ),
            input_data=entree,
            # La commande CONTIENT le fichier (heredoc imposé par `sudo -S`) :
            # sans ce résumé, un `.env` afficherait ses mots de passe au journal.
            resume=resume_ecriture(self._chemin, contenu),
        )

    def _apres_ecriture(
        self, resultat, contenu: str, operation_id: int, chemin: str
    ) -> None:
        if not self._operation_courante(operation_id):
            return
        self._set_busy(False)
        if chemin != self._chemin:
            self._dire("Réponse d'enregistrement obsolète ignorée.")
            return
        if resultat.exit_code == 0:
            existait_avant = self._existait
            self._reference = contenu
            self._sha = empreinte(contenu)
            self._existait = True
            self._dossier_inscriptible = True
            self._proprietaire = True
            self._nb_liens = 1
            bilan = analyser_ecriture(resultat.stdout)
            if bilan.validateur == self._validateur:
                if bilan.validation == "ok":
                    self._validateur_disponible = True
                elif bilan.validation == "indisponible":
                    self._validateur_disponible = False
            sauvegarde_creee = bool(bilan.sauvegarde) or existait_avant
            self._nb_sauvegardes = max(
                0,
                self._nb_sauvegardes
                + int(sauvegarde_creee)
                - bilan.sauvegardes_supprimees,
            )
            self._btn_proposer.setVisible(bool(self._contenu_propose))
            detail = (
                f" Sauvegarde : {bilan.sauvegarde}." if bilan.sauvegarde else ""
            )
            self._dire(f"{self._chemin} enregistré.{detail}")
            self._actualiser_prudence()
            self._actualiser_badge_validateur()
            self._actualiser_commandes()
            self._tracer(sauvegarde_creee)
            if bilan.sauvegardes_non_supprimees:
                QMessageBox.warning(
                    self, "Fichier enregistré, nettoyage incomplet",
                    "Le fichier et sa nouvelle sauvegarde sont bien enregistrés, "
                    f"mais {bilan.sauvegardes_non_supprimees} ancienne(s) copie(s) "
                    "n'ont pas pu être retirées. Vérifiez les droits du dossier.",
                )
            return

        erreur = resultat.stderr or ""
        self._dire("Enregistrement échoué.")
        echec_validation = analyser_ecriture(erreur)
        if echec_validation.validation == "echec":
            nom = nom_validateur(echec_validation.validateur) or "Le validateur"
            details = "\n".join(
                ligne
                for ligne in erreur.splitlines()
                if not ligne.startswith("VALIDATION|")
            ).strip()
            message = (
                f"{nom} refuse cette configuration. Le fichier actuel n'a pas "
                "été remplacé.\n\n"
            )
            if details:
                message += f"Détail du contrôle :\n{details[:2000]}\n\n"
            message += "Enregistrer quand même, sans refaire la validation ?"
            reponse = QMessageBox.question(
                self,
                "Configuration invalide",
                message,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reponse == QMessageBox.Yes:
                self._enregistrer(
                    ignorer_validation=True,
                    confirmer=False,
                    contenu_impose=contenu,
                )
            else:
                self._dire("Configuration à corriger — rien n'a été écrit.")
            return
        if "CHANGE|" in erreur:
            show_error(
                self, "Le fichier a changé entre-temps",
                f"{self._chemin} n'est plus celui qui a été ouvert : quelqu'un — "
                "ou quelque chose — l'a modifié depuis. Rien n'a été écrit. "
                "Rouvrez-le pour repartir de son contenu actuel.",
            )
            return
        if "ERREUR|dossier absent" in erreur:
            show_error(
                self, "Dossier introuvable",
                f"Le dossier qui doit contenir {self._chemin} n'existe pas. "
                "L'éditeur ne crée pas d'arborescence : créez le dossier "
                "d'abord (la Console sait le faire).",
            )
            return
        if "HORS_RACINE|" in erreur or "racine autorisee inaccessible" in erreur:
            show_error(
                self,
                "Sortie du stockage refusée",
                "Le chemin réel a quitté le stockage autorisé pendant "
                "l'édition. Rien n'a été remplacé.",
            )
            return
        if not self._sudo and (
            "ERREUR|sauvegarde impossible" in erreur
            or "ERREUR|metadonnees impossibles" in erreur
            or "ERREUR|temporaire impossible" in erreur
        ):
            reponse = QMessageBox.question(
                self, "Droits insuffisants",
                "La sauvegarde ou les attributs Unix n'ont pas pu être préservés "
                "avec les droits actuels. "
                "Réessayer l'enregistrement avec les droits root (sudo) ?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
            )
            if reponse == QMessageBox.Yes:
                self._sudo = True
                self._enregistrer()
            return
        if not self._sudo and "ermission" in erreur:
            reponse = QMessageBox.question(
                self, "Droits insuffisants",
                "Le serveur a refusé l'écriture faute de droits. Réessayer avec "
                "les droits root (sudo) ?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
            )
            if reponse == QMessageBox.Yes:
                self._sudo = True
                self._enregistrer()
            return
        show_error(self, "Enregistrement échoué", erreur or "Le serveur n'a rien dit.")

    def _tracer(self, sauvegarde_creee: bool) -> None:
        """Historique (brique 24) : le fait, jamais le contenu."""
        evenement = getattr(self._services, "evenement", None)
        if evenement is None:
            return
        detail = (
            "Une copie de l'ancienne version a été gardée à côté du "
            f"fichier (rotation à {MAX_SAUVEGARDES} versions)."
            if sauvegarde_creee else
            "Le fichier, qui n'existait pas, a été créé."
        )
        evenement(
            "Fichier", f"Fichier modifié : {self._chemin}", "reussite", detail,
        )

    # ------------------------------------------------------------- commodités
    def _connecte(self) -> bool:
        if self._ssh is not None and self._ssh.is_connected():
            return True
        show_error(
            self, "Pas connecté",
            "Connectez-vous au serveur avant d'ouvrir un fichier.",
        )
        return False

    def _est_dans_racine(self, chemin: str) -> bool:
        racine = self._racine_autorisee.rstrip("/") or "/"
        cible = posixpath.normpath(chemin)
        return cible == racine or cible.startswith(racine.rstrip("/") + "/")


def ouvrir_editeur(
    parent,
    ssh,
    chemin: str = "",
    contenu_propose: str = "",
    services=None,
    racine_autorisee: str = "",
) -> None:
    """Ouvre le dialogue. Point d'entrée unique des deux portes d'accès."""
    dialogue = EditeurFichier(
        parent,
        ssh,
        chemin,
        contenu_propose,
        services,
        racine_autorisee,
    )
    dialogue.setAttribute(Qt.WA_DeleteOnClose, False)
    dialogue.exec()
