# Brique 10 — Disque de sauvegarde externe (chiffré)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (00) et de la brique **04 Sauvegardes** (dont elle réutilise toute la
> mécanique) ; la brique **08 Verrou** est utile mais optionnelle (coffre pour mémoriser la
> passphrase).
>
> Besoin utilisateur : pouvoir **brancher un disque externe sur le serveur** et y écrire les
> sauvegardes, avec le **chiffrement du disque piloté depuis l'appli**. Le disque est
> **dédié aux sauvegardes** : le préparer l'**efface entièrement**. Un disque externe **non
> chiffré** reste toléré, mais chaque sauvegarde doit alors **rappeler** qu'on écrit sur un
> disque non chiffré.

## Amendement du 12/09/2026 — chown après montage (ext4/xfs/btrfs)

Constaté en production : la sauvegarde automatique (brique 15) échouait entièrement sur
`/mnt/sauvegardes`, dès la création du sous-dossier de la première source (`mkdir: Permission
denied`), en cascade sur toutes les sources. Cause : après `mkfs.ext4` + montage, le point de
montage restait `root:root` — rien ne le corrigeait jamais. Le remontage `uid=`/`gid=`
(amendement ci-dessous) ne vaut QUE pour FAT/exFAT/NTFS, qui n'ont pas de propriétaire Unix ;
ext4 (et xfs/btrfs) le stockent SUR DISQUE et restent root:root tant qu'un `chown` explicite n'a
pas été fait — ce que ni `_prepare()` ni `_mount_plain()` ne faisaient.

Corrigé par un `chown` (sudo, dans la même séquence déjà confirmée) juste après la vérification
du montage, dans les deux flux qui désignent un disque comme destination :
- `_prepare()` — disque neuf, toujours formaté en ext4 : chown systématique ;
- `_mount_plain()` — disque existant : chown seulement si `necessite_chown_apres_montage(fstype)`
  (faux pour FAT/exFAT/NTFS, déjà réglés au montage).

