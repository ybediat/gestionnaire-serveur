"""parcours/catalogue.py — parcours « Catalogue de logiciels » (brique 26).

Un **menu**, pas un chemin : contrairement au parcours 14 (Docker + applis), aucune
entrée n'est requise, aucune n'a de prérequis vis-à-vis d'une autre. On peut
n'en installer qu'une, ou aucune — le parcours reste vert dans tous les cas.

Ce fichier n'ajoute que du CONTENU (aucun mécanisme nouveau) : même patron que
`parcours/docker_apps.py` (check d'idempotence, `mkdir`, heredoc du compose,
`up -d`, `ufw allow`, images épinglées, `__ALEA__` partagé). Voir aussi
`parcours/usage_npm.py` pour les champs pédagogiques (`essentiel`,
`aller_plus_loin`, `aide_echec`, `bilan`) et les liens `[terme](lexique:terme)`.

────────────────────────────────────────────────────────────────────────────────
POURQUOI UNE ÉTAPE « dockge » ALORS QUE CE PARCOURS N'INSTALLE PAS DOCKGE
────────────────────────────────────────────────────────────────────────────────
Plusieurs entrées (pgAdmin, Adminer, Vaultwarden…) déploient une
stack et posent `requiert=("dockge",)`, comme le demande la brique. Mais le moteur
(`core/parcours.py`) résout `requiert` **uniquement parmi les étapes du même
fichier** — `DeroulementParcours` ne connaît que le `Parcours` qu'on lui donne,
jamais celui d'un autre parcours déjà déroulé. Si `requiert=("dockge",)` visait un
identifiant absent de CE fichier, la vérification `est_en_place(self._etats.get(r))`
recevrait toujours `None` : chaque entrée à base de conteneur resterait bloquée
« à faire » pour toujours, quoi qu'on fasse — la garantie « installer une seule
entrée n'en bloque aucune autre » (critère d'acceptation) serait rompue dès la
première tentative.

La première étape ci-dessous, `dockge`, referme ce trou : elle ne RÉINSTALLE rien
(Dockge est déjà posé par le parcours 14), elle se contente de VÉRIFIER sa
présence — même check que celui de `docker_apps.py` (`docker ps … grep -qx
dockge`), sans aucune commande d'action. C'est elle que les entrées à conteneur
référencent via `requiert=("dockge",)`, et c'est ce qui rend ce garde-fou
réellement fonctionnel plutôt que purement documentaire.

────────────────────────────────────────────────────────────────────────────────
AUTRES DÉCISIONS
────────────────────────────────────────────────────────────────────────────────
• **Commandes Docker pures : pas de `sudo`** (le groupe `docker` suffit ; c'est le
  cas où `dockge`, déjà installé, est supposé configuré). Ce qui écrit HORS Docker
  (`mkdir`, écriture d'un compose, `ufw`) garde `sudo` en tête.
• **Nom du conteneur Postgres codé en dur (`postgres`)**, comme `docker_apps.py`
  code en dur `dockge`/`glances`/`nextcloud` : aucun jeton `__PG_CONTAINER__`
  n'existe dans le moteur. L'explication de `pgstats` le dit et invite à l'adapter,
  comme le fait déjà `usage_npm.py` pour un numéro de port.
• **Images épinglées**, tags vérifiés sur Docker Hub début août 2026 (non testés
  sur un vrai serveur — à confirmer à la réalisation, comme le rappelle la 14).
• **DBeaver** (client de bureau, jamais installable) n'est mentionné que dans
  l'explication de `pgadmin`. **WireGuard** est retiré : une seule ligne de renvoi
  dans la description du parcours, pas d'étape.
• **Glances** (moniteur système) a été retiré du catalogue : il est déjà installé
  par le parcours 14 (« Docker + applis »), et le même logiciel ne doit pas avoir
  deux chemins d'installation qui divergent — même raison que WireGuard.
• **ddclient** (client DNS dynamique) a été déplacé vers la fiche `usage_box`
  (« accès depuis Internet »), qui possède déjà le sujet (étape « DNS dynamique et
  CGNAT ») : le DDNS est un maillon de la chaîne de publication, pas un logiciel de
  ce menu. Un renvoi le signale dans la description ci-dessous.
"""
from __future__ import annotations

from core.backup_sources import ArchiveSpec, BaseMariaSpec, BaseSpec, SourceSauvegarde
import shlex

from core.parcours import IDS_COMPTE_SSH, IDS_COMPTE_SSH_LISIBLE, bloc_ouvrir_par_l_appli, BlocAColler, Commande, Etape, Logiciel, Parcours, commande_ecrire_fichier_sudo, stack_en_marche

# ── Composes (affichés intégralement à l'utilisateur avant écriture) ────────
# Homepage reste volontairement non déployée tant que son domaine n'a pas été
# vérifié : HOMEPAGE_ALLOWED_HOSTS refuse les hôtes inconnus. Le catalogue écrit
# sa recette et ses deux fichiers de configuration ; l'utilisateur adapte au
# besoin le domaine puis clique sur Deploy dans Dockge.
_COMPOSE_HOMEPAGE = """\
services:
  homepage:
    image: ghcr.io/gethomepage/homepage:v2
    container_name: homepage
    restart: unless-stopped
    volumes:
      - ./config:/app/config
    environment:
      - HOMEPAGE_ALLOWED_HOSTS=accueil.__DOMAINE__
    networks:
      - web

networks:
  web:
    external: true
"""

_SERVICES_HOMEPAGE = """\
# Documentation : https://gethomepage.dev/configs/services/
# Pour activer un service, décommentez sa catégorie et ses lignes, puis adaptez son adresse.
# - Administration:
#     - Dockge:
#         href: https://dockge.__DOMAINE__
#         description: Gérer les applications Docker
#     - Nginx Proxy Manager:
#         href: https://proxy.__DOMAINE__
#         description: Publier les services web
# - Supervision:
#     - Glances:
#         href: https://glances.__DOMAINE__
#         description: Suivre les ressources du serveur
#     - Uptime Kuma:
#         href: https://kuma.__DOMAINE__
#         description: Surveiller la disponibilité des services
# - Fichiers:
#     - SFTPGo:
#         href: https://fichiers.__DOMAINE__
#         description: Accéder aux fichiers du serveur
# - Communication:
#     - listmonk:
#         href: https://listmonk.__DOMAINE__
#         description: Gérer les listes de diffusion
"""

_SETTINGS_HOMEPAGE = """\
# Documentation : https://gethomepage.dev/configs/settings/
title: Ma page d'accueil
description: "Un annuaire de services ; leur sécurité reste gérée ailleurs."
theme: dark # ou light
language: fr
quicklaunch:
  searchDescriptions: true
  hideInternetSearch: true
  showSearchSuggestions: true
  hideVisitURL: true
  provider: brave
disableIndexing: true
"""

_COMPOSE_PGADMIN = """\
services:
  pgadmin:
    image: dpage/pgadmin4:9
    container_name: pgadmin
    restart: unless-stopped
    ports:
      - 127.0.0.1:5050:80
    volumes:
      - ./data:/var/lib/pgadmin
    environment:
      - PGADMIN_DEFAULT_EMAIL=admin@exemple.local
      - PGADMIN_DEFAULT_PASSWORD=__ALEA__
"""

_COMPOSE_ADMINER = """\
services:
  adminer:
    image: adminer:6
    container_name: adminer
    restart: unless-stopped
    ports:
      - 127.0.0.1:8081:8080
"""

# Serveur SFTP (atmoz/sftp) : dépôt de fichiers par SSH, pour l'onglet FTP / SFTP de la page « Stockage »
# de cette appli ou n'importe quel client (FileZilla, WinSCP). Port 2222 : le 22
# est celui du SSH du serveur. Pas de tag versionné disponible : seuls `alpine`
# et `debian` sont maintenus sur Docker Hub (vérifié le 01/10/2026), les tags
# datés sont archivés depuis 2018. On suit donc `alpine` (le plus petit).
# Les clés d'hôte sont montées depuis le dossier de la stack : sans cela le
# conteneur en fabriquerait de nouvelles à chaque recréation, et tous les
# clients verraient une alerte « clé d'hôte changée ».
# Le mot de passe est dans users.conf (monté en lecture seule, chmod 600), pas
# dans `command:` — un argument se lirait dans `docker inspect`.
_COMPOSE_SFTP = """\
services:
  sftp:
    image: atmoz/sftp:alpine
    container_name: sftp
    restart: unless-stopped
    ports:
      - 2222:22
    volumes:
      - ./users.conf:/etc/sftp/users.conf:ro
      - __SFTP_DATA_DIR__:/home/fichiers/upload
      - ./ssh_host_ed25519_key:/etc/ssh/ssh_host_ed25519_key
      - ./ssh_host_rsa_key:/etc/ssh/ssh_host_rsa_key
"""

_USERS_SFTP = """\
fichiers:__ALEA__:1001
"""

_CLES_HOTE_SFTP = (
    "sudo sh -c 'cd __STACKS_DIR__/sftp "
    "&& { test -f ssh_host_ed25519_key || ssh-keygen -q -t ed25519 -N \"\" -f ssh_host_ed25519_key; } "
    "&& { test -f ssh_host_rsa_key || ssh-keygen -q -t rsa -b 3072 -N \"\" -f ssh_host_rsa_key; }'"
)

# AdGuard Home : résolveur DNS local + filtre anti-pub / anti-pisteurs pour tout
# le réseau. Les ports sont liés à l'IP LAN du serveur (`__HOST_LAN__`), PAS à
# `0.0.0.0` : `systemd-resolved` n'occupe que `127.0.0.53:53`, jamais l'adresse
# du serveur — ce simple préfixe évite le conflit de port 53 sans toucher à la
# configuration DNS de l'hôte (ni IP virtuelle, ni édition de resolved.conf).
# Port 3000 : assistant d'installation, puis console d'administration (on la
# garde sur 3000, le 80 étant déjà pris par NPM). Elle n'écoute que sur
# 127.0.0.1 (12/10/2026) : console d'admin, ouverte par le tunnel SSH de l'appli ;
# seul le DNS (53) est un service, publié sur l'IP LAN. Image épinglée — tag vérifié
# sur Docker Hub, NON testé sur un vrai serveur, à confirmer à la réalisation
# comme les autres entrées de ce catalogue.
_COMPOSE_ADGUARD = """\
services:
  adguardhome:
    image: adguard/adguardhome:v1.0.3
    container_name: adguardhome
    restart: unless-stopped
    ports:
      - __HOST_LAN__:53:53/tcp
      - __HOST_LAN__:53:53/udp
      - 127.0.0.1:3000:3000/tcp
    volumes:
      - ./work:/opt/adguardhome/work
      - ./conf:/opt/adguardhome/conf
"""

# Nextcloud 35 (ligne « production » du registre au 31/12/2026) accepte
# officiellement MariaDB 10.11 / 11.4 / 11.8 / 12.3 (exigences système de sa
# documentation) : sa base passe donc en 12 (12.3, longue durée), comme les
# autres. La 13 n'est PAS dans cette liste : ne pas monter plus haut sans
# relire ces exigences.
_COMPOSE_NEXTCLOUD = """\
services:
  nextcloud:
    image: nextcloud:35-apache
    container_name: nextcloud
    restart: unless-stopped
    environment:
      MYSQL_HOST: db
      MYSQL_DATABASE: ${MYSQL_DATABASE}
      MYSQL_USER: ${MYSQL_USER}
      MYSQL_PASSWORD: ${MYSQL_PASSWORD}
      REDIS_HOST: redis
      # Nextcloud est servi derrière NPM, en HTTPS : sans ces deux lignes il
      # fabrique des liens en http:// (les clients de synchronisation échouent
      # à la connexion). 172.16.0.0/12 couvre les réseaux Docker, d'où parle NPM.
      OVERWRITEPROTOCOL: https
      TRUSTED_PROXIES: 172.16.0.0/12
    volumes:
      - __NEXTCLOUD_DATA_DIR__:/var/www/html
    depends_on:
      - db
      - redis
    networks:
      - default
      - fichiers

  db:
    image: mariadb:12
    container_name: nextcloud-db
    restart: unless-stopped
    environment:
      MYSQL_DATABASE: ${MYSQL_DATABASE}
      MYSQL_USER: ${MYSQL_USER}
      MYSQL_PASSWORD: ${MYSQL_PASSWORD}
      MYSQL_ROOT_PASSWORD: ${MYSQL_ROOT_PASSWORD}
      # Le jour où l'image passe à une version majeure suivante, la base est
      # mise à niveau toute seule au démarrage (après une copie de ses tables
      # système) au lieu de tourner avec des tables d'une autre version.
      MARIADB_AUTO_UPGRADE: "1"
    volumes:
      - ./db:/var/lib/mysql

  redis:
    image: redis:8-alpine
    container_name: nextcloud-redis
    restart: unless-stopped
    volumes:
      - ./redis:/data

networks:
  default:
    name: nextcloud_network
  fichiers:
    external: true
"""

_ENV_NEXTCLOUD = """\
MYSQL_DATABASE=nextcloud
MYSQL_USER=nextcloud
MYSQL_PASSWORD=__ALEA__
MYSQL_ROOT_PASSWORD=__ALEA_2__
"""

# OpenCloud : un SEUL conteneur (pas de base externe), qui s'auto-initialise
# (`opencloud init` génère ses secrets dans le volume config, puis `|| true`
# ignore l'erreur aux lancements suivants). Bâti sur HTTPS + OpenID Connect :
# `OC_URL` doit être le domaine RÉEL par lequel on y accède. Le domaine racine
# saisi sur l'écran de connexion est injecté via `__DOMAINE__`, et
# `PROXY_TLS=false` car c'est NPM qui termine le TLS.
# `init` pose une question interactive (« certificate checking disabled ? ») —
# sans terminal attaché (docker compose up -d), elle ne peut jamais être
# répondue et le conteneur boucle en redémarrage. `--insecure false` répond au
# flag directement et court-circuite le prompt (constaté le 18/08/2026).
# `extra_hosts` : le conteneur vérifie lui-même ses jetons OIDC en rappelant
# OC_URL (`/.well-known/openid-configuration`) — un aller-retour par la box qui
# échoue si elle ne gère pas le hairpin NAT (« context deadline exceeded »,
# constaté le 18/08/2026). `host-gateway` est un mot-clé Docker (pas une vraie
# adresse) que le démon résout lui-même, côté serveur, vers l'IP par laquelle
# le conteneur joint son hôte — PAS l'adresse utilisée pour la connexion SSH de
# cette appli (celle-ci change selon qu'on est sur le LAN ou à distance, ce qui
# rendrait un __HOST__ figé au moment de l'installation faux la moitié du
# temps). L'appel reste ainsi local à la machine, sans jamais quitter la box,
# quel que soit l'endroit d'où l'admin se connecte.
# Tag `7` gardé (31/12/2026, vérifié par Yannis) : la 7.2.x (7.2.7) est la
# dernière version stable d'OpenCloud ; la 9 est une version « rolling ».
_COMPOSE_OPENCLOUD = """\
services:
  opencloud:
    image: opencloudeu/opencloud:7
    container_name: opencloud
    restart: unless-stopped
    entrypoint: ["/bin/sh", "-c", "opencloud init --insecure false || true; opencloud server"]
    environment:
      - OC_URL=https://opencloud.__DOMAINE__
      - PROXY_TLS=false
      - IDM_CREATE_DEMO_USERS=false
      - IDM_ADMIN_PASSWORD=__ALEA__
    extra_hosts:
      - "opencloud.__DOMAINE__:host-gateway"
    volumes:
      - ./config:/etc/opencloud
      - __OPENCLOUD_DATA_DIR__:/var/lib/opencloud
    networks:
      - fichiers

networks:
  fichiers:
    external: true
"""

# Radicale : serveur CalDAV/CardDAV « nu », sans authentification propre — c'est
# OpenCloud qui joue le rôle de proxy authentifiant devant lui (recette du
# 21/08/2026, traduite de https://docs.opencloud.eu/docs/admin/configuration/
# radicale-integration, dont le déploiement de référence empile plusieurs
# fichiers compose — incompatible avec le compose unique de ce catalogue). Le
# conteneur ne publie aucun port : seul OpenCloud lui parle, en interne sur le
# famille de réseau `fichiers`, à l'adresse `radicale:5232`. Image épinglée (tag vérifié sur
# Docker Hub le 21/08/2026, non testé sur un vrai serveur).
_COMPOSE_RADICALE = """\
services:
  radicale:
    image: opencloudeu/radicale:v3.9.3
    container_name: radicale
    restart: unless-stopped
    user: "1000:1000"
    volumes:
      - ./config:/etc/radicale/config
      - ./data:/var/lib/radicale
    networks:
      - fichiers

networks:
  fichiers:
    external: true
"""

# `auth type = http_x_remote_user` : Radicale fait confiance à l'en-tête
# `X-Remote-User` posé par OpenCloud (le proxy amont) plutôt que de vérifier un
# mot de passe lui-même — cohérent avec l'absence totale de port publié
# ci-dessus. `web type = none` désactive son interface web propre : elle
# contournerait l'authentification d'OpenCloud si elle était exposée.
_RADICALE_CONFIG = """\
[auth]
type = http_x_remote_user

[storage]
type = multifilesystem

[web]
type = none
"""

# Déposé APRÈS coup dans le dossier de configuration d'OpenCloud (`./config`,
# déjà monté sur `/etc/opencloud` par le compose de l'étape précédente) —
# JAMAIS dans le compose lui-même, qui porte le domaine déjà personnalisé par
# l'utilisateur. Un redémarrage du conteneur (pas un `up -d`, le compose ne
# change pas) suffit à le relire : ces quatre routes ajoutent `/caldav` et
# `/carddav` (+ leurs `.well-known` de découverte) au proxy interne d'OpenCloud,
# vers Radicale.
_PROXY_YAML_OPENCLOUD = """\
additional_policies:
  - name: default
    routes:
      - endpoint: /caldav/
        backend: http://radicale:5232
        remote_user_header: X-Remote-User
        skip_x_access_token: true
        additional_headers:
          - X-Script-Name: /caldav
      - endpoint: /.well-known/caldav
        backend: http://radicale:5232
        remote_user_header: X-Remote-User
        skip_x_access_token: true
        additional_headers:
          - X-Script-Name: /caldav
      - endpoint: /carddav/
        backend: http://radicale:5232
        remote_user_header: X-Remote-User
        skip_x_access_token: true
        additional_headers:
          - X-Script-Name: /carddav
      - endpoint: /.well-known/carddav
        backend: http://radicale:5232
        remote_user_header: X-Remote-User
        skip_x_access_token: true
        additional_headers:
          - X-Script-Name: /carddav
"""

# Deux conteneurs (comme Nextcloud) : l'application PHP `wordpress` et sa base
# `db` (MariaDB, comme Nextcloud — l'exemple officiel WordPress utilise MySQL,
# mais MariaDB en est un remplacement direct compatible), le mot de passe
# vivant dans un `.env` séparé. Derrière NPM : seul `wordpress` rejoint le
# réseau de sa famille, la base reste interne. Réseau `default` nommé pour éviter
# toute collision avec le nom de la stack. Images et variables d'environnement
# vérifiées sur Docker Hub le 21/08/2026 (non testé sur un vrai serveur).
_COMPOSE_WORDPRESS = """\
services:
  wordpress:
    image: wordpress:7-apache
    container_name: wordpress
    restart: unless-stopped
    environment:
      WORDPRESS_DB_HOST: db
      WORDPRESS_DB_NAME: ${MYSQL_DATABASE}
      WORDPRESS_DB_USER: ${MYSQL_USER}
      WORDPRESS_DB_PASSWORD: ${MYSQL_PASSWORD}
    volumes:
      - ./data:/var/www/html
      - ./uploads.ini:/usr/local/etc/php/conf.d/uploads.ini:ro
    depends_on:
      - db
    networks:
      - default
      - web

  db:
    image: mariadb:12
    container_name: wordpress-db
    restart: unless-stopped
    environment:
      MYSQL_DATABASE: ${MYSQL_DATABASE}
      MYSQL_USER: ${MYSQL_USER}
      MYSQL_PASSWORD: ${MYSQL_PASSWORD}
      MYSQL_ROOT_PASSWORD: ${MYSQL_ROOT_PASSWORD}
      # Mise à niveau automatique de la base quand l'image change de version
      # majeure (voir la base de Nextcloud, plus haut).
      MARIADB_AUTO_UPGRADE: "1"
    volumes:
      - ./db:/var/lib/mysql

networks:
  default:
    name: wordpress_network
  web:
    external: true
"""

_ENV_WORDPRESS = """\
MYSQL_DATABASE=wordpress
MYSQL_USER=wordpress
MYSQL_PASSWORD=__ALEA__
MYSQL_ROOT_PASSWORD=__ALEA_2__
"""

# PHP limite les envois à 2 Mo par défaut : la médiathèque de WordPress refuse
# alors la moindre photo de téléphone, avec un message qui ne dit pas quoi faire.
# Le fichier est monté en lecture seule dans `conf.d` (l'image officielle est
# basée sur `php:apache`, qui lit tout ce qui s'y trouve) et il est ÉCRIT AVANT
# le `up -d` : sans ça, Docker créerait un dossier à sa place.
#
# 128 Mo est un compromis assumé — de quoi publier photos et documents, et même
# une vidéo courte, sans pour autant laisser une extension mal réglée saturer le
# disque en une requête. `post_max_size` doit rester ≥ `upload_max_filesize`
# (PHP applique la plus petite des deux), et `memory_limit` au-dessus des deux.
_UPLOADS_INI_WORDPRESS = """\
; Limites d'envoi de PHP pour WordPress.
; Modifiable depuis l'appli : Console > « Éditer un fichier... », puis
; redémarrer la stack dans Dockge pour que PHP relise ce fichier.
file_uploads = On
upload_max_filesize = 128M
post_max_size = 128M
memory_limit = 256M
max_execution_time = 300
max_input_time = 300
"""

# Derrière NPM : pas de port publié, le conteneur rejoint sa famille de réseau
# (créée au début du parcours Docker) et sert en HTTP interne sur le
# port 80. C'est NPM qui termine le TLS et route vers `vaultwarden:80`.
_COMPOSE_VAULTWARDEN = """\
services:
  vaultwarden:
    image: vaultwarden/server:latest-alpine
    container_name: vaultwarden
    restart: unless-stopped
    volumes:
      - ./data:/data
    environment:
      - ADMIN_TOKEN=__ALEA__
    networks:
      - coffre

networks:
  coffre:
    external: true
"""


# Derrière NPM : pas de port publié, on route vers `jellyfin:8096`.
# Médias (15/11/2026) : la médiathèque partagée du parcours *arr, la même que
# celle où Sonarr/Radarr rangent séries et films, plutôt qu'un `./media` à part
# — ce qu'ils téléchargent apparaît sans recopie. En LECTURE SEULE : Jellyfin
# n'a pas à modifier ni supprimer les fichiers que Sonarr/Radarr gèrent.
# Tag (02/12/2026) : `12`, majeur flottant (suit 12.x, aujourd'hui 12.4 publiée
# le 26/10/2026). L'ancien `10` ne recevait plus rien depuis la sortie de la 12.
# Un compose déjà installé n'est jamais réécrit (`ecraser=False`) : passer un
# Jellyfin existant de 10 à 12 reste un geste manuel (migration sans retour).
_COMPOSE_JELLYFIN = """\
services:
  jellyfin:
    image: jellyfin/jellyfin:12
    container_name: jellyfin
    restart: unless-stopped
    volumes:
      - ./config:/config
      - ./cache:/cache
      - __MEDIATHEQUE_DIR__:/media:ro
    networks:
      - medias

networks:
  medias:
    external: true
"""


# ── Jellyfin : accélération matérielle (02/12/2026) ─────────────────────────
# Trois cas, décidés SUR le serveur :
#   • puce Intel ou AMD derrière /dev/dri/renderD128 → étape `jellyfin_gpu` :
#     on donne la puce au conteneur (compose), on demande à la puce ce qu'elle
#     sait faire (vainfo, fourni avec jellyfin-ffmpeg DANS l'image), et on écrit
#     les réglages de transcodage qui en découlent dans encoding.xml ;
#   • carte NVIDIA → étape `jellyfin_nvidia` : expliquée, pas automatisée
#     (pilote propriétaire + NVIDIA Container Toolkit sur l'hôte) ;
#   • aucune puce graphique → les deux étapes sont « non concernées », le
#     compose reste tel quel.
# Le compose de l'étape `jellyfin` n'est PAS modifié : il reste valable sans
# puce graphique (un `devices: /dev/dri` absent du serveur empêcherait le
# conteneur de démarrer). L'ajout se fait après coup, seulement s'il a un sens.

# Condition SANS sudo (sysfs est lisible par tous) : un nœud de rendu existe ET
# sa puce est Intel (0x8086) ou AMD (0x1002). NVIDIA (0x10de) a son étape.
# Tous les nœuds sont passés en revue, pas seulement renderD128 (relecture du
# 02/12/2026) : avec une carte NVIDIA ou AMD en plus, la puce Intel peut être
# renderD129. Enrobée dans un `sh -c` pour la même raison que la suivante.
_CONDITION_GPU_INTEL_AMD = "sh -c " + shlex.quote(
    'for p in /sys/class/drm/renderD*; do '
    'test -c "/dev/dri/${p##*/}" && '
    "grep -qxE '0x(8086|1002)' \"$p/device/vendor\" 2>/dev/null && exit 0; "
    'done; exit 1'
)

# Début commun des scripts de l'étape Intel/AMD : trouve le nœud de rendu de
# la puce (même règle que la condition) et le range dans `$noeud`. `drm` est
# une variable pour que les tests puissent pointer vers un faux sysfs.
_TROUVER_PUCE = r"""# Le nœud de rendu de la puce Intel ou AMD (renderD128 en général,
# renderD129 si une autre carte graphique passe avant elle).
drm=/sys/class/drm
noeud=""
for p in "$drm"/renderD*; do
  if grep -qxE '0x(8086|1002)' "$p/device/vendor" 2>/dev/null; then
    noeud=/dev/dri/${p##*/}
    break
  fi
done
if [ -z "$noeud" ]; then
  echo "Aucune puce graphique Intel ou AMD trouvée sur ce serveur." >&2
  exit 1
fi
"""

# Condition SANS sudo : une carte NVIDIA est branchée (classe PCI 0x03xxxx =
# contrôleur d'affichage), qu'un pilote soit installé ou non. Enrobée dans un
# `sh -c` : le `exit` ne doit pas fermer autre chose que ce petit script.
_CONDITION_GPU_NVIDIA = "sh -c " + shlex.quote(
    'for d in /sys/bus/pci/devices/*; do '
    'grep -qx 0x10de "$d/vendor" 2>/dev/null && '
    'grep -q "^0x03" "$d/class" 2>/dev/null && exit 0; '
    'done; exit 1'
)

# Check de l'étape Intel/AMD : la puce est dans le compose ET Jellyfin est
# réglé sur QSV ou VA-API. Le fichier de réglages est lu CÔTÉ HÔTE avec sudo
# (il appartient à root), comme `stack_en_marche` (relecture du 02/12/2026) :
# lu par `docker exec`, un Jellyfin simplement arrêté remettait l'étape « à
# faire », et la relancer réécrivait des réglages changés à la main depuis.
_CHECK_GPU_JELLYFIN = (
    "grep -q /dev/dri __STACKS_DIR__/jellyfin/compose.yaml && "
    "sudo grep -qE "
    "'<HardwareAccelerationType>(qsv|vaapi)</HardwareAccelerationType>' "
    "__STACKS_DIR__/jellyfin/config/config/encoding.xml"
)

# Script 1 : donner la puce au conteneur. Écrit en clair et commenté : il est
# exécuté tel quel (`sudo sh -c`) ET montré tel quel (`lisible`). Pas de
# heredoc : `sudo -S` occupe l'entrée standard.
_SCRIPT_GPU_COMPOSE = _TROUVER_PUCE + r"""
# Le compose de Jellyfin, écrit à son installation.
f=__STACKS_DIR__/jellyfin/compose.yaml
# Déjà fait (étape relancée) : on ne touche à rien.
if grep -q /dev/dri "$f"; then exit 0; fi
# Compose modifié à la main avec ses propres devices ou group_add :
# pas de fusion à l'aveugle, l'ajout se fait alors à la main.
if grep -qE '^    (devices|group_add):' "$f"; then
  echo "Le compose de Jellyfin a déjà une rubrique devices ou group_add : ajoutez /dev/dri à la main." >&2
  exit 1
fi
# Le repère où insérer les lignes : container_name du service.
if ! grep -qx '    container_name: jellyfin' "$f"; then
  echo "Ligne « container_name: jellyfin » introuvable : ajoutez /dev/dri à la main." >&2
  exit 1
fi
# Le numéro du groupe « render », celui qui a le droit d'utiliser la puce
# (lu sur CE serveur : il change d'une installation à l'autre).
# Sans groupe render (systèmes anciens) : le groupe du fichier de la puce.
gid=$(getent group render | cut -d: -f3)
if [ -z "$gid" ]; then gid=$(stat -c %g "$noeud"); fi
# Copie de sécurité, puis le même compose avec quatre lignes en plus.
cp -p "$f" "$f.avant-gpu"
awk -v gid="$gid" '{ print }
  $0 == "    container_name: jellyfin" {
    print "    devices:"
    print "      - /dev/dri:/dev/dri"
    print "    group_add:"
    print "      - \"" gid "\""
  }' "$f.avant-gpu" > "$f"
echo "Puce graphique ajoutée au compose (groupe render : $gid)."
"""

# Script 2 : régler le transcodage d'après ce que la puce annonce. Mêmes
# règles que le script 1 (exécuté et montré tel quel, sans heredoc).
#
# Règles de prudence (une option n'est activée que si elle est SÛRE) :
#   • QSV pour un Intel à pilote iHD (Broadwell et plus récent, dont les
#     HD 530 de 6e génération), VA-API pour un Intel à pilote i965 ou un AMD ;
#   • codecs décodés = ceux que vainfo annonce en décodage (VLD), pas plus ;
#   • encodeur basse consommation (EncSliceLP) : seulement s'il est le SEUL
#     encodeur annoncé pour ce format — ailleurs il dépend d'un micrologiciel
#     (HuC) souvent absent, et l'encodage échoue ;
#   • HEVC en sortie : si la puce sait l'encoder ;
#   • tone mapping (vidéos HDR) : seulement si la puce décode le HEVC 10 bits
#     ET si OpenCL répond vraiment dans le conteneur (essai réel). Le tone
#     mapping « VPP » d'Intel n'est pas touché : il dépend de la génération.
# Seuls ces éléments d'encoding.xml sont réécrits ; le reste du fichier (dossier
# de transcodage, qualité…) est gardé, et une copie est faite la première fois.
_SCRIPT_GPU_REGLAGES = _TROUVER_PUCE + r"""
# Où Jellyfin range ses réglages (créé à son premier démarrage).
d=__STACKS_DIR__/jellyfin/config/config
f=$d/encoding.xml
if [ ! -d "$d" ]; then
  echo "Dossier de réglages de Jellyfin introuvable : démarrez Jellyfin une première fois." >&2
  exit 1
fi

# 1. Ce que la puce sait faire, vu depuis le conteneur (vainfo, fourni avec Jellyfin).
v=$(docker exec jellyfin /usr/lib/jellyfin-ffmpeg/vainfo --display drm --device "$noeud" 2>&1) || {
  echo "La puce graphique ne répond pas depuis le conteneur Jellyfin." >&2
  exit 1
}
# a PROFILS MODE : vrai si vainfo annonce l'un de ces profils dans ce mode
# (VLD = décodage, EncSlice = encodage, EncSliceLP = encodage basse consommation).
a() { printf '%s\n' "$v" | grep -qE "VAProfile($1)[[:space:]]*:[[:space:]]*VAEntrypoint$2[[:space:]]*\$"; }
# o VALEUR : true/false écrit oui/non pour le résumé.
o() { if [ "$1" = true ]; then echo oui; else echo non; fi; }

# 2. Le pilote : Intel récent (iHD) → QSV ; Intel ancien (i965) ou AMD → VA-API.
intel=false
if printf '%s\n' "$v" | grep -q 'Intel iHD driver'; then type=qsv; intel=true
elif printf '%s\n' "$v" | grep -q 'i965'; then type=vaapi; intel=true
else type=vaapi
fi

# 3. Les formats que la puce décode (noms attendus par Jellyfin).
codecs=""
a 'H264Main|H264High|H264ConstrainedBaseline' VLD && codecs="$codecs h264"
a 'HEVCMain' VLD && codecs="$codecs hevc"
a 'MPEG2Main|MPEG2Simple' VLD && codecs="$codecs mpeg2video"
a 'VC1Main|VC1Simple|VC1Advanced' VLD && codecs="$codecs vc1"
a 'VP8Version0_3' VLD && codecs="$codecs vp8"
a 'VP9Profile0' VLD && codecs="$codecs vp9"
a 'AV1Profile0' VLD && codecs="$codecs av1"
hevc10=false; a 'HEVCMain10' VLD && hevc10=true
vp910=false; a 'VP9Profile2' VLD && vp910=true

# 4. L'encodage. Basse consommation seulement si c'est le SEUL mode annoncé.
enc=false; lp264=false
if a 'H264Main|H264High' EncSlice; then enc=true
elif a 'H264Main|H264High' EncSliceLP; then enc=true; lp264=$intel
fi
hevcenc=false; lphevc=false
if a 'HEVCMain' EncSlice; then hevcenc=true
elif a 'HEVCMain' EncSliceLP; then hevcenc=true; lphevc=$intel
fi

# 5. Les vidéos HDR (tone mapping) : HEVC 10 bits décodé ET OpenCL qui répond.
tm=false
if [ "$hevc10" = true ] && docker exec jellyfin /usr/lib/jellyfin-ffmpeg/ffmpeg -v error -init_hw_device vaapi=va:"$noeud" -init_hw_device opencl@va -f lavfi -i nullsrc=s=64x64 -frames:v 1 -f null - >/dev/null 2>&1; then
  tm=true
fi

# 6. Un fichier d'une autre forme (version future de Jellyfin) : on s'arrête
# AVANT d'arrêter Jellyfin, sans rien modifier.
if [ -e "$f" ] && ! grep -q '</EncodingOptions>' "$f"; then
  echo "encoding.xml n'a pas la forme attendue : rien n'est modifié." >&2
  exit 1
fi
# Écriture, Jellyfin arrêté (il pourrait sinon réécrire le fichier par-dessus).
docker compose -f __STACKS_DIR__/jellyfin/compose.yaml stop jellyfin || exit 1
# Dès maintenant, toute sortie (échec compris) redémarre Jellyfin : une erreur
# ne doit pas laisser le serveur multimédia arrêté. Levé à la fin.
trap 'docker compose -f __STACKS_DIR__/jellyfin/compose.yaml start jellyfin >/dev/null 2>&1' EXIT
if [ ! -e "$f" ]; then
  # Jamais écrit : un repère le note (revenir en arrière = supprimer
  # encoding.xml ; une relance ne prendra pas le fichier réglé pour l'original),
  # puis un fichier minimal, que Jellyfin complète par ses défauts. Il reçoit
  # le propriétaire du dossier : Jellyfin doit pouvoir le réécrire.
  : > "$f.avant-gpu-absent"
  printf '%s\n' '<?xml version="1.0" encoding="utf-8"?>' \
    '<EncodingOptions xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">' \
    '</EncodingOptions>' > "$f"
  chown --reference="$d" "$f" 2>/dev/null || true
elif [ ! -e "$f.avant-gpu" ] && [ ! -e "$f.avant-gpu-absent" ]; then
  cp -p "$f" "$f.avant-gpu"
fi
if ! grep -q '</EncodingOptions>' "$f"; then
  echo "encoding.xml n'a pas la forme attendue : rien n'est modifié." >&2
  exit 1
fi
# r NOM VALEUR : <NOM>VALEUR</NOM>, remplacé sur place, sinon ajouté avant la fin.
r() {
  sed -i -e "s|<$1>[^<]*</$1>|<$1>$2</$1>|" -e "s|<$1 */>|<$1>$2</$1>|" "$f"
  grep -q "<$1>" "$f" || sed -i "s|</EncodingOptions>|  <$1>$2</$1>\n</EncodingOptions>|" "$f"
}
r HardwareAccelerationType "$type"
r VaapiDevice "$noeud"
r EnableHardwareEncoding "$enc"
r EnableIntelLowPowerH264HwEncoder "$lp264"
r EnableIntelLowPowerHevcHwEncoder "$lphevc"
r AllowHevcEncoding "$hevcenc"
r EnableDecodingColorDepth10Hevc "$hevc10"
r EnableDecodingColorDepth10Vp9 "$vp910"
r EnableTonemapping "$tm"
# La liste des codecs décodés : l'ancienne retirée (sur une ou plusieurs lignes), la nouvelle ajoutée.
sed -i -e '/<HardwareDecodingCodecs>.*<\/HardwareDecodingCodecs>/d' \
  -e '/<HardwareDecodingCodecs *\/>/d' \
  -e '/<HardwareDecodingCodecs>/,/<\/HardwareDecodingCodecs>/d' "$f"
l='  <HardwareDecodingCodecs>'
for k in $codecs; do l="$l\n    <string>$k</string>"; done
sed -i "s|</EncodingOptions>|$l\n  </HardwareDecodingCodecs>\n</EncodingOptions>|" "$f"

# Tout est écrit : la commande suivante redémarre Jellyfin.
trap - EXIT

# 7. Le résumé, en clair.
echo "Mode de transcodage : $type"
echo "Formats décodés par la puce :$codecs"
echo "Encodage par la puce : $(o $enc) ; en HEVC : $(o $hevcenc)"
echo "Encodeurs basse consommation : H.264 $(o $lp264), HEVC $(o $lphevc)"
echo "Vidéos HDR converties par la puce (tone mapping) : $(o $tm)"
"""

