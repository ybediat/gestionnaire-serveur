"""modules/coffre_parcours.py — Actions spéciales du parcours « Mettre en
place le coffre hors-site » (`parcours/coffre_hors_site.py`).

Pourquoi un fichier à part plutôt que des méthodes de plus dans
`modules/installation.py` : le coffre est un système indépendant de la copie
rsync, et ces actions n'ont besoin de la page que pour ses deux connexions,
ses champs de compte et sa demande de mot de passe sudo. La page les
enregistre d'une ligne (`ActionsCoffre(self).actions()`).

Pourquoi des étapes « spéciales » : presque toutes font transiter une valeur
d'un serveur à l'autre (clé publique du principal vers le second serveur,
identité du second serveur vers le principal, mots de passe tirés au sort
écrits des deux côtés), ce qu'une étape « commandes » ne sait pas faire.

Règles suivies (CLAUDE.md) : aucun secret en argument (tout passe par
l'entrée standard, `input_data`), jamais d'appel bloquant (`run_async`), la
sortie brute d'une commande n'est jamais recopiée telle quelle quand elle
pourrait contenir un secret.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from core import apercu_speciales as ap
from core import coffre_installation as ci
from core import coffre_restic as cr
from core.backup_distant import (
    CMD_LIRE_CLES_HOTE,
    empreinte_sha256,
    lire_cles_hote,
)
from core.parcours import reecrire_sudo
from core.ssh import ENVELOPPE_ENTREE, REPERE_FIN_SUDO
from modules import coffre_liste
from ui.helpers import confirm_action

# Marqueurs du mode simulation (mêmes noms que les FAKE_CHECKS du parcours).
MARQUEURS_FAKE = {
    "reglages": "coffre_reglages_ok",
    "recepteur": "coffre_recepteur_ok",
    "compte": "coffre_compte_ok",
    "depot": "coffre_depot_ok",
    "test": "coffre_test_ok",
    "nettoyage": "coffre_nettoyage_ok",
    "envoi": "coffre_envoi_ok",
    "kuma": "coffre_kuma_ok",
}


# Délai avant d'effacer le mot de passe copié (relecture sécurité du 21/12/2026).
DELAI_EFFACEMENT_PRESSE_PAPIERS_MS = 30_000


def copier_secret_temporairement(secret: str, delai_ms: int = DELAI_EFFACEMENT_PRESSE_PAPIERS_MS) -> None:
    """Copie `secret` dans le presse-papiers puis le vide après `delai_ms`,
    SEULEMENT s'il contient toujours ce secret : si l'utilisateur a copié
    autre chose entre-temps, on n'y touche pas. Le minuteur est rattaché à
    l'application, il tourne donc même si la fenêtre est fermée."""
    presse_papiers = QGuiApplication.clipboard()
    presse_papiers.setText(secret)

    def effacer():
        if presse_papiers.text() == secret:
            presse_papiers.clear()

    QTimer.singleShot(delai_ms, QGuiApplication.instance(), effacer)


# ============================================================================
#                 FENÊTRE « RECOPIER LE MOT DE PASSE DU DÉPÔT »
# ============================================================================
class DialogueMotDePasseDepot(QDialog):
    """Montre le mot de passe du dépôt une fois, avec « Copier » et la case
    « Je l'ai rangé en lieu sûr ». Sans ce mot de passe, les versions du
    coffre sont illisibles si le serveur principal est perdu : « Continuer »
    reste grisé tant que la case n'est pas cochée."""

    def __init__(self, parent, mot_de_passe: str, dans_trousseau: bool):
        super().__init__(parent)
        self.setWindowTitle("Mot de passe du coffre hors-site")
        self.setModal(True)
        disposition = QVBoxLayout(self)

        explication = QLabel(self)
        explication.setWordWrap(True)
        explication.setTextFormat(Qt.RichText)
        trousseau = (
            "Une copie est aussi gardée dans le coffre à secrets de cette application."
            if dans_trousseau else
            "Le coffre à secrets de cette application est fermé ou désactivé : "
            "aucune copie n'est gardée sur ce PC."
        )
        explication.setText(
            "<p><b>Recopiez ce mot de passe et rangez-le hors des deux serveurs</b> "
            "(gestionnaire de mots de passe, papier dans un tiroir…).</p>"
            "<p>Il déchiffre toutes les versions du coffre. Si le serveur principal "
            "est perdu, c'est la seule façon de les relire : personne, pas même "
            "l'application, ne peut le retrouver.</p>"
            f"<p>{trousseau}</p>"
        )
        disposition.addWidget(explication)

        ligne = QHBoxLayout()
        champ = QLineEdit(mot_de_passe, self)
        champ.setReadOnly(True)
        champ.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        champ.setMinimumWidth(champ.fontMetrics().horizontalAdvance(mot_de_passe) + 24)
        ligne.addWidget(champ, 1)
        copier = QPushButton("Copier", self)
        copier.setToolTip(
            "Copie le mot de passe dans le presse-papiers. Il en est effacé "
            "au bout de 30 secondes."
        )
        copier.clicked.connect(lambda: copier_secret_temporairement(mot_de_passe))
        ligne.addWidget(copier)
        disposition.addLayout(ligne)

        self._case = QCheckBox("Je l'ai rangé en lieu sûr, hors des deux serveurs", self)
        disposition.addWidget(self._case)

        boutons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        self._ok = boutons.button(QDialogButtonBox.Ok)
        self._ok.setText("Continuer")
        self._ok.setEnabled(False)
        self._ok.setToolTip("Cochez d'abord la case ci-dessus.")
        boutons.button(QDialogButtonBox.Cancel).setText("Plus tard")
        boutons.accepted.connect(self.accept)
        boutons.rejected.connect(self.reject)
        self._case.toggled.connect(self._ok.setEnabled)
        disposition.addWidget(boutons)


