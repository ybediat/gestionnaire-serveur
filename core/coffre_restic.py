"""core/coffre_restic.py — coffre hors-site chiffré (restic + rest-server).

Système À PART de la copie rsync vers le second serveur (`core/backup_distant.py`),
qu'il ne modifie pas : choix de Yannis du 19/12/2026, « une option à côté, pas
une couche par-dessus ». Il a son propre compte sur le second serveur
(`resticdrop`), son propre dossier sur le principal (`~/.coffre-hors-site/`),
sa propre liste de ce qu'il envoie et son propre script de nuit.

Fonctions PURES (aucun Qt, aucun SSH), comme `core/backup_distant.py` : elles
construisent des commandes shell et lisent des sorties. Les pages et le
parcours les exécutent.

Principe :
  * sur le second serveur, rest-server tourne en `--append-only
    --private-repos`, publié sur 127.0.0.1 seulement : le principal peut
    AJOUTER des versions, jamais en effacer ni en modifier ;
  * le principal l'atteint par un tunnel SSH ouvert avec une clé dédiée, que
    le second serveur limite au seul port de rest-server (`permitopen`, pas
    de shell) ;
  * deux formes du MÊME restic sur le principal : le conteneur officiel lit
    les volumes (`--volumes-from`, il est root), le binaire officiel posé dans
    `~/.coffre-hors-site/bin/` fait les dumps (`--stdin-from-command` lance
    `docker exec`, impossible depuis le conteneur) ;
  * le nettoyage (`forget --prune`) et le contrôle d'intégrité tournent
    UNIQUEMENT sur le second serveur, directement sur les fichiers du dépôt.
    Côté principal, aucune commande ne contient `forget` ni `prune` :
    `_arguments` contrôle chaque argument de restic, et
    `verifier_commande_principal` relit chaque commande produite ici (et le
    script de nuit qui les assemble), mot par mot.

Secrets : le mot de passe du dépôt et celui de rest-server ne passent JAMAIS
en argument. Ils vivent dans des fichiers chmod 600 (`--password-file`,
`--env-file`), écrits par stdin (`build_ecrire_fichier_cmd`).
"""
from __future__ import annotations

import json
import posixpath
import re
import secrets
import shlex
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime

from core import chemins_serveur
from core.backup_distant import lire_cles_hote, lire_etat_envoi  # noqa: F401 (réexport)
from core.maria_admin import maria_exec
from core.postgres_admin import ENV_NAME_RE, pg_exec, pg_user_flag

# ============================================================================
#                                CONSTANTES
# ============================================================================

# Versions ÉPINGLÉES partout (principal, second serveur) : un dépôt écrit par
# une version récente peut refuser une version plus ancienne. Mise à jour sur
# décision seulement, jamais `latest`.
VERSION_RESTIC = "0.19.1"
IMAGE_RESTIC = f"restic/restic:{VERSION_RESTIC}"
IMAGE_REST_SERVER = "restic/rest-server:0.14.0"

# Binaire officiel publié avec chaque version (vérifié par SHA256SUMS).
URL_PUBLICATION = f"https://github.com/restic/restic/releases/download/v{VERSION_RESTIC}"

# Compte dédié sur le second serveur, DISTINCT de `backupdrop` : l'étape
# « Créer le compte restreint » de la copie rsync REMPLACE tout le fichier
# authorized_keys de `backupdrop` ; une ligne du coffre posée à côté serait
# effacée au premier rejeu.
UTILISATEUR_TUNNEL = "resticdrop"

# Identité du second serveur dans le known_hosts du coffre : alias fixe,
# indépendant de l'adresse (box dont l'IP change), et différent de celui de
# la copie rsync pour que les deux fichiers ne se mélangent jamais.
ALIAS_CLE_HOTE = "second-serveur-coffre"

# rest-server écoute sur ce port, en 127.0.0.1 du second serveur seulement.
PORT_REST = 8000
# Port local du tunnel sur le principal (127.0.0.1 seulement). Choisi hors
# des ports habituels des applications du catalogue.
PORT_TUNNEL = 18765

# Nom d'hôte FIXE noté dans chaque version : sans lui, le conteneur jetable
# aurait un nom différent à chaque lancement, restic ne retrouverait pas la
# version précédente et relirait tous les fichiers chaque nuit.
HOTE_VERSIONS = "serveur-principal"

# Nom du conteneur jetable : permet de suivre sa mémoire (`docker stats`) et
# d'éviter deux envois simultanés du même coffre.
NOM_CONTENEUR = "gs-coffre-restic"

# Dossier du coffre sur le principal, et ses fichiers.
DOSSIER = "~/.coffre-hors-site"
FICHIER_CLE = "id_tunnel"
FICHIER_KNOWN_HOSTS = "known_hosts"
FICHIER_MDP_DEPOT = "mdp-depot"
FICHIER_ACCES = "acces-depot"          # identifiants rest-server (--env-file)
FICHIER_ETAT = "dernier-envoi"         # `<code> <epoch>`, comme la copie rsync
FICHIER_ELEMENTS = "elements.json"     # ce que le coffre envoie
# Copie de cette liste envoyée chaque nuit au coffre, sous un identifiant
# réservé : un principal reconstruit y retrouve ses éléments.
ELEMENT_LISTE = "liste-du-coffre"
CHEMIN_LISTE = f"{ELEMENT_LISTE}/{FICHIER_ELEMENTS}"
LIBELLE_LISTE = "Liste des applications du coffre"
FICHIER_SOCKET = "tunnel.sock"         # socket de contrôle du tunnel
FICHIER_VERROU = "envoi.lock"          # un seul envoi du coffre à la fois
BINAIRE = "bin/restic"
CACHE_HOTE = "cache-hote"
CACHE_CONTENEUR = "cache-conteneur"    # écrit en root par le conteneur

# Points de montage DANS le conteneur restic. Noms improbables : avec
# `--volumes-from`, une application qui aurait déjà un volume en `/cache`
# ferait refuser le lancement (« Duplicate mount point »).
MONTAGE_MDP = "/.coffre-hors-site/mdp-depot"
MONTAGE_CACHE = "/.coffre-hors-site/cache"

# Attente maximale d'un verrou du dépôt (nettoyage ou contrôle en cours sur le
# second serveur) avant d'abandonner l'envoi de la nuit.
ATTENTE_VERROU = "30m"

# Mots ENTIERS qui ne doivent jamais apparaître dans une commande lancée sur
# le principal (voir `verifier_commande_principal`). Contrôle mot par mot et
# non par motif : un chemin comme `/data/prune` reste accepté.
_MOTS_INTERDITS_PRINCIPAL = frozenset({"forget", "prune", "--remove-all"})


# ============================================================================
#                          LECTURES NORMALISÉES
# ============================================================================
def _normaliser(texte) -> str:
    """Texte saisi ou lu, normalisé : NFKC (espaces insécables, ligatures),
    BOM et fins de ligne Windows retirés, blancs de bord ôtés."""
    brut = "" if texte is None else str(texte)
    # BOM retiré : un fichier réenregistré sous Windows peut en porter un.
    return unicodedata.normalize("NFKC", brut).replace("\ufeff", "").replace("\r", "").strip()


def _nettoyer_sortie(texte) -> str:
    """Sortie de restic : BOM et fins de ligne Windows retirés, SANS NFKC.

    Les chemins des versions doivent rester exactement ceux du serveur (un
    rapatriement les réutilisera) ; la forme normalisée ne sert qu'aux
    comparaisons."""
    brut = "" if texte is None else str(texte)
    return brut.replace("\ufeff", "").replace("\r", "").strip()


def _booleen(valeur, defaut: bool = True) -> bool:
    """Booléen lu dans un JSON écrit à la main : « false », « non », « 0 »
    valent faux (un `bool()` direct les prendrait pour vrais)."""
    if valeur is None:
        return defaut
    if isinstance(valeur, bool):
        return valeur
    if isinstance(valeur, (int, float)):
        return valeur != 0
    cle = _cle_comparaison(valeur)
    if cle in ("false", "faux", "non", "no", "0", "off", ""):
        return False
    if cle in ("true", "vrai", "oui", "yes", "1", "on"):
        return True
    return defaut


def _cle_comparaison(texte) -> str:
    """Forme de comparaison : sans accents, minuscules, blancs écrasés."""
    decompose = unicodedata.normalize("NFKD", _normaliser(texte))
    sans_accents = "".join(c for c in decompose if not unicodedata.combining(c))
    return " ".join(sans_accents.casefold().split())


_RE_IDENTIFIANT = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
_RE_CONTENEUR = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_RE_UTILISATEUR = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,62}")
# Chemin DANS un conteneur : absolu, caractères sûrs seulement (pas d'espace,
# pas de guillemet, pas de `$`), même liste blanche que l'état du serveur.
# Liste partagée avec la règle unique des emplacements (22/12/2026).
_RE_CHEMIN = chemins_serveur.RE_CHEMIN
_RE_MDP = re.compile(r"[0-9a-f]{64}")


