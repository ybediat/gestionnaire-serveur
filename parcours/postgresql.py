"""parcours/postgresql.py — parcours « PostgreSQL via Docker », de l'install au réplica.

Un seul parcours, en deux temps clairement séparés par la couture « Ajouter un
réplica » (section 3) :

  1. **Installation** — déploiement du cluster primaire, persistance sur l'hôte,
     mot de passe généré (__ALEA__), réglages WAL déjà posés, puis un **accès distant
     par tunnel SSH** (compte restreint `pgtunnel`) et un rôle en lecture seule.
  2. **Réplication (optionnel, second serveur requis)** — un réplica physique
     (Streaming Replication) qui rejoint le primaire **par le même tunnel SSH**, sans
     ouvrir le moindre port sur le réseau.

Les étapes de la partie réplica portent `cible="replica"` ou `cible="primaire"` : la
page réclame alors une **seconde connexion** (onglet « Serveur Réplica »), mais
seulement au moment où l'on aborde réellement ces étapes — l'installation simple ne
demande qu'une connexion.

────────────────────────────────────────────────────────────────────────────────
ACCÈS DISTANT & RÉPLICATION : LE TUNNEL, JAMAIS LE PORT OUVERT
────────────────────────────────────────────────────────────────────────────────
La base n'est publiée que sur `127.0.0.1` (voir `_COMPOSE_POSTGRES`). Un port
Docker publié sur `0.0.0.0` **contourne ufw** (Docker écrit ses propres règles
iptables en amont) : croire que le pare-feu protège un `5432:5432`, c'est la
mauvaise surprise classique. Le seul chemin d'entrée est donc un **tunnel SSH**,
porté par un compte système `pgtunnel` qui ne sait rien faire d'autre :

  • pas de shell (`/usr/sbin/nologin`), pas de mot de passe (compte verrouillé) ;
  • `authorized_keys` préfixé de `restrict,port-forwarding,permitopen=…` :
    la clé n'ouvre QUE 127.0.0.1:5432 ;
  • drop-in sshd `Match User pgtunnel` en second verrou, côté serveur.

Et parce qu'un tunnel restreint qui débouche sur un superutilisateur ne protège
rien, l'étape `role_consultation` crée en face un rôle PostgreSQL en lecture
seule. Les deux verrous vont ensemble : l'un sans l'autre ne sert à rien.

Le **réplica** réutilise ce même compte `pgtunnel` : il génère sa propre clé, on
l'autorise (verrouillée sur la seule redirection), un **service systemd** maintient
le tunnel `127.0.0.1:15432 → primaire 127.0.0.1:5432`, et `pg_basebackup` puis le
flux continu passent par ce tunnel (donc chiffrés). Aucun 5432 ouvert (ni box, ni
LAN), et le port SSH suivi automatiquement (`__PRIMARY_SSH_PORT__`) même déplacé.
"""
from __future__ import annotations

from core.backup_sources import BaseSpec, SourceSauvegarde
from core.cles_ssh import OPTIONS_CLE_TUNNEL
from core.parcours import Commande, Etape, Parcours, commande_ecrire_fichier_sudo, stack_en_marche

# Source de sauvegarde déclarée à l'installation (brique 47) : dump du cluster
# PRIMAIRE, jamais du réplica (copie chaude en streaming, pas une cible de
# sauvegarde). `compte=""` : rôle par défaut du conteneur, comme le mot de
# passe généré en `__ALEA__` du compose ci-dessous — connexion locale par
# `docker exec`, jamais par le tunnel. Importée par `modules/installation.py`
# (une seule vérité, même principe que COMPTE_TUNNEL juste en dessous).
SPEC_BACKUP_POSTGRES_METIER = SourceSauvegarde(
    id="postgres-metier", libelle="Postgres (métier)", auto=True,
    base=BaseSpec(conteneur="postgres-metier"),
)

# Compte système dédié au tunnel, et rôle PostgreSQL à droits limités.
COMPTE_TUNNEL = "pgtunnel"
# Nom de la paire dédiée créée localement par l'assistant dans le dossier
# `cles` du programme. Cette clé n'ouvre aucun shell : sa moitié publique est
# installée avec `OPTIONS_CLE_TUNNEL`, uniquement pour le port PostgreSQL.
NOM_CLE_TUNNEL_CLIENT = "pgtunnel"
_ROLE_LECTURE = "consultation"
_DROPIN_SSHD = "/etc/ssh/sshd_config.d/91-pgtunnel.conf"

# Port local, côté réplica, sur lequel débouche le tunnel (5432 y est souvent déjà
# pris par un PostgreSQL local ; 15432 évite la collision).
_PORT_TUNNEL = "15432"

# Clé dédiée au tunnel de réplication. Elle vit dans un dossier root
# (`/etc/pg-replica-tunnel`) : le service systemd du tunnel tourne en root (unité
# système), et le spécificateur `%h` d'une unité système NE suit PAS `User=` — un
# chemin absolu est donc plus sûr qu'un `~/.ssh` qui dépendrait de l'utilisateur.
# `CLE_TUNNEL_REPLICA` est PUBLIQUE : `modules/installation.py` la lit sur le
# réplica pour l'autoriser sur le primaire (action `autoriser_cle_replica`) — une
# seule vérité pour ce chemin, jamais recopiée.
_DIR_CLE = "/etc/pg-replica-tunnel"
CLE_TUNNEL_REPLICA = _DIR_CLE + "/id_tunnel"
_CLE = CLE_TUNNEL_REPLICA

# Version commentée de la création du compte du tunnel (onglet « Ce que
# l'appli va faire », 31/12/2026) : la même commande sert sur le primaire,
# dans le parcours simple et dans celui à deux serveurs.
_LISIBLE_COMPTE_TUNNEL = (
    "# Le compte existe déjà ? Rien à faire.\n"
    f"id -u {COMPTE_TUNNEL} && exit 0\n"
    "# Sinon, on le crée :\n"
    "#   --create-home      avec un dossier personnel (pour sa clé autorisée)\n"
    "#   --shell nologin    sans shell : ce compte ne peut rien lancer,\n"
    "#                      seulement porter le tunnel\n"
    f"useradd --create-home --shell /usr/sbin/nologin \\\n"
    f'    --comment "Tunnel SSH vers PostgreSQL" {COMPTE_TUNNEL}'
)

_COMPOSE_POSTGRES = """\
services:
  db:
    image: postgres:17-alpine
    container_name: postgres-metier
    restart: unless-stopped
    ports:
      - 127.0.0.1:5432:5432
    volumes:
      - ./data:/var/lib/postgresql/data
    environment:
      - POSTGRES_DB=postgres
      - POSTGRES_USER=postgres
      - POSTGRES_PASSWORD=__ALEA__
    command:
      - postgres
      - -c
      - wal_level=replica
      - -c
      - max_wal_senders=10
      - -c
      - max_replication_slots=10
      - -c
      - wal_keep_size=512MB
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postgres"]
      interval: 5s
      timeout: 5s
      retries: 5
"""

_COMPOSE_REPLICA = """\
services:
  db-replica:
    image: postgres:17-alpine
    container_name: postgres-replica
    restart: unless-stopped
    network_mode: host
    volumes:
      - ./data:/var/lib/postgresql/data
    environment:
      - POSTGRES_PASSWORD=__ALEA__
    command:
      - postgres
      - -c
      - listen_addresses=127.0.0.1
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postgres"]
      interval: 5s
      timeout: 5s
      retries: 5
"""


# Lignes des fichiers écrits, expliquées au survol (13/10/2026), en plus des
# règles partagées de `parcours/decorticage.py`.
_ANNOTATIONS_COMPOSE_POSTGRES = (
    ("container_name: postgres-metier",
     "Le nom du conteneur : c'est lui que visent la page Postgres et les sauvegardes."),
    ("- ./data:/var/lib/postgresql/data",
     "Les données de la base, rangées sur le serveur dans le dossier de la stack."),
    ("wal_level=replica",
     "Journalise assez d'informations pour alimenter un réplica plus tard."),
    ("max_wal_senders=",
     "Combien de flux de journaux peuvent partir en même temps (un par réplica, "
     "plus une marge)."),
    ("max_replication_slots=",
     "Combien de places de réplication la base peut réserver."),
    ("wal_keep_size=",
     "Garde au moins 512 Mo de journaux, pour qu'un réplica en retard puisse "
     "rattraper."),
    ("pg_isready -U postgres",
     "La vérification de santé : PostgreSQL accepte-t-il les connexions ?"),
)

_ANNOTATIONS_COMPOSE_REPLICA = (
    ("network_mode: host",
     "Le conteneur partage le réseau du serveur : il joint ainsi le tunnel "
     "sur 127.0.0.1:15432."),
    ("listen_addresses=127.0.0.1",
     "Le réplica n'écoute que sur le serveur lui-même : rien n'est ouvert au réseau."),
    ("- ./data:/var/lib/postgresql/data",
     "La copie de la base, faite par le clone initial."),
    ("POSTGRES_PASSWORD=",
     "Exigé par l'image, mais inutile ici : la copie du primaire apporte ses "
     "propres comptes."),
)

_ANNOTATIONS_UNIT_TUNNEL = (
    ("[Unit]", "La description du service et ce qu'il attend pour démarrer."),
    ("After=network-online.target", "Démarre une fois le réseau disponible."),
    ("[Service]", "Ce que le service lance, et comment."),
    ("ExecStart=",
     "Le tunnel : `ssh -N` sans session, `-L` qui relie le port 15432 du réplica "
     "au 5432 du primaire, avec la clé dédiée et le compte `pgtunnel`."),
    ("StrictHostKeyChecking=accept-new",
     "Mémorise l'empreinte du primaire au premier contact, puis refuse toute autre."),
    ("Restart=always", "Relance le tunnel s'il tombe."),
    ("RestartSec=300",
     "Attend 5 minutes entre deux essais : un tunnel cassé ne peut ainsi jamais "
     "faire bannir l'adresse par fail2ban."),
    ("[Install]", "Quand activer le service."),
    ("WantedBy=multi-user.target", "À chaque démarrage normal du serveur."),
)

_ANNOTATIONS_SSHD_TUNNEL = (
    ("Match User pgtunnel", "Les lignes suivantes ne valent que pour le compte `pgtunnel`."),
    ("AllowTcpForwarding local", "Il peut ouvrir un tunnel, dans un seul sens."),
    ("PermitOpen 127.0.0.1:5432", "Et seulement vers la base, sur le serveur."),
    ("PermitTTY no", "Pas de terminal."),
    ("X11Forwarding no", "Pas d'affichage graphique déporté."),
    ("AllowAgentForwarding no", "Pas de relais de clés."),
    ("ForceCommand /usr/sbin/nologin", "Toute commande est remplacée par un refus."),
    ("Match all",
     "Fin du bloc : le reste de la configuration SSH vaut de nouveau pour tous. "
     "Sans cette ligne, tout le serveur hériterait des restrictions."),
)


# Drop-in sshd du compte de tunnel. Le `Match all` final n'est pas décoratif :
# `Include /etc/ssh/sshd_config.d/*.conf` est en TÊTE de `sshd_config`, donc sans
# lui tout le reste du fichier principal tomberait dans le bloc `Match User
# pgtunnel` — le serveur entier hériterait des restrictions du compte de tunnel.
_CONF_SSHD_TUNNEL = (
    # Commentaire volontairement en ASCII : ce fichier est lu par sshd, pas par
    # un humain francophone, et on ne fait pas voyager d'accents jusqu'à /etc.
    "# Compte de tunnel PostgreSQL - Gestionnaire Serveur",
    f"Match User {COMPTE_TUNNEL}",
    "    AllowTcpForwarding local",
    "    PermitOpen 127.0.0.1:5432",
    "    PermitTTY no",
    "    X11Forwarding no",
    "    AllowAgentForwarding no",
    "    ForceCommand /usr/sbin/nologin",
    "Match all",
)

