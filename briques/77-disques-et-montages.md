# Brique 77 — Disques et montages (onglet Stockage du tableau de bord)

> Demandée par Yannis le 27/09/2026 : « je gère un serveur Oracle, j'ai ma VM avec un disque
> + 2 disques, un de sauvegarde et un de données. Celui de sauvegarde je le gère avec ma page
> Sauvegardes, mais l'autre je le gère à la main. Pour une appli de débutant, c'est pas génial :
> je devrais pouvoir contrôler mes montages — en gardant la philosophie de l'appli, où le but
> c'est que les gens apprennent, mais aussi les assister sur les tâches. »
>
> Cadrée le même jour. Arbitrages de Yannis : formatage **d'un disque vierge seulement**,
> `/etc/fstab` **écrit par l'appli avec garde-fous**, placement **en tête de l'onglet
> Stockage**, périmètre étendu à **« explorer le contenu »** et **« qui utilise ce disque »**.
> Écartés pour cette brique : l'agrandissement après extension du volume, et la fiche
> Oracle/iSCSI (voir « Suites possibles »).

## Pourquoi

L'appli sait gérer UN disque en plus du système : celui de sauvegarde (brique 10, page
Sauvegardes → Destination). Tout autre disque (un volume de données Oracle, un second SSD
interne) reste invisible : on ne voit ni qu'il existe, ni s'il est monté, ni surtout **s'il
sera encore monté après le prochain redémarrage**. Or c'est là que le débutant se fait piéger,
dans les deux sens :

- **monté à la main, jamais déclaré** : tout marche… jusqu'au redémarrage. Les applications
  qui écrivaient dans `/mnt/donnees` écrivent désormais dans le dossier vide du disque
  système, qui se remplit en silence — et les données « disparaissent » ;
- **déclaré dans `/etc/fstab`, mais mal** : désigné par `/dev/sdc` (un nom qui peut changer
  d'un démarrage à l'autre) ou sans `nofail`. Si le disque manque ou change de nom au
  démarrage, Ubuntu s'arrête en mode de secours — et **sur une VM distante (Oracle), il n'y a
  plus de SSH** : il faut passer par la console série du fournisseur.

Ce que l'appli ajoute : voir, comprendre, et faire les quatre gestes (monter, démonter, rendre
permanent, préparer un disque neuf) en montrant chaque commande et en expliquant chaque
option — exactement ce qu'on ferait à la main, mais avec les garde-fous qu'on oublie.

## Ce qui est livré

### Lot 1 — Voir (lecture seule, aucun sudo, aucun dialogue)

Une section **« Disques et montages »** en tête de l'onglet Stockage, au-dessus des volumes
Docker et des montages liés. Une carte par disque physique (`TYPE=disk` de `lsblk`), classée
en quatre rôles :

| Rôle | Reconnu par | Ce que la carte propose |
|---|---|---|
| **Système** | porte « / » (`system_disk_name`, brique 10) | lecture seule : taille, remplissage |
| **Sauvegarde** | porte le montage de `destination_sauvegarde(config)` | lecture seule + lien « Gérer dans Sauvegardes → Destination » |
| **Vierge** | aucune partition, aucun `FSTYPE`, aucun `PTTYPE` | « Préparer ce disque… » (lot 4) |
| **Données** | tout le reste | les gestes des lots 2 et 3 |

Sur chaque carte de disque de données : taille, système de fichiers, point de montage,
remplissage (`df`), et **un verdict en une phrase** qui est la vraie leçon :

| État | Verdict affiché | Geste proposé |
|---|---|---|
| monté + déclaré, correct | ✅ « Monté, et remonté automatiquement au démarrage. » | — |
| monté, pas dans fstab | ⚠ « Monté pour cette session seulement : au prochain redémarrage, il ne sera plus là. » | Rendre permanent… |
| dans fstab, pas monté | ⚠ « Déclaré au démarrage mais absent : il n'a pas pu être monté. » | Monter maintenant |
| dans fstab par `/dev/sdX` | ⚠ « Désigné par un nom qui peut changer d'un démarrage à l'autre. » | Corriger la ligne… |
| dans fstab sans `nofail` | ⚠ « S'il manque au démarrage, le serveur ne redémarrera pas — et vous perdrez l'accès SSH. » | Corriger la ligne… |
| ni monté ni déclaré | « Formaté mais pas utilisé. » | Monter… |

