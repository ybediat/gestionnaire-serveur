"""parcours/bases_de_donnees.py — découvrir et déployer six familles de bases de données.

Le parcours présente trois SGBD relationnels (PostgreSQL, MariaDB, SQLite) et
trois bases non relationnelles/spécialisées (Redis, MongoDB, InfluxDB), puis
déploie de vrais serveurs — MariaDB, Redis, MongoDB et InfluxDB directement ;
PostgreSQL via le parcours dédié, simplement rattaché au même réseau partagé,
pour ne pas dupliquer un second cluster.

Deux patrons de connexion sont enseignés explicitement (section 2), parce que
c'est le vrai sujet pour qui installe une base : la base intégrée au compose
de l'application (le cas par défaut, déjà démontré dans `catalogue.py` et
`docker_apps.py`), et un serveur autonome partagé via le réseau Docker externe
`bdd`, que ce parcours crée et que chaque déploiement rejoint — c'est ce
second cas que ce parcours outille concrètement, pour qui a besoin d'un vrai
serveur de base pour une vraie application, pas d'une maquette à jeter.

Les briques restent indépendantes et les étapes de déploiement optionnelles :
le but n'est pas de transformer le serveur en zoo de bases de données.
"""
from __future__ import annotations

from core.backup_sources import BaseMariaSpec, SourceSauvegarde
from core.parcours import BlocAColler, Commande, Etape, Logiciel, Parcours, commande_ecrire_fichier_sudo, stack_en_marche


# Les stacks sont volontairement simples : une base, un volume, le réseau
# partagé `bdd`. Les secrets utilisent __ALEA__ (et __ALEA_2__ quand la recette
# en demande un second : mot de passe applicatif de MariaDB, jeton d'InfluxDB),
# remplacés par le moteur avant affichage/exécution, stables pour toute l'étape.
# Depuis le 14/10/2026, aucune vérification ne porte de mot de passe en
# argument : MariaDB se teste sans identifiant (`mariadb-admin ping` réussit
# dès que le serveur répond), Redis lit le sien dans `REDISCLI_AUTH`, posé dans
# l'environnement du conteneur.
_MARIADB_COMPOSE = """services:
  mariadb:
    image: mariadb:12
    container_name: mariadb-bdd
    restart: unless-stopped
    environment:
      MARIADB_ROOT_PASSWORD: __ALEA__
      MARIADB_DATABASE: app
      MARIADB_USER: app
      MARIADB_PASSWORD: __ALEA_2__
      # Mise à niveau automatique de la base quand l'image change de version
      # majeure (après une copie de ses tables système).
      MARIADB_AUTO_UPGRADE: "1"
    volumes:
      - __MARIADB_DATA_DIR__:/var/lib/mysql
    ports:
      - 127.0.0.1:3306:3306
    networks:
      - bdd

networks:
  bdd:
    external: true
"""

_SQLITE_NOTE = """SQLite n'est pas un serveur de base de données.
Il est intégré directement à l'application qui utilise le fichier .db.

Exemple :
    sqlite3 __STACKS_DIR__/sqlite-demo/data/app.db

Dans une application réelle, le fichier SQLite doit être placé dans un
volume persistant ou dans le répertoire de données de l'application.
"""

# Contrairement à l'image par défaut (aucun mot de passe), --requirepass en
# pose un : cohérent avec les trois autres moteurs de ce parcours, qui en
# génèrent tous un.
_REDIS_COMPOSE = """services:
  redis:
    image: redis:8
    container_name: redis-bdd
    restart: unless-stopped
    command: redis-server --appendonly yes --requirepass __ALEA__
    environment:
      REDISCLI_AUTH: __ALEA__
    volumes:
      - __REDIS_DATA_DIR__:/data
    ports:
      - 127.0.0.1:6379:6379
    networks:
      - bdd

networks:
  bdd:
    external: true
"""

_MONGO_COMPOSE = """services:
  mongodb:
    image: mongo:9
    container_name: mongodb-bdd
    restart: unless-stopped
    environment:
      MONGO_INITDB_ROOT_USERNAME: admin
      MONGO_INITDB_ROOT_PASSWORD: __ALEA__
    volumes:
      - __MONGODB_DATA_DIR__:/data/db
    ports:
      - 127.0.0.1:27017:27017
    networks:
      - bdd

networks:
  bdd:
    external: true
"""

_INFLUX_COMPOSE = """services:
  influxdb:
    image: influxdb:2
    container_name: influxdb-bdd
    restart: unless-stopped
    environment:
      DOCKER_INFLUXDB_INIT_MODE: setup
      DOCKER_INFLUXDB_INIT_USERNAME: admin
      DOCKER_INFLUXDB_INIT_PASSWORD: __ALEA__
      DOCKER_INFLUXDB_INIT_ORG: local
      DOCKER_INFLUXDB_INIT_BUCKET: metrics
      DOCKER_INFLUXDB_INIT_ADMIN_TOKEN: __ALEA_2__
    volumes:
      - __INFLUXDB_DATA_DIR__:/var/lib/influxdb2
      - ./config:/etc/influxdb2
    ports:
      - 127.0.0.1:8086:8086
    networks:
      - bdd

networks:
  bdd:
    external: true
"""


# ── Source de sauvegarde pour la brique 53 (couverture), PAS pour la 47 ─────
# `mariadb-bdd` est un vrai dump possible (`BaseMariaSpec`, comme MariaDB/
# Nextcloud) — seule des quatre bases de ce parcours dans ce cas : Redis,
# MongoDB et InfluxDB n'ont pas d'équivalent `BaseXxxSpec` dans ce projet
# (aucun outil de dump propre câblé), et une simple copie de leur dossier de
# données serait une sauvegarde de mauvaise qualité (cohérence en écriture
# concurrente non garantie) — volontairement exclues tant que ce dump
# n'existe pas, plutôt que de proposer un « à peu près ». Pas d'étape
# satellite `type="speciale"` ici (contrairement à la 47) : cette recette ne
# sert qu'à ce que l'onglet Couverture sache proposer sa déclaration après
# coup, jamais à l'installation.
SPEC_BACKUP_MARIADB_BDD = SourceSauvegarde(
    id="mariadb-bdd", libelle="MariaDB (base partagée)",
    base_maria=BaseMariaSpec(conteneur="mariadb-bdd", mdp_env="MARIADB_ROOT_PASSWORD"),
)


