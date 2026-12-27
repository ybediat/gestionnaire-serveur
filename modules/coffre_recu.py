"""modules/coffre_recu.py — page « Coffre reçu » (second serveur, 20/12/2026).

Visible quand l'appli est connectée au serveur qui REÇOIT le coffre hors-site
(fichier `/etc/cron.d/gestionnaire-serveur-coffre`). Regard et contrôle de
celui qui héberge les versions chiffrées : réception, place, nettoyage,
versions suspectes, clé du serveur principal, versions du récepteur et du
restic du nettoyage (`modules/coffre_versions_ui.py`). Rien n'y est lisible en
clair et rien ne s'y restaure : la récupération reste à la page Restauration du
serveur principal.

Commandes et lectures : `core/coffre_recu.py`. Conventions : jamais bloquant,
lecture automatique sans dialogue (`sudo_si_disponible`), tout geste qui
modifie passe par `confirm_action` puis `preparer_sudo`, historique rédigé.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHeaderView,
    QInputDialog,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    apply_button_style_to_widget,
    apply_title_style_to_label,
    get_table_style,
)
from core import coffre_cle as cc
from core import coffre_recu as rc
from core import coffre_restic as cr
from core import coffre_scripts as cs
from modules.coffre_versions_ui import CarteVersionsRecu
from ui.helpers import (
    BandeauVerdict,
    FlowLayout,
    ZoneDefilante,
    carte,
    confirm_action,
    pastille,
    poser_voile,
    preparer_sudo,
    sudo_si_disponible,
    texte_carte,
)

SOURCE_HISTORIQUE = "Coffre reçu"


def _bouton(texte: str, info: str, style: str = "secondary") -> QPushButton:
    bouton = QPushButton(texte)
    bouton.setToolTip(info)
    apply_button_style_to_widget(bouton, style)
    return bouton


def _texte_riche(texte: str = "", secondaire: bool = False) -> QLabel:
    label = texte_carte(texte, secondaire=secondaire)
    label.setTextFormat(Qt.RichText)
    return label


class CoffreRecuPage(QWidget):
    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._etat = rc.EtatRecu()
        self._lu = False          # au moins une lecture réussie
        self._occupe = False
        self._generation = 0
        self._futures: list[cr.Version] = []
        # Note laissée par un geste réussi (« Écarter »), montrée tant qu'aucune
        # alerte ne la recouvre ; effacée au changement de serveur.
        self._note_geste = ""
        self._build()
        self._ssh.state_changed.connect(self._sur_etat_ssh)

    # ------------------------------------------------------------------ UI
    def _build(self) -> None:
        enveloppe = QVBoxLayout(self)
        enveloppe.setContentsMargins(0, 0, 0, 0)
        zone = ZoneDefilante(self)
        layout = zone.nouveau_contenu(marges=(20, 8, 20, 16), espacement=10)

        titre = QLabel("Coffre reçu")
        apply_title_style_to_label(titre, "main")
        layout.addWidget(titre)
        layout.addWidget(texte_carte(
            "Ce serveur reçoit les versions chiffrées du coffre hors-site d'un autre "
            "serveur. Vous voyez ce qui arrive et pouvez couper ou suspendre la réception ; "
            "le contenu reste illisible ici, et rien ne se restaure depuis cette page.",
            secondaire=True,
        ))
        self._bandeau = BandeauVerdict(self)
        layout.addWidget(self._bandeau)

        actions_haut = FlowLayout()
        self._b_actualiser = _bouton(
            "Actualiser", "Relit l'état du coffre reçu (mot de passe sudo demandé si besoin).")
        self._b_actualiser.clicked.connect(lambda: self.refresh(explicite=True))
        actions_haut.addWidget(self._b_actualiser)
        layout.addLayout(actions_haut)

        # ── Réception ──
        carte_reception = carte("Réception")
        self._t_recepteur = _texte_riche()
        self._t_place = texte_carte("", secondaire=True)
        self._t_derniere = texte_carte("", secondaire=True)
        for widget in (self._t_recepteur, self._t_place, self._t_derniere):
            carte_reception.layout().addWidget(widget)
        actions_reception = FlowLayout()
        self._b_pause = _bouton(
            "Mettre en pause",
            "Arrête le récepteur : les envois du serveur principal échouent (et l'alertent) "
            "jusqu'à la reprise. Les versions déjà reçues restent.",
        )
        self._b_pause.clicked.connect(self._basculer_reception)
        self._b_versions = _bouton(
            "Lire les versions maintenant",
            "Liste les versions présentes dans le coffre (dates, éléments), sans rien modifier.",
        )
        self._b_versions.clicked.connect(self._lire_versions)
        actions_reception.addWidget(self._b_pause)
        actions_reception.addWidget(self._b_versions)
        carte_reception.layout().addLayout(actions_reception)
        self._arbre = QTreeWidget(carte_reception)
        self._arbre.setColumnCount(4)
        self._arbre.setHeaderLabels(["Date", "Élément", "Contenu", "Version"])
        self._arbre.setStyleSheet(get_table_style())
        self._arbre.setRootIsDecorated(False)
        entete = self._arbre.header()
        entete.setSectionResizeMode(2, QHeaderView.Stretch)
        for i in (0, 1, 3):
            entete.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        self._arbre.setMinimumHeight(self._arbre.fontMetrics().lineSpacing() * 8)
        self._arbre.setVisible(False)
        carte_reception.layout().addWidget(self._arbre)
        layout.addWidget(carte_reception)

        # ── Nettoyage ──
        carte_nettoyage = carte("Nettoyage des anciennes versions")
        self._t_nettoyage = _texte_riche()
        self._t_controle = texte_carte("", secondaire=True)
        self._t_anomalies = texte_carte("", secondaire=True)
        self._t_anomalies.setVisible(False)
        for widget in (self._t_nettoyage, self._t_controle, self._t_anomalies):
            carte_nettoyage.layout().addWidget(widget)
        carte_nettoyage.layout().addWidget(texte_carte(
            "Seul ce serveur peut oublier d'anciennes versions. S'il repère des versions "
            "suspectes, il suspend le nettoyage plutôt que de risquer d'effacer les bonnes. "
            "Trop de versions en 24 heures (plusieurs « Envoyer maintenant » ?) se résout "
            "tout seul le lendemain ; des versions datées dans le futur ou antidatées "
            "doivent être écartées.",
            secondaire=True,
        ))
        actions_nettoyage = FlowLayout()
        self._b_relancer = _bouton(
            "Relancer le nettoyage",
            "Lance tout de suite le nettoyage habituel (mêmes gardes : suspendu s'il "
            "reste des versions suspectes).",
        )
        self._b_relancer.clicked.connect(self._relancer_nettoyage)
        self._b_ecarter = _bouton(
            "Écarter les versions suspectes",
            "Oublie seulement les versions datées dans le futur ou antidatées (lues "
            "avec « Lire les versions maintenant »). Le prochain nettoyage libérera "
            "leur place.",
            "danger",
        )
        self._b_ecarter.clicked.connect(self._ecarter)
        actions_nettoyage.addWidget(self._b_relancer)
        actions_nettoyage.addWidget(self._b_ecarter)
        self._b_supprimer = _bouton(
            "Supprimer les versions d'une application…",
            "Pour une application que le serveur principal n'envoie plus : efface toutes ses "
            "versions du coffre, définitivement. Aucune autre application n'est touchée.",
            "danger",
        )
        self._b_supprimer.clicked.connect(self._supprimer_application)
        actions_nettoyage.addWidget(self._b_supprimer)
        carte_nettoyage.layout().addLayout(actions_nettoyage)
        layout.addWidget(carte_nettoyage)

        # ── Clé ──
        carte_cle = carte("Clé du serveur principal")
        self._t_cle = _texte_riche()
        carte_cle.layout().addWidget(self._t_cle)
        actions_cle = FlowLayout()
        self._b_couper = _bouton(
            "Couper la clé",
            "Plus aucun nouvel envoi n'est accepté (un envoi déjà en cours va jusqu'au "
            "bout : mettez aussi la réception en pause pour l'arrêter). La clé est gardée "
            "ici pour pouvoir la rétablir.",
            "danger",
        )
        self._b_couper.clicked.connect(self._couper)
        self._b_retablir = _bouton(
            "Rétablir la clé",
            "Remet la clé coupée depuis cette page (seulement si aucune autre clé n'a été "
            "posée entre-temps).",
        )
        self._b_retablir.clicked.connect(self._retablir)
        actions_cle.addWidget(self._b_couper)
        actions_cle.addWidget(self._b_retablir)
        carte_cle.layout().addLayout(actions_cle)
        layout.addWidget(carte_cle)

        # ── Versions du récepteur et du restic du nettoyage ──
        self._carte_versions = CarteVersionsRecu(self)
        layout.addWidget(self._carte_versions.widget)
        layout.addStretch(1)

        conteneur, self._voile = poser_voile(zone)
        enveloppe.addWidget(conteneur)
        self._voile.setVisible(False)
        self._maj_boutons()

    # ------------------------------------------------------------ connexion
    def _connecte(self) -> bool:
        return bool(self._ssh.is_connected())

    def _sur_etat_ssh(self, etat: str) -> None:
        self._generation += 1
        if etat != "connecté":
            self._lu = False
            self._etat = rc.EtatRecu()
            self._futures = []
            self._note_geste = ""
            self._arbre.clear()
            self._arbre.setVisible(False)
            self._carte_versions.vider()
        elif self.isVisible():
            self.refresh()
        self._maj_boutons()

    def showEvent(self, event):
        super().showEvent(event)
        if self._connecte():
            self.refresh()

    def _maj_boutons(self) -> None:
        connecte = self._connecte()
        self._voile.setVisible(not connecte)
        pret = connecte and not self._occupe
        self._b_actualiser.setEnabled(pret)
        lu = pret and self._lu and bool(self._etat.dossier)
        for bouton in (self._b_pause, self._b_versions, self._b_relancer, self._b_supprimer):
            bouton.setEnabled(lu)
        self._b_pause.setText(
            "Mettre en pause" if self._etat.recepteur == "running" else "Reprendre la réception")
        self._b_pause.setEnabled(lu and self._etat.recepteur != "absent")
        self._b_ecarter.setEnabled(lu and bool(self._futures))
        self._b_couper.setEnabled(lu and bool(self._etat.cles))
        self._b_retablir.setEnabled(lu and not self._etat.cles and bool(self._etat.cle_coupee))
        self._carte_versions.maj_boutons(pret and self._lu)

    def geste_en_cours(self) -> str:
        """Libellé du geste qu'une fermeture couperait (contre-relecture du lot 4,
        N2/N3) : le nettoyage peut durer une heure, et la fermeture coupe
        désormais la connexion au lieu d'attendre la fin de la commande."""
        titre = getattr(self, "_geste_libelle", "")
        return f"« {titre} » sur le coffre reçu" if titre else ""

    def _occuper(self, occupe: bool) -> None:
        self._occupe = occupe
        self._maj_boutons()

    def _evenement(self, titre: str, niveau: str) -> None:
        evenement = getattr(self._services, "evenement", None)
        if callable(evenement):
            evenement(SOURCE_HISTORIQUE, titre, niveau, "")

    def _preparer(self, cmd: str):
        return preparer_sudo(self, cmd, self._ssh)

    # --------------------------------------------------------------- lecture
    def refresh(self, explicite: bool = False) -> None:
        if not self._connecte() or self._occupe:
            return
        commande = rc.build_lire_cmd()
        if explicite:
            cmd, stdin = self._preparer(commande)
        else:
            cmd, stdin = sudo_si_disponible(commande, self._ssh)
        if cmd is None:
            if not self._lu:
                self._bandeau.afficher(
                    "info",
                    "Le coffre reçu appartient à root sur ce serveur : cliquez sur "
                    "« Actualiser » (mot de passe sudo demandé) pour le lire.",
                )
            return
        generation = self._generation
        self._ssh.run_async(cmd, lambda res: self._sur_lecture(res, generation),
                            input_data=stdin, resume="(lecture du coffre reçu)")

    def _sur_lecture(self, res, generation: int) -> None:
        if generation != self._generation:
            return
        if res.exit_code != 0:
            self._bandeau.afficher("probleme", "Lecture du coffre reçu impossible sur ce serveur.")
            return
        self._etat = rc.lire(res.stdout)
        self._lu = True
        self._futures = rc.versions_suspectes(self._etat.versions)
        self._rendre()
        self._maj_boutons()

    def _rendre(self) -> None:
        etat = self._etat
        if not etat.dossier:
            self._bandeau.afficher(
                "probleme",
                "Dossier du coffre introuvable : rejouez l'étape « Installer le nettoyage sur "
                "le second serveur » du parcours « Coffre hors-site ».",
            )
            return
        alertes = []
        texte, niveau = rc.phrase_recepteur(etat)
        self._t_recepteur.setText(f"{pastille(niveau)} {texte}")
        if niveau != "reussite":
            alertes.append(texte)
        self._t_place.setText(rc.phrase_place(etat))
        self._t_derniere.setText(rc.phrase_derniere_version(etat))

        texte_n, niveau_n = rc.phrase_nettoyage(etat)
        if etat.horaire is not None:
            texte_n += f" Chaque jour à {etat.horaire[0]:02d}h{etat.horaire[1]:02d}."
        self._t_nettoyage.setText(f"{pastille(niveau_n)} {texte_n}")
        if niveau_n == "probleme":
            alertes.append(texte_n)
        self._t_controle.setText(rc.phrase_controle(etat))
        lignes = list(etat.anomalies)
        if self._futures:
            lignes.append(f"{len(self._futures)} version(s) suspecte(s) (datées dans le "
                          "futur ou antidatées) dans la dernière liste lue : à écarter.")
        self._t_anomalies.setText("\n".join(f"⚠ {l}" for l in lignes))
        self._t_anomalies.setVisible(bool(lignes))

        texte_c, niveau_c = rc.phrase_cle(etat)
        self._t_cle.setText(f"{pastille(niveau_c)} {texte_c}")
        if niveau_c == "probleme":
            alertes.append(texte_c)
        alertes += self._carte_versions.rendre()
        if alertes:
            self._bandeau.afficher("probleme", alertes)
        elif self._note_geste:
            self._bandeau.afficher("info", self._note_geste)
        else:
            self._bandeau.masquer()

    # ------------------------------------------------------------- versions
    def _lire_versions(self) -> None:
        cmd, stdin = self._preparer(rc.build_lire_versions_cmd(self._etat.dossier))
        if cmd is None:
            return
        self._occuper(True)
        generation = self._generation
        self._ssh.run_async(cmd, lambda res: self._sur_versions(res, generation),
                            input_data=stdin, timeout=300,
                            resume="(lecture des versions du coffre reçu)")

    def _sur_versions(self, res, generation: int) -> None:
        self._occuper(False)
        if generation != self._generation:
            # Serveur changé (ou connexion perdue) pendant la lecture : ces
            # versions ne sont pas celles du serveur affiché.
            return
        if res.exit_code != 0:
            message = rc.message_geste_versions(res.exit_code, res.stdout)
            self._bandeau.afficher("probleme", f"Lecture des versions impossible : {message}")
            return
        versions = cr.lire_versions(res.stdout)
        self._etat.versions = versions
        self._futures = rc.versions_suspectes(versions)
        self._arbre.clear()
        for version in versions:
            self._arbre.addTopLevelItem(QTreeWidgetItem([
                cr.formater_date(version.date),
                cr.nom_affiche(version.element_id) or "?",
                ", ".join(version.chemins),
                version.court,
            ]))
        self._arbre.setVisible(bool(versions))
        self._rendre()
        self._maj_boutons()

    # ---------------------------------------------------------------- gestes
    def _lancer(self, titre: str, explication: str, commande: str, suite, resume: str,
                timeout: int = 120) -> None:
        """confirm_action → sudo → run_async → `suite(res)` puis relecture."""
        if not confirm_action(self, titre, explication, commande):
            return
        cmd, stdin = self._preparer(commande)
        if cmd is None:
            return
        self._occuper(True)
        self._geste_libelle = titre
        generation = self._generation

        def apres(res):
            self._occuper(False)
            self._geste_libelle = ""
            if generation != self._generation:
                # Serveur changé pendant le geste : son résultat ne concerne
                # pas la page affichée (la relecture du nouveau serveur suit
                # déjà le changement de connexion).
                return
            suite(res)
            self.refresh()

        self._ssh.run_async(cmd, apres, input_data=stdin, timeout=timeout, resume=resume)

    def _basculer_reception(self) -> None:
        if self._etat.recepteur == "running":
            def suite(res):
                if res.exit_code == 0:
                    self._evenement("Réception du coffre mise en pause", "info")
                else:
                    self._bandeau.afficher("probleme", "Le récepteur n'a pas pu être arrêté.")
            self._lancer(
                "Mettre la réception en pause",
                "Les envois du serveur principal échoueront (et l'alerteront) jusqu'à la "
                "reprise. Les versions déjà reçues restent.",
                rc.build_pause_cmd(), suite, "(pause de la réception du coffre)",
            )
        else:
            def suite(res):
                if res.exit_code == 0:
                    self._evenement("Réception du coffre reprise", "reussite")
                else:
                    self._bandeau.afficher("probleme", "Le récepteur n'a pas pu redémarrer.")
            self._lancer(
                "Reprendre la réception",
                "Le récepteur redémarre : le prochain envoi du serveur principal passera.",
                rc.build_reprise_cmd(), suite, "(reprise de la réception du coffre)",
            )

    def _relancer_nettoyage(self) -> None:
        def suite(res):
            message, niveau = rc.message_nettoyage(res.exit_code)
            if res.exit_code == 0:
                self._note_geste = ""
            self._evenement(message, niveau)
            if niveau != "reussite":
                self._bandeau.afficher(niveau, message)
        self._lancer(
            "Relancer le nettoyage",
            "Le nettoyage habituel tourne tout de suite : oubli des versions hors "
            "rétention puis libération de la place. Il se suspend s'il repère des "
            "versions suspectes. Peut durer plusieurs minutes.",
            rc.build_relancer_nettoyage_cmd(self._etat.dossier), suite,
            "(nettoyage du coffre reçu)", timeout=3600,
        )

    def _ecarter(self) -> None:
        if not self._futures:
            return
        commande = rc.build_ecarter_cmd(self._etat.dossier, [v.id for v in self._futures])

        def suite(res):
            if res.exit_code == 0:
                self._evenement(f"{len(self._futures)} version(s) suspecte(s) "
                                "écartée(s) du coffre reçu", "probleme")
                self._futures = []
                self._arbre.clear()
                self._arbre.setVisible(False)
                self._note_geste = (
                    "Versions écartées, liste des versions relue. Relancez le nettoyage pour "
                    "libérer leur place, puis vérifiez le serveur principal : une version "
                    "datée dans le futur ou antidatée ne vient pas d'un envoi normal."
                )
                self._bandeau.afficher("info", self._note_geste)
            else:
                message = rc.message_geste_versions(res.exit_code, res.stdout)
                self._bandeau.afficher("probleme", f"Versions non écartées : {message}")
        self._lancer(
            "Écarter les versions suspectes",
            rc.texte_ecarter(self._futures),
            commande, suite, "(versions suspectes écartées du coffre reçu)", timeout=600,
        )

    def _supprimer_application(self) -> None:
        """Lit d'abord ce qui est au coffre et ce qui est encore envoyé, puis
        fait choisir parmi les seules applications qui ne le sont plus."""
        cmd, stdin = self._preparer(rc.build_lire_applications_cmd(self._etat.dossier))
        if cmd is None:
            return
        self._occuper(True)
        generation = self._generation

        def apres(res):
            self._occuper(False)
            if generation != self._generation:
                return
            if res.exit_code != 0:
                message = rc.message_geste_versions(res.exit_code, res.stdout)
                self._bandeau.afficher("probleme", f"Aucune version supprimée : {message}")
                return
            self._choisir_application(*rc.lire_applications(res.stdout))

        self._ssh.run_async(cmd, apres, input_data=stdin, timeout=300,
                            resume="(lecture des applications du coffre reçu)")

    def _choisir_application(self, versions, envoyes) -> None:
        if envoyes is None:
            message = rc.message_geste_versions(rc.CODE_LISTE_ILLISIBLE)
            self._bandeau.afficher("probleme", f"Aucune version supprimée : {message}")
            return
        if not versions:
            # La liste vient elle-même d'une version du coffre : il y en a au
            # moins une, donc aucune version lue veut dire lecture ratée.
            self._bandeau.afficher(
                "probleme", "Aucune version supprimée : les versions du coffre n'ont pas pu "
                "être lues. Réessayez ; si cela continue, relancez le nettoyage et regardez "
                "son résultat.")
            return
        if rc.versions_futures(versions):
            # La « dernière » liste envoyée pourrait être l'une d'elles.
            self._bandeau.afficher(
                "probleme", "Aucune version supprimée : le coffre contient des versions datées "
                "dans le futur. Écartez-les d'abord (« Lire les versions maintenant », puis "
                "« Écarter les versions suspectes »).")
            return
        groupes = rc.applications_supprimables(versions, envoyes)
        if not groupes:
            self._bandeau.afficher(
                "info", "Rien à supprimer : toutes les applications du coffre sont encore "
                "envoyées. Pour en supprimer une, retirez-la sur la page « Coffre hors-site » "
                "du serveur principal, faites-y un envoi, puis revenez ici.")
            return
        libelles = {
            f"{ident} — {len(liste)} version(s), la dernière du {cr.formater_date(liste[0].date)}": ident
            for ident, liste in ((i, self._par_date(l)) for i, l in groupes.items())
        }
        choix, ok = QInputDialog.getItem(
            self, "Supprimer les versions d'une application",
            "Applications qui ne sont plus envoyées au coffre :", list(libelles), 0, False)
        if ok:
            ident = libelles[choix]
            self._confirmer_suppression(ident, self._par_date(groupes[ident]))

    @staticmethod
    def _par_date(versions) -> list[cr.Version]:
        return sorted(versions, key=lambda v: v.date.timestamp() if v.date else 0, reverse=True)

    def _confirmer_suppression(self, ident: str, versions) -> None:
        montrees = [f"  {cr.formater_date(v.date)}  {', '.join(v.chemins)}" for v in versions[:12]]
        if len(versions) > len(montrees):
            montrees.append(f"  et {len(versions) - len(montrees)} autre(s), plus ancienne(s)")
        commande = rc.build_supprimer_application_cmd(
            self._etat.dossier, ident, [v.id for v in versions])
        if not confirm_action(
            self, "Supprimer les versions d'une application",
            f"Supprime du coffre les {len(versions)} version(s) de « {ident} », y compris les "
            "états gardés avant une restauration :\n" + "\n".join(montrees)
            + "\n\nC'est définitif : aucun retour arrière, et cette application ne pourra plus "
            "être restaurée depuis le coffre. Les autres applications ne sont pas touchées. La "
            "place sera libérée au prochain nettoyage.",
            commande, danger=True,
        ):
            return
        saisie, ok = QInputDialog.getText(
            self, "Confirmation finale",
            f"Toutes les versions de « {ident} » vont disparaître du coffre.\n"
            f"Tapez le nom de l'application ({ident}) pour lancer :")
        if not ok or saisie.strip() != ident:
            self._bandeau.afficher("info", "Aucune version supprimée : le nom saisi ne correspond pas."
                                   if ok else "Aucune version supprimée.")
            return
        cmd, stdin = self._preparer(commande)
        if cmd is None:
            return
        self._occuper(True)
        generation = self._generation

        def apres(res):
            self._occuper(False)
            if generation != self._generation:
                return
            if res.exit_code == 0:
                self._evenement(f"Versions de « {ident} » supprimées du coffre reçu "
                                f"({len(versions)})", "info")
                self._arbre.clear()
                self._arbre.setVisible(False)
                self._note_geste = (f"Versions de « {ident} » supprimées du coffre. « Relancer le "
                                    "nettoyage » libère leur place tout de suite, sinon ce sera "
                                    "fait au prochain passage.")
                self._bandeau.afficher("info", self._note_geste)
            else:
                message = rc.message_geste_versions(res.exit_code, res.stdout)
                self._evenement(f"Versions de « {ident} » non supprimées du coffre reçu", "probleme")
                self._bandeau.afficher("probleme", f"Suppression non faite : {message}")
            self.refresh()

        self._ssh.run_async(cmd, apres, input_data=stdin, timeout=600,
                            resume="(suppression des versions d'une application du coffre reçu)")

    def _couper(self) -> None:
        def suite(res):
            if res.exit_code == 0:
                self._evenement("Clé du serveur principal coupée sur le coffre reçu", "probleme")
            else:
                self._bandeau.afficher("probleme", "La clé n'a pas pu être coupée.")
        self._lancer(
            "Couper la clé du serveur principal",
            "Plus aucun nouvel envoi ne sera accepté. Un envoi déjà en cours va jusqu'au "
            "bout : pour l'arrêter aussi, mettez la réception en pause. La clé est gardée "
            "sur ce serveur pour « Rétablir la clé ». Les versions déjà reçues restent "
            "intactes.",
            rc.build_couper_cmd(self._etat.dossier), suite, "(coupure de la clé du coffre)",
        )

    def _retablir(self) -> None:
        def suite(res):
            message, niveau = rc.message_retablir(res.exit_code)
            self._evenement(message, niveau)
            if niveau != "reussite":
                self._bandeau.afficher(niveau, message)
        self._lancer(
            "Rétablir la clé du serveur principal",
            f"La clé gardée ({cc.empreinte(self._etat.cle_coupee)}) sera de nouveau "
            "acceptée, sauf si une autre clé a été posée entre-temps.",
            rc.build_retablir_cmd(self._etat.dossier), suite, "(clé du coffre rétablie)",
        )


def get_page():
    """Descripteur de page (registre par importlib). Page visible seulement sur
    le serveur qui reçoit le coffre."""
    from ui.main_window import PageDef

    return PageDef("coffre_recu", "Coffre reçu", 43, CoffreRecuPage,
                   visible_si=rc.build_present_cmd())
