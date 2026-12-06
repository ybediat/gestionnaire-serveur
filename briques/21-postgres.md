# Brique 21 — Postgres (pilotage pédagogique)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (00) et de la brique **11** (comptes Postgres : `core/pg_accounts.py`,
> modes sans mot de passe / `mdp_env` / coffre). Réutilise les constructeurs de commandes
> `docker exec … psql` déjà écrits pour la brique **04**. Si la brique **17** est faite,
> le sélecteur peut proposer les conteneurs des sources déclarées — sans en dépendre.
>
> **Ordre de réalisation** : après les briques **17** puis **20**.
>
> Besoin utilisateur : aujourd'hui Postgres n'existe dans l'appli que sous l'angle
> « sauvegarde ». Il manque une page pour **comprendre et entretenir** ses clusters :
> quelles bases, quelle taille, qui est connecté, pourquoi un VACUUM, et les gestes
> d'écriture de base (créer une base, créer un rôle limité) quand on installe une appli
> à la main.

## Découpage en lots (arrêté le 25/07/2026)

Première brique de la phase 3 « Exploitation ». Réalisation en cinq lots, chacun validé par
`pytest` vert **et** `main.py --fake --smoke` à 0 :

| Lot | Livrable |
|---|---|
| A | `ui/helpers.py` : `carte()`, `CarteRepliable`, `BlocFiche` + bouton « ? ». Composants **partagés** avec les briques 31/32/33, ajoutés sans toucher aux pages existantes (aujourd'hui le style de carte est recopié 3 fois dans `modules/securite.py` et le panneau repliable est dupliqué entre `restauration.py` et `backups.py`). |
| B | `core/postgres_admin.py` : d'abord la factorisation de `_pg_exec` / `_pg_user_flag` (§1), puis `build_psql_query_cmd`, `build_psql_script_cmd`, le quoting, `parse_resultat`, les trois SQL d'écriture et le masquage du mot de passe + `tests/test_postgres_admin.py`. |
| C | `postgres_fiches.py` : les 9 fiches et le catalogue de requêtes (§2). Lot de **rédaction** — c'est lui qui décide si l'intention ci-dessous est tenue. |
| D | Les 13 fixtures `pg_*.txt` et leurs entrées dans `FakeSshService` (§Fixtures). |
| E | `modules/postgres.py` et son entrée dans `MODULE_IDS` (§3). |

Les lots B à D sont sans Qt et entièrement couverts par `pytest` : le lot E n'assemble que du
code déjà vert. C'est ce qui rend la brique réalisable sans accès au serveur.

**Correction à la §Fixtures.** La consigne « placer les regex après les regex Postgres
existantes » est fausse pour le volet B : `core/fake_fixtures.py` porte déjà
`(r"pg_size_pretty", "fichier:pg_bases_tailles.txt", 0)` (brique 20), qui capterait la requête
« bases » de cette brique — elle utilise exactement `pg_size_pretty(pg_database_size(...))`.
Même exposition pour `SELECT count(*) FROM pg_tables` et `SELECT datname`. → placer le bloc de
la 21 **avant** le bloc restauration, avec des regex ancrées sur un fragment SQL propre à chaque
requête **plus** le séparateur `\x1e`, que seule cette brique produit. Commenter la raison dans
la table, comme le font déjà les autres blocs.
Piège d'écriture : les séparateurs sont de vrais caractères de contrôle dans les `.txt` — les
produire par script, jamais à la main dans un éditeur.

**Correction à la §3 (ordre de la page).** Les briques 21 et 31 réclamaient toutes deux
« juste après `sante` » (60), et `updates` / `restauration` sont déjà en collision à 50.
Numérotation retenue pour la phase : **postgres 62, depannage 64, audit 66** ; `securite` (70) et
`installation` (80) ne bougent pas.

**Factorisation du lot B — périmètre exact.** Déplacer le bloc contigu de `modules/backups.py`
(`_pg_user_flag`, `_ENV_NAME_RE`, `_pg_exec` — 42 lignes, dépendances `shlex`/`re` seulement) et
le réimporter depuis `backups.py`. Les constructeurs publics (`build_psql_list_cmd`,
`build_pg_dump_cmd`, `build_pg_dumpall_stream_cmd`, `build_pg_dumpall_cmd`) **restent dans
`backups.py`** : c'est ce qui garantit zéro import à changer chez `modules/restauration.py`,
`modules/planificateur.py` et `tests/test_backups.py`.
*Hors périmètre, noté au passage* : `modules/restauration.py` duplique `_pg_user` et une variante
`docker exec -i`. Sémantique différente (stdin déjà occupé par le fichier) ; fusionner casserait
`tests/test_restauration.py` pour un gain nul ici.

**Micro-ajout à faire au lot D** : `tests/conftest.py` avec un `fixture_texte(nom)`. Les quatre
nouveaux fichiers de test de la phase redéclareraient sinon chacun le bloc
`_FIXTURES = os.path.join(...)` recopié de `tests/test_sante.py`. Prévu au lot B à l'origine,
repoussé au lot D : c'est là qu'apparaît le premier test qui lit une fixture, et un helper sans
appelant n'a rien à faire dans le dépôt.

**Écarts assumés au lot B (réalisé)** : les trois SQL d'écriture (`sql_creer_base`,
`sql_creer_role`, `sql_donner_droits`) et `masquer_mot_de_passe` sont dans `core/postgres_admin.py`
dès le lot B, et non au lot C comme prévu. Ils dépendent directement du quoting et portent les
garanties de sécurité de la brique (nom hostile refusé, jamais de `SUPERUSER`, mot de passe masqué
à la confirmation) : les laisser au lot de rédaction aurait mis du code sensible dans un lot de
contenu. Ajouté aussi : `build_psql_script_cmd` (`psql -X -f -`), la commande d'écriture qui lit
son SQL sur stdin — c'est elle qui garantit qu'aucun mot de passe n'atteint le journal.

