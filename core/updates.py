"""core/updates.py — logique pure des mises à jour de stacks (brique 05).

Sans Qt, donc testable directement (`tests/test_updates.py`) :

  * `merge_stacks` : inventaire des stacks en fusionnant ce que disent les
    conteneurs (labels compose, qui font FOI) et ce que trouve `find` dans le
    dossier des stacks (pour récupérer les stacks arrêtées, absentes du `ps`) ;
  * `parse_index_digest` / `compare_digests` : détection best-effort d'une
    mise à jour d'image en comparant le digest local au digest distant ;
  * `stack_update_status` : statut agrégé d'une stack pour le badge « MAJ ? » ;
  * constructeurs de commandes (`docker compose … pull/up`, `find`, inspect,
    manifest) — chemins quotés en POSIX (exécution sur le serveur Linux).

Aucune commande n'est exécutée ici : le module ne fait que produire des chaînes
et parser des sorties. Les effets de bord (SSH, streaming) vivent dans la page.
"""
from __future__ import annotations

import json
import posixpath
import re
import shlex
from dataclasses import dataclass, field

from core.docker_api import ContainerInfo


# ============================================================================
#                          INVENTAIRE DES STACKS
# ============================================================================
@dataclass
class StackInfo:
    """Une stack Dockge (un dossier compose), active ou arrêtée."""

    name: str
    compose_file: str
    compose_dir: str
    services: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    running: bool = False
    containers: list["StackContainer"] = field(default_factory=list)
    # Image de chaque service, pour une stack sans conteneur (lue dans
    # `compose config`) ; sinon les conteneurs font foi.
    images_services: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class StackContainer:
    """Conteneur rattaché à une stack, nécessaire pour vérifier l'image exécutée."""

    name: str
    service: str
    image: str
    state: str
    health: str = ""


def merge_stacks(
    containers: list[ContainerInfo], find_output: str, stacks_dir: str
) -> list[StackInfo]:
    """Fusionne les stacks vues par `docker ps` et celles trouvées par `find`.

    Les conteneurs (via leurs labels compose) font FOI pour `compose_file` /
    `compose_dir` : `find` ne sert qu'à compléter, et surtout à faire apparaître
    les stacks arrêtées absentes du `ps`. Trié par nom pour un affichage stable.
    """
    stacks: dict[str, StackInfo] = {}

    # 1) Depuis les conteneurs (priorité aux labels).
    for c in containers:
        if not c.stack:
            continue  # conteneur hors stack compose (ex. watchtower) → ignoré
        st = stacks.get(c.stack)
        if st is None:
            st = StackInfo(c.stack, c.compose_file, c.compose_dir)
            stacks[c.stack] = st
        else:
            if not st.compose_file and c.compose_file:
                st.compose_file = c.compose_file
            if not st.compose_dir and c.compose_dir:
                st.compose_dir = c.compose_dir
        if c.service and c.service not in st.services:
            st.services.append(c.service)
        if c.image and c.image not in st.images:
            st.images.append(c.image)
        st.containers.append(
            StackContainer(c.name, c.service, c.image, c.state, c.health)
        )
        if c.running:
            st.running = True

    # 2) Depuis `find` : stacks arrêtées (dossier compose sans conteneur actif).
    for line in find_output.splitlines():
        path = line.strip()
        if not path:
            continue
        compose_dir = posixpath.dirname(path)
        name = posixpath.basename(compose_dir)
        if not name:
            continue
        existing = stacks.get(name)
        if existing is not None:
            # La stack tourne déjà : on ne complète que les champs vides.
            if not existing.compose_file:
                existing.compose_file = path
            if not existing.compose_dir:
                existing.compose_dir = compose_dir
            continue
        stacks[name] = StackInfo(name, path, compose_dir, running=False)

    return sorted(stacks.values(), key=lambda s: s.name)


def unique_images(stacks: list[StackInfo]) -> list[str]:
    """Images uniques vérifiables : on écarte les images épinglées par digest
    ET celles dont le TAG ne sera de toute façon jamais republié (voir
    `image_tag_suivi`) — inutile d'interroger le registre pour une image dont
    on sait déjà que la réponse sera toujours « à jour », à tort."""
    seen: list[str] = []
    for st in stacks:
        for image in st.images:
            if "@" in image:  # déjà épinglée sur un digest → rien à comparer
                continue
            if not image_tag_suivi(image):
                continue
            if image not in seen:
                seen.append(image)
    return seen


def unique_pinned_images(stacks: list[StackInfo]) -> list[tuple[str, str]]:
    """Images épinglées uniques sondables contre leur tag ``:latest`` cible.

    Retourne ``[(image, image_latest), ...]`` dans l'ordre d'apparition.
    """
    seen: list[tuple[str, str]] = []
    seen_imgs: set[str] = set()
    for st in stacks:
        for image in st.images:
            if image in seen_imgs:
                continue
            cible = image_tag_latest_cible(image)
            if cible is None:
                continue
            seen_imgs.add(image)
            seen.append((image, cible))
    return seen


