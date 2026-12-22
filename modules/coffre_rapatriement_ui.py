"""modules/coffre_rapatriement_ui.py — geste « Rapatrier cette version » de la
page « Coffre hors-site ».

Rapatrier n'est PAS restaurer : le geste lit une version du coffre par le
tunnel et en fait un fichier `.gsbackup` dans `<destination de sauvegarde>/
coffre-rapatrie/`. La restauration se fait ensuite sur la page
Restauration (règle du projet : une restauration ne part que de là, avec ses
gardes). Rien n'est écrit ni effacé dans le dépôt du coffre.

Toute la logique (choix des versions, script, codes) est dans
`core/coffre_rapatriement.py`, testé sans Qt ; ici seulement l'enchaînement
des commandes, sans jamais bloquer l'interface :

  1. le disque de sauvegarde est bien monté (même garde que la page
     Restauration, sinon on écrirait sur le disque système) ;
  2. le manifeste, puis le script, sont déposés sur le principal (stdin) ;
  3. le script est lancé DÉTACHÉ (survit à la fermeture de l'application) et
     son journal est suivi en direct.
"""
from __future__ import annotations

from PySide6.QtWidgets import QMessageBox

from core import coffre_rapatriement as rap
from core import coffre_restic as cr
from core.backup_storage import destination_sauvegarde
from modules import coffre_liste
from ui.helpers import confirm_action


