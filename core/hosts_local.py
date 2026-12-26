"""core/hosts_local.py — gestion du fichier hosts de la machine LOCALE.

Particularité assumée : c'est le SEUL module qui agit sur le poste qui fait
tourner l'appli, pas sur le serveur distant via SSH. Il sert à contourner le
*NAT hairpinning* — la box grand public qui ne sait pas renvoyer vers l'intérieur
du réseau une requête adressée à son IP publique. Résultat classique : depuis le
LAN, `https://service.mondomaine.fr` est injoignable alors qu'il marche depuis
l'extérieur. On règle ça, POUR CE POSTE, en pointant chaque domaine directement
vers l'adresse locale du serveur dans le fichier hosts.

Deux limites structurantes du procédé :
  * pas de *wildcard* — hosts ne connaît pas `*.mondomaine.fr` : on maintient une
    LISTE de noms, un par service ;
  * écriture réservée à admin / root — d'où le couple « Copier le bloc » (marche
    toujours) / « Appliquer » (si l'appli a les droits) côté interface.

Ce module est **pur et sans Qt** : toutes les fonctions qui touchent au disque
prennent le chemin en paramètre, ce qui rend la logique testable sur un fichier
temporaire — JAMAIS le vrai hosts. `chemin_hosts()` donne l'emplacement réel.

Nos entrées vivent dans un BLOC DÉLIMITÉ par des marqueurs : on ne remplace que
ce bloc, jamais les lignes système (localhost…) autour.
"""
from __future__ import annotations

import ipaddress
import os
import re
import shutil
import tempfile

# Marqueurs du bloc géré par l'appli. On ne touche qu'à ce qui est entre eux.
MARQUEUR_DEBUT = "# >>> gestionnaire-serveur — ne pas éditer à la main >>>"
MARQUEUR_FIN = "# <<< gestionnaire-serveur <<<"

# Nom d'hôte : labels [A-Za-z0-9-] de 1 à 63 caractères, ni tiret en tête ni en
# queue, séparés par des points, 253 caractères au total au maximum.
_HOTE_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)"
    r"(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*$"
)


# ---------------------------------------------------------------- emplacement
def chemin_hosts() -> str:
    """Chemin du fichier hosts selon l'OS.

    Windows : `%SystemRoot%\\System32\\drivers\\etc\\hosts` ; ailleurs (Linux,
    macOS) : `/etc/hosts`.
    """
    if os.name == "nt":
        racine = os.environ.get("SystemRoot") or r"C:\Windows"
        return os.path.join(racine, "System32", "drivers", "etc", "hosts")
    return "/etc/hosts"


# ------------------------------------------------------------------ validation
def valider_ip(adresse: str) -> bool:
    """Vraie si `adresse` est une IP (v4 ou v6) valide."""
    try:
        ipaddress.ip_address((adresse or "").strip())
        return True
    except ValueError:
        return False


def ip_privee(adresse: str) -> bool:
    """Vraie si `adresse` est une IP de réseau local (hors boucle locale).

    Sert à décider si on peut PRÉ-REMPLIR l'adresse du serveur avec l'hôte de
    connexion SSH : une IP privée (192.168.x, 10.x, 172.16-31.x) est une adresse
    LAN plausible ; une IP publique, un nom DNS ou 127.0.0.1 ne le sont pas.
    """
    try:
        ip = ipaddress.ip_address((adresse or "").strip())
    except ValueError:
        return False
    return ip.is_private and not ip.is_loopback


def valider_nom_hote(nom: str) -> bool:
    """Vraie si `nom` est un nom d'hôte acceptable (un point final est toléré)."""
    nom = (nom or "").strip().rstrip(".")
    return bool(nom) and bool(_HOTE_RE.match(nom))


# --------------------------------------------------------------- bloc en texte
def entrees_pour(ip: str, noms) -> list[tuple[str, str]]:
    """Fabrique la liste `(ip, nom)` à partir d'une IP unique et de noms."""
    return [(ip, nom) for nom in noms]


def rendre_bloc(entrees: list[tuple[str, str]]) -> str:
    """Texte du bloc géré (marqueurs compris). Chaîne vide si aucune entrée."""
    if not entrees:
        return ""
    lignes = [MARQUEUR_DEBUT]
    lignes += [f"{ip}\t{nom}" for ip, nom in entrees]
    lignes.append(MARQUEUR_FIN)
    return "\n".join(lignes)


