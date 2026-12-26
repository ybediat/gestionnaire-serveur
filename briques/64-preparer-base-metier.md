# Brique 64 — Préparer une base pour une application métier

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Étend la **21** (page Postgres, `core/postgres_admin.py`, `postgres_fiches.py`).
> Touche la **11/17** en un seul point : la déclaration facultative du compte créé.
>
> Besoin né en usage réel le 29/08/2026, signalé par Yannis : « je peux créer une base
> et un rôle, c'est bien. Mais si j'ai besoin d'initialiser correctement ma base avant
> de lancer mon logiciel métier, je suis obligé d'installer un gestionnaire de base qui
> va me servir une fois. »

## Le vrai trou

La page **savait déjà** rendre un rôle propriétaire d'une base — dialogue « Créer une
base… » (champ *Propriétaire*) et bouton « Donner des droits sur une base… »
(`ALTER DATABASE … OWNER TO`). Le geste existait ; il était rangé sous un libellé qui ne
le disait pas, **et il ne suffit pas**.

Ce qui manquait vraiment :

| Manque | Conséquence |
|---|---|
| `CREATE SCHEMA … AUTHORIZATION` | impossible de préparer un schéma applicatif |
| `GRANT` sur un schéma / ses tables | un second rôle ne voit rien |
| `ALTER DEFAULT PRIVILEGES` | le compte perd les tables **créées après** le GRANT |
| `ALTER ROLE … PASSWORD` | mot de passe perdu ⇒ il fallait recréer le rôle |
| `CREATE EXTENSION` | la page **listait** les extensions sans pouvoir en poser une |
| l'enchaînement | quatre dialogues séparés là où c'est **une** recette |

## Ce que la brique ajoute

### 1. Volet « Préparer une application » (déplié par défaut)

Le laisser replié revenait à le cacher : c'est le geste pour lequel on ouvre cette page
le jour où l'on installe un logiciel métier.

- **« Préparer une base pour une application… »** — un formulaire, un script montré en
  entier avant exécution : `CREATE ROLE` → `CREATE DATABASE … OWNER` → `\c` → schéma et
  droits → extensions. Options : schéma `public` ou schéma dédié, fermeture de la base
  aux autres rôles (`REVOKE … FROM PUBLIC`), extensions à cocher.
- **« Ajouter un compte en lecture seule… »** — la recette du second rôle : `CONNECT` +
  `USAGE` + `SELECT ON ALL TABLES` + **`ALTER DEFAULT PRIVILEGES`**, le quatrième ordre
  que tout le monde oublie.

Écran de fin (`_BilanPreparationDialog`) : les paramètres à recopier dans le logiciel
métier, d'où s'y connecter (réseau Docker / tunnel SSH de la 19, jamais un 5432 ouvert
sur la box), le rappel de déclarer la base dans **Sauvegardes → Sources**, et une case à
cocher — la seule chose que l'appli puisse retenir du mot de passe qu'elle vient de
créer.

### 2. Volet « Créer » étendu (3 gestes → 7)

Ajoutés : « Changer le mot de passe d'un rôle… » (niveau cluster) puis, **dans la base
sélectionnée**, « Créer un schéma… », « Donner des droits sur un schéma… » (4 niveaux :
propriétaire / création / écriture / lecture), « Installer une extension… ».

### 3. Cinq fiches

`preparer_base`, `schema_public` (le changement de PostgreSQL 15), `privileges_par_defaut`
(le `GRANT` qui oublie les tables de demain), `extensions_de_confiance` (*trusted* vs
superutilisateur), `mot_de_passe_role`. Un bouton sans fiche est un bug : c'est testé.

## Décisions de conception

**Tout passe par un script sur l'entrée standard, jamais par `-c`.** Ce n'est pas du
style : `CREATE DATABASE` ne peut pas s'exécuter dans un bloc de transaction, or
`psql -c "a; b"` envoie ses ordres en **une seule** transaction implicite. Conséquence
assumée et déjà connue de la brique 21 : ces gestes sont indisponibles pour un compte
dont le mot de passe occupe stdin — l'avertissement existant est étendu à tous.
**Aucune fixture `--fake` nouvelle** : l'entrée `ON_ERROR_STOP=1 -f -` les couvre toutes
(vérifié par un test, pas supposé).

