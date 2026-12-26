"""parcours/usage_compose_internet.py — fiche d'usage « Adapter un compose trouvé sur internet » (brique 25).

Fiche entièrement manuelle. Elle n'installe rien : elle enseigne la **méthode**
pour reprendre un `compose.yaml` publié en ligne, le lire, l'adapter à SON serveur
(ports, chemins, secrets, versions, services superflus) puis le déployer proprement
dans ce projet (stack Dockge + NPM + sauvegarde). Le fil rouge est le compose
**officiel** de Kyoo (dépôt `zoriya/Kyoo`), assez complexe pour illustrer chaque
point : sept services, des volumes nommés, des chemins de médias et de vrais
secrets livrés en exemple qu'il ne faut surtout pas garder.

S'appuie sur les fiches voisines plutôt que de tout redire : `usage_dockge`
(anatomie d'un compose, gestes Save/Deploy) et `usage_npm` (reverse proxy).
"""
from __future__ import annotations

from core.parcours import BlocAColler, Etape, Parcours


# ── Extraits réels du dépôt officiel de Kyoo, pour l'avant/après ───────────────

_PORTS_AVANT = """  traefik:
    image: traefik:v3.8
    restart: unless-stopped
    command: ...
    ports:
      - "8901:8901"
    volumes:
      - "/var/run/docker.sock:/var/run/docker.sock:ro\""""

_PORTS_APRES = """  traefik:
    image: traefik:v3.8
    restart: unless-stopped
    command: ...
    # ports:                      ← publication retirée : NPM devient la porte d'entrée
    #   - "8901:8901"
    networks:
      - default                   ← réseau interne de la stack (traefik ↔ front/api/auth)
      - medias                    ← + la famille de réseau qui lui convient (NPM y est déjà)
    volumes:
      - "/var/run/docker.sock:/var/run/docker.sock:ro"

networks:                         # ← tout en bas du compose
  medias:
    external: true                # « ce réseau existe déjà (créé par le parcours Docker) »"""

_ENV_LIVRE = """# .env.example livré par le projet — NE PAS garder tel quel
PGUSER=kyoo
PGPASSWORD=password
PGDATABASE=kyoo
PUBLIC_URL=http://localhost:8901
LIBRARY_ROOT=./video
CACHE_ROOT=/tmp/kyoo_cache
IMAGES_PATH="./images"
THEMOVIEDB_API_ACCESS_TOKEN=""
KEIBI_APIKEY_SCANNER=EJqUB8robwKwLNt37SuHqdcsNGrtwpfYxeExfiAbokpxZVd4WctWr7gnSZ"""

