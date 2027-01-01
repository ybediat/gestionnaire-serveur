"""parcours/arr_stack.py — parcours « Automatiser le téléchargement » (Prowlarr,
qBittorrent, Sonarr, Radarr — le fameux « *arr stack »).

Ce fichier n'ajoute que du CONTENU : le moteur (brique 12) n'est pas modifié. Voir
`parcours/demo.py` pour l'anatomie du format et `parcours/GUIDE.md` pour les règles.

────────────────────────────────────────────────────────────────────────────────
POURQUOI UN PARCOURS À PART, PAS DES ENTRÉES DU CATALOGUE (brique 26)
────────────────────────────────────────────────────────────────────────────────
Le catalogue est un menu d'options **indépendantes** (installer l'une ne bloque ni
n'en requiert d'autre). Ici, les quatre applications forment un vrai pipeline :
Prowlarr fournit ses indexeurs à Sonarr/Radarr, qui envoient leurs demandes à
qBittorrent, qui doit déposer ses fichiers dans une arborescence que Sonarr/Radarr
peuvent ensuite ranger sans les recopier. Les installer indépendamment laisserait
quatre conteneurs qui tournent sans se parler — d'où un vrai parcours, avec un ordre
(`requiert`) et une étape finale qui explique comment les relier.

────────────────────────────────────────────────────────────────────────────────
LE DOSSIER PARTAGÉ (`mediatheque`) : LA PARTIE NON ÉVIDENTE
────────────────────────────────────────────────────────────────────────────────
La documentation officielle de ces quatre images insiste sur un point : qBittorrent,
Sonarr et Radarr doivent voir le **même dossier racine, au même chemin**, dans leurs
trois conteneurs. Sinon, quand Sonarr demande à qBittorrent de terminer un fichier
puis va le ranger dans `/tv`, les deux chemins ne pointent pas vers le même
[volume](lexique:volume) : Sonarr **recopie** le fichier au lieu d'un renommage
instantané (« hardlink ») — deux fois la place sur le disque, une copie plus lente,
et le fichier d'origine qui reste seedé par erreur si vous videz le mauvais dossier.
D'où l'étape `dossiers_partages`, qui crée un seul dossier `__MEDIATHEQUE_DIR__`
avec trois sous-dossiers (`downloads`, `series`, `films`), monté **identique** dans
les trois conteneurs concernés (`__MEDIATHEQUE_DIR__:/data`).

`__MEDIATHEQUE_DIR__` (15/11/2026) suit l'option « données des applications sur
un autre disque » comme Nextcloud ou Navidrome : sans elle, c'est l'emplacement
historique `__STACKS_DIR__/mediatheque` ; avec elle, `<racine choisie>/mediatheque`.
C'est de loin le plus gros dossier du serveur : le laisser d'office sur le disque
système le remplissait. Les trois sous-dossiers restent TOUJOURS ensemble, sur le
même disque : c'est la condition du rangement sans copie.

────────────────────────────────────────────────────────────────────────────────
QBITTORRENT : SON DOSSIER D'ENREGISTREMENT
────────────────────────────────────────────────────────────────────────────────
La configuration par défaut de l'image LinuxServer.io enregistre dans
`/downloads`, un chemin que nos composes ne montent PAS (seul `/data` l'est). Sans
réglage, les fichiers finissaient dans le conteneur lui-même : invisibles pour
Sonarr et Radarr, perdus à la première recréation. On dépose donc un
`qBittorrent.conf` minimal AVANT le premier démarrage (l'image ne copie sa
configuration par défaut que si le fichier manque), avec `/data/downloads/`.
Écrit sans écrasement : une installation existante garde ses réglages, et l'étape
« Relier » rappelle de vérifier ce chemin.

────────────────────────────────────────────────────────────────────────────────
AUTRES DÉCISIONS
────────────────────────────────────────────────────────────────────────────────
• **Images LinuxServer.io** (`lscr.io/linuxserver/…`) : c'est le standard de fait
  pour ces quatre applications dans la communauté du self-hosting — PUID/PGID/TZ
  homogènes, et le conteneur ajuste lui-même les droits de `/config` (pas de
  `chown` à faire dessus, à la différence du dossier `mediatheque` partagé, créé
  par `mkdir` avant tout conteneur et donc `chown`-é manuellement une fois).
• **PUID/PGID = le compte de la connexion SSH** (15/11/2026, avant : 1000 en dur).
  Chaque stack reçoit un `.env` (`PUID=…`, `PGID=…`) calculé sur le serveur par
  `id -u`/`id -g` du compte SSH ; le compose lit `${PUID:-1000}`. Ainsi les fichiers
  de la médiathèque appartiennent au compte avec lequel on les gère (SFTP,
  terminal). Compte root ou introuvable → 1000, comme avant : on ne fait jamais
  tourner ces applications en root.
• **Images en `latest`, EXCEPTION à la règle des versions épinglées** (décision de
  Yannis, 15/11/2026 ; avant : tags vérifiés le 21/08/2026). Ces applications
  parlent en permanence à des inconnus (pairs BitTorrent, indexeurs) : une
  faille de qBittorrent doit pouvoir se corriger sans retoucher le compose. Or la
  page Mises à jour compare l'image installée à celle publiée SOUS LA MÊME
  ÉTIQUETTE : avec `5.2.3`, elle ne signalait jamais rien. En `latest`, chaque
  nouvelle version y apparaît, et l'utilisateur l'applique lui-même (jamais
  automatiquement). Risque assumé : un saut de version majeure (migration de
  base SQLite) — couvert par la sauvegarde à froid de `/config`. Les
  installations déjà faites gardent leur tag : le compose n'est jamais réécrit.
• **Fuseau horaire = celui du PC** (12/12/2026, avant : `TZ=Europe/Paris` en
  dur). Chaque compose reçoit `TZ=__FUSEAU__`, le même fuseau que l'étape
  « Régler le fuseau horaire » de Base saine donne au serveur (`core/fuseau.py`,
  nom IANA contrôlé, Europe/Paris à défaut) : heures des journaux et des
  planifications cohérentes avec celles du serveur. Les composes déjà écrits ne
  sont jamais réécrits.
• **Réseau Docker interne dédié `arr`** (créé une fois, idempotent, comme les familles
  dans le catalogue) : ces quatre stacks vivent chacune dans leur propre compose
  et doivent pourtant se joindre par nom de conteneur (`qbittorrent:8080`,
  `prowlarr:9696`…) pour la configuration croisée de l'étape finale.
• **Interfaces limitées au serveur, comme pgAdmin/Adminer** (catalogue, revu le
  12/10/2026) : ce sont des outils d'administration, pas des services à
  partager. Leurs ports n'écoutent que sur `127.0.0.1` et s'ouvrent par le
  tunnel SSH de l'appli — plus de `ufw allow` pour eux. Seul le port d'échange
  de qBittorrent (6881), un vrai service, reste publié sur toutes les adresses.
  Leur `check` vérifie aussi ce confinement (`stack_en_marche_confinee`, comme
  Glances/Kuma/SFTPGo) : le compose n'est jamais réécrit, un port rouvert à la
  main ne doit pas rester au vert.
• **Uptime Kuma et le réseau `arr`** (15/11/2026) : `arr` n'est PAS une famille
  (`core/reseaux.py`) — le reverse proxy n'a rien à y faire, et Jellyfin
  (famille `medias`) ne doit pas pouvoir piloter qBittorrent. Une étape
  facultative branche seulement Kuma sur `arr` (`docker network connect`) pour
  que « Générer les moniteurs de base » les surveille par leur nom
  (`core/kuma.py` vise par le nom tout conteneur qui partage un réseau avec Kuma).
• **Aucune commande ne relie les applications entre elles** : ajouter un indexeur
  à Prowlarr, déclarer qBittorrent comme client de téléchargement dans Sonarr/
  Radarr, ce sont des clics dans chaque interface web, pas des commandes SSH.
  L'étape finale (`relier`) est donc `type="manuelle"` : un guide pas à pas, sans
  rien à exécuter.
• **La remarque légale est en tête de la description du parcours, énoncée une
  fois, sans y revenir dans chaque étape** — même ton que `heberger_proches.py`
  (brique 29) : dit factuellement, à sa place, pas répété en boucle.

────────────────────────────────────────────────────────────────────────────────
SEERR : LES DEMANDES DES PROCHES (étape facultative, 06/12/2026)
────────────────────────────────────────────────────────────────────────────────
Besoin : que les proches qui partagent un Jellyfin puissent demander un
film simplement. Les plugins Jellyfin trouvés (jeunes, peu suivis) tournent DANS
le processus de Jellyfin, avec accès à tous ses comptes : écartés. On prend
l'outil standard, dans son propre conteneur.
• **Seerr, pas Jellyseerr** : Overseerr et Jellyseerr ont fusionné en février
  2026 sous le nom Seerr (dépôt `seerr-team/seerr`). L'image
  `fallenbagel/jellyseerr` est figée ; l'officielle est
  `ghcr.io/seerr-team/seerr`, en `latest` comme le reste du parcours (même
  raison : un service joignable par d'autres doit suivre ses correctifs).
  Vérifié le 06/12/2026 sur docs.seerr.dev (compose Docker recommandé).
• **Ce n'est PAS une interface d'administration** : vos proches s'y connectent.
  Elle se publie donc comme Jellyfin, par le reverse proxy (NPM ou Pangolin),
  via la famille `medias`. Son port reste AUSSI publié sur `127.0.0.1` : on
  termine l'assistant de premier lancement par le tunnel SSH AVANT de le
  publier (le premier compte qui le termine devient administrateur), et Uptime
  Kuma, membre de `medias`, la surveille par son nom sans rien de plus.
• **Deux réseaux, en connaissance de cause** : `medias` pour parler à Jellyfin
  (comptes, bibliothèque) et être publié ; `arr` pour transmettre les demandes
  à Sonarr/Radarr. Seerr devient le seul pont entre les deux familles. Jellyfin
  n'atteint toujours pas qBittorrent (aucun réseau commun) ; Seerr, lui, le
  pourrait, mais il détient de toute façon les clés API de Sonarr et Radarr :
  la frontière réelle est son propre mot de passe, celui des comptes Jellyfin.
• **Conteneur non root (compte `node`, 1000)** : le dossier `config` lui est
  donné (`chown -R 1000:1000`, comme le demande la documentation). Pas de
  PUID/PGID : Seerr ne touche jamais à la médiathèque.
• **Prérequis** (12/12/2026) : l'assistant de Seerr ne se termine pas sans
  Jellyfin (catalogue), ni sans Radarr/Sonarr et leurs dossiers racine. D'où
  `requiert` Radarr et Sonarr, et une première commande en lecture seule qui
  refuse proprement si le conteneur `jellyfin` manque (Jellyfin vient d'un
  autre parcours : pas de `requiert` possible).
• **Healthcheck officiel** (12/12/2026) : celui du compose de docs.seerr.dev
  (`wget` sur `/api/v1/settings/public`, présent dans l'image) ; Docker et
  l'appli voient ainsi un Seerr qui tourne mais ne répond plus.
• **Publication** : sans authentification du reverse proxy devant (SSO
  Pangolin, Authelia) — Seerr filtre lui-même par les comptes Jellyfin, et une
  connexion de plus contredirait « pas de nouveau compte ». External URL de
  Jellyfin et « Enable Proxy Support » sont rappelés dans le texte.
• **Jellyfin n'est jamais modifié** : le lien « Demander un film » dans son
  menu (fichier `config.json` de son interface web) reste un geste manuel,
  expliqué dans « Pour aller plus loin ».
"""
from __future__ import annotations

