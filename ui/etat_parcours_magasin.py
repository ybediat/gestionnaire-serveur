"""ui/etat_parcours_magasin.py — où la page des parcours range leur état.

Logique pure : `core/etat_parcours.py` (format, validation, fusion, message).
Ici, seulement le « où » et le « quand », sans jamais bloquer l'interface.

Deux cas, selon le serveur visé par la connexion DÉDIÉE des parcours :

* **le serveur du reste de l'appli** (même hôte, même compte SSH : même fichier
  `~/.config/gestionnaire-serveur/etat.json`) : l'état vit dans le profil (clé
  `etat_parcours`) et c'est le contrôleur de l'état du serveur
  (`ui/etat_serveur_controleur.py`) qui le relit et le renvoie, avec sa fusion
  à trois et son envoi regroupé. Rien de plus à faire ici que d'écrire la clé ;

* **un autre serveur** (une machine neuve qu'on installe, par exemple) : le
  contrôleur de l'appli ne le voit pas. Le magasin lit alors le même fichier
  par la connexion des parcours, avec les mêmes fonctions de
  `core/etat_serveur.py` (même format, même contrôle de révision), et n'y
  change QUE la clé `etat_parcours` : tout le reste du fichier est réécrit tel
  qu'il a été lu. Un fichier illisible n'est jamais écrasé.

La VOIE choisie d'un parcours à embranchement (clé `voies_parcours`, la même
que celle du profil) suit la même règle (26/12/2026) : celle du serveur visé.
Avant, la page reprenait toujours celle du profil de l'appli, même quand les
parcours visaient une autre machine : la voie d'un serveur s'imposait à un
autre (« Pangolin » proposé d'office sur un serveur où NPM est installé).

Les changements sont regroupés (`DELAI_ENVOI_MS`) : « Tout vérifier » ne fait
qu'une écriture, pas une par étape. Ceux qui n'ont pas pu partir sont gardés
PAR SERVEUR (hôte, compte, port) et renvoyés dès qu'on s'y reconnecte : la
connexion des parcours est un seul objet qui change de machine, un changement
n'est donc jamais envoyé à un serveur après que la page en a visé un autre.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from PySide6.QtCore import QObject, QTimer, Signal

from core import etat_parcours as ep
from core import etat_serveur as es
from core.bibliotheque_parcours import _port, hote_normalise, meme_serveur
from core.journal import journal
from core.parcours import memoriser_voie, voie_memorisee

try:
    from zoneinfo import ZoneInfo
    _FUSEAU = ZoneInfo("Europe/Paris")
except Exception:  # noqa: BLE001 - base de fuseaux absente : heure locale
    _FUSEAU = None

DELAI_ENVOI_MS = 1000

MODE_AUCUN = "aucun"          # pas de serveur visé
MODE_PROFIL = "profil"        # serveur de l'appli : la clé du profil
MODE_DISTANT = "distant"      # autre serveur : son fichier, par la connexion des parcours


class MagasinEtatParcours(QObject):
    """Possédé par la page des parcours."""

    # L'état à afficher a changé (lecture, changement noté, cible changée).
    change = Signal()

    def __init__(self, config, parent=None, lu_le_appli=None):
        """`lu_le_appli()` : date de la dernière lecture du fichier d'état par
        le contrôleur de l'appli (None si inconnue)."""
        super().__init__(parent)
        self._config = config
        self._lu_le_appli = lu_le_appli
        self._mode = MODE_AUCUN
        self._cle = ("", "", 22)        # (hôte, compte, port) visés
        self._service = None
        self._connecte = False
        # Changements pas encore écrits, PAR SERVEUR (mode, clé) :
        # [(parcours_id, {etape: valeur}, date)].
        self._attente: dict[tuple, list[tuple[str, dict, str]]] = {}
        # Voies choisies pas encore écrites, par serveur : {parcours_id: voie}
        # ("" = choix effacé, « Changer de voie »).
        self._attente_voies: dict[tuple, dict[str, str]] = {}
        # Autre serveur : ce qui a été lu (fichier complet, tel quel).
        self._distant: dict[tuple[str, str], dict] = {}
        self._minuterie = QTimer(self)
        self._minuterie.setSingleShot(True)
        self._minuterie.setInterval(DELAI_ENVOI_MS)
        self._minuterie.timeout.connect(self.envoyer)
        self._generation = 0

    # ------------------------------------------------------------ cible
    @property
    def mode(self) -> str:
        return self._mode

    @property
    def _en_attente(self) -> list[tuple[str, dict, str]]:
        """Changements en attente pour le serveur visé maintenant."""
        return self._attente.setdefault((self._mode, self._cle), [])

    @_en_attente.setter
    def _en_attente(self, valeur: list) -> None:
        self._attente[(self._mode, self._cle)] = list(valeur)

    def viser(self, hote: str, user: str, service, connecte: bool, port=22) -> bool:
        """Serveur visé par la connexion des parcours (appelé à chaque
        changement de connexion). Lit le fichier d'un autre serveur dès que la
        connexion est établie, et y renvoie ce qui attendait encore pour lui.
        Vrai si la cible a changé."""
        hote = str(hote or "").strip()
        user = str(user or "").strip() or "root"
        if not hote:
            mode = MODE_AUCUN
        elif meme_serveur(hote, user, port, self._config.get("host") or "",
                          self._config.get("user") or "", self._config.get("port") or 22):
            mode = MODE_PROFIL
        else:
            mode = MODE_DISTANT
        cle = (hote_normalise(hote), user, _port(port))
        change = cible_changee = (mode, cle) != (self._mode, self._cle)
        if change:
            # Le profil s'écrit sur ce PC : ce qui l'attend part tout de suite.
            # Un autre serveur, lui, garde ses changements jusqu'à ce qu'on s'y
            # reconnecte (la connexion vise déjà la nouvelle machine).
            if self._mode == MODE_PROFIL:
                self.envoyer()
            self._minuterie.stop()
            self._mode, self._cle = mode, cle
            self._generation += 1
        self._service = service
        reconnexion = connecte and (cible_changee or not self._connecte)
        self._connecte = bool(connecte)
        if mode == MODE_DISTANT and connecte and service is not None:
            entree = self._distant.get(cle)
            a_renvoyer = (reconnexion and self._a_envoyer()
                          and (entree or {}).get("statut") != "lecture"
                          and not (entree or {}).get("ecriture"))
            if (entree is None or a_renvoyer
                    or entree.get("statut") in ("erreur", "echec_ecriture")):
                # Relu avant d'écrire : la révision connue peut avoir vieilli.
                self._lire_distant()
                change = True
        elif mode == MODE_PROFIL and self._en_attente:
            self._minuterie.start()
        if change:
            self.change.emit()
        return cible_changee

    @property
    def _voies_en_attente(self) -> dict[str, str]:
        return self._attente_voies.setdefault((self._mode, self._cle), {})

    def _a_envoyer(self) -> bool:
        return bool(self._en_attente or self._voies_en_attente)

    # ------------------------------------------------------------ voies
    def voies(self) -> dict[str, str]:
        """Voies choisies sur le serveur visé (clé `voies_parcours`)."""
        if self._mode == MODE_DISTANT:
            voies = dict((self._distant.get(self._cle) or {}).get("voies") or {})
            for parcours_id, voie in self._voies_en_attente.items():
                if voie:
                    voies[parcours_id] = voie
                else:
                    voies.pop(parcours_id, None)
            return voies
        # Serveur de l'appli (ou aucun visé, liste lue avant connexion) : la
        # clé du profil, que le contrôleur de l'appli relit sur le serveur.
        try:
            voies = self._config.get("voies_parcours")
        except KeyError:
            voies = {}
        return dict(voies) if isinstance(voies, dict) else {}

    def voie(self, parcours) -> str:
        """Voie retenue pour `parcours` sur le serveur visé ("" : pas de choix).
        Une voie qui n'existe plus dans le parcours vaut « pas de choix »."""
        if self._mode != MODE_DISTANT:
            return voie_memorisee(self._config, parcours)
        emb = getattr(parcours, "embranchement", None)
        voie = str(self.voies().get(parcours.parcours_id) or "").strip()
        return voie if emb is not None and emb.voie(voie) else ""

    def choisir_voie(self, parcours, voie_id: str) -> None:
        """Retient (ou efface, avec "") la voie de `parcours` sur le serveur visé."""
        if self._mode != MODE_DISTANT:
            memoriser_voie(self._config, parcours, voie_id)
        else:
            self._voies_en_attente[parcours.parcours_id] = voie_id or ""
            self._minuterie.start()
        self.change.emit()

    # ------------------------------------------------------------ lecture
    def etat(self) -> dict:
        """État à afficher : le rangé, plus les changements pas encore écrits."""
        if self._mode == MODE_PROFIL:
            base = self._config.get(ep.CLE) or {}
        elif self._mode == MODE_DISTANT:
            base = (self._distant.get(self._cle) or {}).get("etat") or {}
        else:
            base = {}
        for parcours_id, changements, date in self._en_attente:
            base = ep.appliquer(base, parcours_id, changements, date)
        return base

    def enregistre(self) -> bool:
        """L'état noté maintenant finira-t-il sur le serveur visé ?"""
        if self._mode == MODE_PROFIL:
            return True
        if self._mode == MODE_DISTANT:
            return (self._distant.get(self._cle) or {}).get("statut") != "illisible"
        return False

    def statut(self) -> str:
        """Une ligne pour le bandeau de la bibliothèque."""
        if self._mode == MODE_PROFIL:
            lu = self._lu_le_appli() if callable(self._lu_le_appli) else None
            if lu is None:
                return "État des parcours : celui de ce PC, pas encore relu sur le serveur"
            return f"État lu sur le serveur {ep.date_heure_fr(lu)}"
        if self._mode == MODE_DISTANT:
            entree = self._distant.get(self._cle) or {}
            statut = entree.get("statut")
            if statut == "illisible":
                return "État non enregistré : fichier d'état illisible sur ce serveur"
            if statut == "erreur":
                return "État non relu sur ce serveur (erreur de lecture)"
            if statut == "echec_ecriture":
                return "État non enregistré sur ce serveur (erreur d'écriture)"
            if entree.get("lu_le") is not None:
                return f"État lu sur le serveur {ep.date_heure_fr(entree['lu_le'])}"
            return "État des parcours en cours de lecture…"
        return ""

    def recharger(self) -> None:
        """Le profil a été relu (contrôleur de l'appli) : on réaffiche."""
        self.change.emit()

    def _lire_distant(self) -> None:
        service, cle, generation = self._service, self._cle, self._generation
        entree = self._distant.setdefault(cle, {})
        entree["statut"] = "lecture"
        entree["conflit"] = entree.get("conflit_en_cours", False)
        entree.pop("conflit_en_cours", None)
        # Le premier argument (clé d'envoi hors-site) ne concerne que l'appli :
        # chemin vide, la ligne `cle_distante=` est simplement ignorée.
        service.run_async(
            es.build_lire_cmd(""),
            lambda res, c=cle, g=generation: self._apres_lecture(res, c, g),
            timeout=30,
            resume="Lire l'état des parcours (~/.config/gestionnaire-serveur/etat.json)",
        )

    def _apres_lecture(self, res, cle, generation: int) -> None:
        entree = self._distant.setdefault(cle, {})
        if generation != self._generation:
            # Réponse d'une connexion qui vise déjà une autre machine : rien
            # n'en est retenu, ce serveur sera relu à la prochaine visite.
            entree["statut"] = "erreur"
            return
        lecture = es.analyser_lecture(res.stdout) if res.exit_code == 0 else None
        if lecture is None:
            entree["statut"] = "erreur"
        elif lecture.illisible:
            # Jamais écrasé : on le dit, on garde les changements en mémoire.
            entree.update(statut="illisible", contenu=None)
        else:
            contenu = lecture.contenu if lecture.present else None
            reglages = (contenu or {}).get("reglages")
            valeur = reglages.get(ep.CLE) if isinstance(reglages, dict) else None
            if valeur is not None and not ep.valide(valeur):
                journal.err("État des parcours de ce serveur ignoré (contrôle refusé).")
                valeur = None
            voies = reglages.get("voies_parcours") if isinstance(reglages, dict) else None
            if voies is not None and not es.valeur_acceptable("voies_parcours", voies):
                journal.err("Voies des parcours de ce serveur ignorées (contrôle refusé).")
                voies = None
            entree.update(statut="lu", contenu=contenu, etat=valeur or {},
                          voies=dict(voies or {}),
                          revision=es.revision(contenu),
                          # Jamais tiré au sort ici : seul le contrôleur de
                          # l'appli crée l'identifiant (sinon une machine neuve
                          # serait adoptée sans la question « serveur recréé ? »).
                          # Sans identifiant, le fichier écrit est « parcours
                          # seul » (es.parcours_seul).
                          id=es.identifiant(contenu),
                          lu_le=datetime.now(timezone.utc))
        self.change.emit()
        if self._a_envoyer() and entree.get("statut") == "lu":
            self.envoyer()

    # ------------------------------------------------------------ écriture
    def noter(self, parcours_id: str, changements: dict, date: str = "") -> None:
        """Change l'état d'étapes d'un parcours ; écrit un peu plus tard, en une fois."""
        if self._mode == MODE_AUCUN or not changements:
            return
        self._en_attente.append((parcours_id, dict(changements), date))
        self._minuterie.start()
        self.change.emit()

    def envoyer(self) -> None:
        """Écrit ce qui attend (appelé par la minuterie, ou avant de changer de cible)."""
        self._minuterie.stop()
        if not self._a_envoyer():
            return
        if self._mode == MODE_PROFIL:
            if not self._en_attente:
                return
            etat = self.etat()
            self._en_attente = []
            try:
                # Le contrôleur de l'appli voit l'écriture du profil et l'envoie
                # au serveur (regroupé, révision contrôlée, fusion à trois).
                self._config.set(ep.CLE, etat)
            except (OSError, KeyError) as exc:
                journal.err(f"État des parcours non enregistré sur ce PC : {exc}")
            return
        if self._mode != MODE_DISTANT:
            self._en_attente = []
            return
        entree = self._distant.get(self._cle) or {}
        service = self._service
        if entree.get("statut") != "lu" or service is None or not service.is_connected():
            return  # gardé en mémoire : écrit après la prochaine lecture
        if entree.get("ecriture"):
            entree["a_refaire"] = True
            return
        envoyes = list(self._en_attente)
        voies_envoyees = dict(self._voies_en_attente)
        etat = entree.get("etat") or {}
        for parcours_id, changements, date in envoyes:
            etat = ep.appliquer(etat, parcours_id, changements, date)
        voies = dict(entree.get("voies") or {})
        for parcours_id, voie in voies_envoyees.items():
            if voie:
                voies[parcours_id] = voie
            else:
                voies.pop(parcours_id, None)
        contenu = entree.get("contenu") or {}
        reglages = dict(contenu.get("reglages") or {}) if isinstance(contenu.get("reglages"), dict) else {}
        fichiers = dict(contenu.get("fichiers") or {}) if isinstance(contenu.get("fichiers"), dict) else {}
        reglages[ep.CLE] = etat
        if voies or "voies_parcours" in reglages:
            reglages["voies_parcours"] = voies
        revision = int(entree.get("revision") or 0)
        horloge = datetime.now(_FUSEAU) if _FUSEAU is not None else datetime.now()
        texte = es.contenu_a_ecrire(es.Instantane(reglages, fichiers), entree["id"],
                                    revision + 1, horloge.strftime("%d/%m/%Y %H:%M"))
        entree["ecriture"] = True
        cle, generation = self._cle, self._generation
        service.run_async(
            es.build_ecrire_cmd(revision),
            lambda res, c=cle, g=generation, e=envoyes, t=texte, et=etat, v=voies,
                   ve=voies_envoyees:
                self._apres_ecriture(res, c, g, e, t, et, v, ve),
            timeout=30,
            input_data=texte,
            resume="Enregistrer l'état des parcours (~/.config/gestionnaire-serveur/etat.json)",
        )

    def _apres_ecriture(self, res, cle, generation, envoyes, texte, etat,
                        voies=None, voies_envoyees=None) -> None:
        entree = self._distant.setdefault(cle, {})
        entree["ecriture"] = False
        meme_cible = generation == self._generation
        if res.exit_code == 0:
            entree.update(contenu=json.loads(texte), etat=etat, voies=dict(voies or {}),
                          revision=int(entree.get("revision") or 0) + 1, conflit=False)
            # Voies parties : retirées de l'attente, sauf si rechoisies depuis.
            attente_voies = self._attente_voies.get((MODE_DISTANT, cle), {})
            for parcours_id, voie in (voies_envoyees or {}).items():
                if attente_voies.get(parcours_id) == voie:
                    attente_voies.pop(parcours_id, None)
            # Retirés de l'attente de CE serveur : seulement ceux qui viennent
            # de partir (même si la page en vise déjà un autre).
            attente = self._attente.get((MODE_DISTANT, cle), [])
            self._attente[(MODE_DISTANT, cle)] = attente[len(envoyes):]
            if meme_cible and (entree.pop("a_refaire", False) or self._a_envoyer()):
                self._minuterie.start()
            self.change.emit()
            return
        if res.exit_code == es.CODE_CONFLIT and not entree.get("conflit") and meme_cible:
            # Un autre PC a écrit entre-temps : on relit, puis on réapplique
            # nos changements (toujours en attente) sur sa version.
            entree["conflit_en_cours"] = True
            self._lire_distant()
            return
        journal.err("État des parcours non enregistré sur ce serveur.")
        entree["statut"] = "echec_ecriture"
        self.change.emit()

    def attendre(self) -> bool:
        """Des changements attendent-ils encore d'être écrits ?"""
        return self._a_envoyer()
