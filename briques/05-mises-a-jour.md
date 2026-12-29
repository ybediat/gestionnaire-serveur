# Brique 05 — Mises à jour des stacks

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> S'appuie sur le socle (00) et `core/docker_api` (01). Besoin utilisateur : Dockge ne peut pas
> se mettre à jour lui-même, et NPM se met mal à jour à travers NPM. Notre appli passe par SSH,
> indépendamment des deux → elle peut tout mettre à jour, y compris eux.

> **Révision du 29/12/2026 : trois onglets.** La page n'empile plus ses cadres : un
> sélecteur en haut ouvre trois onglets, **Système** (paquets Ubuntu, brique 22) en premier,
> puis **Applications** (ce qui est décrit ici) et **Micrologiciels** (brique 43). Chaque
> onglet commence par un bandeau d'état (`ui.helpers.BandeauEtat`) ; le sélecteur affiche
> le nombre de mises à jour en attente ; la console n'apparaît qu'à la première sortie.
> `set_params(cadre=…)` accepte `systeme`, `docker` et `firmware`. Les commandes ne changent pas.

> **Révision du 29/12/2026 (bis) : une carte par application.** Le tableau de l'onglet
> Applications est remplacé par des cartes (avatar, images, état, pastille de mise à jour),
> chacune avec son bouton « Mettre à jour ». Une application à plusieurs services se déplie :
> une ligne par logiciel (rôle, image, état, bouton pour lui seul), « Tout mettre à jour » sur la carte.
> Les applications à mettre à jour sont en tête. Les commandes ne changent pas.

