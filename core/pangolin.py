"""Recette Pangolin Community gérée par l'application (sans Qt ni SSH)."""
from __future__ import annotations

import re
import secrets
import string
from dataclasses import dataclass

from core.reseaux import NOMS_FAMILLES, yaml_reseaux_service


# Les quatre versions vont ENSEMBLE : Pangolin ne publie pas de matrice de
# compatibilité. Avant de changer l'une d'elles, lire les notes de version de
# chaque dépôt (github.com/fosrl/pangolin, fosrl/gerbil, fosrl/badger,
# traefik/traefik) et suivre https://docs.pangolin.net/self-host/how-to-update
# (sauvegarde du dossier config, une version mineure à la fois).
# 1.24.0 : essayée par Yannis le 12/10/2026 sur Gerbil 1.5.0 / Badger v1.6.0,
# sans rien casser ; ses notes n'exigent aucune autre version (seulement Newt
# ≥ 1.18.0 pour les ressources privées via un nœud de sortie).
# 04/12/2026 : passage au jeu que pose l'installateur officiel de Pangolin
# 1.27.2 (alors dernière stable, 30/11/2026) : Gerbil 1.6.0 et Badger v1.8.0 (les
# derniers tags, que sa chaîne de publication injecte), Traefik v3.7 (son
# compose fige v3.7.20, PAS la v3.8 sortie le 23/11/2026). Pas encore essayé
# sur le serveur de Yannis. Une installation neuve part directement de ce jeu ;
# un serveur déjà installé suit la marche « une mineure à la fois » de
# l'étape de mise à jour (parcours acces_services).
# 31/12/2026 : Pangolin 1.29.1 et Gerbil 1.6.1 (dernières stables). Le compose
# et les fichiers Traefik de l'installateur 1.29.1 sont identiques à ceux de
# 1.27.2 (Traefik toujours figé en v3.7.20, Badger toujours v1.8.0). La 1.28.0
# migre la base au démarrage : sauvegarder le dossier config avant, aucun
# retour arrière simple. Pas encore essayé sur le serveur de Yannis.
PANGOLIN_VERSION = "1.29.1"
GERBIL_VERSION = "1.6.1"
TRAEFIK_VERSION = "v3.7"
BADGER_VERSION = "v1.8.0"
# Nom HISTORIQUE (13/10/2026) : « oppela » est une coquille d'origine inconnue,
# chassée de tous les textes visibles. Elle reste ICI, et dans les dossiers
# temporaires `/tmp/oppela-*`, parce que ce fichier existe déjà sur les
# serveurs installés : le renommer ferait prendre une installation de
# l'application pour une installation étrangère, laissée intacte.
MARQUEUR_OPPELA = ".oppela-pangolin-v1"

