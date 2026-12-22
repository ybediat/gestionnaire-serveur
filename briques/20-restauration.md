# Brique 20 — Restauration & test de restauration

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (00) et de la brique **04 Sauvegardes** (listing, nommage, destination) ;
> utilise la brique **03 Nextcloud** (maintenance, routine post-mise à jour) et, si présente,
> la brique **10 Disque** (`destination_sauvegarde` + contrôle de montage). Valide au passage
> ce que produit la brique **15** (sauvegardes automatiques).
>
> Besoin utilisateur : **une sauvegarde qu'on ne peut pas restaurer ne sert à rien.** Deux
> usages distincts :
> 1. **Tester** une sauvegarde — la restaurer dans un environnement **jetable et isolé** pour
>    prouver qu'elle est complète et exploitable, **sans jamais toucher à la production** ;
> 2. **Restaurer pour de vrai** — remettre en service une sauvegarde après un incident.

## ⚠️ Décision préalable : modification de `CLAUDE.md` (à acter par Yannis)

`CLAUDE.md` interdit aujourd'hui, dans toute l'appli : « *…, `rm -r`, restauration automatique
de dumps* ». Cette brique **lève partiellement cette interdiction**. Sur le modèle de la
brique 10 (exception unique, volontaire et gardée pour `luksFormat`), remplacer la règle par :

