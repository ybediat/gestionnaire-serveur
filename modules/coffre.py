"""modules/coffre.py — page « Coffre hors-site » (copie chiffrée restic vers
le second serveur).

Page CONDITIONNELLE : elle n'apparaît dans la barre latérale qu'une fois le
coffre en place sur le serveur principal (`PageDef.visible_si`, commande
`cr.build_coffre_installe_cmd`). Système indépendant de la sauvegarde
habituelle : rien ici ne lit ni n'écrit ses réglages.

Contenu, de haut en bas :
  * état : dernier envoi (date JJ/MM/AAAA, détail par élément), bandeau si le
    mot de passe du coffre n'a jamais été noté comme recopié ;
  * éléments envoyés : ajout / modification / retrait, chaque changement
    réécrit `elements.json` sur le serveur et réinstalle l'envoi de nuit ;
  * réglages : horaire, limite de débit, rétention ;
  * « Envoyer maintenant » (le script de nuit lui-même, en flux) ;
  * versions rapatriées sur le disque de sauvegarde (taille, suppression) ;
  * version de restic : mise à jour vers la version retenue par l'appli,
    retour à la précédente, essai de liaison (`modules/coffre_versions_ui.py`) ;
  * versions au coffre et place occupée, en lecture seule (tunnel ouvert le
    temps de la lecture).

La restauration n'est pas ici (règle du projet : elle ne part que de la page
Restauration). Ici, « Rapatrier cette version » lit une version du coffre et en
fait un `.gsbackup` que la page Restauration liste directement.

Toute la logique est dans `core/coffre_etat.py`, `core/coffre_installation.py`
et `core/coffre_restic.py` (testés sans Qt) ; ici, seulement l'affichage et les
`run_async` / `stream` (jamais bloquants).
"""
from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import QTime, QTimer, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTimeEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    COLORS,
    apply_button_style_to_widget,
    apply_title_style_to_label,
    get_table_style,
)
from custom_widgets import SafeComboBox
from core import coffre_bases as cb
from core import coffre_etat as ce
from core import coffre_installation as ci
from core import coffre_restic as cr
from core import coffre_rapatriement as rap
from core import chemins_serveur, paquet_app
from ui.champ_emplacement import ChampEmplacement
from modules.coffre_cle_ui import CarteCleTunnel
from modules.coffre_paquets_ui import CartePaquetsRapatries
from modules.coffre_rapatriement_ui import ActionRapatriement
from modules.coffre_versions_ui import CarteVersionRestic
from ui.avancement import BarreAvancement
from ui.helpers import (
    BandeauVerdict,
    FlowLayout,
    StreamConsole,
    ZoneDefilante,
    carte,
    confirm_action,
    pastille,
    poser_voile,
    texte_carte,
)

SOURCE_HISTORIQUE = "Coffre hors-site"


def _bouton(texte: str, info: str, style: str = "secondary") -> QPushButton:
    bouton = QPushButton(texte)
    bouton.setToolTip(info)
    apply_button_style_to_widget(bouton, style)
    return bouton


