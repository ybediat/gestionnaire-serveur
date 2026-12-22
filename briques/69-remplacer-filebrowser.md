# Brique 69 — Remplacer File Browser par SFTPGo

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Touche le **parcours de base 14** (`parcours/docker_apps.py`), le **catalogue 26**
> (`parcours/catalogue.py`), la **couverture 53** (`couverture_sauvegarde.py`) et le
> registre des sources de sauvegarde (`modules/installation.py`). Ne crée aucune page.
>
> Fait déclencheur, découvert par Yannis le 06/09/2026 : **File Browser est mort**.
> Dernière version `v2.63.23`, dépôt archivé le **01/09/2026**. Son auteur
> (hacdias, billet du 28/07/2026) ne cite pas seulement le manque de temps : il
> juge le code **structurellement fragile côté sécurité** — « ça ne se rustine
> pas », il faudrait réécrire. Plus aucun correctif, y compris de sécurité.
>
> Le parcours de base installe ce logiciel comme **premier drive d'un débutant**.
> On ne peut pas le laisser.

## Pourquoi SFTPGo

Trois candidats comparés le 06/09/2026. L'auteur de File Browser ne recommande
aucun successeur, n'en ayant testé aucun.

| | Maintenu | Quota natif | Amorçage du compte admin |
|---|---|---|---|
| **SFTPGo** | oui (images du 31/08/2026, AGPLv3) | **oui**, par compte, dans l'interface d'admin | **assistant dans le navigateur** — aucun secret dans le compose |
| copyparty | oui, très actif | oui, `vmaxb` par dossier | mot de passe **dans le fichier de config** |
| FileBrowser Quantum | oui (fork actif) | non, « en chantier » | aléatoire dans les logs |

**FileBrowser Quantum est écarté** malgré sa migration facile : c'est le même code
de base que l'auteur d'origine juge fragile, et pas de quota.

**copyparty a d'abord été retenu, puis écarté sur une objection de Yannis du
06/09/2026** — et c'est le point qui décide de la brique. copyparty déclare ses
comptes, mot de passe compris, dans son fichier de configuration. Le faire écrire
par l'appli mettrait un secret en clair dans une commande (`commande_ecrire_fichier_sudo`
embarque le contenu dans un heredoc *à l'intérieur* de la commande, donc dans le
journal) : interdit. Restait à passer l'étape en `type="manuelle"` avec deux blocs
à coller dans Dockge — inacceptable pour **une des toutes premières étapes du
serveur**, où l'on ne veut pas casser le rythme d'un débutant.

**SFTPGo n'a pas ce problème.** Au premier démarrage, sans compte défini, il ouvre
un **assistant de création de l'administrateur dans le navigateur**. Le compose ne
contient aucun secret, l'étape reste donc **entièrement automatique** — et c'est
exactement le patron que le parcours applique déjà pour Dockge et Uptime Kuma
(« à la première ouverture, créez votre compte administrateur »). Si l'assistant
est ignoré, SFTPGo crée un `admin` avec un mot de passe aléatoire **dans les logs** :
la leçon de File Browser reste disponible en secours, pour l'`aide_echec`.

### Ce que ça coûte, et qu'il faut écrire

SFTPGo est un serveur de transfert **à comptes** : l'administrateur ne dépose pas
de fichiers, il crée un utilisateur (dossier personnel + quota), et c'est avec ce
compte-là qu'on se sert du drive. L'étape gagne donc **une notion** par rapport à
File Browser, où l'on se connectait et on déposait.

Ce n'est pas à masquer : c'est à retourner en leçon. « Chacun son espace, avec sa
limite » arrive tôt et naturellement, et sert directement la brique 29 (héberger
pour ses proches).

Second point à dire une fois, sans dramatiser : l'édition libre continue de
recevoir corrections et mises à jour de sécurité, mais pas toutes les nouveautés
de l'édition Enterprise. Ce n'est pas un signal de mort comme File Browser, c'est
un modèle à surveiller.

### Un effet de bord qui clôt un autre débat