> Restauration : **interdite en automatique** (jamais de cron, jamais de routine, jamais
> déclenchée par autre chose qu'un clic explicite). Autorisée **uniquement** depuis la page
> Restauration, avec contrôle d'intégrité préalable, sauvegarde de sécurité obligatoire,
> double confirmation et saisie manuelle. `docker compose down -v` est autorisé **uniquement**
> sur le projet temporaire de test (préfixe dédié, vérifié par une garde).

`rm -r` **reste interdit** : le test de restauration est conçu pour ne jamais avoir besoin
d'extraire une archive sur disque (voir §Test).

## Principe

Deux modes, une seule page, très différents en risque :

| | Test de restauration | Restauration réelle |
|---|---|---|
| Cible | stack Docker **temporaire et isolée** | **production** |
| Risque | ~nul (rien de prod n'est touché) | **maximal** (écrase les données vivantes) |
| Usage | régulier, rassurant | après incident, exceptionnel |
| Garde | confirmation simple | intégrité + sauvegarde de sécurité + double confirmation + saisie manuelle |

**Pédagogie maximale** (esprit des briques 12-14) : chaque étape explique *ce qu'elle fait*,
*pourquoi*, et *ce que le résultat prouve — ou ne prouve pas*. Panneau d'introduction :
« Pourquoi tester ses sauvegardes ? » (une sauvegarde jamais restaurée n'est pas une
sauvegarde ; les causes classiques d'échec : archive tronquée, dump interrompu, version
incompatible, fichier écrit sur un disque non monté).

## Règles de sûreté (non négociables)

- **Isolation du test** : projet compose dédié `gs-test-restauration-<horodatage>`, **aucun
  port publié**, réseau et volumes propres au projet, **jamais** les noms de conteneurs/volumes
  de prod. Postgres temporaire en `POSTGRES_HOST_AUTH_METHOD=trust` → **aucun secret** nulle
  part (conteneur isolé, sans port exposé).
- **Garde de démontage** : `docker compose -p <projet> down -v` n'est émis **que** si
  `est_projet_test(<projet>)` est vrai (préfixe dédié). Une garde pure, testée, refuse tout
  autre nom. C'est le point le plus dangereux du module : un mauvais nom de projet
  détruirait des volumes de production.
- **Intégrité d'abord** : aucune restauration (test **ou** réelle) sans contrôle d'intégrité
  réussi au préalable.
- **Sauvegarde de sécurité obligatoire** avant toute restauration réelle (réutilise la brique
  04). Non désactivable. Si elle échoue → on s'arrête, on ne restaure pas.
- **Jamais automatique** : aucune restauration déclenchée par cron, minuteur ou routine.
- **Maintenance Nextcloud** pendant une restauration qui touche Nextcloud, remise sur OFF dans
  tous les cas (`always`, comme la brique 04).
- Commandes longues via **`ssh.stream()`** (pas de plafond de temps, bouton Stop qui tue
  réellement — mécanique de la brique 04 revue).

## Config (nouvelles clés — ajouter aux défauts de `core/config.py`)

| Clé | Défaut | Rôle |
|---|---|---|
| `restore_pg_image` | `""` | Image Postgres de la stack de test. Vide = **détectée** depuis le conteneur de prod (`docker inspect --format '{{.Config.Image}}'`) — garantit la même version majeure |
| `restore_test_keep` | `False` | Garder la stack de test après le verdict (débogage). Défaut : démontage automatique |

Dossier de travail (constante, pas config) : `$HOME/.local/share/gestionnaire-serveur/restauration/<horodatage>/`.

## À livrer

### `modules/restauration.py` — `get_page()` → `PageDef("restauration", "Restauration", 50, …)`

Ajouter `"restauration"` à `MODULE_IDS` (`ui/main_window.py`).

#### 1. Fonctions **pures** (testables, sans Qt)

- `type_sauvegarde(nom, sources) -> str` (brique 44, phase C) : `"dump"` (`<base>_<ts>.dump`),
  `"dumpall"` (`all_<ts>.sql.gz`) d'après le nommage de la 04 ; pour un `<id>_<ts>.tar.gz`, l'`id`
  est cherché dans le registre `sources` (brique 17) — `"archive"` si la source a une composante
  `archive` (conteneur, Nextcloud comme n'importe quelle autre source), `"archive_hote"` si elle a
  une composante `archive_hote` (tar côté serveur, ex. « configuration »), `"inconnu"` sinon (y
  compris un préfixe dont la source a été supprimée du registre : jamais de repli sur une config
  figée). `id_source_depuis_nom(nom) -> str` extrait ce préfixe.
- `build_verif_integrite_cmd(chemin, type) -> str` :
  - `.sql.gz` / `.tar.gz` → `gzip -t <f>` (décompresse tout : détecte une archive tronquée) ;
  - `.dump` (format custom) → `pg_restore --list <f> > /dev/null` (lit l'index sans restaurer) ;
  - archive (`"archive"`) → en plus `tar tzf <f>` (liste : prouve la lecture complète).
- `build_liste_archive_cmd(chemin)` / `verifier_contenu_archive(listing, attendus) -> (ok,
  manquants)` : présence de chaque chemin de `attendus` dans la liste `tar tzf`. La page décide
  `attendus` selon la source : `["config/config.php", "data/"]` pour la Nextcloud historique
  (`source.maintenance == "nextcloud_occ"`, comportement inchangé), sinon les propres
  `source.archive.chemins` de la source.
- `build_lire_version_nextcloud_cmd(chemin)` : `tar xzOf <f> config/config.php` (lecture **sans
  extraction sur disque**) → `parser_version_nextcloud(texte)` pour comparer à la version en
  service et **avertir** si la majeure diffère.
- `nom_projet_test(ts) -> str` → `gs-test-restauration-<ts>` ; `est_projet_test(nom) -> bool`
  (**garde de démontage**, préfixe strict).
- `generer_compose_test(image) -> str` : compose YAML du Postgres jetable (aucun port publié,
  `POSTGRES_HOST_AUTH_METHOD=trust`, volume propre au projet).
- `build_pg_restore_cmd(...)`, `build_psql_load_cmd(...)`, `build_pg_isready_cmd(...)`,
  `build_teardown_cmd(projet)` (refuse si `est_projet_test` est faux).
- `verdict_test(resultats) -> (niveau, texte)` : agrège les contrôles en un verdict lisible.
- `checklist_verification(cible, date_sauvegarde, chemin_securite) -> list[str]` : liste des
  vérifications à faire **par l'humain** après une restauration réelle (voir §4). S'adapte à
  la cible (base seule / fichiers seuls / les deux), rappelle la **date des données
  restaurées** et le **chemin de la sauvegarde de sécurité** à ne pas supprimer.

#### 2. Mode « Test de restauration » (sans risque)

Séquence, chaque étape narrée dans la console avec son *pourquoi* :

1. **Choix de la sauvegarde** dans le listing (réutilise `parse_find_listing` de la 04, sur la
   destination active ; refuser si le disque n'est pas monté).
2. **Intégrité** : `gzip -t` / `pg_restore --list` / `tar tzf`. *« Ce contrôle relit l'archive
   en entier : il détecte une sauvegarde tronquée ou corrompue. »*
3. **Place disque** : `df -h` sur la destination et sur `/var/lib/docker` — refuser si
   insuffisant, en expliquant l'ordre de grandeur nécessaire.
4. **Image Postgres de prod** détectée (`docker inspect`). *« On restaure dans la même version
   majeure : un dump ne se restaure pas forcément dans une version différente. »*
5. **Stack temporaire** : écrire le compose dans le dossier de travail, `docker compose -p
   <projet> up -d`, attendre `pg_isready` (boucle bornée, message clair si le conteneur ne
   démarre pas).
6. **Restauration dans le bac à sable** : `all_*.sql.gz` → `gunzip -c | psql` ;
   `<base>.dump` → création de la base puis `pg_restore -d <base>`.
7. **Contrôles** : liste des bases, nombre de tables par base, nombre de lignes de quelques
   tables, taille restaurée → **tableau** dans la page.
8. **Démontage** (garde `est_projet_test`) : `docker compose -p <projet> down -v`, puis
   suppression des fichiers de travail (`rm -f` du compose + `rmdir` — **jamais `rm -r`**).
   Sauté si `restore_test_keep`.
9. **Verdict pédagogique** : « ✔ Sauvegarde restaurable : 3 bases, 214 tables, 1,2 Go » ou
   l'échec **précis** avec la cause. Préciser aussi **ce que le test ne prouve pas** (il valide
   la restaurabilité technique, pas la cohérence applicative de tes données).

Pour une **archive Nextcloud**, le test ne monte pas d'instance Nextcloud (v1) : intégrité
(`gzip -t`) + liste (`tar tzf`) + présence des chemins clés + version lue dans `config.php`.
*« On prouve que l'archive est complète et lisible ; monter un Nextcloud complet demande une
base et une config réécrite — voir hors périmètre. »*

#### 3. Mode « Restauration réelle » (dangereux, lourdement gardé)

1. Choix de la sauvegarde **et** de la cible ; rappel de ce qui sera **écrasé**.
2. **Intégrité obligatoire** (refus si KO) + **avertissement de version** si la majeure diffère.
3. **Sauvegarde de sécurité** de l'état actuel (brique 04) — **obligatoire**. *« Si la
   restauration se passe mal, c'est ce fichier qui te sauve. »* Échec ⇒ arrêt.
4. `confirm_action(..., danger=True)` montrant les **commandes exactes** + un texte sans
   ambiguïté sur ce qui sera **définitivement écrasé**.
5. **Saisie manuelle** : retaper `RESTAURER` (tue le clic réflexe, comme `EFFACER` en brique 10).
6. Séquence : maintenance **ON** → restauration (`pg_restore --clean --if-exists -d <base>`,
   ou `gunzip -c | psql`, ou `gunzip -c | docker exec -i <nc> tar xf - -C /var/www/html`) →
   contrôles post-restauration (`occ status`, `occ maintenance:repair`,
   `occ db:add-missing-indices` — brique 03) → maintenance **OFF** (`always`).
   Expliquer `--clean` : *« supprime les objets existants avant de les recréer ; sans lui, la
   restauration se superposerait aux données actuelles. »*
7. **Rapport final**, puis — obligatoirement — l'écran ci-dessous.

#### 4. « Va vérifier toi-même que ça a marché » — écran de fin OBLIGATOIRE

Une restauration techniquement réussie (codes 0, aucune erreur) **ne prouve pas** que le
service refonctionne : la base peut être restaurée mais incohérente, l'archive peut dater
d'avant l'incident, une version peut ne pas correspondre. **L'appli ne peut pas juger à ta
place.** Elle doit donc **toujours** terminer par une liste de vérifications à faire par
l'humain, affichée en clair dans la page (texte **sélectionnable**, **jamais** une boîte
modale — cf. brique 15) :

- ouvrir **Nextcloud dans un navigateur** : la page se charge, la connexion fonctionne ;
- vérifier la présence de **fichiers récents** *et* de quelques fichiers anciens ;
- vérifier **utilisateurs, partages et applications** activées ;
- `occ status` + relire les **logs des conteneurs** (page Logs) à la recherche d'erreurs ;
- regarder **jusqu'où remonte la sauvegarde utilisée** : tout ce qui a été créé après cette
  date est **perdu** — l'afficher explicitement, avec la date de la sauvegarde restaurée ;
- **ne pas supprimer la sauvegarde de sécurité** tant que tout n'est pas validé : c'est le
  seul retour en arrière possible. En rappeler le **chemin exact**.

Le module affiche aussi ce que la restauration **n'a PAS** couvert (ex. « seule la base a été
restaurée, pas les fichiers » — ou l'inverse), pour éviter de croire le système entièrement
rétabli. La checklist est produite par une fonction **pure** (`checklist_verification`) qui
s'adapte à ce qui vient d'être restauré.

#### 5. Panneau pédagogique (repliable, toujours visible)

« Pourquoi tester ses sauvegardes ? », « Que prouve un test de restauration ? », « Différence
entre tester et restaurer », « Que faire si le test échoue ? ».

## Fixtures à ajouter (mode `--fake`)

- `gzip -t` (0), `pg_restore --list` → extrait d'index (0), `tar tzf` → `tar_nextcloud.txt`
  (contient `config/config.php`, `data/…`), `tar xzOf .* config/config.php` → config factice
  avec une `version`.
- `docker inspect --format '{{.Config.Image}}'` → `postgres:16` (0).
- `docker compose -p gs-test-restauration.* up -d` (0), `pg_isready` (0),
  `docker compose -p gs-test-restauration.* down -v` (0).
- `psql`/`pg_restore` de restauration (0), requêtes de contrôle → listes de bases/tables/lignes.
- `df -h` déjà fourni par la brique 06.

## Tests — `tests/test_restauration.py` (sans Qt)

- `type_sauvegarde` sur les trois nommages de la 04 + un nom inconnu.
- `build_verif_integrite_cmd` : bonne commande selon le type, chemins **quotés**.
- **`est_projet_test` / `build_teardown_cmd`** : accepte le préfixe dédié, **refuse** tout
  autre nom (`""`, `"prod"`, `"nextcloud"`, un nom qui contient le préfixe sans commencer par
  lui) — le test le plus important du module.
- `generer_compose_test` : **aucun port publié**, `trust`, volume propre au projet.
- `verifier_contenu_archive` : détecte `config/config.php` manquant.
- `parser_version_nextcloud` : version lue / absente / illisible.
- `verdict_test` : combinaisons succès/échec → bon niveau et bon texte.
- `checklist_verification` : contient toujours le **chemin de la sauvegarde de sécurité** et la
  **date des données restaurées** ; s'adapte à la cible (base seule / fichiers seuls / les deux)
  et mentionne explicitement ce qui **n'a pas** été restauré.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel : sélectionner une sauvegarde → **Test de restauration** déroule les étapes
  narrées, affiche le tableau de contrôles et un verdict ✔, puis **démonte** la stack ;
  **Restauration réelle** exige intégrité + sauvegarde de sécurité + double confirmation +
  saisie `RESTAURER`, et la maintenance est remise sur OFF même en cas d'échec.
- L'écran de fin (§4) s'affiche **systématiquement** après une restauration réelle : checklist
  de vérification humaine, date des données restaurées, chemin de la sauvegarde de sécurité à
  conserver, et rappel de ce qui n'a pas été restauré. Texte sélectionnable, pas de modale.
- Commit « Brique 20 : restauration et test de restauration ».

## Hors périmètre

- **Instance Nextcloud complète** montée depuis une archive (nécessite base + réécriture de
  `config.php`, domaines de confiance, etc.) — piste v2 « test applicatif complet ».
- **Test de restauration automatisé** (planifié par la brique 15) : monter des conteneurs sans
  surveillance est risqué ; v1 = déclenchement manuel uniquement.
- Restauration **partielle** (une table, un dossier utilisateur), restauration **point-in-time**
  (WAL/PITR), restauration depuis le **disque froid hors-site** (le brancher d'abord, brique 10).
- Migration de version (restaurer un dump dans une version majeure différente) : on **avertit**,
  on ne tente pas de convertir.
