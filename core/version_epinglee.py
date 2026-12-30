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
    morceaux = numeros.split(".")
    actuels = tuple(int(n) for n in morceaux)
    if any(c.isdigit() for c in variante):
        return ""
    if len(dernier) < len(actuels):
        # `latest` lu « 3.9 » face à `3.8.1` : quel correctif ? On ne sait pas.
        return ""
    nouveaux = dernier[: len(actuels)]
    if nouveaux <= actuels:
        return ""
    # Zéros de tête gardés (`2024.06.1` → `2024.07.2`, pas `2024.7.2`).
    textes = [
        str(n).zfill(len(m)) if len(m) > 1 and m.startswith("0") else str(n)
        for n, m in zip(nouveaux, morceaux)
    ]
    return prefixe + ".".join(textes) + variante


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
_CLE_YAML = re.compile(r"^(?P<indent>\s*)(?P<cle>[\w.-]+)\s*:\s*(?:#.*)?$")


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
    # Services dont l'image change : SEULS eux sont téléchargés et recréés
    # (`pull`/`up --no-deps` nommés), jamais toute l'application.
    services: list[str] = field(default_factory=list)
    variable: str = ""
    # Une empreinte `@sha256:…` épinglait l'image : elle disparaît (la nouvelle
    # étiquette n'a pas la même), la confirmation le dit.
    digest_retire: bool = False

    @property
    def occurrences(self) -> int:
        return len(self.services)


def services_par_ligne(texte: str) -> list[str]:
    """Pour chaque ligne du compose, le service qui la contient ("" hors service).

    Lecture « à la main » de l'indentation, sans analyseur YAML : la clé
    `services:` en colonne 0, puis ses enfants directs (première indentation
    rencontrée) sont les noms de service. Suffisant pour les composes écrits
    à la main ou par Dockge ; un doute rend "" et l'appelant refuse.
    """
    resultat = []
    dans_services = False
    indent_service = None
    courant = ""
    for brut in texte.splitlines():
        ligne = brut.rstrip("\r")
        nue = ligne.strip()
        if nue and not nue.startswith("#") and not ligne[0].isspace():
            dans_services = nue.split("#", 1)[0].strip() == "services:"
            indent_service, courant = None, ""
        elif dans_services and nue and not nue.startswith("#"):
            indent = len(ligne) - len(ligne.lstrip())
            if indent_service is None:
                indent_service = indent
            if indent == indent_service:
                m = _CLE_YAML.match(ligne)
                courant = m.group("cle") if m else ""
        resultat.append(courant if dans_services else "")
    return resultat


def bloc_service(texte: str, service: str) -> str:
    """Les lignes du service `service` (pour y chercher ses volumes)."""
    lignes = texte.splitlines()
    noms = services_par_ligne(texte)
    return "\n".join(l for l, n in zip(lignes, noms) if n == service)


# Indices qu'un service est une base de données, au-delà du nom exact de
# l'image (core.updates.role_logiciel) : `bitnami/mongodb`, `alpine-mariadb`,
# `elasticsearch`… se ratent sinon, et ce sont eux qui ne relisent pas leurs
# données d'une version majeure à l'autre.
_MOTS_BASE = (
    "postgres", "postgis", "pgvector", "timescale", "mariadb", "mysql", "percona",
    "mongo", "influx", "elasticsearch", "opensearch", "clickhouse", "couchdb",
    "couchbase", "neo4j", "cockroach", "cassandra", "scylla", "questdb",
    "surrealdb", "rethinkdb", "arangodb", "dgraph", "etcd", "meilisearch",
    "typesense", "solr", "qdrant", "milvus", "weaviate",
)
_SERVICES_BASE = re.compile(r"(^|[-_])(db|database|bdd|sql)($|[-_])", re.IGNORECASE)
_VOLUMES_BASE = (
    "/var/lib/postgresql", "/var/lib/mysql", "/var/lib/mariadb", "/data/db",
    "/bitnami/", "/usr/share/elasticsearch/data", "/var/lib/clickhouse",
    "/opt/couchdb/data", "/var/lib/influxdb", "/var/lib/neo4j",
)


