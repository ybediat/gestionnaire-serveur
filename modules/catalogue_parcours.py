"""modules/catalogue_parcours.py — le catalogue dans la page Installation & guides.

Fait le lien entre la page (`modules/installation.py`, qui garde la connexion, le
moteur et l'écran d'étape), la logique pure (`core/catalogue_logiciels.py`) et les
morceaux d'écran (`ui/catalogue_logiciels.py`). Même principe que
`modules/coffre_parcours.py` : un objet qui tient la page, pas une page de plus.

Une fiche EST l'écran d'étape, réduit aux étapes d'un logiciel : mêmes textes,
mêmes commandes affichées, même barre d'action. Un guide est un petit déroulé.
"""
from __future__ import annotations

from PySide6.QtCore import QTimer

from core import bibliotheque_parcours as bp
from core import catalogue_logiciels as cl
from core import etat_parcours as ep
from core.parcours import Etat, est_en_place
from core.presentation_etape import barre_fiche, premiere_phrase
from ui.catalogue_logiciels import BlocEtapesFiche, PanneauFaits, VitrineCatalogue
from ui.helpers import show_error


class CatalogueParcours:
    def __init__(self, page):
        self._page = page
        tous = [charge[0] for charge in page._parcours_charges]
        self.fiches = cl.fiches_du_catalogue(tous)
        self.parcours_ids = list(dict.fromkeys(f.parcours.parcours_id for f in self.fiches))
        # Témoins pris dans un autre parcours (PostgreSQL) : vérifiés eux seuls.
        self._temoins = cl.etapes_temoins(self.fiches)
        # Parcours sans étape, pour la carte unique de la bibliothèque.
        self.vitrine_parcours = cl.parcours_vitrine(self.fiches)
        self.ouverte = False                 # la vitrine est affichée (ou derrière une fiche)
        self.fiche: cl.Fiche | None = None   # fiche ouverte sur l'écran d'étape
        # « Vérifier ce qui est installé » : parcours qui restent à vérifier, et
        # celui dont la vérification est en cours ("" : aucune).
        self._a_verifier: list[tuple[str, list[str] | None]] = []
        self.en_verification = ""
        self._etapes_en_verification: list[str] | None = None   # None : tout le parcours
        self._verification_interrompue = ""
        self._verifie_le = ""                # « JJ/MM/AAAA », vérification complète de la session
        # Complément à lancer si l'installation lancée réussit (case cochée) :
        # (moteur, étape d'installation, complément). Lié à l'installation
        # LANCÉE, pas à la fiche affichée : on peut en ouvrir une autre entre-temps.
        self._foulee: tuple | None = None

    # ------------------------------------------------------------ widgets
    def construire_vitrine(self) -> VitrineCatalogue:
        self.vitrine = VitrineCatalogue(cl.ranger_en_rayons(self.fiches))
        self.vitrine.ouvrir.connect(self.ouvrir_fiche)
        self.vitrine.verifier.connect(self.verifier)
        return self.vitrine

    def construire_fiche(self) -> tuple[PanneauFaits, BlocEtapesFiche, BlocEtapesFiche]:
        """Les trois ajouts de l'écran d'étape ; la page les place, cachés au départ."""
        self.faits = PanneauFaits()
        self.bloc_avant, self.bloc_apres = BlocEtapesFiche(), BlocEtapesFiche()
        for bloc in (self.bloc_avant, self.bloc_apres):
            bloc.ouvrir.connect(self._page._selectionner)
        return self.faits, self.bloc_avant, self.bloc_apres

    # ------------------------------------------------------------ navigation
    def ouvrir_vitrine(self, rayon: str = "") -> None:
        self.ouverte = True
        self.vitrine.choisir_rayon(rayon)
        self._page._aller_bibliotheque()

    def quitter(self) -> None:
        """Un parcours ordinaire s'ouvre, ou on revient à la bibliothèque."""
        self.ouverte = False
        self.fiche = None
        self._arreter_verification()

    def ouvrir_lien(self, parcours_id: str, etape_id: str = "") -> bool:
        """Carte, lien ou « Reprendre » vers le catalogue ou un de ses parcours.
        Faux si `parcours_id` est un parcours ordinaire."""
        if parcours_id == cl.ID_VITRINE:
            self.ouvrir_vitrine()
            return True
        parcours = self._page._catalogue.get(parcours_id)
        if not cl.est_catalogue(parcours):
            return False
        logiciel = cl.logiciel_de_l_etape(parcours, etape_id) if etape_id else None
        if logiciel is None:
            self.ouvrir_vitrine(cl.rayon_du_parcours(parcours))
        else:
            self.ouvrir_fiche(f"{parcours_id}/{logiciel.logiciel_id}", etape_id)
        return True

    def ouvrir_fiche(self, cle: str, etape_id: str = "") -> None:
        page = self._page
        fiche = next((f for f in self.fiches if f.cle == cle), None)
        if fiche is None:
            return
        self._arreter_verification()
        precedente, self.fiche = self.fiche, fiche
        if not page._choisir_parcours(fiche.parcours.parcours_id):
            self.fiche = precedente       # une commande tourne : la page l'a dit
            return
        self.ouverte = True
        etapes = cl.etapes_de_la_fiche(fiche.parcours, fiche.logiciel)
        visibles = [e.etape_id for e in etapes.toutes()]
        if etape_id not in visibles:
            etape_id = etapes.principale.etape_id if etapes.principale else visibles[0]
        page._etape_courante = etape_id
        if precedente is not fiche and not page._operation_en_cours():
            # La sortie affichée parlait d'un autre logiciel.
            page._console.clear()
            page._replier_si_inactif()
        page._masquer_info()
        page._rendre_etapes(fiche.parcours)
        page._cliquer_derouler()
        page._memoriser_reprise()

    def retour(self) -> bool:
        """« ‹ » de l'écran d'étape : d'un complément vers sa fiche. Faux s'il
        faut quitter l'écran (fiche elle-même, guide, parcours ordinaire)."""
        if not self.mode_fiche() or self.sur_principale():
            return False
        self._page._selectionner(self.fiche.logiciel.etape_principale)
        return True

    # ------------------------------------------------------------ ce qui est affiché
    def mode_fiche(self) -> bool:
        """Une fiche de logiciel (pas un guide) est ouverte."""
        return self.fiche is not None and not self.fiche.logiciel.guide

    def sur_principale(self) -> bool:
        return (self.mode_fiche()
                and self._page._etape_courante == self.fiche.logiciel.etape_principale)

    def etapes(self, parcours) -> list | None:
        """Étapes de la fiche ouverte, ou None pour garder celles du parcours."""
        if self.fiche is None or self.fiche.parcours is not parcours:
            return None
        return list(cl.etapes_de_la_fiche(parcours, self.fiche.logiciel).toutes())

    def presentee(self, etape):
        if self.fiche is None:
            return etape
        return cl.etape_presentee(self.fiche.parcours, self.fiche.logiciel, etape)

    def titre_barre(self) -> str:
        logiciel = self.fiche.logiciel
        if logiciel.guide:
            return logiciel.nom
        rayon = logiciel.rayon or cl.RAYON_AUTRES
        return rayon if self.sur_principale() else f"{logiciel.nom} · {rayon}"

    def libelle_retour(self) -> str:
        if self.fiche is None:
            return "‹ Parcours"
        if self.mode_fiche() and not self.sur_principale():
            return f"‹ {self.fiche.logiciel.nom}"
        return "‹ Catalogue"

    def maj_fiche(self) -> None:
        """« En bref », préalables et compléments, d'après les états affichés."""
        page = self._page
        principale = self.sur_principale()
        logiciel = self.fiche.logiciel if self.fiche is not None else None
        faits = cl.faits(logiciel) if principale else []
        self.faits.poser(faits)
        self.faits.setVisible(bool(faits))
        if not principale:
            self.bloc_avant.setVisible(False)
            self.bloc_apres.setVisible(False)
            return
        etapes = cl.etapes_de_la_fiche(self.fiche.parcours, logiciel)
        installe = est_en_place(page._etat_affiche(logiciel.etape_principale))
        avant = [] if installe else [
            self._ligne(e) for e in etapes.avant
            if cl.a_montrer_avant(e, page._etat_affiche(e.etape_id))
        ]
        # Un complément qui ne concerne pas ce serveur (pas de puce NVIDIA) se
        # tait, avec ce qu'il était seul à exiger.
        apres = [
            self._ligne(e, foulee=e.etape_id == logiciel.foulee and not installe)
            for e in cl.complements_a_montrer(logiciel, etapes.apres, page._etat_affiche)
        ]
        self.bloc_avant.poser("À faire avant", avant)
        self.bloc_avant.setVisible(bool(avant))
        self.bloc_apres.poser(f"Avec {logiciel.nom}", apres)
        self.bloc_apres.setVisible(bool(apres))

    def _ligne(self, etape, foulee: bool = False):
        page = self._page
        etat = page._etat_affiche(etape.etape_id)
        return (
            etape.etape_id, cl.titre_simple(etape.titre),
            premiere_phrase(page._substituer(etape, etape.essentiel)),
            page._signe_etat(etat),
            foulee and not est_en_place(etat),
        )

    def barre(self, barre):
        """Barre d'action de la fiche (`core.presentation_etape.barre_fiche`)."""
        if not self.mode_fiche():
            return barre
        logiciel = self.fiche.logiciel
        return barre_fiche(
            barre, logiciel.nom, principale=self.sur_principale(),
            lecture=not logiciel.a_installer, parcours_dedie=bool(logiciel.parcours),
        )

    # ------------------------------------------------------------ gestes
    def sur_bouton(self, role: str) -> bool:
        """Boutons propres aux fiches. Vrai si le rôle a été traité ici."""
        if role == "retour_fiche":
            self.retour()
        elif role == "voir_app":
            self._page._services.open_page("apps")
        elif role == "ouvrir_parcours" and self.fiche is not None:
            self._page._ouvrir_parcours(self.fiche.logiciel.parcours)
        else:
            return False
        return True

    def avant_execution(self) -> None:
        """« Installer » : retient le complément coché, pour l'enchaîner ensuite."""
        self._foulee = None
        if self.sur_principale() and self.bloc_apres.foulee_cochee() and self.fiche.logiciel.foulee:
            self._foulee = (self._page._engine, self.fiche.logiciel.etape_principale,
                            self.fiche.logiciel.foulee)

    def _lancer_foulee(self, moteur, suite: str) -> None:
        """Lance le complément coché par le même chemin qu'un clic sur
        « Exécuter » (`InstallationPage.executer_etape`) : cible connectée,
        fenêtre de confirmation s'il écrit sur le serveur (`sensible`),
        protection de la coupure du mot de passe. L'enchaînement automatique ne
        contourne jamais ces gardes (relecture du 31/12/2026)."""
        if moteur is None or moteur is not self._page._engine:
            return
        etape = next((e for e in moteur.parcours.etapes if e.etape_id == suite), None)
        if etape is None:
            return
        self._page.executer_etape(etape, avant_execution=False)

    def sur_etat(self, etape_id: str, etat) -> None:
        """Changement d'état d'une étape du moteur courant."""
        if self._foulee is not None and etape_id == self._foulee[1]:
            moteur, _principale, suite = self._foulee
            if etat != Etat.EN_COURS:
                # Réussie : on enchaîne. Tout autre issue (échec, sudo refusé,
                # « Arrêter », non concernée) : la case ne vaut plus, sinon une
                # simple vérification plus tard la déclencherait sans clic.
                self._foulee = None
                if etat in (Etat.REUSSIE, Etat.DEJA_FAIT):
                    # Après le traitement de ce signal : le moteur a fini son étape.
                    QTimer.singleShot(0, lambda: self._lancer_foulee(moteur, suite))
        if self.mode_fiche():
            self.maj_fiche()

    # ------------------------------------------------------------ états, vérification
    def etats(self) -> dict:
        """États affichés de chaque parcours utile (témoins d'autres parcours compris)."""
        ids = set(self.parcours_ids)
        ids.update(f.logiciel.temoin.partition("/")[0] for f in self.fiches if f.logiciel.temoin)
        return {pid: self._page._etats_affiches_parcours(pid) for pid in ids}

    def resume(self):
        return cl.resume_catalogue(self.fiches, self.etats())

    def maj_vitrine(self) -> None:
        etats = self.etats()
        compte = cl.texte_compte(*cl.compter(self.fiches, etats))
        if self.en_verification:
            compte += " · vérification en cours…"
        elif self._verification_interrompue:
            compte += f" · vérification interrompue : {self._verification_interrompue}"
        else:
            # Un parcours dont rien n'est installé n'a pas de date rangée : après
            # une vérification complète, celle de la session fait foi. Sinon, la
            # plus ancienne des trois, et rien si l'une manque.
            dates = [ep.date_verification(self._page._magasin.etat(), pid)
                     for pid in self.parcours_ids]
            date = self._verifie_le or (
                min(dates, key=lambda d: d.split("/")[::-1]) if all(dates) else "")
            if date:
                compte += f" · vérifié le {date}"
        self.vitrine.maj(etats, compte)

    def verifier(self) -> None:
        """Vérifie, l'un après l'autre, les parcours qui forment le catalogue
        (lecture seule). Le moteur ne connaît qu'un parcours à la fois."""
        page = self._page
        if not page.is_connected():
            page._ouvrir_dialogue_connexion("primaire", (
                "Connectez-vous au serveur pour voir ce qui y est déjà installé."
            ))
            return
        if page._operation_en_cours():
            show_error(page, "Opération en cours",
                       "Attendez la fin de la commande en cours avant de vérifier.")
            return
        self.fiche = None
        self._verification_interrompue = ""
        self._a_verifier = [(pid, None) for pid in self.parcours_ids]
        self._a_verifier += [(pid, ids) for pid, ids in self._temoins.items()
                             if pid in page._catalogue]
        self._verifier_suivant()

    def _verifier_suivant(self) -> None:
        page = self._page
        if not self._a_verifier and self.en_verification:
            self._verifie_le = ep.date_fr(ep.maintenant_iso())
        self.en_verification, self._etapes_en_verification = (
            self._a_verifier.pop(0) if self._a_verifier else ("", None))
        self.maj_vitrine()
        if not self.en_verification:
            return
        if page._parcours_id_courant == self.en_verification and page._engine is not None:
            self.relancer_verification()
            return
        # Le moteur de ce parcours n'existe pas encore : la page lance la
        # vérification dès qu'il est construit (voir `_construire_moteur`).
        page._verifier_apres_moteur = self.en_verification
        if not page._choisir_parcours(self.en_verification):
            self._arreter_verification()

    def relancer_verification(self) -> None:
        """Vérifie le parcours en cours de vérification (moteur prêt) : tout,
        ou seulement ses étapes témoins."""
        self._page._lancer_verification(self._etapes_en_verification)

    def verification_finie(self, parcours_id: str, motif: str = "") -> bool:
        """Fin (ou panne, si `motif`) d'une vérification globale. Vrai si elle
        venait d'ici : la page n'a alors pas de bilan à montrer."""
        if not self.en_verification or parcours_id != self.en_verification:
            return False
        if motif:
            self._arreter_verification()
            self._verification_interrompue = motif
            self.maj_vitrine()
        else:
            # Hors du signal du moteur, qu'on va remplacer.
            QTimer.singleShot(0, self._verifier_suivant)
        return True

    def oublier_verification(self) -> None:
        """Le serveur visé a changé : la vérification valait pour l'ancien."""
        self._verifie_le = self._verification_interrompue = ""

    def _arreter_verification(self) -> None:
        page = self._page
        if self.en_verification and page._verifier_apres_moteur == self.en_verification:
            page._verifier_apres_moteur = ""
        verification = page._verification_globale
        if self.en_verification and verification is not None and verification[0] == self.en_verification:
            # Le moteur finit sa lecture (les états restent justes), mais sans
            # bilan à montrer sur la fiche qu'on vient d'ouvrir.
            page._verification_globale = None
        self._a_verifier, self.en_verification, self._etapes_en_verification = [], "", None

    # ------------------------------------------------------------ agencement
    def agencer_vitrine(self, largeur: int) -> None:
        self.vitrine.agencer(bp.agencement_bibliotheque(largeur).sections_empilees)
