"""modules/restauration_coffre.py — geste « Restaurer directement depuis le
coffre… » de la page Restauration.

Deux cas, un seul bouton, UNE application à la fois :
  * l'application existe : ses dossiers et ses bases sont ramenés sur place à
    la version choisie, après envoi de l'état actuel au coffre ;
  * elle n'existe pas (serveur remis à zéro) : compose et .env sont d'abord
    remis depuis le coffre et ses conteneurs créés sans démarrer, puis c'est
    le même geste, avec sa propre confirmation.

Toute la logique est dans `core/coffre_sur_place.py`, testé sans Qt. Ici,
l'enchaînement seulement : état du coffre → versions → choix → lecture du
serveur → essai à blanc → double confirmation et saisie → script détaché.
Aucun déclenchement automatique.
"""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QVBoxLayout,
)

from core import coffre_etat as ce
from core import coffre_restic as cr
from core import coffre_sur_place as sp
from custom_widgets import SafeComboBox
from ui.helpers import confirm_action, preparer_sudo, show_error

TITRE = "Restaurer directement depuis le coffre"


# ============================================================================
#                       CHOIX DE L'APPLICATION ET DE LA DATE
# ============================================================================
class DialogueChoixVersion(QDialog):
    def __init__(self, parent, elements, versions, inacheves=()):
        super().__init__(parent)
        self.setWindowTitle(TITRE)
        self._versions = versions
        self._elements = [e for e in elements if sp.versions_proposables(e, versions)]
        # Une restauration coupée d'abord : c'est elle qui attend.
        self._elements.sort(key=lambda e: e.id not in inacheves)
        disposition = QVBoxLayout(self)
        explication = QLabel(
            "Choisissez une application et la date à laquelle la ramener. Rien n'est modifié "
            "avant deux confirmations.", self)
        explication.setWordWrap(True)
        disposition.addWidget(explication)
        disposition.addWidget(QLabel("Application :", self))
        self._combo = SafeComboBox(self)
        for element in self._elements:
            suffixe = " (restauration inachevée)" if element.id in inacheves else ""
            self._combo.addItem(element.libelle + suffixe)
        disposition.addWidget(self._combo)
        disposition.addWidget(QLabel("Version :", self))
        self._liste = QListWidget(self)
        disposition.addWidget(self._liste)
        self._comparer = QCheckBox("Comparer le contenu de tous les fichiers (plus long)", self)
        self._comparer.setToolTip(
            "Par défaut, un fichier de même taille et de même date est jugé identique. Cochez "
            "après une panne de disque ou si des fichiers sont abîmés.")
        disposition.addWidget(self._comparer)
        boutons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        self._ok = boutons.button(QDialogButtonBox.Ok)
        self._ok.setText("Continuer")
        boutons.button(QDialogButtonBox.Cancel).setText("Annuler")
        boutons.accepted.connect(self.accept)
        boutons.rejected.connect(self.reject)
        disposition.addWidget(boutons)
        self._combo.currentIndexChanged.connect(self._remplir)
        self._liste.itemSelectionChanged.connect(
            lambda: self._ok.setEnabled(self._liste.currentItem() is not None))
        self._remplir()

    def _remplir(self, *_args) -> None:
        self._liste.clear()
        element = self.element()
        for version in (sp.versions_proposables(element, self._versions) if element else ()):
            item = QListWidgetItem(sp.libelle_version(version))
            item.setData(Qt.UserRole, version.id)
            self._liste.addItem(item)
        if self._liste.count():
            self._liste.setCurrentRow(0)
        self._ok.setEnabled(self._liste.currentItem() is not None)

    def element(self):
        n = self._combo.currentIndex()
        return self._elements[n] if 0 <= n < len(self._elements) else None

    def version(self):
        item = self._liste.currentItem()
        ident = item.data(Qt.UserRole) if item is not None else None
        return next((v for v in self._versions if v.id == ident), None)

    def tout_comparer(self) -> bool:
        return self._comparer.isChecked()