_ENV_ADAPTE = """# .env adapté — reste sur le serveur, jamais partagé ni versionné
PGUSER=kyoo
PGPASSWORD=<mot de passe long généré par vous>
PGDATABASE=kyoo
PUBLIC_URL=https://films.mondomaine.fr
LIBRARY_ROOT=/srv/medias/films
CACHE_ROOT=/tmp/kyoo_cache
IMAGES_PATH=/srv/kyoo/images
THEMOVIEDB_API_ACCESS_TOKEN=<votre propre jeton themoviedb.org>
KEIBI_APIKEY_SCANNER=<clé regénérée, pas celle de l'exemple>"""


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="usage_compose_internet",
        titre="Adapter un compose trouvé sur internet",
        categorie="usage",
        description=(
            "### Reprendre un `compose.yaml` publié en ligne\n\n"
            "Beaucoup d'applications se présentent sous la forme d'un "
            "[compose](lexique:compose) « prêt à l'emploi ». Mais un compose est "
            "toujours écrit pour **l'environnement de son auteur**, pas pour le "
            "vôtre. Cette fiche donne la méthode pour le lire, l'**adapter** "
            "(ports, chemins, secrets, versions) et le déployer proprement chez "
            "vous. Le fil rouge est un cas concret et volontairement touffu : le "
            "compose officiel de **Kyoo**, un serveur de streaming multimédia à "
            "sept [services](lexique:service). L'anatomie d'un compose est vue "
            "dans la fiche [Utilisation de Dockge](fiche:usage_dockge) ; ici, on "
            "s'occupe de l'**adaptation**."
        ),
        etapes=(
            # ══ 1. Avant de coller : lire et jauger la source ══════════════════
            Etape(
                etape_id="evaluer_source",
                titre="D'abord lire, et jauger la source",
                section="Avant de coller",
                type="manuelle",
                essentiel=(
                    "Ne **déployez jamais** un compose que vous n'avez pas lu, et "
                    "préférez la **source officielle** (le dépôt du projet) à un "
                    "article de blog, qui peut être approximatif ou périmé."
                ),
                explication=(
                    "Un [compose](lexique:compose) n'est pas un texte inoffensif : "
                    "il peut **monter des dossiers sensibles** du serveur, "
                    "**publier des [ports](lexique:port)** sur le réseau, ou tirer "
                    "une [image](lexique:image) que vous ne connaissez pas. Le lire "
                    "d'abord, c'est refuser de lancer à l'aveugle un programme sur "
                    "sa propre machine.\n\n"
                    "Comment jauger une source :\n\n"
                    "- **Le dépôt officiel du projet** (souvent GitHub) est la "
                    "référence. On y accède depuis le site du projet, via un lien "
                    "« GitHub », « Source » ou « Documentation ». Il fournit en "
                    "général un `docker-compose.yml` et un `.env.example` tenus à "
                    "jour par les auteurs.\n"
                    "- Un **article de blog** est utile pour comprendre, mais c'est "
                    "une **copie datée** : les versions d'images et les variables "
                    "ont pu changer depuis. En cas de divergence, la doc officielle "
                    "gagne.\n"
                    "- Vérifiez que les `image:` proviennent bien du **registre du "
                    "projet** (pour Kyoo, `ghcr.io/zoriya/…`) et non d'un compte "
                    "inconnu qui aurait « reconditionné » l'application.\n\n"
                    "Pour Kyoo, la source de vérité est le fichier `INSTALLING.md` "
                    "du dépôt `zoriya/Kyoo`, qui pointe vers son "
                    "`docker-compose.yml` et son `.env.example`. C'est ce couple "
                    "qu'on adapte dans les étapes suivantes."
                ),
                aide_echec=(
                    "Un doute sur une ligne ? Cherchez-la dans la documentation "
                    "officielle du projet plutôt que de la recopier par confiance. "
                    "Une commande ou un montage que vous ne comprenez pas est une "
                    "raison suffisante pour ne pas déployer."
                ),
                bilan=(
                    "Le bon réflexe est posé : **lire avant de coller**, et "
                    "remonter à la source officielle plutôt qu'à un blog."
                ),
            ),
            # ══ 2. Avant de coller : la grille des 5 points ════════════════════
            Etape(
                etape_id="reperer_adaptations",
                titre="Repérer les cinq points à adapter",
                section="Avant de coller",
                type="manuelle",
                essentiel=(
                    "Tout compose « prêt à l'emploi » suppose la machine de son "
                    "auteur. Cinq choses sont presque toujours à revoir : **ports**, "
                    "**chemins/volumes**, **variables & secrets**, **versions "
                    "d'images**, **services superflus**."
                ),
                explication=(
                    "Avant de modifier quoi que ce soit, relisez le compose avec "
                    "cette grille en tête (l'anatomie des clés `services`, `image`, "
                    "`ports`, `environment`, `volumes` est détaillée dans la fiche "
                    "[Utilisation de Dockge](fiche:usage_dockge)) :\n\n"
                    "1. **Ports** — publiés sur quels numéros ? Conflit possible "
                    "avec l'existant, et convention du projet à respecter.\n"
                    "2. **Chemins & [volumes](lexique:volume)** — quels dossiers de "
                    "l'hôte sont montés ? Ils portent l'arborescence de l'auteur.\n"
                    "3. **Variables & secrets** — quels mots de passe et clés "
                    "attend le compose ? Ceux du modèle ne sont **jamais** les "
                    "vôtres.\n"
                    "4. **Versions d'images** — épinglées, ou en `latest`/`edge` ?\n"
                    "5. **Services superflus** — tout ce que décrit le compose vous "
                    "est-il utile ?\n\n"
                    "Le cas Kyoo illustre chaque point. Son compose déclare **sept "
                    "[services](lexique:service)** — `front`, `auth`, `api`, "
                    "`scanner`, `transcoder` (avec des variantes matérielles), "
                    "`traefik` et une base `postgres` — quatre volumes nommés "
                    "(`db`, `images`, `profile_pictures`, `transcoder_metadata`), "
                    "des chemins de médias (`LIBRARY_ROOT`, `CACHE_ROOT`, "
                    "`IMAGES_PATH`), de vrais secrets livrés en exemple, et des "
                    "images en `:edge`. Autrement dit : les cinq points d'un coup.\n\n"
                    "Un conseil qui vaut pour tout ce qui suit : **gardez la "
                    "documentation du projet ouverte à côté du compose**. Une ligne "
                    "obscure (le `command:` de traefik, une variable au nom "
                    "cryptique) y est presque toujours expliquée. N'hésitez pas à "
                    "chercher : comprendre une ligne avant de la coller, c'est là "
                    "qu'on apprend, et c'est ce qui évite de casser sans savoir "
                    "pourquoi. Personne ne relit un compose de sept services d'un "
                    "seul regard — on avance clé par clé, doc à l'appui."
                ),
                aller_plus_loin=(
                    "Un compose bien écrit documente ses variables dans un fichier "
                    "`.env.example` : c'est la **liste de courses** de ce que le "
                    "projet attend de vous. Le lire en entier avant de commencer "
                    "évite les mauvaises surprises au premier démarrage."
                ),
                bilan=(
                    "Vous avez la grille de lecture : ports, chemins/volumes, "
                    "secrets, versions, services superflus. Les étapes suivantes "
                    "traitent chacun de ces points."
                ),
            ),
            # ══ 3. Adapter : les ports ═════════════════════════════════════════
            Etape(
                etape_id="adapter_ports",
                titre="Ports : éviter les conflits, respecter la convention",
                section="Adapter à votre serveur",
                type="manuelle",
                essentiel=(
                    "Deux stacks ne peuvent pas publier le **même port** sur "
                    "l'hôte. Et dans ce projet, un service web se place derrière "
                    "[NPM](lexique:npm) : on **retire la ligne `ports:`** au lieu de "
                    "l'exposer directement."
                ),
                explication=(
                    "La clé `ports: \"8901:8901\"` publie un [port](lexique:port) "
                    "sur le serveur. Deux problèmes classiques :\n\n"
                    "- **Conflit** : si un autre service occupe déjà ce port, la "
                    "stack refusera de démarrer. Il faut alors en choisir un autre "
                    "côté hôte (`8902:8901`).\n"
                    "- **Convention du projet** : un service web n'est pas publié "
                    "en clair sur un port ; il passe derrière le "
                    "[reverse proxy](lexique:reverse-proxy) [NPM](lexique:npm), qui "
                    "gère le [nom de domaine](lexique:nom-de-domaine) et le "
                    "[certificat](lexique:certificat) HTTPS. On **retire** donc la "
                    "publication de port et l'on rattache le service au "
                    "[réseau partagé](lexique:reseau-docker) de NPM (voir la fiche "
                    "[Rendre un service accessible](fiche:usage_npm)).\n\n"
                    "Subtilité propre à Kyoo : ce n'est pas l'application qui "
                    "publie le port, mais son routeur interne `traefik`, qui "
                    "distribue les requêtes vers `front`, `api` et `auth`. On ne le "
                    "supprime donc **pas** — il fait un vrai travail à l'intérieur "
                    "de la stack. On retire seulement sa publication `8901:8901` et "
                    "l'on branche NPM dessus.\n\n"
                    "**Concrètement, « brancher NPM dessus », c'est quoi ?** NPM et "
                    "le service doivent partager un même "
                    "[réseau Docker](lexique:reseau-docker). En pratique, trois "
                    "gestes :\n\n"
                    "1. ce réseau existe déjà : c'est la **famille** qui convient au "
                    "service (`fichiers`, `bureautique`, `medias`, `web`, `coffre`, "
                    "`mail` ou `supervision`), créée par le parcours Docker et déjà "
                    "rejointe par NPM. Une application ne voit que sa famille : "
                    "choisissez celle qui lui ressemble, et n'y mettez jamais un "
                    "outil d'administration ;\n"
                    "2. dans le compose du service, on **ajoute** ce réseau sous "
                    "`networks:` **et** on le déclare tout en bas comme "
                    "`external: true` — c'est ce qui dit à Compose « ce réseau existe "
                    "déjà, ne le recrée pas ». Le service garde en plus le réseau "
                    "interne de sa stack (`default`) pour que ses propres conteneurs "
                    "continuent de se parler ;\n"
                    "3. côté NPM, on crée un *Proxy Host* qui pointe *Forward "
                    "Hostname* sur le **nom du conteneur** (ici `traefik`) — le détail "
                    "est dans la fiche "
                    "[Rendre un service accessible](fiche:usage_npm).\n\n"
                    "Le bloc « après » ci-dessous montre ces deux ajouts au compose."
                ),
                blocs=(
                    BlocAColler(
                        titre="Avant — tel que livré",
                        langage="yaml",
                        contenu=_PORTS_AVANT,
                        explication=(
                            "Extrait du compose officiel : traefik publie 8901 sur "
                            "l'hôte. À étudier, pas à coller tel quel."
                        ),
                    ),
                    BlocAColler(
                        titre="Après — derrière NPM",
                        langage="yaml",
                        contenu=_PORTS_APRES,
                        explication=(
                            "Publication retirée, service rattaché à sa famille de "
                            "réseau : NPM devient la seule porte d'entrée."
                        ),
                    ),
                ),
                aide_echec=(
                    "« port is already allocated » au démarrage = deux services se "
                    "disputent le même port hôte. Changez le nombre **de gauche** "
                    "(côté hôte) dans `hôte:conteneur`, ou retirez la publication "
                    "si le service passe par NPM."
                ),
                bilan=(
                    "Les ports sont réglés : plus de conflit, et le service est "
                    "prêt à vivre derrière NPM plutôt qu'exposé en direct."
                ),
            ),
            # ══ 4. Adapter : chemins & volumes ═════════════════════════════════
            Etape(
                etape_id="adapter_chemins",
                titre="Chemins & volumes : ranger les données chez vous",
                section="Adapter à votre serveur",
                type="manuelle",
                essentiel=(
                    "Les chemins du modèle (`./video`, `/tmp/…`) sont ceux de son "
                    "auteur. Adaptez-les à **votre** arborescence, et repérez ce qui "
                    "doit être **sauvegardé**."
                ),
                explication=(
                    "Un compose monte des dossiers de deux façons :\n\n"
                    "- **Bind mount** (`/srv/medias:/video:ro`) : un dossier précis "
                    "de l'hôte, à un emplacement que **vous** choisissez. C'est le "
                    "cas des chemins de Kyoo — `LIBRARY_ROOT` (vos films, montés en "
                    "lecture seule `:ro`), `CACHE_ROOT`, `IMAGES_PATH`. Le modèle "
                    "propose `./video` et `/tmp/kyoo_cache` : à remplacer par vos "
                    "vrais dossiers. **Créez-les sur le serveur avant de déployer** "
                    "(`mkdir -p /srv/medias/films`) : sinon Docker les crée pour "
                    "vous, mais vides et appartenant à `root`, ce qui provoque "
                    "souvent des erreurs de permission au démarrage.\n"
                    "- **[Volume](lexique:volume) nommé** (`db`, `images`, "
                    "`profile_pictures`…) : géré par Docker, il **conserve les "
                    "données** entre deux recréations de conteneur.\n\n"
                    "Le tri important, c'est **ce qui doit être sauvegardé** :\n\n"
                    "- la base `db` et les volumes de données (`images`, "
                    "`profile_pictures`) = **données précieuses** → à déclarer comme "
                    "**source de sauvegarde** (page Sauvegardes) ;\n"
                    "- `CACHE_ROOT` sous `/tmp` = **jetable**, reconstruit tout "
                    "seul → inutile de le sauvegarder ;\n"
                    "- vos médias (`LIBRARY_ROOT`) sont montés en lecture seule : "
                    "Kyoo n'y touche pas, ils relèvent de votre propre sauvegarde "
                    "de fichiers.\n\n"
                    "Beaucoup de compose exposent aussi `TZ` (fuseau horaire, ex. "
                    "`Europe/Paris`) et `PUID`/`PGID` (l'utilisateur propriétaire des "
                    "fichiers) : à renseigner pour que les dates et les droits soient "
                    "corrects. Vos identifiants se lisent sur le serveur avec la "
                    "commande `id` — `id -u` donne le PUID, `id -g` le PGID (souvent "
                    "`1000`/`1000` pour le premier compte créé)."
                ),
                aide_echec=(
                    "Des données « disparues » après une modification = presque "
                    "toujours un **chemin ou un nom de volume changé** : "
                    "l'application regarde au nouvel emplacement, vide, pendant que "
                    "les données sont restées à l'ancien. Vérifiez que vos chemins "
                    "sont stables entre deux déploiements."
                ),
                bilan=(
                    "Les données sont rangées chez vous, et vous savez lesquelles "
                    "sont précieuses (à sauvegarder) et lesquelles sont jetables."
                ),
            ),
            # ══ 5. Adapter : variables & secrets ═══════════════════════════════
            Etape(
                etape_id="adapter_secrets",
                titre="Variables & secrets : jamais ceux du tuto",
                section="Adapter à votre serveur",
                type="manuelle",
                essentiel=(
                    "Rassemblez les variables dans un fichier `.env`, **générez vos "
                    "propres** mots de passe et clés, et ne mettez **jamais** un "
                    "secret dans un compose partagé ou versionné."
                ),
                explication=(
                    "Un secret laissé à sa valeur d'exemple est un secret **public** "
                    ": tous ceux qui ont lu le tuto le connaissent. Le `.env.example` "
                    "de Kyoo en donne trois cas d'école :\n\n"
                    "- `PGPASSWORD=password` — le mot de passe de la base, à sa "
                    "valeur par défaut. **À changer absolument** pour un mot de "
                    "passe long et unique.\n"
                    "- `KEIBI_APIKEY_SCANNER=EJqUB8…` — une clé livrée **en clair** "
                    "dans le modèle. La garder, c'est donner à tout le monde la clé "
                    "de votre scanner : **à régénérer**.\n"
                    "- `THEMOVIEDB_API_ACCESS_TOKEN=\"\"` — vide, car c'est **votre** "
                    "jeton à créer chez le fournisseur (themoviedb.org). Un secret "
                    "n'est pas fourni : il vous appartient.\n\n"
                    "**Concrètement, comment on « régénère » ?** Cela dépend de la "
                    "nature du secret, et c'est toute la distinction à retenir :\n\n"
                    "- **Un secret interne à la stack** — un mot de passe de base "
                    "(`PGPASSWORD`), ou une clé partagée entre deux conteneurs du "
                    "même compose (`KEIBI_APIKEY_SCANNER`, que le scanner présente à "
                    "l'API pour prouver qu'il a le droit de parler). Vous "
                    "l'**inventez** : n'importe quelle valeur longue et imprévisible "
                    "convient, du moment que personne d'autre ne la connaît. Un "
                    "gestionnaire de mots de passe en génère une en un clic ; en "
                    "ligne de commande, `openssl rand -base64 32` crache une chaîne "
                    "aléatoire toute prête. La seule règle : reporter **la même** "
                    "valeur partout où elle est référencée — ici, le `.env` étant lu "
                    "par les deux services, il n'y a qu'un seul endroit à changer.\n"
                    "- **Une clé d'un service externe** — `THEMOVIEDB_API_ACCESS_TOKEN` "
                    "ne s'invente pas, elle se **demande au fournisseur** : on crée "
                    "un compte sur son site (ici themoviedb.org), on ouvre la section "
                    "« API » / « développeur » des réglages, on génère un jeton et on "
                    "le colle dans le `.env`. La doc du projet indique en général "
                    "quel service et où cliquer — encore une raison de la garder "
                    "ouverte.\n\n"
                    "La bonne pratique, dans les deux cas : garder ces valeurs dans "
                    "un fichier `.env` séparé, à côté du `compose.yaml`, qui les lit "
                    "via `${PGPASSWORD}`. Ce `.env` **reste sur le serveur**, jamais "
                    "partagé ni versionné. Cette application, d'ailleurs, ne stocke "
                    "**jamais la valeur** d'un secret : c'est le même principe."
                ),
                blocs=(
                    BlocAColler(
                        titre=".env livré par le projet",
                        langage="dotenv",
                        contenu=_ENV_LIVRE,
                        explication=(
                            "Les valeurs d'exemple : mot de passe par défaut et clé "
                            "en clair. À ne surtout pas conserver."
                        ),
                    ),
                    BlocAColler(
                        titre=".env adapté",
                        langage="dotenv",
                        contenu=_ENV_ADAPTE,
                        explication=(
                            "Vos propres valeurs, chemins et domaine. Ce fichier "
                            "reste privé, sur le serveur."
                        ),
                    ),
                ),
                aide_echec=(
                    "Un service qui refuse de démarrer avec une erreur "
                    "d'authentification base de données vient souvent d'un "
                    "`PGPASSWORD` incohérent entre la base et l'application : la "
                    "même valeur doit figurer des deux côtés. Si vous changez le "
                    "mot de passe **après** le premier démarrage, la base a déjà été "
                    "créée avec l'ancien — il faut alors le changer dans la base, "
                    "pas seulement dans le `.env`."
                ),
                bilan=(
                    "Les secrets sont les vôtres, rangés dans un `.env` privé. "
                    "Aucune valeur d'exemple ne subsiste."
                ),
            ),
            # ══ 6. Adapter : versions & nettoyage ══════════════════════════════
            Etape(
                etape_id="adapter_versions_nettoyage",
                titre="Versions & nettoyage : figer, puis dégraisser",
                section="Adapter à votre serveur",
                type="manuelle",
                essentiel=(
                    "Épinglez les [images](lexique:image) sur une **version "
                    "précise** (jamais `latest` ni `edge`), et **retirez — ou "
                    "n'activez pas — les [services](lexique:service)** dont vous "
                    "n'avez pas besoin."
                ),
                explication=(
                    "**Figer les versions.** Kyoo publie ses images en `:edge`, "
                    "c'est-à-dire la dernière build en date, qui change sans "
                    "prévenir. Un `pull` peut alors tout modifier au prochain "
                    "déploiement. Préférez un **tag de version stable** (une release "
                    "numérotée) : vous saurez exactement ce qui tourne.\n\n"
                    "**Et pour mettre à jour, ensuite ?** C'est la vraie question, "
                    "car une image figée ne bouge plus toute seule — c'est le but. "
                    "Avec `:latest` ou `:edge`, le bouton « Update » de Dockge tire "
                    "la nouveauté et vous la **subissez**. Avec un tag figé, ce même "
                    "bouton re-télécharge la **même** version et ne change donc rien "
                    ": la mise à jour devient une action que **vous** déclenchez, en "
                    "cinq temps —\n\n"
                    "1. **repérer** la nouvelle version sur la page des *releases* "
                    "(ou le *changelog*) du projet ;\n"
                    "2. **lire les notes de version** : un changement cassant ? une "
                    "variable renommée ? une migration de base annoncée ?\n"
                    "3. **sauvegarder d'abord** — une mise à jour peut migrer les "
                    "données de façon **irréversible** (voir "
                    "[Utilisation de Dockge](fiche:usage_dockge)) ;\n"
                    "4. **changer le tag** dans le compose (par ex. `kyoo_api:1.4.0` "
                    "→ `kyoo_api:1.5.0`), puis **Save** et **Deploy** : Dockge "
                    "télécharge la nouvelle image et recrée le conteneur ;\n"
                    "5. **vérifier** que tout fonctionne. Sinon, revenir au tag "
                    "précédent est votre filet de sécurité — tant qu'aucune "
                    "migration de données n'a eu lieu.\n\n"
                    "En clair : figer ne veut pas dire « ne jamais mettre à jour », "
                    "mais « mettre à jour quand **je** le décide, en sachant ce que "
                    "je fais ».\n\n"
                    "**Dégraisser.** Tout ce que décrit un compose ne vous sert pas "
                    "forcément. Deux façons de retirer un service :\n\n"
                    "- **le supprimer** du compose s'il est franchement inutile ;\n"
                    "- **ne pas l'activer** quand le compose offre déjà "
                    "l'interrupteur. Kyoo en est un bon exemple : ses variantes de "
                    "transcodeur (`nvidia`, `vaapi`, `qsv`) sont pilotées par la "
                    "variable `COMPOSE_PROFILES`. On choisit un profil (`cpu` par "
                    "défaut) et les autres restent inertes — inutile de supprimer "
                    "des lignes. Un compose bien conçu propose souvent ce genre de "
                    "réglage : cherchez-le avant de tailler dans le fichier.\n\n"
                    "Pensez enfin à `restart: unless-stopped` sur les services que "
                    "vous voulez voir repartir seuls après un redémarrage du "
                    "serveur."
                ),
                aller_plus_loin=(
                    "Des outils promettent de **tout mettre à jour automatiquement** "
                    "(type *Watchtower*). Sur un serveur qu'on veut garder stable, "
                    "c'est rarement une bonne idée : ils réintroduisent exactement la "
                    "surprise qu'on cherchait à éviter en figeant les versions — une "
                    "application qui se met à jour toute seule une nuit, et un "
                    "service cassé au réveil sans qu'on sache ce qui a changé. Une "
                    "mise à jour lue, sauvegardée puis décidée reste préférable."
                ),
                bilan=(
                    "Les images sont épinglées, les services inutiles écartés. Le "
                    "compose ne contient plus que ce dont vous avez besoin, dans une "
                    "version que vous maîtrisez."
                ),
            ),
            # ══ 7. Déployer proprement ═════════════════════════════════════════
            Etape(
                etape_id="deployer_verifier",
                titre="Créer la stack, déployer, publier, vérifier",
                section="Déployer proprement",
                type="manuelle",
                essentiel=(
                    "Collez le `compose.yaml` et le `.env` adaptés dans une nouvelle "
                    "stack [Dockge](lexique:dockge), déployez, publiez via "
                    "[NPM](lexique:npm), déclarez la sauvegarde — puis **vérifiez "
                    "vous-même** que le service fonctionne."
                ),
                explication=(
                    "Le compose est adapté ; il ne reste qu'à le mettre en service, "
                    "dans l'ordre :\n\n"
                    "1. **Nouvelle stack Dockge** — créez un dossier de stack, "
                    "collez-y le `compose.yaml` adapté et le fichier `.env`. La "
                    "fiche [Utilisation de Dockge](fiche:usage_dockge) décrit la "
                    "page Compose et la différence entre **Save** (enregistre) et "
                    "**Deploy** (applique réellement).\n"
                    "2. **Déployer** — lancez le déploiement et surveillez les "
                    "[logs](lexique:logs) : la première fois, les images se "
                    "téléchargent et la base s'initialise, cela peut prendre un "
                    "moment.\n"
                    "3. **Publier** — créez l'hôte dans NPM pour rendre le service "
                    "accessible derrière votre [nom de domaine](lexique:nom-de-domaine) "
                    "en HTTPS (fiche [Rendre un service accessible](fiche:usage_npm)).\n"
                    "4. **Sauvegarder** — déclarez les volumes de données comme "
                    "source de sauvegarde (page Sauvegardes), maintenant que vous "
                    "savez lesquels sont précieux.\n\n"
                    "Enfin — et c'est la règle de ce projet — **allez vérifier "
                    "vous-même** : ouvrez le service dans le navigateur, connectez-"
                    "vous, testez une action réelle. Un conteneur « démarré » n'est "
                    "pas un service « qui marche » : seul votre œil le confirme."
                ),
                aide_echec=(
                    "Le service ne répond pas ? Regardez les [logs](lexique:logs) "
                    "de la stack : ils pointent presque toujours la cause (variable "
                    "manquante, mot de passe incohérent, chemin introuvable, "
                    "[indentation](lexique:compose) YAML). Un service qui dépend "
                    "d'un autre (l'application de sa base) peut aussi mettre "
                    "quelques secondes à devenir disponible au tout premier "
                    "démarrage."
                ),
                bilan=(
                    "Le compose repris en ligne est désormais **le vôtre** : lu, "
                    "adapté à votre serveur, publié proprement et sauvegardé. La "
                    "même méthode vaut pour n'importe quelle application trouvée "
                    "sur internet."
                ),
            ),
        ),
    )


# Fiche entièrement manuelle : aucune commande serveur, donc aucune fixture.
FAKE_ETAT: list[tuple[str, str]] = []
FAKE_CHECKS: list[tuple[str, str]] = []
