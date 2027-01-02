"""parcours/tor_relais.py — parcours « Contribuer à Tor » (brique 28).

Le seul parcours du projet qui ne sert pas à l'utilisateur lui-même, mais à
d'autres : un serveur allumé en permanence, avec de la bande passante inutilisée,
peut faire tourner un maillon utile du réseau Tor.

Ce fichier n'ajoute que du CONTENU : le moteur (brique 12) n'est pas modifié. Voir
`parcours/demo.py` pour l'anatomie du format et `parcours/GUIDE.md` pour les règles.

────────────────────────────────────────────────────────────────────────────────
DÉCISION STRUCTURANTE : LE NŒUD DE SORTIE EST REFUSÉ
────────────────────────────────────────────────────────────────────────────────
L'appli sait installer un **relais intermédiaire**, un **pont** (obfs4), ou un
**proxy Snowflake**. Elle n'installe **jamais** de nœud de sortie. Pour le relais et
le pont, ce refus est affiché, expliqué, et garanti mécaniquement : chaque `torrc`
produit porte les trois lignes non négociables

    ExitRelay 0
    ExitPolicy reject *:*
    IPv6Exit 0

et aucune règle n'autorise le trafic sortant nulle part dans ce fichier (la seule
politique de sortie écrite est un refus). Un test (`tests/test_tor.py`) le verrouille.
Le proxy Snowflake n'a pas de `torrc` du tout : il ne fait pas circuler de trafic Tor
déchiffré (relais WebRTC entre client et serveur Snowflake officiel), donc la notion
même de rôle de sortie ne s'y applique pas — ce n'est pas un oubli, voir l'étape
`snowflake` et son test dédié.

TON DE RÉDACTION (contrainte de la brique 28, valable aussi pour la 29) : factuel,
non militant. Chaque risque est énoncé UNE fois, à sa place (l'étape `risques`), en
une phrase avec sa conséquence concrète — pas répété en tête de chaque étape, pas en
majuscules. Le but : qu'à la fin l'utilisateur puisse dire ce qu'il expose et ce
qu'il n'expose pas.

CHOIX TECHNIQUES :
• Image `thetorproject/obfs4-bridge` — image officielle du projet Tor, qui embarque
  `tor` ET `obfs4proxy` (nécessaire au pont). On la réutilise pour le relais (où
  obfs4proxy reste simplement inutilisé), afin de n'épingler qu'une seule image.
  Tag `:latest` — EXCEPTION délibérée à la règle du projet (voir le test associé
  dans `tests/test_tor.py`, même logique que l'exception Glances de la brique 26) :
  obfs4 est en course permanente avec le fingerprinting des censeurs, aucun tag
  majeur flottant n'est publié en amont, et l'échec est sans risque pour
  l'utilisateur — un pont cassé s'arrête de relayer, il ne laisse jamais passer de
  trafic dégradé. L'entrypoint est surchargé pour lire NOTRE `torrc` : c'est ce
  fichier qui reste la source de vérité (heredoc écrit sous sudo) ; le chemin en
  dur `/usr/bin/obfs4proxy` qu'il référence est celui du paquet Debian standard
  (documenté par le projet Tor lui-même), stable indépendamment des changements de
  script de démarrage internes à l'image — que ce montage contourne de toute façon.
  DÉCISION (16/08/2026) : le `docker-compose.yml` officiel actuel pilote l'image
  par variables d'environnement (`OR_PORT`/`PT_PORT`/`EMAIL`, + `OBFS4V_<directive>`
  pour des lignes de torrc additionnelles) plutôt que par un torrc fourni. Choix
  délibéré de ne PAS suivre cette voie : elle ferait dépendre les trois lignes non
  négociables d'une traduction interne à l'image qu'on ne voit pas (même logique
  que le refus de piloter Authelia automatiquement, brique 26 — un schéma qu'on ne
  contrôle pas ne se pilote pas à l'aveugle). Elle semble en plus conçue pour le
  seul rôle pont (`PT_PORT` obligatoire), sans variante relais visible. Notre torrc
  minimal, écrit et testé mécaniquement dans ce fichier, reste la source de vérité.
• Image `containers.torproject.org/tpo/anti-censorship/pluggable-transports/
  snowflake` (17/08/2026) — AUTRE registre officiel du projet Tor (pas Docker Hub),
  pour le rôle Snowflake. Même exception `:latest` et mêmes raisons que ci-dessus.
  Contrairement au pont/relais, on N'écrit PAS de config maison ici : ce binaire
  n'est pas `tor`, il n'a pas de torrc, et le compose officiel du projet (fourni
  par l'utilisateur du projet, comparé avant d'intégrer) ne pilote que
  `network_mode`/`restart`/l'image — rien à reproduire à la main.
• Limites de bande passante réglées BAS par défaut (pont/relais) : mieux vaut un
  petit relais fiable qu'un gros qui sature la ligne de la maison.
• ORPort 9001 (port courant, mieux toléré par les pare-feux censeurs) ; obfs4 en
  9002. Sans objet pour Snowflake, qui négocie ses ports au vol.
"""
from __future__ import annotations

import shlex

from core.parcours import Commande, Etape, Parcours, commande_ecrire_fichier_sudo, stack_en_marche

# Adresse de contact PUBLIQUE (voir étape `pont`) — jetable par principe.
_CONTACT = "tor-jetable@exemple.fr"

# ── torrc du PONT obfs4 ───────────────────────────────────────────────────────
# BridgeRelay 1 : point d'entrée NON publié dans l'annuaire public.
# Les trois lignes de refus de sortie sont non négociables (décision structurante).
_TORRC_PONT = f"""\
Nickname monpont
ContactInfo {_CONTACT}
ORPort 9001
BridgeRelay 1
ServerTransportPlugin obfs4 exec /usr/bin/obfs4proxy
ServerTransportListenAddr obfs4 0.0.0.0:9002
ExtORPort auto
# Refus du rôle de nœud de sortie — non négociable (voir l'étape « Ce que vous acceptez »).
ExitRelay 0
ExitPolicy reject *:*
IPv6Exit 0
# Bande passante volontairement basse : un petit maillon fiable vaut mieux qu'un gros qui sature la ligne.
RelayBandwidthRate 1 MBytes
RelayBandwidthBurst 2 MBytes
"""

