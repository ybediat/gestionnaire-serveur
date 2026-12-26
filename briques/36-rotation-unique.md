# Brique 36 — Rotation unique des sauvegardes

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend des briques **04 Sauvegardes**, **15 Sauvegardes automatiques** et **17 Sources
> par application**. Première moitié de la refonte « une seule histoire de sauvegardes »
> (la seconde est la brique 37, qui regroupe les pages en onglets).
>
> Problème constaté : la rotation vit à **deux endroits** qui ne se parlent pas — le
> panneau « Faire le ménage » de la page Sauvegardes (spin « Garder les N », valeur ad hoc,
> par catégorie) et les rétentions par source (`retention_archive` / `retention_base`)
> réglées dans le dialogue d'édition d'une source mais appliquées par le script cron de la
> brique 15. Personne ne peut répondre simplement à « combien d'exemplaires je garde, et
> qui décide ? ». Pour un logiciel pédagogique, c'est le contraire du but.

## Principe

**Une seule règle de rotation, un seul endroit pour la voir et la régler, deux façons de
l'appliquer** (le cron automatiquement, un bouton manuellement) :

- la règle est **par source et par composante** : garder `retention_archive` archives
  (`<id>_*.tar.gz`) et `retention_base` dumps (`all_*.sql.gz`) — exactement ce que fait
  déjà le script généré (fonction shell `retention()`, `modules/planificateur.py`) ;
