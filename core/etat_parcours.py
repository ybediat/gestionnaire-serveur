"""core/etat_parcours.py — état des parcours gardé SUR le serveur, logique sans Qt.

Pourquoi (24/12/2026, demande de Yannis). L'avancement d'un parcours ne vivait
que dans la mémoire de la page : fermer l'appli, ou passer sur un autre PC,
faisait tout oublier. Il est désormais rangé dans le fichier d'état du serveur
(`core/etat_serveur.py`, clé `etat_parcours`), à côté des voies choisies :

    {
      "<parcours_id>": {
        "etapes": {"<etape_id>": "en_place" | "cochee" | "passee" | "a_faire"},
        "verifie_le": "2026-12-24T11:22:07Z"
      }
    }

Rien d'autre : ni secret, ni commande, ni sortie du serveur. Seulement des
identifiants et quatre valeurs possibles.

Ce que dit l'état rangé n'est qu'un SOUVENIR de la dernière vérification : il
s'affiche à l'ouverture d'un parcours (« d'après la vérification du … »), mais le
moteur ne s'en sert jamais pour sauter une étape. « Exécuter » refait toujours
condition → check, et un prérequis n'est considéré en place qu'après avoir été
revérifié (`DeroulementParcours._exec_requiert`). Seules exceptions, des
déclarations de la personne reprises telles quelles (`DeroulementParcours.amorcer`) :
- une étape à faire à la main SANS check, cochée (« C'est fait ») : elle le
  reste jusqu'à « Décocher ». AVEC check, c'est le check qui fait foi : le
  « cochee » rangé ne sert que d'affichage jusqu'à la vérification ;
- une étape passée : elle le reste tant que la personne ne l'exécute pas (ou
  ne la reprend pas). « Vérifier » ne la change qu'en « en place » si son check
  passe ; un check négatif ne la remet PAS « à faire ».

« Vérifier » corrige dans les deux sens : une étape revérifiée remplace la
valeur rangée (faite à la main entre-temps → en place ; programme désinstallé
depuis → à faire). Une PANNE n'est jamais un constat : connexion perdue, délai
dépassé, mot de passe sudo refusé (`DeroulementParcours.motif_technique`) ne
changent rien à l'état rangé.
"""
from __future__ import annotations

import copy
import re
from datetime import datetime, timezone
from typing import Any, Mapping

try:  # dates affichées dans le fuseau de l'appli
    from zoneinfo import ZoneInfo
    _FUSEAU = ZoneInfo("Europe/Paris")
except Exception:  # noqa: BLE001 - base de fuseaux absente : heure locale
    _FUSEAU = None

CLE = "etat_parcours"

EN_PLACE = "en_place"
COCHEE = "cochee"
PASSEE = "passee"
A_FAIRE = "a_faire"
VALEURS = (EN_PLACE, COCHEE, PASSEE, A_FAIRE)


class _Retirer:
    """Marqueur « retirer l'entrée » (étape non concernée, « C'est fait » annulé)."""

    def __repr__(self) -> str:  # lisible dans les messages de test
        return "RETIRER"


RETIRER = _Retirer()

# Bornes de la validation : un fichier lu sur le serveur est une donnée externe.
MAX_PARCOURS = 100
MAX_ETAPES = 300
_RE_ID = re.compile(r"[a-z0-9_]{1,64}")
_RE_HORODATAGE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_CLES_ENTREE = frozenset({"etapes", "verifie_le"})


# ============================================================================
#                        MOTEUR → ÉTAT RANGÉ (et retour)
# ============================================================================
# Par valeur de `core.parcours.Etat` (chaîne) : pas d'import du moteur ici,
# `core.etat_serveur` (qui valide la clé) reste sans Qt.
_VERS_RANGE = {
    "deja_fait": EN_PLACE,
    "reussie": EN_PLACE,
    "cochee": COCHEE,
    "passee": PASSEE,
    "a_faire": A_FAIRE,
    "echouee": A_FAIRE,
    "non_concernee": RETIRER,
    # non_verifiee, en_cours : rien n'est appris, rien ne change.
}


def valeur_rangee(etat) -> Any:
    """Ce qu'un état du moteur change à l'état rangé : une valeur de `VALEURS`,
    `RETIRER`, ou None (rien à noter)."""
    return _VERS_RANGE.get(str(getattr(etat, "value", etat) or ""))


def etat_depuis_valeur(valeur):
    """État du moteur à AFFICHER pour une valeur rangée (None si inconnue)."""
    from core.parcours import Etat  # import tardif : voir plus haut
    return {
        EN_PLACE: Etat.DEJA_FAIT,
        COCHEE: Etat.COCHEE,
        PASSEE: Etat.PASSEE,
        A_FAIRE: Etat.A_FAIRE,
    }.get(valeur)


# Valeurs que le moteur peut reprendre telles quelles : des déclarations de la
# personne, que nulle commande ne revérifierait. Tout le reste ne sert qu'à
# l'affichage.
VALEURS_A_AMORCER = frozenset({COCHEE, PASSEE})