# Lignes des composes, expliquées au survol (14/10/2026), en plus des règles
# partagées de `parcours/decorticage.py`.
_ANNOTATIONS = (
    ("MARIADB_ROOT_PASSWORD:", "Le mot de passe de `root`, l'administrateur de MariaDB."),
    ("MARIADB_DATABASE: app", "Une base `app` créée d'emblée pour votre application."),
    ("MARIADB_USER: app", "Et son utilisateur, limité à cette base."),
    ("MARIADB_PASSWORD:", "Le mot de passe de l'utilisateur `app`, distinct de celui de root."),
    ("--requirepass", "Exige un mot de passe à toute connexion (l'image n'en impose aucun)."),
    ("--appendonly yes", "Écrit chaque modification sur le disque : les données survivent à un redémarrage."),
    ("REDISCLI_AUTH:", "Le même mot de passe, pour que `redis-cli` s'en serve sans qu'on le tape."),
    ("MONGO_INITDB_ROOT_USERNAME:", "Le compte administrateur, créé au premier démarrage."),
    ("MONGO_INITDB_ROOT_PASSWORD:", "Son mot de passe."),
    ("DOCKER_INFLUXDB_INIT_MODE: setup", "Initialise InfluxDB au premier démarrage."),
    ("DOCKER_INFLUXDB_INIT_USERNAME:", "Le compte administrateur."),
    ("DOCKER_INFLUXDB_INIT_PASSWORD:", "Son mot de passe."),
    ("DOCKER_INFLUXDB_INIT_ORG:", "L'organisation, le regroupement de plus haut niveau."),
    ("DOCKER_INFLUXDB_INIT_BUCKET:", "Le « bucket », l'endroit où les mesures sont rangées."),
    ("DOCKER_INFLUXDB_INIT_ADMIN_TOKEN:",
     "Le jeton d'accès des applications, distinct du mot de passe."),
    ("- ./config:/etc/influxdb2", "La configuration d'InfluxDB, dans le dossier de la stack."),
)


def _ecrire(chemin: str, contenu: str, *, ecraser: bool = True) -> Commande:
    """Heredoc exécuté sous `sudo sh -c`, compatible avec `sudo -S`."""
    return commande_ecrire_fichier_sudo(
        chemin, contenu, ecraser=ecraser,
        legende="Écrit la recette de la base, sauf si elle existe déjà.",
        # Seules les lignes présentes dans CE compose (une table pour quatre).
        annotations=tuple((f, t) for f, t in _ANNOTATIONS if f in contenu),
    )


def _deploiement(
    *,
    etape_id: str,
    titre: str,
    section: str,
    nom: str,
    conteneur: str,
    compose: str,
    verification: str,
    essentiel: str,
    explication: str,
    aller_plus_loin: str,
    bilan: str,
) -> Etape:
    """Fabrique une étape de déploiement réel : écrit le compose, démarre le
    conteneur, vérifie qu'il répond vraiment — même patron que
    `docker_apps.py`/`postgresql.py`, pas un simple dépôt de fichier.
    """
    stack = f"__STACKS_DIR__/{nom}"
    data_dir = f"__{nom.upper()}_DATA_DIR__"
    compose_path = f"{stack}/compose.yaml"

    return Etape(
        etape_id=etape_id,
        logiciel=nom,
        titre=titre,
        section=section,
        requiert=("reseau_bdd",),
        essentiel=essentiel,
        explication=explication,
        aller_plus_loin=aller_plus_loin,
        aide_echec=(
            "Vérifiez que Docker est disponible, que le réseau `bdd` existe "
            "(étape « Créer le réseau partagé des bases de données ») et que le "
            "port demandé n'est pas déjà utilisé. Les journaux du conteneur "
            f"(page **Logs**, conteneur `{conteneur}`) donnent en général la "
            "vraie raison."
        ),
        bilan=bilan,
        type="commandes",
        optionnelle=True,
        check=stack_en_marche(nom, conteneur),
        commandes=(
            Commande(
                f"sudo mkdir -p {stack} {data_dir}",
                legende=f"Crée la stack {nom} et son dossier de données persistant.",
            ),
            _ecrire(compose_path, compose, ecraser=False),
            Commande(
                f"sudo docker compose -f {compose_path} up -d",
                timeout=600,
                legende=f"Télécharge l'image et démarre {nom}.",
            ),
        ),
        verification=verification,
    )