Le quota natif de SFTPGo rend inutile la section « limiter l'espace du drive »
envisagée le 06/09/2026, qui passait par une image disque formatée et montée.
Cette section butait sur `_INTERDITS` de `tests/test_parcours.py` (`mkfs` interdit
dans toute chaîne d'un parcours).

**Conséquence : le garde-fou n'est pas touché, et la question ne se repose pas.**
Un champ dans une interface remplace une partition — c'est même une meilleure
leçon, parce qu'elle se voit.

Nuance à écrire noir sur blanc : ce quota est appliqué **par l'application**, pas
par le disque. Il empêche un proche de remplir le serveur en déposant des
fichiers ; il ne protège pas contre autre chose qui remplirait `/`. C'est le bon
niveau pour ce besoin, pas une garantie absolue.

## Pas de migration

Décidé par Yannis le 06/09/2026 : le logiciel est en phase de test, il **remet la
VM à zéro et refait l'installation**. Aucun lot de migration, aucun `mv` de dossier
de stack, aucune reprise des comptes File Browser. Le dossier de stack s'appelle
`sftpgo/` sans état d'âme.

## Ce que la brique livre

### Lot 1 — `parcours/docker_apps.py` : l'étape `filebrowser` devient `sftpgo`

Étape **automatique** (pas de `type="manuelle"`), `requiert=("dockge",)`,
`optionnelle=True`, à la même place dans le parcours.

`_COMPOSE_FILEBROWSER` → `_COMPOSE_SFTPGO` :

- image **`drakkan/sftpgo:v2.7.5`** (17/07/2026) — un tag exact, comme
  `navidrome:0.63.2`. Le tag `2.7.x` existe et suit les correctifs du socle
  (reconstruit le 31/08/2026), mais c'est un tag **mineur flottant** : il sortirait
  de la convention de `core/updates.py`, qui ne connaît que les tags majeurs. À
  mentionner dans l'`aller_plus_loin`, pas à utiliser. **Mis à jour le
  04/12/2026** : Docker Hub publie désormais un tag MAJEUR flottant `v2`, que
  `core/updates.py` sait suivre ; le compose passe à `drakkan/sftpgo:v2`
  (décision de Yannis) ;
- port **`8082:8080`** — on garde le 8082 côté hôte, réservé par
  `tests/test_catalogue.py:34` et déjà cité partout (récap, `ufw`, liens `tunnel:`).
  Le 8080 reste interne au conteneur, donc aucun conflit ;
- **le port SFTP 2022 n'est pas publié** au début. Il vient en `aller_plus_loin`,
  avec un renvoi au chapitre SSH — c'est un vrai bonus pédagogique, pas une
  option de première étape ;
- volumes : `./donnees:/srv/sftpgo` et `./config:/var/lib/sftpgo`, d'après
  l'exemple officiel. **À confirmer contre la doc 2.7 à la réalisation** : les deux
  chemins se ressemblent et l'un des deux porte la base du fournisseur de données
  (SQLite) et les clés d'hôte ;
- réseau `proxy`.

**La leçon qui remplace le `touch database.db`.** Le conteneur tourne en
**UID/GID 1000** et doit pouvoir écrire dans ses dossiers : il faut les lui donner
avant le premier démarrage.

```
sudo chown -R 1000:1000 __STACKS_DIR__/sftpgo/donnees __STACKS_DIR__/sftpgo/config
```

Même famille de piège que le fichier à créer avant le montage, même valeur
pédagogique : *préparer le dossier hôte avant de démarrer le conteneur*. La leçon
n'est donc pas perdue, elle change de forme.

Reste : `ufw allow 8082/tcp`, `bloc_ouvrir_a_distance(...)`,
`verification=_verif_http(8082)`.

Le `bilan` doit enchaîner sur les deux gestes humains, dans l'ordre : créer
l'administrateur dans l'assistant, **puis** créer un premier utilisateur avec son
dossier personnel et son quota. Le quota n'est **pas** un chiffre imposé par le
parcours : on donne un ordre de grandeur et le réflexe `df -h` d'abord.

### Lot 2 — la sauvegarde

- `SPEC_BACKUP_FILEBROWSER` → `SPEC_BACKUP_SFTPGO` : conteneur `sftpgo`.
  **Point à confirmer à la réalisation** : où atterrissent les dossiers personnels
  des utilisateurs (dossier de base par défaut). C'est *ça* qu'il faut sauvegarder,
  avec la base du fournisseur de données — pas seulement le dossier de config ;
- `modules/installation.py:1955` : `declarer_backup_filebrowser` →
  `declarer_backup_sftpgo` ;
- `couverture_sauvegarde.py` : les deux listes (lignes 81 et 109) ;
- `core/backup_config.py:14` : le commentaire cite File Browser comme cas réel de
  dossier hors convention (`fichiers`, pas `data`) — **il reste vrai** avec les
  chemins de SFTPGo, réécrire le nom.

### Lot 3 — le mode fake

`docker_apps.py:2092` et `2118` : les motifs `filebrowser_ok` deviennent
`sftpgo_ok`, avec les regex sur le nouveau chemin de stack. Une commande nouvelle
apparaît (`chown`) : lui donner sa réponse factice, même minimale. Les autres
gardent la même forme (mkdir → écriture → `up -d` → `ufw`).

### Lot 4 — les renvois croisés (le gros du travail)

44 occurrences dans `docker_apps.py`, 12 dans `catalogue.py`. À traiter :

- `docker_apps.py` : arborescence (614), récap des ports (2013-2014, avec
  `lien_tunnel`), récap NPM (2027), textes sur le réseau `proxy` (1416-1420,
  1583), moniteurs Kuma (1952), note finale (2049) ;
- `docker_apps.py:30` : `filebrowser:v2` **sort** de la liste des images à tag
  MAJEUR — SFTPGo est épinglé en version exacte ;
- `catalogue.py` : les 12 renvois, dont les comparaisons Nextcloud/OpenCloud
  (1156, 1172, 1274) qui opposent le drive minimaliste aux clouds complets. La
  gradation à trois niveaux ne change pas, seul le barreau du bas change de nom ;
- `catalogue.py:1942-1972`, partage de bibliothèque musicale avec Navidrome : le
  montage `:ro` vers le dossier du drive marche à l'identique, seul le chemin
  change (dossier personnel de l'utilisateur SFTPGo au lieu de `./fichiers`).
  **L'ajout du 06/09/2026 sur le watcher `Scanner.WatcherWait` et
  `ND_SCANNER_SCHEDULE` reste valable tel quel** ;
- `core/kuma.py:17`, `core/updates.py:124` : commentaires citant filebrowser ;
- `tests/test_updates.py:223,254` : `filebrowser/filebrowser:v2` sert d'exemple de
  **tag majeur flottant** → le remplacer par une autre image à tag majeur
  (`dockge:1`, `nginx-proxy-manager:2`), **surtout pas** par SFTPGo qui est
  épinglé en version exacte ;
- `tests/test_kuma.py:50`, `tests/test_catalogue.py:34`,
  `tests/test_backup_config.py:113` : exemples textuels, à relire sans urgence.

## Critères d'acceptation

- `python -m pytest` **vert (code 0)** et `python main.py --fake --smoke` **code 0** ;
- l'étape est **automatique** : aucun `type="manuelle"`, aucun `BlocAColler`,
  aucun secret dans le compose ni dans une commande ;
- le compose suit `drakkan/sftpgo:v2` (04/12/2026), jamais `latest` ni `2.7.x` ;
- le port SFTP 2022 n'est pas publié par l'étape ;
- aucune occurrence résiduelle de `filebrowser` hors commentaires historiques
  assumés (et hors `tests/test_updates.py`, où l'exemple de tag majeur change) ;
- le quota est **expliqué** (à quoi il sert, ce qu'il ne protège pas), pas
  seulement mentionné — règle « donner le comment » ;
- la notion « admin puis utilisateur » est posée explicitement, pas subie ;
- les liens `fiche:base_saine` du catalogue restent valides (test anti-lien-mort) ;
- `tests/test_parcours.py` inchangé — `_INTERDITS` n'est pas touché ;
- ligne de la brique passée à « ✅ faite » dans `PLAN.md`.

## Hors périmètre

- **Aucune migration** : la VM de test est remise à zéro, l'installation est
  refaite depuis le début ;
- Nextcloud et OpenCloud (catalogue) : inchangés, la gradation à trois niveaux
  reste la même ;
- pas de section « limiter l'espace » par image disque : le quota applicatif la
  remplace, `_INTERDITS` reste tel quel ;
- WebDAV, partages par lien, 2FA, et le port SFTP : mentionnés en `aller_plus_loin`
  au plus, jamais configurés par l'étape ;
- copyparty et FileBrowser Quantum : comparés, écartés, on n'y revient pas.