# Service systemd du tunnel de réplication. Il tourne en root (unité système) et
# lit sa clé dans /etc/pg-replica-tunnel — root ne sert qu'à lire la clé ; binder
# 127.0.0.1:15432 ne demande aucun privilège. Les jetons `__PRIMARY_SSH_PORT__` /
# `__PRIMARY_HOST__` sont substitués à l'écriture.
#
# `RestartSec=300` n'est PAS un réglage de confort (constaté le 29/08/2026, après
# une perte totale d'accès SSH). Un tunnel dont la clé est refusée sort aussitôt,
# et `Restart=always` le relance sans fin : à 5 s d'intervalle, c'est 12 échecs
# d'authentification par minute contre le primaire. Or « Base saine » y installe
# fail2ban avec la jail `[sshd]` aux valeurs par défaut d'Ubuntu (`maxretry = 5`,
# `findtime = 10m`) : l'IP source est bannie en ~25 s, puis rebannie en boucle —
# et si le réplica sort par la même adresse publique que le poste d'administration
# (deux machines derrière la même box), ce poste perd SSH avec lui.
# À 300 s, ça fait **2 tentatives par fenêtre de 10 min**, sous le seuil : un
# tunnel cassé ne peut plus bannir personne. `Restart=always` est conservé — la
# résilience reste entière, le seul coût est jusqu'à 5 min avant reprise, sans
# conséquence pour un standby qui rejoue son WAL. Ne pas « optimiser » ce délai
# à la baisse sans refaire ce calcul.
_UNIT_TUNNEL = """\
[Unit]
Description=Tunnel SSH pour la replication PostgreSQL (vers le primaire)
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/bin/ssh -N -T -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 \
-o ServerAliveCountMax=3 -o StrictHostKeyChecking=accept-new \
-o UserKnownHostsFile=/etc/pg-replica-tunnel/known_hosts \
-i /etc/pg-replica-tunnel/id_tunnel \
-L 127.0.0.1:15432:127.0.0.1:5432 -p __PRIMARY_SSH_PORT__ pgtunnel@__PRIMARY_HOST__
Restart=always
RestartSec=300

[Install]
WantedBy=multi-user.target
"""


# psql lancé SANS requête en argument : la requête, et le mot de passe qu'elle
# contient, arrivent par l'entrée standard (`Commande.entree`, 13/10/2026).
_PSQL_STDIN = "sudo docker exec -i postgres-metier psql -U postgres -v ON_ERROR_STOP=1"

# « ALTER sinon CREATE » du rôle de réplication, en un seul bloc SQL.
_SQL_ROLE_REPLICATION = (
    "DO $$\n"
    "BEGIN\n"
    "  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'replicator') THEN\n"
    "    ALTER ROLE replicator WITH REPLICATION LOGIN PASSWORD '__REPLICA_PASSWORD__';\n"
    "  ELSE\n"
    "    CREATE ROLE replicator WITH REPLICATION LOGIN PASSWORD '__REPLICA_PASSWORD__';\n"
    "  END IF;\n"
    "END\n"
    "$$;\n"
)


def _ecrire(
    chemin: str,
    contenu: str,
    *,
    legende: str = "",
    ecraser: bool = True,
    annotations: tuple[tuple[str, str], ...] = (),
) -> Commande:
    """Heredoc sous `sudo sh -c` ; `annotations` : lignes expliquées au survol."""
    return commande_ecrire_fichier_sudo(
        chemin, contenu, legende=legende, ecraser=ecraser, annotations=annotations,
    )


