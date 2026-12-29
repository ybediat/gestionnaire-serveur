"""core/version_epinglee.py — changer l'étiquette d'une image épinglée.

Une image épinglée (`vaultwarden/server:1.37.1`) ne bouge jamais d'elle-même :
« Mettre à jour » retélécharge la MÊME étiquette. Quand la sonde de la page
Mises à jour sait qu'une version plus récente existe, le seul vrai geste est de
réécrire l'étiquette dans le compose (ou dans le `.env` qui la porte), puis de
recréer le service. Ce module prépare ce changement, sans Qt ni connexion :

* `etiquette_cible` déduit la nouvelle étiquette en gardant la FORME de
  l'ancienne (préfixe `v`, nombre de numéros, variante `-alpine`) ;
* `preparer_changement` trouve où l'étiquette est écrite et rend les fichiers
  modifiés ligne à ligne — tout le reste du fichier est laissé tel quel
  (commentaires, guillemets, ordre), jamais réécrit par un analyseur YAML.

On ne devine pas : au moindre doute (image entièrement en variable, étiquette
trouvée à deux endroits contradictoires, variable absente du `.env`), le
module refuse avec une raison, et la page propose « Modifier le compose… ».
La page vérifie aussi que l'étiquette existe sur le registre AVANT d'écrire.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from core.updates import numeros_version


class ChangementImpossible(Exception):
    """Refus argumenté, à montrer tel quel à l'utilisateur."""


# ----------------------------------------------------------------- étiquettes
_FORME_ETIQUETTE = re.compile(r"^(v?)(\d+(?:\.\d+)*)([-_+].*)?$", re.IGNORECASE)


def separer_image(ref: str) -> tuple[str, str]:
    """`ghcr.io:443/a/b:1.2@sha256:…` → (`ghcr.io:443/a/b`, `1.2`).

    Le `:` d'un port de registre n'est pas une étiquette : seul celui qui suit
    le dernier `/` compte. Sans étiquette, rend "" (Docker comprend `latest`).
    """
    ref = (ref or "").strip().split("@", 1)[0]
    # Le premier `:` hors `${…}` après le dernier `/` : `${TAG:-1.2}` en
    # contient un qui n'est pas le séparateur.
    debut = ref.rfind("/") + 1
    profondeur = 0
    for i in range(debut, len(ref)):
        c = ref[i]
        if c == "{":
            profondeur += 1
        elif c == "}":
            profondeur = max(0, profondeur - 1)
        elif c == ":" and profondeur == 0:
            return ref[:i], ref[i + 1:]
    return ref, ""


def depot_normalise(depot: str) -> str:
    """Nom de dépôt comparable : `docker.io/library/postgres` == `postgres`."""
    d = (depot or "").strip().lower()
    for prefixe in ("docker.io/", "index.docker.io/", "registry-1.docker.io/"):
        if d.startswith(prefixe):
            d = d[len(prefixe):]
            break
    if d.startswith("library/"):
        d = d[len("library/"):]
    return d


def etiquette_cible(tag_actuel: str, version_latest: str) -> str:
    """Nouvelle étiquette à la forme de l'ancienne, "" si on ne sait pas.

    `1.37.1` + `1.37.2` → `1.37.2` ; `v1.34` + `1.35.2` → `v1.35` (le tag
    court suit une série, on garde la série) ; `16.4-alpine` + `16.6` →
    `16.6-alpine`. Une variante qui porte un numéro (`-ls123` de linuxserver)
    change à chaque publication : impossible à deviner, on renonce.
    """
    m = _FORME_ETIQUETTE.match((tag_actuel or "").strip())
    dernier = numeros_version(version_latest)
    if not m or not dernier:
        return ""
    prefixe, numeros, variante = m.group(1), m.group(2), m.group(3) or ""
    actuels = tuple(int(n) for n in numeros.split("."))
    if any(c.isdigit() for c in variante):
        return ""
    if len(dernier) < len(actuels):
        # `latest` lu « 3.9 » face à `3.8.1` : quel correctif ? On ne sait pas.
        return ""
    nouveaux = dernier[: len(actuels)]
    if nouveaux <= actuels:
        return ""
    return prefixe + ".".join(str(n) for n in nouveaux) + variante


