# Brique 74 — Emporter une application d'un serveur à l'autre

**Origine** : Yannis, 06/09/2026, après avoir migré son WordPress du serveur A vers le serveur B
à la main, clé USB comprise : « j'aurais juste besoin d'un bouton qui copie le contenu d'un
conteneur sur une clé USB et me permet de restaurer après avoir recréé le conteneur ailleurs.
Mais on l'a presque avec nos briques de sauvegarde et de restauration. »

Il a raison : l'essentiel existait. Ce qui manquait tenait en trois trous, tous rencontrés
pendant sa migration.

## Ce qui manquait

**1. Le `.env` ne voyageait pas avec les données.** Il n'existait que dans l'archive
« Configuration » (brique 30), qui couvre *tout le serveur* et ne se réapplique jamais
automatiquement. Or sans lui la migration est cassée d'avance : un dump `--all-databases`
transporte les **comptes de la base du serveur d'origine**, face auxquels le `.env` régénéré à
l'installation sur la machine d'arrivée ne correspond plus — « erreur d'établissement de
connexion à la base de données ». Effet de bord moins visible du même écart : les futures
sauvegardes de la machine d'arrivée échouent elles aussi, l'appli dumpant en lisant
`$MYSQL_ROOT_PASSWORD` dans le conteneur.

**2. Le paquet ne se décrivait pas lui-même.** Ce que sont ces fichiers — quel conteneur, quel
dossier de `tar`, quel moteur de base — ne vivait que dans le `backup_sources.json` du serveur
d'**origine**. Sur la machine d'arrivée, il fallait le redeviner à la main, et la page
Restauration refuse (à raison, depuis la brique 73) de restaurer vers une source non déclarée.

**3. Rien ne s'appelait « importer ».** Le geste naturel, face à un support, est l'inverse de
celui de la page Restauration : « voilà une clé, dis-moi ce qu'il y a dessus ».

## Le paquet : un dossier, pas une archive unique

`<support>/<id>/` contient quatre fichiers, dont deux ne sont pas nouveaux :

| Fichier | Origine |
|---|---|
| `<id>_<ts>.tar.gz` | les données — commande de la brique 17, inchangée |
| `all_<ts>.sql.gz` / `maria-all_<ts>.sql.gz` / … | le dump — commande inchangée |
| `<id>_<ts>.stack.tar.gz` | **nouveau** : les fichiers de la stack (`core.backup_config.build_archive_stack_cmd`) |
| `<id>_<ts>.manifest.json` | **nouveau** : la carte d'identité (`core/paquet_app.py`) |

Le dossier plutôt que l'archive unique : chaque fichier reste restaurable **tel quel** par les
chemins existants une fois recopié dans la destination, sans dépaquetage côté serveur — donc
sans dossier temporaire ni `rm -r` (interdit par CLAUDE.md).

**L'archive de stack ne suit PAS la liste blanche `NOMS_FICHIERS_STACK`** de la brique 30, et
c'est délibéré : elle prend **tous les fichiers ordinaires à la racine du dossier de la stack**
(`find <nom> -maxdepth 1 -type f`). La liste blanche existe parce que l'archive de la 30 balaie
*tous* les dossiers de stacks et ne doit pas ramasser leurs données ; ici on vise UNE stack
connue, et ce qu'il faut pour la remonter ailleurs ne se limite pas aux composes — le
`uploads.ini` monté par WordPress (brique 70) en fait partie, et la liste blanche le perdrait.
`-maxdepth 1 -type f` exclut par **construction** tout dossier de données (`data/`, `db/`, quel
que soit son nom), ce qui est la seule garantie qui compte. Code **3** si aucun fichier n'est
trouvé : une archive vide qui réussit serait exactement le « faux truc de sauvegarde » traqué
par la brique 73.