**Le `\c` est nécessaire, et il est pédagogique.** Une base est un univers isolé : on ne
crée pas un schéma dedans depuis `postgres`. `assembler_script` n'ajoute jamais de « ; »
à une méta-commande psql — l'ajouter ferait échouer psql avec un message
incompréhensible.

**Le propriétaire est LU, jamais saisi.** `ALTER DEFAULT PRIVILEGES FOR ROLE` désigne le
rôle qui **créera** les futures tables, pas le bénéficiaire. Se tromper produit une
commande qui réussit et ne sert à rien. `proprietaire_de` le prend dans le tableau déjà
affiché (bases et schémas mettent tous deux le propriétaire en colonne 2).

**Refus préalable d'un nom déjà pris.** L'appli ne supprimant jamais rien, un script qui
échouerait à mi-course sur un « already exists » laisserait un rôle créé sans sa base,
sans rien pour rattraper. `motif_nom_pris` refuse avant d'avoir commencé.

**Nouveau refus, visible dans « Ce que cette page ne fait pas » : le mot de passe d'un
rôle superutilisateur.** Il ne vit pas qu'à un endroit — il est aussi dans le
`POSTGRES_PASSWORD` du `.env` du compose. Le changer en SQL seulement désynchronise les
deux sans aucune erreur, et la casse n'apparaît qu'au redémarrage suivant. Deux
barrières : les superutilisateurs ne sont pas dans la liste (`roles_modifiables`), et
`motif_refus_mot_de_passe` revérifie après le dialogue.

**Liste blanche d'extensions, en donnée.** Le critère est « **de confiance** »
(*trusted*, PostgreSQL 13+) : celles que le propriétaire d'une base installe sans être
superutilisateur. `postgis` et `pg_stat_statements` sont **expliquées** dans la fiche
plutôt qu'offertes. Un nom d'extension n'est pas un nom d'objet (`uuid-ossp` a un tiret,
que `valider_nom_objet` refuse à juste titre) : d'où `valider_nom_extension`, toujours
suivi de `quote_ident` — les deux barrières restent en place.

**Bug latent corrigé au passage.** `_set_actions_enabled` appelait `_identifiants()`,
qui peut ouvrir un dialogue de saisie de mot de passe ; comme elle est appelée à chaque
changement de sélection dans l'arbre des bases, l'invite pouvait surgir sur un simple
clic de liste. Le verdict se lit désormais sur le compte déclaré (`_script_indisponible`),
sans rien demander.

## Bug de fond découvert en test réel, corrigé ici (29/08/2026)

Un essai réel a montré qu'un rôle `metier_user` n'apparaissait pas dans le sélecteur du geste
« Donner des droits sur une base… ». Cause : **`docker exec` sans `-i`** dans
`build_psql_script_cmd` — bug présent depuis la **brique 21**.

`pg_exec` posait `-i` uniquement dans la branche « mot de passe sur stdin », parce que
c'est là qu'un secret transitait. Or `psql -f -` lit **son SQL** sur stdin lui aussi.
Sans `-i`, `docker exec` ne transmet rien au conteneur : psql lit une entrée vide,
n'exécute aucun ordre… **et sort en code 0**. L'appli affichait donc « Rôle « X » créé »
sans qu'aucun rôle n'existe. Le pire genre de panne : celle qui se félicite.

Trois corrections, parce qu'une seule aurait laissé le piège ouvert :