def ressemble_a_une_base(service: str, image: str, bloc: str = "") -> bool:
    """Un indice suffit : nom du service, mot du dépôt, ou volume de données."""
    depot = depot_normalise(separer_image(image)[0])
    nom = (service or "").strip().lower()
    if any(mot in depot for mot in _MOTS_BASE) or any(mot in nom for mot in _MOTS_BASE):
        return True
    if _SERVICES_BASE.search(nom):
        return True
    texte = (bloc or "").lower()
    return any(chemin in texte for chemin in _VOLUMES_BASE)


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


def _valeur_env(texte_env: str, nom: str):
    """Dernière valeur de `NOM=` dans le `.env` (Compose retient la dernière), None si absente."""
    motif = re.compile(
        r"^\s*(?:export\s+)?" + re.escape(nom) + r"\s*=\s*(?P<q>[\"']?)(?P<valeur>[^\"'#\s]*)(?P=q)"
    )
    valeur = None
    for brut in (texte_env or "").splitlines():
        m = motif.match(brut)
        if m:
            valeur = m.group("valeur")
    return valeur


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


def _usages_variable(texte: str, nom: str) -> int:
    """Nombre d'utilisations de `${NOM…}` / `$NOM` dans un texte."""
    return len(re.findall(r"\$(?:\{" + re.escape(nom) + r"(?=[:}?-])|" + re.escape(nom) + r"\b)", texte or ""))


def preparer_changement(
    image: str, nouvelle_etiquette: str,
    composes: list[tuple[str, str]], env: tuple[str, str] | None = None,
    service: str = "",
) -> Changement:
    """Trouve l'étiquette de `image` et prépare LE fichier modifié.

    `composes` : (chemin, contenu) des fichiers compose de l'application ;
    `env` : (chemin, contenu) de son `.env` (contenu "" s'il n'existe pas), ou
    None s'il n'a pas encore été lu : une variable trouvée est alors rendue dans
    `Changement.variable`, et la page lit le `.env` avant de rappeler.
    `service` : le service visé ; une image entièrement en variable ailleurs ne
    le concerne pas.

    Un seul fichier est réécrit : deux écritures successives pourraient laisser
    la première faite et la seconde refusée. Au-delà, on renvoie vers l'éditeur.
    """
    depot, tag = separer_image(image)
    if not tag or not nouvelle_etiquette:
        raise ChangementImpossible("Cette image n'a pas d'étiquette de version.")
    image_apres = f"{depot}:{nouvelle_etiquette}"
    changement = Changement(image, image_apres)
    cible = depot_normalise(depot)
    queue = "/" + cible.rsplit("/", 1)[-1]

    variables: dict[str, str] = {}      # nom → valeur par défaut éventuelle
    lignes_variable: dict[str, int] = {}
    for chemin, texte in composes:
        texte = texte or ""
        lignes = texte.splitlines(keepends=True)
        noms = services_par_ligne(texte)
        modifie = False
        for i, brut in enumerate(lignes):
            m = _LIGNE_IMAGE.match(brut.rstrip("\r\n"))
            if not m:
                continue
            valeur = m.group("valeur")
            dep, tag_ecrit = separer_image(valeur)
            nom_service = noms[i] if i < len(noms) else ""
            if "$" in dep:
                if not tag_ecrit:
                    # Image entièrement en variable : bloquant seulement si
                    # c'est le service visé (on ne sait pas ce qu'elle vaut).
                    if not service or nom_service == service:
                        raise ChangementImpossible(
                            f"L'image est entièrement donnée par une variable "
                            f"({valeur}) dans le compose : à changer à la main."
                        )
                    continue
                if dep.lower().endswith(queue) and tag_ecrit == tag:
                    # `${REG}/vendor/app:1.2` : sans doute la même image, mais on
                    # ne sait pas la vérifier. La laisser derrière créerait
                    # deux versions différentes dans la même application.
                    raise ChangementImpossible(
                        f"Une autre ligne écrit l'image avec une variable ({valeur}) : "
                        "à changer à la main pour garder les deux services ensemble."
                    )
                continue
            if depot_normalise(dep) != cible:
                continue
            if not nom_service:
                raise ChangementImpossible(
                    "Le compose n'a pas pu être lu service par service : à changer "
                    "à la main."
                )
            if "@" in valeur:
                changement.digest_retire = True
            if tag_ecrit == tag:
                _remplacer_ligne(lignes, i, f"{dep}:{nouvelle_etiquette}")
                changement.services.append(nom_service)
                modifie = True
                continue
            var = _TAG_VARIABLE.match(tag_ecrit)
            if not var:
                continue   # même dépôt, autre étiquette : un autre service
            nom = var.group("nom") or var.group("nu")
            defaut = var.group("defaut")
            valeur_env = _valeur_env(env[1], nom) if env is not None else None
            if env is None or valeur_env:
                variables[nom] = defaut
                lignes_variable[nom] = lignes_variable.get(nom, 0) + 1
                changement.services.append(nom_service)
            elif defaut == tag:
                # Absente du .env (ou vide : `:-` prend alors aussi la valeur
                # par défaut) : c'est la valeur par défaut qui s'applique.
                _remplacer_ligne(lignes, i, f"{dep}:${{{nom}:-{nouvelle_etiquette}}}")
                changement.services.append(nom_service)
                modifie = True
            elif valeur_env == "":
                raise ChangementImpossible(
                    f"La variable {nom} est vide dans le .env et le compose n'a pas "
                    f"la valeur par défaut {tag} : à changer à la main."
                )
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
        nom = next(iter(variables))
        changement.variable = nom
        # La variable ne doit servir qu'aux lignes `image:` de ce dépôt :
        # ailleurs (autre image, APP_VERSION=${TAG}…), on changerait aussi ce
        # qu'on n'a ni vérifié ni montré.
        usages = sum(_usages_variable(t or "", nom) for _c, t in composes)
        if env is not None:
            usages += _usages_variable(env[1], nom)
        if usages != lignes_variable[nom]:
            raise ChangementImpossible(
                f"La variable {nom} sert aussi ailleurs dans l'application : la "
                "changer modifierait autre chose que cette image. À changer à la main."
            )
        if env is None:
            return changement   # la page doit d'abord lire le .env
        changement.fichiers.append(FichierModifie(
            env[0], env[1], _remplacer_env(env[1], nom, tag, nouvelle_etiquette),
        ))
    if not changement.services:
        raise ChangementImpossible(
            f"L'étiquette « {tag} » de {depot} n'a pas été trouvée dans le compose "
            "de l'application : à changer à la main."
        )
    if len(changement.fichiers) > 1:
        raise ChangementImpossible(
            "L'étiquette est écrite dans plusieurs fichiers "
            f"({', '.join(f.chemin for f in changement.fichiers)}) : à changer à la "
            "main, pour ne pas laisser un fichier modifié et l'autre non."
        )
    if service and service not in changement.services:
        raise ChangementImpossible(
            f"L'étiquette du service « {service} » n'a pas été trouvée dans le "
            "compose : à changer à la main."
        )
    changement.services = list(dict.fromkeys(changement.services))
    return changement


