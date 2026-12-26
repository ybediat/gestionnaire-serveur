"""Manifeste portable d'un jeu de sauvegarde.

Le manifeste transporte la recette nécessaire à la reprise, jamais ses secrets.
Les empreintes restent dans un fichier SHA-256 standard, vérifiable sans l'appli.
"""
from __future__ import annotations

import json
import hashlib
import os
import posixpath
import re
import shlex

from core import backup_sources, pg_accounts


FORMAT = "gestionnaire-backup"
VERSION = 1
SUFFIXE_MANIFESTE = ".backup.json"
SUFFIXE_EMPREINTES = ".sha256"
SUFFIXE_PAQUET = ".gsbackup"
# Compose et .env d'origine : remis en place à part, jamais « restaurés ».
ROLE_STACK = "stack"
_ID_RE = re.compile(r"[a-z0-9-]+")
_SHA_LINE_RE = re.compile(r"([0-9a-fA-F]{64}) [ *]([^/\\]+)")


def nom_manifeste(source_id: str, horodatage: str) -> str:
    return f"{source_id}_{horodatage}{SUFFIXE_MANIFESTE}"


def nom_empreintes(source_id: str, horodatage: str) -> str:
    return f"{source_id}_{horodatage}{SUFFIXE_EMPREINTES}"


def nom_paquet(source_id: str, horodatage: str) -> str:
    return f"{source_id}_{horodatage}{SUFFIXE_PAQUET}"


# Paquet PARTIEL : fait à la main avec une partie seulement de la source (une
# base choisie, la base sans les fichiers…). Même nom que le paquet complet,
# marqué avant l'extension : il reste un `.gsbackup` (page Restauration), mais
# ne compte ni dans la rotation ni comme « sauvegarde à jour » (relecture du
# 21/12/2026 : deux dumps manuels d'une base poussaient les paquets complets
# hors de la rotation). « Ce qui est fait à la main se supprime à la main. »
MARQUE_PARTIEL = ".partiel"


def nom_paquet_partiel(source_id: str, horodatage: str) -> str:
    return f"{source_id}_{horodatage}{MARQUE_PARTIEL}{SUFFIXE_PAQUET}"


def est_paquet_complet(nom: str, source_id: str) -> bool:
    """Vrai pour `<source_id>_<AAAAMMJJ-HHMMSS>.gsbackup`, le paquet complet
    écrit par la sauvegarde d'une source (page Sauvegardes ou nuit)."""
    return bool(re.fullmatch(
        re.escape(source_id) + r"_\d{8}-\d{6}" + re.escape(SUFFIXE_PAQUET), nom or ""))


def motif_paquet(source_id: str) -> str:
    """Motif `fnmatch` (nom de fichier) de TOUS les paquets d'une source.

    Définition unique du nom des paquets d'une source, réutilisée par la
    rotation interactive (`modules/backups.py`) ET par le script cron généré
    (`modules/planificateur.py`) — sans elle, les deux formulaient chacune le
    même motif séparément, avec le risque de diverger silencieusement si le
    format `.gsbackup` change un jour.

    Horodatage exact (`????????-??????`) : un paquet partiel
    (`nom_paquet_partiel`) n'y correspond pas, il reste hors rotation."""
    return f"{source_id}_????????-??????{SUFFIXE_PAQUET}"


def construire(source, *, horodatage: str, serveur: str,
                artefacts: list[dict], empreintes: str, compte=None) -> dict:
    """Construit un manifeste sans jamais résoudre les variables secrètes."""
    manifeste = {
        "format": FORMAT,
        "version": VERSION,
        "backup_id": f"{source.id}-{horodatage}",
        "horodatage": horodatage,
        "serveur_origine": str(serveur or ""),
        "source": backup_sources.en_dict(source),
        "artefacts": [dict(item) for item in artefacts],
        "empreintes": empreintes,
    }
    if compte is not None:
        manifeste["compte_postgres"] = {
            "id": compte.id,
            "libelle": compte.libelle,
            "user": compte.user,
            "requiert_mdp": bool(compte.requiert_mdp),
            "base_connexion": compte.base_connexion or "postgres",
            "mdp_env": compte.mdp_env or "",
        }
    return manifeste


