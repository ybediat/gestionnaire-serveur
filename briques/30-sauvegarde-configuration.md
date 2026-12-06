# Brique 30 — Sauvegarde de la configuration du serveur

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend des briques **17** (sources de sauvegarde), **10** (disque chiffré) et **15**
> (planification). Complète la **20** (restauration).
>
> Besoin — **c'est un trou de sauvegarde, pas un confort** : la chaîne actuelle sauvegarde les
> données **dans** les conteneurs (`docker exec … tar` sur `config data`), et la brique 17 met
> explicitement les « archives de chemins hôte » en v2. Conséquence : `/opt/stacks/*/compose.yaml`
> et les `.env` — c'est-à-dire **la définition complète du serveur** — ne sont dans aucune
> sauvegarde. Après un incident, on récupère les données de Nextcloud mais il faut réécrire de
> mémoire les composes qui les font tourner.

## Amendement du 27/07/2026 — compte non-root

Les fichiers les plus précieux de cette archive (`sshd_config`, `jail.local`, les `.env` en
0600) appartiennent à root : sur un compte SSH ordinaire, `--ignore-failed-read` les faisait
sauter **sans erreur** — une archive verte, amputée de ses secrets. La commande accepte donc
`avec_sudo=True`, qui enveloppe le bloc entier en `sudo sh -c '…'` (un seul `sudo`, en tête).

La page Sauvegardes l'utilise ; le **script cron de la brique 15 ne le peut pas** (aucun
terminal, donc aucun mot de passe) et garde la forme sans `sudo` : l'archive automatique est
alors limitée à ce que l'utilisateur peut lire, ce que le script dit en commentaire.

## Ce qu'on sauvegarde

Peu de volume, énormément de valeur. Trois ensembles, dans **une seule archive** :

1. **Les stacks** — `__STACKS_DIR__` (`/opt/stacks` par défaut) : `compose.yaml`, `.env`, et les
   petits fichiers de configuration posés à côté. **En excluant** les données applicatives qui
   vivent parfois dans le même dossier (`./db`, `./html`, `./data`, `./uploads`…) : elles sont
   volumineuses et déjà couvertes par les sources de la brique 17. Sans cette exclusion,
   l'archive « légère » ferait cinquante gigaoctets — c'est le piège de cette brique.
2. **Le système** — liste fermée et explicite, jamais `/etc` entier :
   `/etc/ssh/sshd_config` (+ `sshd_config.d/`), `/etc/fail2ban/jail.local`,
   `/etc/docker/daemon.json`, `/etc/fstab`, `/etc/hosts`, `/etc/crontab`,
   `/etc/apt/sources.list.d/`, la sortie de `ufw status numbered` et de `crontab -l` (root et
   utilisateur), la liste des paquets installés (`apt-mark showmanual`).
3. **L'inventaire** — un fichier texte généré : `docker ps -a`, `docker images`, `df -h`,
   `uname -a`, date de l'archive. Il ne se restaure pas ; il sert à **comprendre** ce qu'on
   avait, ce qui est exactement ce dont on manque après un incident.

## ⚠️ Cette archive contient des secrets

Les `.env` portent les mots de passe des bases (`POSTGRES_PASSWORD`), et `sshd_config` décrit
l'accès au serveur. Conséquences **non négociables** :

- **Destination imposée** : le disque chiffré de la brique 10 (`destination_sauvegarde`), ou un
  chemin que l'utilisateur confirme explicitement comme sûr. Si la destination n'est pas le
  disque chiffré, l'appli affiche un avertissement **une fois, sans le répéter** (règle de ton
  des briques 28/29) : « cette archive contient des mots de passe en clair ».
- **Pas de téléchargement automatique** vers le PC. Le bouton existe (comme pour les autres
  sauvegardes) mais porte la même mention.
- **Aucun secret ne transite par l'appli** : tout est fait par `tar` côté serveur, l'appli ne lit
  jamais le contenu. Le journal et l'historique (brique 24) ne mentionnent que le nom de fichier.
- Permissions restrictives à la création : `umask 077` avant le `tar`, vérifié par un test sur
  la commande construite.

## Intégration : une source de sauvegarde, pas un mécanisme parallèle

**Ne pas créer une seconde chaîne de sauvegarde.** Cette brique ajoute au modèle de la 17 la
composante « chemins hôte » qui y était prévue (`archive.hote`) :