def slug_identifiant(texte) -> str:
    """Identifiant d'élément tiré d'un libellé : « Mon Cloud » → « mon-cloud »."""
    cle = _cle_comparaison(texte)
    slug = re.sub(r"[^a-z0-9]+", "-", cle).strip("-")
    return slug[:48].strip("-")


def valider_chemin_conteneur(valeur) -> str:
    """Chemin absolu DANS un conteneur, normalisé ; `ValueError` sinon.

    Refuse la racine, les `..` et tout caractère hors liste blanche : le
    chemin finit en argument d'une commande lancée en root dans un conteneur.
    """
    brut = _normaliser(valeur)
    if not brut.startswith("/"):
        raise ValueError(f"« {brut} » : le chemin doit commencer par « / ».")
    if not _RE_CHEMIN.fullmatch(brut):
        raise ValueError(
            f"« {brut} » : seuls les lettres, chiffres et . _ / + @ - sont acceptés."
        )
    if ".." in brut.split("/"):
        raise ValueError(f"« {brut} » : « .. » n'est pas accepté.")
    chemin = posixpath.normpath(brut)
    if chemin == "/":
        raise ValueError("La racine « / » d'un conteneur ne peut pas être envoyée.")
    return chemin


def valider_conteneur(valeur) -> str:
    nom = _normaliser(valeur)
    if not _RE_CONTENEUR.fullmatch(nom):
        raise ValueError(f"« {nom} » n'est pas un nom de conteneur valide.")
    return nom


# ============================================================================
#                           CHEMINS SUR LE PRINCIPAL
# ============================================================================
def chemin(nom: str) -> str:
    """Chemin d'un fichier du coffre, avec `~` (développé par `_shell`)."""
    return f"{DOSSIER}/{nom}"


def _shell(chemin_tilde: str, suffixe: str = "") -> str:
    """Chemin cité pour le shell, `~/` développé via `$HOME`.

    `suffixe` est collé SANS espace (ex. `:/mdp-depot:ro` pour `docker -v`) et
    cité avec le reste : il ne doit contenir que des caractères sûrs.
    """
    if chemin_tilde.startswith("~/"):
        return '"$HOME"/' + shlex.quote(chemin_tilde[2:] + suffixe)
    return shlex.quote(chemin_tilde + suffixe)


def build_preparer_dossier_cmd() -> str:
    """Crée le dossier du coffre (700) et ses sous-dossiers. Idempotent."""
    dossiers = " ".join(
        _shell(chemin(nom)) for nom in ("bin", CACHE_HOTE, CACHE_CONTENEUR)
    )
    return f"umask 077 && mkdir -p {_shell(DOSSIER)} {dossiers} && chmod 700 {_shell(DOSSIER)}"


def build_ecrire_fichier_cmd(nom: str) -> str:
    """Remplace un fichier du coffre par ce qui arrive sur l'ENTRÉE STANDARD.

    Seul chemin d'écriture des secrets (`input_data` de `run_async`) : rien en
    argument, rien au journal. Fichier temporaire puis `mv` : une coupure ne
    laisse jamais un fichier à moitié écrit. `umask 077` : lisible par le seul
    compte SSH.
    """
    if "/" in nom or not nom or nom.startswith("."):
        raise ValueError("Nom de fichier du coffre invalide.")
    fichier = _shell(chemin(nom))
    temporaire = _shell(chemin(nom + ".tmp"))
    return (
        f"umask 077 && mkdir -p {_shell(DOSSIER)} && cat > {temporaire} && "
        f"mv -f {temporaire} {fichier}"
    )


def build_lire_fichier_cmd(nom: str) -> str:
    """Lecture d'un fichier NON secret du coffre ; absent → sortie vide, code 0."""
    if nom in (FICHIER_MDP_DEPOT, FICHIER_ACCES, FICHIER_CLE):
        raise ValueError("Ce fichier contient un secret : il ne se relit jamais.")
    return f"cat {_shell(chemin(nom))} 2>/dev/null || true"


def build_coffre_installe_cmd() -> str:
    """Code 0 si le coffre est COMPLÈTEMENT en place sur le principal (mot de
    passe, accès, identité du second serveur, clé du tunnel et binaire
    restic), 1 sinon. Ne lit aucun secret : sert à décider si la page
    « Coffre hors-site » s'affiche, et un coffre à moitié installé ne doit
    pas la faire apparaître."""
    tests = [
        f"[ -s {_shell(chemin(nom))} ]"
        for nom in (FICHIER_MDP_DEPOT, FICHIER_ACCES, FICHIER_KNOWN_HOSTS, FICHIER_CLE)
    ]
    tests.append(f"[ -x {_shell(chemin(BINAIRE))} ]")
    return " && ".join(tests)


# ============================================================================
#                       MOTS DE PASSE ET FICHIER D'ACCÈS
# ============================================================================
def generer_mot_de_passe() -> str:
    """Mot de passe tiré au sort (256 bits, hexadécimal). L'hexadécimal évite
    tout caractère que le shell ou `--env-file` interpréterait."""
    return secrets.token_hex(32)


def valider_mot_de_passe(valeur) -> str:
    """Mot de passe du dépôt ou de rest-server tel que l'appli le génère.

    Une saisie recopiée (reprise après perte du principal) passe par ici :
    espaces et casse tolérés, tout autre écart refusé."""
    mdp = "".join(_normaliser(valeur).split()).lower()
    if not _RE_MDP.fullmatch(mdp):
        raise ValueError(
            "Le mot de passe doit faire 64 caractères hexadécimaux (0-9, a-f)."
        )
    return mdp


@dataclass(frozen=True)
class CibleCoffre:
    """Second serveur vu par le coffre."""

    host: str
    port: int = 22
    # Compte rest-server = nom du dépôt (`--private-repos` : chaque compte
    # n'atteint que /<compte>/).
    depot: str = "principal"


def url_depot(cible: CibleCoffre) -> str:
    """Adresse du dépôt, À TRAVERS le tunnel. Aucun identifiant dedans : ils
    passent par `RESTIC_REST_USERNAME` / `RESTIC_REST_PASSWORD`."""
    return f"rest:http://127.0.0.1:{PORT_TUNNEL}/{cible.depot}/"


def contenu_fichier_acces(cible: CibleCoffre, mdp_rest: str) -> str:
    """Contenu du fichier d'accès (format `--env-file` de Docker, lisible
    aussi par `set -a; . fichier`), envoyé par stdin."""
    mdp = valider_mot_de_passe(mdp_rest)
    if not _RE_UTILISATEUR.fullmatch(cible.depot):
        raise ValueError("Nom de dépôt invalide.")
    return (
        f"RESTIC_REPOSITORY={url_depot(cible)}\n"
        f"RESTIC_REST_USERNAME={cible.depot}\n"
        f"RESTIC_REST_PASSWORD={mdp}\n"
    )


# ============================================================================
#                                  TUNNEL
# ============================================================================
def contenu_known_hosts(cles: list[tuple[str, str]]) -> str:
    """known_hosts du coffre : une ligne par clé d'hôte du second serveur,
    sous l'alias fixe du coffre (lues par `lire_cles_hote`)."""
    return "".join(f"{ALIAS_CLE_HOTE} {type_cle} {blob}\n" for type_cle, blob in cles)


def ligne_authorized_keys(cle_publique) -> str:
    """Ligne d'authorized_keys du compte du tunnel : n'ouvre QUE le port de
    rest-server, sans shell, sans agent, sans X11 (`restrict` coupe tout,
    `port-forwarding` rouvre la redirection, `permitopen` la borne)."""
    morceaux = _normaliser(cle_publique).split()
    if len(morceaux) < 2 or morceaux[0] not in ("ssh-ed25519",):
        raise ValueError("Clé publique ed25519 attendue.")
    if not _blob_ed25519_valide(morceaux[1]):
        raise ValueError("La clé publique est abîmée (contenu illisible).")
    return (
        f'restrict,port-forwarding,permitopen="127.0.0.1:{PORT_REST}",'
        f'command="/bin/false" {morceaux[0]} {morceaux[1]} coffre-hors-site\n'
    )


def _blob_ed25519_valide(blob: str) -> bool:
    """Vrai si `blob` est le base64 d'une clé ed25519 : décodable et annonçant
    lui-même le type `ssh-ed25519` (format SSH : longueur sur 4 octets puis
    nom du type)."""
    import base64
    try:
        brut = base64.b64decode(blob, validate=True)
    except (ValueError, TypeError):
        return False
    return brut[:15] == b"\x00\x00\x00\x0bssh-ed25519" and len(brut) == 51


