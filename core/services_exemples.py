"""core/services_exemples.py — services « exemples » intégrés (pré-remplis).

« Mes services » (brique 07) laisse l'utilisateur DÉCLARER n'importe quel
conteneur. Mais devant une page vide, on ne sait pas quoi y mettre. Ce module
fournit des **exemples intégrés** — définis en code, jamais dans `services.json`
— qui montrent le potentiel sur un cas réel. Premier exemple : **Paperless-ngx**,
qui expose de vraies commandes d'administration (`document_index reindex`,
`document_sanity_checker`, `document_exporter`) via `docker exec`.

Deux règles qui font tout l'intérêt :

  * **Inactif tant que non installé.** Un exemple ne se « matérialise » que si son
    conteneur est présent sur le serveur. La détection se fait par **label de
    stack Compose** (robuste au nom exact du conteneur, `paperless-webserver-1`
    n'étant déterministe que si la stack se nomme `paperless`).
  * **Matérialiser = copier.** « Utiliser cet exemple » produit un `ServiceDef`
    normal, éditable, écrit dans `services.json` comme n'importe quel service
    déclaré à la main. L'exemple disparaît alors de la liste (même `id`).

Tout est PUR (aucun Qt) et testé par `tests/test_services_exemples.py`. Les
`ContainerInfo` consommés viennent de `core.docker_api.parse_docker_ps`.
"""
from __future__ import annotations

from dataclasses import dataclass

from core.services_perso import BoutonDef, SauvegardeDef, ServiceDef


@dataclass(frozen=True)
class ServiceExemple:
    """Un service pré-rempli, identifié par sa stack Compose (pas son nom exact).

    `service_principal` est le service Compose qui porte le CLI d'administration
    (celui dont on veut le conteneur pour `docker exec`). Les commandes des
    boutons / de la sauvegarde utilisent la variable `{conteneur}`, résolue à la
    matérialisation.
    """

    id: str
    nom: str
    stack: str
    service_principal: str
    description: str
    boutons: tuple[BoutonDef, ...] = ()
    sauvegarde: SauvegardeDef | None = None
    parcours_installation: str = ""   # id de parcours pour le lien « installer »
    # Les exemples pédagogiques historiques restent visibles avant installation.
    # Les modèles des parcours, plus nombreux, n'apparaissent que si Docker les
    # détecte afin de ne pas transformer « Mes services » en catalogue vide.
    afficher_si_absent: bool = True

    def materialiser(self, conteneur: str) -> ServiceDef:
        """Produit un `ServiceDef` normal (éditable) pour le conteneur résolu."""
        return ServiceDef(
            id=self.id,
            nom=self.nom,
            conteneur=conteneur,
            boutons=list(self.boutons),
            routines=[],
            sauvegarde=self.sauvegarde,
        )


def resoudre_conteneur(containers, stack: str, service_principal: str = "") -> str | None:
    """Nom du conteneur d'une stack, ou None si la stack est absente.

    Priorité au service Compose désigné (`service_principal`) ; à défaut, le
    premier conteneur de la stack. Fonction pure : lit une liste de
    `ContainerInfo`, aucun SSH.
    """
    principaux = [
        c for c in containers if c.stack == stack and c.service == service_principal
    ]
    if principaux:
        return principaux[0].name
    quelconque = [c for c in containers if c.stack == stack]
    return quelconque[0].name if quelconque else None


def etat_exemple(containers, exemple: ServiceExemple) -> str:
    """État d'un exemple : « absent » / « arrete » / « actif ». Fonction pure."""
    nom = resoudre_conteneur(containers, exemple.stack, exemple.service_principal)
    if nom is None:
        return "absent"
    running = next((c.running for c in containers if c.name == nom), False)
    return "actif" if running else "arrete"


def exemple_visible(containers, exemple: ServiceExemple) -> bool:
    """Vrai si un exemple doit figurer dans « Mes services ».

    Les exemples de découverte (Paperless, OpenCloud) sont toujours proposés.
    Les pré-remplissages liés aux parcours attendent que leur conteneur existe,
    qu'il soit démarré ou arrêté.
    """
    return exemple.afficher_si_absent or etat_exemple(containers, exemple) != "absent"


