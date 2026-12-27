"""modules/securite.py — page « Sécurité » (briques 33 et 63).

Contrôle des **clés SSH autorisées** du serveur : lister, ajouter, révoquer les
entrées d'un `authorized_keys` — celui du compte de connexion, mais aussi
(brique 63) celui du tunnel PostgreSQL et celui du déverrouillage distant,
choisis dans un sélecteur de **cible**.

Le verrou maître, le coffre chiffré et l'export des fichiers locaux vivaient
aussi ici (brique 08) ; ils sont passés dans l'onglet « Application » du
dialogue Réglages (`ui/reglages_application.py`) — ce sont des réglages de
l'appli sur ce PC, pas du contrôle d'accès au serveur.

Cette page a besoin d'une connexion : `self._ssh`, un `refresh()` et une garde
`_require_connected()`.

Toute la logique des clés (parsing, gardes, commandes) vit dans
`core/cles_ssh.py` et y est testée ; ici il n'y a que de l'interface. Les quatre
gardes anti-verrouillage de la brique 33 se retrouvent à l'écran ainsi :
la clé de la session porte un chip et son bouton « Révoquer » est grisé avec son
motif affiché **avant** le clic ; la dernière clé ne peut pas être retirée ; la
confirmation montre le **fichier complet** au lieu d'une commande (seul cas de
l'appli, parce que c'est ça, le risque) ; et la sauvegarde horodatée est un
geste distinct dont l'échec annule l'écriture.

Brique 63 — ce que la cible change, et rien de plus : la garde « jamais zéro
clé » ne vaut que pour le compte de connexion (`permettre_vide` des deux autres
cibles : vider le fichier du tunnel est le geste normal du jour où plus personne
ne doit joindre la base) ; les deux fichiers hors `$HOME` demandent root, donc
la LECTURE passe par `sudo_si_disponible` — jamais un dialogue qui surgirait sur
un simple F5 — et l'écriture, geste explicite, par `preparer_sudo` ; enfin, tout
ce qui suit l'écriture (`chown` du tunnel, reconstruction de l'initramfs) vit
dans `core/cles_ssh.py`, partagé avec le dialogue « Clés du déverrouillage
distant » de la carte « Redémarrer le serveur » (Tableau de bord, onglet
Supervision).

Conventions (voir CLAUDE.md) : actions sensibles via `confirm_action` ; styles
GUSH ; libellés de carte via `texte_carte` (sans quoi le sélecteur `QFrame` de
`carte()` leur dessine une bordure).

Le module expose `get_page()` : la fenêtre principale le découvre par importlib.
"""
from __future__ import annotations

import os

from PySide6.QtCore import QSize, Qt, QThreadPool, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    COLORS,
    apply_button_style_to_widget,
    apply_title_style_to_label,
)
from core.cles_ssh import (
    CIBLE_COMPTE,
    CIBLES,
    ErreurCles,
    ajouter as ajouter_cle,
    chemin_sauvegarde_cible,
    cible_par_id,
    commande_apres_ecriture,
    commande_ecriture,
    commande_empreintes,
    commande_liste,
    commande_sauvegarde,
    composer_ligne_pour_cible,
    chemin_cle_libre,
    construire_fichier,
    controler_empreintes,
    dossier_cles_application,
    empreinte_cle_locale,
    empreinte_session_simulee,
    essai_connexion_cle,
    generer_paire_ed25519,
    horodatage,
    motif_refus_revocation,
    niveau_qualite,
    parser_authorized_keys,
    parser_sauvegarde,
    qualite,
    retirer as retirer_cle,
    valider_cle_publique,
)
from core.fichiers_proteges import dossier_donnees
from core.journal import journal
from core.ssh import FakeSshService, _Runnable
from custom_widgets import SafeComboBox
from ui.helpers import (
    FlowLayout,
    ZoneDefilante,
    adapter_dialogue_ecran,
    carte,
    confirm_action,
    poser_voile,
    preparer_sudo,
    show_error,
    sudo_si_disponible,
    texte_carte,
)

_AIDE = (
    "Cette page gère les clés SSH autorisées sur le serveur : qui peut ouvrir "
    "une session. Le verrou de l'application, les mots de passe mémorisés et l'export des "
    "fichiers locaux ont déménagé dans Réglages → onglet « Application »."
)


_AIDE_CLES = (
    "Les clés autorisées sont les seules à pouvoir ouvrir une session SSH sur ce "
    "serveur. Deux situations arrivent à tout le monde : « j'ai un nouveau PC » "
    "et « j'ai perdu mon portable, je dois révoquer sa clé ».\n\n"
    "L'application ne peut pas vous verrouiller dehors : la clé qui sert à votre "
    "connexion actuelle ne peut pas être révoquée, la dernière clé non plus, une "
    "copie horodatée du fichier est faite avant chaque modification, et le "
    "nouveau fichier vous est montré en entier avant d'être écrit."
)

# Couleur du texte de qualité, par niveau rendu par `core.cles_ssh`.
_COULEURS_QUALITE = {
    "recommande": COLORS["success_log"],
    "correct": COLORS["text_secondary"],
    "faible": COLORS["warning"],
    "obsolete": COLORS["danger"],
    "inconnu": COLORS["text_light"],
}


def _chip(texte: str, couleur: str) -> QLabel:
    """Pastille colorée (« cette session ») posée dans une cellule de l'arbre."""
    puce = QLabel(texte)
    puce.setStyleSheet(
        f"background:{couleur}; color:{COLORS['card_bg']}; border-radius:8px; "
        f"padding:1px 8px; font-weight:700;"
    )
    return puce