# ============================================================================
#                       FENÊTRE D'AJOUT / DE MODIFICATION
# ============================================================================
class DialogueElement(QDialog):
    """Saisie d'un élément envoyé : application, conteneur dont on lit les
    dossiers, dossiers (pré-remplis d'après ses montages), mode de capture,
    bases. Choisir le conteneur d'un nouvel élément remplit tout ce qui se lit
    sur le serveur ; valider essaie de lire les bases. La validation est celle
    du cœur (`ce.nouvel_element`)."""

    def __init__(self, parent, ssh, conteneurs: list[str], element=None, ids_pris=()):
        super().__init__(parent)
        self._ssh = ssh
        self._element_initial = element
        self._ids_pris = tuple(ids_pris)
        self.element: cr.ElementCoffre | None = None
        self.setWindowTitle("Modifier un élément" if element else "Ajouter un élément")
        self.setModal(True)

        disposition = QVBoxLayout(self)
        formulaire = QFormLayout()
        self._libelle = QLineEdit(element.libelle if element else "", self)
        self._libelle.setPlaceholderText("OpenCloud, Nextcloud…")
        formulaire.addRow("Nom affiché :", self._libelle)

        ligne_conteneur = QHBoxLayout()
        self._conteneur = SafeComboBox(self)
        self._conteneur.setEditable(True)
        self._conteneur.addItem("")
        self._conteneur.addItems(conteneurs)
        self._conteneur.setCurrentText(element.conteneur if element else "")
        self._conteneur.setToolTip(
            "Conteneur dont le coffre lit les dossiers (ses volumes), en lecture "
            "seule. Laissez vide pour n'envoyer que des bases."
        )
        ligne_conteneur.addWidget(self._conteneur, 1)
        lire = QPushButton("Lire ses dossiers", self)
        lire.setToolTip("Propose les dossiers montés dans ce conteneur (sans les sockets ni les fichiers système).")
        lire.clicked.connect(self._lire_montages)
        ligne_conteneur.addWidget(lire)
        formulaire.addRow("Conteneur :", ligne_conteneur)

        self._chemins = QPlainTextEdit(self)
        self._chemins.setPlaceholderText("Un dossier par ligne, tel que vu DANS le conteneur")
        self._chemins.setPlainText("\n".join(element.chemins) if element else "")
        self._chemins.setFixedHeight(self._chemins.fontMetrics().lineSpacing() * 5 + 12)
        formulaire.addRow("Dossiers :", self._chemins)

        self._mode = SafeComboBox(self)
        for mode in cr.MODES:
            self._mode.addItem(cr.LIBELLES_MODES[mode], mode)
        self._mode.setCurrentIndex(cr.MODES.index(element.mode) if element else 0)
        self._mode.setToolTip(
            "« Nextcloud en maintenance » ou « Application arrêtée » donnent une "
            "copie cohérente ; l'application est remise en service après l'envoi, "
            "même en cas d'échec."
        )
        formulaire.addRow("Pendant l'envoi :", self._mode)

        self._bases = QPlainTextEdit(self)
        self._bases.setPlaceholderText(
            "Une base par ligne, par exemple :\n"
            "postgres nextcloud-db nextcloud\n"
            "mariadb mariadb root MARIADB_ROOT_PASSWORD"
        )
        self._bases.setPlainText(ce.bases_en_texte(element.bases) if element else "")
        self._bases.setFixedHeight(self._bases.fontMetrics().lineSpacing() * 4 + 12)
        self._bases.setToolTip(
            "type (postgres ou mariadb), conteneur de la base, compte, et pour "
            "MariaDB le NOM de la variable du conteneur qui porte le mot de passe "
            "(jamais le mot de passe lui-même). Avec plusieurs bases, chacune se "
            "rapatrie et se restaure à part, en plus des dossiers."
        )
        ligne_bases = QHBoxLayout()
        ligne_bases.addWidget(self._bases, 1)
        trouver = QPushButton("Trouver la base", self)
        trouver.setToolTip(
            "Cherche la base de données dans la stack de cette application et remplit la ligne. "
            "Lit le nom des variables, jamais un mot de passe.")
        trouver.clicked.connect(self._trouver_bases)
        ligne_bases.addWidget(trouver, 0, Qt.AlignTop)
        formulaire.addRow("Bases de données :", ligne_bases)
        self._texte_bases = QLabel(self)
        self._texte_bases.setWordWrap(True)
        self._texte_bases.setVisible(False)
        formulaire.addRow("", self._texte_bases)

        ligne_pile = QHBoxLayout()
        # « Parcourir le serveur… » (22/12/2026), règle PILE ; « Détecter » reste
        # le geste le plus simple quand le conteneur a été créé par Compose.
        config = getattr(getattr(parent, "_services", None), "config", None)
        self._pile = ChampEmplacement(
            element.pile if element else "", self, usage=chemins_serveur.PILE, ssh=ssh,
            raccourcis=(lambda: chemins_serveur.raccourcis(config)) if config is not None else (),
            contexte=lambda: {"stacks_dir": str(config.get("stacks_dir") or "")
                              if config is not None else ""},
            titre="Dossier de l'application (compose et .env)")
        self._pile.setPlaceholderText("/opt/stacks/opencloud — vide : compose et .env ne sont pas envoyés")
        self._pile.setToolTip(
            "Dossier de l'application sur le serveur (là où se trouvent son compose et son "
            ".env). Seuls les fichiers de ce dossier sont envoyés, jamais ses sous-dossiers "
            "ni les données. Ils servent à retrouver la configuration d'origine sur un "
            "serveur reconstruit. Attention : le .env contient des mots de passe, il est "
            "chiffré dans le coffre comme le reste."
        )
        ligne_pile.addWidget(self._pile, 1)
        detecter = QPushButton("Détecter", self)
        detecter.setToolTip("Lit ce dossier sur le conteneur (étiquette que Docker Compose y écrit).")
        detecter.clicked.connect(self._detecter_pile)
        ligne_pile.addWidget(detecter)
        formulaire.addRow("Compose et .env :", ligne_pile)

        self._actif = QCheckBox("Envoyer cet élément chaque nuit", self)
        self._actif.setChecked(element.actif if element else True)
        formulaire.addRow("", self._actif)
        disposition.addLayout(formulaire)

        self._erreur = QLabel(self)
        self._erreur.setWordWrap(True)
        self._erreur.setStyleSheet(f"color:{COLORS['danger']};")
        self._erreur.setVisible(False)
        disposition.addWidget(self._erreur)

        boutons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        self._b_valider = boutons.button(QDialogButtonBox.Ok)
        self._b_valider.setText("Valider")
        boutons.button(QDialogButtonBox.Cancel).setText("Annuler")
        boutons.accepted.connect(self._valider)
        boutons.rejected.connect(self.reject)
        disposition.addWidget(boutons)

        self._conteneur.currentTextChanged.connect(self._proposer_mode)
        # `activated` : choix dans la liste, pas chaque lettre tapée.
        self._conteneur.activated.connect(self._tout_reperer)

    def _proposer_mode(self, nom: str) -> None:
        if self._element_initial is None:
            self._mode.setCurrentIndex(cr.MODES.index(ce.mode_propose(nom)))
            if not self._libelle.text().strip() and nom:
                self._libelle.setText(nom)

    def _tout_reperer(self, _index: int = 0) -> None:
        """Conteneur choisi pour un nouvel élément : remplit dossiers, bases
        et compose, sans toucher à ce qui est déjà saisi."""
        if self._element_initial is not None or not self._conteneur.currentText().strip():
            return
        if not self._chemins.toPlainText().strip():
            self._lire_montages()
        if not self._pile.text().strip():
            self._detecter_pile()
        if not self._bases.toPlainText().strip():
            self._trouver_bases()

    def _trouver_bases(self, _coche: bool = False) -> None:
        nom = self._conteneur.currentText().strip()
        if not nom:
            self._montrer_erreur("Choisissez d'abord le conteneur de l'application.")
            return

        def apres(res):
            if nom != self._conteneur.currentText().strip():
                return   # autre conteneur choisi entre-temps
            if res.exit_code != 0:
                self._montrer_erreur("La liste des conteneurs n'a pas pu être lue.")
                return
            reperage = cb.reperer(cb.lire_conteneurs(res.stdout), nom)
            # Une base trouvée remplace sa ligne (elle peut être mal réglée) ;
            # une base saisie pour un autre conteneur n'est jamais retirée.
            trouvees = {b.conteneur for b in reperage.bases}
            gardees = [ligne for ligne in self._bases.toPlainText().split("\n")
                       if ligne.strip() and not trouvees & set(ligne.split()[1:2])]
            if reperage.bases:
                self._bases.setPlainText("\n".join([*gardees, ce.bases_en_texte(reperage.bases)]))
            suite = ""
            if reperage.bases and self._element_initial is None and not self._mode.currentData():
                # Fichiers et base copiés au même instant : c'est le réglage sûr.
                self._mode.setCurrentIndex(cr.MODES.index("arret"))
                suite = (" L'application sera arrêtée pendant l'envoi, pour que ses fichiers et sa "
                         "base correspondent (réglable plus haut).")
            self._texte_bases.setText(cb.resume(reperage) + suite)
            self._texte_bases.setVisible(True)

        self._ssh.run_async(cb.build_reperer_bases_cmd(), apres,
                            resume="(recherche de la base de données)")

    def _lire_montages(self) -> None:
        nom = self._conteneur.currentText().strip()
        try:
            commande = ce.build_montages_cmd(nom)
        except ValueError as exc:
            self._montrer_erreur(str(exc))
            return

        def apres(res):
            chemins = ce.proposer_chemins(res.stdout if res.exit_code == 0 else "")
            if not chemins:
                self._montrer_erreur("Aucun dossier monté trouvé dans ce conteneur.")
                return
            self._erreur.setVisible(False)
            self._chemins.setPlainText("\n".join(chemins))
            # Dossier de base copié à chaud : on prévient tout de suite.
            alerte = ce.avertissement_base_a_chaud(chemins, self._mode.currentData() or "")
            if alerte:
                self._montrer_erreur(alerte)

        self._ssh.run_async(commande, apres)

    def _detecter_pile(self) -> None:
        nom = self._conteneur.currentText().strip()
        try:
            commande = paquet_app.build_inspect_stack_cmd([cr.valider_conteneur(nom)])
        except ValueError:
            self._montrer_erreur("Choisissez d'abord le conteneur de l'application.")
            return

        def apres(res):
            _images, dossier = paquet_app.parse_inspect_stack(res.stdout if res.exit_code == 0 else "")
            if not dossier:
                self._montrer_erreur(
                    "Ce conteneur n'indique pas son dossier (créé sans Compose) : saisissez-le à la main."
                )
                return
            self._erreur.setVisible(False)
            self._pile.setText(dossier)

        self._ssh.run_async(commande, apres)

    def _montrer_erreur(self, texte: str) -> None:
        self._erreur.setText(texte)
        self._erreur.setVisible(True)

    def _occuper(self, occupe: bool) -> None:
        self._b_valider.setEnabled(not occupe)
        self._b_valider.setText("Vérification…" if occupe else "Valider")

    def _essayer_bases(self, restantes, echecs=()) -> None:
        """Essaie de lire chaque base, puis ferme la fenêtre. Un échec se
        voit ici plutôt que le jour où il faut restaurer."""
        if not restantes:
            self._occuper(False)
            if not echecs or self._garder_quand_meme(echecs):
                self.accept()
            return
        self._occuper(True)
        base = restantes[0]

        def apres(res):
            if not self.isVisible():
                return   # fenêtre fermée entre-temps
            echec = () if res.exit_code == 0 else (
                cb.expliquer_echec_base(base, f"{res.stdout}\n{res.stderr}"),)
            self._essayer_bases(restantes[1:], tuple(echecs) + echec)

        self._ssh.run_async(cb.build_essai_base_cmd(base), apres, timeout=300,
                            resume=f"(essai de lecture de la base {base.conteneur})")

    def _garder_quand_meme(self, echecs) -> bool:
        boite = QMessageBox(self)
        boite.setIcon(QMessageBox.Warning)
        boite.setWindowTitle("La base ne se laisse pas lire")
        boite.setText("\n\n".join(echecs))
        boite.setInformativeText("Tant que ce n'est pas réglé, cette base ne sera pas au coffre et "
                                 "l'application ne pourra pas en être restaurée.")
        corriger = boite.addButton("Corriger", QMessageBox.RejectRole)
        garder = boite.addButton("Enregistrer quand même", QMessageBox.AcceptRole)
        boite.setDefaultButton(corriger)
        boite.exec()
        if boite.clickedButton() is garder:
            return True
        self._montrer_erreur("\n".join(echecs))
        return False

    def _valider(self) -> None:
        self._erreur.setVisible(False)
        try:
            self.element = ce.nouvel_element(
                libelle=self._libelle.text(),
                conteneur=self._conteneur.currentText().strip(),
                chemins_texte=self._chemins.toPlainText(),
                mode=self._mode.currentData() or "",
                bases_texte=self._bases.toPlainText(),
                actif=self._actif.isChecked(),
                ident=self._element_initial.id if self._element_initial else "",
                ids_pris=self._ids_pris,
                pile=self._pile.text(),
            )
        except ValueError as exc:
            self._montrer_erreur(str(exc))
            return
        initial = self._element_initial
        if not self.element.pile or (initial is not None and initial.pile == self.element.pile):
            self._essayer_bases(self.element.bases)
            return
        # Dossier de compose et .env nouveau : lu tout de suite avec les mêmes
        # droits que l'envoi, pour ne pas découvrir une erreur la nuit.
        self._occuper(True)

        def apres(res):
            if not self.isVisible():
                return   # fenêtre fermée entre-temps
            self._occuper(False)
            if res.exit_code != 0:
                self._montrer_erreur(
                    "Aucun fichier lisible dans ce dossier pour « Compose et .env ». "
                    "Vérifiez-le (« Détecter »), ou videz ce champ pour ne pas les envoyer.")
                return
            self._essayer_bases(self.element.bases)

        self._ssh.run_async(cr.build_verifier_pile_cmd(self.element), apres, timeout=120,
                            resume="(contrôle du dossier de compose et .env)")