**Écarts assumés aux lots C, D et E (réalisés le 25/07/2026)** :

- **Une requête de plus au catalogue** : `roles` (`SELECT … FROM pg_roles`). Le volet E demande un
  « combo des rôles existants » sans dire d'où vient la liste — elle n'existait nulle part.
  Fixture `pg_roles.txt` associée.
- **Une seule fixture pour les trois écritures du volet « Créer »**, au lieu des trois annoncées
  (`pg_create_db.txt`, `pg_create_role.txt`, `pg_grant.txt`). Le mode simulation choisit sa réponse
  d'après la **commande**, or les écritures passent par `psql -f -` : la commande est identique
  dans les trois cas, le SQL étant sur l'entrée standard. Trois fixtures que rien ne saurait
  distinguer auraient été trois fixtures mortes.
- **`CREATE ROLE` est indisponible avec un compte à mot de passe saisi ou tiré du coffre**, et la
  page le dit à l'écran au lieu d'échouer à l'exécution : ce mot de passe occupe déjà l'entrée
  standard, par laquelle le SQL du nouveau rôle doit passer pour rester hors du journal. Les modes
  « sans mot de passe » et `mdp_env` n'ont pas ce conflit. `CREATE DATABASE` et les droits, eux,
  ne contiennent aucun secret : ils passent par `-c` et s'affichent donc au journal, ce qui est
  souhaitable.
- **`ORDER BY 5 DESC` corrigé en tri sur l'expression de durée** dans la requête d'activité :
  avec `-t -A`, toutes les colonnes sortent en texte, et un tri lexical plaçait « 96 » devant
  « 743 ». Écrire la fixture est ce qui a révélé le défaut.

## Intention : expliquer plus que faire

**Règle directrice de la brique, à appliquer partout** : si l'appli permet un geste, son but
premier est de l'**expliquer**. Chaque action porte une fiche pédagogique (le *pourquoi*,
quand le faire, ce que ça coûte, les pièges) et affiche le **SQL exact** avant exécution.
Une page qui exécuterait dix ordres SQL sans les expliquer serait un échec de cette brique,
même si tout fonctionne.

Corollaires :