# Config d'exemple, à COLLER par l'utilisateur dans Pangolin (Gérer > Configs)
# une fois l'administrateur créé ET un nœud existant
# (menu Réseau > Nœuds — un blueprint sans « site » est refusé avec
# « Target site is required », constaté le 11/09/2026). Ce n'est PAS un
# fichier de la stack : Pangolin range ses ressources dans sa base, pas dans
# un fichier lu au démarrage. C'est un exemple prêt à appliquer, pas une
# configuration imposée, et défaisable en supprimant la ressource dans le
# tableau de bord. Consommé par les deux parcours qui parlent de Pangolin
# (voie Pangolin de « Accéder à ses services » et fiche d'usage), pour ne
# l'écrire qu'une fois.
#
# Seule la ressource « glances » est active : c'est une application garantie
# d'exister à ce stade du parcours (étape non optionnelle), et elle montre le
# bon réflexe — une interface sans mot de passe ne se publie que derrière
# l'authentification de Pangolin. Dockge n'y figure plus (12/10/2026) : il
# pilote tout le serveur, n'est dans aucune famille de réseau et ne se publie
# jamais. Les autres (Uptime Kuma, SFTPGo) restent commentées : plutôt que de
# créer des ressources pointant vers un
# conteneur peut-être absent, elles restent en commentaire, prêtes à
# décommenter une fois l'application installée. Les deux régimes
# d'authentification (`sso-enabled: true`/`false`) ne sont illustrés qu'une
# fois, sur SFTPGo, pour ne pas répéter la même comparaison sur chaque
# application.
#
# Indentation des blocs commentés : le `#` est toujours à la 3e colonne (2
# espaces, puis `#`), sans espace après — décommenter (retirer uniquement
# le `#`) restitue donc l'indentation YAML exacte, sans espace en trop.
BLUEPRINT_EXEMPLE = """\
# Exemple fourni par le Gestionnaire Serveur — à coller dans Pangolin :
#   tableau de bord > Gérer > Configs > Ajouter une Config
# Rien ici ne s'applique tout seul : c'est vous qui l'appliquez, et vous
# pouvez tout défaire en supprimant la ressource dans le tableau de bord.
#
# AVANT DE COLLER :
#   1. créez un nœud si vous n'en avez pas encore — menu Réseau > Nœuds,
#      type « Locale » (pas Newt : ces applications tournent sur ce même
#      serveur) — et notez l'identifiant affiché (un nom du genre
#      « ample-chinese-hamster ») : Pangolin refuse toute ressource sans
#      « site », avec l'erreur « Target site is required » ;
#   2. vérifiez le domaine racine ci-dessous — repris de l'écran de
#      connexion s'il y est renseigné, sinon « exemple.fr » à remplacer
#      par le vôtre (celui donné à Pangolin lors de l'installation) ;
#   3. remplacez « votre-identifiant-de-noeud » par l'identifiant noté
#      ci-dessus, sur CHAQUE ressource que vous décommentez.

public-resources:

  # Glances, derrière l'authentification de Pangolin (le cas recommandé).
  # Glances n'a aucun mot de passe : sans « sso-enabled: true », quiconque
  # connaît l'adresse verrait la liste des processus du serveur. Il est dans
  # la famille de réseau « supervision », que Pangolin rejoint : on vise son
  # nom de conteneur, un trajet interne qui ne dépend ni de l'IP LAN du
  # serveur, ni d'ufw, ni d'un éventuel changement d'adresse.
  glances:
    name: Glances
    mode: http
    full-domain: glances.__DOMAINE__
    auth:
      sso-enabled: true          # une connexion Pangolin est exigée d'abord
    targets:
      - hostname: glances        # nom du conteneur, famille « supervision »
        port: 61208
        method: http
        site: votre-identifiant-de-noeud

  # Uptime Kuma, même schéma — à décommenter pour le consulter sur le
  # téléphone. Kuma est dans toutes les familles : Pangolin le joint par son nom.
  #uptime-kuma:
  #  name: Uptime Kuma
  #  mode: http
  #  full-domain: kuma.__DOMAINE__
  #  auth:
  #    sso-enabled: true
  #  targets:
  #    - hostname: uptime-kuma
  #      port: 3001
  #      method: http
  #      site: votre-identifiant-de-noeud

  # Dockge n'apparaît pas ici, volontairement : il pilote Docker, donc tout le
  # serveur, et n'est dans aucune famille de réseau. Il s'ouvre par
  # l'application (tunnel SSH), jamais par une adresse publique.

  # SFTPGo, dans ses deux régimes — fermé (recommandé) et ouvert (pour
  # voir ce que « sso-enabled » change ; à ne garder que le temps d'un
  # test, puis à retirer). Le port visé est 8090, son entrée « drive » :
  # SANS administration ni API (étape « Préparer le drive SFTPGo » d'abord).
  # Jamais 8080 : ce port-là porte l'administration de SFTPGo.
  #sftpgo-ferme:
  #  name: SFTPGo
  #  mode: http
  #  full-domain: sftpgo-ferme.__DOMAINE__
  #  auth:
  #    sso-enabled: true
  #  targets:
  #    - hostname: sftpgo
  #      port: 8090
  #      method: http
  #      site: votre-identifiant-de-noeud
  #sftpgo-ouvert:
  #  name: SFTPGo (accès direct)
  #  mode: http
  #  full-domain: sftpgo-ouvert.__DOMAINE__
  #  auth:
  #    sso-enabled: false
  #  targets:
  #    - hostname: sftpgo
  #      port: 8090
  #      method: http
  #      site: votre-identifiant-de-noeud
"""
# NPM peut rester sur le disque pour tester Pangolin ; le contrôle des ports
# interdit naturellement de faire tourner simultanément les deux reverse proxies.
INCOMPATIBILITES_INSTALLATION = ("authelia", "wg-easy")


class ErreurPangolin(ValueError):
    """Paramètre de la recette Pangolin invalide."""