def _ecrire_lignes(
    chemin: str,
    lignes: tuple[str, ...],
    *,
    legende: str = "",
    annotations: tuple[tuple[str, str], ...] = (),
) -> Commande:
    """Écrit un fichier système SANS here-document.

    `sudo -S` lit son mot de passe sur l'entrée standard : un `cat <<EOF | sudo
    tee` la lui volerait (CLAUDE.md). Le contenu part donc en **arguments** de
    `printf`, le tout dans un unique `sudo sh -c` — jamais un `sudo` par ligne.
    Le fichier est aussi gardé à part (`fichier`, `contenu_fichier`) : la page
    l'affiche en clair, lignes expliquées, comme une écriture ordinaire.
    """
    args = " ".join(f"'{ligne}'" for ligne in lignes)
    return Commande(
        f"sudo sh -c \"printf '%s\\n' {args} > {chemin}\"", legende=legende,
        fichier=chemin, contenu_fichier="\n".join(lignes) + "\n",
        annotations=annotations,
    )


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="postgresql",
        titre="PostgreSQL via Docker (avec réplica optionnel)",
        description=(
            "### Déployer PostgreSQL sous Docker, puis (au besoin) le répliquer\n\n"
            "Ce parcours installe **PostgreSQL 17** sous forme de conteneur Docker, "
            "avec un accès distant par tunnel [SSH](lexique:ssh).\n\n"
            "Par rapport à une installation système classique, le conteneur simplifie "
            "l'isolation, la persistance des données (`./data`), la gestion des versions "
            "et la maintenance.\n\n"
            "Il se déroule en **deux temps** : d'abord l'**installation** du serveur et "
            "son accès distant, puis, si vous le souhaitez, l'ajout d'un **réplica** "
            "tenu à jour en continu sur un **second serveur**. Une étape marque le "
            "passage de l'un à l'autre ; tant que vous ne l'abordez pas, une seule "
            "connexion suffit.\n\n"
            "Comme dans les autres parcours, **survolez les mots en bleu** des commandes "
            "et les lignes surlignées des fichiers écrits : chacun s'explique."
        ),
        etapes=(
            # ══════════════════════════════════════════════════════════════════
            #  PARTIE 1 — INSTALLATION DU SERVEUR PRIMAIRE
            # ══════════════════════════════════════════════════════════════════
            # ══ 1. Vérification des prérequis Docker ═══════════════════════
            Etape(
                etape_id="prerequis_docker",
                titre="Vérifier la présence de Docker",
                section="Installer PostgreSQL",
                essentiel=(
                    "On vérifie que [Docker](lexique:docker) et le dossier des stacks sont "
                    "en place : [PostgreSQL](lexique:postgresql) va tourner dans un "
                    "conteneur, rangé comme les autres applications. Rien n'est modifié."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "PostgreSQL, le système de bases de données, sera exécuté dans un "
                    "[conteneur](lexique:conteneur) Docker et rangé dans le dossier des "
                    "stacks (`__STACKS_DIR__`), comme vos autres applications. Le bouton "
                    "« Vérifier » regarde seulement si Docker répond et si ce dossier "
                    "existe.\n\n"
                    "S'il échoue, faites d'abord le parcours « 2 - Débuter un serveur avec "
                    "Docker »."
                ),
                aide_echec=(
                    "Docker ou le dossier des stacks manque. Déroulez le parcours « 2 - "
                    "Débuter un serveur avec Docker » : il installe Docker et crée "
                    "`__STACKS_DIR__`."
                ),
                bilan=(
                    "Docker et le dossier des stacks sont présents. Le terrain est prêt pour "
                    "déployer la base de données."
                ),
                check="command -v docker && test -d __STACKS_DIR__",
                commandes=(),
            ),
            # ══ 2. Déploiement de la stack PostgreSQL ══════════════════════
            Etape(
                etape_id="deployer_postgres",
                titre="Déployer la stack PostgreSQL",
                requiert=("prerequis_docker",),
                essentiel=(
                    "On installe [PostgreSQL](lexique:postgresql) 17 dans un conteneur. "
                    "La base n'écoute **que sur le serveur** "
                    "([adresse d'écoute](lexique:adresse-ecoute)) : pour l'atteindre "
                    "d'ailleurs, on passera par un tunnel [SSH](lexique:ssh), jamais par "
                    "un [port](lexique:port) ouvert."
                ),
                explication=(
                    "### Pourquoi dans un conteneur ?\n\n"
                    "Le conteneur isole PostgreSQL du reste du serveur, fixe sa version "
                    "(`17`) et garde ses données dans le dossier de la stack (`./data`) : "
                    "on peut le mettre à jour ou le recréer sans les perdre.\n\n"
                    "### Ce que montre son `compose.yaml`\n\n"
                    "Survolez ses lignes dans « Ce qui va se passer ». Trois points "
                    "comptent :\n\n"
                    "- **`127.0.0.1:5432`** : la base n'est joignable que depuis le serveur "
                    "lui-même. Un port Docker ouvert sur toutes les adresses passerait "
                    "**au-dessus** du pare-feu : un `5432:5432` serait joignable même "
                    "« pare-feu actif ». L'accès distant passera par un tunnel SSH ;\n"
                    "- **le mot de passe** du compte `postgres` est généré par "
                    "l'application ;\n"
                    "- **les réglages `command:`** préparent la base à alimenter un jour "
                    "un réplica (voir « Pour aller plus loin »).\n\n"
                    "Un **coût** à connaître : PostgreSQL garde jusqu'à 512 Mo de journaux "
                    "pour un éventuel réplica (`wal_keep_size`)."
                ),
                aller_plus_loin=(
                    "### Les options WAL, dès l'installation\n\n"
                    "Le bloc `command:` active [`wal_level=replica`](lexique:wal), "
                    "`max_wal_senders` et `max_replication_slots`. On les pose **dès le "
                    "déploiement** pour que la base puisse servir de [primaire](lexique:primary) "
                    "à un [réplica](lexique:replica) plus tard, sans redémarrage le moment venu. "
                    "Tant qu'aucun réplica n'existe, ces réglages ne coûtent quasiment rien."
                ),
                aide_echec=(
                    "Si la base ne démarre pas :\n\n"
                    "- consultez `sudo docker logs postgres-metier` ;\n"
                    "- vérifiez que le port 5432 n'est pas déjà pris par un autre PostgreSQL ;\n"
                    "- vérifiez que le dossier `./data` est accessible en écriture.\n\n"
                    "Au premier lancement, l'initialisation du cluster prend quelques secondes."
                ),
                bilan=(
                    "PostgreSQL tourne dans son conteneur, ses données rangées sur l'hôte dans "
                    "`./data`. La base répond à `pg_isready` et n'est joignable que depuis le "
                    "serveur lui-même."
                ),
                check=stack_en_marche("postgres", "postgres-metier"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/postgres",
                        legende="Crée le dossier dédié à la stack PostgreSQL.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/postgres/compose.yaml", _COMPOSE_POSTGRES,
                        ecraser=False,
                        legende="Écrit la recette de PostgreSQL, sauf si elle existe déjà.",
                        annotations=_ANNOTATIONS_COMPOSE_POSTGRES,
                    ),
                    Commande(
                        "sudo docker compose -f __STACKS_DIR__/postgres/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre PostgreSQL.",
                    ),
                ),
                verification="sudo docker exec postgres-metier pg_isready -U postgres",
            ),
            # ══ 2bis. Déclarer PostgreSQL dans les sauvegardes ══════════════
            Etape(
                etape_id="postgres_backup",
                titre="Déclarer PostgreSQL dans les sauvegardes",
                type="speciale",
                action_id="declarer_backup_postgres_metier",
                requiert=("deployer_postgres",),
                essentiel=(
                    "On ajoute PostgreSQL à la liste de ce qu'il faut sauvegarder (page "
                    "**Sauvegardes**, onglet **Mes applications**). Ainsi, la sauvegarde "
                    "automatique le couvrira dès que vous l'activerez. Rien n'est exécuté "
                    "sur le serveur."
                ),
                explication=(
                    "### Ce qui est couvert\n\n"
                    "Une copie complète du **primaire** (`pg_dumpall` : toutes les bases "
                    "et tous les rôles). Le réplica, lui, n'est jamais sauvegardé : c'est "
                    "déjà une copie du primaire, le sauvegarder reviendrait à sauvegarder "
                    "une sauvegarde.\n\n"
                    "Rien ne se sauvegarde tout seul tant que vous n'avez pas activé la "
                    "sauvegarde automatique (page **Sauvegardes**, onglet **Planning**) ou lancé "
                    "une sauvegarde manuelle. Ajustez ou retirez cette source à tout moment "
                    "depuis la page **Sauvegardes**."
                ),
                bilan="PostgreSQL est déclaré dans **Sauvegardes**.",
            ),
            # ══ 3. Vérification de la configuration Primaire / WAL ═════════
            Etape(
                etape_id="verifier_reglages_wal",
                titre="Vérifier la configuration du primaire (WAL)",
                requiert=("deployer_postgres",),
                essentiel=(
                    "On vérifie que la base tient ses journaux de transactions "
                    "([WAL](lexique:wal)) au niveau `replica`. C'est ce qui permettra, plus "
                    "tard, d'ajouter un [réplica](lexique:replica) sans rien redémarrer."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "PostgreSQL note chaque écriture dans des journaux, les WAL, avant de "
                    "l'appliquer. Un réplica se tient à jour en lisant ces journaux : encore "
                    "faut-il qu'ils contiennent assez d'informations. C'est le rôle du "
                    "réglage `wal_level=replica`, posé dans le `compose.yaml` à l'étape "
                    "précédente.\n\n"
                    "La commande affiche les trois réglages ; le bouton « Vérifier » "
                    "regarde que le premier vaut bien `replica`."
                ),
                aller_plus_loin=(
                    "### Que disent les trois réglages ?\n\n"
                    "- `wal_level=replica` : la base journalise assez d'informations pour "
                    "alimenter une [réplication](lexique:replication) physique ;\n"
                    "- `max_wal_senders` : le nombre de flux WAL sortants simultanés "
                    "(un par réplica, plus une marge pour `pg_basebackup`) ;\n"
                    "- `max_replication_slots` : le nombre d'emplacements de réplication, qui "
                    "évitent au [primaire](lexique:primary) de recycler un WAL pas encore "
                    "consommé par un réplica."
                ),
                aide_echec=(
                    "Si `wal_level` n'est pas `replica`, c'est que le conteneur tourne sans le "
                    "bloc `command:` du compose. Vérifiez `__STACKS_DIR__/postgres/compose.yaml`, "
                    "puis relancez `docker compose up -d` pour recréer le conteneur."
                ),
                bilan=(
                    "Le primaire journalise ses écritures au niveau `replica`. Il est "
                    "techniquement prêt à alimenter un réplica."
                ),
                check='sudo docker exec postgres-metier psql -U postgres -tAc "SHOW wal_level;" | grep -qx replica',
                commandes=(
                    Commande(
                        'sudo docker exec postgres-metier psql -U postgres -c '
                        '"SHOW wal_level; SHOW max_wal_senders; SHOW max_replication_slots;"',
                        legende="Affiche les trois réglages WAL qui préparent la réplication.",
                    ),
                ),
                verification='sudo docker exec postgres-metier psql -U postgres -tAc "SELECT version();"',
            ),
            # ══ 4. Compte système dédié au tunnel ══════════════════════════
            Etape(
                etape_id="compte_tunnel",
                titre="Créer le compte SSH restreint (accès distant)",
                section="Accès distant par tunnel (optionnel)",
                requiert=("deployer_postgres",),
                optionnelle=True,
                essentiel=(
                    "On crée un compte système, `pgtunnel`, qui ne sait faire qu'une chose : "
                    "porter un tunnel [SSH](lexique:ssh) jusqu'à la base. Il permettra de "
                    "consulter la base depuis un autre poste **sans ouvrir de "
                    "[port](lexique:port)**. Il n'a ni session ni mot de passe, et servira "
                    "aussi au réplica, plus bas."
                ),
                explication=(
                    "### Pourquoi un compte à part ?\n\n"
                    "Pour consulter la base depuis un autre poste (DBeaver, pgAdmin, un "
                    "script), deux mauvaises réponses sont courantes : **ouvrir le port "
                    "5432** sur le réseau, ou **prêter votre compte SSH**, qui a une "
                    "session et `sudo`. La bonne réponse est un compte qui ne peut "
                    "**que** porter un tunnel vers la base.\n\n"
                    "### Ce que font les commandes\n\n"
                    f"Elles créent `{COMPTE_TUNNEL}` **sans session** (`nologin` : même si sa "
                    "clé fuyait, personne n'obtiendrait de terminal), verrouillent son mot "
                    "de passe (il n'entrera que par une clé), puis préparent son dossier "
                    "`.ssh` avec les droits stricts que SSH exige. Survolez leurs mots en "
                    "bleu pour le détail. Toutes sont rejouables : un compte déjà là n'est "
                    "pas recréé.\n\n"
                    "*Un tunnel n'a pas besoin de session : `ssh -N` n'en demande jamais.*"
                ),
                aide_echec=(
                    "Si la création échoue, vérifiez que vous disposez bien des droits "
                    "administrateur (`sudo`). Les commandes sont **rejouables** : un compte "
                    "déjà présent n'est pas recréé, l'étape peut être relancée sans risque."
                ),
                bilan=(
                    "Le compte `pgtunnel` existe, sans shell et sans mot de passe utilisable. "
                    "Il ne pourra servir qu'à porter un tunnel une fois sa clé installée."
                ),
                check=f"getent passwd {COMPTE_TUNNEL} | grep -q nologin",
                commandes=(
                    Commande(
                        f"sudo sh -c 'id -u {COMPTE_TUNNEL} >/dev/null 2>&1 || "
                        f'useradd --create-home --shell /usr/sbin/nologin '
                        f'--comment "Tunnel SSH vers PostgreSQL" {COMPTE_TUNNEL}\'',
                        lisible=_LISIBLE_COMPTE_TUNNEL,
                        legende="Crée le compte pgtunnel sans shell (commande rejouable).",
                    ),
                    Commande(
                        f"sudo passwd --lock {COMPTE_TUNNEL}",
                        legende="Verrouille le mot de passe : ce compte n'entre que par sa clé.",
                    ),
                    Commande(
                        f"sudo install -d -m 700 -o {COMPTE_TUNNEL} -g {COMPTE_TUNNEL} "
                        f"/home/{COMPTE_TUNNEL}/.ssh",
                        legende="Prépare son dossier .ssh avec des droits stricts (700).",
                    ),
                ),
                verification=f"getent passwd {COMPTE_TUNNEL}",
            ),
            # ══ 5. Clé publique du poste client (action locale) ════════════
            Etape(
                etape_id="cle_tunnel",
                titre="Créer et autoriser la clé du tunnel",
                type="speciale",
                action_id="installer_cle_tunnel",
                # Écrit sur le serveur, sans fenêtre (pas de risque d'accès) : l'aperçu
                # des commandes se lit dans « Ce que l'appli va faire » (apercu_speciales).
                requiert=("compte_tunnel",),
                optionnelle=True,
                essentiel=(
                    "On crée une [clé SSH](lexique:cle-ssh) dédiée à ce PC (`~/.ssh/gestionnaire_serveur/pgtunnel`) "
                    "et on autorise sa moitié publique sur le compte `pgtunnel`, limitée à "
                    "la **seule** [redirection](lexique:redirection-de-port) vers la base. "
                    "La clé privée ne quitte jamais ce PC."
                ),
                explication=(
                    "### Pourquoi une clé ?\n\n"
                    "Le compte `pgtunnel` n'a pas de mot de passe utilisable : la clé est "
                    "le **seul** moyen d'entrer, et elle ne se devine pas.\n\n"
                    "### Ce que fait cette étape\n\n"
                    "Elle crée une paire de clés dédiée dans le dossier `cles` du "
                    "programme, sous le nom `pgtunnel` (et `pgtunnel.pub`). Si elle existe "
                    "déjà, elle est réutilisée : aucune clé privée n'est jamais écrasée. "
                    "Sa moitié publique est inscrite dans "
                    f"`/home/{COMPTE_TUNNEL}/.ssh/authorized_keys`, **précédée d'options "
                    "qui la brident** :\n\n"
                    f"> `{OPTIONS_CLE_TUNNEL}`\n\n"
                    "- `restrict` : tout est interdit (session, terminal, relais…), y "
                    "compris ce que les futures versions de SSH ajouteront ;\n"
                    "- `port-forwarding` et `permitopen=\"127.0.0.1:5432\"` : on rouvre "
                    "**la seule** redirection utile, vers la base. Cette clé ne peut ouvrir "
                    "aucun autre port.\n\n"
                    "Pour révoquer cet accès un jour, il suffira de supprimer sa ligne de "
                    "ce fichier."
                ),
                aide_echec=(
                    "Si la génération échoue, vérifiez que le dossier `cles` situé à côté du "
                    "programme est accessible en écriture. Ne déplacez pas seulement le "
                    "fichier `.pub` : le tunnel utilise le fichier privé `pgtunnel`, sans "
                    "extension."
                ),
                bilan=(
                    "La clé publique du poste client est autorisée, verrouillée sur la seule "
                    "redirection utile. Pour révoquer cet accès plus tard, il suffira de "
                    "supprimer sa ligne du fichier `authorized_keys`."
                ),
                check=(
                    f"sudo grep -Eq 'permitopen=\"127[.]0[.]0[.]1:5432\".* {NOM_CLE_TUNNEL_CLIENT}$' "
                    f"/home/{COMPTE_TUNNEL}/.ssh/authorized_keys"
                ),
                # Rejouée après l'action : l'étape ne réussit que si le serveur
                # montre le résultat (02/01/2027, comme les autres étapes qui ont
                # perdu leur fenêtre).
                verification=(
                    f"sudo grep -Eq 'permitopen=\"127[.]0[.]0[.]1:5432\".* {NOM_CLE_TUNNEL_CLIENT}$' "
                    f"/home/{COMPTE_TUNNEL}/.ssh/authorized_keys"
                ),
            ),
            # ══ 6. Second verrou : drop-in sshd ════════════════════════════
            Etape(
                etape_id="sshd_tunnel",
                titre="Verrouiller le compte côté serveur SSH",
                requiert=("compte_tunnel", "cle_tunnel"),
                optionnelle=True,
                essentiel=(
                    "On pose un second verrou, côté serveur [SSH](lexique:ssh) : un réglage "
                    "qui limite `pgtunnel` à la seule redirection vers la base, quelles que "
                    "soient les options de sa clé. Deux serrures indépendantes valent mieux "
                    "qu'une."
                ),
                explication=(
                    "### Pourquoi un second verrou ?\n\n"
                    "Les options de l'étape précédente vivent dans un fichier que le compte "
                    "`pgtunnel` possède. Ici, on pose le même verrou **à un endroit qu'il ne "
                    "peut pas atteindre** : la configuration du serveur SSH.\n\n"
                    "### Ce que font les commandes\n\n"
                    f"1. **Écrire le réglage** dans un petit fichier à part (`{_DROPIN_SSHD}`, "
                    "affiché en clair : survolez ses lignes). Pour revenir en arrière, il "
                    "suffit de le supprimer. Sa dernière ligne, `Match all`, est vitale : "
                    "sans elle, tout le serveur hériterait des restrictions du compte.\n"
                    "2. **Vérifier** la configuration (`sshd -t`) : en cas d'erreur, on "
                    "s'arrête là et rien n'est appliqué.\n"
                    "3. **Appliquer** (`systemctl reload ssh`) sans couper les connexions en "
                    "cours, dont celle de l'application."
                ),
                aide_echec=(
                    "Cette étape est protégée : la configuration n'est rechargée qu'après "
                    "validation par `sshd -t`.\n\n"
                    "Si elle échoue :\n\n"
                    "- ne déconnectez pas l'application : sa connexion en cours reste "
                    "votre accès pour corriger ;\n"
                    "- lisez le message de `sshd -t` (souvent une erreur de syntaxe) ;\n"
                    f"- au besoin, supprimez `{_DROPIN_SSHD}` pour revenir à l'état "
                    "précédent."
                ),
                bilan=(
                    "Le serveur SSH restreint désormais le compte `pgtunnel` à la seule "
                    "redirection vers PostgreSQL, en plus des options de sa clé. Le tunnel "
                    "tient sur deux verrous indépendants."
                ),
                check=(
                    f"sudo sshd -T -C user={COMPTE_TUNNEL},addr=127.0.0.1 2>/dev/null "
                    '| grep -qi "^permitopen 127.0.0.1:5432"'
                ),
                commandes=(
                    _ecrire_lignes(
                        _DROPIN_SSHD, _CONF_SSHD_TUNNEL,
                        legende="Écrit le réglage SSH qui restreint le compte de tunnel.",
                        annotations=_ANNOTATIONS_SSHD_TUNNEL,
                    ),
                    Commande(
                        "sudo sshd -t",
                        legende="Valide la configuration SSH avant de l'appliquer.",
                    ),
                    Commande(
                        "sudo systemctl reload ssh",
                        legende="Recharge SSH sans couper les connexions en cours.",
                    ),
                ),
                verification=(
                    f"sudo sshd -T -C user={COMPTE_TUNNEL},addr=127.0.0.1 2>/dev/null "
                    '| grep -qi "^permitopen 127.0.0.1:5432"'
                ),
            ),
            # ══ 7. Rôle PostgreSQL à droits limités ════════════════════════
            Etape(
                etape_id="role_consultation",
                titre="Créer un rôle PostgreSQL en lecture seule",
                requiert=("deployer_postgres",),
                optionnelle=True,
                essentiel=(
                    "On crée un rôle [PostgreSQL](lexique:postgresql) en **lecture seule**, "
                    f"`{_ROLE_LECTURE}`. Le tunnel limite qui **arrive** ; ce rôle limite ce "
                    "qu'on peut **faire** une fois dans la base. Un accès distant ne doit "
                    "jamais déboucher sur le compte tout-puissant `postgres`."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Un tunnel impeccable qui débouche sur `postgres`, le superutilisateur, "
                    "ne protège rien : la personne au bout pourrait tout effacer.\n\n"
                    "### Ce que font les commandes\n\n"
                    f"Créer le rôle `{_ROLE_LECTURE}`, sans aucun droit d'administration, "
                    "puis lui donner le strict nécessaire : se connecter, voir le schéma "
                    "`public`, **lire** ses tables, y compris celles créées plus tard (le "
                    "`ALTER DEFAULT PRIVILEGES`, l'oubli classique).\n\n"
                    "### Son mot de passe\n\n"
                    "Généré par l'application : `__ALEA__`. **Notez-le maintenant** : il "
                    "n'est enregistré nulle part. Il part vers PostgreSQL par l'entrée "
                    "standard de `psql`, jamais dans la commande : il n'apparaît donc ni "
                    "dans le journal de l'application, ni dans la liste des programmes du "
                    "serveur. Contrepartie : si vous le perdez, il faudra en reposer un "
                    "(`ALTER ROLE`).\n\n"
                    "*Ces droits portent sur la base `postgres`. Quand vous créerez la base "
                    "de votre application, rejouez les `GRANT` avec son nom (page "
                    "**Postgres** de l'application).*"
                ),
                aide_echec=(
                    "Si la création échoue :\n\n"
                    "- la base n'est peut-être pas encore prête — réessayez après quelques "
                    "secondes (`pg_isready`) ;\n"
                    "- `ON_ERROR_STOP=1` arrête au premier problème SQL : lisez le message "
                    "renvoyé par `psql`.\n\n"
                    "Les `GRANT` sont rejouables : relancer l'étape ne casse rien."
                ),
                bilan=(
                    f"Un rôle `{_ROLE_LECTURE}` existe, limité à la lecture. C'est lui "
                    "qu'utiliseront les accès distants par tunnel, jamais le compte "
                    "`postgres`."
                ),
                check=(
                    "sudo docker exec postgres-metier psql -U postgres -tAc "
                    f"\"SELECT 1 FROM pg_roles WHERE rolname='{_ROLE_LECTURE}'\" | grep -qx 1"
                ),
                commandes=(
                    # Le mot de passe voyage dans la requête, sur l'ENTRÉE STANDARD
                    # de psql (`Commande.entree`) : ni dans la commande, ni au
                    # journal, ni dans `ps` (13/10/2026).
                    Commande(
                        _PSQL_STDIN,
                        entree=(
                            f"CREATE ROLE {_ROLE_LECTURE} LOGIN PASSWORD '__ALEA__' "
                            "NOSUPERUSER NOCREATEDB NOCREATEROLE;\n"
                        ),
                        legende=(
                            "Crée le rôle de consultation, sans aucun droit "
                            "d'administration (requête et mot de passe par l'entrée standard)."
                        ),
                    ),
                    Commande(
                        "sudo docker exec postgres-metier psql -U postgres "
                        "-v ON_ERROR_STOP=1 -c "
                        f'"GRANT CONNECT ON DATABASE postgres TO {_ROLE_LECTURE};"',
                        legende="Autorise le rôle à se connecter à la base.",
                    ),
                    Commande(
                        "sudo docker exec postgres-metier psql -U postgres -d postgres "
                        "-v ON_ERROR_STOP=1 -c "
                        f'"GRANT USAGE ON SCHEMA public TO {_ROLE_LECTURE}; '
                        f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {_ROLE_LECTURE}; "
                        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
                        f'GRANT SELECT ON TABLES TO {_ROLE_LECTURE};"',
                        legende="Donne la lecture seule, y compris sur les tables créées plus tard.",
                    ),
                ),
                verification=(
                    "sudo docker exec postgres-metier psql -U postgres -tAc "
                    '"SELECT rolname, rolsuper, rolcreatedb FROM pg_roles '
                    f"WHERE rolname='{_ROLE_LECTURE}'\""
                ),
            ),
            # ══ 8. Essai depuis le poste client (manuelle) ═════════════════
            Etape(
                etape_id="essai_tunnel",
                titre="Essayer le tunnel depuis le poste client",
                type="manuelle",
                optionnelle=True,
                essentiel=(
                    "On essaie le tunnel depuis ce PC : on l'ouvre avec la clé "
                    "`pgtunnel` de ce PC, puis on se connecte à la base sur `localhost:5433`. "
                    "**Deux essais doivent échouer** (ouvrir une session, écrire dans la "
                    "base) : c'est la preuve que les verrous tiennent."
                ),
                bilan=(
                    "Vous avez validé l'accès distant par tunnel et confirmé que ni le shell "
                    "ni l'écriture ne sont possibles. L'accès est à la fois fonctionnel et "
                    "verrouillé."
                ),
                explication=(
                    "### Où faire ces essais ?\n\n"
                    "**Sur ce PC**, qui possède la clé créée à l'étape « Créer et autoriser "
                    "la clé du tunnel » (`__CLE_TUNNEL_CLIENT__`), dans un terminal "
                    "(PowerShell sous Windows). Pas depuis le serveur réplica : il a sa "
                    "propre clé, et un service s'occupe de son tunnel. Le message "
                    "`Identity file … not accessible` signifie que vous êtes sur la "
                    "mauvaise machine.\n\n"
                    "### Les étapes\n\n"
                    "1. Ouvrir le tunnel ; il reste ouvert tant que la fenêtre vit :\n\n"
                    f'> `ssh -N -p __PORT__ -i "__CLE_TUNNEL_CLIENT__" '
                    f"-L 5433:127.0.0.1:5432 {COMPTE_TUNNEL}@__HOST__`\n\n"
                    "   - `-N` : « aucune commande, juste le tunnel » (indispensable : le "
                    "compte n'a pas de shell) ;\n"
                    "   - `-p __PORT__` : le **port SSH du serveur**, celui que vous avez "
                    "saisi dans la méthode de connexion. Sans lui, `ssh` tente le port 22 "
                    "et échoue si SSH écoute ailleurs ;\n"
                    "   - `-i __CLE_TUNNEL_CLIENT__` : la **clé privée** dont la moitié publique "
                    "a été autorisée à l'étape « Créer et autoriser la clé du tunnel » (le "
                    "fichier **sans** l'extension `.pub`). Sans `-i`, `ssh` ne propose que "
                    "ses clés par défaut ; le serveur répond alors "
                    "`Permission denied (publickey)` et réclame un mot de passe — que le "
                    "compte `pgtunnel` n'a pas ;\n"
                    "   - le port **5433** est celui du poste client ; 5432 y est souvent "
                    "déjà pris par un PostgreSQL local.\n\n"
                    "2. Dans DBeaver / pgAdmin / psql, se connecter à **`localhost`, port "
                    f"5433**, base `postgres`, utilisateur `{_ROLE_LECTURE}` et le mot de "
                    "passe noté à l'étape précédente. Le trafic passe **chiffré** dans le "
                    "tunnel SSH ; rien n'est exposé sur le réseau.\n\n"
                    "**Deux essais qui doivent échouer** — faites-les, c'est la preuve que "
                    "les verrous tiennent :\n\n"
                    f'- `ssh -p __PORT__ -i "__CLE_TUNNEL_CLIENT__" {COMPTE_TUNNEL}@__HOST__` '
                    "(sans `-N`) → refusé, pas de shell ;\n"
                    f"- une écriture (`CREATE TABLE …`) avec `{_ROLE_LECTURE}` → "
                    "« permission denied ».\n\n"
                    "**Pour révoquer cet accès :** supprimez la ligne correspondante de "
                    f"`/home/{COMPTE_TUNNEL}/.ssh/authorized_keys`. L'accès tombe à la "
                    "seconde suivante, sans toucher au reste."
                ),
                aide_echec=(
                    "**`Permission denied (publickey,password)` puis une demande de mot "
                    "de passe :** le serveur n'a pas accepté votre clé. Le compte "
                    "`pgtunnel` **n'a aucun mot de passe** — si `ssh` en réclame un, "
                    "c'est toujours que la clé n'a pas été proposée ou pas reconnue ; "
                    "ne cherchez pas de mot de passe, corrigez la clé :\n\n"
                    "- ajoutez `-i \"__CLE_TUNNEL_CLIENT__\"` en pointant la **clé privée** dont "
                    "la moitié publique a été autorisée à l'étape « Créer et autoriser la "
                    "clé du tunnel » ;\n"
                    "- vérifiez `-p __PORT__` : ce doit être le port SSH réel du serveur, "
                    "le même que dans la méthode de connexion (souvent **pas** 22) ;\n"
                    "- vérifiez que l'étape « Créer et autoriser la clé du tunnel » est "
                    "bien au vert, et au besoin relancez-la : c'est elle qui écrit la "
                    f"clé dans `/home/{COMPTE_TUNNEL}/.ssh/authorized_keys` ;\n"
                    "- côté serveur, `sudo tail -n 5 /var/log/auth.log` au moment de "
                    "l'essai indique souvent la cause exacte (droits du dossier `.ssh`, "
                    "clé absente, option refusée)."
                ),
            ),
            # ══════════════════════════════════════════════════════════════════
            #  PARTIE 2 — AJOUTER UN RÉPLICA (OPTIONNEL, SECOND SERVEUR REQUIS)
            # ══════════════════════════════════════════════════════════════════
            # ══ 9. La couture : jalon de bascule ═══════════════════════════
            Etape(
                etape_id="jalon_replica",
                titre="Installation terminée : ajouter un réplica ?",
                type="manuelle",
                optionnelle=True,
                section="Ajouter un réplica (second serveur requis)",
                essentiel=(
                    "**Votre serveur [PostgreSQL](lexique:postgresql) est installé.** La "
                    "suite est facultative : elle ajoute un [réplica](lexique:replica), une "
                    "copie tenue à jour en continu sur un **second serveur**, pour repartir "
                    "vite si le premier tombe. **Une base existante à importer ? C'est "
                    "maintenant**, avant le réplica : voir « En détail »."
                ),
                bilan=(
                    "Prise en main de l'instance primaire validée. Vous pouvez vous arrêter "
                    "ici, ou dérouler la partie réplica ci-dessous."
                ),
                explication=(
                    "**Ce qui se joue à partir d'ici.** La [réplication](lexique:replication) "
                    "physique tient une copie de votre base, à l'identique et en continu, sur "
                    "un **deuxième serveur** — de quoi repartir vite si le premier tombe.\n\n"
                    "### Vous avez une sauvegarde à restaurer ? Faites-le maintenant\n\n"
                    "Si ce serveur doit reprendre les données d'une base existante (un dump "
                    "que vous avez sous la main), **importez-les avant de dérouler la suite**. "
                    "Ce n'est pas une préférence de rangement, c'est ce qui vous évitera une "
                    "reprise :\n\n"
                    "- **importer maintenant** : le clone qui construit le réplica "
                    "(`pg_basebackup`, plus bas) recopie le cluster **tel qu'il est**. Le "
                    "réplica naît déjà rempli, et il n'y a rien à rattraper ;\n"
                    "- **importer après** : le réplica devra rattraper tout l'import en "
                    "lisant les [journaux de transactions](lexique:wal) du primaire. Or "
                    "celui-ci n'en garde que 512 Mo (`wal_keep_size`). Sur une base "
                    "volumineuse, le réplica décroche, le primaire recycle des journaux "
                    "qu'il n'a pas encore lus, et la réplication casse "
                    "(*requested WAL segment has already been removed*) — il faut alors "
                    "refaire le clone.\n\n"
                    "L'import se fait **sur le primaire uniquement** : le réplica est en "
                    "lecture seule, et tout ce que vous écrivez sur le primaire lui arrive "
                    "tout seul. Depuis un terminal sur le primaire, en adaptant les noms :\n\n"
                    "```bash\n"
                    "sudo docker exec postgres-metier psql -U postgres -c \"CREATE DATABASE ma_base;\"\n"
                    "sudo docker exec -i postgres-metier psql -U postgres -d ma_base < ma_sauvegarde.sql\n"
                    "```\n\n"
                    "*(Dump au format `custom` ? Remplacez la seconde ligne par "
                    "`pg_restore -U postgres -d ma_base --clean --if-exists`.)*\n\n"
                    "Deux points à ne pas oublier ensuite : rejouez les `GRANT` du rôle "
                    "`consultation` sur **cette** base (ceux de l'étape « rôle en lecture "
                    "seule » ne portent que sur la base `postgres`) ; et si votre dump est "
                    "un `pg_dumpall`, il contient aussi les **rôles** — un `ALTER ROLE` sur "
                    "`replicator` venu du dump écraserait son mot de passe et casserait la "
                    "réplication. Dans le doute, préférez un `pg_dump` de la seule base.\n\n"
                    "*Trop tard, le réplica tourne déjà ?* Rien n'est perdu : importez quand "
                    "même, puis videz `__STACKS_DIR__/postgres-replica/data` et rejouez les "
                    "étapes « Effectuer le clone initial » et « Démarrer le conteneur "
                    "Réplica ».\n\n"
                    "### Ce qu'il vous faut pour la suite\n\n"
                    "**Une seconde machine.** Renseignez-la dans l'onglet "
                    "**« Serveur Réplica »** (en haut à gauche) et connectez-vous-y : les "
                    "étapes suivantes s'exécutent tantôt sur le [Primaire], tantôt sur le "
                    "[Réplica] — chacune l'indique par un badge. Tant que le réplica n'est pas "
                    "connecté, l'assistant vous le rappellera au moment d'exécuter une étape "
                    "qui le concerne.\n\n"
                    "Bonne nouvelle : le réplica rejoint le primaire par le **même tunnel "
                    "[SSH](lexique:ssh)** (compte `pgtunnel`) que l'accès client. La base "
                    "**reste publiée sur `127.0.0.1`** : rien à ré-exposer, aucun port à "
                    "ouvrir sur la box.\n\n"
                    "*Si vous ne voulez pas de réplica, ignorez simplement cette étape et la "
                    "suite : votre installation est complète.*"
                ),
            ),
            # ══ 10. S'assurer que le compte de tunnel existe (primaire) ════
            Etape(
                etape_id="preparer_tunnel_primaire",
                titre="Préparer le compte de tunnel sur le primaire",
                cible="primaire",
                section="Réplica : préparer le primaire",
                requiert=("verifier_reglages_wal",),
                essentiel=(
                    "On s'assure que le compte `pgtunnel` existe sur le primaire : le réplica"
                    " le rejoindra par ce compte restreint, sans session ni mot de passe, qui"
                    " ne sait que porter un tunnel vers la base."
                ),
                explication=(
                    "**Pourquoi ?** Plutôt que d'ouvrir 5432 sur le réseau (un port Docker "
                    "publié passe **au-dessus d'[ufw](lexique:ufw)**), le réplica rejoindra "
                    "le primaire par un tunnel [SSH](lexique:ssh). Ce tunnel emprunte le "
                    "**même compte restreint** que l'accès client : `pgtunnel`.\n\n"
                    "Les commandes sont les mêmes que pour l'accès distant : un compte "
                    "**sans session**, au mot de passe **verrouillé**, avec un dossier "
                    "`.ssh` aux droits stricts. Toutes sont **rejouables** : un compte déjà "
                    "là n'est pas recréé.\n\n"
                    "*Si vous aviez déjà déroulé la section « Accès distant » plus haut, "
                    "`pgtunnel` est déjà là : l'étape se lit « déjà fait ».*"
                ),
                aide_echec=(
                    "Si la création échoue, vérifiez vos droits `sudo` sur le primaire. Les "
                    "commandes sont rejouables : relancer l'étape est sans risque."
                ),
                bilan=(
                    f"Le compte `{COMPTE_TUNNEL}` existe sur le primaire, sans shell ni mot "
                    "de passe utilisable — prêt à recevoir la clé du réplica."
                ),
                check=f"getent passwd {COMPTE_TUNNEL} | grep -q nologin",
                commandes=(
                    Commande(
                        f"sudo sh -c 'id -u {COMPTE_TUNNEL} >/dev/null 2>&1 || "
                        f'useradd --create-home --shell /usr/sbin/nologin '
                        f'--comment "Tunnel SSH vers PostgreSQL" {COMPTE_TUNNEL}\'',
                        lisible=_LISIBLE_COMPTE_TUNNEL,
                        legende="Crée le compte pgtunnel sans shell (commande rejouable).",
                    ),
                    Commande(
                        f"sudo passwd --lock {COMPTE_TUNNEL}",
                        legende="Verrouille le mot de passe : ce compte n'entre que par sa clé.",
                    ),
                    Commande(
                        f"sudo install -d -m 700 -o {COMPTE_TUNNEL} -g {COMPTE_TUNNEL} "
                        f"/home/{COMPTE_TUNNEL}/.ssh",
                        legende="Prépare son dossier .ssh avec des droits stricts (700).",
                    ),
                ),
                verification=f"getent passwd {COMPTE_TUNNEL}",
            ),
            # ══ 11. Rôle de réplication sur le primaire ════════════════════
            Etape(
                etape_id="creer_role_replication",
                titre="Créer le rôle de réplication",
                cible="primaire",
                requiert=("verifier_reglages_wal",),
                essentiel=(
                    "On crée (ou on remet à jour) le rôle `replicator`, le compte PostgreSQL "
                    "avec lequel le [réplica](lexique:replica) s'identifie auprès du "
                    "[primaire](lexique:primary). Son mot de passe est généré par "
                    "l'application, qui le donnera aussi au réplica."
                ),
                explication=(
                    "**Pourquoi ?** Le réplica s'authentifie au niveau PostgreSQL avec un "
                    "rôle dédié doté du privilège `REPLICATION` (distinct du tunnel SSH, qui "
                    "n'est que le transport).\n\n"
                    "Un mot de passe fort (`__REPLICA_PASSWORD__`) est généré par l'assistant "
                    "et partagé de façon sécurisée entre les deux machines.\n\n"
                    "**Cette étape se rejoue à chaque passage**, et ce n'est pas un luxe. "
                    "Ce mot de passe vit en **mémoire vive** : il est régénéré chaque fois "
                    "que l'assistant se reconnecte. Le rôle sur le serveur, lui, garde "
                    "celui avec lequel il a été créé. Déroulez le parcours en plusieurs "
                    "fois — une coupure, un changement de profil, une reconnexion — et les "
                    "deux ne correspondent plus : le clone échoue alors sur un « password "
                    "authentication failed » qui n'a l'air de rien.\n\n"
                    "D'où le remède : la commande est un `ALTER ROLE` **qui repose le mot "
                    "de passe**, avec repli sur `CREATE ROLE` si le rôle n'existe pas "
                    "encore. Elle est rejouable autant de fois qu'il le faut, et l'étape "
                    "ne se déclare jamais « déjà faite » — voir *Aller plus loin* pour "
                    "savoir pourquoi aucune vérification n'est possible ici."
                ),
                aller_plus_loin=(
                    "### Pourquoi ne pas simplement enregistrer ce mot de passe ?\n\n"
                    "Parce qu'il n'a pas à survivre à la session. Le garder en mémoire vive "
                    "et le reposer à chaque passage donne le même résultat sans ajouter un "
                    "secret de plus sur le disque — et un secret qu'on n'écrit pas est un "
                    "secret qu'on ne peut pas se faire voler.\n\n"
                    "Il ne s'affiche nulle part : il part vers PostgreSQL par l'entrée "
                    "standard de `psql`, et vers le clone de la même façon, jamais dans une "
                    "commande ni dans le journal.\n\n"
                    "### Pourquoi cette étape n'a aucune vérification\n\n"
                    "Un mot de passe PostgreSQL ne se relit pas : le serveur n'en garde "
                    "qu'une empreinte. On ne peut donc que **tenter une connexion** — et "
                    "toute tentative lancée depuis le conteneur lui-même retombe sur les "
                    "lignes `trust` que `pg_hba.conf` réserve à `127.0.0.1`, qui acceptent "
                    "**n'importe quel** mot de passe. Une telle vérification passerait au "
                    "vert sans rien prouver, et laisserait l'étape « déjà faite » avec un "
                    "mot de passe périmé — précisément la panne qu'on veut éviter.\n\n"
                    "Plutôt qu'une vérification qui ment, aucune : l'étape s'exécute à "
                    "chaque passage. Un `ALTER ROLE` coûte quelques millisecondes."
                ),
                aide_echec=(
                    "**`password authentication failed for user replicator`** au moment du "
                    "clone : c'est le décalage décrit ci-dessus. Relancez **cette étape** — "
                    "elle repose le mot de passe — puis le clone, **sans vous reconnecter "
                    "entre les deux** (une reconnexion en régénère un nouveau).\n\n"
                    "Si le message persiste, regardez d'où vient réellement le refus :\n\n"
                    "```bash\n"
                    "sudo docker exec postgres-metier cat /var/lib/postgresql/data/pg_hba.conf\n"
                    "```\n\n"
                    "La ligne `host replication replicator samenet md5` doit être présente, "
                    "**sur sa propre ligne**, et le conteneur doit l'avoir rechargée "
                    "(`SELECT pg_reload_conf();`).\n\n"
                    "Autre erreur ? Vérifiez que la base répond (`pg_isready`) et lisez le "
                    "message renvoyé par `psql`."
                ),
                bilan=(
                    "Le rôle `replicator` existe sur le primaire **et** son mot de passe est "
                    "celui que l'assistant utilisera pour le clone. Enchaînez sans vous "
                    "reconnecter."
                ),
                # PAS de `check`, et c'est délibéré (29/08/2026, au prix de deux essais).
                # Un mot de passe ne se relit pas : le serveur n'en garde qu'une empreinte.
                # La seule vérification possible est une tentative de connexion — mais
                # lancée par `docker exec … -h 127.0.0.1`, elle arrive sur les lignes
                # `trust` que `pg_hba.conf` réserve à la loopback, qui acceptent
                # n'importe quel mot de passe. Ce check-là passait donc au vert avec un
                # mot de passe périmé, laissait l'étape « déjà faite », et l'ALTER
                # ci-dessous ne tournait jamais : exactement la panne qu'il prétendait
                # corriger. Un check qui ment est pire que pas de check — l'étape
                # s'exécute donc à chaque passage, ce qui est gratuit et toujours juste.
                commandes=(
                    # « ALTER sinon CREATE », en un seul bloc SQL envoyé sur l'ENTRÉE
                    # STANDARD de psql (13/10/2026) : le mot de passe n'est plus dans la
                    # commande, donc ni au journal ni dans `ps`. L'ALTER d'abord, car
                    # c'est le cas courant (rôle déjà là, mot de passe à resynchroniser).
                    # Le bloc `DO $$ … $$` ne craint plus rien : aucun shell ne lit
                    # l'entrée standard, `$$` n'y est pas remplacé par un PID.
                    Commande(
                        _PSQL_STDIN,
                        entree=_SQL_ROLE_REPLICATION,
                        legende=(
                            "Repose le mot de passe du rôle de réplication, ou crée le rôle "
                            "(requête et mot de passe par l'entrée standard)."
                        ),
                    ),
                ),
            ),
            # ══ 12. Autoriser la réplication tunnelée dans pg_hba.conf ═════
            Etape(
                etape_id="autoriser_replication_hba",
                titre="Autoriser la réplication (pg_hba.conf)",
                cible="primaire",
                requiert=("creer_role_replication",),
                essentiel=(
                    "On autorise le rôle `replicator` à se connecter pour la "
                    "[réplication](lexique:replication), dans le fichier d'accès du primaire "
                    "(`pg_hba.conf`). **Aucun port n'est ouvert** : la connexion arrivera par"
                    " le tunnel."
                ),
                explication=(
                    "**Pourquoi une étape sensible ?** La pseudo-base `replication` n'est "
                    "couverte par aucune règle par défaut : il faut une ligne explicite dans "
                    "`pg_hba.conf`.\n\n"
                    "La connexion du réplica arrive par le **tunnel** : elle débouche sur "
                    "`127.0.0.1:5432` du primaire, puis entre dans le conteneur **depuis la "
                    "passerelle du réseau Docker**. On autorise donc `replicator` depuis "
                    "`samenet` (les sous-réseaux directement connectés au conteneur), et non "
                    "depuis une IP publique. Comme 5432 n'est joignable que par le tunnel "
                    "authentifié, cette portée reste étroite en pratique.\n\n"
                    "La ligne n'est prise en compte qu'après `SELECT pg_reload_conf();`."
                ),
                aide_echec=(
                    "Si l'ajout échoue :\n\n"
                    "- assurez-vous que le conteneur `postgres-metier` tourne ;\n"
                    "- la ligne `pg_hba.conf` n'est active qu'après `SELECT pg_reload_conf();` ;\n"
                    "- en cas de refus au clone, relisez la source exacte dans les journaux "
                    "du primaire et élargissez si besoin la portée (`samenet`)."
                ),
                bilan=(
                    "Le primaire accepte les connexions de réplication du rôle `replicator` "
                    "arrivant par le tunnel, sans qu'aucun port ne soit ouvert sur le réseau."
                ),
                check='sudo docker exec postgres-metier grep -q "host replication replicator samenet" /var/lib/postgresql/data/pg_hba.conf',
                # Rejouée après l'action : l'étape ne réussit que si le serveur
                # montre le résultat (02/01/2027).
                verification='sudo docker exec postgres-metier grep -q "host replication replicator samenet" /var/lib/postgresql/data/pg_hba.conf',
                commandes=(
                    Commande(
                        'sudo docker exec postgres-metier sh -c '
                        '\'echo "host replication replicator samenet md5" >> /var/lib/postgresql/data/pg_hba.conf\'',
                        lisible=(
                            "# Dans le conteneur postgres-metier, ajoute (>>) à la fin de\n"
                            "# pg_hba.conf, le fichier des connexions admises, la ligne :\n"
                            "#   host         une connexion par le réseau\n"
                            "#   replication  pour copier la base (pas pour la lire)\n"
                            "#   replicator   seulement ce rôle\n"
                            "#   samenet      seulement depuis le réseau du conteneur (le tunnel)\n"
                            "#   md5          avec son mot de passe\n"
                            'echo "host replication replicator samenet md5" \\\n'
                            "    >> /var/lib/postgresql/data/pg_hba.conf"
                        ),
                        legende="Autorise la réplication tunnelée dans le pg_hba.conf du primaire.",
                    ),
                    Commande(
                        'sudo docker exec postgres-metier psql -U postgres -c "SELECT pg_reload_conf();"',
                        legende="Recharge la configuration PostgreSQL sans redémarrage.",
                    ),
                ),
            ),
            # ══ 13. Générer la clé du tunnel sur le réplica ════════════════
            Etape(
                etape_id="generer_cle_tunnel",
                titre="Générer la clé du tunnel (sur le réplica)",
                cible="replica",
                section="Réplica : préparer le second serveur",
                essentiel=(
                    "On crée sur le [réplica](lexique:replica) une [clé SSH](lexique:cle-ssh)"
                    " dédiée au tunnel, rangée dans un dossier réservé à l'administrateur. La"
                    " clé privée ne quittera jamais le réplica ; seule sa moitié publique "
                    "sera autorisée sur le primaire."
                ),
                explication=(
                    "**Pourquoi ?** Le tunnel a besoin d'une clé pour s'authentifier auprès "
                    "du compte `pgtunnel` du primaire. Le service systemd du tunnel tourne en "
                    "root ; on range donc la clé dans `/etc/pg-replica-tunnel` (dossier "
                    "`700`, root), qu'il pourra lire.\n\n"
                    "La commande crée la paire de clés `id_tunnel` si elle n'existe pas "
                    "déjà (elle est donc rejouable), sans phrase de passe : le service du "
                    "tunnel doit pouvoir s'en servir seul. L'étape suivante ira chercher "
                    "sa moitié publique toute seule.\n\n"
                    "La clé privée reste sur le réplica ; le primaire ne connaîtra que la "
                    "partie publique."
                ),
                aide_echec=(
                    "Si la génération échoue, vérifiez que `ssh-keygen` est disponible "
                    "(paquet `openssh-client`) et vos droits `sudo`. La commande est "
                    "rejouable."
                ),
                bilan=(
                    "La clé du tunnel existe sur le réplica. L'étape suivante autorise sa "
                    "moitié publique sur le primaire, sans rien à copier."
                ),
                check=f"sudo test -f {_CLE}.pub",
                commandes=(
                    Commande(
                        f"sudo install -d -m 700 {_DIR_CLE}",
                        legende="Crée le dossier root qui abrite la clé du tunnel.",
                    ),
                    Commande(
                        f"sudo sh -c 'test -f {_CLE} || ssh-keygen -t ed25519 -N \"\" "
                        f"-C pg-replica-tunnel -f {_CLE}'",
                        lisible=(
                            "# La clé existe déjà ? On la garde : le primaire l'a peut-être\n"
                            "# déjà autorisée.\n"
                            f"test -f {_CLE} && exit 0\n"
                            "# Sinon : une clé Ed25519, sans phrase de passe (-N \"\") car le\n"
                            "# service du tunnel doit l'utiliser seul ; -C : son étiquette.\n"
                            f"ssh-keygen -t ed25519 -N \"\" -C pg-replica-tunnel -f {_CLE}"
                        ),
                        legende="Crée la clé Ed25519 dédiée au tunnel (rejouable).",
                    ),
                ),
                verification=f"sudo cat {_CLE}.pub",
            ),
            # ══ 14. Autoriser la clé du réplica sur pgtunnel (primaire) ════
            Etape(
                etape_id="autoriser_cle_tunnel",
                titre="Autoriser la clé du réplica sur le primaire",
                cible="primaire",
                type="speciale",
                action_id="autoriser_cle_replica",
                # Écrit sur le serveur, sans fenêtre (pas de risque d'accès) : l'aperçu
                # des commandes se lit dans « Ce que l'appli va faire » (apercu_speciales).
                requiert=("preparer_tunnel_primaire", "generer_cle_tunnel"),
                essentiel=(
                    "On autorise la [clé publique](lexique:cle-ssh) **du réplica** sur le "
                    "compte `pgtunnel` du primaire, limitée à la **seule** "
                    "[redirection](lexique:redirection-de-port) vers la base. Rien à copier à"
                    " la main : l'application va la chercher sur le réplica."
                ),
                explication=(
                    "**Ce que fait cette étape :** elle lit toute seule la clé publique "
                    f"générée à l'étape précédente (`{CLE_TUNNEL_REPLICA}.pub`, **sur le "
                    "réplica**), puis l'écrit dans l'`authorized_keys` de `pgtunnel` **sur "
                    "le primaire**, précédée de ses options de restriction :\n\n"
                    "- `restrict` : tout est interdit (shell, agent, X11, terminal) ;\n"
                    "- `port-forwarding` + `permitopen=\"127.0.0.1:5432\"` : on rouvre "
                    "**uniquement** la redirection vers la base. Cette clé ne peut rien "
                    "ouvrir d'autre, ni rebondir ailleurs.\n\n"
                    "C'est bien la clé **du réplica** qui compte ici, pas celle de votre "
                    "poste : c'est le réplica qui ouvrira le tunnel, avec la clé privée "
                    f"`{CLE_TUNNEL_REPLICA}` qu'il est seul à posséder. Autoriser une autre "
                    "clé laisserait le tunnel se faire refuser indéfiniment.\n\n"
                    "La clé **privée** ne quitte jamais le réplica. Pour révoquer l'accès "
                    "plus tard, il suffira de supprimer cette ligne."
                ),
                aide_echec=(
                    "**Les deux serveurs doivent être connectés** : l'étape lit sur le "
                    "réplica et écrit sur le primaire. Vérifiez l'onglet « Serveur "
                    "Réplica » en haut à gauche.\n\n"
                    "Si la lecture de la clé échoue, c'est que l'étape « Générer la clé du "
                    "tunnel » n'a pas abouti sur le réplica : relancez-la, puis celle-ci."
                ),
                bilan=(
                    "La clé du réplica est autorisée sur `pgtunnel`, verrouillée sur la seule "
                    "redirection vers la base. L'étape suivante va l'essayer pour de vrai."
                ),
            ),
            # ══ 14bis. Essai à blanc du tunnel, AVANT tout service ══════════
            Etape(
                etape_id="essai_tunnel_replica",
                titre="Essayer le tunnel une fois (avant de l'installer)",
                cible="replica",
                requiert=("autoriser_cle_tunnel",),
                essentiel=(
                    "On essaie le tunnel **une seule fois**, du réplica vers le primaire, "
                    "avec sa clé. Il doit réussir avant qu'on installe quoi que ce soit de "
                    "permanent : un tunnel cassé qui se relance seul finirait par faire "
                    "bannir l'adresse par [fail2ban](lexique:fail2ban)."
                ),
                explication=(
                    "**Pourquoi cette étape existe** (tirée d'un incident réel). L'étape "
                    "suivante installe un service qui relance le "
                    "tunnel **sans fin**. Si la clé n'est pas la bonne, ce service produit "
                    "un échec d'authentification toutes les quelques minutes, indéfiniment — "
                    "et [fail2ban](lexique:fail2ban), installé par le parcours « Base "
                    "saine », finit par **bannir l'adresse du réplica**. Si votre poste "
                    "d'administration sort par la même adresse publique que lui, vous perdez "
                    "SSH avec lui.\n\n"
                    "D'où la règle, la même que dans « Base saine » où la clé est testée par "
                    "une vraie seconde connexion **avant** qu'on coupe le mot de passe : "
                    "**on n'automatise jamais une authentification qu'on n'a pas vue "
                    "réussir une fois.**\n\n"
                    "**Ce que fait la commande :** `ssh -W 127.0.0.1:5432` demande la "
                    "redirection **et rien d'autre** — pas de shell (le compte `pgtunnel` "
                    "n'en a pas), pas de service laissé derrière. L'entrée standard vient "
                    "de `/dev/null` : la redirection s'ouvre, reçoit une fin de fichier "
                    "immédiate, et `ssh` sort. Réussite = la clé passe **et** la "
                    "restriction `permitopen` autorise bien la base."
                ),
                aller_plus_loin=(
                    "### Pourquoi `BatchMode=yes` est important ici\n\n"
                    "Sans lui, `ssh` bascule sur une invite de mot de passe quand la clé est "
                    "refusée. On croirait à un problème de mot de passe alors que le compte "
                    "`pgtunnel` n'en a aucun — c'est exactement le faux indice qui fait "
                    "perdre du temps. En `BatchMode`, un refus de clé se dit tel quel.\n\n"
                    "### Pourquoi `-W` plutôt que `-N -L`\n\n"
                    "`-N -L` ne rend jamais la main : il faudrait le lancer en arrière-plan "
                    "puis le tuer, et un essai raté laisserait un processus derrière lui. "
                    "`-W` fait exactement le même test — une redirection `direct-tcpip`, "
                    "celle que gouverne `permitopen` — mais se termine tout seul."
                ),
                aide_echec=(
                    "**`Permission denied (publickey)`** : le primaire ne reconnaît pas la "
                    "clé du réplica. Relancez l'étape précédente (« Autoriser la clé du "
                    "réplica ») en vérifiant que **les deux serveurs sont connectés**.\n\n"
                    "**Rien ne répond / délai dépassé** : vérifiez le port SSH du primaire "
                    "(`__PRIMARY_SSH_PORT__`) et la redirection de votre box vers ce port.\n\n"
                    "**Vous venez d'enchaîner plusieurs échecs ?** fail2ban a pu bannir "
                    "l'adresse du réplica. Depuis le **primaire** :\n\n"
                    "```bash\n"
                    "sudo fail2ban-client status sshd\n"
                    "```\n\n"
                    "puis, pour lever le bannissement :\n\n"
                    "```bash\n"
                    "sudo fail2ban-client unban --all\n"
                    "```\n\n"
                    "N'installez pas le service tant que cette étape n'est pas au vert : "
                    "c'est précisément ce qu'elle sert à empêcher."
                ),
                bilan=(
                    "Le réplica sait ouvrir le tunnel vers le primaire avec sa clé. On peut "
                    "maintenant le rendre permanent sans risque de boucle d'échecs."
                ),
                commandes=(
                    # `< /dev/null` ne vise QUE le ssh interne : `sudo -S` garde
                    # l'entrée standard extérieure pour y lire son mot de passe
                    # (CLAUDE.md). D'où le `sudo sh -c '…'` — un seul `sudo`.
                    Commande(
                        f"sudo sh -c 'ssh -o BatchMode=yes -o ConnectTimeout=10 "
                        f"-o StrictHostKeyChecking=accept-new "
                        f"-o UserKnownHostsFile={_DIR_CLE}/known_hosts "
                        f"-i {CLE_TUNNEL_REPLICA} -p __PRIMARY_SSH_PORT__ "
                        f"-W 127.0.0.1:5432 {COMPTE_TUNNEL}@__PRIMARY_HOST__ < /dev/null'",
                        timeout=60,
                        lisible=(
                            "# Une connexion d'essai vers le primaire, avec la clé du tunnel :\n"
                            "#   BatchMode=yes        jamais de question (pas de mot de passe)\n"
                            "#   ConnectTimeout=10    abandonne après 10 secondes\n"
                            "#   accept-new           retient la clé du primaire à la 1re visite,\n"
                            "#                        la refuse si elle change ensuite\n"
                            f"#   -W 127.0.0.1:5432    relie à PostgreSQL du primaire, rien d'autre\n"
                            "# < /dev/null : rien à envoyer, la connexion se referme aussitôt.\n"
                            "ssh -o BatchMode=yes -o ConnectTimeout=10 \\\n"
                            "    -o StrictHostKeyChecking=accept-new \\\n"
                            f"    -o UserKnownHostsFile={_DIR_CLE}/known_hosts \\\n"
                            f"    -i {CLE_TUNNEL_REPLICA} -p __PRIMARY_SSH_PORT__ \\\n"
                            f"    -W 127.0.0.1:5432 {COMPTE_TUNNEL}@__PRIMARY_HOST__ < /dev/null"
                        ),
                        legende="Ouvre la redirection une seule fois pour prouver que la clé passe.",
                    ),
                ),
            ),
            # ══ 15. Service systemd du tunnel (sur le réplica) ═════════════
            Etape(
                etape_id="installer_tunnel",
                titre="Installer le tunnel permanent (service systemd)",
                cible="replica",
                # `essai_tunnel_replica` est un PRÉREQUIS, pas une politesse : on
                # n'installe une boucle de reconnexion qu'après avoir vu
                # l'authentification réussir une fois (voir le commentaire de
                # `_UNIT_TUNNEL` sur le bannissement fail2ban).
                requiert=("generer_cle_tunnel", "autoriser_cle_tunnel", "essai_tunnel_replica"),
                essentiel=(
                    "On installe un **service** qui maintient le tunnel [SSH](lexique:ssh) en"
                    " permanence (`127.0.0.1:15432` du réplica vers la base du primaire), et "
                    "le rétablit seul s'il tombe."
                ),
                explication=(
                    "**Pourquoi un service ?** La réplication est une connexion **permanente** : "
                    "un `ssh` lancé à la main dans un terminal ne survivrait pas à une "
                    "coupure. Un service [systemd](lexique:systemd) le relance seul, et "
                    "PostgreSQL reprend la synchronisation dès que le tunnel revient.\n\n"
                    "**Ce que font les commandes :**\n\n"
                    "1. On écrit le service `/etc/systemd/system/pg-replica-tunnel.service` "
                    "(affiché en clair : survolez ses lignes). Il lance le tunnel avec la "
                    "clé dédiée et le compte `pgtunnel`.\n\n"
                    "Le **port SSH du primaire** est celui configuré dans l'appli : si vous "
                    "avez déplacé SSH derrière un autre port (par ex. pour le rendre moins "
                    "bruyant), le tunnel le suit — vérifiez juste que la **redirection de "
                    "votre box** vise ce même port.\n\n"
                    "2. `systemctl daemon-reload` prend en compte la nouvelle unité ;\n"
                    "3. `systemctl enable --now` la démarre **et** l'active au boot.\n\n"
                    "Au premier contact, `StrictHostKeyChecking=accept-new` mémorise "
                    "l'empreinte du primaire, puis refuse toute empreinte différente."
                ),
                aller_plus_loin=(
                    "La clé du réplica est déjà **doublement bornée** : le compte `pgtunnel` "
                    "n'a pas de shell, et la clé porte `restrict,permitopen=\"127.0.0.1:5432\"`. "
                    "Si vous aviez aussi déroulé l'étape « verrouiller le compte côté sshd » "
                    "plus haut, un troisième verrou (`Match User pgtunnel`) s'ajoute côté "
                    "serveur."
                ),
                aide_echec=(
                    "Si le service ne démarre pas :\n\n"
                    "- `sudo systemctl status pg-replica-tunnel` et "
                    "`journalctl -u pg-replica-tunnel` donnent la cause ;\n"
                    "- vérifiez que la clé du réplica a bien été autorisée sur `pgtunnel` "
                    "(étape précédente) et que le primaire est joignable en SSH ;\n"
                    "- un `Permission denied (publickey)` signale une clé non autorisée ou "
                    "un mauvais utilisateur/port.\n\n"
                    "**Coupez le service avant de chercher**, pour ne pas laisser tourner "
                    "une boucle d'échecs d'authentification :\n\n"
                    "```bash\n"
                    "sudo systemctl disable --now pg-replica-tunnel.service\n"
                    "```\n\n"
                    "Si le primaire a fini par bannir l'adresse du réplica "
                    "([fail2ban](lexique:fail2ban)), levez-le **depuis le primaire** avec "
                    "`sudo fail2ban-client unban --all` — puis reprenez à l'étape d'essai."
                ),
                bilan=(
                    "Le tunnel tourne en service et écoute sur `127.0.0.1:15432` du réplica. "
                    "Il se rétablira seul après une coupure ou un redémarrage."
                ),
                check="systemctl is-active --quiet pg-replica-tunnel.service",
                commandes=(
                    _ecrire(
                        "/etc/systemd/system/pg-replica-tunnel.service", _UNIT_TUNNEL,
                        legende="Écrit le service systemd qui maintient le tunnel (port SSH du primaire repris).",
                        annotations=_ANNOTATIONS_UNIT_TUNNEL,
                    ),
                    Commande(
                        "sudo systemctl daemon-reload",
                        legende="Prend en compte la nouvelle unité systemd.",
                    ),
                    Commande(
                        "sudo systemctl enable --now pg-replica-tunnel.service",
                        legende="Démarre le tunnel et l'active à chaque démarrage du réplica.",
                    ),
                ),
                verification="systemctl is-active --quiet pg-replica-tunnel.service",
            ),
            # ══ 16. Préparer le dossier du réplica ═════════════════════════
            Etape(
                etape_id="preparer_dossier_replica",
                titre="Créer le dossier de la stack réplica",
                cible="replica",
                essentiel=(
                    "On crée sur le [réplica](lexique:replica) le dossier qui recevra la "
                    "copie de la base."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Le clone de l'étape suivante écrit la copie de la base dans "
                    "`__STACKS_DIR__/postgres-replica/data`, sur le réplica. Ce dossier doit "
                    "exister, et rester **vide** : la copie refuse d'écrire par-dessus des "
                    "données existantes."
                ),
                bilan=(
                    "Le dossier du réplica est prêt à accueillir le clone initial de la base."
                ),
                check="test -d __STACKS_DIR__/postgres-replica/data",
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/postgres-replica/data",
                        legende="Crée le dossier qui recevra le clone de la base.",
                    ),
                ),
            ),
            # ══ 17. Clone initial via pg_basebackup (à travers le tunnel) ══
            Etape(
                etape_id="bootstrap_pg_basebackup",
                titre="Effectuer le clone initial (pg_basebackup)",
                cible="replica",
                section="Réplica : cloner et démarrer",
                requiert=("autoriser_replication_hba", "installer_tunnel", "preparer_dossier_replica"),
                essentiel=(
                    "On copie **toute** la base du [primaire](lexique:primary) vers le "
                    "[réplica](lexique:replica), par le tunnel, avec `pg_basebackup`. La "
                    "copie est aussitôt préparée pour démarrer en réplica qui suit le "
                    "primaire."
                ),
                explication=(
                    "**La pièce maîtresse.** On lance `pg_basebackup` dans un conteneur "
                    "temporaire (en `--network host`, pour qu'il joigne le tunnel sur la "
                    "loopback de l'hôte). Il copie tout le cluster du primaire via "
                    "`127.0.0.1:15432` — donc **chiffré par le tunnel**.\n\n"
                    "`-R` inscrit tout seul le point d'entrée du tunnel dans "
                    "`primary_conninfo` : le standby saura, une fois démarré, où reprendre "
                    "le flux."
                ),
                aller_plus_loin=(
                    "### Que font les options ?\n\n"
                    "- `-Fp` : écrit la copie en clair (*plain*), telle quelle sur le disque ;\n"
                    "- `-Xs` : récupère les [WAL](lexique:wal) *en flux* pendant la copie, "
                    "pour une sauvegarde cohérente même si la base écrit pendant l'opération ;\n"
                    "- `-P` : affiche la progression ;\n"
                    "- `-R` : écrit la configuration qui fera démarrer la base en "
                    "[réplica](lexique:replica)."
                ),
                aide_echec=(
                    "Si le clone échoue :\n\n"
                    "- vérifiez que le tunnel tourne : `systemctl is-active pg-replica-tunnel` ;\n"
                    "- vérifiez le rôle `replicator` et son mot de passe, et l'autorisation "
                    "`pg_hba.conf` (étapes précédentes) ;\n"
                    "- le dossier `data` doit être **vide** avant la copie."
                ),
                bilan=(
                    "Le réplica contient une copie complète du primaire, avec sa configuration "
                    "de suivi et son fichier `standby.signal`."
                ),
                check="test -f __STACKS_DIR__/postgres-replica/data/standby.signal",
                commandes=(
                    # Le mot de passe arrive par l'ENTRÉE STANDARD (`read`), puis passe
                    # au conteneur par `-e PGPASSWORD` SANS valeur : Docker le reprend
                    # de l'environnement. Il n'est donc plus dans la commande, ni au
                    # journal, ni dans `ps` (13/10/2026). `-R` l'inscrit toujours dans
                    # la configuration de suivi du réplica, comme avant.
                    Commande(
                        "sudo sh -c 'read -r PGPASSWORD; export PGPASSWORD; "
                        "exec docker run --rm --network host -e PGPASSWORD "
                        "-v __STACKS_DIR__/postgres-replica/data:/var/lib/postgresql/data "
                        "postgres:17-alpine pg_basebackup -h 127.0.0.1 -p " + _PORT_TUNNEL +
                        " -U replicator -D /var/lib/postgresql/data -Fp -Xs -P -R'",
                        entree="__REPLICA_PASSWORD__\n",
                        timeout=900,
                        lisible=(
                            "# Lit le mot de passe de réplication sur l'entrée standard,\n"
                            "# sans qu'il apparaisse dans la commande :\n"
                            "read -r PGPASSWORD; export PGPASSWORD\n"
                            "# Lance un conteneur PostgreSQL jetable (--rm), sur le réseau du\n"
                            "# serveur (--network host) pour joindre le tunnel, avec le mot de\n"
                            "# passe repris de l'environnement (-e PGPASSWORD, sans valeur) :\n"
                            "docker run --rm --network host -e PGPASSWORD \\\n"
                            "    -v …/postgres-replica/data:/var/lib/postgresql/data \\\n"
                            "    postgres:17-alpine \\\n"
                            "  pg_basebackup -h 127.0.0.1 -p 15432 -U replicator \\\n"
                            "    -D /var/lib/postgresql/data -Fp -Xs -P -R\n"
                            "# -Fp copie à plat, -Xs avec les journaux écrits pendant la copie,\n"
                            "# -P affiche la progression, -R prépare le démarrage en réplica."
                        ),
                        legende="Clone l'intégralité des données du primaire, par le tunnel.",
                    ),
                ),
            ),
            # ══ 18. Démarrer le conteneur réplica ══════════════════════════
            Etape(
                etape_id="demarrer_replica",
                titre="Démarrer le conteneur Réplica",
                cible="replica",
                requiert=("bootstrap_pg_basebackup",),
                essentiel=(
                    "On démarre le [réplica](lexique:replica). Il voit qu'il est une copie, "
                    "démarre en **lecture seule** et suit le [primaire](lexique:primary) en "
                    "continu, par le tunnel."
                ),
                explication=(
                    "### Ce que montre son `compose.yaml`\n\n"
                    "Survolez ses lignes. Le réplica partage le réseau du serveur "
                    "(`network_mode: host`), pour joindre le tunnel sur "
                    "`127.0.0.1:15432`, mais n'écoute **que sur le serveur lui-même** : rien "
                    "n'est ouvert au réseau.\n\n"
                    "Au démarrage, PostgreSQL trouve le fichier `standby.signal` posé par le "
                    "clone : il démarre alors en **lecture seule**, et suit le primaire."
                ),
                aide_echec=(
                    "Si le conteneur ne démarre pas, consultez `sudo docker logs "
                    "postgres-replica`. Une erreur fréquente est un dossier `data` incomplet : "
                    "le clone (`pg_basebackup`) doit avoir réussi entièrement."
                ),
                bilan=(
                    "Le conteneur réplica tourne en mode standby et se synchronise avec le "
                    "primaire par le tunnel."
                ),
                check=stack_en_marche("postgres-replica", "postgres-replica"),
                commandes=(
                    _ecrire(
                        "__STACKS_DIR__/postgres-replica/compose.yaml", _COMPOSE_REPLICA,
                        ecraser=False,
                        legende="Écrit la recette du réplica, sauf si elle existe déjà.",
                        annotations=_ANNOTATIONS_COMPOSE_REPLICA,
                    ),
                    Commande(
                        "sudo docker compose -f __STACKS_DIR__/postgres-replica/compose.yaml up -d",
                        timeout=600,
                        legende="Démarre le conteneur réplica en mode standby (lecture seule).",
                    ),
                ),
                verification="sudo docker exec postgres-replica pg_isready -U postgres",
            ),
            # ══ 19. Vérifier le streaming côté primaire ════════════════════
            Etape(
                etape_id="verifier_streaming_replication",
                titre="Vérifier le flux de réplication (sur le Primaire)",
                cible="primaire",
                requiert=("demarrer_replica",),
                section="Réplica : vérifier la synchronisation",
                essentiel=(
                    "On demande au [primaire](lexique:primary) s'il voit son "
                    "[réplica](lexique:replica) connecté et en train de recevoir les "
                    "journaux. Rien n'est modifié."
                ),
                explication=(
                    "### La preuve, côté primaire\n\n"
                    "La vue `pg_stat_replication` liste les réplicas connectés au primaire "
                    "et l'état de leur flux. Une ligne avec l'état `streaming` signifie que "
                    "les journaux partent bien vers le réplica, en continu. Aucune ligne : "
                    "le réplica n'est pas connecté (voir « Si ça échoue »)."
                ),
                aide_echec=(
                    "Si aucune ligne n'apparaît, le réplica n'est pas connecté :\n\n"
                    "- vérifiez que le conteneur réplica tourne et que le tunnel est actif ;\n"
                    "- vérifiez l'autorisation `pg_hba.conf` (rôle `replicator`, `samenet`) ;\n"
                    "- vérifiez que le clone s'est terminé et que `standby.signal` est présent."
                ),
                bilan=(
                    "Le primaire voit le flux de [réplication](lexique:replication) : les deux "
                    "serveurs sont synchronisés en continu."
                ),
                # `grep -qvx 0` et non `grep -qv 0` : ce dernier rejetait aussi « 10 »
                # ou « 20 » (toute ligne contenant un 0), soit un faux échec avec dix
                # réplicas ou plus (corrigé le 13/10/2026).
                check='sudo docker exec postgres-metier psql -U postgres -tAc "SELECT count(*) FROM pg_stat_replication;" | grep -qvx 0',
                commandes=(
                    Commande(
                        'sudo docker exec postgres-metier psql -U postgres -c "SELECT client_addr, state, sync_state FROM pg_stat_replication;"',
                        legende="Liste les connexions de streaming vues par le primaire.",
                    ),
                ),
            ),
            # ══ 20. Vérifier le mode standby côté réplica ══════════════════
            Etape(
                etape_id="verifier_etat_standby",
                titre="Vérifier le statut Standby (sur le Réplica)",
                cible="replica",
                requiert=("demarrer_replica",),
                essentiel=(
                    "On demande au [réplica](lexique:replica) s'il se sait bien en lecture "
                    "seule, en train de suivre le primaire (`pg_is_in_recovery()` doit "
                    "répondre `true`). Rien n'est modifié."
                ),
                explication=(
                    "### La preuve, côté réplica\n\n"
                    "`pg_is_in_recovery()` répond `true` quand la base se sait en train de "
                    "rejouer les journaux d'un primaire : autrement dit, en réplica, en "
                    "lecture seule. `false` voudrait dire qu'elle a démarré comme une base "
                    "ordinaire, détachée du primaire."
                ),
                aide_echec=(
                    "Si le résultat est `false`, la base a démarré comme instance normale, "
                    "pas comme réplica : le fichier `standby.signal` a probablement disparu. "
                    "Refaites le clone (`pg_basebackup -R`) puis relancez le conteneur."
                ),
                bilan=(
                    "Le réplica confirme son mode lecture seule. La réplication est "
                    "opérationnelle de bout en bout, sans aucun port ouvert sur le réseau."
                ),
                check='sudo docker exec postgres-replica psql -U postgres -tAc "SELECT pg_is_in_recovery();" | grep -qx true',
                commandes=(
                    Commande(
                        'sudo docker exec postgres-replica psql -U postgres -c "SELECT pg_is_in_recovery();"',
                        legende="Confirme que le réplica est en mode récupération (lecture seule).",
                    ),
                ),
            ),
        ),
    )