# ============================================================================
#                                VALIDATION
# ============================================================================
def valide(valeur: Any) -> bool:
    """Contrôle strict de la clé lue sur le serveur : forme exacte, identifiants
    simples, valeurs connues, tailles bornées. Un parcours ou une étape que
    cette version ne connaît pas (écrit par une version plus récente) reste
    accepté s'il a la bonne forme : il est simplement ignoré à l'affichage, et
    gardé tel quel à la prochaine écriture."""
    if not isinstance(valeur, dict) or len(valeur) > MAX_PARCOURS:
        return False
    for parcours_id, entree in valeur.items():
        if not isinstance(parcours_id, str) or not _RE_ID.fullmatch(parcours_id):
            return False
        if not isinstance(entree, dict) or not set(entree) <= _CLES_ENTREE:
            return False
        etapes = entree.get("etapes", {})
        if not isinstance(etapes, dict) or len(etapes) > MAX_ETAPES:
            return False
        for etape_id, v in etapes.items():
            if not isinstance(etape_id, str) or not _RE_ID.fullmatch(etape_id):
                return False
            if v not in VALEURS:
                return False
        horodatage = entree.get("verifie_le", "")
        if not isinstance(horodatage, str) or (
                horodatage and not _RE_HORODATAGE.fullmatch(horodatage)):
            return False
    return True


# ============================================================================
#                              MISE À JOUR
# ============================================================================
def maintenant_iso() -> str:
    """Horodatage rangé : UTC, à la seconde (l'affichage le passe à Paris)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _etapes(etat: Mapping | None, parcours_id: str) -> dict:
    entree = (etat or {}).get(parcours_id) if isinstance(etat, Mapping) else None
    etapes = entree.get("etapes") if isinstance(entree, Mapping) else None
    return dict(etapes) if isinstance(etapes, Mapping) else {}


def appliquer(etat: Mapping | None, parcours_id: str, changements: Mapping[str, Any],
              horodatage: str = "") -> dict:
    """Nouvel état (copie) après `changements` ({etape_id: valeur | RETIRER}).

    `horodatage` (ISO UTC) : la date de vérification du parcours, posée quand
    les changements viennent d'un geste (vérifier, exécuter, cocher…). Un
    parcours qui n'a plus aucune étape notée disparaît."""
    resultat = copy.deepcopy(dict(etat)) if isinstance(etat, Mapping) else {}
    entree = resultat.get(parcours_id)
    entree = dict(entree) if isinstance(entree, Mapping) else {}
    etapes = _etapes(resultat, parcours_id)
    for etape_id, valeur in changements.items():
        if valeur is RETIRER:
            etapes.pop(etape_id, None)
        elif valeur in VALEURS:
            etapes[etape_id] = valeur
    if not etapes:
        resultat.pop(parcours_id, None)
        return resultat
    entree["etapes"] = etapes
    if horodatage:
        entree["verifie_le"] = horodatage
    resultat[parcours_id] = entree
    return resultat


def fusionner(local: Mapping | None, base: Mapping | None,
              serveur: Mapping | None) -> tuple[dict, bool]:
    """Fusion à trois, étape par étape : (résultat, valeurs de CE PC gardées).

    Même règle que `etat_serveur.fusionner_trois`, mais plus fine : deux PC qui
    vérifient deux parcours différents (ou deux étapes différentes) ne
    s'écrasent pas. Pour chaque étape :
    - ce PC l'a changée depuis la base (dernière synchronisation) : la sienne ;
    - sinon : celle du serveur (absente du serveur = retirée là-bas) ;
    - base inconnue : celle du serveur, ou celle de ce PC si le serveur n'en a pas.
    La date de vérification d'un parcours est la plus récente des deux."""
    local = local if isinstance(local, Mapping) else {}
    serveur = serveur if isinstance(serveur, Mapping) else {}
    base_connue = isinstance(base, Mapping)
    base = base if base_connue else {}
    resultat: dict = {}
    garde = False
    for parcours_id in sorted(set(local) | set(serveur) | set(base)):
        l_etapes = _etapes(local, parcours_id)
        s_etapes = _etapes(serveur, parcours_id)
        b_etapes = _etapes(base, parcours_id)
        etapes: dict = {}
        for etape_id in list(dict.fromkeys([*s_etapes, *l_etapes, *b_etapes])):
            v_local = l_etapes.get(etape_id)
            v_serveur = s_etapes.get(etape_id)
            if base_connue:
                modifiee_ici = v_local != b_etapes.get(etape_id)
            else:
                modifiee_ici = v_serveur is None
            choisie = v_local if modifiee_ici else v_serveur
            if modifiee_ici and v_local != v_serveur and base_connue:
                garde = True
            if choisie is not None:
                etapes[etape_id] = choisie
        if not etapes:
            continue
        dates = [d for d in (_date(local, parcours_id), _date(serveur, parcours_id)) if d]
        entree: dict = {"etapes": etapes}
        if dates:
            entree["verifie_le"] = max(dates)
        resultat[parcours_id] = entree
    return resultat, garde


