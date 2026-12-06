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

    Les images épinglées par digest sont ignorées ; une image au tag non
    surveillable reçoit "non_suivi" ; une image pas encore vérifiée est omise.
    """
    couples: list[tuple[str, str]] = []
    for img in stack.images:
        if "@" in img:  # épinglée par digest : hors sujet, jamais interrogée
            continue
        if not image_tag_suivi(img):
            couples.append((img, "non_suivi"))
        else:
            # Le cache moderne est propre à la stack : deux stacks peuvent
            # partager un tag tout en exécutant des image IDs différents. La
            # clé historique par image reste acceptée pour les appelants/tests
            # plus anciens.
            statut = cache.get((stack.name, img), cache.get(img))
            if statut:
                couples.append((img, statut))
    return couples


def stack_update_status(stack: StackInfo, cache: dict[object, str]) -> str:
    """Statut agrégé d'une stack pour le badge « MAJ ? ».

    Priorité (la pire nouvelle gagne) : "maj_dispo" si au moins une image a une
    MAJ ; puis "recreation_requise" si le tag local est prêt mais pas le
    conteneur ; sinon "non_suivi" si au moins une image a un tag exact qu'on ne peut
    structurellement pas surveiller (voir `image_tag_suivi`) — mieux vaut le
    dire que d'afficher un « à jour » qui ne veut rien dire pour cette image ;
    sinon "a_jour" si toutes les images connues le sont ; "inconnu" si rien n'a
    (encore) pu être déterminé.
    """
    statuts = [s for _img, s in statuts_par_image(stack, cache)]
    if not statuts:
        return "inconnu"
    if any(s == "maj_dispo" for s in statuts):
        return "maj_dispo"
    if any(s == "recreation_requise" for s in statuts):
        return "recreation_requise"
    if any(s == "non_suivi" for s in statuts):
        return "non_suivi"
    if all(s == "a_jour" for s in statuts):
        return "a_jour"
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


def _compose_base(compose_file: str, compose_dir: str, project_name: str = "") -> str:
    projet = f" --project-name {shlex.quote(project_name)}" if project_name else ""
    fichiers = [value.strip() for value in compose_file.split(",") if value.strip()]
    options_fichiers = " ".join(f"-f {shlex.quote(value)}" for value in fichiers)
    return (
        f"docker compose{projet} {options_fichiers} "
        f"--project-directory {shlex.quote(compose_dir)}"
    )


def build_compose_pull_cmd(
    compose_file: str, compose_dir: str, service: str = "", project_name: str = ""
) -> str:
    # Une stack peut contenir des services construits localement. Ils ne doivent
    # pas condamner la mise à jour des services réellement fondés sur une image.
    cmd = f"{_compose_base(compose_file, compose_dir, project_name)} pull --ignore-buildable"
    return cmd + (f" {shlex.quote(service)}" if service else "")


def build_compose_up_cmd(
    compose_file: str, compose_dir: str, service: str = "", project_name: str = ""
) -> str:
    cmd = f"{_compose_base(compose_file, compose_dir, project_name)} up -d"
    if service:
        cmd += " --no-deps"
    # Le code 0 signifie désormais « running/healthy », pas seulement « la
    # recréation a été demandée ». Les stacks sans HEALTHCHECK attendent running.
    cmd += " --wait --wait-timeout 120"
    return cmd + (f" {shlex.quote(service)}" if service else "")


def build_compose_update_cmd(
    compose_file: str, compose_dir: str, service: str = "", project_name: str = ""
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


def build_inspect_digests_cmd(image: str) -> str:
    """Image ID du tag local et ses RepoDigests, séparés par ``|``."""
    fmt = '{{.Id}}|{{join .RepoDigests ";"}}'
    return f"docker image inspect --format '{fmt}' {shlex.quote(image)}"


def build_runtime_image_ids_cmd(containers: list[str]) -> str:
    """Image IDs réellement exécutés par les conteneurs indiqués."""
    if not containers:
        raise ValueError("aucun conteneur à inspecter")
    return "docker inspect --format '{{.Image}}' " + " ".join(
        shlex.quote(name) for name in containers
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