1. **`pg_exec` sépare les deux questions** — `with_password` (d'où vient le secret) et
   `stdin_ouvert` (faut-il ouvrir l'entrée standard). Règle : `-i` dès que quelque chose
   doit atteindre stdin du conteneur, secret **ou** script.
2. **Un filet au retour** (`script_sans_effet`) — psql écrit une étiquette par ordre
   exécuté ; une sortie vide sur un code 0 veut dire que le script n'est jamais arrivé.
   La page le dit désormais au lieu d'annoncer une réussite.
3. **La fixture `--fake` du chemin script ne peut plus être vide** — elle l'était
   (`("ON_ERROR_STOP=1 -f -", "", 0)`), ce qui aurait fait échouer en simulation ce qui
   réussit en vrai. Nouveau `fixtures/psql_script.txt`, et un test vérifie qu'elle n'est
   pas vide.

`_creer_role` (brique 21) avait sa **propre copie** du montage `run_async` : c'est elle
qui portait le bug, et elle échappait par construction à tout filet posé ailleurs. Elle
passe maintenant par `_executer_script`, chemin unique de la page. Les libellés
d'historique de la 21 sont préservés (paramètre `echec`).

**Leçon générale, valable hors Postgres** : un code retour de 0 ne prouve rien quand le
programme n'a rien lu. Tout constructeur de commande qui alimente `docker exec` par
`input_data` doit porter `-i` — vérifié pour Maria/Mongo/Redis/Influx (aucun ne lit
stdin) et pour les écritures de compose de la Restauration (`cat >` sur l'hôte, pas dans
un conteneur).

## Dialogues défilants (signalé le 30/08/2026)

Yannis : « quand on déploie les explications, ça sort de l'écran sur mon écran
gigantesque ». Vrai, et pire que cosmétique — les boutons « Continuer… » / « Annuler »
partaient avec, donc **la fiche qu'on ouvrait pour comprendre rendait le formulaire
impossible à valider**. Un dialogue à layout simple grandit avec son contenu : la taille
de l'écran n'y change rien.

Corrigé pour **les 10 dialogues de la page**, ceux de la brique 21 compris (leur fiche
est dépliée d'office, ils avaient le problème dès l'ouverture) :

- `_dialogue_defilant` — le corps vit dans un `QScrollArea` (taille minimale petite :
  quoi qu'on déplie, le dialogue ne grandit plus), les boutons sont posés **hors** de
  cette zone par `_terminer_dialogue`, donc toujours atteignables ;
- la hauteur d'ouverture est **mesurée** sur le contenu replié, pas écrite en dur : une
  constante par dialogue devient fausse à la première retouche de texte, et le symptôme
  (barre de défilement dès l'ouverture, ou grand vide sous le formulaire) ne se voit pas
  en relisant du code. Bornée par `availableGeometry` de l'écran réel ;
- **piège rencontré** : `sizeHint()` seul sous-estime tout ce qui revient à la ligne — il
  est calculé pour la largeur que le widget *préférerait*, pas pour celle qu'on lui
  impose. Trois dialogues « rentraient » sur le papier et débordaient à l'écran. C'est
  `layout().heightForWidth(largeur)` qui pose la bonne question.

Vérifié hors écran sur les 10 dialogues (pytest n'instancie aucun widget) : hauteur
identique fiches repliées et dépliées — la preuve que la croissance a disparu — boutons
dans le cadre, et rien ne défile inutilement à l'ouverture.

## Ce qu'on continue de refuser

`DROP`, `SUPERUSER`, SQL libre, `VACUUM FULL`, toute modification de données — et la
création des tables elles-mêmes, qui est le travail du logiciel métier, pas le nôtre.

## Critères d'acceptation

- [x] `pytest` vert, **code de sortie 0** — 1997 tests
- [x] `python main.py --fake --smoke` code 0
- [x] Aucune fixture nouvelle, et un test le prouve
- [x] Les 7 dialogues instanciés hors écran (`QT_QPA_PLATFORM=offscreen`), comme la 56 :
      pytest n'instancie aucun widget par convention
- [x] Chaque geste ajouté pointe une fiche existante de plus de 300 caractères
- [x] Aucun ordre produit ne contient `DROP`, `TRUNCATE` ni `SUPERUSER`
- [x] Le mot de passe n'apparaît jamais dans le script affiché par `confirm_action`
