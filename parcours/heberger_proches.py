"""parcours/heberger_proches.py — parcours « Héberger pour ses proches » (brique 29).

Un serveur allumé en permanence peut héberger le salon vocal d'un groupe d'amis, une
petite instance du fédiverse, ou un serveur de jeu. Ce parcours accompagne ce pas —
en distinguant clairement **héberger pour dix personnes qu'on connaît** et **ouvrir
un service public**, qui est un autre métier.

Ce fichier n'ajoute que du CONTENU : le moteur (brique 12) n'est pas modifié. Voir
`parcours/demo.py` pour l'anatomie du format et `parcours/GUIDE.md` pour les règles.

────────────────────────────────────────────────────────────────────────────────
DÉCISION STRUCTURANTE : PRIVÉ PAR DÉFAUT, PUBLIC JAMAIS PAR DÉFAUT
────────────────────────────────────────────────────────────────────────────────
Chaque service est déployé en **accès fermé** (mot de passe pour Mumble, inscriptions
fermées pour GoToSocial, liste blanche pour Minecraft). Ouvrir au public est un geste
**manuel, hors parcours**, décrit au bilan. Entre « dix amis » et « tout le monde », ce
n'est pas la charge qui change, c'est le métier : modération, signalements, cadre
légal, disponibilité attendue. Un test (`tests/test_heberger_proches.py`) vérifie
qu'aucune config n'ouvre les inscriptions.

TON (repris de la brique 28) : les responsabilités sont énoncées **une fois**, à leur
place (l'étape `responsabilites`), factuellement. Pas de mise en garde répétée en tête
de chaque installation — un test de ton le vérifie. Chaque logiciel est présenté par
quatre questions : à quoi ça sert / ce que ça remplace / ce que ça coûte / pourquoi on
pourrait s'en passer.

PÉRIMÈTRE : Mumble (discussion), GoToSocial (fédiverse), Minecraft (jeu). Matrix et
Mastodon ont été écartés — trop lourds pour le gain auprès d'un petit cercle ; GoToSocial
suffit à découvrir la fédération. Ce sont des candidats pour plus tard.

CHOIX TECHNIQUES : images épinglées (jamais `:latest`), **tags à confirmer sur le vrai
serveur** au moment de la réalisation (convention des briques 14/26/27/28). GoToSocial
porte un nom de domaine dans son compose (`GTS_HOST`) : c'est la seule valeur à adapter.

PARCOURS « AVANCÉ » — DÉPLOIEMENT PAR L'UTILISATEUR (revu le 11/08/2026) : les trois
installations (Mumble, GoToSocial, Minecraft) ne sont plus des étapes à commandes mais
des étapes **manuelles** portant un `BlocAColler` : l'assistant fournit le `compose.yaml`,
l'utilisateur le colle dans **Dockge**, l'**adapte** (domaine GTS, liste blanche Minecraft)
puis déploie lui-même. C'est ce qui règle proprement l'édition du compose avant démarrage,
sans commande éditable ni modification du moteur. Conséquence : pas de `ufw` pour Mumble et
Minecraft (le conteneur publie son port directement, seule la redirection box reste
manuelle, cf. bilan). GoToSocial, lui, ne publie aucun port : comme les applis du
catalogue (26), il rejoint la famille de réseau `web` (parcours Docker, core/reseaux.py) et
s'atteint par `gotosocial:8080` — 80/443 sont déjà ouverts dans `ufw` depuis l'installation
de NPM, rien à ajouter ici. Même motif que Paperless (catalogue, 26).

EXCEPTION : `mumble_prep` (revue le 17/08/2026). L'image mumblevoip/mumble-server tourne
en UID/GID 10000 ; un dossier `./data` créé par Docker au premier `up` appartient à root,
et l'entrypoint échoue alors en écriture (« Permission denied ») — constaté en usage réel.
Une seule étape à commandes précède donc le collage manuel de Mumble : elle prépare
`__STACKS_DIR__/mumble/data` avec les bons droits, sans toucher au compose lui-même. C'est
la seule étape de ce parcours qui exécute quelque chose — d'où un fake à état minimal.
"""
from __future__ import annotations

from core.backup_sources import ArchiveSpec, SourceSauvegarde
from core.parcours import BlocAColler, Commande, Etape, Logiciel, Parcours

# ── Composes (affichés intégralement à l'utilisateur avant écriture) ──────────
_COMPOSE_MUMBLE = """\
services:
  mumble:
    image: mumblevoip/mumble-server:v1.5.939-0
    container_name: mumble
    restart: unless-stopped
    ports:
      - "64738:64738/tcp"
      - "64738:64738/udp"
    environment:
      - MUMBLE_CONFIG_serverpassword=__ALEA__
    volumes:
      - ./data:/data
"""