**Le dossier de la stack n'est jamais deviné** : il est lu sur le conteneur, dans le label que
Docker Compose y écrit lui-même (`com.docker.compose.project.working_dir`). Dossier renommé,
`container_name` qui ne ressemble pas au dossier, stack posée à la main : tous les cas tombent
juste — ou rendent un champ vide, et l'appli demande, plutôt que d'archiver un chemin inventé.

**Aucun secret dans le manifeste** : il porte la source telle que `backup_sources.en_dict` la
sérialise (des NOMS de variables d'environnement, jamais leurs valeurs), des noms de conteneurs
et des tags d'images. Les secrets sont dans l'archive de stack — d'où l'avertissement de la
brique 30, affiché une fois à l'export.

## Les deux boutons

**Sur A — page Sauvegardes, sous « Sauvegarder cette source » : « Emporter cette application… »**
Scanne les disques du serveur, exclut son disque système et propose une liste lisible des seuls
supports USB/amovibles (modèle, taille, état et chiffrement). Le dialogue explique ce que
« monter » veut dire : l'utilisateur ne saisit plus aucun chemin. Un support libre est monté
temporairement dans `transport_dir`, **volontairement distinct de la destination de sauvegarde**
— monter une clé sur le point de montage du disque de sauvegarde le masque, et l'appli écrit
alors ses sauvegardes sur la clé sans que rien ne le dise : vécu le 06/09/2026. FAT, exFAT et
NTFS sont montés avec l'identité du compte SSH ; LUKS demande sa phrase secrète masquée. Puis
vient la séquence de la brique 17, plus l'archive de stack et le manifeste. `findmnt` confirme
le périphérique et le système de fichiers réels. Un support monté par l'assistant est démonté
(et reverrouillé si nécessaire) même après un échec ; un support déjà monté est laissé en place.
Si le disque contient plusieurs partitions, un second choix les présente avec leur format,
taille et point de montage : aucune « première partition » n'est choisie arbitrairement.
L'identité du périphérique est revérifiée avant chaque fichier produit. Chaque export écrit aussi
des empreintes SHA-256 et les relit immédiatement ; un paquet incomplet ou corrompu échoue avant
d'être annoncé comme terminé.

**Sur B — page Restauration : « Importer une application depuis un support… »**
Utilise le même sélecteur guidé que l'export : scan des supports externes, exclusion du disque
système, explication du montage, prise en charge clair/LUKS et aucune saisie de chemin. Un support
libre est monté temporairement dans `transport_dir`, conservé pendant toute la copie puis démonté
et reverrouillé même après une erreur ou une annulation ; un support déjà monté reste en place.
L'assistant lit ensuite les manifestes du support, montre ce que contient le paquet (application, date, serveur
d'origine, images d'origine) et les pièges qui s'appliquent à CE paquet, puis, après
confirmation, trois gestes et trois seulement :

