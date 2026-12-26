"""modules/fichiers.py — client FTP / FTPS / SFTP (brique 78).

Depuis le 26/11/2026, c'est l'onglet « FTP / SFTP » de la page Stockage
(`modules/stockage.py`, `FichiersPage(services, integree=True)`) : le module
n'expose plus de page à lui (l'ancien identifiant « fichiers » est redirigé).

Un explorateur pour un espace de fichiers distant qui n'est PAS le serveur géré
par l'appli (hébergement mutualisé, NAS, autre machine). Indépendant de la
connexion SSH principale : la page marche même déconnecté du serveur.

Toute la logique réseau vit dans `core/fichiers_distants.py` (testée, sans Qt).
Ici : l'interface, et le branchement sur les threads.

Threads (règle du projet : l'interface ne bloque JAMAIS sur le réseau) :
  * la **navigation** (lister, créer, supprimer) passe par UN client gardé ouvert,
    sérialisé par un verrou — ftplib n'est pas réentrant ;
  * chaque **transfert** ouvre SA PROPRE connexion et la referme : l'annuler ne
    met jamais la navigation en vrac, et on peut continuer à parcourir pendant
    qu'un fichier part. Les transferts s'enchaînent un par un.

Mot de passe : jamais dans `config.json`. Mémorisé dans le coffre seulement si
l'utilisateur le demande ET que le coffre est déverrouillé ; sinon demandé à la
connexion et gardé en mémoire vive pour la session.
"""
from __future__ import annotations

import os
import threading
from collections import deque

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    COLORS,
    apply_button_style_to_widget,
    apply_title_style_to_label,
    get_progressbar_style,
)
from core import fichiers_distants as fd
from core import liste_fichiers as lf
from core.journal import journal
from custom_widgets import SafeComboBox
from ui.helpers import (
    FlowLayout,
    carte,
    confirm_action,
    demander_confiance_cle_hote,
    show_error,
    texte_carte,
)
from ui.vue_fichiers import VueFichiers

_ID_DEMO = "demo"


def _horodatage(date: str):
    """Instant (secondes) d'une date `JJ/MM/AAAA HH:MM` pour trier ; None sinon."""
    from datetime import datetime

    try:
        return datetime.strptime(lf.date_fr(date), "%d/%m/%Y %H:%M").timestamp()
    except ValueError:
        return None
_PORT_PAR_DEFAUT = fd.PORTS_PAR_DEFAUT


