# Écrire un parcours — tout ce qu'il faut savoir

> **But de ce fichier.** Permettre d'écrire un nouveau parcours (`parcours/<id>.py`)
> ou une fiche d'usage **sans relire le moteur, la page ni les fixtures**. Il est
> autosuffisant : ce guide + le fichier de la brique demandée suffisent. Le
> **modèle de référence exécutable** reste [`parcours/demo.py`](demo.py), commenté
> ligne à ligne — copiez-le comme gabarit.
>
> Ce guide décrit le **format**, pas le **contenu** : la matière pédagogique
> (quoi installer, dans quel ordre, avec quelles explications) est propre à chaque
> brique.

## 1. Ce qu'un fichier de parcours expose

Un parcours est **un seul fichier autonome** `parcours/<id>.py` qui expose trois choses :

```python
def get_parcours() -> Parcours     # le contenu : titre, description, étapes
FAKE_ETAT:   list[tuple[str, str]]  # (regex de commande d'ACTION, marqueur posé si succès)
FAKE_CHECKS: list[tuple[str, str]]  # (regex de check/condition, marqueur requis pour exit 0)
```

Puis on ajoute son `<id>` à `PARCOURS_IDS` dans [`parcours/__init__.py`](__init__.py)
(l'ordre de la liste = l'ordre d'affichage). La bibliothèque des parcours range chaque
parcours dans une famille d'après `FAMILLES_PARCOURS`, dans le même fichier : un parcours
d'installation absent de cette table va dans « Ajouter des services », une fiche d'usage
dans « Fiches d'usage ».
Un fichier absent ou en erreur est **ignoré silencieusement** — aucune régression
sur les autres parcours.

Imports au sommet du fichier :

```python
from core.parcours import BlocAColler, Commande, Etape, Parcours
```

## 2. Le modèle (dataclasses de `core/parcours.py`)

### `Parcours`

| champ | rôle |
|---|---|
| `parcours_id` | identifiant (= nom du fichier), stable |
| `titre` | libellé dans le sélecteur |
| `description` | markdown : son premier intertitre (`### …`) sert d'accroche sur la carte de la bibliothèque ; le tout s'affiche par « … › Présentation du parcours » (liens `lexique:` permis, cf. §7) |
| `etapes` | `tuple[Etape, ...]`, dans l'ordre |
| `categorie` | `"installation"` (défaut) ou `"usage"` (fiche d'usage, montrée en pastille dans « Fiches d'usage ») |
| `presentation` | `"etapes"` (défaut : le déroulé habituel) ou `"catalogue"` (les logiciels du parcours rejoignent l'unique catalogue de la bibliothèque, une fiche chacun) |
| `logiciels` | `tuple[Logiciel, ...]`, seulement en présentation « catalogue » (cf. « Catalogue de logiciels ») |

### `Etape`

Champs **obligatoires** : `etape_id`, `titre`, `explication`. Tout le reste a un défaut.

| champ | défaut | rôle |
|---|---|---|
| `etape_id` | — | identifiant unique dans le parcours (sert aux `requiert`) |
| `titre` | — | libellé dans la liste des étapes |
| `sous-titre` | — | libellé de sous titre dans la liste des étapes |
| `explication` | — | markdown : le **pourquoi**, puis le comment (niveau « détail ») |
| `essentiel` | `""` | 2-4 phrases toujours visibles, en tête de lecture ; s'il est rempli, `explication` passe dans l'onglet « Pourquoi » |
| `aller_plus_loin` | `""` | markdown, onglet « Aller plus loin » (contexte, alternatives) |
| `aide_echec` | `""` | markdown, affiché **seulement** quand l'étape est en échec |
| `bilan` | `""` | markdown, affiché quand l'étape est réussie / déjà faite. La page l'affiche en entier, en encadré de réussite **en tête de lecture**, le résume en une ligne dans la barre d'action (sa première phrase) et propose « Copier le bilan » — c'est le bon endroit pour un rappel qu'on ne veut pas voir manqué (ex. « il reste tel geste à faire à la main »), pas seulement une confirmation de succès |
| `section` | `""` | titre de chapitre inséré **avant** cette étape dans la liste |
| `type` | `"commandes"` | `"commandes"` \| `"manuelle"` \| `"speciale"` (§4) |
| `cible` | `"primaire"` | `"primaire"` \| `"replica"` \| `"locale"` (parcours multi-serveurs) |
| `condition` | `None` | commande ; exit ≠ 0 → étape **NON_CONCERNEE** (ex. « pas de bureau ») |
| `check` | `None` | commande ; exit 0 → **DEJA_FAIT** — c'est le test d'**idempotence** |
| `commandes` | `()` | `tuple[Commande, ...]`, exécutées en séquence (arrêt au 1er échec) |
| `blocs` | `()` | `tuple[BlocAColler, ...]`, textes à copier/coller pour une étape manuelle guidée |
| `verification` | `None` | commande post-exécution ; exit ≠ 0 → **ECHOUEE** malgré tout |
| `constat` | `None` | **avant / après** (étape `commandes` seulement) : une commande de **lecture** (sudo permis, aucune écriture) que l'utilisateur pourrait taper lui-même (`sudo ufw status verbose`, `timedatectl`…). Jouée juste avant les commandes, puis après la vérification ; le bilan montre les deux sorties côte à côte (12 lignes au plus chacune). Une lecture ratée ne fait jamais échouer l'étape. Réponse factice obligatoire dans `FAKE_CONSTATS` du fichier : `(regex ancrée, marqueur, sortie sans, sortie avec)` ; la regex ne doit attraper aucune autre commande (test) |
| `constat_lecture` | `""` | obligatoire avec `constat` : comment lire la différence, 1 à 2 phrases markdown (« Regardez la ligne **Time zone** … ») |
| `requiert` | `()` | `etape_id`s devant être en place avant d'exécuter celle-ci |
| `sensible` | `False` | la page fait **confirmer** avant d'exécuter — **seulement pour un vrai risque** : perdre l'accès au serveur, couper un service, ou un geste qui se rattrape mal. Une étape qui écrit sans ce risque n'est **pas** sensible : ses commandes se lisent avant, dans « Ce que l'appli va faire ». Une fenêtre sur chaque écriture finit par ne plus être lue (règle du 02/01/2027, testée) |
| `consequence` | `""` | obligatoire si `sensible` : ce qui arrive si ça tourne mal, **une phrase** sans markdown. C'est le texte principal de la fenêtre ; la commande n'y est que repliée |
| `retour` | `""` | obligatoire si `sensible` : comment revenir en arrière, une phrase (« La commande sudo ufw disable coupe le pare-feu. ») |
| `optionnelle` | `False` | bouton **« Ignorer »** (étape manuelle ou exécutée) ; une étape ignorée ne compte plus comme à faire, « Ne plus ignorer » y revient |
| `action_id` | `""` | pour `type="speciale"` : nom du callback fourni par la page |
| `logiciel` | `""` | en présentation « catalogue » : le `logiciel_id` de la fiche où cette étape apparaît |

### `Commande`

| champ | défaut | rôle |
|---|---|---|
| `shell` | — | la commande **telle qu'un humain la taperait** (`sudo` visible, cf. §5) |
| `timeout` | `120` | secondes ; monter à `600` pour `apt upgrade` & co |
| `legende` | `""` | **une** ligne (pas de `\n`), « ce que fait cette commande », affichée en titre de la commande (onglet « Ce que l'appli va faire ») **et reprise dans le résumé « Exécuter va : … » de la barre d'action, collée en bas de l'écran** : l'écrire comme une phrase qui se comprend seule (sans commande, sans « voir ci-dessus ») |
| `decortique` | `()` | couples `(mot, explication)` propres à cette commande, en plus du dictionnaire partagé `parcours/decorticage.py` (mots expliqués au survol) |
| `lisible` | `""` | pour une commande-script (`sudo sh -c '…'`) : le même script réécrit ligne par ligne, commenté : c'est lui que la page montre d'emblée, la commande exacte (illisible, `'"'"'` compris) étant repliée dessous |
| `entree` | `""` | données envoyées sur l'**entrée standard** du programme : c'est là que passe un secret (mot de passe généré, requête SQL qui en contient un), jamais dans `shell`. Jetons substitués ; avec `sudo`, le moteur place le mot de passe sudo d'abord, sur sa propre ligne |

Une écriture de fichier se fait avec `commande_ecrire_fichier_sudo(chemin, contenu,
legende=…, ecraser=…, annotations=…)` : la page affiche alors le fichier **en
clair**, et `annotations` (couples `(fragment de ligne, explication)`) complète
les règles partagées `LIGNES` de `parcours/decorticage.py`.

Le décorticage lit une commande mot par mot : le premier mot (après `sudo` ou
`VAR=…`) est le programme, et ses options sont cherchées sous
`"<programme> <option>"` dans `MOTS`. Après `&&`, `||`, `|` ou `;`, un nouveau
programme commence ; après `docker exec <conteneur>`, aussi (le programme lancé
dans le conteneur, `psql -U`…). Un script entre apostrophes reste **un seul
mot**, que le décorticage n'ouvre pas : d'où `lisible` pour tout `sh -c`.

### `BlocAColler`

Pour une étape `type="manuelle"` où l'application doit fournir du contenu sans
l'écrire elle-même (ex. `compose.yaml` + `.env` à coller dans Dockge).

| champ | défaut | rôle |
|---|---|---|
| `titre` | — | nom du bloc (`compose.yaml`, `.env`, etc.) |
| `contenu` | — | texte complet affiché en monospace, avec bouton copier |
| `destination` | `""` | où coller ce bloc |
| `langage` | `""` | indication de format (`yaml`, `dotenv`) |
| `explication` | `""` | une phrase sur le rôle du bloc |

Exemple :

```python
Etape(
    etape_id="paperless_manuel",
    titre="Créer la stack Paperless dans Dockge",
    type="manuelle",
    check="test -f __STACKS_DIR__/paperless/compose.yaml",
    verification="test -f __STACKS_DIR__/paperless/compose.yaml",
    blocs=(
        BlocAColler(
            titre="compose.yaml",
            destination="Dockge > stack paperless > compose.yaml",
            langage="yaml",
            contenu=_COMPOSE_PAPERLESS,
            explication="Décrit les conteneurs, volumes et ports.",
        ),
        BlocAColler(
            titre=".env",
            destination="Dockge > stack paperless > fichier .env",
            langage="dotenv",
            contenu=_ENV_PAPERLESS,
            explication="Contient les secrets consommés par le compose.",
        ),
    ),
)
```

### Catalogue de logiciels (`Logiciel`)

Un parcours où chaque étape installe un logiciel indépendant se présente en catalogue :
`presentation="catalogue"`, une entrée `Logiciel` par logiciel, et `logiciel="…"` sur ses
étapes. Les `etape_id`, commandes et vérifications ne changent pas : l'état rangé sur les
serveurs reste valable. **Un parcours dont l'ordre compte reste en étapes.**

**Ajouter un logiciel** : son étape d'installation (`logiciel="monappli"`), ses étapes
annexes avec la même étiquette (elles deviennent « Avec Mon appli »), et sa fiche :

```python
Logiciel("monappli", "Mon appli",
         accroche="Une phrase, sur la carte.",
         rayon="Documents et écriture",
         remplace="Google Truc, Machin",
         besoins="Dockge en place",
         acces="Depuis votre PC, sur le port 1234")
```

| champ | rôle |
|---|---|
| `rayon` | nom libre. Un nom encore jamais vu crée son rayon tout seul, juste avant « Autres » ; vide → « Autres ». Casse, accents et espaces ne comptent pas. L'ordre d'affichage est `RAYONS`, dans `parcours/__init__.py` (facultatif). Un test refuse deux rayons presque identiques (faute de frappe) |
| `remplace`, `mots` | aussi lus par la recherche (« Spotify » trouve Navidrome) |
| `mention` | rappel court en bas de la carte |
| `etape` | étape d'installation, si elle ne s'appelle pas comme `logiciel_id` |
| `presentation` | étape de lecture fondue en tête de la fiche |
| `avec` | étapes communes à plusieurs logiciels, proposées après l'installation |
| `foulee` | l'étape annexe (`type="speciale"`) que la case « Le faire dans la foulée de l'installation » lance |
| `a_installer` | `False` : une fiche qui se lit, sans rien à installer |
| `parcours`, `temoin` | le logiciel a son propre parcours : lequel ouvrir, et quelle étape (`"parcours/etape"`) dit qu'il est installé |
| `guide` | `True` : pas un logiciel, mais des étapes à lire, en lien à côté du titre du rayon |

Un prérequis (`requiert`) apparaît de lui-même dans la fiche, sous « À faire avant ». Les
textes ne parlent jamais d'étape « suivante » ou « précédente » : une fiche s'ouvre seule.

### Parcours à voies (`Embranchement`, `Voie`)

Quand une même question a plusieurs bonnes réponses (ex. accéder à ses services :
VPN seul, Pangolin, ou NPM + VPN + Authelia), le parcours pose un **choix en tête**
et ne déroule ensuite que la voie choisie.

```python
from core.parcours import Embranchement, Voie

Parcours(
    ...,
    embranchement=Embranchement(
        question="**Pour qui ?** … (markdown : les questions qui aident à choisir)",
        voies=(
            Voie("vpn", "VPN seul", "Pour vous seul, sans nom de domaine.",
                 detection="docker ps --format '{{.Names}}' | grep -qx wg-easy"),
            Voie("pangolin", "Pangolin", "Tout-en-un, nom de domaine requis."),
        ),
        recommandee="vpn",
    ),
    etapes=(
        Etape(..., voie="vpn"),   # visible seulement si « vpn » est choisie
        Etape(...),               # sans `voie` : tronc commun, toujours visible
    ),
)
```

| élément | rôle |
|---|---|
| `Etape.voie` | `""` (défaut) = tronc commun ; sinon l'étape n'est affichée, vérifiée et exécutée que dans cette voie — ou ces voies : `"vpn,modulaire"` pour une étape partagée, écrite une seule fois |
| `Voie.detection` | commande **sans sudo** (lecture automatique) ; exit 0 = voie déjà installée, signalée dans la carte de choix |
| `Embranchement.recommandee` | voie mise en avant tant que rien n'est détecté |

Le choix est mémorisé **par serveur** (profil, clé `voies_parcours`) ; le bouton
« Changer de voie » rouvre le choix sans rien toucher au serveur. Si deux voies ne
peuvent pas cohabiter (ports 80/443…), c'est une **étape** de la voie qui s'en
occupe (avec confirmation), jamais le bouton. En lecture seule (`fiche:`), toutes
les voies sont montrées, chaque page portant le nom de sa voie. Exemple
exécutable : `parcours/demo.py` (étapes « Installer nano / vim »).

## 3. Le cycle d'une étape (ce que fait le moteur)

À la vérification (`Vérifier` / `Tout vérifier`) : `condition` → `check`.
À l'exécution (`Exécuter`) : `condition` → `check` (si déjà fait, on s'arrête) →
contrôle des `requiert` → `commandes` en séquence → `verification` → état final.

États possibles (jamais persistés — ils viennent des checks, d'où l'idempotence) :
`NON_VERIFIEE`, `NON_CONCERNEE`, `DEJA_FAIT`, `A_FAIRE`, `EN_COURS`, `REUSSIE`,
`ECHOUEE`, `PASSEE`, `COCHEE`.

## 4. Les trois types d'étape

- **`"commandes"`** (défaut) : `check` + `commandes` + `verification`. Le cas courant.
  **Piège** (revu le 25/08/2026, `parcours/acces_services.py` § Homepage) : si le
  compose écrit contient une valeur qu'il FAUT changer avant de fonctionner (un
  domaine placeholder, typiquement), n'enchaînez pas `docker compose up -d`
  dedans — ça démarre un service cassé, et le redéploiement manuel qui suit ne
  reprend pas toujours proprement le nouveau fichier. Arrêtez `commandes` à
  l'écriture du fichier, et dites dans `bilan` ce qu'il reste à faire à la main
  (éditer, puis déployer soi-même via Dockge ou `docker compose … up -d`).
- **`"manuelle"`** : aucune commande — une consigne à suivre hors de l'appli
  (brancher un écran, lancer un installateur), avec un bouton « C'est fait ».
  Mettre l'`explication` ; laisser `commandes` vide. Pour un geste manuel guidé
  où l'assistant fournit des fichiers à coller, remplir `blocs` avec des
  `BlocAColler`. Une étape manuelle peut aussi avoir un `check` : le bouton
  « Vérifier » teste alors le résultat après collage, sans rien écrire.
  Remplir `aide_echec` a un sens ici aussi : un bouton dédié « Ça n'a pas
  marché » (visible seulement si `aide_echec` est renseigné) appelle
  `marquer_echouee` — seul moyen pour une étape manuelle d'atteindre `ECHOUEE`,
  puisqu'elle ne passe jamais par `executer()` ni par une `verification`.
- **`"speciale"`** : la **page** exécute un callback nommé `action_id` (génération
  de clé SSH, etc.). Le fichier de parcours ne fournit **que** l'`action_id` ; le
  code du callback vit dans la page et doit y être enregistré. N'inventez pas un
  `action_id` sans que la brique prévoie le callback correspondant.
  Une étape spéciale qui écrit sur un serveur fournit un **aperçu** de ses
  commandes (`core/apercu_speciales.py`, testé) : il se lit dans « Ce que l'appli
  va faire ». Si elle a une `verification`, le moteur la joue quand l'action
  annonce sa réussite : l'étape ne réussit que si le serveur montre le résultat.

## 5. Règle du `sudo` (rédaction des commandes)

- Le compte SSH **n'est pas forcément root**. Écrivez `sudo` **explicitement** en
  tête de commande quand il faut des privilèges (hors Docker : `/etc`, systemd,
  ufw, périphériques bloc…). C'est honnête et pédagogique ; le moteur le réécrit
  en `sudo -S -p ''` et fournit le mot de passe par stdin — jamais en argument,
  jamais au journal. Sur un compte root, la commande reste inchangée.
- **Au plus UN `sudo` par commande** (règle **testée**). Besoin de plusieurs
  gestes privilégiés ? → `sudo sh -c '…'`, un seul `sudo`.
- Même traitement pour `check` / `condition` / `verification` (certains checks
  ont besoin de root, ex. `sudo sshd -T`).
- Un secret ne passe **jamais** en argument (voir la brique concernée pour stdin).

## 6. Jetons de substitution

Remplacés **avant affichage ET exécution**, dans tous les champs (commandes,
checks, condition, vérification, blocs à coller, et les textes pédagogiques).
Choisis en `__X__` pour ne jamais entrer en collision avec les templates Docker
`{{.Names}}`.

| jeton | valeur |
|---|---|
| `__USER__` | utilisateur de la connexion cible |
| `__HOST__` | hôte de la connexion cible (peut être une adresse distante : VPN, DDNS…) |
| `__PORT__` | port SSH de la connexion cible (celui saisi dans la méthode de connexion : `install_port` pour le primaire, `install_second_port` pour un second serveur). **À mettre dans toute commande `ssh` montrée à l'utilisateur** — sans lui elle viserait le port 22. |
| `__HOST_LAN__` | IP LAN réelle du serveur, détectée à la connexion (`core.ssh._detecter_ip_lan`). Retombe sur `__HOST__` si la détection échoue. **À utiliser pour toute adresse de service LAN-only** (ex. Glances en `network_mode: host`, ou tout port publié non passé derrière NPM) — `__HOST__` y donnerait une adresse fausse ou injoignable pour qui se connecte via VPN/DDNS. |
| `__STACKS_DIR__` | `stacks_dir` de la config |
| `__BACKUP_DIR__` | dossier où les sauvegardes partent vraiment : `backup_dir`, ou le point de montage du disque de sauvegarde externe. **Sur un disque externe, le point existe même disque débranché** : une étape qui ÉCRIT dedans vérifie d'abord `mountpoint -q __BACKUP_DIR__`, sinon elle remplirait le disque système. |
| `__ALEA__` | aléa hexadécimal de 16 car., **stable par étape** (mots de passe de BDD) |
| `__ALEA_2__` | second aléa de l'étape, **distinct** du premier : quand une recette demande deux secrets (mot de passe root et applicatif, mot de passe et jeton) |
| `__CLE_PC__` | « type corps-base64 » de la clé publique de CE PC (posée par la page) ; sans clé, une valeur qui ne correspond à aucune ligne. Sert au check « clé déjà posée » : ne jamais tester le commentaire `gestionnaire-serveur`, commun à toutes les clés de l'appli |
| `__POSTGRES_CONTAINER__` | conteneur PostgreSQL visé : réglage `postgres_container`, sinon `postgres-metier` (nom donné par le parcours PostgreSQL) |

(Parcours multi-serveurs uniquement : `__PRIMARY_HOST__`, `__PRIMARY_SSH_PORT__`,
`__REPLICA_HOST__`, `__REPLICA_USER__`, `__REPLICA_PASSWORD__`. `__PRIMARY_SSH_PORT__`
est le port SSH du primaire tel que configuré — utile au tunnel de réplication, qui
suit ainsi un SSH déplacé sur un autre port.)

**Jetons produits par une action `speciale`.** Un callback de page reçoit le
`engine` : `engine.definir_jeton("__X__", valeur)` mémorise une valeur calculée à
l'exécution (ex. le chemin de la clé privée que l'utilisateur vient de choisir),
réutilisable dans les étapes suivantes. Prévoir un **défaut lisible** dans
`_jetons()` : sans lui, une étape lue avant que l'action ne tourne afficherait le
jeton brut. Exemple en place : `__CLE_TUNNEL_CLIENT__` (parcours `postgresql`),
posé par l'action `installer_cle_tunnel`, consommé par l'étape d'essai du tunnel.

