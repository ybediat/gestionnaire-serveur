"""parcours/acces_services.py — « 3 - Accéder à ses services » : un parcours à voies.

Réorganisé le 12/10/2026. Jusque-là, la question « comment j'atteins mes services »
était éclatée en quatre endroits (NPM et Pangolin dans le parcours Docker, Pangolin
une seconde fois dans le Catalogue, VPN et Authelia ici, plus les fiches). Elle est
maintenant posée UNE fois, en tête de ce parcours, avec trois voies
(`core.parcours.Embranchement`) :

* **vpn** — VPN seul (wg-easy) : pour soi, sans nom de domaine ; l'application et
  le réseau local deviennent joignables de partout, rien n'est publié ;
* **pangolin** — tout-en-un : publication HTTPS, authentification et accès privé
  dans une seule plateforme ; nom de domaine et vraie IP publique requis ;
* **modulaire** — NPM + VPN + Authelia : les mêmes fonctions, assemblées outil par
  outil.

Le tronc commun (garde « parcours Docker fait », décision, contrôle de la box) est
visible quelle que soit la voie. Les étapes WireGuard, écrites une seule fois dans
`parcours/_wireguard.py`, appartiennent aux voies `vpn` ET `modulaire`. Les étapes
NPM et Pangolin viennent du parcours Docker (déplacées ici) ; celles de Pangolin
ont aussi quitté le Catalogue.

Changer de voie ne touche à rien sur le serveur : chaque voie commence par une
étape « Quitter l'ancienne voie », visible seulement si une voie incompatible est
installée, qui ARRÊTE ses conteneurs (sans rien supprimer) après confirmation —
Pangolin et NPM se disputent les ports 80/443, Gerbil et wg-easy le 51820/udp.

Le site statique déposé par SFTP (brique 78) reste ici : sa seule raison d'être
est la publication, pour NPM comme pour Pangolin.
"""
from __future__ import annotations

from dataclasses import replace

from core.authelia import NPM_APPLICATION_PROTEGEE, NPM_PORTAIL_ADVANCED
from core.backup_sources import ArchiveSpec, SourceSauvegarde
from core.pangolin import BLUEPRINT_EXEMPLE
import shlex

from core.parcours import (
    stack_en_marche,
    BlocAColler,
    Commande,
    Embranchement,
    Etape,
    Parcours,
    Voie,
    bloc_ouvrir_par_l_appli,
    commande_ecrire_fichier_sudo,
)
from core.reseaux import (
    NOMS_FAMILLES,
    commande_verifier_familles,
    yaml_reseaux_externes,
    yaml_reseaux_service,
)
# Gabarits partagés avec le parcours Docker : écrits une seule fois là-bas.
from parcours.docker_apps import (
    CHECK_SFTPGO_DRIVE,
    LISIBLE_SFTPGO_DRIVE,
    SCRIPT_SFTPGO_DRIVE,
    SFTPGO_PORT_DRIVE,
    VERIF_SFTPGO_DRIVE,
    _ecrire,
    _etape_declarer_backup,
    _verif_http,
)
from parcours._wireguard import (
    FAKE_CHECKS as _VPN_FAKE_CHECKS,
    FAKE_ETAT as _VPN_FAKE_ETAT,
    get_parcours as _get_parcours_wireguard,
)


# À froid (`mode="arret"`, 23/09/2026) : `/config/db.sqlite3` (inscriptions
# 2FA, réglages des utilisateurs) ne se copie pas en marche. Le portail est
# indisponible quelques secondes pendant l'archive.
SPEC_BACKUP_AUTHELIA = SourceSauvegarde(
    id="authelia",
    libelle="Authelia (SSO)",
    archive=ArchiveSpec(conteneur="authelia", chemins=".", base="/config", mode="arret"),
)

SPEC_BACKUP_NPM = SourceSauvegarde(
    id="npm", libelle="Nginx Proxy Manager", auto=True,
    archive=ArchiveSpec(
        conteneur="nginx-proxy-manager", chemins="data etc/letsencrypt", base="/",
        mode="arret",
    ),
)

# NPM rejoint TOUTES les familles de réseaux (core/reseaux.py) : c'est la seule
# façon de joindre chaque application par son nom. La liste est fixe : installer
# une application ne demande donc jamais de redéployer NPM.
_COMPOSE_NPM = (
    """\
services:
  npm:
    image: jc21/nginx-proxy-manager:2
    container_name: nginx-proxy-manager
    restart: unless-stopped
    ports:
      - 80:80
      - 127.0.0.1:81:81
      - 443:443
    volumes:
      - ./data:/data
      - ./letsencrypt:/etc/letsencrypt
    networks:
"""
    + yaml_reseaux_service(NOMS_FAMILLES)
    + "\n"
    + yaml_reseaux_externes(NOMS_FAMILLES)
)

# Site statique (déposé par SFTP) : Nginx lit le dossier `www` du SFTP en LECTURE
# SEULE — il ne peut rien casser, et ce qu'on dépose en SFTP est en ligne aussitôt.
# Aucun port publié : le conteneur rejoint la famille de réseau « web », comme les autres
# services derrière NPM ou Pangolin (même cible pour les deux : `site-statique:80`).
# `1.30-alpine` : série stable, vérifiée sur Docker Hub le 01/10/2026 (la
# `1.31-alpine` est la série « mainline »).
_COMPOSE_SITE_STATIQUE = """\
services:
  site-statique:
    image: nginx:1.30-alpine
    container_name: site-statique
    restart: unless-stopped
    volumes:
      - __SFTP_DATA_DIR__/www:/usr/share/nginx/html:ro
    networks:
      - web

networks:
  web:
    external: true
"""

_INDEX_SITE_STATIQUE = """\
<!doctype html>
<html lang="fr">
<head><meta charset="utf-8"><title>Site en ligne</title></head>
<body><h1>Ça marche.</h1><p>Remplacez ce fichier par votre site, par SFTP.</p></body>
</html>
"""

_BLUEPRINT_SITE_STATIQUE = """\
public-resources:
  site-statique:
    name: Site statique
    mode: http
    full-domain: site.__DOMAINE__
    auth:
      sso-enabled: false         # site public ; true = une connexion Pangolin est exigée d'abord
    targets:
      - hostname: site-statique  # nom du conteneur, famille de réseau « web »
        port: 80
        method: http
        site: votre-identifiant-de-noeud
"""

# Drive SFTPGo (15/11/2026) : la cible est l'entrée « drive » (8090), JAMAIS le
# 8080 qui porte l'administration. Connexion Pangolin exigée par défaut : deux
# serrures valent mieux qu'une pour une porte ouverte sur Internet.
_BLUEPRINT_DRIVE_SFTPGO = f"""\
public-resources:
  drive:
    name: Drive (SFTPGo)
    mode: http
    full-domain: drive.__DOMAINE__
    auth:
      sso-enabled: true          # une connexion Pangolin est exigée d'abord
    targets:
      - hostname: sftpgo         # nom du conteneur, famille de réseau « fichiers »
        port: {SFTPGO_PORT_DRIVE}               # l'entrée drive, sans administration
        method: http
        site: votre-identifiant-de-noeud
"""


# Lignes des blueprints Pangolin, expliquées au survol (exemple Glances et
# site statique). Les lignes commentées du modèle reçoivent la même explication.
_ANNOTATIONS_BLUEPRINT = (
    ("public-resources:",
     "La liste des ressources publiques : une par service à publier."),
    ("mode: http", "Un site web (HTTP), pas un autre type de connexion."),
    ("full-domain:", "L'adresse complète sous laquelle le service sera publié."),
    ("sso-enabled: true",
     "Exige une connexion Pangolin avant de montrer le service."),
    ("sso-enabled: false",
     "Aucune connexion demandée : le service est public."),
    ("targets:", "Où Pangolin envoie les visiteurs."),
    ("hostname:",
     "Le nom du conteneur visé, joint dans sa famille de réseau (jamais l'adresse "
     "IP du serveur)."),
    ("port:", "Le port du service à l'intérieur de son conteneur."),
    ("method: http",
     "Pangolin parle en HTTP au conteneur ; le HTTPS est assuré devant, par "
     "Pangolin."),
    ("site:", "L'identifiant de votre nœud « Locale », à remplacer avant de coller."),
)


# ── Les trois voies (détection : lecture seule, SANS sudo — compte du groupe docker) ──
# Repérées par le nom exact OU l'image des conteneurs en marche (26/12/2026) :
# `core.parcours.voie_installee`. Les commandes `detection` ne servent plus que
# de repli si cette liste ne peut pas être lue.
# Ordre de détection = ordre des voies : Pangolin et la voie modulaire (NPM) d'abord,
# le VPN seul en dernier, puisque la voie modulaire contient aussi wg-easy.
_NOMS_CONTENEURS = "docker ps --format '{{.Names}}'"
EMBRANCHEMENT = Embranchement(
    question=(
        "**Trois questions pour choisir :**\n\n"
        "1. **Pour qui ?** Seulement vous (vos appareils), ou aussi d'autres "
        "personnes, ou des services publics (un site, un cloud partagé) ?\n"
        "2. **Avez-vous un nom de domaine** (ou êtes-vous prêt à en acheter un, "
        "quelques euros par an) ?\n"
        "3. **Votre box a-t-elle une vraie IP publique ?** Derrière un "
        "[CGNAT](lexique:cgnat) (box 4G, certains opérateurs), aucune "
        "redirection de port ne fonctionne.\n\n"
        "**Notre conseil :**\n\n"
        "- **Seulement vous**, avec ou sans domaine → **VPN seul**.\n"
        "- **D'autres personnes**, avec un domaine → **Pangolin**.\n"
        "- **D'autres personnes**, et vous préférez assembler les outils un par "
        "un → **NPM + VPN + Authelia**.\n\n"
        "Rien n'est définitif : « Changer de voie » rouvre ce choix, et chaque "
        "voie commence par arrêter proprement l'ancienne si besoin."
    ),
    voies=(
        Voie(
            "pangolin", "Pangolin (tout-en-un)",
            "Publier vos services en HTTPS derrière une connexion, et y accéder à "
            "distance, depuis un seul tableau de bord. Nom de domaine requis.",
            detection=f"{_NOMS_CONTENEURS} | grep -qx pangolin",
            conteneurs=("pangolin",), images=("fosrl/pangolin",),
        ),
        Voie(
            "modulaire", "NPM + VPN + Authelia",
            "Les mêmes fonctions, outil par outil : NPM publie, WireGuard ouvre "
            "l'accès privé, Authelia protège. Plus de pièces, chacune remplaçable.",
            detection=f"{_NOMS_CONTENEURS} | grep -qx nginx-proxy-manager",
            conteneurs=("nginx-proxy-manager",), images=("jc21/nginx-proxy-manager",),
        ),
        Voie(
            "vpn", "VPN seul",
            "Piloter le serveur et joindre votre réseau depuis n'importe où, sans "
            "rien publier. Pas de nom de domaine.",
            detection=f"{_NOMS_CONTENEURS} | grep -qx wg-easy",
            conteneurs=("wg-easy",), images=("wg-easy",),
        ),
    ),
    recommandee="vpn",
)

SPEC_BACKUP_PANGOLIN = SourceSauvegarde(
    id="pangolin", libelle="Pangolin (accès unifié)",
    archive=ArchiveSpec(conteneur="pangolin", chemins=".", base="/app/config", mode="arret"),
)

# Quitter l'ancienne voie : conteneurs qui empêchent l'autre de démarrer.
_CONTENEURS_PANGOLIN = ("pangolin", "gerbil", "traefik")
_CONTENEURS_MODULAIRE = ("nginx-proxy-manager", "wg-easy", "authelia")


def _motif(noms: tuple[str, ...]) -> str:
    return "|".join(noms)


