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
une copie locale périmée. Une lecture ratée est retentée une fois.

Ce qui n'a pas pu partir (lecture ratée, envoi raté, déconnexion ou fermeture
juste après un réglage, réglage fait hors connexion) n'est plus perdu : le PC
garde une « base » (ce que portait le serveur à la dernière synchronisation),
et une valeur changée ici depuis cette base l'emporte à la lecture suivante
(`es.fusionner_trois`).

Garde-fous (relecture du commit 08af354) : pour un FICHIER, « changé ici » exige
une écriture réelle de ce PC (`FICHIER_ECRITS`), jamais une simple différence. Un
fichier illisible, mis de côté ou recréé par défaut au chargement d'une page
n'efface donc jamais la version du serveur : c'est elle qui le répare. Une
section n'est envoyée vide (`null`) que pour un retrait voulu (« Repartir de
zéro », « Oublier ce serveur »).
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QMessageBox

from core import etat_parcours as ep
from core import etat_serveur as es
from core.journal import journal
from core.backup_distant import chemin_cle_distante
from core.fichiers_proteges import (
    abonner_ecriture, desabonner_ecriture, ecrire_json, lire_json,
)

try:  # fuseau de l'appli pour l'horodatage écrit dans le fichier
    from zoneinfo import ZoneInfo
    _FUSEAU = ZoneInfo("Europe/Paris")
except Exception:  # noqa: BLE001 - base de fuseaux absente : heure locale
    _FUSEAU = None

DELAI_ENVOI_MS = 1500
# Un envoi raté est retenté après ces délais (secondes), sans attendre qu'un
# autre réglage change ; au-delà, l'échec est signalé (27/12/2026).
DELAIS_NOUVEL_ENVOI = (15, 60, 300)
# Une lecture ratée à la connexion est retentée une fois, après ce délai.
DELAI_RELECTURE_MS = 20000