# ============================================================================
#                          CATALOGUE DES EXEMPLES
# ============================================================================
# Paperless-ngx : gestionnaire documentaire. Ses commandes de maintenance
# s'exécutent dans le conteneur applicatif (service Compose « webserver »).
# Voir parcours/catalogue.py (étape « paperless_manuel »).
_PAPERLESS = ServiceExemple(
    id="paperless",
    nom="Paperless-ngx",
    stack="paperless",
    service_principal="webserver",
    description=(
        "Gestionnaire documentaire (OCR + recherche plein texte). Cet exemple "
        "montre comment piloter une application depuis « Mes services » : ses "
        "commandes d'administration s'exécutent dans le conteneur via "
        "docker exec, et sa sauvegarde utilise l'export officiel "
        "(document_exporter).\n\n"
        "« Utiliser cet exemple » le copie dans vos services : il devient alors "
        "un service normal que vous pouvez modifier librement."
    ),
    parcours_installation="catalogue",
    boutons=(
        BoutonDef(
            "Réindexer la recherche",
            "docker exec {conteneur} document_index reindex",
        ),
        BoutonDef(
            "Vérifier l'intégrité",
            "docker exec {conteneur} document_sanity_checker",
        ),
        BoutonDef(
            "Régénérer les vignettes",
            "docker exec {conteneur} document_thumbnails",
        ),
        BoutonDef(
            "Détecter les documents en double",
            "docker exec {conteneur} document_fuzzy_match",
        ),
        BoutonDef(
            "Vider le cache de lecture de la base",
            "docker exec {conteneur} invalidate_cachalot",
        ),
        BoutonDef(
            "Relever les emails maintenant",
            "docker exec {conteneur} mail_fetcher",
        ),
        BoutonDef(
            "Reconstruire le modèle de correspondance auto",
            "docker exec {conteneur} document_create_classifier",
        ),
        BoutonDef(
            "Purger le journal d'audit obsolète",
            "docker exec {conteneur} prune_audit_logs",
            danger=True,
        ),
    ),
    sauvegarde=SauvegardeDef(
        commande=(
            "docker exec {conteneur} document_exporter ../export --no-progress-bar "
            "&& docker exec {conteneur} tar czf - -C /usr/src/paperless/export . "
            "> {fichier}"
        ),
        extension=".tar.gz",
    ),
)

# OpenCloud : cloud personnel (drive), un seul conteneur (service Compose
# « opencloud »). Commandes de maintenance les plus courantes (voir
# briques/Com opencloud.md) : pas de bouton « sauvegarde » façon Paperless —
# aucun export officiel documenté ici, et ses dossiers `config`/`data` (bind
# mounts, voir parcours/catalogue.py) sont déjà couverts par la sauvegarde
# générique par sources (brique 17).
_OPENCLOUD = ServiceExemple(
    id="opencloud",
    nom="OpenCloud",
    stack="opencloud",
    service_principal="opencloud",
    description=(
        "Cloud personnel (drive) — fichiers, partages, sauvegarde photo. Cet "
        "exemple montre comment piloter une application depuis « Mes "
        "services » : ses commandes de maintenance s'exécutent dans le "
        "conteneur via docker exec.\n\n"
        "« Utiliser cet exemple » le copie dans vos services : il devient "
        "alors un service normal que vous pouvez modifier librement."
    ),
    parcours_installation="catalogue",
    boutons=(
        BoutonDef(
            "Vérifier la cohérence du stockage",
            "docker exec {conteneur} opencloud backup consistency "
            "-p /var/lib/opencloud/storage/users --fail",
        ),
        BoutonDef(
            "Lister les sessions de téléversement",
            "docker exec {conteneur} opencloud storage-users uploads sessions",
        ),
        BoutonDef(
            "Reprendre les téléversements interrompus",
            "docker exec {conteneur} opencloud storage-users uploads sessions "
            "--processing=false --has-virus=false --resume",
        ),
        BoutonDef(
            "Purger la corbeille expirée",
            "docker exec {conteneur} opencloud storage-users trash-bin purge-expired",
            danger=True,
        ),
        BoutonDef(
            "Nettoyer les envois expirés",
            "docker exec {conteneur} opencloud storage-users uploads sessions "
            "--expired=true --clean",
            danger=True,
        ),
        BoutonDef(
            "Reconstruire l'index de recherche",
            "docker exec {conteneur} opencloud search index --all-spaces",
        ),
        BoutonDef(
            "Lister les rôles unifiés",
            "docker exec {conteneur} opencloud graph list-unified-roles",
        ),
    ),
)


