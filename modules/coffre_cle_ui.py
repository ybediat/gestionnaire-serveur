"""modules/coffre_cle_ui.py — carte « Clé du tunnel » de la page « Coffre hors-site ».

Voir, vérifier, changer et couper la clé qui ouvre le tunnel du principal
vers le second serveur (commandes et lectures : `core/coffre_cle.py`). Placée
dans la page du coffre plutôt que dans la page Sécurité (choix de Yannis,
20/12/2026) : c'est la clé de ce seul système, et la liste générique de la
page Sécurité poserait une clé sans ses restrictions.

Le second serveur est joint par une connexion PROPRE à cette carte, ouverte le
temps d'un geste puis refermée : adresse et port des réglages du coffre,
compte et clé de l'onglet « Second serveur » de la page Installation (ceux qui
ont servi au parcours). Son mot de passe sudo est gardé à part de celui du
principal (`preparer_sudo(memoire=…)`), et oublié s'il est refusé.

Conventions : jamais bloquant (`run_async`), tout geste qui modifie passe par
`confirm_action`, événements d'historique rédigés (aucune sortie serveur).
"""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QInputDialog, QLineEdit, QPushButton, QWidget

from common_styles import apply_button_style_to_widget
from core import coffre_cle as cc
from core.ssh import FakeSshService, make_ssh_service
from ui.helpers import (
    FlowLayout,
    carte,
    confirm_action,
    pastille,
    preparer_sudo,
    show_error,
    texte_carte,
)



def _bouton(texte: str, info: str, style: str = "secondary") -> QPushButton:
    bouton = QPushButton(texte)
    bouton.setToolTip(info)
    apply_button_style_to_widget(bouton, style)
    return bouton


class SecondServeurCoffre:
    """Connexion au second serveur le temps d'un geste."""

    def __init__(self, page):
        self._page = page
        self._service = None
        self._memoire_sudo: dict[str, str] = {}
        self._en_attente = None   # (suite, echec) pendant la connexion

    @property
    def service(self):
        return self._service

    def ouvrir(self, reglages, suite, echec) -> None:
        """Connecte puis appelle `suite()` ; `echec(message)` sinon."""
        config = self._page._services.config
        fake = isinstance(self._page._ssh, FakeSshService)
        utilisateur = (config.get("install_second_user") or "root").strip() or "root"
        cle = (config.get("install_second_key_path") or "").strip()
        mot_de_passe = None
        if not cle and not fake:
            texte, ok = QInputDialog.getText(
                self._page, "Connexion au second serveur",
                f"Mot de passe de {utilisateur}@{reglages.host} (aucune clé réglée "
                "dans l'onglet « Second serveur » de la page Installation) :",
                QLineEdit.Password,
            )
            if not ok:
                echec("Connexion au second serveur annulée.")
                return
            mot_de_passe = texte
        self.fermer()
        self._service = make_ssh_service(fake, None)
        self._service.state_changed.connect(self._sur_etat)
        refus = getattr(self._service, "sudo_refuse", None)
        if refus is not None:
            refus.connect(self._memoire_sudo.clear)
        self._en_attente = (suite, echec)
        self._service.connect_to(reglages.host, reglages.port, utilisateur, cle, mot_de_passe)

    def _sur_etat(self, etat: str) -> None:
        if self._en_attente is None:
            return
        suite, echec = self._en_attente
        if etat == "connecté":
            self._en_attente = None
            suite()
        elif etat.startswith("erreur") or etat == "déconnecté":
            self._en_attente = None
            echec(
                "Connexion au second serveur impossible. Vérifiez le compte et la clé "
                "de l'onglet « Second serveur » de la page Installation."
            )

    def preparer(self, cmd: str):
        """(commande, stdin) pour une commande `sudo …` du second serveur."""
        return preparer_sudo(
            self._page, cmd, self._service, memoire=self._memoire_sudo,
            invite="Mot de passe sudo du SECOND serveur :",
        )

    def fermer(self) -> None:
        if self._service is not None:
            self._en_attente = None
            try:
                self._service.state_changed.disconnect(self._sur_etat)
            except (RuntimeError, TypeError):
                pass
            if self._service.is_connected():
                self._service.disconnect()
            self._service = None