# ============================================================================
#              CLASSIFICATION DU TAG : peut-on suivre les MAJ ?
# ============================================================================
# Un tag « flottant » est republié par l'image en amont dès qu'une nouvelle
# version rentre dans son périmètre (majeur seul, ou majeur.mineur + variante
# de base) : son digest distant bouge, la détection par digest fonctionne.
# Un tag « exact » (version complète, ex. `v6.2.0`) n'est JAMAIS republié : le
# digest distant ne bouge plus une fois la version sortie, et la comparaison
# répondrait "a_jour" pour toujours — un mensonge silencieux. Voir
# parcours/docker_apps.py (en-tête) pour la discussion pédagogique de ce point.
#
# Exemples vérifiés dans le catalogue de ce projet (16/08/2026) :
#   flottants : dockge:1, nginx-proxy-manager:2,
#               postgres:17-alpine, mariadb:11, redis:7-alpine,
#               redis:7.4-alpine, mongo:8, influxdb:2, nextcloud:31-apache,
#               glances:latest (cas particulier, voir ci-dessous)
#   exacts (non suivis) : listmonk:v6.2.0, vaultwarden:1.37.1,
#               jellyfin:10.10.7, paperless-ngx:2.18.4, authelia:4.39.20,
#               mumble-server:v1.5.735-0, homepage:v1.5.0, pgadmin4:9.17,
#               sftpgo:v2.7.5 (06/09/2026 : publie un `2.7.x` MINEUR flottant,
#               que ce module ne sait pas suivre — seuls les majeurs le sont ;
#               depuis le 04/12/2026 le parcours utilise `sftpgo:v2`, majeur
#               flottant, donc suivi)
#
# `pgadmin4:9.17` et `traefik:v3.7` (majeur.mineur SANS variante) sont un cas
# ambigu : certains projets republient ce tag à chaque patch, d'autres non, et
# rien dans le tag lui-même ne permet de trancher. Par prudence — mieux vaut
# sous-estimer ce qu'on suit que l'inverse — ils sont classés NON suivis.
_RE_TAG_FLOTTANT = re.compile(
    r"^v?\d+(-[a-z0-9]+)?$"           # entier seul : 1, v2, 17-alpine, 31-apache
    r"|^v?\d+\.\d+-[a-z0-9]+$",       # majeur.mineur + variante : 7.4-alpine
    re.IGNORECASE,
)


def _tag_image(image: str) -> str:
    """Le tag d'une référence d'image, après le dernier `:` du dernier segment
    (pour ignorer un éventuel port de registre, ex. `hote:5000/depot:tag`)."""
    dernier_segment = image.rsplit("/", 1)[-1]
    if ":" not in dernier_segment:
        return ""
    return dernier_segment.rsplit(":", 1)[1]


def image_tag_suivi(image: str) -> bool:
    """Cette image a-t-elle un tag dont le digest distant peut réellement
    bouger (donc que la détection de MAJ peut suivre) ?

    `latest` est un cas à part : toujours republié, donc suivi — mais c'est
    l'exception délibérée de Glances (voir parcours/docker_apps.py), pas une
    invitation à généraliser `:latest`.
    """
    tag = _tag_image(image)
    if tag == "latest" or re.fullmatch(r"latest-[a-z0-9]+", tag, re.IGNORECASE):
        return True  # `latest-alpine` (vaultwarden…) : même nature que `latest`
    return bool(_RE_TAG_FLOTTANT.fullmatch(tag))


# Tag épinglé de forme versionnée (ex. `v6.2.0`, `1.37.1`, `1.37.1-alpine`,
# `v1.5.735-0`, `9.17`). Un suffixe alphabétique comme `-alpine` ou `-apache`
# est conservé sur le tag `:latest-<variante>` ; un suffixe purement numérique
# comme `-0` (numéro de build) retombe sur `:latest`.
_RE_TAG_EPINGLE_VERSION = re.compile(
    r"^v?\d+\.\d+(?:\.\d+)*(?:-([a-z0-9]+))?$",
    re.IGNORECASE,
)


def image_tag_latest_cible(image: str) -> str | None:
    """Tag ``:latest`` (ou ``:latest-<variante>``) à comparer pour une image épinglée.

    Retourne ``None`` si l'image est épinglée par digest, déjà suivie par
    `image_tag_suivi`, ou si son tag ne ressemble pas à un numéro de version
    (ex. `java21`).
    """
    if "@" in image or image_tag_suivi(image):
        return None
    tag = _tag_image(image)
    m = _RE_TAG_EPINGLE_VERSION.fullmatch(tag)
    if not m:
        return None
    suffixe = m.group(1) or ""
    if suffixe and not suffixe.isdigit():
        tag_latest = f"latest-{suffixe}"
    else:
        tag_latest = "latest"
    return f"{_repo_image(image)}:{tag_latest}"


# ============================================================================
#         SONDE « MAJEUR SUIVANT » (une MAJ majeure vient-elle de sortir ?)
# ============================================================================
# Un tag flottant (`dockge:1`, `postgres:17-alpine`…) ne fait remonter que les
# correctifs DANS son périmètre : `imagetools inspect` sur `dockge:1` ne dira
# jamais qu'un `dockge:2` existe. Pour un tag « entier seul [+ variante] », la
# sonde est bon marché : on construit le tag « majeur + 1 » et on demande au
# registre s'il existe (même commande que la détection normale, juste pointée
# ailleurs). Un succès ne veut dire qu'une chose : une MAJ majeure EXISTE — pas
# qu'il faut l'appliquer les yeux fermés (voir `IMAGES_SANS_SONDE_MAJEURE`).
#
# Volontairement limité aux tags "entier seul" (pas `7.4-alpine` : incrémenter
# le majeur d'un tag majeur.mineur suppose de deviner un nouveau mineur, ex.
# "8.0-alpine" — aucune garantie que ce tag existe même si le majeur est sorti).
_RE_TAG_MAJEUR_SEUL = re.compile(r"^(v)?(\d+)(-[a-z0-9]+)?$", re.IGNORECASE)