@dataclass(frozen=True)
class ParametresPangolin:
    domaine: str
    tableau_de_bord: str
    email: str


_RE_HOTE = re.compile(
    r"(?=^.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)
_RE_JETON_INITIAL = re.compile(r"^[ \t]*Token:[ \t]*(\S{8,512})[ \t]*$", re.MULTILINE)


def valider_parametres(domaine: str, tableau_de_bord: str, email: str) -> ParametresPangolin:
    domaine = (domaine or "").strip().lower().rstrip(".")
    tableau_de_bord = (tableau_de_bord or "").strip().lower().rstrip(".")
    email = (email or "").strip()
    if not _RE_HOTE.fullmatch(domaine):
        raise ErreurPangolin("Le domaine racine n'est pas un nom DNS valide.")
    if not _RE_HOTE.fullmatch(tableau_de_bord):
        raise ErreurPangolin("L'adresse du tableau de bord n'est pas un nom DNS valide.")
    if tableau_de_bord == domaine or not tableau_de_bord.endswith("." + domaine):
        raise ErreurPangolin("Le tableau de bord doit être un sous-domaine du domaine racine.")
    if len(email) > 254 or email.count("@") != 1 or "." not in email.rsplit("@", 1)[1]:
        raise ErreurPangolin("L'adresse e-mail Let's Encrypt n'est pas valide.")
    return ParametresPangolin(domaine, tableau_de_bord, email)


def generer_secret(longueur: int = 64) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(longueur))


def extraire_jeton_initial(sortie: str) -> str | None:
    """Extrait uniquement le jeton du petit bloc de logs demandé à Pangolin."""
    trouve = _RE_JETON_INITIAL.search(sortie or "")
    return trouve.group(1) if trouve else None


# Familles de réseaux (core/reseaux.py) rejointes par Gerbil, donc par Traefik
# qui partage sa pile réseau : insérées telles quelles dans le compose.
_RESEAUX_GERBIL = yaml_reseaux_service(NOMS_FAMILLES).rstrip("\n")
_RESEAUX_EXTERNES = "".join(
    f"  {nom}:\n    external: true\n" for nom in NOMS_FAMILLES
).rstrip("\n")


def compose_pangolin() -> str:
    return f"""\
name: pangolin
services:
  pangolin:
    image: docker.io/fosrl/pangolin:{PANGOLIN_VERSION}
    container_name: pangolin
    restart: unless-stopped
    deploy:
      resources:
        limits:
          memory: 2g
        reservations:
          memory: 512m
    volumes:
      - ./config:/app/config
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:3001/api/v1/"]
      interval: 10s
      timeout: 10s
      retries: 15

  gerbil:
    image: docker.io/fosrl/gerbil:{GERBIL_VERSION}
    container_name: gerbil
    restart: unless-stopped
    depends_on:
      pangolin:
        condition: service_healthy
        restart: true
    command:
      - --reachableAt=http://gerbil:3004
      - --generateAndSaveKeyTo=/var/config/key
      - --remoteConfig=http://pangolin:3001/api/v1/
    volumes:
      - ./config:/var/config
    cap_add:
      - NET_ADMIN
      - SYS_MODULE
    ports:
      - "51820:51820/udp"
      - "21820:21820/udp"
      - "443:443"
      - "443:443/udp"
      - "80:80"
    # Gerbil porte la pile réseau de Traefik (`network_mode: service:gerbil`) :
    # c'est donc LUI qui rejoint toutes les familles de réseaux, pour que
    # Traefik joigne chaque application par son nom.
    networks:
      - default
{_RESEAUX_GERBIL}

  traefik:
    image: docker.io/traefik:{TRAEFIK_VERSION}
    container_name: traefik
    restart: unless-stopped
    network_mode: service:gerbil
    depends_on:
      pangolin:
        condition: service_healthy
        restart: true
      # Traefik partage entièrement la pile réseau de Gerbil. Une dépendance
      # explicite évite qu'un `docker compose restart` tente de rattacher
      # Traefik pendant que Gerbil est encore en cours de redémarrage.
      gerbil:
        condition: service_started
        restart: true
    command:
      - --configFile=/etc/traefik/traefik_config.yml
    volumes:
      - ./config/traefik:/etc/traefik:ro
      - ./config/letsencrypt:/letsencrypt
      - ./config/traefik/logs:/var/log/traefik
networks:
  default:
    driver: bridge
    name: pangolin_frontend
{_RESEAUX_EXTERNES}
"""