# ── torrc du RELAIS INTERMÉDIAIRE ─────────────────────────────────────────────
# Même chose, sans BridgeRelay ni obfs4 : l'ORPort est publié dans le consensus.
_TORRC_RELAIS = f"""\
Nickname monrelais
ContactInfo {_CONTACT}
ORPort 9001
# Refus du rôle de nœud de sortie — non négociable (voir l'étape « Ce que vous acceptez »).
ExitRelay 0
ExitPolicy reject *:*
IPv6Exit 0
# Bande passante volontairement basse : un petit maillon fiable vaut mieux qu'un gros qui sature la ligne.
RelayBandwidthRate 1 MBytes
RelayBandwidthBurst 2 MBytes
"""


# Lignes des torrc expliquées au survol (14/10/2026). Une table pour les deux
# fichiers : `_ecrire_torrc` ne garde que les lignes présentes dans chacun.
_ANNOTATIONS_TORRC = (
    ("Nickname ", "Le surnom public de votre maillon, visible dans les statistiques de Tor."),
    ("ContactInfo ", "Une adresse **publique** pour vous prévenir en cas de problème : "
     "mettez-en une jetable."),
    ("ORPort 9001", "Le port par lequel les autres nœuds Tor joignent votre maillon."),
    ("BridgeRelay 1", "Ce maillon est un **pont** : il n'est pas publié dans l'annuaire public."),
    ("ServerTransportPlugin obfs4", "Le camouflage obfs4, qui fait passer le trafic pour du bruit "
     "quelconque aux yeux des censeurs."),
    ("ServerTransportListenAddr obfs4", "Le port d'obfs4 (9002), celui que les personnes "
     "censurées utilisent pour entrer."),
    ("ExtORPort auto", "Un port interne entre obfs4 et Tor, choisi tout seul."),
    ("ExitRelay 0", "**Refus du rôle de sortie** : rien ne quitte le réseau Tor par chez vous."),
    ("ExitPolicy reject *:*", "La même chose dite autrement : aucune destination n'est autorisée."),
    ("IPv6Exit 0", "Et aucune sortie en IPv6 non plus."),
    ("RelayBandwidthRate", "Le débit moyen accordé à Tor, réglé bas."),
    ("RelayBandwidthBurst", "Le débit maximal toléré en pointe."),
)


def _ecrire_torrc(chemin: str, contenu: str, *, legende: str, ecraser: bool = True) -> Commande:
    """Écrit un torrc sous sudo, avec ses lignes expliquées au survol."""
    return commande_ecrire_fichier_sudo(
        chemin, contenu, legende=legende, ecraser=ecraser,
        annotations=tuple((f, t) for f, t in _ANNOTATIONS_TORRC if f in contenu),
    )


# Le relais intermédiaire n'est plus une stack Docker (17/08/2026, voir plus haut) :
# seul le pont garde ce modèle, donc plus besoin de généraliser sur un paramètre
# `obfs4` qui n'a plus qu'une seule valeur possible.
_COMPOSE_PONT = """\
services:
  tor-bridge:
    image: thetorproject/obfs4-bridge:latest
    container_name: tor-bridge
    restart: unless-stopped
    entrypoint: ["tor"]
    command: ["-f", "/etc/tor/torrc"]
    ports:
      - "9001:9001/tcp"
      - "9002:9002/tcp"
    volumes:
      - ./torrc:/etc/tor/torrc:ro
      - ./data:/var/lib/tor
"""