# Images à exclure de la sonde : la version en place n'est PAS en retard, elle
# a été choisie CONTRE la majeure suivante, en connaissance de cause. Sonder
# produirait un avertissement correct mais trompeur (« en retard » alors que
# c'est un choix). `postgres` reste en 17-alpine parce que l'image 18 a déplacé
# `PGDATA` : un volume `./db:/var/lib/postgresql/data` n'y persisterait plus
# (voir parcours/docker_apps.py et parcours/postgresql.py). À enrichir si
# d'autres images du catalogue se retrouvent dans le même cas.
IMAGES_SANS_SONDE_MAJEURE = frozenset({"postgres"})


def _repo_image(image: str) -> str:
    """L'image SANS son tag (garde un éventuel port de registre intact)."""
    if "/" in image:
        prefixe, dernier = image.rsplit("/", 1)
        if ":" in dernier:
            dernier = dernier.rsplit(":", 1)[0]
        return f"{prefixe}/{dernier}"
    if ":" in image:
        return image.rsplit(":", 1)[0]
    return image


def image_majeur_suivant(image: str) -> str | None:
    """L'image avec son tag majeur incrémenté de 1 (ex. `postgres:17-alpine`
    → `postgres:18-alpine`), si sondable — None sinon : tag pas de la forme
    "entier seul [+ variante]", ou image listée dans `IMAGES_SANS_SONDE_MAJEURE`.
    """
    if _repo_image(image) in IMAGES_SANS_SONDE_MAJEURE:
        return None
    tag = _tag_image(image)
    m = _RE_TAG_MAJEUR_SEUL.fullmatch(tag)
    if not m:
        return None
    prefixe_v, chiffre, suffixe = m.group(1) or "", m.group(2), m.group(3) or ""
    nouveau_tag = f"{prefixe_v}{int(chiffre) + 1}{suffixe}"
    return f"{_repo_image(image)}:{nouveau_tag}"


# ============================================================================
#                     DÉTECTION « MISE À JOUR DISPONIBLE »
# ============================================================================
def parse_index_digest(sortie: str) -> str | None:
    """Extrait le digest d'index rendu par `docker buildx imagetools inspect`.

    La sortie attendue est une seule ligne `sha256:…` ; on tolère des lignes de
    bruit autour (avertissements du CLI) en gardant la première qui ressemble à
    un digest. Tout format inattendu → None (jamais lever).

    **Pourquoi pas `docker manifest inspect --verbose`** (ce que faisait la
    brique 05 jusqu'au 27/07/2026) : sur une image multi-architecture, cette
    commande rend une liste d'objets, un par plateforme, dont le
    `Descriptor.digest` est le digest du manifeste **de cette plateforme**.
    Or `RepoDigests`, côté local, porte le digest de l'**index** (la manifest
    list) — c'est lui que Docker enregistre en tirant l'image par tag. Les deux
    ne sont jamais égaux : la comparaison rendait « maj_dispo » pour TOUTES les
    images multi-arch, c'est-à-dire presque toutes. Constaté sur le vrai serveur
    (glances et listmonk annoncées en retard alors qu'elles venaient d'être
    mises à jour). `imagetools inspect` rend le digest d'index : même nature que
    `RepoDigests`, donc comparable.
    """
    for ligne in (sortie or "").splitlines():
        ligne = ligne.strip()
        if ligne.startswith("sha256:") and len(ligne) > len("sha256:"):
            return ligne
    return None


def compare_digests(repo_digests: str, remote_digest: str) -> str:
    """Compare les digests locaux (RepoDigests) au digest d'index distant.

    Les deux valeurs doivent être **de même nature** (digests d'index) : c'est
    la condition de validité de cette fonction, et ce qui a manqué jusqu'au
    27/07/2026 (voir `parse_index_digest`). Un digest distant vide vaut
    « inconnu » — jamais « maj_dispo » : dans le doute on n'accuse pas.

    Retourne :
      * "a_jour"    : le digest distant est présent localement ;
      * "maj_dispo" : digests locaux connus mais le distant n'y est pas ;
      * "inconnu"   : impossible de conclure (pas de digest local ou distant).
    """
    if not remote_digest:
        return "inconnu"
    locals_: set[str] = set()
    for entry in (repo_digests or "").split(";"):
        entry = entry.strip()
        if not entry:
            continue
        if "@" in entry:              # "repo@sha256:…" → garder "sha256:…"
            entry = entry.split("@", 1)[1]
        locals_.add(entry)
    if not locals_:
        return "inconnu"
    return "a_jour" if remote_digest in locals_ else "maj_dispo"


def compare_pinned_with_latest(repo_digests: str, latest_digest: str) -> str:
    """Compare une image épinglée (RepoDigests locaux) au digest de ``:latest``.

    Retourne :
      * ``"epingle_a_jour"``      : le digest de ``:latest`` correspond à l'image locale ;
      * ``"epingle_differe"``     : ``:latest`` a un autre digest. Ce n'est PAS une
        preuve qu'une version plus récente existe (image republiée, ``latest``
        sur une autre branche…) : le verdict final vient de
        `verdict_version_epinglee`, une fois le numéro de ``:latest`` lu ;
      * ``"epingle_non_verifie"`` : impossible de conclure (``:latest`` absent ou digest inconnu).
    """
    verdict = compare_digests(repo_digests, latest_digest)
    if verdict == "a_jour":
        return "epingle_a_jour"
    if verdict == "maj_dispo":
        return "epingle_differe"
    return "epingle_non_verifie"


