"""Construction et validation de la recette Authelia gérée par l'application.

Ce module est volontairement pur : aucun Qt et aucune connexion SSH. La page
Installation orchestre les commandes asynchrones ; ici vivent l'unique version
d'Authelia supportée, les fichiers produits et leurs validations.
"""
from __future__ import annotations

import re
import secrets
import string
from dataclasses import dataclass
from urllib.parse import urlparse


AUTHELIA_VERSION = "4.39.20"
AUTHELIA_IMAGE = f"authelia/authelia:{AUTHELIA_VERSION}"
# Nom HISTORIQUE (13/10/2026) : « oppela » est une coquille d'origine inconnue,
# chassée de tous les textes visibles. Elle reste ICI, et dans les dossiers
# temporaires `/tmp/oppela-*`, parce que ce fichier existe déjà sur les
# serveurs installés : le renommer ferait prendre une installation de
# l'application pour une installation étrangère, laissée intacte.
MARQUEUR_OPPELA = ".oppela-authelia-v1"


class ErreurAuthelia(ValueError):
    """Saisie ou sortie Authelia inexploitable."""


@dataclass(frozen=True)
class ParametresAuthelia:
    domaine: str
    portail: str
    utilisateur: str
    nom_affiche: str
    email: str


_RE_HOTE = re.compile(
    r"(?=^.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)
_RE_UTILISATEUR = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_RE_HASH = re.compile(r"(?:Digest:\s*)?(\$argon2(?:id|i|d)\$[^\s]+)")


def valider_parametres(
    domaine: str,
    portail: str,
    utilisateur: str,
    nom_affiche: str,
    email: str,
) -> ParametresAuthelia:
    domaine = (domaine or "").strip().lower().rstrip(".")
    portail = (portail or "").strip().lower().rstrip(".")
    # Ne jamais réécrire silencieusement un identifiant : le backend fichier
    # d'Authelia est sensible à la casse par défaut. La recette active plus bas
    # une recherche insensible à la casse, mais la valeur affichée et sauvegardée
    # reste exactement celle choisie par la personne.
    utilisateur = (utilisateur or "").strip()
    nom_affiche = " ".join((nom_affiche or "").split())
    email = (email or "").strip()

    if not _RE_HOTE.fullmatch(domaine):
        raise ErreurAuthelia("Le domaine racine n'est pas un nom DNS valide.")
    if not _RE_HOTE.fullmatch(portail):
        raise ErreurAuthelia("L'adresse du portail n'est pas un nom DNS valide.")
    if portail == domaine or not portail.endswith("." + domaine):
        raise ErreurAuthelia("Le portail doit être un sous-domaine du domaine racine.")
    if not _RE_UTILISATEUR.fullmatch(utilisateur):
        raise ErreurAuthelia(
            "L'identifiant doit commencer par une lettre ou un chiffre et ne "
            "contenir que des lettres, chiffres, tirets ou soulignés."
        )
    if not nom_affiche or len(nom_affiche) > 100:
        raise ErreurAuthelia("Le nom affiché doit contenir entre 1 et 100 caractères.")
    if len(email) > 254 or email.count("@") != 1 or "." not in email.rsplit("@", 1)[1]:
        raise ErreurAuthelia("L'adresse e-mail n'est pas valide.")
    return ParametresAuthelia(domaine, portail, utilisateur, nom_affiche, email)


def valider_mot_de_passe(mot_de_passe: str, confirmation: str) -> None:
    if mot_de_passe != confirmation:
        raise ErreurAuthelia("Les deux mots de passe ne correspondent pas.")
    if len(mot_de_passe) < 12:
        raise ErreurAuthelia("Choisissez un mot de passe d'au moins 12 caractères.")
    if "\n" in mot_de_passe or "\r" in mot_de_passe:
        raise ErreurAuthelia("Le mot de passe ne peut pas contenir de retour à la ligne.")


def generer_secret(longueur: int = 64) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(longueur))


def extraire_hash_argon2(sortie: str) -> str:
    trouve = _RE_HASH.search(sortie or "")
    if not trouve:
        raise ErreurAuthelia("Authelia n'a renvoyé aucun hash Argon2 reconnaissable.")
    return trouve.group(1)


def hash_argon2_local(mot_de_passe: str) -> str | None:
    """Hash Argon2id calculé SUR CE PC, au format PHC qu'Authelia lit.

    Relecture sécurité du 21/12/2026 : avec `commande_hash_argon2`, le mot de
    passe passait en argument (`--password`) à un processus du conteneur,
    visible un instant par `ps` sur le serveur. Ici il ne quitte jamais le PC :
    seul le hash est envoyé. Paramètres = défauts d'Authelia (argon2id,
    t=3, m=64 Mio, p=4, sel 16 octets, clé 32 octets).

    None si `cryptography` est trop ancienne (Argon2id arrive en 44) :
    l'appelant retombe alors sur la commande Docker.
    """
    import base64
    import os

    try:
        from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
    except ImportError:
        return None
    sel = os.urandom(16)
    cle = Argon2id(salt=sel, length=32, iterations=3, lanes=4,
                   memory_cost=65536).derive(mot_de_passe.encode("utf-8"))

    def b64(octets: bytes) -> str:
        return base64.b64encode(octets).decode("ascii").rstrip("=")

    return f"$argon2id$v=19$m=65536,t=3,p=4${b64(sel)}${b64(cle)}"