- **Aucune console SQL libre.** On ne saisit jamais une requête : uniquement des **boutons**,
  éventuellement précédés d'une **boîte de dialogue qui demande les arguments** (nom de la
  nouvelle base, nom du rôle…). Qui veut du SQL libre a la Console (brique 11) — le dire
  explicitement dans l'encart « Pour aller plus loin ».
- **Périmètre volontairement modeste.** Pas de modification de données, pas de `DROP`, pas de
  `VACUUM FULL` en un clic. Ce qu'on ne fait pas est **expliqué** (voir §Ce qu'on refuse).

## Sélecteur de cluster (en tête de page)

Deux combos, communs à toute la page :

- **Conteneur Postgres** : liste construite à partir de `docker ps` (images `postgres*`,
  réutiliser le parsing de `core/docker_api.py`), complétée par les conteneurs déjà connus de
  la config (`postgres_container`, `nextcloud_container` exclu) et, si `core/backup_sources.py`
  existe (brique 17), par les conteneurs des sources déclarées. Saisie libre possible.
- **Compte** (brique 11) : détermine le rôle `-U` et le mode de mot de passe. Chip 🔑 / `$VAR`
  comme sur la page Sauvegardes.

Changer l'un des deux ne déclenche **aucune** requête : un bouton « Se connecter / actualiser »
lance la lecture. Rien ne s'exécute au simple affichage de la page (mêmes principes que le
reste de l'appli : pas de rafraîchissement automatique sur une page d'administration).

## À livrer

### 1. `core/postgres_admin.py` — constructeurs de commandes (pur, sans Qt)

Aucun widget, entièrement testable. Reprend l'enveloppe `docker exec` de `modules/backups.py`
(`_pg_exec`, `_pg_user_flag`) — **factoriser** : déplacer ces helpers ici et les réimporter
depuis `backups.py`, sans changer leur comportement (les tests existants doivent rester verts).

```python
def build_psql_query_cmd(conteneur, user, sql, *, base="postgres",
                         with_password=False, password_env="") -> str
```

- Sortie **exploitable machine** : `psql -X -A -F '\x1f' -R '\x1e' -t -v ON_ERROR_STOP=1 -c <sql>`
  (séparateurs ASCII unit/record : jamais présents dans des noms d'objet, contrairement à `|`).
- `-X` (pas de `.psqlrc`), `ON_ERROR_STOP=1` (code retour fiable), `-t` (pas d'en-tête : les
  colonnes sont connues côté appli, c'est le contrat de chaque requête).
- Le SQL vient **exclusivement** du catalogue interne (§2) : jamais d'une saisie utilisateur
  concaténée. Les rares valeurs variables (nom de base, nom de rôle) sont validées puis
  **quotées** par les helpers ci-dessous.

Helpers de quoting, à écrire et tester explicitement :

- `quote_ident(nom)` : `"` doublés, encadrement par `"` — identifiants SQL.
- `quote_literal(valeur)` : `'` doublés — chaînes SQL.
- `valider_nom_objet(nom) -> str | None` : refuse tout ce qui n'est pas
  `[a-z_][a-z0-9_]{0,62}` (message français). C'est la **première** barrière ; le quoting est
  la seconde. Les deux sont obligatoires.

`parse_resultat(sortie) -> list[list[str]]` : découpe `\x1e` puis `\x1f`, ignore la dernière
ligne vide, remplace la chaîne vide d'un NULL par `""` (l'UI affichera « — »).

### 2. `postgres_fiches.py` — le contenu pédagogique, en donnée

À la racine (comme les futurs `parcours/*.py` de la brique 12) : le contenu est de la
**donnée contribuable**, jamais du texte noyé dans le code des widgets.

```python
@dataclass(frozen=True)
class Fiche:
    fiche_id: str
    titre: str
    texte: str        # markdown : le POURQUOI d'abord, puis quand/comment, puis les pièges

@dataclass(frozen=True)
class Requete:
    requete_id: str
    libelle: str          # texte du bouton
    sql: str              # gabarit ; les trous sont des {ident} / {litteral} nommés
    colonnes: tuple[str, ...]
    fiche_id: str = ""
    ecriture: bool = False    # → confirm_action obligatoire
```

Fiches minimales à écrire (français, ton « débutant qui veut comprendre », 5-15 lignes) :

- `base_vs_schema` — **une base ≠ un schéma**. Une base est un univers isolé (on s'y connecte,
  on ne fait pas de jointure entre deux bases) ; un schéma est un tiroir DANS une base
  (`public` par défaut), qui sert à ranger et à donner des droits par groupe de tables.
  Conséquence concrète : « une base par application » est la règle ; multiplier les schémas
  sert à organiser une même application.
- `roles_moindre_privilege` — **pourquoi un rôle qui ne peut pas tout faire**. Le rôle
  `postgres` est superutilisateur : une appli qui s'y connecte peut, en cas de faille (injection
  SQL) ou d'erreur humaine, supprimer n'importe quoi, y compris d'autres bases. Un rôle
  propriétaire de sa seule base limite le rayon d'explosion, et rend les sauvegardes/restaurations
  lisibles (on sait à qui appartient quoi). Mentionner `LOGIN` vs `NOLOGIN`, `CREATEDB`,
  `SUPERUSER` (à ne pas donner).