# Les fiches du catalogue : une par base, plus le guide qui aide à choisir.
_BASE = "Docker en place"
_ACCES_BASE = "Par son nom, depuis vos applications ; jamais depuis Internet"
_LOGICIELS = (
    Logiciel(
        "guide_bases", "Comprendre et choisir sa base", rayon="Bases de données", guide=True,
        accroche="C'est l'application qui décide : regardez d'abord la base qu'elle demande.",
    ),
    Logiciel(
        "postgresql", "PostgreSQL", "La base relationnelle de référence.",
        "Bases de données", remplace="Oracle, SQL Server", acces=_ACCES_BASE,
        mention="A son propre parcours", mots="sql postgres", a_installer=False,
        parcours="postgresql", temoin="postgresql/deployer_postgres",
    ),
    Logiciel(
        "mariadb", "MariaDB", "L'autre grande base relationnelle.",
        "Bases de données", remplace="MySQL", besoins=_BASE, acces=_ACCES_BASE,
        mots="sql mysql", etape="mariadb_deploiement", presentation="mariadb",
    ),
    Logiciel(
        "sqlite", "SQLite", "Une base dans un simple fichier.",
        "Bases de données", besoins="Rien : l'application apporte son fichier",
        mention="Rien à installer", mots="sql fichier", a_installer=False,
    ),
    Logiciel(
        "redis", "Redis", "Une base en mémoire, très rapide.",
        "Bases de données", remplace="Memcached", besoins=_BASE, acces=_ACCES_BASE,
        mots="cache cle valeur nosql", etape="redis_deploiement", presentation="redis",
    ),
    Logiciel(
        "mongodb", "MongoDB", "Range des documents plutôt que des tables.",
        "Bases de données", besoins=_BASE, acces=_ACCES_BASE,
        mots="nosql json documents", etape="mongodb_deploiement", presentation="mongodb",
    ),
    Logiciel(
        "influxdb", "InfluxDB", "Faite pour les mesures datées.",
        "Bases de données", besoins=_BASE, acces=_ACCES_BASE,
        mots="mesures capteurs series temporelles domotique", etape="influxdb_deploiement",
        presentation="influxdb",
    ),
)


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="bases_de_donnees",
        presentation="catalogue",
        logiciels=_LOGICIELS,
        titre="Bases de données : 3 SQL + 3 non relationnelles",
        description=(
            "### Six façons de stocker des données\n\n"
            "Ce parcours présente six familles utiles en auto-hébergement : "
            "[PostgreSQL](lexique:postgresql), [MariaDB](lexique:mariadb) et "
            "[SQLite](lexique:sqlite) pour le relationnel, puis "
            "[Redis](lexique:redis), [MongoDB](lexique:mongodb) et "
            "[InfluxDB](lexique:influxdb) pour des modèles non relationnels ou "
            "spécialisés.\n\n"
            "**Ce que ce parcours déploie sont de vrais serveurs**, pas des "
            "maquettes : mots de passe générés, données conservées, et surtout "
            "un moyen concret pour qu'**une application les atteigne**, expliqué "
            "avant le premier déploiement.\n\n"
            "Comme dans les autres parcours, **survolez les mots en bleu** des "
            "commandes et les lignes surlignées des fichiers écrits : chacun "
            "s'explique.\n\n"
            "**Cela dit**, les six bases restent indépendantes et les "
            "étapes de déploiement optionnelles : il n'est pas recommandé "
            "d'installer les six sur un petit serveur sans besoin réel. Le "
            "principe à retenir est simple : on choisit la base en fonction "
            "du besoin de l'application, plutôt que d'imposer la même base à "
            "tout le serveur."
        ),
        etapes=(
            # ══════════════════════════════════════════════════════════════
            #  SECTION 1 — COMPRENDRE AVANT D'INSTALLER
            # ══════════════════════════════════════════════════════════════
            Etape(
                etape_id="comprendre_familles",
                logiciel="guide_bases",
                titre="Comprendre les grandes familles",
                section="Comprendre avant d'installer",
                essentiel=(
                    "On fait le tour des six familles de bases avant d'en installer une. "
                    "Toutes ne sont pas des serveurs : [SQLite](lexique:sqlite) est un simple"
                    " fichier, [PostgreSQL](lexique:postgresql) et [MariaDB](lexique:mariadb)"
                    " sont des serveurs, et [Redis](lexique:redis), "
                    "[MongoDB](lexique:mongodb) et [InfluxDB](lexique:influxdb) rangent les "
                    "données autrement."
                ),
                explication=(
                    "**Relationnel.** PostgreSQL et MariaDB organisent les données "
                    "en tables et utilisent SQL. SQLite utilise également SQL, "
                    "mais sans serveur séparé.\n\n"
                    "**Non relationnel ou spécialisé.** Redis privilégie les "
                    "structures clé-valeur et les accès très rapides. MongoDB "
                    "stocke des documents. InfluxDB est spécialisé dans les "
                    "séries temporelles, par exemple des mesures de monitoring.\n\n"
                    "Dans une infrastructure [Docker](lexique:docker), une "
                    "application peut avoir besoin d'une seule de ces bases, "
                    "de plusieurs, ou d'aucune base externe."
                ),
                aller_plus_loin=(
                    "Le terme « NoSQL » recouvre plusieurs modèles différents. "
                    "Redis, MongoDB et InfluxDB ne sont donc pas trois variantes "
                    "interchangeables d'une même technologie."
                ),
                bilan="Vous avez maintenant les six modèles en tête.",
                type="manuelle",
            ),

            # ══════════════════════════════════════════════════════════════
            #  SECTION 2 — CONNECTER UNE APPLICATION À SA BASE (le cœur)
            # ══════════════════════════════════════════════════════════════
            Etape(
                etape_id="patrons_connexion",
                logiciel="guide_bases",
                titre="Deux façons de brancher une application sur sa base",
                section="Connecter une application à sa base",
                essentiel=(
                    "On voit comment une application atteint sa base, le vrai sujet : soit la"
                    " base vit dans le `compose.yaml` de l'application (le cas le plus "
                    "simple), soit c'est un serveur à part, partagé. Ce parcours outille le "
                    "second cas."
                ),
                explication=(
                    "### 1. La base intégrée dans le compose de l'application\n\n"
                    "Le cas par défaut, déjà rencontré plusieurs fois dans "
                    "cette bibliothèque : WordPress + MariaDB, Nextcloud + "
                    "MariaDB + Redis, Paperless + PostgreSQL + Redis, "
                    "listmonk + PostgreSQL (**Catalogue de logiciels**). "
                    "La base est un "
                    "service **du même** `compose.yaml` que l'application ; "
                    "les deux partagent le [réseau Docker](lexique:reseau-docker) "
                    "créé automatiquement pour ce projet, l'application vise "
                    "la base **par le nom de son service** (`db`, `redis`…), "
                    "et le mot de passe est partagé via un fichier `.env`. "
                    "**Zéro réseau à créer, zéro port à publier.** C'est la "
                    "solution la plus simple, et donc le bon défaut chaque "
                    "fois que vous écrivez ou adaptez vous-même le compose "
                    "d'une application.\n\n"
                    "### 2. Un serveur de base autonome, partagé\n\n"
                    "C'est ce que propose ce catalogue. Vous voulez un serveur "
                    "de base qui existe **indépendamment** d'une application "
                    "précise — parce que plusieurs applications doivent s'y "
                    "connecter, parce que vous développez votre propre "
                    "application (pas encore de compose tout fait à "
                    "modifier), ou simplement parce que vous préférez gérer "
                    "la base à part. Dans ce cas, la base est déployée dans "
                    "**sa propre** stack, et toute application qui doit "
                    "l'atteindre doit **explicitement rejoindre le même "
                    "réseau Docker** qu'elle — sans quoi les deux stacks "
                    "s'ignorent complètement, chacune isolée dans son réseau "
                    "par défaut.\n\n"
                    "Un réseau partagé, nommé `bdd`, sert à cela : il se crée en un clic. "
                    "Chaque base installée d'ici le rejoint "
                    "automatiquement ; pour qu'une de vos applications "
                    "l'atteigne, il suffit d'ajouter les mêmes lignes à son "
                    "compose :\n\n"
                    "```yaml\n"
                    "services:\n"
                    "  mon-appli:\n"
                    "    # ...\n"
                    "    networks:\n"
                    "      - bdd\n\n"
                    "networks:\n"
                    "  bdd:\n"
                    "    external: true\n"
                    "```\n\n"
                    "Puis viser, comme adresse de base, le **nom du "
                    "conteneur** de la base (`mariadb-bdd`, `redis-bdd`…) et "
                    "son port **interne** — jamais `127.0.0.1` ni le port "
                    "publié, qui ne désignent que le serveur lui-même, pas "
                    "l'intérieur du réseau Docker.\n\n"
                    "### Et si l'application ne tourne pas dans Docker ?\n\n"
                    "Développement local, script sur votre PC, application "
                    "installée autrement : aucune des deux méthodes "
                    "ci-dessus ne s'applique, puisqu'il n'y a pas de second "
                    "conteneur à mettre sur le réseau. La bonne réponse est "
                    "un **tunnel [SSH](lexique:ssh)** — jamais publier le "
                    "port sur le réseau local. Pour PostgreSQL, le parcours "
                    "dédié construit exactement ce tunnel, avec un compte "
                    "restreint et un rôle en lecture seule ; pour les autres "
                    "bases, le même principe s'applique à "
                    "la main : `ssh -L <port_local>:localhost:<port> "
                    "__USER__@__HOST__`, avant de connecter votre "
                    "application à "
                    "`localhost:<port_local>`."
                ),
                aller_plus_loin=(
                    "Les deux méthodes ne s'excluent pas : rien n'empêche une "
                    "application d'avoir sa propre base intégrée **et** de se "
                    "connecter en plus à une base partagée pour un usage "
                    "secondaire. Le bon repère reste simple : une donnée qui "
                    "n'appartient qu'à une seule application vit dans son "
                    "compose ; une base pensée pour durer indépendamment des "
                    "applications qui s'y connectent vit à part, comme dans "
                    "ce parcours."
                ),
                bilan=(
                    "Vous savez maintenant distinguer les deux façons de "
                    "connecter une application à sa base, et laquelle ce "
                    "parcours met en place."
                ),
                type="manuelle",
            ),

            Etape(
                etape_id="reseau_bdd",
                titre="Créer le réseau partagé des bases de données",
                section="Connecter une application à sa base",
                requiert=("patrons_connexion",),
                essentiel=(
                    "On crée le [réseau Docker](lexique:reseau-docker) `bdd`, une fois pour "
                    "toutes. Chaque base du catalogue le rejoint, et vos applications le "
                    "rejoignent à leur tour pour atteindre une base par son nom."
                ),
                explication=(
                    "### Pourquoi un réseau à part ?\n\n"
                    "Le réseau `bdd` est « externe » : il n'appartient à "
                    "aucune stack en particulier, et plusieurs "
                    "`compose.yaml` peuvent référencer. Même patron que les "
                    "familles de réseaux du parcours Docker (pour les "
                    "applications derrière un [reverse proxy](lexique:reverse-proxy)) "
                    "ou `arr` du parcours **Automatiser le téléchargement** : un "
                    "réseau nommé, créé une fois, rejoint par chaque stack "
                    "concernée.\n\n"
                    "La commande ne le crée que s'il n'existe pas encore : la "
                    "relancer ne change rien. Survolez ses mots en bleu pour le "
                    "détail."
                ),
                aide_echec=(
                    "Si la création échoue, vérifiez que Docker est bien "
                    "installé et accessible (parcours « 2 - Débuter un serveur "
                    "avec Docker »)."
                ),
                bilan=(
                    "Le réseau `bdd` existe. Les bases installées "
                    "d'ici le rejoignent automatiquement ; pour qu'une de "
                    "vos applications l'atteigne, ajoutez-le à ses "
                    "`networks:` (guide « Comprendre et choisir sa base »)."
                ),
                check="sudo docker network ls --format '{{.Name}}' | grep -qx bdd",
                commandes=(
                    Commande(
                        "sudo sh -c 'docker network inspect bdd >/dev/null 2>&1 "
                        "|| docker network create bdd'",
                        lisible=(
                            "# Le réseau bdd existe déjà ? (réponse jetée : seul compte\n"
                            "# oui ou non)…\n"
                            "docker network inspect bdd >/dev/null 2>&1 ||\n"
                            "# …sinon (||), on le crée\n"
                            "    docker network create bdd"
                        ),
                        legende=(
                            "Crée le réseau partagé « bdd » (idempotent) : les "
                            "bases installées d'ici le rejoignent dès leur déploiement."
                        ),
                    ),
                ),
            ),

            # ══════════════════════════════════════════════════════════════
            #  SECTION 3 — BASES RELATIONNELLES
            # ══════════════════════════════════════════════════════════════
            Etape(
                etape_id="postgresql",
                logiciel="postgresql",
                titre="PostgreSQL",
                section="Bases relationnelles",
                essentiel=(
                    "On présente [PostgreSQL](lexique:postgresql), la base relationnelle de "
                    "référence de cette application. Il a son propre parcours : ici, on ne le"
                    " réinstalle pas, on le raccorde seulement au réseau partagé."
                ),
                explication=(
                    "PostgreSQL fonctionne comme un serveur de base de "
                    "données. Une application s'y connecte avec un "
                    "utilisateur, une base et des paramètres de connexion.\n\n"
                    "Dans cette bibliothèque, PostgreSQL est le choix "
                    "relationnel principal, et il a **son propre parcours "
                    "dédié** : installation, utilisateurs, persistance, "
                    "sauvegardes et, lorsque nécessaire, réplication et accès "
                    "distant par tunnel [SSH](lexique:ssh).\n\n"
                    "**Rien n'est redéployé d'ici** — "
                    "installer un second cluster, séparé du premier, ne "
                    "ferait que poser la question « lequel mes applications "
                    "doivent-elles viser ? ». Le complément « Faire rejoindre votre PostgreSQL » se contente de "
                    "raccorder un PostgreSQL déjà installé au réseau partagé "
                    "`bdd`, exactement comme les autres bases du catalogue."
                ),
                aller_plus_loin=(
                    "Une application Docker ne doit pas nécessairement "
                    "embarquer PostgreSQL dans le même conteneur. Séparer "
                    "l'application et la base permet notamment de gérer leur "
                    "cycle de vie indépendamment."
                ),
                bilan="PostgreSQL représente ici le SGBD relationnel complet et généraliste.",
                type="manuelle",
            ),

            Etape(
                etape_id="postgresql_rejoindre_bdd",
                logiciel="postgresql",
                titre="Faire rejoindre votre PostgreSQL existant au réseau partagé",
                section="Bases relationnelles",
                requiert=("reseau_bdd",),
                condition="sudo docker ps --format '{{.Names}}' | grep -qx postgres-metier",
                optionnelle=True,
                essentiel=(
                    "On branche le PostgreSQL du parcours dédié sur le réseau `bdd`, **sans "
                    "toucher à sa recette ni le redémarrer** : vos applications pourront "
                    "l'atteindre par son nom, comme les autres bases."
                ),
                explication=(
                    "### Ce que fait la commande\n\n"
                    "`docker network connect bdd postgres-metier` ajoute le "
                    "réseau `bdd` au "
                    "conteneur `postgres-metier` **en plus** de ce qu'il a "
                    "déjà. Rien n'est coupé : les connexions existantes "
                    "(dont le tunnel SSH) continuent de fonctionner "
                    "normalement. La commande est **rejouable** — un "
                    "conteneur déjà membre du réseau n'est pas reconnecté une "
                    "seconde fois.\n\n"
                    "**Ensuite**, une application Docker sur ce même réseau "
                    "atteint PostgreSQL à l'hôte `postgres-metier`, port "
                    "`5432` — exactement comme les autres bases de ce "
                    "parcours."
                ),
                aide_echec=(
                    "Cette étape n'apparaît utile que si `postgres-metier` "
                    "tourne déjà : déroulez d'abord le parcours "
                    "**PostgreSQL** s'il n'existe pas encore. Si le "
                    "conteneur existe mais que la commande échoue, vérifiez "
                    "`sudo docker network ls` (le réseau `bdd` doit exister "
                    "— voir « Créer le réseau partagé des bases de données »)."
                ),
                bilan=(
                    "`postgres-metier` est désormais joignable par son nom "
                    "depuis toute stack Docker qui rejoint le réseau `bdd`, "
                    "en plus de son accès par tunnel SSH."
                ),
                check=(
                    "sudo docker network inspect bdd "
                    "-f '{{range .Containers}}{{.Name}} {{end}}' "
                    "| grep -qw postgres-metier"
                ),
                commandes=(
                    Commande(
                        "sudo sh -c \"docker network inspect bdd "
                        "-f '{{range .Containers}}{{.Name}} {{end}}' "
                        "| grep -qw postgres-metier "
                        "|| docker network connect bdd postgres-metier\"",
                        lisible=(
                            "# Les conteneurs déjà reliés au réseau bdd, sur une ligne…\n"
                            "docker network inspect bdd -f '{{range .Containers}}{{.Name}} {{end}}' |\n"
                            "# …postgres-metier en fait partie (grep -qw : le mot entier) ?\n"
                            "    grep -qw postgres-metier ||\n"
                            "# Sinon (||), on l'y relie\n"
                            "    docker network connect bdd postgres-metier"
                        ),
                        legende=(
                            "Attache postgres-metier au réseau bdd, sauf s'il "
                            "l'a déjà rejoint."
                        ),
                    ),
                ),
                verification=(
                    "sudo docker network inspect bdd "
                    "-f '{{range .Containers}}{{.Name}} {{end}}' "
                    "| grep -qw postgres-metier"
                ),
            ),

            Etape(
                etape_id="mariadb",
                logiciel="mariadb",
                titre="MariaDB",
                section="Bases relationnelles",
                essentiel=(
                    "On présente [MariaDB](lexique:mariadb), l'autre grande base "
                    "relationnelle de l'auto-hébergement. Beaucoup d'applications la "
                    "proposent : mieux vaut la connaître avant d'en avoir besoin."
                ),
                explication=(
                    "MariaDB utilise SQL et fonctionne comme PostgreSQL "
                    "selon le même grand principe : un serveur de base "
                    "reçoit les connexions d'une ou plusieurs "
                    "applications.\n\n"
                    "La différence importante à retenir n'est pas « lequel "
                    "est meilleur », mais que les applications déclarent "
                    "leurs bases compatibles. Une application prévue pour "
                    "PostgreSQL ne peut pas être convertie automatiquement "
                    "en MariaDB simplement parce que les deux parlent SQL."
                ),
                aller_plus_loin=(
                    "MySQL et MariaDB appartiennent à la même famille "
                    "historique, mais une compatibilité supposée n'est pas "
                    "une garantie d'interchangeabilité pour toutes les "
                    "applications."
                ),
                bilan="MariaDB représente l'alternative relationnelle courante à PostgreSQL.",
                type="manuelle",
            ),

            _deploiement(
                etape_id="mariadb_deploiement",
                titre="Déployer un serveur MariaDB",
                section="Bases relationnelles",
                nom="mariadb",
                conteneur="mariadb-bdd",
                compose=_MARIADB_COMPOSE,
                # Sans identifiant, et c'est voulu : `mariadb-admin ping` sort en 0
                # dès que le serveur répond, même si la connexion est refusée.
                # Le mot de passe root n'a donc rien à faire dans la commande.
                verification="sudo docker exec mariadb-bdd mariadb-admin ping --silent",
                essentiel=(
                    "On installe un vrai serveur MariaDB : une base et un utilisateur `app` "
                    "prêts à servir, deux mots de passe générés et distincts (`root` et "
                    "`app`), et le raccordement au réseau partagé `bdd`."
                ),
                explication=(
                    "Ce serveur MariaDB est un déploiement complet, pas une "
                    "maquette : mot de passe `root` généré, base et "
                    "utilisateur applicatifs déjà créés (`app`), données "
                    "persistées dans `__MARIADB_DATA_DIR__`.\n\n"
                    "Les mots de passe sont dans le `compose.yaml` affiché "
                    "dans « Ce qui va se passer » : celui de `root`, et celui de "
                    "l'utilisateur `app`, **différent**. C'est ce dernier que "
                    "votre application doit utiliser.\n\n"
                    "**Pour qu'une application Docker l'utilise**, ajoutez "
                    "`bdd` aux `networks:` de son compose (même bloc "
                    "`external: true` que dans le guide « Comprendre et choisir sa base ») et pointez-la vers "
                    "l'hôte `mariadb-bdd`, port `3306`, jamais "
                    "`127.0.0.1`, qui ne désigne que le serveur lui-même vu "
                    "depuis l'intérieur d'un autre conteneur."
                ),
                aller_plus_loin=(
                    "Le port n'est publié que sur `127.0.0.1` : accessible "
                    "depuis le serveur lui-même (un client SQL en SSH, par "
                    "exemple), jamais depuis le réseau local — un port "
                    "Docker publié sur toutes les interfaces passerait "
                    "au-dessus d'[ufw](lexique:ufw). Pour une application "
                    "installée ailleurs sur ce serveur (donc dans un autre "
                    "projet Compose), c'est le réseau `bdd` qui fait le "
                    "lien, pas ce port."
                ),
                bilan=(
                    "`mariadb-bdd` tourne, joignable par les autres stacks "
                    "Docker sous ce nom sur le réseau `bdd`, et par "
                    "vous-même en local sur `127.0.0.1:3306`. Ses données "
                    "sont conservées dans `__MARIADB_DATA_DIR__`."
                ),
            ),

            Etape(
                etape_id="sqlite",
                logiciel="sqlite",
                titre="SQLite",
                section="Bases relationnelles",
                essentiel=(
                    "On présente [SQLite](lexique:sqlite), une base relationnelle tenue dans "
                    "un simple fichier : ni serveur à entretenir, ni port, ni réseau. Rien "
                    "n'est installé ici."
                ),
                explication=(
                    "SQLite utilise SQL mais son architecture est très "
                    "différente de celle d'un SGBD serveur. L'application "
                    "ouvre directement le fichier de base.\n\n"
                    "C'est particulièrement intéressant pour une petite "
                    "application autonome. La simplicité a cependant des "
                    "limites : SQLite n'est pas automatiquement le bon choix "
                    "pour une application avec beaucoup d'écritures "
                    "concurrentes ou des besoins avancés de réplication et "
                    "d'administration."
                ),
                aller_plus_loin=(
                    "Pour SQLite, la sauvegarde consiste notamment à "
                    "protéger correctement le fichier de base et son "
                    "répertoire. Il faut prendre en compte la façon dont "
                    "l'application écrit dans le fichier avant de choisir "
                    "une méthode de copie."
                ),
                bilan="SQLite montre qu'une base SQL peut exister sans serveur de base de données.",
                type="manuelle",
                optionnelle=True,
                blocs=(
                    BlocAColler(
                        titre="Repère SQLite",
                        destination="Documentation de la stack ou de l'application",
                        langage="text",
                        contenu=_SQLITE_NOTE,
                        explication="Rappelle le fonctionnement particulier de SQLite.",
                    ),
                ),
            ),

            # ══════════════════════════════════════════════════════════════
            #  SECTION 4 — BASES NON RELATIONNELLES ET SPÉCIALISÉES
            # ══════════════════════════════════════════════════════════════
            Etape(
                etape_id="redis",
                logiciel="redis",
                titre="Redis",
                section="Bases non relationnelles et spécialisées",
                essentiel=(
                    "On présente [Redis](lexique:redis), une base en mémoire, très rapide, "
                    "qui range des paires clé-valeur. On la rencontre surtout comme cache, "
                    "pour les sessions ou les files d'attente."
                ),
                explication=(
                    "Redis ne remplace pas PostgreSQL dans une application "
                    "qui a besoin de relations SQL. Son intérêt vient plutôt "
                    "de l'accès très rapide à de petites structures de "
                    "données et de mécanismes adaptés au cache ou aux "
                    "files.\n\n"
                    "La persistance existe, mais le rôle exact de Redis doit "
                    "être défini par l'application : une instance utilisée "
                    "comme cache n'a pas les mêmes exigences qu'une instance "
                    "dont les données sont considérées comme importantes."
                ),
                aller_plus_loin=(
                    "Avant d'ajouter Redis à une stack, vérifiez que "
                    "l'application le demande réellement. Ajouter un "
                    "service uniquement parce qu'il est rapide est une "
                    "excellente façon de créer une dépendance "
                    "supplémentaire pour résoudre un problème imaginaire."
                ),
                bilan="Redis représente ici le modèle clé-valeur et les usages de cache/session.",
                type="manuelle",
            ),

            _deploiement(
                etape_id="redis_deploiement",
                titre="Déployer un serveur Redis",
                section="Bases non relationnelles et spécialisées",
                nom="redis",
                conteneur="redis-bdd",
                compose=_REDIS_COMPOSE,
                # `redis-cli` lit le mot de passe dans `REDISCLI_AUTH` (environnement
                # du conteneur) : rien dans la commande, rien au journal.
                verification="sudo docker exec redis-bdd redis-cli ping | grep -qx PONG",
                essentiel=(
                    "On installe un vrai serveur Redis, protégé par un mot de passe généré "
                    "(l'image n'en impose aucun), et raccordé au réseau partagé `bdd`."
                ),
                explication=(
                    "Ce serveur Redis conserve ses données (persistance AOF "
                    "activée) et n'est pas une maquette à jeter — mais "
                    "rappelez-vous que son usage courant (cache, sessions) "
                    "ne requiert pas forcément de le sauvegarder comme une "
                    "base « source de vérité ».\n\n"
                    "**Pour qu'une application Docker l'utilise**, ajoutez "
                    "`bdd` aux `networks:` de son compose, pointez-la vers "
                    "l'hôte `redis-bdd`, port `6379`, et donnez-lui le mot "
                    "de passe généré à cette étape."
                ),
                aller_plus_loin=(
                    "Le port n'est publié que sur `127.0.0.1`, comme les "
                    "autres bases du catalogue — voir la fiche MariaDB "
                    "pour le détail sur [ufw](lexique:ufw). Le mot de passe "
                    "(`--requirepass`) protège toute connexion, y compris "
                    "depuis le réseau `bdd` : une stack qui le rejoint ne "
                    "peut pas s'y connecter sans le fournir."
                ),
                bilan=(
                    "`redis-bdd` tourne, protégé par mot de passe, "
                    "joignable par les autres stacks Docker sous ce nom sur "
                    "le réseau `bdd`, et par vous-même en local sur "
                    "`127.0.0.1:6379`."
                ),
            ),

            Etape(
                etape_id="mongodb",
                logiciel="mongodb",
                titre="MongoDB",
                section="Bases non relationnelles et spécialisées",
                essentiel=(
                    "On présente [MongoDB](lexique:mongodb), une base qui range des « "
                    "documents » plutôt que des tables : des fiches structurées, proches du "
                    "JSON."
                ),
                explication=(
                    "Les documents MongoDB utilisent un modèle proche du "
                    "JSON, avec des champs qui peuvent contenir des "
                    "structures imbriquées. Ce modèle peut être pratique "
                    "pour certaines applications où les objets manipulés "
                    "évoluent ou sont naturellement documentaires.\n\n"
                    "MongoDB n'est pas une version simplifiée de "
                    "PostgreSQL : le modèle de données et les choix de "
                    "conception sont différents."
                ),
                aller_plus_loin=(
                    "Le choix MongoDB doit venir du modèle de données ou "
                    "des contraintes de l'application. Convertir une "
                    "application relationnelle vers MongoDB n'est pas un "
                    "simple changement d'image Docker."
                ),
                bilan="MongoDB représente le modèle documentaire dans le catalogue.",
                type="manuelle",
            ),

            _deploiement(
                etape_id="mongodb_deploiement",
                titre="Déployer un serveur MongoDB",
                section="Bases non relationnelles et spécialisées",
                nom="mongodb",
                conteneur="mongodb-bdd",
                compose=_MONGO_COMPOSE,
                verification=(
                    "sudo docker exec mongodb-bdd mongosh --quiet --eval "
                    "\"db.adminCommand('ping').ok\""
                ),
                essentiel=(
                    "On installe un vrai serveur MongoDB, avec un compte administrateur et un"
                    " mot de passe générés, l'identification déjà active, et le raccordement "
                    "au réseau partagé `bdd`."
                ),
                explication=(
                    "Ce serveur MongoDB est prêt à héberger de vraies "
                    "données : compte administrateur créé (`admin`), "
                    "authentification déjà active, données persistées dans "
                    "`__MONGODB_DATA_DIR__`.\n\n"
                    "**Pour qu'une application Docker l'utilise**, ajoutez "
                    "`bdd` à ses `networks:` et pointez-la vers l'hôte "
                    "`mongodb-bdd`, port `27017`, avec les identifiants "
                    "générés à cette étape."
                ),
                aller_plus_loin=(
                    "Le compte créé ici est le compte **administrateur** "
                    "(`MONGO_INITDB_ROOT_USERNAME`/`_PASSWORD`), avec tous "
                    "les droits. Pour une application, il est plus prudent "
                    "de lui créer ensuite un compte dédié, limité à sa "
                    "propre base — le même principe que le rôle en lecture "
                    "seule créé pour PostgreSQL dans le parcours dédié."
                ),
                bilan=(
                    "`mongodb-bdd` tourne, joignable par les autres stacks "
                    "Docker sous ce nom sur le réseau `bdd`, et par "
                    "vous-même en local sur `127.0.0.1:27017`."
                ),
            ),

            Etape(
                etape_id="influxdb",
                logiciel="influxdb",
                titre="InfluxDB",
                section="Bases non relationnelles et spécialisées",
                essentiel=(
                    "On présente [InfluxDB](lexique:influxdb), une base faite pour les "
                    "mesures datées : processeur, température, consommation… relevées en "
                    "continu."
                ),
                explication=(
                    "InfluxDB est particulièrement adapté aux données qui "
                    "arrivent continuellement avec une dimension "
                    "temporelle. Son intérêt apparaît donc dans le "
                    "monitoring, les capteurs et d'autres mesures "
                    "historiques.\n\n"
                    "Ce n'est pas une alternative générale à PostgreSQL. "
                    "Une base spécialisée est pertinente lorsque le type de "
                    "données et les requêtes correspondent à son modèle."
                ),
                aller_plus_loin=(
                    "Une architecture de monitoring peut utiliser plusieurs "
                    "composants : une collecte de métriques, une base de "
                    "séries temporelles et une interface de visualisation. "
                    "Il ne faut pas confondre ces rôles."
                ),
                bilan="InfluxDB représente les bases spécialisées pour les séries temporelles.",
                type="manuelle",
            ),

            _deploiement(
                etape_id="influxdb_deploiement",
                titre="Déployer un serveur InfluxDB",
                section="Bases non relationnelles et spécialisées",
                nom="influxdb",
                conteneur="influxdb-bdd",
                compose=_INFLUX_COMPOSE,
                verification="sudo docker exec influxdb-bdd influx ping",
                essentiel=(
                    "On installe un vrai serveur InfluxDB, prêt à recevoir des mesures : "
                    "organisation, emplacement et jeton d'accès déjà créés, et raccordement "
                    "au réseau partagé `bdd`."
                ),
                explication=(
                    "Ce serveur InfluxDB est initialisé avec une "
                    "organisation, un bucket et un jeton d'accès "
                    "(`__ALEA_2__`, distinct du mot de passe administrateur) : "
                    "tout ce qu'il faut pour qu'une application écrive des "
                    "mesures dès le démarrage.\n\n"
                    "**Pour qu'une application Docker l'utilise**, ajoutez "
                    "`bdd` à ses `networks:` et pointez-la vers l'URL "
                    "`http://influxdb-bdd:8086`, avec l'organisation "
                    "`local`, le bucket `metrics` et ce jeton."
                ),
                aller_plus_loin=(
                    "Le jeton généré ici est un jeton **admin**, avec tous "
                    "les droits sur toutes les organisations. InfluxDB "
                    "permet de créer des jetons plus restreints (une seule "
                    "organisation, lecture seule, un seul bucket) — "
                    "pertinent si plusieurs applications distinctes doivent "
                    "écrire dans des buckets séparés sans se voir entre "
                    "elles."
                ),
                bilan=(
                    "`influxdb-bdd` tourne, joignable par les autres stacks "
                    "Docker sous ce nom sur le réseau `bdd`, et par "
                    "vous-même en local sur `127.0.0.1:8086`."
                ),
            ),

            # ══════════════════════════════════════════════════════════════
            #  SECTION 5 — FAIRE LE BON CHOIX
            # ══════════════════════════════════════════════════════════════
            Etape(
                etape_id="choisir",
                logiciel="guide_bases",
                titre="Choisir la bonne base pour une application",
                section="Faire le bon choix",
                essentiel=(
                    "On termine par la règle qui guide le choix : c'est l'application qui "
                    "décide de sa base. PostgreSQL, MariaDB, SQLite et MongoDB ne sont pas "
                    "interchangeables, même si tous stockent des données."
                ),
                explication=(
                    "Avant d'installer une base, cherchez dans la "
                    "documentation de l'application :\n\n"
                    "- les bases officiellement supportées ;\n"
                    "- la version recommandée ;\n"
                    "- les besoins en cache ou en file ;\n"
                    "- les exigences de persistance et de sauvegarde ;\n"
                    "- **comment l'atteindre** : intégrée à son compose (le "
                    "plus simple), ou via le réseau `bdd` si vous préférez "
                    "une base partagée (deuxième page de ce guide).\n\n"
                    "Dans la bibliothèque, PostgreSQL est utilisé lorsque "
                    "l'application le demande ou lorsque c'est le choix "
                    "retenu pour la stack. Les autres bases sont "
                    "disponibles parce qu'elles répondent à d'autres "
                    "modèles ou à d'autres applications."
                ),
                aller_plus_loin=(
                    "Une bonne architecture minimise les dépendances "
                    "inutiles. Une application qui fonctionne correctement "
                    "avec SQLite n'a pas forcément besoin d'un PostgreSQL "
                    "dédié ; une application qui exige PostgreSQL ne doit "
                    "pas être forcée à utiliser SQLite."
                ),
                bilan=(
                    "Vous savez maintenant distinguer les trois grandes "
                    "familles relationnelles présentées ici et trois "
                    "modèles non relationnels ou spécialisés — et comment "
                    "brancher une application sur l'une d'elles, qu'elle "
                    "soit intégrée à son compose ou déployée à part sur le "
                    "réseau `bdd`."
                ),
                type="manuelle",
            ),
        ),
    )