Les deux lignes « corriger » sont celles qui comptent le plus pour quelqu'un qui a fait ses
montages à la main **avant** cette brique : l'analyse porte sur toutes les lignes de
`/etc/fstab`, qu'elles aient été écrites par l'appli ou non.

**Qui utilise ce disque.** Pour chaque point de montage, la carte liste ce qui vit dessous :
montages liés des conteneurs (déjà lus par l'onglet via `_CMD_BINDS`, aucune commande
nouvelle), volumes Docker dont le `mountpoint` est sous ce point, dossier racine de Docker
(`docker info -f '{{.DockerRootDir}}'`) et destination de sauvegarde. Affiché en clair :
« Utilisé par : nextcloud (données), sftpgo (dossiers personnels) ».

**Rafraîchissement** : à l'affichage de l'onglet Stockage, après chaque geste et sur
« Rafraîchir » — **pas** au tic de 10 s du tableau de bord (trois lectures de plus toutes les
10 s dans le journal, pour une information qui ne bouge que sur un geste).

### Lot 2 — Monter / démonter (pour cette session)

**Monter…** : dialogue qui propose `/mnt/donnees` par défaut, avec validation du point de
montage (voir « Garde-fous »). Séquence : `mkdir -p` → vérification que le dossier cible
n'est ni déjà un point de montage ni NON VIDE (`build_point_libre_cmd`) → `mount`. Le `chown`
du compte SSH (la leçon du 12/09/2026 sur `/mnt/sauvegardes`) n'est fait **qu'après un
formatage par l'appli** (lot 4) : sur un disque existant, les droits de la racine ont une
histoire (un Nextcloud qui y écrit en `www-data`) qu'on n'écrase pas. Au succès, la carte
passe à ⚠ « pour cette session seulement » et propose aussitôt « Rendre permanent… » — c'est
voulu : le débutant voit la différence entre les deux notions au lieu de la subir.

**Démonter** : **refusé** tant qu'un conteneur **en marche** a un montage lié dessous
(« Arrêtez d'abord : nextcloud, sftpgo »). `umount` échouerait de toute façon (« target is
busy ») ; le dire avant, en nommant les coupables, est la leçon. Un conteneur arrêté n'empêche
pas le démontage, mais la confirmation le nomme : au redémarrage, il écrirait dans le dossier
vide du disque système.

### Lot 3 — Rendre permanent / corriger / retirer du démarrage (`/etc/fstab`)