def raison_echec_latest(sortie: str) -> str:
    """Pourquoi la lecture du digest de ``:latest`` a échoué (stdout + stderr).

      * ``"epingle_sans_latest"`` : le registre dit que ce tag n'existe pas
        (beaucoup de projets ne publient pas `latest`, ou pas `latest-alpine`) :
        rien ne pourra comparer cette image, à vérifier soi-même ;
      * ``"epingle_quota"``       : Docker Hub a limité les requêtes (429),
        réessayer plus tard ;
      * ``"epingle_echec"``       : autre échec (réseau, registre privé…).
    """
    texte = (sortie or "").lower()
    if any(m in texte for m in ("toomanyrequests", "too many requests", "429")):
        return "epingle_quota"
    if any(m in texte for m in ("not found", "manifest unknown", "404", "no such manifest")):
        return "epingle_sans_latest"
    return "epingle_echec"


def numeros_version(texte: str) -> tuple[int, ...] | None:
    """Numéros d'une version (`v1.34.2-alpine` → (1, 34, 2)), None si illisible.

    Le suffixe après `-` (variante, numéro de build) est ignoré.
    """
    m = re.match(r"^v?(\d+(?:\.\d+)*)(?:$|[-+_])", (texte or "").strip(), re.IGNORECASE)
    if not m:
        return None
    return tuple(int(n) for n in m.group(1).split("."))


def _majeur(numeros: tuple[int, ...]) -> tuple[int, ...]:
    # En 0.x, c'est le deuxième numéro qui porte les changements cassants.
    return numeros[:2] if numeros and numeros[0] == 0 else numeros[:1]


def verdict_version_epinglee(image: str, version_latest: str) -> str:
    """Verdict d'une image épinglée dont ``:latest`` a un autre digest.

    On n'accuse que sur preuve : le numéro lu sur ``:latest`` doit être plus
    grand que le tag épinglé. Le tag épinglé peut être plus court
    (`v1.34`, qui suit les correctifs 1.34.x) : la comparaison se fait sur sa
    longueur.

      * ``"epingle_maj_dispo"``      : version plus récente, même version majeure ;
      * ``"epingle_majeure_dispo"``  : nouvelle version majeure (notes de version
        à lire avant : Postgres, MariaDB… ne montent pas sans précaution) ;
      * ``"epingle_correctif_dispo"``: le tag épinglé suit une série (`v3.8`) et
        ``latest`` porte un correctif plus récent de cette série ;
      * ``"epingle_republiee"``      : même version, image simplement republiée ;
      * ``"epingle_a_jour"``         : ``latest`` est plus ancien que le tag épinglé ;
      * ``"epingle_latest_differe"`` : numéro illisible, on ne conclut pas.
    """
    epingle = numeros_version(_tag_image(image))
    dernier = numeros_version(version_latest)
    if not epingle or not dernier:
        return "epingle_latest_differe"
    if len(dernier) < len(epingle):
        # `latest` lu « v3.8 » face à un épinglé « v3.8.1 » : on ne sait pas
        # quel correctif porte `latest`, sauf si la série elle-même a changé.
        if dernier == epingle[: len(dernier)]:
            return "epingle_latest_differe"
        compare = dernier + (0,) * (len(epingle) - len(dernier))
    else:
        compare = tuple(dernier[: len(epingle)])
    if compare == epingle:
        # Même longueur : même version, image simplement republiée. Tag plus
        # court (`v3.8` face à `3.8.2`) : le tag suit une série et `latest`
        # porte un correctif plus récent que l'image locale → un `pull` le prend.
        if len(dernier) > len(epingle) and any(dernier[len(epingle):]):
            return "epingle_correctif_dispo"
        return "epingle_republiee"
    if compare < epingle:
        return "epingle_a_jour"
    if _majeur(compare) != _majeur(epingle):
        return "epingle_majeure_dispo"
    return "epingle_maj_dispo"


def parse_local_image_state(sortie: str) -> tuple[str, str]:
    """Parse ``<image-id>|<RepoDigests>`` rendu par ``docker image inspect``.

    Une ancienne fixture ne contenant que les RepoDigests reste tolérée : son
    identifiant est alors inconnu, ce qui interdit seulement de conclure sur la
    recréation effective du conteneur.
    """
    ligne = next((l.strip() for l in (sortie or "").splitlines() if l.strip()), "")
    if not ligne:
        return "", ""
    if "|" not in ligne:
        return "", ligne
    image_id, repo_digests = ligne.split("|", 1)
    return image_id.strip(), repo_digests.strip()


def parse_local_images_state(sortie: str) -> dict[str, tuple[str, str]]:
    """Parse ``<image>|<image-id>|<RepoDigests>`` (une ligne par image).

    Renvoie ``{image: (image_id, repo_digests)}``. Les lignes vides ou sans
    séparateur sont ignorées. Une image absente localement (``<image>|``) est
    rendue comme ``("", "")``.
    """
    etats: dict[str, tuple[str, str]] = {}
    for ligne in (sortie or "").splitlines():
        ligne = ligne.strip()
        if not ligne or "|" not in ligne:
            continue
        image, reste = ligne.split("|", 1)
        image = image.strip()
        if not image:
            continue
        etats[image] = parse_local_image_state(reste)
    return etats