def _etape_quitter(etape_id: str, voie: str, quitter: str, installee: str,
                   noms: tuple[str, ...], stacks: tuple[str, ...], conflit: str) -> Etape:
    """Arrêter — jamais supprimer — les conteneurs d'une voie incompatible.

    `quitter` nomme ce qui est arrêté (titre de l'étape) ; `installee` est la
    phrase d'ouverture. Les deux sont distincts parce qu'une même étape sert
    à deux anciennes voies : wg-easy seul (« VPN seul ») déclenche aussi
    `quitter_modulaire`, et lui dire « la voie NPM + VPN + Authelia est
    installée » serait faux (revue du 12/10/2026).

    `condition` : l'autre voie existe sur ce serveur (sinon « non concernée »).
    `check` : aucun de ses conteneurs ne tourne. Lectures sans sudo (groupe
    docker). Le `check` exige que `docker ps` RÉUSSISSE avant de conclure :
    sans le groupe docker, `! docker ps | grep` répondait 0 (« en place »)
    sans avoir rien lu. L'arrêt passe par `docker compose stop` sur chaque stack présente :
    données, configuration et conteneurs restent en place, `restart:
    unless-stopped` ne les relance pas, et revenir en arrière se fait en
    rechoisissant l'ancienne voie puis en relançant ses stacks depuis Dockge."""
    liste = " ".join(stacks)
    return Etape(
        etape_id=etape_id,
        titre=f"Quitter l'ancienne voie ({quitter})",
        voie=voie,
        section="Préparer la voie",
        sensible=True,
        consequence=(
            f"Les services de l'ancienne voie ({quitter}) s'arrêtent ; si vous êtes "
            "connecté à travers son tunnel, l'application perd sa connexion."
        ),
        retour=(
            "Rien n'est supprimé : rechoisissez l'ancienne voie, puis relancez ses "
            "stacks depuis Dockge (bouton Start)."
        ),
        essentiel=(
            "On **arrête** les conteneurs de l'ancienne voie, sans rien supprimer : "
            f"vous pourrez revenir en arrière. {installee} {conflit}\n\n"
            "**⚠️ Avant de lancer :** faites-le depuis le réseau local du "
            "serveur, pas à travers le VPN ou Pangolin — sinon la commande coupe "
            "la connexion qui l'exécute. Et vérifiez que votre **accès de "
            "secours** fonctionne (étape « Comprendre qui se connecte à quoi »)."
        ),
        explication=(
            "### Pourquoi ?\n\n"
            f"{conflit} Les deux voies ne peuvent donc pas tourner en même temps.\n\n"
            "### Ce que fait la commande\n\n"
            "Pour chaque stack de l'ancienne voie présente sur le serveur, "
            "`docker compose stop` arrête ses conteneurs. **Rien n'est "
            "supprimé** : les données, la configuration et les certificats "
            "restent dans leur dossier, et les conteneurs ne redémarrent pas tout "
            "seuls (leur politique `unless-stopped` respecte un arrêt "
            "volontaire).\n\n"
            "### Ne pas se couper l'accès\n\n"
            "Si vous pilotez le serveur **à travers** le tunnel de l'ancienne "
            "voie (WireGuard activé sur ce PC, ou client Pangolin), arrêter "
            "wg-easy ou Gerbil coupe ce tunnel, et avec lui la connexion SSH de "
            "l'application, au milieu de la commande. Lancez donc cette étape "
            "depuis le réseau local du serveur, ou par votre accès SSH de "
            "secours.\n\n"
            "### Revenir en arrière\n\n"
            "Rechoisissez l'ancienne voie (« Changer de voie »), puis relancez ses "
            "stacks depuis Dockge (bouton **Start**) après avoir arrêté celle-ci "
            "de la même façon."
        ),
        aide_echec=(
            "Un conteneur tourne encore ? Arrêtez-le depuis le **Tableau de "
            "bord** ou Dockge, puis relancez « Vérifier »."
        ),
        bilan=(
            f"Arrêté ({quitter}), données intactes. Vous pouvez installer la "
            "nouvelle voie."
        ),
        # Si `docker ps -a` échoue (compte hors du groupe docker), on ne sait
        # pas : l'étape reste CONCERNÉE plutôt que de se déclarer « non
        # concernée » sans avoir rien lu — même principe que le `check`.
        condition=(
            f"! noms=$({_NOMS_CONTENEURS.replace('docker ps', 'docker ps -a')}) || "
            f"printf '%s\\n' \"$noms\" | grep -Eqx '{_motif(noms)}'"
        ),
        check=(
            f"noms=$({_NOMS_CONTENEURS}) && "
            f"! printf '%s\\n' \"$noms\" | grep -Eqx '{_motif(noms)}'"
        ),
        commandes=(
            Commande(
                "sudo sh -c 'for s in " + liste + "; do f=__STACKS_DIR__/$s/compose.yaml; "
                "if [ -f \"$f\" ]; then docker compose -f \"$f\" stop; fi; done'",
                timeout=300,
                lisible=(
                    "# Pour chaque stack de l'ancienne voie…\n"
                    f"for s in {liste}; do\n"
                    "    f=__STACKS_DIR__/$s/compose.yaml\n"
                    "    # … si son compose existe, arrêter ses conteneurs.\n"
                    "    # (stop arrête sans rien supprimer : données et réglages restent.)\n"
                    '    if [ -f "$f" ]; then docker compose -f "$f" stop; fi\n'
                    "done"
                ),
                legende="Arrête les stacks de l'ancienne voie (rien n'est supprimé).",
            ),
        ),
    )


def _etapes_tronc_debut() -> tuple[Etape, ...]:
    return (
        # Garde : ce parcours s'appuie sur le parcours Docker (Docker, familles de
        # réseaux, Dockge). Une étape `check` seule est auto-vérifiée par le moteur
        # quand une étape qui la `requiert` démarre.
        Etape(
            etape_id="socle_docker",
            titre="Le parcours Docker doit être fait",
            type="manuelle",
            section="Avant de choisir",
            essentiel=(
                "On vérifie que le parcours « 2 - Débuter un serveur avec Docker » "
                "est fait : ce parcours-ci s'appuie sur Docker, Dockge et les "
                "réseaux par famille qu'il a installés. Rien n'est modifié."
            ),
            explication=(
                "### Pourquoi ?\n\n"
                "Le [reverse proxy](lexique:reverse-proxy) de ce parcours (NPM ou "
                "Pangolin) rejoint les **familles de réseaux** créées par le "
                "parcours Docker : c'est ainsi qu'il joint chaque application par "
                "son nom. Sans elles, rien de ce qui suit ne peut fonctionner.\n\n"
                "Le bouton « Vérifier » regarde seulement si ces réseaux existent. "
                "S'il échoue, faites d'abord le parcours [Débuter un serveur avec "
                "Docker](fiche:docker_apps)."
            ),
            check=commande_verifier_familles(),
        ),
        Etape(
            etape_id="decider_acces",
            titre="Comprendre qui se connecte à quoi",
            type="manuelle",
            section="Avant de choisir",
            essentiel=(
                "On fait le point avant de choisir. Un service s'atteint de trois "
                "façons : par **l'application** (l'administration, toujours), par un "
                "**VPN** (vos appareils, comme à la maison) ou par une "
                "**publication** (un nom de domaine, pour d'autres personnes). "
                "Quelle que soit la voie, gardez un **accès de secours** qui ne "
                "dépend d'aucun conteneur."
            ),
            explication=(
                "### Ce qui ne change jamais : l'administration\n\n"
                "Dockge, Uptime Kuma, Glances, l'administration de NPM ou de "
                "wg-easy n'écoutent que sur le serveur. **L'application** les ouvre "
                "par sa connexion SSH, quelle que soit la voie choisie. Rien à "
                "décider pour elles.\n\n"
                # Posé ICI, en tête du tronc commun (12/10/2026) : la voie
                # Pangolin arrive à « Quitter l'ancienne voie » dès le début,
                # bien avant le contrôle de la box qui portait seul ce conseil.
                "### Toujours garder un accès de secours\n\n"
                "Ne dépendez jamais d'un seul chemin pour joindre le serveur. "
                "Le VPN (wg-easy) et Pangolin sont des **conteneurs** : une mise à "
                "jour ratée, un plantage, un arrêt, et le tunnel disparaît. Si "
                "c'était votre seule porte, vous êtes dehors.\n\n"
                "Gardez donc toujours un accès qui ne dépend d'aucun conteneur : "
                "la connexion SSH directe (depuis le réseau local, ou par une "
                "redirection SSH sur la box si vous en avez créé une — **on n'y "
                "touche pas**, c'est votre cordon de survie), ou au minimum l'accès "
                "physique au serveur (écran et clavier). Avant toute étape qui "
                "arrête un tunnel, vérifiez que ce secours fonctionne.\n\n"
                "### Privé : vos appareils, comme à la maison\n\n"
                "Un [VPN](lexique:vpn) relie votre PC ou votre téléphone à votre "
                "réseau, où que vous soyez. Rien n'est visible sur Internet : seul "
                "le tunnel chiffré l'est. C'est la voie **VPN seul**, et une partie "
                "de la voie **NPM + VPN + Authelia** ; Pangolin propose la même "
                "chose avec ses propres clients.\n\n"
                "### Public : un nom, un certificat, et souvent une connexion\n\n"
                "Pour que **d'autres** atteignent un service (un cloud partagé, un "
                "site), il lui faut un nom de domaine et un certificat HTTPS : "
                "c'est le travail d'un [reverse proxy](lexique:reverse-proxy), "
                "Pangolin ou NPM. **Public ne veut pas dire ouvert à tous** : "
                "Pangolin (intégré) ou Authelia (devant NPM) exigent une connexion "
                "avant d'afficher le service.\n\n"
                "### Un serveur de fichiers reste privé\n\n"
                "Déposer des fichiers (SFTP) n'a pas besoin d'être joignable par "
                "tous : gardez-le sur le réseau local ou derrière le VPN, jamais "
                "redirigé tel quel sur la box. Ce qui peut être public, c'est un "
                "**site** dont les fichiers sont déposés par SFTP — l'étape « Servir "
                "un site statique » le fait, dans les voies qui publient.\n\n"
                "**Le piège à éviter :** une Homepage (Catalogue) liste des liens "
                "mais ne protège rien. La serrure reste le VPN, Pangolin ou "
                "Authelia."
            ),
            aller_plus_loin=(
                "Bloqué par un [CGNAT](lexique:cgnat) ? Aucune voie ne peut "
                "recevoir de connexion entrante. Un VPN maillé (Tailscale, "
                "Headscale) contourne le problème pour l'accès privé ; pour publier, "
                "il faut alors un serveur relais loué (Pangolin sur un petit VPS, "
                "par exemple) — hors de ce parcours."
            ),
        ),
        _etape_quitter(
            "quitter_pangolin", "vpn,modulaire", "Pangolin",
            "Pangolin est installé sur ce serveur.", _CONTENEURS_PANGOLIN,
            ("pangolin",),
            "Pangolin occupe les ports 80 et 443 (publication) et 51820/udp "
            "(tunnels), dont NPM et wg-easy ont besoin.",
        ),
        _etape_quitter(
            "quitter_modulaire", "pangolin", "NPM, wg-easy, Authelia",
            "Une voie précédente (« VPN seul » ou « NPM + VPN + Authelia ») a "
            "laissé NPM, wg-easy ou Authelia sur ce serveur.",
            _CONTENEURS_MODULAIRE, ("npm", "wg-easy", "authelia"),
            "NPM occupe les ports 80 et 443, wg-easy le 51820/udp : Pangolin a "
            "besoin des trois, et son installateur refuse de démarrer tant "
            "qu'Authelia ou wg-easy tournent.",
        ),
    )


def _tableau_connexions(lignes: tuple[tuple[str, str], ...]) -> str:
    """Le tableau « qui se connecte à quoi, et comment », commun aux trois bilans."""
    return (
        "| Qui, d'où | Comment |\n|---|---|\n"
        + "".join(f"| {qui} | {comment} |\n" for qui, comment in lignes)
    )


