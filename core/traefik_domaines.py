"""core/traefik_domaines.py — domaines publiés par Traefik (voie Pangolin).

Pendant de `core/npm_domaines.py` pour la voie tout-en-un : Pangolin ne range
pas ses ressources dans des fichiers lisibles, mais il les pousse à Traefik, qui
les expose sur son API locale (`api.insecure: true` dans la recette
`core/pangolin.py` : port 8080, écouté DANS la pile réseau de Gerbil, jamais
publié). On l'interroge depuis le conteneur Traefik lui-même — image Alpine,
donc `wget` de busybox — sans identifiant, par le même canal SSH + `docker`.

La réponse liste tous les routeurs HTTP : ceux du fichier dynamique (le tableau
de bord Pangolin) comme ceux des ressources. On n'en garde que les noms tirés
des règles `Host(`…`)`, sans analyser le JSON : un changement de forme de l'API
ne casse pas la détection tant que la syntaxe des règles tient.

Pur et testable, comme son voisin NPM.
"""
from __future__ import annotations

import re

from core.hosts_local import valider_nom_hote

# `Host(`nom`)` — le `\b` écarte `HostRegexp(` et `HostSNI(` : on veut un nom
# exact, pas un motif. Dans le JSON de l'API, le backtick n'est pas échappé.
_HOST_RE = re.compile(r"\bHost\(`([^`]+)`\)")


def commande_routeurs(conteneur: str) -> str:
    """Commande docker rendant la liste JSON des routeurs HTTP de Traefik.

    Pas de `|| true` ici, contrairement à NPM : une API injoignable ou un
    `wget` absent est un vrai échec, dont le message doit remonter.
    """
    return (f"docker exec {conteneur} "
            f"wget -qO- http://127.0.0.1:8080/api/http/routers")


def extraire_domaines(sortie: str) -> list[str]:
    """Noms d'hôte valides trouvés dans les règles `Host(`…`)`, dédoublonnés, triés."""
    domaines: list[str] = []
    for correspondance in _HOST_RE.finditer(sortie or ""):
        nom = correspondance.group(1).strip().lower().rstrip(".")
        if valider_nom_hote(nom) and nom not in domaines:
            domaines.append(nom)
    return sorted(domaines)


def detecter_conteneur_traefik(conteneurs) -> str | None:
    """Nom du conteneur Traefik dans une liste de `ContainerInfo`, ou None.

    Repère l'image `traefik` (officielle `traefik:vX`, ou `docker.io/traefik`)
    — celle que déploie la recette Pangolin.
    """
    for conteneur in conteneurs or []:
        image = (getattr(conteneur, "image", "") or "").lower()
        if "traefik" in image:
            return getattr(conteneur, "name", None)
    return None


def est_conteneur_traefik(conteneurs, nom: str) -> bool:
    """Vrai si le conteneur `nom` de la liste tourne sur une image Traefik."""
    for conteneur in conteneurs or []:
        if getattr(conteneur, "name", None) == nom:
            image = (getattr(conteneur, "image", "") or "").lower()
            return "traefik" in image
    return False