def en_json(manifeste: dict) -> str:
    return json.dumps(manifeste, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def lire(texte: str) -> dict | None:
    """Lit strictement notre format ; un manifeste étranger devient ``None``."""
    try:
        data = json.loads(texte)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("format") != FORMAT or data.get("version") != VERSION:
        return None
    source = backup_sources.depuis_dict(data.get("source"))
    if source is None or not _ID_RE.fullmatch(source.id or ""):
        return None
    artefacts = data.get("artefacts")
    if not isinstance(artefacts, list) or not artefacts:
        return None
    for item in artefacts:
        if not isinstance(item, dict):
            return None
        nom = str(item.get("fichier") or "")
        if not nom or nom != posixpath.basename(nom):
            return None
    empreintes = str(data.get("empreintes") or "")
    if not empreintes or empreintes != posixpath.basename(empreintes):
        return None
    data["source"] = backup_sources.en_dict(source)
    if "compte_postgres" in data and compte_postgres(data) is None:
        return None
    return data


def noms_restaurables(manifeste: dict) -> set[str]:
    """Fichiers que la page Restauration propose : tous, sauf compose et .env."""
    return {i["fichier"] for i in manifeste["artefacts"] if i.get("role") != ROLE_STACK}


def stack_embarquee(manifeste: dict) -> tuple[str, str]:
    """(archive, nom du dossier de la stack), ("", "") si le jeu n'en a pas ou
    si le nom du dossier n'est pas un nom simple."""
    archives = [i["fichier"] for i in manifeste["artefacts"] if i.get("role") == ROLE_STACK]
    nom = posixpath.basename(str(manifeste.get("dossier_stack") or "").rstrip("/"))
    if len(archives) != 1 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", nom):
        return "", ""
    return archives[0], nom


def compte_postgres(manifeste: dict):
    """Compte non secret embarqué, ou ``None`` s'il est absent/invalide."""
    raw = (manifeste or {}).get("compte_postgres")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        return None
    compte = pg_accounts.PgAccount(
        id=str(raw.get("id") or ""),
        libelle=str(raw.get("libelle") or ""),
        user=str(raw.get("user") or ""),
        requiert_mdp=bool(raw.get("requiert_mdp", False)),
        base_connexion=str(raw.get("base_connexion") or "postgres"),
        mdp_env=str(raw.get("mdp_env") or ""),
    )
    return None if pg_accounts.valider([compte]) else compte


def build_verifier_empreintes_cmd(dossier: str, empreintes: str) -> str:
    """Vérifie l'ensemble du jeu depuis son fichier d'empreintes standard."""
    if empreintes != posixpath.basename(empreintes) or not empreintes:
        raise ValueError("nom de fichier d'empreintes invalide")
    return (
        f"cd {shlex.quote(dossier)} && "
        f"sha256sum -c -- {shlex.quote(empreintes)} > /dev/null"
    )


def build_ecrire_empreintes_cmd(dossier: str, fichiers: list[str], destination: str) -> str:
    """Écrit atomiquement un fichier compatible avec ``sha256sum -c``."""
    noms = [posixpath.basename(f) for f in fichiers]
    if not noms or any(not n or "/" in n for n in noms):
        raise ValueError("artefacts invalides pour les empreintes")
    if posixpath.dirname(destination) != posixpath.normpath(dossier):
        raise ValueError("le fichier d'empreintes doit rester dans le jeu")
    temporaire = "." + posixpath.basename(destination) + ".part"
    args = " ".join(shlex.quote(nom) for nom in noms)
    return (
        f"cd {shlex.quote(dossier)} && umask 077 && "
        f"sha256sum -- {args} > {shlex.quote(temporaire)} && "
        f"mv -- {shlex.quote(temporaire)} {shlex.quote(posixpath.basename(destination))}"
    )


def build_ecrire_manifeste_cmd(destination: str) -> str:
    """Reçoit le JSON sur stdin, puis publie le manifeste atomiquement."""
    dossier = posixpath.dirname(destination)
    final = posixpath.basename(destination)
    temporaire = "." + final + ".part"
    return (
        f"cd {shlex.quote(dossier)} && umask 077 && "
        f"cat > {shlex.quote(temporaire)} && mv -- {shlex.quote(temporaire)} {shlex.quote(final)}"
    )


def build_creer_paquet_cmd(dossier: str, fichiers: list[str], destination: str) -> str:
    """Assemble et vérifie un paquet unique, puis retire ses pièces détachées."""
    noms = [posixpath.basename(path) for path in fichiers]
    if not noms or any(not nom or "/" in nom for nom in noms):
        raise ValueError("fichiers invalides pour le paquet")
    if posixpath.dirname(destination) != posixpath.normpath(dossier):
        raise ValueError("le paquet doit rester dans le dossier de la source")
    final = posixpath.basename(destination)
    temporaire = "." + final + ".part"
    args = " ".join(shlex.quote(nom) for nom in noms)
    q_tmp = shlex.quote(temporaire)
    q_final = shlex.quote(final)
    return (
        f"cd {shlex.quote(dossier)} && umask 077 && "
        f"tar -cf {q_tmp} -- {args} && tar -tf {q_tmp} > /dev/null && "
        f"mv -- {q_tmp} {q_final} && {{ rm -f -- {args} || true; }}"
    )


def build_lire_manifeste_paquet_cmd(paquet: str) -> str:
    """Lit l'unique manifeste racine d'un paquet produit par l'application."""
    return (
        f"tar -tf {shlex.quote(paquet)} | "
        "awk '/^[^/]+\\.backup\\.json$/ {n++; f=$0} END {if(n==1) print f; else exit 1}'"
    )


def build_extraire_paquet_cmd(paquet: str, dossier: str, membres: list[str]) -> str:
    """Extrait seulement des noms racine validés dans une zone temporaire."""
    noms = [str(nom) for nom in membres]
    if not noms or any(nom != posixpath.basename(nom) or not nom for nom in noms):
        raise ValueError("membre de paquet invalide")
    args = " ".join(shlex.quote(nom) for nom in noms)
    return (
        f"mkdir -p {shlex.quote(dossier)} && chmod 700 {shlex.quote(dossier)} && "
        f"tar -xf {shlex.quote(paquet)} -C {shlex.quote(dossier)} -- {args}"
    )


# ----------------------------------------------------------------------------
# Lecture SANS extraction : `<dossier>/<nom>.gsbackup/<membre>` désigne un
# fichier resté dans son paquet. Réservé aux paquets du coffre, qui peuvent être
# trop gros pour qu'on en garde une seconde copie.
# ----------------------------------------------------------------------------
def separer_membre(chemin: str) -> tuple[str, str]:
    """(paquet, membre) d'un tel chemin, ("", "") pour un fichier ordinaire."""
    paquet, membre = posixpath.split(chemin or "")
    return (paquet, membre) if membre and paquet.endswith(SUFFIXE_PAQUET) else ("", "")


def build_lire_membre_cmd(chemin: str) -> str:
    """Écrit le contenu du membre sur la sortie standard."""
    paquet, membre = separer_membre(chemin)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", membre):
        raise ValueError("membre de paquet invalide")
    return f"tar --occurrence=1 -xOf {shlex.quote(paquet)} -- {shlex.quote(membre)}"


def build_gunzip_cmd(chemin: str) -> str:
    """Contenu décompressé, que le fichier soit seul ou dans son paquet."""
    if separer_membre(chemin)[0]:
        return f"{build_lire_membre_cmd(chemin)} | gunzip -c"
    return f"gunzip -c {shlex.quote(chemin)}"


def build_donner_en_entree_cmd(programme: str, chemin: str) -> str:
    """`programme` avec le fichier en entrée ; le code rendu est le sien."""
    if separer_membre(chemin)[0]:
        return f"{build_lire_membre_cmd(chemin)} | {programme}"
    return f"{programme} < {shlex.quote(chemin)}"


def build_verifier_membre_cmd(chemin: str) -> str:
    """Compare le membre, relu en entier, à son empreinte rangée dans le paquet."""
    paquet, membre = separer_membre(chemin)
    empreintes = posixpath.basename(paquet).removesuffix(SUFFIXE_PAQUET) + SUFFIXE_EMPREINTES
    attendue = (build_lire_membre_cmd(posixpath.join(paquet, empreintes))
                + " | awk " + shlex.quote(f'$2 == "{membre}" {{ print $1 }}'))
    return (f'S=$( {build_lire_membre_cmd(chemin)} | sha256sum | cut -c 1-64) && '
            f'[ "$S" = "$( {attendue} )" ]')


def valider_listing_paquet(listing: str) -> tuple[list[str], str]:
    """Refuse chemins, doublons et paquets sans manifeste unique."""
    membres = [ligne.strip() for ligne in (listing or "").splitlines() if ligne.strip()]
    if (not membres or len(set(membres)) != len(membres)
            or any(nom != posixpath.basename(nom) for nom in membres)):
        raise ValueError("contenu du paquet invalide")
    manifestes = [nom for nom in membres if nom.endswith(SUFFIXE_MANIFESTE)]
    if len(manifestes) != 1:
        raise ValueError("le paquet doit contenir un manifeste unique")
    return membres, manifestes[0]


def valider_membres_manifeste(manifeste: dict, membres: list[str],
                              nom_manifeste: str) -> list[str]:
    """Vérifie que le paquet ne contient que le jeu annoncé par son manifeste."""
    attendu = [item["fichier"] for item in manifeste["artefacts"]]
    attendu += [manifeste["empreintes"], nom_manifeste]
    if set(attendu) != set(membres) or len(attendu) != len(membres):
        raise ValueError("le contenu du paquet ne correspond pas à son manifeste")
    return attendu


def verifier_jeu_local(chemin_manifeste: str, annule=None) -> tuple[dict, list[str]]:
    """Valide un jeu portable sur le poste et retourne ses fichiers à envoyer.

    Les noms proviennent du manifeste mais restent strictement dans son dossier.
    Tous les artefacts déclarés doivent être couverts par le fichier SHA-256.
    """
    try:
        with open(chemin_manifeste, "r", encoding="utf-8") as flux:
            manifeste = lire(flux.read())
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"manifeste illisible : {exc}") from exc
    if manifeste is None:
        raise ValueError("format de manifeste inconnu ou invalide")

    dossier = os.path.dirname(os.path.abspath(chemin_manifeste))
    chemin_sha = os.path.join(dossier, manifeste["empreintes"])
    try:
        with open(chemin_sha, "r", encoding="utf-8") as flux:
            lignes = flux.read().splitlines()
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"fichier d’empreintes illisible : {exc}") from exc

    empreintes = {}
    for ligne in lignes:
        match = _SHA_LINE_RE.fullmatch(ligne)
        if match is None or match.group(2) in empreintes:
            raise ValueError("fichier d’empreintes invalide")
        empreintes[match.group(2)] = match.group(1).lower()

    chemins = []
    for artefact in manifeste["artefacts"]:
        if annule is not None and annule():
            raise ValueError("validation annulée")
        nom = artefact["fichier"]
        attendu = empreintes.get(nom)
        if attendu is None:
            raise ValueError(f"empreinte absente pour {nom}")
        chemin = os.path.join(dossier, nom)
        digest = hashlib.sha256()
        try:
            with open(chemin, "rb") as flux:
                for bloc in iter(lambda: flux.read(1024 * 1024), b""):
                    if annule is not None and annule():
                        raise ValueError("validation annulée")
                    digest.update(bloc)
        except OSError as exc:
            raise ValueError(f"artefact illisible : {nom} ({exc})") from exc
        if digest.hexdigest() != attendu:
            raise ValueError(f"empreinte incorrecte pour {nom}")
        chemins.append(chemin)

    return manifeste, chemins + [chemin_sha, os.path.abspath(chemin_manifeste)]