def configuration_pangolin(p: ParametresPangolin, secret: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9]{64,}", secret or ""):
        raise ErreurPangolin("Le secret serveur Pangolin est invalide.")
    return f"""\
gerbil:
  start_port: 51820
  base_endpoint: "{p.tableau_de_bord}"

app:
  dashboard_url: "https://{p.tableau_de_bord}"
  log_level: "info"
  telemetry:
    anonymous_usage: false

domains:
  domain1:
    base_domain: "{p.domaine}"

server:
  secret: "{secret}"
  cors:
    origins: ["https://{p.tableau_de_bord}"]
    methods: ["GET", "POST", "PUT", "DELETE", "PATCH"]
    allowed_headers: ["X-CSRF-Token", "Content-Type"]
    credentials: false

flags:
  require_email_verification: false
  disable_signup_without_invite: true
  disable_user_create_org: false
  allow_raw_resources: true
"""


def configuration_traefik(p: ParametresPangolin) -> str:
    return f"""\
api:
  insecure: true
  dashboard: true

providers:
  http:
    endpoint: "http://pangolin:3001/api/v1/traefik-config"
    pollInterval: "5s"
  file:
    filename: "/etc/traefik/dynamic_config.yml"

experimental:
  plugins:
    badger:
      moduleName: "github.com/fosrl/badger"
      version: "{BADGER_VERSION}"

log:
  level: "INFO"
  format: "common"
  maxSize: 100
  maxBackups: 3
  maxAge: 3
  compress: true

certificatesResolvers:
  letsencrypt:
    acme:
      httpChallenge:
        entryPoint: web
      email: "{p.email}"
      storage: "/letsencrypt/acme.json"
      caServer: "https://acme-v02.api.letsencrypt.org/directory"

entryPoints:
  web:
    address: ":80"
  websecure:
    address: ":443"
    transport:
      respondingTimeouts:
        readTimeout: "30m"
    http3:
      advertisedPort: 443
    http:
      tls:
        certResolver: "letsencrypt"
      encodedCharacters:
        allowEncodedSlash: true
        allowEncodedQuestionMark: true

serversTransport:
  insecureSkipVerify: true

ping:
  entryPoint: "web"
"""


def configuration_dynamique_traefik(p: ParametresPangolin) -> str:
    hote = p.tableau_de_bord
    return f'''\
http:
  middlewares:
    badger:
      plugin:
        badger:
          disableForwardAuth: true
    redirect-to-https:
      redirectScheme:
        scheme: https

  routers:
    main-app-router-redirect:
      rule: "Host(`{hote}`)"
      service: next-service
      entryPoints: [web]
      middlewares: [redirect-to-https, badger]
    next-router:
      rule: "Host(`{hote}`) && !PathPrefix(`/api/v1`)"
      service: next-service
      entryPoints: [websecure]
      middlewares: [badger]
      tls:
        certResolver: letsencrypt
    api-router:
      rule: "Host(`{hote}`) && PathPrefix(`/api/v1`)"
      service: api-service
      entryPoints: [websecure]
      middlewares: [badger]
      tls:
        certResolver: letsencrypt
    ws-router:
      rule: "Host(`{hote}`)"
      service: api-service
      entryPoints: [websecure]
      middlewares: [badger]
      tls:
        certResolver: letsencrypt

  services:
    next-service:
      loadBalancer:
        servers:
          - url: "http://pangolin:3002"
    api-service:
      loadBalancer:
        servers:
          - url: "http://pangolin:3000"

tcp:
  serversTransports:
    pp-transport-v1:
      proxyProtocol:
        version: 1
    pp-transport-v2:
      proxyProtocol:
        version: 2
'''


def fichiers_installation(p: ParametresPangolin) -> dict[str, str]:
    return {
        "compose.yaml": compose_pangolin(),
        "config/config.yml": configuration_pangolin(p, generer_secret()),
        "config/traefik/traefik_config.yml": configuration_traefik(p),
        "config/traefik/dynamic_config.yml": configuration_dynamique_traefik(p),
        MARQUEUR_OPPELA: (
            f"pangolin={PANGOLIN_VERSION}\ngerbil={GERBIL_VERSION}\n"
            f"traefik={TRAEFIK_VERSION}\ndashboard={p.tableau_de_bord}\n"
        ),
    }