def _options_ssh(cible: CibleCoffre) -> str:
    """Options SSH communes : clé dédiée, identité épinglée, aucune question."""
    return (
        f"-i {_shell(chemin(FICHIER_CLE))} -p {int(cible.port)} "
        "-o IdentitiesOnly=yes -o BatchMode=yes "
        f"-o UserKnownHostsFile={_shell(chemin(FICHIER_KNOWN_HOSTS))} "
        f"-o HostKeyAlias={ALIAS_CLE_HOTE} -o CheckHostIP=no "
        "-o StrictHostKeyChecking=yes"
    )


def _destination_ssh(cible: CibleCoffre) -> str:
    hote = _normaliser(cible.host)
    if not hote or any(c.isspace() for c in hote) or "@" in hote or "/" in hote:
        raise ValueError("Adresse du second serveur invalide.")
    return shlex.quote(f"{UTILISATEUR_TUNNEL}@{hote}")


def build_ouvrir_tunnel_cmd(cible: CibleCoffre) -> str:
    """Ouvre le tunnel en arrière-plan, avec une socket de contrôle pour le
    refermer proprement (`build_fermer_tunnel_cmd`) sans `pkill`.

    Avant l'ouverture, un éventuel ancien tunnel est refermé et sa socket
    retirée. Sans ça, une socket restée après un redémarrage (le dossier du
    coffre survit au redémarrage) fait ouvrir le tunnel SANS socket (« already
    exists, disabling multiplexing ») : il ne se referme plus, garde le port,
    et toutes les nuits suivantes échouent sur `ExitOnForwardFailure`.

    `ExitOnForwardFailure` : si le port local est pris ou la redirection
    refusée, la commande échoue tout de suite au lieu de laisser un tunnel
    inutile. `ServerAlive*` : un second serveur injoignable coupe le tunnel en
    deux minutes au lieu de bloquer un envoi pour toujours.
    """
    socket = _shell(chemin(FICHIER_SOCKET))
    return verifier_commande_principal(
        f"{{ ssh -S {socket} -O exit {_destination_ssh(cible)} >/dev/null 2>&1; "
        f"rm -f -- {socket}; }}; "
        f"ssh {_options_ssh(cible)} -o ExitOnForwardFailure=yes "
        "-o ServerAliveInterval=30 -o ServerAliveCountMax=4 "
        f"-M -S {_shell(chemin(FICHIER_SOCKET))} -f -N "
        f"-L 127.0.0.1:{PORT_TUNNEL}:127.0.0.1:{PORT_REST} {_destination_ssh(cible)} "
        # Le tunnel n'hérite pas du verrou (descripteur 9) : si le script est
        # tué net, le verrou se libère et l'accès suivant referme ce tunnel.
        "9>&-"
    )


def build_fermer_tunnel_cmd(cible: CibleCoffre) -> str:
    """Referme le tunnel s'il est ouvert ; jamais d'échec (à mettre dans un
    `trap … EXIT`)."""
    return (
        f"ssh -S {_shell(chemin(FICHIER_SOCKET))} -O exit "
        f"{_destination_ssh(cible)} >/dev/null 2>&1 || true"
    )


# ============================================================================
#                          COMMANDES RESTIC (PRINCIPAL)
# ============================================================================
_REFUS = "Commande refusée : le principal ne supprime jamais rien du coffre."


def _mot_interdit(mot: str, precedent: str) -> bool:
    if mot in _MOTS_INTERDITS_PRINCIPAL or mot.startswith("--delete"):
        return True
    # `rm -r`, `rm -rf`, `rm -fr`, `rm --recursive` (le `rm -f` d'un fichier
    # reste permis : il retire la socket du tunnel).
    if precedent == "rm" and mot.startswith("-"):
        return mot == "--recursive" or (not mot.startswith("--") and "r" in mot.lower())
    return False


def verifier_commande_principal(commande: str) -> str:
    """Refuse toute commande destinée au principal qui pourrait effacer :
    `forget`, `prune`, `unlock --remove-all`, `--delete…`, `rm -r…`.
    L'append-only du second serveur refuserait la plupart de toute façon ;
    cette garde évite qu'une erreur de code ne compte que sur lui.

    Contrôle MOT PAR MOT (découpage du shell) : un chemin `/data/prune` ou un
    conteneur `forget-me-not` restent acceptés. Les chaînes passées à
    `sh -c` (dumps) sont relues à leur tour. Appelée par chaque fabrique de
    ce module ; le script de nuit doit l'appeler sur le script complet.
    Renvoie la commande inchangée."""
    try:
        lexeur = shlex.shlex(commande, posix=True, punctuation_chars=";&|()<>")
        lexeur.whitespace_split = True
        lexeur.commenters = ""
        mots = list(lexeur)
    except ValueError:
        raise ValueError("Commande refusée : elle est mal formée.") from None
    precedent = ""
    for i, mot in enumerate(mots):
        if _mot_interdit(mot, precedent):
            raise ValueError(_REFUS)
        # Une chaîne lancée par `sh -c` est une commande à part entière.
        if precedent == "-c" and i >= 2 and mots[i - 2] in ("sh", "bash"):
            verifier_commande_principal(mot)
        precedent = mot
    return commande


# Sous-commandes de restic jamais lancées depuis le principal : celles qui
# oublient des versions (`forget`, `prune`), et celles qui réécrivent ou
# retirent quelque chose (`key`, `rewrite`, `tag`, `repair`, `migrate`).
_SOUS_COMMANDES_INTERDITES = frozenset(
    {"forget", "prune", "key", "rewrite", "tag", "repair", "migrate"}
)


def _arguments(args) -> str:
    """Arguments de restic cités pour le shell, après contrôle : aucune
    sous-commande qui oublie ou réécrit (contrôle par mot entier, pour qu'un
    chemin contenant « prune » reste accepté), ni `--remove-all`."""
    mots = [str(a) for a in args]
    for mot in mots:
        if (mot in _SOUS_COMMANDES_INTERDITES or mot == "--remove-all"
                or mot.startswith("--delete")):
            raise ValueError(_REFUS)
    return " ".join(shlex.quote(mot) for mot in mots)


def commande_restic_hote(args, fichier_mdp: str = FICHIER_MDP_DEPOT) -> str:
    """restic lancé par le BINAIRE du coffre (dumps, lectures).

    `fichier_mdp` : autre fichier de mot de passe du dossier du coffre, pour
    ESSAYER un mot de passe sans toucher à celui qui sert aux envois.

    Sous-shell : les identifiants du fichier d'accès ne débordent jamais dans
    le reste du script. `exec` : le code de retour est celui de restic.
    """
    return verifier_commande_principal(
        f"( set -a && . {_shell(chemin(FICHIER_ACCES))} && set +a && "
        f"RESTIC_PASSWORD_FILE={_shell(chemin(fichier_mdp))} "
        f"RESTIC_CACHE_DIR={_shell(chemin(CACHE_HOTE))} "
        f"exec {_shell(chemin(BINAIRE))} {_arguments(args)} )"
    )


def commande_restic_conteneur(args, volumes_from: str = "") -> str:
    """restic lancé par le CONTENEUR officiel (lecture des volumes).

    `--network host` : le tunnel écoute sur 127.0.0.1 du principal.
    `--volumes-from <conteneur>:ro` : mêmes chemins que dans l'application,
    en lecture seule, attributs étendus compris (métadonnées d'OpenCloud).

    À savoir : `--env-file` place le mot de passe de rest-server dans
    l'environnement du conteneur, visible par `docker inspect` pendant
    l'envoi. Ce n'est lisible que par le groupe docker, qui équivaut déjà à
    root ; restic n'offre pas de variante « fichier » pour ce mot de passe.
    """
    volumes = ""
    if volumes_from:
        volumes = f"--volumes-from {shlex.quote(valider_conteneur(volumes_from) + ':ro')} "
    return verifier_commande_principal(_conteneur_restic(volumes, _arguments(args)))


def _conteneur_restic(volumes: str, arguments: str) -> str:
    """Corps commun des commandes du conteneur restic, SANS garde : appelé
    seulement par `commande_restic_conteneur` et par la restauration sur place
    (`core/coffre_sur_place.py`, qui a sa propre garde)."""
    return (
        f"docker run --rm --name {NOM_CONTENEUR} --network host "
        f"--env-file {_shell(chemin(FICHIER_ACCES))} "
        f"-v {_shell(chemin(FICHIER_MDP_DEPOT), ':' + MONTAGE_MDP + ':ro')} "
        f"-e RESTIC_PASSWORD_FILE={MONTAGE_MDP} "
        f"-v {_shell(chemin(CACHE_CONTENEUR), ':' + MONTAGE_CACHE)} "
        f"-e RESTIC_CACHE_DIR={MONTAGE_CACHE} "
        f"{volumes}{IMAGE_RESTIC} {arguments}"
    )