# ============================================================================
#                 PRÉ-REMPLISSAGES DES PARCOURS PRINCIPAUX
# ============================================================================
# Références primaires utilisées pour les commandes ci-dessous :
#   Dockge       https://github.com/louislam/dockge
#   Uptime Kuma  https://github.com/louislam/uptime-kuma/tree/1.23.16
#   Glances      https://glances.readthedocs.io/en/latest/api.html
#   SFTPGo       https://docs.sftpgo.com/latest/cli/
#   AutoKuma     https://github.com/BigBoot/AutoKuma#kuma-cli-
#   GoToSocial   https://docs.gotosocial.org/en/latest/admin/cli/
#   Minecraft    https://itzg.github.io/docker-minecraft-docs/
#   Authelia     https://www.authelia.com/reference/cli/authelia/authelia_config_validate/


def _modele_parcours(
    identifiant: str,
    nom: str,
    parcours: str,
    *,
    stack: str | None = None,
    service: str | None = None,
    boutons: tuple[BoutonDef, ...] = (),
    sauvegarde: SauvegardeDef | None = None,
) -> ServiceExemple:
    """Construit un modèle discret pour une application installée par un parcours."""
    return ServiceExemple(
        id=identifiant,
        nom=nom,
        stack=stack or identifiant,
        service_principal=service or identifiant,
        description=(
            f"{nom} a été détecté sur ce serveur. Ce pré-remplissage issu du "
            f"parcours « {parcours} » l'associe à son conteneur et fournit des "
            "outils adaptés à cette application.\n\n"
            "« Utiliser cet exemple » le copie dans vos services : vous pourrez "
            "ensuite modifier librement son nom et ses commandes."
        ),
        boutons=boutons,
        sauvegarde=sauvegarde,
        parcours_installation=parcours,
        afficher_si_absent=False,
    )


# Docker + applis : les noms de stack et de service correspondent aux dossiers
# et aux clés Compose de parcours/docker_apps.py.
_DOCKGE = _modele_parcours(
    "dockge",
    "Dockge",
    "docker_apps",
    boutons=(
        BoutonDef(
            "Lister les stacks reconnues",
            "docker exec {conteneur} sh -c "
            "'find \"$DOCKGE_STACKS_DIR\" -mindepth 2 -maxdepth 2 "
            "-name compose.yaml -print | sort'",
        ),
    ),
)
_GLANCES = _modele_parcours(
    "glances",
    "Glances",
    "docker_apps",
    boutons=(
        # L'image Glances contient nécessairement Python ; on interroge son API
        # web en local au lieu de démarrer un second collecteur dans le conteneur.
        # API 5 : Glances 5, seule version suivie depuis le 08/12/2026.
        BoutonDef(
            "Instantané CPU",
            "docker exec {conteneur} python3 -c \"import urllib.request; "
            "print(urllib.request.urlopen('http://127.0.0.1:61208/api/5/cpu')"
            ".read().decode())\"",
        ),
        BoutonDef(
            "Instantané mémoire",
            "docker exec {conteneur} python3 -c \"import urllib.request; "
            "print(urllib.request.urlopen('http://127.0.0.1:61208/api/5/mem')"
            ".read().decode())\"",
        ),
    ),
)
_UPTIME_KUMA = _modele_parcours(
    "uptime-kuma",
    "Uptime Kuma",
    "docker_apps",
    stack="uptime-kuma",
    boutons=(
        # C'est le contrôle interne livré dans l'image et utilisé par son
        # HEALTHCHECK Docker, pas une simple lecture de l'état du conteneur.
        BoutonDef(
            "Tester le moteur de supervision",
            "docker exec {conteneur} /app/extra/healthcheck",
        ),
    ),
)
_SFTPGO = _modele_parcours(
    "sftpgo",
    "SFTPGo",
    "docker_apps",
    boutons=(
        BoutonDef(
            "Tester le fournisseur de données",
            "docker exec {conteneur} sftpgo ping --config-dir /var/lib/sftpgo",
        ),
    ),
)
_NPM = _modele_parcours(
    "nginx-proxy-manager",
    "Nginx Proxy Manager",
    "docker_apps",
    stack="npm",
    service="npm",
    boutons=(
        BoutonDef(
            "Vérifier la configuration nginx",
            "docker exec {conteneur} nginx -t",
        ),
        BoutonDef(
            "Afficher les certificats et leurs échéances",
            "docker exec {conteneur} certbot certificates "
            "--config /etc/letsencrypt.ini --work-dir /tmp/letsencrypt-lib "
            "--logs-dir /tmp/letsencrypt-log",
        ),
    ),
)
_LISTMONK = _modele_parcours(
    "listmonk",
    "Listmonk",
    "docker_apps",
    service="listmonk",
    boutons=(
        BoutonDef(
            "Tester la base Listmonk",
            "docker exec listmonk-db pg_isready -U listmonk -d listmonk",
        ),
    ),
)
_AUTOKUMA = _modele_parcours(
    "autokuma",
    "AutoKuma",
    "docker_apps",
    boutons=(
        BoutonDef(
            "Lister les moniteurs Uptime Kuma",
            "docker exec {conteneur} kuma monitor list --pretty",
        ),
        BoutonDef(
            "Lister les canaux de notification",
            "docker exec {conteneur} kuma notification list --pretty",
        ),
    ),
)

