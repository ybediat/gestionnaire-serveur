"""core/evenements.py — historique des faits marquants (brique 24).

Pur et testable (aucun Qt). Un **événement** est un fait court, daté, écrit sur
CE PC — pas une ligne de log. Là où le journal (dock, socle) dit
« $ docker compose pull », l'historique dit « Stack nextcloud mise à jour ».

Trois différences avec le journal, qui justifient ce module séparé :

* durée de vie : le journal vit le temps d'une session, l'historique est
  **persistant** (un fichier `evenements.json` par profil de serveur) ;
* granularité : le journal trace chaque commande, l'historique les seuls faits
  marquants ;
* public : le journal est technique, l'historique est synthétique.

L'historique est **purement informatif** : aucune action, aucune commande
envoyée au serveur. La seule interaction offerte par l'interface est « ouvrir la
page d'origine ».

RÈGLE DE SÛRETÉ — un événement ne contient **jamais** de commande brute ni de
sortie serveur : seulement un libellé rédigé par la page appelante. C'est ce qui
garantit qu'un mot de passe (sudo, LUKS, Postgres) ne peut pas se retrouver dans
un fichier persistant. `ajouter` ne fait aucun filtrage magique : la
responsabilité est à l'appelant. De même, le module ne s'occupe **pas** de
l'échappement HTML — c'est l'affaire de l'affichage (voir `ui/main_window.py`).
"""
from __future__ import annotations

import csv
import io
import os
from dataclasses import dataclass
from datetime import datetime

from core.fichiers_proteges import ecrire_json, lire_json

# Les trois seuls niveaux. Un quatrième (« avertissement » ambre) est
# explicitement refusé : trois niveaux se lisent d'un coup d'œil, quatre se
# discutent à chaque appel.
NIVEAUX = ("info", "reussite", "probleme")
NIVEAU_DEFAUT = "info"

# Au-delà, les plus anciens tombent (le fichier doit rester minuscule).
MAX_EVENEMENTS = 200

# Longueurs maximales : un événement tient sur une ligne, son détail sur deux.
MAX_TITRE = 120
MAX_DETAIL = 500

# Format d'horodatage : ISO 8601 local (Europe/Paris = l'heure de ce PC),
# à la seconde. Trié lexicographiquement = trié chronologiquement.
FORMAT_HORODATAGE = "%Y-%m-%dT%H:%M:%S"

# Jours de la semaine en français (pas de dépendance à la locale du système).
_JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")


@dataclass(frozen=True)
class Evenement:
    """Un fait marquant daté.

    horodatage : ISO 8601 local, ex. « 2026-07-23T14:30:05 ».
    source     : page_id d'origine (« backups », « updates », « restauration »…).
    titre      : une ligne, ≤ MAX_TITRE caractères.
    niveau     : « info » | « reussite » | « probleme ».
    detail     : facultatif, ≤ MAX_DETAIL caractères (« 2,3 Go en 4 min »).
    """

    horodatage: str
    source: str
    titre: str
    niveau: str = NIVEAU_DEFAUT
    detail: str = ""


# ============================================================================
#                                  CHEMIN
# ============================================================================
def evenements_json_path(config) -> str:
    """Chemin de `evenements.json` dans le dossier de données du profil actif.

    Calqué sur `pg_accounts_json_path` : **un historique par serveur**. Les
    événements du serveur A n'ont rien à faire dans la vue du serveur B.
    Repli à côté de `config.json` pour une config sans profils (tests du socle).
    """
    dossier = getattr(config, "chemin_donnees_profil", None)
    if callable(dossier):
        return os.path.join(dossier(), "evenements.json")
    return os.path.join(os.path.dirname(os.path.abspath(config.path)), "evenements.json")


# ============================================================================
#                          CONSTRUCTION / NORMALISATION
# ============================================================================
def maintenant_iso(maintenant: datetime | None = None) -> str:
    """Horodatage du moment, au format attendu par `Evenement.horodatage`."""
    return (maintenant or datetime.now()).strftime(FORMAT_HORODATAGE)