Délibérément PAS ajouté à `_unlock_and_mount()` (réutilisation d'un disque déjà préparé) : un
disque monté pour la première fois par cette version de l'appli est déjà correctement chowné ;
un dossier existant que l'appli n'a pas créé elle-même reste du ressort de
`core.backup_config.message_droits`, qui explique et laisse l'utilisateur corriger en
connaissance de cause plutôt que de le faire silencieusement à sa place — cohérent avec la
règle du projet sur les actions sensibles.

## Amendement du 20/08/2026 — disque interne accepté

Le scan et la préparation restaient limités aux disques marqués externes/amovibles
(`TRAN=usb` ou `RM=1` ou `HOTPLUG=1`) : un disque interne (SATA/NVMe) supplémentaire,
resté libre à côté du disque système, n'apparaissait jamais comme sélectionnable —
alors que rien dans la logique de sûreté n'en dépendait vraiment. Seul le disque
système doit être protégé ; le reste est affaire de choix explicite de l'utilisateur,
couvert par le même double garde-fou (confirmation + saisie manuelle `EFFACER`, refus
si monté). `disk_candidates()` et `prepare_guard()` ne distinguent donc plus externe /
interne — seul `system_disk` reste exclu. La liste affiche toujours la portée
(« externe » / « interne ») dans l'état, et le message de confirmation de préparation
la rappelle, pour que le choix reste informé.

## Amendement du 27/07/2026 — compte non-root

Cette brique a été écrite en supposant un compte SSH root ; ce n'est pas le cas nominal d'une
installation Ubuntu, et **toute la page était cassée** sur un compte ordinaire. Les commandes
listées ci-dessous portent donc désormais **`sudo` en tête** (`cryptsetup`, `mkfs`, `mkdir` du
point de montage, `mount`, `umount`), et passent par `ui.helpers.preparer_sudo` ; `lsblk`,
`findmnt` et `mountpoint` restent nus — ce dernier sert aussi de garde dans le script cron de
la brique 15, qui ne peut saisir aucun mot de passe.

Cas particulier des deux commandes qui lisent la passphrase sur l'entrée standard
(`luksFormat`, `luksOpen`) : le mot de passe sudo et la passphrase s'y **suivent**, séparés
d'un saut de ligne (`preparer_sudo(…, entree_programme=passphrase)`). Le mot de passe sudo est
réclamé **une seule fois, avant** la séquence (`amorcer_sudo`), jamais entre deux étapes.

## Amendement du 07/09/2026 — remontage idempotent

Juste avant « Déverrouiller & monter », l'application relit `lsblk` au lieu de se fier au
dernier scan affiché. Si `/dev/mapper/<mapper>` est déjà ouvert pour le disque sélectionné
mais non monté (par exemple après un démontage dont la fermeture LUKS a été interrompue), elle
ne relance pas `luksOpen` — qui répondrait « le périphérique existe déjà » — et monte directement
le mapper existant. S'il est déjà monté au bon endroit, elle valide simplement cet état. Un
mapper du même nom rattaché à un autre disque est un conflit bloquant : aucune cible ambiguë
n'est montée.

Le montage et le démontage vérifient désormais le couple **périphérique + point de montage**,
pas seulement l'existence du dossier. Un point déjà occupé n'est jamais recouvert par un second
montage, et « Démonter » refuse d'agir si le volume sélectionné n'est pas celui présent à
`crypt_mount`. La source réellement activée est mémorisée dans `backup_target_source` et sert de
garde avant toute sauvegarde ; l'interface affiche « absent » au lieu de prétendre qu'un disque
est monté en se fondant uniquement sur la configuration.

Pour FAT, exFAT et NTFS, qui ne stockent pas de propriétaire Unix, le montage utilise
`uid=$(id -u),gid=$(id -g),umask=0077`. Si le support était déjà monté par root, l'assistant le
remonte avec ces options avant de tester l'écriture : un `chown` seul ne peut pas réparer ce cas.

## Principe

Le disque est branché **sur le serveur** (jamais sur le PC). L'appli, connectée en SSH (pas
forcément root — voir l'amendement ci-dessus), sait :

1. **scanner** les disques et reconnaître lesquels sont externes / chiffrés / montés,
2. **déverrouiller + monter** un disque déjà chiffré (LUKS), ou **monter** un disque clair,
3. **préparer (chiffrer)** un disque dédié — **seule commande destructive de l'appli**,
   lourdement gardée.

Une fois le disque monté, il **devient la destination des sauvegardes** : toute la machinerie
de la brique 04 (dump, listing `find`, ancienneté, chips d'accueil, rétention, `rm`) s'applique
**telle quelle** sur le point de montage. C'est le gain de « disque sur le serveur » : quasi
aucune logique de sauvegarde à réécrire.

Deux destinations, choisies dans la page :

- **Interne** (défaut) : `backup_dir` (`/srv/backups`) — comportement actuel, inchangé.
- **Disque externe** : le point de montage du disque (chiffré ou clair).

**Règles de sûreté (non négociables)** — cf. `CLAUDE.md`, qui interdit par ailleurs les
commandes destructives : ici on introduit **une exception unique, volontaire et gardée**.

- Le formatage/chiffrement **EFFACE TOUT** le disque : réservé à un disque **dédié**,
  **jamais** le disque système (exclu par construction), cible **choisie explicitement**
  (jamais devinée), **double confirmation** + **saisie manuelle** de validation.
- La passphrase n'est **jamais** en argument de commande ni dans le **journal** (passée par
  **stdin**), **jamais en clair** sur le disque (coffre brique 08 si mémorisation).
- Avant toute écriture sur « Disque externe », vérifier que le **montage est réellement actif**
  (sinon on écrirait sous un point de montage vide = sur le disque système).

## Addition au socle (`core/ssh.py`) — additive, ne casse aucun contrat

Ajouter le passage d'une entrée standard aux commandes, pour fournir la passphrase à
`cryptsetup --key-file=-` sans la mettre en clair dans la ligne de commande :

```python
run(cmd, timeout=60, input: str | bytes | None = None) -> CommandResult
run_async(cmd, on_done, timeout=60, input: str | bytes | None = None)
```

- Si `input` est fourni : l'écrire sur le stdin du canal puis `shutdown_write()`.
- `FakeSshService` : **même signature** (le `input` est ignoré, la correspondance se fait sur
  `cmd`).
- La commande tracée au journal reste `$ {cmd}` — **elle ne contient pas le secret**.

## Config (nouvelles clés — ajouter aux défauts de `core/config.py`)

| Clé | Défaut | Rôle |
|---|---|---|
| `backup_target` | `"interne"` | Destination active : `"interne"` \| `"disque_externe"` |
| `crypt_mount` | `/mnt/sauvegardes` | Point de montage du disque externe |
| `crypt_mapper` | `sauvegardes` | Nom du mapper LUKS (`/dev/mapper/sauvegardes`) |
| `crypt_luks_uuid` | `""` | UUID LUKS du disque préparé, pour le **retrouver** après rebranchement (identification stable, **pas** par `/dev/sdX` qui varie) |
| `remember_disk_passphrase` | `False` | Préférence (**pas un secret**) : mémoriser la passphrase dans le coffre (brique 08) |

`backup_dir` reste inchangé et sert de destination **interne**.

## À livrer

### `modules/disque.py` — `get_page()` → `PageDef("disque", "Disque de sauvegarde", 45, …)`

Ajouter `"disque"` à `MODULE_IDS` (`ui/main_window.py`) pour que la page apparaisse.

#### 1. Détection des disques (fonctions **pures** + affichage)

- Scan : `lsblk -b -P -o NAME,PKNAME,TYPE,SIZE,RM,HOTPLUG,TRAN,FSTYPE,MOUNTPOINT,MODEL,SERIAL,UUID`.
  Parser le format `-P` (`CLÉ="valeur"`) → liste de périphériques + relation disque/partitions
  (`PKNAME`).
- **Disque système** = disque portant `/` : `findmnt -n -o SOURCE /` → device → disque parent.
  Il est **exclu des candidats** et **marqué « système — protégé »** dans la liste.
- **Candidats** = `TYPE=disk`, non système — externe **ou** interne (voir amendement du
  20/08/2026 ; la portée `TRAN=usb`/`RM=1`/`HOTPLUG=1` reste affichée dans l'état mais
  ne filtre plus la sélection).
- **État** d'un candidat : *chiffré LUKS* (partition `FSTYPE=crypto_LUKS`, confirmable par
  `cryptsetup isLuks <part>`), *clair* (partition avec FS non chiffré), *monté / non monté*.

