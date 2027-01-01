"""parcours/docker_apps.py — parcours « Docker + applis » (brique 14).

Sur une base saine (parcours 13, conseillé mais pas imposé) : installer Docker
proprement, l'interface **Dockge**, puis déployer les premières applications —
chaque `compose.yaml` étant **affiché intégralement avant écriture**. On apprend à
lire un compose en installant.

Ce fichier n'ajoute que du CONTENU : le moteur (brique 12) n'est pas modifié.
Voir `parcours/demo.py` pour l'anatomie du format.

────────────────────────────────────────────────────────────────────────────────
DÉCISIONS PÉDAGOGIQUES ET TECHNIQUES
────────────────────────────────────────────────────────────────────────────────
• **Docker par le dépôt apt officiel**, jamais `curl | sh` : les mises à jour de
  Docker suivent alors celles du système, et on ne verse pas un script téléchargé
  dans un shell root sans l'avoir lu.
• **`sudo docker …` partout dans ce fichier.** L'ajout au groupe `docker`
  (étape « groupe_docker ») n'est optionnel que pour *ce parcours* : ses
  commandes utilisent `sudo` partout, donc rien ici n'en dépend (les groupes
  d'une session SSH sont figés au login, `sudo` marche toujours, même en
  cours de session). Mais le reste de l'appli (Tableau de bord, Logs, Santé)
  lit Docker **sans sudo**, en tâche de fond — l'étape est donc bien
  indispensable pour elles, et présentée comme telle à l'utilisateur.
• **Un déploiement = un dossier `__STACKS_DIR__/<nom>/compose.yaml`** écrit par
  heredoc : la stack apparaît ensuite dans **Dockge** ET dans le **Tableau de
  bord** / **Mises à jour** de l'appli.
• **Images épinglées** (jamais `:latest` nu), mais **trois régimes différents,
  pas à confondre — et ce n'est pas un choix arbitraire, c'est ce que chaque
  image publie ET ce que chaque appli risque de perdre**.
  `dockge:1` et `nginx-proxy-manager:2` suivent un tag MAJEUR :
  les correctifs de sécurité arrivent automatiquement à la prochaine mise à jour,
  et la détection de MAJ (`core/updates.py`, digest du tag) les voit.
  `sftpgo:v2` suit lui aussi un tag MAJEUR depuis le 04/12/2026 (choix de
  Yannis). Jusque-là il était épinglé sur un patch exact (`v2.7.5`) : Docker Hub
  ne publiait aucun tag majeur flottant (vérifié les 16/08 et 06/09/2026) ; le
  `v2` existe depuis la 2.7.6 (18/09/2026). Il ne franchit jamais une version
  majeure : la base des comptes SFTPGo (une **donnée réelle**) ne subit donc
  que les migrations mineures que SFTPGo applique seul ; un passage en v3
  restera un geste manuel, que la sonde « majeur suivant » de
  `core/updates.py` signalera.
  `glances:latest` est l'**exception délibérée** à la règle : ni tag majeur
  flottant disponible, ni donnée en jeu (conteneur unique, aucun volume applicatif,
  juste le socket Docker en lecture seule). Rester en `latest` ici le remet dans
  le radar de la détection de MAJ, ce qu'un pin exact lui aurait interdit pour
  toujours. Tags vérifiés en juillet 2026.
  Leçon du 05/12/2026 : `latest` est passé à Glances 5, dont l'API a changé
  d'adresse (`/api/5`). Le saut n'était PAS « visible » : Glances tournait,
  seules les courbes se seraient tues. Depuis le 08/12/2026, l'appli et le
  collecteur ne lisent QUE l'API 5 (choix de Yannis : ses serveurs sont les
  seules installations). Un futur Glances 6 referait le même coup : la page
  Mises à jour le signalera, à vérifier avant de l'accepter.
• **Les réseaux par famille sont créés tout au début** (étape « reseaux_familles »,
  avant même Dockge ; liste et raison dans `core/reseaux.py`, 12/10/2026, en
  remplacement de l'ancien réseau unique `proxy`) : chaque application publiable
  rejoint SA famille dès son déploiement ; NPM (ou Pangolin) et Uptime Kuma les
  rejoignent toutes. **Interfaces d'administration confinées (12/10/2026)** :
  Dockge, Glances, Uptime Kuma, SFTPGo et l'admin de NPM (81) publient leur port
  sur `127.0.0.1` SEULEMENT — l'utilisateur les ouvre par le tunnel SSH de
  l'appli (`bloc_ouvrir_par_l_appli`). Raison : un port publié par Docker l'est
  **au-dessus d'ufw**, seule l'adresse d'écoute du compose protège vraiment ;
  et Dockge (socket Docker) vaut root. Conséquence : plus aucun `ufw allow`
  pour ces ports (l'ancienne étape « ouvrir_dockge » est devenue
  « dockge_confine », une vérification sans écriture). Seuls 80/443 de NPM
  restent publiés sur toutes les adresses : c'est leur rôle. Dockge n'entre dans
  aucune famille ; Glances et AutoKuma sont dans `supervision`, SFTPGo dans
  `fichiers` : NPM et Pangolin les atteignent par leur nom, sans détour par
  l'IP LAN. SFTPGo a DEUX entrées web (15/11/2026) : 8080 (administration +
  API + espace utilisateurs, confiné à 127.0.0.1:8082) et 8090, le « drive »,
  sans administration ni API et publié nulle part — la seule que le reverse
  proxy vise (parcours « Accéder à ses services », `SFTPGO_ENV_DRIVE`). (L'ancienne étape optionnelle qui ouvrait
  Glances au LAN a été retirée le 12/10/2026 : interface sans mot de passe.)
  **Une fois NPM installé**, les
  applications ajoutées ensuite depuis le **Catalogue de logiciels** (brique
  26) appliquent la bonne pratique dès l'origine : **aucun port publié**,
  seulement leur famille, NPM (ou Pangolin) les atteignant par leur nom.
• **La publication a déménagé (12/10/2026).** NPM, Pangolin et l'ancienne étape
  « choisir_publication » vivent maintenant dans le parcours à voies
  `acces_services` (« 3 - Accéder à ses services ») : ce parcours-ci s'arrête au
  socle, et tout s'y ouvre depuis l'application. Historique : la section
  « 4. Derrière le reverse proxy » offrait un embranchement : la **voie
  modulaire** (NPM ici, puis Authelia et WireGuard dans leurs parcours) ou la
  **voie tout-en-un** (Pangolin : proxy + auth + tunnels d'un bloc). L'étape de
  choix ne fait que signaler — elle ne bloque rien. L'exclusion réelle repose
  sur la prose et sur le refus de l'installateur Pangolin quand NPM occupe déjà
  80/443 ; un garde-fou `condition` (rendre `npm` « non concernée » si Pangolin
  est là, et l'inverse) est laissé à écrire, avec ses fixtures `--fake`.
  L'étape `pangolin` réutilise l'action `installer_pangolin` du catalogue
  avancé (`modules/installation.py`) — même dialogue, mêmes contrôles, et la
  source de sauvegarde `config` y est déclarée automatiquement au succès.
• **Fenêtre de premier compte.** Dockge, Uptime Kuma et NPM démarrent SANS
  compte administrateur : le premier navigateur qui ouvre leur interface peut en
  créer un. Leur port n'écoute que sur le serveur (régime ci-dessus), mais une
  étape manuelle et NON optionnelle suit quand même chacun de ces déploiements
  pour fermer cette fenêtre tout de suite : le compte est la seconde serrure,
  celle qui tient si un port est un jour republié par erreur.
• **Secrets de BDD.** Aucune application de ce parcours n'en génère plus
  depuis que listmonk est passé au catalogue (11/09/2026) — la convention
  (jeton `__ALEA__`, aléa par ÉTAPE, même valeur dans les deux services d'une
  stack à secret partagé) reste documentée et testée là-bas
  (`parcours/catalogue.py`).
• **Supervision (brique 65), en TOUT DERNIER, après les applications
  optionnelles.** AutoKuma pose automatiquement les premiers moniteurs
  d'Uptime Kuma, à partir de l'inventaire réel du serveur — donc APRÈS
  Glances/SFTPGo/NPM/Pangolin, pas juste après Kuma. Mode **fichiers
  seuls** (`AUTOKUMA__FILES__ENABLED`), jamais le socket Docker : voir le
  commentaire au-dessus de `_COMPOSE_AUTOKUMA`. L'étape « Générer les
  moniteurs de base » (`action_id="generer_moniteurs_kuma"`,
  `modules/installation.py`) est une étape `speciale` SANS `check` (le moteur
  ignore de toute façon le `check` d'une étape spéciale) : rejouable à tout
  moment, sa position ici ne fait que maximiser ce que le premier passage
  capture.
"""
from __future__ import annotations

import shlex

from core import diagnostic
from core.backup_sources import ArchiveSpec, SourceSauvegarde
from core.reseaux import (
    FAMILLES,
    NOMS_FAMILLES,
    commande_creer_familles,
    commande_verifier_familles,
    yaml_reseaux_externes,
    yaml_reseaux_service,
)
from core.parcours import (
    port_publie_en_local,
    stack_en_marche,
    stack_en_marche_confinee,
    BlocAColler,
    Commande,
    Etape,
    Parcours,
    bloc_ouvrir_a_distance,
    bloc_ouvrir_par_l_appli,
    commande_ecrire_fichier_sudo,
    lien_tunnel,
)

# ── Composes (affichés intégralement à l'utilisateur avant écriture) ────────
_COMPOSE_DOCKGE = """\
services:
  dockge:
    image: louislam/dockge:1
    container_name: dockge
    restart: unless-stopped
    ports:
      - 127.0.0.1:5001:5001
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - ./data:/app/data
      - __STACKS_DIR__:__STACKS_DIR__
    environment:
      - DOCKGE_STACKS_DIR=__STACKS_DIR__
"""

# Uptime Kuma rejoint TOUTES les familles de réseaux (core/reseaux.py) : c'est
# ce qui lui permet de surveiller chaque application par son nom. Avec le
# reverse proxy, c'est le seul conteneur dans ce cas.
_COMPOSE_KUMA = (
    """\
services:
  uptime-kuma:
    container_name: uptime-kuma
    image: louislam/uptime-kuma:2
    restart: unless-stopped
    environment:
      # Kuma 2 demande au premier lancement quelle base utiliser : on fixe
      # SQLite (le fichier kuma.db du dossier data, que la sauvegarde archive).
      - UPTIME_KUMA_DB_TYPE=sqlite
    ports:
      - 127.0.0.1:3001:3001
    volumes:
      - ./data:/app/data
    networks:
"""
    + yaml_reseaux_service(NOMS_FAMILLES)
    + "\n"
    + yaml_reseaux_externes(NOMS_FAMILLES)
)

# AutoKuma (brique 65) : lit des fichiers `.json` dans `./monitors` et crée les
# moniteurs correspondants dans Kuma par son API — RIEN d'autre. Deux réglages
# non négociables (voir la brique) :
#   * `AUTOKUMA__DOCKER__ENABLED=false` + `AUTOKUMA__FILES__ENABLED=true` :
#     mode fichiers seuls, donc AUCUN montage de `/var/run/docker.sock`
#     (équivalent root sur l'hôte, injustifiable pour ce rôle) ;
#   * `AUTOKUMA__ON_DELETE=keep` : un fichier supprimé ne détruit jamais un
#     moniteur — au pire il cesse d'être suivi. C'est ce qui permet à l'humain
#     de continuer librement dans l'interface de Kuma sans que l'appli marche
#     dessus.
# Image sur le tag majeur `2` (AutoKuma 2.0.0, stable du 12/11/2025) : depuis
# cette version, les tags SANS préfixe visent Uptime Kuma 2, la même ligne
# majeure que `louislam/uptime-kuma:2` ci-dessus ; les tags `uptime-kuma-v1-*`
# ne servent plus qu'aux serveurs restés en Kuma 1. Les 2.1.0-rc ne sont pas
# des versions stables (vérifié le 31/12/2026 sur ghcr.io et les notes de
# version du dépôt BigBoot/AutoKuma).
_COMPOSE_AUTOKUMA = """\
services:
  autokuma:
    container_name: autokuma
    image: ghcr.io/bigboot/autokuma:2
    restart: unless-stopped
    environment:
      - AUTOKUMA__KUMA__URL=http://uptime-kuma:3001
      - AUTOKUMA__KUMA__USERNAME=${KUMA_USER}
      - AUTOKUMA__KUMA__PASSWORD=${KUMA_PASSWORD}
      - AUTOKUMA__DOCKER__ENABLED=false
      - AUTOKUMA__FILES__ENABLED=true
      - AUTOKUMA__STATIC_MONITORS=/monitors
      - AUTOKUMA__ON_DELETE=keep
      - AUTOKUMA__TAG_NAME=autokuma
    volumes:
      - ./data:/data
      - ./monitors:/monitors
    networks:
      - supervision

networks:
  supervision:
    external: true
"""

# Garde de l'étape « Déployer AutoKuma » (relecture du 31/12/2026). Les compose
# ne sont jamais réécrits (`ecraser=False`) : un serveur installé avant le
# passage en Kuma 2 garde `louislam/uptime-kuma:1`. Y poser maintenant le
# compose neuf (`autokuma:2`, qui ne parle qu'à Kuma 2) donnerait un AutoKuma
# « en marche » qui ne crée aucune surveillance. Le cas inverse (AutoKuma resté
# en `uptime-kuma-v1-*` face à un Kuma passé en 2) casse de la même façon.
# L'étape S'ARRÊTE alors et le dit ; elle ne migre JAMAIS Kuma elle-même : la
# conversion de sa base en version 2 est irréversible, c'est à l'utilisateur
# de la décider (sauvegarde du dossier data d'abord).
# Lecture seule : `docker inspect` et `grep`, sous `sudo sh -c` comme les
# autres commandes Docker du parcours.
_SCRIPT_GARDE_AUTOKUMA = (
    "f=__STACKS_DIR__/autokuma/compose.yaml\n"
    "img=$(docker inspect -f '{{.Config.Image}}' uptime-kuma 2>/dev/null)\n"
    'case "$img" in *:1|*:1.*) kuma1=oui ;; *) kuma1= ;; esac\n'
    'if [ ! -f "$f" ] && [ -n "$kuma1" ]; then\n'
    '  echo "Uptime Kuma est encore en version 1 ($img) : AutoKuma 2 ne peut pas s’y '
    'connecter. Rien n’a été installé. Passez d’abord Uptime Kuma en version 2 (sa base '
    'est convertie sans retour arrière : sauvegardez son dossier data avant), puis '
    'relancez cette étape." >&2\n'
    "  exit 1\n"
    "fi\n"
    'if [ -f "$f" ] && [ -n "$kuma1" ] && ! grep -q "autokuma:uptime-kuma-v1" "$f"; then\n'
    '  echo "AutoKuma est réglé pour Uptime Kuma 2 alors qu’Uptime Kuma est encore en '
    'version 1 ($img) : il ne peut pas s’y connecter. Passez Uptime Kuma en version 2 '
    '(base convertie sans retour arrière : sauvegardez son dossier data avant), ou, dans '
    '$f, remplacez l’image d’AutoKuma par ghcr.io/bigboot/autokuma:uptime-kuma-v1-master ; '
    'puis relancez cette étape." >&2\n'
    "  exit 1\n"
    "fi\n"
    'if [ -f "$f" ] && [ -n "$img" ] && [ -z "$kuma1" ] '
    '&& grep -q "autokuma:uptime-kuma-v1" "$f"; then\n'
    '  echo "AutoKuma est réglé pour Uptime Kuma 1 alors qu’Uptime Kuma est en '
    'version 2 ($img) : il ne peut plus s’y connecter. Dans $f, remplacez son image '
    'par ghcr.io/bigboot/autokuma:2, puis relancez cette étape." >&2\n'
    "  exit 1\n"
    "fi\n"
    "exit 0"
)
_GARDE_AUTOKUMA_VERSION_KUMA = f"sudo sh -c {shlex.quote(_SCRIPT_GARDE_AUTOKUMA)}"
# Sa version commentée, pour l'onglet « Ce que l'appli va faire » (31/12/2026).
_LISIBLE_GARDE_AUTOKUMA = (
    "# Rien n'est modifié : on compare deux versions, et on s'arrête si elles\n"
    "# ne vont pas ensemble.\n"
    "f=__STACKS_DIR__/autokuma/compose.yaml\n"
    "# L'image d'Uptime Kuma en marche (son étiquette dit sa version)\n"
    "img=$(docker inspect -f '{{.Config.Image}}' uptime-kuma)\n"
    "# Étiquette :1 ou :1.x → Uptime Kuma est en version 1\n"
    'case "$img" in *:1|*:1.*) kuma1=oui ;; esac\n'
    "# 1. Première installation face à un Kuma 1 : AutoKuma 2 ne saurait pas\n"
    "#    s'y connecter. Arrêt, avec la marche à suivre.\n"
    'if [ ! -f "$f" ] && [ -n "$kuma1" ]; then exit 1; fi\n'
    "# 2. AutoKuma déjà là, réglé pour Kuma 2, face à un Kuma 1 : arrêt.\n"
    "# 3. AutoKuma réglé pour Kuma 1 (image uptime-kuma-v1), face à un Kuma 2 :\n"
    "#    arrêt. Chaque arrêt dit quelle ligne changer dans $f.\n"
    "exit 0   # versions compatibles : la suite de l'étape peut continuer"
)