def _debut_backup(element_id: str, limite_envoi_kio: int = 0) -> list[str]:
    # `--retry-lock` : si le nettoyage ou le contrôle du second serveur tient
    # le dépôt, l'envoi attend au lieu d'échouer aussitôt (code 11).
    args = [
        "--json", "--retry-lock", ATTENTE_VERROU,
        "backup", "--host", HOTE_VERSIONS, "--tag", f"source:{element_id}",
    ]
    if int(limite_envoi_kio or 0) > 0:
        args += ["--limit-upload", str(int(limite_envoi_kio))]
    return args


# Code de sortie du script de nuit quand un autre envoi du coffre tourne déjà
# (valeur « temporairement indisponible » de sysexits, hors des codes restic).
CODE_DEJA_EN_COURS = 75


# Attente maximale du verrou par l'envoi (secondes) : un rapatriement encore en
# cours à l'heure de l'envoi le retarde au lieu de faire sauter la nuit.
ATTENTE_ENVOI_S = 7200


def debut_script_verrou() -> str:
    """Un seul accès au coffre à la fois (envoi, rapatriement, lecture par le
    tunnel) : ouvrir un tunnel referme celui qui est ouvert, deux accès
    croisés se couperaient. Les dumps (binaire sur l'hôte) n'ont pas
    l'exclusion que `--name` donne au conteneur ; ce verrou couvre les deux.
    Il se libère tout seul à la fin du script."""
    return (
        f"exec 9>{_shell(chemin(FICHIER_VERROU))} && "
        f"flock -n 9 || exit {CODE_DEJA_EN_COURS}"
    )


def debut_script_verrou_envoi() -> str:
    """Même verrou pour l'envoi, mais avec attente (`ATTENTE_ENVOI_S`). S'il
    reste pris, la nuit sautée est NOTÉE (`75 <date>`) : la page le dit au
    lieu de montrer l'envoi de la veille comme le dernier."""
    return (
        f"exec 9>{_shell(chemin(FICHIER_VERROU))} || exit 1\n"
        "if ! flock -n 9; then\n"
        "    echo \"[$(date '+%d/%m/%Y %H:%M:%S')] Coffre occupé : attente de la fin de l'accès en cours\"\n"
        f"    if ! flock -w {ATTENTE_ENVOI_S} 9; then\n"
        f'        echo "{CODE_DEJA_EN_COURS} $(date +%s)" > {_shell(chemin(FICHIER_ETAT))}\n'
        f"        exit {CODE_DEJA_EN_COURS}\n"
        "    fi\n"
        "fi"
    )


def build_init_cmd() -> str:
    """Crée le dépôt chiffré (une seule fois). Le mot de passe est déjà dans
    son fichier ; restic ne le demande donc pas."""
    return commande_restic_hote(["init"])


def build_snapshots_cmd(element_id: str = "") -> str:
    """Liste des versions en JSON, d'un élément ou de tout le dépôt."""
    args = ["--json", "snapshots"]
    if element_id:
        args += ["--tag", f"source:{element_id}"]
    return commande_restic_hote(args)


def build_stats_cmd(brut: bool = True) -> str:
    """Place occupée : `raw-data` = ce que le dépôt pèse vraiment sur le
    second serveur, après déduplication et compression."""
    args = ["--json", "stats"]
    if brut:
        args += ["--mode", "raw-data"]
    return commande_restic_hote(args)


def build_unlock_cmd() -> str:
    """Retire les verrous PÉRIMÉS (envoi coupé net). Autorisé même en
    append-only ; ne touche jamais un verrou vivant."""
    return commande_restic_hote(["unlock"])


# ============================================================================
#                      ÉLÉMENTS ENVOYÉS PAR LE COFFRE
# ============================================================================
# Mode de capture des fichiers d'un élément :
#   ""                       → à chaud, rien n'est arrêté ;
#   "maintenance_nextcloud"  → Nextcloud en maintenance pendant l'envoi ;
#   "arret"                  → conteneur arrêté pendant l'envoi (OpenCloud).
MODES = ("", "maintenance_nextcloud", "arret")
TYPES_BASE = ("postgres", "mariadb")

LIBELLES_MODES = {
    "": "En marche",
    "maintenance_nextcloud": "Nextcloud en maintenance",
    "arret": "Application arrêtée",
}


@dataclass(frozen=True)
class BaseCoffre:
    """Une base envoyée en dump, par flux, sans fichier intermédiaire."""

    type: str                     # "postgres" | "mariadb"
    conteneur: str
    utilisateur: str = ""
    # Variable d'environnement DU CONTENEUR qui porte le mot de passe
    # (ex. POSTGRES_PASSWORD) : résolue dans le conteneur, jamais lue ici.
    mdp_env: str = ""
    base_connexion: str = "postgres"   # Postgres seulement (`-l`)


@dataclass(frozen=True)
class ElementCoffre:
    """Une application envoyée au coffre : ses dossiers et/ou ses bases."""

    id: str
    libelle: str
    conteneur: str = ""           # conteneur dont on lit les volumes
    chemins: tuple[str, ...] = ()  # chemins DANS ce conteneur
    mode: str = ""
    bases: tuple[BaseCoffre, ...] = field(default_factory=tuple)
    actif: bool = True
    # Dossier de la « pile » de l'application SUR LE SERVEUR (compose, `.env`,
    # fichiers montés : ses fichiers ordinaires, jamais ses données). Envoyée
    # avec le reste, pour qu'un serveur reconstruit retrouve aussi la
    # configuration d'origine ; vide = pile non envoyée.
    pile: str = ""


def valider_dossier_pile(valeur) -> str:
    """Dossier de pile validé : absolu, sans `..`, sans caractère de shell, et
    dont le dernier nom sert de racine à l'archive (`<nom>/compose.yaml`).
    Règle unique des emplacements (core/chemins_serveur.py), usage PILE."""
    texte = _normaliser(valeur)
    if not texte:
        return ""
    verdict = chemins_serveur.controler(texte, chemins_serveur.PILE)
    if not verdict.accepte:
        raise ValueError(f"Compose et .env : {verdict.message}")
    return verdict.chemin


def _base_depuis_dict(brut) -> BaseCoffre:
    if not isinstance(brut, dict):
        raise ValueError("Base illisible.")
    type_base = _cle_comparaison(brut.get("type"))
    if type_base not in TYPES_BASE:
        raise ValueError(f"Type de base inconnu : « {brut.get('type')} ».")
    utilisateur = _normaliser(brut.get("utilisateur"))
    if utilisateur and not _RE_UTILISATEUR.fullmatch(utilisateur):
        raise ValueError(f"« {utilisateur} » n'est pas un nom de compte valide.")
    mdp_env = _normaliser(brut.get("mdp_env"))
    if mdp_env and not ENV_NAME_RE.fullmatch(mdp_env):
        raise ValueError(f"« {mdp_env} » n'est pas un nom de variable valide.")
    base_connexion = _normaliser(brut.get("base_connexion")) or "postgres"
    if not _RE_UTILISATEUR.fullmatch(base_connexion):
        raise ValueError(f"« {base_connexion} » n'est pas un nom de base valide.")
    return BaseCoffre(
        type=type_base,
        conteneur=valider_conteneur(brut.get("conteneur")),
        utilisateur=utilisateur,
        mdp_env=mdp_env,
        base_connexion=base_connexion,
    )


def element_depuis_dict(brut) -> ElementCoffre:
    """Élément validé ; `ValueError` avec un message rédigé sinon."""
    if not isinstance(brut, dict):
        raise ValueError("Élément illisible.")
    libelle = _normaliser(brut.get("libelle"))
    ident = _normaliser(brut.get("id")) or slug_identifiant(libelle)
    if not _RE_IDENTIFIANT.fullmatch(ident):
        raise ValueError(f"« {ident} » n'est pas un identifiant valide (a-z, 0-9, -).")
    if ident == ELEMENT_LISTE:
        raise ValueError(f"« {ident} » est réservé au coffre : choisissez un autre nom.")
    mode = _cle_comparaison(brut.get("mode")).replace(" ", "_")
    if mode not in MODES:
        raise ValueError(f"Mode inconnu : « {brut.get('mode')} ».")
    conteneur = _normaliser(brut.get("conteneur"))
    conteneur = valider_conteneur(conteneur) if conteneur else ""
    chemins_bruts = brut.get("chemins") or []
    if isinstance(chemins_bruts, str):
        chemins_bruts = chemins_bruts.split()
    chemins: list[str] = []
    for valeur in chemins_bruts:
        propre = valider_chemin_conteneur(valeur)
        if propre not in chemins:
            chemins.append(propre)
    bases = tuple(_base_depuis_dict(b) for b in (brut.get("bases") or []))
    element = ElementCoffre(
        id=ident,
        libelle=libelle or ident,
        conteneur=conteneur,
        chemins=tuple(chemins),
        mode=mode,
        bases=bases,
        actif=_booleen(brut.get("actif"), True),
        pile=valider_dossier_pile(brut.get("pile")),
    )
    _verifier_coherence(element)
    return element