#### 2. Page

- **Bandeau « Destination active »** : Interne vs Disque externe ; si externe **non chiffré**,
  bandeau d'avertissement permanent (« ⚠ disque externe NON CHIFFRÉ »).
- Bouton **Scanner** → tableau (modèle, taille lisible, n° de série, transport, état). Le
  disque système est grisé/non sélectionnable.
- **Actions** sur le candidat sélectionné :
  - **Déverrouiller & monter** (LUKS) : passphrase (saisie masquée ou coffre) →
    `cryptsetup luksOpen --key-file=- <part> <mapper>` → `mkdir -p <crypt_mount>` →
    `mount /dev/mapper/<mapper> <crypt_mount>` → `backup_target = "disque_externe"`.
  - **Monter** (clair) : `mount <part> <crypt_mount>` + avertissement « NON CHIFFRÉ » →
    `backup_target = "disque_externe"`.
  - **Préparer (chiffrer)** — destructif, gardé (voir §3).
  - **Démonter / verrouiller** : `umount <crypt_mount>` → (si LUKS) `cryptsetup luksClose
    <mapper>` → `backup_target = "interne"`.
- **Bascule destination active** (Interne / Externe) ; l'externe exige un disque **monté**.

#### 3. Préparer un disque (chiffrement — la seule commande destructive)

