# Brique 53 — Couverture des sauvegardes

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend des briques **17** (registre `backup_sources.json`), **32** (Audit, moteur de règles),
> **37** (page Sauvegardes unifiée), **47** (déclaration à l'installation — les recettes
> `SPEC_BACKUP_*` de `docker_apps.py`/`catalogue.py`/`postgresql.py` et
> `modules.installation._action_declarer_backup`), **48** (MariaDB, dont dépend la recette
> Nextcloud).
>
> Besoin — discussion avec Yannis (25/08/2026) : la brique 17 est bonne pédagogiquement (on
> configure soi-même ses sources), mais l'esprit du logiciel est de rendre l'auto-hébergement
> ACCESSIBLE — parfois ça veut dire prendre la main et rassurer : « t'inquiète, je vérifie que
> tout est couvert ». Décision retenue : un scan qui compare ce qui est **installé** (conteneurs
> présents, pour les applis dont le catalogue connaît déjà une recette de sauvegarde) à ce qui
> est **déclaré** (`backup_sources.json`), et pour chaque manque, propose soit de configurer à la
> main (page existante), soit une déclaration automatique — la MÊME recette que celle jouée à
> l'installation, jamais une supposition.

## Extension du 25/08/2026 — au-delà des recettes de la brique 47

Discussion de suivi avec Yannis, le jour même : le périmètre initial (les 8 recettes déjà
déclarées à l'installation par la brique 47) ne couvrait que ce qui était « le plus facile
vu que l'auto-déclaration était prête » — pas l'intention réelle, qui est de couvrir tout ce
qu'un parcours peut installer. Décisions prises :

- **`bases_de_donnees.py`, `arr_stack.py`, `acces_services.py` gagnent des recettes
  `SPEC_BACKUP_*`, SANS étape satellite `type="speciale"`** : ces applications ne peuvent pas
  (ou ne doivent pas) être déclarées à l'installation — déploiement manuel (Authelia, Homepage
  qui s'arrête à l'écriture du compose), donc aucun moment fiable où accrocher une déclaration
  automatique. La recette existe uniquement pour que CET onglet sache la proposer une fois que
  le conteneur tourne vraiment. Aucun de ces trois fichiers ne gagne de logique de déploiement
  nouvelle — seulement une constante.
- **Redis/MongoDB/InfluxDB (`bases_de_donnees.py`) restent HORS registre pour l'instant** : ce
  projet n'a pas d'équivalent `BaseXxxSpec` pour eux (pas d'outil de dump propre câblé), et une
  simple copie de leur dossier de données serait une sauvegarde de mauvaise qualité (cohérence
  en écriture concurrente non garantie). Décision de Yannis : « un truc pas propre c'est pire
  que pas de truc du tout » — on attend un vrai système de dump pour ces moteurs avant de les
  ajouter. Seul `mariadb-bdd` entre (il a déjà `BaseMariaSpec`).
- **`acces_services.py` (Homepage, Authelia) avait un blocage réel** : ses deux composes
  n'avaient pas de `container_name:` fixe — Docker leur aurait donné un nom dépendant du dossier
  de la stack, imprévisible par le détecteur. Corrigé en fixant `container_name: homepage` /
  `container_name: authelia` dans les composes (aucun autre changement de comportement).
- **`arr_stack.py` (Prowlarr/qBittorrent/Sonarr/Radarr) : couverture partielle assumée et
  signalée.** La recette ne couvre que `/config` de chaque appli, jamais le dossier partagé
  `mediatheque` (téléchargements) — potentiellement énorme, pas forcément une donnée à protéger
  comme une config, et déjà signalé par le bilan de l'étape `relier` du parcours lui-même.
  L'onglet Couverture répète ce même avertissement sous la carte de chacune des quatre applis
  (`couverture_sauvegarde.note_pour`), pour qu'une « déclaration automatique » ne laisse jamais
  croire que la médiathèque est couverte aussi.

`specs_connues()` porte donc 15 recettes au lieu de 8 : les 8 d'origine (brique 47, aussi jouées
à l'installation) + 7 de cette extension (jamais jouées à l'installation, seulement proposées
ici).

## Correctif du même jour — commande de scan illisible dans la console d'Audit

Signalé par Yannis : la page Audit affiche TOUJOURS, pour chaque règle, la commande et sa sortie
brute (transparence, `modules/audit.py::_remplir_volet`) — mais la commande initiale
(`docker ps -a --no-trunc --format '{{json .}}'`, choisie pour réutiliser `core.docker_api.
parse_docker_ps` et la fixture générique) renvoie, pour un conteneur `linuxserver.io` typique,
une seule ligne JSON de plus de mille caractères (labels OCI complets). La troncature existante
de la page (`_sortie_courte`, 15 LIGNES) ne voit rien passer puisque le problème est la longueur
de la ligne, pas leur nombre — plusieurs pages de JSON brut dans la console.