def _verifier_coherence(element: ElementCoffre) -> None:
    if bool(element.conteneur) != bool(element.chemins):
        raise ValueError(
            f"« {element.libelle} » : indiquez à la fois le conteneur et ses dossiers."
        )
    if not element.chemins and not element.bases:
        raise ValueError(f"« {element.libelle} » : rien à envoyer.")
    if element.mode and not element.conteneur:
        raise ValueError(
            f"« {element.libelle} » : une maintenance ou un arrêt demande un conteneur."
        )
    if element.mode == "arret":
        # Un conteneur arrêté ne répond plus à `docker exec` : son dump
        # échouerait à coup sûr.
        for base in element.bases:
            if base.conteneur == element.conteneur:
                raise ValueError(
                    f"« {element.libelle} » : la base vit dans le conteneur arrêté, "
                    "elle ne pourrait pas être lue."
                )


def element_en_dict(element: ElementCoffre) -> dict:
    return {
        "id": element.id,
        "libelle": element.libelle,
        "conteneur": element.conteneur,
        "chemins": list(element.chemins),
        "mode": element.mode,
        "bases": [
            {
                "type": b.type,
                "conteneur": b.conteneur,
                "utilisateur": b.utilisateur,
                "mdp_env": b.mdp_env,
                "base_connexion": b.base_connexion,
            }
            for b in element.bases
        ],
        "actif": element.actif,
        "pile": element.pile,
    }


FORMAT_ELEMENTS = 1


def lire_elements(texte) -> tuple[list[ElementCoffre], list[str]]:
    """(éléments valides, erreurs rédigées) d'après `elements.json`.

    Fichier absent ou vide → liste vide, sans erreur (coffre neuf). Un élément
    invalide est écarté et signalé, les autres restent utilisables.
    Identifiants en double : le premier gagne.
    """
    brut = _normaliser(texte)
    if not brut:
        return [], []
    try:
        donnees = json.loads(brut)
    except ValueError:
        return [], ["La liste de ce que le coffre envoie est illisible."]
    liste = donnees.get("elements") if isinstance(donnees, dict) else donnees
    if not isinstance(liste, list):
        return [], ["La liste de ce que le coffre envoie est illisible."]
    elements: list[ElementCoffre] = []
    erreurs: list[str] = []
    vus: set[str] = set()
    for item in liste:
        try:
            element = element_depuis_dict(item)
        except ValueError as exc:
            erreurs.append(str(exc))
            continue
        if element.id in vus:
            erreurs.append(f"« {element.libelle} » est en double : ignoré.")
            continue
        vus.add(element.id)
        elements.append(element)
    return elements, erreurs


def ecrire_elements(elements: list[ElementCoffre]) -> str:
    """Contenu de `elements.json` (envoyé par stdin avec
    `build_ecrire_fichier_cmd(FICHIER_ELEMENTS)`)."""
    return json.dumps(
        {"format": FORMAT_ELEMENTS, "elements": [element_en_dict(e) for e in elements]},
        ensure_ascii=False,
        indent=2,
    ) + "\n"


# ============================================================================
#                         ENVOI D'UN ÉLÉMENT (PRINCIPAL)
# ============================================================================
def build_backup_dossiers_cmd(element: ElementCoffre, limite_envoi_kio: int = 0) -> str:
    """Envoie les dossiers d'un élément, lus par le conteneur restic.

    Ne gère NI la maintenance NI l'arrêt : c'est le script de nuit qui
    encadre cette commande (et garantit la remise en service par `trap`).
    """
    if not element.chemins:
        raise ValueError(f"« {element.libelle} » n'a aucun dossier à envoyer.")
    args = _debut_backup(element.id, limite_envoi_kio) + list(element.chemins)
    return commande_restic_conteneur(args, volumes_from=element.conteneur)


def nom_fichier_pile(element: ElementCoffre) -> str:
    """Nom de l'archive de la pile dans la version : `<élément>/pile.tar.gz`."""
    return f"{element.id}/pile.tar.gz"


def _conteneur_pile(element: ElementCoffre, programme: str) -> str:
    """Lance `programme` (sh) dans un conteneur jetable qui voit le dossier de
    la pile, en LECTURE SEULE, sous `/pile/<nom>`.

    Pourquoi un conteneur : un `.env` écrit par un parcours appartient à root
    et n'est lisible que par lui. Le compte SSH ne peut pas le lire, et la
    tâche de nuit n'a personne pour taper un mot de passe sudo. L'image est
    celle de restic, déjà présente sur le principal. `--mount` et non `-v` :
    un dossier absent fait échouer la commande au lieu d'être créé."""
    if not element.pile:
        raise ValueError(f"« {element.libelle} » n'a pas de dossier de compose et .env.")
    nom = posixpath.basename(element.pile)
    montage = f"type=bind,source={element.pile},target=/pile/{nom},readonly"
    return (
        f"docker run --rm --network none --mount {shlex.quote(montage)} "
        f"--entrypoint '' {IMAGE_RESTIC} sh -c {shlex.quote(programme)}"
    )


def _programme_pile(element: ElementCoffre, suite: str) -> str:
    """Range dans `$@` les fichiers ORDINAIRES de la racine du dossier (ni
    sous-dossier, ni lien), puis lance `suite` ; aucun fichier = échec."""
    nom = shlex.quote(posixpath.basename(element.pile))
    return (
        f"cd /pile && set -- && for f in {nom}/* {nom}/.[!.]*; do "
        'if [ -f "$f" ] && [ ! -L "$f" ]; then set -- "$@" "$f"; fi; done; '
        f'[ "$#" -gt 0 ] && {suite}'
    )


def commande_pile(element: ElementCoffre) -> str:
    """Flux de l'archive de la pile (tar.gz) sur stdout.

    Les fichiers ORDINAIRES de la racine du dossier seulement : jamais un
    sous-dossier, donc jamais ses données. Racine de l'archive = nom du
    dossier, comme l'archive de stack d'un paquet d'application
    (`core/paquet_app.py`). Aucun fichier trouvé : la commande échoue, restic
    n'enregistre rien (jamais d'archive vide qui « réussit »). Droits et
    dates sont conservés."""
    return _conteneur_pile(element, _programme_pile(element, 'tar -czf - "$@"'))


def build_verifier_pile_cmd(element: ElementCoffre) -> str:
    """Code 0 si le dossier existe et contient au moins un fichier lisible,
    avec les mêmes droits que l'envoi. Contrôle fait dès l'enregistrement :
    une erreur de dossier ne doit pas attendre la nuit."""
    return verifier_commande_principal(
        _conteneur_pile(element, _programme_pile(element, 'cat "$@" > /dev/null')))


def build_backup_pile_cmd(element: ElementCoffre, limite_envoi_kio: int = 0) -> str:
    """Envoie l'archive de la pile en flux (comme un dump de base : si le
    `tar` échoue, aucune version n'est créée)."""
    args = _debut_backup(element.id, limite_envoi_kio) + [
        "--stdin-filename", nom_fichier_pile(element),
        "--stdin-from-command", "--", "sh", "-c", commande_pile(element),
    ]
    return commande_restic_hote(args)


def build_backup_liste_cmd(limite_envoi_kio: int = 0) -> str:
    """Envoie `elements.json` au coffre (aucun secret dedans) : sans lui, un
    principal reconstruit ne saurait plus à quelle application, quel
    conteneur et quelle base appartiennent les versions."""
    args = _debut_backup(ELEMENT_LISTE, limite_envoi_kio) + [
        "--stdin-filename", CHEMIN_LISTE,
        "--stdin-from-command", "--", "sh", "-c", f"cat {_shell(chemin(FICHIER_ELEMENTS))}",
    ]
    return commande_restic_hote(args)


def commande_lire_liste(version: str = "latest") -> str:
    """Relit la liste dans le coffre : la plus récente, ou une version précise."""
    if version != "latest" and not re.fullmatch(r"[0-9a-f]{8,64}", version):
        raise ValueError("Identifiant de version invalide.")
    filtre = ["--tag", f"source:{ELEMENT_LISTE}"] if version == "latest" else []
    return commande_restic_hote(["dump", *filtre, version, "/" + CHEMIN_LISTE])


def nom_affiche(element_id: str) -> str:
    """Nom d'un élément là où ses réglages ne sont pas connus (second
    serveur) : son identifiant, sauf pour la liste des applications."""
    return LIBELLE_LISTE if element_id == ELEMENT_LISTE else element_id


def fusionner_elements(
    actuels: list[ElementCoffre], retrouves: list[ElementCoffre]
) -> tuple[list[ElementCoffre], list[ElementCoffre]]:
    """(liste complète, éléments ajoutés) : un élément déjà là n'est jamais
    remplacé, seuls les manquants sont remis."""
    connus = {e.id for e in actuels}
    ajoutes = [e for e in retrouves if e.id not in connus]
    return list(actuels) + ajoutes, ajoutes