def _etapes_bilans() -> tuple[Etape, ...]:
    admin = (
        "Vous, sur ce PC, pour administrer (Dockge, Kuma, Glances…)",
        "**L'application** : Tableau de bord, clic droit → « Ouvrir dans le "
        "navigateur (Tunnel SSH) ». Partout, toujours.",
    )
    return (
        Etape(
            etape_id="bilan_vpn",
            titre="Bilan : qui se connecte à quoi",
            type="manuelle",
            voie="vpn",
            section="Bilan",
            essentiel=(
                "Votre serveur n'expose rien d'autre que le tunnel VPN. Vous le "
                "pilotez depuis n'importe où, VPN activé, comme à la maison ; "
                "personne d'autre n'y accède."
            ),
            explication=(
                "**Votre serveur n'expose rien d'autre que le tunnel VPN.**\n\n"
                + _tableau_connexions((
                    admin,
                    ("Vous, en déplacement, avec ce PC",
                     "Activez **WireGuard** sur le PC : l'application se connecte "
                     "comme à la maison, sans port SSH ouvert sur Internet."),
                    ("Votre téléphone, en déplacement",
                     "WireGuard activé : la box, les applications du Catalogue "
                     "ouvertes au réseau local. Les interfaces d'administration, "
                     "elles, restent sur le PC (application)."),
                    ("D'autres personnes",
                     "Personne. Pour partager un service, choisissez plus tard la "
                     "voie Pangolin ou NPM + VPN + Authelia."),
                ))
                + "\n**Ensuite :** gardez wg-easy à jour (page **Mises à jour**) "
                "et retirez de wg-easy un appareil perdu."
            ),
        ),
        Etape(
            etape_id="bilan_pangolin",
            titre="Bilan : qui se connecte à quoi",
            type="manuelle",
            voie="pangolin",
            section="Bilan",
            essentiel=(
                "Pangolin est la seule porte d'entrée de votre serveur : il publie vos "
                "services, demande une connexion avant de les montrer et ouvre les "
                "accès privés. L'administration, elle, passe toujours par "
                "l'application."
            ),
            explication=(
                "**Pangolin est la seule porte d'entrée de votre serveur.**\n\n"
                + _tableau_connexions((
                    admin,
                    ("Vous ou vos proches, pour un service publié",
                     "`https://<service>.<votre domaine>` : connexion Pangolin "
                     "d'abord, puis le service (si la ressource exige le SSO)."),
                    ("Votre téléphone, pour Glances ou Kuma",
                     "Publiez-les comme ressources **avec SSO** : jamais sans."),
                    ("Un accès privé à tout le réseau",
                     "Un **client Pangolin** sur l'appareil (fiche [Publier un "
                     "service avec Pangolin](fiche:usage_pangolin), « accès "
                     "privé »)."),
                ))
                + "\n**Ensuite :** gardez Pangolin, Gerbil et Traefik à jour "
                "ensemble (page **Mises à jour**) : s'ils tombent, tout tombe."
            ),
        ),
        Etape(
            etape_id="bilan_modulaire",
            titre="Bilan : qui se connecte à quoi",
            type="manuelle",
            voie="modulaire",
            section="Bilan",
            essentiel=(
                "Chaque outil a son rôle : NPM publie, WireGuard ouvre l'accès privé, "
                "Authelia protège. L'administration, elle, passe toujours par "
                "l'application."
            ),
            explication=(
                "**NPM publie, WireGuard ouvre l'accès privé, Authelia protège.**\n\n"
                + _tableau_connexions((
                    admin,
                    ("Vous, en déplacement, avec ce PC",
                     "Activez **WireGuard** : l'application se connecte comme à la "
                     "maison."),
                    ("Vous ou vos proches, pour un service publié",
                     "`https://<service>.<votre domaine>` par NPM ; si l'hôte est "
                     "protégé, le portail Authelia demande d'abord une connexion."),
                    ("Votre téléphone, pour Glances ou Kuma",
                     "Un hôte NPM **protégé** (Authelia ou liste d'accès) : jamais "
                     "sans."),
                ))
                + "\n**Ensuite :** NPM voit toutes les familles de réseaux : "
                "gardez-le à jour en priorité (page **Mises à jour**)."
            ),
        ),
    )


def _etapes_npm() -> tuple[Etape, ...]:
    """Voie modulaire : publier avec NPM (déplacé du parcours Docker)."""
    return (
            # ══ 8. Nginx Proxy Manager (reverse proxy optionnel) ═══════════════════════
            Etape(
                etape_id="npm",
                titre="Déployer Nginx Proxy Manager",
                voie="modulaire",
                section="NPM + VPN + Authelia : publier avec NPM",
                requiert=("socle_docker",),
                essentiel=(
                    "On installe [Nginx Proxy Manager](lexique:npm) (NPM), la porte "
                    "d'entrée web de votre serveur : il reçoit les visites et les "
                    "envoie vers la bonne application, chacune sous son nom "
                    "(`cloud.mondomaine.fr`…), avec un certificat HTTPS."
                ),
                explication=(
                    "### Pourquoi un reverse proxy ?\n\n"

                    "Jusqu'ici, vos interfaces n'écoutent que sur le serveur, et "
                    "l'application vous y emmène par SSH. C'est sûr, mais réservé à "
                    "vous, depuis ce PC : impossible d'envoyer un lien à quelqu'un.\n\n"

                    "Un [reverse proxy](lexique:reverse-proxy) se place devant vos "
                    "applications. Il reçoit toutes les visites web (ports 80 et 443) "
                    "et, selon le nom demandé, les envoie vers la bonne :\n\n"

                    "- `cloud.mondomaine.fr` → Nextcloud ;\n"
                    "- `status.mondomaine.fr` → la page publique d'Uptime Kuma.\n\n"

                    "Il obtient aussi les certificats HTTPS, une seule fois pour "
                    "toutes vos applications.\n\n"

                    "### Ce que montre son `compose.yaml`\n\n"

                    "Survolez ses lignes dans « Ce qui va se passer ». Deux points "
                    "comptent :\n\n"

                    "- **80 et 443 sont ouverts sur toutes les adresses** : c'est le "
                    "rôle de NPM. C'est ensuite votre **box** qui décide s'ils arrivent "
                    "jusqu'à Internet. Les deux `ufw allow` qui suivent ne font que "
                    "**documenter** l'intention : Docker passe au-dessus du pare-feu ;\n"
                    "- **81, son interface d'administration, n'écoute que sur le "
                    "serveur** ([adresse d'écoute](lexique:adresse-ecoute)), comme "
                    "Dockge.\n\n"

                    "NPM rejoint aussi **toutes** les familles de réseau : il peut "
                    "ainsi joindre chaque application par son nom. Dockge, lui, n'est "
                    "dans aucune : l'outil qui pilote tout le serveur ne se publie "
                    "pas.\n\n"

                    "NPM démarre avec des identifiants connus de tous : l'étape "
                    "suivante les remplace, ne la sautez pas.\n\n"
                    + bloc_ouvrir_par_l_appli("nginx-proxy-manager", 81, "Nginx Proxy Manager")
                ),
                aller_plus_loin=(
                    "### Le HTTPS avec NPM\n\n"

                    "NPM demande des certificats [Let's Encrypt](lexique:letsencrypt) "
                    "et les renouvelle seul. Il lui faut pour cela :\n\n"

                    "- un [nom de domaine](lexique:nom-de-domaine) ;\n"
                    "- un [DNS](lexique:dns) qui pointe vers votre box ;\n"
                    "- les ports 80 et 443 redirigés par la box vers le serveur.\n\n"

                    "Ces gestes sont détaillés dans les fiches [Rendre son serveur "
                    "accessible depuis Internet](fiche:usage_box) et [Publier un "
                    "service avec NPM](fiche:usage_npm).\n\n"

                    "### Une base de données intégrée\n\n"

                    "NPM range sa configuration dans une petite base SQLite, dans son "
                    "dossier `data` : aucune base de données à installer à côté."
                ),
                aide_echec=(
                    "Si Nginx Proxy Manager ne démarre pas :\n\n"

                    "- lisez ses journaux (page **Logs**, conteneur "
                    "`nginx-proxy-manager`) ;\n"
                    "- vérifiez qu'aucun autre programme n'utilise les ports 80, 81 ou "
                    "443 (Pangolin, par exemple : voyez l'étape « Quitter l'ancienne "
                    "voie »).\n\n"

                    "Au tout premier démarrage, NPM prépare sa base : laissez-lui "
                    "quelques secondes avant que l'interface réponde."
                ),
                bilan=(
                    "Nginx Proxy Manager tourne et a rejoint toutes les familles de "
                    "réseau : il peut déjà atteindre Uptime Kuma, Glances et SFTPGo "
                    "par leur nom. Il deviendra la porte d'entrée de vos applications "
                    "le jour où vous leur donnerez un nom de domaine."
                ),
                check=stack_en_marche("npm", "nginx-proxy-manager"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/npm",
                        legende="Crée le dossier dédié à la stack Nginx Proxy Manager.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/npm/compose.yaml", _COMPOSE_NPM, ecraser=False,
                        legende="Écrit la recette de Nginx Proxy Manager, sauf si elle existe déjà.",
                        annotations=(
                            ("- 80:80",
                             "Le web en HTTP, ouvert à tout le réseau : c'est le rôle de "
                             "NPM. Il sert aussi à obtenir les certificats."),
                            ("- 443:443",
                             "Le web en HTTPS, ouvert à tout le réseau. La box décide "
                             "s'il arrive jusqu'à Internet."),
                            ("- 127.0.0.1:81:81",
                             "L'interface d'administration de NPM : seulement sur le "
                             "serveur, l'application vous l'ouvre par SSH."),
                            ("- ./data:/data",
                             "La configuration de NPM (hôtes, comptes), dans le dossier "
                             "de la stack."),
                            ("- ./letsencrypt:/etc/letsencrypt",
                             "Les certificats HTTPS obtenus, gardés hors du conteneur."),
                        ),
                    ),
                    Commande(
                        "sudo docker compose -f __STACKS_DIR__/npm/compose.yaml up -d",
                        timeout=900,
                        legende="Télécharge l'image et démarre Nginx Proxy Manager.",
                    ),
                    Commande(
                        "sudo ufw allow 80/tcp comment 'NPM HTTP'",
                        legende="Déclare 80 dans ufw (hygiène) ; Docker le publie déjà, c'est la box qui décide de l'Internet.",
                    ),
                    Commande(
                        "sudo ufw allow 443/tcp comment 'NPM HTTPS'",
                        legende="Déclare 443 dans ufw (hygiène) ; même logique que le 80.",
                    ),
                ),
                verification=_verif_http(81),
            ),
            # ══ 8bis. Sécuriser NPM (manuelle, NON optionnelle) ═════════════
            Etape(
                etape_id="npm_securiser",
                voie="modulaire",
                titre="Remplacer les identifiants par défaut de NPM",
                type="manuelle",
                requiert=("npm",),
                essentiel=(
                    "On remplace tout de suite les identifiants de NPM : il démarre "
                    "avec un compte **connu de tous** (`admin@example.com` / "
                    "`changeme`), et NPM décide de l'accès à toutes vos futures "
                    "applications."
                ),
                explication=(
                    "### Pourquoi tout de suite ?\n\n"
                    "Dockge ou Uptime Kuma démarrent sans compte (la [fenêtre du "
                    "premier compte](lexique:premier-compte)). NPM, lui, en a déjà "
                    "un, dont les identifiants sont publiés dans sa documentation. "
                    "Son port 81 n'écoute que sur le serveur, ce qui ferme déjà la "
                    "porte au réseau ; changer ces identifiants est la seconde "
                    "serrure, celle qui tient si ce port est un jour ouvert par "
                    "erreur.\n\n"
                    "### Ce qu'il faut faire\n\n"
                    "1. ouvrez NPM avec le lien ci-dessous ;\n"
                    "2. connectez-vous avec `admin@example.com` / `changeme` ;\n"
                    "3. NPM vous demande aussitôt un nouveau nom et un nouveau mot "
                    "de passe — remplissez-les ;\n"
                    "4. cochez la case ci-dessous une fois fait.\n\n"
                    + bloc_ouvrir_par_l_appli("nginx-proxy-manager", 81, "Nginx Proxy Manager")
                ),
                aide_echec=(
                    "Si les identifiants par défaut ne fonctionnent plus, c'est "
                    "qu'ils ont déjà été changés — par vous, plus tôt, ou par "
                    "quelqu'un d'autre. Dans ce second cas, il n'y a pas de retour "
                    "en arrière simple : redéployez la stack NPM depuis Dockge "
                    "(supprimer puis relancer cette étape) pour repartir propre."
                ),
                bilan=(
                    "Les identifiants de NPM ne sont plus ceux, publics, de "
                    "l'installation par défaut."
                ),
            ),
            replace(
                _etape_declarer_backup(
                    "npm", "Nginx Proxy Manager", "declarer_backup_npm", "npm_securiser",
                    "Sa configuration (hôtes proxy, comptes) et les certificats HTTPS "
                    "obtenus — `/data` et `/etc/letsencrypt`.",
                ),
                voie="modulaire",
            ),

            # ══ 8ter. Le réseau interne (manuelle, concept) ════════════════════════════
            Etape(
                etape_id="reseau_interne",
                voie="modulaire",
                titre="Brancher vos applications derrière NPM",
                sous_titre="NPM voit déjà chaque famille",
                type="manuelle",
                optionnelle=True,
                requiert=("npm",),
                essentiel=(
                    "On voit comment placer une application derrière NPM : un « hôte "
                    "proxy », créé dans son interface, sans rien redéployer. Chaque "
                    "application a rejoint sa famille de réseau dès son installation, "
                    "et NPM les a toutes rejointes : il les voit déjà."
                ),
                explication=(
                    "### Deux façons de rendre une appli joignable\n\n"

                    "Glances, Uptime Kuma et SFTPGo publient leur port sur "
                    "`127.0.0.1` seulement : c'est par là que l'application vous y "
                    "emmène. **En plus**, chacune a rejoint sa "
                    "[famille de réseau](lexique:reseau-docker) — `supervision` pour "
                    "Glances, `fichiers` pour SFTPGo — que NPM a rejointe lui aussi "
                    "(Uptime Kuma, lui, est dans toutes). Les deux coexistent sans "
                    "conflit.\n\n"

                    "Conséquence concrète : pour mettre Glances ou Uptime Kuma "
                    "derrière NPM, **il n'y a rien à modifier ni à redéployer**. Ouvrez "
                    "NPM, créez un « hôte proxy » (fiche [Publier un service avec "
                    "NPM](fiche:usage_npm)) en visant le "
                    "[conteneur](lexique:conteneur) par son **nom** (`glances`, "
                    "`uptime-kuma`) et son **port interne** (61208, 3001). **Ce sont "
                    "des interfaces d'administration** : protégez chaque hôte proxy "
                    "par une **liste d'accès** NPM (identifiant et mot de passe), ou "
                    "ne le créez pas. Dockge, lui, ne se publie jamais : NPM ne le "
                    "voit pas.\n\n"
                    "**SFTPGo est à part** : son port 8080 porte aussi son "
                    "administration, on ne le publie pas. On publie son entrée "
                    "**drive** (port 8090), sans administration : voir la section "
                    "« Publier votre drive SFTPGo » plus bas.\n\n"

                    # Réécrit le 12/10/2026 : l'ancien conseil (« retirer le
                    # `ports:` une fois derrière NPM ») datait des ports publiés
                    # sur toutes les adresses. Sur 127.0.0.1, ce port n'ouvre rien
                    # et c'est lui que prend le tunnel SSH de l'application.
                    "### Pourquoi garder leur port sur `127.0.0.1`\n\n"

                    "Ce port n'ouvre **aucune porte** sur le réseau : seul le "
                    "serveur lui-même l'atteint. C'est par lui que l'application "
                    "vous ouvre l'interface (tunnel SSH), y compris le jour où NPM "
                    "tombe. Gardez-le donc, et ne le republiez jamais sur toutes les "
                    "adresses : NPM reste le seul chemin public, le tunnel SSH le "
                    "chemin d'administration. Les applications à plusieurs "
                    "conteneurs du **Catalogue de logiciels** (listmonk, Nextcloud…) "
                    "ne publient, elles, aucun port du tout : NPM les joint par leur "
                    "famille.\n\n"

                    "**La base de données reste toujours à l'écart.** Dans une stack à "
                    "plusieurs conteneurs (une application et sa base, comme listmonk "
                    "dans le catalogue), **seul le service applicatif** rejoint sa famille ; "
                    "la base reste sur le réseau interne de la stack, invisible pour NPM "
                    "comme pour le reste du serveur.\n\n"

                    "### Comment vérifier\n\n"

                    "`sudo docker network inspect fichiers` (ou le nom d'une autre "
                    "famille) liste les conteneurs membres du réseau : vous devez y "
                    "voir l'application, NPM et Uptime Kuma. Et `sudo docker ps` ne "
                    "doit afficher **aucun** `0.0.0.0:xxxx->` pour une interface "
                    "d'administration : seulement `127.0.0.1:xxxx->`."
                ),
                aller_plus_loin=(
                    "### Pourquoi Glances doit être ciblé par son nom\n\n"

                    "Glances est déjà dans la famille `supervision`, que NPM a "
                    "rejointe. Dans NPM, utilisez donc "
                    "**Forward Hostname** = `glances`, **Forward Port** = `61208` et "
                    "**Scheme** = `http`, exactement comme pour les autres "
                    "conteneurs. Évitez l'IP LAN du serveur : ce détour repasse par "
                    "le pare-feu de l'hôte et peut finir en 504 Gateway Timeout.\n\n"

                    "**Attention à l'exposition.** Glances n'a **aucune "
                    "authentification** — quiconque atteint son adresse voit "
                    "processeur, mémoire et liste des processus en cours. Une fois "
                    "derrière NPM avec un nom de domaine, il redevient joignable comme "
                    "n'importe quel autre hôte proxy : si ce domaine est public et que "
                    "la box redirige 443 vers le serveur, Glances y devient accessible "
                    "depuis Internet. Restreignez donc l'accès avec une liste d'accès "
                    "NPM, ou ne créez pas cet hôte proxy : l'application continue de "
                    "l'ouvrir par SSH."
                ),
                bilan=(
                    "Vous savez maintenant brancher NPM sur une application déjà "
                    "installée sans rien redéployer, pourquoi son port reste sur "
                    "`127.0.0.1`, et comment joindre Glances par son nom dans sa "
                    "famille `supervision`."
                ),
            ),
    )