def normaliser(evt: Evenement) -> Evenement:
    """Ramène un événement dans les clous : niveau connu, textes tronqués.

    Aucun filtrage de contenu : voir la règle de sûreté en tête de module.
    """
    niveau = evt.niveau if evt.niveau in NIVEAUX else NIVEAU_DEFAUT
    horodatage = (evt.horodatage or "").strip() or maintenant_iso()
    return Evenement(
        horodatage=horodatage,
        source=(evt.source or "").strip(),
        titre=" ".join((evt.titre or "").split())[:MAX_TITRE],
        niveau=niveau,
        detail=" ".join((evt.detail or "").split())[:MAX_DETAIL],
    )


def creer(source: str, titre: str, niveau: str = NIVEAU_DEFAUT, detail: str = "",
          horodatage: str | None = None) -> Evenement:
    """Fabrique un événement normalisé, horodaté à maintenant par défaut."""
    return normaliser(
        Evenement(
            horodatage=horodatage or maintenant_iso(),
            source=source,
            titre=titre,
            niveau=niveau,
            detail=detail,
        )
    )


# ============================================================================
#                          CHARGEMENT / ENREGISTREMENT
# ============================================================================
def charger(chemin: str) -> list[Evenement]:
    """Charge l'historique. Fichier absent, corrompu ou illisible → liste vide.

    Volontairement muet : un historique perdu ne doit jamais empêcher l'appli de
    démarrer — c'est une commodité, pas une donnée critique.
    """
    data = lire_json(chemin)
    if not isinstance(data, list):
        return []
    evts: list[Evenement] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        evts.append(
            normaliser(
                Evenement(
                    horodatage=str(item.get("horodatage", "") or ""),
                    source=str(item.get("source", "") or ""),
                    titre=str(item.get("titre", "") or ""),
                    niveau=str(item.get("niveau", "") or NIVEAU_DEFAUT),
                    detail=str(item.get("detail", "") or ""),
                )
            )
        )
    return trier(evts)[:MAX_EVENEMENTS]


def enregistrer(chemin: str, evts: list[Evenement]) -> None:
    """Écrit l'historique (protégé par la brique 18, jamais `open()` direct)."""
    ecrire_json(
        chemin,
        [
            {
                "horodatage": e.horodatage,
                "source": e.source,
                "titre": e.titre,
                "niveau": e.niveau,
                "detail": e.detail,
            }
            for e in evts[:MAX_EVENEMENTS]
        ],
    )


# ============================================================================
#                                  AJOUT
# ============================================================================
def ajouter(evts: list[Evenement], evt: Evenement) -> list[Evenement]:
    """Insère un événement en tête et tronque à MAX_EVENEMENTS.

    Retourne une nouvelle liste (la liste reçue n'est pas modifiée). Bête par
    construction : aucune déduplication ici, voir `ajouter_si_absent`.
    """
    return [normaliser(evt)] + list(evts)[: MAX_EVENEMENTS - 1]


def ajouter_si_absent(evts: list[Evenement], evt: Evenement) -> list[Evenement]:
    """Ajoute l'événement sauf si (source, horodatage) est déjà présent.

    Sert à la réconciliation au démarrage : les sauvegardes automatiques (cron,
    brique 15) tournent sans l'appli et leur résultat est relu à chaque
    connexion. Sans cette clé stable, relancer l'appli dix fois créerait dix
    lignes identiques.
    """
    candidat = normaliser(evt)
    for existant in evts:
        if (existant.source, existant.horodatage) == (candidat.source,
                                                      candidat.horodatage):
            return list(evts)
    return ajouter(evts, candidat)


# ============================================================================
#                             LECTURE / FILTRAGE
# ============================================================================
def _en_datetime(horodatage: str) -> datetime | None:
    """Parse un horodatage ISO. None si illisible (jamais d'exception)."""
    try:
        return datetime.fromisoformat(horodatage)
    except (TypeError, ValueError):
        return None


def filtrer(evts: list[Evenement], *, niveaux=None, sources=None,
            depuis: datetime | None = None,
            jusqu_a: datetime | None = None) -> list[Evenement]:
    """Filtre par niveaux, sources et fenêtre de temps (bornes incluses).

    Un critère à None n'est pas appliqué. Un événement dont l'horodatage est
    illisible passe les filtres de date (on préfère le montrer que le perdre).
    """
    niveaux_set = set(niveaux) if niveaux is not None else None
    sources_set = set(sources) if sources is not None else None
    retenus: list[Evenement] = []
    for evt in evts:
        if niveaux_set is not None and evt.niveau not in niveaux_set:
            continue
        if sources_set is not None and evt.source not in sources_set:
            continue
        moment = _en_datetime(evt.horodatage)
        if moment is not None:
            if depuis is not None and moment < depuis:
                continue
            if jusqu_a is not None and moment > jusqu_a:
                continue
        retenus.append(evt)
    return retenus