def commande_dump(base: BaseCoffre, sans_donnees: bool = False) -> str:
    """Flux du dump sur stdout, SANS compression : restic compresse lui-même,
    et un dump compressé ne se déduplique plus d'une nuit à l'autre.

    Mêmes enveloppes que la sauvegarde locale (`pg_exec`, `maria_exec`) : le
    mot de passe éventuel est lu dans l'environnement du conteneur.

    `sans_donnees` : structure seule, pour essayer la lecture en quelques
    secondes (`core/coffre_bases.build_essai_base_cmd`), jamais pour un envoi.
    """
    if base.type == "postgres":
        inner = (
            f"pg_dumpall {pg_user_flag(base.utilisateur)} "
            f"-l {shlex.quote(base.base_connexion or 'postgres')} --clean --if-exists"
        ) + (" --schema-only" if sans_donnees else "")
        return pg_exec(base.conteneur, inner, False, base.mdp_env)
    if base.type == "mariadb":
        # `--single-transaction` : instantané cohérent des tables InnoDB sans
        # bloquer les écritures de l'application ; `--routines` : procédures
        # et fonctions stockées, absentes du dump par défaut.
        inner = (
            f"mariadb-dump -u{shlex.quote(base.utilisateur or 'root')} "
            "--all-databases --single-transaction --routines --events"
        ) + (" --no-data" if sans_donnees else "")
        return maria_exec(base.conteneur, inner, base.mdp_env)
    raise ValueError(f"Type de base inconnu : « {base.type} ».")


def nom_fichier_dump(element: ElementCoffre, base: BaseCoffre) -> str:
    """Nom du dump dans la version : `<élément>/<type>-<conteneur>.sql`."""
    return f"{element.id}/{base.type}-{base.conteneur}.sql"


def build_backup_base_cmd(
    element: ElementCoffre, base: BaseCoffre, limite_envoi_kio: int = 0
) -> str:
    """Envoie le dump d'une base en flux (`--stdin-from-command`).

    Avantage décisif sur un tuyau `dump | restic backup --stdin` : si le dump
    échoue, restic n'enregistre AUCUNE version. Un tuyau enregistrerait un
    dump vide ou tronqué, qu'on ne pourrait plus effacer depuis le principal
    (append-only).
    """
    args = _debut_backup(element.id, limite_envoi_kio) + [
        "--stdin-filename", nom_fichier_dump(element, base),
        "--stdin-from-command", "--", "sh", "-c", commande_dump(base),
    ]
    return commande_restic_hote(args)


# ============================================================================
#                    SECOND SERVEUR : NETTOYAGE ET CONTRÔLE
# ============================================================================
@dataclass(frozen=True)
class Retention:
    """Versions gardées, exprimées en DURÉES et non en nombres.

    Un principal piraté peut ajouter des versions vides datées à volonté
    (`backup --time`). Avec `--keep-daily 7` ou `--keep-last 3`, il suffit
    d'en placer une juste après chaque bonne version pour que le nettoyage
    efface toutes les bonnes (documentation restic, « Security
    considerations in append-only mode »). `--keep-within-*` ne compte
    pas les versions : il garde la dernière de chaque jour (semaine, mois) de
    la période, plus la plus ancienne de la série (code de restic 0.20.0,
    relu le 20/12/2026). Une version ajoutée le même jour, après une bonne,
    prend sa place. `anomalies_versions` signale ensuite ces ajouts suspects.

    quotidiennes : jours pendant lesquels on garde une version par jour ;
    hebdomadaires : semaines (une par semaine) ; mensuelles : mois (une par
    mois). 0 = pas de palier.
    """

    quotidiennes: int = 7
    hebdomadaires: int = 4
    mensuelles: int = 6


def valider_retention(brut) -> Retention:
    defaut = Retention()
    if not isinstance(brut, dict):
        return defaut

    def entier(cle: str, mini: int) -> int:
        try:
            valeur = int(brut.get(cle, getattr(defaut, cle)))
        except (TypeError, ValueError):
            return getattr(defaut, cle)
        return max(mini, min(999, valeur))

    return Retention(
        quotidiennes=entier("quotidiennes", 1),
        hebdomadaires=entier("hebdomadaires", 0),
        mensuelles=entier("mensuelles", 0),
    )


def arguments_retention(retention: Retention) -> list[str]:
    """Arguments de `forget`.

    Regroupement par `host,paths,tags` : chaque SÉRIE d'un élément (ses
    dossiers, chacun de ses dumps) a sa propre rétention. Avec `host,tags`
    seul, dossiers et dumps d'un même élément tombaient dans un seul groupe
    et « une version par jour » ne gardait que le dump (essai réel : 7 dumps
    et 2 versions des dossiers sur 12 nuits).

    Les semaines sont données en jours (`1w` n'est pas une durée de restic).
    """
    # Les états « avant restauration » ont leur propre règle, appliquée
    # ensuite (`build_nettoyage_filets_cmd`) : ici, ils sont tous gardés.
    args = ["--group-by", "host,paths,tags", "--keep-tag", TAG_FILET,
            "--keep-within-daily", f"{retention.quotidiennes}d"]
    if retention.hebdomadaires:
        args += ["--keep-within-weekly", f"{retention.hebdomadaires * 7}d"]
    if retention.mensuelles:
        args += ["--keep-within-monthly", f"{retention.mensuelles}m"]
    return args


def commande_restic_second(args, dossier_donnees: str, depot: str,
                           role: str = "nettoyage") -> str:
    """restic lancé SUR LE SECOND SERVEUR, directement sur les fichiers du
    dépôt (sans passer par rest-server, donc sans append-only). Seul endroit
    autorisé à oublier des versions. Le mot de passe est dans
    `<dossier>/mdp-depot`, root, chmod 600.

    `role` donne la fin du nom du conteneur : le script de nettoyage garde
    `nettoyage`, les gestes de la page « Coffre reçu » prennent `page`, pour
    qu'un clic ne bute jamais sur le nom du conteneur de la nuit (et
    inversement)."""
    if not _RE_UTILISATEUR.fullmatch(depot):
        raise ValueError("Nom de dépôt invalide.")
    if not re.fullmatch(r"[a-z]{1,16}", role):
        raise ValueError("Rôle de conteneur invalide.")
    dossier = posixpath.normpath(_normaliser(dossier_donnees))
    if not dossier.startswith("/") or dossier == "/":
        raise ValueError("Dossier du coffre invalide sur le second serveur.")
    return (
        f"docker run --rm --name {NOM_CONTENEUR}-{role} "
        f"-v {shlex.quote(dossier + '/donnees:/donnees')} "
        f"-v {shlex.quote(dossier + '/mdp-depot:/mdp-depot:ro')} "
        "-e RESTIC_PASSWORD_FILE=/mdp-depot "
        f"-e RESTIC_REPOSITORY={shlex.quote('/donnees/' + depot)} "
        # Pas de `_arguments` ici : c'est justement le seul endroit où
        # `forget` est permis.
        f"{IMAGE_RESTIC} {' '.join(shlex.quote(str(a)) for a in args)}"
    )


def build_nettoyage_cmd(retention: Retention, dossier_donnees: str, depot: str) -> str:
    return commande_restic_second(
        ["--json", "forget", *arguments_retention(retention), "--prune"],
        dossier_donnees, depot,
    )


def build_nettoyage_filets_cmd(dossier_donnees: str, depot: str) -> str:
    """États « avant restauration » seulement : tous gardés pendant
    `GARDE_FILETS` après le plus récent de leur série. `--keep-within-daily`
    ne garderait que le dernier de chaque jour."""
    return commande_restic_second(
        ["--json", "forget", "--tag", TAG_FILET, "--group-by", "host,paths,tags",
         "--keep-within", GARDE_FILETS, "--prune"],
        dossier_donnees, depot,
    )


def build_controle_cmd(dossier_donnees: str, depot: str, relecture: bool = False) -> str:
    """`check` ; `relecture=True` relit en plus 5 % des données (mensuel)."""
    args = ["check"] + (["--read-data-subset=5%"] if relecture else [])
    return commande_restic_second(args, dossier_donnees, depot)


# ============================================================================
#                              CODES DE RETOUR
# ============================================================================
# Codes documentés par restic (075_scripting) : 0 succès, 1 échec, 3 envoi
# incomplet (fichiers illisibles, version quand même créée), 10 dépôt absent,
# 11 verrou impossible, 12 mauvais mot de passe, 130 interrompu. Tout autre
# code est un échec.
CODE_REUSSI = 0
CODE_INCOMPLET = 3
CODE_DEPOT_ABSENT = 10
CODE_VERROU = 11
CODE_MAUVAIS_MDP = 12
CODE_INTERROMPU = 130