class SecuritePage(QWidget):
    """Page Sécurité : verrou local, fichiers locaux, et clés SSH du serveur."""

    # Résultat du test de connexion, émis depuis un worker (ok, message).
    _resultat_test = Signal(bool, str)
    # Idem pour la séquence « clé de secours » (brique 66) : suite différente.
    _resultat_secours = Signal(bool, str)

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._config = services.config
        self._vault = getattr(services, "vault", None)
        self._ssh = getattr(services, "ssh", None)
        self._fake = isinstance(self._ssh, FakeSshService)

        # État du panneau « Clés SSH » (briques 33 et 63).
        self._cible = CIBLE_COMPTE  # fichier administré (sélecteur, brique 63)
        self._cles: list = []
        self._empreinte_session = ""
        self._occupe = False  # une écriture est en cours
        self._derniere_copie = ""  # chemin de la dernière sauvegarde faite

        # Contexte de la séquence « clé de secours » en cours (chemin, nom).
        self._secours_prive = ""
        self._secours_nom = ""

        self._build()
        self._resultat_test.connect(self._on_resultat_test)
        self._resultat_secours.connect(self._on_resultat_secours)
        if self._ssh is not None:
            self._ssh.state_changed.connect(self._on_ssh_state)
        self.refresh()

    # ------------------------------------------------------------------ UI
    def _build(self):
        # Pour permettre le redimensionnement de la fenêtre sur les petits écrans,
        # on place tout le contenu dans une zone défilante.
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = ZoneDefilante()
        outer.addWidget(scroll)
        layout = scroll.nouveau_contenu(marges=(20, 8, 20, 16), espacement=12)

        title = QLabel("Sécurité")
        apply_title_style_to_label(title, "main")
        layout.addWidget(title)

        aide = QLabel(_AIDE)
        aide.setWordWrap(True)
        aide.setStyleSheet(
            f"background:{COLORS['bg_alt']}; color:{COLORS['text_secondary']}; "
            f"border:1px solid {COLORS['border']}; border-radius:6px; padding:8px;"
        )
        layout.addWidget(aide)

        layout.addWidget(self._build_cles_card(), 1)

    # ==================================================================
    #                    CLÉS SSH AUTORISÉES (brique 33)
    # ==================================================================
    def _build_cles_card(self) -> QWidget:
        """4e carte : liste des clés du serveur et les quatre gestes."""
        cadre = carte("Clés SSH autorisées")
        v = cadre.layout()

        aide = texte_carte(_AIDE_CLES, secondaire=True)
        v.addWidget(aide)

        # Sélecteur de cible (brique 63). `SafeComboBox` et pas une QComboBox :
        # la carte vit dans une zone défilante, et la molette changerait de
        # fichier administré sans qu'on l'ait demandé.
        ligne_cible = QHBoxLayout()
        ligne_cible.addWidget(texte_carte("Liste de clés :", secondaire=True))
        self._cles_combo = SafeComboBox()
        for cible in CIBLES:
            self._cles_combo.addItem(cible.libelle, cible.identifiant)
        self._cles_combo.currentIndexChanged.connect(self._changer_cible)
        ligne_cible.addWidget(self._cles_combo, 1)
        v.addLayout(ligne_cible)

        self._cles_resume = texte_carte(self._cible.resume, secondaire=True)
        v.addWidget(self._cles_resume)

        self._cles_etat = texte_carte("—", secondaire=True)
        v.addWidget(self._cles_etat)

        self._cles_arbre = QTreeWidget()
        self._cles_arbre.setHeaderLabels(
            ["Clé", "Qualité", "Empreinte", "Restrictions", ""]
        )
        self._cles_arbre.setRootIsDecorated(False)
        self._cles_arbre.setSelectionMode(QAbstractItemView.SingleSelection)
        self._cles_arbre.setMinimumHeight(140)
        entete = self._cles_arbre.header()
        entete.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        entete.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        entete.setSectionResizeMode(2, QHeaderView.Stretch)
        entete.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        entete.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self._cles_arbre.itemSelectionChanged.connect(self._maj_boutons_cles)
        conteneur_arbre, self._cles_voile = poser_voile(self._cles_arbre)
        # Les boutons viendront s'insérer AVANT le tableau (voir plus bas).
        rang_tableau = v.count()
        v.addWidget(conteneur_arbre, 1)

        # Le motif de refus est affiché EN PERMANENCE pour la clé sélectionnée :
        # un refus expliqué d'avance vaut mieux qu'une erreur après le clic.
        self._cles_motif = texte_carte("", secondaire=True)
        v.addWidget(self._cles_motif)

        # Ce que la révocation ne fait PAS (sessions déjà ouvertes) et ce que
        # l'appli fait en plus (initramfs) : dit en permanence, pas seulement
        # dans la confirmation — c'est une propriété de la cible, pas du geste.
        self._cles_rappel = texte_carte("", secondaire=True)
        v.addWidget(self._cles_rappel)

        # Six boutons : en une seule rangée ils imposaient leur largeur à toute
        # la page (texte rogné sur un 11 pouces) ; ils passent à la ligne.
        boutons = FlowLayout(espacement=8)
        self._btn_ajouter = QPushButton("Ajouter une clé…")
        apply_button_style_to_widget(self._btn_ajouter, "success")
        self._btn_ajouter.clicked.connect(self._ajouter_cle)
        boutons.addWidget(self._btn_ajouter)

        self._btn_revoquer = QPushButton("Révoquer…")
        apply_button_style_to_widget(self._btn_revoquer, "danger")
        self._btn_revoquer.clicked.connect(self._revoquer_cle)
        boutons.addWidget(self._btn_revoquer)

        self._btn_generer = QPushButton("Générer une paire sur ce PC…")
        apply_button_style_to_widget(self._btn_generer, "secondary")
        self._btn_generer.clicked.connect(self._generer_paire)
        boutons.addWidget(self._btn_generer)

        self._btn_tester = QPushButton("Tester la connexion…")
        apply_button_style_to_widget(self._btn_tester, "secondary")
        self._btn_tester.clicked.connect(self._tester_connexion)
        boutons.addWidget(self._btn_tester)

        # Brique 66 : générer → autoriser → tester par une vraie connexion →
        # faire SORTIR la clé du PC. N'a de sens que pour le compte de session.
        self._btn_secours = QPushButton("Créer une clé de secours…")
        apply_button_style_to_widget(self._btn_secours, "secondary")
        self._btn_secours.clicked.connect(self._creer_cle_secours)
        boutons.addWidget(self._btn_secours)

        self._btn_recharger = QPushButton("Rafraîchir")
        apply_button_style_to_widget(self._btn_recharger, "reload")
        # `lambda` et pas `self.refresh` : c'est LE geste explicite qui a le
        # droit de demander le mot de passe root pour les cibles hors $HOME
        # (et `clicked` passerait de toute façon son booléen en argument).
        self._btn_recharger.clicked.connect(lambda: self.refresh(explicite=True))
        boutons.addWidget(self._btn_recharger)
        # Barre d'actions au-dessus du tableau : en dessous, elle sortait de
        # l'écran sur un 11 pouces et il fallait défiler pour atteindre « Révoquer ».
        v.insertLayout(rang_tableau, boutons)
        return cadre

    # ----------------------------------------------------- lecture / état
    def _preparer(self, cmd: str, explicite: bool):
        """Prépare un éventuel `sudo` selon la nature du geste (brique 63).

        Une LECTURE automatique (F5, retour sur la page, changement d'état SSH)
        ne doit jamais faire surgir un dialogue de mot de passe : elle passe par
        `sudo_si_disponible`, qui rend `(None, None)` plutôt que de demander —
        la carte affiche alors « indisponible », jamais une liste vide trompeuse.
        Un geste explicite (bouton « Rafraîchir », changement de cible, écriture)
        a le droit de demander. Voir CLAUDE.md §Root/sudo.
        """
        if explicite:
            return preparer_sudo(self, cmd, self._ssh)
        return sudo_si_disponible(cmd, self._ssh)

    def _changer_cible(self):
        """Le sélecteur a bougé : on recharge, et c'est un geste explicite."""
        self._cible = cible_par_id(self._cles_combo.currentData())
        self._cles = []
        self._empreinte_session = ""
        self._remplir_arbre()
        self.refresh(explicite=True)

    def refresh(self, explicite: bool = False):
        """Recharge la liste des clés de la cible (contrat F5 de la fenêtre)."""
        self._cles_resume.setText(self._cible.resume)
        self._cles_rappel.setText(self._cible.rappel)
        self._maj_boutons_cles()
        if self._ssh is None or not self._ssh.is_connected():
            self._cles = []
            self._remplir_arbre()
            self._cles_etat.setText(
                "Non connecté : connectez-vous au serveur (menu Fichier → Se connecter) pour voir "
                "les clés autorisées."
            )
            return
        commande = commande_liste(self._cible)
        a_lancer, entree = self._preparer(commande, explicite)
        if a_lancer is None:
            self._cles = []
            self._remplir_arbre()
            self._cles_etat.setText(
                f"{self._cible.fichier} appartient à root : clique sur "
                "« Rafraîchir » pour saisir le mot de passe et afficher la liste."
            )
            return
        self._cles_etat.setText(f"Lecture de {self._affichage_fichier()}…")
        self._ssh.run_async(a_lancer, self._on_liste, input_data=entree)

    def _affichage_fichier(self) -> str:
        """Chemin de la cible, tel qu'on l'écrit à l'utilisateur."""
        return self._cible.fichier.replace("$HOME", "~", 1)

    def _on_liste(self, result):
        if result.exit_code != 0:
            self._cles = []
            self._remplir_arbre()
            self._cles_etat.setText(
                f"Aucun fichier {self._affichage_fichier()} lisible sur le "
                "serveur (fichier absent, ou droits insuffisants)."
            )
            return
        contenu = result.stdout or ""
        self._cles = parser_authorized_keys(contenu)
        # « La clé que tu utilises en ce moment » n'a de sens que sur le fichier
        # du compte de connexion : ailleurs la comparaison ne matcherait jamais,
        # autant ne pas la faire (et ne pas afficher un chip trompeur).
        if self._cible.compte_de_session:
            # En simulation il n'y a pas de vraie clé locale : la clé « de
            # session » est celle marquée dans la fixture, sans quoi la garde
            # n°1 ne serait jamais exercée au démarrage automatique.
            self._empreinte_session = (
                empreinte_session_simulee(contenu)
                if self._fake
                else empreinte_cle_locale(str(self._config.get("key_path") or ""))
            )
        else:
            self._empreinte_session = ""
        self._remplir_arbre()
        self._cles_etat.setText(self._resume_cles())
        if self._ssh is not None and self._ssh.is_connected():
            # Le mot de passe root vient de servir pour la lecture : ce
            # contrôle croisé n'a donc rien à demander de plus.
            a_lancer, entree = self._preparer(commande_empreintes(self._cible), False)
            if a_lancer is not None:
                self._ssh.run_async(a_lancer, self._on_empreintes, input_data=entree)

    def _on_empreintes(self, result):
        """Contrôle croisé : ce que le serveur, lui, sait lire dans le fichier."""
        if result.exit_code != 0:
            return
        anomalies = controler_empreintes(self._cles, result.stdout or "")
        if anomalies:
            self._cles_etat.setText(self._resume_cles() + "\n⚠ " + "\n⚠ ".join(anomalies))

    def _resume_cles(self) -> str:
        nombre = len(self._cles)
        fichier = self._affichage_fichier()
        if nombre == 0:
            return f"Aucune clé dans {fichier}."
        pluriel = "s" if nombre > 1 else ""
        entete = f"{nombre} clé{pluriel} autorisée{pluriel} dans {fichier}."
        if not self._cible.compte_de_session or self._empreinte_session:
            return entete
        return (
            f"{entete} Ce profil se connecte sans clé locale : aucune entrée "
            "n'est « celle de cette session »."
        )

    def _remplir_arbre(self):
        self._cles_arbre.clear()
        for cle in self._cles:
            item = QTreeWidgetItem([
                cle.commentaire or "(sans nom)",
                qualite(cle),
                cle.empreinte or "(illisible)",
                cle.options or "—",
                "",
            ])
            item.setData(0, Qt.UserRole, cle.empreinte)
            couleur = _COULEURS_QUALITE.get(niveau_qualite(cle))
            if couleur:
                item.setForeground(1, QBrush(QColor(couleur)))
            item.setToolTip(3, cle.options or "aucune restriction")
            self._cles_arbre.addTopLevelItem(item)
            if cle.reconnue and cle.empreinte == self._empreinte_session:
                self._cles_arbre.setItemWidget(
                    item, 4, _chip("cette session", COLORS["primary"])
                )
        self._maj_boutons_cles()

    def _cle_selectionnee(self):
        item = self._cles_arbre.currentItem()
        if item is None:
            return None
        empreinte = item.data(0, Qt.UserRole)
        indice = self._cles_arbre.indexOfTopLevelItem(item)
        if 0 <= indice < len(self._cles):
            return self._cles[indice]
        return next((c for c in self._cles if c.empreinte == empreinte), None)

    def _maj_boutons_cles(self):
        connecte = self._ssh is not None and self._ssh.is_connected()
        self._cles_voile.setVisible(not connecte)
        libre = connecte and not self._occupe
        self._btn_ajouter.setEnabled(libre)
        self._btn_recharger.setEnabled(connecte)
        self._cles_combo.setEnabled(not self._occupe)
        # « Tester la connexion » ouvre une session SSH avec l'utilisateur et
        # l'hôte du profil : sur les deux autres cibles, il testerait le mauvais
        # compte et rassurerait à tort. Masqué, pas grisé — il n'y a rien à
        # débloquer. (« Générer une paire » reste, lui : fabriquer ici la clé
        # d'un poste métier avant de l'autoriser sur le tunnel a du sens.)
        self._btn_tester.setVisible(self._cible.compte_de_session)
        self._btn_secours.setVisible(self._cible.compte_de_session)
        self._btn_secours.setEnabled(libre)
        cle = self._cle_selectionnee()
        if cle is None:
            self._btn_revoquer.setEnabled(False)
            self._cles_motif.setText(
                "Sélectionne une clé pour la révoquer." if self._cles else ""
            )
            return
        motif = motif_refus_revocation(
            self._cles, cle, self._empreinte_session, self._cible.permettre_vide
        )
        self._btn_revoquer.setEnabled(libre and motif is None)
        self._cles_motif.setText(
            f"Révocation impossible : {motif}" if motif else
            f"« {cle.commentaire or 'sans nom'} » peut être révoquée."
        )

    def _on_ssh_state(self, state: str):
        if state == "connecté":
            self.refresh()
        else:
            self._maj_boutons_cles()

    def _require_connected(self) -> bool:
        if self._ssh is not None and self._ssh.is_connected():
            return True
        show_error(
            self,
            "Non connecté",
            "Connectez-vous au serveur (menu Fichier → Se connecter) avant de modifier les clés.",
        )
        return False

    # ------------------------------------------------------- ajout / retrait
    def _ajouter_cle(self):
        if not self._require_connected():
            return
        saisie = _AjoutCleDialog.demander(self)
        if saisie is None:
            return
        collee, nom = saisie
        erreur = valider_cle_publique(collee)
        if erreur is not None:
            # Clé privée collée : rien n'est parti au serveur, et on le dit.
            show_error(self, "Clé refusée", erreur)
            return
        try:
            ligne = composer_ligne_pour_cible(collee, nom, self._cible)
            nouvelles = ajouter_cle(self._cles, ligne)
        except ErreurCles as exc:
            show_error(self, "Clé refusée", str(exc))
            return
        contenu = construire_fichier(nouvelles)
        description = (
            f"Autoriser la clé « {nom} » — {self._cible.libelle}.\n\n"
            f"{self._avertissement_restrictions()}"
            f"Voici le fichier {self._affichage_fichier()} tel qu'il sera écrit "
            "(les lignes de commentaire du fichier actuel ne sont pas "
            "conservées). Une copie horodatée de l'ancien fichier est faite "
            "juste avant."
        )
        if not confirm_action(self, "Ajouter une clé", description, contenu):
            return
        self._ecrire(nouvelles, f"Clé ajoutée ({nom})", "ajoutée")

    def _avertissement_restrictions(self) -> str:
        """Explique la restriction ajoutée automatiquement au compte tunnel."""
        if self._cible.identifiant != "tunnel":
            return ""
        return (
            "La clé ajoutée est automatiquement précédée de ses restrictions :\n"
            'restrict,port-forwarding,permitopen="127.0.0.1:5432"\n'
            "Elle ne pourra ouvrir qu'un tunnel vers la base locale, jamais un "
            "shell ni une autre redirection.\n\n"
        )

    def _revoquer_cle(self):
        if not self._require_connected():
            return
        cle = self._cle_selectionnee()
        if cle is None:
            return
        nom = cle.commentaire or "sans nom"
        try:
            nouvelles = retirer_cle(
                self._cles, cle.empreinte, self._empreinte_session,
                self._cible.permettre_vide,
            )
        except ErreurCles as exc:
            show_error(self, "Révocation impossible", str(exc))
            return
        contenu = construire_fichier(nouvelles)
        if not nouvelles:
            # Cas propre aux cibles `permettre_vide` : geste légitime, mais il
            # ferme la porte pour tout le monde. On l'écrit en toutes lettres
            # plutôt que de compter sur un « 0 clé(s) restante(s) ».
            reste = (
                "PLUS AUCUNE clé ne restera dans ce fichier tant qu'aucune n'y "
                "est remise."
            )
        elif self._cible.compte_de_session:
            reste = (
                f"Il restera {len(nouvelles)} clé(s) autorisée(s), dont celle que "
                "vous utilisez en ce moment si vous êtes connecté par clé."
            )
        else:
            reste = f"Il restera {len(nouvelles)} clé(s) autorisée(s)."
        rappel = f"{self._cible.rappel}\n\n" if self._cible.rappel else ""
        description = (
            f"Révoquer la clé « {nom} » : {self._cible.consequence}.\n\n"
            f"{reste}\n\n"
            f"{rappel}"
            f"Voici le fichier {self._affichage_fichier()} tel qu'il sera écrit ; "
            "une copie horodatée de l'ancien est faite juste avant."
        )
        if not confirm_action(self, "Révoquer une clé", description, contenu,
                              danger=True):
            return
        self._ecrire(nouvelles, f"Clé révoquée ({nom})", "révoquée")

    def _ecrire(self, nouvelles: list, titre_evenement: str, verbe: str,
                apres_succes=None):
        """Sauvegarde horodatée PUIS écriture atomique. L'ordre n'est pas négociable.

        `apres_succes` (brique 66) : appelé à la place de `_proposer_test` quand
        l'écriture a abouti — la séquence « clé de secours » enchaîne alors son
        propre test de connexion et l'étape « faire sortir la clé du PC ».

        Brique 63 : la cible ajoute éventuellement un `sudo` (les deux fichiers
        hors `$HOME`) et une commande d'après-écriture (`update-initramfs` du
        déverrouillage distant). Cette dernière est un temps SÉPARÉ : quand elle
        échoue, le fichier est bien écrit — le dire autrement serait faux, et
        laisser croire la révocation appliquée alors qu'elle ne le sera qu'après
        reconstruction serait le pire des messages.
        """
        cible = self._cible
        contenu = construire_fichier(nouvelles)
        marque = horodatage()
        try:
            cmd_sauvegarde = commande_sauvegarde(marque, cible)
            cmd_ecriture = commande_ecriture(contenu, marque, cible)
        except ErreurCles as exc:
            show_error(self, "Écriture refusée", str(exc))
            return

        # Le mot de passe root est demandé MAINTENANT, avant le premier envoi :
        # une invite au milieu d'une séquence déjà entamée est le pire moment.
        a_sauvegarde, entree_sauvegarde = preparer_sudo(self, cmd_sauvegarde, self._ssh)
        if a_sauvegarde is None:
            return  # saisie annulée : rien n'est parti au serveur

        self._occupe = True
        self._maj_boutons_cles()

        def terminer():
            self._occupe = False
            journal.info(f"{cible.fichier} mis à jour ({verbe}).")
            tracer = getattr(self._services, "evenement", None)
            if tracer is not None:
                # Jamais l'empreinte ni la ligne de clé : l'historique est
                # persistant, ce n'est pas l'endroit pour les archiver.
                tracer("securite", f"{titre_evenement} — {cible.libelle}", "reussite",
                       "sauvegarde du fichier faite avant modification")
            self.refresh()
            if apres_succes is not None:
                apres_succes()
            elif cible.compte_de_session:
                self._proposer_test(verbe)

        def apres_suite(result):
            """Résultat de la commande d'après-écriture (initramfs)."""
            if result.exit_code != 0:
                self._occupe = False
                detail = (result.stderr or "").strip() or f"code {result.exit_code}"
                show_error(
                    self, "Image de démarrage non reconstruite",
                    f"Le fichier de clés A BIEN été modifié, mais "
                    f"« {commande_apres_ecriture(cible)} » a échoué ({detail}).\n\n"
                    "Tant que l'image de démarrage n'est pas reconstruite, le "
                    "changement ne prendra pas effet au prochain démarrage : "
                    "relance la commande à la main avant de redémarrer.",
                )
                self.refresh()
                self._maj_boutons_cles()
                return
            terminer()

        def apres_ecriture(result):
            if result.exit_code != 0:
                self._occupe = False
                detail = (result.stderr or "").strip() or f"code {result.exit_code}"
                show_error(
                    self, "Écriture impossible",
                    f"Le fichier n'a PAS été modifié : {detail}\n\n"
                    f"La copie de sauvegarde reste disponible : {self._derniere_copie}",
                )
                self._maj_boutons_cles()
                return
            suite = commande_apres_ecriture(cible)
            if not suite:
                terminer()
                return
            a_suite, entree_suite = preparer_sudo(self, suite, self._ssh)
            if a_suite is None:
                # Refuser la saisie ici laisserait un fichier écrit et une image
                # non reconstruite : c'est exactement ce qu'il faut dire.
                self._occupe = False
                show_error(
                    self, "Image de démarrage non reconstruite",
                    "Le fichier de clés a bien été modifié, mais l'image de "
                    f"démarrage ne l'a pas été. Lance « {suite} » avant le "
                    "prochain redémarrage, sinon le changement restera sans effet.",
                )
                self.refresh()
                return
            self._cles_etat.setText("Reconstruction de l'image de démarrage…")
            self._ssh.run_async(a_suite, apres_suite, input_data=entree_suite)

        def apres_sauvegarde(result):
            if result.exit_code != 0:
                self._occupe = False
                detail = (result.stderr or "").strip() or f"code {result.exit_code}"
                show_error(
                    self, "Sauvegarde impossible",
                    "Le fichier n'a PAS été modifié : la copie de sauvegarde "
                    f"préalable a échoué ({detail}).",
                )
                self._maj_boutons_cles()
                return
            self._derniere_copie = (
                parser_sauvegarde(result.stdout or "")
                or chemin_sauvegarde_cible(marque, cible)
            )
            a_ecriture, entree_ecriture = preparer_sudo(self, cmd_ecriture, self._ssh)
            if a_ecriture is None:
                self._occupe = False
                self._maj_boutons_cles()
                return
            self._ssh.run_async(a_ecriture, apres_ecriture, input_data=entree_ecriture)

        self._derniere_copie = chemin_sauvegarde_cible(marque, cible)
        self._ssh.run_async(a_sauvegarde, apres_sauvegarde, input_data=entree_sauvegarde)

    def _proposer_test(self, verbe: str):
        """Après modification : proposer une VRAIE nouvelle connexion, tout de suite.

        Même principe que le parcours 13 : on vérifie qu'on peut encore entrer
        pendant que la session actuelle est toujours ouverte, pas après l'avoir
        fermée.
        """
        boite = QMessageBox(self)
        boite.setWindowTitle("Clé " + verbe)
        boite.setIcon(QMessageBox.Information)
        boite.setText(f"Clé {verbe}. Copie de sauvegarde : {self._derniere_copie}")
        boite.setInformativeText(
            "Ne fermez pas cette session tout de suite : testez d'abord une "
            "nouvelle connexion par clé, dans une session séparée. Si elle "
            "échoue, votre session actuelle est encore là pour rattraper."
        )
        tester = boite.addButton("Tester la connexion…", QMessageBox.AcceptRole)
        plus_tard = boite.addButton("Plus tard", QMessageBox.RejectRole)
        apply_button_style_to_widget(tester, "success")
        apply_button_style_to_widget(plus_tard, "secondary")
        boite.exec()
        if boite.clickedButton() is tester:
            self._tester_connexion()

    # --------------------------------------------- génération / test de clé
    def _generer_paire(self):
        """Génère une paire Ed25519 **sur ce PC** — la privée n'en sort jamais."""
        # Depuis le 27/12/2026 : `~/.ssh/gestionnaire_serveur/`, plus le dossier
        # `cles/` du programme (les clés qui y sont restent valables). Un nom
        # libre est proposé, pour qu'une paire de plus (autre serveur, autre
        # poste) ne vise jamais le fichier d'une précédente.
        defaut = chemin_cle_libre(dossier_cles_application(), "id_gestionnaire")
        saisie = _GenerationDialog.demander(self, defaut)
        if saisie is None:
            return
        chemin, nom, phrase = saisie
        try:
            prive, ligne = generer_paire_ed25519(chemin, nom, phrase)
        except (ErreurCles, OSError) as exc:
            show_error(self, "Génération impossible", str(exc))
            return
        journal.info("Paire de clés Ed25519 générée sur ce PC.")
        boite = QMessageBox(self)
        boite.setWindowTitle("Paire de clés créée")
        boite.setIcon(QMessageBox.Information)
        boite.setText(f"Clé privée : {prive}\nClé publique : {prive}.pub")
        boite.setInformativeText(
            "La clé privée ne quitte jamais ce PC : rien n'a été envoyé au "
            "serveur. La phrase de passe, si vous en avez mis une, n'est mémorisée "
            "nulle part.\n\n"
            + (
                "Étape suivante : autoriser la clé publique sur le serveur, puis "
                "renseigner ce chemin comme clé du profil."
                if self._cible.compte_de_session else
                f"Étape suivante : autoriser la clé publique — {self._cible.libelle}. "
                "La moitié privée est à transmettre au poste concerné ; ce profil, "
                "lui, continue de se connecter avec sa propre clé."
            )
        )
        autoriser = boite.addButton("Autoriser cette clé…", QMessageBox.AcceptRole)
        fermer = boite.addButton("Plus tard", QMessageBox.RejectRole)
        apply_button_style_to_widget(autoriser, "success")
        apply_button_style_to_widget(fermer, "secondary")
        boite.exec()
        if boite.clickedButton() is not autoriser:
            return
        if not self._require_connected():
            return
        self._ajouter_ligne_directe(ligne, nom, prive)

    def _ajouter_ligne_directe(self, ligne: str, nom: str, prive: str):
        """Autorise une clé qu'on vient de générer (pas de collage à valider)."""
        try:
            ligne = composer_ligne_pour_cible(ligne, nom, self._cible)
            nouvelles = ajouter_cle(self._cles, ligne)
        except ErreurCles as exc:
            show_error(self, "Clé refusée", str(exc))
            return
        contenu = construire_fichier(nouvelles)
        if not confirm_action(
            self, "Ajouter une clé",
            f"Autoriser la clé « {nom} » qui vient d'être créée sur ce PC — "
            f"{self._cible.libelle}.\n\n"
            f"{self._avertissement_restrictions()}"
            f"Voici le fichier {self._affichage_fichier()} tel qu'il sera écrit.",
            contenu,
        ):
            return
        # « Clé du profil » ne vaut que pour le compte de connexion : sur les
        # deux autres cibles, cette clé est celle d'un AUTRE poste (ou d'un
        # autre usage), et la proposer comme clé de connexion serait un
        # contresens — l'appli n'ouvre pas ses sessions avec.
        if self._cible.compte_de_session and QMessageBox.question(
            self, "Clé du profil",
            f"Utiliser désormais cette clé pour ce profil ?\n\n{prive}",
        ) == QMessageBox.Yes:
            self._config.set("key_path", prive)
        self._ecrire(nouvelles, f"Clé ajoutée ({nom})", "ajoutée")

    def _tester_connexion(self):
        """Teste une clé dans une instance SSH DÉDIÉE (la principale n'y touche pas)."""
        depart = str(self._config.get("key_path") or "") or (
            dossier_cles_application() if os.path.isdir(dossier_cles_application())
            else dossier_donnees()
        )
        chemin, _ = QFileDialog.getOpenFileName(
            self, "Clé privée à tester", depart, "Tous les fichiers (*)"
        )
        if not chemin:
            return
        if self._fake:
            QMessageBox.information(
                self, "Mode simulation",
                "Aucune connexion réelle n'est ouverte en mode simulation : "
                "ce test n'a de sens que face au vrai serveur.",
            )
            return
        phrase, ok = QInputDialog.getText(
            self, "Phrase de passe",
            "Phrase de passe de la clé (vide si elle n'en a pas) :",
            QLineEdit.Password,
        )
        if not ok:
            return
        hote = str(self._config.get("host") or "")
        port = int(self._config.get("port") or 22)
        utilisateur = str(self._config.get("user") or "root")
        self._btn_tester.setEnabled(False)

        def travail():
            ok_test, message = essai_connexion_cle(
                hote, port, utilisateur, chemin, phrase
            )
            self._resultat_test.emit(ok_test, message)

        QThreadPool.globalInstance().start(_Runnable(travail))

    def _on_resultat_test(self, ok: bool, message: str):
        self._btn_tester.setEnabled(True)
        journal.info(f"Test de connexion par clé : {'succès' if ok else 'échec'}.")
        if ok:
            QMessageBox.information(self, "Connexion par clé", message)
        else:
            show_error(self, "Connexion par clé", message)

    # ------------------------------------------- séquence « clé de secours » (66)
    def _creer_cle_secours(self):
        """Générer → autoriser → tester par une VRAIE connexion → faire sortir
        la clé du PC. Tant que le test n'a pas abouti, rien de plus n'est
        proposé — c'est aussi ce qui rend l'audit « porte de secours »
        vérifiable (il ne passe au vert que quand le fichier local a disparu).
        """
        if not self._cible.compte_de_session:
            return
        if not self._require_connected():
            return
        if self._fake:
            QMessageBox.information(
                self, "Mode simulation",
                "La séquence « clé de secours » ouvre une vraie seconde "
                "connexion SSH pour se prouver elle-même : elle n'a de sens que "
                "face au vrai serveur.",
            )
            return
        defaut = chemin_cle_libre(dossier_cles_application(), "id_secours")
        saisie = _GenerationDialog.demander(self, defaut)
        if saisie is None:
            return
        chemin, nom, phrase = saisie
        nom = nom or "Clé de secours"
        try:
            prive, ligne = generer_paire_ed25519(
                chemin, "gestionnaire-serveur:secours", phrase
            )
        except (ErreurCles, OSError) as exc:
            show_error(self, "Génération impossible", str(exc))
            return
        journal.info("Paire de clés de secours générée sur ce PC.")
        try:
            ligne = composer_ligne_pour_cible(ligne, nom, self._cible)
            nouvelles = ajouter_cle(self._cles, ligne)
        except ErreurCles as exc:
            show_error(self, "Clé refusée", str(exc))
            return
        contenu = construire_fichier(nouvelles)
        if not confirm_action(
            self, "Autoriser la clé de secours",
            "Autoriser sur le serveur la paire de secours qu'on vient de créer "
            "sur ce PC.\n\n"
            "Étape suivante imposée : une VRAIE connexion de test avec cette "
            "clé. Tant qu'elle n'a pas abouti, la séquence ne propose rien de "
            "plus.\n\n"
            f"Voici le fichier {self._affichage_fichier()} tel qu'il sera "
            "écrit ; une copie horodatée de l'ancien est faite juste avant.",
            contenu,
        ):
            return
        self._ecrire(
            nouvelles, f"Clé de secours ajoutée ({nom})", "ajoutée",
            apres_succes=lambda: self._tester_cle_secours(prive, phrase, nom),
        )

    def _tester_cle_secours(self, prive: str, phrase: str, nom: str):
        """Vraie seconde connexion avec la clé de secours, dans un client dédié."""
        self._secours_prive = prive
        self._secours_nom = nom
        hote = str(self._config.get("host") or "")
        port = int(self._config.get("port") or 22)
        utilisateur = str(self._config.get("user") or "root")
        self._occupe = True
        self._maj_boutons_cles()
        self._cles_etat.setText("Test de la clé de secours par une vraie connexion…")

        def travail():
            ok, message = essai_connexion_cle(
                hote, port, utilisateur, prive, phrase,
                message_succes="La clé de secours ouvre bien une session sur le serveur.",
            )
            self._resultat_secours.emit(ok, message)

        QThreadPool.globalInstance().start(_Runnable(travail))

    def _on_resultat_secours(self, ok: bool, message: str):
        self._occupe = False
        self._maj_boutons_cles()
        self._cles_etat.setText(self._resume_cles())
        journal.info(f"Test de la clé de secours : {'succès' if ok else 'échec'}.")
        if not ok:
            show_error(
                self, "Clé de secours : test échoué",
                message + "\n\nLa clé est autorisée sur le serveur, mais la "
                "connexion de test n'a pas abouti — ne compte pas encore "
                "dessus. Vérifiez la clé, puis relancez « Tester la connexion… ».",
            )
            return
        self._proposer_sortie_cle_secours(self._secours_prive, self._secours_nom)

    def _proposer_sortie_cle_secours(self, prive: str, nom: str):
        """Le point de toute la séquence : faire sortir la clé de ce PC."""
        boite = QMessageBox(self)
        boite.setWindowTitle("Clé de secours : la faire sortir de ce PC")
        boite.setIcon(QMessageBox.Information)
        boite.setText(
            f"La clé de secours « {nom} » est autorisée et testée.\n\n"
            f"Clé privée : {prive}\nClé publique : {prive}.pub"
        )
        boite.setInformativeText(
            "Elle ne sert de porte de secours QUE si elle est ailleurs que sur "
            "ce PC : deux clés dans le même tiroir ne font qu'une porte.\n\n"
            "Où la mettre : une clé USB rangée à un autre endroit, ou un "
            "gestionnaire de mots de passe (Vaultwarden est au catalogue). "
            "Recopiez les DEUX fichiers, vérifiez que vous pouvez les rouvrir, PUIS "
            "revenez ici.\n\n"
            "Une fois la copie faite ailleurs, vous pouvez effacer la copie locale : "
            "l'audit « porte de secours » ne passe au vert que quand ce PC ne "
            "détient plus le fichier. Pour retester cette clé plus tard, il "
            "faudra la remettre le temps du test."
        )
        ouvrir = boite.addButton("Ouvrir le dossier", QMessageBox.ActionRole)
        effacer = boite.addButton("Effacer la copie locale…",
                                  QMessageBox.DestructiveRole)
        boite.addButton("Plus tard", QMessageBox.RejectRole)
        apply_button_style_to_widget(effacer, "danger")
        boite.exec()
        clic = boite.clickedButton()
        if clic is ouvrir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(
                os.path.dirname(prive) or dossier_donnees()))
            self._proposer_sortie_cle_secours(prive, nom)
        elif clic is effacer:
            self._effacer_cle_secours_locale(prive)

    def _effacer_cle_secours_locale(self, prive: str):
        """Supprime les fichiers de la clé de secours — EUX SEULS, jamais un motif."""
        fichiers = [p for p in (prive, prive + ".pub") if os.path.isfile(p)]
        if not fichiers:
            QMessageBox.information(
                self, "Déjà fait",
                "Aucun fichier local pour cette clé : la copie est déjà partie.",
            )
            return
        liste = "\n".join(fichiers)
        if not confirm_action(
            self, "Effacer la copie locale de la clé de secours",
            "Supprimer de CE PC les fichiers de la clé de secours qu'on vient "
            "de créer — et EUX SEULS.\n\n"
            "À ne faire qu'une fois la clé recopiée ailleurs et vérifiée : "
            "l'application ne peut pas savoir qu'elle est ailleurs, seulement "
            "qu'elle n'est plus ici.\n\n"
            f"Fichiers supprimés :\n{liste}",
            "# action locale (sur ce PC) — aucune commande n'est envoyée au serveur",
            danger=True,
        ):
            return
        erreurs = []
        for p in fichiers:
            try:
                os.remove(p)
            except OSError as exc:
                erreurs.append(f"{p} : {exc}")
        if erreurs:
            show_error(self, "Suppression incomplète", "\n".join(erreurs))
            return
        journal.info("Copie locale de la clé de secours effacée.")
        tracer = getattr(self._services, "evenement", None)
        if tracer is not None:
            try:
                tracer("securite", "Clé de secours : copie locale effacée",
                       "reussite", "la clé de secours ne dépend plus de ce PC")
            except Exception:  # noqa: BLE001
                pass
        QMessageBox.information(
            self, "Fait",
            "La copie locale est supprimée. Relancez l'audit « porte de "
            "secours » pour confirmer que le serveur a maintenant un accès qui "
            "ne dépend pas de ce PC.",
        )

    # ------------------------------------------------- cycle de vie / état
    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def minimumSizeHint(self) -> QSize:
        from PySide6.QtCore import QSize
        return QSize(280, 240)