# ============================================================================
#                                  LE GESTE
# ============================================================================
class ActionRestaurationCoffre:
    """Branchée sur la page Restauration : sa suite d'étapes, sa console, son
    verdict et son état « occupé » servent tels quels."""

    def __init__(self, page):
        self._page = page
        self._etat = None
        self._versions: list[cr.Version] = []

    # -------------------------------------------------- 1. état et versions
    def lancer(self) -> None:
        page = self._page
        if page._busy or not page._require_connected():
            return
        ctx = page._ctx = {}
        page._run_suite(
            [self._etape("Lecture des réglages du coffre", ce.build_lire_etat_cmd(),
                         lambda out, c: c.update(etat=ce.lire_etat(out)))],
            TITRE, lambda echec: self._apres_etat(echec, ctx))

    @staticmethod
    def _etape(label, cmd, traiter=None, **plus):
        from modules.restauration import _Etape   # import tardif : la page nous importe
        suite = None
        if traiter is not None:
            def suite(out, c):
                traiter(out, c)
                return None
        return _Etape(label, cmd, traiter=suite, **plus)

    def _attendre_reponse(self) -> None:
        """Rien ne tourne pendant les questions : le dire, sinon la console
        semble bloquée sur la dernière étape (essai réel du 21/12/2026)."""
        self._page._console.append_line(
            "\n… En attente de votre réponse, dans la fenêtre ouverte (peut-être cachée derrière "
            "celle-ci). La restauration n'a pas commencé.")

    def _annuler(self, raison: str = "Restauration annulée") -> None:
        """Abandon par l'utilisateur, avant tout changement des données."""
        message = f"{raison} : aucune donnée n'a été restaurée, l'application n'a pas été arrêtée."
        self._page._console.append_line(message)
        self._page._afficher_verdict("warning", [message])

    def _refuser(self, message: str) -> None:
        self._page._afficher_verdict("danger", [message])
        show_error(self._page, TITRE, message)

    def _apres_etat(self, echec, ctx) -> None:
        if echec:
            self._refuser(f"Le coffre n'a pas pu être lu : {echec}")
            return
        etat = self._etat = ctx["etat"]
        if etat.reglages is None:
            self._refuser("Le coffre hors-site n'est pas branché sur ce serveur. Suivez d'abord le "
                          "parcours « Coffre hors-site » : si un coffre existe déjà sur le second "
                          "serveur, il le rebranche avec son mot de passe.")
            return
        if etat.occupe:
            self._refuser("Le coffre est occupé (envoi, rapatriement ou restauration en cours) : "
                          "réessayez quand ce sera terminé.")
            return
        if not etat.elements or etat.erreurs_elements:
            self._refuser("La liste des applications du coffre est absente ou illisible. Remettez-la "
                          "depuis la page « Coffre hors-site ».")
            return
        if etat.sur_place is not None:
            message, _niveau = sp.message_fin(
                1 if etat.sur_place.code == sp.CODE_EN_COURS else etat.sur_place.code)
            if etat.sur_place.code == sp.CODE_EN_COURS:
                message = "coupée net (serveur redémarré ?). Relancez-la."
            self._page._console.append_line(
                f"Dernière restauration directe, le {ce.date_epoch(etat.sur_place.epoch)} : {message}")
        self._page._run_suite(
            [self._etape("Lecture des versions du coffre",
                         ce.build_lire_coffre_cmd(etat.reglages.cible),
                         lambda out, c: c.update(lecture=ce.lire_coffre(out)), timeout=180)],
            "Versions disponibles", lambda e: self._choisir(e, ctx), clear=False)

    # ------------------------------------------------------------- 2. choix
    def _choisir(self, echec, ctx) -> None:
        lecture = ctx.get("lecture")
        if echec or lecture is None or lecture.tunnel_ferme:
            self._refuser("Les versions du coffre n'ont pas pu être lues. Vérifiez que le second "
                          "serveur est allumé, puis réessayez.")
            return
        self._versions = lecture.versions
        dialogue = DialogueChoixVersion(
            self._page, self._etat.elements, self._versions, self._etat.inacheves)
        if dialogue.element() is None:
            self._refuser("Aucune version restaurable dans le coffre.")
            return
        if dialogue.exec() != QDialog.Accepted or dialogue.version() is None:
            return
        element, version, tout = dialogue.element(), dialogue.version(), dialogue.tout_comparer()
        plan, erreurs = sp.construire_plan(self._versions, version, element, tout_comparer=tout)
        if plan is None:
            plan, _e = sp.construire_plan(
                self._versions, version, element, accepter_ecart=True, tout_comparer=tout)
            if plan is None:
                self._refuser(" ".join(erreurs))
                return
            reponse = QMessageBox.question(
                self._page, "Versions de dates différentes",
                " ".join(erreurs) + f"\n\nSeraient restaurés : {sp.contenu_du_plan(plan)}.\n\n"
                "Fichiers et base seraient d'époques différentes : l'application pourrait être "
                "incohérente. Continuer quand même ?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if reponse != QMessageBox.Yes:
                return
        self._reconnaitre(plan)

    # ----------------------------------------------- 3. lecture du serveur
    def _stacks_dir(self) -> str:
        return str(self._page._config.get("stacks_dir") or "/opt/stacks").rstrip("/")

    def _reconnaitre(self, plan) -> None:
        page = self._page
        ctx = page._ctx = {}
        page._run_suite(
            [self._etape("Conteneurs et dossiers de l'application",
                         sp.build_reconnaissance_cmd(plan.element, self._stacks_dir()),
                         lambda out, c: c.update(reco=out))],
            f"{plan.element.libelle} — état actuel",
            lambda echec: self._apres_reconnaissance(echec, ctx, plan), clear=False)

    def _apres_reconnaissance(self, echec, ctx, plan) -> None:
        if echec:
            self._refuser(f"Lecture du serveur impossible : {echec}")
            return
        situation = sp.lire_situation(ctx["reco"], plan, self._etat.elements)
        if situation.refus:
            self._refuser("\n".join(situation.refus))
        elif situation.cas == "presente":
            if situation.compose_absent:
                self._compose_disparu(plan, situation)
            else:
                self._essayer(plan, situation)
        else:
            self._page._ensure_home(lambda home: self._recreer(plan, situation, home))

    # ------------------------- conteneurs présents, mais compose disparu
    def _compose_disparu(self, plan, situation) -> None:
        """Remet compose et .env avant les données : sans eux, l'application
        tournerait avec ses anciens conteneurs mais ne se gérerait plus."""
        page = self._page
        nom = plan.element.libelle
        if plan.pile is None:
            if self._demander(
                "Compose introuvable",
                f"Les conteneurs de « {nom} » existent, mais son compose a disparu du serveur, et "
                "cette version du coffre ne le contient pas. Les données peuvent être restaurées, "
                "mais il faudra réécrire le compose vous-même.\n\nContinuer sans lui ?"):
                self._essayer(plan, situation)
            return
        page._ensure_home(lambda home: self._remettre_compose(plan, situation, home))

    def _remettre_compose(self, plan, situation, home: str) -> None:
        page = self._page
        element, stacks = plan.element, self._stacks_dir()
        dossier = sp.dossier_pile(element, stacks)
        lire = sp.build_lire_pile_cmd(self._etat.reglages.cible, plan, home)
        controles = (sp.build_verifier_pile_cmd(plan, home),
                     sp.build_verifier_compose_cmd(element, home))
        deplier = sp.build_deplier_pile_cmd(
            plan, home, stacks, datetime.now().strftime("%Y%m%d-%H%M%S"))
        if not confirm_action(
            page, f"Remettre le compose de {element.libelle}",
            f"Les conteneurs de « {element.libelle} » existent encore, mais son compose a disparu "
            f"du serveur. Le compose et le .env du {cr.formater_date(plan.pile.date)} sont remis "
            f"dans {dossier}. Un fichier du même nom déjà présent est d'abord copié à côté. Les "
            "conteneurs ne sont ni recréés ni redémarrés par cette étape.\n\n"
            "Les données viennent ensuite, avec une autre confirmation.",
            "\n\n".join((lire, *controles, deplier))):
            return
        deplier_sudo, entree = preparer_sudo(page, deplier, page._ssh)
        if deplier_sudo is None:
            return

        def fin(echec):
            if echec:
                page._evenement(f"Compose de « {element.libelle} » non remis", "probleme",
                                "depuis le coffre hors-site")
                self._refuser(f"Le compose n'a pas été remis : {echec}\n\nAucune donnée n'a été "
                              "restaurée.")
                return
            page._evenement(f"Compose de « {element.libelle} » remis", "info",
                            "depuis le coffre hors-site")
            self._essayer(plan, situation)

        page._ctx = {}
        page._run_suite([
            self._etape("Lecture de compose et .env dans le coffre", lire),
            self._etape("Contrôle de l'archive", controles[0]),
            self._etape("Présence d'un compose rempli", controles[1]),
            self._etape(f"Remise en place dans {dossier}", deplier_sudo, input_data=entree),
            self._etape("Retrait de l'archive temporaire",
                        sp.build_retirer_pile_cmd(element, home), toujours=True),
        ], f"Compose — {element.libelle}", fin, clear=False)

    # ------------------------------------- 4. serveur vide : compose et .env
    def _recreer(self, plan, situation, home: str) -> None:
        page = self._page
        element, stacks = plan.element, self._stacks_dir()
        dossier = sp.dossier_pile(element, stacks)
        creer = sp.build_creer_conteneurs_cmd(element, stacks)
        remettre = situation.cas == "absente"
        lire = verifier = deplier = ""
        if remettre:
            lire = sp.build_lire_pile_cmd(self._etat.reglages.cible, plan, home)
            verifier = sp.build_verifier_pile_cmd(plan, home)
            deplier = sp.build_deplier_pile_cmd(
                plan, home, stacks, datetime.now().strftime("%Y%m%d-%H%M%S"))
        description = (
            f"« {element.libelle} » n'est pas installée sur ce serveur. "
            + (f"Son compose et son .env du {cr.formater_date(plan.pile.date)} sont remis dans "
               f"{dossier}, puis ses" if remettre else "Son compose est déjà remis : ses")
            + " conteneurs sont créés SANS être démarrés. Un réseau partagé absent est créé. Les "
            "images sont téléchargées : cela peut prendre plusieurs minutes.\n\n"
            "Avant de continuer, rebranchez et montez les disques dont l'application se sert "
            "(médiathèque, données) : sinon elle écrirait sur le disque système.\n\n"
            "Seuls les fichiers placés à côté du compose sont au coffre, pas leurs sous-dossiers.\n\n"
            "Les données viennent ensuite, avec une autre confirmation."
        )
        apercu = "\n\n".join(c for c in (lire, verifier, deplier, creer) if c)
        if not confirm_action(page, f"Réinstaller {element.libelle}", description, apercu):
            return
        creer_sudo, entree_creer = preparer_sudo(page, creer, page._ssh)
        if creer_sudo is None:
            return
        etapes = []
        if remettre:
            deplier_sudo, entree_deplier = preparer_sudo(page, deplier, page._ssh)
            if deplier_sudo is None:
                return
            etapes = [
                self._etape("Lecture de compose et .env dans le coffre", lire),
                self._etape("Contrôle de l'archive", verifier),
                self._etape("Présence d'un compose rempli",
                            sp.build_verifier_compose_cmd(element, home)),
                self._etape(f"Remise en place dans {dossier}", deplier_sudo, input_data=entree_deplier),
                self._etape("Application notée « en attente de ses données »",
                            sp.build_marquer_inacheve_cmd(element)),
            ]
        etapes.append(self._etape("Création des conteneurs, sans démarrage", creer_sudo,
                                  input_data=entree_creer, longue=True))
        if remettre:
            etapes.append(self._etape("Retrait de l'archive temporaire",
                                      sp.build_retirer_pile_cmd(element, home), toujours=True))

        def fin(echec):
            if echec:
                page._evenement(f"Réinstallation de « {element.libelle} » interrompue", "probleme",
                                "depuis le coffre hors-site")
                self._refuser(f"Réinstallation interrompue : {echec}\n\nAucune donnée n'a été "
                              "restaurée. Corrigez la cause, puis relancez le même geste.")
                return
            page._evenement(f"« {element.libelle} » réinstallée, données à restaurer", "info",
                            "compose et .env remis depuis le coffre hors-site")
            self._reconnaitre(plan)

        page._ctx = {}
        page._run_suite(etapes, f"Réinstallation — {element.libelle}", fin, clear=False)

    # ------------------------------------------------------ 5. essai à blanc
    def _essayer(self, plan, situation) -> None:
        page = self._page
        ctx = page._ctx = {}
        page._run_suite(
            [self._etape("Comparaison avec le coffre (rien n'est écrit)",
                         sp.build_essai_cmd(self._etat.reglages.cible, plan, situation),
                         lambda out, c: c.update(essai=out), timeout=4 * 3600,
                         pourquoi="On mesure ce qui va changer et la place nécessaire avant de "
                                  "demander quoi que ce soit.")],
            f"{plan.element.libelle} — comparaison",
            lambda echec: self._confirmer(echec, ctx, plan, situation), clear=False)

    # --------------------------------------------------- 6. confirmations
    def _demander(self, titre: str, texte: str) -> bool:
        """Question à part, « Non » par défaut."""
        reponse = QMessageBox.question(self._page, titre, texte,
                                       QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        return reponse == QMessageBox.Yes

    def _confirmer(self, echec, ctx, plan, situation) -> None:
        page = self._page
        if echec:
            self._refuser(f"Comparaison impossible : {echec}")
            return
        essai = sp.lire_essai(ctx["essai"], plan, situation)
        if essai.refus:
            self._refuser("\n".join(essai.refus))
            return
        element = plan.element
        filet = sp.envoi_prealable(situation, essai)
        self._attendre_reponse()
        # Dossier vide ou absent alors que la version y a des fichiers : disque
        # débranché ? Tout irait alors sur le disque qui porte le dossier.
        if essai.douteux and not self._demander(
            "Dossiers vides sur ce serveur",
            "• " + "\n• ".join(essai.douteux) + ".\n\n"
            "C'est normal pour une application réinstallée ou un dossier vidé par erreur. Mais "
            "si le disque de ces dossiers n'est pas monté, tout serait écrit sur le disque "
            "indiqué, et l'état « avant » envoyé au coffre serait vide.\n\n"
            "Les disques de l'application sont-ils bien montés ?"):
            self._annuler()
            return
        # Base qui ne se laisse pas sauvegarder normalement : la vider pour la
        # recharger, ses fichiers bruts partant d'abord au coffre ?
        vider = False
        if any(situation.dossiers_base.get(b.conteneur) and v.filet != "brut"
               for b, v in plan.bases):
            vider = self._demander(
                "Si la base pose problème pendant la restauration",
                "Question de précaution, posée à chaque fois : elle ne veut pas dire que votre "
                "base a un problème. Si tout va bien, votre réponse ne change rien.\n\n"
                "Si la base ne répond pas ou ne se laisse pas sauvegarder, ses fichiers partent "
                "d'abord au coffre. Faut-il ensuite la vider et la recréer pour continuer ?\n\n"
                "Non (conseillé si l'application marche aujourd'hui) : en cas de problème, rien n'est "
                "restauré et l'application est relancée.\n"
                "Oui (utile si la base est déjà cassée) : la restauration continue. Retour possible "
                "avec la version « état avant une restauration, fichiers bruts ».")
        script = sp.generer_script(self._etat.reglages.cible, plan, situation, essai, vider)
        texte = [f"« {element.libelle} » revient à la version du "
                 f"{cr.formater_date(plan.choisie.date)} : {sp.contenu_du_plan(plan)}.",
                 "Tout ce qui a été créé depuis cette date sera perdu."]
        if plan.donnees is not None:
            texte.append("Fichiers : " + sp.resume_essai(essai) + ".")
            if essai.exemples:
                texte.append("Exemples de suppressions :\n• " + "\n• ".join(essai.exemples))
            lieux = [f"{m.destination} → {m.source}"
                     for m in situation.montages.get(element.conteneur, [])
                     if any(sp._couvre(m.destination, c) or sp._couvre(c, m.destination)
                            for c in element.chemins)]
            if lieux:
                texte.append("Où les fichiers iront (conteneur → serveur). Vérifiez qu'aucun "
                             "autre service ne se sert de ces dossiers :\n• " + "\n• ".join(lieux))
        for base, version in plan.bases:
            contenues = situation.bases_contenues.get(base.conteneur, [])
            if contenues and version.filet != "brut":
                texte.append(
                    f"Le serveur de bases {base.conteneur} contient : {', '.join(contenues)}. "
                    "Toutes celles présentes dans la version reviennent à cette date, même si "
                    "une autre application s'en sert. Celles créées depuis restent telles quelles.")
        if situation.membres:
            texte.append("Arrêtés pendant l'opération, s'ils tournent au lancement : "
                         + ", ".join(situation.membres) + ".")
        if situation.marque_perimee:
            texte.append("Une restauration inachevée était notée, mais l'application a redémarré "
                         "depuis : son état actuel est d'abord envoyé au coffre.")
        if filet:
            texte.append("L'état actuel est d'abord envoyé au coffre : c'est le retour arrière. Si "
                         "cet envoi échoue, rien n'est restauré.")
        elif situation.marque == "coupee":
            texte.append("Cette application attend la fin d'une restauration coupée : son état "
                         "d'avant est déjà au coffre, il n'est pas renvoyé.")
        else:
            texte.append("Cette application vient d'être réinstallée et ses dossiers comme ses "
                         "bases sont vides : il n'y a pas d'état actuel à envoyer au coffre.")
        if any(situation.dossiers_base.values()):
            texte.append("Base qui ne répond pas : " + (
                "ses fichiers bruts partent au coffre, puis son dossier est vidé et recréé avant "
                "le rechargement." if vider else
                "ses fichiers bruts partent au coffre, et rien n'est restauré."))
        texte += essai.avertissements
        texte.append(("Compose et .env viennent d'être remis. " if situation.compose_absent
                      and plan.pile is not None else "Compose et .env ne sont pas modifiés. ")
                     + "Coupée au milieu, la restauration laisse "
                     "l'application arrêtée : il faut alors la relancer.")
        lancement = sp.build_lancer_cmd()
        if not confirm_action(
            page, TITRE, "\n\n".join(texte),
            f"{sp.build_ecrire_script_cmd()}\n# contenu du script :\n{script}\n{lancement}",
            danger=True,
        ):
            self._annuler()
            return
        saisie, ok = QInputDialog.getText(
            page, "Confirmation finale",
            f"Les données actuelles de « {element.libelle} » vont être remplacées.\n"
            "Tapez RESTAURER (en majuscules) pour lancer :")
        if not ok:
            self._annuler()
            return
        if saisie.strip() != "RESTAURER":
            self._annuler("Le mot RESTAURER n'a pas été tapé exactement")
            return
        page._ctx = {}
        page._run_suite(
            [self._etape("Dépôt du script de restauration", sp.build_ecrire_script_cmd(),
                         input_data=script)],
            f"Restauration — {element.libelle}",
            lambda e: self._suivre(e, plan, filet, lancement), clear=False)

    # ----------------------------------------------- 7. script détaché, suivi
    def _suivre(self, echec, plan, filet, lancement) -> None:
        page = self._page
        if echec:
            self._refuser(f"Écriture impossible sur le serveur : {echec}. Rien n'a été modifié.")
            return
        page._busy = True
        page._console.set_running(True)
        page._reload_btn.setEnabled(False)
        page._update_buttons()
        flux = page._stream = page._ssh.stream(lancement)
        page._avancement.activite("Restauration en cours")

        def recu(ligne):
            page._console.append_line(ligne)
            # `[date] étape` : la dernière étape annoncée, avec sa durée. Les
            # lignes de détail (en retrait) viennent de restic, pas du script.
            etape = ligne.partition("] ")[2]
            if ligne.startswith("[") and etape and not etape.startswith(" "):
                page._avancement.activite(etape)

        flux.line_received.connect(recu)
        flux.finished.connect(lambda code: self._fin(code, plan, filet))

    def _fin(self, code, plan, filet) -> None:
        page = self._page
        page._stream = None
        page._avancement.arreter()
        page._busy = False
        page._console.set_running(False)
        page._reload_btn.setEnabled(True)
        page._update_buttons()
        message, niveau = sp.message_fin(code, reprise=not filet)
        nom = plan.element.libelle
        lignes = [message]
        if code in (0, sp.CODE_NON_RELANCE):
            lignes += [
                "", "Ce n'est pas une preuve que le service fonctionne. Vérifiez vous-même :",
                "• la page s'ouvre et vous pouvez vous connecter ;",
                "• des fichiers récents et anciens s'ouvrent ;",
                "• les journaux ne montrent pas d'erreur.",
            ]
            if filet:
                lignes += ["", "Retour arrière : même bouton, version « état avant une restauration »."]
        page._afficher_verdict(
            {"reussite": "warning", "info": "warning"}.get(niveau, "danger"), lignes)
        if code >= 0:
            page._evenement(f"Restauration de « {nom} » depuis le coffre", niveau, message)
        page.refresh()


def ouvrir(page) -> None:
    """Point d'entrée du bouton de la page Restauration."""
    ActionRestaurationCoffre(page).lancer()