# Commande 3 : vainfo, montré à l'utilisateur, sur le nœud de la puce.
_SCRIPT_GPU_VAINFO = _TROUVER_PUCE + (
    "docker exec jellyfin /usr/lib/jellyfin-ffmpeg/vainfo --display drm --device \"$noeud\"\n"
)

# Ce que l'étape NVIDIA donne à coller dans le compose (à la main).
_COMPOSE_JELLYFIN_NVIDIA = """\
    runtime: nvidia
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: all
              capabilities: [gpu]
"""

# Derrière NPM : pas de port publié, on route vers `navidrome:4533`. Le dossier
# La bibliothèque reste en lecture seule : Navidrome ne modifie jamais les
# fichiers montés dans `/music`.
_COMPOSE_NAVIDROME = """\
services:
  navidrome:
    image: deluan/navidrome:0.66.0
    container_name: navidrome
    restart: unless-stopped
    environment:
      - ND_SCANSCHEDULE=1h
    volumes:
      - ./data:/data
      - __NAVIDROME_MUSIC_DIR__:/music:ro
    networks:
      - medias

networks:
  medias:
    external: true
"""

# Derrière NPM : pas de port publié, on route vers `stirling-pdf:8080`.
# Version 3 (05/12/2026, choix de Yannis) : la connexion par compte, ACTIVÉE par
# défaut depuis la v2, est coupée explicitement (usage local, ou protection
# laissée à Pangolin) ; la ligne dit comment la rallumer. Limite mémoire
# proposée en commentaire : le script de démarrage de l'image dimensionne Java
# d'après `mem_limit` s'il existe, sinon d'après la RAM du serveur. Aucun
# `chown` côté hôte : ce même script démarre en root, donne les dossiers montés
# à son utilisateur (UID 1000), puis abandonne root (vérifié dans
# scripts/init-without-ocr.sh de la v3.5.0, inchangé en v3.6.3).
_COMPOSE_STIRLINGPDF = """\
services:
  stirling-pdf:
    image: stirlingtools/stirling-pdf:3.6.3
    container_name: stirling-pdf
    restart: unless-stopped
    environment:
      # Passez à true si Stirling PDF est publié sur Internet : chaque
      # personne devra alors se connecter avec un compte.
      - SECURITY_ENABLELOGIN=false
    # Retirez le # pour plafonner la mémoire (Java s'y adapte tout seul).
    # mem_limit: 2g
    volumes:
      - ./data:/configs
      - ./files:/customFiles
      - ./storage:/storage
    networks:
      - bureautique

networks:
  bureautique:
    external: true
"""

# Derrière NPM : pas de port publié, on route vers `languagetool:8010`. Aucune
# donnée, aucun secret : le conteneur est sans état, d'où `:latest` (seule
# exception à l'épinglage, voir `test_aucune_image_latest_ni_sans_tag`). Les
# n-grams français, téléchargés par l'étape, sont montés en lecture seule.
_COMPOSE_LANGUAGETOOL = """\
services:
  languagetool:
    image: erikvl87/languagetool:latest
    container_name: languagetool
    restart: unless-stopped
    environment:
      - Java_Xms=512m
      - Java_Xmx=2g
      - langtool_languageModel=/ngrams
    volumes:
      - ./ngrams:/ngrams:ro
    networks:
      - bureautique

networks:
  bureautique:
    external: true
"""

# Derrière NPM : pas de port publié, on route vers `trilium:8080`. Aucun secret
# dans le compose — Trilium fixe son mot de passe au tout premier lancement, dans
# le navigateur, et le range dans son propre volume (`./data`). `TZ` donne
# l'heure locale aux notes datées.
_COMPOSE_TRILIUM = """\
services:
  trilium:
    image: triliumnext/trilium:v0.109.0
    container_name: trilium
    restart: unless-stopped
    environment:
      - TRILIUM_DATA_DIR=/home/node/trilium-data
      - TZ=Europe/Paris
    volumes:
      - ./data:/home/node/trilium-data
    networks:
      - bureautique

networks:
  bureautique:
    external: true
"""

# Derrière NPM : pas de port publié, on route vers `omni-tools:80`. Aucun volume,
# aucun secret, aucune base : tout le calcul se fait dans le navigateur, le
# conteneur ne fait que livrer une page statique. Rien à sauvegarder.
_COMPOSE_OMNITOOLS = """\
services:
  omni-tools:
    image: iib0011/omni-tools:0.7
    container_name: omni-tools
    restart: unless-stopped
    networks:
      - bureautique

networks:
  bureautique:
    external: true
"""

# Derrière NPM : `webserver` rejoint DEUX réseaux — `default` (pour joindre sa
# base `db` et son cache `broker`, qui restent internes) et `fichiers` (pour être
# atteint par NPM, qui route vers `webserver:8000`). Paperless exige de
# connaître son URL publique : `PAPERLESS_URL` alimente aussi
# `PAPERLESS_CSRF_TRUSTED_ORIGINS`, sinon la connexion échoue sur une erreur CSRF.
_COMPOSE_PAPERLESS = """\
services:

  broker:
    image: redis:8-alpine
    container_name: paperless-broker
    restart: unless-stopped

  db:
    image: postgres:16-alpine
    container_name: paperless-db
    restart: unless-stopped
    environment:
      POSTGRES_DB: paperless
      POSTGRES_USER: paperless
      POSTGRES_PASSWORD: ${PAPERLESS_DB_PASSWORD}
    volumes:
      - ./postgres:/var/lib/postgresql/data

  webserver:
    image: ghcr.io/paperless-ngx/paperless-ngx:3.6
    container_name: paperless
    restart: unless-stopped
    depends_on:
      - db
      - broker
    environment:
      PAPERLESS_REDIS: redis://broker:6379
      PAPERLESS_DBHOST: db
      PAPERLESS_DBNAME: paperless
      PAPERLESS_DBUSER: paperless
      PAPERLESS_DBPASS: ${PAPERLESS_DB_PASSWORD}
      PAPERLESS_SECRET_KEY: ${PAPERLESS_SECRET_KEY}
      PAPERLESS_ADMIN_USER: ${PAPERLESS_ADMIN_USER}
      PAPERLESS_ADMIN_PASSWORD: ${PAPERLESS_ADMIN_PASSWORD}
      PAPERLESS_TIME_ZONE: Europe/Paris
      PAPERLESS_OCR_LANGUAGE: fra
      PAPERLESS_URL: ${PAPERLESS_URL}
      PAPERLESS_CSRF_TRUSTED_ORIGINS: ${PAPERLESS_URL}

    volumes:
      - ./data:/usr/src/paperless/data
      - ./media:/usr/src/paperless/media
      - ./consume:/usr/src/paperless/consume
    networks:
      - default
      - fichiers

networks:
  fichiers:
    external: true
"""

_ENV_PAPERLESS = """\
PAPERLESS_DB_PASSWORD=__ALEA__
PAPERLESS_SECRET_KEY=__ALEA__
PAPERLESS_ADMIN_USER=admin
PAPERLESS_ADMIN_PASSWORD=__ALEA__
PAPERLESS_URL=https://paperless.mondomaine.fr
"""

# listmonk — déplacé du parcours de base (brique 14) vers ce catalogue le
# 11/09/2026 (parcours de base devenu trop long) : recette et compose
# inchangés, seule la convention de commande change (pas de `sudo` devant les
# verbes Docker, comme le reste de ce fichier — voir sa note d'en-tête). Le
# mot de passe Postgres partagé par les deux services (base + application)
# vit dans un .env, comme pour Nextcloud : défini une fois, référencé par
# ${POSTGRES_PASSWORD}.
_COMPOSE_LISTMONK = """\
services:
  db:
    image: postgres:17-alpine
    container_name: listmonk-db
    restart: unless-stopped
    volumes:
      - ./db:/var/lib/postgresql/data
    environment:
      POSTGRES_DB: listmonk
      POSTGRES_USER: listmonk
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U listmonk -d listmonk"]
      interval: 5s
      timeout: 5s
      retries: 5
  listmonk:
    image: listmonk/listmonk:v6.2.0
    container_name: listmonk
    restart: unless-stopped
    command: ["sh", "-c", "./listmonk --install --idempotent --yes && ./listmonk --upgrade --yes && ./listmonk"]
    environment:
      LISTMONK_app__address: 0.0.0.0:9000
      LISTMONK_db__host: db
      LISTMONK_db__user: listmonk
      LISTMONK_db__database: listmonk
      LISTMONK_db__password: ${POSTGRES_PASSWORD}
    volumes:
      - ./uploads:/listmonk/uploads
    depends_on:
      db:
        condition: service_healthy
    networks:
      - default
      - web

networks:
  web:
    external: true
"""

_ENV_LISTMONK = """\
POSTGRES_PASSWORD=__ALEA__
"""

# Etherpad — même patron que listmonk (application + Postgres dédié, secrets
# dans le .env, famille `bureautique`, aucun port publié ; NPM route vers
# `etherpad:9001`). Réglages vérifiés le 06/10/2026 dans `settings.json.docker`
# et `SecurityManager.checkAccess` (Etherpad 3.3) :
#   • `EDIT_ONLY=true` : un pad existant reste public et modifiable par qui a
#     le lien, mais une adresse inconnue n'en crée plus (`checkAccess` part de
#     `canCreate = !settings.editOnly`). Testé par Yannis sur serveur réel le
#     06/10/2026 : le compte `admin` crée quand même des pads — l'interface
#     `/admin` ne passe pas par ce contrôle. C'est le chemin documenté dans
#     l'étape ; l'API reste un recours.
#   • `AUTHENTICATION_METHOD=apikey` : l'API se contente de la clé que
#     l'instance écrit dans `APIKEY.txt`, lue DANS le conteneur (voir
#     l'étape). Le mode par défaut, `sso`, exigerait un jeton OAuth2.
#   • `ADMIN_SECRET` / `USER_SECRET` : secrets des clients OAuth intégrés,
#     qui valent `admin` / `user` dans l'image si on ne les remplace pas.
#   • `DB_TYPE=postgres` : sans lui, l'image retombe sur DirtyDB (un fichier),
#     déconseillé hors essai.
# Un seul `__ALEA__` par étape (moteur) : les trois secrets du .env reçoivent
# la même valeur, comme ceux de Paperless — séparés malgré tout pour qu'on
# puisse en changer un sans toucher aux autres.
_COMPOSE_ETHERPAD = """\
services:
  db:
    image: postgres:17-alpine
    container_name: etherpad-db
    restart: unless-stopped
    volumes:
      - ./db:/var/lib/postgresql/data
    environment:
      POSTGRES_DB: etherpad
      POSTGRES_USER: etherpad
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U etherpad -d etherpad"]
      interval: 5s
      timeout: 5s
      retries: 5
  etherpad:
    image: etherpad/etherpad:3.5
    container_name: etherpad
    restart: unless-stopped
    environment:
      NODE_ENV: production
      DB_TYPE: postgres
      DB_HOST: db
      DB_PORT: 5432
      DB_NAME: etherpad
      DB_USER: etherpad
      DB_PASS: ${POSTGRES_PASSWORD}
      EDIT_ONLY: "true"
      AUTHENTICATION_METHOD: apikey
      TRUST_PROXY: "true"
      DISABLE_IP_LOGGING: "true"
      ADMIN_PASSWORD: ${ADMIN_PASSWORD}
      ADMIN_SECRET: ${OAUTH_SECRET}
      USER_SECRET: ${OAUTH_SECRET}
      DEFAULT_PAD_TEXT: "Bienvenue sur ce pad. Tout le monde peut y écrire en même temps."
    depends_on:
      db:
        condition: service_healthy
    networks:
      - default
      - bureautique

networks:
  bureautique:
    external: true
"""

_ENV_ETHERPAD = """\
POSTGRES_PASSWORD=__ALEA__
ADMIN_PASSWORD=__ALEA__
OAUTH_SECRET=__ALEA__
"""

# Création d'un pad par l'API (recours, sans passer par `/admin`). Tout se passe dans
# le conteneur : la clé est lue dans APIKEY.txt par le `sh` du conteneur, elle
# ne transite ni par l'appli ni par le journal (seul `$(cat …)` y figure).
# `wget` est celui de BusyBox (image node:24-alpine, déjà utilisé par le
# HEALTHCHECK de l'image).
_CREER_PAD_ETHERPAD = (
    "docker exec etherpad sh -c 'wget -qO- "
    "\"http://127.0.0.1:9001/api/1/createPad?apikey=$(cat /opt/etherpad-lite/APIKEY.txt)"
    "&padID=reunion-lundi\"'"
)

# Rallly — sondages de dates façon Doodle (Next.js + Postgres). Vérifié le
# 06/10/2026 (doc support.rallly.co, schéma `apps/web/src/env.ts`, compose de
# `rallly-selfhosted`) :
#   • Connexion par code envoyé par e-mail : sans SMTP, personne ne se connecte,
#     donc personne ne crée de sondage. Les identifiants SMTP sont des
#     identifiants TIERS : l'appli ne les demande jamais (brique 26, « aucun
#     secret demandé »). D'où le modèle de Homepage : le compose et le .env sont
#     écrits, l'utilisateur complète le .env dans Dockge puis clique sur Deploy.
#   • Créer un sondage exige un compte ; voter, non. `ALLOWED_EMAILS` ferme
#     l'inscription à la seule adresse de l'organisateur — c'est aussi la
#     limite de l'offre gratuite auto-hébergée (un compte enregistré ; les
#     votants invités ne comptent pas, honor system sans blocage).
#   • `SECRET_PASSWORD` : au moins 32 caractères (`z.string().min(32)`), plus
#     que les 16 de `__ALEA__` — tiré sur le serveur, ajouté au .env par
#     `_SECRET_RALLLY` ci-dessous.
#   • S3 (`S3_ENDPOINT`…) facultatif dans le schéma : sans lui, pas d'envoi
#     d'images (avatars). On ne déploie pas le Garage du compose officiel.
_COMPOSE_RALLLY = """\
services:
  db:
    image: postgres:17-alpine
    container_name: rallly-db
    restart: unless-stopped
    volumes:
      - ./db:/var/lib/postgresql/data
    environment:
      POSTGRES_DB: rallly
      POSTGRES_USER: rallly
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U rallly -d rallly"]
      interval: 5s
      timeout: 5s
      retries: 5
  rallly:
    image: lukevella/rallly:4.18
    container_name: rallly
    restart: unless-stopped
    env_file:
      - .env
    environment:
      DATABASE_URL: postgres://rallly:${POSTGRES_PASSWORD}@db:5432/rallly
    depends_on:
      db:
        condition: service_healthy
    networks:
      - default
      - bureautique

networks:
  bureautique:
    external: true
"""

_ENV_RALLLY = """\
# ── À compléter dans Dockge AVANT de cliquer sur Deploy ──
# Adresse publique de Rallly (celle de votre hôte NPM ou ressource Pangolin).
NEXT_PUBLIC_BASE_URL=https://sondage.__DOMAINE__
# Votre adresse : contact affiché, et SEULE autorisée à se connecter.
SUPPORT_EMAIL=vous@exemple.fr
ALLOWED_EMAILS=vous@exemple.fr
# Serveur d'envoi de votre fournisseur de messagerie (codes de connexion).
# Ou Mailpit, s'il est installé : SMTP_HOST=mailpit, SMTP_PORT=1025,
# SMTP_SECURE=false, et SMTP_USER / SMTP_PWD vides tous les deux.
SMTP_HOST=smtp.exemple.fr
SMTP_PORT=587
SMTP_SECURE=false
SMTP_USER=vous@exemple.fr
SMTP_PWD=
# ── Généré par l'assistant : ne pas modifier ──
POSTGRES_PASSWORD=__ALEA__
"""

# 32 octets aléatoires (64 caractères hexadécimaux) tirés SUR LE SERVEUR et
# ajoutés au .env : la valeur n'apparaît ni dans la commande, ni dans le
# journal. `od` et `tr` existent sur toute Debian/Ubuntu (coreutils).
_SECRET_RALLLY = (
    "sudo sh -c 'printf \"SECRET_PASSWORD=%s\\n\" "
    "\"$(od -An -N32 -tx1 /dev/urandom | tr -d \" \\n\")\" "
    ">> __STACKS_DIR__/rallly/.env'"
)

# Mailpit — passerelle mail du serveur : les applications envoient à
# `mailpit:1025` (famille `mail`, port SMTP JAMAIS publié), Mailpit garde
# tout et n'envoie RIEN tant qu'aucun relais n'est configuré (choix de
# Yannis, 06/10/2026 : on explique le relais, on ne le pose pas). Vérifié le
# 06/10/2026 dans la doc (runtime-options, smtp-relay, passwords) et le
# Dockerfile (alpine, pas de USER : le processus tourne en root) :
#   • `MP_UI_AUTH_FILE` : il n'existe PAS de variable « user:mot de passe »
#     directe, seulement un fichier, texte en clair accepté (`admin:__ALEA__`).
#   • `MP_SMTP_AUTH_ACCEPT_ANY` + `MP_SMTP_AUTH_ALLOW_INSECURE` : accepte
#     n'importe quel identifiant, sans TLS — certaines applications refusent
#     d'envoyer sans identifiant. Sûr ici parce que le port 1025 n'est
#     joignable que depuis le réseau Docker.
#   • `MP_DATABASE` : sans lui, la base est un fichier temporaire effacé à
#     l'arrêt — les mails retenus disparaîtraient à chaque mise à jour.
#   • `env_file: .env` : le relais (identifiants du vrai SMTP, saisis par
#     l'utilisateur dans Dockge) vit dans le .env, root:docker en 640. Le .env
#     écrit ici ne contient qu'un commentaire : rien n'est relayé.
# Interface limitée au serveur (127.0.0.1:8025), comme pgAdmin : elle contient
# tous les mails du serveur (codes de connexion, liens de réinitialisation) —
# ouverte par le tunnel SSH de l'appli, jamais publiée.
_COMPOSE_MAILPIT = """\
services:
  mailpit:
    image: axllent/mailpit:v1.35
    container_name: mailpit
    restart: unless-stopped
    ports:
      - 127.0.0.1:8025:8025
    volumes:
      - ./data:/data
      - ./ui-auth:/etc/mailpit/ui-auth:ro
    env_file:
      - .env
    environment:
      - TZ=Europe/Paris
      - MP_DATABASE=/data/mailpit.db
      - MP_MAX_MESSAGES=1000
      - MP_MAX_AGE=30d
      - MP_UI_AUTH_FILE=/etc/mailpit/ui-auth
      - MP_SMTP_AUTH_ACCEPT_ANY=true
      - MP_SMTP_AUTH_ALLOW_INSECURE=true
    networks:
      - mail

networks:
  mail:
    external: true
"""

_UI_AUTH_MAILPIT = """\
admin:__ALEA__
"""

_ENV_MAILPIT = """\
# Relais vers un vrai serveur SMTP : aucun pour l'instant, rien ne sort.
# Pour en ajouter un, voir « Pour aller plus loin » dans l'étape Mailpit
# de l'application, puis cliquer sur Deploy dans Dockge.
"""

# Bloc à coller dans le .env pour activer le relais (affiché dans l'étape,
# JAMAIS écrit sur le serveur par l'appli : ce sont des identifiants tiers).
_RELAIS_MAILPIT = """\
MP_SMTP_RELAY_HOST=smtp.exemple.fr
MP_SMTP_RELAY_PORT=587
MP_SMTP_RELAY_STARTTLS=true
MP_SMTP_RELAY_AUTH=plain
MP_SMTP_RELAY_USERNAME=vous@exemple.fr
MP_SMTP_RELAY_PASSWORD=mot-de-passe-du-fournisseur
MP_SMTP_RELAY_OVERRIDE_FROM=vous@exemple.fr
MP_SMTP_RELAY_ALLOWED_RECIPIENTS='@exemple\\.fr$'"""

# ntfy — alertes poussées sur le téléphone (28/12/2026). Pendant de Mailpit pour
# les notifications : Uptime Kuma détecte la panne, ntfy la livre (le 02/09/2026,
# Yannis a écarté l'envoi d'alertes par l'APPLICATION elle-même, pas un service
# du serveur). Vérifié le 28/12/2026 dans la doc officielle (install, config) et
# le code (cmd/user.go, Dockerfile alpine, pas de USER) de la v2.40.0 :
#   • `NTFY_AUTH_DEFAULT_ACCESS=deny-all` : par défaut ntfy est OUVERT (tout le
#     monde lit et écrit tous les sujets). Ici, rien sans compte.
#   • `NTFY_REQUIRE_LOGIN=true` : l'interface web exige la connexion.
#   • `NTFY_BEHIND_PROXY=true` : derrière NPM/Pangolin, sinon tous les visiteurs
#     partagent la même limite de débit (celle de l'adresse du proxy).
#   • Compte admin créé par `ntfy user add --ignore-exists` (idempotent), mot de
#     passe lu dans `admin.env` (NTFY_PASSWORD, variable prévue par ntfy pour les
#     scripts) via `docker exec --env-file` : il ne passe jamais en argument.
#   • `user: 1000:1000` : la doc le propose ; le port 80 reste ouvrable sans root
#     dans un conteneur (Docker abaisse ip_unprivileged_port_start).
#   • Famille `mail` (pas `supervision`, qui contient Glances sans mot de passe).
#     Relecture du 28/12/2026 : cette famille, ntfy la partage avec TOUTES les
#     applications branchées sur Mailpit (Nextcloud, Vaultwarden…), soit souvent
#     la plupart. Choix assumé (une famille de plus obligerait à redéployer NPM,
#     Pangolin et Kuma, cf. core/reseaux.py) et dit dans la fiche : chacune garde
#     son propre mot de passe, et la plupart sont publiées elles aussi.
#     Uptime Kuma est déjà dans toutes les familles.
# Aucun port publié : le téléphone passe par NPM/Pangolin (HTTPS), ou par le VPN.
_COMPOSE_NTFY = """\
services:
  ntfy:
    image: binwiederhier/ntfy:v2.41
    container_name: ntfy
    command: serve
    restart: unless-stopped
    init: true
    user: 1000:1000
    env_file:
      - .env
    environment:
      - TZ=__FUSEAU__
      - NTFY_CACHE_FILE=/var/lib/ntfy/cache.db
      - NTFY_AUTH_FILE=/var/lib/ntfy/auth.db
      - NTFY_AUTH_DEFAULT_ACCESS=deny-all
      - NTFY_ENABLE_LOGIN=true
      - NTFY_REQUIRE_LOGIN=true
      - NTFY_BEHIND_PROXY=true
    volumes:
      - ./data:/var/lib/ntfy
    healthcheck:
      test:
        - CMD-SHELL
        - wget -q --tries=1 -O - http://localhost:80/v1/health | grep -q '"healthy":true'
      interval: 60s
      timeout: 10s
      retries: 3
      start_period: 20s
    networks:
      - mail

networks:
  mail:
    external: true
"""

# Réglages que l'utilisateur peut avoir à changer (adresse publique, iPhone) :
# dans le .env, éditable depuis Dockge sans toucher au compose.
_ENV_NTFY = """\
# Adresse publique de ntfy : celle de votre hôte NPM ou ressource Pangolin.
# Si elle finit par « exemple.fr », c'est une valeur par défaut (aucun domaine
# connu de l'application) : remplacez-la dans Dockge, puis cliquez sur Deploy.
NTFY_BASE_URL=https://ntfy.__DOMAINE__
# iPhone seulement : retirez le # pour recevoir les alertes tout de suite
# (voir « Pour aller plus loin » dans la fiche ntfy), puis Deploy.
# NTFY_UPSTREAM_BASE_URL=https://ntfy.sh
"""

# Mot de passe du compte admin, généré par l'application. Un nom en `.env` :
# le moteur l'écrit en 640 root:docker (`contient_un_secret`), lisible par
# `docker exec --env-file` lancé sans sudo, fermé aux autres comptes.
_ADMIN_ENV_NTFY = """\
NTFY_PASSWORD=__ALEA__
"""

# Crée le compte admin s'il n'existe pas (rejouable sans effet). Le conteneur
# hérite de NTFY_AUTH_FILE (compose) : la commande écrit dans la bonne base.
_COMPTE_ADMIN_NTFY = (
    "docker exec --env-file __STACKS_DIR__/ntfy/admin.env ntfy "
    "ntfy user add --ignore-exists --role=admin admin"
)

# Vérification : ntfy répond « en bonne santé » (15 essais, il vient de démarrer).
_SANTE_NTFY = (
    "for i in $(seq 1 15); do "
    "docker exec ntfy wget -q -O - http://localhost:80/v1/health 2>/dev/null "
    "| grep -q '\"healthy\":true' && exit 0; sleep 1; done; exit 1"
)


# Lignes propres à certains fichiers, expliquées au survol (13/10/2026), en plus
# des règles partagées de `parcours/decorticage.py`. Clé : fin du chemin écrit.
_ANNOTATIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "homepage/compose.yaml": (
        ("HOMEPAGE_ALLOWED_HOSTS=",
         "Les adresses sous lesquelles Homepage accepte de s'afficher : à vérifier "
         "avant de la déployer, sinon la page reste blanche."),
    ),
    "pgadmin/compose.yaml": (
        ("PGADMIN_DEFAULT_EMAIL=",
         "L'identifiant du premier compte pgAdmin (une adresse, même fictive)."),
    ),
    "opencloud/compose.yaml": (
        ("OC_URL=", "L'adresse publique d'OpenCloud, en HTTPS : il refuse de "
                    "fonctionner sans."),
        ("PROXY_TLS=false", "Le HTTPS est assuré devant, par le reverse proxy : "
                            "OpenCloud lui parle en HTTP."),
        ("IDM_CREATE_DEMO_USERS=false", "Pas de comptes de démonstration."),
    ),
    "mailpit/compose.yaml": (
        ("MP_DATABASE=", "Le fichier où Mailpit range les e-mails reçus."),
        ("MP_MAX_MESSAGES=", "Au-delà de 1 000 e-mails, les plus anciens sont effacés."),
        ("MP_MAX_AGE=", "Les e-mails de plus de 30 jours sont effacés."),
        ("MP_UI_AUTH_FILE=", "Le fichier du mot de passe de l'interface web."),
        ("MP_SMTP_AUTH_ACCEPT_ANY=true",
         "Accepte n'importe quel identifiant d'envoi : les applications n'ont rien "
         "de juste à fournir."),
        ("MP_SMTP_AUTH_ALLOW_INSECURE=true",
         "Accepte ces identifiants sans chiffrement : tout reste à l'intérieur du "
         "serveur."),
    ),
    "ntfy/compose.yaml": (
        ("NTFY_AUTH_DEFAULT_ACCESS=deny-all",
         "Personne ne lit ni n'écrit sans compte : sans cette ligne, ntfy est ouvert "
         "à tous."),
        ("NTFY_REQUIRE_LOGIN=true", "L'interface web demande de se connecter."),
        ("NTFY_BEHIND_PROXY=true",
         "ntfy est derrière NPM ou Pangolin : il lit la vraie adresse du visiteur "
         "dans l'en-tête qu'ils ajoutent."),
        ("NTFY_CACHE_FILE=",
         "Les messages sont gardés 12 heures : un téléphone hors ligne les reçoit à "
         "son retour."),
        ("NTFY_AUTH_FILE=", "Le fichier des comptes et des jetons d'accès."),
        ("user: 1000:1000", "ntfy ne tourne pas en root."),
    ),
    "stirlingpdf/compose.yaml": (
        ("SECURITY_ENABLELOGIN=false",
         "Pas de compte à créer : l'outil s'ouvre directement. Mettez true pour "
         "exiger une connexion (identifiants de départ admin / stirling, à changer "
         "dès la première visite)."),
        ("# mem_limit:", "Plafond de mémoire, désactivé : sans lui, Stirling PDF peut "
                         "monter haut pendant un OCR ou une conversion."),
        ("./storage:/storage", "Les fichiers que vous gardez sur le serveur depuis "
                               "l'interface."),
    ),
    "languagetool/compose.yaml": (
        ("Java_Xms=", "La mémoire réservée au démarrage."),
        ("Java_Xmx=", "La mémoire maximale que LanguageTool peut prendre."),
        ("langtool_languageModel=",
         "Où trouver les n-grams, qui repèrent les confusions de contexte (a/à…)."),
    ),
    "navidrome/compose.yaml": (
        ("ND_SCANSCHEDULE=", "Relit votre bibliothèque musicale toutes les heures."),
    ),
    "trilium/compose.yaml": (
        ("TRILIUM_DATA_DIR=", "Où Trilium range vos notes, dans le conteneur."),
    ),
    "listmonk/compose.yaml": (
        ("LISTMONK_app__address:", "listmonk écoute sur toutes les adresses du "
                                   "conteneur, port 9000."),
    ),
    # Fichiers de réglages hors compose (31/12/2026) : sans ces lignes,
    # l'onglet « Ce que l'appli va faire » les montrait sans aucune explication.
    "homepage/config/settings.yaml": (
        ("title:", "Le titre affiché en haut de la page."),
        ("theme:", "Thème sombre (`dark`) ou clair (`light`)."),
        ("language:", "La langue de l'interface."),
        ("quicklaunch:", "La recherche rapide (taper au clavier sur la page)."),
        ("hideInternetSearch:", "La recherche rapide ne cherche que dans vos "
                                "services, jamais sur le web."),
        ("disableIndexing:", "Demande aux moteurs de recherche de ne pas "
                             "référencer la page."),
    ),
    "radicale/config": (
        ("type = http_x_remote_user", "Radicale ne demande aucun mot de passe : il "
         "croit le nom que lui transmet OpenCloud, qui a déjà vérifié la connexion."),
        ("type = multifilesystem", "Agendas et carnets rangés en simples fichiers, "
                                   "dans le dossier de données."),
        ("type = none", "Pas d'interface web : on passe par OpenCloud ou par "
                        "l'application d'agenda."),
    ),
    "opencloud/config/proxy.yaml": (
        ("endpoint:", "Une adresse d'OpenCloud renvoyée vers Radicale."),
        ("backend:", "Radicale, joint par son nom sur le réseau Docker."),
        ("remote_user_header:", "OpenCloud transmet le nom de la personne connectée "
                                "dans cet en-tête : Radicale s'y fie."),
        ("skip_x_access_token:", "Le jeton interne d'OpenCloud n'est pas transmis "
                                 "à Radicale, qui n'en a pas l'usage."),
        ("X-Script-Name:", "Dit à Radicale sous quel chemin il est publié."),
    ),
    "wordpress/uploads.ini": (
        ("upload_max_filesize", "Taille maximale d'un fichier envoyé."),
        ("post_max_size", "Taille maximale d'un envoi complet (fichier compris)."),
        ("memory_limit", "Mémoire maximale d'une page PHP."),
        ("max_execution_time", "Durée maximale d'une page PHP, en secondes."),
        ("max_input_time", "Durée maximale de réception d'un envoi, en secondes."),
        ("file_uploads", "Autorise l'envoi de fichiers."),
    ),
    "mailpit/ui-auth": (
        ("admin:", "Le compte `admin` et son mot de passe, tiré au sort au "
                   "lancement : Mailpit le demande pour ouvrir son interface."),
    ),
    "ntfy/.env": (
        ("NTFY_BASE_URL=", "L'adresse publique de ntfy, celle que vos téléphones "
                           "utiliseront."),
    ),
    "sftp/users.conf": (
        ("fichiers:", "Un compte par ligne : nom `fichiers`, mot de passe tiré au "
                      "sort au lancement, numéro de compte 1001."),
    ),
}