def _etapes_pangolin() -> tuple[Etape, ...]:
    """Voie Pangolin (déplacée du parcours Docker ; quitte aussi le Catalogue)."""
    return (
            # ══ Voie Pangolin ═════════════════════════════════════════════════
            # Ces trois étapes forment la voie « pangolin », exclusive de la voie
            # modulaire. `pangolin` est une action `speciale` :
            # `installer_pangolin` (modules/installation.py) — dialogue
            # domaine/tableau de bord/e-mail, refus si Authelia ou wg-easy TOURNENT
            # ou si 80/443/51820/21820 sont pris (l'étape « Quitter l'ancienne
            # voie » les arrête avant), secret
            # généré, compose validé avant installation, source de sauvegarde
            # `config` déclarée automatiquement au succès. Pas de `check` : le
            # moteur l'ignore pour une étape `speciale`, et l'action fait son
            # propre contrôle d'état (GERE / INCONNU / ABSENT).
            Etape(
                etape_id="pangolin",
                titre="Déployer Pangolin",
                type="speciale",
                action_id="installer_pangolin",
                voie="pangolin",
                requiert=("socle_docker",),
                section="Voie Pangolin",
                essentiel=(
                    "On installe **Pangolin**, une porte d'entrée tout-en-un : il "
                    "publie vos services en HTTPS ([reverse "
                    "proxy](lexique:reverse-proxy)), demande une connexion avant de "
                    "les montrer ([SSO](lexique:sso)) et ouvre des accès privés "
                    "([WireGuard](lexique:wireguard)). Il remplace à lui seul le trio "
                    "NPM + VPN + Authelia."
                ),
                explication=(
                    "### Pour qui ?\n\n"
                    "Pour qui préfère une plateforme d'accès unifiée à "
                    "plusieurs outils assemblés. Pangolin fournit son tableau "
                    "de bord, son portail d'authentification, Traefik pour le "
                    "[HTTPS](lexique:certificat) et Gerbil pour les tunnels. "
                    "Comme NPM, Pangolin rejoint toutes les familles de réseaux : "
                    "Uptime Kuma, Glances, SFTPGo… restent joignables par leur nom. "
                    "Dockge, lui, n'est dans aucune famille et ne se publie pas.\n\n"
                    "### Ce que fait l'assistant\n\n"
                    "Un dialogue demande le **domaine racine**, le "
                    "**sous-domaine du tableau de bord** et l'**e-mail Let's "
                    "Encrypt**. L'assistant génère le secret serveur, les "
                    "configurations Pangolin et Traefik, valide le `compose` "
                    "puis l'installe. Les images Pangolin, Gerbil, Traefik et "
                    "le plugin Badger sont épinglées ensemble. Le dossier "
                    "`config` est déclaré dans vos **Sauvegardes** "
                    "automatiquement.\n\n"
                    "Il **refuse de démarrer** si Authelia ou wg-easy tourne "
                    "encore (l'étape « Quitter l'ancienne voie » les arrête juste "
                    "avant), ou si les ports 80/TCP, 443/TCP-UDP, 51820/UDP ou "
                    "21820/UDP sont occupés — c'est le garde-fou qui vous "
                    "empêche de faire tourner NPM et Pangolin en même temps. Les "
                    "réseaux par famille sont créés s'ils manquent. Aucun dossier "
                    "`pangolin` étranger n'est écrasé.\n\n"
                    "### Prérequis et contrepartie\n\n"
                    "Pangolin (édition Community, avec Gerbil) vise un serveur "
                    "**joignable depuis Internet** avec un "
                    "[nom de domaine](lexique:nom-de-domaine) dont le "
                    "[DNS](lexique:dns) pointe déjà vers lui — un générique "
                    "`*.__DOMAINE__` est le plus simple. C'est une solution plus "
                    "intégrée et plus gourmande (trois conteneurs, ~500 Mo, "
                    "mises à jour coordonnées) : si Pangolin tombe, le proxy, "
                    "l'authentification et les tunnels tombent avec lui. La "
                    "création du premier administrateur reste volontairement "
                    "faite dans le navigateur, avec le jeton affiché par "
                    "Pangolin (étape suivante).\n\n"
                    "### Depuis la maison : le piège de la box\n\n"
                    "Votre DNS public envoie `*.__DOMAINE__` vers l'IP "
                    "**publique** de la box. Depuis Internet, tout va bien. "
                    "Depuis votre propre réseau, la requête doit faire "
                    "demi-tour dans la box — le "
                    "[hairpinning](lexique:hairpinning) — et beaucoup de box "
                    "grand public en sont incapables : la page ne s'ouvre pas "
                    "chez vous alors qu'elle s'ouvre en 4G. Rien à changer "
                    "dans Pangolin : le certificat Let's Encrypt reste valable "
                    "quelle que soit l'adresse par laquelle on arrive, il suffit "
                    "que **vos appareils** résolvent vos noms vers l'IP locale "
                    "`__HOST_LAN__`.\n\n"
                    "- **Tout de suite, pour ce PC** : Tableau de bord → "
                    "**Accès local (hosts)**. Une fois Pangolin démarré, "
                    "**Détecter les domaines** (conteneur `traefik`) ajoute "
                    "le tableau de bord et chaque ressource publiée. "
                    "Faites-le **avant** l'étape suivante : l'initialisation "
                    "se fait dans le navigateur de ce PC.\n"
                    "- **Pour tous les appareils** (téléphones compris) : un "
                    "résolveur DNS local avec une réécriture `*.__DOMAINE__ "
                    "→ __HOST_LAN__` — AdGuard Home, dans le Catalogue de "
                    "logiciels, ou votre routeur s'il sait le faire. Pas à pas "
                    "dans la fiche [Rendre son serveur accessible depuis "
                    "Internet](fiche:usage_box), section « Joindre ses "
                    "services depuis chez soi ».\n\n"
                    "Si votre box gère le hairpinning, rien de tout cela n'est "
                    "nécessaire ; le DNS local reste alors un simple "
                    "raccourci (le trafic ne sort plus du tout de la maison)."
                ),
                aller_plus_loin=(
                    "Documentation officielle : "
                    "https://docs.pangolin.net/self-host/ . Tout ce que "
                    "Pangolin fait au quotidien (créer une ressource, la "
                    "mettre derrière l'authentification, monter un tunnel "
                    "d'accès distant) est détaillé dans la fiche [Publier un "
                    "service avec Pangolin](fiche:usage_pangolin)."
                ),
                aide_echec=(
                    "Le tableau de bord répond en 4G mais pas depuis la maison ? "
                    "Ce n'est pas l'installation : c'est la box (voir « Depuis "
                    "la maison » ci-dessus). "
                    "Sinon, vérifiez d'abord le [DNS](lexique:dns) du tableau de bord "
                    "et les ports annoncés. Consultez ensuite les journaux des "
                    "conteneurs `pangolin`, `gerbil` et `traefik` dans Dockge. "
                    "« Port occupé » ou « Authelia ou wg-easy tourne encore » : "
                    "une voie précédente est toujours en marche. Lancez l'étape "
                    "« Quitter l'ancienne voie » (elle arrête NPM, wg-easy et "
                    "Authelia sans rien supprimer), puis réessayez. Un NPM "
                    "**arrêté** ne gêne pas : seuls les ports comptent."
                ),
                bilan=(
                    "Pangolin, Gerbil et Traefik sont démarrés, et le dossier "
                    "`config` est déclaré dans vos sauvegardes. Passez à la "
                    "création du compte administrateur — l'assistant a affiché "
                    "l'adresse d'initialisation et le jeton temporaire dans sa "
                    "sortie."
                ),
            ),
            Etape(
                etape_id="pangolin_init",
                voie="pangolin",
                titre="Créer le compte administrateur de Pangolin",
                type="manuelle",
                requiert=("pangolin",),
                essentiel=(
                    "On crée tout de suite le compte administrateur de Pangolin, avec "
                    "le jeton temporaire affiché à l'installation. Tant qu'il "
                    "n'existe pas, le premier navigateur qui atteint la page "
                    "d'initialisation s'en crée un ([fenêtre du premier "
                    "compte](lexique:premier-compte))."
                ),
                explication=(
                    "### Ce qu'il faut faire\n\n"
                    "1. dans la sortie de l'étape précédente, repérez "
                    "l'adresse `https://votre-tableau-de-bord/auth/initial-setup` "
                    "et le **jeton temporaire** ;\n"
                    "2. ouvrez cette adresse dans un navigateur (le "
                    "[DNS](lexique:dns) du sous-domaine doit déjà pointer ici ; "
                    "depuis la maison, avec une box qui ne gère pas le "
                    "[hairpinning](lexique:hairpinning), passez d'abord par "
                    "**Accès local (hosts)** — voir l'étape précédente) ;\n"
                    "3. collez le jeton, choisissez l'e-mail et le mot de passe "
                    "de l'administrateur ;\n"
                    "4. cochez la case ci-dessous une fois fait.\n\n"
                    "Si le jeton n'apparaît pas dans la sortie, ouvrez les "
                    "journaux du conteneur `pangolin` dans Dockge : il y est "
                    "affiché entre deux lignes `=== SETUP TOKEN … ===`.\n\n"
                    "L'inscription libre est fermée ensuite : personne d'autre "
                    "ne crée de compte sans invitation."
                ),
                aide_echec=(
                    "La page d'initialisation ne s'ouvre pas : faites le test "
                    "depuis un téléphone en 4G. Si elle s'y ouvre, c'est la "
                    "box qui ne renvoie pas la requête vers le serveur "
                    "([hairpinning](lexique:hairpinning)) — **Accès local "
                    "(hosts)** règle ce PC en une minute. Si elle ne s'ouvre "
                    "nulle part : le [DNS](lexique:dns) du tableau de bord ne "
                    "pointe pas encore ici, ou le certificat n'est pas prêt "
                    "(laissez une minute à Traefik). « Jeton invalide » : il a expiré ou "
                    "l'administrateur existe déjà — dans ce cas, connectez-vous "
                    "simplement au tableau de bord."
                ),
                bilan=(
                    "Pangolin a un administrateur et l'initialisation est "
                    "close. Vous pouvez publier vos premières ressources."
                ),
            ),
            Etape(
                etape_id="pangolin_brancher",
                voie="pangolin",
                titre="Brancher vos applications derrière Pangolin",
                type="manuelle",
                optionnelle=True,
                requiert=("pangolin",),
                essentiel=(
                    "On publie une première application avec Pangolin : une "
                    "**ressource** relie un nom de domaine à un "
                    "[conteneur](lexique:conteneur). Le bloc ci-dessous en crée une "
                    "pour Glances, derrière la connexion Pangolin ; survolez ses "
                    "lignes, puis reproduisez-le pour vos autres services."
                ),
                explication=(
                    "### Le comment\n\n"
                    "1. **Créez un nœud de type Locale.** Menu **Réseau → "
                    "Nœuds** du tableau de bord Pangolin : sans nœud, Pangolin "
                    "refuse toute ressource avec l'erreur « Target site is "
                    "required ». Choisissez **Locale** (« Ressources locales "
                    "seulement. Pas de tunneling. »), **pas** le « Site Newt » "
                    "proposé par défaut : vos applications tournent sur ce même "
                    "serveur, Traefik les joint directement par leur famille "
                    "de réseau. Un Newt installé ici devrait, lui, rejoindre "
                    "Pangolin par son adresse publique — un aller-retour par la "
                    "box qui échoue sur toutes celles qui ne gèrent pas le "
                    "[hairpinning](lexique:hairpinning). Notez l'identifiant "
                    "affiché (un nom du genre `ample-chinese-hamster`) — c'est "
                    "la valeur `site:` du bloc ci-dessous.\n"
                    "2. **DNS.** `glances.votre-domaine` doit pointer vers ce "
                    "serveur (l'enregistrement générique `*` suffit).\n"
                    "3. **Adaptez le bloc.** Le domaine y est déjà "
                    "`__DOMAINE__` (repris de l'écran de connexion, sinon "
                    "`exemple.fr` à corriger) ; ajustez aussi "
                    "`votre-identifiant-de-noeud` avec l'identifiant noté à "
                    "l'étape 1.\n"
                    "4. **Collez.** Tableau de bord Pangolin → **Manage → "
                    "Configs → Blueprints**, collez, **Apply**. (Ou créez la "
                    "ressource à la main : **Resources → Add Resource**, "
                    "cible `glances` port `61208`, en choisissant ce même nœud "
                    "comme « Site ».)\n"
                    "5. **Vérifiez.** `https://glances.votre-domaine` demande "
                    "une connexion Pangolin, puis affiche Glances — c'est ce "
                    "qu'ajoute `sso-enabled: true`. Sans lui, n'importe qui "
                    "verrait l'état de votre serveur.\n\n"
                    "Le bloc contient aussi, en commentaire, les mêmes "
                    "schémas pour Uptime Kuma et SFTPGo : à décommenter et "
                    "adapter une fois ces applications installées (pour "
                    "SFTPGo, faites d'abord l'étape « Préparer le drive "
                    "SFTPGo » plus bas). Gardez "
                    "toujours le **nom du conteneur** comme hostname : l'IP LAN "
                    "ferait sortir le trafic du réseau Docker et peut être "
                    "bloquée par le pare-feu de l'hôte.\n\n"
                    "**Dockge ne se publie pas** : il pilote tout le serveur et "
                    "n'est dans aucune famille de réseau, Pangolin ne le voit "
                    "donc pas. Il s'ouvre par l'application.\n\n"
                    "Tout est détaillé — authentification, rôles, invitations, "
                    "tunnels d'accès distant — dans la fiche [Publier un "
                    "service avec Pangolin](fiche:usage_pangolin).\n\n"
                    "**Chaque nouvelle ressource est un nouveau nom** : si "
                    "vous passez par le fichier `hosts` (voir l'étape de "
                    "déploiement), relancez **Accès local (hosts) → Détecter "
                    "les domaines** pour l'y ajouter. Un résolveur DNS local "
                    "avec un joker `*.__DOMAINE__` n'a pas ce souci."
                ),
                aide_echec=(
                    "`https://glances.votre-domaine` marche en 4G mais pas "
                    "depuis la maison : c'est la box, pas Pangolin — voir "
                    "« Depuis la maison » à l'étape de déploiement. Erreur "
                    "502, 504 ou « Gateway Timeout » : l'hôte, le port ou le "
                    "réseau de la cible est faux ; `sudo docker network "
                    "inspect supervision` doit lister `gerbil` et `glances`."
                ),
                aller_plus_loin=(
                    "La syntaxe d'un blueprint peut évoluer d'une version de "
                    "Pangolin à l'autre ; la référence fait foi : "
                    "https://docs.pangolin.net/manage/blueprints ."
                ),
                blocs=(
                    BlocAColler(
                        titre="blueprint-glances.yml",
                        destination="Pangolin > Manage > Configs > Blueprints > Paste blueprint",
                        langage="yaml",
                        contenu=BLUEPRINT_EXEMPLE,
                        annotations=_ANNOTATIONS_BLUEPRINT,
                        explication=(
                            "Publie `glances.__DOMAINE__` vers le conteneur "
                            "`glances:61208` de la famille `supervision`, "
                            "derrière la connexion Pangolin. Les variantes "
                            "commentées montrent Uptime Kuma et SFTPGo — ce "
                            "dernier dans ses deux régimes d'authentification, "
                            "pour comparer."
                        ),
                    ),
                ),
                bilan=(
                    "Pangolin a une première ressource d'exemple. Reproduisez "
                    "le schéma pour vos autres services, et gardez la fiche "
                    "[Publier un service avec Pangolin](fiche:usage_pangolin) "
                    "sous la main."
                ),
            ),
    )