L'écriture passe **entièrement** par le moteur de l'éditeur de fichier (brique 70) —
`core.edition_fichier.build_lecture_cmd` puis `build_ecriture_cmd(..., sudo=True)` : empreinte
SHA-256 revérifiée (on n'écrase pas un fstab modifié entre-temps), copie `.bak-<ts>` avec
rotation, temporaire + `mv`, droits repris. Aucun second écrivain de fichier dans l'appli.

**Nouveau validateur `fstab`** dans `_VALIDATEURS` : `findmnt --verify --tab-file "$T"` sur le
fichier **candidat**, avant le `mv`. Branché dans `validateur_pour("/etc/fstab")`, il profite
aussi à l'édition manuelle de fstab par la Console → « Éditer un fichier… ».

La ligne écrite, et son explication champ par champ affichée dans le dialogue :

```
# Disque de données — ajouté par Gestionnaire Serveur le 27/09/2026
UUID=3f2a…  /mnt/donnees  ext4  defaults,nofail  0  2
```

- `UUID=` plutôt que `/dev/sdc` : l'identifiant est écrit **dans** le système de fichiers, il
  ne change jamais ; le nom `sdX` dépend de l'ordre de détection au démarrage ;
- `nofail` : si le disque manque, le démarrage continue sans lui au lieu de s'arrêter ;
- `_netdev` **ajouté seulement si** `lsblk` rapporte `TRAN=iscsi` (volume Oracle attaché en
  iSCSI) : le disque n'existe qu'une fois le réseau monté ; inutile en paravirtualisé ;
- `0 2` : pas de `dump` ; vérification (`fsck`) après le disque système.

Trois transformations **pures** du texte de fstab (`core/montages.py`) :

- `ajouter_ligne` : ajoute la ligne et son commentaire en fin de fichier. Refuse si une ligne
  active vise déjà ce UUID, ce périphérique ou ce point de montage ;
- `corriger_ligne` : remplace `/dev/sdX` par `UUID=…` et/ou ajoute `nofail` **dans la ligne
  existante**, sans toucher à ses autres options ;
- `desactiver_ligne` : **commente** la ligne (`# [désactivé le JJ/MM/AAAA] …`), sans jamais la
  supprimer. On revient en arrière en retirant un `#`, et c'est montré.

Après écriture : `sudo systemctl daemon-reload` (sinon systemd garde l'ancienne version en
mémoire et le signale à chaque `mount`), puis **preuve que la ligne fonctionne** :

- disque non utilisé → `umount` puis `mount <point>` **par fstab** (sans source : c'est la
  ligne qui est testée, pas une commande tapée) ;
- disque utilisé par un conteneur en marche → `sudo mount -fav` (lecture de fstab sans
  montage réel) et message honnête : « la preuve complète sera le prochain redémarrage ».

Si la preuve échoue : la copie `.bak-<ts>` est nommée, avec le geste « Remettre la version
précédente » (même moteur d'écriture). Jamais de restauration automatique silencieuse.

### Lot 4 — Préparer un disque vierge

`mkfs.ext4 -L <étiquette>` sur le disque **entier** (sans table de partitions — même choix
que la brique 10, et c'est ce qui rendra un agrandissement futur trivial), **pas de
chiffrement** (voir « Décisions »). Deuxième `mkfs` de l'appli, gardé comme le premier :

- carte « Vierge » seulement (aucune partition, aucun `FSTYPE`, aucun `PTTYPE`) ; jamais le
  disque système, jamais celui de sauvegarde, jamais un disque monté ;
- **garde rejouée côté serveur, dans la même commande** (le disque peut avoir changé depuis le
  scan) : `sudo sh -c` qui échoue avec un code dédié si `blkid -p` reconnaît quoi que ce soit
  ou si `lsblk` lui trouve un enfant — jamais `mkfs -F` ;
- double confirmation + **saisie manuelle du nom** du disque (`sdd`), taille et modèle
  rappelés dans le dialogue ;
- au succès, enchaîne sur « Monter… » puis « Rendre permanent… » (une seule invite sudo pour
  toute la série : `amorcer_sudo` avant de commencer).

### Explorer le contenu

Bouton « Explorer » sur tout disque monté (y compris système et sauvegarde) : ouvre
`ExplorateurStockage` (`modules/applications_v1.py`) sur le point de montage. **Point
d'intégration** : nouveau paramètre `suppression: bool = True` ; passé à `False` ici, le bouton
« Supprimer le stockage » n'est pas créé (supprimer la racine d'un point de montage serait un
`rm -r` sur un disque entier). Lecture, téléchargement et édition de fichier texte restent
disponibles, avec leurs propres garde-fous (brique 70).

**Révision du 27/11/2026 (explorateur commun).** L'affichage de la liste vit dans
`ui/vue_fichiers.VueFichiers`, partagé avec l'onglet FTP / SFTP (logique pure :
`core/liste_fichiers.py`) : fil d'Ariane borné à la racine, tri par colonne (dossiers en tête),
recherche normalisée, raccourcis (Entrée, Retour arrière, F2, Suppr, F5, Ctrl+F), sélection
multiple, clic droit, glisser-déposer depuis Windows (un élément à la fois, par les envois
existants), colonnes Propriétaire et Droits, dates JJ/MM/AAAA (`find %T@`, heure du PC) et place
libre en bas de la fenêtre (même commande que la liste). La barre du haut ne garde que Remonter,
Actualiser, Nouveau, Envoyer et Actions ; les gestes sur la sélection sont des `QAction`
(`_act_*`) partagées par le menu « Actions » et le clic droit. Nouveaux gestes, mêmes zones que
la suppression d'un fichier (stack ou disque de données) et gardes rejouées côté serveur :
« Nouveau dossier… » (`commande_creation_dossier`, `mkdir` sans `-p`), suppression d'un dossier
**vide** (`commande_suppression_dossier_vide`, `rmdir`), suppression de plusieurs éléments en une
commande qui s'arrête au premier refus (`commande_suppression_elements`), téléchargement de
plusieurs éléments en une archive (`commande_preparation_telechargement_multiple`). Toujours pas
de `rm -r`.

## Contrats

- `core/montages.py` — **nouveau, pur, sans Qt** : `parse_fstab`, `analyser_disque`
  (→ rôle + verdict + gestes), `options_montage(tran, fstype)`, `ligne_fstab`,
  `ajouter_ligne` / `corriger_ligne` / `desactiver_ligne`, `valider_point_montage`,
  `garde_disque_vierge`, `utilisateurs_du_montage(point, binds, volumes, docker_root,
  destination)`, `parse_df`, constructeurs de commandes (`build_df_cmd`,
  `build_fstab_lecture_cmd`, `build_docker_root_cmd`, `build_mkfs_vierge_cmd`,
  `build_daemon_reload_cmd`, `build_mount_fstab_cmd`, `build_mount_fake_cmd`).
  Il consomme les `Device` de `modules.disque.parse_lsblk` sans réimplémenter le parseur ;
  la commande `lsblk` est celle de la brique 10 **étendue de `LABEL,PTTYPE`** (dérivée, jamais
  recopiée), les deux colonnes étant lues à part par `parse_lsblk_extras` — sans `PTTYPE`, un
  disque partitionné mais sans partition passerait pour vierge.
- `modules/stockage_disques.py` — **nouveau** : widget `SectionDisques(services)`, avec
  `definir_contexte(binds, volumes, conteneurs)` appelé par le tableau de bord quand ses
  lectures arrivent. Pas de `get_page()` : ce n'est pas une page, c'est une section.
- `modules/dashboard.py` — **point d'intégration** : instancier la section en tête de
  `stockage_layout`, lui passer binds/volumes/conteneurs dans `_on_binds` / `_on_volumes` /
  `_on_ps`, et déclencher son rafraîchissement à l'affichage de l'onglet Stockage.
- `modules/applications_v1.py` — **point d'intégration** : paramètre `suppression` de
  `ExplorateurStockage`.
- `core/edition_fichier.py` — validateur `fstab`.
- `core/fake_fixtures.py` + `fixtures/` — voir « Mode fake ».
- Historique (brique 24) : `services.evenement("stockage", …)` sur chaque geste abouti ou
  échoué (« Disque sdc monté sur /mnt/donnees », « /mnt/donnees ajouté au démarrage »,
  « Disque sdd préparé (ext4) ») — libellés rédigés, jamais de commande ni de sortie.

## Garde-fous

- **Point de montage** (`valider_point_montage`) : absolu, normalisé, sous `/mnt/` ou `/srv/`
  par défaut ; refusés : `/`, `/boot*`, `/etc`, `/usr`, `/var`, `/home`, `/root`, `/proc`,
  `/sys`, `/dev`, `/run`, `/tmp`, le `stacks_dir` lui-même et le dossier racine de Docker.
  Monter par-dessus un dossier **non vide** en cache le contenu sans rien dire (vécu le
  06/09/2026 avec la clé de transport, brique 74) : refusé, avec l'explication.
- **sudo** : chaque écriture (`mkdir`, `mount`, `umount`, `chown`, `mkfs`, fstab,
  `systemctl`) commence par `sudo` ; les scripts multi-lignes sont en `sudo sh -c '…'`.
  Les lectures (`lsblk`, `df`, `cat /etc/fstab` — lisible par tous —, `docker info`) n'en
  demandent jamais : la section se remplit sans aucun dialogue, `--fake --smoke` compris.
- **Disques système et sauvegarde** : aucun geste d'écriture, par construction (la carte ne
  crée pas les boutons), pas seulement par grisage.