def _ecrire(chemin: str, contenu: str, *, legende: str = "", ecraser: bool = True) -> Commande:
    """Heredoc exécuté sous `sudo sh -c`, compatible avec `sudo -S`.

    Les lignes propres au fichier (`_ANNOTATIONS`) s'expliquent au survol."""
    annotations = next(
        (a for fin, a in _ANNOTATIONS.items() if chemin.endswith(fin)), ()
    )
    return commande_ecrire_fichier_sudo(
        chemin, contenu, legende=legende, ecraser=ecraser, annotations=annotations,
    )


def _verif_http(port: int) -> str:
    """Vérification HTTP avec nouvelle tentative (15 x 1 s) — voir docker_apps.py.

    Un `curl` unique lancé juste après `docker compose up -d` échoue parfois
    (« Connection reset », « Failed to connect ») : le conteneur vient de
    démarrer et n'écoute pas encore. La boucle tourne côté serveur (dans la
    commande SSH), donc aucun `time.sleep` côté interface.
    """
    return (
        f"for i in $(seq 1 15); do "
        f"curl -fsS -o /dev/null http://localhost:{port} && exit 0; "
        f"sleep 1; done; exit 1"
    )


# ── SQL de l'étape pgstats (pas de heredoc : deux ordres `-c`, un check) ─────
# Le conteneur visé est `__POSTGRES_CONTAINER__` (13/10/2026) : le réglage
# `postgres_container`, sinon `postgres-metier`, le nom que donne le parcours
# PostgreSQL. Il était écrit `postgres` en dur, et l'étape échouait sur un
# serveur installé par l'application.
_PGSTATS_CHECK = (
    "docker exec __POSTGRES_CONTAINER__ psql -U postgres -tAc "
    "\"SELECT extname FROM pg_extension WHERE extname='pg_stat_statements'\" "
    "| grep -qx pg_stat_statements"
)
_PGSTATS_ALTER_SYSTEM = (
    "docker exec __POSTGRES_CONTAINER__ psql -U postgres -c "
    "\"ALTER SYSTEM SET shared_preload_libraries = 'pg_stat_statements'\""
)
_PGSTATS_CREATE_EXTENSION = (
    "docker exec __POSTGRES_CONTAINER__ psql -U postgres -c "
    '"CREATE EXTENSION IF NOT EXISTS pg_stat_statements"'
)

# ── Sources de sauvegarde déclarées à l'installation (brique 47) ────────────
# Nextcloud et OpenCloud seulement, pour l'instant (Vaultwarden, Jellyfin,
# Paperless... restent hors périmètre — une mention au cas par cas dans leur
# bilan, si besoin). Noms de conteneur DOIVENT correspondre aux
# `container_name:` des composes ci-dessus (vérifié par tests/test_catalogue.py).
# Importées par `modules/installation.py` (une seule vérité, même principe que
# COMPTE_TUNNEL dans parcours/postgresql.py).
#
# Nextcloud : sa base MariaDB (conteneur `nextcloud-db`, `./db`) est couverte
# par `BaseMariaSpec` depuis la brique 48 (`mariadb-dump --all-databases`, mot
# de passe root lu dans l'environnement du conteneur — `MYSQL_ROOT_PASSWORD`,
# injectée par le compose, jamais vu par l'appli). Avant la 48, cette base
# n'était PAS couverte : aucun mécanisme de dump MySQL/MariaDB n'existait dans
# ce projet (seul `pg_dumpall`, Postgres, via `BaseSpec`).
SPEC_BACKUP_NEXTCLOUD = SourceSauvegarde(
    id="nextcloud", libelle="Nextcloud", auto=True, maintenance="nextcloud_occ",
    archive=ArchiveSpec(conteneur="nextcloud", chemins="config data"),
    base_maria=BaseMariaSpec(conteneur="nextcloud-db"),
)
# OpenCloud : archive À FROID (`mode="arret"`, revu le 23/09/2026). Son
# stockage (pilote `posix`, défaut depuis OpenCloud 2) range les métadonnées —
# identifiants des fichiers et des espaces — dans les attributs étendus
# `user.oc.*`. Le tar BusyBox de son image (Alpine) les perdait sans erreur :
# l'archive passait `gzip -t`, la restauration rendait des fichiers orphelins.
# Et la doc officielle exige l'instance arrêtée (IDM, NATS, index : des bases
# copiées pendant qu'elles s'écrivent). D'où conteneur arrêté + tar GNU avec
# `--xattrs` dans un conteneur jetable — voir `modules.backups.IMAGE_TAR_XATTRS`.
SPEC_BACKUP_SFTP = SourceSauvegarde(
    id="sftp", libelle="Serveur SFTP", auto=True,
    archive=ArchiveSpec(
        conteneur="sftp",
        chemins=("home/fichiers/upload etc/sftp/users.conf "
                 "etc/ssh/ssh_host_ed25519_key etc/ssh/ssh_host_rsa_key"),
        base="/", mode="arret",
    ),
)

SPEC_BACKUP_OPENCLOUD = SourceSauvegarde(
    id="opencloud", libelle="OpenCloud", auto=True,
    archive=ArchiveSpec(
        conteneur="opencloud", chemins="etc/opencloud var/lib/opencloud", base="/",
        mode="arret",
    ),
)

# ── Recettes pour la brique 53 (couverture) SEULEMENT, PAS pour la 47 ───────
# Étendues le 25/08/2026 à la demande de Yannis : « l'auto-détection doit
# marcher pour tout ce qu'on peut installer avec l'app, la seule limite doit
# être technique ». Pas d'étape satellite `type="speciale"` pour aucune
# d'elles (contrairement à Nextcloud/OpenCloud ci-dessus) : simple prudence,
# rien ne les empêcherait techniquement d'en avoir une, mais ça reste hors
# périmètre de cette extension — seul l'onglet Couverture les propose.
#
# Adminer et OmniTools (compose plus haut) sont ABSENTS d'ici — pas une
# restriction de prudence mais un vrai constat technique : ni l'un ni l'autre
# n'a le moindre volume, donc rien n'existe à perdre.
#
# Paperless : couverture COMPLÈTE depuis le 23/09/2026 — fichiers ET base.
# Sa base `paperless-db` a un rôle dédié (`POSTGRES_USER=paperless`), et on
# l'avait crue hors de portée de `BaseSpec`. C'était faux : un `compte` vide
# dumpe avec `-U "${POSTGRES_USER:-postgres}"`, lu DANS le conteneur, en
# confiance locale — exactement le cas de listmonk (`POSTGRES_USER=listmonk`),
# couvert depuis toujours. Aucun secret, aucun compte à déclarer.
#
# Archives À FROID (`mode="arret"`, 23/09/2026) : toute application qui écrit
# une base SQLite (ou un monde, pour Minecraft) pendant la copie. À chaud,
# deux pannes selon l'image : le tar GNU (Debian/Ubuntu) s'arrête en code 1
# sur « file changed as we read it » — sauvegarde en échec intermittent ; le
# tar BusyBox (Alpine) ne vérifie rien — base et journal WAL copiés à deux
# instants, archive corrompue sans un mot. Et la restauration à chaud écrase
# une base que l'application tient ouverte. Restent à chaud : ce qui n'a
# rien de tel dans les chemins archivés (AdGuard `conf`, Radicale, Homepage,
# Stirling PDF), et ce qui a son propre mécanisme (Nextcloud : maintenance ;
# WordPress/listmonk : base dumpée à part, fichiers quasi immobiles).
SPEC_BACKUP_PGADMIN = SourceSauvegarde(
    id="pgadmin", libelle="pgAdmin",
    archive=ArchiveSpec(conteneur="pgadmin", chemins=".", base="/var/lib/pgadmin",
                        mode="arret"),
)
SPEC_BACKUP_ADGUARD = SourceSauvegarde(
    id="adguardhome", libelle="AdGuard Home",
    archive=ArchiveSpec(conteneur="adguardhome", chemins="conf", base="/opt/adguardhome"),
)
SPEC_BACKUP_RADICALE = SourceSauvegarde(
    id="radicale", libelle="Radicale (CalDAV/CardDAV)",
    archive=ArchiveSpec(
        conteneur="radicale", chemins="etc/radicale/config var/lib/radicale", base="/"
    ),
)
SPEC_BACKUP_WORDPRESS = SourceSauvegarde(
    id="wordpress", libelle="WordPress",
    archive=ArchiveSpec(conteneur="wordpress", chemins=".", base="/var/www/html"),
    base_maria=BaseMariaSpec(conteneur="wordpress-db"),
)
SPEC_BACKUP_VAULTWARDEN = SourceSauvegarde(
    id="vaultwarden", libelle="Vaultwarden",
    archive=ArchiveSpec(conteneur="vaultwarden", chemins=".", base="/data", mode="arret"),
)
SPEC_BACKUP_JELLYFIN = SourceSauvegarde(
    id="jellyfin", libelle="Jellyfin",
    archive=ArchiveSpec(conteneur="jellyfin", chemins="config", base="/", mode="arret"),
)
SPEC_BACKUP_NAVIDROME = SourceSauvegarde(
    id="navidrome", libelle="Navidrome",
    archive=ArchiveSpec(conteneur="navidrome", chemins="data", base="/", mode="arret"),
)
SPEC_BACKUP_STIRLINGPDF = SourceSauvegarde(
    id="stirling-pdf", libelle="Stirling PDF",
    archive=ArchiveSpec(conteneur="stirling-pdf", chemins="configs customFiles storage", base="/"),
)
SPEC_BACKUP_TRILIUM = SourceSauvegarde(
    id="trilium", libelle="Trilium Notes",
    archive=ArchiveSpec(conteneur="trilium", chemins=".", base="/home/node/trilium-data",
                        mode="arret"),
)
SPEC_BACKUP_PAPERLESS = SourceSauvegarde(
    id="paperless", libelle="Paperless-ngx",
    archive=ArchiveSpec(conteneur="paperless", chemins="data media consume",
                        base="/usr/src/paperless", mode="arret"),
    base=BaseSpec(conteneur="paperless-db"),
)
SPEC_BACKUP_HOMEPAGE = SourceSauvegarde(
    id="homepage", libelle="Homepage (annuaire)",
    archive=ArchiveSpec(conteneur="homepage", chemins=".", base="/app/config"),
)
SPEC_BACKUP_LISTMONK = SourceSauvegarde(
    id="listmonk", libelle="listmonk", auto=True,
    archive=ArchiveSpec(conteneur="listmonk", chemins="uploads", base="/listmonk"),
    base=BaseSpec(conteneur="listmonk-db"),
)
# Etherpad : base SEULE, aucune archive — pads, révisions, auteurs et
# commentaires vivent tous dans Postgres (`DB_TYPE=postgres`), le compose ne
# monte aucun volume côté application. Compte vide : même mécanisme que
# listmonk (`POSTGRES_USER=etherpad`, lu dans le conteneur).
SPEC_BACKUP_ETHERPAD = SourceSauvegarde(
    id="etherpad", libelle="Etherpad",
    base=BaseSpec(conteneur="etherpad-db"),
)
# Rallly : base seule, même raisonnement (sondages, votes, comptes dans
# Postgres ; aucun stockage S3 déployé, donc aucun fichier à archiver).
SPEC_BACKUP_RALLLY = SourceSauvegarde(
    id="rallly", libelle="Rallly",
    base=BaseSpec(conteneur="rallly-db"),
)


def _etape_declarer_backup(
    app_id: str, titre_app: str, action_id: str, requiert: str, quoi: str
) -> Etape:
    """Étape satellite « déclarer la sauvegarde » (brique 47) — même gabarit
    que `parcours/docker_apps.py`. N'exécute RIEN sur le serveur : l'action
    (`type="speciale"`) ajoute une entrée dans `backup_sources.json`, sur ce
    PC (voir `modules.installation._action_declarer_backup`). Pas de `check`
    possible : rien à observer côté serveur pour un effet purement local.

    `optionnelle=True` : ce catalogue est un MENU, pas un chemin — « aucune
    entrée n'est requise » (docstring du module) vaut aussi pour ce satellite.
    """
    return Etape(
        etape_id=f"{app_id}_backup",
        logiciel=app_id,
        titre=f"Déclarer {titre_app} dans les sauvegardes",
        type="speciale",
        optionnelle=True,
        action_id=action_id,
        requiert=(requiert,),
        essentiel=(
            f"On ajoute {titre_app} à la liste de ce qu'il faut sauvegarder "
            "(page **Sauvegardes**, onglet **Mes applications**). Ainsi, la "
            "sauvegarde automatique le couvrira dès que vous l'activerez. Rien "
            "n'est exécuté sur le serveur."
        ),
        explication=(
            f"### Ce qui est couvert\n\n{quoi}\n\n"
            "### Pourquoi une étape à part ?\n\n"
            "Ce catalogue est un menu : chaque logiciel reste indépendant, "
            "sauvegardes comprises. Cette étape ajoute seulement une ligne à la "
            "liste des sources, sur ce PC : aucune commande, aucun risque.\n\n"
            "Seule contrepartie : rien ne se sauvegarde tout seul tant que vous "
            "n'avez pas activé la "
            "sauvegarde automatique (page **Sauvegardes**, onglet **Planning**) ou "
            "lancé une sauvegarde manuelle. Vous pouvez ajuster ou retirer la "
            "source à tout moment depuis la même page."
        ),
        bilan=f"{titre_app} est déclaré dans **Sauvegardes**.",
    )


