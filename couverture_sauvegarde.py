"""couverture_sauvegarde.py — contenu de l'onglet « Mes applications » (brique 53)
et de la règle d'audit jumelle (`regles_audit.py`).

Même philosophie que `regles_audit.py`/`diagnostics.py` : ce fichier ne
contient aucune interface, seulement les fonctions pures qui comparent ce qui
est INSTALLÉ (conteneurs vus par `docker ps`) à ce qui est DÉCLARÉ
(`backup_sources.json`, brique 17), parmi les applications dont le catalogue
connaît déjà une recette de sauvegarde (brique 47).

La comparaison va dans **les deux sens** depuis la brique 65 :
`calculer_couverture` cherche l'installé sans déclaration (le trou de
sauvegarde), `sources_orphelines` la déclaration sans installation (la
sauvegarde qui échoue chaque nuit sur une application retirée). La seconde ne
boucle pas sur les recettes mais sur le registre : elle voit donc aussi les
sources déclarées à la main.

Périmètre : toute application installable par un parcours de l'appli ET dont
la sauvegarde peut se faire PROPREMENT (fichiers dans un conteneur connu, ou
base dont un vrai outil de dump existe déjà) a vocation à avoir une recette
ici — décision de Yannis le 25/08/2026 : « la seule limite doit être
technique ». Ce qui reste dehors est nommé et justifié à côté de sa
définition : Adminer/OmniTools (aucun volume, rien à perdre), Redis/MongoDB/
InfluxDB de `bases_de_donnees.py` (pas d'outil de dump propre pour l'instant).
La base dédiée de Paperless, longtemps crue hors de portée, est couverte
depuis le 23/09/2026 (même mécanisme que listmonk). Pas de détection Docker
générique pour autant :
deviner une recette pour une stack totalement inconnue du projet resterait la
fragilité documentée par la brique 52 (conteneur ≠ dossier de stack).

**Deux origines pour ces recettes** :
  * `docker_apps.py` / `catalogue.py` (Nextcloud, OpenCloud) / `postgresql.py`
    (brique 47) — la même recette est AUSSI jouée à l'installation, via une
    étape satellite `type="speciale"` ;
  * tout le reste (brique 53 seule) — jamais déclarées à l'installation
    (déploiement manuel, ou pas de moment fiable où l'accrocher) : ces
    recettes n'existent QUE pour que cet onglet sache proposer leur
    déclaration a posteriori.

**Le nom de conteneur d'une recette est une CONVENTION, pas une garantie**
(`_conteneur_reel`/`resoudre`) : sur un serveur réel, la plupart des
conteneurs tournent avec le nommage PAR DÉFAUT de Compose V2
(`<projet>-<service>-<n>`), pas le `container_name:` de la recette — soit
déployés avant son ajout au catalogue, soit un compose collé à la main. Sans
ce repli, le scanner ne détectait presque rien de réel (constaté le
25/08/2026 sur le serveur de Yannis).

Recettes rassemblées à la main (import explicite), pas par introspection de
module : une recette ajoutée demain demande une ligne ici, au même endroit
que la ligne `action_id` qu'elle demande déjà dans `modules/installation.py`
(pour celles qui en ont une).
"""
from __future__ import annotations

import dataclasses
import re

from core import backup_sources
from core.backup_sources import SourceSauvegarde
from parcours.acces_services import (
    SPEC_BACKUP_AUTHELIA,
    SPEC_BACKUP_NPM,
    SPEC_BACKUP_PANGOLIN,
)
from parcours.arr_stack import (
    SPEC_BACKUP_BAZARR,
    SPEC_BACKUP_PROWLARR,
    SPEC_BACKUP_QBITTORRENT,
    SPEC_BACKUP_RADARR,
    SPEC_BACKUP_SEERR,
    SPEC_BACKUP_SONARR,
)
from parcours.bases_de_donnees import SPEC_BACKUP_MARIADB_BDD
from parcours.catalogue import (
    SPEC_BACKUP_ADGUARD,
    SPEC_BACKUP_ETHERPAD,
    SPEC_BACKUP_HOMEPAGE,
    SPEC_BACKUP_JELLYFIN,
    SPEC_BACKUP_LISTMONK,
    SPEC_BACKUP_NAVIDROME,
    SPEC_BACKUP_NEXTCLOUD,
    SPEC_BACKUP_OPENCLOUD,
    SPEC_BACKUP_PAPERLESS,
    SPEC_BACKUP_PGADMIN,
    SPEC_BACKUP_RADICALE,
    SPEC_BACKUP_RALLLY,
    SPEC_BACKUP_SFTP,
    SPEC_BACKUP_STIRLINGPDF,
    SPEC_BACKUP_TRILIUM,
    SPEC_BACKUP_VAULTWARDEN,
    SPEC_BACKUP_WORDPRESS,
)
from parcours.docker_apps import (
    SPEC_BACKUP_DOCKGE,
    SPEC_BACKUP_SFTPGO,
    SPEC_BACKUP_UPTIME_KUMA,
)
from parcours.heberger_proches import (
    SPEC_BACKUP_GOTOSOCIAL,
    SPEC_BACKUP_MINECRAFT,
    SPEC_BACKUP_MUMBLE,
)
from parcours.postgresql import SPEC_BACKUP_POSTGRES_METIER