- **`confirm_action`** sur chaque geste, avec la commande exacte ; l'écriture de fstab montre
  en plus le **diff** (`resume_diff`, brique 70) et non le script complet.
- `rm -r`, `mkfs -F`, `wipefs`, `dd` : jamais. `_INTERDITS` des parcours inchangé.

## Décisions

- **Pas de chiffrement pour un disque de données** (arbitrage de Yannis) : un disque LUKS ne
  se monte pas seul au démarrage, il faudrait le déverrouiller à chaque redémarrage (ou poser
  une clé sur le disque système, ce qui annule le chiffrement). Sur une VM distante, c'est un
  piège de plus pour un gain faible ; le disque de sauvegarde, lui, garde son LUKS (brique 10),
  car c'est lui qu'on emporte.
- **Commenter, jamais supprimer** une ligne de fstab : le retour en arrière est un `#` à
  retirer, et l'utilisateur apprend à le faire.
- **Pas de `x-systemd.device-timeout`** : `nofail` suffit à ne pas bloquer le démarrage ;
  réduire le délai d'attente peut faire échouer à tort un volume iSCSI lent. Une option de
  moins à expliquer.
- **Section dans l'onglet Stockage, code dans un module à part** : `dashboard.py` fait déjà
  1370 lignes, et la section a sa propre logique d'état.