def _localiser_bloc(lignes: list[str]) -> tuple[int, int] | None:
    """Indices (début, fin) des lignes de marqueurs, ou None si pas de bloc."""
    debut = None
    for i, ligne in enumerate(lignes):
        marque = ligne.strip()
        if marque == MARQUEUR_DEBUT:
            debut = i
        elif marque == MARQUEUR_FIN and debut is not None:
            return debut, i
    return None


def extraire_entrees(texte: str) -> list[tuple[str, str]]:
    """Entrées `(ip, nom)` déjà présentes dans le bloc géré du texte."""
    lignes = (texte or "").splitlines()
    region = _localiser_bloc(lignes)
    if region is None:
        return []
    debut, fin = region
    entrees: list[tuple[str, str]] = []
    for ligne in lignes[debut + 1:fin]:
        contenu = ligne.strip()
        if not contenu or contenu.startswith("#"):
            continue
        morceaux = contenu.split()
        ip = morceaux[0]
        for nom in morceaux[1:]:  # une ligne hosts peut porter plusieurs noms
            entrees.append((ip, nom))
    return entrees


def _joindre(lignes: list[str]) -> str:
    """Recolle des lignes en garantissant exactement un saut de ligne final."""
    texte = "\n".join(lignes).rstrip("\n")
    return texte + "\n" if texte else ""


def fusionner(texte: str, entrees: list[tuple[str, str]]) -> str:
    """Remplace (ou insère, ou retire) NOTRE bloc dans `texte`, reste intact.

    Idempotent : réappliquer les mêmes entrées ne change rien. Une liste vide
    retire le bloc géré. Le contenu système (localhost…) n'est jamais touché.
    """
    texte = texte or ""
    lignes = texte.splitlines()
    bloc = rendre_bloc(entrees)
    region = _localiser_bloc(lignes)

    if region is not None:
        debut, fin = region
        avant, apres = lignes[:debut], lignes[fin + 1:]
        if bloc:
            return _joindre(avant + bloc.splitlines() + apres)
        return _joindre(avant + apres)

    # Aucun bloc existant.
    if not bloc:
        return _joindre(lignes)
    corps = texte.rstrip("\n")
    if corps:
        return corps + "\n\n" + bloc + "\n"
    return bloc + "\n"


def retirer_bloc(texte: str) -> str:
    """Retire le bloc géré (équivaut à fusionner sans entrée)."""
    return fusionner(texte, [])


# ---------------------------------------------------------------------- disque
def lire(chemin: str) -> str:
    """Contenu du fichier hosts. Chaîne vide si absent/illisible."""
    try:
        with open(chemin, "r", encoding="utf-8", errors="replace") as fichier:
            return fichier.read()
    except OSError:
        return ""


def peut_ecrire(chemin: str) -> bool:
    """L'appli a-t-elle le droit d'écrire dans ce fichier ?

    On l'ouvre réellement en lecture-écriture (`r+`) sans rien modifier : c'est
    le seul test fiable sous Windows, où `os.access(W_OK)` ignore l'élévation et
    les ACL. Un fichier absent ou protégé rend False.
    """
    try:
        with open(chemin, "r+", encoding="utf-8"):
            return True
    except OSError:
        return False


def ecrire(chemin: str, texte: str) -> None:
    """Écrit `texte` dans hosts, de façon atomique et avec copie de sûreté.

    Une copie `<hosts>.bak` est faite avant toute réécriture (best effort), puis
    le nouveau contenu passe par un fichier temporaire du même dossier remplacé
    d'un coup (`os.replace`) : jamais de fichier hosts à moitié écrit. Les fins
    de ligne suivent l'OS (CRLF sous Windows, LF ailleurs). Lève `OSError` si
    l'écriture est refusée — à l'appelant de le présenter.
    """
    dossier = os.path.dirname(os.path.abspath(chemin))
    if os.path.exists(chemin):
        try:
            shutil.copy2(chemin, chemin + ".bak")
        except OSError:
            pass  # la copie de courtoisie ne doit jamais bloquer l'écriture
    fd, temporaire = tempfile.mkstemp(dir=dossier, prefix=".hosts-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as sortie:
            sortie.write(texte)
        os.replace(temporaire, chemin)
    except OSError:
        try:
            os.unlink(temporaire)
        except OSError:
            pass
        raise


def appliquer(chemin: str, entrees: list[tuple[str, str]]) -> None:
    """Lit hosts, y fusionne `entrees`, réécrit. Lève `OSError` si refusé."""
    ecrire(chemin, fusionner(lire(chemin), entrees))