_COMPOSE_GOTOSOCIAL = """\
services:
  gotosocial:
    image: superseriousbusiness/gotosocial:0.22.6
    container_name: gotosocial
    restart: unless-stopped
    environment:
      # ↓↓↓ REMPLACEZ ce domaine par le vôtre avant d'écrire le fichier ↓↓↓
      - GTS_HOST=social.mondomaine.fr
      - GTS_PROTOCOL=https
      - GTS_DB_TYPE=sqlite
      - GTS_DB_ADDRESS=/gotosocial/storage/sqlite.db
      - GTS_ACCOUNTS_REGISTRATION_OPEN=false
      - GTS_LETSENCRYPT_ENABLED=false
      - GTS_TRUSTED_PROXIES=172.16.0.0/12
    volumes:
      - ./data:/gotosocial/storage
    networks:
      - web

networks:
  web:
    external: true
"""

_COMPOSE_MINECRAFT = """\
services:
  minecraft:
    image: itzg/minecraft-server:java25
    container_name: minecraft
    restart: unless-stopped
    ports:
      - "25565:25565/tcp"
    environment:
      - EULA=TRUE
      - WHITELIST=pseudo1,pseudo2
      - ENFORCE_WHITELIST=TRUE
      - MEMORY=2G
    volumes:
      - ./data:/data
    stdin_open: true
    tty: true
"""

# ── Sources de sauvegarde pour la brique 53 (couverture), PAS pour la 47 ────
# Déploiement manuel (`BlocAColler`) : aucune étape satellite `type="speciale"`
# n'a de moment fiable où s'accrocher, même raison que Homepage/Authelia
# (`acces_services.py`). `container_name:` est DÉJÀ fixé dans les trois
# composes ci-dessus, donc pas de correctif à faire ici — seulement les
# recettes, pour que l'onglet Couverture reprenne le rappel que l'étape
# `sauvegardes` de ce parcours donne déjà en prose.
#
# Toutes À FROID (`mode="arret"`, 23/09/2026) : `murmur.sqlite`, la base
# SQLite de GoToSocial (écrite en continu par la fédération) et le monde
# Minecraft (enregistré en permanence ; l'arrêt, lui, le sauve proprement —
# `docker stop -t 60` lui en laisse le temps). Voir la note « Archives À
# FROID » de `parcours/catalogue.py`.
SPEC_BACKUP_MUMBLE = SourceSauvegarde(
    id="mumble", libelle="Mumble",
    archive=ArchiveSpec(conteneur="mumble", chemins=".", base="/data", mode="arret"),
)
SPEC_BACKUP_GOTOSOCIAL = SourceSauvegarde(
    id="gotosocial", libelle="GoToSocial",
    archive=ArchiveSpec(conteneur="gotosocial", chemins=".", base="/gotosocial/storage",
                        mode="arret"),
)
SPEC_BACKUP_MINECRAFT = SourceSauvegarde(
    id="minecraft", libelle="Minecraft",
    archive=ArchiveSpec(conteneur="minecraft", chemins=".", base="/data", mode="arret"),
)