`__STACKS_DIR__` et `__BACKUP_DIR__` sont normalisés sans `/` final avant
substitution. Écrivez donc les chemins sous la forme
`__STACKS_DIR__/paperless/compose.yaml` : cela fonctionne que la config contienne
`/opt/stacks` ou `/opt/stacks/`, sans produire de `//`.

## 7. Liens cliquables

### Lexique (brique 35)

Dans **n'importe quel** champ markdown pédagogique (`explication`, `essentiel`,
`aller_plus_loin`, `aide_echec`, `bilan`, la `legende` d'une commande, ou la
`description` du parcours), un terme se lie ainsi :

```markdown
Le [pare-feu](lexique:pare-feu) bloque tout par défaut.
```

Cliquer ouvre le panneau **Lexique** (sous la liste des étapes) avec la définition.
Les définitions vivent dans [`parcours/lexique.py`](lexique.py) (`LEXIQUE`, un
`dict` : clé en minuscules sans accents = identifiant). Ajoutez-y le terme s'il
manque. Un test **anti-lien-mort** vérifie que tout lien `lexique:` d'un parcours
chargé pointe vers une clé existante — un lien mort **casse les tests**.

### Fiche compagnon (brique 42)

`[Publier un service avec NPM](fiche:usage_npm)` ouvre le parcours visé en
**lecture seule**, dans une fenêtre à côté : on lit l'explication sans perdre
sa place. Même test anti-lien-mort (l'id doit exister).

### Ouvrir une interface web (`tunnel:`)

Un parcours dit très souvent « ouvrez `http://__HOST_LAN__:5001` ». Cette
adresse n'existe **que sur le réseau local du serveur** : qui pilote sa machine
depuis ailleurs tombe sur une page qui ne répond pas. D'où le troisième lien,
qui ouvre la même interface par une redirection SSH temporaire :

```python
from core.parcours import bloc_ouvrir_a_distance, lien_tunnel

# Le paragraphe standard, à coller en fin de champ (à privilégier) :
explication=(
    "1. ouvrez **http://__HOST_LAN__:5001** ;\n"
    "2. créez le compte administrateur.\n\n"
    + bloc_ouvrir_a_distance("dockge", 5001, "Dockge")
),

# Ou le lien seul, dans une cellule de tableau :
lien_tunnel("dockge", 5001, "ouvrir ici")   # [ouvrir ici](tunnel:dockge/5001)
```

Le premier argument est le **nom du conteneur** (`container_name:` du compose) :
il nomme la redirection dans le Tableau de bord, d'où on peut la refermer. Il ne
route rien — côté serveur, le tunnel vise toujours `127.0.0.1:<port>`. La page
passe de préférence par la connexion **de l'application** (elle survit au
parcours), et par celle du parcours quand elle vise un autre serveur.