def commande_hash_argon2() -> str:
    """Commande Docker qui hache un mot de passe lu sur l'ENTRÉE STANDARD.

    Deux pièges évités d'un coup :

    * **pas de pseudo-terminal** (`-i` sans `-t`). Dès qu'un pty est dans la
      boucle (`docker run -it` derrière la connexion SSH), le traitement de
      ligne du terminal — écho, mode canonique, conversions de casse ou de
      CR/LF — peut altérer un octet du secret sans rien signaler : le hash ne
      correspond alors plus au mot de passe saisi (une majuscule suffisait).
    * **le mot de passe n'est jamais dans `argv` côté hôte.** Authelia 4.39 ne
      lit pas stdin : sans terminal, il EXIGE `--password`. On lit donc le
      secret sur stdin depuis un `sh` jetable (`IFS= read -r`, aucune coupe,
      aucun déséchappement) et on le passe à `authelia` DANS le conteneur. La
      chaîne loguée et visible dans un `ps` de l'hôte ne contient rien ; la
      valeur n'existe que le temps d'un conteneur `--rm`, dans son propre
      espace de processus.
    """
    return (
        f"docker run --rm -i --entrypoint sh {AUTHELIA_IMAGE} -c "
        "'IFS= read -r P; exec authelia crypto hash generate argon2 --password \"$P\"'"
    )


def _yaml_simple(texte: str) -> str:
    """Scalaire YAML entre apostrophes, compatible avec les caractères usuels."""
    return "'" + str(texte).replace("'", "''") + "'"


def compose_authelia() -> str:
    return f"""\
secrets:
  JWT_SECRET:
    file: ./config/secrets/JWT_SECRET
  SESSION_SECRET:
    file: ./config/secrets/SESSION_SECRET
  STORAGE_ENCRYPTION_KEY:
    file: ./config/secrets/STORAGE_ENCRYPTION_KEY

services:
  authelia:
    image: {AUTHELIA_IMAGE}
    container_name: authelia
    restart: unless-stopped
    volumes:
      - ./config:/config
    secrets:
      - JWT_SECRET
      - SESSION_SECRET
      - STORAGE_ENCRYPTION_KEY
    environment:
      AUTHELIA_IDENTITY_VALIDATION_RESET_PASSWORD_JWT_SECRET_FILE: /run/secrets/JWT_SECRET
      AUTHELIA_SESSION_SECRET_FILE: /run/secrets/SESSION_SECRET
      AUTHELIA_STORAGE_ENCRYPTION_KEY_FILE: /run/secrets/STORAGE_ENCRYPTION_KEY
    networks:
      - coffre

networks:
  coffre:
    external: true
"""


def configuration_authelia(p: ParametresAuthelia) -> str:
    return f"""\
---
# Recette du Gestionnaire Serveur validée pour Authelia {AUTHELIA_VERSION}.
server:
  address: 'tcp://:9091/'

log:
  level: 'info'

identity_validation:
  reset_password: {{}}

authentication_backend:
  file:
    path: '/config/users_database.yml'
    search:
      email: true
      case_insensitive: true

access_control:
  default_policy: 'deny'
  rules:
    - domain: '*.{p.domaine}'
      policy: 'one_factor'

session:
  cookies:
    - name: 'authelia_session'
      domain: {_yaml_simple(p.domaine)}
      authelia_url: 'https://{p.portail}'

regulation:
  max_retries: 3
  find_time: '2 minutes'
  ban_time: '5 minutes'

storage:
  local:
    path: '/config/db.sqlite3'

notifier:
  filesystem:
    filename: '/config/notification.txt'
"""


def utilisateurs_authelia(p: ParametresAuthelia, hash_argon2: str) -> str:
    if not _RE_HASH.fullmatch(hash_argon2 or ""):
        raise ErreurAuthelia("Le hash utilisateur n'est pas un hash Argon2 valide.")
    # `case_insensitive: true` (voir configuration_authelia) EXIGE des clés en
    # minuscules dans ce fichier : Authelia refuse de démarrer sinon. La clé est
    # donc toujours abaissée ici — le nom affiché, lui, garde la casse choisie,
    # et la connexion accepte n'importe quelle casse grâce à cette même option.
    return f"""\
---
users:
  {p.utilisateur.lower()}:
    disabled: false
    displayname: {_yaml_simple(p.nom_affiche)}
    password: {_yaml_simple(hash_argon2)}
    email: {_yaml_simple(p.email)}
    groups:
      - 'admins'
"""