- **Pas de rafraîchissement périodique** (voir lot 1).
- **CLAUDE.md et la docstring de `modules/disque.py`** disent aujourd'hui que le `mkfs` de la
  brique 10 est « la seule commande destructive de l'appli » : à mettre à jour (deux `mkfs`,
  tous deux derrière une garde « disque dédié / disque vierge » rejouée côté serveur).

## Mode fake

- `lsblk_montages.txt` — **fixture distincte** de `lsblk_disques.txt` (la compléter, comme
  prévu d'abord, aurait ajouté un candidat à la page Disque de sauvegarde, que
  `tests/test_disque.py` verrouille). Un disque Oracle typique : `sda` système (`LABEL=
  cloudimg-rootfs`), `sdb` sauvegarde LUKS montée, `sdc` données **iSCSI** montée sur
  `/mnt/donnees`, `sdd` vierge.
- `fstab_donnees.txt` : lignes système par `LABEL=`, `/mnt/donnees` **par `/dev/sdc` et sans
  `nofail`** (le cas « fait à la main »), et une ligne `/mnt/archives` dont le disque n'existe
  plus — sans `nofail` elle aussi.
- `edition_lecture_fstab.txt` : la même fstab vue par le moteur de l'éditeur (empreinte
  cohérente, vérifiée par un test) ; l'écriture de `/etc/fstab` rend une copie `.bak`.
- `df_montages.txt`, `docker_root_dir.txt` (`/var/lib/docker`).
- Réponses vides à code 0 pour le `mkfs` gardé, le point libre, la preuve par fstab et
  `mount -fav` (`systemctl daemon-reload` avait déjà la sienne).
- Ces mêmes fichiers sont **consommés par `pytest`** (`tests/test_montages.py`) : l'analyse de
  la fixture fstab doit produire les deux verdicts ⚠ attendus.

## Ce qui a changé en réalisant

- **Carte « Lignes du démarrage sans disque »** (non prévue) : une ligne de fstab qui vise un
  disque disparu, sans `nofail`, est un redémarrage bloqué en attente — le cas le plus
  dangereux de tous, et il ne se rattache à aucune carte de disque. `lignes_orphelines` les
  isole (une ligne dont le point est monté n'est jamais orpheline : les images cloud déclarent
  « / » par `LABEL=`), avec le geste « Retirer du démarrage… ». C'est aussi la parade quand
  `findmnt --verify` refuse une correction à cause d'une AUTRE ligne : le message d'échec le dit.
- **« Corriger » ne répond qu'aux défauts de la ligne.** Un disque monté ailleurs que là où
  fstab le place est signalé, mais se règle en le démontant — corriger_ligne n'aurait rien à y
  changer.
- **Preuve** : si le disque est utilisé par un conteneur en marche OU monté ailleurs que le
  point déclaré, on ne démonte pas pour tester : `mount -fav`, et on le dit.