# ── FAKE À ÉTAT ──────────────────────────────────────────────────────────
# Les quatre déploiements écrivent un compose puis lancent `docker compose up
# -d` : le marqueur est posé par cette DERNIÈRE commande (comme dans
# `docker_apps.py`), pas par l'écriture du fichier — une commande
# intermédiaire en échec laisse donc l'étape « à faire », comme sur un vrai
# serveur. Les vérifications de santé (mariadb-admin ping, redis-cli ping,
# mongosh, influx ping) répondent via des fixtures génériques
# inconditionnelles (`core/fake_fixtures.py`) : elles ne construisent aucun
# état, elles constatent juste qu'un serveur répond — donc aucun wiring
# d'état nécessaire ici pour elles.
FAKE_ETAT: list[tuple[str, str]] = [
    # Le `'` final distingue la commande d'action (`sh -c '… || docker
    # network create bdd'`) du check (`docker network ls … grep -qx bdd`), qui
    # ne le contient pas — sans quoi le check court-circuiterait l'action.
    (r"docker network create bdd'", "reseau_bdd_ok"),
    (r"docker network connect bdd postgres-metier", "pg_bdd_join_ok"),
    (r"mariadb/compose\.yaml up -d", "mariadb_ok"),
    (r"redis/compose\.yaml up -d", "redis_ok"),
    (r"mongodb/compose\.yaml up -d", "mongodb_ok"),
    (r"influxdb/compose\.yaml up -d", "influxdb_ok"),
]