# Les fiches du catalogue : trois services, et le guide à lire avant de s'y mettre.
_LOGICIELS = (
    Logiciel(
        "guide_proches", "Ce dont vous devenez responsable", rayon="Entre proches", guide=True,
        accroche="À lire avant d'héberger les données de quelqu'un d'autre.",
    ),
    Logiciel(
        "mumble", "Mumble", "Un salon vocal pour le groupe.",
        "Entre proches", remplace="Le vocal de Discord, TeamSpeak",
        besoins="Dockge en place, et le port 64738 ouvert sur la box",
        acces="L'application Mumble, avec le mot de passe du salon",
        mention="À déployer vous-même", mots="vocal voix audio jeu", avec=("sauvegardes",),
    ),
    Logiciel(
        "gotosocial", "GoToSocial", "Une petite instance du fédiverse, compatible Mastodon.",
        "Entre proches", remplace="Twitter, Facebook entre proches",
        besoins="Dockge, un nom de domaine, et NPM ou Pangolin",
        acces="Une application Mastodon, à votre adresse",
        mention="Nom de domaine obligatoire", mots="mastodon reseau social fediverse",
        avec=("sauvegardes",),
    ),
    Logiciel(
        "minecraft", "Minecraft", "Un monde persistant, sur liste blanche.",
        "Entre proches", remplace="Un Realm ou un serveur loué",
        besoins="Dockge en place, et le port 25565 ouvert sur la box",
        acces="Le jeu Minecraft, à l'adresse du serveur",
        mention="À déployer vous-même", mots="jeu jouer realms", avec=("sauvegardes",),
    ),
)


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="heberger_proches",
        titre="Héberger pour ses proches (discussion, fédiverse, jeu)",
        categorie="installation",
        presentation="catalogue",
        logiciels=_LOGICIELS,
        description=(
            "### Mettre son serveur au service de quelques proches\n\n"
            "Un serveur allumé en permanence peut faire bien plus que sauvegarder "
            "vos fichiers : un **salon vocal** pour un groupe d'amis, une petite "
            "instance du **[fédiverse](lexique:fediverse)**, un **serveur de jeu**. "
            "C'est le prolongement direct de l'idée du projet — héberger soi-même "
            "plutôt que louer une place chez un géant.\n\n"
            "Ce parcours installe trois services, chacun **en accès fermé** : ils "
            "sont pensés pour un petit cercle qu'on connaît. Ouvrir un service au "
            "**public** est un autre métier — le parcours l'explique, mais ne le "
            "fait pas.\n\n"
            "**Vous voilà dans la cour des grands.** Ici, l'assistant ne déploie plus "
            "à votre place : pour chaque service, il vous **fournit le `compose.yaml`** "
            "et vous le déployez **vous-même dans Dockge** — créer la stack, coller le "
            "fichier, l'adapter si besoin, cliquer sur *Déployer*. C'est la vraie façon "
            "de tenir un serveur, et vous en avez maintenant l'habitude.\n\n"
            "Comme ailleurs, **survolez les lignes surlignées** des fichiers à "
            "coller, et les mots en bleu des commandes : chacun s'explique."
        ),
        etapes=(
            # ══ 1. Comprendre (manuelle) ═══════════════════════════════════════
            Etape(
                etape_id="comprendre",
                logiciel="guide_proches",
                titre="Héberger pour dix, ce n'est pas ouvrir au public",
                sous_titre="Trois familles de services",
                section="Comprendre avant d'installer",
                type="manuelle",
                optionnelle=True,
                essentiel=(
                    "On distingue avant tout deux choses : héberger un service pour quelques "
                    "proches qu'on connaît, et l'ouvrir à des inconnus. On reste ici "
                    "dans le premier cas."
                ),
                explication=(
                    "**Pourquoi cette étape ?**\n\n"
                    "Partons d'un besoin concret : **discuter**, **jouer**, ou "
                    "**partager un espace commun** avec des proches. Trois familles "
                    "de services y répondent, et le catalogue en propose un exemple de "
                    "chaque :\n\n"
                    "1. **Communication** — un salon vocal (Mumble) ;\n"
                    "2. **[Fédiverse](lexique:fediverse)** — un petit réseau social "
                    "(GoToSocial) ;\n"
                    "3. **Jeu** — un serveur de jeu persistant (Minecraft).\n\n"
                    "**Trois niveaux d'ouverture à distinguer :**\n\n"
                    "- un service **fermé** : seuls les gens que vous invitez y "
                    "entrent (c'est là que s'arrête ce catalogue) ;\n"
                    "- un service **[fédéré](lexique:federation)** : fermé aux "
                    "inscriptions, mais qui **échange** avec d'autres serveurs "
                    "indépendants (le fédiverse) ;\n"
                    "- un service **public** : n'importe qui peut créer un compte. "
                    "C'est un autre métier, volontairement hors de ce catalogue.\n\n"
                    "**Et Discord, Skype, WhatsApp ?** Ces services **ne "
                    "s'auto-hébergent pas** : ils appartiennent à une entreprise et "
                    "tournent sur ses serveurs. L'intérêt d'héberger soi-même, c'est "
                    "justement de ne plus en dépendre — avec la contrepartie que "
                    "c'est désormais **vous** qui tenez le service."
                ),
                bilan=(
                    "Vous savez ce que ces services couvrent — et ce qu'ils laissent "
                    "volontairement de côté. Voyons d'abord les prérequis."
                ),
            ),
            # ══ 2. Prérequis (commandes) ═══════════════════════════════════════
            Etape(
                etape_id="prerequis",
                logiciel="guide_proches",
                titre="Prérequis : domaine, NPM, ports",
                optionnelle=True,
                essentiel=(
                    "On vérifie ce dont les services auront besoin. GoToSocial, un service "
                    "web, demande un nom de domaine et un reverse proxy (NPM ou Pangolin). "
                    "Mumble et Minecraft passent, eux, par leur propre port."
                ),
                explication=(
                    "**Pourquoi ?**\n\n"
                    "Deux types de services cohabitent ici, et ils "
                    "n'ont pas les mêmes prérequis :\n\n"
                    "- **GoToSocial** est un service **web** : il lui faut un "
                    "[nom de domaine](lexique:nom-de-domaine) qui pointe vers votre "
                    "IP, un [reverse proxy](lexique:reverse-proxy) "
                    "(**Nginx Proxy Manager**, voir la fiche [Publier un service sur "
                    "Internet avec NPM](fiche:usage_npm)) et un "
                    "[certificat](lexique:certificat) HTTPS. Les ports **80/443** "
                    "doivent être joignables ;\n"
                    "- **Mumble** et **Minecraft** utilisent leur **propre "
                    "protocole** sur un **[port](lexique:port) dédié** (64738 et "
                    "25565) : ils ne passent **pas** par NPM ni par HTTP.\n\n"
                    "**Vérifier que votre domaine résout vers le serveur** (adaptez "
                    "le domaine) :\n\n"
                    "```bash\n"
                    "getent hosts social.mondomaine.fr\n"
                    "```\n\n"
                    "L'adresse renvoyée doit être l'**IP publique de votre box**. Si "
                    "rien ne s'affiche, l'enregistrement [DNS](lexique:dns) n'est pas "
                    "en place (voir la fiche [Publier un service sur Internet avec "
                    "NPM](fiche:usage_npm)).\n\n"
                    "Les commandes confirment que Docker répond, puis listent les "
                    "conteneurs : cherchez-y **nginx-proxy-manager** ou **pangolin**."
                ),
                aide_echec=(
                    "`docker --version` échoue ? Faites d'abord le parcours « 2 - "
                    "Débuter un serveur avec Docker ». Ni NPM ni Pangolin dans la "
                    "liste ? Installez l'un des deux (parcours « 3 - Accéder à ses "
                    "services ») : il publie GoToSocial derrière un domaine et un "
                    "certificat."
                ),
                bilan=(
                    "Docker répond et vous savez vérifier votre domaine et la "
                    "présence de NPM. Reste l'étape la plus importante avant "
                    "d'installer quoi que ce soit."
                ),
                commandes=(
                    Commande(
                        "docker --version",
                        legende="Vérifie que Docker est installé.",
                    ),
                    Commande(
                        "docker ps --format '{{.Names}}'",
                        legende="Liste les conteneurs en cours (cherchez nginx-proxy-manager).",
                    ),
                ),
                check="docker --version",
                verification="docker --version",
            ),
            # ══ 3. Responsabilités (manuelle) ═══════════════════════════════════
            # La page « responsabilités » : un engagement qu'on coche, pas une
            # fenêtre de confirmation (règle du 02/01/2027). Les
            # installations portent requiert=("responsabilites",) : elles refusent de
            # partir tant que celle-ci n'est pas cochée (mécanisme de la brique 12).
            Etape(
                etape_id="responsabilites",
                logiciel="guide_proches",
                titre="Ce dont vous devenez responsable",
                sous_titre="À lire et cocher avant d'installer",
                type="manuelle",
                optionnelle=True,
                essentiel=(
                    "On fait le point sur ce qu'on prend en charge en hébergeant pour "
                    "d'autres : leurs données, une disponibilité, une identité liée à votre "
                    "domaine. Lisez-le une fois, puis cochez pour accéder aux installations."
                ),
                explication=(
                    "**Pourquoi cette étape ?**\n\n"
                    "Dès que votre serveur héberge les données ou les activités "
                    "d'autres personnes, quelques responsabilités deviennent "
                    "concrètes. Les voici en entier, une fois, sans dramatiser.\n\n"
                    "- **Les données des autres.** Vos amis vous confient leurs "
                    "messages et leurs comptes. Une panne **sans sauvegarde**, ce "
                    "sont **leurs** données perdues, pas seulement les vôtres — d'où "
                    "l'étape *Sauvegardes* plus loin, et les pages **Sauvegardes** "
                    "et **Restauration** de l'appli. C'est le point le "
                    "plus concret et le plus souvent négligé.\n"
                    "- **La disponibilité.** Couper le serveur pour bricoler, c'est "
                    "couper le service de tout le monde. Prévenez, ou choisissez vos "
                    "horaires.\n"
                    "- **L'identité liée au domaine.** Sur le fédiverse, les comptes "
                    "sont `@untel@mondomaine`. Abandonner le domaine ou arrêter le "
                    "service, c'est faire disparaître ces identités et leurs "
                    "abonnements — ce n'est **pas réversible**. N'ouvrez pas un "
                    "service que vous ne comptez pas tenir au moins un an.\n"
                    "- **La modération.** En cercle fermé, elle se règle entre amis. "
                    "**Ouvert au public**, c'est un métier : signalements, spam, "
                    "contenus illicites à traiter. C'est précisément pourquoi ces "
                    "services restent fermés.\n"
                    "- **Le cadre légal.** Héberger un service accessible à d'autres "
                    "fait de vous un hébergeur. En cercle privé le sujet reste "
                    "léger ; en public il devient réel. *Cette application informe, "
                    "elle ne donne pas d'avis juridique* — renseignez-vous auprès des "
                    "ressources adaptées.\n"
                    "- **La [fédération](lexique:federation).** Se fédérer, c'est "
                    "recevoir et stocker du contenu venu d'autres serveurs, et "
                    "pouvoir en être coupé (*défédéré*). Deuxième raison de commencer "
                    "fermé.\n\n"
                    "**Cochez « C'est fait » pour confirmer que vous avez lu ce qui "
                    "précède.** Les installations ne s'exécuteront qu'ensuite."
                ),
                bilan=(
                    "Vous savez ce que vous prenez en charge. Les installations sont "
                    "maintenant accessibles — toutes optionnelles."
                ),
            ),
            # ══ 3bis. Préparer le dossier de données de Mumble (commandes) ══════
            # L'image mumblevoip/mumble-server tourne en UID/GID 10000 : un dossier
            # créé par Docker au premier `up` appartient à root, et l'entrypoint
            # échoue alors avec « Permission denied » en écrivant sa configuration
            # dans /data. On prépare donc le dossier — et ses droits — AVANT que
            # l'utilisateur ne colle et déploie le compose dans Dockge.
            Etape(
                etape_id="mumble_prep",
                logiciel="mumble",
                titre="Préparer le dossier de données de Mumble",
                section="Installer les services",
                optionnelle=True,
                requiert=("responsabilites",),
                essentiel=(
                    "On prépare le dossier de données de Mumble, avec les bons droits, "
                    "**avant** son premier démarrage. Sans cela, Docker le créerait au nom de"
                    " root, et Mumble ne pourrait pas y écrire."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Sans elle, Docker crée `./data` "
                    "automatiquement au premier démarrage, mais appartenant à "
                    "`root` — alors que Mumble tourne avec un utilisateur interne "
                    "dédié (UID/GID `10000`), qui ne peut alors pas y écrire. "
                    "L'erreur typique : `/entrypoint.sh: ... /data/mumble_server_"
                    "config.ini: Permission denied`, et le conteneur s'arrête "
                    "aussitôt.\n\n"
                    "En créant le dossier à l'avance et en le donnant à cet "
                    "utilisateur, Mumble peut écrire dès son premier lancement."
                ),
                bilan="Le dossier de données de Mumble est prêt à recevoir le conteneur.",
                # Le propriétaire compte autant que l'existence (14/10/2026) : un
                # dossier déjà créé par Docker, donc à root, passait le simple
                # `test -d` et l'étape se disait faite alors que Mumble ne pouvait
                # toujours pas y écrire.
                check='test "$(stat -c %u __STACKS_DIR__/mumble/data 2>/dev/null)" = 10000',
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/mumble/data",
                        legende="Crée le dossier de données de Mumble.",
                    ),
                    Commande(
                        "sudo chown -R 10000:10000 __STACKS_DIR__/mumble/data",
                        legende="Donne le dossier à l'utilisateur interne de Mumble (uid 10000), sinon il ne peut pas y écrire.",
                    ),
                ),
            ),
            # ══ 4. Mumble (commandes, optionnelle) ═════════════════════════════
            Etape(
                etape_id="mumble",
                logiciel="mumble",
                titre="Mumble : un salon vocal pour le groupe",
                type="manuelle",
                optionnelle=True,
                requiert=("responsabilites",),
                essentiel=(
                    "On installe Mumble, un salon vocal pour le groupe : un seul conteneur, "
                    "très peu de ressources, protégé par un mot de passe. Votre premier "
                    "déploiement à la main dans Dockge (préparez d'abord son dossier)."
                ),
                explication=(
                    "**À quoi ça sert ?** Un **serveur vocal** pour parler à "
                    "plusieurs — l'équivalent d'un salon vocal Discord, mais chez "
                    "vous.\n\n"
                    "**Ce que ça remplace :** le vocal d'un Discord ou d'un TeamSpeak "
                    "hébergé ailleurs.\n\n"
                    "**Ce que ça coûte :** presque rien — un seul "
                    "[conteneur](lexique:conteneur), pas de base de données, une "
                    "latence excellente.\n\n"
                    "**Pourquoi on pourrait s'en passer :** Mumble ne fait que la "
                    "voix — pas de texte persistant, pas de partage d'écran. Pour un "
                    "groupe qui veut tout ça, il faudra un autre outil, plus lourd.\n\n"
                    "**L'accès est protégé par un mot de passe** (`serverpassword` "
                    "dans le compose de l'onglet « À coller », généré pour vous) : c'est lui qui "
                    "garde le salon fermé. Communiquez-le à vos proches par un canal "
                    "sûr — il est lisible dans le compose que vous allez coller.\n\n"
                    "Le conteneur **publie directement le port 64738** (TCP **et** "
                    "UDP), le port propre de Mumble : aucun réglage de pare-feu à "
                    "faire ici, seule la redirection sur la box reste à poser (voir "
                    "*bilan*).\n\n"
                    "**Dans Dockge :** créez une nouvelle stack nommée `mumble`, "
                    "collez le bloc ci-dessous dans son `compose.yaml`, puis "
                    "**Déployer**. Revenez ensuite ici cocher l'étape (ou "
                    "**Vérifier** si l'appli est connectée)."
                ),
                aide_echec=(
                    "Le conteneur ne démarre pas ? Regardez ses logs dans Dockge. "
                    "Personne ne se connecte de l'extérieur ? Le port 64738 n'est "
                    "sans doute pas redirigé sur la box (voir l'étape *bilan*)."
                ),
                bilan=(
                    "Mumble tourne, protégé par mot de passe. Donnez à vos proches "
                    "l'adresse du serveur, le port et le mot de passe."
                ),
                blocs=(
                    BlocAColler(
                        titre="compose.yaml",
                        destination="Dockge > nouvelle stack « mumble » > compose.yaml",
                        langage="yaml",
                        contenu=_COMPOSE_MUMBLE,
                        annotations=(
                            ("MUMBLE_CONFIG_serverpassword=",
                             "Le mot de passe du salon, généré pour vous : sans lui, "
                             "personne n'entre. À transmettre à vos proches."),
                            ('"64738:64738/tcp"', "Le port de Mumble, ouvert à tout le réseau : "
                             "c'est par lui que vos proches se connectent."),
                            ('"64738:64738/udp"', "Le même port en UDP, pour la voix."),
                        ),
                        explication=(
                            "Décrit le conteneur Mumble, son volume de données et le "
                            "port 64738 (TCP+UDP). Le mot de passe du salon y est "
                            "généré par l'assistant."
                        ),
                    ),
                ),
            ),
            # ══ 5. GoToSocial (commandes, optionnelle) ═════════════════════════
            Etape(
                etape_id="gotosocial",
                logiciel="gotosocial",
                titre="GoToSocial : une petite instance du fédiverse",
                type="manuelle",
                optionnelle=True,
                requiert=("responsabilites",),
                essentiel=(
                    "On installe GoToSocial, une petite instance du fédiverse compatible "
                    "Mastodon : vos proches y ont leur compte, inscriptions fermées, publiée "
                    "derrière votre reverse proxy."
                ),
                explication=(
                    "**À quoi ça sert ?** Donner à quelques proches un **compte de "
                    "réseau social** sur **votre** serveur, tout en découvrant le "
                    "**[fédiverse](lexique:fediverse)** : votre instance publie et "
                    "échange avec d'autres serveurs indépendants via "
                    "**[ActivityPub](lexique:activitypub)** (le protocole de "
                    "Mastodon).\n\n"
                    "**Ce que ça remplace :** un compte sur une grosse instance "
                    "Mastodon publique — ici, c'est vous l'instance.\n\n"
                    "**Ce que ça coûte :** modéré — GoToSocial est bien plus léger "
                    "que Mastodon (une base SQLite intégrée, un seul conteneur), mais "
                    "il lui faut un domaine, un certificat et NPM.\n\n"
                    "**Pourquoi on pourrait s'en passer :** pour un simple réseau "
                    "social sans envie d'administrer une instance, un service "
                    "existant reste plus simple.\n\n"
                    "**Inscriptions fermées :** `GTS_ACCOUNTS_REGISTRATION_OPEN=false` "
                    "— vous créez les comptes vous-même. Attention : *fermé aux "
                    "inscriptions* ne veut pas dire *isolé*. La "
                    "[fédération](lexique:federation) fait **entrer et sortir** du "
                    "contenu même si personne ne peut créer librement de compte.\n\n"
                    "**Le domaine fait partie de l'identité.** Les comptes seront "
                    "`@vous@social.mondomaine.fr`. En changer plus tard est une "
                    "**migration**, pas un simple réglage : choisissez-le "
                    "**définitivement** avant de commencer.\n\n"
                    "**Derrière NPM ou Pangolin, pas de port publié :** comme les applis du "
                    "catalogue, le conteneur rejoint la famille de réseau `web` (créée "
                    "au début du parcours Docker) plutôt que de publier un port "
                    "sur l'hôte. Vous l'atteindrez depuis NPM en visant le conteneur "
                    "`gotosocial`, port `8080` — **pas** en `http://__HOST_LAN__:port`.\n\n"
                    "**Dans Dockge :** créez une stack `gotosocial`, collez le bloc "
                    "ci-dessous, puis — **avant de déployer** — **remplacez `GTS_HOST` "
                    "par votre domaine** directement dans l'éditeur de Dockge. C'est "
                    "tout l'intérêt de coller soi-même : vous adaptez le fichier avant "
                    "qu'il ne parte. Déployez ensuite, et revenez cocher l'étape."
                ),
                aller_plus_loin=(
                    "Une fois la stack démarrée, créez le premier compte "
                    "administrateur en ligne de commande (`gotosocial admin account "
                    "create …`) puis créez l'hôte proxy dans NPM en visant le conteneur "
                    "`gotosocial`, port `8080` (le port interne — il n'y a pas de port "
                    "publié ici). La marche à suivre NPM est dans la fiche d'usage "
                    "[Publier un service sur Internet avec NPM](fiche:usage_npm)."
                ),
                aide_echec=(
                    "Le certificat ne se génère pas ? C'est presque toujours le "
                    "[DNS](lexique:dns) : le domaine ne pointe pas (encore) vers "
                    "votre box, ou le port 80 n'est pas ouvert (voir la fiche NPM)."
                ),
                bilan=(
                    "GoToSocial tourne derrière votre domaine (aucun port publié). "
                    "Créez son hôte proxy dans NPM (conteneur `gotosocial`, port `8080`) "
                    "si ce n'est pas déjà fait, validez **vous-même** dans un "
                    "navigateur, puis sauvegardez (étape *Sauvegardes*)."
                ),
                blocs=(
                    BlocAColler(
                        titre="compose.yaml",
                        destination="Dockge > nouvelle stack « gotosocial » > compose.yaml",
                        langage="yaml",
                        contenu=_COMPOSE_GOTOSOCIAL,
                        annotations=(
                            ("GTS_HOST=", "**Votre domaine**, à remplacer avant de déployer : "
                             "il fait partie de l'identité de chaque compte."),
                            ("GTS_PROTOCOL=https", "Les adresses publiques sont en HTTPS."),
                            ("GTS_DB_TYPE=sqlite", "Une base SQLite intégrée : rien à installer à côté."),
                            ("GTS_DB_ADDRESS=", "Le fichier de cette base, dans le dossier de données."),
                            ("GTS_ACCOUNTS_REGISTRATION_OPEN=false",
                             "Inscriptions fermées : vous créez les comptes vous-même."),
                            ("GTS_LETSENCRYPT_ENABLED=false",
                             "Le certificat HTTPS est géré par le reverse proxy, pas par GoToSocial."),
                            ("GTS_TRUSTED_PROXIES=",
                             "Les réseaux Docker d'où vient le reverse proxy : GoToSocial lui fait "
                             "confiance pour connaître l'adresse réelle des visiteurs."),
                            ("- ./data:/gotosocial/storage", "La base et les médias, dans le dossier de la stack."),
                        ),
                        explication=(
                            "Instance GoToSocial en SQLite, inscriptions fermées. "
                            "**Remplacez `GTS_HOST` par votre domaine avant de "
                            "déployer** — c'est la seule valeur à adapter."
                        ),
                    ),
                ),
            ),
            # ══ 6. Minecraft (commandes, optionnelle) ══════════════════════════
            Etape(
                etape_id="minecraft",
                logiciel="minecraft",
                titre="Minecraft : un autre univers",
                type="manuelle",
                optionnelle=True,
                requiert=("responsabilites",),
                essentiel=(
                    "On installe un monde Minecraft persistant, en liste blanche : seuls les "
                    "pseudos autorisés entrent. Après la discussion et le fédiverse, on "
                    "change complètement de registre."
                ),
                explication=(
                    "**À quoi ça sert ?** Héberger un **monde Minecraft persistant** "
                    "auquel vos proches se connectent directement. C'est "
                    "volontairement à part : on passe des services de "
                    "discussion à un tout autre usage du serveur.\n\n"
                    "**Ce que ça remplace :** un serveur Minecraft loué chez un "
                    "hébergeur de jeu.\n\n"
                    "**Ce que ça coûte :** le plus gourmand des trois — la "
                    "consommation CPU/RAM grimpe avec le nombre de joueurs et la "
                    "taille du monde (d'où `MEMORY=2G` par défaut, à ajuster). Le "
                    "serveur doit rester allumé pour que le jeu soit jouable.\n\n"
                    "**Pourquoi on pourrait s'en passer :** pour une partie "
                    "occasionnelle, un serveur loué est plus simple. Ici, le but est "
                    "justement de voir ce que **votre** serveur sait faire.\n\n"
                    "**Deux réglages du compose ci-dessous comptent :**\n\n"
                    "- `EULA=TRUE` : vous acceptez le contrat de licence de Mojang — "
                    "c'est **vous** qui posez ce réglage, obligatoire pour démarrer ;\n"
                    "- `WHITELIST=pseudo1,pseudo2` + `ENFORCE_WHITELIST=TRUE` : seuls "
                    "les pseudos listés peuvent rejoindre le monde. C'est ce qui "
                    "garde le serveur fermé — remplacez par les pseudos de vos "
                    "proches.\n\n"
                    "Le **monde** vit dans le [volume](lexique:volume) `./data` : "
                    "c'est une donnée à sauvegarder. Le conteneur "
                    "**publie directement le port 25565** — pas de réglage de "
                    "pare-feu ici, seule la redirection box reste à poser.\n\n"
                    "**Dans Dockge :** créez une stack `minecraft`, collez le bloc "
                    "ci-dessous, **remplacez la `WHITELIST` par les pseudos de vos "
                    "proches avant de déployer**, puis Déployer. Revenez cocher "
                    "l'étape ensuite."
                ),
                aide_echec=(
                    "Le serveur ne démarre pas ? `EULA=TRUE` manquant, ou pas assez "
                    "de mémoire (`MEMORY`). Un joueur n'entre pas ? Son pseudo n'est "
                    "pas dans la liste blanche, ou le port 25565 n'est pas redirigé "
                    "sur la box."
                ),
                bilan=(
                    "Le monde tourne, réservé aux pseudos autorisés. Pensez à le "
                    "sauvegarder : les constructions des joueurs sont désormais sous "
                    "votre responsabilité."
                ),
                blocs=(
                    BlocAColler(
                        titre="compose.yaml",
                        destination="Dockge > nouvelle stack « minecraft » > compose.yaml",
                        langage="yaml",
                        contenu=_COMPOSE_MINECRAFT,
                        annotations=(
                            ("EULA=TRUE", "Vous acceptez le contrat de licence de Mojang : "
                             "obligatoire pour démarrer."),
                            ("WHITELIST=", "**Les pseudos autorisés**, à remplacer par ceux de "
                             "vos proches avant de déployer."),
                            ("ENFORCE_WHITELIST=TRUE", "Refuse tout pseudo absent de la liste."),
                            ("MEMORY=", "La mémoire donnée au serveur de jeu."),
                            ('"25565:25565/tcp"', "Le port de Minecraft, ouvert à tout le réseau."),
                            ("- ./data:/data", "Le monde et ses réglages, dans le dossier de la stack."),
                            ("stdin_open: true", "Garde une console ouverte, pour taper des "
                             "commandes de jeu depuis Dockge."),
                            ("tty: true", "Va avec la ligne précédente."),
                        ),
                        explication=(
                            "Serveur Minecraft en liste blanche (`ENFORCE_WHITELIST`). "
                            "**Remplacez `WHITELIST` par les pseudos de vos proches "
                            "avant de déployer.**"
                        ),
                    ),
                ),
            ),
            # ══ 7. Sauvegardes (manuelle) ══════════════════════════════════════
            Etape(
                etape_id="sauvegardes",
                logiciel="guide_proches",
                titre="Sauvegarder les données de vos proches",
                section="Tenir le service dans la durée",
                type="manuelle",
                optionnelle=True,
                requiert=("responsabilites",),
                essentiel=(
                    "On ajoute ces services aux sauvegardes, puis on essaie une restauration."
                    " Héberger pour d'autres, c'est pouvoir récupérer leurs données après une"
                    " panne : dans l'esprit, cette étape n'est pas facultative."
                ),
                explication=(
                    "**Pourquoi cette étape ?**\n\n"
                    "C'est la contrepartie directe de la responsabilité acceptée au "
                    "début : sans sauvegarde, une panne efface les données de vos "
                    "proches. Chaque service que vous venez d'installer produit des "
                    "données à sauvegarder :\n\n"
                    "- **GoToSocial** : sa base et ses médias (dossier "
                    "`__STACKS_DIR__/gotosocial/data`) ;\n"
                    "- **Minecraft** : le monde (`__STACKS_DIR__/minecraft/data`) — "
                    "les constructions des joueurs ;\n"
                    "- **Mumble** : sa configuration (`__STACKS_DIR__/mumble/data`).\n\n"
                    "**Ce qu'il faut faire :**\n\n"
                    "1. dans la page **Sauvegardes** de l'appli, déclarez ces "
                    "dossiers comme nouvelles **sources** ;\n"
                    "2. lancez une sauvegarde, puis **testez une restauration** "
                    "(page **Restauration** de l'appli) — une sauvegarde qu'on n'a "
                    "jamais restaurée n'est pas une sauvegarde.\n\n"
                    "C'est le geste qui transforme « j'héberge » en « je peux "
                    "récupérer après une panne »."
                ),
                bilan=(
                    "Les données de vos proches sont sauvegardées et vous avez "
                    "vérifié pouvoir les restaurer. C'est le vrai filet de sécurité."
                ),
            ),
            # ══ 8. Bilan (manuelle) ════════════════════════════════════════════
            Etape(
                etape_id="bilan",
                logiciel="guide_proches",
                titre="Bilan : inviter, et la question du public",
                type="manuelle",
                optionnelle=True,
                essentiel=(
                    "On fait le point : ce qui tourne, comment inviter un proche, et pourquoi"
                    " ouvrir au public reste hors de ce catalogue."
                ),
                explication=(
                    "**Ce que vous avez mis en place :** un salon vocal (Mumble), "
                    "une petite instance du [fédiverse](lexique:fediverse) "
                    "(GoToSocial) et/ou un serveur de jeu (Minecraft) — chacun en "
                    "accès fermé, pour un cercle que vous connaissez.\n\n"
                    "**Pour inviter un proche :**\n\n"
                    "- **Mumble** : donnez l'adresse du serveur, le port `64738` et "
                    "le mot de passe du salon ;\n"
                    "- **GoToSocial** : créez-lui un compte (inscriptions fermées), "
                    "il se connecte à `https://social.mondomaine.fr` ;\n"
                    "- **Minecraft** : ajoutez son pseudo à la liste blanche, il "
                    "rejoint le serveur à son adresse.\n\n"
                    "Pour que ces services soient joignables de l'extérieur, pensez "
                    "aux **[redirections de port](lexique:redirection-de-port)** sur "
                    "la box (64738 pour Mumble, 25565 pour Minecraft ; GoToSocial "
                    "passe par 80/443 via NPM). La fiche [Rendre son serveur "
                    "accessible depuis Internet](fiche:usage_box) détaille tout ça.\n\n"
                    "**Et si je voulais ouvrir au public ?** C'est une autre étape, "
                    "**volontairement hors de ce catalogue**. Passer de « quelques "
                    "proches » à « tout le monde » implique la modération de "
                    "signalements, un cadre légal réel, une disponibilité attendue et "
                    "une montée en charge — l'affaire d'un hébergeur, plus d'un "
                    "particulier qui rend service à ses amis. Rien ne presse : un "
                    "petit service bien tenu vaut mieux qu'un grand service subi."
                ),
                bilan=(
                    "Vous hébergez pour vos proches, en connaissance de cause. "
                    "Gardez les images à jour (page Mises à jour) et les sauvegardes "
                    "vivantes."
                ),
            ),
        ),
    )


# ── FAKE À ÉTAT ──────────────────────────────────────────────────────────────
# Les trois installations restent des étapes MANUELLES (on colle le compose dans
# Dockge et on déploie soi-même — parcours « avancé ») : elles n'exécutent aucune
# commande, donc rien à simuler. `prerequis` (lectures `docker --version` /
# `docker ps`) retombe sur les fixtures génériques. Seule `mumble_prep` a besoin
# d'un marqueur : avant, le dossier n'existe pas (check à l'échec) ; le `chown`
# final le pose, comme pour les étapes à commandes des autres parcours.
FAKE_ETAT: list[tuple[str, str]] = [
    (r"chown -R 10000:10000 \S*mumble/data", "mumble_dossier_pret"),
]
FAKE_CHECKS: list[tuple[str, str]] = [
    (r"stat -c %u \S*mumble/data", "mumble_dossier_pret"),
]