import shlex

from core.backup_sources import ArchiveSpec, SourceSauvegarde
from core.parcours import (
    IDS_COMPTE_SSH,
    IDS_COMPTE_SSH_LISIBLE,
    bloc_ouvrir_par_l_appli,
    Commande,
    Etape,
    Parcours,
    commande_ecrire_fichier_sudo,
    stack_en_marche_confinee,
)


# Lignes des composes, expliquées au survol (14/10/2026), en plus des règles
# partagées de `parcours/decorticage.py`. Une table pour les quatre fichiers :
# `_ecrire` ne garde que les lignes présentes dans chacun.
_ANNOTATIONS = (
    ("lscr.io/linuxserver/", "Une image LinuxServer.io, le standard de fait pour ces applications."),
    ("PUID=${PUID:-1000}",
     "Le compte sous lequel l'application écrit ses fichiers : celui de votre "
     "connexion SSH, lu dans le fichier `.env` de la stack (1000 à défaut)."),
    ("PGID=${PGID:-1000}", "Et son groupe : le dossier partagé leur appartient."),
    ("- ./config:/config", "Les réglages et la base de l'application, dans le dossier de la stack."),
    (":/data",
     "Le dossier partagé, monté au **même** chemin `/data` dans les trois "
     "applications : c'est ce qui permet de ranger un fichier sans le recopier."),
    ("TZ=__FUSEAU__",
     "Celui de ce PC (`__FUSEAU__`), que Base saine donne aussi au serveur : les "
     "heures affichées par l'application sont les vôtres."),
    ("WEBUI_PORT=8080", "Le port de l'interface web de qBittorrent."),
    ("TORRENTING_PORT=6881", "Le port d'échange avec les autres pairs."),
    ("- 6881:6881",
     "Le port d'échange, publié sur toutes les adresses du serveur : derrière une "
     "box, elle seule décide d'Internet ; sur un serveur loué, il est déjà public."),
    ("Session\\DefaultSavePath=/data/downloads/",
     "Où qBittorrent enregistre : dans le dossier partagé, là où Sonarr et Radarr "
     "viendront chercher. Sans cette ligne, l'image enregistre dans `/downloads`, "
     "un dossier qui n'existe que dans le conteneur."),
    ("Accepted=true", "L'avertissement légal du premier lancement, déjà lu ici."),
    ("Connection\\UPnP=false",
     "qBittorrent ne demande pas à la box d'ouvrir son port toute seule : ce choix "
     "reste le vôtre."),
    ("WebUI\\Address=*", "L'interface écoute dans le conteneur ; Docker la limite au serveur."),
    ("WebUI\\ServerDomains=*", "Accepte l'adresse du tunnel SSH ouvert par l'application."),
    # Seerr (06/12/2026). Les réseaux (`medias`, `arr`) gardent les règles
    # partagées de `parcours/decorticage.py`.
    ("ghcr.io/seerr-team/seerr",
     "L'image officielle de Seerr, le projet qui réunit depuis 2026 Jellyseerr et Overseerr."),
    ("init: true",
     "Un petit processus d'amorçage qui arrête Seerr proprement : son image n'en "
     "fournit pas elle-même."),
    ("- ./config:/app/config",
     "Les réglages et la base de Seerr (demandes, comptes), dans le dossier de la stack."),
    ("/api/v1/settings/public",
     "Docker interroge Seerr toutes les 15 secondes (vérification fournie par "
     "Seerr) : un Seerr qui tourne mais ne répond plus apparaît en mauvaise santé."),
    ("start_period: 20s", "Laisse 20 secondes à Seerr pour démarrer avant de juger."),
    ("- no-new-privileges", "Aucun programme du conteneur ne peut s'octroyer plus de droits."),
    ("cap_drop:", "Retire au conteneur des droits spéciaux du système…"),
    ("- ALL", "… tous : Seerr n'en a besoin d'aucun."),
    ("127.0.0.1:5055:5055",
     "Seerr écoute aussi sur le serveur seul : c'est par là, avec le tunnel SSH, "
     "que vous le configurez avant de le publier."),
)


def _ecrire(chemin: str, contenu: str, *, legende: str = "", ecraser: bool = True) -> Commande:
    """Heredoc exécuté sous `sudo sh -c`, compatible avec `sudo -S`."""
    return commande_ecrire_fichier_sudo(
        chemin, contenu, legende=legende, ecraser=ecraser,
        annotations=tuple((f, t) for f, t in _ANNOTATIONS if f in contenu),
    )


def _verif_http(port: int, essais: int = 15) -> str:
    """Vérification HTTP avec nouvelle tentative (`essais` x 1 s) — voir catalogue.py."""
    return (
        f"for i in $(seq 1 {essais}); do "
        f"curl -fsS -o /dev/null http://localhost:{port} && exit 0; "
        f"sleep 1; done; exit 1"
    )


# Numéros du compte SSH (`$u`/`$g`), partagés avec le Jellyfin du catalogue.
_IDS_COMPTE = IDS_COMPTE_SSH


def _ecrire_env_compte(dossier: str, nom: str) -> Commande:
    """`.env` de la stack avec PUID/PGID du compte SSH, sauf s'il existe déjà.

    Le compose lit `${PUID:-1000}` : Docker Compose prend ce `.env` posé à côté
    du compose.yaml (Dockge le montre et le laisse modifier)."""
    script = (
        f"f=__STACKS_DIR__/{dossier}/.env; "
        'if [ -e "$f" ]; then exit 0; fi; '
        f"{_IDS_COMPTE}; "
        "printf 'PUID=%s\\nPGID=%s\\n' \"$u\" \"$g\" > \"$f\""
    )
    return Commande(
        f"sudo sh -c {shlex.quote(script)}",
        lisible=(
            f"f=__STACKS_DIR__/{dossier}/.env\n"
            "# Déjà là ? On n'y touche pas (vous l'avez peut-être modifié).\n"
            'if [ -e "$f" ]; then exit 0; fi\n'
            + IDS_COMPTE_SSH_LISIBLE
            + "# Écrit les deux lignes lues par le compose : PUID=… et PGID=…\n"
            "printf 'PUID=%s\\nPGID=%s\\n' \"$u\" \"$g\" > \"$f\""
        ),
        legende=(
            f"Écrit le .env de {nom} : le numéro de votre compte SSH et de son "
            "groupe (1000 si vous êtes connecté en root), sauf s'il existe déjà."
        ),
    )


# ── Composes (affichés intégralement à l'utilisateur avant écriture) ────────
_COMPOSE_PROWLARR = """\
services:
  prowlarr:
    image: lscr.io/linuxserver/prowlarr:latest
    container_name: prowlarr
    restart: unless-stopped
    environment:
      - PUID=${PUID:-1000}
      - PGID=${PGID:-1000}
      - TZ=__FUSEAU__
    volumes:
      - ./config:/config
    ports:
      - 127.0.0.1:9696:9696
    networks:
      - arr

networks:
  arr:
    external: true
"""

# `__MEDIATHEQUE_DIR__:/data` : chemin ABSOLU (15/11/2026, avant `../mediatheque`
# relatif) — il peut vivre sur le disque de données choisi, loin des stacks.
# Sonarr et Radarr montent le même dossier, au même `/data`, pour que le
# renommage soit instantané plutôt qu'une copie.
_COMPOSE_QBITTORRENT = """\
services:
  qbittorrent:
    image: lscr.io/linuxserver/qbittorrent:latest
    container_name: qbittorrent
    restart: unless-stopped
    environment:
      - PUID=${PUID:-1000}
      - PGID=${PGID:-1000}
      - TZ=__FUSEAU__
      - WEBUI_PORT=8080
      - TORRENTING_PORT=6881
    volumes:
      - ./config:/config
      - __MEDIATHEQUE_DIR__:/data
    ports:
      - 127.0.0.1:8080:8080
      - 6881:6881
      - 6881:6881/udp
    networks:
      - arr

networks:
  arr:
    external: true
"""

# Configuration minimale de qBittorrent, posée AVANT son premier démarrage (voir
# le docstring du module). L'image ne copie sa configuration par défaut que si ce
# fichier manque ; le sien enregistre dans `/downloads`, que nous ne montons pas.
# Les ports (interface, échange) viennent de WEBUI_PORT/TORRENTING_PORT du compose.
_CONF_QBITTORRENT = """\
[LegalNotice]
Accepted=true

[BitTorrent]
Session\\DefaultSavePath=/data/downloads/

[Preferences]
Connection\\UPnP=false
WebUI\\Address=*
WebUI\\ServerDomains=*
"""

_COMPOSE_SONARR = """\
services:
  sonarr:
    image: lscr.io/linuxserver/sonarr:latest
    container_name: sonarr
    restart: unless-stopped
    environment:
      - PUID=${PUID:-1000}
      - PGID=${PGID:-1000}
      - TZ=__FUSEAU__
    volumes:
      - ./config:/config
      - __MEDIATHEQUE_DIR__:/data
    ports:
      - 127.0.0.1:8989:8989
    networks:
      - arr

networks:
  arr:
    external: true
"""

_COMPOSE_RADARR = """\
services:
  radarr:
    image: lscr.io/linuxserver/radarr:latest
    container_name: radarr
    restart: unless-stopped
    environment:
      - PUID=${PUID:-1000}
      - PGID=${PGID:-1000}
      - TZ=__FUSEAU__
    volumes:
      - ./config:/config
      - __MEDIATHEQUE_DIR__:/data
    ports:
      - 127.0.0.1:7878:7878
    networks:
      - arr

networks:
  arr:
    external: true
"""