# Héberger pour ses proches.
_MUMBLE = _modele_parcours(
    "mumble",
    "Mumble",
    "heberger_proches",
    boutons=(
        BoutonDef(
            "Afficher les limites effectives",
            "docker exec {conteneur} sh -c \"grep -E "
            "'^(users|usersperchannel|bandwidth|port|allowping|opusthreshold)=' "
            "/data/mumble_server_config.ini || true\"",
        ),
    ),
)
_GOTOSOCIAL = _modele_parcours(
    "gotosocial",
    "GoToSocial",
    "heberger_proches",
    boutons=(
        BoutonDef(
            "Lister les médias locaux",
            "docker exec -e GTS_LOG_LEVEL=error {conteneur} /gotosocial/gotosocial "
            "admin media list-attachments --local-only",
        ),
        BoutonDef(
            "Lister les émojis locaux",
            "docker exec -e GTS_LOG_LEVEL=error {conteneur} /gotosocial/gotosocial "
            "admin media list-emojis --local-only",
        ),
    ),
    sauvegarde=SauvegardeDef(
        commande=(
            "docker exec {conteneur} /gotosocial/gotosocial admin export "
            "--path /tmp/gotosocial-export-{date}.json && docker exec {conteneur} "
            "cat /tmp/gotosocial-export-{date}.json > {fichier} && docker exec "
            "{conteneur} rm /tmp/gotosocial-export-{date}.json"
        ),
        extension=".json",
    ),
)
_MINECRAFT = _modele_parcours(
    "minecraft",
    "Minecraft",
    "heberger_proches",
    boutons=(
        BoutonDef("Lister les joueurs connectés", "docker exec {conteneur} rcon-cli list"),
        BoutonDef(
            "Afficher la liste blanche",
            "docker exec {conteneur} rcon-cli whitelist list",
        ),
        BoutonDef(
            "Forcer la sauvegarde du monde",
            "docker exec {conteneur} rcon-cli save-all flush",
        ),
    ),
)

# Ouvrir ses services.
_HOMEPAGE = _modele_parcours(
    "homepage",
    "Homepage",
    "acces_services",
    boutons=(
        BoutonDef(
            "Lister les fichiers de configuration",
            "docker exec {conteneur} find /app/config -maxdepth 1 -type f -print",
        ),
    ),
)
_AUTHELIA = _modele_parcours(
    "authelia",
    "Authelia",
    "acces_services",
    boutons=(
        BoutonDef(
            "Valider la configuration",
            "docker exec {conteneur} authelia config validate "
            "--config /config/configuration.yml",
        ),
        BoutonDef(
            "Afficher les informations de compilation",
            "docker exec {conteneur} authelia build-info",
        ),
    ),
)


# Liste ordonnée : les deux exemples de découverte d'abord, puis uniquement les
# modèles de parcours effectivement détectés (filtrage par `exemple_visible`).
SERVICES_EXEMPLES: tuple[ServiceExemple, ...] = (
    _PAPERLESS,
    _OPENCLOUD,
    _DOCKGE,
    _GLANCES,
    _UPTIME_KUMA,
    _SFTPGO,
    _NPM,
    _LISTMONK,
    _AUTOKUMA,
    _MUMBLE,
    _GOTOSOCIAL,
    _MINECRAFT,
    _HOMEPAGE,
    _AUTHELIA,
)
