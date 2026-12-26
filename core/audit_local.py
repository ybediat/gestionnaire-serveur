"""core/audit_local.py — données locales de la page Audit (brique 32).

Deux informations de l'audit ne vivent pas sur le serveur :

* la **liste des domaines** dont on surveille le certificat — il n'y a aucune
  découverte automatique (pas d'API NPM : hors périmètre du projet, cf. PLAN),
  donc c'est une saisie de l'utilisateur ;
* l'**occupation du disque au précédent audit**, sans quoi la règle
  `croissance_disque` n'aurait rien à comparer et ne pourrait afficher qu'un
  pourcentage instantané — or c'est une tendance qui permet d'anticiper ;
* la **taille de chaque service au précédent audit** et les **seuils** déclarés
  (brique 71) : mêmes raisons, un cran plus bas. Le seuil est une intention de
  l'utilisateur (« WordPress ne devrait pas dépasser 20 Go »), pas une donnée du
  serveur — il n'y a rien à découvrir automatiquement.

Ce sont des données **par profil de serveur** : les domaines du serveur A n'ont
rien à faire dans l'audit du serveur B. Elles suivent donc exactement le chemin
de `core/evenements.py` — dossier du profil actif, et écriture par
`core.fichiers_proteges.ecrire_json` (protection DPAPI de la brique 18), jamais
un `open()` direct.

Aucun secret ici : des noms de domaine et des pourcentages. La protection sert
à la cohérence du dossier de données, pas à la confidentialité.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime

from core.fichiers_proteges import ecrire_json, lire_json

# Format d'horodatage : identique à celui de la brique 24, pour que les deux
# fichiers du profil se lisent de la même façon.
FORMAT_HORODATAGE = "%Y-%m-%dT%H:%M:%S"

# Garde-fous de saisie : un domaine est un nom d'hôte, pas une URL.
MAX_DOMAINES = 50


@dataclass
class EtatAudit:
    """Ce que l'audit se rappelle d'une fois sur l'autre."""

    domaines: list[str] = field(default_factory=list)
    # {point de montage: pourcentage} au dernier audit.
    occupation: dict[str, int] = field(default_factory=dict)
    # Date du dernier audit ayant enregistré une occupation (ISO 8601 local).
    date_occupation: str = ""
    # Brique 71 — {nom du service: octets} à la dernière mesure, sa date, et
    # les seuils déclarés par l'utilisateur (octets ; absent ou 0 = aucun).
    tailles: dict[str, int] = field(default_factory=dict)
    date_tailles: str = ""
    seuils: dict[str, int] = field(default_factory=dict)


def audit_json_path(config) -> str:
    """Chemin de `audit.json` dans le dossier de données du profil actif.

    Repli à côté de `config.json` pour une configuration sans profils (tests du
    socle) — même stratégie que `evenements_json_path`.
    """
    dossier = getattr(config, "chemin_donnees_profil", None)
    if callable(dossier):
        return os.path.join(dossier(), "audit.json")
    chemin = getattr(config, "path", "") or ""
    return os.path.join(os.path.dirname(os.path.abspath(chemin)), "audit.json")


def normaliser_domaine(brut: str) -> str:
    """Ramène une saisie à un nom d'hôte utilisable, ou "" si inexploitable.

    L'utilisateur colle presque toujours une URL complète : on accepte
    `https://cloud.exemple.fr/apps/files` et on en garde `cloud.exemple.fr`.
    Refuser la saisie aurait été formellement correct et pratiquement pénible.
    """
    texte = (brut or "").strip().lower()
    if not texte:
        return ""
    for prefixe in ("https://", "http://"):
        if texte.startswith(prefixe):
            texte = texte[len(prefixe):]
    texte = texte.split("/")[0].split("?")[0]
    texte = texte.split("@")[-1]        # un éventuel « user@hôte »
    texte = texte.split(":")[0]         # un éventuel « :443 »
    texte = texte.strip(". ")
    if not texte or " " in texte or "." not in texte:
        return ""
    # Un nom d'hôte ne contient que lettres, chiffres, tirets et points.
    if any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-." for c in texte):
        return ""
    return texte


