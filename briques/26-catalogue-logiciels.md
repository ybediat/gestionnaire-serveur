# Brique 26 — Parcours « Catalogue de logiciels » (tout optionnel)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du moteur de parcours (**12**), suit le parcours **14** (Docker + applis) et complète
> la brique **21** (Postgres), qui renvoie explicitement vers de « vrais outils » d'administration
> sans les installer. La brique **25** (fiches d'usage) est conseillée : plusieurs entrées du
> catalogue méritent leur fiche.
>
> Besoin : le parcours 14 installe une pile fixe (Dockge, Uptime Kuma, NPM, Nextcloud, listmonk).
> Tout le reste — un outil d'administration Postgres, un gestionnaire de fichiers, un tableau de
> bord — demande de repartir chercher un `compose.yaml` sur Internet et de le comprendre. Le
> catalogue rassemble **quelques logiciels courants**, chacun **entièrement optionnel**.

## Décisions de conception

1. **Un parcours, une étape par logiciel, toutes optionnelles.** Aucun logiciel n'est requis,
   aucun n'a de prérequis entre eux (seulement `requiert=("dockge",)` quand la stack doit
   apparaître dans Dockge). On peut n'en installer qu'un, ou aucun — le parcours reste vert.
   C'est ce qui différencie ce parcours du 14 : là-bas il y a un chemin, ici il y a un menu.
2. **Aucun mécanisme nouveau.** Chaque entrée est une étape `commandes` classique : `check`
   d'idempotence sur le `compose.yaml`, `mkdir`, heredoc du compose, `up -d`, `ufw allow`.
   Exactement le patron de la 14 — le relire et le reproduire, ne pas inventer.
3. **Le catalogue est une donnée, pas un moteur.** Un fichier
   `parcours/catalogue.py`, contribuable. Ajouter un logiciel = ajouter une `Etape`. Pas de
   téléchargement de définitions depuis Internet, pas de dépôt distant : ce serait exécuter du
   contenu tiers sur le serveur de l'utilisateur (voir Hors périmètre).
4. **Chaque étape explique le choix**, pas seulement la commande : à quoi sert ce logiciel, ce
   qu'il remplace, ce qu'il coûte en ressources, et **pourquoi on pourrait ne pas l'installer**.
   Un catalogue qui ne dit que du bien de tout n'aide personne à choisir.
5. **Tags et versions vérifiés à la réalisation.** Comme la 14 le note déjà : les tags d'images
   sont à confirmer au moment d'écrire le fichier, pas recopiés d'une spec datée.

## Le catalogue (`parcours/catalogue.py`)

Toutes les étapes sont `optionnelle=True`. Ports proposés à titre indicatif, à ne pas faire
entrer en collision avec ceux de la 14 (5001 Dockge, 3001 Kuma, 81 NPM, 8080 Nextcloud,
9000 listmonk).

### Administration de bases de données — le trou laissé par la brique 21