# Commande de scan : un nom par ligne, RIEN d'autre. La page Audit affiche
# TOUJOURS la commande et sa sortie brute pour chaque règle (transparence),
# sans troncature autre que le nombre de lignes — le format JSON complet
# (`--no-trunc --format '{{json .}}'`, utilisé par dashboard/logs/postgres…
# pour être PARSÉ puis affiché en tableau) y serait illisible : un seul
# conteneur avec ses labels complets peut dépasser mille caractères SUR UNE
# LIGNE, ce que la troncature par nombre de lignes ne voit pas passer
# (constaté par Yannis le 25/08/2026 — plusieurs pages de JSON brut dans la
# console de l'audit). `noms_conteneurs_actifs` n'a jamais eu besoin de plus
# qu'un nom : ce format est à la fois plus simple à parser ET lisible tel
# quel dans la page Audit.
CMD_DOCKER_PS = "docker ps -a --format '{{.Names}}'"

_SPECS: tuple[SourceSauvegarde, ...] = (
    SPEC_BACKUP_DOCKGE,
    SPEC_BACKUP_UPTIME_KUMA,
    SPEC_BACKUP_SFTPGO,
    SPEC_BACKUP_NPM,
    SPEC_BACKUP_LISTMONK,
    SPEC_BACKUP_NEXTCLOUD,
    SPEC_BACKUP_OPENCLOUD,
    SPEC_BACKUP_POSTGRES_METIER,
    SPEC_BACKUP_MARIADB_BDD,
    SPEC_BACKUP_PROWLARR,
    SPEC_BACKUP_QBITTORRENT,
    SPEC_BACKUP_SONARR,
    SPEC_BACKUP_RADARR,
    SPEC_BACKUP_BAZARR,
    SPEC_BACKUP_SEERR,
    SPEC_BACKUP_HOMEPAGE,
    SPEC_BACKUP_AUTHELIA,
    SPEC_BACKUP_PGADMIN,
    SPEC_BACKUP_SFTP,
    SPEC_BACKUP_ADGUARD,
    SPEC_BACKUP_RADICALE,
    SPEC_BACKUP_WORDPRESS,
    SPEC_BACKUP_VAULTWARDEN,
    SPEC_BACKUP_JELLYFIN,
    SPEC_BACKUP_NAVIDROME,
    SPEC_BACKUP_STIRLINGPDF,
    SPEC_BACKUP_TRILIUM,
    SPEC_BACKUP_ETHERPAD,
    SPEC_BACKUP_RALLLY,
    SPEC_BACKUP_PAPERLESS,
    SPEC_BACKUP_PANGOLIN,
    SPEC_BACKUP_MUMBLE,
    SPEC_BACKUP_GOTOSOCIAL,
    SPEC_BACKUP_MINECRAFT,
)

# Notes affichées sous la carte d'un manque, quand une recette ne couvre
# qu'UNE PARTIE de l'application — jamais pour cacher la limite, toujours
# pour la dire, sans quoi « Déclarer automatiquement » laisserait croire à
# tort que tout est couvert.
NOTE_MEDIATHEQUE = (
    "Cette déclaration ne couvre que la configuration de l'application "
    "(dossier `config`). Le dossier partagé « mediatheque » (téléchargements, "
    "séries, films) n'est PAS inclus — volontairement, il peut être énorme : "
    "déclarez-le vous-même, à part, si son contenu compte pour vous."
)
NOTE_JELLYFIN_MEDIA = (
    "Cette déclaration ne couvre que la configuration de Jellyfin (dossier "
    "`config` : bibliothèques déclarées, utilisateurs, métadonnées). Le "
    "cache et les fichiers médias eux-mêmes ne sont PAS inclus — le cache se "
    "reconstruit tout seul, et les médias sont potentiellement énormes ou "
    "déjà couverts ailleurs (ex. la médiathèque du *arr* stack)."
)
NOTE_NAVIDROME_MUSIQUE = (
    "Cette déclaration ne couvre que les données propres à Navidrome (index, "
    "réglages). Votre bibliothèque musicale (`music`, montée en lecture "
    "seule) n'est PAS incluse : ce sont vos fichiers d'origine, à sauvegarder "
    "là où ils vivent réellement, pas via Navidrome."
)
_NOTES: dict[str, str] = {
    "prowlarr": NOTE_MEDIATHEQUE,
    "qbittorrent": NOTE_MEDIATHEQUE,
    "sonarr": NOTE_MEDIATHEQUE,
    "radarr": NOTE_MEDIATHEQUE,
    "bazarr": NOTE_MEDIATHEQUE,
    "jellyfin": NOTE_JELLYFIN_MEDIA,
    "navidrome": NOTE_NAVIDROME_MUSIQUE,
}