def _etapes_wireguard() -> tuple[Etape, ...]:
    """Étapes WireGuard (`parcours/_wireguard.py`), écrites une fois et
    partagées par les voies « vpn » et « modulaire ». Le contrôle de la box
    (`refermer_ports`) vaut pour toutes les voies : tronc commun. Le bilan
    WireGuard est remplacé par un bilan par voie."""
    etapes = []
    for etape in _get_parcours_wireguard().etapes:
        if etape.etape_id in ("choisir_exposition", "bilan", "refermer_ports"):
            continue
        section = "Le VPN" if etape.etape_id == "comprendre_vpn" else etape.section
        etapes.append(replace(etape, voie="vpn,modulaire", section=section))
    return tuple(etapes)


def _etape_controle_box() -> Etape:
    box = next(e for e in _get_parcours_wireguard().etapes if e.etape_id == "refermer_ports")
    return replace(box, requiert=(), optionnelle=False, section="Vérifier")


def _etapes_authelia() -> tuple[Etape, ...]:
    return (
            Etape(
                etape_id="authelia",
                titre="Installer et valider Authelia",
                sous_titre="Un seul écran de connexion devant plusieurs services",
                type="speciale",
                action_id="installer_authelia",
                section="NPM + VPN + Authelia : protéger avec Authelia",
                voie="modulaire",
                optionnelle=True,
                requiert=("npm_securiser",),
                essentiel=(
                    "On installe Authelia, un écran de connexion unique placé devant "
                    "les services que vous choisissez : on s'identifie une fois, puis "
                    "on passe partout. **Prérequis** : le portail et ces services "
                    "doivent déjà fonctionner en HTTPS, avec un vrai certificat."
                ),
                explication=(
                    "### Pourquoi Authelia ?\n\n"
                    "Publier un service avec NPM le rend joignable par tout Internet. "
                    "Authelia, un portail [SSO](lexique:sso), demande une connexion "
                    "**avant** de laisser passer : un visiteur inconnu ne voit que "
                    "l'écran de connexion. Il devient utile dès qu'on a plusieurs "
                    "services ou plusieurs personnes ; pour un seul service "
                    "personnel, il est souvent plus lourd qu'utile.\n\n"
                    "### Pourquoi le HTTPS d'abord ?\n\n"
                    "Authelia garde votre connexion dans un cookie qui ne voyage "
                    "qu'en HTTPS. Sans certificat valide, le navigateur le refuse, et "
                    "vous revenez sans fin à l'écran de connexion. Commencez donc par "
                    "les fiches [box](fiche:usage_box) et [NPM](fiche:usage_npm).\n\n"
                    "### Ce que fait l'installation\n\n"
                    "L'application vous demande le domaine et le premier compte, "
                    "génère trois secrets distincts, vérifie la configuration avant "
                    "de l'installer, puis attend qu'Authelia se déclare en bonne "
                    "santé. Un dossier `authelia` qui n'a pas été créé par "
                    "l'application n'est jamais écrasé. Les réglages dont NPM a "
                    "besoin sont rangés dans son dossier de données."
                ),
                aller_plus_loin=(
                    "Authelia est retenu plutôt qu'une plateforme d'identité plus "
                    "lourde car il reste configurable par fichiers. Documentation : "
                    "https://www.authelia.com/ ; consultez notamment l'intégration "
                    "Nginx Proxy Manager."
                ),
                aide_echec=(
                    "Si le portail reboucle après le mot de passe, contrôlez d'abord "
                    "le HTTPS, le certificat reconnu, *Force SSL* sur le portail et "
                    "le service, puis l'URL publique déclarée dans Authelia."
                ),
                bilan=(
                    "Authelia est validé et sain ; son dossier est déclaré dans la "
                    "couverture des sauvegardes. Il reste à le raccorder dans NPM."
                ),
                check=(
                    "test -f __STACKS_DIR__/authelia/.oppela-authelia-v1 && "
                    "test -f __STACKS_DIR__/authelia/config/configuration.yml && "
                    "test -f __STACKS_DIR__/authelia/config/users_database.yml && "
                    "test \"$(docker inspect -f '{{.State.Health.Status}}' authelia "
                    "2>/dev/null)\" = healthy && docker exec authelia authelia config "
                    "validate --config /config/configuration.yml >/dev/null 2>&1"
                ),
            ),
            Etape(
                etape_id="authelia_npm",
                titre="Publier le portail et choisir les services protégés",
                sous_titre="Deux réglages dans NPM",
                type="manuelle",
                section="NPM + VPN + Authelia : protéger avec Authelia",
                voie="modulaire",
                optionnelle=True,
                essentiel=(
                    "On raccorde Authelia dans NPM, en deux réglages : publier son "
                    "écran de connexion, puis le placer devant chaque service à "
                    "protéger. Deux blocs prêts à coller font l'essentiel."
                ),
                explication=(
                    "### Pourquoi deux réglages ?\n\n"
                    "Authelia a besoin de sa propre adresse publique, où les visiteurs "
                    "s'identifient. Chaque service protégé, lui, doit ensuite demander "
                    "à Authelia « cette personne est-elle connectée ? » avant de "
                    "répondre : c'est le rôle du second bloc.\n\n"
                    "**1 — Portail Authelia.** Dans NPM, créez un Proxy Host pour "
                    "`auth.votre-domaine.fr` vers `http://authelia:9091`. Demandez un "
                    "certificat Let's Encrypt, activez *Force SSL* et *HTTP/2*, puis "
                    "collez le premier bloc dans l'onglet Advanced.\n\n"
                    "**2 — Application protégée.** Collez le second bloc dans l'onglet "
                    "Advanced de l'hôte choisi. Cet hôte doit lui aussi avoir un "
                    "certificat valide et *Force SSL*, sinon le cookie commun est "
                    "rejeté. Commencez par un service non critique : la contrepartie "
                    "d'un SSO mal raccordé est de pouvoir bloquer l'accès légitime en "
                    "même temps que l'accès anonyme."
                ),
                blocs=(
                    BlocAColler(
                        titre="Advanced — portail Authelia",
                        destination="NPM > Proxy Host du portail > Advanced",
                        langage="nginx",
                        contenu=NPM_PORTAIL_ADVANCED,
                    ),
                    BlocAColler(
                        titre="Advanced — application protégée",
                        destination="NPM > Proxy Host du service > Advanced",
                        langage="nginx",
                        contenu=NPM_APPLICATION_PROTEGEE,
                    ),
                ),
                bilan=(
                    "Le portail et un premier service sont raccordés dans NPM ; "
                    "vérifiez maintenant le comportement d'un visiteur anonyme."
                ),
            ),
            Etape(
                etape_id="authelia_test",
                titre="Vérifier que la protection ne laisse rien passer",
                sous_titre="Un accès anonyme doit être envoyé vers Authelia",
                type="speciale",
                action_id="verifier_protection_authelia",
                section="NPM + VPN + Authelia : protéger avec Authelia",
                voie="modulaire",
                optionnelle=True,
                requiert=("authelia", "authelia_npm"),
                essentiel=(
                    "On vérifie que la porte est bien fermée : l'application visite un "
                    "service protégé comme un inconnu, sans être connectée. Elle doit "
                    "être renvoyée vers l'écran de connexion d'Authelia ; si la page "
                    "s'affiche directement, la protection ne marche pas."
                ),
                explication=(
                    "Indiquez l'adresse HTTPS complète du service raccordé à l'étape "
                    "précédente. Le contrôle part sans session et refuse un code 200 "
                    "direct, qui prouverait que la page reste publique malgré le bloc "
                    "Advanced. Une redirection cohérente vers le portail valide le "
                    "chemin anonyme.\n\n"
                    "Ce test ne remplace pas une connexion réelle dans le navigateur : "
                    "il vérifie le verrou fermé, pas l'accès autorisé. Son coût est une "
                    "requête publique en lecture seule ; aucun réglage n'est modifié."
                ),
                aide_echec=(
                    "Vérifiez le DNS, les deux certificats, puis le bloc Advanced de "
                    "l'hôte. Une Custom Location NPM non protégée peut contourner la "
                    "règle générale."
                ),
                bilan=(
                    "Le chemin anonyme est fermé. Connectez-vous maintenant dans un "
                    "navigateur pour confirmer le chemin autorisé avec votre compte."
                ),
            ),
    )