class _AjoutCleDialog(QDialog):
    """Collage d'une clé **publique** + nom obligatoire.

    Le nom est obligatoire et ce n'est pas de la coquetterie : sans lui,
    personne ne saura dans un an quelle clé révoquer — et c'est précisément le
    jour où l'on est pressé.
    """

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Ajouter une clé SSH")
        adapter_dialogue_ecran(self, 620, 420, largeur_min=360, hauteur_min=280)
        layout = QVBoxLayout(self)

        avertissement = QLabel(
            "Collez ici votre clé <b>publique</b> — le contenu du fichier « .pub », "
            "une seule ligne.<br>Ne collez jamais votre clé privée : elle ne doit "
            "pas quitter votre PC."
        )
        avertissement.setWordWrap(True)
        avertissement.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(avertissement)

        self._cle = QPlainTextEdit()
        self._cle.setPlaceholderText("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5... utilisateur@machine")
        self._cle.setMinimumHeight(90)
        layout.addWidget(self._cle)

        form = QFormLayout()
        self._nom = QLineEdit()
        self._nom.setPlaceholderText("PC bureau, portable Yannis…")
        form.addRow("Nom de cette clé", self._nom)
        layout.addLayout(form)

        buttons = QDialogButtonBox()
        ok = buttons.addButton("Vérifier et continuer", QDialogButtonBox.AcceptRole)
        cancel = buttons.addButton("Annuler", QDialogButtonBox.RejectRole)
        apply_button_style_to_widget(ok, "success")
        apply_button_style_to_widget(cancel, "secondary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @classmethod
    def demander(cls, parent) -> tuple[str, str] | None:
        """(clé collée, nom) ou None si annulé."""
        dialog = cls(parent)
        if dialog.exec() != QDialog.Accepted:
            return None
        return dialog._cle.toPlainText().strip(), dialog._nom.text().strip()


class _GenerationDialog(QDialog):
    """Génération d'une paire Ed25519 sur ce PC : chemin, nom, phrase de passe."""

    def __init__(self, parent, chemin_defaut: str):
        super().__init__(parent)
        self.setWindowTitle("Générer une paire de clés sur ce PC")
        adapter_dialogue_ecran(self, 620, 420, largeur_min=360, hauteur_min=300)
        layout = QVBoxLayout(self)

        explication = QLabel(
            "La paire est créée <b>sur ce PC</b>, sans rien demander au serveur. "
            "La clé privée ne le quittera jamais ; seule la clé publique sera "
            "proposée à l'ajout. La phrase de passe est facultative mais "
            "<b>conseillée</b> : sans elle, quiconque copie le dossier de "
            "l'application peut ouvrir le serveur. Elle n'est écrite nulle part : "
            "l'application la demande une fois par session."
        )
        explication.setWordWrap(True)
        explication.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(explication)

        form = QFormLayout()
        # « Parcourir… » (22/12/2026) : le seul champ de fichier du PC qui
        # n'avait pas de bouton. La saisie à la main reste possible.
        from ui.champ_emplacement import COTE_PC, PC_ENREGISTRER, ChampEmplacement

        self._chemin = ChampEmplacement(
            chemin_defaut, self, cote=COTE_PC, mode=PC_ENREGISTRER,
            titre="Où enregistrer la clé privée")
        form.addRow("Fichier de la clé privée", self._chemin)
        self._nom = QLineEdit()
        self._nom.setPlaceholderText("PC bureau, portable Yannis…")
        form.addRow("Nom de cette clé", self._nom)
        self._phrase = QLineEdit()
        self._phrase.setEchoMode(QLineEdit.Password)
        form.addRow("Phrase de passe (facultative)", self._phrase)
        self._confirmation = QLineEdit()
        self._confirmation.setEchoMode(QLineEdit.Password)
        form.addRow("Confirmation", self._confirmation)
        layout.addLayout(form)

        buttons = QDialogButtonBox()
        ok = buttons.addButton("Générer", QDialogButtonBox.AcceptRole)
        cancel = buttons.addButton("Annuler", QDialogButtonBox.RejectRole)
        apply_button_style_to_widget(ok, "success")
        apply_button_style_to_widget(cancel, "secondary")
        buttons.accepted.connect(self._valider)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _valider(self):
        if not self._chemin.text().strip():
            show_error(self, "Chemin manquant", "Indique où écrire la clé privée.")
            return
        if not self._nom.text().strip():
            show_error(
                self, "Nom manquant",
                "Donne un nom à cette clé : c'est ce qui permettra de la "
                "révoquer sans hésiter le jour venu.",
            )
            return
        if self._phrase.text() != self._confirmation.text():
            show_error(self, "Confirmation", "Les deux phrases de passe diffèrent.")
            return
        self.accept()

    @classmethod
    def demander(cls, parent, chemin_defaut: str) -> tuple[str, str, str] | None:
        """(chemin, nom, phrase de passe) ou None si annulé."""
        dialog = cls(parent, chemin_defaut)
        if dialog.exec() != QDialog.Accepted:
            return None
        return (
            dialog._chemin.text().strip(),
            dialog._nom.text().strip(),
            dialog._phrase.text(),
        )


def get_page():
    """Descripteur de page pour la fenêtre principale (registre par importlib)."""
    from ui.main_window import PageDef

    return PageDef("securite", "Sécurité", 70, SecuritePage)
