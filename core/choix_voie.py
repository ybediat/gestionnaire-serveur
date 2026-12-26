"""core/choix_voie.py — présentation du choix de voie d'un parcours (sans Qt).

Un parcours à embranchement (ex. « Accéder à ses services » : VPN seul,
Pangolin, NPM + VPN + Authelia) se déroule dans UNE voie, choisie par la
personne et mémorisée par serveur. La page ne choisit jamais à sa place : la
détection (`Voie.detection`, lecture seule) sert seulement à mettre une voie en
avant dans le carrefour, ou à signaler qu'une AUTRE voie que celle retenue
semble déjà installée sur le serveur.

Ce module calcule ce que la page affiche, pour que ces règles soient testables
sans widgets.
"""
from __future__ import annotations

from dataclasses import dataclass

from core.parcours import Parcours, etapes_de_la_voie


@dataclass(frozen=True)
class CarteVoie:
    """Une carte du carrefour."""
    voie_id: str
    titre: str
    resume: str
    nb_etapes: int
    badge: str          # « Déjà sur ce serveur », « Conseillée » ou ""
    en_avant: bool      # carte mise en avant (bordure, bouton principal)
    libelle_bouton: str


def cartes_carrefour(parcours: Parcours, detectee: str = "") -> list[CarteVoie]:
    """Cartes du carrefour, la voie mise en avant en premier.

    Mise en avant : la voie détectée sur le serveur, sinon la voie
    recommandée. L'ordre des autres suit celui du parcours (tri stable).
    Le nombre d'étapes compte le tronc commun avec la voie : c'est ce que la
    personne aura à dérouler si elle la prend."""
    emb = parcours.embranchement
    if emb is None:
        return []
    detectee = detectee if emb.voie(detectee) else ""
    en_avant = detectee or (emb.recommandee if emb.voie(emb.recommandee) else "")
    cartes = []
    for v in sorted(emb.voies, key=lambda v: v.voie_id != en_avant):
        if v.voie_id == detectee:
            badge = "Déjà sur ce serveur"
        elif v.voie_id == emb.recommandee and not detectee:
            badge = "Conseillée"
        else:
            badge = ""
        cartes.append(CarteVoie(
            voie_id=v.voie_id,
            titre=v.titre,
            resume=v.resume,
            nb_etapes=len(etapes_de_la_voie(parcours, v.voie_id)),
            badge=badge,
            en_avant=v.voie_id == en_avant,
            libelle_bouton=(
                "Reprendre cette voie" if v.voie_id == detectee else "Prendre cette voie"
            ),
        ))
    return cartes


def alerte_autre_voie(parcours: Parcours, retenue: str, detectee: str) -> str:
    """Message quand le serveur montre une AUTRE voie que celle retenue ("" sinon).

    Ex. : la voie retenue est Pangolin (choix d'un essai précédent) alors que
    NPM est installé. On le dit, sans rien changer : c'est à la personne de
    décider (bouton « Prendre cette voie » à côté)."""
    emb = parcours.embranchement
    if emb is None:
        return ""
    v_retenue = emb.voie(retenue)
    v_detectee = emb.voie(detectee)
    if v_retenue is None or v_detectee is None or v_retenue is v_detectee:
        return ""
    return (
        f"« {v_detectee.titre} » semble déjà installé sur ce serveur, alors que "
        f"la voie retenue est « {v_retenue.titre} »."
    )
