"""modules/coffre_versions_ui.py — mise à jour des programmes du coffre
hors-site (27/12/2026).

Deux cartes, une par côté du coffre :
- `CarteVersionsRecu`, page « Coffre reçu » (second serveur) : le récepteur
  rest-server et le restic du nettoyage ;
- `CarteVersionRestic`, page « Coffre hors-site » (principal) : le restic des
  envois, puis l'essai de liaison, seule preuve que le coffre reçoit encore.

Ni Dockge ni la page Mises à jour ne gèrent ces programmes : leur compose et
leurs scripts sont rangés dans le dossier du coffre. L'appli fixe leur
version ; elle ne propose que d'AVANCER vers la version qu'elle a vérifiée,
garde une copie de ce qu'elle remplace et sait y revenir. Commandes, gardes
et phrases : `core/coffre_mise_a_jour.py`. Jamais bloquant ; chaque geste
passe par `confirm_action` avec la commande exacte.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from common_styles import apply_button_style_to_widget
from core import coffre_installation as ci
from core import coffre_mise_a_jour as mj
from core import coffre_restic as cr
from ui.helpers import FlowLayout, carte, confirm_action, pastille, texte_carte


def _bouton(parent, texte: str, info: str, style: str = "secondary") -> QPushButton:
    bouton = QPushButton(texte, parent)
    bouton.setToolTip(info)
    apply_button_style_to_widget(bouton, style)
    return bouton


def _riche(texte: str = "", secondaire: bool = False):
    label = texte_carte(texte, secondaire=secondaire)
    label.setTextFormat(Qt.RichText)
    label.setOpenExternalLinks(True)
    return label


def _ligne_note(programme: str, version: str) -> str:
    note = mj.note_version(programme, version)
    return f"Ce qui change en {version} : {note}" if note else ""


class _Recherche:
    """« Chercher une version plus récente » : digest de `:latest`, puis son
    numéro (deux lectures, sans rien modifier). Pure information."""

    def __init__(self, page, label, bouton):
        self._page = page
        self._label = label
        self._bouton = bouton

    def lancer(self, nom: str, depot: str, validee: str, url: str) -> None:
        ssh = self._page._ssh
        generation = self._page._generation
        self._bouton.setEnabled(False)
        self._label.setText(f"Recherche de la dernière version de {nom}…")
        self._label.setVisible(True)

        def fin(publiee: str) -> None:
            self._bouton.setEnabled(True)
            if generation != self._page._generation:
                return
            texte, niveau = mj.phrase_recherche(nom, publiee, validee, url)
            self._label.setText(f"{pastille(niveau)} {texte}")

        def apres_digest(res):
            if res.exit_code != 0 or generation != self._page._generation:
                fin("")
                return
            ssh.run_async(mj.build_version_latest_cmd(depot, res.stdout),
                          lambda r: fin(mj.updates.parse_latest_version(r.stdout)
                                        if r.exit_code == 0 else ""),
                          timeout=60, resume=f"(dernière version publiée de {nom})")

        ssh.run_async(mj.build_digest_latest_cmd(depot), apres_digest, timeout=60,
                      resume=f"(dernière version publiée de {nom})")


# ============================================================================
#                 SECOND SERVEUR : RÉCEPTEUR ET NETTOYAGE
# ============================================================================
class CarteVersionsRecu:
    """Carte de la page « Coffre reçu ». `page` fournit `_etat` (avec
    `programmes`), `_lancer` (confirmation, sudo, relecture), `_evenement`,
    `_bandeau`, `_ssh` et `_generation`."""

    def __init__(self, page):
        self._page = page
        self.widget = carte("Versions du coffre")
        couche = self.widget.layout()
        couche.addWidget(texte_carte(
            "Le récepteur et le restic du nettoyage sont rangés dans le dossier du coffre, "
            "pas dans celui des piles : ni Dockge ni la page Mises à jour ne les gèrent. "
            "Leur version est fixée par l'appli, qui ne propose une nouvelle version qu'après "
            "avoir lu ses notes. Une copie de ce qui est remplacé est gardée pour pouvoir "
            "revenir en arrière. Rien n'est changé si un envoi ou un nettoyage tourne.",
            secondaire=True,
        ))
        self._t_recepteur = _riche()
        self._t_note_recepteur = texte_carte("", secondaire=True)
        self._t_nettoyage = _riche()
        self._t_note_nettoyage = texte_carte("", secondaire=True)
        self._t_ecart = _riche()
        # F7 : le même rappel après une mise à jour ou un retour en arrière.
        self._t_apres = texte_carte(
            "Après ce changement, faites « Vérifier la liaison » sur la page « Coffre "
            "hors-site » du serveur principal : c'est la seule preuve que les envois passent "
            "toujours et que le coffre refuse encore d'effacer.",
            secondaire=True,
        )
        self._t_recherche = _riche(secondaire=True)
        for widget in (self._t_recepteur, self._t_note_recepteur, self._t_nettoyage,
                       self._t_note_nettoyage, self._t_ecart, self._t_apres, self._t_recherche):
            couche.addWidget(widget)
        actions = FlowLayout()
        self._b_maj_recepteur = _bouton(
            self.widget, "Mettre à jour le récepteur",
            "Réécrit le compose du récepteur avec la version vérifiée par l'appli (copie de "
            "l'ancien gardée), le redémarre et vérifie qu'il tourne en ajout seulement. Ni le "
            "dépôt ni les mots de passe ne sont touchés.", "primary")
        self._b_maj_recepteur.clicked.connect(self._maj_recepteur)
        self._b_retour_recepteur = _bouton(
            self.widget, "Revenir à la version précédente du récepteur",
            "Remet le compose gardé avant la dernière mise à jour et redémarre le récepteur.")
        self._b_retour_recepteur.clicked.connect(self._retour_recepteur)
        self._b_maj_nettoyage = _bouton(
            self.widget, "Mettre à jour restic du nettoyage",
            "Télécharge la version de restic vérifiée par l'appli et l'écrit dans le script de "
            "nettoyage (copie de l'ancien gardée).", "primary")
        self._b_maj_nettoyage.clicked.connect(self._maj_nettoyage)
        self._b_retour_nettoyage = _bouton(
            self.widget, "Revenir à la version précédente de restic",
            "Remet dans le script de nettoyage la version de restic d'avant la dernière mise à jour.")
        self._b_retour_nettoyage.clicked.connect(self._retour_nettoyage)
        self._b_chercher = _bouton(
            self.widget, "Chercher une version plus récente",
            "Demande à Docker Hub la dernière version publiée de rest-server, pour information.")
        self._recherche = _Recherche(page, self._t_recherche, self._b_chercher)
        self._b_chercher.clicked.connect(lambda: self._recherche.lancer(
            "rest-server", mj.DEPOT_REST_SERVER, mj.VERSION_REST_SERVER, mj.URL_NOTES_REST_SERVER))
        for bouton in (self._b_maj_recepteur, self._b_retour_recepteur, self._b_maj_nettoyage,
                       self._b_retour_nettoyage, self._b_chercher):
            actions.addWidget(bouton)
        couche.addLayout(actions)
        self.vider()

    def _versions(self) -> mj.VersionsSecond:
        programmes = getattr(self._page._etat, "programmes", None)
        return programmes if isinstance(programmes, mj.VersionsSecond) else mj.VersionsSecond()

    def vider(self) -> None:
        for label in (self._t_note_recepteur, self._t_note_nettoyage, self._t_ecart,
                      self._t_apres, self._t_recherche):
            label.setVisible(False)
        self._t_recepteur.setText("")
        self._t_nettoyage.setText("")

    def rendre(self) -> list[str]:
        """Affiche les deux lignes ; renvoie les alertes pour le bandeau."""
        etat = self._page._etat
        v = self._versions()
        alertes = []
        texte, niveau = mj.phrase_recepteur(v, etat.recepteur == "running")
        self._t_recepteur.setText(f"{pastille(niveau)} {texte}")
        if niveau == "probleme" and not v.protections and v.recepteur:
            alertes.append(texte)
        note = _ligne_note("rest-server", mj.VERSION_REST_SERVER) if mj.recepteur_a_mettre_a_jour(v) else ""
        self._t_note_recepteur.setText(note)
        self._t_note_recepteur.setVisible(bool(note))
        texte, niveau = mj.phrase_nettoyage(v)
        self._t_nettoyage.setText(f"{pastille(niveau)} {texte}")
        note = _ligne_note("restic", cr.VERSION_RESTIC) if mj.nettoyage_a_mettre_a_jour(v) else ""
        self._t_note_nettoyage.setText(note)
        self._t_note_nettoyage.setVisible(bool(note))
        # Rien ne compare sinon les deux serveurs (chaque page ne voit que le
        # sien) : la liste des versions dit avec quel restic le principal envoie.
        texte, niveau = mj.phrase_ecart(
            v.nettoyage, mj.version_des_envois(getattr(etat, "versions", None)))
        self._t_ecart.setText(f"{pastille(niveau)} {texte}" if texte else "")
        self._t_ecart.setVisible(bool(texte))
        return alertes

    def maj_boutons(self, lu: bool) -> None:
        v = self._versions()
        dossier = bool(self._page._etat.dossier)
        visibles = {
            self._b_maj_recepteur: mj.recepteur_a_mettre_a_jour(v),
            self._b_retour_recepteur: mj.retour_recepteur_possible(v),
            self._b_maj_nettoyage: mj.nettoyage_a_mettre_a_jour(v),
            self._b_retour_nettoyage: mj.retour_nettoyage_possible(v),
        }
        for bouton, visible in visibles.items():
            bouton.setVisible(lu and dossier and visible)
            bouton.setEnabled(lu and dossier)
        self._b_chercher.setEnabled(lu)

    # ---------------------------------------------------------------- gestes
    def _suite(self, titre_ok: str, titre_ko: str, retour: bool = False):
        page = self._page

        def suite(res):
            message, niveau = mj.message_geste(res.exit_code, res.stdout, retour=retour)
            page._evenement(titre_ok if niveau == "reussite" else titre_ko,
                            "reussite" if niveau == "reussite" else "probleme")
            if niveau == "reussite":
                self._t_apres.setVisible(True)
                page._note_geste = f"{message} {self._t_apres.text()}"
                page._bandeau.afficher("info", page._note_geste)
            else:
                page._bandeau.afficher(niveau, message)
        return suite

    def _maj_recepteur(self) -> None:
        etat, v = self._page._etat, self._versions()
        try:
            commande = mj.build_maj_recepteur_cmd(etat.dossier)
        except ValueError as exc:
            self._page._bandeau.afficher("probleme", str(exc))
            return
        note = mj.note_version("rest-server", mj.VERSION_REST_SERVER)
        self._page._lancer(
            "Mettre à jour le récepteur du coffre",
            f"Le récepteur passe de {v.recepteur or 'version inconnue'} à "
            f"{mj.VERSION_REST_SERVER}. " + (f"{note}\n\n" if note else "\n\n")
            + "Le compose actuel est gardé à côté (compose.yaml.precedent), puis réécrit par "
            "l'appli : toute modification faite à la main dans ce fichier sera remplacée. Le "
            "récepteur redémarre (quelques secondes sans réception, et il repart même s'il était "
            "en pause), puis l'appli vérifie qu'il "
            "tourne avec la bonne version, en ajout seulement et avec dépôts privés ; sinon elle "
            "remet l'ancien compose tout de suite. Le dépôt, ses versions, le compte du "
            "récepteur et les mots de passe ne sont pas touchés. Refusé si un envoi ou un "
            "nettoyage est en cours.",
            commande,
            self._suite(f"Récepteur du coffre mis à jour en {mj.VERSION_REST_SERVER}",
                        "Mise à jour du récepteur du coffre non faite"),
            "(mise à jour du récepteur du coffre)", timeout=900,
        )

    def _commande(self, fabrique):
        """Commande fabriquée pour le dossier lu, ou None (bandeau) si le
        dossier est refusé par la validation."""
        try:
            return fabrique(self._page._etat.dossier)
        except ValueError as exc:
            self._page._bandeau.afficher("probleme", str(exc))
            return None

    def _retour_recepteur(self) -> None:
        v = self._versions()
        commande = self._commande(mj.build_retour_recepteur_cmd)
        if commande is None:
            return
        self._page._lancer(
            "Revenir à la version précédente du récepteur",
            f"Le compose gardé avant la dernière mise à jour ({v.precedent_recepteur}) est remis "
            f"à la place de l'actuel ({v.recepteur}), puis le récepteur redémarre et est vérifié "
            "(en marche, ajout seulement, dépôts privés). Le dépôt et les mots de passe ne sont "
            "pas touchés. La carte proposera de nouveau la mise à jour : c'est normal.",
            commande,
            self._suite(f"Récepteur du coffre remis en {v.precedent_recepteur}",
                        "Retour du récepteur du coffre non fait", retour=True),
            "(retour du récepteur du coffre à la version précédente)", timeout=900,
        )

    def _maj_nettoyage(self) -> None:
        v = self._versions()
        commande = self._commande(mj.build_maj_nettoyage_cmd)
        if commande is None:
            return
        note = mj.note_version("restic", cr.VERSION_RESTIC)
        self._page._lancer(
            "Mettre à jour restic du nettoyage",
            f"Le nettoyage de ce serveur passe de restic {v.nettoyage or '?'} à "
            f"{cr.VERSION_RESTIC}. " + (f"{note}\n\n" if note else "\n\n")
            + "L'image est d'abord téléchargée et sa version vérifiée ; puis le script de "
            "nettoyage est gardé à côté (nettoyage.sh.precedent) et seule la version de restic "
            "y change. Faites aussi la mise à jour de restic sur le serveur principal (page "
            "« Coffre hors-site ») le même jour. Refusé si le nettoyage tourne.",
            commande,
            self._suite(f"restic du nettoyage du coffre mis à jour en {cr.VERSION_RESTIC}",
                        "Mise à jour de restic du nettoyage non faite"),
            "(mise à jour de restic du nettoyage du coffre)", timeout=900,
        )

    def _retour_nettoyage(self) -> None:
        v = self._versions()
        commande = self._commande(mj.build_retour_nettoyage_cmd)
        if commande is None:
            return
        self._page._lancer(
            "Revenir à la version précédente de restic",
            f"Le script de nettoyage reprend restic {v.precedent_nettoyage} au lieu de "
            f"{v.nettoyage}. Le reste du script (rétention, horaires) ne change pas.",
            commande,
            self._suite(f"restic du nettoyage du coffre remis en {v.precedent_nettoyage}",
                        "Retour de restic du nettoyage non fait", retour=True),
            "(retour de restic du nettoyage à la version précédente)", timeout=900,
        )


# ============================================================================
#                      SERVEUR PRINCIPAL : RESTIC DES ENVOIS
# ============================================================================
class CarteVersionRestic:
    """Carte de la page « Coffre hors-site ». `page` fournit `_etat`
    (`EtatCoffre`), `_ssh`, `_generation`, `_occuper`, `_noter`,
    `_evenement` et `refresh`."""

    def __init__(self, page):
        self._page = page
        # Libellé de la mise à jour en cours, lu par `CoffrePage.geste_en_cours` :
        # ses étapes 2 et 3 (envoi de nuit, essai) sont menées depuis ce PC, une
        # fermeture les couperait.
        self.geste = ""
        self.widget = carte("Version de restic")
        couche = self.widget.layout()
        couche.addWidget(texte_carte(
            "restic envoie vos applications au coffre. Sa version est fixée par l'appli, qui ne "
            "propose une nouvelle version qu'après avoir lu ses notes ; l'ancien programme est "
            "gardé pour pouvoir revenir en arrière. Mettez à jour aussi le nettoyage du second "
            "serveur (page « Coffre reçu »), le même jour, en dehors des heures d'envoi.",
            secondaire=True,
        ))
        self._t_etat = _riche()
        self._t_note = texte_carte("", secondaire=True)
        self._t_recherche = _riche(secondaire=True)
        for widget in (self._t_etat, self._t_note, self._t_recherche):
            couche.addWidget(widget)
        actions = FlowLayout()
        self._b_maj = _bouton(
            self.widget, "Mettre à jour restic",
            "Télécharge et vérifie la version de restic retenue par l'appli, régénère l'envoi de "
            "nuit, puis vérifie la liaison avec le coffre.", "primary")
        self._b_maj.clicked.connect(self._maj)
        self._b_retour = _bouton(
            self.widget, "Revenir à la version précédente",
            "Remet le programme restic gardé avant la dernière mise à jour.")
        self._b_retour.clicked.connect(self._retour)
        self._b_liaison = _bouton(
            self.widget, "Vérifier la liaison",
            "Envoie une petite version d'essai, vérifie qu'elle arrive et que le second serveur "
            "refuse de l'effacer. À faire après une mise à jour d'un côté ou de l'autre.")
        self._b_liaison.clicked.connect(self._verifier_liaison)
        self._b_chercher = _bouton(
            self.widget, "Chercher une version plus récente",
            "Demande à Docker Hub la dernière version publiée de restic, pour information.")
        self._recherche = _Recherche(page, self._t_recherche, self._b_chercher)
        self._b_chercher.clicked.connect(lambda: self._recherche.lancer(
            "restic", mj.DEPOT_RESTIC, cr.VERSION_RESTIC, mj.URL_NOTES_RESTIC))
        for bouton in (self._b_maj, self._b_retour, self._b_liaison, self._b_chercher):
            actions.addWidget(bouton)
        couche.addLayout(actions)
        self._t_note.setVisible(False)
        self._t_recherche.setVisible(False)

    def vider(self) -> None:
        self._t_etat.setText("")
        self._t_note.setVisible(False)
        self._t_recherche.setVisible(False)

    def rendre(self) -> None:
        etat = self._page._etat
        texte, niveau = mj.phrase_principal(etat.restic, etat.envoi_installe)
        self._t_etat.setText(f"{pastille(niveau)} {texte}")
        a_faire = mj.principal_a_mettre_a_jour(etat.restic, etat.envoi_installe)
        note = _ligne_note("restic", cr.VERSION_RESTIC) if a_faire else ""
        self._t_note.setText(note)
        self._t_note.setVisible(bool(note))

    def maj_boutons(self, pret: bool) -> None:
        etat = self._page._etat
        libre = pret and not etat.occupe and etat.reglages is not None
        self._b_maj.setVisible(mj.principal_a_mettre_a_jour(etat.restic, etat.envoi_installe))
        self._b_retour.setVisible(mj.retour_principal_possible(etat.restic))
        for bouton in (self._b_maj, self._b_retour, self._b_liaison):
            bouton.setEnabled(libre)
        self._b_chercher.setEnabled(pret)

    # ---------------------------------------------------------------- gestes
    def _fin(self, niveau: str, message: str, titre: str) -> None:
        page = self._page
        self.geste = ""
        page._occuper(False)
        page._noter(niveau, message)
        page._evenement(titre, niveau)
        page.refresh()

    def _maj(self) -> None:
        page = self._page
        etat = page._etat
        reglages = etat.reglages
        if reglages is None:
            page._noter("probleme", "Réglages du coffre introuvables : rejouez le parcours « Coffre hors-site ».")
            return
        commande = mj.build_maj_principal_cmd()
        note = mj.note_version("restic", cr.VERSION_RESTIC)
        if not confirm_action(
            page, "Mettre à jour restic",
            f"restic passe de {etat.restic.binaire or '?'} à {cr.VERSION_RESTIC} sur ce serveur. "
            + (f"{note}\n\n" if note else "\n\n")
            + "Le conteneur de restic est téléchargé d'abord : s'il manque, rien ne change. Si "
            "le programme n'est pas déjà à cette version, l'actuel est gardé à côté "
            "(bin/restic.precedent) et le nouveau est "
            "téléchargé depuis la page officielle de restic et comparé à son empreinte publiée : "
            "au moindre écart, l'ancien reste en place. Le conteneur de restic est téléchargé à "
            "la même version, puis l'envoi de nuit est régénéré pour l'utiliser. Enfin, une "
            "petite version d'essai est envoyée au coffre pour vérifier la liaison. Le dépôt et "
            "ses mots de passe ne sont pas touchés. Refusé si un envoi, une lecture ou un "
            "rapatriement est en cours.",
            f"{commande}\n# puis : script de nuit régénéré (crontab : bloc du coffre seulement)\n"
            f"# puis : {ci.build_test_liaison_cmd(reglages.cible)}",
        ):
            return
        page._occuper(True)
        self.geste = "Mise à jour de restic du coffre (envoi de nuit et essai de liaison à suivre)"
        generation = page._generation
        titre_ko = "Mise à jour de restic du coffre non faite"

        def perime():
            # Serveur changé en route : la suite ne concerne plus ce serveur.
            # Relancer la mise à jour la termine sans toucher au binaire.
            self.geste = ""
            page._occuper(False)

        def apres_maj(res):
            if generation != page._generation:
                perime()
                return
            message, niveau = mj.message_geste(res.exit_code, res.stdout)
            if niveau != "reussite":
                self._fin(niveau, message, titre_ko)
                return
            ci.installer_envoi(page._ssh, reglages, apres_envoi)

        def apres_envoi(reussi, message):
            if generation != page._generation:
                perime()
                return
            if not reussi:
                self._fin("probleme", (
                    f"restic {cr.VERSION_RESTIC} est installé, mais l'envoi de nuit n'a pas pu "
                    f"être régénéré ({message}) : cliquez sur « Enregistrer et réinstaller "
                    "l'envoi » dans la carte Réglages."), titre_ko)
                return
            page._ssh.run_async(ci.build_test_liaison_cmd(reglages.cible), apres_essai,
                                timeout=300, resume="(vérification de la liaison avec le coffre)")

        def apres_essai(res):
            if generation != page._generation:
                perime()
                return
            essai = ci.lire_test_liaison(res.exit_code, res.stdout)
            if essai.reussi:
                self._fin("reussite", f"restic mis à jour en {cr.VERSION_RESTIC}. {essai.message}",
                          f"restic du coffre mis à jour en {cr.VERSION_RESTIC}")
            else:
                self._fin("probleme", (
                    f"restic est mis à jour en {cr.VERSION_RESTIC}, mais la vérification de la "
                    f"liaison a échoué : {essai.message} Vous pouvez revenir à la version "
                    "précédente depuis cette carte."), "Liaison avec le coffre en échec après "
                    "la mise à jour de restic")

        page._ssh.run_async(commande, apres_maj, timeout=900,
                            resume="(mise à jour de restic du coffre)")

    def _retour(self) -> None:
        page = self._page
        v = page._etat.restic
        commande = mj.build_retour_principal_cmd()
        if not confirm_action(
            page, "Revenir à la version précédente de restic",
            f"Le programme restic gardé ({v.precedent}) remplace l'actuel ({v.binaire}), et "
            "l'envoi de nuit reprend le conteneur de la même version. Le dépôt et les mots de "
            "passe ne sont pas touchés. Faites ensuite « Vérifier la liaison ».\n\n"
            f"Attention : « Enregistrer et réinstaller l'envoi » (carte Réglages) remet le "
            f"conteneur en {cr.VERSION_RESTIC}, la version de l'appli, alors que le programme "
            f"restera en {v.precedent} ; la carte proposera alors de nouveau la mise à jour.",
            commande,
        ):
            return
        page._occuper(True)

        def apres(res):
            message, niveau = mj.message_geste(res.exit_code, res.stdout, retour=True)
            self._fin(niveau, message, f"restic du coffre remis en {v.precedent}"
                      if niveau == "reussite" else "Retour de restic du coffre non fait")

        page._ssh.run_async(commande, apres, timeout=600,
                            resume="(retour de restic du coffre à la version précédente)")

    def _verifier_liaison(self) -> None:
        page = self._page
        reglages = page._etat.reglages
        if reglages is None:
            return
        commande = ci.build_test_liaison_cmd(reglages.cible)
        if not confirm_action(
            page, "Vérifier la liaison avec le coffre",
            "Une petite version d'essai (la date du jour) est envoyée au coffre, relue, puis "
            "l'appli demande de l'effacer : le second serveur doit refuser. Cette version "
            "d'essai vieillit ensuite comme les autres. Évitez de répéter l'essai des dizaines "
            "de fois.",
            commande,
        ):
            return
        page._occuper(True)

        def apres(res):
            essai = ci.lire_test_liaison(res.exit_code, res.stdout)
            if res.exit_code == cr.CODE_DEJA_EN_COURS:
                self._fin("info", "Le coffre est occupé (envoi ou rapatriement en cours) : "
                          "réessayez quand ce sera terminé.", "Vérification de la liaison reportée")
                return
            self._fin("reussite" if essai.reussi else "probleme", essai.message,
                      "Liaison avec le coffre vérifiée" if essai.reussi
                      else "Liaison avec le coffre en échec")

        page._ssh.run_async(commande, apres, timeout=300,
                            resume="(vérification de la liaison avec le coffre)")