# `check` de l'étape : stack en marche (comme `stack_en_marche`), puis la même
# garde de version. « Tout vérifier » repère ainsi un AutoKuma en marche mais
# désaccordé avec Kuma ; l'exécution de l'étape dit alors pourquoi (message de
# la garde). Un seul `sudo sh -c` (jamais deux `sudo` dans une lecture).
_SCRIPT_CHECK_AUTOKUMA = (
    "test -f __STACKS_DIR__/autokuma/compose.yaml || exit 1\n"
    "test \"$(docker inspect -f '{{.State.Running}}' autokuma 2>/dev/null "
    "| grep -cx true)\" -eq 1 || exit 1\n"
    + _SCRIPT_GARDE_AUTOKUMA
)
_CHECK_AUTOKUMA = f"sudo sh -c {shlex.quote(_SCRIPT_CHECK_AUTOKUMA)}"

# `pid: host` suffit pour observer les processus de l'hôte et reste compatible
# avec un réseau Docker. On évite volontairement `network_mode: host` : Glances
# rejoint ainsi la famille `supervision`, où Kuma et le reverse proxy le joignent
# par son nom (publication protégée possible), sans dépendre du pare-feu ou de
# l'adresse LAN de la machine.
# `-t 10` (08/12/2026, Yannis voyait Glances osciller entre 13 et 26 % de
# processeur) : Glances 5 relève TOUS ses modules en continu, même sans
# personne pour les lire, toutes les 2 s par défaut. Toutes les 10 s, c'est
# environ 5 fois moins de travail ; l'appli rafraîchit de toute façon moins
# souvent et le collecteur note un point toutes les 20 s. En prime, les 1 200
# relevés gardés en mémoire par Glances couvrent ~3 h 20 au lieu de ~40 min.
_COMPOSE_GLANCES = """\
services:
  glances:
    container_name: glances
    image: nicolargo/glances:latest
    command: glances -w -t 10
    restart: unless-stopped
    pid: host
    ports:
      - 127.0.0.1:61208:61208
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
    networks:
      - supervision

networks:
  supervision:
    external: true
"""

# Fragment de service (brique 75) : conteneur optionnel qui échantillonne
# Glances en HTTP interne (famille `supervision`, jamais `/var/run/docker.sock` —
# même principe qu'AutoKuma, brique 65) pour garder un historique qui survit
# à la fermeture de l'appli. Image générique (`python:3-alpine`) : le script
# est monté en lecture seule, pas de build.
# `/etc/localtime` en lecture seule (brique 76, signalé par Yannis) : sans ce
# montage, un conteneur Docker démarre en UTC quel que soit le fuseau de
# l'hôte (`timedatectl` ne change rien à l'intérieur du conteneur) — les
# horodatages écrits par `_SCRIPT_COLLECTE` (`datetime.now()`) dérivaient donc
# de l'heure Europe/Paris affichée partout ailleurs dans l'appli (CLAUDE.md),
# ce qui rendait le sélecteur de fenêtre de la brique 76 incompréhensible
# (l'historique semblait toujours s'arrêter des heures « avant maintenant »).
_SERVICE_HISTORIQUE = """\
  glances_historique:
    container_name: glances_historique
    image: python:3-alpine
    restart: unless-stopped
    depends_on:
      - glances
    command: python3 /app/collecte.py
    volumes:
      - ./collecte.py:/app/collecte.py:ro
      - ./historique:/data
      - /etc/localtime:/etc/localtime:ro
    networks:
      - supervision
"""


def _compose_glances_avec_historique() -> str:
    """Dérive le compose étendu de `_COMPOSE_GLANCES` plutôt que de dupliquer
    le service `glances` dans une deuxième constante — évite toute divergence
    si `_COMPOSE_GLANCES` change plus tard."""
    entete, separateur, reste = _COMPOSE_GLANCES.partition("\nnetworks:")
    return f"{entete}\n{_SERVICE_HISTORIQUE}{separateur}{reste}"


# Script autonome (stdlib seule : le conteneur n'a pas accès à `core/`).
# Reproduit volontairement, en plain Python, les mêmes calculs que
# `core/glances.py` (débits, `charge_ratio`, `capteur_temperature_max`, tri des
# processus, filtres d'interfaces et de disques) — DUPLICATION ASSUMÉE : si
# l'API de Glances ou l'un de ces calculs change côté `core/glances.py`, ce
# script doit être mis à jour en miroir (et réciproquement).
# Révision du 08/12/2026 (équilibre ressources / précision, demandé par Yannis) :
# * Glances 5 uniquement (`/api/5`, choix de Yannis) ; seuls les plugins utiles
#   sont lus, jamais `/all` ;
# * un point = une ligne AJOUTÉE à `historique.jsonl` (~200 octets), le fichier
#   n'est réécrit qu'une fois par jour : l'ancien format réécrivait ~4 Mo
#   toutes les 20 s (~18 Go par jour sur le disque) ;
# * débits réseau et disque = moyenne sur les 20 s (compteurs cumulés), sans
#   les interfaces Docker/VPN ni les partitions qui recomptaient les mêmes octets ;
# * mémoire vive et swap en plus.
# Chaîne brute (r"""…""") : le script est écrit tel quel sur le serveur.
_SCRIPT_COLLECTE = r"""import json
import os
import signal
import threading
import time
import urllib.request
from datetime import datetime

# Glances 5 uniquement (API /api/5). Glances 4 (/api/4) n'est plus lu depuis
# le 08/12/2026 : le parcours installe la version 5.
BASE = "http://glances:61208/api/5"
DOSSIER = "/data"
POINTS = os.path.join(DOSSIER, "historique.jsonl")   # une ligne par point
DERNIER = os.path.join(DOSSIER, "dernier.json")      # processus du moment
ANCIEN = os.path.join(DOSSIER, "historique.json")    # format d'avant le 08/12/2026
INTERVALLE = 20  # secondes
MAX_POINTS = 3 * 24 * 3600 // INTERVALLE  # ~3 jours
# Le fichier n'est réécrit (tronqué à MAX_POINTS) qu'une fois par jour ; entre
# deux, chaque point est simplement AJOUTÉ en fin de fichier (~270 octets). Au
# pire, juste avant le compactage, il contient 4 jours de points (~4,7 Mo).
TOURS_ENTRE_COMPACTAGES = 24 * 3600 // INTERVALLE

# Interfaces qui doublent le trafic déjà compté sur la carte réseau physique
# (ponts et paires Docker, VPN) : les additionner gonflerait le débit.
PREFIXES_RESEAU_IGNORES = (
    "lo", "veth", "docker", "br-", "virbr", "tun", "tap", "wg", "tailscale",
    "ifb", "dummy", "sit", "ip6tnl",
)

precedents = {}  # (plugin, nom, champ) -> (compteur cumulé, instant)


def lire(plugin):
    with urllib.request.urlopen(f"{BASE}/{plugin}", timeout=5) as reponse:
        donnees = json.loads(reponse.read().decode())
    # Glances 5 enveloppe les plugins « collection » (network, diskio,
    # sensors...) : {"data": [...], "_levels": ..., "_key": ...}.
    if isinstance(donnees, dict) and isinstance(donnees.get("data"), list):
        return donnees["data"]
    return donnees


def lire_tout():
    # Seulement les plugins utiles (pas /all : le plugin conteneurs, entre
    # autres, peut prendre plusieurs secondes et ne sert à rien ici).
    # Charge illisible = Glances injoignable : le tour est abandonné.
    donnees = {"load": lire("load")}
    for plugin in ("mem", "memswap", "network", "diskio", "sensors"):
        try:
            donnees[plugin] = lire(plugin)
        except Exception:
            donnees[plugin] = None
    try:
        donnees["processlist"] = lire("processlist/top/10")
    except Exception:
        donnees["processlist"] = []
    return donnees


def _nombre(valeur):
    try:
        return float(valeur)
    except (TypeError, ValueError):
        return None


def disque_entier(nom):
    # sda, vdb, nvme0n1, mmcblk0 : oui. sda1, nvme0n1p2, dm-0, loop3 : non
    # (une partition ou un volume chiffré recompterait les mêmes octets).
    for prefixe in ("sd", "vd", "xvd", "hd"):
        if nom.startswith(prefixe) and nom[len(prefixe):].isalpha():
            return True
    if nom.startswith("nvme"):
        return "n" in nom[4:] and "p" not in nom[4:]
    if nom.startswith("mmcblk"):
        return nom[6:].isdigit()
    return False


def debit_kbps(plugin, item, nom, champ, maintenant):
    # Débit MOYEN depuis le point précédent, tiré du compteur cumulé
    # `<champ>_cumul` : un pic de quelques secondes entre deux points compte,
    # au lieu d'être manqué.
    cumul = _nombre(item.get(champ + "_cumul"))
    cle = (plugin, nom, champ)
    if cumul is not None:
        avant = precedents.get(cle)
        precedents[cle] = (cumul, maintenant)
        if avant is not None and cumul >= avant[0] and maintenant > avant[1]:
            return (cumul - avant[0]) / (maintenant - avant[1]) / 1024
    # Premier tour, ou compteur remis à zéro : le champ lui-même, que Glances 5
    # donne déjà en octets par seconde.
    return (_nombre(item.get(champ)) or 0.0) / 1024


def somme_debits(plugin, items, cle_nom, champs, garder, maintenant):
    items = [i for i in (items or []) if isinstance(i, dict)]
    retenus = [i for i in items if garder(str(i.get(cle_nom) or ""))]
    if not retenus:  # noms inattendus : mieux vaut tout compter que rien
        retenus = [i for i in items if not str(i.get(cle_nom) or "").startswith(("lo", "loop"))]
    totaux = []
    for champ in champs:
        totaux.append(sum(
            debit_kbps(plugin, i, str(i.get(cle_nom) or "?"), champ, maintenant) for i in retenus
        ))
    return totaux


def pourcentage(plugin, exiger_total=False):
    # `percent` de mem/memswap ; None si absent, hors bornes, ou sans swap.
    if not isinstance(plugin, dict):
        return None
    if exiger_total and (_nombre(plugin.get("total")) or 0) <= 0:
        return None
    valeur = _nombre(plugin.get("percent"))
    return round(valeur, 1) if valeur is not None and 0 <= valeur <= 100 else None


def temperature_max(capteurs):
    temperatures = [
        c for c in (capteurs or [])
        if isinstance(c, dict)
        and (c.get("type") == "temperature_core"
             or (not c.get("type") and c.get("unit") in ("C", "°C")))
    ]
    if not temperatures:
        return None
    return max(temperatures, key=lambda c: _nombre(c.get("value")) or 0)


def echantillon():
    donnees = lire_tout()
    maintenant = time.monotonic()
    charge = donnees.get("load") or {}
    rx, tx = somme_debits(
        "network", donnees.get("network"), "interface_name", ("bytes_recv", "bytes_sent"),
        lambda nom: not nom.startswith(PREFIXES_RESEAU_IGNORES), maintenant,
    )
    lecture, ecriture = somme_debits(
        "diskio", donnees.get("diskio"), "disk_name", ("read_bytes", "write_bytes"),
        disque_entier, maintenant,
    )
    coeurs = int(_nombre(charge.get("cpucore")) or 0)
    min5 = _nombre(charge.get("min5")) or 0.0
    capteur = temperature_max(donnees.get("sensors"))
    horodatage = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    # Valeurs arrondies : la précision affichée est au dixième, inutile
    # d'écrire 15 décimales à chaque point.
    point = {
        "horodatage": horodatage,
        "charge_min5": round(min5, 2),
        "charge_pct": round(min5 / coeurs * 100, 1) if coeurs else 0.0,
        "reseau_rx_kbps": round(rx, 1),
        "reseau_tx_kbps": round(tx, 1),
        "disque_lecture_kbps": round(lecture, 1),
        "disque_ecriture_kbps": round(ecriture, 1),
        "temperature_max": round(_nombre(capteur.get("value")) or 0.0, 1) if capteur else 0.0,
        "temperature_label": str(capteur.get("label") or "") if capteur else "",
    }
    # Mémoire vive et swap : clés posées seulement quand la valeur est connue.
    memoire = pourcentage(donnees.get("mem"))
    if memoire is not None:
        point["memoire_pct"] = memoire
    swap = pourcentage(donnees.get("memswap"), exiger_total=True)
    if swap is not None:
        point["swap_pct"] = swap
    processus = sorted(
        (p for p in (donnees.get("processlist") or []) if isinstance(p, dict)),
        key=lambda p: _nombre(p.get("cpu_percent")) or 0, reverse=True,
    )[:5]
    dernier = {
        "horodatage": horodatage,
        "temperature_max": point["temperature_max"],
        "temperature_label": point["temperature_label"],
        "processus": [
            {
                "nom": str(p.get("name") or "?"),
                "cpu_pct": round(_nombre(p.get("cpu_percent")) or 0, 1),
                "mem_pct": round(_nombre(p.get("memory_percent")) or 0, 1),
            }
            for p in processus
        ],
    }
    return point, dernier


def ligne(point):
    return json.dumps(point, separators=(",", ":"), ensure_ascii=False) + "\n"


def ecrire_atomique(chemin, texte):
    # Fichier temporaire puis renommage : une lecture ne tombe jamais sur un
    # fichier à moitié écrit.
    tmp = chemin + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(texte)
    os.replace(tmp, chemin)


def lire_points():
    points = []
    try:
        with open(POINTS, encoding="utf-8") as f:
            for brut in f:
                try:
                    point = json.loads(brut)
                except ValueError:
                    continue  # ligne coupée par un arrêt brutal : ignorée
                if isinstance(point, dict):
                    points.append(point)
    except OSError:
        pass
    return points


def reprendre_ancien_format():
    # Un collecteur d'avant le 08/12/2026 réécrivait tout historique.json à
    # chaque tour : ses points sont repris une fois, puis le fichier est retiré.
    if os.path.exists(POINTS) or not os.path.exists(ANCIEN):
        return
    try:
        with open(ANCIEN, encoding="utf-8") as f:
            data = json.load(f)
        points = data.get("points") if isinstance(data, dict) else None
        points = [p for p in points if isinstance(p, dict)] if isinstance(points, list) else []
        ecrire_atomique(POINTS, "".join(ligne(p) for p in points[-MAX_POINTS:]))
        os.remove(ANCIEN)
    except Exception:
        pass


def compacter():
    points = lire_points()
    ecrire_atomique(POINTS, "".join(ligne(p) for p in points[-MAX_POINTS:]))


# Arrêt propre sur `docker stop` (SIGTERM). Ce programme est le processus 1 de
# son conteneur : sans gestionnaire, le noyau IGNORE SIGTERM pour lui, Docker
# attendait 10 s puis le tuait (code 137). Ici, le signal lève seulement un
# drapeau : le point en cours d'écriture est terminé, l'attente est
# interrompue, et le programme sort avec le code 0 (arrêt voulu, sans alerte).
arret = threading.Event()


def demander_arret(signum=None, frame=None):
    arret.set()


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, demander_arret)
    os.makedirs(DOSSIER, exist_ok=True)
    reprendre_ancien_format()
    try:
        compacter()
    except Exception:
        pass
    tours = 0
    while not arret.is_set():
        debut = time.monotonic()
        try:
            point, dernier = echantillon()
            with open(POINTS, "a", encoding="utf-8") as f:
                f.write(ligne(point))
            ecrire_atomique(DERNIER, json.dumps(dernier, ensure_ascii=False))
            tours += 1
            if tours >= TOURS_ENTRE_COMPACTAGES:
                compacter()
                tours = 0
        except Exception:
            pass
        # Cadence régulière : le temps passé à interroger Glances est déduit.
        # `wait` plutôt que `sleep` : un `docker stop` l'interrompt aussitôt.
        arret.wait(max(1.0, INTERVALLE - (time.monotonic() - debut)))
"""