# Bazarr (sous-titres, étape facultative du 15/11/2026) : même modèle que Sonarr
# et Radarr — il ÉCRIT ses `.srt` à côté des vidéos, d'où le dossier partagé au
# même `/data` que ceux qui les rangent.
_COMPOSE_BAZARR = """\
services:
  bazarr:
    image: lscr.io/linuxserver/bazarr:latest
    container_name: bazarr
    restart: unless-stopped
    environment:
      - PUID=${PUID:-1000}
      - PGID=${PGID:-1000}
      - TZ=__FUSEAU__
    volumes:
      - ./config:/config
      - __MEDIATHEQUE_DIR__:/data
    ports:
      - 127.0.0.1:6767:6767
    networks:
      - arr

networks:
  arr:
    external: true
"""


# Seerr (demandes des proches, étape facultative du 06/12/2026) : compose
# recommandé par docs.seerr.dev (healthcheck compris), sans LOG_LEVEL=debug. Pas de PUID/PGID (le
# conteneur tourne sous son compte `node`, 1000) ni de médiathèque. Port sur
# 127.0.0.1 pour l'assistant de premier lancement ; vos proches passent par le
# reverse proxy, via la famille `medias` (voir le docstring du module).
_COMPOSE_SEERR = """\
services:
  seerr:
    image: ghcr.io/seerr-team/seerr:latest
    init: true
    container_name: seerr
    restart: unless-stopped
    environment:
      - TZ=__FUSEAU__
    volumes:
      - ./config:/app/config
    ports:
      - 127.0.0.1:5055:5055
    healthcheck:
      test: wget --no-verbose --tries=1 --spider http://localhost:5055/api/v1/settings/public || exit 1
      start_period: 20s
      timeout: 3s
      interval: 15s
      retries: 3
    security_opt:
      - no-new-privileges
    cap_drop:
      - ALL
    networks:
      - medias
      - arr

networks:
  medias:
    external: true
  arr:
    external: true
"""


# Garde de l'étape Seerr (12/12/2026), en lecture seule et sans sudo :
#   * Jellyfin (catalogue, autre parcours) doit exister, sinon l'assistant de
#     Seerr ne peut pas se terminer ;
#   * un ancien Jellyseerr se met à niveau sur place (migration automatique de
#     Seerr) : en installer un second échouerait sur le port 5055, ou laisserait
#     une instance vide à côté de l'ancienne.
_GARDE_SEERR = (
    "docker inspect jellyfin >/dev/null 2>&1 "
    "|| { echo 'Jellyfin introuvable : installez-le depuis le catalogue.' >&2; exit 1; }; "
    "if docker inspect jellyseerr >/dev/null 2>&1; then "
    "echo 'Jellyseerr est déjà installé : mettez-le à niveau au lieu d’en installer un second.' >&2; "
    "exit 1; fi"
)


# ── Sources de sauvegarde pour la brique 53 (couverture), PAS pour la 47 ────
# Chaque appli n'est couverte que pour sa CONFIGURATION (`/config`) : le
# dossier partagé `mediatheque` (téléchargements, séries, films) reste
# volontairement hors registre, potentiellement énorme et pas forcément une
# donnée à protéger comme une config — l'étape `relier` le dit déjà
# explicitement dans son bilan (« déclarez `mediatheque` vous-même si son
# contenu compte »). L'onglet Couverture reprend ce même message pour ces
# quatre applis (voir `couverture_sauvegarde.NOTE_MEDIATHEQUE`), pour ne pas
# laisser croire qu'une déclaration automatique couvrirait aussi les fichiers
# téléchargés. Pas d'étape satellite `type="speciale"` (contrairement à la
# 47) : ces recettes ne servent qu'à la proposition après coup de la 53.
#
# À FROID (`mode="arret"`, 23/09/2026) : les *arr écrivent leur base SQLite
# (journal WAL) en continu, qBittorrent ses fichiers de reprise — copiés à
# chaud par le tar BusyBox de ces images, ils sortent incohérents sans un mot.
# `--volumes-from` monte aussi `mediatheque` dans le conteneur jetable, mais
# seul `/config` est archivé (`-C /config .`).
SPEC_BACKUP_PROWLARR = SourceSauvegarde(
    id="prowlarr", libelle="Prowlarr",
    archive=ArchiveSpec(conteneur="prowlarr", chemins=".", base="/config", mode="arret"),
)
SPEC_BACKUP_QBITTORRENT = SourceSauvegarde(
    id="qbittorrent", libelle="qBittorrent",
    archive=ArchiveSpec(conteneur="qbittorrent", chemins=".", base="/config", mode="arret"),
)
SPEC_BACKUP_SONARR = SourceSauvegarde(
    id="sonarr", libelle="Sonarr",
    archive=ArchiveSpec(conteneur="sonarr", chemins=".", base="/config", mode="arret"),
)
SPEC_BACKUP_RADARR = SourceSauvegarde(
    id="radarr", libelle="Radarr",
    archive=ArchiveSpec(conteneur="radarr", chemins=".", base="/config", mode="arret"),
)
# Bazarr garde lui aussi une base SQLite dans `/config` : à froid, comme les autres.
SPEC_BACKUP_BAZARR = SourceSauvegarde(
    id="bazarr", libelle="Bazarr",
    archive=ArchiveSpec(conteneur="bazarr", chemins=".", base="/config", mode="arret"),
)
# Seerr garde demandes et comptes dans une base SQLite (`/app/config/db`) : à
# froid. Ici, tout ce qui compte est dans `/app/config` (pas de médiathèque).
SPEC_BACKUP_SEERR = SourceSauvegarde(
    id="seerr", libelle="Seerr",
    archive=ArchiveSpec(conteneur="seerr", chemins=".", base="/app/config", mode="arret"),
)


# Check (et vérification) de `dossiers_partages` : le dossier ET le réseau `arr`
# (14/10/2026) — un dossier déjà là avec un réseau manquant passait le check,
# l'étape se disait faite, et les quatre composes échouaient ensuite sur
# « network arr not found ».
_CHECK_DOSSIERS = (
    "test -d __MEDIATHEQUE_DIR__/downloads && "
    "docker network inspect arr >/dev/null 2>&1"
)

# Réseaux d'Uptime Kuma, un par ligne (lecture seule) : sert au `check` de
# l'étape facultative « Surveiller avec Uptime Kuma ».
_KUMA_SUR_ARR = (
    "docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{println $k}}{{end}}' "
    "uptime-kuma 2>/dev/null | grep -qx arr"
)


# ── Médiathèque dans SFTPGo (étape facultative, 15/11/2026) ─────────────────
# Le compose de SFTPGo appartient au parcours Docker et n'est jamais réécrit.
# On y AJOUTE des lignes de volume, juste sous la ligne de repère écrite par ce
# parcours ; si elle manque (compose personnalisé), on refuse plutôt que de
# deviner, et le texte donne les lignes à ajouter à la main. Copie de sécurité
# `compose.yaml.avant-mediatheque` (la toute première version, jamais écrasée).
#
# Deux montages, deux usages :
#   * la médiathèque entière, en LECTURE SEULE : un compte SFTPGo ne doit pas
#     pouvoir effacer ce que Sonarr/Radarr gèrent, ni un fichier que
#     qBittorrent partage encore ;
#   * son sous-dossier `perso`, en ÉCRITURE : là où l'on dépose SES films et
#     séries à la main. Hors des dossiers des *arr, et Jellyfin le voit déjà
#     (il lit toute la médiathèque sous `/media`).
# `perso` appartient au compte 1000, celui sous lequel tourne le conteneur
# SFTPGo : il peut y écrire quel que soit le compte de la connexion SSH.
# Chaque ligne est ajoutée seulement si elle manque : relancer l'étape complète
# une installation faite avant l'ajout de `perso`.
_LIGNE_SFTPGO_REPERE = "      - ./config:/var/lib/sftpgo"
_LIGNE_SFTPGO_MEDIATHEQUE = "      - __MEDIATHEQUE_DIR__:/srv/mediatheque:ro"
_LIGNE_SFTPGO_PERSO = "      - __MEDIATHEQUE_DIR__/perso:/srv/perso"


def _ajout_ligne(ligne: str, marque: str) -> str:
    """Fragment : ajoute `ligne` sous la ligne de repère si `marque` manque."""
    return (
        f"if ! grep -q '{marque}' \"$f\"; then "
        f"sed -i 's#^{_LIGNE_SFTPGO_REPERE}$#&\\n{ligne}#' \"$f\"; fi; "
    )


_SCRIPT_SFTPGO_VOLUME = (
    "f=__STACKS_DIR__/sftpgo/compose.yaml; "
    "if grep -q ':/srv/mediatheque' \"$f\" && grep -q ':/srv/perso' \"$f\"; then exit 0; fi; "
    f"if ! grep -qx '{_LIGNE_SFTPGO_REPERE}' \"$f\"; then "
    "echo 'Compose de SFTPGo modifié : ligne de repère introuvable, ajoutez les volumes à la main.' >&2; "
    "exit 1; fi; "
    '[ -e "$f.avant-mediatheque" ] || cp -p "$f" "$f.avant-mediatheque"; '
    # Insérées l'une après l'autre SOUS le repère : la dernière ajoutée
    # arrive juste sous lui, d'où `perso` d'abord, la médiathèque ensuite.
    + _ajout_ligne(_LIGNE_SFTPGO_PERSO, ":/srv/perso")
    + _ajout_ligne(_LIGNE_SFTPGO_MEDIATHEQUE, ":/srv/mediatheque")
).rstrip("; ")

# Dossier `perso` créé AVANT le redémarrage (sinon Docker le créerait, à root)
# et donné au compte 1000 du conteneur SFTPGo. chown non récursif : on ne
# reprend jamais le contenu d'un dossier déjà rempli.
_SCRIPT_PERSO = (
    "mkdir -p __MEDIATHEQUE_DIR__/perso/films __MEDIATHEQUE_DIR__/perso/series; "
    "chown 1000:1000 __MEDIATHEQUE_DIR__/perso "
    "__MEDIATHEQUE_DIR__/perso/films __MEDIATHEQUE_DIR__/perso/series"
)

