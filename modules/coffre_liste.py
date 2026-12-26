"""modules/coffre_liste.py — remettre la « Liste des applications du coffre ».

La liste (`elements.json` : applications, conteneurs, dossiers, bases, aucun
secret) est envoyée au coffre avec les applications. Un serveur principal
reconstruit l'a perdue, et sans elle aucune version ne peut être rapatriée :
on ne sait plus à quel conteneur ni à quelle base elle appartient.

Deux gestes s'en servent : le rebranchement du coffre (`coffre_parcours.py`,
liste la plus récente) et la page « Coffre hors-site » (`coffre.py`, liste
d'une version choisie). Ici, seulement la lecture et la fusion : chaque
appelant demande confirmation et écrit lui-même.
"""
from __future__ import annotations

from core import coffre_installation as ci
from core import coffre_restic as cr

SANS_LISTE = (
    "Aucune liste des applications n'a pu être relue dans le coffre. Recréez chaque "
    "application sur la page « Coffre hors-site » avec exactement le même nom "
    "qu'avant : ses anciennes versions se rattacheront à elle."
)


def relire_liste(ssh, reglages, actuels, suite, version: str = "latest") -> None:
    """Lit la liste rangée au coffre par le tunnel, puis appelle
    `suite(complete, ajoutes, erreur)` (`erreur` : phrase rédigée, ou "").

    `actuels` : les éléments déjà réglés ; ils ne sont jamais remplacés."""
    def apres(res):
        if res.exit_code == cr.CODE_DEJA_EN_COURS:
            suite(list(actuels), [], "Le coffre est occupé (envoi ou rapatriement en cours) : "
                                     "réessayez quand ce sera terminé.")
            return
        if ci.MARQUE_TUNNEL_KO in (res.stdout or ""):
            suite(list(actuels), [], "Le tunnel vers le second serveur ne s'ouvre pas.")
            return
        retrouves, _ignores = cr.lire_elements(res.stdout if res.exit_code == 0 else "")
        if not retrouves:
            suite(list(actuels), [], SANS_LISTE)
            return
        complete, ajoutes = cr.fusionner_elements(list(actuels), retrouves)
        suite(complete, ajoutes, "")

    ssh.run_async(ci.build_lire_liste_cmd(reglages.cible, version), apres, timeout=180,
                  resume="(relecture de la liste des applications du coffre)")


def noms(elements) -> str:
    return ", ".join(e.libelle for e in elements)
