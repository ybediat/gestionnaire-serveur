"""core/presentation_etape.py — ce que la page « Dérouler » dit d'une étape (sans Qt).

Trois questions auxquelles l'écran doit répondre d'un coup d'œil, et dont la
réponse se calcule à partir des champs que le moteur connaît déjà — aucun champ
nouveau dans les parcours :

* **Où en suis-je ?** → `situation_etape` (chapitre, numéro, total) ;
* **Qui agit, et avec quelle prudence ?** → `pastilles_etape` ;
* **Que va faire le bouton ?** → `ruban_action` (les `legende` des commandes,
  reprises en une phrase juste au-dessus du bouton, selon l'état de l'étape).

Fonctions pures : testées directement par pytest, la page ne fait que les afficher.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from core.parcours import Etape, Etat

# Au-delà, le ruban résume (« … et 2 autres ») : il doit rester d'un coup d'œil.
LIGNES_RUBAN_MAX = 3


# ============================================================================
#                              OÙ EN SUIS-JE ?
# ============================================================================
@dataclass(frozen=True)
class Situation:
    section: str    # chapitre en cours ("" si le parcours n'en a pas)
    numero: int     # rang de l'étape (1 = première), comme dans la liste
    total: int      # nombre d'étapes affichées

    def texte(self) -> str:
        rang = f"étape {self.numero} sur {self.total}"
        return f"{self.section} · {rang}" if self.section else rang.capitalize()


def situation_etape(visibles: Sequence[Etape], etape_id: str) -> Situation | None:
    """Chapitre et rang de l'étape parmi les étapes **affichées**.

    Un chapitre vaut jusqu'au prochain : seule la première étape d'un chapitre
    porte `section`. Même numérotation que la liste (`_rendre_etapes`).
    """
    section = ""
    for numero, etape in enumerate(visibles, start=1):
        if etape.section:
            section = etape.section
        if etape.etape_id == etape_id:
            return Situation(section, numero, len(visibles))
    return None


@dataclass(frozen=True)
class Chapitre:
    titre: str                    # "" : étapes d'avant le premier chapitre
    etape_ids: tuple[str, ...]


def chapitres(visibles: Sequence[Etape]) -> list[Chapitre]:
    """Les étapes affichées, regroupées par chapitre (même règle que la liste :
    un nouveau chapitre commence à l'étape qui porte un `section` différent).

    Sert au compteur « 1/2 » de chaque chapitre et à la barre de progression
    segmentée. Un parcours sans aucun chapitre donne un seul groupe.
    """
    groupes: list[tuple[str, list[str]]] = []
    for etape in visibles:
        if not groupes or (etape.section and etape.section != groupes[-1][0]):
            groupes.append((etape.section, []))
        groupes[-1][1].append(etape.etape_id)
    return [Chapitre(titre, tuple(ids)) for titre, ids in groupes]


# ============================================================================
#                  QUI AGIT, AVEC QUELLE PRUDENCE ? (pastilles)
# ============================================================================
def pastilles_etape(etape: Etape) -> tuple[str, ...]:
    """Libellés courts : qui agit (l'appli ou vous), puis les mises en garde."""
    if etape.type == "manuelle":
        pastilles = ["À faire vous-même"]
    elif etape.type == "speciale":
        pastilles = ["Geste guidé par l'appli"]
    else:
        pastilles = ["L'appli le fait"]
    if etape.optionnelle:
        pastilles.append("Optionnelle")
    if etape.sensible:
        pastilles.append("Demande confirmation")
    return tuple(pastilles)


# ============================================================================
#                   QUE VA FAIRE LE BOUTON ? (ruban d'action)
# ============================================================================
@dataclass(frozen=True)
class RubanAction:
    titre: str                 # « Exécuter va : », « À vous de jouer »…
    lignes: tuple[str, ...]    # texte brut, une idée par ligne
    principal: str             # bouton à mettre en avant : "executer" | "suivant" | "cocher" | "aucun"


_LIEN_MD = re.compile(r"\[([^\]]+)\]\([^)]*\)")


def texte_brut(markdown: str) -> str:
    """Une légende markdown en texte simple : liens réduits à leur libellé, sans
    gras ni code. Une légende tient sur une ligne (règle testée), le résultat aussi."""
    texte = _LIEN_MD.sub(r"\1", markdown or "")
    texte = texte.replace("**", "").replace("`", "")
    return " ".join(texte.split())


def _borner(lignes: list[str]) -> tuple[str, ...]:
    if len(lignes) <= LIGNES_RUBAN_MAX:
        return tuple(lignes)
    reste = len(lignes) - (LIGNES_RUBAN_MAX - 1)
    return (*lignes[: LIGNES_RUBAN_MAX - 1], f"… et {reste} autres commandes (voir ci-dessous).")


def _lignes_commandes(etape: Etape, legendes: Sequence[str]) -> list[str]:
    """Une ligne par commande : sa légende, ou à défaut un renvoi sans la recopier
    (une commande brute n'explique rien)."""
    lignes = []
    for rang in range(len(etape.commandes)):
        legende = texte_brut(legendes[rang]) if rang < len(legendes) else ""
        lignes.append(legende or f"Lance la commande {rang + 1} (voir ci-dessous).")
    return lignes


def _fin_de_parcours(titre_suivante: str | None) -> tuple[str, ...]:
    if titre_suivante:
        return (f"Prochaine étape : {titre_suivante}",)
    return ("C'était la dernière étape.",)


def ruban_action(
    etape: Etape,
    etat: Etat,
    legendes: Sequence[str] = (),
    titre_suivante: str | None = None,
) -> RubanAction:
    """Ce que le bouton principal va faire — ou, étape terminée, la suite.

    `legendes` : une par commande de l'étape, déjà passées par la substitution des
    jetons (vide si la commande n'en a pas). `titre_suivante` : titre de l'étape
    qui suit, `None` en fin de parcours.
    """
    suite = "suivant" if titre_suivante else "aucun"

    # Étape terminée : le ruban annonce la suite, le bouton « suivant » prend le relais.
    if etat == Etat.DEJA_FAIT:
        return RubanAction("Déjà en place sur ce serveur",
                           ("L'appli l'a constaté : rien à relancer.",
                            *_fin_de_parcours(titre_suivante)), suite)
    if etat == Etat.REUSSIE:
        return RubanAction("Étape réussie", _fin_de_parcours(titre_suivante), suite)
    if etat == Etat.COCHEE:
        return RubanAction("Étape faite", _fin_de_parcours(titre_suivante), suite)
    if etat == Etat.PASSEE:
        return RubanAction("Étape passée", _fin_de_parcours(titre_suivante), suite)
    if etat == Etat.NON_CONCERNEE:
        return RubanAction("Ne concerne pas ce serveur",
                           ("La condition de cette étape n'est pas remplie : rien à faire.",
                            *_fin_de_parcours(titre_suivante)), suite)

    if etat == Etat.EN_COURS:
        lignes = _lignes_commandes(etape, legendes) if etape.type == "commandes" else []
        return RubanAction("En cours…", _borner(lignes), "aucun")

    # À faire (non vérifiée, à faire, échouée).
    if etape.type == "manuelle":
        lignes = ["Suivez la consigne ci-dessus, hors de l'application."]
        if etape.blocs:
            lignes = ["Copiez les blocs ci-dessous aux endroits indiqués."]
        lignes.append("Puis cochez « C'est fait ».")
        return RubanAction("À vous de jouer", tuple(lignes), "cocher")

    titre = "Relancer va :" if etat == Etat.ECHOUEE else "Exécuter va :"
    if etape.type == "speciale":
        lignes = ["Réaliser un geste propre à l'application : lisez l'explication ci-dessus."]
    elif not etape.commandes:
        lignes = ["Cette étape n'exécute aucune commande."]
    else:
        lignes = _lignes_commandes(etape, legendes)
    lignes = list(_borner(lignes))
    if etape.sensible:
        lignes.append("Une confirmation vous sera demandée avant.")
    return RubanAction(titre, tuple(lignes), "executer")