# Vérité côté conteneur : les DEUX dossiers sont-ils réellement montés ?
_SFTPGO_VOIT_MEDIATHEQUE = (
    "test \"$(docker inspect -f '{{range .Mounts}}{{println .Destination}}{{end}}' sftpgo "
    "2>/dev/null | grep -cx -e /srv/mediatheque -e /srv/perso)\" -eq 2"
)


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="arr_stack",
        titre="Automatiser le téléchargement (*arr stack)",
        description=(
            "Si ce que vous téléchargez n'est pas libre de droits, c'est du "
            "piratage — et la [HADOPI](lexique:hadopi) n'aime pas ça. Cette page "
            "explique comment poser les outils, pas comment vous en servir pour y "
            "échapper : à vous de savoir ce que vous y faites passer.\n\n"
            "### Prowlarr, qBittorrent, Sonarr, Radarr\n\n"
            "Quatre applications qui se relaient : **Prowlarr** centralise vos "
            "indexeurs, **qBittorrent** télécharge, **Sonarr** (séries) et "
            "**Radarr** (films) surveillent vos demandes, interrogent Prowlarr, "
            "envoient le téléchargement à qBittorrent puis rangent le résultat — "
            "jusqu'à ce que **Jellyfin** (catalogue) puisse le lire. En option, "
            "**Bazarr** y ajoute les sous-titres, et **Seerr** laisse vos proches "
            "demander un film ou une série avec leur compte Jellyfin.\n\n"
            "**Toujours la dernière version** : ces applications parlent en "
            "permanence à des inconnus (indexeurs, autres pairs). Leurs images "
            "suivent donc la dernière version publiée, que la page **Mises à "
            "jour** vous signale ; c'est vous qui l'appliquez, d'un clic.\n\n"
            "**Contrairement au catalogue, ce n'est pas un menu d'options "
            "indépendantes** : les quatre installations se suivent dans l'ordre, "
            "et une dernière étape **manuelle** les relie entre elles — rien de "
            "cela ne passe par SSH, ce sont des clics dans chaque interface "
            "web.\n\n"
            "**Outils d'administration, limités au serveur** : comme pgAdmin "
            "ou Adminer (catalogue), chaque interface n'écoute que sur le "
            "serveur, et l'application vous y emmène par SSH — chez vous comme "
            "à distance, avec le [VPN](lexique:vpn) du parcours [**Accéder à ses "
            "services**](fiche:acces_services).\n\n"
            "Comme ailleurs, **survolez les mots en bleu** des commandes et les "
            "lignes surlignées des fichiers écrits : chacun s'explique."
        ),
        etapes=(
            # ══ 0. Garde-fou : Dockge doit déjà tourner ═════════════════════
            Etape(
                etape_id="dockge",
                titre="Dockge doit déjà tourner",
                optionnelle=True,
                section="Avant de commencer",
                essentiel=(
                    "On vérifie que **Dockge** tourne (parcours « 2 - Débuter un serveur avec"
                    " Docker ») : les quatre applications s'installent comme des stacks "
                    "Docker dans `__STACKS_DIR__`. Rien n'est installé ici."
                ),
                explication=(
                    "**Pourquoi cette étape ?** Sans Dockge déjà en place, "
                    "aucune des installations suivantes n'a de sens — même "
                    "convention que le catalogue de logiciels."
                ),
                aide_echec=(
                    "Échec ? Dockge n'est probablement pas installé : ouvrez le "
                    "parcours « Débuter un serveur avec Docker », puis revenez ici et "
                    "relancez « Vérifier »."
                ),
                bilan="Dockge est bien présent : les installations peuvent commencer.",
                check="docker ps --format '{{.Names}}' | grep -qx dockge",
                verification="docker ps --format '{{.Names}}' | grep -qx dockge",
            ),
            # ══ 1. Dossier partagé ═══════════════════════════════════════════
            Etape(
                etape_id="dossiers_partages",
                titre="Préparer un dossier de médias partagé",
                requiert=("dockge",),
                section="Avant de commencer",
                essentiel=(
                    "On crée le dossier de médias partagé et le réseau `arr`. qBittorrent, "
                    "Sonarr et Radarr doivent voir **le même dossier, au même chemin** : "
                    "sinon, chaque fichier téléchargé serait recopié au lieu d'être "
                    "simplement rangé."
                ),
                explication=(
                    "**Pourquoi ?** Quand Sonarr range un épisode terminé, il ne "
                    "le déplace pas vraiment : si `downloads/` et `series/` vivent "
                    "sur le **même** [volume](lexique:volume), un simple "
                    "renommage suffit (« hardlink », instantané, aucune place "
                    "disque supplémentaire). Si les deux dossiers viennent de "
                    "volumes différents, Sonarr doit **copier** le fichier — deux "
                    "fois la place sur le disque, une opération plus lente, et un "
                    "risque de garder le fichier d'origine en train de partager "
                    "(seeder) sans que vous le sachiez.\n\n"
                    "**La solution :** un seul dossier, `__MEDIATHEQUE_DIR__`, "
                    "avec trois sous-dossiers (`downloads`, `series`, `films`), "
                    "monté **identique** (`/data`) dans les compose de qBittorrent, "
                    "Sonarr et Radarr — chacun y accède avec le même chemin.\n\n"
                    "**Où il vit.** Si vous avez choisi de ranger les données des "
                    "applications sur un autre disque (écran de connexion), la "
                    "médiathèque y va aussi : c'est de loin le plus gros dossier "
                    "du serveur. Les trois sous-dossiers restent toujours "
                    "**ensemble** — un rangement sans copie n'existe qu'à "
                    "l'intérieur d'un même disque.\n\n"
                    "**À qui il appartient.** Au compte de votre connexion SSH "
                    "(`__USER__`) : vous pourrez y déposer ou trier des fichiers "
                    "vous-même, et les applications écrivent sous ce même compte. "
                    "Connecté en root, on prend le compte 1000 : ces applications "
                    "ne tournent jamais en root.\n\n"
                    "**Le réseau `arr`** est créé ici aussi : les quatre "
                    "applications vivent dans des stacks Docker séparées et "
                    "doivent pourtant se joindre par nom de conteneur pour "
                    "l'étape « Relier les applications entre elles » plus loin — "
                    "même rôle que le [réseau Docker](lexique:reseau-docker) "
                    "des familles du catalogue, en interne, sans passer par NPM."
                ),
                aide_echec=(
                    "Le dossier existe mais les conteneurs refusent d'y écrire ? "
                    "Vérifiez les droits (`ls -la __MEDIATHEQUE_DIR__`) : ils "
                    "doivent appartenir au même compte que le `PUID` du fichier "
                    "`.env` de chaque stack (celui de `__USER__`, ou 1000)."
                ),
                bilan=(
                    "Le dossier partagé et le réseau `arr` sont prêts. Les "
                    "quatre applications peuvent maintenant s'installer."
                ),
                check=_CHECK_DOSSIERS,
                commandes=(
                    Commande(
                        "sudo mkdir -p __MEDIATHEQUE_DIR__/downloads "
                        "__MEDIATHEQUE_DIR__/series "
                        "__MEDIATHEQUE_DIR__/films",
                        legende="Crée le dossier partagé et ses trois sous-dossiers.",
                    ),
                    Commande(
                        "sudo sh -c " + shlex.quote(
                            f"{_IDS_COMPTE}; "
                            'chown -R "$u:$g" __MEDIATHEQUE_DIR__'
                        ),
                        lisible=(
                            IDS_COMPTE_SSH_LISIBLE
                            + "# Donne la médiathèque et tout son contenu (-R) à ce compte\n"
                            'chown -R "$u:$g" __MEDIATHEQUE_DIR__'
                        ),
                        legende=(
                            "Donne le dossier à votre compte SSH (au compte 1000 si "
                            "vous êtes connecté en root) : les applications "
                            "écriront sous ce même compte."
                        ),
                    ),
                    Commande(
                        "docker network inspect arr >/dev/null 2>&1 "
                        "|| docker network create arr",
                        legende="Crée le réseau interne partagé « arr » s'il n'existe pas déjà (idempotent).",
                    ),
                ),
                # Même test que le check (15/11/2026) : le réseau compte autant
                # que le dossier, sinon les quatre composes échouent ensuite.
                verification=_CHECK_DOSSIERS,
            ),
            # ══ 2. Prowlarr ══════════════════════════════════════════════════
            Etape(
                etape_id="prowlarr",
                titre="Installer Prowlarr",
                requiert=("dockge", "dossiers_partages"),
                section="Installer les applications",
                essentiel=(
                    "On installe **Prowlarr**, qui centralise vos indexeurs (les sources où "
                    "chercher) : on les configure une fois ici, il les transmet ensuite à "
                    "Sonarr et Radarr."
                ),
                explication=(
                    "**À quoi ça sert ?** Sans Prowlarr, il faudrait déclarer "
                    "chaque indexeur séparément dans Sonarr **et** dans Radarr, "
                    "et refaire ce travail en double à chaque changement. "
                    "Prowlarr les garde à un seul endroit et les synchronise vers "
                    "les deux (étape « Relier les applications », plus loin).\n\n"
                    "**Aucun accès aux fichiers** : Prowlarr ne touche jamais aux "
                    "téléchargements eux-mêmes, il ne fait que chercher — son "
                    "compose n'a donc pas besoin du dossier partagé `mediatheque`, "
                    "seulement de son propre `./config`.\n\n"
                    + bloc_ouvrir_par_l_appli("prowlarr", 9696, "Prowlarr")
                ),
                aide_echec=(
                    "Page blanche à l'ouverture ? Le conteneur met quelques "
                    "secondes à démarrer : réessayez. Toujours rien ? Vérifiez "
                    "dans Dockge que le conteneur `prowlarr` est bien « running », "
                    "et que son compose publie toujours son port en `127.0.0.1:…` "
                    "(l'étape reste rouge si l'interface est ouverte au réseau)."
                ),
                bilan=(
                    "Prowlarr est en ligne ; ouvrez-le depuis l'application. "
                    "Ajoutez vos "
                    "indexeurs (onglet Indexers) — la suite se fait à l'étape "
                    "« Relier les applications entre elles »."
                ),
                check=stack_en_marche_confinee("prowlarr", "prowlarr", 9696),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/prowlarr/config",
                        legende="Crée le dossier dédié à la stack Prowlarr.",
                    ),
                    _ecrire_env_compte("prowlarr", "Prowlarr"),
                    _ecrire(
                        "__STACKS_DIR__/prowlarr/compose.yaml", _COMPOSE_PROWLARR,
                        legende="Écrit le compose.yaml de Prowlarr (port 9696 limité au serveur, réseau arr).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/prowlarr/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre Prowlarr.",
                    ),
                ),
                verification=_verif_http(9696),
            ),
            # ══ 3. qBittorrent ═══════════════════════════════════════════════
            Etape(
                etape_id="qbittorrent",
                titre="Installer qBittorrent",
                requiert=("dockge", "dossiers_partages"),
                section="Installer les applications",
                essentiel=(
                    "On installe **qBittorrent**, le client de téléchargement : il récupère "
                    "les fichiers que Sonarr et Radarr lui confient, en permanence, sur le "
                    "serveur plutôt que sur votre PC."
                ),
                explication=(
                    "**À quoi ça sert ?** Un client de téléchargement tournant en "
                    "permanence sur le serveur, jamais sur votre PC — Sonarr et "
                    "Radarr le pilotent directement (ajout, suivi, suppression) "
                    "une fois déclaré comme leur client de téléchargement (étape "
                    "suivante).\n\n"
                    "**Le dossier partagé `mediatheque`** est monté ici sur "
                    "`/data` : qBittorrent y dépose ses téléchargements dans "
                    "`downloads/`, le même dossier que Sonarr et Radarr "
                    "surveillent (voir l'étape « Préparer un dossier de médias "
                    "partagé » pour la raison).\n\n"
                    "**Sa configuration de départ** lui dit justement d'enregistrer "
                    "dans `/data/downloads/`. Sans elle, qBittorrent enregistrerait "
                    "dans un dossier qui n'existe que dans son conteneur : Sonarr "
                    "et Radarr ne verraient rien, et les fichiers disparaîtraient "
                    "à la première mise à jour. Elle n'est écrite que si "
                    "qBittorrent n'en a pas déjà une.\n\n"
                    "**Le port `6881`** (TCP **et** UDP) est le port d'échange "
                    "avec les autres pairs — sans lui, les téléchargements "
                    "restent possibles mais moins bons (peu de connexions "
                    "entrantes). Docker l'ouvre sur toutes les adresses du serveur "
                    "(les deux `ufw allow` ne font que **documenter** l'intention : "
                    "Docker passe au-dessus du pare-feu).\n\n"
                    "- **Serveur chez vous, derrière une box** : le port n'est "
                    "ouvert qu'à votre réseau local. Le rendre joignable depuis "
                    "Internet reste un choix séparé, une redirection sur votre "
                    "box, jamais automatique (qBittorrent ne la demande pas "
                    "lui-même : sa configuration de départ coupe l'UPnP).\n"
                    "- **Serveur loué (VPS) ou avec une adresse publique** : il n'y "
                    "a pas de box devant, le port est **directement joignable "
                    "depuis Internet** dès l'installation. C'est le but d'un port "
                    "d'échange, mais sachez-le.\n\n"
                    "**L'interface web (8080), elle, n'écoute que sur le "
                    "serveur** : c'est un outil d'administration.\n\n"
                    "Au premier lancement, un mot de "
                    "passe temporaire s'affiche dans les logs du conteneur "
                    "(Dockge > qbittorrent > Logs) au tout premier démarrage : "
                    "connectez-vous puis changez-le immédiatement (Tools > "
                    "Options > Web UI).\n\n"
                    + bloc_ouvrir_par_l_appli("qbittorrent", 8080, "qBittorrent")
                ),
                aide_echec=(
                    "Page blanche à l'ouverture ? Le conteneur met quelques "
                    "secondes à démarrer : réessayez. Pas de mot de passe visible "
                    "dans les logs ? Cherchez la ligne « temporary password » dans "
                    "les tout premiers logs du conteneur `qbittorrent`. Étape "
                    "rouge alors que tout tourne ? Vérifiez dans son compose que "
                    "l'interface est toujours publiée en `127.0.0.1:8080:8080`."
                ),
                bilan=(
                    "qBittorrent est en ligne ; ouvrez-le depuis l'application. "
                    "Changez le mot "
                    "de passe temporaire, puis passez à Sonarr et Radarr."
                ),
                check=stack_en_marche_confinee("qbittorrent", "qbittorrent", 8080),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/qbittorrent/config",
                        legende="Crée le dossier dédié à la stack qBittorrent.",
                    ),
                    _ecrire_env_compte("qbittorrent", "qBittorrent"),
                    _ecrire(
                        "__STACKS_DIR__/qbittorrent/compose.yaml", _COMPOSE_QBITTORRENT,
                        legende="Écrit le compose.yaml de qBittorrent (interface 8080 limitée au serveur, dossier partagé, réseau arr).",
                        ecraser=False,
                    ),
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/qbittorrent/config/qBittorrent",
                        legende="Crée le dossier de configuration de qBittorrent.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/qbittorrent/config/qBittorrent/qBittorrent.conf",
                        _CONF_QBITTORRENT,
                        legende=(
                            "Écrit la configuration de départ de qBittorrent : il "
                            "enregistrera dans le dossier partagé. Rien n'est "
                            "remplacé si qBittorrent a déjà sa configuration."
                        ),
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/qbittorrent/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre qBittorrent.",
                    ),
                    Commande(
                        "sudo ufw allow 6881/tcp comment 'qBittorrent P2P'",
                        legende="Déclare le port d'échange 6881 (TCP) au pare-feu ; Docker l'ouvre déjà, la box décide d'Internet.",
                    ),
                    Commande(
                        "sudo ufw allow 6881/udp comment 'qBittorrent P2P'",
                        legende="Même déclaration pour le port d'échange 6881 en UDP.",
                    ),
                ),
                verification=_verif_http(8080),
            ),
            # ══ 4. Sonarr ═════════════════════════════════════════════════════
            Etape(
                etape_id="sonarr",
                titre="Installer Sonarr",
                requiert=("dockge", "dossiers_partages"),
                section="Installer les applications",
                essentiel=(
                    "On installe **Sonarr**, qui suit vos séries : dès qu'un épisode attendu "
                    "apparaît chez un indexeur, il le fait télécharger par qBittorrent, puis "
                    "le range."
                ),
                explication=(
                    "**À quoi ça sert ?** Ajoutez une série une fois ; Sonarr "
                    "surveille les sorties, lance le téléchargement du bon "
                    "épisode dans la bonne qualité, puis le renomme et le range "
                    "dans `series/` — sans y repenser à chaque nouvel épisode.\n\n"
                    "**Le dossier partagé `mediatheque`** est monté sur `/data` : "
                    "c'est là que Sonarr rangera vos séries, dans `series/` — "
                    "un dossier à déclarer comme « dossier racine » dans Sonarr "
                    "à l'étape « Relier les applications entre elles ».\n\n"
                    + bloc_ouvrir_par_l_appli("sonarr", 8989, "Sonarr")
                ),
                aide_echec=(
                    "Page blanche à l'ouverture ? Le conteneur met quelques "
                    "secondes à démarrer : réessayez. Toujours rien ? Vérifiez "
                    "dans Dockge que le conteneur `sonarr` est bien « running », "
                    "et que son compose publie toujours son port en `127.0.0.1:…` "
                    "(l'étape reste rouge si l'interface est ouverte au réseau)."
                ),
                bilan=(
                    "Sonarr est en ligne ; ouvrez-le depuis l'application. Ne "
                    "cherchez pas "
                    "encore à ajouter une série : reliez d'abord Prowlarr et "
                    "qBittorrent à l'étape suivante."
                ),
                check=stack_en_marche_confinee("sonarr", "sonarr", 8989),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/sonarr/config",
                        legende="Crée le dossier dédié à la stack Sonarr.",
                    ),
                    _ecrire_env_compte("sonarr", "Sonarr"),
                    _ecrire(
                        "__STACKS_DIR__/sonarr/compose.yaml", _COMPOSE_SONARR,
                        legende="Écrit le compose.yaml de Sonarr (port 8989 limité au serveur, dossier partagé, réseau arr).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/sonarr/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre Sonarr.",
                    ),
                ),
                verification=_verif_http(8989),
            ),
            # ══ 5. Radarr ═════════════════════════════════════════════════════
            Etape(
                etape_id="radarr",
                titre="Installer Radarr",
                requiert=("dockge", "dossiers_partages"),
                section="Installer les applications",
                essentiel=(
                    "On installe **Radarr**, l'équivalent de Sonarr pour les films : vous "
                    "ajoutez un film, il le cherche, le fait télécharger et le range."
                ),
                explication=(
                    "**À quoi ça sert ?** Même principe que Sonarr, pour les "
                    "films plutôt que les séries : vous ajoutez un titre, Radarr "
                    "le surveille chez vos indexeurs (via Prowlarr), lance le "
                    "téléchargement (via qBittorrent), puis le range dans "
                    "`films/`.\n\n"
                    "**Le dossier partagé `mediatheque`** est monté sur `/data`, "
                    "exactement comme pour Sonarr — `films/` est le dossier "
                    "racine à déclarer dans Radarr à l'étape suivante.\n\n"
                    + bloc_ouvrir_par_l_appli("radarr", 7878, "Radarr")
                ),
                aide_echec=(
                    "Page blanche à l'ouverture ? Le conteneur met quelques "
                    "secondes à démarrer : réessayez. Toujours rien ? Vérifiez "
                    "dans Dockge que le conteneur `radarr` est bien « running », "
                    "et que son compose publie toujours son port en `127.0.0.1:…` "
                    "(l'étape reste rouge si l'interface est ouverte au réseau)."
                ),
                bilan=(
                    "Radarr est en ligne ; ouvrez-le depuis l'application. Passez "
                    "à l'étape "
                    "« Relier les applications entre elles » pour que les quatre "
                    "applications se parlent enfin."
                ),
                check=stack_en_marche_confinee("radarr", "radarr", 7878),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/radarr/config",
                        legende="Crée le dossier dédié à la stack Radarr.",
                    ),
                    _ecrire_env_compte("radarr", "Radarr"),
                    _ecrire(
                        "__STACKS_DIR__/radarr/compose.yaml", _COMPOSE_RADARR,
                        legende="Écrit le compose.yaml de Radarr (port 7878 limité au serveur, dossier partagé, réseau arr).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/radarr/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre Radarr.",
                    ),
                ),
                verification=_verif_http(7878),
            ),
            # ══ 5bis. Bazarr (facultative) ══════════════════════════════════
            Etape(
                etape_id="bazarr",
                titre="Installer Bazarr (sous-titres)",
                optionnelle=True,
                requiert=("dockge", "dossiers_partages"),
                section="Installer les applications",
                essentiel=(
                    "Facultatif : on installe **Bazarr**, qui cherche les sous-titres "
                    "de vos séries et films dans les langues choisies, et les dépose "
                    "à côté des vidéos. Jellyfin les affiche ensuite tout seul."
                ),
                explication=(
                    "**À quoi ça sert ?** Bazarr lit les bibliothèques de Sonarr et "
                    "de Radarr, cherche les sous-titres manquants (le français en "
                    "premier, par exemple) chez des fournisseurs comme "
                    "OpenSubtitles, et les range à côté de chaque vidéo. Il "
                    "rattrape aussi ceux qui sortent après la vidéo, et peut "
                    "remplacer un sous-titre mal synchronisé.\n\n"
                    "**Le dossier partagé `mediatheque`** est monté sur `/data`, "
                    "comme pour Sonarr et Radarr : Bazarr voit les vidéos au même "
                    "chemin qu'eux, donc aucune correspondance de chemins à "
                    "régler.\n\n"
                    "**Mot de passe à activer.** Bazarr démarre **sans** "
                    "identifiant. Son interface n'écoute que sur le serveur, mais "
                    "activez quand même une connexion par mot de passe dès la "
                    "première ouverture (Settings > General > Security, "
                    "Authentication = Forms).\n\n"
                    + bloc_ouvrir_par_l_appli("bazarr", 6767, "Bazarr")
                ),
                aide_echec=(
                    "Page blanche à l'ouverture ? Le conteneur met quelques "
                    "secondes à démarrer : réessayez. Toujours rien ? Vérifiez "
                    "dans Dockge que le conteneur `bazarr` est bien « running », "
                    "et que son compose publie toujours son port en `127.0.0.1:…` "
                    "(l'étape reste rouge si l'interface est ouverte au réseau)."
                ),
                bilan=(
                    "Bazarr est en ligne ; ouvrez-le depuis l'application et "
                    "activez son mot de passe. Il se relie à Sonarr et Radarr à "
                    "l'étape suivante."
                ),
                check=stack_en_marche_confinee("bazarr", "bazarr", 6767),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/bazarr/config",
                        legende="Crée le dossier dédié à la stack Bazarr.",
                    ),
                    _ecrire_env_compte("bazarr", "Bazarr"),
                    _ecrire(
                        "__STACKS_DIR__/bazarr/compose.yaml", _COMPOSE_BAZARR,
                        legende="Écrit le compose.yaml de Bazarr (port 6767 limité au serveur, dossier partagé, réseau arr).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/bazarr/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre Bazarr.",
                    ),
                ),
                verification=_verif_http(6767),
            ),
            # ══ 6. Relier les applications entre elles (manuelle) ═══════════
            Etape(
                etape_id="relier",
                titre="Relier les applications entre elles",
                sous_titre="Cinq réglages (six avec Bazarr), tous dans les interfaces web",
                type="manuelle",
                requiert=("prowlarr", "qbittorrent", "sonarr", "radarr"),
                section="Configurer",
                essentiel=(
                    "On relie les quatre applications entre elles : elles tournent, mais ne "
                    "se parlent pas encore. Tout se fait dans leurs interfaces web, rien à "
                    "taper ; chacune s'ouvre depuis l'application (Tableau de bord, clic "
                    "droit sur le conteneur)."
                ),
                explication=(
                    "**1. Des indexeurs dans Prowlarr.** "
                    "Prowlarr > Indexers > Add Indexer — ajoutez "
                    "ceux que vous utilisez.\n\n"
                    "**2. Prowlarr vers Sonarr et Radarr.** Dans Prowlarr, "
                    "Settings > Apps > Add Application : renseignez Sonarr "
                    "(`Prowlarr Server` = `http://prowlarr:9696`, `Sonarr Server` "
                    "= `http://sonarr:8989`) puis Radarr (`Radarr Server` = "
                    "`http://radarr:7878`) — la clé API de chacun se trouve dans "
                    "son propre Settings > General. Les trois se joignent par nom "
                    "de conteneur, sur le réseau `arr` créé plus haut. Une fois "
                    "ajoutés, Prowlarr synchronise ses indexeurs vers les deux "
                    "automatiquement.\n\n"
                    "**3. qBittorrent comme client de téléchargement.** Dans "
                    "Sonarr **et** Radarr, Settings > Download Clients > Add > "
                    "qBittorrent : `Host` = `qbittorrent`, `Port` = `8080`, "
                    "avec l'identifiant et le mot de passe changés à l'étape "
                    "« Installer qBittorrent ». Dans qBittorrent, vérifiez au "
                    "passage Tools > Options > Downloads : `Default Save Path` "
                    "doit valoir `/data/downloads/` (déjà réglé par l'installation ; "
                    "à corriger sur un qBittorrent installé autrement).\n\n"
                    "**4. Les dossiers racine.** Dans Sonarr, Settings > Media "
                    "Management > Root Folders > ajoutez `/data/series`. Dans "
                    "Radarr, `/data/films`. C'est là que chacun rangera ce qu'il "
                    "télécharge — le même dossier partagé que qBittorrent voit "
                    "sous `/data/downloads`, d'où le renommage instantané "
                    "expliqué à l'étape « Préparer un dossier de médias "
                    "partagé ».\n\n"
                    "**5. Bazarr, si vous l'avez installé.** Dans Bazarr, Settings "
                    "> Sonarr : `Address` = `sonarr`, `Port` = `8989`, avec la clé "
                    "API de Sonarr ; Settings > Radarr : `radarr`, `7878`, avec "
                    "celle de Radarr. Puis Settings > Languages : créez un profil "
                    "(par exemple Français, puis Anglais) et appliquez-le par "
                    "défaut aux séries et aux films. Enfin Settings > Providers : "
                    "ajoutez au moins un fournisseur (OpenSubtitles.com demande "
                    "un compte gratuit).\n\n"
                    "**6. Et Jellyfin dans tout ça ?** Installé depuis le catalogue, "
                    "il lit déjà cette même médiathèque, en lecture seule, sous "
                    "`/media` : déclarez simplement `/media/series` et "
                    "`/media/films` comme bibliothèques dans son interface. Sur "
                    "un Jellyfin plus ancien (son compose monte encore "
                    "`./media:/media`), cette étape ne touche **jamais** à son "
                    "compose — vous l'avez peut-être personnalisé : remplacez "
                    "vous-même cette ligne par "
                    "`__MEDIATHEQUE_DIR__:/media:ro` dans Dockge, puis "
                    "redémarrez-le."
                ),
                aide_echec=(
                    "Prowlarr n'arrive pas à joindre Sonarr/Radarr (ou "
                    "inversement) ? Vérifiez que les quatre conteneurs "
                    "apparaissent bien sur le réseau `arr` (`docker network "
                    "inspect arr`) — chaque compose doit contenir "
                    "`networks: [arr]`. La clé API refusée ? Recopiez-la depuis "
                    "Settings > General de l'application cible, elle change à "
                    "chaque réinstallation."
                ),
                bilan=(
                    "Les quatre applications se parlent : ajoutez une série dans "
                    "Sonarr ou un film dans Radarr pour voir la chaîne complète "
                    "se déclencher. Pensez à déclarer `__MEDIATHEQUE_DIR__` "
                    "dans vos sauvegardes si son contenu compte pour vous."
                ),
            ),
            # ══ 7. Surveiller avec Uptime Kuma (facultative) ════════════════
            Etape(
                etape_id="kuma",
                titre="Laisser Uptime Kuma surveiller ces applications",
                optionnelle=True,
                requiert=("dossiers_partages",),
                section="Configurer",
                essentiel=(
                    "Facultatif, si Uptime Kuma est installé : on le branche sur le "
                    "réseau `arr` pour qu'il puisse surveiller Prowlarr, qBittorrent, "
                    "Sonarr, Radarr (et Bazarr) par leur nom. Rien d'autre ne change."
                ),
                explication=(
                    "**Pourquoi Uptime Kuma ne les voit pas tout seul ?** Il rejoint "
                    "toutes les familles de réseaux (fichiers, médias…), mais ces "
                    "quatre applications vivent à part, sur leur réseau `arr`, et "
                    "leurs interfaces n'écoutent que sur le serveur. Sans ce "
                    "branchement, il ne peut les joindre d'aucune façon.\n\n"
                    "**Pourquoi pas simplement la famille « medias » ?** Jellyfin y "
                    "vit : il pourrait alors parler à qBittorrent. Ici, seul Uptime "
                    "Kuma entre dans le réseau `arr`, et seulement pour regarder.\n\n"
                    "**Ensuite :** relancez l'étape « Générer les moniteurs de base » "
                    "du parcours « Débuter un serveur avec Docker ». Elle crée une "
                    "surveillance pour chacune des quatre applications."
                ),
                aller_plus_loin=(
                    "**Un branchement à refaire après une mise à jour d'Uptime "
                    "Kuma.** Ce branchement tient tant que son conteneur existe, "
                    "redémarrages compris. Quand Uptime Kuma est recréé (nouvelle "
                    "version), il le perd : les quatre surveillances passent au "
                    "rouge, et « Tout vérifier » montre cette étape à refaire. "
                    "Pour qu'il soit permanent, ajoutez vous-même `arr` à la liste "
                    "des réseaux du compose d'Uptime Kuma (dans Dockge), en "
                    "réseau externe comme les autres."
                ),
                aide_echec=(
                    "Échec ? Vérifiez dans Dockge que le conteneur `uptime-kuma` "
                    "tourne, et que le réseau `arr` existe (étape « Préparer un "
                    "dossier de médias partagé »)."
                ),
                bilan=(
                    "Uptime Kuma est branché sur le réseau `arr`. Relancez « Générer "
                    "les moniteurs de base » pour qu'il surveille les quatre "
                    "applications."
                ),
                # Sans Uptime Kuma, l'étape n'a pas d'objet (« non concernée »).
                condition="docker inspect uptime-kuma >/dev/null 2>&1",
                check=_KUMA_SUR_ARR,
                commandes=(
                    Commande(
                        "docker network connect arr uptime-kuma",
                        legende="Branche Uptime Kuma sur le réseau « arr » (il garde ses autres réseaux).",
                    ),
                ),
                verification=_KUMA_SUR_ARR,
            ),
            # ══ 8. Médiathèque dans SFTPGo (facultative) ═════════════════════
            Etape(
                etape_id="sftpgo",
                titre="Ouvrir la médiathèque dans SFTPGo",
                sous_titre="Et déposer vos propres films et séries",
                optionnelle=True,
                sensible=True,
                requiert=("dossiers_partages",),
                section="Configurer",
                essentiel=(
                    "Facultatif, si SFTPGo est installé : depuis un navigateur ou un "
                    "client SFTP, vous pourrez **déposer vos propres films et "
                    "séries** dans un dossier `perso`, que Jellyfin affiche, et "
                    "récupérer tout le reste de la médiathèque. On ajoute deux lignes "
                    "au compose de SFTPGo, puis on le redémarre."
                ),
                explication=(
                    "**Ce qui change.** On crée le dossier `perso` (avec `films` et "
                    "`series`) dans la médiathèque, puis deux lignes sont ajoutées "
                    "au compose de SFTPGo, sous ses volumes :\n\n"
                    f"`{_LIGNE_SFTPGO_MEDIATHEQUE.strip()}`\n"
                    f"`{_LIGNE_SFTPGO_PERSO.strip()}`\n\n"
                    "- la **médiathèque entière, en lecture seule** : vous y "
                    "récupérez tout, mais rien ne peut y être effacé. Sonarr et "
                    "Radarr gèrent ces fichiers, et qBittorrent en partage encore "
                    "certains : en effacer un casserait la chaîne sans prévenir ;\n"
                    "- le dossier **`perso`, en écriture** : c'est là que vous "
                    "déposez vos propres films et séries. Sonarr et Radarr n'y "
                    "touchent jamais.\n\n"
                    "Une copie de l'ancien compose est gardée à côté "
                    "(`compose.yaml.avant-mediatheque`), puis SFTPGo redémarre "
                    "quelques secondes. Si vous aviez modifié son compose au point "
                    "que la ligne de repère (`./config:/var/lib/sftpgo`) n'y est "
                    "plus, rien n'est touché : ajoutez les lignes ci-dessus "
                    "vous-même dans Dockge.\n\n"
                    "**Ensuite, dans SFTPGo** (dans son interface d'administration) :\n\n"
                    "1. **Folders > Add**, deux fois : `mediatheque` avec le chemin "
                    "`/srv/mediatheque`, puis `perso` avec le chemin `/srv/perso`.\n"
                    "2. **Users**, pour chaque personne concernée : **Virtual "
                    "folders > Add**, `mediatheque` sous le chemin virtuel "
                    "`/mediatheque`, et `perso` sous `/mes-ajouts`.\n"
                    "3. Toujours dans ce compte, **Permissions** par dossier : "
                    "pour `/mediatheque`, seulement *list* et *download* (le "
                    "bouton d'envoi disparaît, au lieu d'une erreur) ; pour "
                    "`/mes-ajouts`, tout ce dont la personne a besoin.\n\n"
                    "**Enfin, dans Jellyfin**, ajoutez ces dossiers aux "
                    "bibliothèques existantes (Tableau de bord > Bibliothèques) : "
                    "`/media/perso/films` à celle des films, `/media/perso/series` "
                    "à celle des séries. Rangez chaque film dans son propre "
                    "dossier, « Titre (Année) », pour que Jellyfin le reconnaisse.\n\n"
                    + bloc_ouvrir_par_l_appli("sftpgo", 8082, "SFTPGo")
                ),
                aide_echec=(
                    "« Ligne de repère introuvable » ? Le compose de SFTPGo a été "
                    "modifié : ajoutez les lignes vous-même dans Dockge, sous "
                    "`volumes:`, puis redémarrez-le. Erreur à l'envoi d'un fichier "
                    "dans `/mediatheque` ? C'est voulu : déposez dans "
                    "`/mes-ajouts`. Pour revenir en arrière, remplacez "
                    "`compose.yaml` par `compose.yaml.avant-mediatheque` dans le "
                    "dossier de la stack SFTPGo."
                ),
                bilan=(
                    "SFTPGo voit la médiathèque (lecture seule) et le dossier `perso` "
                    "(écriture). Créez les deux dossiers virtuels dans SFTPGo, puis "
                    "ajoutez `/media/perso/films` et `/media/perso/series` aux "
                    "bibliothèques de Jellyfin."
                ),
                # Sans SFTPGo installé par l'application, l'étape n'a pas d'objet.
                condition="test -f __STACKS_DIR__/sftpgo/compose.yaml",
                check=_SFTPGO_VOIT_MEDIATHEQUE,
                commandes=(
                    Commande(
                        "sudo sh -c " + shlex.quote(_SCRIPT_PERSO),
                        lisible=(
                            "# Crée le dossier perso et ses deux sous-dossiers (-p : sans\n"
                            "# erreur s'ils existent déjà)\n"
                            "mkdir -p __MEDIATHEQUE_DIR__/perso/films __MEDIATHEQUE_DIR__/perso/series\n"
                            "# Les donne au compte 1000, celui de SFTPGo. Pas de -R : le contenu\n"
                            "# d'un dossier déjà rempli garde son propriétaire.\n"
                            "chown 1000:1000 __MEDIATHEQUE_DIR__/perso \\\n"
                            "    __MEDIATHEQUE_DIR__/perso/films __MEDIATHEQUE_DIR__/perso/series"
                        ),
                        legende=(
                            "Crée le dossier perso (films, séries) dans la médiathèque "
                            "et le donne au compte 1000, celui de SFTPGo."
                        ),
                    ),
                    Commande(
                        "sudo sh -c " + shlex.quote(_SCRIPT_SFTPGO_VOLUME),
                        lisible=(
                            "f=__STACKS_DIR__/sftpgo/compose.yaml\n"
                            "# Les deux dossiers y sont déjà ? Rien à faire.\n"
                            "if grep -q ':/srv/mediatheque' \"$f\" && grep -q ':/srv/perso' \"$f\"; then exit 0; fi\n"
                            "# La ligne de repère (le dossier config de SFTPGo) est introuvable :\n"
                            "# le compose a été modifié à la main, on s'arrête sans rien changer.\n"
                            f"if ! grep -qx '{_LIGNE_SFTPGO_REPERE}' \"$f\"; then exit 1; fi\n"
                            "# Copie de sécurité du compose, une seule fois\n"
                            '[ -e "$f.avant-mediatheque" ] || cp -p "$f" "$f.avant-mediatheque"\n'
                            "# Ajoute sous le repère chaque ligne qui manque (sed -i : modifie\n"
                            "# le fichier sur place) :\n"
                            f"#{_LIGNE_SFTPGO_PERSO[1:]}\n"
                            f"#{_LIGNE_SFTPGO_MEDIATHEQUE[1:]}   (:ro = lecture seule)"
                        ),
                        legende=(
                            "Ajoute à SFTPGo la médiathèque (lecture seule) et le "
                            "dossier perso (écriture), après une copie de sécurité "
                            "de son compose."
                        ),
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/sftpgo/compose.yaml up -d",
                        timeout=600,
                        legende="Redémarre SFTPGo avec ce nouveau dossier.",
                    ),
                ),
                verification=_SFTPGO_VOIT_MEDIATHEQUE,
            ),
            # ══ 9. Seerr : les demandes des proches (facultative) ════════════
            Etape(
                etape_id="seerr",
                titre="Installer Seerr (demandes de films et séries)",
                sous_titre="Vos proches demandent, vous validez",
                optionnelle=True,
                # Radarr et Sonarr : l'assistant de Seerr les demande (12/12/2026).
                # Jellyfin vient du catalogue : vérifié par la première commande.
                requiert=("dockge", "dossiers_partages", "radarr", "sonarr"),
                section="Laisser vos proches demander un film",
                essentiel=(
                    "Facultatif : on installe **Seerr**. Vos proches s'y connectent avec "
                    "**leur compte Jellyfin**, cherchent un film ou une série et le "
                    "demandent ; vous validez, et Seerr le transmet à Radarr ou Sonarr. "
                    "Quand c'est prêt, ils le voient dans Jellyfin.\n\n"
                    "**Avant de commencer** : il faut **Jellyfin** (catalogue), "
                    "**Radarr** et **Sonarr**, avec leurs dossiers racine déclarés "
                    "(étape « Relier les applications entre elles »). Sinon, "
                    "l'assistant de Seerr bloque à mi-chemin."
                ),
                explication=(
                    "**Pourquoi une adresse à part, et pas un bouton dans Jellyfin ?** "
                    "Jellyfin ne sait pas recevoir de demandes. Les extensions qui "
                    "l'ajoutent tournent **à l'intérieur** de Jellyfin, avec accès à "
                    "tous ses comptes : une extension jeune et peu suivie y est un "
                    "risque. Seerr est l'outil de référence pour ça, très utilisé, "
                    "dans son propre conteneur. Pour vos proches, ça reste simple :\n\n"
                    "- **pas de nouveau compte** : ils se connectent avec le même "
                    "identifiant et le même mot de passe que dans Jellyfin ;\n"
                    "- **une seule adresse à retenir** en plus, que vous pouvez "
                    "ajouter au menu de Jellyfin (voir « Pour aller plus loin ») ;\n"
                    "- **un suivi** : ils voient si leur demande est acceptée, en "
                    "cours ou disponible.\n\n"
                    "**Seerr, l'ancien Jellyseerr.** Jellyseerr et Overseerr ont "
                    "fusionné en 2026 sous le nom Seerr : c'est le même outil, "
                    "toujours maintenu. Les guides qui parlent de Jellyseerr "
                    "s'appliquent. **Vous aviez déjà Jellyseerr ?** L'étape refuse "
                    "d'en installer un second : mettez plutôt l'ancien à niveau "
                    "(voir « En cas d'échec »), vos demandes et comptes sont "
                    "repris automatiquement.\n\n"
                    "**Deux réseaux.** Seerr rejoint la famille `medias`, celle de "
                    "Jellyfin, pour y lire les comptes et la bibliothèque ; c'est "
                    "aussi par elle que le reverse proxy le publiera. Il rejoint "
                    "aussi le réseau `arr` pour transmettre les demandes à Radarr et "
                    "Sonarr. Jellyfin, lui, n'atteint toujours pas qBittorrent.\n\n"
                    "### 1. Le configurer, avant de le publier\n\n"
                    "**Ouvrez Seerr par le tunnel SSH (lien ci-dessous) et terminez "
                    "l'assistant tout de suite** : le premier compte qui le termine "
                    "devient administrateur. Ne le publiez qu'ensuite.\n\n"
                    "1. **Serveur multimédia** : choisissez Jellyfin. `Jellyfin URL` = "
                    "`jellyfin`, `Port` = `8096`, « Use SSL » décoché. `Email "
                    "Address` : une adresse à vous (elle sert aux notifications, "
                    "pas besoin qu'elle soit connue de Jellyfin). Puis **votre** "
                    "identifiant et mot de passe administrateur Jellyfin : ce compte "
                    "devient aussi l'administrateur de Seerr.\n"
                    "2. **Bibliothèques** : synchronisez-les, cochez Films et "
                    "Séries.\n"
                    "3. **Radarr** : `Hostname` = `radarr`, `Port` = `7878`, avec sa "
                    "clé API (Radarr > Settings > General). « Test », puis "
                    "choisissez le profil de qualité et le dossier `/data/films`. "
                    "Cochez « Default Server ».\n"
                    "4. **Sonarr** : `sonarr`, `8989`, sa clé API, le dossier "
                    "`/data/series`, « Default Server ».\n\n"
                    "### 2. Vos proches, et vous\n\n"
                    "- **Qui peut entrer** : Settings > Users, gardez « Enable "
                    "Jellyfin Sign-In » activé. Avec « Enable New Jellyfin Sign-In » "
                    "(activé d'origine), **tout** compte Jellyfin peut se connecter "
                    "dès sa première visite. Pour choisir qui entre, décochez-le et "
                    "importez seulement les comptes voulus (Users > Import Jellyfin "
                    "Users).\n"
                    "- **Vous validez** : par défaut, un compte peut demander, pas "
                    "approuver (Settings > Users > Default Permissions : laissez "
                    "« Auto-Approve » décoché). Les demandes attendent dans "
                    "**Requests**.\n"
                    "- **Être prévenu** : Settings > Notifications, choisissez un "
                    "canal (e-mail, Telegram, Discord, notification du navigateur…) "
                    "et cochez « Request Pending Approval ».\n\n"
                    "### 3. Le publier pour vos proches\n\n"
                    "Comme Jellyfin : un hôte proxy NPM (fiche [Publier un service "
                    "avec NPM](fiche:usage_npm)) ou une ressource Pangolin (fiche "
                    "[Publier un service avec Pangolin](fiche:usage_pangolin)), en "
                    "visant `seerr` sur le port `5055`. L'un ou l'autre, pas besoin "
                    "des deux. Sans publication, vos proches peuvent y accéder par "
                    "le [VPN](lexique:vpn) du parcours [**Accéder à ses "
                    "services**](fiche:acces_services).\n\n"
                    "- **Sans connexion supplémentaire devant** : pas de SSO "
                    "Pangolin sur cette ressource, pas d'Authelia sur cet hôte NPM. "
                    "Seerr ne laisse entrer que les comptes Jellyfin ; une "
                    "connexion de plus obligerait vos proches à avoir un second "
                    "compte.\n"
                    "- **Settings > General > Application URL** : l'adresse publique "
                    "de Seerr. Les liens de ses notifications y mèneront.\n"
                    "- **Settings > Jellyfin > External URL** : l'adresse publique "
                    "de **Jellyfin**. Sans elle, le bouton « Lire dans Jellyfin » "
                    "mène à `jellyfin:8096`, une adresse qui n'existe qu'à "
                    "l'intérieur du serveur.\n"
                    "- **Settings > Network > Enable Proxy Support** : à cocher "
                    "derrière NPM ou Pangolin, pour que Seerr voie la vraie adresse "
                    "de chaque visiteur au lieu de celle du reverse proxy.\n\n"
                    + bloc_ouvrir_par_l_appli("seerr", 5055, "Seerr")
                ),
                aller_plus_loin=(
                    "**Un lien « Demander un film » dans le menu de Jellyfin.** "
                    "L'interface web de Jellyfin lit un fichier `config.json` où "
                    "l'on peut ajouter des liens à son menu (`menuLinks`). Cela "
                    "demande de modifier le compose de Jellyfin, ce que cette page "
                    "ne fait jamais à votre place. À la main, dans Dockge :\n\n"
                    "1. copiez le fichier d'origine hors du conteneur : "
                    "`docker cp jellyfin:/jellyfin/jellyfin-web/config.json "
                    "__STACKS_DIR__/jellyfin/web-config.json` (le fichier doit "
                    "exister **avant** d'être monté, sinon Docker crée un dossier à "
                    "sa place) ;\n"
                    "2. dans ce fichier, ajoutez à `menuLinks` une entrée "
                    "`{\"name\": \"Demander un film\", \"icon\": \"add_circle\", "
                    "\"url\": \"https://…\"}` avec l'adresse publique de Seerr ;\n"
                    "3. dans le compose de Jellyfin, sous `volumes`, ajoutez "
                    "`- ./web-config.json:/jellyfin/jellyfin-web/config.json:ro`, "
                    "puis redéployez-le.\n\n"
                    "Le lien apparaît dans le menu du site web de Jellyfin (videz le "
                    "cache du navigateur s'il tarde). Les applications Jellyfin "
                    "pour téléphone ou télévision ne l'affichent pas toutes : "
                    "donnez aussi l'adresse à vos proches.\n\n"
                    "**Après une mise à jour de Jellyfin**, ce fichier copié reste "
                    "l'ancien : si l'interface se comporte bizarrement, recopiez-le "
                    "depuis la nouvelle version et remettez votre lien."
                ),
                aide_echec=(
                    "« Jellyfin introuvable » ? Installez-le d'abord depuis le "
                    "catalogue, puis relancez l'étape.\n\n"
                    "« Jellyseerr est déjà installé » ? Mettez-le à niveau au lieu "
                    "d'en installer un second : sauvegardez d'abord sa stack "
                    "(page Sauvegardes), puis, dans Dockge, remplacez son image par "
                    "`ghcr.io/seerr-team/seerr:latest`, ajoutez `init: true` sous "
                    "son nom de service, donnez son dossier de réglages au compte "
                    "1000 (`sudo chown -R 1000:1000` sur ce dossier) et "
                    "redéployez. Au premier démarrage, Seerr reprend lui-même "
                    "demandes, comptes et réglages.\n\n"
                    "Page blanche à l'ouverture ? Seerr met quelques secondes à "
                    "démarrer : réessayez. Le conteneur redémarre en boucle avec "
                    "une erreur d'écriture ? Son dossier `config` doit appartenir "
                    "au compte 1000 : relancez l'étape. Seerr ne trouve pas "
                    "`jellyfin`, `radarr` ou `sonarr` ? Vérifiez dans Dockge que ces "
                    "conteneurs tournent et qu'ils s'appellent bien ainsi (Jellyfin "
                    "s'installe depuis le catalogue). Étape rouge alors que tout tourne ? Son compose doit "
                    "toujours publier le port en `127.0.0.1:5055:5055`."
                ),
                bilan=(
                    "Seerr est en ligne. Ouvrez-le depuis l'application et "
                    "terminez son assistant **avant** de le publier : relié à "
                    "Jellyfin (`jellyfin:8096`), Radarr (`radarr:7878`, "
                    "`/data/films`) et Sonarr (`sonarr:8989`, `/data/series`). "
                    "Publiez-le ensuite en visant `seerr:5055`, sans connexion "
                    "supplémentaire devant, renseignez les adresses publiques "
                    "(Application URL, External URL de Jellyfin), puis donnez "
                    "l'adresse à vos proches."
                ),
                check=stack_en_marche_confinee("seerr", "seerr", 5055),
                commandes=(
                    Commande(
                        _GARDE_SEERR,
                        legende=(
                            "Vérifie, sans rien changer, que Jellyfin est installé et "
                            "qu'aucun ancien Jellyseerr n'est déjà en place."
                        ),
                    ),
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/seerr/config",
                        legende="Crée le dossier dédié à la stack Seerr.",
                    ),
                    Commande(
                        "sudo chown -R 1000:1000 __STACKS_DIR__/seerr/config",
                        legende=(
                            "Donne son dossier de réglages au compte 1000, celui sous "
                            "lequel Seerr tourne (jamais en root)."
                        ),
                    ),
                    Commande(
                        "docker network inspect medias >/dev/null 2>&1 "
                        "|| docker network create medias",
                        legende="Crée la famille de réseau « medias » si elle n'existe pas déjà (idempotent).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/seerr/compose.yaml", _COMPOSE_SEERR,
                        legende=(
                            "Écrit le compose.yaml de Seerr (port 5055 limité au "
                            "serveur, familles medias et arr)."
                        ),
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/seerr/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre Seerr.",
                    ),
                ),
                # 30 s : premier démarrage (migrations de la base), la doc
                # compte 20 s de démarrage.
                verification=_verif_http(5055, essais=30),
            ),
        ),
    )