# ------------------------------------------------------------- dans le compose
# Une ligne `image:` d'un service, guillemets et commentaire de fin compris.
_LIGNE_IMAGE = re.compile(
    r"^(?P<avant>\s*image\s*:\s*)(?P<q>[\"']?)(?P<valeur>[^\"'\s#]+)(?P=q)"
    r"(?P<apres>\s*(?:#.*)?)$"
)
# Étiquette portée par une variable : `${VW_TAG}`, `${VW_TAG:-1.37.1}`, `$VW_TAG`.
_TAG_VARIABLE = re.compile(
    r"^\$(?:\{(?P<nom>[A-Za-z_]\w*)(?::?-(?P<defaut>[^}]*))?\}|(?P<nu>[A-Za-z_]\w*))$"
)


@dataclass(frozen=True)
class FichierModifie:
    """Un fichier à réécrire : chemin, contenu lu, contenu à écrire."""

    chemin: str
    avant: str
    apres: str


@dataclass
class Changement:
    """Ce que l'appli va faire, pour la confirmation puis l'écriture."""

    image_avant: str
    image_apres: str
    fichiers: list[FichierModifie] = field(default_factory=list)
    # Nombre de lignes `image:` touchées : plus d'une = image partagée par
    # plusieurs services (Nextcloud + cron…), on met alors toute l'appli à jour.
    occurrences: int = 0
    variable: str = ""


def _remplacer_ligne(lignes: list[str], index: int, nouvelle_valeur: str) -> None:
    """Remplace la seule valeur d'une ligne `image:`, fin de ligne comprise."""
    brut = lignes[index]
    fin = "\r\n" if brut.endswith("\r\n") else ("\n" if brut.endswith("\n") else "")
    corps = brut[: len(brut) - len(fin)]
    m = _LIGNE_IMAGE.match(corps)
    lignes[index] = (
        f"{m.group('avant')}{m.group('q')}{nouvelle_valeur}{m.group('q')}"
        f"{m.group('apres')}{fin}"
    )


def _lignes_image(texte: str, depot: str):
    """(index, valeur, tag) des lignes `image:` qui visent ce dépôt."""
    cible = depot_normalise(depot)
    lignes = texte.splitlines(keepends=True)
    trouvees = []
    for i, brut in enumerate(lignes):
        m = _LIGNE_IMAGE.match(brut.rstrip("\r\n"))
        if not m:
            continue
        valeur = m.group("valeur")
        dep, tag = separer_image(valeur)
        if "$" in dep:
            # Image entière en variable : on ne sait pas si c'est la nôtre.
            if "$" in valeur and not tag:
                trouvees.append((i, valeur, None))
            continue
        if depot_normalise(dep) == cible:
            trouvees.append((i, valeur, tag))
    return lignes, trouvees


def _remplacer_env(texte_env: str, nom: str, ancien: str, nouveau: str) -> str:
    """Réécrit `NOM=ancien` dans le `.env` ; lève si absent ou ambigu."""
    motif = re.compile(
        r"^(?P<avant>\s*(?:export\s+)?" + re.escape(nom) + r"\s*=\s*)"
        r"(?P<q>[\"']?)(?P<valeur>[^\"'#\s]*)(?P=q)(?P<apres>\s*(?:#.*)?)$"
    )
    lignes = texte_env.splitlines(keepends=True)
    trouvees = []
    for i, brut in enumerate(lignes):
        corps = brut.rstrip("\r\n")
        m = motif.match(corps)
        if m:
            trouvees.append((i, m, brut[len(corps):]))
    if not trouvees:
        raise ChangementImpossible(
            f"La variable {nom} n'est pas définie dans le fichier .env de "
            "l'application."
        )
    # Docker Compose retient la DERNIÈRE définition : c'est elle qui compte.
    i, m, fin = trouvees[-1]
    if m.group("valeur") != ancien:
        raise ChangementImpossible(
            f"Le fichier .env donne {nom}={m.group('valeur')}, et non {ancien} : "
            "il a sans doute changé depuis la vérification. Revérifiez les mises "
            "à jour."
        )
    lignes[i] = f"{m.group('avant')}{m.group('q')}{nouveau}{m.group('q')}{m.group('apres')}{fin}"
    return "".join(lignes)