# ── FAKE À ÉTAT ────────────────────────────────────────────────────────────
# Tables fusionnées « installation + réplica ». Le marqueur du compte de tunnel
# est UNIFIÉ (`pgtunnel_ok`) : `compte_tunnel` (accès distant) et
# `preparer_tunnel_primaire` (réplica) créent le même compte, idempotent.
# La clé restreinte (étapes spéciales `cle_tunnel` / `autoriser_cle_tunnel`) est
# posée par l'action `installer_cle_tunnel` de la page (marqueur `tunnel_cle_ok`),
# qui n'écrit sur aucun serveur en --fake ; `autoriser_cle_tunnel` n'a pas de
# check, donc rien à garder ici pour elle.
FAKE_ETAT = [
    # ── Cluster primaire ──
    (r"mkdir -p \S*postgres$", "postgres_dossier_ok"),
    (r"docker compose -f \S*postgres/compose\.yaml up -d", "postgres_docker_ok"),
    (r"SHOW wal_level; SHOW max_wal_senders", "postgres_docker_ok"),
    # ── Accès distant (compte pgtunnel partagé avec la réplication) ──
    (r"\buseradd\b", "pgtunnel_ok"),
    (r"systemctl reload ssh", "tunnel_sshd_ok"),
    (r"GRANT USAGE ON SCHEMA public", "tunnel_role_ok"),
    # ── Réplication ──
    (r"echo \"host replication replicator", "hba_replica_ok"),
    (r"pg_reload_conf", "hba_replica_ok"),
    (r"ssh-keygen -t ed25519", "cle_replica_generee"),
    (r"-W 127\.0\.0\.1:5432", "essai_tunnel_ok"),
    (r"enable --now pg-replica-tunnel", "tunnel_systemd_ok"),
    (r"mkdir -p \S*postgres-replica/data$", "dossier_replica_ok"),
    (r"pg_basebackup -h", "basebackup_ok"),
    (r"docker compose -f \S*postgres-replica/compose\.yaml up -d", "replica_docker_ok"),
    (r"SELECT client_addr, state, sync_state FROM pg_stat_replication", "replica_docker_ok"),
]