def parse_runtime_image_ids(sortie: str) -> dict[str, str]:
    """Parse ``<nom>|<image-id>`` rendu par `build_runtime_image_ids_batch_cmd`."""
    ids: dict[str, str] = {}
    for ligne in (sortie or "").splitlines():
        ligne = ligne.strip()
        if not ligne or "|" not in ligne:
            continue
        nom, image_id = ligne.split("|", 1)
        nom = nom.strip().lstrip("/")
        image_id = image_id.strip()
        if nom and image_id:
            ids[nom] = image_id
    return ids


def compare_runtime_image(
    registre: str, local_image_id: str, runtime_image_ids: list[str]
) -> str:
    """Ajoute au verdict registre la preuve que les conteneurs utilisent le tag local."""
    if registre != "a_jour":
        return registre
    runtime = [value.strip() for value in runtime_image_ids if value.strip()]
    if not local_image_id or not runtime:
        return "inconnu"
    if any(value != local_image_id for value in runtime):
        return "recreation_requise"
    return "a_jour"


def statuts_par_image(stack: StackInfo, cache: dict[object, str]) -> list[tuple[str, str]]:
    """Couples (image, statut) d'une stack, dans l'ordre du compose.

    Les images épinglées par digest sont ignorées. Une image au tag non
    surveillable reçoit le verdict du cache s'il existe ; sinon
    ``"epingle_non_verifie"`` si son tag ressemble à un numéro de version
    (la comparaison avec ``:latest`` est possible mais pas encore faite) et
    ``"non_suivi"`` s'il n'y ressemble pas (`java25`, `alpine` : personne ne
    la surveille, à vérifier soi-même). Une image suivie pas encore vérifiée
    est omise.
    """
    couples: list[tuple[str, str]] = []
    for img in stack.images:
        if "@" in img:  # épinglée par digest : hors sujet, jamais interrogée
            continue
        statut = cache.get((stack.name, img), cache.get(img))
        if not image_tag_suivi(img):
            if not statut:
                # Pas encore de campagne : « pas encore vérifié ».
                statut = (
                    "epingle_non_verifie" if image_tag_latest_cible(img) else "non_suivi"
                )
            couples.append((img, statut))
        elif statut:
            couples.append((img, statut))
    return couples


# Statuts « tout va bien » : la stack est à jour si toutes ses images le sont.
STATUTS_A_JOUR = ("a_jour", "epingle_a_jour", "epingle_republiee")


def stack_update_status(stack: StackInfo, cache: dict[object, str]) -> str:
    """Résume l'état MAJ d'une stack.

    Priorité (la pire nouvelle gagne) : "maj_dispo" si au moins une image a une
    MAJ ; puis "recreation_requise" si le tag local est prêt mais pas le
    conteneur ; puis "epingle_maj_dispo" / "epingle_correctif_dispo" si une
    image épinglée a une version plus récente (même majeure) ; puis "non_suivi" (tag que personne ne
    surveille) et "epingle_non_verifie" (comparaison pas faite) ; puis, à
    titre d'information, "epingle_majeure_dispo" et "epingle_latest_differe" ;
    sinon "epingle_a_jour" / "a_jour" si toutes les images connues le sont ;
    "inconnu" si rien n'a (encore) pu être déterminé.
    """
    statuts = [s for _img, s in statuts_par_image(stack, cache)]
    if not statuts:
        return "inconnu"
    for prioritaire in (
        "maj_dispo", "recreation_requise", "epingle_maj_dispo",
        "epingle_correctif_dispo", "non_suivi", "epingle_sans_latest",
        "epingle_non_verifie", "epingle_quota", "epingle_echec",
        "epingle_majeure_dispo", "epingle_latest_differe", "epingle_absent_local",
    ):
        if prioritaire in statuts:
            return prioritaire
    if all(s in STATUTS_A_JOUR for s in statuts):
        return "a_jour" if all(s == "a_jour" for s in statuts) else "epingle_a_jour"
    return "inconnu"


# ============================================================================
#                        CONSTRUCTEURS DE COMMANDES
# ============================================================================
def build_find_stacks_cmd(stacks_dir: str) -> str:
    """`find` des fichiers compose (parenthèses échappées pour le shell)."""
    return (
        f"find {shlex.quote(stacks_dir)} -maxdepth 2 "
        r"\( -name 'compose.yaml' -o -name 'compose.yml' "
        r"-o -name 'docker-compose.yml' -o -name 'docker-compose.yaml' \)"
    )


def _compose_base(compose_file: str, compose_dir: str, project_name: str = "",
                  progression_simple: bool = False) -> str:
    projet = f" --project-name {shlex.quote(project_name)}" if project_name else ""
    # `--progress plain` (relecture bêta lot 4, M6) : la console de la page
    # tourne avec un pty, et Docker y dessinait sa barre de terminal (codes
    # de déplacement du curseur, une ligne par redessin) : illisible.
    if progression_simple:
        projet += " --progress plain"
    fichiers = [value.strip() for value in compose_file.split(",") if value.strip()]
    options_fichiers = " ".join(f"-f {shlex.quote(value)}" for value in fichiers)
    return (
        f"docker compose{projet} {options_fichiers} "
        f"--project-directory {shlex.quote(compose_dir)}"
    )


def _services_cmd(service) -> str:
    """` svc` ou ` svc1 svc2` (liste : image partagée par plusieurs services)."""
    noms = [service] if isinstance(service, str) else list(service or ())
    return "".join(f" {shlex.quote(n)}" for n in noms if n)


def build_compose_pull_cmd(
    compose_file: str, compose_dir: str, service="", project_name: str = ""
) -> str:
    # Une stack peut contenir des services construits localement. Ils ne doivent
    # pas condamner la mise à jour des services réellement fondés sur une image.
    cmd = (f"{_compose_base(compose_file, compose_dir, project_name, True)} "
           "pull --ignore-buildable")
    return cmd + _services_cmd(service)


