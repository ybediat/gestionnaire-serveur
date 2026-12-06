# Brique 52 — Reconstruction automatique après un serveur neuf

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend des briques **13** (parcours base saine), **14** (Docker + applis, pour le socle
> Docker/Dockge), **17** (sources de sauvegarde), **20** (restauration), **30** (sauvegarde de
> la configuration), **49** (restauration MariaDB), **50** (restauration de la configuration —
> extraction pour relecture). Complète la fiche **51** (`reprise_sinistre`) sans la remplacer :
> la 51 reste le chemin « j'apprends et je fais chaque étape moi-même », la 52 est le bouton de
> secours « fais-le pour moi ».
>
> Besoin — discussion avec Yannis (25/08/2026) : une restauration manuelle, application par
> application, est mécanique mais psychologiquement lourde après avoir perdu un serveur — la
> peur de mal faire décourage de s'y mettre. Décision retenue : **automatiser tout ce qui peut
> l'être, sauf ce qui peut verrouiller l'accès au serveur** (réseau, SSH, pare-feu) — ça,
> l'humain le refait lui-même avec les parcours existants, qui savent déjà le faire bien.

## Répartition des responsabilités (décidée avec Yannis)

| Toujours humain, jamais automatisé | Automatique (cette brique) |
|---|---|
| Réinstaller un Ubuntu propre | Vérifier que le serveur est bien vide (garde bloquante) |
| Parcours **Base saine** (13) : SSH par clé, UFW, fail2ban, MAJ auto, dropbear si besoin (45) | Redéployer chaque stack applicative (compose + `.env`) trouvée dans la dernière archive « Configuration » |
| Parcours **Docker + applis** (14), jusqu'au socle Docker/Dockge inclus — **pas** les applications elles-mêmes | Restaurer les données (archives + dumps) de chaque source déclarée dans `backup_sources.json` |
| Reconnecter le disque de sauvegarde (déjà un geste existant, page Sauvegardes → Destination) | Rapport de fin + rappel de recréer l'automatisation des sauvegardes |

La partie manuelle est précisément celle qui n'est **pas reconstructible** depuis une sauvegarde
(nouvelle machine = nouvelle clé d'hôte, nouvelle IP, parfois un disque différent) et celle où
une erreur ferme la porte d'entrée. La partie automatique n'a, par construction, jamais accès à
un fichier système (`sshd_config`, `fstab`, `fail2ban`, `daemon.json`…) : voir la garde plus bas.

## ⚠️ Décision préalable : révision SCOPÉE de la brique 50

`GUIDE_REPRISE_CONFIG`, `PROCEDURE_RESTAURATION` (`core/backup_config.py`) et le docstring
d'`extraire_archive_locale` (`modules/restauration.py`) affirment aujourd'hui que la
configuration n'est « JAMAIS réappliquée automatiquement ». Cette brique introduit **une**
exception, aussi étroite que celle de la brique 20 pour `docker volume prune` :

- Seuls les membres de l'archive situés **sous `stacks_dir`** (ceux que `NOMS_FICHIERS_STACK`
  retient déjà : `compose.yaml`/`.env`) peuvent être extraits automatiquement, et **seulement**
  par cette brique.
- Les chemins système (`CHEMINS_SYSTEME` : `sshd_config`, `fstab`, `fail2ban`, `daemon.json`,
  `hosts`, `crontab`, `apt sources.list.d`) **ne sont jamais lus ni extraits** par cette brique —
  frontière déjà présente dans le modèle de données (`ArchiveHoteSpec.chemins` vs `.stacks_dir`),
  il suffit de ne jamais toucher au premier.
- L'extraction se fait **côté serveur** (tar direct depuis l'archive déjà là), jamais
  téléchargée sur le PC : même règle que « aucun secret ne transite par l'appli » (brique 30).