- `vacuum` — MVCC en deux phrases : un `UPDATE`/`DELETE` ne libère pas la place, il laisse des
  lignes mortes ; `VACUUM` les recycle, `ANALYZE` remet à jour les statistiques du planificateur.
  L'autovacuum fait déjà ce travail : un VACUUM manuel est un dépannage, pas une routine.
- `vacuum_full` — pourquoi il n'est **pas** proposé : `ACCESS EXCLUSIVE`, l'appli est à l'arrêt
  le temps de l'opération, et il faut le double de la place disque. Le geste existe, il se fait
  en connaissance de cause depuis la Console.
- `connexions` — `max_connections`, ce qu'est une session `idle in transaction` et pourquoi
  c'est le symptôme n°1 d'un bug applicatif (elle bloque le VACUUM et garde des verrous).
- `taille_bases` — taille sur disque ≠ volume de données (index, lignes mortes, WAL).
- `cache_hit` — ce que mesure le ratio, pourquoi un ratio bas ~ mémoire insuffisante, et
  pourquoi 99 % sur un serveur inactif ne prouve rien.
- `extensions` — ce qu'est une extension (`pg_stat_statements`, `pgcrypto`…), pourquoi elle
  s'installe par base.
- `pourquoi_pas_ici` — la fiche de l'encart « Pour aller plus loin » (§4).

### 3. Page `modules/postgres.py` — `PageDef(page_id="postgres", …)`

Ajouter `"postgres"` à `MODULE_IDS` dans `ui/main_window.py` (seule modification hors module,
prévue par le registre). Ordre : juste après `sante`.

Chaque volet est une carte repliable ; chaque bouton d'action a, à côté, un bouton **« ? »**
qui déplie sa fiche (`postgres_fiches`). Aucun texte pédagogique en dur dans ce fichier.

**Volet A — Vue d'ensemble** (lecture)
Version du serveur, uptime du cluster (`pg_postmaster_start_time()`), taille totale,
connexions utilisées / `max_connections`, ratio de cache. Présentation en chips/tuiles avec
la fiche associée à chaque chiffre. Une seule requête composite.

**Volet B — Bases** (lecture)
Tableau : nom, propriétaire, encodage, taille (`pg_size_pretty(pg_database_size(...))`),
connexions actives. Sélectionner une base déplie :

- ses **schémas** (avec la fiche `base_vs_schema`),
- ses 15 plus grosses **tables** (schéma, table, taille, `n_live_tup`, `n_dead_tup` — fiche
  `vacuum`),
- ses **extensions** installées.

