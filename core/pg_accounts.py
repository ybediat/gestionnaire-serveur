"""core/pg_accounts.py — comptes Postgres pour les sauvegardes (brique 11).

Pur et testable (aucun Qt). Les sauvegardes Postgres (`pg_dump`, `pg_dumpall`,
dump de la base Nextcloud) tournent dans le conteneur ; il faut pouvoir dire
SOUS QUEL RÔLE, et fournir un mot de passe quand le rôle n'est pas en confiance.

Séparation des données, calquée sur le reste de l'appli :
  * le **rôle** (nom d'utilisateur) n'est pas un secret → `pg_accounts.json`,
    à côté de `config.json` (comme `services.json`) ;
  * le **mot de passe** est un secret → il vit UNIQUEMENT dans le coffre
    (`vault.enc`) sous la clé `pg_password:<id>` (voir `vault_key`). Jamais dans
    ce fichier, jamais en argument de commande, jamais au journal.

`requiert_mdp` dit si le compte a besoin d'un mot de passe (rôle protégé) ou non
(connexion locale en confiance, `trust`/`peer`). Il permet de NE PAS réclamer un
mot de passe pour un rôle qui n'en a pas, tout en sachant qu'il faut le demander
(ou le lire dans le coffre) pour un rôle qui en a un.

Ce module fournit : les modèles, `charger`/`enregistrer` (round-trip JSON
tolérant), `valider` (contrôles + messages français), `trouver`, et `vault_key`.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from core.fichiers_proteges import ecrire_json, lire_json

# Un identifiant de compte est un slug simple (sert aussi de clé de coffre).
_SLUG_RE = re.compile(r"[a-z0-9-]+")
# Nom de variable d'environnement (POSIX) : inséré tel quel dans une commande
# shell du conteneur, d'où le format strict (aucun métacaractère possible).
_ENV_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass
class PgAccount:
    """Un compte Postgres déclaré depuis l'interface (le mot de passe est ailleurs).

    `base_connexion` est la base à laquelle se connecter pour les opérations de
    niveau cluster (lister les bases, `pg_dumpall`). Elle est nécessaire quand le
    rôle n'a pas de base homonyme : sans `-d`, Postgres vise une base du nom du
    rôle (ex. « admin ») qui n'existe pas. Défaut : `postgres` (toujours présente
    dans un cluster standard). Sans effet sur le dump d'une base précise, qui se
    connecte à la base cible elle-même.

    `mdp_env` (optionnel, seulement si `requiert_mdp`) : nom d'une variable
    d'environnement DU CONTENEUR Postgres qui contient déjà le mot de passe
    (ex. `POSTGRES_PASSWORD`, injectée par le compose depuis le `.env`). Le
    secret est alors résolu par le shell du conteneur à l'exécution : l'appli ne
    le voit jamais, ne le stocke nulle part, et le compte devient utilisable par
    la sauvegarde AUTOMATIQUE (brique 15) sans écrire de secret côté serveur.
    Vide = mot de passe via le coffre / la saisie (comportement historique).
    """

    id: str
    libelle: str
    user: str
    requiert_mdp: bool = False
    base_connexion: str = "postgres"
    mdp_env: str = ""


def pg_accounts_json_path(config) -> str:
    """Chemin de `pg_accounts.json` dans le dossier de données du profil actif.

    Depuis la brique 16, les comptes suivent le serveur actif (`profils/<id>/`).
    Repli à côté de `config.json` pour une config sans profils (tests du socle).
    """
    dossier = getattr(config, "chemin_donnees_profil", None)
    if callable(dossier):
        return os.path.join(dossier(), "pg_accounts.json")
    return os.path.join(os.path.dirname(os.path.abspath(config.path)), "pg_accounts.json")


def vault_key(account_id: str) -> str:
    """Clé du coffre où est chiffré le mot de passe d'un compte."""
    return f"pg_password:{account_id}"


# ---------------------------------------------------------- chargement / écriture
def charger(path: str) -> list[PgAccount]:
    """Charge les comptes depuis un JSON. Fichier absent/illisible → liste vide."""
    data = lire_json(path)
    if not isinstance(data, list):
        return []
    comptes: list[PgAccount] = []
    for item in data:
        if isinstance(item, dict):
            comptes.append(
                PgAccount(
                    id=str(item.get("id", "")),
                    libelle=str(item.get("libelle", "")),
                    user=str(item.get("user", "")),
                    requiert_mdp=bool(item.get("requiert_mdp", False)),
                    base_connexion=str(item.get("base_connexion", "") or "postgres"),
                    mdp_env=str(item.get("mdp_env") or ""),
                )
            )
    return comptes


def enregistrer(path: str, comptes: list[PgAccount]) -> None:
    """Écrit les comptes dans un JSON (indenté, UTF-8). Aucun secret n'y figure."""
    data = [
        {
            "id": c.id,
            "libelle": c.libelle,
            "user": c.user,
            "requiert_mdp": c.requiert_mdp,
            "base_connexion": c.base_connexion or "postgres",
            "mdp_env": c.mdp_env or "",
        }
        for c in comptes
    ]
    ecrire_json(path, data)


def slug_depuis(libelle: str, existants: list[str]) -> str:
    """Fabrique un identifiant slug unique à partir d'un libellé.

    Minuscules, non-alphanum → tirets, tirets de bord retirés. Vide → « compte ».
    Un suffixe -2, -3… est ajouté tant que l'id est déjà dans `existants`.
    """
    base = re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", libelle.lower())).strip("-")
    base = base or "compte"
    candidat = base
    n = 2
    while candidat in existants:
        candidat = f"{base}-{n}"
        n += 1
    return candidat


def trouver(comptes: list[PgAccount], account_id: str) -> PgAccount | None:
    """Retourne le compte d'identifiant donné, ou None (id vide → None)."""
    if not account_id:
        return None
    for compte in comptes:
        if compte.id == account_id:
            return compte
    return None


# ---------------------------------------------------------------- validation
def valider(comptes: list[PgAccount]) -> list[str]:
    """Valide une liste de comptes. Retourne les erreurs (français), vide si OK."""
    erreurs: list[str] = []
    vus: dict[str, int] = {}

    for index, compte in enumerate(comptes):
        etiquette = compte.libelle.strip() or compte.id.strip() or f"n°{index + 1}"
        prefixe = f"Compte « {etiquette} »"

        if not compte.id or not _SLUG_RE.fullmatch(compte.id):
            erreurs.append(
                f"{prefixe} : l'identifiant doit être un slug [a-z0-9-] non vide."
            )
        else:
            vus[compte.id] = vus.get(compte.id, 0) + 1

        if not compte.libelle.strip():
            erreurs.append(f"{prefixe} : le libellé est obligatoire.")
        if not compte.user.strip():
            erreurs.append(f"{prefixe} : le nom d'utilisateur (rôle) est obligatoire.")
        if compte.mdp_env:
            if not _ENV_RE.fullmatch(compte.mdp_env):
                erreurs.append(
                    f"{prefixe} : « {compte.mdp_env} » n'est pas un nom de variable "
                    "d'environnement valide (lettres, chiffres et _, sans espace)."
                )
            if not compte.requiert_mdp:
                erreurs.append(
                    f"{prefixe} : la variable d'environnement n'a de sens que pour "
                    "un rôle qui nécessite un mot de passe."
                )

    for id_compte, compte_n in vus.items():
        if compte_n > 1:
            erreurs.append(
                f"L'identifiant « {id_compte} » est utilisé par plusieurs comptes "
                "(il doit être unique)."
            )

    return erreurs