_MESSAGES_CODES = {
    CODE_REUSSI: ("Envoi réussi.", "reussite"),
    CODE_INCOMPLET: (
        "Envoi enregistré, mais certains fichiers n'ont pas pu être lus "
        "(fichier en cours d'écriture, droits). La nuit suivante les rattrapera "
        "s'ils sont redevenus lisibles.",
        "info",
    ),
    CODE_DEPOT_ABSENT: (
        "Le coffre est introuvable sur le second serveur. Vérifiez que le "
        "récepteur y tourne, ou rejouez la mise en place du coffre.",
        "probleme",
    ),
    CODE_VERROU: (
        "Le coffre est occupé (nettoyage en cours sur le second serveur). "
        "L'envoi sera retenté la nuit prochaine ; si ça se répète, décalez "
        "l'horaire de l'envoi ou celui du nettoyage.",
        "probleme",
    ),
    CODE_MAUVAIS_MDP: (
        "Le mot de passe du coffre ne correspond pas. Le fichier du mot de "
        "passe sur le serveur principal a peut-être été remplacé.",
        "probleme",
    ),
    CODE_INTERROMPU: ("Envoi interrompu avant la fin.", "probleme"),
    CODE_DEJA_EN_COURS: (
        "Le coffre est occupé (envoi ou rapatriement en cours) : réessayez quand ce sera terminé.",
        "probleme",
    ),
}


def chemins_absents(sortie, chemins) -> list[str]:
    """Dossiers de l'élément que restic n'a pas trouvés.

    restic écrit « <chemin> does not exist, skipping » (texte, sur stderr,
    même avec `--json` ; vérifié avec 0.20.0) et finit en code 3. Avec
    `--volumes-from`, c'est le cas d'un dossier qui n'est pas un volume de
    l'application : il manquerait CHAQUE nuit. Seuls les chemins connus de
    l'élément sont cherchés : rien de la sortie brute n'est repris."""
    texte = _nettoyer_sortie(sortie)
    absents = []
    for valeur in chemins or ():
        chemin_el = str(valeur)
        if f"{chemin_el} does not exist" in texte and chemin_el not in absents:
            absents.append(chemin_el)
    return absents


def expliquer_code(code, sortie="", chemins=()) -> tuple[str, str]:
    """(message rédigé, niveau d'historique `reussite`/`info`/`probleme`).

    Code 3 : si un DOSSIER de l'élément est introuvable (`chemins_absents`),
    c'est une erreur de réglage qui se répétera chaque nuit → `probleme`.
    Sinon (fichier illisible le temps d'une nuit) → `info`."""
    try:
        valeur = int(code)
    except (TypeError, ValueError):
        return "Résultat de l'envoi illisible.", "probleme"
    if valeur == CODE_INCOMPLET:
        absents = chemins_absents(sortie, chemins)
        if absents:
            return (
                "Envoi enregistré SANS ces dossiers, introuvables dans "
                f"l'application : {', '.join(absents)}. Ce ne sont sans doute "
                "pas des volumes de l'application ; corrigez la liste de ce "
                "que le coffre envoie.",
                "probleme",
            )
    if valeur in _MESSAGES_CODES:
        return _MESSAGES_CODES[valeur]
    return f"L'envoi a échoué (code {valeur}).", "probleme"


def envoi_enregistre(code) -> bool:
    """Vrai si une version a été enregistrée (0, ou 3 = incomplet)."""
    try:
        return int(code) in (CODE_REUSSI, CODE_INCOMPLET)
    except (TypeError, ValueError):
        return False


# ============================================================================
#                              LECTURE DES JSON
# ============================================================================
def _objets_json(sortie):
    """Objets JSON d'une sortie, ligne par ligne (`backup --json` écrit un
    objet par ligne) ; lignes de bruit (avertissements) ignorées. Sortie
    lue SANS NFKC : les chemins restent ceux du serveur."""
    for ligne in _nettoyer_sortie(sortie).split("\n"):
        ligne = ligne.strip()
        if not ligne.startswith("{"):
            continue
        try:
            objet = json.loads(ligne)
        except ValueError:
            continue
        if isinstance(objet, dict):
            yield objet


def _entier(valeur) -> int:
    try:
        return max(0, int(valeur))
    except (TypeError, ValueError):
        return 0


def _decimal(valeur) -> float:
    try:
        return max(0.0, float(valeur))
    except (TypeError, ValueError):
        return 0.0


@dataclass(frozen=True)
class ResumeEnvoi:
    fichiers_nouveaux: int
    fichiers_modifies: int
    fichiers_inchanges: int
    octets_ajoutes: int          # avant compression
    octets_ajoutes_stockes: int  # réellement ajoutés au coffre
    octets_traites: int
    duree_s: float
    version: str                 # identifiant court, "" si aucune


def lire_resume_envoi(sortie) -> ResumeEnvoi | None:
    """Résumé de `backup --json` (dernier objet `summary`), `None` si absent
    (envoi échoué avant la fin)."""
    resume = None
    for objet in _objets_json(sortie):
        if objet.get("message_type") == "summary":
            resume = objet
    if resume is None:
        return None
    version = str(resume.get("snapshot_id") or "")[:8]
    return ResumeEnvoi(
        fichiers_nouveaux=_entier(resume.get("files_new")),
        fichiers_modifies=_entier(resume.get("files_changed")),
        fichiers_inchanges=_entier(resume.get("files_unmodified")),
        octets_ajoutes=_entier(resume.get("data_added")),
        octets_ajoutes_stockes=_entier(resume.get("data_added_packed")),
        octets_traites=_entier(resume.get("total_bytes_processed")),
        duree_s=_decimal(resume.get("total_duration")),
        version=version,
    )


def lire_progression(ligne) -> float | None:
    """Pourcentage (0-100) d'une ligne `status` de `backup --json`, sinon None."""
    for objet in _objets_json(ligne):
        if objet.get("message_type") == "status":
            return round(min(1.0, _decimal(objet.get("percent_done"))) * 100, 1)
    return None


@dataclass(frozen=True)
class Version:
    id: str
    court: str
    date: datetime | None
    element_id: str
    chemins: tuple[str, ...]
    hote: str
    # "" = envoi normal ; "etat" = état envoyé juste avant une restauration sur
    # place (le retour arrière) ; "brut" = fichiers bruts d'une base illisible.
    filet: str = ""
    # Fichiers bruts : conteneur de la base (étiquette `base:<conteneur>`).
    base: str = ""
    # Date d'ARRIVÉE sur le second serveur (epoch) : date du fichier de la
    # version dans le dépôt, écrite par rest-server à la réception. Le principal
    # choisit la date d'une version (`backup --time`), pas celle-ci. Ajoutée à
    # la liste par le second serveur (`coffre_scripts.commande_versions_datees`) ;
    # None quand elle n'est pas connue.
    arrivee: int | None = None
    # Version de restic qui a fait l'envoi (`program_version` de restic
    # 0.17 et suivants, « restic 0.20.0 ») ; "" si absente.
    programme: str = ""


def _programme(valeur) -> str:
    """« restic 0.20.0 » (ou « restic 0.18.1-dev (…) ») → « 0.20.0 »."""
    m = re.match(r"^restic ([0-9][0-9.]*)", str(valeur or "").strip())
    return m.group(1).rstrip(".") if m else ""


def _arrivee(valeur) -> int | None:
    """Epoch d'arrivée lue dans la liste enrichie, None si absente ou illisible."""
    if isinstance(valeur, bool):
        return None
    try:
        nombre = int(float(valeur))
    except (TypeError, ValueError, OverflowError):
        return None
    return nombre if nombre > 0 else None


def _date_restic(texte) -> datetime | None:
    """Date RFC 3339 de restic (nanosecondes, fuseau) → datetime avec fuseau.

    Avant Python 3.11, `fromisoformat` n'accepte que 3 ou 6 décimales. Go en
    écrit de 1 à 9 (les zéros de fin sont retirés) : on les ramène toujours
    à 6 exactement (Ubuntu 22.04 a Python 3.10).
    """
    brut = _normaliser(texte)
    if not brut:
        return None
    brut = brut.replace("Z", "+00:00")
    correspondance = re.match(r"^(.*T\d\d:\d\d:\d\d)(\.\d+)?(.*)$", brut)
    if not correspondance:
        return None
    debut, fraction, fuseau = correspondance.groups()
    fraction = (fraction or "")[:7]
    if fraction:
        fraction = fraction.ljust(7, "0")
    try:
        return datetime.fromisoformat(debut + fraction + fuseau)
    except ValueError:
        return None


def formater_date(date: datetime | None) -> str:
    """JJ/MM/AAAA à HH:MM, à l'heure de ce PC (Europe/Paris)."""
    if date is None:
        return "date inconnue"
    try:
        locale = date.astimezone() if date.tzinfo else date
    except (OverflowError, OSError, ValueError):
        return "date inconnue"
    return locale.strftime("%d/%m/%Y à %H:%M")