def preparer_changement(
    image: str, nouvelle_etiquette: str,
    composes: list[tuple[str, str]], env: tuple[str, str] | None = None,
) -> Changement:
    """Trouve l'étiquette de `image` et prépare les fichiers modifiés.

    `composes` : (chemin, contenu) des fichiers compose de l'application ;
    `env` : (chemin, contenu) de son `.env` (contenu "" s'il n'existe pas), ou
    None s'il n'a pas encore été lu : une variable trouvée est alors rendue dans
    `Changement.variable`, et la page lit le `.env` avant de rappeler.
    """
    depot, tag = separer_image(image)
    if not tag or not nouvelle_etiquette:
        raise ChangementImpossible("Cette image n'a pas d'étiquette de version.")
    image_apres = f"{depot}:{nouvelle_etiquette}"
    changement = Changement(image, image_apres)

    variables: set[str] = set()
    for chemin, texte in composes:
        lignes, trouvees = _lignes_image(texte or "", depot)
        modifie = False
        for i, valeur, tag_ecrit in trouvees:
            if tag_ecrit is None:
                raise ChangementImpossible(
                    f"L'image est entièrement donnée par une variable ({valeur}) "
                    "dans le compose : à changer à la main."
                )
            if tag_ecrit == tag:
                _remplacer_ligne(lignes, i, f"{separer_image(valeur)[0]}:{nouvelle_etiquette}")
                changement.occurrences += 1
                modifie = True
                continue
            var = _TAG_VARIABLE.match(tag_ecrit)
            if not var:
                continue   # même dépôt, autre étiquette : un autre service
            nom = var.group("nom") or var.group("nu")
            defaut = var.group("defaut")
            if env is None:
                # .env pas encore lu : la page le lit puis rappelle.
                variables.add(nom)
                changement.occurrences += 1
            elif re.search(
                r"^\s*(?:export\s+)?" + re.escape(nom) + r"\s*=", env[1], re.MULTILINE
            ):
                variables.add(nom)
                changement.occurrences += 1
            elif defaut == tag:
                # Pas dans le .env : c'est la valeur par défaut qui s'applique.
                dep_ecrit = separer_image(valeur)[0]
                _remplacer_ligne(
                    lignes, i, f"{dep_ecrit}:${{{nom}:-{nouvelle_etiquette}}}"
                )
                changement.occurrences += 1
                modifie = True
            else:
                raise ChangementImpossible(
                    f"L'étiquette vient de la variable {nom}, introuvable dans le "
                    ".env de l'application : à changer à la main."
                )
        if modifie:
            changement.fichiers.append(FichierModifie(chemin, texte, "".join(lignes)))

    if len(variables) > 1:
        raise ChangementImpossible(
            "L'étiquette est donnée par plusieurs variables "
            f"({', '.join(sorted(variables))}) : à changer à la main."
        )
    if variables:
        changement.variable = variables.pop()
        if env is None:
            return changement   # la page doit d'abord lire le .env
        changement.fichiers.append(FichierModifie(
            env[0], env[1], _remplacer_env(env[1], changement.variable, tag,
                                           nouvelle_etiquette),
        ))
    if not changement.occurrences:
        raise ChangementImpossible(
            f"L'étiquette « {tag} » de {depot} n'a pas été trouvée dans le compose "
            "de l'application : à changer à la main."
        )
    return changement


def est_majeure(tag_avant: str, tag_apres: str) -> bool:
    """Le passage change-t-il de version majeure (le 2e numéro en 0.x) ?"""
    avant, apres = numeros_version(tag_avant), numeros_version(tag_apres)
    if not avant or not apres:
        return True   # dans le doute, on prévient
    garder = 2 if avant[0] == 0 else 1
    return avant[:garder] != apres[:garder]


def peut_changer_seul(role: str, statut: str) -> bool:
    """Le bouton « Passer en … » est-il proposé ?

    Jamais pour une base de données qui change de version majeure : ses
    fichiers de données ne se relisent pas toujours d'une majeure à l'autre
    (Postgres demande un `pg_upgrade` ou un export / import). Là, seul
    « Modifier le compose… » reste, avec l'avertissement déjà affiché.
    """
    if statut == "epingle_maj_dispo":
        return True
    if statut == "epingle_majeure_dispo":
        return role != "base de données"
    return False