**Volet C — Activité** (lecture + une action sensible)
`pg_stat_activity` : pid, base, rôle, état, durée, requête (tronquée à 200 caractères à
l'affichage). Tri par durée décroissante ; les sessions `idle in transaction` de plus de
5 minutes sont mises en évidence (chip d'avertissement + fiche `connexions`).
Action **« Interrompre cette session »** (`pg_terminate_backend(<pid>)`) : `confirm_action`
affichant la commande exacte, le pid, la base et la requête concernée. Interdit sur son propre
pid et sur les processus système (`backend_type <> 'client backend'` → bouton grisé).

**Volet D — Entretien** (écritures, chacune `confirm_action`)
`ANALYZE <base>`, `VACUUM (ANALYZE) <base>`, `REINDEX DATABASE <base>` — sur la base
sélectionnée, avec la durée d'exécution affichée à la fin. Chacun sa fiche. `VACUUM FULL`
n'est **pas** proposé : à sa place, un texte (fiche `vacuum_full`) explique pourquoi.

**Volet E — Créer** (écritures de base, dialogues d'arguments)

1. **Créer une base** — dialogue : nom (validé par `valider_nom_objet`), propriétaire (combo
   des rôles existants, défaut = le compte courant), encodage figé `UTF8`. Texte du dialogue :
   fiche `base_vs_schema` en résumé. SQL : `CREATE DATABASE <ident> OWNER <ident> ENCODING 'UTF8'`.
2. **Créer un rôle applicatif** — dialogue : nom, mot de passe (deux champs de saisie,
   confirmation), cases `LOGIN` (cochée), `CREATEDB` (décochée). **Pas de case `SUPERUSER`** :
   à la place, une ligne de la fiche `roles_moindre_privilege` explique pourquoi elle n'existe
   pas dans l'appli. SQL : `CREATE ROLE <ident> LOGIN PASSWORD <litteral>`.
3. **Donner à un rôle les droits sur une base** — dialogue : rôle + base ; exécute
   `ALTER DATABASE <b> OWNER TO <r>` **ou** `GRANT ALL PRIVILEGES ON DATABASE <b> TO <r>`
   (choix expliqué dans la fiche : propriétaire = contrôle total y compris suppression ;
   `GRANT` = usage sans possession).

**Le mot de passe d'un nouveau rôle est un secret** : il suit exactement le mécanisme des
briques 10/11 — le SQL complet est envoyé par **stdin** (`docker exec -i … psql -X -f -`,
secret passé via `input_data`), jamais en argument de commande. Conséquences à respecter :
le journal enregistre la commande `docker exec -i … psql -X -f -` (sans le SQL), et
`confirm_action` affiche le SQL avec le mot de passe **masqué** (`PASSWORD '••••••'`).
Le mot de passe n'est **ni stocké, ni proposé au coffre** par cette page : un message final
rappelle de le noter et, s'il doit servir aux sauvegardes, de créer le compte correspondant
(brique 11) ou d'utiliser `mdp_env`.

### 4. Encart permanent « Pour aller plus loin »

En bas de page, toujours visible (fiche `pourquoi_pas_ici`) :

> Cette page couvre le quotidien : regarder, comprendre, entretenir, créer le strict
> nécessaire. Pour de la vraie administration, il existe des outils faits pour ça :
> **pgAdmin** (interface web complète), **DBeaver** (client de bureau, multi-SGBD),
> **psql** (la référence en ligne de commande, déjà accessible depuis la page Console),
> **pg_stat_statements** / **pgHero** pour la performance.

Avec la mention qu'un **parcours d'installation dédié** (moteur de la brique 12 : étapes
idempotentes, explication avant chaque commande) posera ces outils proprement — brique
ultérieure, hors périmètre ici.

## Ce qu'on refuse — et qu'on explique

Chaque refus doit être **visible et motivé** dans l'interface, jamais une absence silencieuse :

| Geste absent | Explication affichée |
|---|---|
| `DROP DATABASE` / `DROP ROLE` | destruction irréversible ; l'appli ne supprime pas de données (règle générale du projet) |
| `VACUUM FULL` | verrou exclusif + double espace disque (fiche `vacuum_full`) |
| `SUPERUSER` à la création d'un rôle | contraire au moindre privilège (fiche `roles_moindre_privilege`) |
| SQL libre | ce n'est pas le rôle de la page → Console (brique 11) ou psql |
| `UPDATE` / `DELETE` sur des données | l'appli administre le contenant, jamais le contenu |

## Config

**Aucune nouvelle clé.** Le conteneur et le compte sont choisis dans la page (mémorisés dans
`QSettings` comme les autres sélections d'interface, pas dans `config.json`).

## Fixtures (mode `--fake`)

Une fixture par requête du catalogue, pour que rien n'explose au parsing et que
`--fake --smoke` passe (obligation minimale, `CLAUDE.md` §Mode fake). Données crédibles
(cluster `postgres-metier` : bases `metier`, `postgres`, `template1`) :

- `pg_apercu.txt` (volet A), `pg_bases.txt`, `pg_schemas.txt`, `pg_tables.txt` (dont une table
  avec beaucoup de `n_dead_tup`), `pg_extensions.txt`, `pg_activite.txt` (dont une session
  `idle in transaction` de 12 minutes, et un `backend_type` système),
- `pg_terminate.txt`, `pg_analyze.txt`, `pg_vacuum.txt`, `pg_reindex.txt`,
- `pg_create_db.txt`, `pg_create_role.txt`, `pg_grant.txt`.

Les sorties respectent les séparateurs `\x1f` / `\x1e` du contrat (§1). Ajouter les entrées
regex correspondantes dans la table de `FakeSshService` (`core/fake_fixtures.py`), en les
plaçant **après** les regex Postgres existantes pour ne pas les capter.

Ces fixtures servent aussi de **jeu de test pour `parse_resultat`** : au moins une d'entre elles
est lue par `pytest` (valeur contenant un espace, NULL, ligne unique) — c'est ce qui les rend
rentables au-delà de la démo.

## Tests — `tests/test_postgres_admin.py`

- `quote_ident` / `quote_literal` : doublement correct des guillemets et apostrophes ;
  `valider_nom_objet` refuse espace, `;`, `--`, majuscule initiale interdite, nom > 63.
- `build_psql_query_cmd` : présence de `-X`, `ON_ERROR_STOP=1`, des séparateurs ; les trois
  modes de mot de passe (aucun / `mdp_env` / stdin) — **aucune valeur de secret dans la
  chaîne de commande** dans les trois cas.
- `parse_resultat` : sortie vide, une ligne, plusieurs lignes, valeur contenant un espace,
  NULL.
- Génération des SQL d'écriture : nom malveillant (`toto"; DROP DATABASE x; --`) refusé par la
  validation **et** neutralisé par le quoting ; `CREATE ROLE` ne contient jamais `SUPERUSER`.
- Le catalogue `postgres_fiches` : chaque `Requete.fiche_id` non vide référence une `Fiche`
  existante ; toute requête `ecriture=True` a une fiche (garantit qu'on n'ajoute pas une
  action sans l'expliquer).
- Vérifier qu'aucune commande interdite (`rm -r`, `prune`, `DROP`) n'est produite par le
  module.

Pas de test de widget Qt (convention du projet). Les tests existants de `modules/backups.py`
doivent rester verts après la factorisation des helpers `docker exec`.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- En `--fake` : la page « Postgres » apparaît dans la barre latérale ; « Se connecter »
  remplit la vue d'ensemble ; on parcourt bases → tables → extensions ; l'activité met en
  évidence la session `idle in transaction` ; « Interrompre » demande confirmation avec le pid
  et la requête ; `VACUUM (ANALYZE)` demande confirmation et affiche sa durée ; créer la base
  `demo` et le rôle `demo_app` déroule les deux dialogues, avec le mot de passe masqué dans la
  confirmation.
- Chaque bouton a son « ? » et sa fiche ; l'encart « Pour aller plus loin » est visible.
- Le journal ne contient **aucun** mot de passe (vérifier après création d'un rôle).

## Hors périmètre

- Parcours d'installation de pgAdmin / DBeaver / pg_stat_statements (brique ultérieure sur le
  moteur 12).
- Réplication (brique 19), sauvegardes et dumps (briques 04/15/17), restauration (brique 20).
- Édition de `postgresql.conf` / `pg_hba.conf`, gestion des WAL, `pg_upgrade`.
- Suppression d'objets, modification de données, SQL libre, extensions installées depuis
  l'appli.