def resume(evts: list[Evenement], depuis: datetime | None = None) -> tuple[int, int, int]:
    """(info, réussites, problèmes) sur la période — ligne de synthèse de l'Accueil."""
    fenetre = filtrer(evts, depuis=depuis)
    return (
        sum(1 for e in fenetre if e.niveau == "info"),
        sum(1 for e in fenetre if e.niveau == "reussite"),
        sum(1 for e in fenetre if e.niveau == "probleme"),
    )


def trier(evts: list[Evenement]) -> list[Evenement]:
    """Du plus récent au plus ancien (le format ISO se trie tel quel).

    `ajouter` insère en tête sans se poser de question ; un événement
    RÉCONCILIÉ (résultat d'un cron d'hier, relu à la connexion) est donc plus
    ancien que ceux déjà en place. On remet la liste dans l'ordre avant de
    l'afficher et de l'enregistrer, pour que « les 10 derniers » le soient
    vraiment et que la troncature sacrifie bien les plus vieux.
    """
    return sorted(evts, key=lambda e: e.horodatage, reverse=True)


def sources_presentes(evts: list[Evenement]) -> list[str]:
    """Sources rencontrées, triées — alimente le filtre du dialogue complet."""
    return sorted({e.source for e in evts if e.source})


# ============================================================================
#                              DATE LISIBLE
# ============================================================================
def date_lisible(horodatage: str, maintenant: datetime | None = None) -> str:
    """Date relative courte, puis absolue au-delà de 7 jours.

    « à l'instant », « il y a 5 min », « il y a 3 h », « hier 14:30 »,
    « mardi 14:30 », puis **JJ/MM/AAAA HH:MM** (format imposé par CLAUDE.md).
    Un horodatage illisible est rendu tel quel.
    """
    moment = _en_datetime(horodatage)
    if moment is None:
        return horodatage or ""
    maintenant = maintenant or datetime.now()
    heure = moment.strftime("%H:%M")
    ecart = maintenant - moment
    secondes = ecart.total_seconds()

    if 0 <= secondes < 60:
        return "à l'instant"
    if 0 <= secondes < 3600:
        return f"il y a {int(secondes // 60)} min"

    jours = (maintenant.date() - moment.date()).days
    if jours == 0 and secondes >= 0:
        return f"il y a {int(secondes // 3600)} h"
    if jours == 1:
        return f"hier {heure}"
    if 2 <= jours <= 7:
        return f"{_JOURS[moment.weekday()]} {heure}"
    return moment.strftime("%d/%m/%Y %H:%M")


# ============================================================================
#                                  EXPORT
# ============================================================================
LIBELLES_NIVEAU = {
    "info": "info",
    "reussite": "réussite",
    "probleme": "problème",
}


def exporter_texte(evts: list[Evenement]) -> str:
    """Historique en texte simple, une ligne par événement (à coller dans une note)."""
    lignes = []
    for evt in evts:
        moment = _en_datetime(evt.horodatage)
        date = moment.strftime("%d/%m/%Y %H:%M") if moment else evt.horodatage
        ligne = f"{date}  [{LIBELLES_NIVEAU.get(evt.niveau, evt.niveau)}]  " \
                f"{evt.source} — {evt.titre}"
        if evt.detail:
            ligne += f" ({evt.detail})"
        lignes.append(ligne)
    return "\n".join(lignes) + ("\n" if lignes else "")


def exporter_csv(evts: list[Evenement]) -> str:
    """Historique en CSV (séparateur « ; », lisible par Excel en français)."""
    tampon = io.StringIO(newline="")
    writer = csv.writer(tampon, delimiter=";", lineterminator="\n")
    writer.writerow(["date", "niveau", "source", "titre", "detail"])
    for evt in evts:
        moment = _en_datetime(evt.horodatage)
        date = moment.strftime("%d/%m/%Y %H:%M") if moment else evt.horodatage
        writer.writerow([date, LIBELLES_NIVEAU.get(evt.niveau, evt.niveau),
                         evt.source, evt.titre, evt.detail])
    return tampon.getvalue()