1. **copier** les fichiers dans `<destination>/<id>/` — à partir de là, la page les traite
   exactement comme les siens (la cible d'une restauration vient de ce dossier, brique 73). `cp`
   et non `mv` : le support garde son exemplaire, souvent le seul autre qui existe ;
2. **déclarer** la source ici, avec les noms de conteneurs **résolus pour cette machine**
   (`couverture_sauvegarde.resoudre`, brique 53 : `wordpress` → `wordpress-wordpress-1`) ;
3. **remettre en place** compose et `.env` d'origine, chaque fichier existant d'abord copié en
   `<fichier>.bak-<ts>` (même filet que la brique 70) et `tar` ne visant qu'un membre nommé
   (même garde que la brique 52 : rien ne peut sortir de `stacks_dir`).

Avant ces gestes, l'import refuse les identifiants et noms de fichiers qui pourraient sortir du
dossier du paquet, les liens symboliques, les archives de stack contenant un chemin `..` ou un
type spécial, les empreintes SHA-256 fausses et un disque destinataire externe absent. Les copies
passent par un fichier caché `.import-part` puis un renommage atomique, sans écraser une sauvegarde
du même nom. Enfin, la source n'est inscrite dans `backup_sources.json` qu'après la réussite des
copies et de l'extraction : une copie interrompue ne laisse plus de source fantôme. Le nettoyage
du support est suivi séparément ; s'il échoue après un import réussi, l'interface confirme
l'import mais interdit clairement de débrancher le disque au lieu d'annoncer un faux échec global.

**Ce que l'import ne fait pas : démarrer la stack.** Décision de Yannis : selon l'application,
c'est un moment sensible, qui se fait dans Dockge, à l'œil. L'import s'arrête donc à « les
fichiers sont là, la source est déclarée », et dit la suite dans l'ordre — démarrer dans Dockge,
puis restaurer données et base depuis cette page, avec toutes les gardes de la brique 20.

## Les trois pièges, dits au moment où ils comptent

Pas une page de documentation : `paquet_app.alertes_migration` ne rend que ceux qui s'appliquent
au paquet ouvert — **image différente** entre origine et arrivée (un dump MariaDB 11 ne se
restaure pas dans un MariaDB 10 : le manifeste porte les tags, donc on le dit AVANT),
**comptes de la base** qui viennent de l'origine (d'où le `.env` dans le paquet), et **adresse
du site stockée dans la base** (`wp_options.siteurl`/`home` pour WordPress). Aucun n'est
bloquant : ce sont des faits, pas des interdictions.

## Réutilisation, pas de duplication

- `backup_sources.depuis_dict` / `en_dict` : extraites de `charger`/`enregistrer` — le registre
  et le manifeste sont lus par le **même** code, ils ne peuvent donc pas diverger.
- `backup_sources.conteneurs_requis` : remontée depuis `couverture_sauvegarde.py`, qui la
  délègue désormais. C'est une propriété de la source : sa place est auprès d'elle.
- Toutes les commandes de sauvegarde/restauration/résolution de noms sont celles des briques
  17, 20, 30, 52, 53 et 73.

## Critères d'acceptation

- `pytest` vert (code 0) et `python main.py --fake --smoke` code 0.
- Un manifeste écrit puis relu rend une source **identique** (test).
- L'archive de stack ne contient jamais un dossier de données (vérifié sur un arbre réel : les
  3 fichiers de configuration, ni `data/` ni `db/`), et sort en 3 sur un dossier sans fichier.
- Toute commande nouvelle a sa fixture `--fake` (9 vérifiées, code 0).

## Reste ouvert

- **À valider sur le vrai serveur** : l'aller-retour complet A → clé → B.
- ~~`build_extraire_stack_cmd` (brique 52) extrait sans `sudo`~~ — **corrigé dans la foulée, à
  la demande de Yannis**. La reconstruction automatique écrivait sous `stacks_dir` sans droits
  root, alors que les parcours y écrivent en root : elle ne pouvait donc réussir que sur un
  compte root, et échouait sur sa toute PREMIÈRE stack dans le cas nominal (règle « Le compte
  SSH n'est pas root »). Trois changements : `avec_sudo=True` par défaut sur la commande ; le
  mot de passe demandé par `amorcer_sudo` **avant** la série (une invite au milieu d'une
  reconstruction déjà entamée est le pire moment) ; et toutes les extractions préparées d'un
  coup dans `_lancer_reconstruction`, pour qu'aucun dialogue ne puisse surgir en cours de
  route. Le `docker compose up -d` qui suit reste sans `sudo` : le groupe `docker` suffit, et
  les fichiers extraits gardent le mode qu'ils avaient (0644, écrits par un `sudo sh -c` sous
  umask 022), donc lisibles par le compte SSH — vérifié.
- Le paquet ne transporte pas l'hôte proxy NPM ni le moniteur Kuma de l'application : ils se
  recréent sur la machine d'arrivée, et la fiche « Retirer un service » (brique 67) liste déjà
  ces traces. À relier si le besoin se confirme.