> **Révision du 30/12/2026 : changer la version d'une image épinglée.** « Mettre à jour »
> retéléchargeait la même étiquette : sans effet sur `vaultwarden/server:1.37.1` quand la sonde
> annonce 1.37.2. Le bouton du logiciel devient « Passer en 1.37.2… » (`core/version_epinglee.py`) :
> l'étiquette garde la forme de l'actuelle (`v`, longueur, variante), elle est cherchée dans le
> compose (ou dans le `.env` si l'image est `…:${VAR}`), son existence est vérifiée sur le
> registre, puis la confirmation montre la ligne changée ; l'écriture reprend le script de
> l'éditeur (brique 70 : empreinte, copie `.bak-…`, `docker compose config`), puis pull/up du
> des seuls services dont la ligne `image:` change (jamais toute l'appli). Si pull/up échoue,
> la page le dit et propose de remettre l'ancien fichier. Aussi pour une étiquette « majeure
> seule » quand la sonde du majeur suivant a trouvé mieux (`dockge:1` → `2`). **Jamais pour une
> base de données qui change de version majeure** (nom d'image, nom du service, mots du
> dépôt ou volume de données : `core.version_epinglee.ressemble_a_une_base`). Un seul fichier
> est réécrit ; une variable qui sert ailleurs est refusée. Chaque carte a aussi « Modifier le
> compose… », qui ouvre l'éditeur : l'édition des fichiers compose n'est plus hors périmètre.

## Objectif

Mettre à jour une stack Dockge (pull des images + recréation) en un clic avec sortie en direct,
et signaler quelles images ont une mise à jour disponible.

## À livrer

**`modules/updates.py`** — `get_page()` → PageDef("updates", "Mises à jour", 50, …)
et la logique non-Qt dans `core/updates.py` (testable).

1. **Inventaire des stacks** (`core/updates.py`) :
   - Depuis les conteneurs : `parse_docker_ps` → regrouper par `stack`, garder
     `compose_file`/`compose_dir` des labels.
   - Plus les stacks arrêtées : `find <stacks_dir> -maxdepth 2 ( -name 'compose.yaml' -o -name 'compose.yml' -o -name 'docker-compose.yml' -o -name 'docker-compose.yaml' )`
     (syntaxe échappée pour le shell) → fusion par nom de dossier.
   ```python
   @dataclass
   class StackInfo: name: str; compose_file: str; compose_dir: str
       services: list[str]; images: list[str]; running: bool
   def merge_stacks(containers: list[ContainerInfo], find_output: str, stacks_dir: str) -> list[StackInfo]
   ```
2. **Tableau des stacks** : nom, services, images, état, colonne « MAJ ? » (badge orange
   `accent` si au moins une image a une mise à jour connue, « ? » si non vérifié).
   Une stack sans conteneur est enrichie avec `docker compose config --format json` afin que
   ses services et images restent visibles. Un rappel indique que Dockge est l'interface la
   plus simple pour les mises à jour courantes ; un bouton l'ouvre par tunnel SSH lorsque son
   port publié est détecté.
3. **Mettre à jour une stack** :
   - Confirmation (danger) montrant les deux commandes ; cas particuliers dans le texte :
     stack de **postgres** → rappeler que les services qui l'utilisent seront coupés pendant
     la recréation ; stack **npm**/**dockge** → rappeler que l'appli ne dépend pas d'eux,
     l'opération est sûre d'ici.
   - Exécution streamée dans une `StreamConsole` :
     `docker compose --project-name <projet> -f <file> --project-directory <dir> pull --ignore-buildable 2>&1 && docker compose --project-name <projet> -f <file> --project-directory <dir> up -d --wait --wait-timeout 120 2>&1`
     Le nom du projet vient du label Compose : il doit être conservé même s'il diffère du
     dossier, sans quoi Compose créerait une seconde stack. Plusieurs fichiers déclarés dans
     `project.config_files` produisent plusieurs options `-f`.
   - Fin : code retour, puis rafraîchir l'inventaire. Variante « ne mettre à jour qu'un
     service » via menu contextuel (`pull <svc>` / `up -d --no-deps <svc>`).
4. **Détection des mises à jour disponibles** (best effort, `core/updates.py`) :
   - Bouton « Vérifier les mises à jour » → pour chaque image unique (avec tag, pas de digest
     épinglé) : local `docker inspect --format '{{join .RepoDigests ";"}}' <image>` ;
     distant `docker buildx imagetools inspect --format '{{.Manifest.Digest}}' <image>`.
     Comparer : digest distant présent dans les RepoDigests → à jour.
   - **Corrigé le 27/07/2026** — la version initiale lisait le digest distant dans
     `docker manifest inspect --verbose` (`Descriptor.digest` du premier objet). Sur une image
     multi-architecture, c'est le digest du manifeste **d'une plateforme**, alors que
     `RepoDigests` porte celui de l'**index** : jamais égaux, donc « MAJ dispo » annoncée pour
     toutes les images multi-arch (soit presque toutes). Constaté sur le vrai serveur.
     `imagetools inspect` rend le digest d'index — même nature, comparable. Ne pas revenir en
     arrière : `tests/test_updates.py` fige le fait qui rendait l'ancien calcul faux.
   - En arrière-plan, **4 appels registre au plus en même temps** (`_MAX_CONCURRENT_CHECKS`,
     sous les 5 canaux SSH de `core/ssh.py`) ; les lectures locales (`docker image inspect`
     de toutes les images, `docker inspect` des conteneurs) sont **groupées en une commande**
     chacune. Résultats en cache mémoire (`{image: "a_jour"|"maj_dispo"|"inconnu"}`) +
     horodatage de dernière vérification affiché.
     Toute erreur (registre privé, réseau, format) → « inconnu », jamais bloquant et **jamais
     « maj_dispo »** : dans le doute on n'accuse pas.
   - **Images épinglées** (tag exact `v6.2.0`, `1.37.1-alpine`, `v3.8` ; ajouté le 19/12/2026) :
     comparées au tag `:latest` (`:latest-<variante>` pour un suffixe alphabétique) de la même
     image, `image_tag_latest_cible`. Digest identique → « épinglé · dernière version ». Digest
     différent → **ce n'est pas une preuve** (image republiée, `latest` sur une autre branche) :
     le numéro de version de `:latest` est lu, puis `verdict_version_epinglee` décide
     (plus récent même majeure / correctif sur un tag de série / nouvelle majeure, en
     information seulement / même version republiée / `latest` plus ancien / illisible → on ne
     conclut pas). Un tag qui n'est pas un numéro (`java25`, `alpine`) reste « à vérifier
     soi-même » : rien ne peut le surveiller. Une comparaison qui n'a pas pu se faire dit
     pourquoi (`raison_echec_latest`) : pas de tag `latest` publié (à vérifier soi-même),
     quota Docker Hub atteint, registre injoignable, ou image absente du serveur ; « pas
     encore vérifié » ne s'affiche qu'avant la première vérification.
   - **Lecture du numéro** : petit script `python3` lancé sur le serveur
     (`build_latest_version_cmd`, sans `python3` → pas de numéro, géré). Docker Hub compte
     chaque GET de manifeste comme un téléchargement (100 par 6 h en anonyme) : le script
     interroge d'abord l'**API des étiquettes de Docker Hub** (gratuite, étiquette versionnée qui
     porte le digest de `latest`), les manifestes et le label OCI ne servent qu'en repli et aux
     autres registres. Le numéro est gardé **par digest pour la session**
     (`_version_par_digest`), échec compris. Le `realm` d'authentification doit être en
     `https://`.
   - Un tag local à jour ne suffit pas : l'image ID réellement utilisée par chaque conteneur
     est comparée à l'image ID du tag. Si l'image est déjà téléchargée mais que le conteneur
     n'a pas été recréé, le badge dit « image prête · recréation requise ». Le cache est donc
     indexé par `(stack, image)`, invalidé avant une mise à jour et publié atomiquement à la
     fin d'une campagne. Des numéros de génération font ignorer les anciens callbacks.
   - **Plugin `buildx` absent** : sondé par `docker buildx version` **au début de chaque
     campagne** (une commande, instantanée — plutôt qu'un cache de session, faux dès qu'on
     installe le plugin depuis un autre terminal). Absent → la campagne ne part pas du tout
     (elle rendrait N fois « ? » sans dire pourquoi) ; un bandeau l'explique et propose
     `sudo apt-get install -y <paquet>` derrière `confirm_action` + `preparer_sudo`, streamé
     dans la console, puis relance la vérification. Le paquet n'est pas deviné : `apt-cache
     policy docker-buildx-plugin docker-buildx` (sans sudo, `LC_ALL=C`) dit lequel est
     installable — celui du dépôt Docker d'abord, le paquet Ubuntu en repli, et si aucun
     n'est disponible on le dit au lieu d'afficher un bouton qui échouerait. Le nom de paquet
     retenu doit appartenir à `PAQUETS_BUILDX`, sinon `ValueError` : il vient d'une sortie
     serveur et n'entre pas librement dans une commande sudo.
   - L'**Audit** (brique 32) fait la même sonde mais **ne propose rien** : c'est une campagne
     de lecture. Plugin absent → `maj_disponibles = None` (« on ne prétend pas savoir »), et
     surtout pas 0, qui se lirait « tout est à jour ».
   ```python
   def parse_index_digest(sortie: str) -> str | None
   def compare_digests(repo_digests: str, remote_digest: str) -> str  # "a_jour"|"maj_dispo"|"inconnu"
   def paquet_buildx(sortie_policy: str) -> str | None     # None = rien d'installable
   def build_install_buildx_cmd(paquet: str) -> str        # ValueError hors PAQUETS_BUILDX
   ```
5. **Après une mise à jour réussie** : compter les images orphelines
   (`docker image ls -f dangling=true --format '{{.ID}} {{.Size}}'`) ; s'il y en a, proposer
   `docker image prune -f` (confirmation listant IDs et tailles). C'est le seul prune de cette
   brique.

## Fixtures à ajouter

Sorties `docker compose … pull` et `up -d` réalistes (progression de pull multi-lignes),
`find` des stacks (inclure une stack arrêtée absente du ps), `docker inspect --format` digests,
deux `imagetools inspect` (un digest identique au local, un différent), une sortie
`manifest inspect --verbose` multi-arch réaliste — non consommée par l'appli, seulement par le
test de régression ci-dessous —, `docker buildx version` (présent, donc la simulation déroule
la campagne normale), `apt-cache policy` des deux paquets buildx, `apt-get install` du plugin,
`image ls dangling` (2 images), `docker image prune -f`.

## Tests

`tests/test_updates.py` : `merge_stacks` (fusion running + arrêtées, priorité aux labels),
lecture du digest d'index, `compare_digests` (3 cas), régression « digest par plateforme ≠
digest d'index », choix du paquet buildx (préférence, repli, aucun candidat) et refus d'un nom
de paquet inattendu, chaîne complète jouée sur `FakeSshService` (chaque commande a sa fixture),
construction des commandes compose (chemins avec espaces quotés, nom de projet et fichiers
multiples), configuration d'une stack arrêtée et détection d'un conteneur non recréé.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel : le tableau liste les stacks (dont l'arrêtée) ; « Mettre à jour » sur dockge
  confirme puis déroule pull+up dans la console ; « Vérifier les mises à jour » pose un badge
  MAJ sur l'image obsolète du fixture ; la proposition de prune liste les orphelines.
- Commit « Brique 05 : mises à jour ».

## Hors périmètre

Mise à jour de l'appli elle-même, rollback automatique, notifications. `docker system prune` et `volume prune` restent interdits.