# ── FAKE À ÉTAT ────────────────────────────────────────────────────────────
# Le check `docker ps … grep -qx dockge` de la première étape n'a pas besoin
# d'entrée ici : il retombe sur la fixture générique `fichier:docker_ps.txt`
# (core/fake_fixtures.py), qui liste déjà « dockge » — même mécanisme que le
# catalogue de logiciels (brique 26).
FAKE_ETAT = [
    (r"mkdir -p \S+/mediatheque/downloads", "dossiers_ok"),
    (r"docker network connect arr uptime-kuma", "kuma_arr_ok"),
    (r"prowlarr/compose\.yaml up -d", "prowlarr_ok"),
    (r"qbittorrent/compose\.yaml up -d", "qbittorrent_ok"),
    (r"sonarr/compose\.yaml up -d", "sonarr_ok"),
    (r"radarr/compose\.yaml up -d", "radarr_ok"),
    (r"bazarr/compose\.yaml up -d", "bazarr_ok"),
    (r"sftpgo/compose\.yaml up -d", "sftpgo_mediatheque_ok"),
    (r"seerr/compose\.yaml up -d", "seerr_ok"),
]

FAKE_CHECKS = [
    (r"test -d \S+/mediatheque/downloads", "dossiers_ok"),
    (r"test -f \S+/prowlarr/compose\.yaml", "prowlarr_ok"),
    (r"test -f \S+/qbittorrent/compose\.yaml", "qbittorrent_ok"),
    (r"test -f \S+/sonarr/compose\.yaml", "sonarr_ok"),
    (r"test -f \S+/radarr/compose\.yaml", "radarr_ok"),
    (r"test -f \S+/bazarr/compose\.yaml", "bazarr_ok"),
    (r"uptime-kuma 2>/dev/null \| grep -qx arr", "kuma_arr_ok"),
    (r"grep -cx -e /srv/mediatheque -e /srv/perso", "sftpgo_mediatheque_ok"),
    (r"test -f \S+/seerr/compose\.yaml", "seerr_ok"),
]