# ============================================================================
#                          EXÉCUTION HORS DU THREAD UI
# ============================================================================
class _Executeur(QObject):
    """Lance `travail()` dans le pool ; `on_done(résultat, erreur)` revient dans l'UI.

    `erreur` est un texte lisible, ou "" si tout s'est bien passé. Une exception
    qui n'est pas une `ErreurFichiers` (bug) est rendue avec son type, jamais avalée.
    """

    _fini = Signal(object, object, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fini.connect(self._livrer)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(4)

    def lancer(self, travail, on_done):
        def corps():
            try:
                resultat, erreur = travail(), ""
            except fd.TransfertAnnule:
                resultat, erreur = None, "Transfert annulé."
            except fd.ErreurFichiers as exc:
                resultat, erreur = None, str(exc)
            except Exception as exc:  # noqa: BLE001 — jamais silencieux
                resultat, erreur = None, f"Erreur inattendue ({exc.__class__.__name__}) : {exc}"
            self._fini.emit(on_done, resultat, erreur)

        runnable = QRunnable.create(corps)
        self._pool.start(runnable)

    def _livrer(self, on_done, resultat, erreur):
        on_done(resultat, erreur)

    def attendre(self, ms: int = 3000):
        self._pool.waitForDone(ms)


class _DialogueConnexion(QDialog):
    def __init__(self, parent, connexion: fd.Connexion, autres, coffre_ouvert: bool,
                 mot_de_passe_enregistre: bool):
        super().__init__(parent)
        self.setWindowTitle("Connexion de fichiers")
        self.setModal(True)
        self._id = connexion.id
        self._autres = autres

        form = QFormLayout()
        self._nom = QLineEdit(connexion.nom)
        self._nom.setPlaceholderText("ex. Mon hébergement OVH")
        self._protocole = SafeComboBox()
        for code in fd.PROTOCOLES:
            self._protocole.addItem(fd.LIBELLES_PROTOCOLE[code], code)
        self._protocole.setCurrentIndex(fd.PROTOCOLES.index(connexion.protocole))
        self._hote = QLineEdit(connexion.hote)
        self._hote.setPlaceholderText("ex. ftp.cluster000.hosting.ovh.net")
        self._port = QSpinBox()
        self._port.setRange(1, 65535)
        self._port.setValue(int(connexion.port))
        self._utilisateur = QLineEdit(connexion.utilisateur)
        self._dossier = QLineEdit(connexion.dossier_initial)
        self._mdp = QLineEdit()
        self._mdp.setEchoMode(QLineEdit.Password)
        self._mdp.setPlaceholderText(
            "(inchangé)" if mot_de_passe_enregistre else "demandé à la connexion si laissé vide")
        self._memoriser = QCheckBox("Mémoriser le mot de passe (chiffré sur ce PC)")
        self._memoriser.setChecked(mot_de_passe_enregistre and coffre_ouvert)
        self._memoriser.setEnabled(coffre_ouvert)
        if not coffre_ouvert:
            self._memoriser.setToolTip(
                "Le verrou de l'application n'est pas ouvert : activez le mot de passe "
                "maître dans Réglages → Application pour pouvoir mémoriser un mot de passe.")
        self._certificat = QCheckBox("Vérifier le certificat du serveur (recommandé)")
        self._certificat.setChecked(connexion.verifier_certificat)

        form.addRow("Nom", self._nom)
        form.addRow("Protocole", self._protocole)
        form.addRow("Serveur", self._hote)
        form.addRow("Port", self._port)
        form.addRow("Identifiant", self._utilisateur)
        form.addRow("Mot de passe", self._mdp)
        form.addRow("", self._memoriser)
        form.addRow("Dossier de départ", self._dossier)
        form.addRow("", self._certificat)

        self._alerte = QLabel()
        self._alerte.setWordWrap(True)
        self._alerte.setStyleSheet(f"color:{COLORS['danger']};")
        self._conseil = QLabel()
        self._conseil.setWordWrap(True)
        self._conseil.setStyleSheet(f"color:{COLORS['text_secondary']};")

        boutons = QHBoxLayout()
        boutons.addStretch(1)
        annuler = QPushButton("Annuler")
        apply_button_style_to_widget(annuler, "secondary")
        annuler.clicked.connect(self.reject)
        ok = QPushButton("Enregistrer")
        apply_button_style_to_widget(ok, "primary")
        ok.clicked.connect(self._valider)
        ok.setDefault(True)
        boutons.addWidget(annuler)
        boutons.addWidget(ok)

        racine = QVBoxLayout(self)
        racine.addLayout(form)
        racine.addWidget(self._conseil)
        racine.addWidget(self._alerte)
        racine.addLayout(boutons)

        self._dernier_defaut = _PORT_PAR_DEFAUT[connexion.protocole]
        self._protocole.currentIndexChanged.connect(self._protocole_change)
        self._protocole_change()
        self.setMinimumWidth(460)

    def _code_protocole(self) -> str:
        return self._protocole.currentData() or "sftp"

    def _protocole_change(self):
        code = self._code_protocole()
        if self._port.value() == self._dernier_defaut:   # port jamais touché à la main
            self._port.setValue(_PORT_PAR_DEFAUT[code])
        self._dernier_defaut = _PORT_PAR_DEFAUT[code]
        self._certificat.setVisible(code == "ftps")
        conseils = {
            "sftp": "Passe par SSH : chiffré, et la clé du serveur est mémorisée à la "
                    "première connexion. Sur un hébergement OVH mutualisé, SFTP n'existe "
                    "que sur certaines offres.",
            "ftps": "FTP chiffré par TLS : c'est le bon choix sur un hébergement mutualisé "
                    "OVH (port 21).",
            "ftp": "ATTENTION : votre identifiant et votre mot de passe circulent en clair "
                   "sur le réseau. À n'utiliser que sur un réseau de confiance, "
                   "ou faute de mieux.",
        }
        self._conseil.setText(conseils[code])

    def _valider(self):
        c = self.connexion()
        problemes = fd.valider_connexion(c, self._autres)
        if problemes:
            self._alerte.setText("\n".join(problemes))
            return
        self.accept()

    def connexion(self) -> fd.Connexion:
        return fd.Connexion(
            id=self._id, nom=self._nom.text().strip(), protocole=self._code_protocole(),
            hote=self._hote.text().strip(), port=self._port.value(),
            utilisateur=self._utilisateur.text().strip(),
            dossier_initial=fd.normaliser(self._dossier.text().strip() or "/"),
            verifier_certificat=self._certificat.isChecked(),
        )

    def mot_de_passe(self) -> str:
        return self._mdp.text()

    def memoriser(self) -> bool:
        return self._memoriser.isChecked()


# ============================================================================
#                                    PAGE
# ============================================================================
class FichiersPage(QWidget):
    """Explorateur FTP / FTPS / SFTP : connexions, navigation, transferts."""

    def __init__(self, services, integree: bool = False):
        super().__init__()
        # `integree=True` : onglet « FTP / SFTP » de la page Stockage, qui porte
        # déjà le titre et les marges — ni titre ni marge ici.
        self._integree = integree
        self._services = services
        self._config = services.config
        self._vault = getattr(services, "vault", None)
        self._factice = bool(getattr(services.ssh, "fichiers_factices", False))
        self._exec = _Executeur(self)

        self._connexions: list[fd.Connexion] = []
        self._mdp_session: dict[str, str] = {}      # mémoire vive seulement
        self._courante: fd.Connexion | None = None  # connexion ouverte
        self._client: fd.ClientDistant | None = None
        self._verrou = threading.Lock()             # sérialise la navigation
        self._chemin = "/"
        self._entrees: list[fd.Entree] = []
        self._generation = 0                        # invalide les réponses périmées

        self._file: deque = deque()                 # transferts en attente
        self._en_cours: dict | None = None
        self._annulation = threading.Event()

        self._construire()
        self._recharger_connexions()
        self._maj_etat()

    # ---------------------------------------------------------------- UI
    def _construire(self):
        racine = QVBoxLayout(self)
        racine.setSpacing(10)
        if self._integree:
            racine.setContentsMargins(0, 0, 0, 0)
        else:
            racine.setContentsMargins(20, 8, 20, 16)
            titre = QLabel("Fichiers")
            apply_title_style_to_label(titre, "main")
            racine.addWidget(titre)

        # -- connexions
        cadre = carte("Connexion")
        ligne = QWidget()
        flux = FlowLayout(ligne, marge=0, espacement=8)
        self._combo = SafeComboBox()
        self._combo.setMinimumWidth(240)
        self._combo.currentIndexChanged.connect(self._maj_etat)
        flux.addWidget(self._combo)
        self._btn_connecter = self._bouton("Se connecter", "primary", self._basculer_connexion)
        self._btn_nouvelle = self._bouton("Nouvelle…", "secondary", self._nouvelle)
        self._btn_modifier = self._bouton("Modifier…", "secondary", self._modifier)
        self._btn_retirer = self._bouton("Retirer…", "secondary", self._retirer)
        for b in (self._btn_connecter, self._btn_nouvelle, self._btn_modifier, self._btn_retirer):
            flux.addWidget(b)
        cadre.layout().addWidget(ligne)
        self._etat = texte_carte("", secondaire=True)
        cadre.layout().addWidget(self._etat)
        self._alerte_clair = texte_carte("")
        self._alerte_clair.setStyleSheet(f"color:{COLORS['danger']}; border:none;")
        self._alerte_clair.setVisible(False)
        cadre.layout().addWidget(self._alerte_clair)
        racine.addWidget(cadre)

        # -- gestes : des QAction partagées par la barre, ses menus et le clic
        #    droit (un seul état activé/désactivé), comme dans l'explorateur du
        #    serveur (`modules/applications_v1.ExplorateurStockage`).
        def action(texte, slot, aide):
            act = QAction(texte, self)
            act.setToolTip(aide)
            act.setEnabled(False)
            act.triggered.connect(lambda _=False: slot())
            return act

        self._act_telecharger = action(
            "Télécharger…", self._telecharger,
            "Enregistre les fichiers sélectionnés sur ce PC (les dossiers sont ignorés).",
        )
        self._act_supprimer = action(
            "Supprimer…", self._supprimer,
            "Supprime la sélection (Suppr). Un dossier se supprime seulement s'il est "
            "vide. Il n'y a pas de corbeille.",
        )
        self._act_nouveau_dossier = action(
            "Nouveau dossier…", self._nouveau_dossier,
            "Crée un dossier vide dans le dossier affiché.",
        )
        self._act_envoyer_fichiers = action(
            "Des fichiers du PC…", self._choisir_envoi,
            "Envoie un ou plusieurs fichiers de ce PC dans le dossier affiché. Vous pouvez "
            "aussi les glisser depuis l'Explorateur Windows.",
        )
        self._act_envoyer_dossier = action(
            "Un dossier du PC…", self._choisir_envoi_dossier,
            "Envoie un dossier complet de ce PC, sous-dossiers compris. Vous pouvez aussi "
            "le glisser depuis l'Explorateur Windows.",
        )

        # -- barre d'actions : mêmes boutons, mêmes mots et même place (au-dessus
        #    de la liste) que l'explorateur du serveur : Remonter, Actualiser,
        #    Nouveau, Envoyer, Actions.
        actions = QWidget()
        af = FlowLayout(actions, marge=0, espacement=8)
        self._btn_parent = self._bouton("Remonter", "secondary", self._remonter)
        self._btn_parent.setToolTip("Revient au dossier parent (Retour arrière).")
        self._btn_actualiser = self._bouton("Actualiser", "reload", self._actualiser)
        self._btn_actualiser.setToolTip("Relit le dossier sur le serveur (F5).")
        self._btn_nouveau = self._bouton("Nouveau", "secondary", lambda: None)
        self._btn_nouveau.setToolTip("Crée un dossier ici.")
        menu_nouveau = QMenu(self._btn_nouveau)
        menu_nouveau.setToolTipsVisible(True)
        menu_nouveau.addAction(self._act_nouveau_dossier)
        self._btn_nouveau.setMenu(menu_nouveau)
        self._btn_envoyer = self._bouton("Envoyer", "secondary", lambda: None)
        self._btn_envoyer.setToolTip(
            "Envoie des fichiers ou un dossier de ce PC dans le dossier affiché. "
            "Vous pouvez aussi les glisser dans la liste.")
        menu_envoi = QMenu(self._btn_envoyer)
        menu_envoi.setToolTipsVisible(True)
        menu_envoi.addAction(self._act_envoyer_fichiers)
        menu_envoi.addAction(self._act_envoyer_dossier)
        self._btn_envoyer.setMenu(menu_envoi)
        self._btn_actions = self._bouton("Actions", "primary", lambda: None)
        self._btn_actions.setToolTip(
            "Ce que l'on peut faire avec la sélection (aussi au clic droit).")
        menu_actions = QMenu(self._btn_actions)
        menu_actions.setToolTipsVisible(True)
        menu_actions.addAction(self._act_telecharger)
        menu_actions.addAction(self._act_supprimer)
        self._btn_actions.setMenu(menu_actions)
        for b in (self._btn_parent, self._btn_actualiser, self._btn_nouveau,
                  self._btn_envoyer, self._btn_actions):
            af.addWidget(b)
        racine.addWidget(actions)
        aide = QLabel("Double-cliquez un dossier pour l'ouvrir ; clic droit pour les autres "
                      "gestes. Glissez des fichiers ou des dossiers depuis l'Explorateur "
                      "Windows dans la liste pour les envoyer. Un dossier se supprime "
                      "seulement s'il est vide.")
        aide.setWordWrap(True)
        aide.setStyleSheet(f"color:{COLORS['text_secondary']};")
        racine.addWidget(aide)

        # -- navigation + liste : affichage commun avec l'explorateur du serveur
        #    (fil d'Ariane, tri, recherche, raccourcis, clic droit, dépôt).
        self._vue = VueFichiers(self, colonnes=(lf.COL_NOM, lf.COL_TAILLE, lf.COL_DATE))
        self._arbre = self._vue.arbre
        self._vue.ouvrir_demande.connect(self._ouvrir_element)
        self._vue.remonter_demande.connect(self._remonter)
        self._vue.actualiser_demande.connect(
            lambda: self._btn_actualiser.isEnabled() and self._actualiser()
        )
        self._vue.supprimer_demande.connect(
            lambda: self._act_supprimer.isEnabled() and self._supprimer()
        )
        self._vue.chemin_choisi.connect(self._aller)
        self._vue.elements_deposes.connect(self._envoyer_chemins)
        self._vue.menu_demande.connect(self._menu_clic_droit)
        self._vue.selection_changee.connect(self._maj_etat)
        racine.addWidget(self._vue, 1)

        # -- transferts
        self._cadre_transfert = carte()
        self._lib_transfert = texte_carte("")
        self._barre = QProgressBar()
        self._barre.setStyleSheet(get_progressbar_style())
        self._barre.setTextVisible(False)
        self._btn_annuler = self._bouton("Annuler", "secondary", self._annuler_transferts)
        self._cadre_transfert.layout().addWidget(self._lib_transfert)
        self._cadre_transfert.layout().addWidget(self._barre)
        self._cadre_transfert.layout().addWidget(self._btn_annuler, 0, Qt.AlignLeft)
        self._cadre_transfert.setVisible(False)
        racine.addWidget(self._cadre_transfert)

    def _bouton(self, texte, style, slot) -> QPushButton:
        b = QPushButton(texte)
        apply_button_style_to_widget(b, style)
        b.clicked.connect(lambda _=False: slot())
        return b

    # ------------------------------------------------------- connexions
    def _recharger_connexions(self, choisir_id: str | None = None):
        brutes = self._config.get("fichiers_connexions") or []
        self._connexions = [c for c in (fd.Connexion.depuis_dict(b) for b in brutes) if c]
        if self._factice and not any(c.id == _ID_DEMO for c in self._connexions):
            self._connexions.append(fd.Connexion(
                _ID_DEMO, "Démo (espace fictif)", "sftp", "demo.local", 22, "demo", "/"))
        self._combo.blockSignals(True)
        self._combo.clear()
        for c in self._connexions:
            self._combo.addItem(f"{c.nom} — {c.protocole.upper()}", c.id)
        cible = choisir_id or (self._courante.id if self._courante else None)
        if cible:
            i = self._combo.findData(cible)
            if i >= 0:
                self._combo.setCurrentIndex(i)
        self._combo.blockSignals(False)
        self._maj_etat()

    def _selection(self) -> fd.Connexion | None:
        ident = self._combo.currentData()
        return next((c for c in self._connexions if c.id == ident), None)

    def _enregistrer(self, c: fd.Connexion):
        existantes = [x for x in (self._config.get("fichiers_connexions") or [])
                      if isinstance(x, dict) and x.get("id") != c.id]
        existantes.append(c.vers_dict())
        self._config.set("fichiers_connexions", existantes)

    def _coffre_ouvert(self) -> bool:
        return self._vault is not None and self._vault.is_unlocked()

    def _mdp_enregistre(self, ident: str) -> str:
        if not self._coffre_ouvert():
            return ""
        return self._vault.get_secret(fd.cle_secret(ident)) or ""

    def _editer(self, c: fd.Connexion, nouvelle: bool):
        autres = [x for x in self._connexions if x.id != c.id and x.id != _ID_DEMO]
        dlg = _DialogueConnexion(self, c, autres, self._coffre_ouvert(),
                                 bool(self._mdp_enregistre(c.id)))
        if dlg.exec() != QDialog.Accepted:
            return
        nouveau = dlg.connexion()
        self._enregistrer(nouveau)
        mdp = dlg.mot_de_passe()
        if mdp:
            self._mdp_session[nouveau.id] = mdp
        if self._coffre_ouvert():
            try:
                if not dlg.memoriser():
                    self._vault.set_secret(fd.cle_secret(nouveau.id), "")
                elif mdp:
                    self._vault.set_secret(fd.cle_secret(nouveau.id), mdp)
            except Exception as exc:  # noqa: BLE001
                show_error(self, "Mot de passe", f"Mot de passe non mémorisé : {exc}")
        if self._courante is not None and self._courante.id == nouveau.id:
            self._deconnecter()    # les paramètres ont changé : on repart propre
        self._recharger_connexions(nouveau.id)

    def _nouvelle(self):
        self._editer(fd.Connexion(fd.nouvel_id(), "", "ftps", "", 21, ""), True)

    def _modifier(self):
        c = self._selection()
        if c is not None and c.id != _ID_DEMO:
            self._editer(c, False)

    def _retirer(self):
        c = self._selection()
        if c is None or c.id == _ID_DEMO:
            return
        rep = QMessageBox.question(
            self, "Retirer cette connexion",
            f"Retirer « {c.nom} » de la liste ?\n\nRien n'est supprimé sur le serveur ; "
            "le mot de passe mémorisé est effacé.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if rep != QMessageBox.Yes:
            return
        if self._courante is not None and self._courante.id == c.id:
            self._deconnecter()
        self._config.set("fichiers_connexions", [
            x for x in (self._config.get("fichiers_connexions") or [])
            if isinstance(x, dict) and x.get("id") != c.id])
        if self._coffre_ouvert():
            try:
                self._vault.set_secret(fd.cle_secret(c.id), "")
            except Exception:  # noqa: BLE001
                pass
        self._mdp_session.pop(c.id, None)
        self._recharger_connexions()

    # ----------------------------------------------- connexion / déconnexion
    def _basculer_connexion(self):
        if self._courante is not None:
            self._deconnecter()
        else:
            self._connecter()

    def _mot_de_passe(self, c: fd.Connexion) -> str | None:
        """Mot de passe à utiliser, ou None si l'utilisateur annule la saisie."""
        if self._factice:
            return "ok"
        mdp = self._mdp_session.get(c.id) or self._mdp_enregistre(c.id)
        if mdp:
            return mdp
        saisi, ok = QInputDialog.getText(
            self, "Mot de passe",
            f"Mot de passe de {c.utilisateur}@{c.hote} (gardé en mémoire jusqu'à la "
            "fermeture de l'appli, jamais écrit sur le disque) :", QLineEdit.Password)
        if not ok:
            return None
        self._mdp_session[c.id] = saisi
        return saisi

    def _connecter(self, *, cle_approuvee: tuple[str, str] | None = None):
        c = self._selection()
        if c is None:
            return
        mdp = self._mot_de_passe(c)
        if mdp is None:
            return
        self._generation += 1
        gen = self._generation
        client = fd.ouvrir_client(c, factice=self._factice, cle_approuvee=cle_approuvee)
        journal.info(f"$ {c.protocole} connexion {c.utilisateur}@{c.hote}:{c.port}")
        self._etat.setText("Connexion en cours…")
        self._btn_connecter.setEnabled(False)

        def travail():
            try:
                client.connecter(mdp)
            except fd.CleSftpInconnue as exc:
                return exc          # rien n'est parti : l'empreinte est demandée dans l'UI
            depart = c.dossier_initial or "/"
            try:
                client.lister(depart)
            except fd.ErreurFichiers:
                depart = client.dossier_courant()      # le dossier de départ n'existe plus
            return depart

        def fini(depart, erreur):
            if gen != self._generation:
                client.fermer()
                return
            if isinstance(depart, fd.CleSftpInconnue):
                # Serveur jamais vu (contre-relecture sécurité du 21/12/2026) :
                # le mot de passe ne part qu'après confirmation de l'empreinte.
                client.fermer()
                self._maj_etat()
                commande = "" if int(c.port) != 22 else None
                kwargs = {} if commande is None else {"commande": commande}
                if demander_confiance_cle_hote(self, depart.hostname, depart.empreinte,
                                               depart.perdu, **kwargs):
                    journal.info(f"Clé de {depart.hostname} acceptée ({depart.empreinte}).")
                    self._connecter(cle_approuvee=(depart.type_cle, depart.blob))
                return
            if erreur:
                client.fermer()
                self._mdp_session.pop(c.id, None)       # un mauvais mot de passe ne reste pas
                journal.err(f"↳ connexion échouée : {erreur}")
                self._evenement(f"Connexion impossible à {c.nom}", "probleme")
                self._maj_etat()
                show_error(self, "Connexion impossible", erreur)
                return
            self._client, self._courante = client, c
            journal.ok(f"↳ connecté à {c.hote}")
            self._evenement(f"Connecté à {c.nom}", "info")
            self._aller(depart)
            self._maj_etat()

        self._exec.lancer(travail, fini)

    def _deconnecter(self):
        self._generation += 1
        self._annuler_transferts()
        client, self._client, self._courante = self._client, None, None
        self._entrees = []
        self._vue.vider()
        self._reconstruire_fil()
        if client is not None:
            self._exec.lancer(lambda: self._fermer(client), lambda *_: None)
        self._maj_etat()

    def _fermer(self, client):
        with self._verrou:
            client.fermer()

    # --------------------------------------------------------- navigation
    def _aller(self, chemin: str):
        if self._client is None:
            return
        chemin = fd.normaliser(chemin)
        gen, client = self._generation, self._client
        self._etat.setText(f"Lecture de {chemin}…")

        def travail():
            with self._verrou:
                return client.lister(chemin)

        def fini(entrees, erreur):
            if gen != self._generation:
                return
            if erreur:
                self._etat.setText("")
                self._maj_etat()
                show_error(self, "Dossier illisible", erreur)
                return
            self._chemin, self._entrees = chemin, entrees
            self._remplir()
            self._reconstruire_fil()
            self._maj_etat()

        self._exec.lancer(travail, fini)

    def _actualiser(self):
        self._aller(self._chemin)

    def _remplir(self):
        """Passe les entrées du client à la vue commune (dates JJ/MM/AAAA)."""
        elements = [
            lf.ElementFichier(
                nom=e.nom,
                genre=lf.GENRE_DOSSIER if e.dossier else lf.GENRE_FICHIER,
                chemin=fd.joindre(self._chemin, e.nom),
                taille=e.taille,
                date=lf.date_fr(e.modifie),
                horodatage=_horodatage(e.modifie),
                proprietaire=e.proprietaire,
                droits=e.droits,
            )
            for e in self._entrees
        ]
        # Propriétaire et droits : montrés seulement si le serveur les a donnés.
        colonnes = {lf.COL_NOM, lf.COL_TAILLE, lf.COL_DATE}
        if any(e.proprietaire for e in self._entrees):
            colonnes.add(lf.COL_PROPRIETAIRE)
        if any(e.droits for e in self._entrees):
            colonnes.add(lf.COL_DROITS)
        self._vue.definir_colonnes(colonnes)
        self._vue.remplir(elements)

    def _reconstruire_fil(self):
        if self._courante is None:
            self._vue.definir_chemin("/", "/")
            return
        self._vue.definir_chemin(self._chemin, "/")

    def _remonter(self):
        if self._courante is not None and self._chemin != "/":
            self._aller(fd.parent(self._chemin))

    def _ouvrir_element(self, item, _col=0):
        element = self._vue.element_de(item)
        if element is not None and element.est_dossier:
            self._aller(element.chemin)

    def _menu_clic_droit(self, position):
        """Clic droit : mêmes gestes, même ordre que l'explorateur du serveur.

        Sélection (Télécharger, Supprimer — grisés s'ils ne s'appliquent pas),
        puis le dossier affiché (Nouveau dossier, Envoyer ici), puis Actualiser."""
        if self._courante is None:
            return
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        if self._vue.selection():
            menu.addAction(self._act_telecharger)
            menu.addAction(self._act_supprimer)
            menu.addSeparator()
        menu.addAction(self._act_nouveau_dossier)
        envoi = menu.addMenu("Envoyer ici")
        envoi.setToolTipsVisible(True)
        envoi.addAction(self._act_envoyer_fichiers)
        envoi.addAction(self._act_envoyer_dossier)
        envoi.setEnabled(self._btn_envoyer.isEnabled())
        menu.addSeparator()
        actualiser = menu.addAction("Actualiser")
        actualiser.setEnabled(self._btn_actualiser.isEnabled())
        actualiser.triggered.connect(lambda _=False: self._actualiser())
        menu.exec(position)
        menu.deleteLater()

    def _selectionnees(self) -> list[fd.Entree]:
        noms = {e.nom for e in self._vue.selection()}
        return [e for e in self._entrees if e.nom in noms]

    # --------------------------------------------------------- opérations
    def _operation(self, titre_erreur: str, travail, apres=None):
        """Opération de navigation (sous verrou) suivie d'un rafraîchissement."""
        client, gen = self._client, self._generation
        if client is None:
            return

        def sous_verrou():
            with self._verrou:
                return travail(client)

        def fini(_res, erreur):
            if gen != self._generation:
                return
            if erreur:
                show_error(self, titre_erreur, erreur)
            if apres is not None and not erreur:
                apres()
            self._aller(self._chemin)

        self._exec.lancer(sous_verrou, fini)

    def _nouveau_dossier(self):
        nom, ok = QInputDialog.getText(self, "Nouveau dossier", "Nom du dossier :")
        if not ok:
            return
        raison = fd.nom_valide(nom)
        if raison:
            show_error(self, "Nom refusé", raison)
            return
        cible = fd.joindre(self._chemin, nom.strip())
        journal.info(f"$ {self._courante.protocole} mkdir {cible}")
        self._operation("Création impossible", lambda c: c.creer_dossier(cible))

    def _supprimer(self):
        selection = self._selectionnees()
        if not selection or self._courante is None:
            return
        sftp = self._courante.protocole == "sftp"
        lignes, resume = [], []
        for e in selection:
            chemin = fd.joindre(self._chemin, e.nom)
            verbe = ("rmdir" if sftp else "RMD") if e.dossier else ("remove" if sftp else "DELE")
            lignes.append(f"{verbe} {chemin}")
            resume.append(f"{'dossier' if e.dossier else 'fichier'} « {e.nom} »")
        if not confirm_action(
                self, "Supprimer sur le serveur de fichiers",
                "Supprimer définitivement " + ", ".join(resume) + " ? "
                "Il n'y a pas de corbeille. Un dossier ne se supprime que s'il est vide.",
                "\n".join(lignes), danger=True):
            return

        def travail(client):
            for e in selection:
                chemin = fd.joindre(self._chemin, e.nom)
                journal.info(f"$ {self._courante.protocole} supprimer {chemin}")
                if e.dossier:
                    client.supprimer_dossier_vide(chemin)
                else:
                    client.supprimer_fichier(chemin)

        self._operation("Suppression impossible", travail,
                        apres=lambda: self._evenement(
                            f"{len(selection)} élément(s) supprimé(s) sur {self._courante.nom}"
                            if self._courante else "Suppression", "info"))

    # ---------------------------------------------------------- transferts
    def _choisir_envoi(self):
        chemins, _ = QFileDialog.getOpenFileNames(self, "Choisir les fichiers à envoyer")
        if chemins:
            self._envoyer_chemins(chemins)

    def _choisir_envoi_dossier(self):
        dossier = QFileDialog.getExistingDirectory(self, "Choisir le dossier à envoyer")
        if dossier:
            self._envoyer_chemins([dossier])

    def _ajouter_dossier(self, local: str, nom: str, remplacer: bool):
        """Met en file la création du dossier distant, de ses sous-dossiers et l'envoi
        de chaque fichier (les dossiers vides sont recréés aussi)."""
        racine_distante = fd.joindre(self._chemin, nom)
        taches = []
        for repertoire, sous_dossiers, noms in os.walk(local):
            sous_dossiers.sort()
            relatif = os.path.relpath(repertoire, local)
            distant = racine_distante
            if relatif != ".":
                for morceau in relatif.split(os.sep):
                    distant = fd.joindre(distant, morceau)
            taches.append({"sens": "dossier", "local": "", "distant": distant,
                           "nom": nom if relatif == "." else f"{nom}/" + relatif.replace(os.sep, "/"),
                           "remplacer": False, "dossier": self._chemin})
            for fichier in sorted(noms):
                chemin_local = os.path.join(repertoire, fichier)
                if not os.path.isfile(chemin_local):
                    continue
                taches.append({
                    "sens": "envoi", "local": chemin_local,
                    "distant": fd.joindre(distant, fichier),
                    "nom": f"{os.path.basename(local)}/" + os.path.relpath(
                        chemin_local, local).replace("\\", "/"),
                    "remplacer": remplacer, "dossier": self._chemin})
        for t in taches:
            t["groupe"] = nom
        taches[-1]["dernier"] = True
        self._file.extend(taches)

    def _envoyer_chemins(self, chemins: list[str]):
        if self._courante is None:
            QMessageBox.information(self, "Fichiers", "Connectez-vous d'abord à un serveur.")
            return
        fichiers = [p for p in chemins if os.path.isfile(p)]
        dossiers = [p for p in chemins if os.path.isdir(p)]
        ignores = len(chemins) - len(fichiers) - len(dossiers)
        if ignores:
            QMessageBox.information(
                self, "Éléments ignorés",
                f"{ignores} élément(s) ne sont ni des fichiers ni des dossiers et sont ignorés.")
        existants_dossiers = {e.nom for e in self._entrees if e.dossier}
        for local in dossiers:
            nom = os.path.basename(os.path.normpath(local))
            raison = fd.nom_valide(nom)
            if raison:
                show_error(self, "Dossier refusé", f"« {nom} » : {raison}")
                continue
            remplacer = False
            if nom in existants_dossiers:
                rep = QMessageBox.question(
                    self, "Dossier existant",
                    f"Le dossier « {nom} » existe déjà dans {self._chemin}.\n"
                    "Fusionner : les fichiers de même nom seront remplacés ?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if rep != QMessageBox.Yes:
                    continue
                remplacer = True
            self._ajouter_dossier(local, nom, remplacer)
        existants = {e.nom for e in self._entrees if not e.dossier}
        for local in fichiers:
            nom = os.path.basename(local)
            remplacer = False
            if nom in existants:
                rep = QMessageBox.question(
                    self, "Fichier existant",
                    f"« {nom} » existe déjà dans {self._chemin}.\nLe remplacer ?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if rep != QMessageBox.Yes:
                    continue
                remplacer = True
            self._file.append({
                "sens": "envoi", "local": local, "distant": fd.joindre(self._chemin, nom),
                "nom": nom, "remplacer": remplacer, "dossier": self._chemin,
            })
        self._suivant()

    def _telecharger(self):
        fichiers = [e for e in self._selectionnees() if not e.dossier]
        if not fichiers or self._courante is None:
            return
        if len(fichiers) == 1:
            local, _ = QFileDialog.getSaveFileName(self, "Enregistrer sous", fichiers[0].nom)
            if not local:
                return
            cibles = [(fichiers[0], local)]
        else:
            dossier = QFileDialog.getExistingDirectory(self, "Dossier de destination")
            if not dossier:
                return
            cibles = [(e, os.path.join(dossier, e.nom)) for e in fichiers]
            deja = [os.path.basename(c) for _, c in cibles if os.path.exists(c)]
            if deja and QMessageBox.question(
                    self, "Fichiers existants",
                    "Ces fichiers existent déjà et seront remplacés :\n" + "\n".join(deja[:10]),
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
        for entree, local in cibles:
            self._file.append({
                "sens": "reception", "local": local,
                "distant": fd.joindre(self._chemin, entree.nom), "nom": entree.nom,
                "remplacer": True, "dossier": self._chemin,
            })
        self._suivant()

    def _suivant(self):
        """Démarre le prochain transfert de la file s'il n'y en a pas déjà un."""
        if self._en_cours is not None or not self._file or self._courante is None:
            self._maj_etat()
            return
        t = self._file.popleft()
        self._en_cours = t
        self._annulation.clear()
        c, gen = self._courante, self._generation
        mdp = "ok" if self._factice else (self._mdp_session.get(c.id) or self._mdp_enregistre(c.id))
        annule = self._annulation.is_set
        restant = len(self._file)
        fleche = {"envoi": "↑", "dossier": "📁"}.get(t["sens"], "↓")
        self._lib_transfert.setText(
            f"{fleche} {t['nom']}" + (f"  (+ {restant} en attente)" if restant else ""))
        self._barre.setRange(0, 0)
        self._cadre_transfert.setVisible(True)
        journal.info(f"$ {c.protocole} {t['sens']} {t['nom']}")

        def travail():
            client = fd.ouvrir_client(c, factice=self._factice)
            client.connecter(mdp or "")
            try:
                def progression(fait, total):
                    self._exec._fini.emit(self._maj_barre, (fait, total), "")
                if t["sens"] == "dossier":
                    try:
                        client.lister(t["distant"])      # existe déjà : rien à créer
                    except fd.ErreurFichiers:
                        client.creer_dossier(t["distant"])
                elif t["sens"] == "envoi":
                    client.envoyer(t["local"], t["distant"], progression, annule, t["remplacer"])
                else:
                    client.telecharger(t["distant"], t["local"], progression, annule)
            finally:
                client.fermer()

        def fini(_res, erreur):
            self._en_cours = None
            if gen != self._generation:
                return
            if erreur == "Transfert annulé.":
                journal.info(f"↳ transfert annulé : {t['nom']}")
                self._cadre_transfert.setVisible(False)
            elif erreur:
                self._file.clear()          # une erreur arrête la file : on ne cascade pas
                journal.err(f"↳ transfert échoué : {erreur}")
                self._evenement(f"Échec du transfert de {t['nom']}", "probleme")
                self._cadre_transfert.setVisible(False)
                show_error(self, "Transfert interrompu", erreur)
            else:
                journal.ok(f"↳ transfert terminé : {t['nom']}")
                groupe = t.get("groupe")
                if not groupe:
                    self._evenement(
                        ("Envoyé : " if t["sens"] == "envoi" else "Téléchargé : ") + t["nom"],
                        "reussite")
                elif t.get("dernier"):
                    self._evenement(f"Dossier envoyé : {groupe}", "reussite")
                if (t["sens"] != "reception" and t["dossier"] == self._chemin
                        and (not groupe or t.get("dernier"))):
                    self._aller(self._chemin)
            if not self._file:
                self._cadre_transfert.setVisible(False)
            self._suivant()

        self._exec.lancer(travail, fini)

    def _maj_barre(self, mesure, _erreur=""):
        fait, total = mesure
        if total > 0:
            self._barre.setRange(0, 1000)
            self._barre.setValue(int(1000 * min(fait, total) / total))
        else:
            self._barre.setRange(0, 0)

    def _annuler_transferts(self):
        self._file.clear()
        self._annulation.set()

    # --------------------------------------------------------------- état
    def _evenement(self, titre: str, niveau: str):
        """Trace un fait marquant dans l'historique (titre rédigé, jamais de sortie brute)."""
        trace = getattr(self._services, "evenement", None)
        if callable(trace):
            try:
                trace("fichiers", titre, niveau)
            except Exception:  # noqa: BLE001 — l'historique ne doit jamais casser une page
                pass

    def _maj_etat(self, *_):
        connecte = self._courante is not None
        c = self._selection()
        self._btn_connecter.setText("Se déconnecter" if connecte else "Se connecter")
        self._btn_connecter.setEnabled(connecte or c is not None)
        self._combo.setEnabled(not connecte)
        reel = c is not None and c.id != _ID_DEMO
        self._btn_nouvelle.setEnabled(not connecte)
        self._btn_modifier.setEnabled(not connecte and reel)
        self._btn_retirer.setEnabled(not connecte and reel)
        sel = self._selectionnees()
        self._btn_envoyer.setEnabled(connecte)
        self._btn_nouveau.setEnabled(connecte)
        self._btn_actualiser.setEnabled(connecte)
        self._btn_actions.setEnabled(connecte and bool(sel))
        for act in (self._act_envoyer_fichiers, self._act_envoyer_dossier,
                    self._act_nouveau_dossier):
            act.setEnabled(connecte)
        # Libellés comme dans l'explorateur du serveur : le nombre si plusieurs.
        n = len(sel)
        self._act_telecharger.setText(
            f"Télécharger la sélection ({n})…" if n > 1 else "Télécharger…")
        self._act_supprimer.setText(
            f"Supprimer la sélection ({n})…" if n > 1 else "Supprimer…")
        self._act_telecharger.setEnabled(connecte and any(not e.dossier for e in sel))
        self._act_supprimer.setEnabled(connecte and bool(sel))
        self._vue.setEnabled(connecte)
        self._vue.depot_actif(connecte)
        self._btn_parent.setEnabled(connecte and self._chemin != "/")
        if connecte:
            self._etat.setText(
                f"Connecté à {self._courante.nom} — {self._courante.utilisateur}@"
                f"{self._courante.hote} · {self._chemin} · {len(self._entrees)} élément(s)")
        elif not self._connexions:
            self._etat.setText("Aucune connexion. Cliquez sur « Nouvelle… » pour en ajouter une.")
        else:
            self._etat.setText("Non connecté.")
        clair = connecte and self._courante.protocole == "ftp"
        self._alerte_clair.setVisible(clair)
        if clair:
            self._alerte_clair.setText(
                "⚠ Connexion FTP non chiffrée : identifiant, mot de passe et fichiers "
                "circulent en clair.")

    def closeEvent(self, event):  # noqa: N802 — nom imposé par Qt
        self._annuler_transferts()
        super().closeEvent(event)