def specs_connues() -> tuple[SourceSauvegarde, ...]:
    """Les recettes de sauvegarde déjà connues (brique 47 et extension 53)."""
    return _SPECS


def note_pour(spec_id: str) -> str:
    """Avertissement complémentaire à afficher pour cette recette, ou "" si aucun."""
    return _NOTES.get(spec_id, "")


def conteneurs_requis(spec: SourceSauvegarde) -> list[str]:
    """Noms de conteneur référencés par une source — définie une seule fois,
    dans `core.backup_sources` (remontée là-bas en brique 74, où l'export d'un
    paquet d'application en a besoin à son tour). Ce nom reste ici : c'est
    celui qu'emploient l'onglet Couverture et ses tests."""
    return backup_sources.conteneurs_requis(spec)


def noms_conteneurs_actifs(docker_ps_out: str) -> list[str]:
    """Noms de conteneur présents (arrêtés inclus) dans une sortie `docker ps
    -a --format '{{.Names}}'` (un nom par ligne — voir `CMD_DOCKER_PS`).

    Un conteneur ARRÊTÉ compte encore comme « installé » : on veut proposer sa
    déclaration même s'il n'a pas (encore) été relancé.
    """
    return [ligne.strip() for ligne in (docker_ps_out or "").splitlines() if ligne.strip()]


# Nommage PAR DÉFAUT de Compose V2 quand `container_name:` n'est pas respecté
# (absent au moment du déploiement, ou compose collé à la main sans lui) :
# `<projet>-<service>-<n>`. Constaté le 25/08/2026 sur le vrai serveur de
# Yannis : la quasi-totalité de ses applis catalogue tournent ainsi (déployées
# avant l'ajout de `container_name:` à leur recette). `<projet>` peut être
# n'importe quoi (dossier de la stack, éventuellement renommé) : seul compte
# que le nom requis apparaisse comme SEGMENT juste avant l'indice final —
# `.+` glouton retombe correctement même quand le nom requis contient déjà un
# tiret (« stirling-pdf » dans « stirlingpdf-stirling-pdf-1 »).
def _conteneur_reel(nom_requis: str, actifs: set[str]) -> str | None:
    """Nom RÉELLEMENT présent qui satisfait `nom_requis` (exact ou nommage par
    défaut), ou None si rien ne correspond. Exact d'abord."""
    if nom_requis in actifs:
        return nom_requis
    motif = re.compile(rf".+-{re.escape(nom_requis)}-\d+$")
    for nom_actif in sorted(actifs):
        if motif.fullmatch(nom_actif):
            return nom_actif
    # Compose écrit à la main (28/12/2026) : le projet porte le nom de
    # l'application et son service un nom passe-partout (« nextcloud-app-1 »).
    # ou bien le nom requis est déjà « projet-service » (« listmonk-db-1 »).
    motif = re.compile(rf"{re.escape(nom_requis)}([-_](app|web|server))?[-_]\d+")
    for nom_actif in sorted(actifs):
        if motif.fullmatch(nom_actif):
            return nom_actif
    return None


def _installee(spec: SourceSauvegarde, actifs: set[str]) -> bool:
    return any(_conteneur_reel(req, actifs) is not None for req in conteneurs_requis(spec))