class ActionRapatriement:
    def __init__(self, page):
        self._page = page

    # ------------------------------------------------------------ préparation
    def preparer(self, envoi, accepter_ecart: bool = False):
        """(plan, élément, erreurs) pour la ligne choisie dans la liste. Un
        envoi complet se suffit : on prend exactement ce que la ligne annonce.
        Sinon, on cherche ce qui manque dans les envois voisins."""
        version = envoi.choisie
        page = self._page
        element = next((e for e in page._etat.elements if e.id == version.element_id), None)
        if element is None:
            return None, None, [
                "Cette application n'est plus dans « Ce que le coffre envoie » : son conteneur "
                "et sa base sont inconnus. Choisissez d'abord, parmi les versions, une ligne "
                f"« {cr.LIBELLE_LISTE} » et rapatriez-la : l'application reviendra dans la "
                "liste. S'il n'y en a pas, ajoutez-la à la main avec exactement le même nom "
                "qu'avant."
            ]
        destination = destination_sauvegarde(page._services.config)
        plan, erreurs = rap.construire_plan(
            list(envoi.versions) if envoi.complet else page._versions_lues, version, element, destination.dir, accepter_ecart)
        return plan, element, erreurs

    def lancer(self, envoi) -> None:
        page = self._page
        version = envoi.choisie
        reglages = page._etat.reglages
        if reglages is None:
            page._bandeau.afficher(
                "probleme", "Réglages du coffre introuvables : rejouez le parcours « Coffre hors-site ».")
            return
        if version.element_id == cr.ELEMENT_LISTE:
            self._remettre_liste(version, reglages)
            return
        plan, element, erreurs = self.preparer(envoi)
        if plan is None:
            # Seul l'écart de date bloque (premier envoi très long) ? Choix
            # explicite, dates affichées, « Non » par défaut.
            plan = self.preparer(envoi, accepter_ecart=True)[0]
            if plan is not None and not self._accepte_ecart(plan, erreurs):
                return
        if plan is None:
            page._bandeau.afficher("probleme", " ".join(erreurs))
            return
        script = rap.generer_script_rapatriement(reglages.cible, plan)
        manifeste = rap.manifeste_du_plan(plan)
        destination = destination_sauvegarde(page._services.config)
        lancement = rap.build_lancer_cmd()
        description = (
            f"Lit dans le coffre, pour « {element.libelle} » : {rap.contenu_du_plan(plan)}. "
            f"Le tout forme un seul fichier : {plan.paquet}.\n\n"
        )
        rappel = rap.rappel_bases(element)
        if rappel:
            description += rappel + "\n\n"
        if plan.pile_version is not None:
            description += (
                "Attention : le .env contient des mots de passe. Chiffrés dans le coffre, ils "
                "seront en clair dans ce fichier, sur le disque de sauvegarde (lisible "
                "par votre seul compte). Supprimez cette version rapatriée (même page, plus bas) une "
                "fois la restauration vérifiée.\n\n"
            )
        description += (
            "Rien n'est restauré ni modifié sur l'application, et rien n'est écrit dans le "
            "coffre. Ensuite, la version apparaît dans la liste de la page Restauration. La lecture tourne "
            "sur le serveur, indépendamment de l'application : vous pouvez la fermer, "
            "le résultat s'affichera ici."
        )
        apercu = (
            f"# 1. manifeste puis script déposés sur le principal (stdin)\n"
            f"{rap.build_ecrire_manifeste_cmd()}\n{rap.build_ecrire_script_cmd()}\n"
            f"# contenu du script :\n{script}\n# 2. lancement :\n{lancement}"
        )
        if not confirm_action(page, "Rapatrier une version du coffre", description, apercu):
            return
        page._occuper(True)
        page._console.clear()
        page._console.setVisible(True)
        page._console.append_line("== Rapatriement depuis le coffre ==")
        page._avancement.activite("Préparation : ouverture du tunnel et calcul de la taille")
        if destination.check_cmd:
            page._ssh.run_async(
                destination.check_cmd,
                lambda res: self._apres_controle_disque(res, script, manifeste, lancement, plan),
                resume="(contrôle du disque de sauvegarde)",
            )
        else:
            self._deposer(script, manifeste, lancement, plan)

    def _accepte_ecart(self, plan, erreurs) -> bool:
        reponse = QMessageBox.question(
            self._page, "Versions de dates différentes",
            " ".join(erreurs) + f"\n\nLa sauvegarde contiendrait : {rap.contenu_du_plan(plan)}.\n\n"
            "Dossiers et base seraient d'époques différentes : l'application restaurée "
            "pourrait être incohérente (fichiers inconnus de la base, ou l'inverse). "
            "Rapatrier quand même ?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        return reponse == QMessageBox.Yes

    # ------------------------------------------------- liste des applications
    def _remettre_liste(self, version, reglages) -> None:
        """Ligne « Liste des applications du coffre » : pas de paquet, les
        applications manquantes reviennent dans « Ce que le coffre envoie »
        (confirmation et écriture : celles de tout changement de la liste)."""
        page = self._page
        if page._etat.erreurs_elements:
            page._noter(
                "probleme", "La liste actuelle n'est pas lisible en entier : elle n'a pas été modifiée.")
            return
        page._occuper(True)
        generation = page._generation

        def suite(complete, ajoutes, erreur):
            page._occuper(False)
            if generation != page._generation:
                return   # réponse d'une connexion précédente
            if erreur:
                page._noter("probleme", erreur)
            elif not ajoutes:
                page._noter("info", "Toutes les applications de cette liste sont déjà là.")
            else:
                page._enregistrer_elements(
                    complete, f"Applications retrouvées dans le coffre : {coffre_liste.noms(ajoutes)}")

        coffre_liste.relire_liste(page._ssh, reglages, page._etat.elements, suite, version.id)

    # ------------------------------------------------------------ enchaînement
    def _apres_controle_disque(self, res, script, manifeste, lancement, plan) -> None:
        if res.exit_code != 0:
            self._abandonner(
                "Le disque de sauvegarde n'est pas monté : rien n'a été écrit. "
                "Ouvrez-le depuis la page Sauvegardes, puis réessayez."
            )
            return
        self._deposer(script, manifeste, lancement, plan)

    def _deposer(self, script, manifeste, lancement, plan) -> None:
        page = self._page

        def apres_manifeste(res):
            if res.exit_code != 0:
                self._abandonner("Écriture impossible sur le serveur principal : rien n'a changé.")
                return
            page._ssh.run_async(rap.build_ecrire_script_cmd(),
                                lambda r: apres_script(r), input_data=script,
                                resume="(dépôt du script de rapatriement)")

        def apres_script(res):
            if res.exit_code != 0:
                self._abandonner("Écriture impossible sur le serveur principal : rien n'a changé.")
                return
            page._flux = page._ssh.stream(lancement)
            # Les mesures vont à la barre, le reste à la console.
            page._flux.line_received.connect(
                lambda l: page._avancement.ligne(l) or page._console.append_line(l))
            page._flux.finished.connect(lambda code: self._fin(code, plan))

        page._ssh.run_async(rap.build_ecrire_manifeste_cmd(), apres_manifeste,
                            input_data=manifeste, resume="(dépôt du manifeste du paquet)")

    def _abandonner(self, message: str) -> None:
        page = self._page
        page._occuper(False)
        page._avancement.arreter()
        page._console.append_line(message)
        page._noter("probleme", message)

    def _fin(self, code: int, plan) -> None:
        page = self._page
        page._flux = None
        page._avancement.arreter()
        page._occuper(False)
        message, niveau = rap.message_fin_rapatriement(code)
        page._console.append_line(message)
        if code >= 0:
            # Suivi arrêté (-1) : le rapatriement n'est pas fini, rien à consigner.
            page._noter(niveau, message)
            page._evenement(f"Rapatriement de « {plan.element.libelle} »", niveau, message)
        page.refresh()