- la règle ne touche **que ce que les sauvegardes de sources produisent** (fichiers
  correspondant aux motifs, dans le sous-dossier de la source). Tout le reste — dumps
  manuels par base (`<base>_*.dump`), sauvegardes de sécurité `securite_*` de la brique 20,
  sous-dossiers sans source — n'est **jamais** rotaté : « ce que tu as fait à la main,
  tu le supprimes à la main » (bouton de suppression unitaire de l'historique, inchangé).
  Cette règle est **affichée sur la page**, c'est elle le message pédagogique ;
- le panneau « Faire le ménage » et son spin **disparaissent** ; les spins de rétention
  **quittent le dialogue d'édition d'une source** (un seul lieu de réglage). Le stockage
  (`backup_sources.json`) ne change pas : aucune migration.

La garantie « même règle des deux côtés » n'est pas une promesse mais **du code partagé** :
une fonction pure produit les couples (motif, garder) par source, et le script généré comme
le geste manuel la consomment tous les deux — avec un test anti-divergence.

## À livrer

### 1. Fonctions pures — `modules/backups.py`

- `regles_rotation(source) -> list[RegleRotation]` avec
  `RegleRotation(motif: str, garder: int)` : `(f"{source.id}_*.tar.gz",
  max(1, retention_archive))` si la source a une composante archive (conteneur **ou**
  hôte), `(all_filename("*"), max(1, retention_base))` si elle a une composante base.
  Le sous-dossier est toujours `source.id`.
- `rotation_a_supprimer(entries: list[BackupEntry], sources) -> list[BackupEntry]` :
  pour chaque source et chaque règle, les fichiers de la catégorie `source.id` dont le nom
  correspond au motif (`fnmatch`), triés par `mtime` décroissant, au-delà des `garder`
  premiers. Un fichier ne correspondant à aucun motif, ou une catégorie sans source, ne
  sort **jamais** de cette fonction.
- `retention_to_delete` (l'ancienne logique du ménage) est **supprimée**, ainsi que ses
  tests — remplacés par ceux ci-dessous.

### 2. Le script généré consomme les mêmes règles — `modules/planificateur.py`

Réécrire les deux appels `retention "$DIR_n" "<motif>" <n>` de `generer_script` pour que
motifs et valeurs viennent de `regles_rotation(source)` (import depuis `modules.backups`,
déjà pratiqué pour les constructeurs de la 04). Le script produit doit rester
**octet pour octet identique** à l'actuel — c'est un déplacement de la vérité, pas un
changement de comportement ; les tests existants de `generer_script` le garantissent.

### 3. Panneau « Rotation » — page Sauvegardes auto (`modules/planificateur.py`)

C'est ici que la rotation habite désormais (le commentaire « les rétentions se règlent
dans la page Sauvegardes » devient faux : le mettre à jour).

- **Tableau des sources** : une ligne par source (libellé), colonnes « Archives à garder »
  et « Dumps à garder » (spins 1-99, colonne grisée si la source n'a pas la composante).
  Toute modification écrit `backup_sources.json` (fonctions existantes de la brique 17).
- **Texte pédagogique** (deux phrases) : la rotation garde les N plus récents par source ;
  elle ne touche jamais ce qui a été fait à la main ni les sauvegardes de sécurité.
- **Bouton « Appliquer la rotation maintenant »** :
  1. précondition destination (comme la page 04) : `destination_sauvegarde(config)`,
     et si externe, `mountpoint -q` d'abord ;
  2. listing par `build_find_cmd` + parseur de la brique 04 (`run_async`) ;
  3. `rotation_a_supprimer(...)`, chaque chemin revérifié par `is_within_backup_dir` ;
  4. rien à faire → message « Rien à supprimer : la rotation est déjà respectée » ;
  5. sinon `confirm_action(danger=True)` listant les `rm <chemin exact>` (comme le ménage
     actuel), puis suppressions **séquentielles** en `run_async` ;
  6. fin : `services.evenement("planificateur", "Rotation appliquée : N fichier(s)
     supprimé(s)", "info")` (accès défensif, comme partout).

  Différence assumée avec le cron : le script ne rotate une composante que si sa
  sauvegarde vient de réussir ; le geste manuel s'applique à l'état constaté, sous les
  yeux de l'utilisateur et après confirmation — c'est voulu.

### 4. Retraits — page Sauvegardes (`modules/backups.py`)

- Supprimer le panneau « Faire le ménage » (`_build_cleanup_panel`, `_cleanup`, spin).
- Retirer les spins `retention_archive` / `retention_base` du dialogue d'édition d'une
  source ; à la place, une ligne informative : « La rotation se règle sur la page
  Sauvegardes auto ». Les valeurs restent dans `backup_sources.json`.

## Fixtures (mode `--fake`)

Compléter `find_backups.txt` pour que la démonstration montre une vraie rotation : dans le
sous-dossier d'une source migrée (`nextcloud/`), 3 archives `nextcloud_<ts>.tar.gz`
d'âges différents (rétention 2 → 1 suppression attendue) **et** un fichier hors motif
(ex. `securite_20260101-020202_nextcloud.tar.gz`) qui doit rester intouché. Les regex
`rm`, `mountpoint -q` et le `find` existent déjà.

## Tests — `tests/test_backups.py` + `tests/test_planificateur.py` (sans Qt)

- `regles_rotation` : source archive seule / base seule / les deux / aucune ; plancher
  `max(1, …)` ; motifs exacts.
- **Anti-divergence** : les lignes `retention` du script généré contiennent exactement
  les motifs et valeurs de `regles_rotation` pour chaque source active (générer avec des
  rétentions non par défaut pour que le test morde).
- `rotation_a_supprimer` sur le contenu de `find_backups.txt` : bons fichiers désignés,
  tri par date ; `securite_*`, dumps manuels `<base>_*.dump` et catégories sans source
  jamais désignés ; liste vide quand la rotation est respectée.
- Vérifier que `generer_script` reste inchangé sur un jeu de sources donné (les tests
  existants suffisent s'ils comparent le contenu).

## Critères d'acceptation

- `pytest` vert (code 0) ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel : la page Sauvegardes n'a plus de « ménage » ; la page Sauvegardes auto
  montre le tableau des rétentions, « Appliquer la rotation maintenant » liste exactement
  les fichiers attendus de la fixture (et pas `securite_*`), la confirmation montre les
  `rm`, l'événement apparaît sur l'accueil.
- Passer la ligne 36 de `PLAN.md` à « ✅ faite ».

## Hors périmètre

- Le regroupement des pages en onglets (brique 37).
- Toute rotation avancée (GFS, quotas en octets) : v1 reste « garder N par composante ».
- La Restauration et ses sauvegardes de sécurité (brique 20) : intouchées, et protégées
  par construction (hors motifs).
