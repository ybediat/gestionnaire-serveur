"""core/npm_domaines.py — domaines déclarés dans Nginx Proxy Manager (voie 1).

On lit les fichiers de conf que NPM génère (`/data/nginx/proxy_host/*.conf`) et on
en extrait la directive `server_name`. AUCUN identifiant requis — contrairement à
l'API REST de NPM, qui exigerait le mot de passe admin — et ça passe par le même
canal SSH + `docker` que le reste de l'appli.

Pur et testable : `commande_server_names` fabrique la commande, `extraire_domaines`
parse la sortie, `detecter_conteneur_npm` repère le conteneur. La validation d'un
nom réutilise `core.hosts_local.valider_nom_hote` — c'est elle qui écarte le
catch-all `server_name _;` et les jokers `*.domaine`.
"""
from __future__ import annotations

import re

from core.hosts_local import valider_nom_hote

# `server_name <noms>;` en début de ligne (indentation tolérée). Une ligne
# commentée `# server_name …` ne matche pas : « # » n'est pas un caractère blanc.
_SERVER_NAME_RE = re.compile(r"^\s*server_name\s+([^;]+);", re.MULTILINE)


def commande_server_names(conteneur: str) -> str:
    """Commande docker rendant les lignes `server_name` de tous les hôtes NPM.

    `grep -rhs` : récursif, sans nom de fichier (`-h`), sans message d'erreur si
    le dossier manque (`-s`) ; `|| true` pour ne jamais sortir en erreur (aucun
    hôte = sortie vide, pas un échec). Le chemin `/data` est fixe DANS le
    conteneur : inutile de deviner où le volume est monté côté hôte.
    """
    return (f"docker exec {conteneur} sh -c "
            f"'grep -rhs server_name /data/nginx/proxy_host/ || true'")


def extraire_domaines(sortie: str) -> list[str]:
    """Noms d'hôte valides trouvés dans une sortie de lignes `server_name …;`.

    Dédoublonne, trie, et écarte tout ce qui n'est pas un nom d'hôte (le
    catch-all `_`, un joker `*.domaine`) via `valider_nom_hote`.
    """
    domaines: list[str] = []
    for correspondance in _SERVER_NAME_RE.finditer(sortie or ""):
        for jeton in correspondance.group(1).split():
            if valider_nom_hote(jeton) and jeton not in domaines:
                domaines.append(jeton)
    return sorted(domaines)


def detecter_conteneur_npm(conteneurs) -> str | None:
    """Nom du conteneur NPM dans une liste de `ContainerInfo`, ou None.

    Repère l'image officielle `jc21/nginx-proxy-manager` — on tolère toute image
    contenant « nginx-proxy-manager » (tags, miroirs). Rend le premier trouvé ;
    à défaut, l'appelant laisse l'utilisateur choisir dans la liste.
    """
    for conteneur in conteneurs or []:
        image = (getattr(conteneur, "image", "") or "").lower()
        if "nginx-proxy-manager" in image:
            return getattr(conteneur, "name", None)
    return None