# ============================================================================
#                                   LA PAGE
# ============================================================================
class CoffrePage(QWidget):
    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._etat = ce.EtatCoffre()
        self._occupe = False
        self._flux = None
        # Numéro de lecture : une réponse arrivée après un changement de
        # connexion (autre serveur) est ignorée au lieu de repeindre la page.
        self._generation = 0
        # Réglages déjà mis dans les champs : une relecture identique ne
        # remet pas à zéro ce que l'utilisateur est en train de modifier.
        self._reglages_affiches = None
        # Versions lues au coffre (choix de la version à rapatrier).
        self._versions_lues: list = []
        self._envois_lus: list = []
        self._rapatriement = ActionRapatriement(self)
        # Résultat du dernier geste (niveau, message) : il reste affiché après
        # la relecture de l'état, jusqu'au geste suivant.
        self._note: tuple[str, str] | None = None
        self._build()
        self._ssh.state_changed.connect(self._sur_etat_ssh)

    # ------------------------------------------------------------------ UI
    def _build(self):
        enveloppe = QVBoxLayout(self)
        enveloppe.setContentsMargins(0, 0, 0, 0)
        zone = ZoneDefilante(self)
        layout = zone.nouveau_contenu(marges=(20, 8, 20, 16), espacement=10)

        titre = QLabel("Coffre hors-site")
        apply_title_style_to_label(titre, "main")
        layout.addWidget(titre)
        intro = texte_carte(
            "Copie chiffrée et dédupliquée de vos gros services sur le second "
            "serveur, en ajout seulement. Indépendante de la sauvegarde habituelle.",
            secondaire=True,
        )
        layout.addWidget(intro)

        self._bandeau = BandeauVerdict(self)
        layout.addWidget(self._bandeau)

        # ── État ──
        self._carte_etat = carte("Dernier envoi")
        self._texte_etat = texte_carte("")
        self._texte_etat.setTextFormat(Qt.RichText)
        self._carte_etat.layout().addWidget(self._texte_etat)
        self._texte_detail = texte_carte("", secondaire=True)
        self._carte_etat.layout().addWidget(self._texte_detail)
        actions_etat = FlowLayout()
        self._b_actualiser = _bouton("Actualiser", "Relit l'état du coffre sur le serveur principal.")
        self._b_actualiser.clicked.connect(self._actualiser)
        self._b_envoyer = _bouton(
            "Envoyer maintenant",
            "Lance tout de suite l'envoi de nuit (mêmes étapes : maintenance ou arrêt, "
            "envoi, remise en service). Conseillé pour le tout premier envoi.",
            "primary",
        )
        self._b_envoyer.clicked.connect(self._envoyer_maintenant)
        self._b_mdp = _bouton(
            "Revoir le mot de passe du coffre",
            "Affiche le mot de passe qui déchiffre le coffre, pour le recopier en lieu sûr.",
        )
        self._b_mdp.clicked.connect(self._revoir_mot_de_passe)
        for bouton in (self._b_actualiser, self._b_envoyer, self._b_mdp):
            actions_etat.addWidget(bouton)
        self._carte_etat.layout().addLayout(actions_etat)
        self._console = StreamConsole(self._carte_etat)
        self._console.setVisible(False)
        self._console.stop_requested.connect(self._arreter_flux)
        self._carte_etat.layout().addWidget(self._console)
        layout.addWidget(self._carte_etat)

        # ── Éléments ──
        carte_elements = carte("Ce que le coffre envoie")
        self._arbre = QTreeWidget(carte_elements)
        self._arbre.setColumnCount(4)
        self._arbre.setHeaderLabels(["Élément", "Contenu", "Pendant l'envoi", "Chaque nuit"])
        self._arbre.setStyleSheet(get_table_style())
        self._arbre.setRootIsDecorated(False)
        self._arbre.setSelectionMode(QAbstractItemView.SingleSelection)
        entete = self._arbre.header()
        entete.setSectionResizeMode(0, QHeaderView.Stretch)
        for i in (1, 2, 3):
            entete.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        self._arbre.setMinimumHeight(self._arbre.fontMetrics().lineSpacing() * 6)
        self._arbre.itemDoubleClicked.connect(lambda *_: self._modifier())
        carte_elements.layout().addWidget(self._arbre)
        self._texte_erreurs = texte_carte("", secondaire=True)
        self._texte_erreurs.setVisible(False)
        carte_elements.layout().addWidget(self._texte_erreurs)
        actions_elements = FlowLayout()
        self._b_ajouter = _bouton("Ajouter…", "Ajoute une application ou une base à envoyer au coffre.", "primary")
        self._b_ajouter.clicked.connect(self._ajouter)
        self._b_modifier = _bouton("Modifier…", "Modifie l'élément sélectionné.")
        self._b_modifier.clicked.connect(self._modifier)
        # La durée de garde se compte depuis la version la plus récente de la série,
        # pas depuis aujourd'hui : une application retirée n'est jamais effacée seule.
        self._b_retirer = _bouton(
            "Retirer",
            "N'envoie plus l'élément sélectionné. Ses versions déjà au coffre restent "
            "sur le second serveur : le nettoyage en retire une partie, jamais les dernières. "
            "Pour les supprimer toutes : page « Coffre reçu » du second serveur.",
        )
        self._b_retirer.clicked.connect(self._retirer)
        for bouton in (self._b_ajouter, self._b_modifier, self._b_retirer):
            actions_elements.addWidget(bouton)
        carte_elements.layout().addLayout(actions_elements)
        layout.addWidget(carte_elements)

        # ── Réglages ──
        carte_reglages = carte("Réglages")
        formulaire = QFormLayout()
        self._heure_envoi = QTimeEdit(carte_reglages)
        self._heure_envoi.setDisplayFormat("HH:mm")
        self._heure_envoi.setToolTip("Heure de l'envoi de nuit, sur le serveur principal.")
        formulaire.addRow("Envoi chaque jour à :", self._heure_envoi)
        self._limite = QSpinBox(carte_reglages)
        self._limite.setRange(0, 10_000_000)
        self._limite.setSuffix(" Kio/s")
        self._limite.setSpecialValueText("sans limite")
        self._limite.setToolTip("Débit maximal de l'envoi, pour ne pas saturer votre connexion (0 = sans limite).")
        formulaire.addRow("Limite de débit :", self._limite)
        self._ret_jours = QSpinBox(carte_reglages)
        self._ret_jours.setRange(1, 999)
        self._ret_jours.setSuffix(" jours")
        self._ret_jours.setToolTip("Pendant combien de jours garder une version par jour.")
        formulaire.addRow("Une version par jour pendant :", self._ret_jours)
        self._ret_semaines = QSpinBox(carte_reglages)
        self._ret_semaines.setRange(0, 999)
        self._ret_semaines.setSuffix(" semaines")
        self._ret_semaines.setToolTip("Pendant combien de semaines garder une version par semaine (0 = aucune).")
        formulaire.addRow("Une par semaine pendant :", self._ret_semaines)
        self._ret_mois = QSpinBox(carte_reglages)
        self._ret_mois.setRange(0, 999)
        self._ret_mois.setSuffix(" mois")
        self._ret_mois.setToolTip("Pendant combien de mois garder une version par mois (0 = aucune).")
        formulaire.addRow("Une par mois pendant :", self._ret_mois)
        carte_reglages.layout().addLayout(formulaire)
        carte_reglages.layout().addWidget(texte_carte(
            "La rétention s'applique sur le second serveur : après l'avoir changée, "
            "rejouez l'étape « Installer le nettoyage sur le second serveur » du "
            "parcours « Coffre hors-site » (page Installation).",
            secondaire=True,
        ))
        self._b_reglages = _bouton(
            "Enregistrer et réinstaller l'envoi",
            "Range les réglages sur le serveur principal et réinstalle l'envoi de nuit.",
            "primary",
        )
        self._b_reglages.clicked.connect(self._enregistrer_reglages)
        carte_reglages.layout().addWidget(self._b_reglages)
        layout.addWidget(carte_reglages)

        # ── Clé du tunnel (voir, vérifier, changer, couper) ──
        self._carte_cle = CarteCleTunnel(self)
        layout.addWidget(self._carte_cle.widget)

        # ── Version de restic (mise à jour, retour, essai de liaison) ──
        self._carte_restic = CarteVersionRestic(self)
        layout.addWidget(self._carte_restic.widget)

        # ── Versions ──
        carte_versions = carte("Versions au coffre")
        carte_versions.layout().addWidget(texte_carte(
            "Une ligne correspond à une application, telle qu'elle a été envoyée à cette date. "
            "La colonne « Contenu » dit ce que l'envoi comprend : fichiers, base de données, "
            "compose et .env. « Rapatrier cette version… » récupère le tout ensemble et le range "
            "sur le disque de sauvegarde, en un seul fichier : il apparaît aussitôt dans la liste de "
            "la page Restauration.",
            secondaire=True,
        ))
        self._b_versions = _bouton(
            "Lire les versions",
            "Ouvre le tunnel le temps de lire la liste des versions et la place occupée sur le second serveur.",
        )
        self._b_versions.clicked.connect(self._lire_versions)
        self._b_rapatrier = _bouton(
            "Rapatrier cette version…",
            "Lit la version choisie dans le coffre et en fait une sauvegarde sur le disque de "
            "sauvegarde. Ne restaure rien : la restauration se fait depuis la page "
            "Restauration, où elle apparaît directement dans la liste.",
        )
        self._b_rapatrier.clicked.connect(self._rapatrier)
        actions_versions = FlowLayout()
        actions_versions.addWidget(self._b_versions)
        actions_versions.addWidget(self._b_rapatrier)
        carte_versions.layout().addLayout(actions_versions)
        # Dernier rapatriement, relu sur le serveur : reste visible même si
        # l'application a été fermée pendant qu'il tournait.
        self._texte_rapatriement = texte_carte("")
        self._texte_rapatriement.setTextFormat(Qt.RichText)
        carte_versions.layout().addWidget(self._texte_rapatriement)
        self._texte_rapatriement.setVisible(False)
        self._avancement = BarreAvancement(carte_versions)
        carte_versions.layout().addWidget(self._avancement)
        # Rapatriement qui tourne sans être suivi ici (application rouverte) :
        # la page relit l'état de temps en temps.
        self._relecture = QTimer(self)
        self._relecture.setSingleShot(True)
        self._relecture.setInterval(15000)
        self._relecture.timeout.connect(lambda: self.isVisible() and self.refresh())
        self._texte_versions = texte_carte("", secondaire=True)
        carte_versions.layout().addWidget(self._texte_versions)
        self._arbre_versions = QTreeWidget(carte_versions)
        self._arbre_versions.setColumnCount(3)
        self._arbre_versions.setHeaderLabels(["Date", "Application", "Contenu"])
        self._arbre_versions.setStyleSheet(get_table_style())
        self._arbre_versions.setRootIsDecorated(False)
        self._arbre_versions.setSortingEnabled(False)
        entete = self._arbre_versions.header()
        entete.setSectionResizeMode(2, QHeaderView.Stretch)
        for i in (0, 1):
            entete.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        self._arbre_versions.setMinimumHeight(self._arbre_versions.fontMetrics().lineSpacing() * 8)
        self._arbre_versions.setVisible(False)
        self._arbre_versions.setSelectionMode(QAbstractItemView.SingleSelection)
        self._arbre_versions.itemSelectionChanged.connect(self._maj_boutons)
        carte_versions.layout().addWidget(self._arbre_versions)
        layout.addWidget(carte_versions)

        # ── Versions rapatriées (taille, suppression) ──
        self._carte_paquets = CartePaquetsRapatries(self)
        layout.addWidget(self._carte_paquets.widget)
        layout.addStretch(1)

        # Le conteneur du voile remplace la zone dans la mise en page.
        conteneur, self._voile = poser_voile(zone)
        enveloppe.addWidget(conteneur)
        self._voile.setVisible(False)
        self._maj_boutons()

    # ----------------------------------------------------------- connexion
    def _connecte(self) -> bool:
        return bool(self._ssh.is_connected())

    def _sur_etat_ssh(self, etat: str) -> None:
        self._generation += 1
        self._reglages_affiches = None
        self._note = None
        # Les versions lues appartiennent à l'ancienne connexion.
        self._versions_lues = []
        self._envois_lus = []
        self._arbre_versions.clear()
        self._arbre_versions.setVisible(False)
        self._carte_paquets.vider()
        self._carte_restic.vider()
        # Lecture seulement si la page est à l'écran : sur un serveur sans
        # coffre, elle est cachée et n'a rien à lire (`showEvent` relit en
        # arrivant sur la page).
        if etat == "connecté" and self.isVisible():
            self.refresh()
        elif etat == "déconnecté":
            # Plus de principal : la connexion au second serveur n'a plus d'objet.
            self._carte_cle.fermer()
        self._maj_boutons()

    def showEvent(self, event):
        super().showEvent(event)
        if self._connecte():
            self.refresh()

    def _maj_boutons(self) -> None:
        connecte = self._connecte()
        self._voile.setVisible(not connecte)
        pret = connecte and not self._occupe and not self._carte_cle.occupe
        for bouton in (self._b_actualiser, self._b_envoyer, self._b_mdp, self._b_ajouter,
                       self._b_modifier, self._b_retirer, self._b_reglages, self._b_versions):
            bouton.setEnabled(pret)
        # Un envoi qui tourne déjà sur le serveur (nuit, ou lancé à la main
        # puis suivi arrêté) : pas de second lancement.
        self._b_envoyer.setEnabled(pret and not self._etat.occupe)
        # Rapatrier : une version choisie, et ni envoi ni autre lecture en cours
        # (le script prend le même verrou que l'envoi de nuit).
        self._b_rapatrier.setEnabled(
            pret and not self._etat.occupe and self._version_selectionnee() is not None)
        self._carte_cle.maj_boutons(pret)
        self._carte_paquets.maj_boutons(pret)
        self._carte_restic.maj_boutons(pret)

    def geste_en_cours(self) -> str:
        """Libellé du geste qu'une fermeture ou un changement de serveur
        couperait (contre-relecture des versions du coffre, M5) : la mise à jour
        de restic enchaîne depuis ce PC le script, la régénération de l'envoi de
        nuit et l'essai de liaison."""
        return getattr(self._carte_restic, "geste", "") or ""

    def _evenement(self, titre: str, niveau: str = "info", detail: str = "") -> None:
        evenement = getattr(self._services, "evenement", None)
        if callable(evenement):
            evenement(SOURCE_HISTORIQUE, titre, niveau, detail)

    def _noter(self, niveau: str, message: str) -> None:
        """Bandeau du résultat d'un geste, conservé par `_rendre`."""
        self._note = (niveau, message)
        self._bandeau.afficher(niveau, message)

    def _actualiser(self) -> None:
        self._note = None
        self.refresh()

    # ---------------------------------------------------------------- état
    def refresh(self) -> None:
        if not self._connecte() or self._occupe:
            return
        self._ssh.run_async(ce.build_lire_etat_cmd(),
                            lambda res, g=self._generation: self._sur_etat_lu(res, g))
        self._carte_cle.rafraichir()
        self._carte_paquets.rafraichir()

    def _sur_etat_lu(self, res, generation: int | None = None) -> None:
        if generation is not None and generation != self._generation:
            return   # réponse d'une connexion précédente
        if res.exit_code != 0:
            self._bandeau.afficher("probleme", "Lecture de l'état du coffre impossible sur le serveur principal.")
            return
        self._etat = ce.lire_etat(res.stdout)
        self._rendre()

    def _rendre(self) -> None:
        etat = self._etat
        self._maj_boutons()
        if self._note is not None:
            self._bandeau.afficher(*self._note)
        elif not etat.mdp_recopie:
            self._bandeau.afficher(
                "probleme",
                "Le mot de passe du coffre n'a jamais été noté comme recopié. Sans lui, "
                "les versions sont illisibles si le serveur principal est perdu : "
                "cliquez sur « Revoir le mot de passe du coffre ».",
            )
        elif not etat.envoi_installe:
            self._bandeau.afficher(
                "info",
                "L'envoi de nuit n'est pas installé : enregistrez les réglages ci-dessous "
                "pour l'installer.",
            )
        else:
            self._bandeau.masquer()

        texte, niveau = ce.resume_dernier_envoi(etat)
        self._texte_etat.setText(f"{pastille(niveau)} {texte}")
        self._carte_restic.rendre()
        lignes = [f"• {phrase}" for phrase, _n in ce.lignes_derniere_nuit(etat)]
        self._texte_detail.setText("\n".join(lignes))
        self._texte_detail.setVisible(bool(lignes))

        texte, niveau = rap.phrase_rapatriement(etat.rapatriement, etat.rapatriement_en_cours)
        self._texte_rapatriement.setText(f"{pastille(niveau)} {texte}" if texte else "")
        self._texte_rapatriement.setVisible(bool(texte))
        if etat.rapatriement_en_cours:
            if etat.avance is not None:
                self._avancement.montrer(etat.avance)
            else:
                self._avancement.activite("Rapatriement en cours sur le serveur")
            self._relecture.start()
        else:
            self._relecture.stop()
            self._avancement.arreter()

        self._arbre.clear()
        for element in etat.elements:
            item = QTreeWidgetItem([
                element.libelle,
                ce.description_element(element),
                cr.LIBELLES_MODES.get(element.mode, element.mode),
                "oui" if element.actif else "non",
            ])
            item.setData(0, Qt.UserRole, element.id)
            item.setToolTip(0, ", ".join(element.chemins) or "bases seulement")
            self._arbre.addTopLevelItem(item)
        if not etat.elements:
            self._arbre.addTopLevelItem(QTreeWidgetItem(["(rien pour l'instant : cliquez sur « Ajouter… »)", "", "", ""]))
        self._texte_erreurs.setText("\n".join(f"Ignoré : {e}" for e in etat.erreurs_elements))
        self._texte_erreurs.setVisible(bool(etat.erreurs_elements))

        reglages = etat.reglages
        if reglages is not None and reglages != self._reglages_affiches:
            self._reglages_affiches = reglages
            heure, minute = reglages.horaire_envoi
            self._heure_envoi.setTime(QTime(heure, minute))
            self._limite.setValue(reglages.limite_envoi_kio)
            self._ret_jours.setValue(reglages.retention.quotidiennes)
            self._ret_semaines.setValue(reglages.retention.hebdomadaires)
            self._ret_mois.setValue(reglages.retention.mensuelles)

    # ------------------------------------------------------ écriture + envoi
    def _occuper(self, occupe: bool) -> None:
        self._occupe = occupe
        if occupe:
            self._note = None   # nouveau geste : l'ancien résultat n'a plus cours
        self._maj_boutons()

    def _ecrire_et_reinstaller(self, nom_fichier: str, contenu: str, reglages, titre: str) -> None:
        """Écrit un fichier du coffre (stdin), puis réinstalle l'envoi de nuit."""
        self._occuper(True)

        def apres_ecriture(res):
            if res.exit_code != 0:
                self._occuper(False)
                self._noter("probleme", "Écriture impossible sur le serveur principal : rien n'a changé.")
                return
            ci.installer_envoi(self._ssh, reglages, fin)

        def fin(reussi, message):
            self._occuper(False)
            self._noter("reussite" if reussi else "probleme", message)
            self._evenement(titre if reussi else f"{titre} : envoi de nuit non réinstallé",
                            "info" if reussi else "probleme", message)
            self.refresh()

        self._ssh.run_async(cr.build_ecrire_fichier_cmd(nom_fichier), apres_ecriture, input_data=contenu)

    def _enregistrer_elements(self, elements, titre: str) -> None:
        if self._etat.reglages is None:
            self._bandeau.afficher("probleme", "Réglages du coffre introuvables : rejouez le parcours « Coffre hors-site ».")
            return
        contenu = cr.ecrire_elements(elements)
        if not confirm_action(
            self, titre,
            "La liste est rangée sur le serveur principal, puis l'envoi de nuit est "
            "réinstallé avec elle. Les versions déjà au coffre ne changent pas.",
            f"{cr.build_ecrire_fichier_cmd(cr.FICHIER_ELEMENTS)}  <<'FIN'\n{contenu}FIN\n"
            "# puis : script de nuit régénéré, crontab (bloc du coffre seulement)",
        ):
            return
        self._ecrire_et_reinstaller(cr.FICHIER_ELEMENTS, contenu, self._etat.reglages, titre)

    def _conteneurs_puis(self, suite) -> None:
        def apres(res):
            suite(ce.lire_noms(res.stdout if res.exit_code == 0 else ""))
        self._ssh.run_async(ce.build_conteneurs_cmd(), apres)

    def _element_selectionne(self):
        item = self._arbre.currentItem()
        ident = item.data(0, Qt.UserRole) if item is not None else None
        return next((e for e in self._etat.elements if e.id == ident), None)

    def _ajouter(self) -> None:
        def suite(conteneurs):
            dialogue = DialogueElement(self, self._ssh, conteneurs,
                                       ids_pris=[e.id for e in self._etat.elements])
            if dialogue.exec() == QDialog.Accepted and dialogue.element is not None:
                self._enregistrer_elements(self._etat.elements + [dialogue.element],
                                           f"Ajout de « {dialogue.element.libelle} » au coffre")
        self._conteneurs_puis(suite)

    def _modifier(self) -> None:
        element = self._element_selectionne()
        if element is None:
            self._bandeau.afficher("info", "Sélectionnez d'abord un élément dans la liste.")
            return

        def suite(conteneurs):
            dialogue = DialogueElement(self, self._ssh, conteneurs, element=element)
            if dialogue.exec() == QDialog.Accepted and dialogue.element is not None:
                nouveaux = [dialogue.element if e.id == element.id else e for e in self._etat.elements]
                self._enregistrer_elements(nouveaux, f"Modification de « {element.libelle} » dans le coffre")
        self._conteneurs_puis(suite)

    def _retirer(self) -> None:
        element = self._element_selectionne()
        if element is None:
            self._bandeau.afficher("info", "Sélectionnez d'abord un élément dans la liste.")
            return
        nouveaux = [e for e in self._etat.elements if e.id != element.id]
        self._enregistrer_elements(nouveaux, f"Retrait de « {element.libelle} » du coffre")

    def _enregistrer_reglages(self) -> None:
        reglages = self._etat.reglages
        if reglages is None:
            self._bandeau.afficher("probleme", "Réglages du coffre introuvables : rejouez le parcours « Coffre hors-site ».")
            return
        heure = self._heure_envoi.time()
        nouveaux = replace(
            reglages,
            horaire_envoi=(heure.hour(), heure.minute()),
            limite_envoi_kio=self._limite.value(),
            retention=cr.Retention(self._ret_jours.value(), self._ret_semaines.value(),
                                   self._ret_mois.value()),
        )
        contenu = ci.ecrire_reglages(nouveaux)
        if not confirm_action(
            self, "Réglages du coffre",
            "Les réglages sont rangés sur le serveur principal et l'envoi de nuit est "
            "réinstallé. Pour la rétention, rejouez ensuite l'étape du nettoyage dans "
            "le parcours.",
            f"{cr.build_ecrire_fichier_cmd(ci.FICHIER_REGLAGES)}  <<'FIN'\n{contenu}FIN\n"
            "# puis : script de nuit régénéré, crontab (bloc du coffre seulement)",
        ):
            return
        self._ecrire_et_reinstaller(ci.FICHIER_REGLAGES, contenu, nouveaux, "Réglages du coffre modifiés")

    # ------------------------------------------------- envoyer maintenant
    def _envoyer_maintenant(self) -> None:
        commande = ce.build_envoyer_maintenant_cmd()
        if not confirm_action(
            self, "Envoyer maintenant au coffre",
            "Lance l'envoi de nuit tout de suite : les applications réglées en "
            "maintenance ou à l'arrêt le seront pendant leur envoi, puis remises en "
            "service. Le premier envoi peut durer des heures : il tourne sur le "
            "serveur, indépendamment de l'application. Vous pouvez la fermer ou "
            "arrêter le suivi, l'envoi continue et son résultat s'affichera ici.",
            commande,
        ):
            return
        self._occuper(True)
        self._console.clear()
        self._console.setVisible(True)
        self._console.append_line("== Envoi au coffre ==")
        self._flux = self._ssh.stream(commande)
        self._flux.line_received.connect(self._console.append_line)
        self._flux.finished.connect(self._fin_envoi)

    def _version_selectionnee(self):
        """L'envoi (`rap.Envoi`) de la ligne choisie, None sans sélection."""
        item = self._arbre_versions.currentItem()
        ident = item.data(0, Qt.UserRole) if item is not None else None
        return next((e for e in self._envois_lus if e.choisie.id == ident), None)

    def _rapatrier(self) -> None:
        envoi = self._version_selectionnee()
        if envoi is None:
            return
        self._rapatriement.lancer(envoi)

    def _arreter_flux(self) -> None:
        if self._flux is not None:
            self._flux.stop()

    def _fin_envoi(self, code: int) -> None:
        self._flux = None
        self._occuper(False)
        message, niveau = ce.message_fin_envoi(code)
        self._console.append_line(message)
        if code >= 0:
            # Suivi arrêté (-1) : l'envoi n'est pas fini, rien à consigner.
            self._evenement(message, niveau)
        self.refresh()

    # ---------------------------------------------- mot de passe du coffre
    def _revoir_mot_de_passe(self) -> None:
        from modules.coffre_parcours import DialogueMotDePasseDepot

        def apres(res):
            try:
                mdp = cr.valider_mot_de_passe(res.stdout if res.exit_code == 0 else "")
            except ValueError:
                self._bandeau.afficher("probleme", "Mot de passe du coffre illisible sur le serveur principal.")
                return
            vault = getattr(self._services, "vault", None)
            dans_trousseau = bool(vault is not None and vault.is_unlocked()
                                  and vault.get_secret(ci.CLE_TROUSSEAU_MDP) == mdp)
            dialogue = DialogueMotDePasseDepot(self, mdp, dans_trousseau)
            if dialogue.exec() != QDialog.Accepted:
                return
            from datetime import datetime
            self._ssh.run_async(ci.build_mdp_recopie_cmd(), lambda _r: self.refresh(),
                                input_data=f"{int(datetime.now().timestamp())}\n")

        self._ssh.run_async(ci.build_relire_mdp_cmd(), apres,
                            resume="(relecture du mot de passe du coffre)")

    # ------------------------------------------------------------ versions
    def _lire_versions(self) -> None:
        reglages = self._etat.reglages
        if reglages is None:
            self._texte_versions.setText("Réglages du coffre introuvables.")
            return
        self._occuper(True)
        self._texte_versions.setText("Lecture du coffre par le tunnel…")
        self._ssh.run_async(ce.build_lire_coffre_cmd(reglages.cible),
                            lambda res, g=self._generation: self._sur_versions(res, g),
                            timeout=180, resume="(lecture des versions du coffre par le tunnel)")

    def _sur_versions(self, res, generation: int | None = None) -> None:
        self._occuper(False)
        if generation is not None and generation != self._generation:
            return   # réponse d'une connexion précédente
        lecture = ce.lire_coffre(res.stdout)
        if lecture.tunnel_ferme:
            self._texte_versions.setText("Le tunnel vers le second serveur ne s'ouvre pas.")
            return
        if res.exit_code != 0:
            message, _n = cr.expliquer_code(res.exit_code)
            self._texte_versions.setText(f"Lecture impossible : {message}")
            return
        libelles = {e.id: e.libelle for e in self._etat.elements}
        libelles[cr.ELEMENT_LISTE] = cr.LIBELLE_LISTE
        envois = rap.grouper_versions(lecture.versions, self._etat.elements)
        lignes = []
        if lecture.stats is not None:
            lignes.append(
                f"{len(envois)} sauvegarde(s), {cr.taille_lisible(lecture.stats.octets)} "
                "occupés sur le second serveur."
            )
        anomalies = cr.anomalies_versions(lecture.versions)
        lignes += [f"⚠ {a}" for a in anomalies]
        self._texte_versions.setText("\n".join(lignes) or "Aucune version au coffre pour l'instant.")
        if anomalies:
            self._evenement("Versions suspectes repérées dans le coffre", "probleme", " ".join(anomalies))
        self._arbre_versions.clear()
        self._versions_lues = list(lecture.versions)
        self._envois_lus = envois
        for envoi in envois:
            version = envoi.choisie
            ligne = QTreeWidgetItem([
                cr.formater_date(version.date),
                libelles.get(version.element_id, version.element_id or "?")
                + (" (avant une restauration)" if version.filet else ""),
                envoi.contenu,
            ])
            # Détail technique au survol seulement : heure, chemins et
            # identifiant de chaque version rangée par restic.
            ligne.setToolTip(2, "\n".join(
                f"{cr.formater_date(v.date)} : {', '.join(v.chemins)} ({v.court})"
                for v in envoi.versions))
            ligne.setData(0, Qt.UserRole, version.id)
            self._arbre_versions.addTopLevelItem(ligne)
        self._arbre_versions.setVisible(bool(lecture.versions))
        self._maj_boutons()


def get_page():
    """Descripteur de page (registre par importlib). Page visible seulement
    quand le coffre est en place sur le serveur principal."""
    from ui.main_window import PageDef

    return PageDef("coffre", "Coffre hors-site", 42, CoffrePage,
                   visible_si=cr.build_coffre_installe_cmd())