Séquence :
```
cryptsetup luksFormat -q --key-file=- <disque>          # ⚠ EFFACE TOUT
cryptsetup luksOpen   --key-file=- <disque> <mapper>
mkfs.ext4 /dev/mapper/<mapper>
mkdir -p <crypt_mount>
mount /dev/mapper/<mapper> <crypt_mount>
```
Garde-fous **obligatoires** :

- cible **choisie** dans la liste filtrée — **jamais** le disque système, **jamais** devinée ;
- **refus** si le disque (ou une de ses partitions) est **monté** ;
- `confirm_action(..., danger=True)` montrant les **commandes exactes** **et** un message sans
  ambiguïté : « **Le disque `<modèle> <taille>` (série …) va être ENTIÈREMENT EFFACÉ et
  chiffré. Tout son contenu actuel sera définitivement perdu.** » ;
- **saisie manuelle** de confirmation (retaper `EFFACER`, ou la taille du disque) avant
  d'autoriser réellement ;
- passphrase saisie **deux fois** (masquée), passée par **stdin** (`input=`), **jamais** en
  argv ni au journal ;
- à la fin : enregistrer `crypt_luks_uuid` (`cryptsetup luksUUID <disque>`) pour retrouver le
  disque plus tard.

#### 4. Rappel « disque non chiffré » — **point d'intégration unique avec la brique 04**

Contact **minimal** avec `modules/backups.py` (import paresseux + repli, comme la 04 importe
déjà `build_occ_cmd` de la 03) :

```python
# modules/disque.py
def destination_sauvegarde(config) -> Destination:
    """Destination(dir: str, kind: str, avert: str | None)
    kind ∈ {"interne", "externe_chiffre", "externe_clair"}.
    avert = message ⚠ à afficher avant chaque sauvegarde (None si interne/chiffré)."""
```

Côté brique 04 (retouches limitées et explicitement prévues ici) :

- importer `destination_sauvegarde` (repli si le module absent :
  `Destination(config.get("backup_dir"), "interne", None)`) ;
- remplacer les `str(self._config.get("backup_dir"))` par `destination_sauvegarde(...).dir` —
  `find`, chips, rétention, `is_within_backup_dir`, chemins de dump fonctionnent **inchangés**
  sur le montage ;
- **avant** chaque `confirm_action` de sauvegarde : préfixer `avert` au message ; afficher un
  **bandeau permanent** sur la page Sauvegardes si `kind == "externe_clair"` ;
- **précondition** : si `kind` commence par `"externe"`, vérifier `mountpoint -q <crypt_mount>`
  **avant** d'écrire ; sinon refuser (« Le disque de sauvegarde n'est pas monté »).

## Fixtures à ajouter (mode `--fake`)

- `lsblk_disques.txt` : `sda` = disque système (partition montée sur `/`), `sdb` = USB **clair**,
  `sdc` = USB **LUKS**.
- `findmnt_root.txt` : `/dev/sda2` (identifie le disque système).
- Regex → code : `cryptsetup isLuks /dev/sdc` (0) **puis** `cryptsetup isLuks` (1) — l'ordre
  compte ; `luksFormat` (0), `luksOpen` (0), `luksClose` (0), `mkfs` (0), `mount` (0),
  `umount` (0), `mkdir -p` (0), `mountpoint -q` (0), `cryptsetup luksUUID` (UUID factice, 0).
- `luksFormat` en `--fake` = **no-op code 0** : aucun disque réel n'est touché, la séquence
  destructive est pleinement démontrable sans risque.

## Tests — `tests/test_disque.py` (sans Qt)

- parsing `lsblk -P` → périphériques ; identification du disque système via `findmnt` ;
  filtrage des candidats (exclusion du disque système) ;
- détection de l'état (chiffré / clair / monté) ;
- construction des commandes `luksFormat` / `luksOpen` / `mkfs` / `mount` / `umount` /
  `luksClose` (bon disque, bon mapper, bon montage) **et** vérification que la **passphrase
  n'apparaît pas** dans la chaîne (passée par `input`) ;