- **Un format non Linux** (FAT, NTFS) est affiché sans geste (sauf Explorer) : ses options de
  montage (`uid=`/`gid=`) sortent du périmètre d'un disque de données.
- **Explorateur** : le bouton « Supprimer le stockage » est masqué ET la méthode refuse d'agir
  (`suppression=False`), pas seulement grisé.
- Rafraîchissement : à la connexion SSH (c'est ce qui fait construire les cartes au
  `--fake --smoke`, l'onglet Stockage n'y étant jamais affiché), à l'affichage de l'onglet et
  après chaque geste. Les relectures de 10 s du tableau de bord ne reconstruisent les cartes
  que si les conteneurs/montages ont changé, et jamais pendant un geste.

## Critères d'acceptation (vérifiés le 27/09/2026)

1. `tests/test_montages.py` : parsing fstab (commentaires, lignes vides, tabulations,
   `LABEL=`, `PARTUUID=`, options multiples), les six verdicts, les trois transformations
   (idempotence, refus de doublon, options existantes préservées, désactivation réversible),
   `options_montage` (iSCSI → `_netdev`), `valider_point_montage` (liste des refus),
   `garde_disque_vierge`, `utilisateurs_du_montage` (préfixe exact : `/mnt/donnees2`
   n'appartient pas à `/mnt/donnees`).
2. Validateur `fstab` : `validateur_pour("/etc/fstab")` le rend, et le script d'écriture
   l'insère avant le `mv`.
3. Aucune commande d'écriture sans `sudo` en tête (test qui parcourt les constructeurs).
4. En `--fake`, l'onglet Stockage montre quatre cartes (système, sauvegarde, données avec ⚠,
   vierge) sans aucun dialogue.
5. `pytest` **code de sortie 0** (2597 tests) et `python main.py --fake --smoke` code 0.
   Rendu vérifié hors écran (`QT_QPA_PLATFORM=offscreen`, `grab()`), et les gestes rejoués en
   fake avec dialogues auto-acceptés : démontage refusé en nommant le conteneur, correction
   (diff + preuve partielle `mount -fav` puisque le disque est utilisé), préparation d'un
   vierge déroulée jusqu'à son événement d'historique.
6. `PLAN.md` : ligne 77 passée à « ✅ faite », CLAUDE.md mis à jour (arborescence : nouveaux
   fichiers ; règle sur les deux `mkfs`).

## Révision du 27/09/2026 (même jour)

La carte « Disque de sauvegarde » affiche désormais l'état « au démarrage »
(`etat_demarrage_sauvegarde`, sixième lecture : `/etc/crypttab`) et renvoie vers Sauvegardes →
Destination, où vivent les gestes (remonter / ouvrir automatiquement) — voir la révision de la
brique 10. `ajouter_ligne` prend un `libelle` (« Disque de sauvegarde » depuis la page
Destination).

## Suites possibles

- **Agrandir après extension du volume** (écarté de cette brique) : Oracle permet d'agrandir
  un volume à chaud ; il faut alors faire relire la taille par le noyau puis `resize2fs`. Le
  choix « disque entier, sans partition » du lot 4 le rend simple : pas de `growpart`.
- **Fiche d'usage Oracle** : attachement paravirtualisé ou iSCSI (en iSCSI, le disque
  n'apparaît qu'après les commandes `iscsiadm` fournies par la console), chemins stables
  `/dev/oracleoci/oraclevdX`, console série en cas de démarrage bloqué.
- **Déplacer les données d'une application sur le disque de données** : c'est le geste qui
  suit naturellement « j'ai un disque de données », et le plus délicat (arrêter, copier,
  modifier le compose, vérifier) — une brique à part entière.

## Révision du 26/11/2026 — page Stockage, formatage, chiffrement

Choix de Yannis :
- la section quitte le tableau de bord pour l'onglet **Disques** de la nouvelle page
  **Stockage** (`modules/stockage.py` : Disques, Docker, FTP / SFTP) ; le tableau de bord ne
  garde que les alertes, dont le lien ouvre cet onglet. `SectionDisques(avec_entete=False)` ;
  le contexte (conteneurs, volumes, montages liés) est lu par la page, l'état physique vient
  toujours de la partie santé (`brancher_sante`, `SantePage.dernier_smart`) ;