# ── Proxy Snowflake ────────────────────────────────────────────────────────
# Ni torrc ni port fixe : ce n'est pas `tor` qui tourne ici mais le binaire
# `snowflake-proxy`, qui relaie des connexions WebRTC éphémères. `network_mode:
# host` remplace la section `ports:` (les ports sont négociés au vol). Image
# officielle du projet Tor sur SON PROPRE registre (containers.torproject.org,
# pas Docker Hub) — même exception `:latest` que thetorproject/obfs4-bridge et
# pour les mêmes raisons (voir l'en-tête du fichier).
_COMPOSE_SNOWFLAKE = """\
services:
  snowflake-proxy:
    image: containers.torproject.org/tpo/anti-censorship/pluggable-transports/snowflake:latest
    container_name: snowflake-proxy
    restart: unless-stopped
    network_mode: host
    # Paramètres CLI optionnels (plage de ports, capacité...) : voir
    # https://gitlab.torproject.org/tpo/anti-censorship/pluggable-transports/snowflake/-/tree/main/proxy
    #command: [ "-ephemeral-ports-range", "30000:60000" ]
"""


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="tor_relais",
        titre="Contribuer à Tor (pont, relais ou Snowflake)",
        categorie="installation",
        description=(
            "### Faire tourner un maillon du réseau Tor\n\n"
            "Un serveur allumé en permanence, avec de la bande passante inutilisée, "
            "peut rendre un **service public réel** : faire tourner un relais du "
            "réseau [Tor](lexique:tor). C'est aussi le meilleur moyen de comprendre "
            "le routage en oignon — en faisant tourner un maillon.\n\n"
            "Ce parcours propose trois rôles : un **[pont](lexique:pont-tor) obfs4** "
            "(recommandé pour commencer), un **[relais intermédiaire]"
            "(lexique:relais-tor)**, ou un **[proxy Snowflake]"
            "(lexique:snowflake-tor)** (le choix le plus discret et le plus simple "
            "côté réseau). Il **n'installe pas** de "
            "[nœud de sortie](lexique:noeud-de-sortie), et explique pourquoi.\n\n"
            "Comme ailleurs, **survolez les mots en bleu** des commandes et les "
            "lignes surlignées des fichiers écrits : chacun s'explique.\n\n"
            "*Contribuer est un choix : ce parcours ne s'atteint que volontairement, "
            "rien ailleurs dans l'application n'y pousse.*"
        ),
        etapes=(
            # ══ 1. Comprendre Tor (manuelle) ═══════════════════════════════════
            Etape(
                etape_id="comprendre",
                titre="Ce qu'est Tor, en trois couches",
                sous_titre="Le routage en oignon",
                section="Comprendre avant d'installer",
                type="manuelle",
                optionnelle=True,
                essentiel=(
                    "On commence par comprendre ce qu'on va faire tourner. Tor fait rebondir "
                    "une connexion sur trois serveurs successifs ; chacun ne connaît que son "
                    "voisin, donc personne, seul, ne sait à la fois qui vous êtes et ce que "
                    "vous consultez."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Avant d'installer quoi que ce soit, il faut comprendre ce qu'on "
                    "va faire tourner. [Tor](lexique:tor) protège une connexion en la "
                    "faisant passer par **trois nœuds successifs**, choisis au hasard :\n\n"
                    "1. votre client **chiffre** son trafic en trois couches (d'où "
                    "l'*oignon*) ;\n"
                    "2. le **premier nœud** (le *garde*) sait qui vous êtes, mais pas "
                    "où vous allez ;\n"
                    "3. le **nœud du milieu** ne connaît ni l'un ni l'autre : juste "
                    "son voisin de gauche et son voisin de droite ;\n"
                    "4. le **dernier nœud** (la *sortie*) voit la destination, mais "
                    "pas qui l'a demandée.\n\n"
                    "Aucun maillon, seul, ne peut relier votre identité à votre "
                    "activité. C'est tout le principe.\n\n"
                    "**À quoi ça sert vraiment :** à des journalistes, des opposants "
                    "politiques, des victimes de violences, et à contourner la "
                    "censure là où l'accès libre à l'information est bloqué.\n\n"
                    "**Ce que ça ne fait pas :** ce n'est pas un anonymat magique. Se "
                    "connecter à son compte habituel (courriel, réseau social) *via* "
                    "Tor annule l'anonymat — on s'est nommé soi-même."
                ),
                aller_plus_loin=(
                    "Faire tourner un maillon (relais ou pont) est une contribution "
                    "au réseau. Pour naviguer soi-même anonymement, c'est un autre "
                    "outil, sur son PC : le **Navigateur Tor** — sans rapport avec ce "
                    "serveur (voir l'étape suivante)."
                ),
                bilan=(
                    "Vous savez ce qu'est le routage en oignon et à qui il sert. La "
                    "suite précise ce qu'un relais fait — et ne fait pas — pour vous."
                ),
            ),
            # ══ 2. VPN vs Tor (manuelle) ═══════════════════════════════════════
            Etape(
                etape_id="vpn_vs_tor",
                titre="Contribuer n'est pas se protéger",
                sous_titre="La différence avec le VPN d'accès distant",
                type="manuelle",
                optionnelle=True,
                essentiel=(
                    "On lève une confusion fréquente. Un VPN d'accès distant sert à **vous** "
                    ": il vous ramène sur votre réseau. Un relais Tor sert **aux autres**, et"
                    " n'anonymise pas votre propre trafic."
                ),
                explication=(
                    "**Pourquoi cette étape ?**\n\n"
                    "On arrive peut-être du parcours « 3 - Accéder à ses services » : "
                    "la confusion "
                    "est fréquente, il faut la lever tout de suite.\n\n"
                    "| | **VPN d'accès distant** | **Relais Tor** (ce parcours) |\n"
                    "|---|---|---|\n"
                    "| À qui ça sert | **à vous** | **aux autres** |\n"
                    "| Ce que ça fait | rejoindre **votre** réseau de l'extérieur | "
                    "acheminer le trafic **d'inconnus** entre nœuds Tor |\n"
                    "| Votre anonymat | inchangé | **inchangé** |\n\n"
                    "Le point le plus important, parce que beaucoup le croient à "
                    "tort : **faire tourner un relais n'anonymise pas votre propre "
                    "trafic.** Un relais achemine le trafic *des autres* ; il ne "
                    "change rien à la façon dont *vous* naviguez.\n\n"
                    "Pour naviguer anonymement, l'outil est le **Navigateur Tor**, "
                    "installé sur votre PC — il n'a **aucun** rapport avec le serveur. "
                    "Le serveur, lui, rend service au réseau ; votre PC, s'il le "
                    "veut, utilise ce réseau. Ce sont deux choses distinctes."
                ),
                bilan=(
                    "Vous ne confondrez plus « contribuer au réseau » et « se "
                    "protéger soi-même ». Reste à voir ce que contribuer implique."
                ),
            ),
            # ══ 3. Ce que vous acceptez (manuelle) ═════════════════════════════
            # La page « risques » : un engagement qu'on coche, pas une fenêtre de
            # confirmation (règle du 02/01/2027). Les étapes
            # suivantes portent requiert=("risques",) : elles refusent de s'exécuter
            # tant que celle-ci n'est pas cochée (mécanisme de la brique 12).
            Etape(
                etape_id="risques",
                titre="Ce que vous acceptez",
                sous_titre="À cocher avant d'installer",
                type="manuelle",
                optionnelle=True,
                essentiel=(
                    "On fait le point sur ce que coûte un maillon : de la bande passante, une"
                    " IP publiée si c'est un relais, des sites qui peuvent alors vous "
                    "bloquer. Le nœud de sortie, lui, est refusé ; lisez pourquoi, puis "
                    "cochez pour continuer."
                ),
                explication=(
                    "**Pourquoi cette étape ?**\n\n"
                    "Faire tourner un maillon public a un coût réel. Le voici en "
                    "entier, une fois, sans dramatiser — pour que vous décidiez en "
                    "connaissance de cause.\n\n"
                    "- **Bande passante.** Un relais achemine du trafic en continu ; "
                    "il consomme de la bande passante et du volume de données. Si "
                    "votre forfait est plafonné, réglez les limites bas (ce parcours "
                    "le fait par défaut) ou renoncez.\n"
                    "- **IP publique dans le [consensus](lexique:consensus-tor).** Un "
                    "**relais** intermédiaire voit son IP **publiée** dans l'annuaire "
                    "public de Tor. Un **[pont](lexique:pont-tor)**, non : c'est l'un "
                    "de ses avantages.\n"
                    "- **Sites qui vous bloquent.** Comme l'IP d'un relais est "
                    "publiquement listée, certains sites et services la refusent — "
                    "**y compris pour votre propre usage**, depuis la même ligne.\n"
                    "- **Conditions de votre fournisseur d'accès.** Certains "
                    "l'interdisent dans leurs conditions générales : à lire avant, "
                    "c'est votre contrat.\n"
                    "- **Le nœud de sortie est refusé — et voici pourquoi.** Le "
                    "trafic qui quitte un [nœud de sortie](lexique:noeud-de-sortie) "
                    "vers l'Internet public **porte votre adresse IP** : tout ce que "
                    "des inconnus y font passer vous est attribué en première "
                    "approche (plaintes pour abus, résiliation par le fournisseur, "
                    "saisie de matériel). Ceux qui opèrent une sortie le font depuis "
                    "des structures dédiées, avec un cadre juridique et une IP "
                    "séparée — jamais depuis leur ligne personnelle. Cette "
                    "application ne l'installe donc pas.\n\n"
                    "Un maillon **non-sortant** (pont ou relais intermédiaire), lui, "
                    "ne parle qu'à d'autres nœuds Tor : aucun trafic ne quitte le "
                    "réseau par chez vous. C'est le rôle utile, largement nécessaire, "
                    "et sans ce risque.\n\n"
                    "**Cochez « C'est fait » pour confirmer que vous avez lu ce qui "
                    "précède.** Les étapes d'installation ne s'exécuteront qu'ensuite."
                ),
                bilan=(
                    "Vous savez ce que vous exposez et ce que vous n'exposez pas. Les "
                    "étapes d'installation sont maintenant accessibles."
                ),
            ),
            # ══ 4. Pont obfs4 (commandes, optionnelle) ═════════════════════════
            Etape(
                etape_id="pont",
                titre="Installer un pont obfs4 (recommandé)",
                section="Installer un maillon",
                optionnelle=True,
                requiert=("risques",),
                essentiel=(
                    "On installe un **pont** : un point d'entrée non publié, pour les "
                    "personnes dont le pays bloque Tor. C'est le rôle le plus discret, et le "
                    "bon choix pour commencer."
                ),
                explication=(
                    "**Pourquoi le pont d'abord ?**\n\n"
                    "Un **[pont](lexique:pont-tor) obfs4** est un point d'entrée "
                    "**non publié** dans l'annuaire public, destiné aux personnes "
                    "dont le pays bloque l'accès à Tor. Pour un début, c'est le "
                    "meilleur choix : son IP n'apparaît pas dans le consensus (aucun "
                    "site ne se met donc à vous bloquer), il demande peu de bande "
                    "passante, et *obfs4* déguise le trafic pour passer les pare-feux "
                    "censeurs.\n\n"
                    "**Ce qu'on déploie :** une [stack](lexique:stack) `tor-bridge` "
                    "comme n'importe quelle autre : un `torrc` (le fichier de "
                    "réglages de Tor) et un `compose.yaml` écrits dans son dossier, "
                    "puis `up -d`. Survolez le `torrc` : chaque ligne compte.\n\n"
                    "- `BridgeRelay 1` : ce nœud est un pont, pas un relais public ;\n"
                    "- `ServerTransportPlugin obfs4` : le camouflage du trafic ;\n"
                    "- `ContactInfo` : une adresse de contact **publique** qui permet "
                    "d'être prévenu en cas de problème. Mettez une adresse "
                    "**jetable** — elle est publiée ;\n"
                    "- `ExitRelay 0` / `ExitPolicy reject *:*` : le refus du rôle de "
                    "sortie, décrit à l'étape précédente ;\n"
                    "- `RelayBandwidthRate` / `Burst` : les limites de bande "
                    "passante, réglées **bas** par défaut."
                ),
                aller_plus_loin=(
                    "L'image `thetorproject/obfs4-bridge` est celle du projet Tor "
                    "(elle embarque `tor` et `obfs4proxy`). Elle est prise en "
                    "`:latest`, une exception volontaire à la règle de l'application : "
                    "le projet ne publie pas d'autre tag qui suive les correctifs, et "
                    "obfs4 doit rester à jour face aux censeurs. Un pont trop vieux "
                    "cesse de servir, il ne met personne en danger. L'entrypoint est "
                    "surchargé pour lire le `torrc` que vous venez de voir — c'est ce "
                    "fichier qui fait foi, pas des variables d'environnement cachées."
                ),
                aide_echec=(
                    "Le conteneur ne démarre pas ? Regardez ses logs dans Dockge. "
                    "Cause fréquente : un `torrc` mal formé (une ligne recopiée de "
                    "travers). Le port obfs4 (9002) injoignable se traite à l'étape "
                    "« Ouvrir le port et le rediriger sur la box »."
                ),
                bilan=(
                    "Le pont tourne. Il faut encore laisser entrer son trafic "
                    "(étape suivante sur la box), puis vérifier qu'il est joignable."
                ),
                check=stack_en_marche("tor-bridge", "tor-bridge"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/tor-bridge",
                        legende="Crée le dossier dédié à la stack tor-bridge.",
                    ),
                    _ecrire_torrc(
                        "__STACKS_DIR__/tor-bridge/torrc",
                        _TORRC_PONT,
                        legende="Écrit le torrc du pont (refus de sortie inclus).",
                        ecraser=False,
                    ),
                    commande_ecrire_fichier_sudo(
                        "__STACKS_DIR__/tor-bridge/compose.yaml",
                        _COMPOSE_PONT,
                        legende="Écrit le compose.yaml du pont.",
                        ecraser=False,
                        annotations=(
                            ("thetorproject/obfs4-bridge:latest",
                             "L'image officielle du projet Tor, qui contient Tor et obfs4. "
                             "Exception assumée au « jamais :latest » : voir « Aller plus loin »."),
                            ('entrypoint: ["tor"]', "On lance Tor directement, avec **notre** fichier "
                             "de réglages plutôt que celui de l'image."),
                            ('command: ["-f", "/etc/tor/torrc"]', "Le fichier de réglages lu au démarrage."),
                            ('"9001:9001/tcp"', "L'ORPort, ouvert à tout le réseau."),
                            ('"9002:9002/tcp"', "Le port obfs4, ouvert à tout le réseau."),
                            ("- ./torrc:/etc/tor/torrc:ro", "Le torrc écrit juste avant, en lecture seule."),
                            ("- ./data:/var/lib/tor", "L'identité du pont (ses clés) : la garder, "
                             "c'est garder le même pont."),
                        ),
                    ),
                    Commande(
                        "sudo docker compose -f __STACKS_DIR__/tor-bridge/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre le pont.",
                    ),
                ),
                verification="test -f __STACKS_DIR__/tor-bridge/compose.yaml",
            ),
            # ══ 5. Relais intermédiaire (commandes, optionnelle) ═══════════════
            # NATIF, pas Docker (17/08/2026) : contrairement au pont et à Snowflake,
            # le projet Tor ne liste PAS Docker parmi les plateformes officielles du
            # relais/guard (vérifié : community.torproject.org/relay/setup/guard/ vs
            # .../bridge/, qui liste Docker). Leur guide Debian/Ubuntu est explicite :
            # « one of the most important things to keep your relay secure is to
            # install security updates timely and ideally automatically », via LEUR
            # dépôt apt (deb.torproject.org) — PAS le paquet `tor` d'Ubuntu (universe),
            # qu'ils déconseillent explicitement (mises à jour non fiables). Une fois
            # installé, Tor est un paquet apt comme un autre : ses mises à jour de
            # sécurité suivent la page **Mises à jour** existante (brique 22), sans
            # gérer de tag Docker pour ce rôle.
            Etape(
                etape_id="relais",
                titre="Ou : installer un relais intermédiaire (nativement, sans Docker)",
                optionnelle=True,
                requiert=("risques",),
                essentiel=(
                    "Ou bien, on installe un **relais intermédiaire** : plus de trafic "
                    "acheminé, mais une IP publiquement listée. Un seul rôle par serveur. "
                    "Celui-ci s'installe en paquet système, comme le recommande le projet "
                    "Tor."
                ),
                explication=(
                    "**Pourquoi cette alternative ?**\n\n"
                    "Un **[relais intermédiaire](lexique:relais-tor)** achemine "
                    "davantage de trafic qu'un pont, mais son IP est **publiquement "
                    "listée** dans le [consensus](lexique:consensus-tor). La vraie "
                    "contrepartie, déjà vue à l'étape *Ce que vous acceptez* : "
                    "certains sites bloquent les IP de relais Tor, **y compris pour "
                    "votre propre usage** — sur une ligne domestique partagée avec la "
                    "famille, cela se paie en incompréhension.\n\n"
                    "**Pourquoi pas Docker, ici ?** Le projet Tor ne propose pas ce "
                    "rôle en image Docker officielle (contrairement au pont et à "
                    "Snowflake) : pour un relais, qui tourne en continu sur la durée, "
                    "il recommande son propre dépôt apt (`deb.torproject.org`), "
                    "**pas** le paquet `tor` d'Ubuntu (universe), qu'il déconseille "
                    "explicitement pour des mises à jour de sécurité jugées peu "
                    "fiables. Une fois installé, Tor devient un paquet système comme "
                    "un autre : ses correctifs suivent la page **Mises à jour** de "
                    "cette application.\n\n"
                    "Le `torrc` est le même que celui du pont, **sans** `BridgeRelay` "
                    "ni obfs4 : l'ORPort est simplement publié. Les lignes de refus "
                    "de sortie (`ExitRelay 0`, `ExitPolicy reject *:*`) sont "
                    "identiques et tout aussi non négociables.\n\n"
                    "**Installer un pont *et* un relais sur la même IP n'a pas de "
                    "sens** : choisissez un seul rôle. Le pont reste recommandé pour "
                    "commencer."
                ),
                aller_plus_loin=(
                    "**Un relais met plusieurs jours à plusieurs semaines à monter en "
                    "charge.** Le réseau mesure sa fiabilité avant de lui confier du "
                    "trafic : ne concluez pas à un échec au bout d'une heure. Sa "
                    "montée en puissance se suit sur *Tor Metrics* (voir l'étape "
                    "« Vérifier que le maillon est joignable »).\n\n"
                    "Détail technique : Debian/Ubuntu gère Tor via un service "
                    "systemd **multi-instance** (`tor@default`, pas `tor` tout court) "
                    "— c'est pour ça que les commandes ci-dessous ciblent "
                    "spécifiquement `tor@default`."
                ),
                aide_echec=(
                    "Le service ne démarre pas ? `sudo systemctl status tor@default` "
                    "puis `sudo journalctl -u tor@default -n 50` pointent presque "
                    "toujours une erreur de `torrc`. Un ORPort injoignable de "
                    "l'extérieur se traite à l'étape suivante."
                ),
                bilan=(
                    "Le relais tourne comme service système (`tor@default`). Ouvrez "
                    "son port (étape suivante), puis soyez patient : sa montée en "
                    "charge prend des jours. Ses mises à jour de sécurité arrivent "
                    "avec celles du système, sur la page **Mises à jour** de cette "
                    "application."
                ),
                condition="dpkg --print-architecture | grep -qE '^(amd64|arm64)$'",
                # Le service en marche ET notre torrc en place (14/10/2026) : l'ancien
                # `command -v tor` passait au vert dès le paquet installé, même si
                # l'écriture du torrc ou le redémarrage avaient échoué ensuite.
                check=(
                    "systemctl is-active --quiet tor@default && "
                    "grep -qx 'ExitRelay 0' /etc/tor/torrc"
                ),
                commandes=(
                    Commande(
                        "sudo apt-get install -y apt-transport-https gnupg",
                        timeout=300,
                        legende="Installe les outils nécessaires pour ajouter un dépôt apt signé.",
                    ),
                    Commande(
                        "sudo sh -c "
                        + shlex.quote(
                            "CODENAME=$(lsb_release -cs) && printf "
                            + shlex.quote(
                                "Types: deb deb-src\n"
                                "URIs: https://deb.torproject.org/torproject.org/\n"
                                "Suites: %s\n"
                                "Components: main\n"
                                "Signed-By: /usr/share/keyrings/deb.torproject.org-keyring.gpg\n"
                            )
                            + ' "$CODENAME" > /etc/apt/sources.list.d/tor.sources'
                        ),
                        lisible=(
                            "# Le nom de code de la distribution du serveur (noble, jammy…)\n"
                            "CODENAME=$(lsb_release -cs)\n"
                            "# Écrit /etc/apt/sources.list.d/tor.sources, avec ce nom à la\n"
                            "# place de %s :\n"
                            "#   Types: deb deb-src\n"
                            "#   URIs: https://deb.torproject.org/torproject.org/\n"
                            "#   Suites: %s\n"
                            "#   Components: main\n"
                            "#   Signed-By: /usr/share/keyrings/deb.torproject.org-keyring.gpg\n"
                            "# Signed-By : apt n'acceptera de ce dépôt que des paquets signés\n"
                            "# par la clé installée à la commande suivante.\n"
                            "printf '…' \"$CODENAME\" > /etc/apt/sources.list.d/tor.sources"
                        ),
                        legende=(
                            "Déclare le dépôt officiel du projet Tor pour la "
                            "distribution détectée sur ce serveur."
                        ),
                    ),
                    Commande(
                        "sudo sh -c "
                        + shlex.quote(
                            "wget -qO- https://deb.torproject.org/torproject.org/"
                            "A3C4F0F979CAA22CDBA8F512EE8CBC9E886DDD89.asc | "
                            "gpg --dearmor > /usr/share/keyrings/deb.torproject.org-keyring.gpg"
                        ),
                        lisible=(
                            "# Télécharge la clé publique du projet Tor (wget -qO- : sans\n"
                            "# affichage, vers la sortie)…\n"
                            "wget -qO- https://deb.torproject.org/torproject.org/"
                            "A3C4F0F979CAA22CDBA8F512EE8CBC9E886DDD89.asc |\n"
                            "# …et la convertit (gpg --dearmor) au format qu'apt lit, dans le\n"
                            "# fichier désigné par Signed-By à la commande précédente\n"
                            "    gpg --dearmor > /usr/share/keyrings/deb.torproject.org-keyring.gpg"
                        ),
                        legende="Télécharge et installe la clé de signature du dépôt Tor Project.",
                    ),
                    Commande(
                        "sudo apt-get update",
                        timeout=300,
                        legende="Actualise l'index apt pour prendre en compte le nouveau dépôt.",
                    ),
                    Commande(
                        "sudo apt-get install -y tor deb.torproject.org-keyring",
                        timeout=300,
                        legende=(
                            "Installe Tor depuis le dépôt officiel, et le paquet qui "
                            "tient sa clé de signature à jour."
                        ),
                    ),
                    _ecrire_torrc(
                        "/etc/tor/torrc",
                        _TORRC_RELAIS,
                        legende="Écrit le torrc du relais (refus de sortie inclus).",
                    ),
                    Commande(
                        "sudo systemctl enable tor@default",
                        legende="Active le service au démarrage du serveur.",
                    ),
                    Commande(
                        "sudo systemctl restart tor@default",
                        legende="Redémarre Tor pour appliquer le torrc.",
                    ),
                ),
                verification=(
                    "systemctl is-active --quiet tor@default && "
                    "grep -qx 'ExitRelay 0' /etc/tor/torrc"
                ),
            ),
            # ══ 6. Snowflake (commandes, optionnelle) ══════════════════════════
            Etape(
                etape_id="snowflake",
                titre="Ou : faire tourner un proxy Snowflake",
                optionnelle=True,
                requiert=("risques",),
                essentiel=(
                    "Ou bien, on fait tourner un proxy [Snowflake](lexique:snowflake-tor) : "
                    "rien à publier, pas de port fixe, et souvent aucune redirection sur la "
                    "box. Le choix le plus simple si l'IP publique d'un pont ou d'un relais "
                    "vous gêne."
                ),
                explication=(
                    "**Pourquoi cette troisième option ?**\n\n"
                    "Un proxy [Snowflake](lexique:snowflake-tor) ne fait pas circuler "
                    "de trafic Tor déchiffré : il relaie des connexions **WebRTC** "
                    "éphémères entre une personne censurée et un serveur Snowflake du "
                    "projet Tor. Contrairement au pont ou au relais, il n'écoute pas "
                    "un port fixe et **n'a structurellement pas de rôle de sortie** — "
                    "la notion même d'`ExitPolicy` ne s'applique pas à ce type de "
                    "proxy.\n\n"
                    "**Ce que ça change concrètement :**\n\n"
                    "- pas de `torrc` à écrire ni de port fixe à retenir : le "
                    "conteneur négocie ses ports au vol (`network_mode: host`) ;\n"
                    "- souvent **aucune redirection à faire sur la box** — la "
                    "négociation WebRTC traverse déjà la plupart des NAT domestiques ; "
                    "à vérifier tout de même selon votre box/opérateur ;\n"
                    "- en contrepartie, il n'existe pas d'équivalent du message "
                    "« ORPort reachable » : la preuve individuelle que VOTRE proxy a "
                    "aidé quelqu'un n'est pas observable, par conception — le projet "
                    "Tor publie des statistiques agrégées, pas par proxy."
                ),
                aller_plus_loin=(
                    "L'image accepte des paramètres en ligne de commande (par exemple "
                    "`-ephemeral-ports-range`, pour fixer une plage de ports plutôt "
                    "que laisser le système en choisir une) — voir le commentaire du "
                    "compose ci-dessous et la documentation officielle du projet."
                ),
                aide_echec=(
                    "Le conteneur redémarre en boucle ? Regardez ses journaux : "
                    "`docker logs --tail 50 snowflake-proxy`. Une erreur réseau au "
                    "démarrage tient plus souvent à un pare-feu local trop strict "
                    "qu'à une redirection manquante sur la box."
                ),
                bilan=(
                    "Un proxy Snowflake est déclaré dans "
                    "`__STACKS_DIR__/tor-snowflake/compose.yaml`. Suivez son activité "
                    "avec `docker logs -f snowflake-proxy` — sans attendre de message "
                    "de confirmation individuel, qui n'existe pas pour ce type de "
                    "proxy."
                ),
                check=stack_en_marche("tor-snowflake", "snowflake-proxy"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/tor-snowflake",
                        legende="Crée le dossier dédié à la stack tor-snowflake.",
                    ),
                    commande_ecrire_fichier_sudo(
                        "__STACKS_DIR__/tor-snowflake/compose.yaml",
                        _COMPOSE_SNOWFLAKE,
                        legende="Écrit le compose.yaml du proxy Snowflake.",
                        ecraser=False,
                        annotations=(
                            ("snowflake:latest", "L'image officielle du projet Tor, sur son propre "
                             "registre. Même exception « :latest » que le pont."),
                            ("network_mode: host", "Le proxy utilise directement le réseau du serveur : "
                             "il choisit ses ports à chaque connexion."),
                        ),
                    ),
                    Commande(
                        "sudo docker compose -f __STACKS_DIR__/tor-snowflake/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre le proxy Snowflake.",
                    ),
                ),
                verification="test -f __STACKS_DIR__/tor-snowflake/compose.yaml",
            ),
            # ══ 7. Pare-feu et box (manuelle + commandes, optionnelle) ═════════
            Etape(
                etape_id="pare_feu_box",
                titre="Ouvrir le port et le rediriger sur la box",
                section="Rendre le maillon joignable",
                optionnelle=True,
                requiert=("risques",),
                essentiel=(
                    "On rend le pont ou le relais joignable depuis Internet : le port s'ouvre"
                    " dans le pare-feu du serveur, puis se redirige sur la box. Sans cela, "
                    "votre maillon tourne mais personne ne peut l'utiliser. Rien à faire pour"
                    " Snowflake."
                ),
                explication=(
                    "**Pourquoi ?**\n\n"
                    "Un maillon Tor doit être **joignable depuis Internet**. Deux "
                    "verrous à ouvrir : le [pare-feu](lexique:pare-feu) du serveur, "
                    "puis la [redirection de port](lexique:redirection-de-port) de la "
                    "box.\n\n"
                    "**1. Le pare-feu du serveur.** Les commandes ouvrent l'**ORPort** "
                    "(9001) et le port **obfs4** (9002). Pour le **relais**, installé "
                    "sans Docker, cette ouverture est indispensable. Pour le **pont**, "
                    "elle ne fait que **documenter** l'intention : Docker ouvre déjà "
                    "ses ports en passant au-dessus du pare-feu. Le port 9002 ne "
                    "concerne que le pont (supprimez sa règle si vous avez installé un "
                    "relais). Avec **Snowflake**, passez cette étape : il n'a pas de "
                    "port fixe.\n\n"
                    "**2. La redirection sur la box.** Dans l'interface de votre box, "
                    "créez une règle pour chaque port utile :\n\n"
                    "- **port externe** : `9001` (et `9002` pour un pont) ;\n"
                    "- **protocole** : **TCP** ;\n"
                    "- **destination** : l'IP locale de votre serveur, même port.\n\n"
                    "La fiche [Rendre son serveur accessible depuis Internet]"
                    "(fiche:usage_box) détaille la marche à suivre sur la box, et "
                    "pourquoi le serveur doit garder la même adresse locale."
                ),
                aller_plus_loin=(
                    "Un [pont](lexique:pont-tor) passe mieux les pare-feux censeurs sur "
                    "un port **banal**, comme **443**. Pour cela, changez le port de "
                    "`ServerTransportListenAddr` dans le `torrc` **et** celui du "
                    "compose, puis redirigez ce même port sur la box : le pont annonce "
                    "le port de son `torrc`, une simple redirection 443 vers 9002 ne "
                    "suffirait pas."
                ),
                aide_echec=(
                    "Le pare-feu est inactif ? Sans gravité pour le pont (Docker ouvre "
                    "ses ports lui-même) ; sur un vrai serveur, activez-le quand même "
                    "(parcours « 1 - Base saine »). Vérifiez la règle avec "
                    "`sudo ufw status`."
                ),
                bilan=(
                    "Les ports sont ouverts côté serveur et redirigés par la box. "
                    "Reste à vérifier que le maillon est vu de l'extérieur."
                ),
                check="sudo ufw status | grep -q 9001",
                commandes=(
                    Commande(
                        "sudo ufw allow 9001/tcp comment 'Tor ORPort'",
                        legende="Ouvre l'ORPort (relais et pont).",
                    ),
                    Commande(
                        "sudo ufw allow 9002/tcp comment 'Tor obfs4'",
                        legende="Ouvre le port obfs4 (pont uniquement).",
                    ),
                ),
                verification="sudo ufw status | grep -q 9001",
            ),
            # ══ 8. Vérifier (commandes, optionnelle) ═══════════════════════════
            Etape(
                etape_id="verifier",
                titre="Vérifier que le maillon est joignable",
                optionnelle=True,
                requiert=("risques",),
                essentiel=(
                    "On vérifie que le maillon est vu de l'extérieur : Tor se teste lui-même "
                    "et écrit « Self-testing indicates your ORPort is reachable » dans ses "
                    "journaux quand c'est le cas."
                ),
                explication=(
                    "**Pourquoi ?**\n\n"
                    "Tor teste lui-même s'il est joignable et l'écrit dans ses "
                    "journaux. La ligne qui compte est :\n\n"
                    "> Self-testing indicates your ORPort is reachable from the "
                    "outside. Excellent.\n\n"
                    "La commande lit les derniers journaux du **pont** (le conteneur "
                    "`tor-bridge`) ou, s'il n'existe pas, ceux du **relais** (le "
                    "service `tor@default`). Si la ligne n'apparaît pas encore, "
                    "patientez : le test peut prendre **jusqu'à vingt minutes**. Un "
                    "proxy **Snowflake** n'écrit pas cette ligne : pour lui, cette "
                    "étape ne s'applique pas.\n\n"
                    "**Deux causes d'échec fréquentes :**\n\n"
                    "- le **port n'est pas redirigé** sur la box, ou vers la mauvaise "
                    "adresse locale (vérifiez le numéro, le protocole TCP et "
                    "l'adresse) ;\n"
                    "- la **mauvaise IP** est annoncée (rare avec cette "
                    "configuration, qui laisse Tor la détecter).\n\n"
                    "L'état d'un **relais** (pas d'un pont, qui reste discret) se "
                    "consulte ensuite sur **Tor Metrics** — mais après plusieurs "
                    "heures seulement, le temps qu'il soit mesuré."
                ),
                aide_echec=(
                    "Pas de ligne « reachable » après vingt minutes ? Reprenez "
                    "l'étape « Ouvrir le port et le rediriger sur la box » : bon "
                    "port, bon protocole, bonne IP "
                    "locale. Un [CGNAT](lexique:cgnat) chez votre opérateur "
                    "empêcherait aussi toute redirection."
                ),
                bilan=(
                    "Votre maillon est joignable : il participe désormais au réseau "
                    "Tor. Voyez le bilan pour l'entretenir et, un jour, l'arrêter "
                    "proprement."
                ),
                commandes=(
                    # Le pont (Docker) ou, à défaut, le relais (service natif) : une
                    # seule commande pour les deux rôles (14/10/2026). L'ancienne ne
                    # lisait que le conteneur du pont, et laissait l'étape rouge pour
                    # un relais pourtant joignable.
                    Commande(
                        "sudo sh -c 'docker logs --tail 50 tor-bridge 2>&1 || "
                        "journalctl -u tor@default -n 50 --no-pager'",
                        lisible=(
                            "# Lecture seule. Les 50 dernières lignes du pont (conteneur\n"
                            "# tor-bridge)…\n"
                            "docker logs --tail 50 tor-bridge 2>&1 ||\n"
                            "# …ou, s'il n'existe pas, celles du relais (service tor@default)\n"
                            "    journalctl -u tor@default -n 50 --no-pager"
                        ),
                        legende="Affiche les derniers journaux du pont, ou à défaut ceux du relais.",
                    ),
                ),
                verification=(
                    "sudo sh -c '{ docker logs tor-bridge 2>&1; "
                    "journalctl -u tor@default --no-pager 2>/dev/null; } | "
                    "grep -qF \"Self-testing indicates your ORPort is reachable\"'"
                ),
            ),
            # ══ 9. Bilan (manuelle, optionnelle) ═══════════════════════════════
            Etape(
                etape_id="bilan",
                titre="Bilan : entretenir, et arrêter proprement",
                optionnelle=True,
                requiert=("risques",),
                type="manuelle",
                essentiel=(
                    "On fait le point : ce que votre maillon apporte, comment l'entretenir, "
                    "et comment l'arrêter un jour sans abîmer le réseau."
                ),
                explication=(
                    "**Ce que ça change concrètement.** Chaque personne dont le pays "
                    "bloque Tor peut désormais entrer par votre pont ; chaque bit qui "
                    "transite par votre relais rend le réseau un peu plus robuste. "
                    "C'est un service rendu à des inconnus — pas une protection pour "
                    "vous (voir l'étape *Contribuer n'est pas se protéger*).\n\n"
                    "**Entretenir compte plus que grossir.** Un maillon **à jour** et "
                    "**stable** vaut mieux qu'un gros maillon négligé. Tout se passe "
                    "sur la page **Mises à jour** de cette application : le pont et "
                    "Snowflake y apparaissent comme les autres stacks, le relais "
                    "suit les mises à jour du système.\n\n"
                    "**Arrêter proprement, si vous changez d'avis.** Un **pont ou "
                    "relais** qu'on éteint brutalement dégrade le réseau (des circuits "
                    "comptaient sur lui). La bonne façon : **réduisez d'abord la bande "
                    "passante** dans le `torrc` (`RelayBandwidthRate` très bas) pendant "
                    "quelques jours, le temps que le réseau cesse de vous solliciter, "
                    "**puis** arrêtez la stack (ou le service `tor@default` pour un "
                    "relais). Rien ne presse : c'est justement "
                    "l'inverse de l'urgence. Un **proxy Snowflake**, lui, n'a pas cette "
                    "notion de circuits à drainer : arrêter le conteneur suffit."
                ),
                bilan=(
                    "Vous savez faire vivre votre maillon et le retirer sans casse. "
                    "Merci d'avoir contribué."
                ),
            ),
        ),
    )