# Étiquettes des versions faites juste avant une restauration sur place. Elles
# forment leur propre série (la rétention groupe par étiquettes) : l'envoi de
# la nuit suivante ne les pousse donc pas dehors.
TAG_FILET = "avant-restauration"
TAG_BRUT = "fichiers-bruts"
TAG_BASE = "base:"
# Les états « avant restauration » sont gardés tous pendant ce délai après le
# plus récent de leur série (`build_nettoyage_filets_cmd`) : la règle « un par
# jour » effacerait le premier de deux restaurations faites le même jour,
# celui qui contient l'état d'origine.
GARDE_FILETS = "30d"


def _filet_des_tags(tags) -> str:
    textes = {str(t) for t in tags or []}
    if TAG_FILET not in textes:
        return ""
    return "brut" if TAG_BRUT in textes else "etat"


def _element_des_tags(tags) -> str:
    for tag in tags or []:
        texte = str(tag)
        if texte.startswith("source:"):
            return texte[len("source:"):]
    return ""


def _base_des_tags(tags) -> str:
    for tag in tags or []:
        texte = str(tag)
        if texte.startswith(TAG_BASE) and _RE_CONTENEUR.fullmatch(texte[len(TAG_BASE):]):
            return texte[len(TAG_BASE):]
    return ""


def lire_versions(sortie) -> list[Version]:
    """Versions de `snapshots --json` (un tableau), plus récentes d'abord.

    Le tableau est cherché au DÉBUT d'une ligne : un avertissement placé
    avant et contenant un crochet ne doit pas le masquer."""
    brut = _nettoyer_sortie(sortie)
    liste = None
    position = 0
    for ligne in brut.split("\n"):
        if ligne.lstrip().startswith("["):
            try:
                liste, _ = json.JSONDecoder().raw_decode(brut[position:].lstrip())
                break
            except ValueError:
                pass
        position += len(ligne) + 1
    if liste is None:
        return []
    versions: list[Version] = []
    for item in liste if isinstance(liste, list) else []:
        if not isinstance(item, dict):
            continue
        ident = str(item.get("id") or "")
        versions.append(Version(
            id=ident,
            court=ident[:8],
            date=_date_restic(item.get("time")),
            element_id=_element_des_tags(item.get("tags")),
            chemins=tuple(str(c) for c in item.get("paths") or []),
            hote=str(item.get("hostname") or ""),
            filet=_filet_des_tags(item.get("tags")),
            base=_base_des_tags(item.get("tags")),
            arrivee=_arrivee(item.get("arrivee")),
            programme=_programme(item.get("program_version")),
        ))
    plancher = datetime.min.replace(tzinfo=None)

    def cle(v: Version):
        if v.date is None:
            return plancher
        return v.date.astimezone().replace(tzinfo=None) if v.date.tzinfo else v.date

    versions.sort(key=cle, reverse=True)
    return versions


# Au-delà de ce nombre de versions d'une même série en 24 heures, l'ajout est
# jugé suspect (une nuit normale en crée une ; marge pour les envois manuels).
SEUIL_VERSIONS_PAR_JOUR = 6
# Tolérance d'horloge avant de juger une version « dans le futur ».
TOLERANCE_FUTUR_S = 3600
# Écart toléré entre l'ordre des dates annoncées et l'ordre d'arrivée sur le
# second serveur, avant de juger une version « antidatée ».
TOLERANCE_ARRIVEE_S = 3600


def versions_antidatees(versions: list[Version]) -> list[Version]:
    """Versions arrivées APRÈS une version de la même série (élément +
    chemins) qui se dit pourtant plus récente qu'elles.

    Faille relevée le 21/12/2026 (relecture avant la bêta, essai avec restic
    0.20.0) : la rétention garde « la dernière version de chaque jour, semaine,
    mois ». Un principal piraté qui ajoute après coup une version vide datée
    de 23:59 pour chaque jour passé (`backup --time`) prenait ainsi la place de
    toutes les vraies, sans version dans le futur ni rafale. Il ne choisit
    pourtant pas la date d'ARRIVÉE (`Version.arrivee`) : une telle version
    arrive après des versions qui se disent plus récentes qu'elle. Un envoi
    normal, même très long, ne le fait jamais : les envois se suivent sous
    verrou. Une horloge du principal qui recule donne le même signe, et doit
    se voir aussi. Les versions sans date ou sans arrivée sont ignorées.
    Même règle que le filtre jq du nettoyage (`coffre_scripts`).
    """
    series: dict[tuple, list[Version]] = {}
    for v in versions:
        if v.date is None or v.date.tzinfo is None or v.arrivee is None:
            continue
        series.setdefault((v.element_id, v.chemins), []).append(v)
    suspectes: list[Version] = []
    for serie in series.values():
        for v in serie:
            annonce = v.date.timestamp()
            if any(w.date.timestamp() > annonce + TOLERANCE_ARRIVEE_S
                   and w.arrivee + TOLERANCE_ARRIVEE_S < v.arrivee
                   for w in serie):
                suspectes.append(v)
    return suspectes


def anomalies_versions(versions: list[Version], maintenant: datetime | None = None) -> list[str]:
    """Signes qu'un principal piraté remplit le coffre de fausses versions
    (messages rédigés, vide si tout est normal) :
      * une version datée dans le futur (`backup --time`) ;
      * une version antidatée (`versions_antidatees`) ;
      * trop de versions d'une même série (élément + chemins) en 24 heures.
    La rétention par durées garde ces versions avec les bonnes ; c'est ce
    contrôle qui doit alerter avant que la fenêtre de rétention ne passe."""
    from datetime import timedelta, timezone
    actuel = maintenant or datetime.now(timezone.utc)
    if actuel.tzinfo is None:
        actuel = actuel.astimezone()
    messages: list[str] = []
    futures = [v for v in versions
               if v.date is not None and v.date.tzinfo is not None
               and (v.date - actuel).total_seconds() > TOLERANCE_FUTUR_S]
    if futures:
        messages.append(
            f"{len(futures)} version(s) datée(s) dans le futur : le serveur "
            "principal a peut-être été piraté."
        )
    antidatees = versions_antidatees(versions)
    if antidatees:
        messages.append(
            f"{len(antidatees)} version(s) antidatée(s) : arrivées après des versions "
            "qui se disent plus récentes. Le serveur principal a peut-être été piraté, "
            "ou son horloge a reculé."
        )
    series: dict[tuple, int] = {}
    for v in versions:
        if v.date is None or v.date.tzinfo is None:
            continue
        if timedelta(0) <= actuel - v.date <= timedelta(days=1):
            cle = (v.element_id, v.chemins)
            series[cle] = series.get(cle, 0) + 1
    for (element_id, _chemins), nombre in sorted(series.items()):
        if nombre > SEUIL_VERSIONS_PAR_JOUR:
            messages.append(
                f"« {element_id or 'sans élément'} » : {nombre} versions en "
                "24 heures, bien plus qu'une par nuit."
            )
    return messages


@dataclass(frozen=True)
class StatsCoffre:
    octets: int
    octets_non_compresses: int
    versions: int


def lire_stats(sortie) -> StatsCoffre | None:
    for objet in _objets_json(sortie):
        if "total_size" in objet:
            return StatsCoffre(
                octets=_entier(objet.get("total_size")),
                octets_non_compresses=_entier(objet.get("total_uncompressed_size")),
                versions=_entier(objet.get("snapshots_count")),
            )
    return None


def taille_lisible(octets) -> str:
    """Taille lisible (règle commune de `core/tailles.py`) ; « 0 o » si illisible."""
    from core.tailles import taille_lisible as _commune
    return _commune(_entier(octets), "0 o")


def duree_lisible(secondes) -> str:
    total = int(round(_decimal(secondes)))
    heures, reste = divmod(total, 3600)
    minutes, sec = divmod(reste, 60)
    if heures:
        return f"{heures} h {minutes:02d} min"
    if minutes:
        return f"{minutes} min {sec:02d} s"
    return f"{sec} s"


def libelle_resume(resume: ResumeEnvoi | None) -> str:
    """Phrase pour la carte et l'historique : jamais de sortie brute."""
    if resume is None:
        return "Aucun résumé d'envoi disponible."
    def accord(nombre: int, singulier: str, pluriel: str) -> str:
        return f"{nombre} {singulier if nombre <= 1 else pluriel}"

    return (
        f"{taille_lisible(resume.octets_ajoutes_stockes)} ajoutés au coffre "
        f"({accord(resume.fichiers_nouveaux, 'nouveau fichier', 'nouveaux fichiers')}, "
        f"{accord(resume.fichiers_modifies, 'modifié', 'modifiés')}) "
        f"en {duree_lisible(resume.duree_s)}."
    )