class EtatServeurControleur(QObject):
    """Possédé par la fenêtre principale (comme le contrôleur de redémarrage)."""

    # Posté depuis n'importe quel thread par l'abonné de `ecrire_json`.
    _ecriture_locale = Signal(str, bool)

    def __init__(self, config, ssh, parent_widget, evenement, rafraichir_pages,
                 quand_pret=None):
        """`rafraichir_pages(reseau: bool)` : les pages relisent leurs données
        locales ; `reseau` vrai si des réglages ont changé (les lectures sur le
        serveur sont alors relancées aussi). `quand_pret()` : lecture finie,
        rien n'a changé ici."""
        super().__init__(parent_widget)
        self._config = config
        self._ssh = ssh
        self._parent = parent_widget
        self._evenement = evenement
        self._rafraichir_pages = rafraichir_pages
        self._quand_pret = quand_pret
        # Une génération par connexion : une réponse d'une ancienne connexion
        # (ou d'un autre profil) est ignorée.
        self._generation = 0
        self._pret = False
        # Dernière lecture réussie du fichier d'état (UTC) : la bibliothèque des
        # parcours l'affiche (« État lu sur le serveur le … »). None : pas encore.
        self.lu_le: datetime | None = None
        self._profil_id = ""
        self._revision = 0
        self._id_serveur = ""
        self._dernier: es.Instantane | None = None
        self._inconnus = es.Instantane()
        self._ecriture_en_cours = False
        self._a_repousser = False
        # Vrai jusqu'à la première écriture d'un fichier qu'on vient de créer
        # (y compris par-dessus un fichier « parcours seul », de révision > 0).
        self._premiere_ecriture = False
        self._echec_signale = False
        self._conflit_vu = False
        self._relecture_tentee = False
        # Question « serveur recréé ? » : une seule boîte à la fois. Une lecture
        # arrivée pendant qu'elle est ouverte est rejouée après la réponse, qui
        # est alors réutilisée (`_reponse_memo` : (profil, repartir)).
        self._question_ouverte = False
        self._relire_apres_question = False
        self._reponse_memo: tuple[str, bool] | None = None
        # Sections à envoyer vides (`null`) : retrait VOULU seulement. Un fichier
        # simplement absent ou illisible garde la valeur du serveur.
        self._retraits_voulus: set[str] = set()
        # Nombre d'écritures locales par section depuis le lancement : à la fin
        # d'un envoi, une section réécrite PENDANT l'envoi reste « écrite ici ».
        self._compteurs_ecriture: dict[str, int] = {}
        # Vrai pendant que le contrôleur écrit/relit lui-même les fichiers du
        # profil : ces écritures ne sont pas des choix de l'utilisateur.
        self._ignorer_ecritures = False
        self._minuterie = QTimer(self)
        self._minuterie.setSingleShot(True)
        self._minuterie.setInterval(DELAI_ENVOI_MS)
        self._minuterie.timeout.connect(self._pousser)
        self._minuterie_reprise = QTimer(self)
        self._minuterie_reprise.setSingleShot(True)
        self._minuterie_reprise.timeout.connect(self._pousser)
        self._envois_rates = 0
        self._ecriture_locale.connect(self._sur_ecriture_locale)
        # Abonnement retiré à la destruction : la liste des abonnés est globale.
        rappel = self._ecriture_locale.emit
        abonner_ecriture(rappel)
        self.destroyed.connect(lambda *_r, r=rappel: desabonner_ecriture(r))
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
        """Copie locale. Une section dont le fichier existe mais ne se lit pas
        (JSON abîmé, fichier verrouillé, enveloppe illisible mise de côté) est
        ABSENTE de l'instantané : ni « retirée », ni envoyée, ni gagnante."""
        illisibles: set[str] = set()

        def lire(nom):
            existait = os.path.exists(self._chemin_fichier(nom))
            contenu = self._lire_fichier(nom)
            if contenu is None and existait:
                illisibles.add(nom)
            return contenu

        # `lire_json` peut réécrire un fichier (migration de protection) : ce
        # n'est pas une modification de l'utilisateur.
        ancien, self._ignorer_ecritures = self._ignorer_ecritures, True
        try:
            instantane = es.instantane_local(self._config, lire)
        finally:
            self._ignorer_ecritures = ancien
        for nom in illisibles:
            instantane.fichiers.pop(nom, None)
        return instantane

    def _section_de(self, chemin: str) -> str:
        """Nom de section si `chemin` est un fichier rangé du profil actif."""
        try:
            dossier = os.path.abspath(self._config.chemin_donnees_profil())
        except Exception:  # noqa: BLE001 - pas de profil : rien à suivre
            return ""
        chemin = os.path.abspath(str(chemin or ""))
        if os.path.normcase(os.path.dirname(chemin)) != os.path.normcase(dossier):
            return ""
        nom_fichier = os.path.basename(chemin)
        for nom, fichier in es.FICHIERS_SERVEUR.items():
            if fichier == nom_fichier:
                return nom
        return ""

    def _chemin_ecrits(self) -> str:
        return os.path.join(self._config.chemin_donnees_profil(), es.FICHIER_ECRITS)

    def _lire_ecrits(self) -> set[str]:
        """Sections écrites par ce PC depuis la dernière synchronisation."""
        try:
            donnees = lire_json(self._chemin_ecrits())
        except Exception:  # noqa: BLE001 - illisible = aucune (le serveur gagne)
            return set()
        if not isinstance(donnees, list):
            return set()
        return {nom for nom in donnees if nom in es.FICHIERS_SERVEUR}

    def _ecrire_ecrits(self, noms: set[str]) -> None:
        try:
            ecrire_json(self._chemin_ecrits(), sorted(noms))
        except OSError as exc:
            journal.err(f"État du serveur : liste des fichiers modifiés non enregistrée ({exc}).")

    def _recree_apres_perte(self, nom: str) -> bool:
        """Le serveur portait cette section à la dernière synchronisation : un
        fichier qui RENAÎT ici (créé par une page qui ne le trouvait plus) est
        une perte locale réparée par défaut, pas un choix de l'utilisateur."""
        base = self._lire_base(str(self._config.get("id_serveur") or ""))
        return base is not None and base.fichiers.get(nom) is not None

    def _chemin_base(self) -> str:
        return os.path.join(self._config.chemin_donnees_profil(), es.FICHIER_BASE)

    def _lire_base(self, id_serveur: str) -> es.Instantane | None:
        try:
            return es.base_depuis_json(lire_json(self._chemin_base()), id_serveur)
        except Exception:  # noqa: BLE001 - base illisible = inconnue (le serveur gagne)
            return None

    def _memoriser_base(self, instantane: es.Instantane | None) -> None:
        """Ce que porte désormais le serveur (lu ou écrit avec succès)."""
        if instantane is None or not self._id_serveur:
            return
        try:
            ecrire_json(self._chemin_base(),
                        es.base_vers_json(self._id_serveur, instantane, self._revision))
        except OSError as exc:
            journal.err(f"État du serveur : base locale non enregistrée ({exc}).")

    def _toujours_valable(self, generation: int) -> bool:
        return (generation == self._generation
                and self._config.profil_actif_id() == self._profil_id
                and self._ssh.is_connected())

    @property
    def pret(self) -> bool:
        """Les réglages rangés sur le serveur ont été lus pour CETTE connexion
        (`lu_le`, lui, garde la date d'une connexion précédente)."""
        return self._pret

    # ----------------------------------------------------------- lecture
    def _sur_etat_ssh(self, etat: str) -> None:
        self._generation += 1
        self._pret = False
        self._minuterie.stop()
        self._minuterie_reprise.stop()
        self._envois_rates = 0
        self._ecriture_en_cours = False
        self._a_repousser = False
        if etat == "connecté":
            self._echec_signale = False
            self._conflit_vu = False
            self._relecture_tentee = False
            self._lire()

    def _lire(self) -> None:
        self._pret = False
        self._retraits_voulus = set()
        self._profil_id = self._config.profil_actif_id()
        generation = self._generation
        cmd = es.build_lire_cmd(chemin_cle_distante(self._config))
        self._ssh.run_async(cmd, lambda res, g=generation: self._apres_lecture(res, g),
                            timeout=30)

    def _relire(self, generation: int) -> None:
        """Nouvelle tentative de lecture, si la connexion est toujours la même."""
        if self._toujours_valable(generation) and not self._pret:
            self._lire()

    def _apres_lecture(self, res, generation: int) -> None:
        if not self._toujours_valable(generation):
            return
        lecture = es.analyser_lecture(res.stdout) if res.exit_code == 0 else None
        if lecture is None:
            # Rien n'est décidé : surtout pas « fichier absent ». Une seconde
            # chance (serveur encore chargé juste après la connexion).
            if not self._relecture_tentee:
                self._relecture_tentee = True
                QTimer.singleShot(DELAI_RELECTURE_MS, self,
                                  lambda g=generation: self._relire(g))
                return
            self._signaler_echec("État du serveur non relu",
                                 "Les réglages de ce PC sont utilisés. Ceux modifiés "
                                 "ici seront envoyés à la prochaine connexion.")
            return
        action = es.decider(lecture, self._config.get("id_serveur"))
        pages_a_refaire = False
        if action == es.ACTION_DEMANDER and self._question_ouverte:
            # Une boîte est déjà ouverte (reconnexion pendant la question) : on
            # rejouera la lecture après sa réponse.
            self._relire_apres_question = True
            return
        if action == es.ACTION_ILLISIBLE:
            self._evenement(
                "accueil", "Fichier d'état du serveur illisible", "probleme",
                "Il n'est pas écrasé : corrigez-le ou supprimez-le sur le serveur "
                f"(~/{es.DOSSIER_SERVEUR}/{es.FICHIER_SERVEUR}). Les réglages de "
                "ce PC sont utilisés en attendant.",
            )
            pages_a_refaire = self._deduire(lecture)
            if pages_a_refaire:
                self._rafraichir_pages(True)
            return  # _pret reste faux : on n'écrit rien
        reseau = False
        if action == es.ACTION_ADOPTER:
            pages_a_refaire, reseau = self._adopter(lecture.contenu)
        else:
            if action == es.ACTION_DEMANDER:
                repartir = self._reponse_pour_ce_profil()
                if repartir is None:
                    repartir = self._poser_question(generation)
                    if repartir is None:
                        return  # connexion changée pendant la question
                if repartir:
                    pages_a_refaire = reseau = self._repartir_de_zero()
            # Premier enregistrement (ou ré-enregistrement) : nouvel identifiant,
            # le profil local sera recopié sur le serveur.
            self._id_serveur = es.nouvel_identifiant()
            self._revision = 0
            self._dernier = None
            self._inconnus = es.Instantane()
            self._premiere_ecriture = True
            if lecture.present:
                # Fichier « parcours seul » (es.parcours_seul) : on l'écrase à
                # sa révision, et l'état des parcours qu'il porte est repris.
                self._revision = es.revision(lecture.contenu)
                if self._reprendre_etat_parcours(lecture.contenu):
                    pages_a_refaire = True
        if self._deduire(lecture):
            pages_a_refaire = reseau = True
        self._pret = True
        self.lu_le = datetime.now(timezone.utc)
        if pages_a_refaire:
            self._rafraichir_pages(reseau)
        elif self._quand_pret is not None:
            self._quand_pret()
        self._planifier(immediat=True)

    def _reprendre_etat_parcours(self, contenu: dict) -> bool:
        """État des parcours d'un fichier « parcours seul » : fusionné dans le
        profil (il décrit CETTE machine, quelle que soit la réponse à la
        question). Ses voies choisies aussi : elles l'emportent sur celles du
        profil, qui décrivaient peut-être une autre machine. Vrai si le profil
        a changé."""
        reglages = contenu.get("reglages") or {}
        changes = {}
        valeur = reglages.get(ep.CLE)
        if valeur and ep.valide(valeur):
            local = self._config.get(ep.CLE) or {}
            fusion, _garde = ep.fusionner(local if ep.valide(local) else {}, None, valeur)
            if fusion != local:
                changes[ep.CLE] = fusion
        voies = reglages.get("voies_parcours")
        if voies and es.valeur_acceptable("voies_parcours", voies):
            locales = self._config.get("voies_parcours") or {}
            locales = dict(locales) if isinstance(locales, dict) else {}
            reunies = {**locales, **voies}
            if reunies != locales:
                changes["voies_parcours"] = reunies
        if not changes:
            return False
        self._config.regler_profil(self._profil_id, changes)
        return True

    def _reponse_pour_ce_profil(self) -> bool | None:
        """Réponse donnée pendant une reconnexion, réutilisée une seule fois."""
        memo, self._reponse_memo = self._reponse_memo, None
        if memo is not None and memo[0] == self._config.profil_actif_id():
            return memo[1]
        return None

    def _poser_question(self, generation: int) -> bool | None:
        """Pose la question ; None si la connexion a changé entre-temps (la
        lecture est alors rejouée, avec cette réponse)."""
        self._question_ouverte = True
        try:
            repartir = self._demander_serveur_recree()
        finally:
            self._question_ouverte = False
        if self._toujours_valable(generation):
            self._relire_apres_question = False
            return repartir
        relire, self._relire_apres_question = self._relire_apres_question, False
        if relire and self._ssh.is_connected():
            self._reponse_memo = (self._config.profil_actif_id(), repartir)
            self._lire()
        return None

    def _adopter(self, contenu: dict) -> tuple[bool, bool]:
        """Le serveur l'emporte, sauf sur ce que CE PC a changé depuis la
        dernière synchronisation. Retourne (copie locale changée, réglages changés)."""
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
        id_lu = es.identifiant(contenu)
        id_local = str(self._config.get("id_serveur") or "")
        # Après « Oublier ce serveur » : si c'est le même fichier qu'avant
        # l'oubli, À LA MÊME RÉVISION, l'état remis à zéro de ce PC l'emporte
        # (choix du 14/12/2026) ; seulement sur ce que l'oubli a remis à zéro.
        id_oubli, rev_oubli = es.analyser_oubli(self._config.get("oubli_id_serveur"))
        meme_fichier = bool(id_oubli) and id_oubli == id_lu
        apres_oubli = (meme_fichier and rev_oubli is not None
                       and rev_oubli == es.revision(contenu))
        if id_oubli and not apres_oubli:
            # Autre fichier (serveur recréé puis enregistré ailleurs) ou fichier
            # modifié depuis l'oubli (autre PC) : repris normalement.
            self._config.set("oubli_id_serveur", "")
            if meme_fichier:
                self._evenement(
                    "accueil", "Serveur oublié : état du serveur repris", "info",
                    "Il a été modifié depuis l'oubli, sans doute depuis un autre PC : "
                    "il est repris tel quel plutôt que remis à zéro.")
        local = self._instantane_local()
        base = self._lire_base(id_lu) if id_lu else None
        cible, gardees = es.fusionner_trois(
            local, base, reglages, fichiers,
            prioritaires=es.prioritaires_apres_oubli() if apres_oubli else frozenset(),
            fichiers_ecrits=self._lire_ecrits())
        if apres_oubli:
            # Fichiers vidés par l'oubli : leur retrait est voulu, il part.
            self._retraits_voulus = {nom for nom, valeur in local.fichiers.items()
                                     if valeur is None}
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
        if not id_lu:
            # Fichier sans identifiant (refait à la main) : on le réécrit.
            self._dernier = None
        if apres_oubli:
            self._evenement("accueil", "Serveur oublié : état remis à zéro sur le serveur",
                            "info", "L'état enregistré sur le serveur est remplacé par "
                            "celui de ce PC, remis à zéro.")
        elif gardees:
            journal.info("État du serveur : valeurs de ce PC gardées : " + ", ".join(gardees))
            self._evenement("accueil", "Réglages de ce PC gardés", "info",
                            f"{len(gardees)} réglage(s) modifié(s) sur ce PC n'avaient "
                            "pas encore été enregistrés sur le serveur : ils l'emportent "
                            "et y sont recopiés.")
        change, reseau, echecs = self._appliquer(cible, local)
        if id_lu:
            # Base mémorisée APRÈS l'application : une valeur qui n'a pas pu
            # être écrite ici y est notée telle que ce PC l'a encore, sinon elle
            # passerait au prochain tour pour une modification locale et
            # écraserait la version du serveur.
            self._memoriser_base(self._base_apres_application(local, echecs))
        if id_lu and id_lu != id_local:
            # Identifiant connu par le fichier : on le retient (sans relancer de page).
            self._config.set("id_serveur", id_lu)
            if id_local:
                self._evenement("accueil", "Réglages du serveur relus depuis le serveur",
                                "info", "Ils avaient été enregistrés depuis un autre "
                                "PC ou une autre installation.")
        if change:
            journal.info("État du serveur : réglages mis à jour depuis le serveur.")
        return change, reseau

    def _appliquer(self, cible: es.Instantane,
                   local: es.Instantane) -> tuple[bool, bool, set[str]]:
        """(quelque chose a changé, des réglages ont changé, noms NON appliqués)."""
        changement = reglages = False
        echecs: set[str] = set()
        valeurs = {cle: valeur for cle, valeur in cible.reglages.items()
                   if self._config.get(cle) != valeur}
        if valeurs:
            try:
                self._config.regler_profil(self._profil_id, valeurs)
                changement = reglages = True
            except OSError as exc:
                echecs.update(valeurs)
                journal.err(f"État du serveur : réglages non mis à jour ({exc}).")
        # Ces écritures recopient le serveur : pas des choix de l'utilisateur.
        ancien, self._ignorer_ecritures = self._ignorer_ecritures, True
        try:
            for nom, contenu in cible.fichiers.items():
                if nom in local.fichiers and local.fichiers[nom] == contenu:
                    continue
                chemin = self._chemin_fichier(nom)
                try:
                    if contenu is None:
                        if nom not in local.fichiers:
                            # Fichier illisible ici : jamais supprimé (il peut
                            # encore servir à le récupérer à la main).
                            continue
                        # Section retirée sur le serveur : le fichier local aussi.
                        if os.path.exists(chemin):
                            os.remove(chemin)
                    else:
                        ecrire_json(chemin, contenu)
                    changement = True
                except OSError as exc:
                    echecs.add(nom)
                    journal.err(f"État du serveur : {os.path.basename(chemin)} non mis à "
                                f"jour ({exc}).")
        finally:
            self._ignorer_ecritures = ancien
        return changement, reglages, echecs

    def _base_apres_application(self, local: es.Instantane,
                                echecs: set[str]) -> es.Instantane | None:
        """Ce que porte le serveur, sauf pour ce qui n'a pas pu être appliqué
        ici : la valeur encore présente sur ce PC (elle ne compte donc pas comme
        « modifiée ici » au prochain tour, et le serveur sera réappliqué)."""
        if self._dernier is None:
            return None
        reglages = dict(self._dernier.reglages)
        fichiers = dict(self._dernier.fichiers)
        for nom in echecs:
            if nom in local.reglages:
                reglages[nom] = local.reglages[nom]
            elif nom in local.fichiers:
                fichiers[nom] = local.fichiers[nom]
        return es.Instantane(reglages, fichiers)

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
                "sauvegardes", "Copie vers le second serveur considérée comme non configurée",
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
            "(disques, copie vers le second serveur, sources de sauvegarde, choix des parcours…). "
            "Les adresses, comptes et préférences sont gardés.\n\n"
            "« Garder ce que je sais » recopie sur le serveur l'état connu de ce PC."
        )
        zero = boite.addButton("Repartir de zéro", QMessageBox.DestructiveRole)
        garder = boite.addButton("Garder ce que je sais", QMessageBox.AcceptRole)
        boite.setDefaultButton(garder)
        boite.exec()
        return boite.clickedButton() is zero

    def _repartir_de_zero(self) -> bool:
        # Retrait voulu : les sections vides partent telles quelles.
        self._retraits_voulus = set(es.FICHIERS_SERVEUR)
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
    def _sur_ecriture_locale(self, chemin: str, cree: bool = False) -> None:
        section = self._section_de(chemin)
        if section and not self._ignorer_ecritures:
            # Écriture de ce PC : notée (même hors connexion) pour qu'elle
            # l'emporte à la prochaine lecture. Sauf un fichier qui renaît après
            # une perte (page qui recrée ses défauts) : le serveur le répare.
            self._compteurs_ecriture[section] = self._compteurs_ecriture.get(section, 0) + 1
            if not (cree and self._recree_apres_perte(section)):
                ecrits = self._lire_ecrits()
                if section not in ecrits:
                    ecrits.add(section)
                    self._ecrire_ecrits(ecrits)
        if not self._pret:
            return
        nom = os.path.basename(str(chemin or ""))
        suivis = set(es.FICHIERS_SERVEUR.values())
        suivis.add(os.path.basename(getattr(self._config, "path", "") or "config.json"))
        if nom in suivis:
            self._planifier()

    def _planifier(self, immediat: bool = False) -> None:
        self._envois_rates = 0   # nouveau changement : essais de nouveau permis
        if immediat:
            self._minuterie.stop()
            self._pousser()
        else:
            self._minuterie.start()

    def _pousser(self) -> None:
        self._minuterie_reprise.stop()   # cet envoi remplace celui prévu
        generation = self._generation
        if not self._pret or not self._toujours_valable(generation):
            return
        if self._ecriture_en_cours:
            self._a_repousser = True
            return
        instantane = self._instantane_a_envoyer()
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
        premiere_fois = self._revision == 0 or self._premiere_ecriture
        self._ecriture_en_cours = True
        compteurs = dict(self._compteurs_ecriture)
        self._ssh.run_async(
            es.build_ecrire_cmd(self._revision),
            lambda res, g=generation, i=instantane, p=premiere_fois, c=compteurs:
                self._apres_ecriture(res, g, i, p, c),
            timeout=30,
            input_data=contenu,
            resume="Enregistrer l'état du serveur (~/.config/gestionnaire-serveur/etat.json)",
        )

    def _instantane_a_envoyer(self) -> es.Instantane:
        """Copie locale prête à partir. Une section illisible ici, ou vide sans
        retrait voulu (fichier perdu, mis de côté), garde la valeur que porte
        le serveur : une panne locale ne s'envoie jamais aux autres PC."""
        local = self._instantane_local()
        fichiers = dict(local.fichiers)
        for nom in es.FICHIERS_SERVEUR:
            perdu = nom not in fichiers or (fichiers[nom] is None
                                            and nom not in self._retraits_voulus)
            if not perdu:
                continue
            if self._dernier is not None and nom in self._dernier.fichiers:
                fichiers[nom] = self._dernier.fichiers[nom]
        return es.Instantane(local.reglages, fichiers)

    def _apres_ecriture(self, res, generation: int, instantane, premiere_fois: bool,
                        compteurs: dict | None = None) -> None:
        if not self._toujours_valable(generation):
            return
        self._ecriture_en_cours = False
        if res.exit_code == 0:
            self._envois_rates = 0
            self._conflit_vu = False
            self._revision += 1
            self._dernier = instantane
            if str(self._config.get("id_serveur") or "") != self._id_serveur:
                self._config.set("id_serveur", self._id_serveur)
            self._memoriser_base(instantane)
            self._retraits_voulus = set()
            # Sections envoyées : plus « écrites ici », sauf celles réécrites
            # pendant l'envoi (elles partiront au prochain).
            compteurs = compteurs or {}
            ecrits = self._lire_ecrits()
            restants = {nom for nom in ecrits
                        if self._compteurs_ecriture.get(nom, 0) != compteurs.get(nom, 0)}
            if restants != ecrits:
                self._ecrire_ecrits(restants)
            if self._config.get("oubli_id_serveur"):
                # L'état remis à zéro est arrivé sur le serveur.
                self._config.set("oubli_id_serveur", "")
            if premiere_fois:
                self._premiere_ecriture = False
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
                "accueil", "Réglages modifiés entre-temps depuis un autre PC", "info",
                "L'état a été relu depuis le serveur ; les changements faits sur ce "
                "PC l'emportent et y sont recopiés.",
            )
            self._lire()
            return
        self._a_repousser = False
        if self._envois_rates < len(DELAIS_NOUVEL_ENVOI):
            # Rien n'est perdu : la copie locale est relue à chaque envoi, et la
            # révision empêche d'écrire deux fois si le premier était arrivé.
            delai = DELAIS_NOUVEL_ENVOI[self._envois_rates]
            self._envois_rates += 1
            journal.info(f"↳ état du serveur gardé sur ce PC, nouvel envoi dans {delai} s")
            self._minuterie_reprise.start(delai * 1000)
            return
        self._signaler_echec("État du serveur non enregistré",
                             "Le changement est gardé sur ce PC. Il sera envoyé au "
                             "prochain changement ou à la prochaine connexion.")

    def _signaler_echec(self, titre: str, detail: str) -> None:
        """Une seule fois par connexion : l'historique ne doit pas déborder."""
        if self._echec_signale:
            return
        self._echec_signale = True
        self._evenement("accueil", titre, "probleme", detail)
