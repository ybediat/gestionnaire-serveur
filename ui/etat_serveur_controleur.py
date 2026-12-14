"""ui/etat_serveur_controleur.py — synchronise l'état rangé sur le serveur.

Logique de décision et format : `core/etat_serveur.py`. Ici, uniquement le
déroulé, sans jamais bloquer l'interface :

1. à chaque connexion : lecture du fichier d'état + présence de la clé d'envoi
   hors-site (une seule commande, sans sudo) ;
2. le serveur l'emporte : ses valeurs (contrôlées) remplacent la copie locale du
   profil ; si quelque chose a changé, les pages ouvertes se rafraîchissent ;
3. toute écriture locale d'un réglage ou d'un fichier rangé sur le serveur
   est renvoyée, regroupée (`DELAI_ENVOI_MS`), avec contrôle de révision.

Aucune écriture n'a lieu tant que la lecture de la connexion en cours n'a pas
abouti : une erreur réseau ne doit jamais faire écraser l'état du serveur par
une copie locale périmée.
"""
from __future__ import annotations

import os
from datetime import datetime

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QMessageBox

from core import etat_serveur as es
from core.journal import journal
from core.backup_distant import chemin_cle_distante
from core.fichiers_proteges import abonner_ecriture, ecrire_json, lire_json

try:  # fuseau de l'appli pour l'horodatage écrit dans le fichier
    from zoneinfo import ZoneInfo
    _FUSEAU = ZoneInfo("Europe/Paris")
except Exception:  # noqa: BLE001 - base de fuseaux absente : heure locale
    _FUSEAU = None

DELAI_ENVOI_MS = 1500