def _date(etat: Mapping, parcours_id: str) -> str:
    entree = etat.get(parcours_id)
    valeur = entree.get("verifie_le") if isinstance(entree, Mapping) else ""
    return valeur if isinstance(valeur, str) else ""


# ============================================================================
#                                LECTURE
# ============================================================================
def valeurs_rangees(etat: Mapping | None, parcours_id: str) -> dict[str, str]:
    """{etape_id: valeur} rangées pour ce parcours (valeurs connues seulement)."""
    return {eid: v for eid, v in _etapes(etat, parcours_id).items() if v in VALEURS}


def etats_affiches(etat: Mapping | None, parcours_id: str,
                   session: Mapping | None = None) -> dict:
    """État à afficher par étape : celui constaté PENDANT la session quand il
    existe (vérifié, exécuté, coché…), sinon le souvenir rangé sur le serveur."""
    from core.parcours import Etat
    resultat = {eid: etat_depuis_valeur(v)
                for eid, v in valeurs_rangees(etat, parcours_id).items()}
    for eid, e in (session or {}).items():
        if e is not None and e != Etat.NON_VERIFIEE:
            resultat[eid] = e
    return resultat


def date_verification(etat: Mapping | None, parcours_id: str) -> str:
    """« JJ/MM/AAAA » (Europe/Paris) de la dernière vérification, ou ""."""
    return date_fr(_date(etat or {}, parcours_id) if isinstance(etat, Mapping) else "")


def _vers_local(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(_FUSEAU) if _FUSEAU is not None else moment.astimezone()


def date_fr(horodatage: str) -> str:
    """ISO UTC → « JJ/MM/AAAA » à Paris ("" si illisible)."""
    if not horodatage or not _RE_HORODATAGE.fullmatch(str(horodatage)):
        return ""
    moment = datetime.strptime(horodatage, "%Y-%m-%dT%H:%M:%SZ")
    return _vers_local(moment).strftime("%d/%m/%Y")


def date_heure_fr(moment: datetime | None) -> str:
    """« le JJ/MM/AAAA à HH:MM » à Paris ("" si inconnu)."""
    if moment is None:
        return ""
    local = _vers_local(moment)
    return f"le {local.strftime('%d/%m/%Y')} à {local.strftime('%H:%M')}"


# ============================================================================
#                      MESSAGE APRÈS « TOUT VÉRIFIER »
# ============================================================================
_FAIT = frozenset({EN_PLACE, COCHEE})


def _liste_titres(etape_ids, titres: Mapping[str, str], limite: int = 3) -> str:
    noms = [f"« {titres.get(eid, eid)} »" for eid in etape_ids]
    if len(noms) > limite:
        reste = len(noms) - limite
        return ", ".join(noms[:limite]) + f" et {reste} autre{'s' if reste > 1 else ''}"
    return ", ".join(noms)


def bilan_interruption(motif: str) -> str:
    """Message de « Tout vérifier » arrêté par une panne (connexion, sudo…)."""
    motif = (motif or "panne").rstrip(".")
    return (f"Vérification interrompue : {motif}. "
            "Rien n'a été modifié pour les étapes non vérifiées.")


def bilan_verification(avant: Mapping[str, str], apres: Mapping[str, str],
                       titres: Mapping[str, str], total: int,
                       enregistre: bool = True) -> str:
    """Ce qui a bougé entre l'état rangé avant « Tout vérifier » et après.

    `avant` / `apres` : {etape_id: valeur rangée} ; `titres` : titres lisibles ;
    `total` : étapes affichées ; `enregistre` : faux quand l'état ne peut pas
    être rangé sur ce serveur (le message le dit)."""
    trouvees = [eid for eid, v in apres.items() if v == EN_PLACE and avant.get(eid) not in _FAIT]
    revenues = [eid for eid, v in apres.items() if v == A_FAIRE and avant.get(eid) in _FAIT]
    tete = ("Vérification terminée, état du serveur mis à jour." if enregistre
            else "Vérification terminée (état non enregistré sur ce serveur).")
    if not avant or (not trouvees and not revenues):
        if avant and set(apres) <= set(avant):
            return "Vérification terminée : rien n'a changé."
        # Première vérification (ou d'étapes jamais vérifiées) : le compte.
        en_place = sum(1 for v in apres.values() if v in _FAIT)
        return f"{tete} {en_place} étape{'s' if en_place > 1 else ''} en place sur {total}."
    morceaux = [tete]
    if trouvees:
        n = len(trouvees)
        morceaux.append(f"{n} étape{'s' if n > 1 else ''} trouvée{'s' if n > 1 else ''} "
                        "déjà en place.")
    if revenues:
        n = len(revenues)
        morceaux.append(f"{n} étape{'s' if n > 1 else ''} revenue{'s' if n > 1 else ''} "
                        f"à faire : {_liste_titres(revenues, titres)}.")
    return " ".join(morceaux)