| id | Logiciel | Contenu de l'étape |
|---|---|---|
| `pgadmin` | **pgAdmin 4** | Interface web complète pour Postgres (port 5050). Explique **la suite directe de la page Postgres de l'appli** : là où l'appli offre des boutons expliqués, pgAdmin offre l'outil complet (éditeur SQL, plans d'exécution, gestion fine des droits). Contrepartie honnête : lourd, une interface dense, et **il faut le protéger** (mot de passe fort + accès restreint : c'est une porte directe sur toutes les bases). Le compose fixe `PGADMIN_DEFAULT_EMAIL` / `PGADMIN_DEFAULT_PASSWORD=__ALEA__`. Fiche associée conseillée : connecter un serveur Postgres en passant par le **nom du conteneur**, pas `localhost`. |
| `adminer` | **Adminer** | L'alternative légère : **un seul fichier PHP**, un conteneur minuscule (port 8081), multi-SGBD. Explique le compromis : bien moins de fonctions que pgAdmin, mais démarre en deux secondes et ne consomme rien. Recommandé par défaut pour un serveur domestique. |
| `pgstats` | **`pg_stat_statements`** | Pas un conteneur : une **extension** à activer dans un cluster existant (`shared_preload_libraries`, redémarrage du conteneur, `CREATE EXTENSION`). Explique ce qu'elle apporte (les requêtes les plus coûteuses, agrégées) et pourquoi c'est le premier réflexe avant d'accuser le matériel. Étape `sensible` : elle redémarre un conteneur de base de données. |

**Note pour DBeaver** : c'est un client **de bureau**, il ne s'installe pas sur le serveur.
Le catalogue ne l'installe donc pas ; il le **mentionne** dans l'explication de `pgadmin`
(« si vous préférez un client sur votre PC plutôt qu'une interface web… ») avec le lien.
Ne pas créer d'étape pour un logiciel que ce parcours ne peut pas installer.

### Utilitaires serveur courants

| id | Logiciel | Contenu de l'étape |
|---|---|---|
| `glances` | **Glances** (web) | Supervision temps réel (CPU, RAM, disque, conteneurs) sur le port 61208. Explique la différence avec la page **Santé** de l'appli (instantané à la demande) et avec Uptime Kuma (disponibilité vue de l'extérieur) : trois outils, trois questions différentes. |
| `filebrowser` | **File Browser** | Explorateur de fichiers web (port 8082) pour déposer/récupérer sans SSH. Mise en garde nette : il donne accès aux fichiers du serveur — **ne jamais l'exposer sur Internet sans authentification forte**, et limiter le dossier monté. |
| `vaultwarden` | **Vaultwarden** | Gestionnaire de mots de passe auto-hébergé (port 8083). Explique la **responsabilité** que cela crée : si ce serveur meurt sans sauvegarde, ce sont tous les mots de passe qui disparaissent → renvoi explicite vers les briques Sauvegardes **et** Restauration. Étape à ne proposer qu'avec cet avertissement. |
| ~~`wireguard`~~ | **WireGuard** | **Retiré du catalogue** : le sujet a sa propre brique (**27 — Parcours VPN d'accès distant**). Garder ici une ligne de renvoi vers ce parcours, pour qu'un logiciel ne soit pas installable par deux chemins divergents (test croisé prévu par la 27). |
| `ddns` | **Client DNS dynamique** (`ddclient` ou équivalent) | Pour une IP résidentielle qui change. Complète la fiche `usage_box`. Configuration dépendante du fournisseur : l'étape installe et explique **où** mettre ses identifiants, sans les demander (aucun secret ne transite par l'appli). |

Sélection volontairement **courte**. Un catalogue de trente entrées serait un annuaire, pas un
guide : chaque entrée doit valoir sa place. Mieux vaut cinq logiciels bien expliqués que vingt
recopiés.

## Ce que le parcours ne fait pas

- **Aucune désinstallation.** Retirer une stack, c'est supprimer des données ; le projet ne
  supprime pas. L'explication indique le geste manuel (`docker compose down` depuis Dockge, puis
  suppression du dossier **par l'utilisateur**, en connaissance de cause).
- **Aucun secret demandé.** Les mots de passe générés le sont par `__ALEA__` (mécanisme de la
  12) et affichés une fois dans l'étape ; les identifiants tiers (DDNS) se saisissent dans
  l'interface du logiciel, jamais dans l'appli.
- **Aucune exposition automatique.** Les `ufw allow` ouvrent l'accès **au réseau local**
  seulement ; publier sur Internet est un geste séparé, expliqué par la fiche NPM (brique 25).
  Le dire dans chaque étape concernée.

## Intégration

- `PARCOURS_IDS` += `"catalogue"`. `categorie = "installation"` (brique 25) — c'est bien de
  l'installation, même optionnelle.
- Après installation, les stacks apparaissent **automatiquement** dans le Tableau de bord, les
  Logs et les Mises à jour : rien à déclarer. Le dire dans l'étape de bilan, c'est un des
  arguments du projet (une appli installée demain est gérable sans reprogrammer).
- Les logiciels avec base Postgres (pgAdmin n'en a pas ; d'autres pourraient) rappellent
  d'ajouter une **source de sauvegarde** (brique 17).

## Fixtures (mode `--fake`)

Réutiliser au maximum l'existant (`compose_up_generique.txt`, `ufw_allow_port.txt`,
`docker_ps.txt`). Ajouter une fixture par sortie vraiment spécifique seulement — un catalogue
ne doit pas faire doubler le dossier `fixtures/`. `FAKE_ETAT` / `FAKE_CHECKS` par entrée, pour
que chaque étape passe d'orange à vert indépendamment (c'est précisément ce qu'il faut démontrer
sur un parcours à la carte).

## Tests — `tests/test_catalogue.py` (tests de **données**, sans Qt)

- Le parcours se charge ; ids uniques ; **toutes** les étapes `optionnelle=True` (c'est la
  promesse de la brique — un test l'empêche de dériver).
- Chaque étape a un `check` (idempotence) et une `verification`.
- Chaque `explication` fait plus de 300 caractères et contient une mention du **coût** ou de la
  **contrepartie** : le test garantit qu'aucune entrée ne se contente de vanter le logiciel.
- Aucun port en collision avec ceux de la 14 ni entre entrées (test de croisement).
- Au plus un `sudo` par commande ; aucune commande interdite ; **aucun `down -v`**, aucun `rm`.
- Aucun mot de passe en dur : les compose utilisent `__ALEA__`.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- En `--fake` : le parcours « Catalogue » apparaît ; installer **une seule** entrée laisse les
  autres à « à faire » sans jamais bloquer ni marquer le parcours en échec ; « Tout vérifier »
  fait un audit correct de ce qui est présent.
- Chaque explication répond à trois questions : à quoi ça sert, ce que ça remplace, pourquoi on
  pourrait s'en passer.
- Aucun logiciel du catalogue n'est exposé sur Internet à l'issue de son installation.

## Hors périmètre

- Catalogue **téléchargé** depuis un dépôt distant (ce serait exécuter des définitions tierces
  sur le serveur de l'utilisateur — refus de principe).
- Interface de recherche/filtrage du catalogue : la liste est courte, la liste suffit.
- Désinstallation, migration, mise à jour spécifique (la page Mises à jour couvre déjà).
- Clients de bureau (DBeaver…) : mentionnés, jamais installés.