# ── Drive SFTPGo (15/11/2026) ────────────────────────────────────────────────
# But : que les proches atteignent le drive de l'extérieur sans que
# l'administration de SFTPGo (/web/admin) ni son API (/api/v2) le soient.
# SFTPGo reçoit une deuxième entrée HTTP sans administration ni API (réglages
# et contrôles écrits une seule fois dans `parcours/docker_apps.py`) ; le
# reverse proxy ne vise QUE celle-là. Une première étape commune aux deux voies
# met à niveau une installation antérieure (le compose n'étant jamais réécrit)
# et vérifie ; la publication proprement dite est un geste dans NPM ou dans
# Pangolin, une étape par voie (même découpage que le site statique).
_SECTION_DRIVE = "Publier votre drive SFTPGo"


def _etapes_drive_sftpgo() -> tuple[Etape, ...]:
    return (
            Etape(
                etape_id="sftpgo_drive",
                voie="pangolin,modulaire",
                titre="Préparer le drive SFTPGo",
                sous_titre="Une entrée sans administration, la seule à publier",
                optionnelle=True,
                requiert=("socle_docker",),
                section=_SECTION_DRIVE,
                # Sans SFTPGo installé par le parcours Docker, rien à préparer.
                condition="test -f __STACKS_DIR__/sftpgo/compose.yaml",
                essentiel=(
                    "On sépare, dans SFTPGo, le **drive** (l'espace où vos proches "
                    "déposent et reprennent leurs fichiers) de son "
                    "**administration**. Le drive reçoit sa propre entrée, sans "
                    "administration ni accès de programme : c'est la seule que "
                    "l'on publiera. L'administration reste sur le serveur, "
                    "ouverte par l'application."
                ),
                explication=(
                    "### Pourquoi deux entrées\n\n"
                    "L'interface de SFTPGo que l'application ouvre (port 8082) "
                    "réunit trois choses : l'espace des utilisateurs, "
                    "l'**administration** (créer des comptes, changer les quotas, "
                    "lire tous les dossiers) et une **API** (la même chose, pour "
                    "des programmes). La publier telle quelle exposerait "
                    "l'administration à tout Internet, protégée par un seul mot de "
                    "passe.\n\n"
                    "SFTPGo sait ouvrir une **deuxième entrée** qui ne sert que "
                    "l'espace des utilisateurs : `/web/admin` et l'API n'y "
                    "existent pas, elles répondent « page introuvable ». C'est "
                    "elle, port **8090** dans le conteneur, que NPM ou Pangolin "
                    "viseront. Elle n'est ouverte sur **aucune adresse** du "
                    "serveur : seul votre reverse proxy l'atteint, par la famille "
                    "de réseau `fichiers`.\n\n"
                    "### Ce que fait cette étape\n\n"
                    "Si SFTPGo a été installé avant cette séparation, son "
                    "`compose.yaml` ne la contient pas encore : l'étape y ajoute "
                    "le bloc `environment:` (une copie de l'original est gardée à "
                    "côté, `compose.yaml.avant-drive`), puis redémarre SFTPGo. "
                    "Installé depuis, il l'a déjà : l'étape ne change rien et "
                    "vérifie seulement.\n\n"
                    "La vérification passe par le même chemin que le reverse "
                    "proxy : l'espace des utilisateurs doit répondre sur le port "
                    "8090, et l'administration comme l'API doivent y être "
                    "**absentes**. Elle contrôle aussi que l'administration "
                    "n'écoute toujours que sur le serveur."
                ),
                aller_plus_loin=(
                    "### Les comptes à donner\n\n"
                    "Créez dans l'administration de SFTPGo un **utilisateur** par "
                    "personne, avec son quota : c'est avec ce compte qu'elle se "
                    "connecte au drive. Jamais le compte administrateur : il "
                    "n'ouvre rien sur cette entrée, et c'est voulu.\n\n"
                    "### Une limite à connaître\n\n"
                    "Le port 8080 (administration) reste joignable par les "
                    "**conteneurs** de la famille `fichiers` (un réseau Docker ne "
                    "trie pas par port). Ce qui compte : aucune adresse publique "
                    "n'y mène. N'ajoutez donc jamais d'hôte proxy ou de ressource "
                    "vers `sftpgo` port `8080`.\n\n"
                    + bloc_ouvrir_par_l_appli("sftpgo", 8082, "l'administration de SFTPGo")
                ),
                aide_echec=(
                    "« Compose de SFTPGo modifié » ? Le `compose.yaml` de SFTPGo a "
                    "été changé à la main et l'application refuse de deviner. "
                    "Ajoutez vous-même, sous `restart: unless-stopped` de "
                    "`__STACKS_DIR__/sftpgo/compose.yaml`, le bloc `environment:` "
                    "montré dans l'étape SFTPGo du parcours [Débuter un serveur "
                    "avec Docker](fiche:docker_apps), puis redéployez (Dockge, "
                    "**Deploy**) et relancez la vérification.\n\n"
                    "La vérification échoue alors que SFTPGo tourne ? Le "
                    "conteneur met parfois plus de 15 secondes à redémarrer : "
                    "relancez **Vérifier**. Toujours rouge : un `ports:` publie "
                    "peut-être le 8090, ou le 8082 sur une autre adresse que "
                    "`127.0.0.1` ; gardez sous `ports:` la seule ligne "
                    "`- 127.0.0.1:8082:8080`."
                ),
                bilan=(
                    "SFTPGo a son entrée drive, sans administration ni API, "
                    "joignable seulement par votre reverse proxy. Il reste à la "
                    "publier : étape suivante pour NPM ou pour Pangolin, selon "
                    "votre voie."
                ),
                check=CHECK_SFTPGO_DRIVE,
                commandes=(
                    Commande(
                        "sudo sh -c " + shlex.quote(SCRIPT_SFTPGO_DRIVE),
                        lisible=LISIBLE_SFTPGO_DRIVE,
                        legende=(
                            "Ajoute l'entrée drive au compose de SFTPGo s'il ne l'a pas "
                            "encore (copie de l'original gardée à côté) ; ne change rien "
                            "sinon."
                        ),
                    ),
                    Commande(
                        "sudo docker compose -f __STACKS_DIR__/sftpgo/compose.yaml up -d",
                        timeout=600,
                        legende="Redémarre SFTPGo avec ses deux entrées (rien ne bouge s'il les a déjà).",
                    ),
                ),
                verification=VERIF_SFTPGO_DRIVE,
            ),
            Etape(
                etape_id="sftpgo_publier_npm",
                titre="Publier le drive avec NPM",
                sous_titre="Un hôte proxy vers sftpgo, port 8090",
                type="manuelle",
                optionnelle=True,
                voie="modulaire",
                section=_SECTION_DRIVE,
                essentiel=(
                    "On publie le drive avec NPM : un hôte proxy qui envoie votre "
                    "nom de domaine vers le conteneur **`sftpgo`**, port **8090** "
                    "(l'entrée drive), avec un certificat. Jamais le port 8080 : "
                    "c'est celui de l'administration."
                ),
                explication=(
                    "**Avant :** l'étape « Préparer le drive SFTPGo » au vert, un "
                    "nom de domaine qui pointe vers votre IP publique et les ports "
                    "80 et 443 redirigés vers le serveur ([fiche Accès depuis "
                    "Internet](fiche:usage_box)).\n\n"
                    "**Dans NPM** (voir la [fiche NPM](fiche:usage_npm)) : "
                    "*Hosts* → *Proxy Hosts* → *Add Proxy Host*.\n\n"
                    "1. **Domain Names** : `drive.votre-domaine.fr` ;\n"
                    "2. **Scheme** `http`, **Forward Hostname** `sftpgo`, "
                    "**Forward Port** `8090` ;\n"
                    "3. **Block Common Exploits** : coché ;\n"
                    "4. onglet **SSL** : un certificat Let's Encrypt, avec *Force SSL* "
                    "et *HTTP/2*.\n\n"
                    "Le nom du conteneur marche parce que NPM et SFTPGo partagent la "
                    "famille de réseau `fichiers`. **Pas de liste d'accès NPM ici** : "
                    "le drive a son propre écran de connexion, un compte par "
                    "personne. Vous pouvez ajouter Authelia devant (section « NPM + "
                    "VPN + Authelia » plus haut), mais les liens de partage de "
                    "SFTPGo demanderaient alors un compte Authelia à ceux qui les "
                    "reçoivent."
                ),
                aide_echec=(
                    "« 502 Bad Gateway » : SFTPGo ne tourne pas, ou l'étape "
                    "« Préparer le drive SFTPGo » n'est pas au vert (pas d'entrée "
                    "8090). Un gros envoi échoue (erreur 413) : NPM limite la "
                    "taille d'une requête ; dans l'onglet *Advanced* de l'hôte, "
                    "ajoutez `client_max_body_size 0;`. « Certificat refusé » : le "
                    "domaine ne pointe pas encore vers vous, ou le port 80 n'est pas "
                    "redirigé."
                ),
                bilan=(
                    "Le drive est publié par NPM. Ouvrez "
                    "`https://drive.votre-domaine.fr` : l'écran de connexion des "
                    "utilisateurs s'affiche. Ajoutez `/web/admin` à l'adresse : la "
                    "page doit être **introuvable**, c'est la preuve que "
                    "l'administration n'est pas publiée."
                ),
            ),
            Etape(
                etape_id="sftpgo_publier_pangolin",
                titre="Publier le drive avec Pangolin",
                sous_titre="Une ressource HTTP vers sftpgo, port 8090",
                type="manuelle",
                optionnelle=True,
                voie="pangolin",
                section=_SECTION_DRIVE,
                essentiel=(
                    "On publie le drive avec Pangolin : une ressource qui envoie "
                    "votre nom de domaine vers le conteneur **`sftpgo`**, port "
                    "**8090** (l'entrée drive). Jamais le port 8080 : c'est celui "
                    "de l'administration."
                ),
                explication=(
                    "**Avant :** l'étape « Préparer le drive SFTPGo » au vert, un "
                    "nœud « Locale » dans Pangolin (menu *Réseau* → *Nœuds*) et le "
                    "domaine racine donné à Pangolin à son installation. Voir la "
                    "[fiche Pangolin](fiche:usage_pangolin).\n\n"
                    "**Le plus simple :** *Gérer* → *Configs* → *Ajouter une "
                    "Config*, puis collez le bloc ci-dessous après avoir remplacé "
                    "`votre-identifiant-de-noeud` par l'identifiant de votre nœud. "
                    "Rien ne s'applique tout seul, et supprimer la ressource défait "
                    "tout.\n\n"
                    "**Deux serrures ou une ?** Avec `sso-enabled: true` (le "
                    "réglage proposé), chacun se connecte d'abord à Pangolin, puis "
                    "au drive : invitez vos proches dans Pangolin. Avec `false`, "
                    "seul l'écran de connexion de SFTPGo protège le drive, et les "
                    "liens de partage de SFTPGo s'ouvrent sans compte Pangolin. "
                    "Dans les deux cas, l'administration n'est pas joignable."
                ),
                blocs=(
                    BlocAColler(
                        titre="Ressource Pangolin — drive SFTPGo",
                        destination="Pangolin > Gérer > Configs > Ajouter une Config",
                        langage="yaml",
                        contenu=_BLUEPRINT_DRIVE_SFTPGO,
                        annotations=_ANNOTATIONS_BLUEPRINT,
                        explication=(
                            "Publie l'entrée drive de SFTPGo (sftpgo:8090) sur "
                            "drive.<votre domaine>, derrière la connexion Pangolin."
                        ),
                    ),
                ),
                aide_echec=(
                    "« Target site is required » : le champ `site` est resté à "
                    "`votre-identifiant-de-noeud`. « 502 » : SFTPGo ne tourne pas, "
                    "ou l'étape « Préparer le drive SFTPGo » n'est pas au vert "
                    "(pas d'entrée 8090)."
                ),
                bilan=(
                    "Le drive est publié par Pangolin. Ouvrez `https://drive.<votre "
                    "domaine>` : après la connexion Pangolin, l'écran de connexion "
                    "des utilisateurs s'affiche. Ajoutez `/web/admin` à l'adresse : "
                    "la page doit être **introuvable**, c'est la preuve que "
                    "l'administration n'est pas publiée."
                ),
            ),
    )