# ── Entrée « drive » de SFTPGo (15/11/2026) ─────────────────────────────────
# SFTPGo sert sur UNE entrée HTTP (le « binding » 0, port 8080 du conteneur) son
# administration (/web/admin), son API (/api/v2) et l'espace des utilisateurs
# (/web/client). Publier cette entrée derrière NPM ou Pangolin publiait donc
# aussi l'administration. On ajoute une DEUXIÈME entrée (binding 1, port 8090)
# qui ne sert QUE l'espace utilisateurs : c'est elle, et elle seule, que le
# reverse proxy vise. L'administration reste sur 127.0.0.1:8082 (tunnel SSH).
#
# Noms vérifiés dans le code de SFTPGo v2.7.5 (internal/config/config.go,
# `getHTTPDBindingFromEnv`) et sa doc (docs.sftpgo.com, « Configuration file »,
# section httpd/bindings) : une entrée d'indice 1 absente du fichier de
# configuration part des valeurs PAR DÉFAUT (port 8080, tout activé), d'où le
# port et les trois interrupteurs écrits explicitement. Le binding 0 du fichier
# livré dans l'image n'est pas touché.
#
# Le port 8090 n'est publié NULLE PART sur le serveur : seuls les conteneurs de
# la famille `fichiers` (NPM, Pangolin) l'atteignent, par le nom `sftpgo`.
# Limite connue : ces mêmes conteneurs atteignent aussi le 8080 (un réseau
# Docker ne filtre pas par port) ; ce qui compte ici, c'est qu'aucune adresse
# publique ne mène à l'administration.
#
# `CLIENT_IP_PROXY_HEADER` + `PROXY_ALLOWED` : SFTPGo lit l'adresse réelle du
# visiteur dans X-Forwarded-For, mais seulement si la requête vient d'un réseau
# Docker (plages privées par défaut de Docker) — utile pour ses journaux.
SFTPGO_PORT_DRIVE = 8090
SFTPGO_ENV_DRIVE = (
    f"SFTPGO_HTTPD__BINDINGS__1__PORT={SFTPGO_PORT_DRIVE}",
    "SFTPGO_HTTPD__BINDINGS__1__ENABLE_WEB_ADMIN=false",
    "SFTPGO_HTTPD__BINDINGS__1__ENABLE_REST_API=false",
    "SFTPGO_HTTPD__BINDINGS__1__ENABLE_WEB_CLIENT=true",
    "SFTPGO_HTTPD__BINDINGS__1__CLIENT_IP_PROXY_HEADER=X-Forwarded-For",
    "SFTPGO_HTTPD__BINDINGS__1__PROXY_ALLOWED=10.0.0.0/8,172.16.0.0/12,192.168.0.0/16",
)
# Les trois réglages qui font la sécurité de l'entrée : ce sont eux que le
# contrôle exige (le reste est du confort).
_ENV_DRIVE_EXIGES = SFTPGO_ENV_DRIVE[:3]
# Bloc YAML `environment:` (4 espaces sous le service, comme `ports:`).
_YAML_ENV_DRIVE = "    environment:\n" + "".join(f"      - {v}\n" for v in SFTPGO_ENV_DRIVE)

_COMPOSE_SFTPGO = """\
services:
  sftpgo:
    image: drakkan/sftpgo:v2
    container_name: sftpgo
    restart: unless-stopped
""" + _YAML_ENV_DRIVE + """\
    ports:
      - 127.0.0.1:8082:8080
    volumes:
      - __SFTPGO_DATA_DIR__:/srv/sftpgo
      - ./config:/var/lib/sftpgo
    networks:
      - fichiers

networks:
  fichiers:
    external: true
"""


def _ecrire(
    chemin: str,
    contenu: str,
    *,
    ecraser: bool = True,
    legende: str = "",
    annotations: tuple[tuple[str, str], ...] = (),
) -> Commande:
    """Heredoc exécuté sous `sudo sh -c`, compatible avec `sudo -S`.

    `annotations` : lignes propres à ce fichier, expliquées au survol en plus
    des règles partagées (`parcours/decorticage.py`)."""
    return commande_ecrire_fichier_sudo(
        chemin, contenu, ecraser=ecraser, legende=legende, annotations=annotations,
    )


# Mises à jour automatiques de Docker (revue sécurité du 10/11/2026) :
# `unattended-upgrades` ne suit par défaut QUE les dépôts d'Ubuntu. Sans cette
# ligne, les correctifs du moteur Docker attendaient un `apt upgrade` manuel,
# alors que le texte promettait qu'ils « arriveraient avec ceux d'Ubuntu ».
# Champs relevés dans le fichier Release du dépôt
# (download.docker.com/linux/ubuntu/dists/<nom de code>/Release) :
# Origin: Docker, Label: Docker CE, Suite: <nom de code> (→ `archive=`).
# Les listes d'apt s'ADDITIONNENT d'un fichier à l'autre : ce fichier à part
# complète celui d'Ubuntu (50unattended-upgrades) sans le modifier.
_FICHIER_MAJ_AUTO_DOCKER = "/etc/apt/apt.conf.d/51gestionnaire-docker"
_CONTENU_MAJ_AUTO_DOCKER = """\
// Ajouté par Gestionnaire Serveur : les correctifs de Docker suivent
// les mises à jour automatiques du système (unattended-upgrades).
Unattended-Upgrade::Origins-Pattern {
        "origin=Docker,label=Docker CE,archive=${distro_codename}";
};
"""
# Lit la configuration EFFECTIVE d'apt : vrai aussi si l'utilisateur a déclaré
# le dépôt Docker ailleurs, par lui-même.
_CHECK_MAJ_AUTO_DOCKER = "apt-config dump | grep -q 'origin=Docker'"


def _aide_confinement(nom: str, dossier: str, ligne: str) -> str:
    """Paragraphe d'aide quand le port d'une interface d'administration n'est
    plus confiné au serveur (check `stack_en_marche_confinee`, 10/11/2026)."""
    return (
        f"**{nom} tourne, mais l'étape reste rouge ?** Son interface est "
        "peut-être publiée sur une autre adresse que celle du serveur seul : le "
        "`compose.yaml` a été modifié depuis (l'application ne le réécrit "
        f"jamais s'il existe). Ouvrez `__STACKS_DIR__/{dossier}/compose.yaml`, "
        f"gardez sous `ports:` la seule ligne `{ligne}`, puis redéployez "
        "(Dockge, **Deploy**). Une ligne sans `127.0.0.1` ouvre l'interface à "
        "tout le réseau, au-dessus du pare-feu."
    )


def _verif_http_et_check(port: int, check: str) -> str:
    """Vérification après déploiement : l'interface répond ET le check passe.

    `_verif_http` se termine par `exit` : on l'isole dans une sous-commande
    `( … )`, sinon il quitterait le shell avant d'évaluer la suite."""
    return f"({_verif_http(port)}) && {check}"