FAKE_CHECKS = [
    # ── Cluster primaire ──
    (r"command -v docker", "postgres_dossier_ok"),
    (r"test -f \S+/postgres/compose\.yaml", "postgres_docker_ok"),
    (r"grep -qx replica$", "postgres_docker_ok"),
    # ── Accès distant / compte pgtunnel ──
    # Le check et la vérification d'une même étape partagent leur marqueur : la
    # vérification passe donc dès que la commande a posé celui-ci.
    (r"getent passwd pgtunnel", "pgtunnel_ok"),
    (r"pgtunnel/\.ssh/authorized_keys", "tunnel_cle_ok"),
    # `^permitopen` (minuscule, tel qu'écrit dans le grep) : le fichier écrit,
    # lui, dit `PermitOpen` — les deux ne se confondent pas.
    (r"\^permitopen 127", "tunnel_sshd_ok"),
    # ── Réplication ──
    (r"grep -qx 1$", "tunnel_role_ok"),
    (r"grep -q \"host replication replicator", "hba_replica_ok"),
    (r"test -f /etc/pg-replica-tunnel/id_tunnel\.pub", "cle_replica_generee"),
    (r"is-active --quiet pg-replica-tunnel", "tunnel_systemd_ok"),
    (r"test -d \S+/postgres-replica/data", "dossier_replica_ok"),
    (r"test -f \S+/postgres-replica/data/standby\.signal", "basebackup_ok"),
    (r"test -f \S+/postgres-replica/compose\.yaml", "replica_docker_ok"),
    (r"SELECT count\(\*\) FROM pg_stat_replication", "replica_docker_ok"),
    # On ancre sur `grep -qx true` (fin du check) et NON sur `SELECT
    # pg_is_in_recovery` : cette dernière capterait aussi la COMMANDE d'affichage
    # de l'étape (même SELECT, sans le grep), qui doit rester servie par sa fixture.
    (r"grep -qx true$", "replica_docker_ok"),
]