def build_compose_up_cmd(
    compose_file: str, compose_dir: str, service="", project_name: str = ""
) -> str:
    cmd = f"{_compose_base(compose_file, compose_dir, project_name, True)} up -d"
    if _services_cmd(service):
        cmd += " --no-deps"
    # Le code 0 signifie désormais « running/healthy », pas seulement « la
    # recréation a été demandée ». Les stacks sans HEALTHCHECK attendent running.
    cmd += " --wait --wait-timeout 120"
    return cmd + _services_cmd(service)


def build_compose_update_cmd(
    compose_file: str, compose_dir: str, service="", project_name: str = ""
) -> str:
    """pull puis up -d (recréation), enchaînés seulement si le pull réussit.

    `2>&1` sur chaque commande pour que la progression et les erreurs remontent
    dans le même flux (streamé dans la console).
    """
    pull = build_compose_pull_cmd(compose_file, compose_dir, service, project_name)
    up = build_compose_up_cmd(compose_file, compose_dir, service, project_name)
    return f"{pull} 2>&1 && {up} 2>&1"


def build_compose_config_cmd(
    compose_file: str, compose_dir: str, project_name: str = ""
) -> str:
    """Configuration résolue, pour inventorier une stack sans conteneur."""
    return f"{_compose_base(compose_file, compose_dir, project_name)} config --format json"


def parse_compose_services(sortie: str) -> tuple[list[str], list[str]]:
    """Extrait services et images d'un ``docker compose config --format json``."""
    try:
        data = json.loads(sortie or "")
    except (TypeError, ValueError):
        return [], []
    services_data = data.get("services") if isinstance(data, dict) else None
    if not isinstance(services_data, dict):
        return [], []
    services: list[str] = []
    images: list[str] = []
    for nom, definition in services_data.items():
        if isinstance(nom, str) and nom:
            services.append(nom)
        image = definition.get("image") if isinstance(definition, dict) else None
        if isinstance(image, str) and image and image not in images:
            images.append(image)
    return services, images


def parse_compose_images_par_service(sortie: str) -> dict[str, str]:
    """``{service: image}`` d'un ``docker compose config --format json``."""
    try:
        data = json.loads(sortie or "")
    except (TypeError, ValueError):
        return {}
    services = data.get("services") if isinstance(data, dict) else None
    if not isinstance(services, dict):
        return {}
    return {
        nom: definition["image"]
        for nom, definition in services.items()
        if isinstance(definition, dict) and isinstance(definition.get("image"), str)
    }


@dataclass(frozen=True)
class LogicielStack:
    """Un des logiciels (services compose) qui composent une application."""

    service: str
    image: str
    running: bool
    role: str = ""


# Rôle reconnu au nom de l'image ; seuls les cas sûrs sont nommés.
_ROLES_IMAGES = {
    "postgres": "base de données", "postgis": "base de données",
    "mariadb": "base de données", "mysql": "base de données",
    "mongo": "base de données", "influxdb": "base de données",
    "postgresql": "base de données", "pgvector": "base de données",
    "timescaledb": "base de données", "timescaledb-ha": "base de données",
    "percona": "base de données", "percona-server": "base de données",
    "percona-xtradb-cluster": "base de données",
    "redis": "cache", "valkey": "cache", "memcached": "cache",
}


def role_logiciel(service: str, image: str) -> str:
    """« base de données », « cache », « tâches planifiées » ou "" si inconnu."""
    depot = (image or "").strip().lower().split("@")[0].rsplit("/", 1)[-1]
    nom = depot.split(":")[0]
    if nom in _ROLES_IMAGES:
        return _ROLES_IMAGES[nom]
    if (service or "").strip().lower() == "cron":
        return "tâches planifiées"
    return ""


def base_a_tag_flottant(image: str) -> bool:
    """Base de données dont l'étiquette peut changer de version majeure.

    `latest`, `lts`, `alpine` ou pas d'étiquette : rien ne retient le numéro,
    et un `pull` peut amener une majeure qui ne relit pas les données.
    """
    ref = (image or "").strip().lower()
    if "@" in ref or role_logiciel("", ref) != "base de données":
        return False
    dernier = ref.rsplit("/", 1)[-1]
    tag = dernier.split(":", 1)[1] if ":" in dernier else ""
    return not any(c.isdigit() for c in tag)


def logiciels_stack(stack: StackInfo) -> list[LogicielStack]:
    """Un élément par service ; bases et caches après les logiciels eux-mêmes."""
    logiciels = []
    for service in stack.services:
        conteneurs = [c for c in stack.containers if c.service == service]
        image = next((c.image for c in conteneurs if c.image), "") \
            or stack.images_services.get(service, "")
        logiciels.append(LogicielStack(
            service, image,
            any((c.state or "").strip().lower() == "running" for c in conteneurs),
            role_logiciel(service, image),
        ))
    return sorted(logiciels, key=lambda l: l.role in ("base de données", "cache"))


def build_inspect_digests_cmd(image: str) -> str:
    """Image ID du tag local et ses RepoDigests, séparés par ``|``."""
    fmt = '{{.Id}}|{{join .RepoDigests ";"}}'
    return f"docker image inspect --format '{fmt}' {shlex.quote(image)}"