Préférez `bloc_ouvrir_a_distance` au lien nu : il est rédigé une seule fois
(`core/parcours.py`), et il donne aussi le geste manuel — Tableau de bord, clic
droit sur le conteneur — pour que le parcours apprenne le « comment ».

## 8. Mode `--fake` (obligatoire)

Le `--fake --smoke` construit la page avec ce parcours : **toute commande doit
avoir une réponse en simulation**, sinon le test de complétude échoue. Trois
sources de réponse, dans cet ordre :

1. **`FAKE_CHECKS`** — un `check`/`condition` renvoie exit 0 si son **marqueur**
   est posé, exit 1 sinon.
2. **`FAKE_ETAT`** — une commande d'**action** pose son marqueur quand elle réussit.
3. **`FIXTURES`** (dans [`core/fake_fixtures.py`](../core/fake_fixtures.py)) — pour
   toute autre commande : `(regex, réponse, code)`, où `réponse` est un texte
   littéral **ou** `"fichier:<nom>.txt"` pointant un fichier de `fixtures/`. La
   première regex qui matche gagne : placez une entrée spécifique **avant** les
   génériques. (Une commande sans correspondance renvoie exit 127.)

Le couple `FAKE_ETAT` / `FAKE_CHECKS` est le **« fake à état »** : au départ les
checks échouent (étapes oranges), on exécute une action → elle pose son marqueur →
le check réussit (étape verte). C'est ce qui rend la démo vivante et re-vérifiable.