def charger(chemin: str) -> EtatAudit:
    """Charge l'état local. Fichier absent, corrompu ou illisible → état vide.

    Volontairement muet : une page d'audit ne doit jamais empêcher l'appli de
    démarrer, et la perte de ces données coûte au pire un audit sans tendance.
    """
    data = lire_json(chemin)
    if not isinstance(data, dict):
        return EtatAudit()
    domaines: list[str] = []
    for item in data.get("domaines", []) or []:
        nom = normaliser_domaine(str(item))
        if nom and nom not in domaines:
            domaines.append(nom)
    return EtatAudit(
        domaines=domaines[:MAX_DOMAINES],
        occupation=_dict_entiers(data.get("occupation")),
        date_occupation=str(data.get("date_occupation", "") or ""),
        tailles=_dict_entiers(data.get("tailles")),
        date_tailles=str(data.get("date_tailles", "") or ""),
        seuils=_dict_entiers(data.get("seuils")),
    )


def _dict_entiers(brut) -> dict[str, int]:
    """`{clé: entier}` d'un dict venu du fichier ; ce qui n'est pas lisible saute.

    Trois champs partagent cette forme (occupation, tailles, seuils) : une seule
    lecture tolérante pour les trois, plutôt que trois boucles jumelles.
    """
    resultat: dict[str, int] = {}
    if not isinstance(brut, dict):
        return resultat
    for cle, valeur in brut.items():
        try:
            resultat[str(cle)] = int(valeur)
        except (TypeError, ValueError):
            continue
    return resultat


def enregistrer(chemin: str, etat: EtatAudit) -> None:
    """Écrit l'état local (protégé brique 18, jamais `open()` direct)."""
    ecrire_json(chemin, {
        "domaines": list(etat.domaines)[:MAX_DOMAINES],
        "occupation": {str(k): int(v) for k, v in etat.occupation.items()},
        "date_occupation": etat.date_occupation,
        "tailles": {str(k): int(v) for k, v in etat.tailles.items()},
        "date_tailles": etat.date_tailles,
        "seuils": {str(k): int(v) for k, v in etat.seuils.items()},
    })


def ajouter_domaine(etat: EtatAudit, brut: str) -> bool:
    """Ajoute un domaine normalisé. False si vide, invalide ou déjà présent."""
    nom = normaliser_domaine(brut)
    if not nom or nom in etat.domaines or len(etat.domaines) >= MAX_DOMAINES:
        return False
    etat.domaines.append(nom)
    return True


def retirer_domaine(etat: EtatAudit, nom: str) -> bool:
    """Retire un domaine. False s'il n'y était pas."""
    cible = normaliser_domaine(nom)
    if cible not in etat.domaines:
        return False
    etat.domaines.remove(cible)
    return True


def memoriser_occupation(etat: EtatAudit, lignes, maintenant: datetime | None = None) -> None:
    """Enregistre l'occupation courante pour la comparaison du prochain audit.

    `lignes` : les `LigneDf` de `core.diagnostic.parse_df`. On ne garde QUE le
    pourcentage par point de montage — pas les tailles, qui ne serviraient à
    rien de plus et grossiraient un fichier qu'on veut minuscule.
    """
    etat.occupation = {ligne.target: int(ligne.pct) for ligne in lignes}
    etat.date_occupation = (maintenant or datetime.now()).strftime(FORMAT_HORODATAGE)


def memoriser_tailles(etat: EtatAudit, mesures, maintenant: datetime | None = None) -> None:
    """Enregistre la taille des services pour la comparaison du prochain audit.

    `mesures` : les couples `(nom, octets)` de `core.diagnostic.parse_du_octets`.
    Jumelle de `memoriser_occupation` — même fichier, même horodatage.
    """
    etat.tailles = {str(nom): int(octets) for nom, octets in mesures}
    etat.date_tailles = (maintenant or datetime.now()).strftime(FORMAT_HORODATAGE)


def definir_seuil(etat: EtatAudit, nom: str, octets: int) -> bool:
    """Pose (ou remplace) le seuil d'un service. False si la saisie n'a pas de sens.

    Un seuil nul ou négatif n'est pas un seuil : c'est un retrait, et il vaut
    mieux le dire à l'appelant que d'enregistrer un 0 qui se lirait « 0 octet
    autorisé » au prochain audit.
    """
    cible = (nom or "").strip()
    if not cible or int(octets) <= 0:
        return False
    etat.seuils[cible] = int(octets)
    return True


def retirer_seuil(etat: EtatAudit, nom: str) -> bool:
    """Retire le seuil d'un service. False s'il n'y en avait pas."""
    cible = (nom or "").strip()
    if cible not in etat.seuils:
        return False
    del etat.seuils[cible]
    return True


def date_lisible(horodatage: str) -> str:
    """Horodatage ISO → JJ/MM/AAAA (format imposé par CLAUDE.md). "" si illisible."""
    try:
        return datetime.fromisoformat(horodatage).strftime("%d/%m/%Y")
    except (TypeError, ValueError):
        return ""