Corrigé en changeant `CMD_DOCKER_PS` pour `docker ps -a --format '{{.Names}}'` (un nom par
ligne, rien d'autre) : `noms_conteneurs_actifs` n'a jamais eu besoin de plus qu'un nom, donc la
simplification n'est pas qu'un pansement d'affichage — elle retire aussi la dépendance à
`core.docker_api.parse_docker_ps`. Nouvelle fixture dédiée (`fixtures/docker_ps_noms.txt`, ancrée
sur `-a --format` pour ne jamais capter la variante SANS `-a` des checks de parcours) : la
fixture générique `docker_ps.txt` (JSON) n'aurait plus été le bon format pour ce nouveau
format de commande.

## Deuxième extension du même jour — couvrir tout ce qui s'installe, sauf limite technique

Retour de Yannis après avoir testé sur son vrai serveur : deux malentendus corrigés.

**1. Le périmètre restreint (§ ci-dessous) était mal compris.** L'intention n'a jamais été
« seules 8 applis méritent une recette » — c'était juste le sous-ensemble le plus facile à
livrer d'abord (l'auto-déclaration existait déjà pour lui). La vraie règle, dite explicitement
par Yannis : **toute application installable par un parcours de l'appli doit avoir une
recette, sauf raison TECHNIQUE précise.** Neuf nouvelles recettes dans `catalogue.py` (pgAdmin,
Radicale, WordPress, Vaultwarden, Jellyfin, Navidrome, Stirling PDF, Trilium, Paperless) et trois
dans `heberger_proches.py` (Mumble, GoToSocial, Minecraft — leurs composes avaient déjà
`container_name:`, rien à corriger). Exceptions documentées À CÔTÉ de leur définition, jamais
silencieuses : Adminer/OmniTools (aucun volume, rien à perdre), Redis/MongoDB/InfluxDB
(`bases_de_donnees.py`, pas d'outil de dump propre — inchangé depuis la première extension), la
base dédiée de Paperless (rôle Postgres `paperless`, non standard — `BaseSpec` ne généralise
qu'aux comptes du cluster partagé `postgres-metier`, contrairement à `BaseMariaSpec` qui accepte
déjà n'importe quel rôle). Couverture **partielle mais signalée** pour Jellyfin (config seule,
pas les médias), Navidrome (pas la bibliothèque musicale, en lecture seule) et Paperless (fichiers
oui, base non) — même patron que `NOTE_MEDIATHEQUE` de la première extension.
`couverture_sauvegarde.specs_connues()` passe de 15 à 27.

**2. Le nom de conteneur d'une recette n'est qu'une convention.** Sur le vrai serveur de Yannis,
la quasi-totalité des applis catalogue tournent avec le nommage PAR DÉFAUT de Compose V2
(`<projet>-<service>-<n>`, ex. `vaultwarden-vaultwarden-1`) plutôt que le `container_name:` fixé
dans la recette actuelle du code — déployées avant son ajout, très probablement. Sans repli, le
scanner ne détectait presque rien de réel (seuls Dockge/Uptime Kuma/NPM correspondaient). Ajout de
`_conteneur_reel`/`_installee`/`resoudre` : un nom actif satisfait une recette s'il est identique
OU s'il correspond à `.+-<nom_requis>-\d+` (le nom requis comme segment juste avant l'indice
Compose). **Point important** : `calculer_couverture` retourne désormais des specs RÉSOLUES — le
nom de conteneur remplacé par le nom RÉELLEMENT détecté — pour que « Déclarer automatiquement »
enregistre une source qui pointe vers un conteneur qui existe vraiment, pas vers le nom de
convention (sans ça, la source déclarée n'aurait jamais rien trouvé).

## Périmètre (mis à jour, deuxième extension)

Le scan ne couvre QUE les applis pour lesquelles une recette existe déjà (`SPEC_BACKUP_*` — 27
au 25/08/2026, voir ci-dessus pour comment ce nombre grandit). Pas de détection générique « tout
ce qui tourne sur Docker » : une stack totalement inconnue du projet (jamais installée par un
parcours de l'appli) n'a pas de recette à proposer, et en deviner une serait la même fragilité
déjà pointée par la brique 52 (conteneur ≠ dossier de stack). Une appli installée par un autre
moyen que cette appli reste à déclarer à la main, comme aujourd'hui — cette
brique ne change rien pour elle.

## Ce que la brique NE fait PAS

- Ne détecte pas les applis installées autrement que par un parcours connu du catalogue.
- Ne réévalue jamais une source DÉJÀ déclarée (ça, c'est le rôle de la règle d'audit
  `sauvegardes_recentes`, brique 32 — fraîcheur, pas existence). Les deux règles sont
  complémentaires, pas redondantes, et partagent la même donnée d'entrée quand c'est possible.
- Ne déclare jamais rien sans un clic explicite (même esprit que la brique 47 : un clic = une
  ligne dans `backup_sources.json`, jamais une automatisation silencieuse).
- N'ajoute pas de 3ᵉ chip au bandeau de la page Sauvegardes (37) — pas demandé, pas nécessaire :
  le nouvel onglet se signale déjà par lui-même.

## Design retenu (discussion avec Yannis, 25/08/2026)

- **Nouvel onglet « Couverture »** dans la page Sauvegardes (37), 4ᵉ onglet à côté de
  Sauvegarder & historique / Automatisation & rotation / Destination.
- **Nouvelle règle d'audit** (32) : « la sauvegarde programmée couvre-t-elle tout ce qui est
  installé ? ». En cas de manque : **texte seul** dans le détail de la règle (« va voir l'onglet
  Couverture, page Sauvegardes »), **pas de bouton** — choix explicite de Yannis (option la plus
  simple), cohérent avec la convention déjà en place pour `sauvegardes_recentes`, qui renvoie
  déjà vers le Planificateur de la même façon. Aucune plomberie de navigation à ajouter au rendu
  des cartes d'audit (`modules/audit.py`), qui aujourd'hui ne sait boutonner que des
  gestes-commande (`regle.geste_id`).
- **Deux boutons par manque**, dans l'onglet :
  - **« Configurer moi-même »** → bascule vers l'onglet « Sauvegarder & historique »
    (`set_params(onglet="historique")`, déjà prévu par la brique 37 et jamais utilisé jusqu'ici),
    où `_SourceForm` (`modules/backups.py:2095`) est l'éditeur déjà existant.
  - **« Déclarer automatiquement »** → appelle directement
    `core.backup_sources.declarer_source(config, [], spec)`, `spec` étant EXACTEMENT le
    `SPEC_BACKUP_*` du catalogue (le même objet que jouerait le parcours d'installation) —
    aucune conjecture, effet 100 % local, idempotent. Reprend le principe déjà écrit dans
    `modules.installation._action_declarer_backup` (`comptes=[]` : aucune recette actuelle ne
    référence de compte `pg_accounts`).

## Le mécanisme de détection

`backup_sources.json` ne mémorise pas de dossier de stack (même trou que documenté par la
brique 52) — mais on n'en a pas besoin ici : chaque `SPEC_BACKUP_*` référence déjà un ou
plusieurs **noms de conteneur** (`archive.conteneur`, `base.conteneur`, `base_maria.conteneur`).
Détection = au moins un des conteneurs référencés par la recette apparaît dans `docker ps`.

- **Recette connue + conteneur détecté + id ABSENT de `backup_sources.json`** → manque, proposé.
- **Recette connue + conteneur détecté + id présent** → couvert, pas mis en avant (affichage
  exact — masqué ou grisé — à trancher en écrivant le code, pas structurant).
- **Recette connue + AUCUN conteneur détecté** → appli pas installée, ignorée.

## Où vit le registre des recettes connues

Un nouveau module racine, `couverture_sauvegarde.py` (jumeau de `regles_audit.py`/
`diagnostics.py` dans son emplacement et son esprit : fonctions pures, testées sans Qt). Il
importe les `SPEC_BACKUP_*` de `docker_apps.py`, `catalogue.py`, `postgresql.py` — **pas** de
découverte magique par introspection de module : une recette listée à la main, comme les 8
`action_id` `declarer_backup_*` le sont déjà dans `modules/installation.py`. Une neuvième
recette ajoutée demain nécessite une ligne ici, au même endroit que la ligne `action_id`
qu'elle demande déjà.

Pourquoi un nouveau module plutôt que `core/backup_sources.py` : ce dernier est importé PAR
`docker_apps.py`/`catalogue.py`/`postgresql.py` (sens `parcours → core`) — l'inverse créerait un
cycle d'import. Un module au niveau racine, en aval des deux, n'a pas ce problème (même position
que `regles_audit.py`, qui importe déjà `diagnostics.py` et des modules `core`).

## À livrer

### Fonctions pures (`couverture_sauvegarde.py`, testées par `tests/test_couverture_sauvegarde.py`)

- `specs_connues() -> tuple[SourceSauvegarde, ...]` : les 8 recettes actuelles, importées
  explicitement.
- `conteneurs_requis(spec) -> list[str]` : noms de conteneur référencés par une spec
  (`archive`/`base`/`base_maria`), dédupliqués, dans l'ordre.
- `noms_conteneurs_actifs(docker_ps_out: str) -> list[str]` : parse une sortie
  `docker ps --format '{{.Names}}'` (motif déjà utilisé ailleurs, ex. brique 52).
- `calculer_couverture(docker_ps_out: str, sources_declarees: list[SourceSauvegarde]) ->
  tuple[list[SourceSauvegarde], list[SourceSauvegarde]]` : `(manques, couvertes)` parmi
  `specs_connues()` — la fonction la plus testée du module, pendant de `verifier_serveur_vide`
  (brique 52) pour la rigueur des cas limites (aucun conteneur, conteneur partiel présent, id
  déjà déclaré, deux recettes qui partageraient un conteneur — cas théorique, à couvrir quand
  même).

### UI

- `modules/couverture_sauvegarde.py` : nouvelle page (gabarit `get_page()`, comme les autres
  onglets montés par `sauvegardes.py`, mais **pas** ajoutée à `MODULE_IDS` — montée uniquement
  comme 4ᵉ onglet, même statut que `modules/disque.py`). Au `showEvent` : lance
  `ssh.run_async("docker ps --format '{{.Names}}'", ...)`, charge `backup_sources.json` du
  profil actif, calcule la couverture, affiche une carte par manque (libellé, conteneur(s)
  détecté(s), les deux boutons). Rien à afficher = message positif (« tout ce que l'appli connaît
  est couvert »).
- `modules/sauvegardes.py` : `_onglets()` gagne une 4ᵉ entrée `("couverture", "Couverture",
  _couverture_sauvegarde)`, même import défensif que les trois autres.
- `regles_audit.py` : nouvelle `Regle` (`regle_id="couverture_sauvegardes"`, domaine
  sauvegardes, à côté de `sauvegardes_recentes`), commande = `docker ps --format
  '{{.Names}}'` (à voir si partageable avec `_commandes_sauvegardes` existant), juge = appelle
  `couverture_sauvegarde.calculer_couverture`, verdict NON CONFORME si `manques` non vide,
  détail en texte pointant vers « page Sauvegardes → onglet Couverture » (pas de `geste_id` :
  aucun geste-commande n'a de sens ici).

## Fixtures à ajouter (mode `--fake`)

- Rien de nouveau a priori : `docker ps --format '{{.Names}}'` a déjà une fixture générique
  (réutilisée telle quelle par la brique 52 pour `reprise_sinistre.py`). Vérifier qu'elle
  contient au moins un conteneur connu du catalogue (`dockge`, `nextcloud`…) pour que le
  scénario « manque » soit démontrable en `--fake`, et qu'un profil neuf du fake n'a par défaut
  aucune source déclarée pour ce conteneur.

## Tests

- `couverture_sauvegarde.py` : les 4 fonctions pures ci-dessus, cas limites de
  `calculer_couverture` en particulier.
- `tests/test_sauvegardes.py` (ou nouveau fichier dédié) : construction de l'onglet (import
  défensif, 4ᵉ entrée de `_onglets`).
- Tests d'audit existants : la nouvelle règle, conforme/non conforme, absence de `geste_id`.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- En `--fake` : onglet Couverture affiche au moins un manque (fixture dockge/nextcloud sans
  source déclarée) ; « Déclarer automatiquement » écrit la source et le manque disparaît au
  scan suivant ; « Configurer moi-même » bascule vers l'onglet Sauvegarder & historique.
- Page Audit : nouvelle règle visible, verdict cohérent avec l'état du profil fake, texte de
  détail mentionne l'onglet Couverture, aucun bouton associé.
- Commit « Brique 53 : couverture des sauvegardes ».

## Hors périmètre

- Détection d'applis hors catalogue (stack manuelle, compose trouvé sur internet) — reste à
  déclarer à la main, comme aujourd'hui.
- Toute automatisation SANS clic (scan périodique en tâche de fond, déclaration silencieuse) —
  interdit par construction, même esprit que la brique 47.
- Bouton/navigation directe depuis la carte d'audit — écarté par Yannis (option 1, texte seul).
- Un 3ᵉ chip au bandeau de la page Sauvegardes.