- **refus** : cibler le disque système ; préparer un disque monté ;
- `destination_sauvegarde` : `interne` / `externe_chiffre` / `externe_clair` → `dir` et `avert`
  attendus ; précondition « montage actif ».

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel : « Scanner » liste les 3 disques, le système est **protégé** ; « Préparer »
  sur le disque clair **exige la double confirmation + la saisie** puis déroule la séquence ;
  « Déverrouiller » sur le LUKS demande la passphrase ; une fois « Disque externe » actif et
  **non chiffré**, chaque sauvegarde de la page Sauvegardes **affiche le rappel** et le bandeau.

## Hors périmètre

- Chiffrement « en place » d'un disque **contenant déjà des données** à conserver
  (impossible proprement sans tout réécrire / `reencrypt` risqué) — d'où le disque **dédié**.
- Disque branché **sur le PC** (variante « streaming vers le poste ») — autre approche, non
  retenue ici.
- **Remontage automatique** au lancement (v1 : montage manuel depuis la page). Idée future :
  remonter via `crypt_luks_uuid` + passphrase du coffre.
- RAID, LVM, multi-disques, rotation de plusieurs disques externes.


## Révision du 27/09/2026 — en clair ou chiffré selon le serveur, et retour au démarrage

Constaté par Yannis sur une VM Oracle : la page ne savait préparer un disque qu'en le
chiffrant. Sur un système en clair, un disque chiffré ne peut pas s'ouvrir seul : après
chaque redémarrage, le script de sauvegarde refusait d'écrire (« destination non montée »)
sans que rien ne le signale. Et sur Oracle, les volumes sont déjà chiffrés par le fournisseur.

- **« Préparer… »** propose chiffré (LUKS) OU en clair (ext4), avec un conseil calculé
  (`core.montages.recommander_chiffrement`) : système chiffré → chiffré ; système en clair +
  disque amovible → chiffré (il voyage) ; système en clair + interne/cloud → clair ; détection
  impossible → chiffré (prudence). En clair : `build_preparer_clair_cmd` (`wipefs -a` +
  `mkfs.ext4`, garde serveur « rien de monté »), puis la source attendue devient
  `/dev/disk/by-uuid/<uuid>`.
- **Migration** (disque préparé = destination actuelle) : la confirmation dit que les
  sauvegardes seront effacées, conseille la copie hors-site (59) ou une copie manuelle (commande
  donnée), puis « Sauvegarder maintenant ». Pas de copie automatique (décision de Yannis).
- **Carte « Au démarrage »** (`core.montages.etat_demarrage_sauvegarde`) et ses gestes :
  « Remonter automatiquement » (clair → ligne fstab par UUID, `nofail`, preuve par remontage),
  « Ouvrir automatiquement » (chiffré sur système chiffré → fichier-clé + `luksAddKey` +
  crypttab + fstab ; preuve = démonter, fermer, laisser systemd rouvrir avec la clé, remonter),
  « Corriger la ligne ». Écritures par le moteur de la brique 70 ; retour aux versions
  précédentes proposé si une étape échoue après écriture.
- **Alerte** : destination externe configurée mais non montée → chip d'accueil `destination`
  (danger), ligne « Où ? » du bandeau Sauvegardes (`ligne_ou`), et bouton « Déverrouiller &&
  monter / Monter le disque de sauvegarde » qui vise le disque configuré
  (`disque_sauvegarde_configure`). La page est préchargée à la connexion (`refresh()`) : l'alerte
  est là dès l'ouverture de l'appli. Un disque en clair conseillé n'est plus un ⚠
  (`resume_destination`).
- **À valider sur le vrai serveur** : `findmnt -nvo SOURCE /` sur Oracle, le nom de l'unité
  `systemd-cryptsetup@…` (échappement par `systemd-escape`), `wipefs -a` + `mkfs.ext4` sur un
  ancien volume LUKS.
- Tests : `tests/test_sauvegarde_demarrage.py`.