def _verif_http(port: int) -> str:
    """Vérification HTTP avec nouvelle tentative (15 x 1 s).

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



# ── Entrée « drive » de SFTPGo : mise à niveau, contrôle, vérification ──────
# Utilisés par le parcours « Accéder à ses services » (étape « Publier votre
# drive SFTPGo »), qui seul publie quelque chose. Écrits ici, à côté du
# compose, pour ne garder qu'une vérité.
#
# Mise à niveau d'une installation antérieure au 15/11/2026 : le compose n'est
# jamais réécrit (`ecraser=False`), on y INSÈRE donc le bloc `environment:`
# juste sous la ligne de repère `restart: unless-stopped` écrite par ce
# parcours. Refus plutôt que deviner si :
#   * le compose a déjà un `environment:` (on ne fusionne pas deux blocs) ;
#   * une entrée n° 1 existe déjà sans couper l'administration (réglage maison) ;
#   * la ligne de repère manque (compose personnalisé).
# Copie de sécurité `compose.yaml.avant-drive` (la toute première, jamais
# écrasée). Pas de heredoc ni de /dev/stdin : `sudo -S` occupe l'entrée
# standard ; le bloc passe par le remplacement de `sed` (`\n` = saut de ligne).
# La ligne de volume `./config:/var/lib/sftpgo`, repère d'un autre parcours,
# n'est pas touchée.
_LIGNE_SFTPGO_RESTART = "    restart: unless-stopped"
_SED_ENV_DRIVE = _YAML_ENV_DRIVE.rstrip("\n").replace("\n", "\\n")

SCRIPT_SFTPGO_DRIVE = (
    "f=__STACKS_DIR__/sftpgo/compose.yaml; "
    f"if grep -qx '      - {_ENV_DRIVE_EXIGES[1]}' \"$f\"; then exit 0; fi; "
    "if grep -q 'SFTPGO_HTTPD__BINDINGS__1__' \"$f\"; then "
    "echo 'Compose de SFTPGo modifié : une deuxième entrée HTTP existe déjà, à régler à la main.' >&2; "
    "exit 1; fi; "
    "if grep -q '^    environment:' \"$f\"; then "
    "echo 'Compose de SFTPGo modifié : il a déjà un bloc environment, ajoutez les lignes à la main.' >&2; "
    "exit 1; fi; "
    f"if ! grep -qx '{_LIGNE_SFTPGO_RESTART}' \"$f\"; then "
    "echo 'Compose de SFTPGo modifié : ligne de repère introuvable, ajoutez les lignes à la main.' >&2; "
    "exit 1; fi; "
    '[ -e "$f.avant-drive" ] || cp -p "$f" "$f.avant-drive"; '
    f"sed -i 's#^{_LIGNE_SFTPGO_RESTART}$#&\\n{_SED_ENV_DRIVE}#' \"$f\""
)
# Sa version commentée, pour l'onglet « Ce que l'appli va faire » (31/12/2026).
LISIBLE_SFTPGO_DRIVE = (
    "f=__STACKS_DIR__/sftpgo/compose.yaml\n"
    "# L'entrée drive y est déjà ? Rien à faire.\n"
    f"if grep -qx '      - {_ENV_DRIVE_EXIGES[1]}' \"$f\"; then exit 0; fi\n"
    "# Arrêt sans rien changer si le compose a été modifié à la main :\n"
    "# une 2e entrée existe déjà, ou un bloc environment:, ou la ligne de\n"
    f"# repère « {_LIGNE_SFTPGO_RESTART.strip()} » manque.\n"
    "# Copie de sécurité du compose, une seule fois\n"
    '[ -e "$f.avant-drive" ] || cp -p "$f" "$f.avant-drive"\n'
    "# Insère sous le repère (sed -i : modifie le fichier sur place) :\n"
    + "".join(f"#{ligne}\n" for ligne in _YAML_ENV_DRIVE.rstrip("\n").split("\n"))
    + f"# {SFTPGO_PORT_DRIVE} : le drive seul, sans administration (ENABLE_WEB_ADMIN=false)\n"
    "# ni accès de programme (ENABLE_REST_API=false)."
)

# Contrôle (un seul `sudo sh -c`, règle « un sudo par commande ») :
#   1. le conteneur tourne et l'administration reste sur 127.0.0.1 (comme
#      `stack_en_marche_confinee`) ;
#   2. les trois réglages de l'entrée drive sont VRAIMENT dans le conteneur
#      (`.Config.Env`, pas seulement dans le fichier : un compose modifié mais
#      pas redéployé reste rouge) ;
#   3. le port 8090 n'est publié sur aucune adresse du serveur.
_TEST_ENV_DRIVE = (
    "test \"$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' sftpgo "
    "2>/dev/null | grep -cx " + " ".join(f"-e {v}" for v in _ENV_DRIVE_EXIGES)
    + f")\" -eq {len(_ENV_DRIVE_EXIGES)}"
)
_SCRIPT_CHECK_DRIVE = (
    "test \"$(docker inspect -f '{{.State.Running}}' sftpgo 2>/dev/null | grep -cx true)\" -eq 1"
    f" && {port_publie_en_local('sftpgo', 8080)}"
    f" && {_TEST_ENV_DRIVE}"
    f" && test -z \"$(docker port sftpgo {SFTPGO_PORT_DRIVE}/tcp 2>/dev/null)\""
)
CHECK_SFTPGO_DRIVE = (
    "test -f __STACKS_DIR__/sftpgo/compose.yaml && "
    f"sudo sh -c {shlex.quote(_SCRIPT_CHECK_DRIVE)}"
)

# Vérification après redémarrage, par le chemin même du reverse proxy :
# l'adresse du conteneur dans son réseau Docker (le serveur l'atteint, le
# 8090 n'étant publié nulle part). L'espace utilisateurs doit répondre, et
# l'administration comme l'API doivent être ABSENTES (404) sur cette entrée.
# Boucle de 15 x 1 s côté serveur : le conteneur vient de redémarrer.
_SCRIPT_VERIF_DRIVE = (
    "ip=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' sftpgo "
    "2>/dev/null | awk '{print $1}'); "
    "[ -n \"$ip\" ] || exit 1; "
    f"u=http://$ip:{SFTPGO_PORT_DRIVE}; ok=0; "
    "for i in $(seq 1 15); do "
    "if curl -fsS -o /dev/null \"$u/web/client/login\"; then ok=1; break; fi; "
    "sleep 1; done; "
    "[ \"$ok\" = 1 ] || exit 1; "
    "test \"$(curl -s -o /dev/null -w '%{http_code}' \"$u/web/admin/login\")\" = 404 && "
    "test \"$(curl -s -o /dev/null -w '%{http_code}' \"$u/api/v2/token\")\" = 404"
)
# Puis le contrôle lui-même, dans le MÊME `sudo sh -c` (un sudo par commande).
VERIF_SFTPGO_DRIVE = (
    f"sudo sh -c {shlex.quote(_SCRIPT_VERIF_DRIVE + ' && ' + _SCRIPT_CHECK_DRIVE)}"
)

# ── Sources de sauvegarde déclarées à l'installation (brique 47) ────────────
# Une source par appli qui a réellement quelque chose à sauvegarder — Glances
# n'en a pas (aucun volume applicatif, voir son compose plus haut : ni donnée
# ni configuration à perdre). Les noms de conteneur DOIVENT correspondre aux
# `container_name:` des composes ci-dessus (vérifié par
# tests/test_docker_apps.py). Importées par `modules/installation.py`, qui
# les déclare via `core.backup_sources.declarer_source` au moment où l'étape
# satellite correspondante s'exécute — même principe qu'une seule vérité que
# `COMPTE_TUNNEL` dans `parcours/postgresql.py`.
#
# Toutes À FROID (`mode="arret"`, 23/09/2026) : chacune écrit une base SQLite
# dans les chemins archivés (`dockge.db`, `kuma.db` à chaque sonde,
# `sftpgo.db` + fichiers en cours d'envoi, `database.sqlite` + journaux
# d'accès continus pour NPM). Leurs images sont Debian : à chaud, le tar GNU
# échoue en code 1 dès qu'un fichier bouge pendant la lecture. Voir la note
# « Archives À FROID » de `parcours/catalogue.py`.
SPEC_BACKUP_DOCKGE = SourceSauvegarde(
    id="dockge", libelle="Dockge", auto=True,
    archive=ArchiveSpec(conteneur="dockge", chemins=".", base="/app/data", mode="arret"),
)
SPEC_BACKUP_UPTIME_KUMA = SourceSauvegarde(
    id="uptime-kuma", libelle="Uptime Kuma", auto=True,
    archive=ArchiveSpec(conteneur="uptime-kuma", chemins=".", base="/app/data",
                        mode="arret"),
)
SPEC_BACKUP_SFTPGO = SourceSauvegarde(
    id="sftpgo", libelle="SFTPGo", auto=True,
    archive=ArchiveSpec(
        conteneur="sftpgo", chemins="srv/sftpgo var/lib/sftpgo", base="/", mode="arret",
    ),
)


def _etape_declarer_backup(
    app_id: str, titre_app: str, action_id: str, requiert: str, quoi: str
) -> Etape:
    """Étape satellite « déclarer la sauvegarde » (brique 47) : même gabarit
    pour toute appli de ce parcours qui a quelque chose à sauvegarder.

    N'exécute RIEN sur le serveur — l'action (`type="speciale"`) ajoute une
    entrée dans `backup_sources.json`, sur ce PC (voir
    `modules.installation._action_declarer_backup`). Pas de `check` possible :
    rien à observer côté serveur pour un effet purement local. L'action
    elle-même reste idempotente (sans danger à rejouer).
    """
    return Etape(
        etape_id=f"{app_id}_backup",
        titre=f"Déclarer {titre_app} dans les sauvegardes",
        type="speciale",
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
            "Cette déclaration se contente d'ajouter l'entrée : rien ne se "
            "sauvegarde tout seul tant que vous n'avez pas activé la "
            "sauvegarde automatique (page **Sauvegardes**, onglet **Planning**), "
            "ou lancé une sauvegarde manuelle. Ajustez ou retirez cette "
            "source à tout moment depuis la page **Sauvegardes**."
        ),
        bilan=f"{titre_app} est déclaré dans **Sauvegardes**.",
    )


# Check de « Protéger le fichier et relancer AutoKuma » : `.env` en 600, valeurs
# d'exemple remplacées, et conteneur créé APRÈS la dernière écriture du `.env`
# (AutoKuma ne lit ses variables qu'à la création). Un seul `sudo sh -c`.
_SCRIPT_AUTOKUMA_RELANCE = (
    'f=__STACKS_DIR__/autokuma/.env; '
    'test "$(stat -c %a "$f" 2>/dev/null)" = 600 '
    '&& ! grep -q votre_ "$f" '
    "&& c=$(docker inspect -f '{{.Created}}' autokuma 2>/dev/null) "
    '&& test "$(date -d "$c" +%s)" -ge "$(stat -c %Y "$f")"'
)
_CHECK_AUTOKUMA_RELANCE = f"sudo sh -c {shlex.quote(_SCRIPT_AUTOKUMA_RELANCE)}"


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="docker_apps",
        titre="2 - Débuter un serveur avec Docker",
        description=(
            "### Installer Docker, puis vos applications\n\n"
            "Ce parcours installe **Docker**, le moteur qui fera tourner vos "
            "applications, puis **Dockge** pour les gérer depuis un navigateur, "
            "et enfin vos premières applications : un tableau de bord de santé, "
            "une surveillance de vos services et un drive.\n\n"
            "**Chaque `compose.yaml` est affiché en clair avant d'être écrit** : "
            "survolez ses lignes surlignées, et les mots en bleu des commandes, "
            "pour leur sens. C'est la meilleure façon d'apprendre. Les "
            "applications marquées *optionnelles* peuvent être passées et "
            "installées plus tard.\n\n"
            "C'est le deuxième des trois parcours principaux : faites d'abord "
            "« 1 - Base saine », et continuez avec « 3 - Accéder à ses services »."
        ),
        etapes=(
            # ══ 1. Docker par le dépôt officiel ════════════════════════════
            Etape(
                etape_id="installer_docker",
                titre="Installer Docker",
                section="Installer Docker",
                essentiel=(
                    "On installe [Docker](lexique:docker), le moteur qui fera tourner "
                    "toutes vos applications. On passe par le "
                    "[dépôt](lexique:depot) officiel de Docker, déclaré à apt : apt "
                    "n'acceptera que des paquets signés par Docker."
                ),
                explication=(
                    "### Pourquoi Docker ?\n\n"
                    "Docker fait tourner chaque application dans un "
                    "[conteneur](lexique:conteneur) : une boîte qui contient "
                    "l'application et tout ce dont elle a besoin, isolée du reste du "
                    "serveur. Elle s'installe en une commande, se met à jour en "
                    "changeant de boîte, et se retire sans laisser de traces. Toutes "
                    "les applications de ce parcours et des suivants fonctionnent "
                    "ainsi.\n\n"
                    "### Pourquoi par le dépôt officiel ?\n\n"
                    "Beaucoup de tutoriels proposent `curl -fsSL https://get.docker.com "
                    "| sh` : cela télécharge un script et l'exécute aussitôt en "
                    "administrateur, sans que personne ne l'ait lu. Ici, on déclare le "
                    "dépôt de Docker à apt avec sa **clé de signature** : apt "
                    "n'acceptera que des paquets signés par Docker. Ses mises à jour "
                    "passent par apt, comme celles du système ; l'étape suivante les "
                    "rend automatiques.\n\n"
                    "### Le déroulé\n\n"
                    "Préparer deux outils, ranger la clé de Docker, déclarer son "
                    "dépôt, rafraîchir la liste des logiciels, puis installer. "
                    "Survolez les mots d'une commande pour leur sens. La vérification "
                    "lance enfin le conteneur de test `hello-world` : s'il répond, "
                    "Docker fonctionne vraiment."
                ),
                aide_echec=(
                    "Les causes les plus fréquentes :\n\n"
                    "- le serveur n'a pas accès à Internet (le dépôt et "
                    "`hello-world` viennent tous deux d'Internet) ;\n"
                    "- une autre installation est en cours et apt est verrouillé.\n\n"
                    "Relisez le message sous la commande qui a échoué. L'étape peut "
                    "être relancée sans risque."
                ),
                bilan=(
                    "Docker est installé, et il a fait tourner son premier conteneur "
                    "de test. L'étape suivante ajoute ses correctifs aux mises à jour "
                    "automatiques."
                ),
                check="command -v docker",
                commandes=(
                    Commande(
                        "sudo apt-get install -y ca-certificates curl", timeout=300,
                        legende="Installe de quoi vérifier les sites HTTPS et télécharger.",
                    ),
                    Commande(
                        "sudo install -m 0755 -d /etc/apt/keyrings",
                        legende="Crée le dossier où apt range les clés de signature des dépôts.",
                    ),
                    Commande(
                        "sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg "
                        "-o /etc/apt/keyrings/docker.asc",
                        legende="Télécharge la clé publique avec laquelle Docker signe ses paquets.",
                    ),
                    Commande(
                        "sudo chmod a+r /etc/apt/keyrings/docker.asc",
                        legende="Rend cette clé lisible par apt.",
                    ),
                    Commande(
                        "sudo sh -c 'echo \"deb [arch=$(dpkg --print-architecture) "
                        "signed-by=/etc/apt/keyrings/docker.asc] "
                        "https://download.docker.com/linux/ubuntu "
                        "$(. /etc/os-release && echo \"$VERSION_CODENAME\") stable\" "
                        "> /etc/apt/sources.list.d/docker.list'",
                        lisible=(
                            "# Écrit une ligne dans /etc/apt/sources.list.d/docker.list,\n"
                            "# le fichier qui déclare le dépôt de Docker à apt :\n"
                            "deb                                 # un dépôt de paquets\n"
                            "  [arch=$(dpkg --print-architecture) # pour le processeur de ce serveur (amd64…)\n"
                            "   signed-by=…/docker.asc]          # n'accepter que des paquets signés par Docker\n"
                            "  https://download.docker.com/linux/ubuntu   # l'adresse du dépôt\n"
                            "  $(. /etc/os-release && echo \"$VERSION_CODENAME\")  # le nom de code de votre Ubuntu\n"
                            "  stable                            # la version stable, pas les essais"
                        ),
                        legende="Déclare le dépôt officiel de Docker à apt, lié à sa clé de signature.",
                    ),
                    Commande(
                        "sudo apt-get update", timeout=300,
                        legende="Rafraîchit la liste des logiciels : apt découvre ceux du dépôt Docker.",
                    ),
                    Commande(
                        "sudo apt-get install -y docker-ce docker-ce-cli "
                        "containerd.io docker-buildx-plugin docker-compose-plugin",
                        timeout=900,
                        legende="Installe le moteur Docker et ses modules, dont « docker compose ».",
                    ),
                ),
                verification="sudo docker run --rm hello-world",
            ),
            # ══ 1bis. Correctifs de Docker automatiques ══════════════════════
            Etape(
                etape_id="docker_maj_auto",
                titre="Recevoir automatiquement les correctifs de Docker",
                section="Installer Docker",
                requiert=("installer_docker",),
                essentiel=(
                    "Les mises à jour automatiques réglées dans « Base saine » ne "
                    "suivent que les logiciels d'Ubuntu. Docker vient d'un autre "
                    "[dépôt](lexique:depot) : on l'ajoute à la liste, pour que ses "
                    "correctifs de sécurité s'installent seuls, eux aussi."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Le programme qui installe les mises à jour la nuit "
                    "(`unattended-upgrades`) ne prend, par prudence, que ce qui vient "
                    "d'Ubuntu. Sans ce réglage, une faille corrigée dans Docker resterait "
                    "ouverte jusqu'à ce que vous lanciez vous-même une mise à jour. Or "
                    "Docker tourne en administrateur et fait vivre toutes vos "
                    "applications : c'est un logiciel qu'on veut tenir à jour.\n\n"

                    "### Ce que fait l'étape\n\n"
                    "Elle écrit un petit fichier à part, affiché en clair dans « Ce qui "
                    "va se passer ». Il ajoute le dépôt de Docker à la liste de ceux que "
                    "les mises à jour automatiques suivent, sans toucher au réglage "
                    "d'Ubuntu. Pour revenir en arrière, il suffit de supprimer ce "
                    "fichier.\n\n"

                    "### Ce qu'il faut savoir\n\n"
                    "Quand Docker se met à jour, il redémarre : vos conteneurs "
                    "s'arrêtent quelques secondes, puis repartent seuls (ceux de ces "
                    "parcours sont réglés pour cela). Cela arrive au plus une fois par "
                    "jour, au moment des mises à jour automatiques. Le réglage n'a "
                    "d'effet que si l'étape « Activer les mises à jour de sécurité "
                    "automatiques » de « Base saine » est faite."
                ),
                aller_plus_loin=(
                    "### Lire la ligne du fichier\n\n"
                    "`origin=Docker,label=Docker CE` désigne le dépôt de Docker par les "
                    "noms qu'il annonce lui-même. `archive=${distro_codename}` se "
                    "remplace par le nom de code de votre Ubuntu : seuls les paquets "
                    "prévus pour votre version sont pris.\n\n"
                    "### Vérifier à la main\n\n"
                    "`sudo unattended-upgrade --dry-run --debug` simule une passe et "
                    "affiche la liste des dépôts suivis : celui de Docker doit y "
                    "figurer."
                ),
                aide_echec=(
                    "L'écriture d'un fichier dans `/etc/apt/apt.conf.d` ne demande que "
                    "les droits administrateur : le plus souvent, c'est le mot de passe "
                    "`sudo` qui a été refusé. L'étape peut être relancée sans risque."
                ),
                bilan=(
                    "Les correctifs de Docker s'installeront désormais avec ceux "
                    "d'Ubuntu, sans intervention de votre part."
                ),
                check=_CHECK_MAJ_AUTO_DOCKER,
                commandes=(
                    commande_ecrire_fichier_sudo(
                        _FICHIER_MAJ_AUTO_DOCKER,
                        _CONTENU_MAJ_AUTO_DOCKER,
                        legende="Ajoute le dépôt Docker aux mises à jour automatiques.",
                        annotations=(
                            ("origin=Docker,label=Docker CE",
                             "Le dépôt officiel de Docker, désigné par les noms qu'il "
                             "annonce lui-même."),
                            ("${distro_codename}",
                             "Remplacé par le nom de code de votre Ubuntu : seuls les "
                             "paquets prévus pour votre version sont pris."),
                        ),
                    ),
                ),
                verification=_CHECK_MAJ_AUTO_DOCKER,
            ),
            # ══ 2. Groupe docker (requise par l'appli, pas par ce parcours) ═
            Etape(
                etape_id="groupe_docker",
                titre="Ajouter votre compte au groupe docker",
                requiert=("installer_docker",),
                essentiel=(
                    "On ajoute votre compte au groupe `docker`. Le Tableau de bord, "
                    "les Logs et la Supervision lisent Docker en arrière-plan, sans pouvoir "
                    "vous demander de mot de passe à chaque instant : sans ce groupe, "
                    "ils resteraient vides."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Piloter Docker demande normalement des droits d'administrateur "
                    "(`sudo docker …`). Les membres du groupe `docker`, eux, le "
                    "pilotent directement. Les commandes de ce parcours utilisent "
                    "toujours `sudo` et n'en ont pas besoin ; ce sont les pages de "
                    "l'application, qui se rafraîchissent seules, qui en dépendent.\n\n"
                    "### À savoir\n\n"
                    "Être dans ce groupe donne presque les mêmes pouvoirs que "
                    "[root](lexique:root) : un conteneur peut accéder à n'importe quel "
                    "dossier du serveur. C'est le prix d'un tableau de bord qui se met "
                    "à jour tout seul ; réservez donc ce groupe à votre propre "
                    "compte.\n\n"
                    "### La conséquence pour votre clé SSH\n\n"
                    "La clé créée par l'application (`~/.ssh/gestionnaire_serveur/id_gestionnaire`, sur "
                    "votre PC) n'a pas de phrase de passe : c'est ce qui permet à "
                    "l'application de se connecter seule. Avec ce groupe, **qui copie "
                    "ce fichier** depuis votre PC devient, en pratique, administrateur "
                    "du serveur, sans avoir besoin du mot de passe `sudo`. Protégez "
                    "donc votre PC comme vous protégez le serveur : session Windows "
                    "avec mot de passe, disque chiffré (BitLocker) si possible, et pas "
                    "de copie de ce fichier sur une clé USB ou un cloud non chiffrés. "
                    "Si le PC est perdu ou volé, retirez sa clé du serveur (page "
                    "**Sécurité**).\n\n"
                    "### Pour que ça prenne effet : une reconnexion\n\n"
                    "Les groupes d'une connexion sont fixés au moment où elle s'ouvre. "
                    "L'étape suivante rouvre la connexion de l'application pour vous : "
                    "le Tableau de bord verra alors vos conteneurs."
                ),
                aide_echec=(
                    "La commande ne modifie qu'un compte : le plus souvent, c'est le "
                    "mot de passe `sudo` qui a été refusé. Si l'étape réussit mais que "
                    "le Tableau de bord reste vide, c'est la reconnexion (étape "
                    "suivante) qui manque."
                ),
                bilan=(
                    "Votre compte est dans le groupe `docker`. L'étape suivante "
                    "reconnecte l'application pour que le Tableau de bord en profite."
                ),
                # `id -nG "$USER"` lit les groupes du COMPTE, pas ceux de la
                # session : vert dès l'ajout, sans attendre une reconnexion.
                check='id -nG "$USER" | grep -qw docker',
                commandes=(
                    Commande(
                        'sudo usermod -aG docker "$USER"',
                        legende="Ajoute votre compte au groupe docker (effet à la prochaine connexion).",
                    ),
                ),
            ),
            # ══ 2a. Reconnecter l'application (spéciale) ═══════════════════
            Etape(
                etape_id="reconnecter_appli",
                titre="Reconnecter l'application",
                type="speciale",
                action_id="reconnecter_appli",
                requiert=("groupe_docker",),
                essentiel=(
                    "On rouvre la connexion de l'application, pour qu'elle profite "
                    "du groupe `docker` : le Tableau de bord, les Logs et la "
                    "Supervision pourront alors lire vos conteneurs."
                ),
                explication=(
                    "### Pourquoi se reconnecter ?\n\n"
                    "Un compte reçoit ses groupes au moment où sa connexion s'ouvre. "
                    "La connexion de l'application date d'avant l'étape précédente : "
                    "elle ne sait pas encore que votre compte est dans le groupe "
                    "`docker`. La rouvrir suffit ; rien n'est modifié sur le serveur.\n\n"
                    "La connexion de ce parcours n'en a pas besoin : ses commandes "
                    "passent par `sudo`."
                ),
                aide_echec=(
                    "L'application n'a pas encore de serveur dans ses Réglages : "
                    "terminez « Base saine » par l'étape « Brancher l'application "
                    "sur ce serveur », ou renseignez les Réglages, puis relancez "
                    "cette étape."
                ),
                bilan=(
                    "La connexion de l'application est à jour : le Tableau de bord "
                    "voit les conteneurs du serveur qu'elle suit."
                ),
            ),
            # ══ 2bis. Rotation des logs Docker ═════════════════════════════
            Etape(
                etape_id="rotation_logs",
                titre="Régler Docker : rotation des logs et plages réseau",
                section="Installer Docker",
                requiert=("installer_docker",),
                essentiel=(
                    "On règle Docker avant d'y installer quoi que ce soit : les "
                    "journaux de chaque conteneur seront limités en taille, et Docker "
                    "pourra créer autant de réseaux que nécessaire. Ce réglage "
                    "demande de redémarrer Docker : aujourd'hui, cela ne coupe rien."
                ),
                explication=(
                    "### Premier réglage : limiter les journaux\n\n"
                    "Docker garde tout ce qu'affiche chaque conteneur dans un fichier "
                    "de [journal](lexique:journal), **sans limite** par défaut. Un "
                    "service bavard peut ainsi remplir le disque en quelques mois. "
                    "Ici, chaque conteneur a droit à 3 fichiers de 10 Mo, soit "
                    "30 Mo au plus.\n\n"
                    "### Second réglage : assez de réseaux\n\n"
                    "Chaque [réseau Docker](lexique:reseau-docker) reçoit une plage "
                    "d'adresses. Avec son réglage d'origine, Docker n'en a qu'une "
                    "trentaine à distribuer, et chaque application en consomme une : "
                    "on tomberait vite à court. Des plages plus petites (254 adresses, "
                    "bien assez pour une application) en offrent des milliers.\n\n"
                    "### Pourquoi maintenant ?\n\n"
                    "Ces réglages, rangés dans `/etc/docker/daemon.json`, ne "
                    "s'appliquent qu'après un redémarrage de Docker, qui arrête tous "
                    "les conteneurs en cours. Aucune application n'est encore "
                    "installée : c'est le seul moment où ce redémarrage ne coupe "
                    "rien.\n\n"
                    "Si le fichier contient déjà d'autres réglages, ils sont gardés, "
                    "et une copie de l'ancien est conservée. Le détail est dans « Lire "
                    "ce script ligne par ligne », sous la commande."
                ),
                aller_plus_loin=(
                    "### Sur un serveur déjà en service\n\n"
                    "La page **Audit** vérifie ces mêmes réglages et sait les poser. "
                    "Là-bas, le redémarrage de Docker couperait vos applications : "
                    "l'Audit vous laisse choisir le moment.\n\n"
                    "### Ce que ça ne répare pas\n\n"
                    "La limite vaut pour les conteneurs créés **après** le réglage, "
                    "et ne réduit pas un journal déjà volumineux. Ici, il n'y en a "
                    "encore aucun."
                ),
                aide_echec=(
                    "Si cette étape échoue :\n\n"
                    "- vérifiez que Docker a bien été installé (étape "
                    "précédente) ;\n"
                    "- vérifiez que `/etc/docker/daemon.json`, s'il existe déjà, "
                    "contient du JSON valide — le script s'arrête sans rien "
                    "modifier si ce n'est pas le cas ;\n"
                    "- vérifiez que le démon Docker a bien redémarré avec "
                    "`sudo systemctl status docker`.\n\n"
                    "Cette étape peut être relancée sans risque : elle conserve "
                    "les réglages déjà présents dans le fichier."
                ),
                bilan=(
                    "Docker est réglé : 30 Mo de journaux au plus par conteneur, et "
                    "des milliers de réseaux possibles. Son redémarrage n'a rien "
                    "coupé, puisqu'aucune application ne tournait encore."
                ),
                check=(
                    "test -f /etc/docker/daemon.json && "
                    "grep -q '\"max-size\"' /etc/docker/daemon.json && "
                    "grep -q '\"default-address-pools\"' /etc/docker/daemon.json"
                ),
                commandes=(
                    Commande(
                        diagnostic.build_daemon_json_ecrire_cmd(),
                        lisible=(
                            "set -e        # s'arrêter à la première erreur\n"
                            "F=/etc/docker/daemon.json\n"
                            "# 1. S'il existe déjà, en garder une copie datée (daemon.json.bak-…).\n"
                            "# 2. Un petit programme Python relit le fichier, AJOUTE les réglages\n"
                            "#    manquants sans toucher aux autres, et écrit le résultat à côté :\n"
                            "#      \"log-opts\": {\"max-size\": \"10m\", \"max-file\": \"3\"}\n"
                            "#      \"default-address-pools\": [… des plages de taille /24 …]\n"
                            "# 3. Vérifier que le résultat est du JSON valide (json.tool).\n"
                            "#    Sinon, set -e arrête tout : l'ancien fichier reste en place.\n"
                            "# 4. Lisible par tous (chmod 644), puis remplacer l'ancien (mv)."
                        ),
                        legende=(
                            "Écrit log-opts (max-size 10m, max-file 3) et des "
                            "plages réseau /24 dans daemon.json, en conservant le reste."
                        ),
                    ),
                    Commande(
                        "sudo systemctl restart docker",
                        legende=(
                            "Redémarre Docker pour appliquer le réglage "
                            "(aucun conteneur à couper ici)."
                        ),
                    ),
                ),
                verification="systemctl is-active --quiet docker",
            ),
            # ══ 3. Dossier des stacks ══════════════════════════════════════
              Etape(
                  etape_id="dossier_stacks",
                  titre="Créer le dossier des stacks",
                  section="Organiser le serveur",
                  essentiel=(
                      "On crée le dossier où vivront toutes vos applications, une par "
                      "sous-dossier. Une règle simple, **une application = un "
                      "dossier**, que Dockge, les sauvegardes et cette application "
                      "savent suivre."
                  ),
                  explication=(
                      "### Pourquoi un dossier commun ?\n\n"

                      "Chaque application (on dit une [stack](lexique:stack)) aura son "
                      "sous-dossier, avec son fichier `compose.yaml` et ses données :\n\n"

                      "```text\n"
                      "__STACKS_DIR__/\n"
                      "├── glances/\n"
                      "├── uptime-kuma/\n"
                      "├── sftpgo/\n"
                      "└── ...\n"
                      "```\n\n"

                      "- chaque application reste indépendante des autres ;\n"
                      "- une sauvegarde sait où chercher ;\n"
                      "- Dockge et cette application retrouvent seules ce qui est "
                      "installé.\n\n"

                      "C'est l'organisation de la plupart des serveurs Docker."
                  ),
                  aller_plus_loin=(
                      "### Une stack, plusieurs conteneurs\n\n"

                      "Une stack regroupe tout ce qui forme une application : un ou "
                      "plusieurs conteneurs, leurs réseaux et leurs données. Glances ou "
                      "Uptime Kuma n'ont qu'un conteneur ; Nextcloud en a plusieurs. "
                      "Chacune garde pourtant un seul dossier.\n\n"

                      "L'emplacement `__STACKS_DIR__` se règle dans les **Réglages** de "
                      "l'application."
                  ),
                  bilan=(
                      "Le dossier `__STACKS_DIR__` est prêt à accueillir vos "
                      "applications."
                  ),
                  check="test -d __STACKS_DIR__",
                  commandes=(
                      Commande(
                          "sudo mkdir -p __STACKS_DIR__",
                          legende="Crée le dossier qui accueillera toutes les stacks Docker.",
                      ),
                  ),
              ),
            # ══ 3bis. Réseaux par famille ═══════════════════════════════════
            # Remplace l'ancien réseau unique `proxy` (12/10/2026) : voir
            # core/reseaux.py pour la liste et la raison.
              Etape(
                  etape_id="reseaux_familles",
                  titre="Créer les réseaux par famille d'applications",
                  section="Organiser le serveur",
                  requiert=("installer_docker", "dossier_stacks"),
                  essentiel=(
                      "On crée sept [réseaux Docker](lexique:reseau-docker), un par "
                      "**famille** d'applications (fichiers, médias, web…). Une "
                      "application ne voit que les autres membres de sa famille : si "
                      "l'une est piratée, elle ne peut pas atteindre les autres."
                  ),
                  explication=(
                      "### Pourquoi des familles ?\n\n"

                      "Sur un même réseau Docker, les conteneurs se joignent **par leur "
                      "nom**. C'est pratique, mais si toutes les applications partagent "
                      "un seul réseau, une application piratée (un site web, par "
                      "exemple) peut appeler toutes les autres de l'intérieur.\n\n"

                      "On range donc les applications par famille, comme les pièces "
                      "d'une maison :\n\n"
                      + "".join(f"- `{nom}` : {contenu} ;\n" for nom, contenu in FAMILLES)
                      + "\n"
                      "**Deux conteneurs seulement ont la clé de toutes les pièces** : "
                      "le [reverse proxy](lexique:reverse-proxy) du parcours suivant, "
                      "qui doit joindre chaque application pour la publier, et Uptime "
                      "Kuma, qui doit les joindre pour les surveiller. Dockge, lui, "
                      "n'entre dans aucune : il n'en a pas besoin.\n\n"

                      "### Pourquoi si tôt ?\n\n"

                      "La liste est fixe et créée une fois pour toutes. Chaque "
                      "application installée ensuite rejoint sa famille dès son "
                      "installation : vous le verrez sous `networks:` dans chaque "
                      "`compose.yaml`. La commande ne recrée pas un réseau qui existe "
                      "déjà : la relancer ne change rien."
                  ),
                  aller_plus_loin=(
                      "### La base de données reste dans sa stack\n\n"

                      "Une application qui a sa propre base (Nextcloud, WordPress…) "
                      "met **seulement son service web** dans sa famille. La base "
                      "reste sur le réseau privé de sa stack : ni le reverse proxy ni "
                      "les autres applications de la famille ne la voient.\n\n"

                      "### Le revers : le reverse proxy est la pièce maîtresse\n\n"

                      "Puisqu'il voit toutes les familles, un reverse proxy compromis "
                      "verrait tout. C'est déjà le conteneur le plus exposé (il reçoit "
                      "le trafic d'Internet) : gardez-le à jour en priorité, depuis la "
                      "page **Mises à jour**."
                  ),
                  bilan=(
                      "Les sept réseaux par famille existent. Chaque application "
                      "installée à partir de maintenant rejoint la sienne : vous le "
                      "verrez dans chaque `compose.yaml` affiché avant écriture."
                  ),
                  check="sudo sh -c '" + commande_verifier_familles() + "'",
                  commandes=(
                      Commande(
                          "sudo sh -c '" + commande_creer_familles() + "'",
                          lisible=(
                              "# Pour chacune des sept familles…\n"
                              f"for r in {' '.join(NOMS_FAMILLES)}; do\n"
                              "    # … si le réseau n'existe pas (inspect échoue), le créer.\n"
                              '    docker network inspect "$r" || docker network create "$r"\n'
                              "done\n"
                              "# (>/dev/null et 2>&1 font taire les messages : seul compte\n"
                              "#  le résultat, et un réseau existant est laissé tel quel.)"
                          ),
                          legende="Crée les réseaux par famille qui manquent (idempotent) : les applications suivantes les rejoignent dès leur installation.",
                      ),
                  ),
              ),
            # ══ 4. Dockge ══════════════════════════════════════════════════

              Etape(
                  etape_id="dockge",
                  titre="Installer Dockge",
                  section="Gérer ses applications : Dockge",
                  requiert=("installer_docker", "dossier_stacks"),
                  essentiel=(
                      "On installe [Dockge](lexique:dockge), une interface web pour "
                      "gérer vos applications Docker depuis un navigateur. C'est aussi "
                      "votre premier fichier `compose.yaml` : ceux des étapes suivantes "
                      "suivent le même modèle, prenez le temps de le lire."
                  ),
                  explication=(
                      "### Pourquoi Dockge ?\n\n"

                      "Dockge montre vos applications, les démarre et les arrête, "
                      "affiche leurs [journaux](lexique:logs) et permet de modifier leur "
                      "`compose.yaml`, le tout depuis un navigateur. Il complète cette "
                      "application sans la remplacer : elle pilote le serveur depuis "
                      "votre ordinateur, Dockge vit sur le serveur. Elle peut ainsi "
                      "mettre Dockge à jour sans dépendre de lui.\n\n"

                      "### Votre premier `compose.yaml`\n\n"

                      "Un fichier [compose](lexique:compose) décrit une application : "
                      "quelle image télécharger, quels ports ouvrir, quels dossiers "
                      "garder. Le voici en clair dans « Ce qui va se passer », ci-dessous : "
                      "**survolez chaque ligne surlignée** pour son sens.\n\n"

                      "Deux lignes comptent plus que les autres :\n\n"

                      "- `127.0.0.1:5001:5001` : l'interface n'écoute **que sur le "
                      "serveur**. Ce n'est pas le pare-feu qui protège un port de "
                      "Docker, c'est cette [adresse d'écoute](lexique:adresse-ecoute) ;\n"
                      "- `/var/run/docker.sock` : le [socket "
                      "Docker](lexique:socket-docker), qui donne à Dockge la main sur "
                      "Docker, donc sur tout le serveur. C'est son métier, et c'est "
                      "pourquoi son interface doit rester fermée au réseau.\n\n"

                      + bloc_ouvrir_par_l_appli("dockge", 5001, "Dockge")
                  ),
                  aller_plus_loin=(
                      "### Pourquoi un fichier compose plutôt qu'une commande ?\n\n"

                      "Docker sait lancer un conteneur en une commande (`docker run`), "
                      "mais elle devient vite longue et s'oublie. Un `compose.yaml` "
                      "garde toute la recette dans un fichier lisible, qu'on relance, "
                      "modifie ou sauvegarde. C'est aujourd'hui la façon habituelle "
                      "d'installer une application auto-hébergée.\n\n"

                      "### Pourquoi Dockge vit dans `/opt/dockge` ?\n\n"

                      "Dockge gère tout ce qui se trouve dans `__STACKS_DIR__`. Rangé à "
                      "part, il ne se gère pas lui-même : on ne risque pas de l'arrêter "
                      "depuis sa propre interface."
                  ),
                  aide_echec=(
                      "Si Dockge ne démarre pas, vérifiez d'abord que l'étape « Installer "
                      "Docker » est en place. Ses journaux sont ensuite dans la page "
                      "**Logs** (conteneur `dockge`)."
                  ),
                  bilan=(
                      "Votre **première application Docker** tourne. Vous savez lire un "
                      "`compose.yaml` : les applications suivantes en introduisent "
                      "chacune une notion de plus."
                  ),
                  check="sudo docker ps --format '{{.Names}}' | grep -qx dockge",
                  commandes=(
                      Commande(
                          "sudo mkdir -p /opt/dockge",
                          legende="Crée le dossier qui contiendra les fichiers de Dockge.",
                      ),
                      _ecrire(
                          "/opt/dockge/compose.yaml", _COMPOSE_DOCKGE,
                          legende="Écrit la recette de Dockge (le remplace s'il existe).",
                          annotations=(
                              ("- __STACKS_DIR__:__STACKS_DIR__",
                               "Le dossier de vos applications, au même chemin dans le "
                               "conteneur : Dockge y lit et y écrit chaque `compose.yaml`."),
                              ("DOCKGE_STACKS_DIR=",
                               "Dit à Dockge où se trouvent les applications qu'il gère."),
                          ),
                      ),
                      Commande(
                          "cd /opt/dockge && sudo docker compose up -d",
                          timeout=600,
                          legende="Télécharge les images puis démarre Dockge.",
                      ),
                  ),
                  verification=_verif_http(5001),
              ),

            # ══ 4bis. Sécuriser Dockge (manuelle, NON optionnelle) ══════════
            Etape(
                etape_id="dockge_securiser",
                titre="Créer le compte administrateur de Dockge",
                type="manuelle",
                requiert=("dockge",),
                essentiel=(
                    "On crée tout de suite le compte administrateur de Dockge. Tant "
                    "qu'il n'existe pas, l'interface appartient au premier qui "
                    "l'ouvre, et Dockge peut tout faire sur ce serveur."
                ),
                explication=(
                    "### Pourquoi tout de suite ?\n\n"
                    "Dockge démarre sans compte : le premier navigateur qui l'ouvre "
                    "s'en crée un, sans rien avoir à prouver. C'est la [fenêtre du "
                    "premier compte](lexique:premier-compte). Son port n'écoute que "
                    "sur le serveur, donc personne ne peut passer avant vous ; le "
                    "compte est la seconde serrure, celle qui tient si un port est un "
                    "jour ouvert par erreur.\n\n"
                    "### Ce qu'il faut faire\n\n"
                    "1. ouvrez Dockge avec le lien ci-dessous ;\n"
                    "2. créez le compte administrateur proposé, avec un mot de passe "
                    "robuste ;\n"
                    "3. cochez la case ci-dessous une fois le compte créé : "
                    "l'application ne peut pas le vérifier à votre place.\n\n"
                    + bloc_ouvrir_par_l_appli("dockge", 5001, "Dockge")
                ),
                aide_echec=(
                    "Si la page n'affiche plus l'écran de création de compte, c'est "
                    "qu'un compte existe déjà : vous, plus tôt, ou quelqu'un d'autre. "
                    "Connectez-vous ; s'il ne vous appartient pas, changez le mot de "
                    "passe immédiatement depuis l'interface."
                ),
                bilan=(
                    "Le compte administrateur de Dockge existe : l'interface n'est "
                    "plus à prendre pour le premier venu."
                ),
            ),
            _etape_declarer_backup(
                "dockge", "Dockge", "declarer_backup_dockge", "dockge_securiser",
                "Le dossier `data` du conteneur (réglages de l'interface — pas de "
                "donnée critique, mais autant ne pas avoir à recréer un compte "
                "administrateur pour rien).",
            ),
            # ══ 5. Comprendre l'exposition (manuelle, vérifiable) ══════════
            # Remplace l'ancienne étape « ouvrir_dockge » (ufw allow 5001) : depuis
            # que les interfaces d'administration écoutent sur 127.0.0.1, une règle
            # ufw n'aurait plus rien à « documenter ». La leçon reste (Docker publie
            # au-dessus d'ufw) ; le geste devient une vérification, sans écriture.
            Etape(
                etape_id="dockge_confine",
                titre="Comprendre pourquoi Dockge reste invisible du réseau",
                type="manuelle",
                requiert=("dockge",),
                essentiel=(
                    "On vérifie que Dockge n'est joignable que depuis le serveur. "
                    "C'est la ligne `127.0.0.1:5001:5001` de son `compose.yaml` qui "
                    "le garantit, pas le pare-feu : une surprise de Docker qu'il vaut "
                    "mieux connaître dès maintenant."
                ),
                explication=(
                    "### Le pare-feu ne protège pas les conteneurs\n\n"
                    "On pourrait croire que le [pare-feu](lexique:pare-feu) de la base "
                    "saine protège aussi les conteneurs. Ce n'est pas le cas : un port "
                    "ouvert par Docker passe **au-dessus** d'[ufw](lexique:ufw), qui ne "
                    "le filtre jamais. Si le compose disait simplement `5001:5001`, "
                    "Dockge serait joignable par toutes les adresses du serveur, "
                    "règle de pare-feu ou pas.\n\n"
                    "### Ce qui protège vraiment : l'adresse d'écoute\n\n"
                    "Le préfixe `127.0.0.1` ([adresse d'écoute](lexique:adresse-ecoute)) "
                    "n'ouvre le port que sur le serveur lui-même. Pour y entrer, il "
                    "faut donc déjà être sur le serveur : c'est ce que fait "
                    "l'application, par sa connexion SSH, chaque fois que vous ouvrez "
                    "Dockge depuis elle. Uptime Kuma, Glances et SFTPGo suivent la même "
                    "règle, et leur vérification la contrôle aussi.\n\n"
                    "### Le piège à éviter\n\n"
                    "Un jour, retirer `127.0.0.1` pour ouvrir Dockge depuis votre "
                    "téléphone semblera le plus simple. Ne le faites pas : qui prend la "
                    "main sur Dockge prend la main sur tout le serveur. Le parcours "
                    "suivant montre comment atteindre vos services de l'extérieur sans "
                    "rien ouvrir de tel.\n\n"
                    "### Ce que vérifie le bouton « Vérifier »\n\n"
                    "Il demande à Docker où le port est réellement ouvert (`docker "
                    "port dockge`). Docker répond une ligne par adresse ouverte : "
                    "**toutes** doivent commencer par `127.0.0.1:`. Une seule ligne "
                    "`0.0.0.0:` ou `[::]:`, même à côté d'une ligne `127.0.0.1:`, "
                    "suffit à ouvrir Dockge à tout le réseau."
                ),
                aide_echec=(
                    "La vérification échoue ? Soit Dockge ne tourne pas (reprenez "
                    "l'étape « Installer Dockge »), soit son compose a été modifié et "
                    "ouvre le port sur toutes les adresses. Ouvrez "
                    "`/opt/dockge/compose.yaml`, remettez la ligne "
                    "`- 127.0.0.1:5001:5001` sous `ports:`, puis relancez "
                    "`cd /opt/dockge && sudo docker compose up -d`."
                ),
                bilan=(
                    "Dockge n'écoute que sur le serveur. Retenez la règle : c'est "
                    "l'adresse d'écoute du compose, et non le pare-feu, qui décide si "
                    "un conteneur est joignable."
                ),
                # Toutes les lignes de `docker port` sur 127.0.0.1/::1 (10/11/2026) :
                # l'ancien `grep -q '^127.0.0.1:'` passait aussi avec une seconde
                # publication sur 0.0.0.0.
                check="sudo " + port_publie_en_local("dockge", 5001),
            ),
            # ══ 6. Glances (monitoring serveur) ═══════════════════════════════════
            Etape(
                etape_id="glances",
                titre="Déployer Glances (monitoring serveur)",
                section="Premières applications",
                requiert=("dockge",),
                essentiel=(
                    "On installe Glances, un tableau de bord de la santé du serveur : "
                    "processeur, mémoire, disques, réseau et conteneurs, en temps "
                    "réel. C'est aussi lui qui alimente les courbes du Tableau de bord "
                    "de cette application. Comme Dockge, son interface n'écoute que "
                    "sur le serveur."
                ),
                explication=(
                    "### Pourquoi Glances ?\n\n"

                    "Avec Docker et Dockge en place, il devient utile de voir ce qui "
                    "se passe sur la machine : qui consomme le processeur, ce qui "
                    "reste de mémoire et de disque, quels conteneurs tournent.\n\n"

                    "### Ce que montre son `compose.yaml`\n\n"

                    "Glances ne se contente pas de tourner dans sa boîte : il observe "
                    "le serveur qui l'héberge. Deux lignes lui en donnent le droit, "
                    "survolez-les dans le fichier ci-dessous :\n\n"

                    "- `pid: host` lui fait voir les programmes du serveur ;\n"
                    "- `/var/run/docker.sock` lui fait voir les conteneurs.\n\n"

                    "Ce second droit est puissant. Le `:ro` (lecture seule) qui le "
                    "suit **ne protège pas** : il empêche de modifier le fichier du "
                    "socket, pas d'envoyer des ordres à Docker par lui. Une faille "
                    "de Glances donnerait la main sur Docker, donc sur le serveur. "
                    "C'est pourquoi Glances, qui n'a pas de mot de passe, n'écoute que "
                    "sur le serveur (`127.0.0.1:61208`).\n\n"

                    "Il rejoint aussi la famille de réseau `supervision` : le parcours "
                    "suivant pourra le publier, derrière une connexion, sans rien "
                    "changer ici.\n\n"

                    + bloc_ouvrir_par_l_appli("glances", 61208, "Glances")
                ),
                aller_plus_loin=(
                    "### Le socket Docker, une clé à prêter avec soin\n\n"

                    "Le fichier `/var/run/docker.sock` est la porte d'entrée de "
                    "Docker ([socket Docker](lexique:socket-docker)). Qui peut lui "
                    "parler peut créer, arrêter ou modifier n'importe quel conteneur. "
                    "On ne le donne qu'aux outils qui en ont vraiment besoin : ici, "
                    "pour afficher l'état des conteneurs.\n\n"

                    "### Un relevé toutes les 10 secondes\n\n"

                    "Par défaut, Glances mesure tout le serveur toutes les 2 "
                    "secondes, même quand personne ne le regarde, ce qui lui coûte "
                    "une part visible du processeur. `-t 10` espace ces mesures : "
                    "environ cinq fois moins de travail, et c'est bien assez pour "
                    "suivre la santé du serveur.\n\n"

                    "### Pourquoi pas `network_mode: host` ?\n\n"

                    "Beaucoup de tutoriels lancent Glances sur le réseau du serveur "
                    "lui-même. Il ne pourrait alors rejoindre aucune famille, et le "
                    "reverse proxy devrait passer par l'adresse IP du serveur, un "
                    "détour souvent bloqué par le pare-feu (erreur **504 Gateway "
                    "Timeout**). `pid: host` suffit pour observer le serveur."
                ),
                aide_echec=(
                    "Si Glances ne démarre pas :\n\n"

                    "- consultez ses journaux (page **Logs**, conteneur `glances`) ;\n"
                    "- vérifiez qu'aucun autre programme n'utilise le port 61208 ;\n"
                    "- vérifiez que l'étape « Installer Docker » est en place.\n\n"

                    "Plus tard, s'il répond sur le serveur mais donne une erreur 502 "
                    "ou 504 derrière NPM ou Pangolin : `sudo docker network inspect "
                    "supervision` doit lister `glances` et le reverse proxy "
                    "(`nginx-proxy-manager` ou `gerbil`), et la cible doit être "
                    "`glances`, port `61208`, jamais l'adresse IP du serveur.\n\n"
                    + _aide_confinement("Glances", "glances", "- 127.0.0.1:61208:61208")
                    + " C'est d'autant plus important que Glances n'a pas de mot de passe."
                ),
                bilan=(
                    "**Votre serveur a son tableau de bord de santé**, que "
                    "l'application vous ouvre, prêt à être publié derrière une "
                    "connexion (parcours [Accéder à ses "
                    "services](fiche:acces_services)). Vous avez vu qu'un conteneur "
                    "peut avoir besoin de regarder le serveur qui l'héberge, et ce "
                    "que ce droit coûte."
                ),
                # En marche ET confiné au serveur (10/11/2026) : Glances n'a pas de
                # mot de passe, une ligne `61208:61208` le livrerait au réseau.
                check=stack_en_marche_confinee("glances", "glances", 61208),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/glances",
                        legende="Crée le dossier dédié à la stack Glances.",
                    ),
                    _ecrire("__STACKS_DIR__/glances/compose.yaml", _COMPOSE_GLANCES, ecraser=False),
                    Commande(
                        "sudo docker compose -f __STACKS_DIR__/glances/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre Glances.",
                    ),
                ),
                verification=_verif_http_et_check(
                    61208, stack_en_marche_confinee("glances", "glances", 61208)
                ),
            ),
            # ══ 6ter. Historique Glances entre deux connexions (optionnelle) ═══
            Etape(
                etape_id="glances_historique_serveur",
                titre="Garder un historique de santé entre deux connexions (optionnel)",
                section="Premières applications",
                optionnelle=True,
                requiert=("glances",),
                essentiel=(
                    "On ajoute un petit conteneur qui note l'état du serveur toutes les "
                    "20 secondes, sur le serveur lui-même. Sans lui, les courbes du "
                    "Tableau de bord s'arrêtent quand l'application est fermée ; avec "
                    "lui, elles couvrent aussi les heures où vous n'étiez pas là. "
                    "Facultatif : l'application fonctionne sans."
                ),
                explication=(
                    "### Un conteneur de plus, pas un nouveau logiciel\n\n"

                    "Le conteneur `glances_historique` interroge Glances par son nom "
                    "(`http://glances:61208`), dans leur famille de réseau commune. Il "
                    "n'a pas besoin du socket Docker : il ne fait que lire une page "
                    "web.\n\n"

                    "### Ce qu'il écrit, et où\n\n"

                    "Toutes les 20 secondes, il ajoute un point (charge, mémoire "
                    "vive et swap, disque, température) à la fin de "
                    "`__STACKS_DIR__/glances/historique/historique.jsonl`, et garde "
                    "environ trois jours. Ajouter une ligne plutôt que tout réécrire "
                    "ménage le disque : environ 25 Mo écrits par jour. Le "
                    "Tableau de bord relit ce fichier dès qu'il voit ce conteneur, "
                    "puis seulement ses nouvelles lignes.\n\n"

                    "Le petit programme qui fait ce travail (`collecte.py`) est "
                    "affiché en entier dans « Ce qui va se passer » : il ne fait que lire "
                    "Glances et écrire ce fichier.\n\n"

                    "### Déjà fait sur ce serveur ?\n\n"

                    "Rejouer cette étape remet le programme à jour et redémarre le "
                    "collecteur : rien à supprimer à la main, et l'historique déjà "
                    "noté est conservé."
                ),
                aide_echec=(
                    "Si les courbes ne reprennent pas, vérifiez dans Dockge que "
                    "`glances_historique` tourne, puis lisez ses journaux (page "
                    "**Logs**). Une coupure passagère de Glances ne l'arrête pas : il "
                    "réessaie au tour suivant."
                ),
                bilan=(
                    "**Les courbes du Tableau de bord survivent maintenant à la "
                    "fermeture de l'application**, sur environ trois jours. Retirer "
                    "ce conteneur un jour ne casse rien : le Tableau de bord "
                    "reviendrait simplement à interroger Glances en direct."
                ),
                # Le collecteur est dans la recette ET son programme est à
                # jour : il note la mémoire (`swap_pct`, 08/12/2026) et s'arrête
                # proprement sur `docker stop` (`SIGTERM`, 14/12/2026). Un
                # serveur équipé avant voit donc l'étape repasser « à faire » :
                # la rejouer pose le nouveau programme.
                check=(
                    "grep -q glances_historique __STACKS_DIR__/glances/compose.yaml"
                    " && grep -q swap_pct __STACKS_DIR__/glances/collecte.py"
                    " && grep -q SIGTERM __STACKS_DIR__/glances/collecte.py"
                ),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/glances/historique",
                        legende="Crée le dossier où l'historique sera écrit.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/glances/collecte.py", _SCRIPT_COLLECTE,
                        legende="Écrit le programme qui note l'état du serveur toutes les 20 secondes.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/glances/compose.yaml",
                        _compose_glances_avec_historique(),
                        legende="Réécrit la recette de Glances, avec le conteneur collecteur en plus.",
                        annotations=(
                            ("glances_historique:",
                             "Le second conteneur de la stack : le collecteur."),
                            ("python:3-alpine",
                             "Une image Python minimale : le programme `collecte.py` lui "
                             "est simplement prêté, rien n'est fabriqué."),
                            ("./collecte.py:",
                             "Prête le programme au conteneur, en lecture seule."),
                            ("./historique:",
                             "Le dossier où l'historique est écrit, sur le serveur."),
                        ),
                    ),
                    # Un `up -d` de toute la stack d'abord : il ne recrée que ce
                    # qui a changé dans la recette, donc Glances seulement si sa
                    # ligne `command` a bougé (passage à `-t 10` le 08/12/2026).
                    Commande(
                        "sudo docker compose -f __STACKS_DIR__/glances/compose.yaml up -d",
                        timeout=600,
                        legende=(
                            "Applique la recette : Glances n'est redémarré que si "
                            "ses réglages ont changé."
                        ),
                    ),
                    # `--force-recreate` sur le seul collecteur : son programme
                    # est un fichier prêté (`./collecte.py`). Un simple `up -d`
                    # ne verrait aucun changement dans la recette et laisserait
                    # tourner l'ancien programme, déjà chargé en mémoire. Glances
                    # lui-même n'est pas recréé.
                    Commande(
                        "sudo docker compose -f __STACKS_DIR__/glances/compose.yaml"
                        " up -d --force-recreate glances_historique",
                        timeout=600,
                        legende=(
                            "Démarre (ou redémarre) le conteneur collecteur avec le "
                            "programme à jour (télécharge l'image si besoin)."
                        ),
                    ),
                ),
            ),


            # ══ 7. Uptime Kuma (première application avec données persistantes) ═══════
            Etape(
                etape_id="uptime_kuma",
                titre="Déployer Uptime Kuma",
                requiert=("dockge",),
                essentiel=(
                    "On installe Uptime Kuma, qui vérifie sans cesse que vos services "
                    "répondent et vous prévient quand l'un tombe. C'est aussi "
                    "l'occasion d'une règle essentielle de Docker : les données "
                    "importantes vivent **hors** du conteneur."
                ),
                explication=(
                    "### Pourquoi Uptime Kuma ?\n\n"

                    "Glances montre l'état du serveur ; Uptime Kuma vérifie que chaque "
                    "service **répond**, et peut vous alerter (téléphone, e-mail) dès "
                    "qu'il ne répond plus.\n\n"

                    "### Le conteneur est jetable, les données non\n\n"

                    "Un conteneur se supprime et se recrée à chaque mise à jour. Tout "
                    "ce qu'il a écrit à l'intérieur disparaît avec lui. Or Uptime Kuma "
                    "a des réglages à garder : vos surveillances, votre compte, vos "
                    "alertes. D'où cette ligne du `compose.yaml` :\n\n"

                    "```yaml\n"
                    "volumes:\n"
                    "  - ./data:/app/data\n"
                    "```\n\n"

                    "Elle relie le dossier `data` de la stack, sur le serveur, au "
                    "dossier où Uptime Kuma range ses réglages. Le conteneur peut "
                    "être recréé : les réglages, eux, restent sur le serveur.\n\n"

                    "### Un membre de toutes les familles\n\n"

                    "Pour surveiller chaque application par son nom, Uptime Kuma "
                    "rejoint toutes les familles de réseau. Son `compose.yaml` les "
                    "liste toutes sous `networks:`.\n\n"

                    + bloc_ouvrir_par_l_appli("uptime-kuma", 3001, "Uptime Kuma")
                ),
                aller_plus_loin=(
                    "### La vie d'un conteneur\n\n"

                    "Un conteneur peut être arrêté, supprimé, puis recréé avec une "
                    "nouvelle version de son image : c'est ainsi qu'on le met à jour. "
                    "La bonne pratique est donc de le considérer comme jetable, et de "
                    "ranger tout ce qui compte dans des [volumes](lexique:volume) ou "
                    "des dossiers du serveur."
                ),
                aide_echec=(
                    "Si Uptime Kuma ne démarre pas :\n\n"

                    "- consultez ses journaux (page **Logs**, conteneur `uptime-kuma`) ;\n"
                    "- vérifiez qu'aucun autre programme n'utilise le port 3001 ;\n"
                    "- vérifiez que l'étape « Créer les réseaux par famille » est en "
                    "place : Uptime Kuma les rejoint toutes.\n\n"
                    + _aide_confinement("Uptime Kuma", "uptime-kuma", "- 127.0.0.1:3001:3001")
                ),
                bilan=(
                    "Uptime Kuma tourne, et ses réglages vivent sur le serveur, hors "
                    "du conteneur. Vous connaissez la règle : **le conteneur se "
                    "remplace, les données se gardent**."
                ),
                check=stack_en_marche_confinee("uptime-kuma", "uptime-kuma", 3001),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/uptime-kuma",
                        legende="Crée le dossier dédié à la stack Uptime Kuma.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/uptime-kuma/compose.yaml", _COMPOSE_KUMA, ecraser=False,
                        legende="Écrit la recette d'Uptime Kuma, sauf si elle existe déjà.",
                        annotations=(
                            ("- ./data:/app/data",
                             "Les réglages d'Uptime Kuma (surveillances, compte, alertes) "
                             "rangés sur le serveur, dans le dossier de la stack : ils "
                             "survivent quand le conteneur est recréé."),
                        ),
                    ),
                    Commande(
                        "sudo docker compose -f __STACKS_DIR__/uptime-kuma/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre Uptime Kuma.",
                    ),
                ),
                verification=_verif_http_et_check(
                    3001, stack_en_marche_confinee("uptime-kuma", "uptime-kuma", 3001)
                ),
            ),
            # ══ 7bis. Sécuriser Uptime Kuma (manuelle, NON optionnelle) ═════
            Etape(
                etape_id="kuma_securiser",
                titre="Créer le compte administrateur d'Uptime Kuma",
                type="manuelle",
                requiert=("uptime_kuma",),
                essentiel=(
                    "On crée tout de suite le compte administrateur d'Uptime Kuma. "
                    "Tant qu'il n'existe pas, l'interface appartient au premier qui "
                    "l'ouvre."
                ),
                explication=(
                    "### Pourquoi tout de suite ?\n\n"
                    "Comme Dockge, Uptime Kuma démarre sans compte : c'est la [fenêtre "
                    "du premier compte](lexique:premier-compte). Son port n'écoute que "
                    "sur le serveur, donc personne ne peut passer avant vous ; le "
                    "compte est la seconde serrure.\n\n"
                    "### Ce qu'il faut faire\n\n"
                    "1. ouvrez Uptime Kuma avec le lien ci-dessous ;\n"
                    "2. créez le compte administrateur proposé, avec un mot de passe "
                    "robuste, et **notez l'identifiant** : AutoKuma en aura besoin "
                    "en fin de parcours ;\n"
                    "3. cochez la case ci-dessous une fois le compte créé.\n\n"
                    + bloc_ouvrir_par_l_appli("uptime-kuma", 3001, "Uptime Kuma")
                ),
                aide_echec=(
                    "Si la page n'affiche plus l'écran de création de compte, c'est "
                    "qu'un compte existe déjà. Connectez-vous ; s'il ne vous "
                    "appartient pas, changez le mot de passe immédiatement depuis "
                    "l'interface."
                ),
                bilan=(
                    "Le compte administrateur d'Uptime Kuma existe : l'interface n'est "
                    "plus à prendre pour le premier venu."
                ),
            ),
            _etape_declarer_backup(
                "uptime_kuma", "Uptime Kuma", "declarer_backup_uptime_kuma", "kuma_securiser",
                "Le dossier `data` du conteneur (moniteurs configurés, historique, "
                "notifications).",
            ),
            # ══ 7ter. SFTPGo (drive minimaliste, publie un port) ════════════════════
            Etape(
                etape_id="sftpgo",
                titre="Déployer SFTPGo (votre drive)",
                requiert=("dockge",),
                optionnelle=True,
                essentiel=(
                    "On installe **SFTPGo**, un drive minimaliste : déposer et "
                    "reprendre des fichiers depuis un navigateur, avec un espace et "
                    "une limite par personne. Un seul conteneur, sans base de données "
                    "à côté. Pour un cloud complet (synchronisation, agenda, "
                    "contacts), le **Catalogue de logiciels** propose Nextcloud ou "
                    "OpenCloud."
                ),
                explication=(
                    "### Pourquoi commencer léger ?\n\n"

                    "Beaucoup de serveurs personnels n'ont besoin que d'un endroit où "
                    "poser des fichiers et les reprendre. SFTPGo fait exactement cela, "
                    "en un seul conteneur. Monter vers un cloud complet, plus "
                    "gourmand, reste possible le jour où le besoin grandit.\n\n"

                    "### Deux sortes de comptes\n\n"

                    "L'**administrateur** règle le serveur et crée les "
                    "**utilisateurs** ; ce sont eux qui déposent des fichiers, chacun "
                    "dans son dossier, avec son **quota** (sa limite de place). Si un "
                    "proche dépose ses photos chez vous, il a son espace, il ne voit "
                    "pas le vôtre, et il ne peut pas remplir le disque.\n\n"

                    "### Le détail qui fait échouer les installations\n\n"

                    "Le conteneur travaille sous le compte numéro **1000**. Il doit "
                    "pouvoir écrire dans ses deux dossiers : celui des fichiers "
                    "déposés et `config/` (les comptes et les clés du serveur). D'où "
                    "le `chown` **avant** le premier démarrage ; sans lui, SFTPGo "
                    "démarre puis s'arrête aussitôt.\n\n"

                    "### Le premier compte\n\n"

                    "Comme pour Dockge et Uptime Kuma, l'administrateur se crée dans "
                    "le navigateur, au premier accès. Aucun mot de passe n'est écrit "
                    "dans un fichier, ni dans cette application.\n\n"

                    "### Deux entrées : l'administration et le drive\n\n"

                    "L'interface (`127.0.0.1:8082`) n'écoute que sur le serveur : "
                    "c'est l'**administration**, ouverte par l'application. SFTPGo "
                    "reçoit aussi une **deuxième entrée**, le **drive** : seulement "
                    "l'espace où les utilisateurs déposent et reprennent leurs "
                    "fichiers, **sans** administration et sans accès de programme "
                    "(l'API). Elle n'est ouverte sur aucune adresse du serveur. Le "
                    "jour où d'autres personnes doivent déposer des fichiers depuis "
                    "chez elles, le parcours [Accéder à ses "
                    "services](fiche:acces_services) publiera **cette entrée-là**, "
                    "et elle seule, avec un nom et HTTPS : l'administration ne "
                    "quitte jamais le serveur.\n\n"
                    + bloc_ouvrir_par_l_appli("sftpgo", 8082, "SFTPGo")
                ),
                aller_plus_loin=(
                    "### Le quota, ou comment ne pas remplir son serveur\n\n"

                    "Un drive ouvert aux proches grossit sans prévenir. Et quand le "
                    "disque est plein, c'est tout le serveur qui tombe : bases de "
                    "données, Docker, sauvegardes. Chaque utilisateur SFTPGo peut "
                    "recevoir une **taille maximale** et un **nombre maximal de "
                    "fichiers** (`0` veut dire « sans limite »). Regardez d'abord la "
                    "place libre (page **Stockage**, onglet **Disques**), puis donnez à chacun "
                    "une part qui vous laisse de la marge. La limite est tenue par "
                    "SFTPGo : elle ne protège pas contre autre chose qui remplirait le "
                    "disque.\n\n"

                    "### Déposer avec un logiciel (SFTP)\n\n"

                    "SFTPGo parle aussi SFTP, le dépôt de fichiers par "
                    "[SSH](lexique:ssh) qu'utilisent FileZilla, WinSCP ou l'onglet "
                    "**FTP / SFTP** de la page **Stockage** de cette application. Ce port n'est pas ouvert. Pour "
                    "l'ouvrir à la main : dans Dockge, ajoutez "
                    "`- __HOST_LAN__:2022:2022` sous `ports:` dans le `compose.yaml` "
                    "de `sftpgo`, puis **Deploy**. Dans l'onglet **FTP / SFTP**, "
                    "utilisez alors l'adresse **__HOST_LAN__**, le port **2022** et un "
                    "compte **utilisateur** (pas l'administrateur).\n\n"
                    "Pourquoi l'adresse devant le port ? Un simple `- 2022:2022` "
                    "ouvre le port sur **toutes** les adresses du serveur, IPv6 "
                    "comprise, au-dessus du [pare-feu](lexique:pare-feu). Or en IPv6, "
                    "selon la box, le serveur peut être joignable depuis Internet "
                    "sans aucune redirection. Avec `__HOST_LAN__` devant, SFTP "
                    "n'écoute que sur le réseau de la maison. Cette adresse doit "
                    "rester fixe (réservation dans la box) : si elle change, SFTPGo "
                    "ne démarre plus, et il faut corriger la ligne.\n\n"
                    "Ne redirigez pas ce port sur votre box : de l'extérieur, passez "
                    "par un [VPN](lexique:vpn).\n\n"

                    "Pour un simple dépôt sans comptes multiples, le **Catalogue de "
                    "logiciels** propose aussi « Installer un serveur SFTP », plus "
                    "léger encore.\n\n"

                    "### Une version qui suit les correctifs\n\n"

                    "L'image suit la branche `v2` de SFTPGo : la page **Mises à jour** "
                    "vous signale chaque nouvelle version 2.x, que vous appliquez d'un "
                    "clic. Le passage à une future version 3 ne se fera jamais tout "
                    "seul : il faudra changer le numéro vous-même, après avoir lu ses "
                    "notes de version."
                ),
                aide_echec=(
                    "Page blanche à l'ouverture ? Le conteneur met quelques secondes à "
                    "démarrer : réessayez. Toujours rien ? Vérifiez dans Dockge que "
                    "`sftpgo` est « running ». S'il redémarre en boucle, c'est presque "
                    "toujours le `chown` : les deux dossiers doivent appartenir à "
                    "`1000:1000`.\n\n"

                    "Pas d'assistant de création de compte ? Un administrateur existe "
                    "déjà. SFTPGo en crée parfois un (`admin`) avec un mot de passe "
                    "écrit dans ses journaux : page **Logs**, conteneur `sftpgo`.\n\n"
                    + _aide_confinement("SFTPGo", "sftpgo", "- 127.0.0.1:8082:8080")
                    + " Le port SFTP, s'il est ouvert, garde sa propre ligne "
                    "`- __HOST_LAN__:2022:2022`."
                ),
                bilan=(
                    "SFTPGo est en ligne. Deux gestes restent à faire dans son "
                    "interface, dans cet ordre : **créer le compte administrateur** "
                    "dans l'assistant, puis **créer un premier utilisateur**, avec son "
                    "dossier et son quota. C'est avec ce compte-là qu'on dépose des "
                    "fichiers. L'étape suivante ajoute les deux dossiers à vos "
                    "sauvegardes."
                ),
                # Seule l'interface web (8080 dans le conteneur) est contrôlée : le
                # port SFTP 2022, s'il est ajouté à la main, vise le réseau local.
                check=stack_en_marche_confinee("sftpgo", "sftpgo", 8080),
                commandes=(
                    Commande(
                        "sudo mkdir -p __SFTPGO_DATA_DIR__ __STACKS_DIR__/sftpgo/config",
                        legende="Crée le stockage des fichiers et la configuration de SFTPGo.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/sftpgo/compose.yaml", _COMPOSE_SFTPGO, ecraser=False,
                        legende="Écrit la recette de SFTPGo, sauf si elle existe déjà.",
                        annotations=(
                            (":/srv/sftpgo",
                             "Le dossier des fichiers déposés, que vous avez choisi : un "
                             "sous-dossier par utilisateur."),
                            ("./config:/var/lib/sftpgo",
                             "Les comptes et les clés du serveur SFTPGo, rangés dans le "
                             "dossier de la stack."),
                            ("drakkan/sftpgo:v2",
                             "L'image, qui suit les versions 2.x de SFTPGo : la page "
                             "Mises à jour signale chaque correctif."),
                            ("BINDINGS__1__PORT=8090",
                             "Ouvre une deuxième entrée web, le drive, sur le port 8090 "
                             "du conteneur. Aucune ligne `ports:` ne la publie : seul "
                             "votre reverse proxy l'atteindra, par le réseau `fichiers`."),
                            ("ENABLE_WEB_ADMIN=false",
                             "Pas d'administration sur cette entrée : elle reste sur "
                             "127.0.0.1:8082, par l'application."),
                            ("ENABLE_REST_API=false",
                             "Pas d'accès de programme (API) non plus : seul l'espace "
                             "des utilisateurs répond."),
                            ("ENABLE_WEB_CLIENT=true",
                             "L'espace des utilisateurs : déposer, reprendre, partager "
                             "leurs fichiers."),
                            ("CLIENT_IP_PROXY_HEADER",
                             "Derrière le reverse proxy, SFTPGo note l'adresse réelle du "
                             "visiteur dans ses journaux, pas celle du proxy."),
                            ("PROXY_ALLOWED",
                             "…mais seulement si la demande vient d'un réseau Docker : "
                             "personne d'autre ne peut se faire passer pour un autre."),
                        ),
                    ),
                    Commande(
                        "sudo chown -R 1000:1000 __SFTPGO_DATA_DIR__ __STACKS_DIR__/sftpgo/config",
                        legende="Donne les deux dossiers à l'utilisateur interne du conteneur (1000), sans quoi il ne peut pas écrire.",
                    ),
                    Commande(
                        "sudo docker compose -f __STACKS_DIR__/sftpgo/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre SFTPGo.",
                    ),
                ),
                verification=_verif_http_et_check(
                    8082, stack_en_marche_confinee("sftpgo", "sftpgo", 8080)
                ),
            ),
            _etape_declarer_backup(
                "sftpgo", "SFTPGo", "declarer_backup_sftpgo", "sftpgo",
                "Les dossiers personnels des utilisateurs (`/srv/sftpgo`) et la base "
                "des comptes, avec les clés du serveur (`/var/lib/sftpgo`).",
            ),

            # listmonk (stack à deux conteneurs, .env à secret partagé) est
            # passé au **Catalogue de logiciels** le 11/09/2026 (le parcours de
            # base devenait trop long). Sa recette, son compose et son .env
            # vivent maintenant dans `parcours/catalogue.py` — la seule appli
            # de ce parcours-ci qui déployait une stack à plusieurs conteneurs.

            # ══ 10. Supervision automatique (AutoKuma) ══════════════════════
            # Volontairement APRÈS toutes les applications ci-dessus, y compris
            # les optionnelles (Glances, SFTPGo, NPM, Pangolin) : l'étape
            # « Générer les moniteurs de base » lit l'inventaire réel du
            # serveur (`docker ps`), il doit donc s'exécuter EN DERNIER pour le
            # voir complet. `_avancer_enchainement` (modules/installation.py)
            # suit l'ORDRE de ce tuple pour « Enchaîner » — c'est ce qui fait
            # tourner cette section en dernier, PAS un `requiert` sur les
            # applications optionnelles : `Etat.PASSEE` (étape sautée) n'est
            # jamais « en place » (`core/parcours.py`), un tel `requiert`
            # bloquerait pour toujours dès qu'une appli optionnelle est passée.
            Etape(
                etape_id="autokuma",
                titre="Déployer AutoKuma",
                requiert=("kuma_securiser",),
                section="Supervision automatique",
                essentiel=(
                    "On installe **AutoKuma**, qui crée tout seul les surveillances "
                    "d'Uptime Kuma : une par application installée, plutôt que de les "
                    "saisir une à une. Il travaille à partir de fichiers, sans jamais "
                    "toucher au socket Docker."
                ),
                explication=(
                    "### Pourquoi ne pas tout saisir à la main ?\n\n"
                    "Créer une surveillance par application dans Uptime Kuma, c'est "
                    "chaque fois un nom, un type, une adresse, un intervalle. AutoKuma "
                    "lit des fichiers de description dans un dossier et crée les "
                    "surveillances correspondantes ; l'étape « Générer les moniteurs "
                    "de base » écrira ces fichiers pour vous.\n\n"
                    "### Un choix de sécurité\n\n"
                    "AutoKuma sait aussi lire directement la liste des conteneurs, à "
                    "condition de lui prêter le [socket "
                    "Docker](lexique:socket-docker), autant dire les droits "
                    "d'administrateur sur tout le serveur. Ce parcours **refuse** ce "
                    "mode : AutoKuma ne lit qu'un dossier de fichiers. Survolez ses "
                    "réglages `AUTOKUMA__…` dans le fichier ci-dessous.\n\n"
                    "### Ce qu'il ne fait jamais\n\n"
                    "Effacer : un fichier supprimé ne détruit pas une surveillance. "
                    "Ce que vous ajoutez à la main dans Uptime Kuma reste à vous."
                ),
                aide_echec=(
                    "Si le conteneur ne démarre pas, lisez ses journaux (page "
                    "**Logs**, conteneur `autokuma`). Une erreur de connexion à Uptime "
                    "Kuma est normale à ce stade : ses identifiants arrivent à "
                    "l'étape suivante.\n\n"
                    "Si l'étape s'arrête dès sa première commande, AutoKuma et Uptime "
                    "Kuma ne sont pas de la même version majeure (un serveur installé "
                    "avant le passage en Kuma 2 garde Kuma 1). Le message dit quoi "
                    "faire. L'application ne convertit jamais Kuma elle-même : sa "
                    "base passe en version 2 sans retour arrière, sauvegardez d'abord "
                    "son dossier `data` (page **Sauvegardes**)."
                ),
                bilan=(
                    "AutoKuma est en place, sans accès au socket Docker. Il ne fait "
                    "encore rien : il lui manque un compte Uptime Kuma pour se "
                    "connecter (étape suivante)."
                ),
                # En marche ET de la même version majeure que Kuma : un AutoKuma
                # qui ne peut pas s'y connecter n'est pas « en place ».
                check=_CHECK_AUTOKUMA,
                commandes=(
                    Commande(
                        _GARDE_AUTOKUMA_VERSION_KUMA,
                        lisible=_LISIBLE_GARDE_AUTOKUMA,
                        legende="Vérifie qu'AutoKuma et Uptime Kuma sont de la même "
                                "version majeure (lecture seule, rien n'est modifié).",
                    ),
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/autokuma/monitors",
                        legende="Crée le dossier de la stack ET le sous-dossier des moniteurs.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/autokuma/compose.yaml", _COMPOSE_AUTOKUMA, ecraser=False,
                        legende="Écrit la recette d'AutoKuma, sauf si elle existe déjà.",
                        annotations=(
                            ("AUTOKUMA__KUMA__URL=",
                             "L'adresse d'Uptime Kuma, joint par son nom dans la famille "
                             "`supervision`."),
                            ("AUTOKUMA__KUMA__USERNAME=",
                             "L'identifiant du compte Uptime Kuma, lu dans le fichier "
                             "`.env` (étape suivante)."),
                            ("AUTOKUMA__KUMA__PASSWORD=",
                             "Son mot de passe, lu dans le même `.env` : il n'est jamais "
                             "écrit dans ce fichier."),
                            ("AUTOKUMA__DOCKER__ENABLED=false",
                             "Refuse de lire Docker directement : pas besoin du socket "
                             "Docker, donc pas de droits d'administrateur."),
                            ("AUTOKUMA__FILES__ENABLED=true",
                             "Lit plutôt des fichiers de description, un par "
                             "surveillance."),
                            ("AUTOKUMA__STATIC_MONITORS=",
                             "Le dossier de ces fichiers, dans le conteneur."),
                            ("AUTOKUMA__ON_DELETE=keep",
                             "Un fichier supprimé ne détruit jamais une surveillance."),
                            ("AUTOKUMA__TAG_NAME=",
                             "L'étiquette posée sur les surveillances qu'il crée, pour "
                             "les reconnaître dans Uptime Kuma."),
                            ("- ./monitors:/monitors",
                             "Le dossier des fichiers de description, sur le serveur."),
                        ),
                    ),
                    Commande(
                        "sudo docker compose -f __STACKS_DIR__/autokuma/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre AutoKuma (aucun port publié).",
                    ),
                ),
            ),
            # ══ 10bis. Identifiants d'AutoKuma (manuelle, NON optionnelle) ═
            Etape(
                etape_id="autokuma_identifiants",
                titre="Donner à AutoKuma le compte Kuma",
                type="manuelle",
                requiert=("autokuma",),
                essentiel=(
                    "On donne à AutoKuma l'identifiant et le mot de passe du compte "
                    "Uptime Kuma, dans un petit fichier `.env` sur le serveur. C'est "
                    "vous qui les saisissez : l'application ne fait jamais passer ce "
                    "mot de passe par une commande, qui l'inscrirait au journal."
                ),
                explication=(
                    "### Pourquoi à la main ?\n\n"
                    "Ce mot de passe est **le vôtre**, choisi dans Uptime Kuma. Une "
                    "commande qui l'écrirait le ferait apparaître dans le journal de "
                    "l'application. L'éditeur intégré, lui, écrit le fichier sans "
                    "jamais en recopier le contenu au journal.\n\n"
                    "### Ce qu'il faut faire\n\n"
                    "1. cliquez sur **« Écrire ce fichier sur le serveur… »** sous le "
                    "bloc `.env` ci-dessous : l'éditeur s'ouvre, déjà rempli ;\n"
                    "2. remplacez `votre_identifiant` et `votre_mot_de_passe` par ceux "
                    "du compte créé à l'étape « Créer le compte administrateur "
                    "d'Uptime Kuma », puis enregistrez ;\n"
                    "3. cochez la case ci-dessous.\n\n"
                    "L'étape suivante protège le fichier et relance AutoKuma pour "
                    "qu'il le lise."
                ),
                blocs=(
                    BlocAColler(
                        titre=".env",
                        destination="__STACKS_DIR__/autokuma/.env",
                        langage="dotenv",
                        contenu=(
                            "KUMA_USER=votre_identifiant\n"
                            "KUMA_PASSWORD=votre_mot_de_passe\n"
                        ),
                        explication=(
                            "Les deux valeurs que le compose.yaml d'AutoKuma lit avec "
                            "${KUMA_USER} et ${KUMA_PASSWORD}."
                        ),
                        chemin_serveur="__STACKS_DIR__/autokuma/.env",
                        annotations=(
                            ("KUMA_USER=", "L'identifiant du compte Uptime Kuma."),
                            ("KUMA_PASSWORD=", "Son mot de passe."),
                        ),
                    ),
                ),
                aide_echec=(
                    "AutoKuma redémarre en boucle ? Lisez ses journaux (page **Logs**, "
                    "conteneur `autokuma`) : le plus souvent, l'identifiant ou le mot "
                    "de passe du `.env` est faux."
                ),
                bilan=(
                    "Le fichier est écrit. L'étape suivante le protège et relance "
                    "AutoKuma."
                ),
            ),
            # ══ 10bis'. Protéger le .env et relancer AutoKuma ═══════════════
            Etape(
                etape_id="autokuma_relancer",
                titre="Protéger le fichier et relancer AutoKuma",
                requiert=("autokuma_identifiants",),
                essentiel=(
                    "On réserve la lecture du fichier `.env` à l'administrateur, puis "
                    "on relance AutoKuma pour qu'il lise l'identifiant et le mot de "
                    "passe que vous venez d'y écrire."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Le `.env` contient le mot de passe d'Uptime Kuma : seul "
                    "l'administrateur doit pouvoir le lire (`chmod 600`). Ces deux "
                    "commandes ne contiennent aucun secret, elles peuvent donc passer "
                    "par l'application comme les autres.\n\n"
                    "AutoKuma ne lit ce fichier qu'à son démarrage : `up -d` le "
                    "recrée avec les nouvelles valeurs."
                ),
                aide_echec=(
                    "AutoKuma redémarre en boucle ? Lisez ses journaux (page **Logs**, "
                    "conteneur `autokuma`) : le plus souvent, l'identifiant ou le mot "
                    "de passe du `.env` est faux. Corrigez-le à l'étape précédente, "
                    "puis relancez celle-ci."
                ),
                bilan=(
                    "AutoKuma se connecte à Uptime Kuma. Il ne crée encore aucune "
                    "surveillance : c'est le rôle de l'étape suivante."
                ),
                # Le mode 600 seul ne prouve rien : l'éditeur intégré crée déjà
                # tout `.env` en 600 (`core/edition_fichier.mode_fichier_neuf`),
                # le check était donc vert avant toute relance (relecture du
                # 06/12/2026). On exige aussi que le conteneur ait été CRÉÉ après
                # la dernière écriture du fichier, et que les valeurs d'exemple
                # aient été remplacées.
                check=_CHECK_AUTOKUMA_RELANCE,
                commandes=(
                    Commande(
                        "sudo chmod 600 __STACKS_DIR__/autokuma/.env",
                        legende="Réserve la lecture du fichier .env à l'administrateur.",
                    ),
                    Commande(
                        # `--force-recreate` : même si les valeurs n'ont pas
                        # changé, le conteneur est recréé, donc daté d'après le
                        # `.env` (sinon le check resterait rouge).
                        "sudo docker compose -f __STACKS_DIR__/autokuma/compose.yaml "
                        "up -d --force-recreate",
                        legende="Relance AutoKuma avec l'identifiant et le mot de passe.",
                    ),
                ),
            ),
            # ══ 10ter. Générer les moniteurs de base (spéciale) ═════════════
            Etape(
                etape_id="generer_moniteurs_kuma",
                titre="Générer les moniteurs de base",
                type="speciale",
                action_id="generer_moniteurs_kuma",
                # Écrit sur le serveur : fenêtre de confirmation avec l'aperçu
                # des commandes (`core/apercu_speciales.py`, 31/12/2026).
                sensible=True,
                requiert=("autokuma_relancer",),
                essentiel=(
                    "L'application fait l'inventaire des conteneurs qui tournent et "
                    "écrit une surveillance par application dans le dossier "
                    "qu'AutoKuma lit ; il les crée aussitôt dans Uptime Kuma. À "
                    "relancer après chaque installation depuis le **Catalogue de "
                    "logiciels**."
                ),
                explication=(
                    "### Ce qui est surveillé, et comment\n\n"
                    "- une application ouverte sur le réseau local : par l'adresse "
                    "locale du serveur et son port ;\n"
                    "- une application qui n'écoute que sur le serveur mais vit dans "
                    "une famille de réseau (Glances, SFTPGo) : par son nom, depuis "
                    "Uptime Kuma, qui est dans toutes les familles ; de même pour "
                    "Prowlarr, qBittorrent, Sonarr et Radarr si vous avez branché "
                    "Uptime Kuma sur leur réseau (parcours « Automatiser le "
                    "téléchargement ») ;\n"
                    "- la sauvegarde automatique, si elle est réglée (page "
                    "**Sauvegardes → Planning**) : par un "
                    "« battement de cœur » qu'elle envoie à chaque passage.\n\n"
                    "### Ce qui ne l'est pas\n\n"
                    "Un conteneur sans port (une application du Catalogue cachée "
                    "derrière le reverse proxy), ou un outil d'administration hors des "
                    "familles comme Dockge : deviner son adresse donnerait une "
                    "surveillance rouge en permanence, qui apprend à ignorer les "
                    "alertes. Le Tableau de bord montre déjà s'ils tournent ; ajoutez-"
                    "les à la main dans Uptime Kuma si vous le souhaitez.\n\n"
                    "### Jamais par l'adresse publique\n\n"
                    "Uptime Kuma tourne **sur** le serveur. Viser votre nom de domaine "
                    "public obligerait la requête à ressortir puis rentrer par la "
                    "box, ce que beaucoup de box ne savent pas faire "
                    "([hairpinning](lexique:hairpinning)) : vos services paraîtraient "
                    "en panne alors qu'ils vont bien.\n\n"
                    "### Ce que ce geste ne fait pas\n\n"
                    "Il ne règle **aucune alerte** (téléphone, e-mail) : ce choix se "
                    "fait dans l'interface d'Uptime Kuma. Voir la fiche [Surveiller "
                    "ses services avec Uptime Kuma](fiche:usage_uptime_kuma)."
                ),
                aide_echec=(
                    "Si la génération échoue, relancez d'abord l'étape précédente "
                    "(identifiants), puis celle-ci. La lecture des conteneurs ne "
                    "modifie rien : il n'y a rien à réparer sur le serveur."
                ),
                bilan=(
                    "Les premières surveillances sont dans Uptime Kuma. Reste à "
                    "brancher une alerte (téléphone, e-mail…), une fois, dans son "
                    "interface : voir la fiche [Surveiller ses services avec Uptime "
                    "Kuma](fiche:usage_uptime_kuma)."
                ),
            ),
            # ══ 11. Bilan (manuelle) ═══════════════════════════════════════
            Etape(
                etape_id="bilan",
                titre="Bilan et suite",
                type="manuelle",
                section="Bilan",
                essentiel=(
                    "Docker et vos premières applications tournent, et aucune "
                    "interface d'administration n'est ouverte au réseau : "
                    "l'application vous y emmène par SSH, que vous soyez chez vous ou "
                    "ailleurs."
                ),
                explication=(
                    "### Ouvrir vos applications\n\n"
                    "| Application | Ouvrir |\n"
                    "|---|---|\n"
                    "| Dockge | " + lien_tunnel("dockge", 5001, "ouvrir") + " |\n"
                    "| Glances | " + lien_tunnel("glances", 61208, "ouvrir") + " |\n"
                    "| Uptime Kuma | " + lien_tunnel("uptime-kuma", 3001, "ouvrir") + " |\n"
                    "| SFTPGo | " + lien_tunnel("sftpgo", 8082, "ouvrir") + " |\n\n"
                    "Le même geste existe dans le **Tableau de bord** : choisissez "
                    "l'application, puis « Ouvrir l'interface web ». "
                    "**Dans Dockge**, chaque application installée ici apparaît avec "
                    "son `compose.yaml` et ses journaux.\n\n"
                    "### Ce qu'il reste à faire vous-même\n\n"
                    "- **Une alerte dans Uptime Kuma** (téléphone, e-mail…) : voir la "
                    "fiche [Surveiller ses services avec Uptime "
                    "Kuma](fiche:usage_uptime_kuma).\n"
                    "- **Les mises à jour** : la page **Mises à jour** signale les "
                    "nouvelles versions de Dockge, Uptime Kuma et Glances. SFTPGo, "
                    "fixé sur une version exacte, échappe à cette détection : "
                    "consultez sa page de versions de temps en temps.\n\n"
                    "### Et ensuite ?\n\n"
                    "Pour atteindre vos services depuis ailleurs, ou les ouvrir à "
                    "d'autres personnes : le parcours [Accéder à ses "
                    "services](fiche:acces_services) (VPN seul, Pangolin, ou NPM + VPN "
                    "+ Authelia, selon qui doit atteindre quoi). Pour un cloud complet "
                    "(fichiers synchronisés, agenda, contacts) : **Nextcloud** ou "
                    "**OpenCloud**, dans le **Catalogue de logiciels**."
                ),
            ),
        ),
    )


# ── FAKE À ÉTAT ────────────────────────────────────────────────────────────
# Continuité avec la brique 13 : même serveur simulé (`yannis`, non-root). Les
# deux parcours sont indépendants (base saine faite ou non).
#
# Chaque marqueur est posé par la DERNIÈRE commande de son étape : si une commande
# intermédiaire échoue, l'étape reste « à faire » — comme sur un vrai serveur.
FAKE_ETAT = [
    (r"apt-get install -y docker-ce", "docker_ok"),
    # Dépôt Docker dans les mises à jour automatiques : l'écriture du fichier
    # (aucun `apt-config` dedans, donc le check ci-dessous ne la capte pas).
    (r"cat > /etc/apt/apt\.conf\.d/51gestionnaire-docker", "docker_maj_auto_ok"),
    (r"usermod -aG docker", "groupe_ok"),
    # Marqueur posé par la DERNIÈRE commande de l'étape `rotation_logs` (le
    # redémarrage, pas l'écriture du fichier) — le script d'écriture contient
    # lui-même « daemon.json » mais aucun `grep`, donc ne matche pas le check
    # ci-dessous (sans quoi il court-circuiterait sa propre action).
    (r"systemctl restart docker", "rotation_logs_ok"),
    (r"mkdir -p \S*stacks$", "stacks_ok"),
    # Réseaux par famille : l'action contient `docker network create "$r"`, que
    # le check (`docker network inspect fichiers && …`) ne contient pas — sans
    # quoi le check court-circuiterait l'action elle-même.
    (r'docker network create "\$r"', "reseaux_familles_ok"),
    (r"docker compose up -d", "dockge_ok"),
    # Glances : marqueur de déploiement posé par la DERNIÈRE commande de l'étape
    # `glances` (le `up -d`).
    (r"glances/compose\.yaml up -d", "glances_ok"),
    # Historique serveur (glances_historique_serveur) : la DERNIÈRE commande de
    # cette étape est un `up -d` sur le MÊME compose.yaml que l'étape `glances`
    # — texte identique, donc pas de regex qui la distinguerait sans matcher
    # aussi l'étape de base. Le marqueur est posé sur l'écriture du script
    # (avant-dernière commande, unique par son nom de fichier), même écart
    # documenté que `rotation_logs_ok` plus haut. Pas de `<<'EOF'` dans la
    # regex : le heredoc est lui-même requoté par `shlex.quote` autour du
    # `sh -c`, ce qui éclate les apostrophes — seul le nom de fichier, sans
    # apostrophe, survit intact.
    (r"collecte\.py", "glances_historique_ok"),
    # Kuma, SFTPGo : plus de `ufw allow` (port limité au serveur) — le `up -d`
    # de leur stack est désormais la dernière commande. (NPM a déménagé dans
    # le parcours d'accès, avec ses marqueurs.)
    (r"uptime-kuma/compose\.yaml up -d", "kuma_ok"),
    (r"sftpgo/compose\.yaml up -d", "sftpgo_ok"),
    # AutoKuma ne publie aucun port (aucune interface à lui) : marqueur posé
    # par la DERNIÈRE commande, le `up -d` de sa stack. `autokuma_identifiants`
    # (manuelle) et `generer_moniteurs_kuma` (spéciale, court-circuite `--fake`
    # dans son action Python — voir `modules/installation.py`) n'ont besoin
    # d'aucune entrée ici.
    # Avant la ligne `up -d` simple : la première regex qui correspond gagne.
    (r"autokuma/compose\.yaml up -d --force-recreate", "autokuma_env_ok"),
    # Le chmod seul ne suffit pas au check : marqueur à part, jamais lu.
    (r"chmod 600 \S+/autokuma/\.env", "autokuma_env_600"),
    (r"autokuma/compose\.yaml up -d", "autokuma_ok"),
]

# Chaque regex ne vise QUE le check (jamais une commande d'action, qui serait
# alors court-circuitée) : d'où `test -f …` plutôt que le seul chemin du compose.
FAKE_CHECKS = [
    (r"command -v docker", "docker_ok"),
    (r"apt-config dump \| grep -q 'origin=Docker'", "docker_maj_auto_ok"),
    (r"grep -qw docker", "groupe_ok"),
    (r"grep -q .*max-size", "rotation_logs_ok"),
    (r"test -d ", "stacks_ok"),
    (r"docker network inspect fichiers >/dev/null", "reseaux_familles_ok"),
    (r"grep -qx dockge", "dockge_ok"),
    # Dockge confiné au serveur : vrai dès que Dockge est déployé avec le
    # compose de ce parcours (`127.0.0.1:5001:5001`). Glances, Kuma et SFTPGo
    # contrôlent aussi leur port (`stack_en_marche_confinee`), mais leur check
    # commence par `test -f …/compose.yaml` : les entrées ci-dessous suffisent.
    (r"docker port dockge 5001/tcp", "dockge_ok"),
    (r"test -f \S+/glances/compose\.yaml", "glances_ok"),
    (r"grep -q glances_historique", "glances_historique_ok"),
    (r"test -f \S+/uptime-kuma/compose\.yaml", "kuma_ok"),
    (r"test -f \S+/sftpgo/compose\.yaml", "sftpgo_ok"),
    (r"test -f \S+/autokuma/compose\.yaml", "autokuma_ok"),
    (r"autokuma/\.env; test", "autokuma_env_ok"),
]