_DEPOTS_POSTGRES = ("postgres", "postgis", "pgvector", "timescale")


def est_majeure(tag_avant: str, tag_apres: str, base: bool = False,
                image: str = "") -> bool:
    """Le passage change-t-il de version majeure (le 2e numéro en 0.x) ?

    Pour une base de données (`base=True`), les deux premiers numéros comptent :
    MySQL 8.0 → 8.4, MongoDB 4.2 → 4.4 ou MariaDB 10.6 → 10.11 changent le
    format des données. Seul Postgres, depuis la 10, met la majeure au seul
    premier numéro.
    """
    avant, apres = numeros_version(tag_avant), numeros_version(tag_apres)
    if not avant or not apres:
        return True   # dans le doute, on prévient
    garder = 2 if avant[0] == 0 else 1
    if base:
        depot = depot_normalise(separer_image(image)[0])
        postgres = any(mot in depot for mot in _DEPOTS_POSTGRES) and avant[0] >= 10
        if not postgres:
            garder = 2
    return avant[:garder] != apres[:garder]


def saut_majeur(tag_avant: str, tag_apres: str) -> int:
    """De combien de versions majeures on saute (premier numéro ; 2e en 0.x)."""
    avant, apres = numeros_version(tag_avant), numeros_version(tag_apres)
    if not avant or not apres:
        return 0
    i = 1 if avant[0] == 0 and apres[0] == 0 and len(avant) > 1 and len(apres) > 1 else 0
    return apres[i] - avant[i]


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