def resoudre(spec: SourceSauvegarde, actifs: set[str]) -> SourceSauvegarde:
    """`spec` avec le(s) nom(s) de conteneur remplacé(s) par leur nom RÉEL.

    C'est CE spec-là qu'il faut déclarer ou afficher, jamais l'original tel
    quel : la recette porte un nom de convention (« vaultwarden »), le
    serveur réel peut faire tourner « vaultwarden-vaultwarden-1 » (nommage par
    défaut, voir `_conteneur_reel`) — déclarer le nom de convention
    produirait une source dont le conteneur n'existe jamais vraiment. Une
    composante dont AUCUN conteneur ne correspond garde son nom d'origine
    (rien de mieux à proposer — cas d'une appli partiellement installée).
    """
    def _reel_ou_original(conteneur: str) -> str:
        return _conteneur_reel(conteneur, actifs) or conteneur

    archive = spec.archive
    if archive is not None:
        archive = dataclasses.replace(archive, conteneur=_reel_ou_original(archive.conteneur))
    base = spec.base
    if base is not None:
        base = dataclasses.replace(base, conteneur=_reel_ou_original(base.conteneur))
    base_maria = spec.base_maria
    if base_maria is not None:
        base_maria = dataclasses.replace(
            base_maria, conteneur=_reel_ou_original(base_maria.conteneur)
        )
    return dataclasses.replace(spec, archive=archive, base=base, base_maria=base_maria)


def calculer_couverture(
    docker_ps_out: str,
    sources_declarees: list[SourceSauvegarde],
    specs: tuple[SourceSauvegarde, ...] | None = None,
) -> tuple[list[SourceSauvegarde], list[SourceSauvegarde]]:
    """Répartit `specs` (par défaut `specs_connues()`) en `(manques, couvertes)`.

    Les specs rendues sont RÉSOLUES (`resoudre`) : leurs noms de conteneur
    reflètent ce qui tourne vraiment, pas la convention de la recette — c'est
    ce qu'affiche l'onglet et ce que « Déclarer automatiquement » enregistre.

    `specs` n'est là que pour les tests des cas limites (deux recettes qui
    partageraient un conteneur) — les appelants réels ne le passent jamais.

    Une recette dont AUCUN conteneur référencé n'est présent n'est ni un
    manque ni une couverte : l'application n'est simplement pas installée,
    elle ne doit rien afficher.
    """
    actifs = set(noms_conteneurs_actifs(docker_ps_out))
    ids_declares = {s.id for s in sources_declarees}
    manques: list[SourceSauvegarde] = []
    couvertes: list[SourceSauvegarde] = []
    for spec in (specs if specs is not None else specs_connues()):
        if not _installee(spec, actifs):
            continue  # pas installée : ignorée
        resolu = resoudre(spec, actifs)
        if spec.id in ids_declares:
            couvertes.append(resolu)
        else:
            manques.append(resolu)
    return manques, couvertes


def sources_orphelines(
    docker_ps_out: str,
    sources_declarees: list[SourceSauvegarde],
) -> list[SourceSauvegarde]:
    """Sources déclarées dont AUCUN conteneur référencé n'existe plus (brique 65).

    Le sens inverse de `calculer_couverture`, qui ne boucle que sur les
    recettes connues : une source déclarée pour une application depuis
    désinstallée y était simplement invisible — ni manque, ni couverte. Le
    résultat était un onglet vert pendant que le script de sauvegarde échouait
    chaque nuit sur un conteneur disparu, et une règle « sauvegardes récentes »
    éternellement rouge sans dire pourquoi.

    Contrairement à `calculer_couverture`, on regarde ici **toutes** les
    sources déclarées, y compris celles qu'aucune recette du catalogue ne
    connaît (stack montée à la main) : le registre suffit à juger, il porte
    déjà les noms de conteneur.

    Deux exclusions, toutes deux par construction :

      * une source **sans aucun conteneur** (la source « configuration » de la
        brique 30, qui archive des chemins de l'hôte) — rien à comparer, donc
        jamais orpheline ;
      * une source dont **au moins un** conteneur répond encore. Une
        application partiellement retirée reste donc à sauvegarder : c'est le
        cas où l'on a le plus besoin de son dernier exemplaire.

    Le nom déclaré est cherché comme dans `calculer_couverture`
    (`_conteneur_reel`) : exact d'abord, puis nommage par défaut de Compose
    V2. Un conteneur ARRÊTÉ compte encore comme présent (`docker ps -a`) —
    une stack simplement stoppée n'est pas une stack retirée.
    """
    actifs = set(noms_conteneurs_actifs(docker_ps_out))
    orphelines: list[SourceSauvegarde] = []
    for source in sources_declarees:
        requis = conteneurs_requis(source)
        if not requis:
            continue  # rien à comparer (source « configuration », brique 30)
        if any(_conteneur_reel(nom, actifs) is not None for nom in requis):
            continue  # au moins un conteneur répond : l'application est là
        orphelines.append(source)
    return orphelines