```json
{
  "id": "configuration",
  "libelle": "Configuration du serveur",
  "auto": true,
  "retention_archive": 10,
  "archive_hote": {
    "chemins": ["__STACKS_DIR__", "/etc/ssh/sshd_config", "..."],
    "exclusions": ["*/db", "*/html", "*/data", "*/uploads", "*/media", "*.log"],
    "inventaire": true
  }
}
```

- `core/backup_sources.py` gagne la dataclass `ArchiveHoteSpec` et sa validation (chemins
  absolus uniquement, aucun `..`, exclusions non vides par défaut, `retention ≥ 1`).
- Nommage cohérent avec la 17 : `<destination>/configuration/configuration_<ts>.tar.gz`.
- **Rétention élevée par défaut (10)** : ces archives font quelques mégaoctets, autant en garder
  beaucoup — c'est précisément le cas où un historique long est utile (retrouver un compose
  d'il y a trois mois).
- La source est créée **automatiquement à la migration** si elle n'existe pas, avec `auto=true` :
  personne ne doit avoir à y penser pour en bénéficier.
- Le script de la brique 15 la traite comme les autres (bloc archive, `CODE_<n>`, `gzip -t`,
  rétention conditionnelle) : **aucune ligne spécifique** dans le générateur.

## Commande construite (`core/backups.py`)

Un seul `tar`, sans pipe (code retour fiable — durcissement de la 15) :

```sh
umask 077; tar czf <dest> --exclude=... --warning=no-file-changed -C / <chemins relatifs>
```

- Chemins passés par `shlex.quote`, jamais concaténés bruts.
- `--warning=no-file-changed` : sur un serveur vivant, un fichier qui change pendant l'archivage
  fait sortir `tar` en code 1 alors que l'archive est utilisable. Sans ça, la sauvegarde de
  configuration serait rouge une fois sur trois — et on apprendrait à ignorer le rouge.
- Les sorties de commandes (`ufw status`, `crontab -l`, inventaire) sont écrites dans un dossier
  temporaire du serveur, incluses dans le tar, puis **supprimées fichier par fichier** (`rm` sur
  des chemins nommés — `rm -r` reste interdit).

## Restauration

Elle n'est **pas automatique** (règle du projet). La page Restauration (brique 20) gagne une
entrée « Configuration » qui :

- liste le contenu de l'archive (`tar tzf`) sans rien extraire ;
- permet d'**extraire un seul fichier vers le PC** (le cas réel : « je veux relire le compose de
  listmonk »), jamais d'écraser sur le serveur ;
- affiche la procédure manuelle pour remettre un fichier en place, avec le rappel que restaurer
  `sshd_config` ou `fstab` peut rendre le serveur inaccessible — donc à faire avec un accès
  physique disponible.

## Fixtures (mode `--fake`)

`tar_config.txt`, `tar_tzf_config.txt` (contenu d'archive réaliste), `ufw_status_numbered.txt`,
`apt_mark_showmanual.txt`, `crontab_actuel.txt` (existe déjà). Une entrée `find_backups.txt`
enrichie pour que le sous-dossier `configuration/` apparaisse dans l'historique.

## Tests — `tests/test_backup_config.py`

- Construction de la commande : `umask 077` présent, aucun pipe, exclusions présentes, chemins
  quotés, aucun `rm -r`, aucune commande interdite.
- Un chemin contenant `..` ou relatif est **refusé** par la validation.
- Le générateur de la brique 15 produit un bloc correct pour une source `archive_hote` (test
  dans `test_planificateur.py`), avec sa rétention propre.
- Migration : un profil sans source `configuration` en obtient une, avec `auto=true` et les
  exclusions par défaut ; deux migrations successives n'en créent pas deux.
- Round-trip JSON de `ArchiveHoteSpec`.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- En `--fake` : la source « Configuration du serveur » existe au premier lancement ;
  « Sauvegarder cette source » déroule ses opérations ; l'historique montre l'archive ;
  la page Restauration liste son contenu et extrait un fichier vers le PC.
- L'avertissement « contient des mots de passe en clair » apparaît **une fois** si la
  destination n'est pas le disque chiffré, et pas du tout si elle l'est.
- Aucun secret dans le journal, l'historique ou le nom des fichiers.

## Hors périmètre

- Sauvegarde de `/etc` entier, des images Docker, des volumes nommés.
- Restauration automatique d'un fichier de configuration sur le serveur (interdite).
- Chiffrement de l'archive par l'appli (c'est le rôle du disque chiffré, brique 10).
- Versionnage git des composes (idée intéressante, brique séparée si le besoin apparaît).