def _etapes_site_statique() -> tuple[Etape, ...]:
    return (
            Etape(
                etape_id="site_statique",
                voie="pangolin,modulaire",
                titre="Servir un site statique déposé par SFTP (optionnel)",
                sous_titre="Un conteneur Nginx qui lit le dossier « www » du serveur SFTP",
                optionnelle=True,
                # La famille de réseau « web » vient du parcours Docker : la garde
                # `socle_docker` la vérifie, plus besoin de la recréer ici.
                requiert=("socle_docker",),
                section="Publier un site statique (déposé par SFTP)",
                essentiel=(
                    "On ajoute un petit serveur web, **Nginx**, qui affiche le site "
                    "rangé dans le sous-dossier `www` de votre serveur SFTP : ce que "
                    "vous y déposez est en ligne aussitôt. Un serveur SFTP "
                    "**stocke** des fichiers ; Nginx les **sert** aux visiteurs."
                ),
                explication=(
                    "**Prérequis :** le serveur SFTP du **Catalogue de logiciels** "
                    "(étape « Installer un serveur SFTP »), et Docker. Les fichiers du "
                    "site vivent dans `__SFTP_DATA_DIR__/www`, donc dans le dossier de "
                    "données que vous avez choisi pour le SFTP — et déjà couvert par "
                    "sa sauvegarde : ce conteneur-ci n'a **rien à sauvegarder**.\n\n"
                    "**Pourquoi un sous-dossier `www` ?** Publier la racine du dépôt "
                    "exposerait tout ce qui s'y trouve, y compris des fichiers déposés "
                    "pour un autre usage. Seul `www` est lu par Nginx.\n\n"
                    "**Pourquoi en lecture seule ?** Si le site est un jour attaqué, "
                    "Nginx n'a aucun moyen de modifier vos fichiers.\n\n"
                    "**Ce que ça ne fait pas — la contrepartie :** un site **statique** "
                    "seulement (HTML, CSS, JavaScript, images). Pas de PHP, pas de base "
                    "de données : pour cela, l'application WordPress du catalogue. Et "
                    "un conteneur de plus à tenir à jour.\n\n"
                    "**Avec SFTPGo plutôt que le SFTP du catalogue :** remplacez, dans "
                    "le `compose.yaml` ci-dessous, le dossier monté par le dossier "
                    "personnel de l'utilisateur SFTPGo (un sous-dossier dédié, jamais "
                    "toute la racine).\n\n"
                    "Un `index.html` de test est posé s'il n'y en a pas déjà : "
                    "remplacez-le par votre site, avec la page **Stockage** (onglet FTP / SFTP) de cette "
                    "appli (SFTP, dossier `/upload/www`)."
                ),
                aller_plus_loin=(
                    "Nginx Alpine n'a pas de configuration à écrire pour un site "
                    "statique : il sert `/usr/share/nginx/html` tel quel. Pour des "
                    "règles de réécriture ou une page d'erreur personnalisée, montez "
                    "votre propre fichier de configuration dans le compose. L'image "
                    "est suivie sur la série stable `1.30` ; les correctifs de sécurité "
                    "arrivent par mise à jour de la stack depuis Dockge."
                ),
                aide_echec=(
                    "Erreur 403 ? Les fichiers déposés ne sont pas lisibles par tous : "
                    "vérifiez leurs droits. Erreur 404 ? Le site doit être dans "
                    "`www`, pas dans `upload` directement. Le conteneur ne démarre pas "
                    "parce que le réseau `web` manque ? Les familles de réseaux sont "
                    "créées par le parcours [Débuter un serveur avec "
                    "Docker](fiche:docker_apps) : vérifiez l'étape « Le parcours "
                    "Docker doit être fait » en tête de celui-ci."
                ),
                bilan=(
                    "Nginx sert `__SFTP_DATA_DIR__/www` (conteneur `site-statique`, "
                    "port 80, aucun port publié). Il reste à le **publier** : étape "
                    "suivante pour NPM, ou celle d'après pour Pangolin — l'une OU "
                    "l'autre, selon ce que vous avez installé."
                ),
                check=stack_en_marche("site-statique", "site-statique"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/site-statique __SFTP_DATA_DIR__/www",
                        legende="Crée le dossier de la stack et le dossier « www » du site, dans le dépôt SFTP.",
                    ),
                    Commande(
                        "sudo chown 1001:1001 __SFTP_DATA_DIR__/www",
                        legende="Donne « www » à l'utilisateur du SFTP (uid 1001), pour qu'il puisse y déposer le site.",
                    ),
                    commande_ecrire_fichier_sudo(
                        "__SFTP_DATA_DIR__/www/index.html", _INDEX_SITE_STATIQUE, ecraser=False,
                        legende="Pose une page de test, sans écraser un index.html existant.",
                    ),
                    commande_ecrire_fichier_sudo(
                        "__STACKS_DIR__/site-statique/compose.yaml", _COMPOSE_SITE_STATIQUE,
                        legende="Écrit le compose.yaml de Nginx (dossier du site en lecture seule, aucun port publié).",
                        ecraser=False,
                    ),
                    Commande(
                        # `sudo` comme pour NPM : un compte hors du groupe docker
                        # doit réussir les deux de la même façon.
                        "sudo docker compose -f __STACKS_DIR__/site-statique/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre Nginx.",
                    ),
                ),
                verification=(
                    "for i in $(seq 1 15); do "
                    "docker exec site-statique wget -q -O /dev/null http://127.0.0.1/ && exit 0; "
                    "sleep 1; done; exit 1"
                ),
            ),
            Etape(
                etape_id="site_publier_npm",
                titre="Publier le site avec NPM",
                sous_titre="Un hôte proxy vers site-statique, port 80",
                type="manuelle",
                optionnelle=True,
                voie="modulaire",
                section="Publier un site statique (déposé par SFTP)",
                essentiel=(
                    "On publie le site avec NPM : un hôte proxy qui envoie votre nom "
                    "de domaine vers le conteneur **`site-statique`**, port **80**, "
                    "avec un certificat. Le site devient public, en HTTPS."
                ),
                explication=(
                    "**Avant :** un nom de domaine qui pointe vers votre IP publique et "
                    "les ports 80 et 443 redirigés vers le serveur "
                    "([fiche Accès depuis Internet](fiche:usage_box)).\n\n"
                    "**Dans NPM** (voir la [fiche NPM](fiche:usage_npm)) : "
                    "*Hosts* → *Proxy Hosts* → *Add Proxy Host*.\n\n"
                    "1. **Domain Names** : `site.votre-domaine.fr` ;\n"
                    "2. **Scheme** `http`, **Forward Hostname** `site-statique`, "
                    "**Forward Port** `80` ;\n"
                    "3. **Block Common Exploits** : coché ;\n"
                    "4. onglet **SSL** : un certificat Let's Encrypt, avec *Force SSL* "
                    "et *HTTP/2*.\n\n"
                    "Le nom du conteneur marche parce que NPM et Nginx partagent la "
                    "famille de réseau `web`. **Public ne veut pas dire sans protection :** "
                    "pour réserver le site à certaines personnes, ajoutez Authelia "
                    "(section « NPM + VPN + Authelia : protéger avec Authelia » plus haut)."
                ),
                aide_echec=(
                    "« 502 Bad Gateway » : le conteneur `site-statique` ne tourne pas, "
                    "ou n'est pas dans la famille `web`. « Certificat refusé » : le "
                    "domaine ne pointe pas encore vers vous, ou le port 80 n'est pas "
                    "redirigé (Let's Encrypt s'en sert pour vérifier)."
                ),
                bilan=(
                    "Le site est publié par NPM. Ouvrez `https://site.votre-domaine.fr` "
                    "dans un navigateur : vous devez voir votre `index.html`."
                ),
            ),
            Etape(
                etape_id="site_publier_pangolin",
                titre="Publier le site avec Pangolin",
                sous_titre="Une ressource HTTP vers site-statique, port 80",
                type="manuelle",
                optionnelle=True,
                voie="pangolin",
                section="Publier un site statique (déposé par SFTP)",
                essentiel=(
                    "On publie le site avec Pangolin : une ressource qui envoie votre "
                    "nom de domaine vers le conteneur **`site-statique`**, port **80**. "
                    "Pour un site public, on n'exige pas de connexion."
                ),
                explication=(
                    "**Avant :** un nœud « Locale » dans Pangolin (menu *Réseau* → "
                    "*Nœuds*) et le domaine racine donné à Pangolin à son "
                    "installation. Voir la [fiche Pangolin](fiche:usage_pangolin).\n\n"
                    "**Le plus simple :** *Gérer* → *Configs* → *Ajouter une Config*, "
                    "puis collez le bloc ci-dessous après avoir remplacé "
                    "`votre-identifiant-de-noeud` par l'identifiant de votre nœud. "
                    "Rien ne s'applique tout seul, et supprimer la ressource défait tout.\n\n"
                    "**Un site public** n'a pas d'authentification : "
                    "`sso-enabled: false`. Mettez `true` pour exiger d'abord une "
                    "connexion Pangolin — c'est alors un site **privé**, utile pour un "
                    "essai ou un site réservé à vos proches. Pangolin porte cette "
                    "fonction lui-même : pas besoin d'Authelia."
                ),
                blocs=(
                    BlocAColler(
                        titre="Ressource Pangolin — site statique",
                        destination="Pangolin > Gérer > Configs > Ajouter une Config",
                        langage="yaml",
                        contenu=_BLUEPRINT_SITE_STATIQUE,
                        annotations=_ANNOTATIONS_BLUEPRINT,
                        explication="Publie site-statique:80 sur site.<votre domaine>.",
                    ),
                ),
                aide_echec=(
                    "« Target site is required » : le champ `site` est resté à "
                    "`votre-identifiant-de-noeud`. « 502 » : le conteneur "
                    "`site-statique` ne tourne pas, ou n'est pas dans la famille `web` "
                    "(que Pangolin rejoint)."
                ),
                bilan=(
                    "Le site est publié par Pangolin. Ouvrez `https://site.<votre "
                    "domaine>` : vous devez voir votre `index.html` (ou l'écran de "
                    "connexion Pangolin si vous avez activé l'authentification)."
                ),
            ),
    )