def build_inspect_digests_batch_cmd(images: list[str]) -> str:
    """Image ID et RepoDigests de plusieurs tags locaux en un seul appel.

    Chaque ligne est préfixée par le tag demandé (``<image>|<Id>|<RepoDigests>``)
    afin de relier de façon certaine chaque résultat à la référence attendue,
    y compris si une image est absente localement (ligne ``<image>|``).
    """
    if not images:
        raise ValueError("aucune image à inspecter")
    fmt = '{{.Id}}|{{join .RepoDigests ";"}}'
    args = " ".join(shlex.quote(image) for image in images)
    return (
        f"for img in {args}; do "
        f'printf \'%s|\' "$img"; '
        f"docker image inspect --format '{fmt}' \"$img\" 2>/dev/null "
        f"|| printf '\\n'; "
        f"done"
    )


def build_runtime_image_ids_cmd(containers: list[str]) -> str:
    """Image IDs réellement exécutés par les conteneurs indiqués."""
    if not containers:
        raise ValueError("aucun conteneur à inspecter")
    return "docker inspect --format '{{.Image}}' " + " ".join(
        shlex.quote(name) for name in containers
    )


def build_runtime_image_ids_batch_cmd(containers: list[str]) -> str:
    """Image IDs exécutés par plusieurs conteneurs en un seul appel.

    Chaque ligne suit le format ``<nom>|<image-id>``. Un conteneur supprimé
    entre-temps n'empêche pas la lecture des autres grâce à ``2>/dev/null || true``.
    """
    if not containers:
        raise ValueError("aucun conteneur à inspecter")
    args = " ".join(shlex.quote(name) for name in containers)
    return (
        f"docker inspect --format '{{{{.Name}}}}|{{{{.Image}}}}' {args} "
        f"2>/dev/null || true"
    )


def build_index_digest_cmd(image: str) -> str:
    """Digest d'index distant, comparable aux `RepoDigests` locaux.

    `buildx` fait partie de Docker moderne (le même plugin que `docker compose`,
    et le parcours « Docker & applis » l'installe avec `docker-ce`). S'il manque,
    la commande échoue : voir `build_buildx_version_cmd` ci-dessous, la page
    sonde AVANT de lancer la campagne pour pouvoir le dire au lieu de rendre
    N fois « inconnu » sans expliquer pourquoi.
    """
    return (
        "docker buildx imagetools inspect --format '{{.Manifest.Digest}}' "
        f"{shlex.quote(image)}"
    )


_SCRIPT_LATEST_VERSION = r"""# gs-latest-version
import json, re, sys, urllib.error, urllib.parse, urllib.request

ref = sys.argv[1]
rdig = sys.argv[2] if len(sys.argv) > 2 else ""
part, _, tag = ref.rpartition(":")
if not part:
    part, tag = ref, "latest"
segs = part.split("/", 1)
if len(segs) == 2 and ("." in segs[0] or ":" in segs[0] or segs[0] == "localhost"):
    reg, repo = segs[0], segs[1]
else:
    reg = "registry-1.docker.io"
    repo = part if "/" in part else f"library/{part}"
if reg == "docker.io":
    reg = "registry-1.docker.io"

ACCEPT = (
    "application/vnd.oci.image.index.v1+json,"
    "application/vnd.docker.distribution.manifest.list.v2+json,"
    "application/vnd.oci.image.manifest.v1+json,"
    "application/vnd.docker.distribution.manifest.v2+json"
)

def fetch(url, hdrs=None):
    req = urllib.request.Request(url, headers=hdrs or {})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        if e.code != 401:
            raise
        auth = e.headers.get("WWW-Authenticate", "")
        params = dict(re.findall(r'(\w+)="([^"]*)"', auth))
        realm = params.pop("realm", "")
        # Un registre ne peut renvoyer que vers une adresse https (jamais file://…).
        if not realm.startswith("https://"):
            raise
        q = urllib.parse.urlencode(params)
        tok = fetch(f"{realm}?{q}" if q else realm)
        t = tok.get("token") or tok.get("access_token") or ""
        if not t:
            raise
        h2 = dict(hdrs or {})
        h2["Authorization"] = f"Bearer {t}"
        req2 = urllib.request.Request(url, headers=h2)
        with urllib.request.urlopen(req2, timeout=8) as r2:
            return json.loads(r2.read().decode("utf-8", "replace"))

def par_etiquettes_hub():
    # API des étiquettes de Docker Hub : elle ne compte PAS dans le quota de
    # téléchargements (contrairement à un GET de manifeste). On cherche
    # l'étiquette versionnée qui porte le même digest que `latest`.
    data = fetch(f"https://hub.docker.com/v2/repositories/{repo}/tags?page_size=50&ordering=last_updated")
    trouves = []
    for item in data.get("results", []):
        name = str(item.get("name", "")).strip()
        if not re.fullmatch(r"v?\d+\.\d+(?:\.\d+)*(?:-[a-z0-9._-]+)?", name, re.I):
            continue
        if item.get("digest") == rdig or any(im.get("digest") == rdig for im in item.get("images", []) if isinstance(im, dict)):
            trouves.append(name)
    # `v3.8` et `v3.8.2` peuvent porter le même digest : la plus précise gagne.
    trouves.sort(key=lambda n: len(re.split(r"[.-]", n)), reverse=True)
    return trouves[0] if trouves else ""

def par_etiquette_oci():
    # Label de version de l'image : 2 GET de manifeste (index puis amd64),
    # comptés comme téléchargements par Docker Hub. Repli seulement.
    m = fetch(f"https://{reg}/v2/{repo}/manifests/{rdig or tag}", {"Accept": ACCEPT})
    if isinstance(m, dict) and "manifests" in m:
        cands = [x for x in m["manifests"] if isinstance(x, dict) and x.get("platform", {}).get("architecture") != "unknown"]
        pref = next((x for x in cands if x.get("platform", {}).get("os") == "linux" and x.get("platform", {}).get("architecture") == "amd64"), None)
        pick = pref or (cands[0] if cands else None)
        if pick and pick.get("digest"):
            m = fetch(f"https://{reg}/v2/{repo}/manifests/{pick['digest']}", {"Accept": ACCEPT})
    cfg_dig = (m.get("config") or {}).get("digest", "") if isinstance(m, dict) else ""
    if cfg_dig:
        cfg = fetch(f"https://{reg}/v2/{repo}/blobs/{cfg_dig}")
        labels = ((cfg.get("config") or {}).get("Labels") or {}) if isinstance(cfg, dict) else {}
        for k in ("org.opencontainers.image.version", "org.label-schema.version", "version", "VERSION"):
            v = str(labels.get(k, "")).strip()
            if v and v.lower() != "latest" and any(ch.isdigit() for ch in v):
                return v
    return ""

ver = ""
essais = [par_etiquette_oci]
if reg == "registry-1.docker.io" and rdig:
    essais.insert(0, par_etiquettes_hub)
for essai in essais:
    try:
        ver = essai()
    except Exception:
        ver = ""
    if ver:
        break

if ver:
    print(ver)
"""