# Les fiches du catalogue (une par logiciel) : ce qu'on lit avant d'installer.
# L'ordre des rayons vit dans `parcours.RAYONS` ; ici, un rayon est un simple nom.
_DOCKGE = "Dockge en place, avec NPM ou Pangolin pour l'adresse web"
_ADMIN = "Depuis l'application, sans rien ouvrir sur le réseau"
_WEB = "Par une adresse à créer dans NPM ou Pangolin"
_LOGICIELS = (
    Logiciel(
        "nextcloud", "Nextcloud", "Fichiers, agenda, contacts et documents synchronisés.",
        "Fichiers et cloud", remplace="Google Drive, Dropbox, iCloud, Google Agenda",
        besoins=_DOCKGE, acces=_WEB, mention="3 conteneurs",
        mots="cloud drive agenda calendrier photos onedrive", foulee="nextcloud_backup",
    ),
    Logiciel(
        "opencloud", "OpenCloud", "Un cloud plus léger, centré sur les fichiers.",
        "Fichiers et cloud", remplace="Google Drive, Dropbox",
        besoins="Dockge, un nom de domaine et le HTTPS", acces=_WEB,
        mention="Nom de domaine obligatoire", mots="cloud drive agenda contacts onedrive radicale",
        foulee="opencloud_backup",
    ),
    Logiciel(
        "sftp", "Serveur SFTP", "Un dossier de dépôt chiffré, pour vous ou un proche.",
        "Fichiers et cloud", remplace="Un serveur FTP, WeTransfer entre habitués",
        besoins="Dockge en place", acces="Page Stockage, onglet FTP / SFTP, ou FileZilla",
        mots="ftp partage transfert depot", foulee="sftp_backup",
    ),
    Logiciel(
        "paperless", "Paperless-ngx", "Range vos documents scannés et retrouve leur texte.",
        "Documents et écriture", remplace="Les classeurs de papiers, Evernote pour les scans",
        besoins="Dockge en place, et un peu d'aisance avec lui", acces=_WEB,
        mention="À déployer vous-même", mots="scan ocr papier factures archive",
        etape="paperless_manuel",
    ),
    Logiciel(
        "stirlingpdf", "Stirling PDF", "Fusionner, découper, compresser et signer des PDF.",
        "Documents et écriture", remplace="iLovePDF, Smallpdf, Adobe Acrobat en ligne",
        besoins=_DOCKGE, acces=_WEB, mots="pdf ocr convertir signature",
    ),
    Logiciel(
        "trilium", "Trilium Notes", "Des notes reliées entre elles, en arborescence.",
        "Documents et écriture", remplace="Evernote, OneNote, Notion",
        besoins=_DOCKGE, acces=_WEB, mots="notes wiki second cerveau",
    ),
    Logiciel(
        "etherpad", "Etherpad", "Écrire à plusieurs, en temps réel.",
        "Documents et écriture", remplace="Google Docs, Framapad",
        besoins=_DOCKGE, acces=_WEB, mots="pad collaboratif texte",
    ),
    Logiciel(
        "languagetool", "LanguageTool", "Corrige l'orthographe et la grammaire, chez vous.",
        "Documents et écriture", remplace="Grammarly, le site LanguageTool, Scribens",
        besoins=_DOCKGE, acces="Une adresse NPM limitée au réseau local ou au VPN : "
                               "il n'a pas de mot de passe",
        mention="Réseau local ou VPN seulement", mots="correcteur faute francais",
    ),
    Logiciel(
        "rallly", "Rallly", "Trouver une date à plusieurs.",
        "Documents et écriture", remplace="Doodle, Framadate",
        besoins="Dockge, une adresse web et un serveur d'envoi d'e-mails", acces=_WEB,
        mention="Demande un envoi d'e-mails", mots="sondage reunion calendrier",
    ),
    Logiciel(
        "jellyfin", "Jellyfin", "Vos films et séries, sur la télé ou le téléphone.",
        "Films et musique", remplace="Plex, Emby, Netflix pour vos propres films",
        besoins=_DOCKGE, acces=_WEB, mots="video streaming mediatheque gpu nvidia",
    ),
    Logiciel(
        "navidrome", "Navidrome", "Votre musique en streaming.",
        "Films et musique", remplace="Spotify, Deezer, pour la musique que vous possédez",
        besoins=_DOCKGE, acces=_WEB, mots="audio mp3 subsonic apple music",
    ),
    Logiciel(
        "wordpress", "WordPress", "Un blog, une vitrine ou une petite boutique.",
        "Site web et newsletters", remplace="Wix, Squarespace, Blogger",
        besoins=_DOCKGE, acces=_WEB, mots="site web blog cms",
    ),
    Logiciel(
        "listmonk", "listmonk", "Listes de diffusion et newsletters.",
        "Site web et newsletters", remplace="Mailchimp, Brevo",
        besoins="Dockge, une adresse web et un compte d'envoi d'e-mails", acces=_WEB,
        mention="2 conteneurs", mots="mail emailing abonnes",
    ),
    Logiciel(
        "vaultwarden", "Vaultwarden", "Vos mots de passe, compatible Bitwarden.",
        "Outils du serveur", remplace="1Password, LastPass, Dashlane",
        besoins="Dockge et le HTTPS", acces=_WEB, mention="HTTPS obligatoire",
        mots="bitwarden mot de passe coffre",
    ),
    Logiciel(
        "adguard", "AdGuard Home", "Bloque pubs et pisteurs pour toute la maison.",
        "Outils du serveur", remplace="Pi-hole, un bloqueur de pubs sur chaque appareil",
        besoins="Dockge en place, et le port 53 libre", acces=_ADMIN,
        mots="dns pub publicite pihole",
    ),
    Logiciel(
        "homepage", "Homepage", "Une page d'accueil avec les liens de vos services.",
        "Outils du serveur", remplace="Une liste de favoris",
        besoins=_DOCKGE, acces=_WEB, mots="annuaire portail tableau de bord dashboard",
    ),
    Logiciel(
        "mailpit", "Mailpit", "Reçoit tous les e-mails de vos applications.",
        "Outils du serveur", remplace="Un compte e-mail par application",
        besoins="Dockge en place", acces=_ADMIN, mots="mail smtp courriel notifications",
    ),
    Logiciel(
        "ntfy", "ntfy", "Les alertes de vos applications, sur votre téléphone.",
        "Outils du serveur", remplace="Les notifications Pushover, Pushbullet, Telegram",
        besoins="Dockge, et NPM ou Pangolin pour joindre le téléphone", acces=_WEB,
        mention="Avec Uptime Kuma", mots="notification alerte push telephone kuma panne",
    ),
    Logiciel(
        "omnitools", "OmniTools", "Une quarantaine de petits outils, dans le navigateur.",
        "Outils du serveur", remplace="Les sites de conversion en ligne",
        besoins=_DOCKGE, acces=_WEB, mots="conversion image texte date boite a outils",
    ),
    Logiciel(
        "adminer", "Adminer", "Une interface légère, pour plusieurs bases.",
        "Outils pour les bases", remplace="phpMyAdmin", besoins="Dockge en place",
        acces=_ADMIN, mots="sql postgres mysql mariadb administration",
    ),
    Logiciel(
        "pgadmin", "pgAdmin 4", "L'interface complète de PostgreSQL.",
        "Outils pour les bases", besoins="Dockge en place",
        acces=_ADMIN, mots="sql postgres administration requetes",
    ),
    Logiciel(
        "pgstats", "pg_stat_statements", "Repère les requêtes lentes de PostgreSQL.",
        "Outils pour les bases", besoins="Un PostgreSQL déjà installé",
        mention="Demande PostgreSQL", mots="sql performance lenteur pg stat statements",
    ),
    # Sans rayon : le catalogue le montre à part, après tous les logiciels.
    Logiciel("guide_menage", "Retirer un logiciel installé ici", guide=True),
)


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="catalogue",
        titre="Catalogue de logiciels (pgAdmin, Adminer, Navidrome…)",
        categorie="installation",
        presentation="catalogue",
        logiciels=_LOGICIELS,
        description=(
            "### Un menu, pas un chemin\n\n"
            "Les trois parcours principaux montent la base du serveur. Ce "
            "catalogue propose des logiciels **en plus**, chacun **entièrement "
            "optionnel** : installez-en un, plusieurs ou aucun, dans l'ordre que "
            "vous voulez. Chaque entrée dit ce que fait le logiciel, ce qu'il "
            "remplace, et pourquoi on pourrait s'en passer.\n\n"
            "Comme dans les autres parcours, chaque `compose.yaml` s'affiche en "
            "clair avant d'être écrit : **survolez ses lignes surlignées, et les "
            "mots en bleu des commandes**, pour leur sens.\n\n"
            "**Ce que ce catalogue ne fait pas :**\n\n"
            "- **désinstaller** : retirer un logiciel supprime des données, le "
            "geste reste manuel (dernière étape, « Retirer un logiciel installé "
            "ici ») ;\n"
            "- **vous demander un mot de passe** : ceux dont un logiciel a besoin "
            "sont générés par l'application ;\n"
            "- **publier sur Internet** : les interfaces d'administration "
            "n'écoutent que sur le serveur et s'ouvrent depuis l'application. "
            "Publier est un geste à part, avec NPM ou Pangolin (parcours « 3 - "
            "Accéder à ses services »).\n\n"
            "Le VPN WireGuard et le client DNS dynamique ne sont pas ici : ils "
            "vivent dans le parcours « 3 - Accéder à ses services » et la fiche "
            "« Rendre son serveur accessible depuis Internet », pour qu'un même "
            "logiciel ne s'installe jamais par deux chemins différents.\n\n"
            "Une fois installés, ces logiciels apparaissent **d'eux-mêmes** dans le "
            "Tableau de bord, les Logs et les Mises à jour."
        ),
        etapes=(
            # ══ 0. Garde-fou : Dockge doit déjà tourner ═════════════════════
            Etape(
                etape_id="dockge",
                titre="Dockge doit déjà tourner",
                optionnelle=True,
                section="Avant de commencer",
                essentiel=(
                    "On vérifie que **Dockge** tourne (parcours « 2 - Débuter un "
                    "serveur avec Docker »). Les logiciels de ce catalogue s'installent "
                    "comme des stacks Docker dans `__STACKS_DIR__`, et s'appuient sur "
                    "ce qu'il a mis en place. Rien n'est installé ici."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Chaque logiciel du catalogue écrit son `compose.yaml` dans "
                    "`__STACKS_DIR__`, puis démarre ses conteneurs : c'est la règle "
                    "que suivent Dockge et cette application, et qui fait apparaître "
                    "un logiciel dans le Tableau de bord sans rien régler de plus.\n\n"
                    "### Coût et contrepartie\n\n"
                    "Le **coût** est nul : le bouton « Vérifier » regarde seulement si "
                    "le conteneur `dockge` tourne. La **contrepartie** est voulue : "
                    "tant que ce n'est pas le cas, aucune entrée à base de conteneur "
                    "ne s'exécute, plutôt que d'échouer une à une avec un message "
                    "Docker obscur. Installez alors Dockge avec le parcours "
                    "**« 2 - Débuter un serveur avec Docker »**, puis revenez ici."
                ),
                aide_echec=(
                    "Échec ? Dockge n'est probablement pas installé : ouvrez le "
                    "parcours « Débuter un serveur avec Docker », section Dockge, "
                    "puis revenez ici et relancez « Vérifier »."
                ),
                bilan=(
                    "Dockge est bien présent : les entrées à base de conteneur de "
                    "ce catalogue peuvent s'installer."
                ),
                check="docker ps --format '{{.Names}}' | grep -qx dockge",
                verification="docker ps --format '{{.Names}}' | grep -qx dockge",
            ),
            # ══ 1. Homepage — annuaire, pas dispositif de sécurité ══════════
            Etape(
                etape_id="homepage",
                logiciel="homepage",
                titre="Installer Homepage (annuaire, optionnel)",
                optionnelle=True,
                requiert=("dockge",),
                section="Utilitaires serveur courants",
                essentiel=(
                    "On installe Homepage, une page d'accueil qui rassemble les liens "
                    "de vos services. C'est un confort, pas une serrure : NPM, "
                    "Pangolin, le VPN ou Authelia continuent de protéger chaque accès."
                ),
                explication=(
                    "**À quoi ça sert ?** Une page unique remplace la collection "
                    "d'adresses et de ports à retenir. Le modèle fourni contient "
                    "Dockge, Glances, Uptime Kuma, SFTPGo, NPM et listmonk, tous "
                    "commentés : vous n'affichez que ce qui existe réellement.\n\n"
                    "**Ce que cela ne remplace pas :** Homepage ne contrôle aucun "
                    "accès. Elle montre des liens ; chaque destination reste privée, "
                    "publique ou authentifiée selon les choix du parcours "
                    "[Accéder à ses services](fiche:acces_services). La publier derrière "
                    "NPM ou Pangolin ne protège pas automatiquement les autres liens.\n\n"
                    "**Déploiement volontairement manuel.** Le compose utilise "
                    "`accueil.__DOMAINE__` dans `HOMEPAGE_ALLOWED_HOSTS`. Vérifiez ce "
                    "domaine dans Dockge avant de cliquer sur *Deploy* ; un hôte erroné "
                    "donne une page blanche. Le coût est faible — un conteneur et un "
                    "petit volume de configuration — mais cette vérification évite de "
                    "démarrer une recette inutilisable.\n\n"
                    "La stack rejoint le réseau de la famille `web` sans publier de port. "
                    "NPM ou Pangolin peut donc viser `homepage:3000`. Les services se "
                    "modifient dans `config/services.yaml`, tandis que le titre, le "
                    "thème et la recherche restent dans `config/settings.yaml`."
                ),
                aller_plus_loin=(
                    "Pour un annuaire uniquement local, publiez `8086:3000` et adaptez "
                    "`HOMEPAGE_ALLOWED_HOSTS` à `__HOST_LAN__:8086`. Homarr est plus "
                    "riche mais plus lourd ; Glance est plus sobre — à ne pas confondre "
                    "avec le moniteur système Glances."
                ),
                aide_echec=(
                    "Une page blanche indique souvent un hôte absent de "
                    "`HOMEPAGE_ALLOWED_HOSTS`. Une erreur YAML vient généralement "
                    "d'options générales placées dans `services.yaml` au lieu de "
                    "`settings.yaml`, ou d'une indentation incorrecte."
                ),
                bilan=(
                    "La recette Homepage est prête dans Dockge. Vérifiez le domaine, "
                    "déployez-la, puis publiez `homepage:3000` avec NPM ou Pangolin. "
                    "Décommentez ensuite les liens voulus dans "
                    "`__STACKS_DIR__/homepage/config/services.yaml`."
                ),
                check=(
                    "test -f __STACKS_DIR__/homepage/compose.yaml && "
                    "test -f __STACKS_DIR__/homepage/config/settings.yaml && "
                    "test -f __STACKS_DIR__/homepage/config/services.yaml"
                ),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/homepage/config",
                        legende="Crée les dossiers de Homepage et de sa configuration.",
                    ),
                    Commande(
                        "docker network inspect web >/dev/null 2>&1 "
                        "|| docker network create web",
                        legende="S'assure que le réseau partagé des reverse proxies existe.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/homepage/compose.yaml", _COMPOSE_HOMEPAGE,
                        legende="Écrit le compose Homepage sans le déployer avant vérification du domaine.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/homepage/config/settings.yaml", _SETTINGS_HOMEPAGE,
                        legende="Écrit les réglages généraux de Homepage.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/homepage/config/services.yaml", _SERVICES_HOMEPAGE,
                        legende="Écrit le modèle commenté des services de Homepage.",
                    ),
                ),
                verification=(
                    "test -f __STACKS_DIR__/homepage/compose.yaml && "
                    "test -f __STACKS_DIR__/homepage/config/settings.yaml && "
                    "test -f __STACKS_DIR__/homepage/config/services.yaml"
                ),
            ),
            # ══ 1. pgAdmin 4 ════════════════════════════════════════════════
            Etape(
                etape_id="pgadmin",
                logiciel="pgadmin",
                titre="Installer pgAdmin 4 (optionnel)",
                optionnelle=True,
                requiert=("dockge",),
                section="Administration de bases de données",
                essentiel=(
                    "On installe **pgAdmin 4**, une interface web complète pour "
                    "PostgreSQL : éditeur de requêtes, plans d'exécution, gestion fine "
                    "des droits. C'est la suite de l'onglet **Postgres** (page **App'**) de cette "
                    "application, quand ses boutons ne suffisent plus."
                ),
                explication=(
                    "**À quoi ça sert ?** La page Postgres de cette appli couvre "
                    "le quotidien (regarder, entretenir, créer le strict "
                    "nécessaire) avec un bouton « ? » sur chaque geste. pgAdmin "
                    "va plus loin : requêtes libres, plans d'exécution, gestion "
                    "fine des rôles et des droits, import/export — tout ce que la "
                    "page Postgres refuse volontairement de proposer en un "
                    "clic.\n\n"
                    "**Ce qu'il remplace :** ouvrir une session `psql` par SSH "
                    "(page Console) pour écrire du SQL à la main. pgAdmin donne "
                    "le même pouvoir dans une interface graphique.\n\n"
                    "**Pourquoi on pourrait s'en passer :** c'est **le coût** — "
                    "une interface dense, avec une courbe d'apprentissage réelle, "
                    "et surtout **une porte directe sur toutes vos bases** : à "
                    "protéger par un mot de passe fort et un accès restreint au "
                    "réseau local. Pour un simple coup d'œil occasionnel, "
                    "**Adminer** fait le travail avec beaucoup "
                    "moins de contrepartie. Si vous préférez un client installé "
                    "sur votre PC plutôt qu'une interface web, "
                    "[**DBeaver**](https://dbeaver.io) (client de bureau, "
                    "multi-SGBD) fait aussi l'affaire — il ne s'installe pas sur "
                    "le serveur, ce catalogue ne le propose donc pas.\n\n"
                    "**Son `compose.yaml`** (survolez ses lignes) : la version suit "
                    "la majeure `9`, pour recevoir les correctifs ; le mot de passe "
                    "de départ est généré par l'application ; et le port `5050` "
                    "n'écoute **que sur le serveur** ([adresse "
                    "d'écoute](lexique:adresse-ecoute)). pgAdmin donne la main sur "
                    "toutes vos bases : il ne s'expose pas, l'application vous y "
                    "emmène par SSH, chez vous comme à distance (avec le "
                    "[VPN](lexique:vpn) du parcours [Accéder à ses "
                    "services](fiche:acces_services)).\n\n"
                    "Une fois lancé, ajoutez "
                    "un serveur Postgres en visant le **nom du conteneur** (ex. "
                    "`postgres`), jamais `localhost` — même remarque que pour "
                    "NPM (fiche « Publier un service »).\n\n"
                    + bloc_ouvrir_par_l_appli("pgadmin", 5050, "pgAdmin")
                ),
                aller_plus_loin=(
                    "pgAdmin est lui-même une application web ordinaire : elle "
                    "vit dans son propre [volume](lexique:volume) (`./data`), "
                    "distinct de celui du cluster Postgres qu'elle administre. "
                    "La supprimer ne touche donc jamais à vos bases — mais son "
                    "propre historique de requêtes et ses connexions "
                    "enregistrées disparaîtraient avec elle."
                ),
                aide_echec=(
                    "Page blanche à l'ouverture ? Le conteneur met quelques "
                    "secondes à démarrer : réessayez. Toujours rien ? Vérifiez "
                    "dans Dockge que le conteneur `pgadmin` est bien « running »."
                ),
                bilan=(
                    "pgAdmin est en ligne ; ouvrez-le depuis l'application. Pensez "
                    "à changer "
                    "le mot de passe généré si vous le partagez avec quelqu'un "
                    "d'autre, et à ajouter votre serveur en visant le nom du "
                    "conteneur Postgres, pas `localhost`."
                ),
                check=stack_en_marche("pgadmin", "pgadmin"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/pgadmin/data",
                        legende="Crée le dossier dédié à la stack pgAdmin (avec son sous-dossier data).",
                    ),
                    Commande(
                        "sudo chown -R 5050:5050 __STACKS_DIR__/pgadmin/data",
                        legende="Donne le dossier data à l'utilisateur interne de pgAdmin (uid 5050), sinon il ne peut pas y écrire.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/pgadmin/compose.yaml", _COMPOSE_PGADMIN,
                        legende="Écrit le compose.yaml de pgAdmin (image épinglée, port 5050 limité au serveur, mot de passe généré).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/pgadmin/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre pgAdmin.",
                    ),
                ),
                verification=_verif_http(5050),
            ),
            # ══ 2. Adminer ══════════════════════════════════════════════════
            Etape(
                etape_id="adminer",
                logiciel="adminer",
                titre="Installer Adminer (optionnel)",
                optionnelle=True,
                requiert=("dockge",),
                section="Administration de bases de données",
                essentiel=(
                    "**Adminer** est l'alternative légère à pgAdmin : un seul "
                    "fichier PHP, un conteneur minuscule, multi-SGBD (Postgres, "
                    "MySQL…). Recommandé par défaut sur un serveur domestique."
                ),
                explication=(
                    "**À quoi ça sert ?** Se connecter à une base, parcourir ses "
                    "tables, lancer une requête ponctuelle — sans ouvrir de "
                    "session SSH. C'est un formulaire de connexion (serveur, "
                    "utilisateur, mot de passe, base) suivi d'une interface de "
                    "consultation simple.\n\n"
                    "**Ce qu'il remplace :** `psql` en ligne de commande pour un "
                    "coup d'œil rapide, ou pgAdmin quand ses fonctions avancées "
                    "sont superflues.\n\n"
                    "**Pourquoi on pourrait s'en passer :** **la contrepartie, "
                    "assumée** — bien moins de fonctions que pgAdmin (pas de plan "
                    "d'exécution, pas de gestion fine des droits), et une "
                    "interface plus austère. En échange : un démarrage en deux "
                    "secondes, une empreinte mémoire proche de zéro, et aucun "
                    "mot de passe à gérer pour l'appli elle-même (Adminer ne "
                    "stocke rien — le mot de passe de connexion à Postgres se "
                    "tape à chaque session, dans le navigateur).\n\n"
                    "**Son `compose.yaml`** (survolez ses lignes) : comme pgAdmin, "
                    "Adminer n'écoute **que sur le serveur**, sur le port `8081` "
                    "([adresse d'écoute](lexique:adresse-ecoute)). C'est un outil "
                    "d'administration : l'application vous y emmène par SSH, chez "
                    "vous comme à distance (avec le [VPN](lexique:vpn) du parcours "
                    "[Accéder à ses services](fiche:acces_services)).\n\n"
                    "Au premier écran, indiquez le **nom du conteneur** Postgres "
                    "comme serveur (pas `localhost`).\n\n"
                    + bloc_ouvrir_par_l_appli("adminer", 8081, "Adminer")
                ),
                aide_echec=(
                    "« Connection refused » dans Adminer ? Vérifiez le nom du "
                    "conteneur Postgres visé (pas `localhost`) et que les deux "
                    "conteneurs partagent un réseau Docker."
                ),
                bilan="Adminer est en ligne ; ouvrez-le depuis l'application pour consulter vos bases.",
                check=stack_en_marche("adminer", "adminer"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/adminer",
                        legende="Crée le dossier dédié à la stack Adminer.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/adminer/compose.yaml", _COMPOSE_ADMINER,
                        legende="Écrit le compose.yaml d'Adminer (port 8081, limité au serveur).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/adminer/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre Adminer.",
                    ),
                ),
                verification=_verif_http(8081),
            ),
            # ══ 3. pg_stat_statements (extension, pas un conteneur) ════════
            Etape(
                etape_id="pgstats",
                logiciel="pgstats",
                titre="Activer pg_stat_statements (optionnel)",
                optionnelle=True,
                sensible=True,
                consequence=(
                    "PostgreSQL redémarre : les applications qui l'utilisent sont coupées quelques secondes."
                ),
                retour=(
                    "Retirer pg_stat_statements du réglage (ALTER SYSTEM RESET shared_preload_libraries), puis redémarrer le conteneur."
                ),
                section="Administration de bases de données",
                essentiel=(
                    "`pg_stat_statements` n'est **pas un conteneur** : une "
                    "[extension](lexique:extension-postgresql) qui agrège les "
                    "requêtes les plus coûteuses d'un cluster Postgres "
                    "**existant**. C'est le premier réflexe avant d'accuser le "
                    "matériel d'un serveur qui rame."
                ),
                explication=(
                    "**À quoi ça sert ?** Une fois activée, `pg_stat_statements` "
                    "enregistre chaque requête exécutée (normalisée : les "
                    "valeurs sont effacées, seule la forme compte) avec son "
                    "temps cumulé, son nombre d'appels, ses lectures disque. "
                    "C'est ce qui répond à « quelle requête ralentit tout ? » "
                    "sans deviner.\n\n"
                    "**Ce qu'elle remplace :** activer des logs de requêtes "
                    "lentes (`log_min_duration_statement`) et les dépouiller à "
                    "la main — bien plus lourd à exploiter qu'une table déjà "
                    "agrégée.\n\n"
                    "**Pourquoi on pourrait s'en passer :** **le coût réel de "
                    "cette étape n'est pas l'extension elle-même** (elle est "
                    "légère), **c'est le redémarrage qu'elle impose** — "
                    "`shared_preload_libraries` ne se recharge qu'au démarrage "
                    "du cluster, d'où l'étape *sensible* ci-dessous : quelques "
                    "secondes d'indisponibilité de VOTRE base de données, pas "
                    "seulement d'un outil annexe. Sur un serveur inactif, "
                    "aucune requête n'est assez fréquente pour que la mesure "
                    "serve à quelque chose — activez-la quand vous avez déjà un "
                    "doute de performance, pas par précaution systématique.\n\n"
                    "**Les trois commandes, dans l'ordre :** `ALTER SYSTEM SET "
                    "shared_preload_libraries` écrit la configuration (sans "
                    "effet immédiat) ; `docker restart` recharge le cluster "
                    "avec cette bibliothèque chargée en mémoire ; `CREATE "
                    "EXTENSION IF NOT EXISTS` active enfin la collecte pour la "
                    "base `postgres`. Après quoi, la fiche `extensions` de la "
                    "page Postgres liste les extensions installées base par "
                    "base.\n\n"
                    "**Le conteneur visé : `__POSTGRES_CONTAINER__`.** C'est le "
                    "nom indiqué dans les **Réglages** (conteneur PostgreSQL), "
                    "ou, à défaut, `postgres-metier`, celui que crée le parcours "
                    "« PostgreSQL via Docker ». Si votre base porte un autre "
                    "nom, renseignez-le dans les Réglages avant de lancer "
                    "l'étape."
                ),
                aide_echec=(
                    "Le redémarrage a échoué à recharger l'extension ? Vérifiez "
                    "que le nom du conteneur utilisé (`__POSTGRES_CONTAINER__`) "
                    "correspond bien au vôtre (sinon, corrigez-le dans les "
                    "Réglages), et que le cluster a redémarré sans erreur (page "
                    "**Logs**)."
                ),
                bilan=(
                    "`pg_stat_statements` collecte désormais les requêtes. "
                    "Consultez-la depuis la page Postgres, ou directement en SQL "
                    "(`SELECT * FROM pg_stat_statements ORDER BY total_exec_time "
                    "DESC LIMIT 10`)."
                ),
                check=_PGSTATS_CHECK,
                commandes=(
                    Commande(
                        _PGSTATS_ALTER_SYSTEM,
                        legende="Inscrit pg_stat_statements dans shared_preload_libraries (sans effet immédiat).",
                    ),
                    Commande(
                        "docker restart __POSTGRES_CONTAINER__", timeout=120,
                        legende="Redémarre le cluster pour charger la bibliothèque en mémoire.",
                    ),
                    Commande(
                        _PGSTATS_CREATE_EXTENSION,
                        legende="Active la collecte des statistiques sur la base postgres.",
                    ),
                ),
                verification=_PGSTATS_CHECK,
            ),
            # ══ 3bis. AdGuard Home (résolveur DNS local + filtre) ═══════════
            Etape(
                etape_id="adguard",
                logiciel="adguard",
                titre="Installer AdGuard Home (optionnel)",
                optionnelle=True,
                requiert=("dockge",),
                section="Filtrage DNS et accès local",
                essentiel=(
                    "On installe **AdGuard Home**, un [DNS](lexique:dns) pour toute la "
                    "maison. Il bloque pubs et pisteurs pour tous les appareils, et surtout "
                    "il sait envoyer vos noms de domaine vers l'adresse locale du serveur : "
                    "la parade au [hairpinning](lexique:hairpinning), valable pour tous les "
                    "appareils d'un coup."
                ),
                explication=(
                    "**À quoi ça sert ici ?** Deux usages, indépendants. D'abord "
                    "un **filtre DNS** : chaque requête vers un domaine "
                    "publicitaire connu reçoit une réponse vide, pour tout le "
                    "foyer, sans extension par navigateur. Ensuite — la raison de "
                    "sa présence dans ce catalogue — des **réécritures DNS** : "
                    "vous déclarez `*.mondomaine.fr → 192.168.x.x` (l'IP locale "
                    "du serveur), et depuis la maison vos services s'ouvrent par "
                    "leur vrai nom sans passer par la box. La fiche [Rendre son "
                    "serveur accessible depuis Internet](fiche:usage_box), "
                    "section « Joindre ses services depuis chez soi », déroule le "
                    "réglage pas à pas.\n\n"
                    "**Le port 53 sans toucher à l'hôte.** `systemd-resolved` "
                    "occupe `127.0.0.53:53` mais **jamais** l'adresse du serveur "
                    "sur le réseau : le compose lie donc les ports DNS à "
                    "`__HOST_LAN__` (l'IP LAN détectée), ce qui évite le conflit "
                    "sans éditer `resolved.conf` ni ajouter d'IP virtuelle. La "
                    "console d'administration reste sur le port `3000` (le 80 est "
                    "pris par NPM), et n'écoute **que sur le serveur** "
                    "(`127.0.0.1`) : le DNS est un service pour tout le réseau, "
                    "la console une interface d'administration.\n\n"
                    "**Le coût, et la contrepartie à connaître :** dès que les "
                    "appareils utilisent AdGuard Home comme DNS (a fortiori si "
                    "vous le distribuez via le DHCP de la box), il devient une "
                    "**pièce critique** — s'il est arrêté, la résolution de noms "
                    "tombe pour tout le monde. On garde donc toujours un DNS "
                    "public en secours dans la configuration des clients, et on "
                    "surveille sa mise à jour comme celle d'un service exposé. "
                    "Pour un seul PC, la parade `hosts` du Tableau de bord reste "
                    "plus légère.\n\n"
                    "`ufw allow` n'ouvre ici que le DNS (port 53), au **réseau "
                    "local** : AdGuard Home n'a aucune raison d'être joignable "
                    "depuis Internet — ne redirigez pas ce port sur la box.\n\n"
                    "Une fois lancé, la console ouvre l'assistant de première "
                    "configuration (choix des ports, création du compte "
                    "administrateur).\n\n"
                    + bloc_ouvrir_par_l_appli("adguardhome", 3000, "AdGuard Home")
                ),
                aller_plus_loin=(
                    "**Déjà un routeur qui sait faire ?** OpenWrt, pfSense et "
                    "OPNsense réécrivent un domaine vers une IP locale nativement "
                    "(« DNS / host override ») : dans ce cas AdGuard Home ne "
                    "s'impose que si vous voulez le filtrage anti-pub. "
                    "**Pi-hole** est l'alternative directe, même principe de "
                    "réécritures et de filtrage.\n\n"
                    "La configuration vit dans `./conf` "
                    "(`AdGuardHome.yaml` : réécritures, listes de filtres, "
                    "condensat du mot de passe admin) — c'est ce dossier qu'il "
                    "faut inclure dans les sauvegardes."
                ),
                aide_echec=(
                    "Le conteneur redémarre en boucle ou `up -d` échoue sur "
                    "« address already in use » (port 53) ? Un autre service "
                    "occupe déjà le 53 sur l'adresse LAN — le plus souvent une "
                    "installation antérieure de Pi-hole/AdGuard, ou un "
                    "`systemd-resolved` configuré pour écouter au large. "
                    "Vérifiez avec `sudo ss -lunp 'sport = :53'` (page Console). "
                    "Console injoignable ? Laissez au conteneur "
                    "quelques secondes, puis contrôlez dans Dockge qu'il est "
                    "« running »."
                ),
                bilan=(
                    "AdGuard Home tourne sur le réseau local. Ouvrez sa console "
                    "depuis l'application pour l'assistant, créez le "
                    "compte administrateur, puis suivez la fiche [Rendre son "
                    "serveur accessible depuis Internet](fiche:usage_box) "
                    "(section « Joindre ses services depuis chez soi ») pour "
                    "ajouter la réécriture `*.mondomaine.fr` et pointer vos "
                    "appareils dessus. Pensez à inclure `./conf` dans vos "
                    "sauvegardes, et à garder un DNS public en secours côté "
                    "clients."
                ),
                check=stack_en_marche("adguardhome", "adguardhome"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/adguardhome/work __STACKS_DIR__/adguardhome/conf",
                        legende="Crée le dossier de la stack AdGuard Home (sous-dossiers work et conf).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/adguardhome/compose.yaml", _COMPOSE_ADGUARD,
                        legende="Écrit le compose.yaml (image épinglée ; ports DNS liés à l'IP LAN pour éviter le conflit port 53).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/adguardhome/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre AdGuard Home.",
                    ),
                    Commande(
                        "sudo ufw allow 53/tcp comment 'AdGuard Home (DNS)'",
                        legende="Autorise le DNS en TCP sur le réseau local (port 53).",
                    ),
                    Commande(
                        "sudo ufw allow 53/udp comment 'AdGuard Home (DNS)'",
                        legende="Autorise le DNS en UDP sur le réseau local (port 53).",
                    ),
                ),
                verification=_verif_http(3000),
            ),
            # ══ 4. Cloud personnel : Nextcloud ══════════════════════════════
            Etape(
                etape_id="nextcloud",
                logiciel="nextcloud",
                titre="Installer Nextcloud (optionnel)",
                optionnelle=True,
                requiert=("dockge",),
                section="Cloud personnel (drive complet)",
                essentiel=(
                    "On installe **Nextcloud**, un cloud personnel complet : fichiers "
                    "synchronisés, agenda, contacts, documents et des dizaines "
                    "d'applications. Bien plus riche que SFTPGo, et bien plus lourd : à "
                    "choisir si vous utiliserez vraiment ces fonctions."
                ),
                explication=(
                    "**À quoi ça sert ?** Un cloud personnel complet, hébergé chez "
                    "vous : fichiers synchronisés entre appareils, agenda, contacts, "
                    "éditeur de documents, galerie photo, et des dizaines "
                    "d'applications à ajouter. Le couteau suisse de "
                    "l'auto-hébergement.\n\n"
                    "**Ce qu'il remplace :** Google Drive, Dropbox, iCloud, Google "
                    "Agenda/Contacts — regroupés sur votre serveur, sans abonnement ni "
                    "tiers.\n\n"
                    "**Pourquoi on pourrait s'en passer — le coût, assumé :** Nextcloud "
                    "est **lourd**. Trois conteneurs (l'application PHP, une base "
                    "MariaDB, un cache Redis), une empreinte mémoire sérieuse et une "
                    "réputation de lenteur bien connue. Si votre besoin s'arrête à "
                    "« déposer et reprendre des fichiers », le **SFTPGo** du "
                    "parcours Docker suffit largement, pour une fraction des "
                    "ressources. La contrepartie de Nextcloud n'a de sens que si vous "
                    "utilisez vraiment ses fonctions annexes (agenda, contacts, "
                    "partage).\n\n"
                    "**Une stack à trois conteneurs + `.env` :** l'application "
                    "`nextcloud`, sa base `db` (MariaDB) et son cache `redis`. Le mot "
                    "de passe de la base vit dans un fichier `.env` séparé (généré), "
                    "référencé par le compose via `${MYSQL_PASSWORD}` — la définition "
                    "de l'appli reste distincte de ses secrets.\n\n"
                    "**Derrière NPM, pas de port publié :** comme les applications du "
                    "parcours Docker, seul le service `nextcloud` rejoint la famille "
                    "de réseau `fichiers` ; la base et le cache restent internes. On "
                    "l'atteint via "
                    "un hôte proxy NPM (fiche [Publier un service avec "
                    "NPM](fiche:usage_npm)) en visant le conteneur `nextcloud`, port "
                    "`80` (le port interne de l'image `-apache`), **pas** "
                    "en `http://__HOST_LAN__:port`. La commande de création du réseau "
                    "`fichiers` est **idempotente** : elle ne le recrée pas s'il existe "
                    "déjà (créé au début du parcours Docker)."
                ),
                aller_plus_loin=(
                    "**Sauvegarder Nextcloud, c'est sauvegarder plusieurs choses :** "
                    "les fichiers utilisateurs (dans `__NEXTCLOUD_DATA_DIR__`) et le fichier `.env` sont "
                    "déclarés par le complément « Déclarer Nextcloud dans les sauvegardes » — les données "
                    "vivent dans les [volumes](lexique:volume), sauvegarder le seul "
                    "conteneur ne suffit jamais. La base MariaDB (`./db`) est, elle "
                    "aussi, couverte automatiquement : un dump complet "
                    "(`mariadb-dump --all-databases`) du conteneur `nextcloud-db`, "
                    "au même rythme que l'archive des fichiers."
                ),
                aide_echec=(
                    "Nextcloud ne répond pas ? Au premier démarrage, l'initialisation "
                    "de la base MariaDB prend plusieurs minutes : patientez, puis "
                    "consultez les logs des trois conteneurs dans Dockge. Vérifiez "
                    "aussi que le réseau `fichiers` existe (`docker network ls`) — il est "
                    "créé au début du parcours Docker."
                ),
                bilan=(
                    "Nextcloud est déployé (aucun port publié). Créez son hôte proxy "
                    "dans NPM (conteneur `nextcloud`, port `80`) pour l'atteindre, "
                    "puis suivez la fiche **« Premiers pas "
                    "dans Nextcloud »** pour la configuration initiale. Le "
                    "complément « Déclarer Nextcloud dans les sauvegardes » couvre ses "
                    "fichiers ET sa base MariaDB."
                ),
                check=stack_en_marche("nextcloud", "nextcloud", "nextcloud-db", "nextcloud-redis"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/nextcloud __NEXTCLOUD_DATA_DIR__",
                        legende="Crée la stack et le stockage persistant de Nextcloud.",
                    ),
                    Commande(
                        "docker network inspect fichiers >/dev/null 2>&1 "
                        "|| docker network create fichiers",
                        legende="Crée la famille de réseau « fichiers » si elle n'existe pas déjà (idempotent).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/nextcloud/compose.yaml", _COMPOSE_NEXTCLOUD,
                        legende="Écrit le compose.yaml de Nextcloud (3 conteneurs, aucun port publié, derrière NPM).",
                        ecraser=False,
                    ),
                    _ecrire(
                        "__STACKS_DIR__/nextcloud/.env", _ENV_NEXTCLOUD,
                        legende="Écrit le .env (mots de passe de la base, générés).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/nextcloud/compose.yaml up -d",
                        timeout=1200,
                        legende="Télécharge les images et démarre Nextcloud, MariaDB et Redis.",
                    ),
                ),
                verification="test -f __STACKS_DIR__/nextcloud/compose.yaml",
            ),
            _etape_declarer_backup(
                "nextcloud", "Nextcloud", "declarer_backup_nextcloud", "nextcloud",
                "Les fichiers utilisateurs et la configuration (`config` + "
                "`data`), le fichier `.env`, et la base MariaDB (`nextcloud-db`, "
                "dump complet `--all-databases`).",
            ),
            # ══ 5. Cloud personnel : OpenCloud ══════════════════════════════
            Etape(
                etape_id="opencloud",
                logiciel="opencloud",
                titre="Installer OpenCloud (optionnel)",
                optionnelle=True,
                requiert=("dockge",),
                section="Cloud personnel (drive complet)",
                essentiel=(
                    "On installe **OpenCloud**, un cloud personnel plus léger que Nextcloud :"
                    " un seul conteneur, centré sur les fichiers. Contrepartie de taille : il"
                    " **exige un vrai nom de domaine et le HTTPS**, impossible de l'ouvrir "
                    "simplement sur le réseau local."
                ),
                explication=(
                    "**À quoi ça sert ?** Un cloud personnel moderne : fichiers, "
                    "partages, sauvegarde photo, avec des applications mobiles Android "
                    "et iOS soignées. C'est un fork communautaire d'ownCloud, écrit en "
                    "Go.\n\n"
                    "**Ce qu'il remplace :** Nextcloud, en plus sobre — un seul "
                    "conteneur, pas de base de données ni de cache externes à faire "
                    "tourner.\n\n"
                    "**Pourquoi on pourrait s'en passer — le coût, ici, n'est pas les "
                    "ressources mais une contrainte :** OpenCloud est bâti sur "
                    "**HTTPS + OpenID Connect**. `OC_URL` doit être le **domaine réel** "
                    "par lequel vous y accédez, et l'application n'est **pleinement "
                    "utilisable qu'une fois publiée via NPM avec un certificat**. "
                    "Contrairement au SFTPGo du parcours Docker, **il n'y a pas "
                    "d'accès direct en `http://IP` sur le réseau local**. Ne le "
                    "choisissez que si vous avez déjà (ou allez configurer) un nom de "
                    "domaine.\n\n"
                    "**Un seul conteneur, qui s'auto-initialise :** l'entrypoint lance "
                    "`opencloud init --insecure false || true; opencloud server` — "
                    "`init` génère les secrets internes dans le volume `config` au "
                    "premier démarrage, et `|| true` ignore l'erreur aux lancements "
                    "suivants (le fichier existe déjà). Le flag `--insecure false` "
                    "répond d'avance à une question qu'`init` poserait sinon sur "
                    "l'entrée standard — sans terminal attaché, elle ne peut jamais "
                    "être répondue et le conteneur redémarre en boucle.\n\n"
                    "**Avant de déployer :** le compose reprend automatiquement le "
                    "domaine racine saisi sur l'écran de connexion et utilise "
                    "`opencloud.__DOMAINE__` à **deux endroits** : dans `OC_URL` et "
                    "dans `extra_hosts` juste en dessous (voir le paragraphe suivant). "
                    "Vérifiez ce nom dans Dockge avant le premier déploiement, surtout "
                    "si vous souhaitez un autre sous-domaine. Le mot de passe "
                    "administrateur est généré (`IDM_ADMIN_PASSWORD`).\n\n"
                    "**`extra_hosts` — pourquoi c'est nécessaire :** OpenCloud "
                    "vérifie lui-même ses jetons de connexion en rappelant son "
                    "propre domaine public (`OC_URL/.well-known/openid-"
                    "configuration`). Cet appel part du conteneur, traverse votre "
                    "box, et doit revenir — un aller-retour (« hairpin NAT ») que "
                    "beaucoup de box grand public gèrent mal, avec un échec en "
                    "timeout à la première connexion. `host-gateway` est un "
                    "mot-clé Docker : le démon le résout lui-même, sur le serveur, "
                    "vers l'adresse par laquelle un conteneur joint sa machine hôte "
                    "— pas une adresse à deviner ou à adapter, elle reste correcte "
                    "que vous administriez le serveur depuis le LAN ou à distance. "
                    "L'appel reste ainsi local à la machine, sans jamais sortir "
                    "vers Internet.\n\n"
                    "**Derrière NPM, pas de port publié :** le conteneur rejoint le "
                    "réseau `fichiers` et sert en HTTP interne (`PROXY_TLS=false`, c'est "
                    "NPM qui termine le HTTPS). On l'atteint via un hôte proxy NPM "
                    "(fiche [Publier un service avec NPM](fiche:usage_npm)) en visant "
                    "`opencloud` sur le port 9200 — **avec un Forward Scheme réglé sur "
                    "`http`, pas `https`**. Piège facile ici précisément parce "
                    "qu'OpenCloud exige du HTTPS partout ailleurs : ce HTTPS-là est "
                    "celui du trajet navigateur → NPM (le certificat NPM), pas celui "
                    "du trajet interne NPM → conteneur, qui reste en clair sur le "
                    "réseau Docker."
                ),
                aller_plus_loin=(
                    "OpenCloud tourne à l'intérieur du conteneur sous l'utilisateur "
                    "interne d'identifiant 1000 : c'est pourquoi on donne les "
                    "dossiers `./config` et `__OPENCLOUD_DATA_DIR__` à cet identifiant "
                    "avant le "
                    "démarrage (même raison que pour Trilium, dans ce "
                    "catalogue) — sans quoi `opencloud init` ne peut pas écrire son "
                    "fichier de configuration. Le Compose reste sous "
                    "`__STACKS_DIR__/opencloud`, tandis que les fichiers volumineux "
                    "peuvent donc vivre sur une partition dédiée.\n\n"
                    "**Partiellement validé sur serveur réel** (18-19/08/2026) : le "
                    "démarrage bouclait d'abord sur le prompt `opencloud init` "
                    "(corrigé par `--insecure false`), puis échouait sur `jwt_secret` "
                    "à cause des droits (corrigé par le `chown` ci-dessus). Le "
                    "comportement complet derrière NPM (redirections OpenID Connect, "
                    "etc.) reste à confirmer une fois la connexion établie — "
                    "considérez cette entrée comme une base de départ à éprouver, "
                    "pas comme une recette garantie."
                ),
                aide_echec=(
                    "OpenCloud ne se connecte pas ? Le plus souvent, `OC_URL` ne "
                    "correspond pas au domaine réellement utilisé dans le navigateur : "
                    "les redirections OpenID Connect échouent alors silencieusement. "
                    "Vérifiez que `OC_URL`, le domaine de l'hôte proxy NPM et l'adresse "
                    "que vous tapez sont **identiques**, en HTTPS. Consultez aussi les "
                    "logs du conteneur `opencloud` dans Dockge.\n\n"
                    "**Le conteneur boucle en redémarrage**, avec dans les logs "
                    "« Do you want to configure OpenCloud with certificate checking "
                    "disabled? » qui revient sans fin ? C'est `opencloud init` qui pose "
                    "une question sans pouvoir lire de réponse (pas de terminal attaché "
                    "à `docker compose up -d`). Vérifiez que l'entrypoint du compose "
                    "contient bien `--insecure false` (voir ci-dessus) ; s'il a été "
                    "réécrit sans ce flag, remettez-le puis relancez `docker compose "
                    "up -d`. Gardez aussi `PROXY_TLS=false` : c'est NPM qui termine le "
                    "HTTPS, pas OpenCloud lui-même.\n\n"
                    "**« The jwt_secret has not been set properly » dans les logs ?** "
                    "OpenCloud tourne en interne sous l'utilisateur uid 1000, pas "
                    "root : si `./config` ou `__OPENCLOUD_DATA_DIR__` appartient à root (dossier "
                    "créé sans le `chown` de cette étape, ou stack déployée avant "
                    "cette correction), `opencloud init` échoue à écrire son fichier "
                    "de configuration — en silence, `|| true` avale l'erreur — et le "
                    "serveur démarre sans secret. Vérifiez les droits avec `ls -la` "
                    "sur le dossier de la stack ; s'ils sont à root, arrêtez la "
                    "stack, corrigez avec `chown -R 1000:1000` sur `config` et "
                    "`data`, puis relancez `docker compose up -d` (si un "
                    "`config/opencloud.yaml` à moitié écrit existe déjà, déplacez-le "
                    "de côté avant de relancer, sinon `init` ne le régénère pas).\n\n"
                    "**« Could not create config: config file already exists » dans "
                    "les logs, mais le conteneur reste démarré ?** Rien à corriger : "
                    "c'est le `|| true` qui joue son rôle normalement, à chaque "
                    "redémarrage une fois `config.yaml` déjà écrit. OpenCloud relit "
                    "ses variables d'environnement (dont `OC_URL`) à chaque démarrage "
                    "et elles ont priorité sur ce fichier — modifier `OC_URL` dans le "
                    "compose puis redéployer suffit, sans `--force-overwrite`.\n\n"
                    "**502 Bad Gateway sur le domaine, conteneur pourtant démarré ?** "
                    "Vérifiez le **Forward Scheme** de l'hôte proxy NPM : il doit être "
                    "réglé sur `http`, pas `https` — voir l'encart ci-dessus dans "
                    "« explication ». C'est l'erreur la plus fréquente sur ce service "
                    "précisément parce qu'OpenCloud exige du HTTPS partout ailleurs.\n\n"
                    "**« failed to verify access token » / « context deadline "
                    "exceeded » dans les logs, à la première connexion ?** Le "
                    "conteneur n'arrive pas à rappeler son propre domaine public "
                    "(hairpin NAT de la box). Vérifiez que `extra_hosts` dans le "
                    "compose contient bien le **même** domaine que `OC_URL` (voir "
                    "« explication ») — un décalage entre les deux (après une "
                    "modification manuelle, par exemple) reproduit exactement ce "
                    "symptôme."
                ),
                bilan=(
                    "Le compose OpenCloud est créé (aucun port publié) avec le domaine "
                    "`opencloud.__DOMAINE__`, repris de l'écran de connexion dans "
                    "`OC_URL` et `extra_hosts`. Vérifiez-le dans Dockge avant le "
                    "premier déploiement. Créez ensuite son hôte proxy dans NPM en "
                    "visant `opencloud:9200`, avec ce domaine et un "
                    "certificat HTTPS — sans quoi la connexion échouera. Une fois "
                    "joignable, connectez-vous avec l'administrateur `admin` et le mot "
                    "de passe généré (visible dans le compose, ligne "
                    "`IDM_ADMIN_PASSWORD`), puis changez-le."
                ),
                check="test -f __STACKS_DIR__/opencloud/compose.yaml",
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/opencloud/config "
                        "__OPENCLOUD_DATA_DIR__",
                        legende="Crée la configuration dans la stack et les données dans l'emplacement choisi.",
                    ),
                    Commande(
                        "sudo chown -R 1000:1000 __STACKS_DIR__/opencloud/config "
                        "__OPENCLOUD_DATA_DIR__",
                        legende="Donne les dossiers config et data à l'utilisateur interne d'OpenCloud (uid 1000), sinon `opencloud init` échoue en silence et jwt_secret n'est jamais écrit.",
                    ),
                    Commande(
                        "docker network inspect fichiers >/dev/null 2>&1 "
                        "|| docker network create fichiers",
                        legende="Crée la famille de réseau « fichiers » si elle n'existe pas déjà (idempotent).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/opencloud/compose.yaml", _COMPOSE_OPENCLOUD,
                        legende="Écrit le compose.yaml d'OpenCloud avec le domaine repris de l'écran de connexion.",
                    ),

                ),
                verification="test -f __STACKS_DIR__/opencloud/compose.yaml",
            ),
            _etape_declarer_backup(
                "opencloud", "OpenCloud", "declarer_backup_opencloud", "opencloud",
                "Sa configuration et ses données — `/etc/opencloud` et "
                "`/var/lib/opencloud` (un seul conteneur, pas de base externe). "
                "OpenCloud est arrêté le temps de l'archive, comme l'exige sa "
                "documentation, et ses attributs étendus sont conservés.",
            ),
            # ── Calendrier et contacts pour OpenCloud : Radicale ────────────
            Etape(
                etape_id="opencloud_radicale",
                logiciel="opencloud",
                titre="Calendrier et contacts pour OpenCloud (optionnel)",
                optionnelle=True,
                requiert=("opencloud",),
                section="Cloud personnel (drive complet)",
                essentiel=(
                    "On ajoute **Radicale** à OpenCloud : un serveur d'agendas et de contacts"
                    " (CalDAV/CardDAV). Les onglets Calendrier et Contacts d'OpenCloud se "
                    "mettent à fonctionner, et votre téléphone peut s'y synchroniser."
                ),
                explication=(
                    "**À quoi ça sert ?** OpenCloud (comme Nextcloud) ne gère pas "
                    "lui-même les calendriers et les carnets d'adresses — il "
                    "délègue à un serveur CalDAV/CardDAV dédié. **Radicale** est "
                    "celui qu'OpenCloud sait intégrer nativement : une fois "
                    "cette étape faite, l'onglet Calendrier et l'onglet Contacts "
                    "de l'interface OpenCloud fonctionnent, et vos applications "
                    "mobiles habituelles (calendrier et contacts du téléphone) "
                    "peuvent s'y synchroniser.\n\n"
                    "**Radicale n'a pas sa propre authentification.** C'est "
                    "OpenCloud qui joue le rôle de proxy devant lui : chaque "
                    "requête authentifiée sur `/caldav` ou `/carddav` lui est "
                    "transmise avec l'identité de l'utilisateur déjà vérifiée "
                    "(en-tête `X-Remote-User`). C'est pourquoi Radicale **ne "
                    "publie aucun port** — seul OpenCloud lui parle, en interne, "
                    "à l'adresse `radicale:5232` sur le réseau `fichiers` déjà "
                    "partagé avec lui. Radicale crée automatiquement un "
                    "calendrier et un carnet d'adresses par défaut au premier "
                    "accès de chaque utilisateur.\n\n"
                    "**Coût et contrepartie :** un conteneur de plus à "
                    "surveiller, et Radicale renonce à sa propre interface web "
                    "(désactivée ici) — tout passe par OpenCloud ou par une "
                    "application cliente CalDAV/CardDAV, jamais directement par "
                    "Radicale. C'est la contrepartie de lui déléguer "
                    "l'authentification : une interface web séparée la "
                    "contournerait.\n\n"
                    "**Le compose d'OpenCloud n'est volontairement pas touché "
                    "ici.** Vous l'avez déjà personnalisé (votre domaine, à "
                    "l'installation) — le réécrire depuis l'assistant "
                    "effacerait cette personnalisation. Cette étape dépose "
                    "seulement un fichier `proxy.yaml` **dans le dossier de "
                    "configuration qu'OpenCloud monte déjà** (`./config`, sur "
                    "`/etc/opencloud`), puis redémarre le conteneur pour qu'il "
                    "le relise — sans jamais rouvrir le compose lui-même. "
                    "Radicale, en revanche, est une stack entièrement "
                    "nouvelle : l'assistant la crée et la déploie de bout en "
                    "bout, comme les autres entrées de ce catalogue."
                ),
                aller_plus_loin=(
                    "**Pas d'interface web propre, et c'est voulu.** Radicale en "
                    "propose une, mais elle contournerait l'authentification "
                    "d'OpenCloud si on l'exposait — cette étape la laisse "
                    "désactivée (`type = none` dans sa configuration). Tout se "
                    "passe par l'interface d'OpenCloud ou par une application "
                    "cliente CalDAV/CardDAV.\n\n"
                    "**Non testé sur le vrai serveur** (recette du 21/08/2026, "
                    "traduite de la documentation officielle d'OpenCloud, dont "
                    "le déploiement de référence empile plusieurs fichiers "
                    "compose, à l'inverse du compose unique de ce catalogue) : "
                    "considérez cette entrée comme une base de départ à "
                    "éprouver, pas comme une recette garantie."
                ),
                aide_echec=(
                    "**Le redémarrage échoue, ou le conteneur `opencloud` "
                    "n'existe pas ?** Cette étape suppose qu'OpenCloud a déjà "
                    "été **déployé dans Dockge** (compose personnalisé puis "
                    "lancé, pas seulement écrit par l'application). "
                    "Déployez-le d'abord, puis relancez cette étape.\n\n"
                    "**Aucun calendrier ni contact n'apparaît dans OpenCloud ?** "
                    "Vérifiez dans Dockge que le conteneur `radicale` est bien "
                    "démarré, sur le même réseau `fichiers` qu'OpenCloud. Vérifiez "
                    "aussi que le redémarrage d'OpenCloud a bien eu lieu après "
                    "l'écriture de `proxy.yaml` — sans redémarrage, les "
                    "nouvelles routes ne sont jamais chargées.\n\n"
                    "**Un client mobile CalDAV/CardDAV refuse de se "
                    "connecter ?** Utilisez un « App Token » généré dans les "
                    "réglages d'OpenCloud (jamais le mot de passe du compte) "
                    "comme mot de passe de synchronisation ; l'adresse à "
                    "indiquer est celle de votre domaine OpenCloud, la "
                    "découverte automatique (`.well-known`) fait le reste."
                ),
                bilan=(
                    "Radicale est déployé (aucun port publié) et OpenCloud "
                    "redémarré avec les routes `/caldav` et `/carddav` actives. "
                    "Ouvrez OpenCloud : les applications Calendrier et Contacts "
                    "sont utilisables. Pour un client externe (téléphone), "
                    "générez un **App Token** dans les réglages d'OpenCloud et "
                    "utilisez-le comme mot de passe dans l'application de "
                    "calendrier/contacts, avec votre domaine OpenCloud comme "
                    "adresse — la découverte automatique se charge du reste."
                ),
                # Routes posées chez OpenCloud ET Radicale en marche (le fichier
                # seul restait vert avec un conteneur arrêté).
                check=(
                    "test -f __STACKS_DIR__/opencloud/config/proxy.yaml && "
                    + stack_en_marche("radicale", "radicale")
                ),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/radicale/data",
                        legende="Crée le dossier dédié à la stack Radicale (avec son sous-dossier data).",
                    ),
                    Commande(
                        "sudo chown -R 1000:1000 __STACKS_DIR__/radicale/data",
                        legende="Donne le dossier data à l'utilisateur interne de Radicale (uid 1000, même identifiant qu'OpenCloud).",
                    ),
                    Commande(
                        "docker network inspect fichiers >/dev/null 2>&1 "
                        "|| docker network create fichiers",
                        legende="Crée la famille de réseau « fichiers » si elle n'existe pas déjà (idempotent).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/radicale/config", _RADICALE_CONFIG,
                        legende="Écrit la configuration de Radicale (authentification déléguée à OpenCloud, pas d'interface web).",
                        ecraser=False,
                    ),
                    _ecrire(
                        "__STACKS_DIR__/radicale/compose.yaml", _COMPOSE_RADICALE,
                        legende="Écrit le compose.yaml de Radicale (aucun port publié, famille de réseau « fichiers » avec OpenCloud).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/radicale/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre Radicale.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/opencloud/config/proxy.yaml", _PROXY_YAML_OPENCLOUD,
                        legende="Ajoute au dossier de configuration d'OpenCloud (déjà monté par son compose) les routes vers Radicale, sans toucher au compose lui-même.",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/opencloud/compose.yaml restart opencloud",
                        legende="Redémarre OpenCloud pour qu'il relise sa configuration et prenne en compte les nouvelles routes.",
                    ),
                ),
                verification="test -f __STACKS_DIR__/opencloud/config/proxy.yaml",
            ),
            # ══ 6. Site web : WordPress ═════════════════════════════════════
            Etape(
                etape_id="wordpress",
                logiciel="wordpress",
                titre="Installer WordPress (optionnel)",
                optionnelle=True,
                requiert=("dockge",),
                section="Site web (blog, vitrine)",
                essentiel=(
                    "On installe **WordPress**, l'outil le plus répandu pour faire un site : "
                    "blog, vitrine ou petite boutique, géré depuis une interface "
                    "d'administration, sans écrire de code."
                ),
                explication=(
                    "**À quoi ça sert ?** Publier un blog ou un site vitrine avec une "
                    "interface d'administration complète (pages, articles, médias, "
                    "thèmes, extensions) — le format le plus documenté et le plus "
                    "répandu pour ce besoin.\n\n"
                    "**Ce qu'il remplace :** un hébergement mutualisé WordPress payant, "
                    "ou un site statique écrit à la main quand vous voulez publier "
                    "sans toucher au code à chaque article.\n\n"
                    "**Pourquoi on pourrait s'en passer — le coût, assumé :** "
                    "WordPress est une cible très visible sur Internet (c'est la "
                    "popularité même du logiciel qui attire les tentatives "
                    "automatisées) : gardez ses mises à jour à jour (page Mises à "
                    "jour de cette appli couvre les images Docker, pas les extensions "
                    "WordPress elles-mêmes — celles-ci se mettent à jour depuis "
                    "l'administration WordPress), et limitez les extensions à "
                    "l'essentiel. Si votre besoin est un site figé de quelques pages "
                    "sans publication régulière, un site statique (hors périmètre de "
                    "ce catalogue) demande moins d'entretien dans la durée.\n\n"
                    "**Une stack à deux conteneurs + `.env` :** l'application "
                    "`wordpress` et sa base `db` (MariaDB) — même patron que "
                    "Nextcloud. Le mot de passe de la base vit dans un fichier `.env` "
                    "séparé (généré), référencé par le compose via "
                    "`${MYSQL_PASSWORD}`.\n\n"
                    "**Derrière NPM, pas de port publié :** seul le service "
                    "`wordpress` rejoint le réseau `web` ; la base reste interne. "
                    "On l'atteint via un hôte proxy NPM (fiche [Publier un service "
                    "avec NPM](fiche:usage_npm)) en visant le conteneur `wordpress`, "
                    "port `80` (le port interne de l'image `-apache`), "
                    "**pas** en `http://__HOST_LAN__:port`. La commande de création "
                    "du réseau `web` est **idempotente** : elle ne le recrée pas "
                    "s'il existe déjà (créé au début du parcours Docker).\n\n"
                    "**Premier accès :** ouvrez l'hôte proxy créé dans NPM — "
                    "WordPress affiche son assistant d'installation (langue, titre du "
                    "site, compte administrateur) au tout premier chargement.\n\n"
                    "**Un troisième fichier, `uploads.ini` :** PHP limite les envois à "
                    "**2 Mo** par défaut — la médiathèque refuserait la moindre photo "
                    "de téléphone, avec un message qui ne dit pas quoi faire. Ce "
                    "fichier monte la limite à **128 Mo** et il est écrit **avant** le "
                    "démarrage : si le fichier n'existait pas au premier `up -d`, "
                    "Docker créerait un **dossier** à sa place et PHP l'ignorerait."
                ),
                aller_plus_loin=(
                    "**Changer la limite d'envoi :** ouvrez "
                    "`__STACKS_DIR__/wordpress/uploads.ini` — page **Console → "
                    "« Éditer un fichier… »** — ajustez `upload_max_filesize` **et** "
                    "`post_max_size` (PHP retient la plus petite des deux, et "
                    "`memory_limit` doit rester au-dessus), puis redémarrez la stack "
                    "dans Dockge : PHP ne relit sa configuration qu'au démarrage. "
                    "Contrôlez le résultat dans WordPress : **Outils → Santé du site "
                    "→ Informations → Serveur**, ligne « Taille maximale de "
                    "téléversement ». Une limite très haute n'est pas gratuite : une "
                    "extension mal réglée peut alors saturer le disque en une "
                    "requête.\n\n"
                    "**Sauvegarder WordPress, c'est sauvegarder plusieurs choses :** "
                    "les fichiers du site (`./data`, thèmes/extensions/médias compris), "
                    "la base MariaDB (`./db`), le fichier `.env` et `uploads.ini`. "
                    "Sauvegarder le seul "
                    "conteneur ne suffit jamais — les données vivent dans les "
                    "[volumes](lexique:volume). Déclarez ces dossiers comme sources "
                    "dès l'installation (page Sauvegardes)."
                ),
                aide_echec=(
                    "WordPress ne répond pas ? Vérifiez dans Dockge que les deux "
                    "conteneurs `wordpress` et `db` sont bien « running », et que le "
                    "réseau `web` existe (`docker network ls`). « Erreur d'établissement "
                    "de connexion à la base de données » ? La base MariaDB met parfois "
                    "quelques secondes à s'initialiser au tout premier démarrage : "
                    "patientez puis rafraîchissez."
                ),
                bilan=(
                    "WordPress est déployé (aucun port publié). Créez son hôte proxy "
                    "dans NPM (conteneur `wordpress`, port `80`) pour l'atteindre, "
                    "puis suivez l'assistant d'installation "
                    "affiché au premier chargement. Pensez à déclarer `./data`, `./db` "
                    "et `.env` dans vos sauvegardes avant d'y publier quoi que ce soit "
                    "d'important."
                ),
                check=stack_en_marche("wordpress", "wordpress", "wordpress-db"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/wordpress",
                        legende="Crée le dossier dédié à la stack WordPress.",
                    ),
                    Commande(
                        "docker network inspect web >/dev/null 2>&1 "
                        "|| docker network create web",
                        legende="Crée la famille de réseau « web » si elle n'existe pas déjà (idempotent).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/wordpress/compose.yaml", _COMPOSE_WORDPRESS,
                        legende="Écrit le compose.yaml de WordPress (2 conteneurs, aucun port publié, derrière NPM).",
                        ecraser=False,
                    ),
                    _ecrire(
                        "__STACKS_DIR__/wordpress/.env", _ENV_WORDPRESS,
                        legende="Écrit le .env (mots de passe de la base, générés).",
                        ecraser=False,
                    ),
                    _ecrire(
                        "__STACKS_DIR__/wordpress/uploads.ini", _UPLOADS_INI_WORDPRESS,
                        legende=(
                            "Écrit uploads.ini : relève à 128 Mo la limite d'envoi de "
                            "PHP (2 Mo par défaut), AVANT le démarrage."
                        ),
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/wordpress/compose.yaml up -d",
                        timeout=1200,
                        legende="Télécharge les images et démarre WordPress et MariaDB.",
                    ),
                ),
                verification="test -f __STACKS_DIR__/wordpress/compose.yaml",
            ),
            # ══ 7. Vaultwarden ══════════════════════════════════════════════
            Etape(
                etape_id="vaultwarden",
                logiciel="vaultwarden",
                titre="Installer Vaultwarden (optionnel)",
                sous_titre="Votre coffre fort de mots de passe",
                optionnelle=True,
                requiert=("dockge",),
                section="Utilitaires serveur courants",
                essentiel=(
                    "On installe **Vaultwarden**, un gestionnaire de mots de passe compatible"
                    " Bitwarden : vos mots de passe restent chez vous plutôt que chez un "
                    "tiers. Il **exige le HTTPS** : il se publie derrière NPM ou Pangolin, "
                    "sans port ouvert."
                ),
                explication=(
                    "**À quoi ça sert ?** Un coffre-fort de mots de passe "
                    "synchronisé entre vos appareils (extensions navigateur, "
                    "applications mobiles Bitwarden, en pointant leur serveur "
                    "vers le vôtre), chiffré de bout en bout.\n\n"
                    "**Ce qu'il remplace :** un service commercial (Bitwarden "
                    "Cloud, 1Password…) — vous gardez la maîtrise complète des "
                    "données, sans abonnement.\n\n"
                    "**Pourquoi on pourrait s'en passer :** **la contrepartie "
                    "est une responsabilité, pas une ressource.** Si ce serveur "
                    "meurt sans sauvegarde à jour, ce sont **tous vos mots de "
                    "passe** qui disparaissent d'un coup — un risque qu'un "
                    "service commercial géré par quelqu'un d'autre ne vous fait "
                    "pas courir. **N'installez cette entrée qu'après avoir lu "
                    "les pages Sauvegardes et Restauration de cette appli**, et "
                    "déclarez son dossier `./data` comme source de sauvegarde "
                    "dès l'installation terminée — pas plus tard.\n\n"
                    "**`ADMIN_TOKEN`** protège le panneau d'administration "
                    "(`/admin`) : généré par l'assistant (`__ALEA__`), jamais en "
                    "dur dans le compose.\n\n"
                    "**Pourquoi obligatoirement derrière NPM :** les clients "
                    "Bitwarden (extensions de navigateur, applications mobiles) "
                    "refusent de déchiffrer un coffre servi en `http://` — la "
                    "cryptographie du navigateur exige un contexte HTTPS "
                    "sécurisé. Vaultwarden ne publie donc aucun port : le "
                    "conteneur rejoint le réseau `coffre` et on l'atteint via un "
                    "hôte proxy NPM (fiche [Publier un service avec "
                    "NPM](fiche:usage_npm)) en visant `vaultwarden:80`, avec un "
                    "certificat HTTPS. Pensez à **activer le support WebSocket** "
                    "dans l'hôte NPM pour la synchronisation en temps réel.\n\n"
                    "**Accès depuis l'extérieur :** votre coffre est un secret "
                    "sensible — plutôt que de l'exposer sur Internet, préférez un "
                    "[VPN](lexique:vpn) d'accès distant → [parcours **VPN "
                    "d'accès distant**](fiche:acces_services)."
                ),
                aide_echec=(
                    "« Invitations désactivées » à la création du compte ? "
                    "C'est le comportement par défaut au-delà du premier compte "
                    "administrateur — voir la documentation Vaultwarden pour "
                    "autoriser d'autres inscriptions si besoin."
                ),
                bilan=(
                    "Vaultwarden est déployé (aucun port publié). Créez son hôte "
                    "proxy dans NPM en visant `vaultwarden:80`, avec votre "
                    "domaine et un certificat HTTPS — sans quoi les clients "
                    "Bitwarden refuseront de se connecter. Avant d'y stocker un "
                    "seul mot de passe réel : vérifiez que `./data` est bien "
                    "inclus dans vos sauvegardes."
                ),
                check=stack_en_marche("vaultwarden", "vaultwarden"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/vaultwarden",
                        legende="Crée le dossier dédié à la stack Vaultwarden.",
                    ),
                    Commande(
                        "docker network inspect coffre >/dev/null 2>&1 "
                        "|| docker network create coffre",
                        legende="Crée la famille de réseau « coffre » si elle n'existe pas déjà (idempotent).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/vaultwarden/compose.yaml", _COMPOSE_VAULTWARDEN,
                        legende="Écrit le compose.yaml de Vaultwarden (aucun port publié, derrière NPM ; jeton d'admin généré).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/vaultwarden/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre Vaultwarden.",
                    ),
                ),
                verification="test -f __STACKS_DIR__/vaultwarden/compose.yaml",
            ),
            # ══ 7bis. listmonk (déplacé du parcours de base le 11/09/2026) ═══
            Etape(
                etape_id="listmonk",
                logiciel="listmonk",
                titre="Installer listmonk (optionnel)",
                sous_titre="Listes de diffusion et newsletters auto-hébergées",
                optionnelle=True,
                requiert=("dockge",),
                section="Utilitaires serveur courants",
                essentiel=(
                    "On installe **listmonk**, pour gérer des listes de diffusion et envoyer "
                    "des newsletters depuis votre serveur. Deux conteneurs (l'application et "
                    "sa base PostgreSQL), à publier ensuite avec **NPM ou Pangolin**."
                ),
                explication=(
                    "### Une architecture en plusieurs services\n\n"
                    "Deux [conteneurs](lexique:conteneur) : **listmonk** "
                    "(l'application) et **PostgreSQL** (les abonnés, listes et "
                    "campagnes), chacun avec sa responsabilité, assemblés par "
                    "Docker mais gardés séparés — le modèle de la quasi-"
                    "totalité des applications un peu complètes.\n\n"
                    "### Le fichier `.env`\n\n"
                    "Le mot de passe de la base vit **une seule fois** dans le "
                    "`.env` (`POSTGRES_PASSWORD`), et le compose le référence "
                    "des deux côtés — base ET application — via "
                    "`${POSTGRES_PASSWORD}`. Ce fichier, écrit par root, est "
                    "confié au groupe `docker` en lecture seule (`chmod "
                    "640`) : `docker compose`, lancé sans `sudo`, doit "
                    "pouvoir le lire, les autres comptes du serveur non. Le "
                    "groupe `docker` n'y gagne rien : il équivaut déjà à "
                    "root.\n\n"
                    "### Une base qui s'installe et se met à jour toute seule\n\n"
                    "listmonk gère lui-même son schéma de base, à **chaque** "
                    "démarrage du conteneur — encapsulé dans la commande du "
                    "service : `--install --idempotent --yes && --upgrade "
                    "--yes`, puis le démarrage normal. Rien à rejouer à la "
                    "main, y compris après une mise à jour d'image.\n\n"
                    "### Pas de port publié\n\n"
                    "listmonk ne publie **aucun port** : il rejoint la famille "
                    "`web` (sa base Postgres reste interne à la stack) — "
                    "publiez-le en visant le conteneur `listmonk` sur le port "
                    "9000, via un hôte proxy NPM (fiche [Publier un service "
                    "avec NPM](fiche:usage_npm)) ou une ressource Pangolin "
                    "(fiche [Publier un service avec "
                    "Pangolin](fiche:usage_pangolin)) — l'un ou l'autre, pas "
                    "besoin des deux.\n\n"
                    "### Contrepartie\n\n"
                    "Deux conteneurs à tenir à jour plutôt qu'un, et un mot de "
                    "passe de base à garder dans vos sauvegardes : la page "
                    "**Sauvegardes → Mes applications** propose sa déclaration une "
                    "fois listmonk détecté en ligne."
                ),
                aide_echec=(
                    "Si listmonk ne démarre pas : consultez les logs du "
                    "conteneur `listmonk` dans Dockge — l'installation/"
                    "migration de la base s'y déroule à chaque démarrage, une "
                    "erreur y apparaît directement."
                ),
                bilan=(
                    "listmonk est en ligne (aucun port publié). Publiez-le via "
                    "un hôte proxy NPM ou une ressource Pangolin, en visant "
                    "`listmonk:9000`. Ajoutez ensuite son dossier `uploads` "
                    "**et** sa base à vos sauvegardes (page **Sauvegardes**)."
                ),
                check=stack_en_marche("listmonk", "listmonk-db", "listmonk"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/listmonk",
                        legende="Crée le dossier dédié à la stack listmonk.",
                    ),
                    Commande(
                        "docker network inspect web >/dev/null 2>&1 "
                        "|| docker network create web",
                        legende="Crée la famille de réseau « web » si elle n'existe pas déjà (idempotent).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/listmonk/compose.yaml", _COMPOSE_LISTMONK,
                        legende="Écrit le compose.yaml de listmonk (aucun port publié, derrière NPM ou Pangolin).",
                        ecraser=False,
                    ),
                    _ecrire(
                        "__STACKS_DIR__/listmonk/.env", _ENV_LISTMONK,
                        legende="Écrit le .env (mot de passe de base généré, partagé par les deux services).",
                        ecraser=False,
                    ),
                    Commande(
                        "sudo chgrp docker __STACKS_DIR__/listmonk/.env",
                        legende="Confie le .env au groupe docker : docker compose, lancé sans sudo, doit pouvoir le lire.",
                    ),
                    Commande(
                        "sudo chmod 640 __STACKS_DIR__/listmonk/.env",
                        legende="Ferme le .env aux autres comptes du serveur (lecture : root et groupe docker).",
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/listmonk/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge les images et démarre listmonk et sa base de données.",
                    ),
                ),
                verification="test -f __STACKS_DIR__/listmonk/compose.yaml",
            ),
            # ══ 8. OmniTools ════════════════════════════════════════════════
            Etape(
                etape_id="omnitools",
                logiciel="omnitools",
                titre="Installer OmniTools (optionnel)",
                sous_titre="Une boîte à outils web tout-en-un",
                optionnelle=True,
                requiert=("dockge",),
                section="Utilitaires serveur courants",
                essentiel=(
                    "On installe **OmniTools**, une quarantaine de petits outils du quotidien"
                    " (conversions, texte, images, dates…) sur une seule page. Tout se passe "
                    "**dans votre navigateur** : aucun compte, et aucune donnée ne quitte "
                    "votre réseau."
                ),
                explication=(
                    "**À quoi ça sert ?** Ces petits gestes qu'on fait dix fois "
                    "par semaine sur un site trouvé au hasard : convertir une "
                    "image en base64, formater du JSON, générer un mot de passe, "
                    "changer la casse d'un texte, calculer une différence de "
                    "dates… OmniTools les réunit, hors ligne une fois la page "
                    "chargée.\n\n"
                    "**Ce qu'il remplace :** la nuée de sites d'outils en ligne "
                    "(souvent couverts de publicités) sur lesquels on colle "
                    "parfois, sans y penser, un fragment de fichier ou une valeur "
                    "sensible. Ici rien ne part chez un tiers.\n\n"
                    "**Pourquoi on pourrait s'en passer — le coût, ici, est "
                    "presque nul :** l'image est minuscule (~28 Mo), sans base ni "
                    "volume, et l'application ne stocke rien. **La seule "
                    "contrepartie** est d'entretenir un conteneur de plus pour un "
                    "besoin qu'un site public couvrirait aussi — mais c'est "
                    "justement l'intérêt : garder ces manipulations chez vous "
                    "plutôt que de les confier à un service inconnu.\n\n"
                    "**Rien à sauvegarder :** OmniTools est [sans "
                    "état](lexique:volume) — aucune donnée à déclarer dans vos "
                    "sauvegardes, le conteneur se recrée à l'identique.\n\n"
                    "**Derrière NPM, pas de port publié :** le conteneur rejoint "
                    "le réseau `bureautique` et on l'atteint via un hôte proxy NPM "
                    "(fiche [Publier un service avec NPM](fiche:usage_npm)) en "
                    "visant le service **`omni-tools`** sur le port **80**. Pour "
                    "y accéder **depuis l'extérieur** sans publier le service, "
                    "passez par un [VPN](lexique:vpn) d'accès distant → [parcours "
                    "**VPN d'accès distant**](fiche:acces_services)."
                ),
                aller_plus_loin=(
                    "OmniTools est une application **entièrement côté client** : "
                    "le serveur ne fait que livrer une page web statique, et tous "
                    "les calculs (conversions, hachages, redimensionnements "
                    "d'images) se déroulent dans votre navigateur. C'est pourquoi "
                    "il n'a besoin ni de base de données, ni de volume, ni de "
                    "secret."
                ),
                aide_echec=(
                    "OmniTools ne répond pas via NPM ? Vérifiez dans Dockge que le "
                    "conteneur `omni-tools` est bien démarré, et que l'hôte proxy "
                    "vise bien `omni-tools:80` sur le réseau `bureautique`."
                ),
                bilan=(
                    "OmniTools est déployé (aucun port publié). Créez son hôte "
                    "proxy dans NPM en visant `omni-tools:80`. Rien à sauvegarder : "
                    "l'application ne conserve aucune donnée."
                ),
                check=stack_en_marche("omnitools", "omni-tools"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/omnitools",
                        legende="Crée le dossier dédié à la stack OmniTools.",
                    ),
                    Commande(
                        "docker network inspect bureautique >/dev/null 2>&1 "
                        "|| docker network create bureautique",
                        legende="Crée la famille de réseau « bureautique » si elle n'existe pas déjà (idempotent).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/omnitools/compose.yaml", _COMPOSE_OMNITOOLS,
                        legende="Écrit le compose.yaml d'OmniTools (aucun port publié, derrière NPM ; ni volume ni secret).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/omnitools/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre OmniTools.",
                    ),
                ),
                verification="test -f __STACKS_DIR__/omnitools/compose.yaml",
            ),
            # ══ Mailpit ═════════════════════════════════════════════════════
            Etape(
                etape_id="mailpit",
                logiciel="mailpit",
                titre="Installer Mailpit (optionnel)",
                sous_titre="Une boîte aux lettres pour tous les mails du serveur",
                optionnelle=True,
                requiert=("dockge",),
                section="Utilitaires serveur courants",
                essentiel=(
                    "On installe **Mailpit**, une boîte aux lettres qui **reçoit sans "
                    "envoyer** : vos applications (Rallly, Uptime Kuma, Nextcloud, "
                    "Vaultwarden…) lui confient leurs e-mails, et vous les lisez tous au même"
                    " endroit. Plus besoin d'un compte mail extérieur par application."
                ),
                explication=(
                    "**À quoi ça sert ?** Beaucoup d'applications veulent un "
                    "serveur d'envoi (SMTP) : codes de connexion, alertes, "
                    "réinitialisations de mot de passe. Sans lui, elles "
                    "refusent certaines fonctions. Mailpit leur en donne un, "
                    "interne au serveur : elles lui envoient, il garde. Vous "
                    "lisez les mails dans son interface, que l'application "
                    "ouvre pour vous.\n\n"
                    "**Ce qu'il remplace :** un identifiant SMTP de votre "
                    "fournisseur recopié dans chaque application. Ici, aucune "
                    "application ne connaît de mot de passe mail. Si un jour "
                    "vous voulez qu'une partie des mails sorte vraiment, "
                    "Mailpit seul s'en charge (voir « pour aller plus loin »).\n\n"
                    "**Rien ne sort, et c'est voulu.** Tel qu'installé ici, "
                    "Mailpit n'envoie **aucun** mail hors du serveur. Les "
                    "applications, elles, croient l'avoir envoyé : un "
                    "utilisateur qui demande « mot de passe oublié » ne "
                    "recevra rien, c'est à vous de lire le lien dans Mailpit "
                    "et de le lui transmettre — ou de configurer le relais.\n\n"
                    "### Brancher vos applications\n\n"
                    "Partout, les mêmes réglages :\n\n"
                    "- **Serveur (hôte) :** `mailpit`\n"
                    "- **Port :** `1025`\n"
                    "- **Chiffrement :** aucun (ni SSL/TLS, ni STARTTLS)\n"
                    "- **Identifiant et mot de passe :** vides — ou "
                    "n'importe lesquels si l'application en exige : Mailpit "
                    "accepte tout\n"
                    "- **Adresse d'expédition :** libre, par exemple "
                    "`kuma@mon-serveur.local`\n\n"
                    "Le nom `mailpit` ne fonctionne que pour une application "
                    "**membre de la famille de réseau `mail`**. C'est voulu : "
                    "Mailpit accepte n'importe quel identifiant, seules les "
                    "applications que vous y branchez doivent pouvoir lui "
                    "écrire. Pour en brancher une, ouvrez sa stack dans Dockge "
                    "et ajoutez `- mail` sous le `networks:` de son service "
                    "principal, puis, en bas du fichier, `mail:` avec "
                    "`external: true` sous `networks:` ; **Deploy**. Uptime "
                    "Kuma, lui, est déjà membre de toutes les familles.\n\n"
                    "**Rallly** — dans son `.env` (Dockge, stack **rallly**) : "
                    "`SMTP_HOST=mailpit`, `SMTP_PORT=1025`, "
                    "`SMTP_SECURE=false`, et `SMTP_USER=` **et** `SMTP_PWD=` "
                    "vides tous les deux (Rallly refuse l'un sans l'autre), "
                    "puis **Deploy**. Les codes de connexion arrivent dans "
                    "Mailpit : lisez-les là.\n\n"
                    "**Uptime Kuma** — Paramètres → Notifications → **Créer "
                    "une notification**, type **Email (SMTP)** : « Nom d'hôte "
                    "/ adresse IP » `mailpit`, port `1025`, sécurité « Aucun / "
                    "STARTTLS (25, 587) », nom d'utilisateur et mot de passe "
                    "vides. « Depuis l'adresse » est obligatoire (par exemple "
                    "`kuma@mon-serveur.local`), « Vers l'adresse » est la "
                    "vôtre. Le bouton **Tester** doit faire apparaître un mail "
                    "dans Mailpit.\n\n"
                    "**Nextcloud** — Paramètres d'administration → Paramètres "
                    "de base → Serveur e-mail : mode **SMTP**, chiffrement "
                    "**Aucun/STARTTLS** (Mailpit ne propose pas STARTTLS : "
                    "l'envoi se fait en clair, sur le réseau Docker), serveur "
                    "`mailpit` port `1025`, sans authentification. **Envoyer un "
                    "e-mail** pour tester : il part vers l'adresse renseignée "
                    "dans vos paramètres personnels.\n\n"
                    "**Vaultwarden** — dans son compose (Dockge, stack "
                    "**vaultwarden**), sous `environment:`, ajoutez "
                    "`- SMTP_HOST=mailpit`, `- SMTP_PORT=1025`, "
                    "`- SMTP_SECURITY=off` et `- SMTP_FROM=vaultwarden@mon-"
                    "serveur.local`, puis **Deploy**.\n\n"
                    "### Ne branchez pas listmonk\n\n"
                    "**listmonk doit garder son propre serveur d'envoi.** Il "
                    "envoie des newsletters, souvent à des centaines "
                    "d'adresses d'un coup. Branché sur Mailpit, il "
                    "afficherait la campagne comme **envoyée** alors que "
                    "personne ne l'a reçue, et chaque exemplaire remplirait "
                    "Mailpit (1 000 mails au plus, les plus anciens sont "
                    "effacés) — vos vraies alertes disparaîtraient sous les "
                    "newsletters. Même avec un relais, ce serait un "
                    "intermédiaire de plus, qui garde une copie de tout.\n\n"
                    "**Pourquoi on pourrait s'en passer — la contrepartie :** "
                    "un conteneur de plus, très léger (quelques dizaines de "
                    "Mo), mais surtout **une interface qui contient tous les "
                    "mails du serveur** : codes de connexion, liens de "
                    "réinitialisation. Elle est protégée par un mot de passe "
                    "et n'écoute que sur le serveur : l'application l'ouvre "
                    "par SSH, chez vous comme à distance (avec le "
                    "[VPN](lexique:vpn) du parcours [**Ouvrir ses "
                    "services**](fiche:acces_services)), jamais par une "
                    "publication NPM. Et si vos applications envoient déjà "
                    "leurs mails par un vrai fournisseur sans souci, Mailpit "
                    "n'apporte rien de plus.\n\n"
                    "**Rien d'indispensable à sauvegarder :** les mails "
                    "retenus sont des copies de passage (30 jours au plus), "
                    "et la configuration tient dans le compose et le `.env`.\n\n"
                    + bloc_ouvrir_par_l_appli("mailpit", 8025, "Mailpit")
                ),
                aller_plus_loin=(
                    "### Le mot de passe de l'interface\n\n"
                    "Identifiant `admin`, mot de passe généré à "
                    "l'installation. Il est rangé dans le fichier `ui-auth` "
                    "de la stack — lisez-le depuis le terminal de l'appli :\n\n"
                    "```bash\n"
                    "cat __STACKS_DIR__/mailpit/ui-auth\n"
                    "```\n\n"
                    "Pour le changer, remplacez ce qui suit `admin:` dans ce "
                    "fichier (`sudo nano __STACKS_DIR__/mailpit/ui-auth`), "
                    "puis **redémarrez** la stack dans Dockge : Mailpit ne "
                    "relit ce fichier qu'au démarrage.\n\n"
                    "### Faire sortir certains mails (relais)\n\n"
                    "Rien n'est relayé à l'installation. Pour brancher "
                    "Mailpit sur un vrai serveur SMTP (celui de votre "
                    "fournisseur de messagerie), ouvrez le `.env` de la stack "
                    "**mailpit** dans Dockge, ajoutez ces lignes en les "
                    "adaptant, puis **Deploy** :\n\n"
                    "```\n"
                    f"{_RELAIS_MAILPIT}\n"
                    "```\n\n"
                    "- `OVERRIDE_FROM` remplace l'expéditeur au moment de "
                    "l'envoi : les fournisseurs refusent souvent une adresse "
                    "comme `kuma@mon-serveur.local` qui n'est pas la vôtre.\n"
                    "- `ALLOWED_RECIPIENTS` limite les destinataires "
                    "autorisés (ici, le domaine `exemple.fr`). Gardez les "
                    "apostrophes : elles protègent le `$` et le `\\.` de "
                    "l'expression.\n\n"
                    "Avec ces lignes, **rien ne part encore tout seul** : "
                    "chaque mail retenu affiche un bouton **Release** dans "
                    "l'interface, qui l'envoie vers le destinataire de votre "
                    "choix. C'est le tri à la main.\n\n"
                    "Pour qu'une partie parte **automatiquement**, ajoutez une "
                    "règle sur le destinataire — par exemple tout ce qui vous "
                    "est adressé :\n\n"
                    "```\n"
                    "MP_SMTP_RELAY_MATCHING='^vous@exemple\\.fr$'\n"
                    "```\n\n"
                    "Le tri se fait **sur le destinataire, jamais sur "
                    "l'application** : impossible de dire « laisse passer "
                    "Rallly mais pas Kuma ». Il existe aussi "
                    "`MP_SMTP_RELAY_ALL=true`, qui relaie tout — Mailpit ne "
                    "sert alors plus qu'à garder une copie.\n\n"
                    "Un relais met un vrai mot de passe dans le `.env` : il "
                    "reste lisible par root et le groupe `docker` seulement."
                ),
                aide_echec=(
                    "Une application n'arrive pas à envoyer ? Vérifiez dans "
                    "Dockge que son conteneur a rejoint la famille `mail` (sans "
                    "elle, le nom `mailpit` est inconnu), et qu'elle n'essaie "
                    "pas de chiffrer : SSL/TLS et STARTTLS doivent être "
                    "désactivés. L'interface ne s'ouvre pas : vérifiez que le "
                    "conteneur `mailpit` tourne, et ouvrez-la depuis "
                    "l'application (une adresse `http://<IP>:8025` ne répond "
                    "pas, c'est voulu)."
                ),
                bilan=(
                    "Mailpit est en ligne : interface à ouvrir depuis "
                    "l'application, identifiant "
                    "`admin`, mot de passe dans `__STACKS_DIR__/mailpit/ui-auth`. "
                    "Branchez vos applications sur `mailpit:1025` sans "
                    "chiffrement — sauf listmonk. Aucun mail ne sort tant que "
                    "vous n'avez pas configuré de relais."
                ),
                check=stack_en_marche("mailpit", "mailpit"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/mailpit/data",
                        legende="Crée le dossier dédié à la stack Mailpit (avec son sous-dossier data).",
                    ),
                    Commande(
                        "docker network inspect mail >/dev/null 2>&1 "
                        "|| docker network create mail",
                        legende="Crée la famille de réseau « mail » si elle n'existe pas déjà (idempotent).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/mailpit/compose.yaml", _COMPOSE_MAILPIT,
                        legende="Écrit le compose.yaml de Mailpit (interface limitée au serveur, port SMTP jamais publié).",
                        ecraser=False,
                    ),
                    _ecrire(
                        "__STACKS_DIR__/mailpit/ui-auth", _UI_AUTH_MAILPIT,
                        legende="Écrit le fichier de mot de passe de l'interface (compte admin, mot de passe généré).",
                        ecraser=False,
                    ),
                    Commande(
                        "sudo chgrp docker __STACKS_DIR__/mailpit/ui-auth",
                        legende="Confie le fichier de mot de passe au groupe docker, pour le lire sans sudo.",
                    ),
                    Commande(
                        "sudo chmod 640 __STACKS_DIR__/mailpit/ui-auth",
                        legende="Ferme le fichier de mot de passe aux autres comptes du serveur.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/mailpit/.env", _ENV_MAILPIT,
                        legende="Écrit le .env, vide : aucun relais, aucun mail ne sort du serveur.",
                        ecraser=False,
                    ),
                    Commande(
                        "sudo chgrp docker __STACKS_DIR__/mailpit/.env",
                        legende="Confie le .env au groupe docker : docker compose, lancé sans sudo, doit pouvoir le lire.",
                    ),
                    Commande(
                        "sudo chmod 640 __STACKS_DIR__/mailpit/.env",
                        legende="Ferme le .env aux autres comptes du serveur (il recevra les identifiants du relais).",
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/mailpit/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre Mailpit.",
                    ),
                ),
                verification="test -f __STACKS_DIR__/mailpit/compose.yaml",
            ),
            # ══ ntfy ════════════════════════════════════════════════════════
            Etape(
                etape_id="ntfy",
                logiciel="ntfy",
                titre="Installer ntfy (optionnel)",
                sous_titre="Les alertes du serveur, sur votre téléphone",
                optionnelle=True,
                requiert=("dockge",),
                section="Utilitaires serveur courants",
                essentiel=(
                    "On installe **ntfy**, un service de notifications : vos "
                    "applications lui envoient un message, et l'application ntfy de "
                    "votre téléphone l'affiche aussitôt. Avec **Uptime Kuma**, c'est "
                    "la façon la plus simple d'apprendre qu'un service est tombé. "
                    "Rien n'est lisible sans le compte créé à l'installation."
                ),
                explication=(
                    "**À quoi ça sert ?** Uptime Kuma voit qu'un service ne répond "
                    "plus, mais il faut encore que **vous** le sachiez. ntfy est ce "
                    "« dernier kilomètre » : Kuma (ou Seerr, Radarr…) publie un "
                    "message dans un **sujet** (par exemple `alertes`), et votre "
                    "téléphone, abonné à ce sujet, sonne.\n\n"
                    "**Ce qu'il remplace :** Pushover, Pushbullet, un robot "
                    "Telegram, ou le service public ntfy.sh, où n'importe qui peut "
                    "lire un sujet dont il devine le nom. Ici, tout reste chez "
                    "vous et rien n'est lisible sans compte.\n\n"
                    "### Ce qui est installé\n\n"
                    "- **Aucun accès sans compte.** ntfy est ouvert à tous par "
                    "défaut ; ici, personne ne lit ni n'écrit sans identifiant. "
                    "L'installation crée un compte **`admin`**, avec un mot de "
                    "passe généré par l'application (voir « Pour aller plus "
                    "loin » pour le lire).\n"
                    "- **Aucun port publié.** ntfy rejoint la [famille de "
                    "réseau](lexique:reseau-docker) `mail`, comme Mailpit : celle "
                    "des services qui reçoivent les messages de vos applications. "
                    "Uptime Kuma, membre de toutes les familles, le joint déjà "
                    "par son nom. Sachez que ntfy y côtoie **toutes** les "
                    "applications que vous avez branchées sur Mailpit (Nextcloud, "
                    "Vaultwarden…) : elles peuvent l'atteindre, et lui les "
                    "atteindre, sur le réseau interne. Chacune garde son propre "
                    "mot de passe, et la plupart sont publiées elles aussi : le "
                    "risque est modeste, mais ce réseau n'isole pas ntfy des "
                    "autres.\n\n"
                    "### Le téléphone doit pouvoir le joindre\n\n"
                    "C'est la seule différence avec une interface "
                    "d'administration, qui n'écoute que sur le serveur : votre "
                    "téléphone, lui, est dehors. Il faut donc **publier ntfy** "
                    "comme un service ordinaire, en HTTPS :\n\n"
                    "- **NPM** (fiche [Publier un service avec "
                    "NPM](fiche:usage_npm)) : hôte proxy vers `ntfy`, port `80`, "
                    "certificat HTTPS, et **support WebSocket activé** (le "
                    "téléphone garde une connexion ouverte pour recevoir tout de "
                    "suite). Si vous êtes sur la voie avec Authelia, **ne mettez "
                    "pas Authelia devant ntfy** : l'application du téléphone ne "
                    "sait pas passer cette page de connexion. ntfy a déjà son "
                    "propre mot de passe.\n"
                    "- **Pangolin** : une ressource vers `ntfy`, port `80`, avec "
                    "l'**authentification de Pangolin désactivée** pour cette "
                    "ressource, pour la même raison.\n"
                    "- **VPN seul** : si votre téléphone reste branché au "
                    "[VPN](lexique:vpn), une adresse NPM limitée au réseau local "
                    "ou au VPN suffit. Les alertes arrivent seulement quand le "
                    "VPN est actif ; ntfy garde les messages 12 heures et les "
                    "livre au retour.\n\n"
                    "L'adresse publique choisie va dans le `.env` de la stack "
                    "(`NTFY_BASE_URL`, préremplie en `https://ntfy.__DOMAINE__`) : "
                    "corrigez-la dans Dockge si vous en prenez une autre. Si elle "
                    "finit par `exemple.fr`, l'application ne connaissait pas "
                    "votre domaine (voie « VPN seul ») : c'est une valeur par "
                    "défaut, à remplacer.\n\n"
                    "### Sur le téléphone\n\n"
                    "Installez l'application **ntfy** (Android ou iPhone). Dans "
                    "ses paramètres, ajoutez votre serveur et le compte `admin`, "
                    "puis **abonnez-vous** au sujet `alertes` en choisissant votre "
                    "serveur, pas ntfy.sh. Sur Android, laissez la "
                    "« livraison instantanée » active : c'est elle qui fait sonner "
                    "le téléphone sans attendre. Sur iPhone, lisez « Pour aller "
                    "plus loin ».\n\n"
                    "### Brancher Uptime Kuma\n\n"
                    "Paramètres → Notifications → **Créer une notification**, "
                    "type **ntfy** :\n\n"
                    "- **URL du serveur :** `http://ntfy` (le nom du conteneur : "
                    "Kuma le joint sans passer par Internet, et sans le topic au "
                    "bout)\n"
                    "- **Topic ntfy :** `alertes`\n"
                    "- **Méthode d'authentification :** « Jeton d'accès », avec un "
                    "jeton créé pour Kuma (voir « Pour aller plus loin »), ou "
                    "« Nom d'utilisateur et mot de passe » avec le compte "
                    "`admin`\n"
                    "- **Priorité :** `5` pour qu'une panne passe le mode "
                    "silencieux, sinon `4`\n\n"
                    "Cochez « Appliquer sur toutes les sondes existantes », puis "
                    "**Tester** : un message doit arriver sur le téléphone. Sans "
                    "lien avec les sondes, Kuma verrait la panne mais resterait "
                    "muet.\n\n"
                    "### Les autres applications qui savent l'utiliser\n\n"
                    "Vérifié dans leurs documentations le 28/12/2026. Partout, "
                    "le même serveur et le même sujet. Pour une application qui "
                    "n'est pas Uptime Kuma, deux façons de joindre ntfy : son "
                    "adresse publique (`https://ntfy.__DOMAINE__`), ou `http://ntfy` "
                    "après avoir ajouté `- mail` sous le `networks:` de son "
                    "service dans Dockge (et `mail:` avec `external: true` en bas "
                    "du fichier), comme pour Mailpit.\n\n"
                    "**Avec un réglage ntfy prévu pour :**\n\n"
                    "- **Uptime Kuma** : ci-dessus.\n"
                    "- **Seerr** : Paramètres → Notifications → **ntfy** : "
                    "adresse du serveur, sujet, puis jeton ou compte. Prévient "
                    "des demandes de films et de leur arrivée.\n"
                    "- **Radarr**, **Sonarr** et **Prowlarr** : Settings → "
                    "Connect → **+** → **ntfy** : « Server Url », « Access "
                    "Token », « Topics ». Prévient d'un téléchargement, d'une "
                    "mise à jour ou d'un problème de santé.\n\n"
                    "**Par un lien d'envoi à écrire :**\n\n"
                    "- **Bazarr** : ses notifications passent par Apprise, qui "
                    "connaît ntfy. Dans Settings → Notifications, ajoutez un "
                    "lien `ntfys://JETON@ntfy.__DOMAINE__/alertes` (adresse "
                    "publique en HTTPS) ou `ntfy://JETON@ntfy/alertes` (famille "
                    "`mail`), avec `?auth=token` à la fin si le jeton n'est pas "
                    "reconnu.\n"
                    "- **Paperless-ngx** : une règle (Workflows) avec l'action "
                    "**Webhook** : adresse `https://ntfy.__DOMAINE__/alertes`, "
                    "le texte du message dans le corps, et l'en-tête "
                    "`Authorization` à `Bearer JETON`. Utile pour savoir qu'un "
                    "document est arrivé. Paperless refuse par défaut les "
                    "adresses internes : prenez l'adresse publique.\n"
                    "- **Jellyfin** : par l'extension officielle **Webhook** "
                    "(Tableau de bord → Extensions), destination « Generic », "
                    "vers la même adresse. Plus technique : le message est un "
                    "modèle à écrire soi-même.\n\n"
                    "**Les autres** (Nextcloud, Vaultwarden, Rallly…) ne savent "
                    "pas parler à ntfy : elles envoient des e-mails, à lire dans "
                    "[Mailpit](fiche:catalogue).\n\n"
                    "### Deux limites à connaître\n\n"
                    "- **Si le serveur tombe, ntfy tombe avec lui**, et Uptime "
                    "Kuma aussi s'il tourne sur la même machine : personne ne "
                    "vous préviendra. Pour cette panne-là, installez Kuma et ntfy "
                    "sur votre second serveur, qui surveille le premier.\n"
                    "- **Sur iPhone**, Apple bloque les connexions en arrière-"
                    "plan : sans le relais décrit dans « Pour aller plus loin », "
                    "une alerte peut mettre des heures à s'afficher.\n\n"
                    "**Pourquoi on pourrait s'en passer — la contrepartie :** un "
                    "conteneur très léger, mais **un service de plus publié sur "
                    "Internet**, protégé par son seul mot de passe. Si un e-mail "
                    "d'alerte vous suffit (Kuma vers votre messagerie, ou vers "
                    "Mailpit), ntfy n'apporte que la rapidité.\n\n"
                    "**Rien d'indispensable à sauvegarder :** les messages "
                    "s'effacent après 12 heures. Le dossier `./data` contient les "
                    "comptes et les jetons : sans lui, il faudrait recréer les "
                    "jetons et les recopier dans chaque application."
                ),
                aller_plus_loin=(
                    "### Le mot de passe du compte admin\n\n"
                    "Généré à l'installation, il est rangé dans le fichier "
                    "`admin.env` de la stack. Lisez-le depuis le terminal de "
                    "l'appli :\n\n"
                    "```bash\n"
                    "cat __STACKS_DIR__/ntfy/admin.env\n"
                    "```\n\n"
                    "Ce fichier ne sert qu'à créer le compte : changer le mot de "
                    "passe se fait ensuite dans l'interface web de ntfy (Compte), "
                    "ou avec `docker exec -it ntfy ntfy user change-pass admin`. "
                    "Pensez alors à corriger le fichier, qui ne se met pas à jour "
                    "seul.\n\n"
                    "### Un jeton par application\n\n"
                    "Plutôt que de recopier le mot de passe `admin` partout, "
                    "donnez à chaque application son **jeton d'accès** : il se "
                    "retire seul, sans toucher aux autres. Depuis le terminal de "
                    "l'appli :\n\n"
                    "```bash\n"
                    "docker exec ntfy ntfy token add --label=kuma admin\n"
                    "```\n\n"
                    "La réponse affiche `token tk_… created for user admin` : "
                    "copiez la valeur `tk_…` dans l'application. "
                    "`docker exec ntfy ntfy token list` les liste, "
                    "`docker exec ntfy ntfy token remove admin tk_…` en retire "
                    "un. L'interface web de ntfy propose les mêmes gestes (Compte "
                    "→ Jetons d'accès). Un jeton ouvre tout le compte : gardez-le "
                    "comme un mot de passe.\n\n"
                    "### Envoyer un message de test\n\n"
                    "Depuis le terminal de l'appli, en remplaçant `tk_…` par un "
                    "jeton :\n\n"
                    "```bash\n"
                    "docker exec ntfy ntfy publish --token tk_… "
                    "http://localhost/alertes \"Test depuis le serveur\"\n"
                    "```\n\n"
                    "Le message doit apparaître sur le téléphone abonné au sujet "
                    "`alertes`. Rien n'arrive ? Le serveur fonctionne, c'est le "
                    "chemin vers le téléphone qu'il faut regarder (adresse "
                    "publique, WebSocket, abonnement sur le bon serveur).\n\n"
                    "### iPhone : les alertes immédiates\n\n"
                    "Sur iPhone, seul un serveur relié à Apple peut réveiller "
                    "l'application. ntfy sait demander ce réveil au service "
                    "public **ntfy.sh** : votre serveur ne lui envoie que le "
                    "numéro du message, jamais son texte, et le téléphone vient "
                    "ensuite lire le message chez vous. Pour l'activer, retirez "
                    "le `#` devant `NTFY_UPSTREAM_BASE_URL` dans le `.env` de la "
                    "stack **ntfy** (Dockge), puis **Deploy**. **Avant**, "
                    "vérifiez que `NTFY_BASE_URL` est exactement l'adresse que "
                    "le téléphone utilise (et ne finit pas par `exemple.fr`) : "
                    "c'est elle que le réveil désigne, une adresse fausse et "
                    "l'iPhone ne trouve jamais le message. "
                    "Sans iPhone, laissez-le désactivé : rien ne sort alors du "
                    "serveur."
                ),
                aide_echec=(
                    "ntfy ne répond pas ? Vérifiez dans Dockge que le conteneur "
                    "`ntfy` tourne et lisez ses journaux. Une erreur d'écriture au "
                    "démarrage vient des droits du dossier `./data` (il doit "
                    "appartenir à l'identifiant 1000). Si l'étape s'est arrêtée "
                    "à la création du compte admin (conteneur qui redémarre en "
                    "boucle), corrigez la cause puis **rejouez l'étape** : rien "
                    "n'est réécrit, le compte est seulement créé s'il manque. "
                    "Le téléphone ne reçoit "
                    "rien : vérifiez l'adresse publique, le support WebSocket "
                    "dans NPM, l'absence de page de connexion Authelia ou "
                    "Pangolin devant ntfy, et que l'abonnement vise votre serveur "
                    "et non ntfy.sh. Kuma échoue avec `http://ntfy` : Kuma n'est "
                    "pas dans la famille `mail` (rejouez son installation)."
                ),
                bilan=(
                    "ntfy est en ligne, sans port publié, compte `admin` "
                    "(mot de passe : `cat __STACKS_DIR__/ntfy/admin.env` dans le "
                    "terminal de l'appli). Il reste "
                    "trois gestes à faire à la main : le publier en HTTPS par NPM ou "
                    "Pangolin (sans Authelia ni authentification Pangolin devant), "
                    "abonner votre téléphone au sujet `alertes`, et créer la "
                    "notification ntfy dans Uptime Kuma (`http://ntfy`), puis la "
                    "tester."
                ),
                check=stack_en_marche("ntfy", "ntfy"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/ntfy/data",
                        legende="Crée le dossier dédié à la stack ntfy (avec son sous-dossier data).",
                    ),
                    Commande(
                        "sudo chown -R 1000:1000 __STACKS_DIR__/ntfy/data",
                        legende="Donne le dossier data au compte qui fait tourner ntfy (identifiant 1000), sinon il ne peut pas y écrire.",
                    ),
                    Commande(
                        "docker network inspect mail >/dev/null 2>&1 "
                        "|| docker network create mail",
                        legende="Crée la famille de réseau « mail » si elle n'existe pas déjà (idempotent).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/ntfy/compose.yaml", _COMPOSE_NTFY,
                        legende="Écrit le compose.yaml de ntfy (aucun port publié, aucun accès sans compte).",
                        ecraser=False,
                    ),
                    _ecrire(
                        "__STACKS_DIR__/ntfy/.env", _ENV_NTFY,
                        legende="Écrit le .env : l'adresse publique de ntfy, à corriger dans Dockge si besoin.",
                        ecraser=False,
                    ),
                    _ecrire(
                        "__STACKS_DIR__/ntfy/admin.env", _ADMIN_ENV_NTFY,
                        legende="Écrit le mot de passe généré du compte admin, lisible seulement par root et le groupe docker.",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/ntfy/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre ntfy.",
                    ),
                    Commande(
                        _COMPTE_ADMIN_NTFY,
                        decortique=(
                            ("user", "Gère les comptes de ntfy."),
                            ("add", "Crée un compte (son mot de passe vient de NTFY_PASSWORD, "
                                    "lu dans admin.env)."),
                            ("--ignore-exists", "Ne fait rien si le compte existe déjà : "
                                                "l'étape se rejoue sans erreur."),
                            ("--role=admin", "Le compte peut tout lire et tout publier."),
                        ),
                        legende="Crée le compte admin de ntfy avec le mot de passe généré (rien ne change s'il existe déjà).",
                    ),
                ),
                verification=_SANTE_NTFY,
            ),
            Etape(
                etape_id="jellyfin",
                logiciel="jellyfin",
                titre="Installer Jellyfin (optionnel)",
                optionnelle=True,
                requiert=("dockge",),
                section="Loisirs et vie quotidienne",

                essentiel=(
                    "On installe **Jellyfin**, un serveur multimédia : vos films, séries, "
                    "musique et vidéos, regardés depuis un navigateur, une télévision ou un "
                    "téléphone."
                ),

                explication=(
                    "**À quoi ça sert ?** Centraliser votre bibliothèque multimédia et la lire "
                    "depuis tous vos appareils.\n\n"

                    "**Ce qu'il remplace :** Plex ou Emby.\n\n"

                    "**Pourquoi on pourrait s'en passer :** le coût dépend surtout des vidéos. "
                    "Si vos appareils savent lire directement les fichiers, Jellyfin consomme "
                    "très peu. En revanche, lorsqu'il doit convertir une vidéo à la volée "
                    "(transcodage), le processeur peut être fortement sollicité.\n\n"

                    "**Derrière NPM, pas de port publié :** le conteneur rejoint la famille "
                    "de réseau `medias` et on l'atteint via un hôte proxy NPM (fiche [Publier un "
                    "service avec NPM](fiche:usage_npm)) en visant `jellyfin:8096`. Pensez "
                    "à **activer le support WebSocket** dans l'hôte NPM (Jellyfin s'en sert "
                    "pour l'interface en temps réel). Pour regarder vos médias **depuis "
                    "l'extérieur** sans publier le service, passez par un [VPN](lexique:vpn) "
                    "d'accès distant → [parcours **Accéder à ses services**](fiche:acces_services).\n\n"

                    "**Vos médias : la médiathèque partagée.** Jellyfin lit le dossier "
                    "`__MEDIATHEQUE_DIR__` (sous `/media`), avec deux sous-dossiers prêts : "
                    "`series` et `films`. C'est le même dossier que celui du parcours "
                    "« Automatiser le téléchargement » : ce que Sonarr et Radarr y rangent "
                    "apparaît dans Jellyfin sans être recopié. Il le lit **en lecture "
                    "seule** : il ne peut ni modifier ni supprimer vos fichiers. Pour en "
                    "ajouter vous-même, déposez-les dans ce dossier (il appartient à votre "
                    "compte SSH, `__USER__`)."
                ),

                aller_plus_loin=(
                    "Le transcodage consiste à convertir une vidéo dans un format compatible "
                    "avec l'appareil qui la lit. Certains processeurs ou cartes graphiques "
                    "peuvent accélérer cette opération grâce à l'encodage matériel : "
                    "le complément « Accélérer les vidéos de Jellyfin » s'en charge "
                    "si votre serveur a une puce graphique Intel ou AMD."
                ),
                aide_echec=(
                    "Jellyfin ne répond pas via NPM ? Vérifiez dans Dockge que le conteneur "
                    "`jellyfin` est bien démarré, et que l'hôte proxy vise bien "
                    "`jellyfin:8096` sur le réseau `medias`. Si une lecture sature le "
                    "processeur, c'est le transcodage : voir « pour aller plus loin ». Si "
                    "le conteneur refuse de démarrer en parlant de `/dev/dri`, la puce "
                    "graphique confiée à Jellyfin a disparu : retirez les rubriques "
                    "`devices` et `group_add` de son compose dans Dockge."
                ),
                bilan=(
                    "Jellyfin est déployé (aucun port publié). Créez son hôte proxy dans NPM "
                    "en visant `jellyfin:8096`, puis ajoutez vos bibliothèques en pointant "
                    "vers `/media/series` et `/media/films` (la médiathèque partagée)."
                ),
                check=stack_en_marche("jellyfin", "jellyfin"),

                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/jellyfin",
                        legende="Crée le dossier dédié à la stack Jellyfin.",
                    ),
                    # chown NON récursif : seulement les trois dossiers eux-mêmes,
                    # jamais le contenu d'une médiathèque déjà remplie.
                    Commande(
                        "sudo sh -c " + shlex.quote(
                            f"{IDS_COMPTE_SSH}; "
                            "mkdir -p __MEDIATHEQUE_DIR__/series __MEDIATHEQUE_DIR__/films; "
                            'chown "$u:$g" __MEDIATHEQUE_DIR__ '
                            "__MEDIATHEQUE_DIR__/series __MEDIATHEQUE_DIR__/films"
                        ),
                        lisible=(
                            IDS_COMPTE_SSH_LISIBLE
                            + "# Crée la médiathèque et ses deux dossiers (-p : sans erreur\n"
                            "# s'ils existent déjà)\n"
                            "mkdir -p __MEDIATHEQUE_DIR__/series __MEDIATHEQUE_DIR__/films\n"
                            "# Les donne à ce compte. Pas de -R : le contenu d'une médiathèque\n"
                            "# déjà remplie garde son propriétaire.\n"
                            'chown "$u:$g" __MEDIATHEQUE_DIR__ \\\n'
                            "    __MEDIATHEQUE_DIR__/series __MEDIATHEQUE_DIR__/films"
                        ),
                        legende=(
                            "Prépare la médiathèque partagée (séries, films) et la donne "
                            "à votre compte SSH (au compte 1000 si vous êtes connecté en root)."
                        ),
                    ),
                    Commande(
                        "docker network inspect medias >/dev/null 2>&1 "
                        "|| docker network create medias",
                        legende="Crée la famille de réseau « medias » si elle n'existe pas déjà (idempotent).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/jellyfin/compose.yaml",
                        _COMPOSE_JELLYFIN,
                        legende="Écrit le compose.yaml de Jellyfin (aucun port publié, derrière NPM ; médiathèque partagée en lecture seule).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/jellyfin/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre Jellyfin.",
                    ),
                ),

                verification="test -f __STACKS_DIR__/jellyfin/compose.yaml",

            ),

            # Accélération matérielle, Intel/AMD (02/12/2026) : voir les
            # commentaires de `_SCRIPT_GPU_COMPOSE` / `_SCRIPT_GPU_REGLAGES`.
            # Sans puce Intel/AMD, la condition la rend « non concernée ».
            Etape(
                etape_id="jellyfin_gpu",
                logiciel="jellyfin",
                titre="Accélérer les vidéos de Jellyfin (optionnel)",
                optionnelle=True,
                requiert=("jellyfin",),
                section="Loisirs et vie quotidienne",

                essentiel=(
                    "Votre serveur a une **puce graphique** Intel ou AMD. On la confie à "
                    "Jellyfin pour qu'elle convertisse les vidéos à la place du processeur : "
                    "une lecture qui saturait le serveur devient légère et silencieuse."
                ),

                explication=(
                    "**Pourquoi ?** Quand un appareil ne sait pas lire une vidéo telle "
                    "quelle, Jellyfin la convertit à la volée (le **transcodage**). Fait par "
                    "le processeur, c'est très lourd : une seule vidéo peut l'occuper "
                    "entièrement. Les puces graphiques intégrées ont un circuit dédié à ce "
                    "travail, bien plus rapide et presque gratuit en énergie.\n\n"

                    "**Ce que fait l'étape, dans l'ordre :**\n\n"
                    "1. elle **donne la puce au conteneur** : deux rubriques ajoutées au "
                    "compose de Jellyfin, `devices` (le dossier `/dev/dri`, où vit la puce) "
                    "et `group_add` (le numéro du groupe `render`, lu sur votre serveur : "
                    "c'est lui qui a le droit de s'en servir). Une copie du compose est "
                    "gardée à côté (`compose.yaml.avant-gpu`) ;\n"
                    "2. elle **redémarre Jellyfin** avec la puce ;\n"
                    "3. elle **demande à la puce ce qu'elle sait faire**, avec l'outil "
                    "`vainfo` fourni dans le conteneur de Jellyfin : vous voyez sa réponse ;\n"
                    "4. elle **écrit les réglages de transcodage** qui en découlent dans "
                    "`encoding.xml`, le fichier de réglages de Jellyfin (copie gardée à côté, "
                    "`encoding.xml.avant-gpu`) : le mode (QSV pour un Intel récent, VA-API "
                    "sinon), les formats que la puce décode, l'encodage HEVC si elle sait le "
                    "faire, et la conversion des vidéos HDR seulement si elle est possible ;\n"
                    "5. elle **redémarre Jellyfin**, qui relit ses réglages.\n\n"

                    "**Prudence d'abord.** Une option n'est activée que si la puce l'annonce "
                    "elle-même. L'encodeur « basse consommation » d'Intel, en particulier, "
                    "reste coupé sauf quand c'est le seul que la puce propose : il dépend "
                    "d'un micrologiciel souvent absent, et l'encodage échouerait.\n\n"

                    "**La contrepartie :** à débit égal, une vidéo convertie par la puce est "
                    "un peu moins fine qu'une conversion par le processeur, ce qui ne se "
                    "remarque guère sur un téléphone ou une télévision. Et le conteneur "
                    "reçoit un accès direct à la puce, comme le recommande Jellyfin.\n\n"

                    "Vous retrouvez tout dans Jellyfin : **Tableau de bord → Lecture → "
                    "Transcodage**. Rien n'y est figé, vous pouvez y changer un réglage."
                ),

                aller_plus_loin=(
                    "**QSV ou VA-API ?** Ce sont deux façons de parler à la même puce. QSV "
                    "(Intel Quick Sync) est la voie conseillée par Jellyfin pour les Intel "
                    "depuis la 5ᵉ génération ; VA-API sert aux Intel plus anciens et aux "
                    "AMD.\n\n"
                    "**Le HDR.** Une vidéo HDR (souvent en HEVC 10 bits) regardée sur un "
                    "écran ordinaire paraît terne si on ne la convertit pas (le *tone "
                    "mapping*). Une puce qui ne décode pas le HEVC 10 bits — c'est le cas des "
                    "Intel de 6ᵉ génération, comme le HD 530 — laisse ce travail au "
                    "processeur.\n\n"
                    "**Pour vérifier qu'elle travaille :** lancez une vidéo en forçant une "
                    "qualité plus basse dans le lecteur, puis Tableau de bord → Activité : "
                    "la lecture affiche « Transcodage » et le processeur du serveur reste "
                    "calme."
                ),

                aide_echec=(
                    "**« ajoutez /dev/dri à la main »** : le compose de Jellyfin a été modifié "
                    "depuis son installation. Ajoutez sous `container_name: jellyfin` :\n\n"
                    "```\n    devices:\n      - /dev/dri:/dev/dri\n    group_add:\n"
                    "      - \"GID\"\n```\n\n"
                    "où `GID` est le numéro donné par `getent group render` (3ᵉ champ), puis "
                    "relancez l'étape.\n\n"
                    "**La commande `vainfo` échoue** (« vaInitialize failed », « failed "
                    "to initialize display », « No such file or directory ») : le pilote "
                    "de la puce n'est pas chargé sur le serveur, ou le BIOS la désactive "
                    "quand aucun écran n'est branché. Le compose garde la puce : Jellyfin "
                    "fonctionne sans elle en attendant.\n\n"
                    "**Jellyfin est arrêté** après un échec : il est normalement redémarré "
                    "tout seul ; sinon, relancez l'étape ou démarrez-le depuis Dockge.\n\n"
                    "**Pour revenir en arrière** : les copies `compose.yaml.avant-gpu` et "
                    "`config/config/encoding.xml.avant-gpu` sont dans le dossier de la "
                    "stack. Si c'est `encoding.xml.avant-gpu-absent` qui s'y trouve, le "
                    "fichier n'existait pas avant l'étape : supprimez simplement "
                    "`encoding.xml`, Jellyfin le recrée.\n\n"
                    "**La puce a disparu depuis** (serveur changé, passage en machine "
                    "virtuelle) : Jellyfin ne démarre plus, car son compose réclame "
                    "`/dev/dri`. Retirez les rubriques `devices` et `group_add` dans "
                    "Dockge, ou remettez `compose.yaml.avant-gpu`."
                ),

                bilan=(
                    "Jellyfin convertit maintenant les vidéos avec la puce graphique. Les "
                    "réglages sont visibles dans Jellyfin, Tableau de bord → Lecture → "
                    "Transcodage.\n\n"
                    # Réglages que l'étape ne touche pas (demande de Yannis, 03/12/2026) :
                    # le nombre de threads garde la valeur choisie dans Jellyfin.
                    "L'application ne règle pas tout : le **nombre de threads de "
                    "transcodage**, par exemple, garde sa valeur. Il sert quand la puce ne "
                    "peut pas tout faire (HDR, sous-titres incrustés, certains formats) : "
                    "« Auto » peut saturer le serveur, 1 peut être trop juste ; en cas de "
                    "doute, renseignez-vous sur Internet pour votre processeur."
                ),

                condition=_CONDITION_GPU_INTEL_AMD,
                check=_CHECK_GPU_JELLYFIN,

                commandes=(
                    Commande(
                        "sudo sh -c " + shlex.quote(_SCRIPT_GPU_COMPOSE),
                        lisible=_SCRIPT_GPU_COMPOSE,
                        legende=(
                            "Ajoute la puce graphique et le groupe « render » de ce serveur "
                            "au compose de Jellyfin (copie de sécurité gardée)."
                        ),
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/jellyfin/compose.yaml up -d",
                        timeout=600,
                        legende="Recrée le conteneur Jellyfin, cette fois avec accès à la puce graphique.",
                    ),
                    Commande(
                        "sh -c " + shlex.quote(_SCRIPT_GPU_VAINFO),
                        lisible=_SCRIPT_GPU_VAINFO,
                        legende="Demande à la puce, depuis le conteneur, les formats vidéo qu'elle sait lire et écrire.",
                    ),
                    Commande(
                        "sudo sh -c " + shlex.quote(_SCRIPT_GPU_REGLAGES),
                        lisible=_SCRIPT_GPU_REGLAGES,
                        timeout=300,
                        legende=(
                            "Arrête Jellyfin et écrit ses réglages de transcodage d'après "
                            "la réponse de la puce (copie de sécurité gardée)."
                        ),
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/jellyfin/compose.yaml start jellyfin",
                        timeout=300,
                        legende="Redémarre Jellyfin, qui relit ses réglages de transcodage.",
                    ),
                ),

                verification=_CHECK_GPU_JELLYFIN,
            ),

            # Carte NVIDIA (02/12/2026) : détectée et expliquée, jamais
            # automatisée. Il faut le pilote propriétaire ET le NVIDIA Container
            # Toolkit sur l'hôte : un dépôt externe, un module du noyau, parfois
            # Secure Boot — trop de façons de casser le serveur pour un clic.
            Etape(
                etape_id="jellyfin_nvidia",
                logiciel="jellyfin",
                titre="Accélérer Jellyfin avec une carte NVIDIA (optionnel)",
                type="manuelle",
                optionnelle=True,
                requiert=("jellyfin",),
                section="Loisirs et vie quotidienne",

                essentiel=(
                    "Votre serveur a une **carte graphique NVIDIA**. Elle peut convertir les "
                    "vidéos de Jellyfin, mais sa mise en place touche au système lui-même : "
                    "l'application vous explique la marche à suivre sans la faire à votre "
                    "place."
                ),

                explication=(
                    "**Pourquoi l'application ne le fait pas ?** Une puce Intel ou AMD "
                    "fonctionne avec les pilotes déjà présents dans Ubuntu. Une carte "
                    "NVIDIA demande son **pilote propriétaire** (un module ajouté au noyau, "
                    "à signer si Secure Boot est actif) et un composant de NVIDIA pour "
                    "Docker. Une erreur à ce niveau peut empêcher le serveur de redémarrer "
                    "proprement : c'est un geste à faire en connaissance de cause, écran "
                    "branché de préférence.\n\n"

                    "**La contrepartie :** une carte dédiée consomme davantage au repos "
                    "qu'une puce intégrée, et son pilote est à surveiller à chaque mise à "
                    "jour du noyau.\n\n"

                    "**La marche à suivre :**\n\n"
                    "1. installer le pilote : `sudo ubuntu-drivers install`, puis "
                    "redémarrer ; `nvidia-smi` doit alors afficher la carte ;\n"
                    "2. installer le **NVIDIA Container Toolkit** en suivant la documentation "
                    "officielle de NVIDIA, puis `sudo nvidia-ctk runtime configure "
                    "--runtime=docker` et `sudo systemctl restart docker` ;\n"
                    "3. dans Dockge, ajouter au service `jellyfin` du compose le bloc "
                    "ci-dessous (sous `container_name: jellyfin`), puis redéployer ;\n"
                    "4. dans Jellyfin, **Tableau de bord → Lecture → Transcodage** : choisir "
                    "**NVIDIA NVENC** et cocher les formats que votre carte décode (la "
                    "« matrice de prise en charge » NVIDIA les liste par modèle).\n\n"

                    "Le bouton « Vérifier » regarde si le bloc est bien dans le compose."
                ),

                aide_echec=(
                    "Le conteneur ne démarre plus après l'ajout du bloc (« unknown or "
                    "invalid runtime name: nvidia ») : le NVIDIA Container Toolkit n'est pas "
                    "installé ou Docker n'a pas été redémarré (étape 2). Retirez le bloc "
                    "dans Dockge pour rendre Jellyfin à son état précédent."
                ),

                blocs=(
                    BlocAColler(
                        titre="Bloc à ajouter au service jellyfin",
                        contenu=_COMPOSE_JELLYFIN_NVIDIA,
                        destination="Dockge > stack jellyfin > compose.yaml, sous « container_name: jellyfin »",
                        langage="yaml",
                        explication="Donne la carte NVIDIA au conteneur, par le composant de NVIDIA pour Docker.",
                    ),
                ),

                condition=_CONDITION_GPU_NVIDIA,
                check="grep -q 'driver: nvidia' __STACKS_DIR__/jellyfin/compose.yaml",
                verification="grep -q 'driver: nvidia' __STACKS_DIR__/jellyfin/compose.yaml",
            ),

            Etape(
                etape_id="navidrome",
                logiciel="navidrome",
                titre="Installer Navidrome (optionnel)",
                optionnelle=True,
                requiert=("dockge",),
                section="Loisirs et vie quotidienne",

                essentiel=(
                    "On installe **Navidrome**, un serveur de musique : votre bibliothèque "
                    "écoutée en streaming depuis un navigateur ou une application mobile "
                    "compatible Subsonic."
                ),

                explication=(
                    "**À quoi ça sert ?** Écouter vos propres fichiers audio (MP3, FLAC…) "
                    "depuis n'importe quel appareil, sans dépendre d'un service de "
                    "streaming commercial.\n\n"

                    "**Ce qu'il remplace :** Spotify ou Deezer pour votre propre "
                    "bibliothèque, ou le volet musique de Plex/Jellyfin.\n\n"

                    "**Pourquoi on pourrait s'en passer :** Navidrome est très léger — il "
                    "indexe vos fichiers et les diffuse tels quels, sans transcodage "
                    "systématique comme Jellyfin.\n\n"

                    "**Compatible Subsonic :** en plus de son interface web, n'importe "
                    "quelle appli cliente Subsonic ou Airsonic (Symfonium, DSub, "
                    "play:Sub…) peut s'y connecter.\n\n"

                    "**Derrière NPM, pas de port publié :** le conteneur rejoint la famille "
                    "de réseau `medias` et on l'atteint via un hôte proxy NPM (fiche [Publier un "
                    "service avec NPM](fiche:usage_npm)) en visant `navidrome:4533`. Pour "
                    "écouter vos morceaux **depuis l'extérieur** sans publier le service, "
                    "passez par un [VPN](lexique:vpn) d'accès distant → [parcours **VPN "
                    "d'accès distant**](fiche:acces_services)."
                ),

                aller_plus_loin=(
                    "**En faire une bibliothèque partagée, avec SFTPGo :** si vous avez "
                    "installé le [drive SFTPGo](fiche:docker_apps) du parcours Docker, "
                    "il a déjà une interface web de dépôt accessible depuis un "
                    "navigateur — famille et amis peuvent y déposer leur musique sans "
                    "toucher à un terminal. La bibliothèque de Navidrome peut pointer vers le "
                    "dossier personnel d'un utilisateur SFTPGo plutôt que de garder deux "
                    "dossiers séparés.\n\n"

                    "Créez dans SFTPGo un utilisateur nommé `musique` : son dossier "
                    "personnel apparaît alors sur le serveur sous "
                    "`__SFTPGO_DATA_DIR__/data/musique`. C'est ce chemin que "
                    "Navidrome monte, en lecture seule :\n\n"

                    "```yaml\n"
                    "    volumes:\n"
                    "      - ./data:/data\n"
                    "      - __SFTPGO_DATA_DIR__/data/musique:/music:ro\n"
                    "```\n\n"

                    "Redémarrez Navidrome (`docker compose up -d`) et c'est prêt : "
                    "depuis la version 0.55, Navidrome **surveille le dossier en "
                    "continu** (réglage `Scanner.WatcherWait`, 5 secondes par défaut). "
                    "Un fichier déposé via SFTPGo apparaît donc dans la bibliothèque "
                    "quelques secondes plus tard, sans rien programmer. Pour un scan "
                    "périodique de sécurité en plus, la variable est "
                    "`ND_SCANNER_SCHEDULE` (syntaxe cron, désactivé par défaut) — et "
                    "non `ND_SCANSCHEDULE`, son nom d'avant la 0.55. La surveillance "
                    "repose sur les notifications du système de fichiers : elle "
                    "fonctionne sur un dossier local, mais pas si la bibliothèque est "
                    "sur un partage réseau (NFS, SMB), où seul le scan périodique "
                    "travaille.\n\n"

                    "**Pour que plusieurs personnes alimentent la même bibliothèque**, "
                    "montez le dossier qui contient TOUS les dossiers personnels plutôt "
                    "qu'un seul :\n\n"

                    "```yaml\n"
                    "      - __SFTPGO_DATA_DIR__/data:/music:ro\n"
                    "```\n\n"

                    "Chacun garde alors son coin — son compte SFTPGo, son espace, son "
                    "quota — et Navidrome les voit tous. Il n'indexe que les fichiers "
                    "audio : le reste de ce que les gens déposent est simplement "
                    "ignoré. Le montage reste `:ro` côté Navidrome : lui ne fait que "
                    "lire, seul SFTPGo écrit."
                ),
                aide_echec=(
                    "Navidrome ne répond pas via NPM ? Vérifiez dans Dockge que le "
                    "conteneur `navidrome` est bien démarré, et que l'hôte proxy vise bien "
                    "`navidrome:4533` sur le réseau `medias`. Bibliothèque vide après un "
                    "scan ? Vérifiez que `__NAVIDROME_MUSIC_DIR__` contient bien vos fichiers audio."
                ),
                bilan=(
                    "Navidrome est déployé (aucun port publié). Créez son hôte proxy dans "
                    "NPM en visant `navidrome:4533`, placez votre musique dans "
                    "`__NAVIDROME_MUSIC_DIR__`, puis créez le compte administrateur au "
                    "premier lancement de l'interface."
                ),
                check=stack_en_marche("navidrome", "navidrome"),

                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/navidrome __NAVIDROME_MUSIC_DIR__",
                        legende="Crée la stack et le dossier de la bibliothèque musicale.",
                    ),
                    Commande(
                        "docker network inspect medias >/dev/null 2>&1 "
                        "|| docker network create medias",
                        legende="Crée la famille de réseau « medias » si elle n'existe pas déjà (idempotent).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/navidrome/compose.yaml",
                        _COMPOSE_NAVIDROME,
                        legende="Écrit le compose.yaml de Navidrome (aucun port publié, derrière NPM ; dossiers data/music).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/navidrome/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre Navidrome.",
                    ),
                ),

                verification="test -f __STACKS_DIR__/navidrome/compose.yaml",

            ),

            Etape(
                etape_id="stirlingpdf",
                logiciel="stirlingpdf",
                titre="Installer Stirling PDF (optionnel)",
                optionnelle=True,
                requiert=("dockge",),
                section="Documents",

                essentiel=(
                    "On installe **Stirling PDF**, des outils PDF sur votre serveur : "
                    "fusionner, découper, compresser, reconnaître le texte (OCR), convertir, "
                    "signer. Vos documents ne partent pas sur un site inconnu."
                ),

                explication=(
                    "**À quoi ça sert ?** Manipuler des fichiers PDF sans envoyer ses "
                    "documents sur un service en ligne.\n\n"

                    "**Ce qu'il remplace :** plusieurs petits services web PDF gratuits "
                    "qui demandent souvent de téléverser les documents.\n\n"

                    "**Pourquoi on pourrait s'en passer :** si vous manipulez rarement "
                    "des PDF, un logiciel installé sur votre ordinateur suffit probablement. "
                    "La contrepartie est surtout de maintenir un service supplémentaire "
                    "sur votre serveur.\n\n"

                    "**Données importantes :** les réglages vivent dans `./data`, les "
                    "fichiers que vous gardez sur le serveur dans `./storage`. "
                    "La page **Sauvegardes**, onglet **Mes applications**, vous proposera "
                    "de les sauvegarder.\n\n"

                    "**Sans compte, par choix :** le compose coupe la connexion "
                    "(`SECURITY_ENABLELOGIN=false`) : l'outil s'ouvre directement, ce "
                    "qui convient chez vous ou derrière l'authentification de "
                    "Pangolin. **Si vous le publiez sur Internet par NPM**, passez "
                    "cette ligne à `true` dans Dockge puis redéployez : Stirling PDF "
                    "demandera alors un compte (au départ `admin` / `stirling`, qu'il "
                    "vous fait changer tout de suite). Faites cette première visite "
                    "vous-même, avant de partager l'adresse.\n\n"

                    "**Mémoire :** au repos, quelques centaines de Mo ; pendant un OCR "
                    "ou une conversion, beaucoup plus (l'éditeur conseille 4 Go). Pour "
                    "le plafonner, retirez le `#` devant `mem_limit: 2g` : un très gros "
                    "document pourra alors échouer, mais vos autres services ne "
                    "manqueront pas de mémoire.\n\n"

                    "**Derrière NPM, pas de port publié :** le conteneur rejoint la famille "
                    "de réseau `bureautique` et on l'atteint via un hôte proxy NPM (fiche [Publier un "
                    "service avec NPM](fiche:usage_npm)) en visant `stirling-pdf:8080`. Pour "
                    "y accéder **depuis l'extérieur** sans publier le service, passez par un "
                    "[VPN](lexique:vpn) d'accès distant → [parcours **VPN d'accès "
                    "distant**](fiche:acces_services)."
                ),

                aller_plus_loin=(
                    "Certaines fonctions utilisent de l'OCR pour transformer un document "
                    "scanné en texte recherchable. Ces traitements sont effectués localement "
                    "sur le serveur."
                ),

                aide_echec=(
                    "Stirling PDF ne répond pas via NPM ? Vérifiez dans Dockge que le "
                    "conteneur `stirling-pdf` est bien démarré, et que l'hôte proxy vise "
                    "bien `stirling-pdf:8080` sur le réseau `bureautique`."
                ),

                bilan=(
                    "Stirling PDF est déployé (aucun port publié). Créez son hôte proxy dans "
                    "NPM en visant `stirling-pdf:8080`. Les documents traités restent sur "
                    "votre serveur."
                ),

                check=stack_en_marche("stirlingpdf", "stirling-pdf"),

                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/stirlingpdf",
                        legende="Crée le dossier dédié à la stack Stirling PDF.",
                    ),
                    Commande(
                        "docker network inspect bureautique >/dev/null 2>&1 "
                        "|| docker network create bureautique",
                        legende="Crée la famille de réseau « bureautique » si elle n'existe pas déjà (idempotent).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/stirlingpdf/compose.yaml",
                        _COMPOSE_STIRLINGPDF,
                        legende="Écrit le compose.yaml de Stirling PDF (aucun port publié, derrière NPM).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/stirlingpdf/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre Stirling PDF.",
                    ),
                ),

                verification="test -f __STACKS_DIR__/stirlingpdf/compose.yaml",
            ),
            # ══ LanguageTool ════════════════════════════════════════════════
            Etape(
                etape_id="languagetool",
                logiciel="languagetool",
                titre="Installer LanguageTool (optionnel)",
                sous_titre="Un correcteur orthographique et grammatical privé",
                optionnelle=True,
                requiert=("dockge",),
                section="Documents",
                essentiel=(
                    "On installe **LanguageTool**, un correcteur d'orthographe et de "
                    "grammaire pour votre navigateur ou votre traitement de texte, hébergé "
                    "chez vous : vos textes ne quittent pas votre réseau. **Il n'a aucune "
                    "protection d'accès** : on le réserve au réseau local ou au VPN."
                ),
                explication=(
                    "**À quoi ça sert ?** Se faire corriger en écrivant (mails, "
                    "documents, formulaires) sans confier ses textes à un service en "
                    "ligne. C'est une **API**, pas un site : il n'y a pas de page avec "
                    "une zone de texte. On l'utilise via l'extension LanguageTool "
                    "(Firefox, Chrome, Edge), LibreOffice ou un plugin d'éditeur, en "
                    "renseignant l'adresse du serveur.\n\n"

                    "**Les n-grams, c'est quoi ?** Des statistiques de fréquence de "
                    "suites de mots. Elles permettent de trancher entre deux mots qui "
                    "se ressemblent selon le contexte. Cette étape télécharge ceux du "
                    "français (~1,7 Go à télécharger, davantage une fois décompressés) "
                    "dans le dossier de la stack. Comptez de 2 à 3 Go de mémoire pour "
                    "le conteneur ; un SSD est recommandé.\n\n"

                    "**Pourquoi on pourrait s'en passer :** l'extension officielle "
                    "gratuite suffit pour un usage occasionnel, et la version "
                    "auto-hébergée n'inclut pas les corrections « premium » "
                    "(réécriture par IA, certaines règles de style). Le coût ici est "
                    "surtout la mémoire et le disque.\n\n"

                    "**Rien à sauvegarder :** LanguageTool est [sans "
                    "état](lexique:volume). L'image suit `latest` puisqu'aucune donnée "
                    "n'est en jeu, et les n-grams se retéléchargent.\n\n"

                    "**Derrière NPM, pas de port publié :** le conteneur rejoint le "
                    "réseau `bureautique` et on l'atteint via un hôte proxy NPM (fiche "
                    "[Publier un service avec NPM](fiche:usage_npm)) en visant "
                    "**`languagetool`** sur le port **8010**, avec un certificat HTTPS "
                    "(les textes à corriger circulent sinon en clair).\n\n"

                    "**⚠ À protéger absolument.** LanguageTool n'a **aucune "
                    "authentification** : une fois l'hôte proxy créé, **n'importe qui "
                    "connaissant l'adresse peut s'en servir**, et consommer la mémoire "
                    "et le processeur de votre serveur. Deux protections possibles :\n\n"
                    "- **Limiter les adresses IP** : dans NPM, créez une *Access List* "
                    "avec des règles « Allow » (votre réseau local, et votre IP "
                    "publique si besoin), puis choisissez-la dans l'onglet *Details* de "
                    "l'hôte proxy. Tout le reste reçoit une erreur 403. Attention : si "
                    "votre IP publique change, la règle devient fausse.\n"
                    "- **Passer par un [VPN](lexique:vpn)** : le service n'est "
                    "joignable que depuis le VPN, dont vous autorisez le sous-réseau "
                    "dans la liste → [parcours **VPN d'accès "
                    "distant**](fiche:acces_services). C'est le plus robuste dès qu'on "
                    "l'utilise hors de chez soi.\n\n"
                    "Un mot de passe (*Basic Auth*) n'est pas une solution : les "
                    "extensions de navigateur ne savent pas l'envoyer."
                ),
                aller_plus_loin=(
                    "Dans l'extension, ouvrez les options, activez le mode avancé et "
                    "saisissez l'URL de votre serveur **sans `/check`** : "
                    "`https://votre-domaine/v2`. Un simple GET sur `/v2/check` "
                    "renvoie « Missing arguments » : c'est normal, l'API attend un "
                    "POST avec `language` et `text`."
                ),
                aide_echec=(
                    "LanguageTool ne répond pas via NPM ? Vérifiez dans Dockge que le "
                    "conteneur `languagetool` est démarré et que l'hôte proxy vise "
                    "bien `languagetool:8010` sur le réseau `bureautique`. Une erreur "
                    "**403** signifie que votre adresse n'est pas dans l'Access List "
                    "(par exemple, votre IP publique a changé). Si les confusions "
                    "a/à ou ou/où ne sont pas détectées, vérifiez que "
                    "`ngrams/fr` existe dans le dossier de la stack et que le "
                    "conteneur le voit."
                ),
                bilan=(
                    "LanguageTool est déployé (aucun port publié) et les n-grams "
                    "français sont en place. Créez son hôte proxy dans NPM en visant "
                    "`languagetool:8010`, puis **protégez-le avant de l'utiliser** : "
                    "tant qu'il n'est limité ni par une Access List NPM (IP "
                    "autorisées) ni derrière un VPN, tout le monde peut s'en servir. "
                    "Ensuite seulement, renseignez `https://votre-domaine/v2` dans "
                    "l'extension. Pour vérifier : depuis une adresse non autorisée, "
                    "une requête doit renvoyer **403**."
                ),
                # n-grams présents ET conteneur en marche (le seul fichier restait
                # vert avec un conteneur arrêté).
                check=(
                    "test -d __STACKS_DIR__/languagetool/ngrams/fr && "
                    + stack_en_marche("languagetool", "languagetool")
                ),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/languagetool/ngrams",
                        legende="Crée le dossier de la stack LanguageTool et celui des n-grams.",
                    ),
                    Commande(
                        "docker network inspect bureautique >/dev/null 2>&1 "
                        "|| docker network create bureautique",
                        legende="Crée la famille de réseau « bureautique » si elle n'existe pas déjà (idempotent).",
                    ),
                    Commande(
                        "sudo apt-get install -y unzip",
                        timeout=300,
                        legende="Installe unzip, nécessaire pour décompresser les n-grams.",
                    ),
                    Commande(
                        "sudo sh -c 'test -d __STACKS_DIR__/languagetool/ngrams/fr || "
                        "(cd __STACKS_DIR__/languagetool/ngrams && "
                        "wget -q -O ngrams-fr.zip "
                        "https://languagetool.org/download/ngram-data/ngrams-fr-20150913.zip "
                        "&& unzip -q -o ngrams-fr.zip && rm -f ngrams-fr.zip)'",
                        timeout=1800,
                        lisible=(
                            "# Déjà décompressés ? On s'arrête là (rien à télécharger).\n"
                            "test -d __STACKS_DIR__/languagetool/ngrams/fr && exit 0\n"
                            "cd __STACKS_DIR__/languagetool/ngrams\n"
                            "# Télécharge l'archive officielle (~1,7 Go), sans barre de progression\n"
                            "wget -q -O ngrams-fr.zip \\\n"
                            "    https://languagetool.org/download/ngram-data/ngrams-fr-20150913.zip\n"
                            "# La décompresse (crée le dossier fr), puis supprime l'archive\n"
                            "unzip -q -o ngrams-fr.zip\n"
                            "rm -f ngrams-fr.zip"
                        ),
                        legende="Télécharge puis décompresse les n-grams français (~1,7 Go), sauf s'ils sont déjà là.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/languagetool/compose.yaml",
                        _COMPOSE_LANGUAGETOOL,
                        legende="Écrit le compose.yaml de LanguageTool (aucun port publié, derrière NPM ; n-grams en lecture seule).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/languagetool/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre LanguageTool.",
                    ),
                ),
                verification=(
                    "test -f __STACKS_DIR__/languagetool/compose.yaml && "
                    "test -d __STACKS_DIR__/languagetool/ngrams/fr"
                ),
            ),
            # ══ 9. Trilium Notes ════════════════════════════════════════════
            Etape(
                etape_id="trilium",
                logiciel="trilium",
                titre="Installer Trilium Notes (optionnel)",
                sous_titre="Votre base de notes personnelle",
                optionnelle=True,
                requiert=("dockge",),
                section="Documents",
                essentiel=(
                    "On installe **Trilium Notes**, une application de prise de notes en "
                    "arborescence : notes reliées entre elles, texte riche, code, tableaux, "
                    "et une recherche puissante. Un « second cerveau » chez vous, protégé par"
                    " un mot de passe."
                ),
                explication=(
                    "**À quoi ça sert ?** Rassembler au même endroit ses notes, "
                    "ses fiches, sa documentation personnelle, ses listes — dans "
                    "une arborescence profonde plutôt que dans des fichiers "
                    "éparpillés. Trilium synchronise vos notes entre vos "
                    "appareils (via son application de bureau pointée sur ce "
                    "serveur) et sait chiffrer les notes que vous marquez comme "
                    "protégées.\n\n"
                    "**Ce qu'il remplace :** Evernote, OneNote, Notion, ou une "
                    "collection de fichiers Markdown — regroupés sur votre "
                    "serveur, sans abonnement ni tiers.\n\n"
                    "**Pourquoi on pourrait s'en passer :** **la contrepartie "
                    "est une responsabilité, pas une ressource** — le conteneur "
                    "est léger (un seul service), mais toutes vos notes vivent "
                    "dans son unique [volume](lexique:volume) `./data`. Si ce "
                    "serveur meurt sans sauvegarde à jour, c'est toute votre base "
                    "de connaissance qui disparaît. **Déclarez `./data` comme "
                    "source de sauvegarde dès l'installation terminée** (page "
                    "Sauvegardes), pas plus tard.\n\n"
                    "**Aucun secret dans le compose :** contrairement à "
                    "Vaultwarden, Trilium ne reçoit pas de mot de passe généré — "
                    "vous définissez le vôtre **au tout premier lancement**, dans "
                    "le navigateur, et Trilium le range lui-même dans son "
                    "volume.\n\n"
                    "**Derrière NPM, pas de port publié :** vos notes sont un "
                    "contenu personnel — le conteneur rejoint le réseau `bureautique` "
                    "et on l'atteint via un hôte proxy NPM (fiche [Publier un "
                    "service avec NPM](fiche:usage_npm)) en visant `trilium:8080`, "
                    "avec un certificat HTTPS. Pensez à **activer le support "
                    "WebSocket** dans l'hôte NPM (Trilium s'en sert pour la "
                    "synchronisation en direct). Pour un accès **depuis "
                    "l'extérieur** sans publier le service, passez par un "
                    "[VPN](lexique:vpn) d'accès distant → [parcours **VPN d'accès "
                    "distant**](fiche:acces_services)."
                ),
                aller_plus_loin=(
                    "Trilium tourne à l'intérieur du conteneur sous l'utilisateur "
                    "`node` (identifiant 1000) : c'est pourquoi on donne le "
                    "dossier `./data` à cet identifiant avant le démarrage, sans "
                    "quoi l'application ne pourrait pas y écrire. Pour "
                    "synchroniser un ordinateur, installez l'application de bureau "
                    "Trilium et pointez-la sur l'adresse de votre hôte NPM — le "
                    "serveur devient alors la référence, et chaque appareil s'y "
                    "aligne."
                ),
                aide_echec=(
                    "Trilium ne répond pas via NPM ? Vérifiez dans Dockge que le "
                    "conteneur `trilium` est bien démarré, et que l'hôte proxy "
                    "vise bien `trilium:8080` sur le réseau `bureautique`. Une erreur "
                    "d'écriture au démarrage vient souvent des droits du dossier "
                    "`./data` — c'est le rôle du `chown` (voir « pour aller plus "
                    "loin »)."
                ),
                bilan=(
                    "Trilium est déployé (aucun port publié). Créez son hôte proxy "
                    "dans NPM en visant `trilium:8080`, avec votre domaine et un "
                    "certificat HTTPS, puis définissez votre mot de passe au "
                    "premier écran. Avant d'y écrire quoi que ce soit "
                    "d'important : vérifiez que `./data` est bien inclus dans vos "
                    "sauvegardes."
                ),
                check=stack_en_marche("trilium", "trilium"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/trilium/data",
                        legende="Crée le dossier dédié à la stack Trilium (avec son sous-dossier data).",
                    ),
                    Commande(
                        "sudo chown -R 1000:1000 __STACKS_DIR__/trilium/data",
                        legende="Donne le dossier data à l'utilisateur interne de Trilium (uid 1000), sinon il ne peut pas y écrire.",
                    ),
                    Commande(
                        "docker network inspect bureautique >/dev/null 2>&1 "
                        "|| docker network create bureautique",
                        legende="Crée la famille de réseau « bureautique » si elle n'existe pas déjà (idempotent).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/trilium/compose.yaml", _COMPOSE_TRILIUM,
                        legende="Écrit le compose.yaml de Trilium (aucun port publié, derrière NPM ; mot de passe défini au premier lancement).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/trilium/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre Trilium.",
                    ),
                ),
                verification="test -f __STACKS_DIR__/trilium/compose.yaml",
            ),
            # ══ Etherpad ════════════════════════════════════════════════════
            Etape(
                etape_id="etherpad",
                logiciel="etherpad",
                titre="Installer Etherpad (optionnel)",
                sous_titre="Des pads publics pour écrire à plusieurs",
                optionnelle=True,
                requiert=("dockge",),
                section="Documents",
                essentiel=(
                    "On installe **Etherpad**, un éditeur de texte à plusieurs, en temps réel"
                    " (le logiciel de Framapad). Réglage choisi : **le lien suffit pour lire "
                    "et écrire** dans un pad, mais **seul le compte `admin` en crée** de "
                    "nouveaux."
                ),
                explication=(
                    "**À quoi ça sert ?** Prendre des notes de réunion à "
                    "plusieurs, préparer un texte d'association, une liste de "
                    "courses partagée, un compte rendu à relire ensemble. On "
                    "envoie un lien, chacun écrit, Etherpad garde l'historique "
                    "complet des modifications.\n\n"
                    "**Ce qu'il remplace :** Google Docs ou Framapad pour les "
                    "textes simples. Pas un traitement de texte complet : ni "
                    "mise en page fine, ni images intégrées par défaut.\n\n"
                    "### Pourquoi la création est fermée\n\n"
                    "Par défaut, Etherpad crée un pad pour **n'importe quelle "
                    "adresse tapée** : publié sur Internet, il devient vite un "
                    "dépôt de spam ouvert à tous. Le réglage `EDIT_ONLY=true` "
                    "ferme cette porte : un pad existant reste modifiable par "
                    "quiconque a son lien, mais une adresse inconnue renvoie une "
                    "erreur — y compris le bouton « Nouveau pad » de la page "
                    "d'accueil. Vous, vous créez vos pads depuis la page "
                    "d'administration `/admin`, connecté avec le compte "
                    "`admin` (voir « pour aller plus loin »). Ce mot de passe "
                    "devient donc **la** clé de la création : gardez-le pour "
                    "vous.\n\n"
                    "### Une stack à deux conteneurs\n\n"
                    "Etherpad et sa base [PostgreSQL](lexique:postgresql), comme "
                    "listmonk. Tous les pads vivent dans la base : c'est elle, et "
                    "elle seule, qu'il faut sauvegarder. Les trois secrets (base, "
                    "compte `admin` de la page `/admin`, clients OAuth intégrés) "
                    "sont générés dans le `.env`, lisible par root et le groupe "
                    "`docker` seulement (`chmod 640`).\n\n"
                    "**Pourquoi on pourrait s'en passer — la contrepartie :** un "
                    "pad public est **public pour de vrai** : qui a le lien peut "
                    "tout réécrire, et son adresse n'est pas un secret solide si "
                    "elle circule. N'y mettez rien de confidentiel. Et créer un "
                    "pad demande de passer par `/admin` plutôt que de taper une "
                    "adresse : c'est le prix de la porte fermée. Côté ressources, deux "
                    "conteneurs légers (quelques centaines de Mo de mémoire).\n\n"
                    "**Derrière NPM, pas de port publié :** le conteneur rejoint "
                    "le réseau `bureautique` — créez un hôte proxy NPM (fiche [Publier "
                    "un service avec NPM](fiche:usage_npm)) ou une ressource "
                    "Pangolin (fiche [Publier un service avec "
                    "Pangolin](fiche:usage_pangolin)) visant `etherpad:9001`, "
                    "avec le **support WebSocket activé** : l'écriture en direct "
                    "en dépend."
                ),
                aller_plus_loin=(
                    "### Créer un pad\n\n"
                    "Ouvrez `https://<votre domaine>/admin` et connectez-vous "
                    "avec l'identifiant `admin` et le mot de passe "
                    "`ADMIN_PASSWORD` du `.env` (visible dans Dockge, stack "
                    "**etherpad**). La page d'administration liste les pads "
                    "existants et permet d'en créer. Le pad est ensuite ouvert à "
                    "tous à l'adresse `https://<votre domaine>/p/<nom du pad>` : "
                    "c'est ce lien que vous partagez.\n\n"
                    "### Changer le mot de passe admin\n\n"
                    "Etherpad lit ce mot de passe au démarrage, dans la ligne "
                    "`ADMIN_PASSWORD=` du `.env`. Pour en mettre un nouveau :\n\n"
                    "1. Dans Dockge, ouvrez la stack **etherpad** et son `.env`.\n"
                    "2. Remplacez la valeur de `ADMIN_PASSWORD=` seulement.\n"
                    "3. Cliquez sur **Deploy** : le conteneur est recréé avec la "
                    "nouvelle valeur.\n\n"
                    "Un simple **redémarrage** ne suffit pas : il garde l'ancien "
                    "environnement. Et la page Réglages de `/admin` n'est pas le "
                    "bon endroit : ce qu'elle modifie disparaît à la prochaine "
                    "recréation du conteneur (une mise à jour, par exemple).\n\n"
                    "**Ne touchez pas à `POSTGRES_PASSWORD`**, même si sa valeur "
                    "est identique au départ : la base a enregistré ce mot de "
                    "passe à sa création. Le changer dans le `.env` ne change pas "
                    "la base, et Etherpad ne pourrait plus s'y connecter.\n\n"
                    "### Recours : créer un pad par l'API\n\n"
                    "Sans passer par `/admin` — pour un script, par exemple — "
                    "depuis le terminal de l'appli (ou une session SSH), en "
                    "remplaçant `reunion-lundi` par le nom voulu (lettres, "
                    "chiffres et tirets seulement) :\n\n"
                    "```bash\n"
                    f"{_CREER_PAD_ETHERPAD}\n"
                    "```\n\n"
                    "Réponse attendue : `{\"code\":0,\"message\":\"ok\",...}`. La "
                    "clé d'API est lue **dans** le conteneur, par `$(cat …)` : "
                    "elle ne passe ni par l'appli ni par le journal.\n\n"
                    "### Un lien en lecture seule\n\n"
                    "Dans un pad, le bouton **Partager** donne aussi un lien en "
                    "**lecture seule** : pratique pour diffuser un compte rendu "
                    "sans qu'on puisse le modifier.\n\n"
                    "### Adresses IP\n\n"
                    "`DISABLE_IP_LOGGING=true` : Etherpad n'écrit pas l'adresse "
                    "des visiteurs dans ses journaux — moins de données "
                    "personnelles conservées, au prix d'une trace en moins si "
                    "quelqu'un abîme un pad (l'historique, lui, permet toujours "
                    "de revenir en arrière)."
                ),
                aide_echec=(
                    "Si Etherpad ne démarre pas : consultez les logs du conteneur "
                    "`etherpad` dans Dockge — une erreur de connexion à la base "
                    "y apparaît directement (le conteneur `etherpad-db` doit être "
                    "« healthy »). Si la page s'affiche mais que le texte ne se "
                    "synchronise pas, l'hôte proxy n'a pas le support WebSocket."
                ),
                bilan=(
                    "Etherpad est en ligne (aucun port publié). Publiez-le via un "
                    "hôte proxy NPM ou une ressource Pangolin visant "
                    "`etherpad:9001`, WebSocket activé, puis créez votre premier "
                    "pad depuis `/admin` avec le compte `admin`. La page "
                    "**Sauvegardes → Mes applications** proposera sa base dès "
                    "qu'Etherpad sera détecté."
                ),
                check=stack_en_marche("etherpad", "etherpad-db", "etherpad"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/etherpad",
                        legende="Crée le dossier dédié à la stack Etherpad.",
                    ),
                    Commande(
                        "docker network inspect bureautique >/dev/null 2>&1 "
                        "|| docker network create bureautique",
                        legende="Crée la famille de réseau « bureautique » si elle n'existe pas déjà (idempotent).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/etherpad/compose.yaml", _COMPOSE_ETHERPAD,
                        legende="Écrit le compose.yaml d'Etherpad (création de pads fermée, aucun port publié).",
                        ecraser=False,
                    ),
                    _ecrire(
                        "__STACKS_DIR__/etherpad/.env", _ENV_ETHERPAD,
                        legende="Écrit le .env (mot de passe de base, compte admin et secrets OAuth générés).",
                        ecraser=False,
                    ),
                    Commande(
                        "sudo chgrp docker __STACKS_DIR__/etherpad/.env",
                        legende="Confie le .env au groupe docker : docker compose, lancé sans sudo, doit pouvoir le lire.",
                    ),
                    Commande(
                        "sudo chmod 640 __STACKS_DIR__/etherpad/.env",
                        legende="Ferme le .env aux autres comptes du serveur (lecture : root et groupe docker).",
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/etherpad/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge les images et démarre Etherpad et sa base de données.",
                    ),
                ),
                verification="test -f __STACKS_DIR__/etherpad/compose.yaml",
            ),
            # ══ Rallly ══════════════════════════════════════════════════════
            Etape(
                etape_id="rallly",
                logiciel="rallly",
                titre="Installer Rallly (optionnel)",
                sous_titre="Des sondages de dates, façon Doodle",
                optionnelle=True,
                requiert=("dockge",),
                section="Documents",
                essentiel=(
                    "On installe **Rallly**, pour trouver une date à plusieurs, comme Doodle."
                    " Les participants votent **sans compte** ; vous seul vous connectez, par"
                    " un code reçu par e-mail. Il faut donc lui donner un **serveur d'envoi "
                    "d'e-mails** avant de le démarrer."
                ),
                explication=(
                    "**À quoi ça sert ?** Fixer une réunion d'association, un "
                    "repas de famille, une soirée entre amis sans fil de messages "
                    "interminable : un lien, des cases à cocher, un résultat "
                    "lisible.\n\n"
                    "**Ce qu'il remplace :** Doodle (et ses publicités), Framadate. "
                    "Les réponses restent chez vous.\n\n"
                    "### Pourquoi il faut un serveur d'e-mails\n\n"
                    "Rallly n'a pas de mot de passe : pour vous connecter, il vous "
                    "**envoie un code par e-mail**. Sans serveur d'envoi (SMTP), "
                    "personne ne peut se connecter, donc personne ne crée de "
                    "sondage. Utilisez celui de votre fournisseur de messagerie "
                    "(adresse, port, identifiant et mot de passe d'application). "
                    "**Ces identifiants ne passent jamais par cette appli** : vous "
                    "les saisissez vous-même dans le `.env` de la stack, depuis "
                    "Dockge. C'est pour cela que l'assistant s'arrête avant le "
                    "déploiement.\n\n"
                    "**Ou Mailpit, si vous l'avez installé** (entrée « Mailpit » "
                    "de ce catalogue) : `SMTP_HOST=mailpit`, `SMTP_PORT=1025`, "
                    "`SMTP_SECURE=false`, `SMTP_USER` et `SMTP_PWD` vides tous "
                    "les deux. Aucun compte mail extérieur : vous lisez le code "
                    "de connexion dans l'interface de Mailpit. En contrepartie, "
                    "les mails de Rallly ne sortent pas du serveur (rappels, "
                    "notifications aux participants), sauf si vous configurez "
                    "le relais de Mailpit.\n\n"
                    "### Qui peut créer un sondage\n\n"
                    "Sur une instance auto-hébergée, créer un sondage demande un "
                    "compte ; voter, non. `ALLOWED_EMAILS` réserve la connexion à "
                    "votre seule adresse : un inconnu qui trouve le site peut "
                    "répondre au sondage dont il a le lien, mais pas en créer.\n\n"
                    "**Pourquoi on pourrait s'en passer — la contrepartie :** "
                    "l'offre gratuite auto-hébergée est **limitée à un compte "
                    "enregistré** (les votants invités ne comptent pas) ; au-delà, "
                    "Rallly vend une licence — sans rien bloquer, il affiche un "
                    "rappel. Il faut aussi entretenir un accès SMTP qui marche : "
                    "s'il casse, vous ne pouvez plus vous connecter. Enfin, "
                    "l'envoi d'images (avatars) est désactivé, faute du stockage "
                    "S3 que le compose officiel ajoute. Côté ressources, deux "
                    "conteneurs, quelques centaines de Mo de mémoire.\n\n"
                    "**Derrière NPM, pas de port publié :** le conteneur rejoint "
                    "le réseau `bureautique` — créez un hôte proxy NPM (fiche [Publier "
                    "un service avec NPM](fiche:usage_npm)) ou une ressource "
                    "Pangolin (fiche [Publier un service avec "
                    "Pangolin](fiche:usage_pangolin)) visant `rallly:3000`, à "
                    "l'adresse indiquée dans `NEXT_PUBLIC_BASE_URL`."
                ),
                aller_plus_loin=(
                    "### Compléter le `.env` dans Dockge\n\n"
                    "Ouvrez la stack **rallly** dans Dockge : son `.env` s'édite "
                    "sous le compose. Remplacez `vous@exemple.fr` par votre "
                    "adresse (trois fois), renseignez `SMTP_HOST`, `SMTP_USER` et "
                    "`SMTP_PWD`, vérifiez `NEXT_PUBLIC_BASE_URL`, puis cliquez sur "
                    "**Deploy**. Pour un envoi en TLS direct (port 465), mettez "
                    "`SMTP_PORT=465` et `SMTP_SECURE=true`.\n\n"
                    "### Les secrets générés\n\n"
                    "`POSTGRES_PASSWORD` (la base) et `SECRET_PASSWORD` (le "
                    "chiffrement des sessions, 64 caractères tirés sur le "
                    "serveur) sont déjà remplis : ne les modifiez pas. Gardez "
                    "ce `.env` dans vos sauvegardes — la base seule ne suffit pas "
                    "à remonter la stack à l'identique.\n\n"
                    "### Plusieurs organisateurs\n\n"
                    "`ALLOWED_EMAILS` accepte une liste séparée par des virgules, "
                    "et les jokers (`*@mon-asso.fr`). Au-delà d'un compte, voyez "
                    "la [licence de Rallly](https://support.rallly.co/self-hosting/licensing)."
                ),
                aide_echec=(
                    "Le code de connexion n'arrive pas ? Les logs du conteneur "
                    "`rallly` dans Dockge affichent l'erreur SMTP (identifiant "
                    "refusé, port bloqué, TLS). Rallly refuse de démarrer si "
                    "`SUPPORT_EMAIL` n'est pas une adresse valide ou si "
                    "`NEXT_PUBLIC_BASE_URL` n'est pas une URL complète "
                    "(`https://…`)."
                ),
                bilan=(
                    "La recette Rallly est prête dans Dockge, **pas encore "
                    "déployée**. Complétez son `.env` (adresse, SMTP), cliquez sur "
                    "**Deploy**, puis publiez `rallly:3000` via NPM ou Pangolin. "
                    "La page **Sauvegardes → Mes applications** proposera sa base dès "
                    "que Rallly sera détecté."
                ),
                check="test -f __STACKS_DIR__/rallly/compose.yaml",
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/rallly",
                        legende="Crée le dossier dédié à la stack Rallly.",
                    ),
                    Commande(
                        "docker network inspect bureautique >/dev/null 2>&1 "
                        "|| docker network create bureautique",
                        legende="Crée la famille de réseau « bureautique » si elle n'existe pas déjà (idempotent).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/rallly/compose.yaml", _COMPOSE_RALLLY,
                        legende="Écrit le compose.yaml de Rallly sans le déployer (le .env reste à compléter).",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/rallly/.env", _ENV_RALLLY,
                        legende="Écrit le modèle de .env (adresse et SMTP à compléter, mot de passe de base généré).",
                    ),
                    Commande(
                        _SECRET_RALLLY,
                        lisible=(
                            "# 32 octets au hasard (/dev/urandom), écrits en hexadécimal par od ;\n"
                            "# tr retire les espaces et retours à la ligne.\n"
                            "cle=$(od -An -N32 -tx1 /dev/urandom | tr -d \" \\n\")\n"
                            "# Ajoute (>>) la ligne SECRET_PASSWORD=… à la fin du .env.\n"
                            "# La clé n'apparaît ni dans la commande, ni dans le journal.\n"
                            'printf "SECRET_PASSWORD=%s\\n" "$cle" >> __STACKS_DIR__/rallly/.env'
                        ),
                        legende="Tire sur le serveur la clé de chiffrement des sessions et l'ajoute au .env.",
                    ),
                    Commande(
                        "sudo chgrp docker __STACKS_DIR__/rallly/.env",
                        legende="Confie le .env au groupe docker : docker compose, lancé sans sudo, doit pouvoir le lire.",
                    ),
                    Commande(
                        "sudo chmod 640 __STACKS_DIR__/rallly/.env",
                        legende="Ferme le .env aux autres comptes du serveur (lecture : root et groupe docker).",
                    ),
                ),
                verification="test -f __STACKS_DIR__/rallly/compose.yaml",
            ),
            Etape(
                etape_id="paperless_manuel",
                logiciel="paperless",
                titre="Installer Paperless-ngx manuellement (avancé)",
                type="manuelle",
                optionnelle=True,
                requiert=("dockge",),
                section="Documents",

                essentiel=(
                    "On installe **Paperless-ngx**, qui range vos documents scannés, en lit "
                    "le texte (OCR) et les retrouve par une recherche. Cette installation se "
                    "fait **à la main, dans Dockge** : l'occasion d'apprendre à déployer une "
                    "stack complète vous-même."
                ),

                explication=(
                    "### Dans Dockge\n\n"
                    "Ouvrez l'interface, créez une nouvelle stack "
                    "nommée `paperless`, puis collez les deux blocs de l'onglet « À coller ».\n\n"
                    "> Le nom de la stack doit rester `paperless` si vous voulez que "
                    "la vérification automatique retrouve le fichier au bon endroit.\n\n"
                    "### Le fichier compose\n\n"
                    "Le premier bloc va dans le fichier `compose.yaml`. C'est lui qui "
                    "décrit les trois services Docker : Redis, PostgreSQL et "
                    "Paperless-ngx.\n\n"
                    "### Le fichier d'environnement\n\n"
                    "Le second bloc va dans le fichier `.env` de la même stack. Dockge "
                    "le place à côté du compose ; Docker Compose remplace ensuite les "
                    "références `${PAPERLESS_DB_PASSWORD}` et `${PAPERLESS_SECRET_KEY}` "
                    "au moment du déploiement.\n\n"
                    "### Contrepartie\n\n"
                    "L'assistant ne crée pas la stack à votre place. "
                    "Vous gagnez en compréhension et vous gardez la main dans Dockge, "
                    "mais une erreur de collage ou de nom de stack restera à corriger "
                    "manuellement.\n\n"
                    "### Pourquoi utiliser un fichier `.env` ?\n\n"

                    "Les mots de passe et clés secrètes ne doivent pas être écrits "
                    "directement dans le fichier compose. Le fichier `.env` permet de "
                    "séparer la configuration de l'application de ses secrets. Ici, "
                    "l'assistant génère les valeurs avec `__ALEA__`, puis vous les "
                    "copiez vous-même dans Dockge.\n\n"
                    "### Derrière NPM, pas de port publié\n\n"
                    "Comme les autres logiciels du catalogue publiés derrière NPM, Paperless "
                    "ne publie aucun port : le service `webserver` rejoint le "
                    "réseau `fichiers` et on l'atteint via un hôte proxy NPM (fiche "
                    "[Publier un service avec NPM](fiche:usage_npm)) en visant "
                    "`webserver:8000`. Le réseau `fichiers` doit déjà exister (il "
                    "est créé au début du parcours Docker).\n\n"
                    "> **À adapter avant de déployer :** dans le `.env`, "
                    "remplacez `paperless.mondomaine.fr` de `PAPERLESS_URL` par "
                    "**votre** domaine (celui déclaré dans NPM). Paperless refuse "
                    "de se connecter sur une erreur CSRF si cette URL ne "
                    "correspond pas à l'adresse réellement tapée dans le "
                    "navigateur.\n\n"
                    "Pour un accès **depuis l'extérieur** sans publier le "
                    "service, passez par un [VPN](lexique:vpn) d'accès distant → "
                    "[parcours **Accéder à ses services**](fiche:acces_services).\n\n"
                    "Après collage, cliquez sur **Déployer** dans Dockge. Revenez "
                    "ensuite ici : vous pouvez cocher l'étape, ou utiliser "
                    "**Vérifier** si l'assistant est connecté au serveur."
                ),

                aller_plus_loin=(
                    "Paperless-ngx utilise plusieurs services Docker :\n\n"

                    "- PostgreSQL stocke les données structurées ;\n"
                    "- Redis sert de file d'attente interne ;\n"
                    "- Paperless traite les documents et expose l'interface web.\n\n"

                    "Cette séparation permet de faire évoluer chaque composant "
                    "indépendamment, mais demande davantage de connaissances pour "
                    "effectuer les mises à jour ou restaurations."
                ),

                blocs=(
                    BlocAColler(
                        titre="compose.yaml",
                        destination="Dockge > stack paperless > compose.yaml",
                        langage="yaml",
                        contenu=_COMPOSE_PAPERLESS,
                        explication=(
                            "Décrit les conteneurs Paperless-ngx, PostgreSQL et Redis, "
                            "les volumes persistants et le raccordement au réseau `fichiers` "
                            "(aucun port publié, accès via NPM en visant `webserver:8000`)."
                        ),
                    ),
                    BlocAColler(
                        titre=".env",
                        destination="Dockge > stack paperless > fichier .env",
                        langage="dotenv",
                        contenu=_ENV_PAPERLESS,
                        explication=(
                            "Contient les secrets consommés par le compose, ainsi que le "
                            "**compte administrateur** (`admin` + le mot de passe généré) "
                            "créé au tout premier démarrage — sans lui, aucun accès à "
                            "l'interface. Contient aussi `PAPERLESS_URL` : **remplacez le "
                            "domaine d'exemple par le vôtre** (celui de l'hôte NPM) avant "
                            "de déployer. Gardez ce fichier avec la stack, sans le publier."
                        ),
                    ),
                ),

                bilan=(
                    "Paperless-ngx est décrit dans Dockge avec un compose et un `.env` "
                    "séparés (aucun port publié). Après déploiement, créez son hôte proxy "
                    "dans NPM en visant `webserver:8000`, avec votre domaine et un "
                    "certificat HTTPS — le même que celui indiqué dans `PAPERLESS_URL`. "
                    "Connectez-vous ensuite avec l'utilisateur **admin** et le mot de passe "
                    "défini dans le `.env` (`PAPERLESS_ADMIN_PASSWORD`)."
                ),

                check="test -f __STACKS_DIR__/paperless/compose.yaml",
                verification="test -f __STACKS_DIR__/paperless/compose.yaml",
            ),

            # ══ Pré-remplir Pangolin avec un exemple ═══════════════════════
            # Étape de DOCUMENTATION (comme « menage ») : ni check ni
            # vérification. Pangolin range ses ressources dans SA base, pas
            # dans un fichier qu'on pourrait tester ; et l'application n'écrit rien
            # dans Pangolin (pas de clé d'API). On fournit donc un blueprint
            # prêt à coller — un exemple, pas une configuration imposée.

            # ══ Serveur SFTP (atmoz/sftp) ═══════════════════════════════════
            Etape(
                etape_id="sftp",
                logiciel="sftp",
                titre="Installer un serveur SFTP (optionnel)",
                sous_titre="Déposer et récupérer des fichiers par SSH, avec la page « Stockage », onglet FTP / SFTP",
                optionnelle=True,
                requiert=("dockge",),
                section="Partage de fichiers",
                essentiel=(
                    "On installe un **serveur SFTP** : un dossier où vous (ou un proche) "
                    "déposez et reprenez des fichiers avec un identifiant et un mot de passe,"
                    " par une connexion **chiffrée**, sans accès au reste du serveur. La page"
                    " **Stockage** (onglet FTP / SFTP) de cette application s'y connecte."
                ),
                explication=(
                    "**À quoi ça sert ?** Échanger des fichiers volumineux, recevoir "
                    "des documents d'un tiers, ou alimenter un site, sans donner "
                    "d'accès au serveur lui-même. L'utilisateur `fichiers` est "
                    "**enfermé** (chroot) : il ne voit que son dossier `upload`, "
                    "jamais le reste du disque.\n\n"
                    "**SFTP, pas FTP :** SFTP passe par SSH, donc tout est chiffré — "
                    "identifiant, mot de passe et fichiers. Le FTP classique envoie "
                    "le mot de passe en clair ; on ne l'installe pas ici.\n\n"
                    "**La contrepartie :** un service de plus à tenir à jour, un port "
                    "de plus ouvert sur le réseau, et une image dont l'auteur ne "
                    "publie pas de versions figées (voir « Pour aller plus loin »). "
                    "Si vous n'avez besoin que de **récupérer** un fichier de temps "
                    "en temps, l'onglet FTP / SFTP de la page Stockage peut aussi se connecter directement "
                    "au SSH du serveur (si celui-ci accepte le mot de passe) : inutile "
                    "alors d'installer quoi que ce soit.\n\n"
                    "**Où sont les fichiers :** dans `__SFTP_DATA_DIR__` sur "
                    "le serveur. Le conteneur est jetable, ce dossier non.\n\n"
                    "**Un gros dossier :** un serveur de fichiers peut devenir très volumineux. "
                    "L'emplacement se choisit sur l'écran de connexion de cette page "
                    "(case « Données applicatives volumineuses », par exemple un disque "
                    "dédié monté en `/mnt/data`) — **avant** d'exécuter l'étape : sans "
                    "choix, les fichiers vivent dans la stack, donc sur le disque système.\n\n"
                    "**Le mot de passe** est généré pour vous et écrit dans "
                    "`__STACKS_DIR__/sftp/users.conf` (lisible par root seulement). "
                    "Pour le lire : `sudo cat __STACKS_DIR__/sftp/users.conf` — le "
                    "format est `identifiant:motdepasse:uid`.\n\n"
                    "**Les clés d'hôte** (l'empreinte qui prouve que c'est bien votre "
                    "serveur) sont créées une fois pour toutes dans le dossier de la "
                    "stack et montées dans le conteneur. Sans cela, recréer le "
                    "conteneur ferait changer l'empreinte, et l'onglet FTP / SFTP — "
                    "comme FileZilla — refuserait de se reconnecter par précaution.\n\n"
                    "**Port 2222**, car le 22 est celui du SSH de votre serveur. "
                    "`ufw allow` ouvre ce port au réseau local seulement : "
                    "**ne le redirigez pas sur votre box** sans réfléchir — un mot "
                    "de passe exposé sur Internet se fait attaquer par force brute, "
                    "et rien ne surveille ce conteneur à la manière de fail2ban. "
                    "Pour l'atteindre de l'extérieur, passez par un "
                    "[VPN](lexique:vpn) → [parcours **VPN d'accès distant**]"
                    "(fiche:acces_services).\n\n"
                    "### Se connecter avec l'onglet FTP / SFTP\n\n"
                    "1. page **Stockage**, onglet **FTP / SFTP** → **Nouvelle…** ;\n"
                    "2. protocole **SFTP**, serveur **__HOST_LAN__**, port **2222**, "
                    "identifiant **fichiers**, dossier de départ **/upload** ;\n"
                    "3. le mot de passe lu dans `users.conf`, puis **Se connecter**."
                ),
                aller_plus_loin=(
                    "**Publier un site depuis ce dossier ?** Ce serveur ne sert rien "
                    "sur le web : il stocke. Pour mettre en ligne un site statique "
                    "déposé ici, un conteneur web doit lire un sous-dossier en lecture "
                    "seule, puis être publié par NPM ou Pangolin — la décision et la "
                    "publication sont expliquées dans le parcours [Accéder à ses "
                    "services](fiche:acces_services). Ne publiez "
                    "jamais ce serveur SFTP lui-même.\n\n"
                    "**Et SFTPGo ?** Le parcours « 2 - Débuter un serveur avec Docker » installe déjà "
                    "**SFTPGo**, un autre serveur SFTP : avec une interface web, "
                    "plusieurs utilisateurs, des quotas et des droits par dossier, et "
                    "une image à version figée. Celui-ci est volontairement "
                    "**minimal** (un utilisateur, un fichier de configuration, aucune "
                    "interface). Si vous avez déjà SFTPGo, ou si vous voulez gérer "
                    "plusieurs comptes, c'est lui qu'il faut ; n'installez pas les deux "
                    "sans raison, ils se partageraient le même besoin.\n\n"
                    "L'image `atmoz/sftp` n'a pas de version figée : on suit son "
                    "étiquette `alpine`, mise à jour par son auteur. C'est pratique "
                    "(correctifs de sécurité) mais une mise à jour peut un jour "
                    "changer un comportement — relisez les notes avant de mettre à "
                    "jour la stack depuis Dockge.\n\n"
                    "**Plus sûr que le mot de passe : une clé SSH.** Montez la clé "
                    "publique du client dans `/home/fichiers/.ssh/keys/` (voir la "
                    "documentation de l'image) : le mot de passe devient inutile. "
                    "L'onglet FTP / SFTP de l'appli n'utilise pour l'instant que le "
                    "mot de passe.\n\n"
                    "**Plusieurs utilisateurs :** une ligne de plus dans `users.conf` "
                    "par personne (`nom:motdepasse:uid`, un uid différent chacun), et "
                    "un dossier monté pour chacun dans le compose."
                ),
                aide_echec=(
                    "Le conteneur ne démarre pas ? Regardez ses logs dans Dockge. "
                    "Une erreur sur les clés d'hôte vient presque toujours de leurs "
                    "droits : ce sont des fichiers `ssh_host_*_key` appartenant à "
                    "root, en lecture pour lui seul.\n\n"
                    "« Permission denied » à l'envoi dans `/upload` ? Le dossier "
                    "`data` doit appartenir à l'uid 1001 : "
                    "`sudo chown 1001:1001 __SFTP_DATA_DIR__`.\n\n"
                    "« La clé d'hôte a CHANGÉ » après une recréation : normal si les "
                    "fichiers `ssh_host_*_key` ont été supprimés. Si vous en êtes "
                    "sûr, supprimez l'entrée du serveur dans `known_hosts.json` "
                    "(dossier de données de l'appli)."
                ),
                bilan=(
                    "Le serveur SFTP écoute sur le port **2222**. Dans la page "
                    "**Stockage**, onglet FTP / SFTP : protocole SFTP, serveur `__HOST_LAN__`, port "
                    "2222, identifiant `fichiers`, dossier de départ `/upload`. "
                    "Mot de passe : `sudo cat __STACKS_DIR__/sftp/users.conf`. "
                    "Les fichiers sont dans `__SFTP_DATA_DIR__` ; le complément "
                    "« Déclarer le serveur SFTP dans les sauvegardes » les couvre."
                ),
                check=stack_en_marche("sftp", "sftp"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/sftp __SFTP_DATA_DIR__",
                        legende="Crée le dossier de la stack et celui des fichiers (emplacement choisi à la connexion).",
                    ),
                    Commande(
                        "sudo chown 1001:1001 __SFTP_DATA_DIR__",
                        legende="Donne le dossier de dépôt à l'utilisateur du conteneur (uid 1001).",
                    ),
                    Commande(
                        _CLES_HOTE_SFTP,
                        lisible=(
                            "cd __STACKS_DIR__/sftp\n"
                            "# Chaque clé n'est créée que si elle manque : une clé d'hôte qui\n"
                            "# change fait refuser la connexion par les clients déjà venus.\n"
                            "# -N \"\" : sans phrase de passe (le serveur doit la lire seul).\n"
                            "test -f ssh_host_ed25519_key || \\\n"
                            "    ssh-keygen -q -t ed25519 -N \"\" -f ssh_host_ed25519_key\n"
                            "# La clé RSA, pour les clients anciens qui ne connaissent pas ed25519\n"
                            "test -f ssh_host_rsa_key || \\\n"
                            "    ssh-keygen -q -t rsa -b 3072 -N \"\" -f ssh_host_rsa_key"
                        ),
                        legende="Crée les clés d'hôte du serveur une seule fois, pour qu'elles survivent à une recréation.",
                    ),
                    commande_ecrire_fichier_sudo(
                        "__STACKS_DIR__/sftp/users.conf", _USERS_SFTP, ecraser=False,
                        annotations=_ANNOTATIONS["sftp/users.conf"],
                        legende="Écrit la liste des utilisateurs avec un mot de passe généré (jamais écrasée).",
                    ),
                    Commande(
                        "sudo chmod 600 __STACKS_DIR__/sftp/users.conf",
                        legende="Restreint la lecture du fichier contenant le mot de passe.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/sftp/compose.yaml", _COMPOSE_SFTP,
                        legende="Écrit le compose.yaml du serveur SFTP (port 2222, utilisateur enfermé).",
                        ecraser=False,
                    ),
                    Commande(
                        "docker compose -f __STACKS_DIR__/sftp/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre le serveur SFTP.",
                    ),
                    Commande(
                        "sudo ufw allow 2222/tcp comment 'SFTP'",
                        legende="Autorise le SFTP sur le réseau local (port 2222).",
                    ),
                ),
                verification=(
                    "for i in $(seq 1 15); do "
                    "docker ps --format '{{.Names}}' | grep -qx sftp && exit 0; "
                    "sleep 1; done; exit 1"
                ),
            ),
            _etape_declarer_backup(
                "sftp", "le serveur SFTP", "declarer_backup_sftp", "sftp",
                "Les fichiers déposés (`/home/fichiers/upload`), la liste des "
                "utilisateurs (`users.conf`) et les clés d'hôte du serveur — sans "
                "elles, une restauration ferait changer l'empreinte et chaque client "
                "refuserait de se reconnecter. Le conteneur est arrêté le temps de "
                "l'archive. **Attention à la taille :** un serveur de fichiers est "
                "souvent le plus gros dossier du serveur — vérifiez l'espace libre de "
                "votre destination de sauvegarde, et réglez la rétention en conséquence.",
            ),
            # ══ Faire le ménage ════════════════════════════════════════════
            # Étape de DOCUMENTATION (brique 65) : ni check ni vérification —
            # elle n'installe rien et ne laisse aucune trace côté serveur.
            # Elle ferme le catalogue par ce qu'il ne sait pas faire.
            Etape(
                etape_id="menage",
                logiciel="guide_menage",
                titre="Retirer un logiciel installé ici",
                type="manuelle",
                optionnelle=True,
                section="Faire le ménage",
                essentiel=(
                    "On voit comment retirer un logiciel installé ici. Ce catalogue ne "
                    "désinstalle rien, volontairement : retirer une application supprime des "
                    "données, le geste reste **manuel**. La méthode est dans la fiche "
                    "[Utilisation de Dockge](fiche:usage_dockge), étape « Retirer une stack "
                    "pour de bon »."
                ),
                explication=(
                    "Essayer des logiciels est le bon usage de ce catalogue — donc en "
                    "retirer en fait partie. Autant le faire proprement.\n\n"

                    "### Pourquoi l'appli ne le fait pas à votre place\n\n"
                    "Une désinstallation supprime des [volumes](lexique:volume), donc "
                    "des données, et un dossier entier. Ce sont exactement les "
                    "commandes dont le périmètre n'est pas borné à des objets que "
                    "Docker connaît : l'appli se les interdit partout, sauf dans son "
                    "test de restauration où une garde vérifie le nom du projet. La "
                    "contrepartie de cette prudence est claire — le ménage est à vous, "
                    "et il demande une checklist plutôt qu'un bouton.\n\n"

                    "### Ce que ce catalogue a posé en plus de la stack\n\n"
                    "Plusieurs entrées ne se contentent pas de déployer : elles "
                    "**déclarent une source de sauvegarde** dans cette appli. Retirer "
                    "l'application sans retirer sa déclaration coûte une sauvegarde "
                    "qui échoue chaque nuit sur un conteneur disparu, et une règle "
                    "d'audit rouge que plus rien ne peut satisfaire.\n\n"
                    "L'appli sait le voir : « Sauvegardes » → onglet « Mes applications » "
                    "signale ces **sources orphelines** et propose de retirer la "
                    "déclaration. C'est le seul point du ménage qu'elle peut faire "
                    "pour vous, parce que c'est le seul qui vit sur ce PC.\n\n"

                    "### Le reste\n\n"
                    "Ce que Dockge supprime, ce qu'il laisse (volumes, image, hôte "
                    "NPM et son certificat, règle de pare-feu, enregistrement DNS, "
                    "moniteur Uptime Kuma) et surtout dans quel ordre procéder : "
                    "[Utilisation de Dockge](fiche:usage_dockge)."
                ),
                bilan=(
                    "Le catalogue n'a pas de bouton « désinstaller », et vous savez "
                    "maintenant pourquoi. Deux réflexes suffisent : la fiche "
                    "[Utilisation de Dockge](fiche:usage_dockge) pour la méthode, et "
                    "l'onglet « Mes applications » pour la déclaration de sauvegarde qu'on "
                    "oublie toujours."
                ),
            ),
        )
    )