class CarteCleTunnel:
    """Carte « Clé du tunnel » : état, vérifier, changer, couper."""

    def __init__(self, page):
        self._page = page
        self._second = SecondServeurCoffre(page)
        self._cle = cc.CleTunnel()
        self._occupe = False

        self.widget: QWidget = carte("Clé du tunnel vers le second serveur")
        self.widget.layout().addWidget(texte_carte(
            "La clé qui ouvre le tunnel chaque nuit. Si le serveur principal a pu être "
            "compromis, changez-la ; en urgence, coupez-la : plus rien ne passe "
            "jusqu'au prochain changement de clé.",
            secondaire=True,
        ))
        self._texte = texte_carte("", secondaire=False)
        self.widget.layout().addWidget(self._texte)
        self._verdict = texte_carte("", secondaire=True)
        self._verdict.setTextFormat(Qt.RichText)
        self._verdict.setVisible(False)
        self.widget.layout().addWidget(self._verdict)
        actions = FlowLayout()
        self._b_verifier = _bouton(
            "Vérifier sur le second serveur",
            "Se connecte au second serveur et regarde quelle clé il accepte vraiment.",
        )
        self._b_verifier.clicked.connect(self._verifier)
        self._b_changer = _bouton(
            "Changer la clé",
            "Crée une nouvelle clé, la fait accepter par le second serveur, l'essaie, "
            "puis retire l'ancienne. Jamais pendant un envoi.",
        )
        self._b_changer.clicked.connect(self._changer)
        self._b_couper = _bouton(
            "Couper la clé",
            "Urgence : le second serveur n'accepte plus aucune clé du coffre. "
            "Plus aucun envoi ne passe jusqu'au prochain « Changer la clé ».",
            "danger",
        )
        self._b_couper.clicked.connect(self._couper)
        for bouton in (self._b_verifier, self._b_changer, self._b_couper):
            actions.addWidget(bouton)
        self.widget.layout().addLayout(actions)

    # ------------------------------------------------------------------ outils
    @property
    def _ssh(self):
        return self._page._ssh

    def _reglages(self):
        reglages = self._page._etat.reglages
        if reglages is None:
            show_error(self._page, "Réglages introuvables",
                       "Les réglages du coffre sont introuvables sur le serveur principal.")
        return reglages

    @property
    def occupe(self) -> bool:
        return self._occupe

    def maj_boutons(self, pret: bool) -> None:
        actif = pret and not self._occupe
        for bouton in (self._b_verifier, self._b_changer, self._b_couper):
            bouton.setEnabled(actif)

    def _occuper(self, occupe: bool) -> None:
        self._occupe = occupe
        self._page._maj_boutons()

    def _evenement(self, titre: str, niveau: str) -> None:
        self._page._evenement(titre, niveau)

    def _fin(self, message: str, niveau: str) -> None:
        """Termine un geste : connexion au second serveur refermée, message."""
        self._second.fermer()
        self._occuper(False)
        self._montrer_verdict(message, niveau)
        self.rafraichir()

    def _montrer_verdict(self, message: str, niveau: str) -> None:
        self._verdict.setText(f"{pastille(niveau)} {message}")
        self._verdict.setVisible(True)

    # ------------------------------------------------------------- lecture
    def rafraichir(self) -> None:
        if not self._ssh.is_connected():
            return
        self._ssh.run_async(cc.build_lire_cle_cmd(), self._sur_lecture)

    def _sur_lecture(self, res) -> None:
        self._cle = cc.lire_cle(res.stdout if res.exit_code == 0 else "")
        if not self._cle.publique:
            self._texte.setText("Clé du tunnel introuvable sur le serveur principal.")
            return
        quand = ""
        if self._cle.epoch is not None:
            quand = " — créée le " + datetime.fromtimestamp(self._cle.epoch).strftime("%d/%m/%Y")
        texte = f"Empreinte : {self._cle.empreinte or 'illisible'}{quand}."
        if self._cle.neuve_restee:
            texte += " (Un changement de clé n'est pas allé au bout : rejouez « Changer la clé ».)"
        self._texte.setText(texte)

    # ----------------------------------------------------------- vérifier
    def _verifier(self) -> None:
        reglages = self._reglages()
        if reglages is None:
            return
        self._occuper(True)
        self._second.ouvrir(reglages, self._verifier_2, lambda m: self._fin(m, "probleme"))

    def _verifier_2(self) -> None:
        cmd, stdin = self._second.preparer(cc.build_lire_autorisees_cmd())
        if cmd is None:
            self._fin("Vérification annulée.", "info")
            return

        def apres(res):
            phrase, niveau = cc.verdict_second(self._cle, res.exit_code, res.stdout + res.stderr)
            self._fin(phrase, niveau)

        self._second.service.run_async(cmd, apres, input_data=stdin,
                                       resume="(lecture des clés du tunnel du coffre)")

    # -------------------------------------------------------------- couper
    def _couper(self) -> None:
        reglages = self._reglages()
        if reglages is None:
            return
        commande = cc.build_couper_cmd()
        if not confirm_action(
            self._page, "Couper la clé du tunnel",
            "Le second serveur n'acceptera plus aucune clé du coffre : les envois "
            "échoueront (alerte), les versions déjà envoyées restent intactes. Pour "
            "rétablir, utilisez « Changer la clé ».",
            commande,
        ):
            return
        self._occuper(True)

        def suite():
            cmd, stdin = self._second.preparer(commande)
            if cmd is None:
                self._fin("Coupure annulée.", "info")
                return

            def apres(res):
                if res.exit_code != 0:
                    self._fin("La clé n'a pas pu être coupée sur le second serveur.", "probleme")
                    return
                self._evenement("Clé du tunnel du coffre coupée", "probleme")
                self._fin("Clé coupée : le second serveur n'accepte plus aucune clé du coffre.",
                          "probleme")

            self._second.service.run_async(cmd, apres, input_data=stdin,
                                           resume="(coupure de la clé du tunnel du coffre)")

        self._second.ouvrir(reglages, suite, lambda m: self._fin(m, "probleme"))

    # ------------------------------------------------------------- changer
    def _changer(self) -> None:
        reglages = self._reglages()
        if reglages is None:
            return
        if not self._cle.publique:
            show_error(self._page, "Clé introuvable",
                       "La clé actuelle du tunnel est introuvable sur le serveur principal : "
                       "rejouez le parcours « Coffre hors-site » (page Installation).")
            return
        etapes = "\n".join((
            "# 1. Serveur principal : nouvelle clé à côté de l'ancienne",
            cc.build_generer_neuve_cmd(),
            "# 2. Second serveur : les deux clés acceptées le temps de l'essai",
            "#    (cette commande, avec l'ancienne ET la nouvelle clé ; à l'étape 5,",
            "#    avec la nouvelle seule)",
            cc.build_ecrire_autorisees_cmd([self._cle.publique]),
            "# 3. Serveur principal : essai de la nouvelle clé",
            cc.build_tester_cle_cmd(reglages.cible, neuve=True),
            "# 4. Serveur principal : bascule (jamais pendant un envoi)",
            cc.build_basculer_cmd(),
            "# 5. Second serveur : seule la nouvelle clé reste acceptée (commande 2)",
        ))
        if not confirm_action(
            self._page, "Changer la clé du tunnel",
            "L'ancienne clé reste acceptée jusqu'à ce que la nouvelle ait fait ses "
            "preuves ; au moindre échec, tout revient à l'ancienne clé.",
            etapes,
        ):
            return
        self._occuper(True)
        ancienne = self._cle.publique
        self._second.ouvrir(reglages, lambda: self._changer_1(reglages, ancienne),
                            lambda m: self._fin(m, "probleme"))

    def _ecrire_second(self, cles, apres, resume: str) -> None:
        cmd, stdin = self._second.preparer(cc.build_ecrire_autorisees_cmd(cles))
        if cmd is None:
            apres(None)
            return
        self._second.service.run_async(cmd, apres, input_data=stdin, resume=resume)

    def _revenir(self, ancienne: str, message: str) -> None:
        """Échec : seule l'ancienne clé reste acceptée, la nouvelle est retirée."""
        def apres_second(res):
            def apres_principal(_res):
                if res is None or res.exit_code != 0:
                    self._fin(message + " ATTENTION : le second serveur n'a pas pu être remis "
                              "à l'ancienne clé seule ; vérifiez puis changez la clé.", "probleme")
                else:
                    self._fin(message + " Rien n'a changé : l'ancienne clé reste en place.",
                              "probleme")
            self._ssh.run_async(cc.build_abandonner_neuve_cmd(), apres_principal)

        self._ecrire_second([ancienne], apres_second, "(retour à l'ancienne clé du coffre)")

    def _changer_1(self, reglages, ancienne: str) -> None:
        def apres_generation(res):
            neuve = res.stdout.strip() if res.exit_code == 0 else ""
            if not cc.blob_cle(neuve):
                self._ssh.run_async(cc.build_abandonner_neuve_cmd(), lambda _r: None)
                self._fin("La nouvelle clé n'a pas pu être créée sur le serveur principal.",
                          "probleme")
                return
            self._changer_2(reglages, ancienne, neuve)

        self._ssh.run_async(cc.build_generer_neuve_cmd(), apres_generation)

    def _changer_2(self, reglages, ancienne: str, neuve: str) -> None:
        def apres_deux(res):
            if res is None:
                self._ssh.run_async(cc.build_abandonner_neuve_cmd(), lambda _r: None)
                self._fin("Changement annulé.", "info")
                return
            if res.exit_code != 0:
                self._revenir(ancienne, "Le second serveur n'a pas accepté la nouvelle clé.")
                return
            self._changer_3(reglages, ancienne, neuve)

        self._ecrire_second([ancienne, neuve], apres_deux, "(nouvelle clé du coffre ajoutée)")

    def _changer_3(self, reglages, ancienne: str, neuve: str) -> None:
        def apres_essai(res):
            if not cc.cle_acceptee(res.exit_code):
                self._revenir(ancienne, "La nouvelle clé a été refusée à l'essai.")
                return
            self._ssh.run_async(cc.build_basculer_cmd(), apres_bascule)

        def apres_bascule(res):
            if res.exit_code == cc.CODE_ENVOI_EN_COURS:
                self._revenir(ancienne, "Un envoi au coffre est en cours : réessayez après.")
                return
            if res.exit_code != 0:
                self._revenir(ancienne, "La nouvelle clé n'a pas pu remplacer l'ancienne.")
                return
            self._changer_4(reglages, neuve)

        self._ssh.run_async(cc.build_tester_cle_cmd(reglages.cible, neuve=True), apres_essai,
                            timeout=40)

    def _changer_4(self, reglages, neuve: str) -> None:
        def apres_seule(res):
            if res is None or res.exit_code != 0:
                # La nouvelle clé est en place et marche ; seule l'ancienne
                # reste aussi acceptée. Pas de retour arrière : on le dit.
                self._evenement("Clé du tunnel du coffre changée (ancienne encore acceptée)",
                                "probleme")
                self._fin("Nouvelle clé en place, mais l'ancienne est encore acceptée par "
                          "le second serveur : rejouez « Changer la clé ».", "probleme")
                return
            self._ssh.run_async(cc.build_tester_cle_cmd(reglages.cible, neuve=False), apres_final,
                                timeout=40)

        def apres_final(res):
            if cc.cle_acceptee(res.exit_code):
                self._evenement("Clé du tunnel du coffre changée", "reussite")
                self._fin("Clé changée : seule la nouvelle est acceptée, et elle marche.",
                          "reussite")
            else:
                self._evenement("Clé du tunnel du coffre changée, essai final raté", "probleme")
                self._fin("Clé changée, mais l'essai final a échoué : vérifiez sur le second "
                          "serveur.", "probleme")

        self._ecrire_second([neuve], apres_seule, "(ancienne clé du coffre retirée)")

    def fermer(self) -> None:
        self._second.fermer()