Exemple minimal (tiré de [`demo.py`](demo.py)) : l'étape a
`check="command -v htop"` et `Commande("sudo apt-get install -y htop")`.

```python
FAKE_ETAT   = [(r"apt-get install -y htop", "htop_installe")]
FAKE_CHECKS = [(r"command -v htop",         "htop_installe")]
```

Au départ `command -v htop` → exit 1 (marqueur absent, étape orange). Après
l'action, le marqueur est posé → `command -v htop` → exit 0 (étape verte).

**Piège** : une fixture qui dérive de la réalité est pire que pas de fixture (elle
fait passer au vert ce qui échouera sur le vrai serveur). En cas de doute, une
sortie courte et sûre plutôt que longue et inventée.

## 9. Garde-fous testés sur TOUS les parcours

Ces tests s'appliquent automatiquement à votre nouveau parcours. Anticipez-les :

- au plus un `sudo` par commande ;
- aucune commande interdite dans `commandes`/`check`/`condition`/`verification`
  **ni** dans les textes pédagogiques : `docker system prune`, `docker volume
  prune`, `rm -r`, `mkfs`, `dd`… ;
- chaque commande a une réponse en `--fake` (complétude) ;
- une `legende` tient sur une seule ligne, et chaque commande en a une ;
- tout `sh -c` a sa version `lisible` (ou passe par
  `commande_ecrire_fichier_sudo`) ;