# ── FAKE À ÉTAT ────────────────────────────────────────────────────────────
# Chaque entrée bascule d'orange à vert INDÉPENDAMMENT des autres (c'est
# précisément ce que ce parcours-menu doit démontrer). Comme dans docker_apps.py,
# le marqueur est posé par la DERNIÈRE commande de son étape.
#
# La garde « dockge » n'a pas besoin d'entrée ici : son check/verification
# (« docker ps … grep -qx dockge ») retombe sur la fixture générique
# `fichier:docker_ps.txt` (core/fake_fixtures.py), qui liste déjà « dockge »
# parmi les conteneurs simulés — exit 0, donc DEJA_FAIT dès la première
# vérification, sans qu'aucune des entrées à conteneur ne soit jamais
# bloquée en démonstration.
FAKE_ETAT = [
    # Homepage s'arrête à l'écriture des fichiers : le dernier modèle pose son
    # marqueur, sans prétendre que l'utilisateur a déjà vérifié puis déployé.
    (r"cat > \S*homepage/config/(?:settings|services)\.yaml", "homepage_ok"),
    # pgAdmin, Adminer, Mailpit : interfaces limitées au serveur (127.0.0.1),
    # plus de `ufw allow` — le `up -d` de leur stack est la dernière commande.
    (r"pgadmin/compose\.yaml up -d", "pgadmin_ok"),
    (r"adminer/compose\.yaml up -d", "adminer_ok"),
    (r"mailpit/compose\.yaml up -d", "mailpit_ok"),
    # ntfy : la dernière commande est la création du compte admin, après le `up -d`.
    (r"ntfy user add --ignore-exists", "ntfy_ok"),
    # AdGuard : la console (3000) est limitée au serveur ; la DERNIÈRE commande
    # est `ufw allow 53/udp` (le DNS, service du réseau local).
    (r"ufw allow 53/udp", "adguard_ok"),
    (r"CREATE EXTENSION IF NOT EXISTS pg_stat_statements", "pgstats_ok"),
    # Services derrière NPM : aucun port publié, donc pas de `ufw allow` — leur
    # marqueur est posé par la DERNIÈRE commande, le `up -d` de leur stack
    # (comme Nextcloud/OpenCloud).
    (r"nextcloud/compose\.yaml up -d", "nextcloud_ok"),
    (r"opencloud/compose\.yaml up -d", "opencloud_ok"),
    # opencloud_radicale ne réécrit pas le compose d'OpenCloud (voir la note dans
    # l'étape) : son marqueur est posé par le redémarrage, sa dernière commande.
    (r"opencloud/compose\.yaml restart opencloud", "opencloud_radicale_ok"),
    (r"wordpress/compose\.yaml up -d", "wordpress_ok"),
    (r"vaultwarden/compose\.yaml up -d", "vaultwarden_ok"),
    (r"jellyfin/compose\.yaml up -d", "jellyfin_ok"),
    # Accélération Intel/AMD : sa dernière commande est le `start` qui suit
    # l'écriture des réglages (son `up -d` pose au passage `jellyfin_ok`, déjà
    # posé puisque l'étape requiert Jellyfin).
    (r"jellyfin/compose\.yaml start jellyfin$", "jellyfin_gpu_ok"),
    # NVIDIA : étape MANUELLE, comme Paperless — ce régex ne matche aucune
    # action, il DÉCLARE le marqueur que le déroulé manuel pose lui-même.
    (r"jellyfin_nvidia: geste manuel", "jellyfin_nvidia_ok"),
    (r"navidrome/compose\.yaml up -d", "navidrome_ok"),
    (r"stirlingpdf/compose\.yaml up -d", "stirlingpdf_ok"),
    (r"omnitools/compose\.yaml up -d", "omnitools_ok"),
    (r"languagetool/compose\.yaml up -d", "languagetool_ok"),
    (r"trilium/compose\.yaml up -d", "trilium_ok"),
    (r"etherpad/compose\.yaml up -d", "etherpad_ok"),
    # Rallly s'arrête avant le déploiement (SMTP à compléter dans Dockge,
    # comme Homepage) : sa dernière commande est le `chmod 640` du .env.
    (r"chmod 640 \S+/rallly/\.env", "rallly_ok"),
    # Paperless est une étape MANUELLE : aucune commande n'est exécutée depuis
    # l'appli, donc ce régex ne matche jamais une action réelle. Il ne sert qu'à
    # DÉCLARER le marqueur (pour que FAKE_CHECKS ait sa contrepartie posée) ; en
    # démonstration, c'est le déroulé manuel qui pose `paperless_ok` lui-même.
    (r"paperless/compose\.yaml up -d", "paperless_ok"),
    (r"listmonk/compose\.yaml up -d", "listmonk_ok"),
    # SFTP : réseau local, pas de NPM — sa dernière commande est le `ufw allow`.
    (r"ssh-keygen -q -t ed25519 -N", "sftp_cles"),
    (r"ufw allow 2222/tcp", "sftp_ok"),
]