- **formater** n'importe quel disque sauf le système (vierge, données, sauvegarde) : simple
  avertissement, saisie du nom pour le disque de sauvegarde ; refus si monté, ouvert ou déclaré
  au démarrage ; garde rejouée sur le serveur (`garde_formatage`, `build_formater_cmd`) ;
- **chiffrement au choix** (en clair conseillé) : LUKS2, déverrouiller / verrouiller depuis la
  carte ; UUID LUKS retenu dans `disques_donnees_chiffres`. La décision « pas de chiffrement
  pour un disque de données » ci-dessus est levée. Reste à faire : ouverture automatique au
  démarrage (fichier-clé) pour un disque de données sur un système chiffré.

**Révision du 26/11/2026 (bis) — Docker attend les disques.** Choix de Yannis : si un disque
de données attendu manque au démarrage, Docker ne démarre pas (Jellyfin et les *arr
n'écrivent plus dans le dossier vide, et Jellyfin ne vide pas sa bibliothèque). Un volume
déclaré dans fstab (sous /mnt ou /srv) a sur sa carte « Faire attendre Docker… » / « Ne plus
faire attendre Docker… » : complément systemd `docker.service.d/gestionnaire-disques.conf`
(`RequiresMountsFor=`), écrit en entier par l'appli, jamais supprimé (liste vide = fichier sans
directive), sans redémarrer Docker. Bandeau en tête de l'onglet quand Docker est arrêté : le
disque qui manque, ou « Démarrer Docker… » quand tout est monté ; proposé aussi juste après
« Monter maintenant ». Le démontage d'un disque attendu prévient que Docker peut s'arrêter.

**Révision du 26/11/2026 (ter) — Éjecter un disque externe.** Un disque de données ou vierge
branché en USB (ou à chaud) a « Éjecter… » : démonter ses volumes, refermer son volume chiffré,
`sync`, puis `udisksctl power-off` ou, à défaut, `/sys/block/sdX/device/delete`
(`core.montages.etapes_ejection`). La dernière commande rejoue la garde d'identité du formatage
(taille, numéro de série, rien de monté ni d'ouvert, pas de LVM/RAID). Refusé si une application
en marche utilise le disque, ou s'il est déclaré au démarrage sans `nofail` (un redémarrage sans
lui laisserait le serveur sans SSH). Rien n'est effacé. Ni le disque système ni le disque de
sauvegarde (géré par sa page) n'ont ce bouton.

**Révision du 26/11/2026 (quater) — Déplacer la médiathèque.** Carte « Médiathèque » en tête de
l'onglet Disques quand des conteneurs montent la médiathèque (`core.mediatheque`) : choix d'un
disque de données monté, mesure (taille, place), arrêt des conteneurs concernés, copie `rsync`
en arrière-plan (`systemd-run`, suivie toutes les 10 s par le remplissage du disque, et reprise
après une fermeture de l'appli), puis « Terminer le déplacement… » : vérification `rsync -n`,
nouveau chemin dans le compose et le `.env` des stacks (copie `.avant-deplacement-mediatheque`),
`docker compose up -d`, nouveau chemin retenu (`mediatheque_dir`) et proposition de faire
attendre Docker sur le nouveau disque. L'ancienne médiathèque n'est jamais supprimée par l'appli.

**Révision du 26/11/2026 (quinquies) — Remplacer un disque de données.** Bouton « Remplacer par
un autre disque… » sur un disque de données monté par sa ligne de fstab (refusé s'il porte Docker,
les sauvegardes ou un volume Docker). Le nouveau disque, monté pour la session, reçoit une copie
complète (même suivi que la médiathèque, carte « Remplacement de disque »), puis « Terminer le
remplacement… » : vérification, démontage des deux disques, ancienne ligne de fstab commentée et
nouvelle au même point, relance de Docker et des conteneurs arrêtés. Reprise possible à chaque
étape (`demontes` dans `mediatheque_deplacement`) ; l'ancien disque reste intact.