- Les trois textes cités ci-dessus doivent être mis à jour pour mentionner cette exception
  précise (avec renvoi vers cette brique), au lieu d'un « jamais » sans nuance.

## Le vrai obstacle technique : pas de correspondance source ↔ dossier de stack

`backup_sources.json` ne mémorise pas dans quel dossier sous `stacks_dir` vit chaque source —
seulement des noms de **conteneur** (`source.archive.conteneur`, `source.base.conteneur`…), qui
ne correspondent pas forcément au nom du dossier (ex. NPM : dossier probable `npm`, conteneur
`nginx-proxy-manager`). Construire cette correspondance serait fragile et une nouvelle chose à
maintenir en plus du registre existant.

**Décision : ne pas la construire.** Deux phases indépendantes à la place :

1. **Redéployer TOUT ce que l'archive « Configuration » connaît** sous `stacks_dir` (chaque
   dossier de premier niveau qu'elle contient), sans se demander à quelle source il correspond —
   ça reconstruit le serveur tel qu'il était, exactement l'objectif énoncé par Yannis.
2. **Restaurer chaque source déclarée** (comme aujourd'hui, boucle sur `backup_sources.json`)
   dans le conteneur qui vient d'apparaître. Une source dont le conteneur n'apparaît jamais
   (stack absente de l'archive, dossier renommé depuis…) est **signalée en échec** dans le
   rapport, jamais ignorée silencieusement.

## Règles de sûreté non négociables

- **Garde « serveur vide », bloquante, jamais déclarative.** Avant tout geste destructeur :
  `docker ps -a` doit être vide, **et** aucun dossier de `stacks_dir` sur le serveur ne doit
  porter le même nom qu'un dossier trouvé dans l'archive. Le moindre chevauchement → refus
  total, rien n'est exécuté. Pendant de `est_projet_test` (brique 20) : une garde **pure**,
  testée en premier, pas une case à cocher que l'utilisateur pourrait cocher par réflexe.
- **Jamais les chemins système** : cette brique ne lit jamais `archive_hote.chemins`, seulement
  `archive_hote.stacks_dir`.
- **Une stack à la fois, puis une source à la fois** — jamais tout en parallèle (même raison que
  la fiche 51 : on identifie plus vite ce qui bloque).
- **Une appli qui échoue n'arrête pas les suivantes.** Chaque échec est noté, la séquence
  continue, le rapport final liste succès et échecs séparément — sinon un seul dump ancien
  prive de la récupération de tout le reste.
- **Extraction de la config côté serveur uniquement** (aucun secret téléchargé vers le PC pour
  cette étape).
- **Un seul clic explicite + saisie manuelle** d'un mot-clé (même esprit que `RESTAURER` en
  brique 20) — reste compatible avec la règle CLAUDE.md « jamais de cron/routine, seulement un
  clic explicite ».
- **Écran de fin obligatoire** (voir plus bas), qui ne remplace **jamais** la checklist humaine
  existante (`checklist_verification`) — il vient EN PLUS, avec un ton rassurant en tête.

## Premier clic : expliquer avant de proposer

Le tout premier clic sur « Reconstruire automatiquement » n'exécute rien : il ouvre un panneau
qui, dans l'ordre :

1. Explique en une phrase ce que fait le bouton.
2. Renvoie vers la fiche `fiche:reprise_sinistre` (brique 51, lien cliquable, brique 42) pour qui
   préfère comprendre et faire chaque étape lui-même.
3. Rappelle la précondition non négociable — « à utiliser seulement sur un serveur tout juste
   reconstruit (Docker installé, SSH opérationnel), sur lequel **aucune** application n'a encore
   été redéployée » — et précise que la garde ci-dessous **vérifiera et refusera**, elle
   n'avertit pas seulement.

Seul un second clic, depuis ce panneau, lance la vérification puis, si elle passe, la
confirmation lourde et la séquence.

## Config

Aucune nouvelle clé anticipée : réutilise `stacks_dir`, `restore_pg_image`,
`restore_maria_image` déjà présents. À confirmer en écrivant le code si un réglage s'avère
nécessaire (ex. garder les fichiers de travail en cas d'échec, pour inspection).

## À livrer

### Fonctions pures (`modules/restauration.py`, testables sans Qt)

- `stacks_dir_relatif(stacks_dir) -> str` : factorisée depuis la logique déjà présente (en
  double) dans `core.backup_config.build_archive_config_cmd` — normalise et retire le `/` de
  tête. Partagée par les deux modules plutôt que dupliquée une troisième fois.
- `lister_stacks_archive(listing: str, stacks_dir_rel: str) -> list[str]` : à partir d'une sortie
  `tar tzf` (réutilise `backup_config.build_tar_list_cmd`), les noms de dossiers de premier
  niveau sous `stacks_dir_rel/`, triés et dédupliqués.
- `build_lister_dossiers_stacks_cmd(stacks_dir: str) -> str` : côté serveur, les dossiers déjà
  présents sous `stacks_dir` (`find -mindepth 1 -maxdepth 1 -type d -printf '%f\n'`), pour la
  garde.
- `verifier_serveur_vide(docker_ps_out: str, dossiers_existants: list[str], stacks_a_redeployer:
  list[str]) -> tuple[bool, list[str]]` : **la fonction la plus testée du module**, pendant de
  `est_projet_test`. Refuse si `docker_ps_out` contient autre chose que l'en-tête, ou si
  `dossiers_existants` recoupe `stacks_a_redeployer` — motifs précis dans le retour.
- `build_extraire_stack_cmd(archive_path: str, stacks_dir_rel: str, nom_stack: str) -> str` :
  `tar xzf <archive> -C / <stacks_dir_rel>/<nom_stack>` — extraction ciblée d'UN dossier,
  chemins quotés.
- `checklist_fin_reconstruction(resultats: list[dict]) -> list[str]` : `resultats` =
  `[{"id", "libelle", "ok", "date_sauvegarde", "erreur"}]`. Rend, dans l'ordre : bandeau
  rassurant (« ton serveur retrouve les données de ses dernières sauvegardes »), liste des
  applis restaurées avec la date de **leur** sauvegarde (pas une date globale — deux sources
  peuvent dater différemment), liste des échecs avec leur raison, **rappel explicite de recréer
  l'automatisation des sauvegardes** (page Sauvegardes → Automatisation & rotation — perdue avec
  l'ancien serveur, comme le reste de `/etc/crontab` — demandé explicitement par Yannis), et le
  renvoi vers la checklist humaine habituelle (`checklist_verification`, déjà existante, un
  rappel par service).

### Séquence (réutilise le moteur `_Etape`/`_run_suite` déjà en place)

1. Panneau d'explication (premier clic, voir plus haut) → second clic.
2. `docker ps -a` + listing des dossiers de `stacks_dir` + dernière archive « Configuration »
   (`tar tzf`) → `verifier_serveur_vide`. Échec → arrêt net, message précis (ce qui a été
   trouvé, où) — **aucune** commande destructrice n'est émise si la garde refuse.
3. Confirmation lourde (`confirm_action`, style danger) énumérant les stacks qui vont être
   redéployées ET les sources qui vont être restaurées ; saisie manuelle d'un mot-clé
   (`RECONSTRUIRE`).
4. Pour chaque stack listée par `lister_stacks_archive` : extraction
   (`build_extraire_stack_cmd`) → `docker compose up -d` (réutilise `build_up_cmd`) → attente
   (motif déjà en place pour Postgres/MariaDB, généralisé : `pg_isready`/`mariadb-admin ping`
   uniquement si la stack porte une base déclarée, sinon un simple `docker compose ps` comme
   signal que rien n'a crash-loopé).
5. Pour chaque source de `backup_sources.json` dont le conteneur répond désormais : la même
   séquence de restauration réelle que la brique 20/49 (intégrité, maintenance ON, restauration,
   maintenance OFF) — **sans** les étapes « sauvegarde de sécurité » (rien n'existe encore à
   protéger sur un serveur vide) ni double confirmation par source (la confirmation globale de
   l'étape 3 couvre déjà tout). Échec sur une source → noté, la boucle continue.
6. `checklist_fin_reconstruction` affichée, texte sélectionnable, jamais de modale (même règle
   que la brique 20).

## Fixtures à ajouter (mode `--fake`)

- `docker ps -a` vide (en-tête seul) pour le scénario « serveur vide » nominal, et une variante
  non vide pour tester le refus.
- `find <stacks_dir> -mindepth 1 -maxdepth 1 -type d` → vide (nominal) / non vide (refus).
- `tar tzf` de l'archive Configuration enrichi pour contenir plusieurs dossiers sous
  `stacks_dir` (au moins deux stacks, dont une avec base).
- `tar xzf ... -C /` d'extraction de stack (code 0).
- `docker compose up -d` déjà fourni par la brique 20 (motif générique).

## Tests — `tests/test_restauration.py` (extension)

- `verifier_serveur_vide` : accepte un `docker ps -a` réellement vide **et** aucun recoupement
  de dossiers ; refuse sur UN SEUL conteneur présent ; refuse sur UN SEUL dossier en commun ;
  message précis dans les deux cas de refus.
- `lister_stacks_archive` : extrait les bons noms de dossiers depuis un listing `tar tzf`
  réaliste mélangeant chemins système et chemins de stacks — vérifie qu'aucun chemin hors
  `stacks_dir` n'apparaît dans le résultat.
- `build_extraire_stack_cmd` : chemins quotés, cible bien `stacks_dir_rel/nom_stack`.
- `checklist_fin_reconstruction` : contient toujours le rappel de recréer l'automatisation des
  sauvegardes ; une date par source, jamais une date globale ; sépare bien succès et échecs.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- En `--fake`, scénario « serveur vide » : premier clic → panneau d'explication + lien vers la
  fiche 51 ; second clic → garde passe → confirmation avec saisie `RECONSTRUIRE` → séquence
  stack par stack puis source par source, narrée dans la console → écran de fin avec bandeau
  rassurant, dates par source, et le rappel de l'automatisation des sauvegardes.
- Scénario « serveur non vide » (fixture dédiée) : refus net avant tout geste, aucune commande
  destructrice émise.
- Aucun chemin de `CHEMINS_SYSTEME` n'apparaît dans aucune commande construite par cette
  brique (vérifié par test).
- `GUIDE_REPRISE_CONFIG`, `PROCEDURE_RESTAURATION` et le docstring d'`extraire_archive_locale`
  mis à jour pour mentionner l'exception scopée (voir plus haut), au lieu d'un « jamais » brut.
- Commit « Brique 52 : reconstruction automatique après un serveur neuf ».

## Hors périmètre

- Réinstallation de l'OS et parcours « Serveur de base »/SSH : reste entièrement manuel
  (12/13/45), pour la raison énoncée en tête de brique.
- Réapplication automatique des fichiers système (`CHEMINS_SYSTEME`) : reste interdite, sans
  exception, y compris par cette brique.
- Reconstruction **partielle** (une seule stack choisie) : v1 fait tout ou rien selon ce que
  trouve l'archive ; un choix au cas par cas reste la page Restauration classique.
- Détection automatique d'une correspondance source ↔ dossier de stack : explicitement écartée
  (voir plus haut), pas seulement reportée à plus tard.
- Recréation automatique de la planification des sauvegardes (crontab) : signalée dans l'écran
  de fin, jamais rejouée seule — le crontab de l'ancien serveur pourrait référencer des
  chemins ou scripts qui n'existent plus sur le nouveau.