def build_latest_version_cmd(image_latest: str, remote_digest: str = "") -> str:
    """Résout le numéro de version porté par ``image_latest`` (label OCI ou tag Docker Hub)."""
    if not image_latest:
        raise ValueError("image_latest requis")
    return (
        f"python3 -c {shlex.quote(_SCRIPT_LATEST_VERSION)} "
        f"{shlex.quote(image_latest)} {shlex.quote(remote_digest)} "
        f"2>/dev/null || true"
    )


def parse_latest_version(sortie: str) -> str:
    """Extrait le numéro de version renvoyé par `build_latest_version_cmd`."""
    for ligne in (sortie or "").splitlines():
        v = ligne.strip()
        if not v or v.lower() == "latest":
            continue
        low = v.lower()
        if low.startswith(("traceback", "error:", "warning:")):
            return ""
        if any(ch.isdigit() for ch in v):
            return v
    return ""


# ============================================================================
#                        PLUGIN BUILDX : SONDE ET INSTALLATION
# ============================================================================
# Paquets qui fournissent `docker buildx`, par ordre de préférence : le premier
# vient du dépôt officiel Docker (celui qu'installe le parcours « Docker &
# applis » en même temps que `docker-ce`), le second des dépôts Ubuntu, pour un
# Docker installé autrement. Liste FERMÉE : elle borne ce que
# `build_install_buildx_cmd` accepte de placer dans une commande sudo — le nom
# vient d'une sortie serveur, il ne s'y concatène jamais librement (même
# principe que `core.apt.valider_noms`).
PAQUETS_BUILDX = ("docker-buildx-plugin", "docker-buildx")


def build_buildx_version_cmd() -> str:
    """Sonde : le plugin est-il là ? Aucun sudo, aucun effet, quasi instantané."""
    return "docker buildx version"


def buildx_est_absent(sortie: str) -> bool:
    """Distingue un plugin absent d'une panne Docker/SSH non diagnostiquée."""
    texte = (sortie or "").lower()
    marqueurs = (
        "'buildx' is not a docker command",
        '"buildx" is not a docker command',
        "unknown command: buildx",
        "unknown command \"buildx\"",
        "docker: 'buildx' is not a docker command",
    )
    return any(marqueur in texte for marqueur in marqueurs)


def build_apt_policy_buildx_cmd() -> str:
    """Lequel des paquets buildx est installable ici ? Lecture seule, sans sudo.

    `LC_ALL=C` pour la même raison que `core.apt.build_etat_cmd` : sur un
    serveur en français, `apt-cache policy` écrit « Candidat : » et le parsing
    ne verrait plus rien.
    """
    return "LC_ALL=C apt-cache policy " + " ".join(PAQUETS_BUILDX)


def paquet_buildx(sortie_policy: str) -> str | None:
    """Nom du paquet buildx à installer, d'après `apt-cache policy`.

    Rend le premier paquet de `PAQUETS_BUILDX` ayant un candidat réel, ou None
    si aucun n'est disponible (dépôt Docker absent, index jamais actualisé) —
    auquel cas la page le dit plutôt que de proposer un bouton qui échouerait.
    Un paquet inconnu d'APT n'apparaît pas dans la sortie : rien à filtrer.
    """
    disponibles: set[str] = set()
    courant = ""
    for ligne in (sortie_policy or "").splitlines():
        if not ligne.strip():
            continue
        if not ligne[0].isspace():                    # « <paquet>: » en début de bloc
            courant = ligne.strip().rstrip(":")
            continue
        nue = ligne.strip()
        if courant and nue.startswith("Candidate:"):
            candidat = nue.split(":", 1)[1].strip()
            if candidat and candidat != "(none)":
                disponibles.add(courant)
    for paquet in PAQUETS_BUILDX:
        if paquet in disponibles:
            return paquet
    return None


def build_install_buildx_cmd(paquet: str) -> str:
    """Installe le plugin buildx. Geste sudo, donc toujours derrière une confirmation."""
    if paquet not in PAQUETS_BUILDX:
        raise ValueError(f"paquet buildx inattendu : {paquet!r}")
    return f"sudo apt-get install -y {paquet}"