# ── FAKE À ÉTAT ──────────────────────────────────────────────────────────────
# Seules les étapes 4, 5, 6 et 7 ont des commandes ; les manuelles ne simulent
# rien. Le marqueur d'une étape à déploiement est posé par sa DERNIÈRE commande :
# le `up -d` pour le pont/Snowflake (Docker), le `systemctl restart tor@default`
# pour le relais (natif, 17/08/2026) ; celui du pare-feu par l'ouverture de l'ORPort.
FAKE_ETAT = [
    (r"tor-bridge/compose\.yaml up -d", "pont_deploye"),          # étape 4
    (r"systemctl restart tor@default", "relais_installe"),        # étape 5
    (r"tor-snowflake/compose\.yaml up -d", "snowflake_deploye"),  # étape 6
    (r"ufw allow 9001/tcp", "ufw_tor_ok"),                        # étape 7
]

# Chaque regex ne vise QUE le check/vérification (ancrée sur `test -f …/compose.yaml`,
# `systemctl is-active …` ou `grep -q …`), jamais une commande d'action qui serait alors
# court-circuitée. La vérification de l'étape 8 (recherche de la ligne « reachable »)
# passe, elle, par une fixture dédiée de `core/fake_fixtures.py`, pas par un marqueur.
FAKE_CHECKS = [
    (r"test -f \S+/tor-bridge/compose\.yaml", "pont_deploye"),
    (r"systemctl is-active --quiet tor@default", "relais_installe"),
    (r"test -f \S+/tor-snowflake/compose\.yaml", "snowflake_deploye"),
    (r"grep -q 9001", "ufw_tor_ok"),
]