NPM_PROXY_CONF = """\
proxy_set_header Host $host;
proxy_set_header X-Original-URL $scheme://$host$request_uri;
proxy_set_header X-Forwarded-Proto $scheme;
proxy_set_header X-Forwarded-Host $host;
proxy_set_header X-Forwarded-URI $request_uri;
proxy_set_header X-Forwarded-Ssl on;
proxy_set_header X-Forwarded-For $remote_addr;
"""

NPM_LOCATION_CONF = """\
set $upstream_authelia http://authelia:9091/api/authz/auth-request;

location /internal/authelia/authz {
    internal;
    proxy_pass $upstream_authelia;
    proxy_set_header X-Original-Method $request_method;
    proxy_set_header X-Original-URL $scheme://$host$request_uri;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header Content-Length "";
    proxy_set_header Connection "";
    proxy_pass_request_body off;
    proxy_next_upstream error timeout invalid_header http_500 http_502 http_503;
    proxy_redirect http:// $scheme://;
    proxy_http_version 1.1;
    proxy_cache_bypass $cookie_session;
    proxy_no_cache $cookie_session;
    proxy_buffers 4 32k;
    client_body_buffer_size 128k;
    send_timeout 5m;
    proxy_read_timeout 240;
    proxy_send_timeout 240;
    proxy_connect_timeout 240;
}
"""

NPM_AUTHREQUEST_CONF = """\
auth_request /internal/authelia/authz;
auth_request_set $user $upstream_http_remote_user;
auth_request_set $groups $upstream_http_remote_groups;
auth_request_set $name $upstream_http_remote_name;
auth_request_set $email $upstream_http_remote_email;
proxy_set_header Remote-User $user;
proxy_set_header Remote-Groups $groups;
proxy_set_header Remote-Email $email;
proxy_set_header Remote-Name $name;
auth_request_set $redirection_url $upstream_http_location;
error_page 401 =302 $redirection_url;
"""

NPM_PORTAIL_ADVANCED = """\
location / {
    include /data/nginx/snippets/proxy.conf;
    proxy_pass $forward_scheme://$server:$port;
}
"""

NPM_APPLICATION_PROTEGEE = """\
include /data/nginx/snippets/authelia-location.conf;

location / {
    include /data/nginx/snippets/proxy.conf;
    include /data/nginx/snippets/authelia-authrequest.conf;
    proxy_pass $forward_scheme://$server:$port;
}
"""


def fichiers_installation(p: ParametresAuthelia, hash_argon2: str) -> dict[str, str]:
    return {
        "compose.yaml": compose_authelia(),
        "config/configuration.yml": configuration_authelia(p),
        "config/users_database.yml": utilisateurs_authelia(p, hash_argon2),
        # Les sources des secrets restent dans le volume /config afin que la
        # sauvegarde Authelia les couvre et sache aussi les restaurer. Compose
        # ne les expose au processus qu'en secrets /run/secrets en lecture seule.
        "config/secrets/JWT_SECRET": generer_secret(),
        "config/secrets/SESSION_SECRET": generer_secret(),
        "config/secrets/STORAGE_ENCRYPTION_KEY": generer_secret(),
        f"{MARQUEUR_OPPELA}": (
            f"version={AUTHELIA_VERSION}\nportail={p.portail}\n"
            f"utilisateur={p.utilisateur}\nrecette_login=2\n"
        ),
        "npm-snippets/proxy.conf": NPM_PROXY_CONF,
        "npm-snippets/authelia-location.conf": NPM_LOCATION_CONF,
        "npm-snippets/authelia-authrequest.conf": NPM_AUTHREQUEST_CONF,
    }


def valider_url_protegee(url: str) -> str:
    url = (url or "").strip()
    p = urlparse(url)
    if p.scheme != "https" or not p.hostname or p.username or p.password:
        raise ErreurAuthelia("Indiquez une adresse HTTPS publique complète.")
    try:
        port = p.port
    except ValueError as exc:
        raise ErreurAuthelia("Le port de l'adresse HTTPS n'est pas valide.") from exc
    if port not in (None, 443):
        raise ErreurAuthelia("L'adresse de test doit utiliser le port HTTPS standard.")
    return url


def redirection_est_protegee(entetes: str, portail: str) -> bool:
    lignes = (entetes or "").replace("\r\n", "\n").splitlines()
    blocs: list[list[str]] = []
    bloc: list[str] = []
    for ligne in lignes + [""]:
        if ligne.strip():
            bloc.append(ligne.strip())
        elif bloc:
            blocs.append(bloc)
            bloc = []
    for courant in blocs:
        if not re.match(r"HTTP/\S+\s+(?:301|302|303|307|308)\b", courant[0]):
            continue
        for ligne in courant[1:]:
            if ligne.lower().startswith("location:"):
                cible = ligne.split(":", 1)[1].strip()
                if urlparse(cible).hostname == portail:
                    return True
    return False