# ============================================================================
#                               LES ACTIONS
# ============================================================================
class ActionsCoffre:
    """Callbacks du parcours, branchés sur la page d'installation `page`."""

    def __init__(self, page):
        self._page = page

    def actions(self) -> dict:
        return {
            "choisir_reglages_coffre": self.choisir_reglages,
            "installer_recepteur_coffre": self.installer_recepteur,
            "installer_compte_coffre": self.installer_compte,
            "creer_depot_coffre": self.creer_depot,
            "tester_coffre": self.tester,
            "installer_nettoyage_coffre": self.installer_nettoyage,
            "installer_envoi_coffre": self.installer_envoi,
            "brancher_kuma_coffre": self.brancher_kuma,
        }

    def apercus(self) -> dict:
        """Aperçu des commandes des étapes sensibles, pour la fenêtre de
        confirmation (`DeroulementParcours.preparer_apercu`). Chaque
        fournisseur LIT d'abord ce dont l'action aura besoin (réglages, clé
        publique : rien de secret, sans sudo), puis rappelle avec le texte."""
        fournisseurs = {
            action_id: (lambda etape, rappel, a=action_id: self._apercu_avec_reglages(a, rappel))
            for action_id in ap.APERCUS_AVEC_REGLAGES
        }
        fournisseurs["installer_compte_coffre"] = lambda etape, rappel: self._apercu_compte(rappel)
        # Commandes fixes : les valeurs choisies ensuite passent par stdin.
        fournisseurs["choisir_reglages_coffre"] = lambda etape, rappel: rappel(
            (f"# {ap.NOTE_SIMULATION}\n" if self._fake() else "") + ap.apercu_reglages())
        return fournisseurs

    def _apercu_avec_reglages(self, action_id: str, rappel) -> None:
        # `ap.rappeler` : une fabrication qui échoue donne quand même une
        # fenêtre (sans aperçu), jamais une page qui attend pour rien.
        fabricant = ap.APERCUS[action_id]
        if self._fake():
            # Simulation : pas de lecture serveur, réglages d'exemple.
            ap.rappeler(rappel, lambda: f"# {ap.NOTE_SIMULATION}\n" + fabricant(ci.ReglagesCoffre(
                host=self._page._in_second_host.text().strip() or "second-serveur.lan")))
            return
        self._ssh.run_async(
            cr.build_lire_fichier_cmd(ci.FICHIER_REGLAGES),
            lambda res: ap.rappeler(rappel, lambda: fabricant(
                ci.lire_reglages(res.stdout if res.exit_code == 0 else ""))),
            timeout=ap.DELAI_LECTURE_APERCU,
        )

    def _apercu_compte(self, rappel) -> None:
        if self._fake():
            ap.rappeler(rappel, lambda: f"# {ap.NOTE_SIMULATION}\n"
                        + ap.apercu_compte_tunnel(ap.CLE_EXEMPLE_ED25519))
            return
        self._ssh.run_async(
            ci.build_lire_cle_tunnel_cmd(),
            lambda res: ap.rappeler(rappel, lambda: ap.apercu_compte_tunnel(
                res.stdout if res.exit_code == 0 else None)),
            timeout=ap.DELAI_LECTURE_APERCU,
        )

    # ------------------------------------------------------------- outils
    @property
    def _ssh(self):
        return self._page._ssh

    @property
    def _ssh_second(self):
        return getattr(self._page, "_ssh_second", None)

    def _fake(self) -> bool:
        return bool(getattr(self._page, "_fake", False))

    def _simuler(self, engine, etape, cle: str, texte: str, second: bool = False) -> None:
        service = (self._ssh_second or self._ssh) if second else self._ssh
        service.poser_marqueur(MARQUEURS_FAKE[cle])
        engine.emettre_sortie(etape.etape_id, f"Mode simulation : {texte} (succès).")
        engine.marquer_reussie(etape.etape_id)

    def _reverifier_pages(self) -> None:
        """Redemande à la fenêtre quelles pages conditionnelles montrer."""
        services = getattr(self._page, "_services", None)
        rappel = getattr(services, "reverifier_pages", None)
        if callable(rappel):
            rappel()

    def _cible_second(self) -> str:
        return self._page._cible_secondaire() or "distant"

    def _est_root(self, second: bool) -> bool:
        champ = self._page._in_second_user if second else self._page._in_user
        return (champ.text().strip() or "root") == "root"

    def _preparer(self, cmd: str, second: bool, donnees: str | None = None):
        """(commande, stdin) pour une commande `sudo …` : mot de passe sudo
        d'abord, puis, s'il y a des données pour le programme, un repère et
        ces données (voir `core.ssh.ENVELOPPE_ENTREE`). `(None, None)` si
        l'utilisateur refuse de donner le mot de passe."""
        if self._est_root(second):
            return cmd, donnees
        mdp = self._page._demander_sudo(self._cible_second() if second else "primaire")
        if mdp is None:
            return None, None
        if donnees is None:
            return reecrire_sudo(cmd), mdp + "\n"
        run = cmd.replace("sudo ", f"sudo -S -p '' {ENVELOPPE_ENTREE} ", 1)
        return run, mdp + "\n" + REPERE_FIN_SUDO + "\n" + donnees

    def _second_pret(self, engine, etape) -> bool:
        if self._page._second_connecte():
            return True
        engine.marquer_echouee(
            etape.etape_id,
            "Second serveur non connecté : connectez-le dans l'onglet « Second "
            "serveur », puis relancez cette étape.",
        )
        return False

    def _avec_reglages(self, engine, etape, suite) -> None:
        """Relit `reglages.json` sur le principal puis appelle `suite(reglages)`."""
        def apres(res):
            reglages = ci.lire_reglages(res.stdout if res.exit_code == 0 else "")
            if reglages is None:
                engine.marquer_echouee(
                    etape.etape_id,
                    "Réglages du coffre introuvables sur le serveur principal : "
                    "rejouez « Choisir le second serveur ».",
                )
                return
            suite(reglages)

        self._ssh.run_async(cr.build_lire_fichier_cmd(ci.FICHIER_REGLAGES), apres)

    @staticmethod
    def _echec(engine, etape, texte: str, res=None) -> None:
        # Sortie d'erreur de la commande ajoutée seulement pour les commandes
        # qui ne manipulent aucun secret (l'appelant choisit).
        detail = ""
        if res is not None:
            detail = (res.stderr or "").strip().splitlines()[-1:] or [f"code {res.exit_code}"]
            detail = f" ({detail[0][:200]})"
        engine.marquer_echouee(etape.etape_id, texte + detail)

    # ===================================================== 1. RÉGLAGES
    def choisir_reglages(self, engine, etape):
        """Adresse du second serveur vue du principal, port SSH et dossier du
        coffre sur le second serveur, rangés dans `reglages.json` du
        principal. Les autres réglages (horaires, rétention…) gardent leur
        valeur s'ils existent déjà."""
        if self._fake():
            self._simuler(engine, etape, "reglages", "réglages du coffre enregistrés")
            return

        def apres_lecture(res):
            existants = ci.lire_reglages(res.stdout if res.exit_code == 0 else "")
            self._demander_reglages(engine, etape, existants)

        self._ssh.run_async(cr.build_lire_fichier_cmd(ci.FICHIER_REGLAGES), apres_lecture)

    def _demander_reglages(self, engine, etape, existants):
        page = self._page
        config = page._config
        hote_defaut = (existants.host if existants else
                       str(config.get("backup_remote_host") or "").strip()
                       or page._in_second_host.text().strip())
        port_defaut = existants.port if existants else int(
            config.get("backup_remote_port") or page._port_second_ou_defaut() or 22)
        dossier_defaut = existants.dossier_second if existants else ci.DOSSIER_SECOND_DEFAUT

        while True:
            hote, ok = QInputDialog.getText(
                page, "Coffre hors-site : second serveur",
                "Adresse du second serveur, telle que le serveur PRINCIPAL la joint\n"
                "(adresse locale si les deux sont chez vous, sinon adresse publique,\n"
                "nom de domaine ou adresse VPN) :",
                QLineEdit.Normal, hote_defaut,
            )
            if not ok:
                engine.marquer_echouee(etape.etape_id, "Choix annulé : rien n'a été enregistré.")
                return
            try:
                hote = ci.normaliser_hote_distant(cr._normaliser(hote))
                break
            except ValueError as exc:
                QMessageBox.warning(page, "Adresse invalide", str(exc))
                hote_defaut = hote

        port, ok = QInputDialog.getInt(
            page, "Coffre hors-site : port SSH",
            "Port SSH du second serveur, vu du serveur principal :",
            int(port_defaut), 1, 65535,
        )
        if not ok:
            engine.marquer_echouee(etape.etape_id, "Choix annulé : rien n'a été enregistré.")
            return

        while True:
            # « Parcourir le serveur… » sur la connexion au SECOND serveur
            # (22/12/2026), règle COFFRE_SECOND de core/chemins_serveur.py.
            from core import chemins_serveur
            from ui.champ_emplacement import demander_emplacement

            dossier = demander_emplacement(
                page, "Coffre hors-site : dossier sur le second serveur",
                "Dossier qui accueillera le coffre sur le second serveur\n"
                "(idéalement sur son disque de sauvegarde, déjà monté) :",
                dossier_defaut, usage=chemins_serveur.COFFRE_SECOND,
                ssh=lambda: getattr(page, "_ssh_second", None),
                raccourcis=[("/mnt", "/mnt"), ("/srv", "/srv")],
            )
            ok = dossier is not None
            if not ok:
                engine.marquer_echouee(etape.etape_id, "Choix annulé : rien n'a été enregistré.")
                return
            try:
                dossier = ci.valider_dossier_second(dossier)
            except ValueError as exc:
                QMessageBox.warning(page, "Dossier invalide", str(exc))
                dossier_defaut = dossier
                continue
            # Nom autre que `coffre-hors-site` : on prévient, l'utilisateur garde la main.
            avertissement = ci.avertissement_nom_dossier(dossier)
            if avertissement and QMessageBox.question(
                page, "Nom du dossier du coffre",
                avertissement + "\n\nGarder quand même ce dossier ?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            ) != QMessageBox.Yes:
                dossier_defaut = dossier
                continue
            break

        base = existants or ci.ReglagesCoffre(host=hote)
        reglages = ci.replace(base, host=hote, port=port, dossier_second=dossier)

        def apres_dossier(res):
            if res.exit_code != 0:
                self._echec(engine, etape, "Dossier du coffre impossible à créer sur le serveur principal", res)
                return
            self._ssh.run_async(
                cr.build_ecrire_fichier_cmd(ci.FICHIER_REGLAGES), apres_ecriture,
                input_data=ci.ecrire_reglages(reglages),
            )

        def apres_ecriture(res):
            if res.exit_code != 0:
                self._echec(engine, etape, "Réglages impossibles à enregistrer sur le serveur principal", res)
                return
            engine.emettre_sortie(
                etape.etape_id,
                f"Second serveur : {hote}, port {port}. Dossier du coffre : {dossier}.",
            )
            engine.marquer_reussie(etape.etape_id)

        self._ssh.run_async(cr.build_preparer_dossier_cmd(), apres_dossier)

    # ===================================================== 2. RÉCEPTEUR
    def installer_recepteur(self, engine, etape):
        """Sur le second serveur : dossier + compose de rest-server, compte
        rest-server (mot de passe tiré au sort, par stdin), démarrage. Sur le
        principal : fichier d'accès avec ce même mot de passe."""
        if self._fake():
            self._simuler(engine, etape, "recepteur",
                          "installation du récepteur sur le second serveur", second=True)
            return
        if not self._second_pret(engine, etape):
            return
        self._avec_reglages(engine, etape, lambda r: self._recepteur_1(engine, etape, r))

    def _recepteur_1(self, engine, etape, reglages):
        mdp_rest = cr.generer_mot_de_passe()
        cmd, entree = self._preparer(ci.build_preparer_recepteur_cmd(reglages.dossier_second), True)
        if cmd is None:
            engine.marquer_echouee(etape.etape_id, "Mot de passe sudo du second serveur requis.")
            return

        def apres(res):
            if res.exit_code != 0:
                self._echec(engine, etape, "Préparation du dossier du coffre impossible sur le second serveur", res)
                return
            self._recepteur_2(engine, etape, reglages, mdp_rest)

        engine.emettre_sortie(etape.etape_id, f"Préparation de {reglages.dossier_second} sur le second serveur…")
        self._ssh_second.run_async(cmd, apres, input_data=entree, timeout=60)

    def _recepteur_2(self, engine, etape, reglages, mdp_rest):
        cmd, entree = self._preparer(ci.build_compte_rest_cmd(reglages.dossier_second), True,
                                     donnees=mdp_rest + "\n")
        if cmd is None:
            engine.marquer_echouee(etape.etape_id, "Mot de passe sudo du second serveur requis.")
            return

        def apres(res):
            if res.exit_code != 0:
                self._echec(engine, etape, "Compte du récepteur impossible à écrire", res)
                return
            cmd2, entree2 = self._preparer(ci.build_demarrer_recepteur_cmd(reglages.dossier_second), True)
            engine.emettre_sortie(etape.etape_id, "Démarrage du récepteur (téléchargement de l'image au premier passage)…")
            self._ssh_second.run_async(cmd2, apres_demarrage, input_data=entree2, timeout=600)

        def apres_demarrage(res):
            if res.exit_code != 0:
                self._echec(engine, etape, "Le récepteur ne démarre pas sur le second serveur", res)
                return
            self._ssh.run_async(
                cr.build_ecrire_fichier_cmd(cr.FICHIER_ACCES), apres_acces,
                input_data=cr.contenu_fichier_acces(reglages.cible, mdp_rest),
            )

        def apres_acces(res):
            if res.exit_code != 0:
                self._echec(engine, etape, "Fichier d'accès impossible à écrire sur le serveur principal", res)
                return
            engine.emettre_sortie(
                etape.etape_id,
                "Récepteur en marche sur le second serveur, joignable seulement en "
                "local (127.0.0.1), en mode « ajout seulement ». Son mot de passe "
                "est rangé sur le serveur principal (lisible par votre seul compte).",
            )
            engine.marquer_reussie(etape.etape_id)

        engine.emettre_sortie(etape.etape_id, "Écriture du compte du récepteur…")
        # Le mot de passe passe par l'entrée standard : la ligne tracée au
        # journal est la commande elle-même, sans aucun secret.
        self._ssh_second.run_async(cmd, apres, input_data=entree, timeout=300)

    # ===================================================== 3. COMPTE DU TUNNEL
    def installer_compte(self, engine, etape):
        """Lit la clé PUBLIQUE du tunnel sur le principal, crée `resticdrop`
        sur le second serveur avec cette seule clé, puis épingle l'identité
        SSH du second serveur sur le principal (fichier du coffre)."""
        if self._fake():
            self._simuler(engine, etape, "compte",
                          "création du compte du tunnel et mémorisation de l'identité "
                          "du second serveur", second=True)
            return
        if not self._second_pret(engine, etape):
            return

        def apres_cle(res):
            try:
                cr.ligne_authorized_keys(res.stdout if res.exit_code == 0 else "")
            except ValueError:
                engine.marquer_echouee(
                    etape.etape_id,
                    "Clé du tunnel introuvable sur le serveur principal : rejouez "
                    "« Générer la clé du tunnel ».",
                )
                return
            cmd, entree = self._preparer(ci.build_compte_tunnel_cmd(res.stdout), True)
            if cmd is None:
                engine.marquer_echouee(etape.etape_id, "Mot de passe sudo du second serveur requis.")
                return
            engine.emettre_sortie(etape.etape_id, f"Création du compte « {cr.UTILISATEUR_TUNNEL} » sur le second serveur…")
            self._ssh_second.run_async(cmd, apres_compte, input_data=entree)

        def apres_compte(res):
            if res.exit_code != 0:
                self._echec(engine, etape, "Création du compte du tunnel impossible", res)
                return
            self._ssh_second.run_async(CMD_LIRE_CLES_HOTE, apres_identite)

        def apres_identite(res):
            cles = lire_cles_hote(res.stdout if res.exit_code == 0 else "")
            if not cles:
                engine.marquer_echouee(
                    etape.etape_id,
                    "Identité SSH du second serveur illisible (/etc/ssh/ssh_host_*_key.pub).",
                )
                return

            def apres_ecriture(res2):
                if res2.exit_code != 0:
                    self._echec(engine, etape, "Identité du second serveur impossible à enregistrer", res2)
                    return
                empreintes = ", ".join(f"{t} {empreinte_sha256(b)}" for t, b in cles)
                engine.emettre_sortie(
                    etape.etape_id,
                    f"Compte « {cr.UTILISATEUR_TUNNEL} » prêt : sa clé n'ouvre que le "
                    f"récepteur. Identité du second serveur mémorisée ({empreintes}).",
                )
                engine.marquer_reussie(etape.etape_id)

            self._ssh.run_async(
                cr.build_ecrire_fichier_cmd(cr.FICHIER_KNOWN_HOSTS), apres_ecriture,
                input_data=cr.contenu_known_hosts(cles),
            )

        self._ssh.run_async(ci.build_lire_cle_tunnel_cmd(), apres_cle)

    # ===================================================== 4. DÉPÔT CHIFFRÉ
    def creer_depot(self, engine, etape):
        """Mot de passe du dépôt : tiré au sort la première fois, JAMAIS
        remplacé ensuite (le dépôt deviendrait illisible). Écrit sur le
        principal et sur le second serveur (pour son nettoyage), dépôt créé
        par le tunnel, puis fenêtre « Recopier le mot de passe »."""
        if self._fake():
            self._simuler(engine, etape, "depot", "création du dépôt chiffré")
            return
        if not self._second_pret(engine, etape):
            return
        self._avec_reglages(engine, etape, lambda r: self._depot_1(engine, etape, r))

    def _depot_1(self, engine, etape, reglages):
        # Mot de passe déjà rangé sur le principal, "" sinon.
        connu = {"mdp": ""}

        def apres_presence(res):
            present = (res.stdout or "").strip() == "oui"
            if res.exit_code != 0:
                self._echec(engine, etape, "Lecture du coffre impossible sur le serveur principal", res)
                return
            if present:
                engine.emettre_sortie(etape.etape_id, "Mot de passe du dépôt déjà en place : il est conservé.")
                self._ssh.run_async(ci.build_relire_mdp_cmd(), apres_relecture,
                                    resume="(relecture du mot de passe du coffre)")
                return
            chercher_depot()

        def chercher_depot():
            # Si le dépôt existe déjà sur le second serveur, tirer un NOUVEAU
            # mot de passe rendrait le coffre illisible (principal
            # reconstruit), et y recopier un mot de passe qui ne l'ouvre pas
            # écraserait le dernier bon exemplaire : on regarde d'abord.
            cmd, entree = self._preparer(
                ci.build_depot_second_existe_cmd(reglages.dossier_second, reglages.cible.depot),
                True,
            )
            if cmd is None:
                engine.marquer_echouee(etape.etape_id, "Mot de passe sudo du second serveur requis.")
                return
            self._ssh_second.run_async(cmd, apres_existe, input_data=entree,
                                       resume="(recherche d'un coffre existant sur le second serveur)")

        def apres_existe(res):
            reponse = (res.stdout or "").strip().splitlines()[-1:] or [""]
            if res.exit_code != 0 or reponse[0] not in ("oui", "non"):
                self._echec(engine, etape, "Recherche d'un coffre existant impossible sur le second serveur", res)
                return
            if reponse[0] == "oui" and connu["mdp"]:
                engine.emettre_sortie(etape.etape_id, "Vérification : ouverture du coffre par le tunnel…")
                self._ssh.run_async(ci.build_verifier_depot_cmd(reglages.cible), apres_controle, timeout=180,
                                    resume="(ouverture du tunnel et vérification du coffre existant)")
                return
            if reponse[0] == "oui":
                self._rebrancher(engine, etape, reglages)
                return
            if connu["mdp"]:
                self._depot_2(engine, etape, reglages, connu["mdp"])
                return
            mdp = cr.generer_mot_de_passe()
            self._ssh.run_async(
                cr.build_ecrire_fichier_cmd(cr.FICHIER_MDP_DEPOT),
                lambda r: apres_ecriture_principal(r, mdp),
                input_data=mdp + "\n",
            )

        def apres_controle(res):
            sortie = res.stdout or ""
            if res.exit_code == 0 and ci.MARQUE_DEPOT_EXISTANT in sortie:
                self._depot_2(engine, etape, reglages, connu["mdp"])
            elif ci.MARQUE_MDP_REFUSE in sortie:
                engine.emettre_sortie(
                    etape.etape_id,
                    "Le mot de passe présent sur le serveur principal n'ouvre pas ce coffre : il "
                    "ne sera remplacé que par un mot de passe qui l'ouvre.")
                self._rebrancher(engine, etape, reglages)
            else:
                engine.marquer_echouee(
                    etape.etape_id,
                    ci.expliquer_verification(res.exit_code, sortie) + " Rien n'a été modifié.")

        def apres_relecture(res):
            try:
                mdp = cr.valider_mot_de_passe(res.stdout if res.exit_code == 0 else "")
            except ValueError:
                engine.marquer_echouee(
                    etape.etape_id,
                    "Le mot de passe du dépôt présent sur le serveur principal est "
                    "illisible. Il n'a pas été touché : vérifiez le fichier "
                    "~/.coffre-hors-site/mdp-depot avant toute autre étape.",
                )
                return
            connu["mdp"] = mdp
            chercher_depot()

        def apres_ecriture_principal(res, mdp):
            if res.exit_code != 0:
                self._echec(engine, etape, "Mot de passe du dépôt impossible à écrire sur le serveur principal", res)
                return
            engine.emettre_sortie(etape.etape_id, "Mot de passe du dépôt tiré au sort et rangé sur le serveur principal.")
            self._depot_2(engine, etape, reglages, mdp)

        self._ssh.run_async(ci.build_mdp_present_cmd(), apres_presence)

    # ------------------------------------------------ rebrancher un coffre
    def _rebrancher(self, engine, etape, reglages):
        """Le coffre existe sur le second serveur mais le principal n'a plus
        son mot de passe (principal reconstruit), ou en a un qui ne l'ouvre
        pas. On le redemande, on le dépose dans un fichier d'ESSAI, puis le
        serveur vérifie qu'il ouvre le dépôt (`cat config`, jamais d'`init`)
        et alors seulement le met à sa place définitive. Refusé → l'essai est
        retiré, rien d'autre n'a bougé.
        Le second serveur n'est pas touché : il garde le sien."""
        engine.emettre_sortie(
            etape.etape_id,
            "Un coffre existe déjà sur le second serveur : on le rebranche avec son mot de passe, "
            "sans en créer un autre.",
        )
        vault = getattr(getattr(self._page, "_services", None), "vault", None)
        propose = ""
        if vault is not None and vault.is_unlocked():
            try:
                propose = vault.get_secret(ci.CLE_TROUSSEAU_MDP) or ""
            except Exception:  # noqa: BLE001 — coffre refermé entre-temps
                propose = ""
        saisie, ok = QInputDialog.getText(
            self._page, "Rebrancher le coffre hors-site",
            "Un coffre existe déjà sur le second serveur.\n"
            "Saisissez son mot de passe (64 caractères, celui que vous avez rangé\n"
            "hors des deux serveurs) :",
            QLineEdit.Password, propose,
        )
        if not ok:
            engine.marquer_echouee(
                etape.etape_id,
                "Mot de passe du coffre non saisi : rejouez cette étape quand vous l'aurez retrouvé. "
                "Rien n'a été modifié.",
            )
            return
        try:
            mdp = cr.valider_mot_de_passe(saisie)
        except ValueError as erreur:
            engine.marquer_echouee(etape.etape_id, f"{erreur} Rien n'a été modifié.")
            return

        def apres_ecriture(res):
            if res.exit_code != 0:
                self._echec(engine, etape, "Mot de passe impossible à écrire sur le serveur principal", res)
                return
            engine.emettre_sortie(etape.etape_id, "Vérification : ouverture du coffre par le tunnel…")
            self._ssh.run_async(ci.build_verifier_depot_cmd(reglages.cible, essai=True), apres_verif, timeout=180,
                                resume="(ouverture du tunnel et vérification du coffre existant)")

        def apres_verif(res):
            sortie = res.stdout or ""
            if res.exit_code == 0 and ci.MARQUE_DEPOT_EXISTANT in sortie:
                self._rebrancher_fin(engine, etape, reglages, mdp)
                return
            engine.marquer_echouee(
                etape.etape_id,
                ci.expliquer_verification(res.exit_code, sortie) + " Rien n'a été créé ni effacé.")

        self._ssh.run_async(ci.build_ecrire_mdp_essai_cmd(), apres_ecriture,
                            input_data=mdp + "\n")

    def _rebrancher_fin(self, engine, etape, reglages, mdp):
        """Mot de passe vérifié : copie dans le trousseau si ouvert, case
        « rangé » notée d'office (il vient justement de cet endroit sûr), puis
        liste des applications relue dans le coffre."""
        vault = getattr(getattr(self._page, "_services", None), "vault", None)
        if vault is not None and vault.is_unlocked():
            try:
                vault.set_secret(ci.CLE_TROUSSEAU_MDP, mdp)
            except Exception:  # noqa: BLE001 — coffre refermé entre-temps
                pass

        def apres(res):
            if res.exit_code != 0:
                self._echec(engine, etape, "Impossible de noter que le mot de passe est rangé", res)
                return
            engine.emettre_sortie(etape.etape_id, "Le mot de passe ouvre le coffre : il est rebranché.")
            self._retrouver_liste(engine, etape, reglages)

        from datetime import datetime
        self._ssh.run_async(ci.build_mdp_recopie_cmd(), apres,
                            input_data=f"{int(datetime.now().timestamp())}\n")

    def _retrouver_liste(self, engine, etape, reglages):
        """Propose de remettre la liste des applications rangée au coffre. Le
        coffre est déjà rebranché : quoi qu'il arrive ici, l'étape réussit, et
        ce qui reste à faire est dit."""
        def finir(message):
            engine.emettre_sortie(etape.etape_id, message)
            engine.marquer_reussie(etape.etape_id)
            self._reverifier_pages()

        def apres_actuels(res):
            actuels, erreurs = cr.lire_elements(res.stdout if res.exit_code == 0 else "")
            if res.exit_code != 0 or erreurs:
                # Jamais d'écriture par-dessus une liste qu'on n'a pas su lire.
                finir("La liste des applications déjà présente sur ce serveur n'est pas lisible "
                      "en entier : elle n'a pas été modifiée. Vérifiez-la sur la page « Coffre "
                      "hors-site ».")
                return
            engine.emettre_sortie(etape.etape_id, "Relecture de la liste des applications dans le coffre…")
            coffre_liste.relire_liste(self._ssh, reglages, actuels, apres_liste)

        def apres_liste(complete, ajoutes, erreur):
            if erreur or not ajoutes:
                finir(erreur or "La liste des applications du coffre est déjà en place.")
                return
            contenu = cr.ecrire_elements(complete)
            commande = cr.build_ecrire_fichier_cmd(cr.FICHIER_ELEMENTS)
            if not confirm_action(
                self._page, "Remettre la liste des applications du coffre",
                f"Le coffre contient la liste de ce qu'il envoyait : {coffre_liste.noms(ajoutes)}.\n\n"
                "La remettre permet de rapatrier leurs versions. L'envoi de nuit les reprendra "
                "une fois installé : si une application n'est pas encore recréée sur ce "
                "serveur, son envoi sera signalé en échec, sans rien abîmer au coffre.",
                f"{commande}  <<'FIN'\n{contenu}FIN",
            ):
                finir("Liste des applications non remise. Vous pourrez le faire depuis la page "
                      "« Coffre hors-site » : lisez les versions, choisissez la ligne "
                      f"« {cr.LIBELLE_LISTE} », puis « Rapatrier cette version… ».")
                return
            self._ssh.run_async(
                commande,
                lambda r: finir(
                    f"Applications du coffre retrouvées : {coffre_liste.noms(ajoutes)}."
                    if r.exit_code == 0 else
                    "Liste des applications impossible à écrire sur le serveur principal : "
                    "réessayez depuis la page « Coffre hors-site »."),
                input_data=contenu)

        self._ssh.run_async(cr.build_lire_fichier_cmd(cr.FICHIER_ELEMENTS), apres_actuels)

    def _depot_2(self, engine, etape, reglages, mdp):
        cmd, entree = self._preparer(ci.build_ecrire_mdp_second_cmd(reglages.dossier_second), True,
                                     donnees=mdp + "\n")
        if cmd is None:
            engine.marquer_echouee(etape.etape_id, "Mot de passe sudo du second serveur requis.")
            return

        def apres_second(res):
            if res.exit_code != 0:
                # Pas de sortie d'erreur ici : la commande a reçu un secret.
                engine.marquer_echouee(
                    etape.etape_id,
                    "Mot de passe du dépôt impossible à écrire sur le second serveur "
                    "(dossier absent ? rejouez « Installer le récepteur »).",
                )
                return
            engine.emettre_sortie(etape.etape_id, "Copie du mot de passe rangée sur le second serveur (root, lecture seule).")
            engine.emettre_sortie(etape.etape_id, "Création du dépôt par le tunnel…")
            self._ssh.run_async(ci.build_init_depot_cmd(reglages.cible), apres_init, timeout=180,
                                resume="(ouverture du tunnel et création du dépôt du coffre)")

        def apres_init(res):
            sortie = res.stdout or ""
            if ci.MARQUE_TUNNEL_KO in sortie:
                engine.marquer_echouee(
                    etape.etape_id,
                    "Le tunnel vers le second serveur ne s'ouvre pas : vérifiez l'adresse "
                    "et le port (« Choisir le second serveur »), puis rejouez « Créer le "
                    "compte du tunnel ».",
                )
                return
            if res.exit_code != 0:
                titre, detail = cr.expliquer_code(res.exit_code, res.stderr or "")
                engine.marquer_echouee(etape.etape_id, f"Création du dépôt impossible : {titre} {detail}".strip())
                return
            if ci.MARQUE_DEPOT_EXISTANT in sortie:
                engine.emettre_sortie(etape.etape_id, "Le dépôt existait déjà et s'ouvre avec ce mot de passe.")
            else:
                engine.emettre_sortie(etape.etape_id, "Dépôt chiffré créé sur le second serveur.")
            self._depot_3(engine, etape, mdp)

        self._ssh_second.run_async(cmd, apres_second, input_data=entree)

    def _depot_3(self, engine, etape, mdp):
        """Trousseau (si ouvert), puis fenêtre à recopier ; l'étape ne réussit
        que case cochée, sinon elle reste à rejouer."""
        vault = getattr(getattr(self._page, "_services", None), "vault", None)
        dans_trousseau = False
        if vault is not None and vault.is_unlocked():
            try:
                vault.set_secret(ci.CLE_TROUSSEAU_MDP, mdp)
                dans_trousseau = True
            except Exception:  # noqa: BLE001 — coffre refermé entre-temps
                dans_trousseau = False
        dialogue = DialogueMotDePasseDepot(self._page, mdp, dans_trousseau)
        if dialogue.exec() != QDialog.Accepted:
            engine.marquer_echouee(
                etape.etape_id,
                "Mot de passe pas encore recopié : le coffre est créé, mais rejouez "
                "cette étape pour le revoir et cocher la case.",
            )
            return

        def apres(res):
            if res.exit_code != 0:
                self._echec(engine, etape, "Impossible de noter que le mot de passe est recopié", res)
                return
            engine.marquer_reussie(etape.etape_id)
            # Le coffre existe : la page « Coffre hors-site » peut apparaître
            # sans attendre la prochaine connexion.
            self._reverifier_pages()

        from datetime import datetime
        self._ssh.run_async(ci.build_mdp_recopie_cmd(), apres,
                            input_data=f"{int(datetime.now().timestamp())}\n")

    # ===================================================== 5. TEST
    def tester(self, engine, etape):
        """Version d'essai envoyée, relue, puis suppression tentée (doit être
        refusée par le second serveur)."""
        if self._fake():
            self._simuler(engine, etape, "test", "envoi d'une version d'essai et refus de sa suppression")
            return

        def avec(reglages):
            def apres(res):
                resultat = ci.lire_test_liaison(res.exit_code, res.stdout)
                if not resultat.reussi:
                    engine.marquer_echouee(etape.etape_id, resultat.message)
                    return
                engine.emettre_sortie(etape.etape_id, resultat.message)
                engine.marquer_reussie(etape.etape_id)

            engine.emettre_sortie(etape.etape_id, "Envoi d'une version d'essai par le tunnel…")
            self._ssh.run_async(ci.build_test_liaison_cmd(reglages.cible), apres, timeout=180,
                                resume="(essai du coffre : envoi, relecture, suppression refusée)")

        self._avec_reglages(engine, etape, avec)

    # ===================================================== 6. NETTOYAGE
    def installer_nettoyage(self, engine, etape):
        """Script de nettoyage + ligne `/etc/cron.d` sur le second serveur."""
        if self._fake():
            self._simuler(engine, etape, "nettoyage", "installation du nettoyage sur le second serveur",
                          second=True)
            return
        if not self._second_pret(engine, etape):
            return

        def avec(reglages):
            cmd, entree = self._preparer(ci.build_installer_nettoyage_cmd(reglages), True)
            if cmd is None:
                engine.marquer_echouee(etape.etape_id, "Mot de passe sudo du second serveur requis.")
                return

            def apres(res):
                if res.exit_code != 0:
                    engine.marquer_echouee(etape.etape_id, ci.expliquer_echec_nettoyage(res.stdout))
                    return
                heure, minute = reglages.horaire_nettoyage
                r = reglages.retention
                engine.emettre_sortie(
                    etape.etape_id,
                    f"Nettoyage installé sur le second serveur, chaque jour à "
                    f"{heure:02d}h{minute:02d} : une version par jour sur {r.quotidiennes} "
                    f"jours, par semaine sur {r.hebdomadaires} semaines, par mois sur "
                    f"{r.mensuelles} mois. Contrôle d'intégrité le dimanche.",
                )
                engine.marquer_reussie(etape.etape_id)

            self._ssh_second.run_async(cmd, apres, input_data=entree,
                                       resume="(écriture du nettoyage du coffre et de sa ligne cron)")

        self._avec_reglages(engine, etape, avec)

    # ===================================================== 7. ENVOI DE NUIT
    def installer_envoi(self, engine, etape):
        if self._fake():
            self._simuler(engine, etape, "envoi", "installation de l'envoi de nuit")
            return

        def avec(reglages):
            def fin(reussi, message):
                if reussi:
                    engine.emettre_sortie(etape.etape_id, message)
                    engine.marquer_reussie(etape.etape_id)
                    self._reverifier_pages()
                else:
                    engine.marquer_echouee(etape.etape_id, message)

            ci.installer_envoi(self._ssh, reglages, fin,
                               on_sortie=lambda t: engine.emettre_sortie(etape.etape_id, t))

        self._avec_reglages(engine, etape, avec)

    # ===================================================== 8. KUMA
    def brancher_kuma(self, engine, etape):
        """Adresse Push d'Uptime Kuma (facultative), puis script régénéré."""
        if self._fake():
            self._simuler(engine, etape, "kuma", "branchement de l'alerte Uptime Kuma")
            return

        def avec(reglages):
            while True:
                url, ok = QInputDialog.getText(
                    self._page, "Coffre hors-site : alerte Uptime Kuma",
                    "Adresse du moniteur « Push » créé dans Uptime Kuma\n"
                    "(laissez vide pour retirer l'alerte) :",
                    QLineEdit.Normal, reglages.url_kuma,
                )
                if not ok:
                    engine.marquer_echouee(etape.etape_id, "Choix annulé : rien n'a été changé.")
                    return
                try:
                    nouveaux = ci.avec_url_kuma(reglages, url)
                    break
                except ValueError as exc:
                    QMessageBox.warning(self._page, "Adresse invalide", str(exc))

            def apres_ecriture(res):
                if res.exit_code != 0:
                    self._echec(engine, etape, "Réglages impossibles à enregistrer", res)
                    return

                def fin(reussi, message):
                    if not reussi:
                        engine.marquer_echouee(etape.etape_id, message)
                        return
                    engine.emettre_sortie(
                        etape.etape_id,
                        "Alerte branchée : chaque envoi prévient Uptime Kuma."
                        if nouveaux.url_kuma else "Alerte retirée.",
                    )
                    engine.marquer_reussie(etape.etape_id)

                ci.installer_envoi(self._ssh, nouveaux, fin)

            self._ssh.run_async(cr.build_ecrire_fichier_cmd(ci.FICHIER_REGLAGES), apres_ecriture,
                                input_data=ci.ecrire_reglages(nouveaux))

        self._avec_reglages(engine, etape, avec)