- tout fichier de réglages écrit en clair a au moins une ligne expliquée au
  survol (`LIGNES` ou `annotations` ; `.py` et `.html` exclus) ;
- tout lien `lexique:` pointe vers une définition existante ;
- tout lien `fiche:` pointe vers un parcours chargé ;
- tout lien `tunnel:` est bien formé et vise un `container_name:` déclaré.

## 10. Squelette minimal

```python
"""parcours/mon_parcours.py — <une phrase sur le but>."""
from __future__ import annotations

from core.parcours import Commande, Etape, Parcours


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="mon_parcours",
        titre="Mon parcours",
        description="### Titre\n\nCe que ce parcours accomplit.",
        etapes=(
            Etape(
                etape_id="exemple",
                titre="Installer quelque chose",
                section="Outils de base",
                essentiel="En une phrase, ce qu'on fait et pourquoi.",
                explication="**Pourquoi ?**\n\nLe détail, en markdown.",
                aller_plus_loin="Pour les curieux : alternatives, contexte.",
                aide_echec="Si ça échoue : causes fréquentes, comment vérifier.",
                bilan="Ce qui est en place maintenant.",
                check="command -v truc",
                commandes=(
                    Commande("sudo apt-get install -y truc", timeout=300,
                             legende="Installe truc"),
                ),
                verification="command -v truc",
            ),
        ),
    )


FAKE_ETAT   = [(r"apt-get install -y truc", "truc_installe")]
FAKE_CHECKS = [(r"command -v truc",         "truc_installe")]
```

## 11. Checklist avant de conclure

- [ ] `<id>` ajouté à `PARCOURS_IDS` dans `parcours/__init__.py`.
- [ ] Chaque commande a une réponse `--fake` (FAKE_CHECKS / FAKE_ETAT / FIXTURES).
- [ ] Au plus un `sudo` par commande ; aucune commande interdite.
- [ ] Onglet « Ce que l'appli va faire » relu : légende partout, `lisible` pour
      chaque script, mots inconnus ajoutés à `MOTS` ou à `decortique`.
- [ ] Liens `lexique:` → tous définis dans `parcours/lexique.py`.
- [ ] Adresse `http://__HOST_LAN__:port` proposée à l'utilisateur → doublée d'un
      `bloc_ouvrir_a_distance(...)` (§7).
- [ ] `python -m pytest` **vert (code 0)** et `python main.py --fake --smoke` **code 0**.
- [ ] Ligne de la brique passée à « ✅ faite » dans `PLAN.md`.