def _etape_maj_pangolin() -> Etape:
    return (
            # Ajoutée le 12/10/2026 : Pangolin, Gerbil, Traefik et Badger sont
            # figés à des versions EXACTES (core/pangolin.py), donc la page Mises
            # à jour ne voit pas leurs nouvelles versions, et Pangolin ne publie
            # aucune matrice de compatibilité. La méthode est celle du guide
            # officiel ; rien n'est exécuté depuis l'application (geste manuel). Placée dans la
            # voie Pangolin, pas dans la fiche d'usage (limitée à 10 étapes).
            Etape(
                etape_id="mettre_a_jour",
                titre="Mettre à jour Pangolin",
                sous_titre="Notes de version, sauvegarde, une version à la fois",
                type="manuelle",
                section="Entretenir",
                voie="pangolin",
                optionnelle=True,
                essentiel=(
                    "On met Pangolin à jour, à la main et avec méthode : c'est la "
                    "porte d'entrée de votre serveur, ses correctifs comptent. Mais "
                    "ses quatre pièces "
                    "(Pangolin, Gerbil, Traefik, Badger) évoluent ensemble, et "
                    "aucun tableau officiel ne dit quelles versions vont ensemble. "
                    "La méthode : lire les notes de version, sauvegarder, monter "
                    "d'une version à la fois, regarder les journaux."
                ),
                explication=(
                    "### Pourquoi pas une mise à jour automatique ?\n\n"
                    "Les quatre images sont figées à des versions précises, choisies "
                    "pour fonctionner ensemble. Les laisser suivre `latest` chacune "
                    "de leur côté pourrait produire une combinaison incompatible — et "
                    "si Pangolin tombe, tout l'accès tombe avec lui. La page **Mises "
                    "à jour** de l'application ne détecte pas les nouvelles versions "
                    "d'une image figée : surveillez-les vous-même, par exemple en "
                    "suivant le dépôt sur GitHub (bouton *Watch* → *Releases*).\n\n"
                    "### Où vérifier ce qui va ensemble\n\n"
                    "Il n'existe pas de tableau de compatibilité. Quand une version "
                    "en exige une autre, c'est écrit dans ses **notes de version** :\n\n"
                    "- Pangolin : https://github.com/fosrl/pangolin/releases\n"
                    "- Gerbil : https://github.com/fosrl/gerbil/releases\n"
                    "- Badger : https://github.com/fosrl/badger/releases\n"
                    "- Traefik : https://github.com/traefik/traefik/releases\n\n"
                    "Lisez celles de **chaque** version que vous franchissez, pas "
                    "seulement la dernière. Ne prenez que des versions stables (pas de "
                    "« rc », « beta »).\n\n"
                    "### La marche à suivre\n\n"
                    "1. **Sauvegardez** le dossier `config` de Pangolin : page "
                    "**Sauvegardes** de l'application (il y a été déclaré à "
                    "l'installation), lancez une sauvegarde manuelle. Une migration "
                    "ratée empêche Pangolin de redémarrer : cette sauvegarde est votre "
                    "retour arrière.\n"
                    "2. **Une version mineure à la fois** : de 1.23 à 1.24, puis de "
                    "1.24 à 1.25 — jamais de 1.22 à 1.25 d'un coup. Chaque version "
                    "migre la base à son tour.\n"
                    "3. **Changez les tags** dans `__STACKS_DIR__/pangolin/compose.yaml` "
                    "(Dockge, stack `pangolin`) — et, si ses notes le demandent, la "
                    "version de Badger dans `config/traefik/traefik_config.yml`.\n"
                    "4. **Redéployez** (Dockge : *Update* ; ou `sudo docker compose -f "
                    "__STACKS_DIR__/pangolin/compose.yaml pull` puis `… up -d`).\n"
                    "5. **Regardez les journaux** de `pangolin` (page **Logs**) : une "
                    "migration en échec s'y lit tout de suite. Ouvrez ensuite le "
                    "tableau de bord et une ressource protégée pour vérifier que tout "
                    "répond.\n\n"
                    "Le guide officiel détaille chaque point : "
                    "https://docs.pangolin.net/self-host/how-to-update"
                ),
                aide_echec=(
                    "Pangolin ne redémarre plus après la mise à jour ? Une migration "
                    "a échoué : remettez l'ancien tag dans le compose, restaurez le "
                    "dossier `config` depuis la page **Restauration**, puis "
                    "redéployez. Lisez ensuite les notes de version pour comprendre "
                    "ce qui manquait (souvent une étape intermédiaire sautée)."
                ),
                bilan=(
                    "Pangolin est à jour, sa configuration sauvegardée. Gardez le "
                    "réflexe : notes de version d'abord, une version à la fois."
                ),
            )
    )


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="acces_services",
        titre="3 - Accéder à ses services",
        categorie="installation",
        description=(
            "### Qui doit atteindre quoi, et comment\n\n"
            "Vos services tournent ; ils ne s'ouvrent pour l'instant que depuis "
            "l'application. Ce parcours décide **qui** doit les atteindre "
            "(vous seul, vos proches, le public) et installe ce qu'il faut — et "
            "seulement ce qu'il faut. Commencez par **choisir votre voie** dans la "
            "carte ci-contre : seules ses étapes s'afficheront.\n\n"
            "Les gestes détaillés vivent dans les fiches [Rendre son serveur "
            "accessible depuis Internet](fiche:usage_box), [Publier avec "
            "NPM](fiche:usage_npm) et [Publier avec Pangolin](fiche:usage_pangolin)."
        ),
        embranchement=EMBRANCHEMENT,
        etapes=(
            *_etapes_tronc_debut(),
            *_etapes_npm(),
            *_etapes_pangolin(),
            *_etapes_wireguard(),
            *_etapes_authelia(),
            *_etapes_drive_sftpgo(),
            *_etapes_site_statique(),
            _etape_controle_box(),
            _etape_maj_pangolin(),
            *_etapes_bilans(),
        ),
    )


FAKE_ETAT = list(_VPN_FAKE_ETAT) + [
    # NPM (déplacé du parcours Docker) : sa DERNIÈRE commande est l'ufw du 443.
    (r"ufw allow 443/tcp", "npm_ok"),
    # Quitter une voie : la boucle `docker compose … stop` pose le marqueur.
    (r"docker compose -f \"\$f\" stop", "voie_quittee"),
    (r"site-statique/compose\.yaml up -d", "site_statique_ok"),
    (r"sftpgo/compose\.yaml up -d", "sftpgo_drive_ok"),
]
FAKE_CHECKS = list(_VPN_FAKE_CHECKS) + [
    (r"test -f \S+/npm/compose\.yaml", "npm_ok"),
    # « Quitter l'ancienne voie » : aucun conteneur de l'autre voie ne tourne
    # une fois la boucle `stop` passée. (Leur `condition` et la détection de
    # voie ont une réponse fixe dans core/fake_fixtures.py : rien d'installé.)
    (r"^noms=\$\(docker ps --format", "voie_quittee"),
    (
        r"test -f \S+/authelia/\.oppela-authelia-v1 && .*docker exec authelia ",
        "authelia_ok",
    ),
    (r"test -f \S+/site-statique/compose\.yaml", "site_statique_ok"),
    (r"docker exec site-statique wget ", "site_statique_ok"),
    # Drive SFTPGo : regex propres au check et à la vérification, absentes du
    # script de mise à niveau (qui ne doit pas être court-circuité).
    (r"range \.Config\.Env", "sftpgo_drive_ok"),
    (r"/web/client/login", "sftpgo_drive_ok"),
]
