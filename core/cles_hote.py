"""core/cles_hote.py — index « hôte:port » des clés d'hôte retenues par l'appli.

Un seul fabricant d'index pour les deux magasins (`known_hosts.json` et
`known_hosts_unlock.json`). Pourquoi (25/12/2026) : paramiko appelle la
politique de clé d'hôte avec « hôte » sur le port 22, mais avec « [hôte]:port »
sur tout autre port. L'appli y ajoutait encore le port, et rangeait la clé sous
« [hôte]:2222:2222 » alors que tout le reste la cherche sous « hôte:2222 ».
Résultat sur un port autre que 22 : la clé de dropbear lue sur le serveur ne
servait jamais, le lien web en console ne trouvait pas la clé, et « oublier ce
serveur » la laissait en place.
"""
from __future__ import annotations

import re

_RE_CROCHETS = re.compile(r"^\[(?P<hote>.+)\]:(?P<port>\d+)$")
_RE_ANCIEN_INDEX = re.compile(r"^\[(?P<hote>.+)\]:(?P<port>\d+):(?P=port)$")


def index_hote(hostname: str, port: int) -> str:
    """« hôte:port », que paramiko ait donné « hôte » ou « [hôte]:port »."""
    texte = str(hostname or "").strip()
    trouve = _RE_CROCHETS.match(texte)
    if trouve and int(trouve["port"]) == int(port):
        texte = trouve["hote"]
    return f"{texte}:{int(port)}"


def magasin_normalise(donnees) -> dict:
    """Contenu d'un magasin, anciens index « [hôte]:port:port » corrigés.

    Une clé déjà acceptée reste donc connue après la mise à jour. Si les deux
    formes existent, « hôte:port » l'emporte : côté dropbear, c'est celle qui a
    été lue sur le serveur lui-même.
    """
    if not isinstance(donnees, dict):
        return {}
    propre = {cle: v for cle, v in donnees.items() if not _RE_ANCIEN_INDEX.match(str(cle))}
    for cle, valeur in donnees.items():
        trouve = _RE_ANCIEN_INDEX.match(str(cle))
        if trouve:
            propre.setdefault(f"{trouve['hote']}:{trouve['port']}", valeur)
    return propre