# Chaque regex ne vise QUE le check/verification (jamais une commande d'action,
# qui serait alors court-circuitée) — même règle que docker_apps.py.
FAKE_CHECKS = [
    (
        r"test -f \S+/homepage/compose\.yaml && "
        r"test -f \S+/homepage/config/settings\.yaml && "
        r"test -f \S+/homepage/config/services\.yaml",
        "homepage_ok",
    ),
    (r"test -f \S+/pgadmin/compose\.yaml", "pgadmin_ok"),
    (r"test -f \S+/adminer/compose\.yaml", "adminer_ok"),
    (r"test -f \S+/mailpit/compose\.yaml", "mailpit_ok"),
    (r"test -f \S+/ntfy/compose\.yaml", "ntfy_ok"),
    (r"docker exec ntfy wget -q -O - http://localhost:80/v1/health", "ntfy_ok"),
    (r"test -f \S+/adguardhome/compose\.yaml", "adguard_ok"),
    (r"extname='pg_stat_statements'", "pgstats_ok"),
    (r"test -f \S+/nextcloud/compose\.yaml", "nextcloud_ok"),
    (r"test -f \S+/opencloud/compose\.yaml", "opencloud_ok"),
    (r"test -f \S+/opencloud/config/proxy\.yaml", "opencloud_radicale_ok"),
    (r"test -f \S+/wordpress/compose\.yaml", "wordpress_ok"),
    (r"test -f \S+/vaultwarden/compose\.yaml", "vaultwarden_ok"),
    (r"test -f \S+/jellyfin/compose\.yaml", "jellyfin_ok"),
    (r"grep -q /dev/dri \S+/jellyfin/compose\.yaml && ", "jellyfin_gpu_ok"),
    (r"grep -q 'driver: nvidia' \S+/jellyfin/compose\.yaml", "jellyfin_nvidia_ok"),
    (r"test -f \S+/navidrome/compose\.yaml", "navidrome_ok"),
    (r"test -f \S+/stirlingpdf/compose\.yaml", "stirlingpdf_ok"),
    (r"test -f \S+/omnitools/compose\.yaml", "omnitools_ok"),
    (r"test -f \S+/languagetool/compose\.yaml", "languagetool_ok"),
    (r"test -f \S+/trilium/compose\.yaml", "trilium_ok"),
    (r"test -f \S+/etherpad/compose\.yaml", "etherpad_ok"),
    (r"test -f \S+/rallly/compose\.yaml", "rallly_ok"),
    (r"test -f \S+/paperless/compose\.yaml", "paperless_ok"),
    (r"test -f \S+/listmonk/compose\.yaml", "listmonk_ok"),
    (r"grep -qx sftp", "sftp_ok"),
    (r"test -f \S+/sftp/compose\.yaml", "sftp_ok"),
]