class EtatServeurControleur(QObject):
    """Possédé par la fenêtre principale (comme le contrôleur de redémarrage)."""

    # Posté depuis n'importe quel thread par l'abonné de `ecrire_json`.
    _ecriture_locale = Signal(str)

    def __init__(self, config, ssh, parent_widget, evenement, rafraichir_pages):
        super().__init__(parent_widget)
        self._config = config
        self._ssh = ssh
        self._parent = parent_widget
        self._evenement = evenement
        self._rafraichir_pages = rafraichir_pages
        # Une génération par connexion : une réponse d'une ancienne connexion
        # (ou d'un autre profil) est ignorée.
        self._generation = 0
        self._pret = False
        self._profil_id = ""
        self._revision = 0
        self._id_serveur = ""
        self._dernier: es.Instantane | None = None
        self._inconnus = es.Instantane()
        self._ecriture_en_cours = False
        self._a_repousser = False
        self._echec_signale = False
        self._conflit_vu = False
        self._minuterie = QTimer(self)
        self._minuterie.setSingleShot(True)
        self._minuterie.setInterval(DELAI_ENVOI_MS)
        self._minuterie.timeout.connect(self._pousser)
        self._ecriture_locale.connect(self._sur_ecriture_locale)
        abonner_ecriture(self._ecriture_locale.emit)
        ssh.state_changed.connect(self._sur_etat_ssh)

    # ------------------------------------------------------------ outils
    def _chemin_fichier(self, nom: str) -> str:
        return os.path.join(self._config.chemin_donnees_profil(), es.FICHIERS_SERVEUR[nom])

    def _lire_fichier(self, nom: str):
        try:
            return lire_json(self._chemin_fichier(nom))
        except Exception:  # noqa: BLE001 - fichier illisible = absent
            return None

    def _instantane_local(self) -> es.Instantane:
        return es.instantane_local(self._config, self._lire_fichier)

    def _toujours_valable(self, generation: int) -> bool:
        return (generation == self._generation
                and self._config.profil_actif_id() == self._profil_id
                and self._ssh.is_connected())

    # ----------------------------------------------------------- lecture
    def _sur_etat_ssh(self, etat: str) -> None:
        self._generation += 1
        self._pret = False
        self._minuterie.stop()
        self._ecriture_en_cours = False
        self._a_repousser = False
        if etat == "connecté":
            self._echec_signale = False
            self._conflit_vu = False
            self._lire()

    def _lire(self) -> None:
        self._pret = False
        self._profil_id = self._config.profil_actif_id()
        generation = self._generation
        cmd = es.build_lire_cmd(chemin_cle_distante(self._config))
        self._ssh.run_async(cmd, lambda res, g=generation: self._apres_lecture(res, g),
                            timeout=30)

    def _apres_lecture(self, res, generation: int) -> None:
        if not self._toujours_valable(generation):
            return
        lecture = es.analyser_lecture(res.stdout) if res.exit_code == 0 else None
        if lecture is None:
            # Rien n'est décidé : surtout pas « fichier absent ».
            self._signaler_echec("État du serveur non relu",
                                 "Les réglages de ce PC sont utilisés ; rien n'est "
                                 "envoyé au serveur avant la prochaine connexion.")
            return
        action = es.decider(lecture, self._config.get("id_serveur"))
        pages_a_refaire = False
        if action == es.ACTION_ILLISIBLE:
            self._evenement(
                "accueil", "Fichier d'état du serveur illisible", "probleme",
                "Il n'est pas écrasé : corrigez-le ou supprimez-le sur le serveur "
                f"(~/{es.DOSSIER_SERVEUR}/{es.FICHIER_SERVEUR}). Les réglages de "
                "ce PC sont utilisés en attendant.",
            )
            pages_a_refaire = self._deduire(lecture)
            if pages_a_refaire:
                self._rafraichir_pages()
            return  # _pret reste faux : on n'écrit rien
        if action == es.ACTION_ADOPTER:
            pages_a_refaire = self._adopter(lecture.contenu)
        else:
            if action == es.ACTION_DEMANDER:
                repartir = self._demander_serveur_recree()
                if not self._toujours_valable(generation):
                    return
                if repartir:
                    pages_a_refaire = self._repartir_de_zero()
            # Premier enregistrement (ou ré-enregistrement) : nouvel identifiant,
            # le profil local sera recopié sur le serveur.
            self._id_serveur = es.nouvel_identifiant()
            self._revision = 0
            self._dernier = None
            self._inconnus = es.Instantane()
        pages_a_refaire = self._deduire(lecture) or pages_a_refaire
        self._pret = True
        if pages_a_refaire:
            self._rafraichir_pages()
        self._planifier(immediat=True)

    def _adopter(self, contenu: dict) -> bool:
        """Le serveur l'emporte. Retourne True si la copie locale a changé."""
        reglages, refusees = es.valider_reglages(contenu.get("reglages"))
        fichiers, refuses = es.valider_fichiers(contenu.get("fichiers"))
        if refusees or refuses:
            journal.err("État du serveur : valeurs ignorées (contrôle refusé) : "
                        + ", ".join(refusees + refuses))
            self._evenement(
                "accueil", "Réglages du serveur en partie ignorés", "probleme",
                f"{len(refusees) + len(refuses)} valeur(s) du fichier d'état n'ont "
                "pas passé le contrôle : celles de ce PC les remplacent.",
            )
        cible = es.fusionner(self._instantane_local(), reglages, fichiers)
        id_lu = es.identifiant(contenu)
        id_local = str(self._config.get("id_serveur") or "")
        self._id_serveur = id_lu or es.nouvel_identifiant()
        self._revision = es.revision(contenu)
        # Ce que porte le serveur, tel quel : s'il manque une clé ou si une
        # valeur a été refusée, l'instantané local diffère et sera renvoyé.
        brut_reglages = contenu.get("reglages")
        brut_reglages = brut_reglages if isinstance(brut_reglages, dict) else {}
        brut_fichiers = contenu.get("fichiers")
        brut_fichiers = brut_fichiers if isinstance(brut_fichiers, dict) else {}
        self._dernier = es.Instantane(
            {k: v for k, v in brut_reglages.items() if k in es.CLES_SERVEUR},
            {k: v for k, v in brut_fichiers.items() if k in es.FICHIERS_SERVEUR},
        )
        # Clés inconnues (écrites par une version plus récente) : gardées telles
        # quelles à la prochaine écriture, jamais effacées.
        self._inconnus = es.Instantane(
            {k: v for k, v in brut_reglages.items() if k not in es.CLES_SERVEUR},
            {k: v for k, v in brut_fichiers.items() if k not in es.FICHIERS_SERVEUR},
        )
        change = self._appliquer(cible)
        if id_lu and id_lu != id_local:
            # Identifiant connu par le fichier : on le retient (sans relancer de page).
            self._config.set("id_serveur", id_lu)
            if id_local:
                self._evenement("accueil", "Réglages du serveur relus depuis le serveur",
                                "info", "Ils avaient été enregistrés depuis un autre "
                                "PC ou une autre installation.")
        if change:
            journal.info("État du serveur : réglages mis à jour depuis le serveur.")
        return change

    def _appliquer(self, cible: es.Instantane) -> bool:
        changement = False
        valeurs = {cle: valeur for cle, valeur in cible.reglages.items()
                   if self._config.get(cle) != valeur}
        if valeurs:
            self._config.regler_profil(self._profil_id, valeurs)
            changement = True
        for nom, contenu in cible.fichiers.items():
            if self._lire_fichier(nom) != contenu:
                ecrire_json(self._chemin_fichier(nom), contenu)
                changement = True
        return changement

    def _deduire(self, lecture: es.Lecture) -> bool:
        """Copie hors-site : en place seulement si la clé d'envoi existe."""
        avant = bool(self._config.get("backup_remote_enabled"))
        apres = es.deduire_copie_distante(lecture.cle_distante,
                                          self._config.get("backup_remote_host"))
        if avant == apres:
            return False
        self._config.set("backup_remote_enabled", apres)
        if avant and not apres:
            self._evenement(
                "sauvegardes", "Copie hors-site considérée comme non configurée",
                "info", "La clé d'envoi vers le second serveur n'existe plus sur ce "
                "serveur. Rejouez le parcours « Sauvegarde vers un second serveur » "
                "pour la remettre en place.",
            )
        return True

    def _demander_serveur_recree(self) -> bool:
        """True = repartir de zéro. Par défaut : garder (rien n'est perdu)."""
        boite = QMessageBox(self._parent)
        boite.setWindowTitle("État du serveur introuvable")
        boite.setIcon(QMessageBox.Question)
        boite.setText("L'application ne trouve plus, sur ce serveur, l'état qu'elle "
                      "y avait enregistré.")
        boite.setInformativeText(
            "Le serveur a peut-être été réinstallé, ou la connexion utilise un "
            "autre compte.\n\n"
            "« Repartir de zéro » oublie ce que ce PC savait de l'installation "
            "(disques, copie hors-site, sources de sauvegarde, choix des parcours…). "
            "Les adresses, comptes et préférences sont gardés.\n\n"
            "« Garder ce que je sais » recopie sur le serveur l'état connu de ce PC."
        )
        zero = boite.addButton("Repartir de zéro", QMessageBox.DestructiveRole)
        garder = boite.addButton("Garder ce que je sais", QMessageBox.AcceptRole)
        boite.setDefaultButton(garder)
        boite.exec()
        return boite.clickedButton() is zero

    def _repartir_de_zero(self) -> bool:
        self._config.regler_profil(self._profil_id, es.reglages_remis_a_zero())
        for nom in es.FICHIERS_SERVEUR:
            chemin = self._chemin_fichier(nom)
            try:
                if os.path.exists(chemin):
                    os.remove(chemin)
            except OSError as exc:
                journal.err(f"Fichier local non retiré ({os.path.basename(chemin)}) : {exc}")
        self._evenement("accueil", "Serveur recréé : état de l'ancienne installation oublié",
                        "info")
        return True

    # ---------------------------------------------------------- écriture
    def _sur_ecriture_locale(self, chemin: str) -> None:
        if not self._pret:
            return
        nom = os.path.basename(str(chemin or ""))
        suivis = set(es.FICHIERS_SERVEUR.values())
        suivis.add(os.path.basename(getattr(self._config, "path", "") or "config.json"))
        if nom in suivis:
            self._planifier()

    def _planifier(self, immediat: bool = False) -> None:
        if immediat:
            self._minuterie.stop()
            self._pousser()
        else:
            self._minuterie.start()

    def _pousser(self) -> None:
        generation = self._generation
        if not self._pret or not self._toujours_valable(generation):
            return
        if self._ecriture_en_cours:
            self._a_repousser = True
            return
        instantane = self._instantane_local()
        if instantane == self._dernier:
            return
        if _FUSEAU is not None:
            horodatage = datetime.now(_FUSEAU).strftime("%d/%m/%Y %H:%M")
        else:
            horodatage = datetime.now().strftime("%d/%m/%Y %H:%M")
        complet = es.Instantane({**self._inconnus.reglages, **instantane.reglages},
                                {**self._inconnus.fichiers, **instantane.fichiers})
        contenu = es.contenu_a_ecrire(complet, self._id_serveur,
                                      self._revision + 1, horodatage)
        premiere_fois = self._revision == 0
        self._ecriture_en_cours = True
        self._ssh.run_async(
            es.build_ecrire_cmd(self._revision),
            lambda res, g=generation, i=instantane, p=premiere_fois:
                self._apres_ecriture(res, g, i, p),
            timeout=30,
            input_data=contenu,
            resume="Enregistrer l'état du serveur (~/.config/gestionnaire-serveur/etat.json)",
        )

    def _apres_ecriture(self, res, generation: int, instantane, premiere_fois: bool) -> None:
        if not self._toujours_valable(generation):
            return
        self._ecriture_en_cours = False
        if res.exit_code == 0:
            self._conflit_vu = False
            self._revision += 1
            self._dernier = instantane
            if str(self._config.get("id_serveur") or "") != self._id_serveur:
                self._config.set("id_serveur", self._id_serveur)
            if premiere_fois:
                self._evenement("accueil", "Réglages du serveur enregistrés sur le serveur",
                                "reussite", "Tout PC qui s'y connecte les relira.")
            if self._a_repousser:
                self._a_repousser = False
                self._planifier()
            return
        if res.exit_code == es.CODE_CONFLIT:
            if self._conflit_vu:
                # Deuxième conflit de suite : on ne boucle pas, on s'arrête là.
                self._pret = False
                self._signaler_echec("État du serveur non enregistré",
                                     "Le fichier d'état du serveur n'a pas pu être mis "
                                     "à jour (révision illisible ou modifiée sans cesse).")
                return
            self._conflit_vu = True
            self._evenement(
                "accueil", "Réglages modifiés entre-temps depuis un autre PC", "probleme",
                "L'état a été relu depuis le serveur. Refaites votre dernier "
                "changement s'il n'apparaît pas.",
            )
            self._lire()
            return
        self._signaler_echec("État du serveur non enregistré",
                             "Le changement est gardé sur ce PC et sera renvoyé "
                             "au prochain réglage modifié.")

    def _signaler_echec(self, titre: str, detail: str) -> None:
        """Une seule fois par connexion : l'historique ne doit pas déborder."""
        if self._echec_signale:
            return
        self._echec_signale = True
        self._evenement("accueil", titre, "probleme", detail)