FAKE_CHECKS: list[tuple[str, str]] = [
    (r"grep -qx bdd", "reseau_bdd_ok"),
    # Condition volontairement toujours fausse en fake : postgresql.py ne
    # pose aucun marqueur observable par `docker ps` (son idempotence est
    # fondée sur un fichier), donc rien ne simule ici un PostgreSQL déjà
    # déployé — l'étape s'affiche honnêtement NON_CONCERNÉE dans le bac à
    # sable, plutôt que de prétendre un état qui n'existe pas.
    (
        r"docker ps --format '\{\{\.Names\}\}' \| grep -qx postgres-metier",
        "postgres_metier_absent_en_fake",
    ),
    # Distinct de la commande d'action ci-dessus : celle-ci n'a jamais « sudo
    # docker network inspect » en tête (le sudo unique est consommé par le
    # `sh -c` englobant), seul le check/verification autonome l'a.
    (r"sudo docker network inspect bdd -f", "pg_bdd_join_ok"),
    (r"test -f \S+/mariadb/compose\.yaml", "mariadb_ok"),
    (r"test -f \S+/redis/compose\.yaml", "redis_ok"),
    (r"test -f \S+/mongodb/compose\.yaml", "mongodb_ok"),
    (r"test -f \S+/influxdb/compose\.yaml", "influxdb_ok"),
]
