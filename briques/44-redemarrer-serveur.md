# Brique 44 — Redémarrer le serveur (déverrouillage LUKS distant piloté)

> **RÉALISÉE le 15/08/2026.** Livré : `core/redemarrage.py` (détection LUKS/dropbear,
> constructeurs `sudo reboot`/`cryptroot-unlock`, `avertissement`), `core/deverrouillage.py`
> (connexion transitoire paramiko sans pty, magasin de clé d'hôte DÉDIÉ
> `known_hosts_unlock.json` indexé par hôte:port, `FakeDeverrouillage`), `core.ssh.sonde_port`,
> carte « Redémarrer le serveur » dans `modules/sante.py`, contrôleur d'orchestration
> `ui/redemarrage_controleur.py` (possédé par `MainWindow`, threads démon **non-Qt** pour la
> sonde/le déverrouillage — jamais de QThread à joindre), clés `dropbear_*` (`core/profils.py`),
> fixtures + entrées `core/fake_fixtures.py`, `tests/test_redemarrage.py` (37 tests). `pytest`
> 1587 verts, `--fake --smoke` code 0. Reconnexion à travers la fenêtre de reboot : réutilise
> `MainWindow._password_cache` existant (déjà survivant à une déconnexion) via
> `request_connect()`, désormais renvoyant un bool pour détecter une saisie annulée au retour.
> Pas de case « je confirme être joignable » (décision assumée, cf. rapport) : le texte de
> `confirm_action` porte l'avertissement, et son couple bouton `danger` + défaut sur Annuler
> fait déjà office de confirmation. **À valider sur le vrai serveur** : tout le §« À valider »
> ci-dessous reste ouvert (aucun serveur chiffré disponible en développement).
>
> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (**00**), de la page **Santé serveur** (**06**, où vit l'action) et de
> l'**historique** (**24**). Reprend telle quelle la **discipline passphrase-sur-stdin** de la
> brique **10** (secret jamais en argument, jamais au journal). **Jumelle serveur : brique 45**,
> qui met en place `dropbear-initramfs` sur le serveur (sans elle, le déverrouillage distant
> n'existe pas). Cette brique-ci ne modifie **que** la page Santé et le socle SSH ; le contenu
> pédagogique de mise en place vit dans la 45.
>
> Besoin utilisateur : **redémarrer le serveur depuis l'appli**, sans brancher écran/clavier.
> Le disque racine est **chiffré (LUKS)** : au démarrage, le serveur s'arrête sur l'invite
> « tapez la passphrase » **avant** que le réseau et SSH normaux soient là. La valeur de la
> brique n'est donc pas d'envoyer `reboot` (trivial) mais de **gérer l'après** : attendre le
> retour du serveur, **taper la passphrase dans l'appli** pour le déverrouiller à distance, puis
> se reconnecter — le tout sans ouvrir un seul terminal.

## Décision structurante n°1 — le travail, c'est l'après

`sudo reboot` est une ligne. Ce que la brique ajoute et qui **n'existe pas aujourd'hui** :

- **Il n'y a pas de reconnexion automatique** dans l'appli — [ui/main_window.py:1571](../ui/main_window.py:1571)
  le dit : la reconnexion est « à la demande ». La brique introduit une **séquence d'attente +
  reconnexion** pilotée.
- Pendant la fenêtre « verrouillé », le SSH normal ne répond pas encore. Le déverrouillage passe
  par un **second point d'entrée SSH** (le `dropbear` de l'initramfs), sur un **autre port** et
  avec une **autre clé d'hôte** — c'est une connexion transitoire, distincte de la connexion
  persistante du socle.

## Décision structurante n°2 — la passphrase se tape à la main, en RAM, jamais stockée

La passphrase LUKS est saisie **à chaque redémarrage** dans un dialogue de l'appli (champ masqué),
gardée en **mémoire vive** le temps de l'envoyer à `cryptroot-unlock` sur **stdin**, puis oubliée.
Elle n'est **jamais** journalisée (seule sa longueur peut l'être, comme la brique 23), **jamais**
écrite sur le disque. **Contraste assumé avec la brique 10** : là, le coffre (brique 08) peut
mémoriser la passphrase du disque de sauvegarde ; **ici non** — l'utilisateur veut la taper lui-même
à chaque fois, et une passphrase de disque **racine** mémorisée ferait passer quiconque ouvre le
coffre de « rien » à « accès au serveur déchiffré ». Aucune option « retenir » n'est proposée.

## Décision structurante n°3 — redémarrage seulement, jamais d'extinction

L'appli propose **`reboot`** et **rien d'autre**. Un `shutdown`/`poweroff` laisserait le serveur
**éteint**, et rien en SSH ne peut le rallumer (il faudrait du Wake-on-LAN ou un accès physique).
Le reboot, lui, **revient toujours** — au pire jusqu'à l'invite LUKS, que l'appli sait franchir.
On n'offre que ce qui est récupérable à distance (même prudence que la brique 43 sur le firmware).

## À livrer

### 1. `core/redemarrage.py` — constructeurs et parsing (purs, sans Qt)

**Détection préalable** (adapte l'avertissement, cf. §4). Aucune écriture ; lecture seule.

- `build_detect_luks_cmd()` — le disque **racine** est-il chiffré ? Proposition **à valider** :
  ```sh
  sh -c 'test -s /etc/crypttab && echo CRYPTTAB;
         lsblk -no TYPE "$(findmnt -no SOURCE / 2>/dev/null)" 2>/dev/null'
  ```
  `parse_luks_racine(sortie) -> bool` : vrai si `crypttab` non vide **ou** si la chaîne du
  périphérique racine contient un maillon `crypt`. Illisible → `False` prudent **mais** on
  n'empêche jamais le reboot pour autant (voir §4, le cas « inconnu »).
- `build_detect_dropbear_cmd()` — le déverrouillage distant est-il en place ? Proposition **à
  valider** (le chemin varie selon la version : `/etc/dropbear/initramfs/` récent,
  `/etc/dropbear-initramfs/` ancien) :
  ```sh
  sh -c 'dpkg-query -W -f=. dropbear-initramfs 2>/dev/null &&
         { test -s /etc/dropbear/initramfs/authorized_keys ||
           test -s /etc/dropbear-initramfs/authorized_keys; } && echo PRET'
  ```
  `parse_dropbear_pret(sortie) -> bool`.

**Commandes d'action** (une fonction par geste, aucune composition libre) :

- `build_reboot_cmd()` → `sudo reboot` (écrit hors Docker → `sudo`, cf. §5).
- `build_cryptroot_unlock_cmd()` → `cryptroot-unlock` (exécuté **dans** la session dropbear, qui
  tourne déjà en root : **pas** de `sudo` là-dedans). La passphrase arrive sur stdin.

Aucune commande interdite, **aucun `shutdown`/`poweroff`**, aucun `rm -r`.

### 2. `core/deverrouillage.py` — connexion transitoire vers dropbear (+ fake)

Un petit service **distinct de `SshService`** (dont les contrats de connexion persistante ne
doivent pas bouger). Rôle : ouvrir une connexion **jetable** vers le dropbear de l'initramfs,
lancer `cryptroot-unlock`, lui livrer la passphrase, constater le succès, refermer.

- **Point d'entrée** : `dropbear_host` (défaut = `host`), `dropbear_port`, `dropbear_user`
  (défaut `root`), **authentification par clé** `dropbear_key_path` — voir §3 et la contrainte
  ci-dessous.
- **Clé d'hôte séparée** : le dropbear de l'initramfs présente **sa propre** clé d'hôte, ≠ celle
  du serveur en marche. Le magasin TOFU du socle (`_KnownHostsStore`, indexé par nom d'hôte)
  **refuserait** une clé changée pour le même hôte. → mémoriser/valider cette clé **séparément**,
  indexée par **(hôte, port)** ou dans un magasin dédié `known_hosts_unlock.json`. **Contrat
  ferme** : ne jamais réutiliser ni écraser l'entrée TOFU du serveur normal.
- **Passphrase** : `cryptroot-unlock` invite sur son tty et lit la réponse. C'est le **motif
  interactif** de la brique 23 (pty ; c'est le programme distant qui coupe l'écho), ou un envoi
  unique sur stdin. Dans les deux cas : jamais au journal (longueur seule), jamais stockée.
- **Succès** : `cryptroot-unlock` rend la main et la session dropbear se ferme quand le disque
  est ouvert (le boot reprend). `deverrouiller(passphrase) -> (ok: bool, message: str)`.
- **Contrainte auth par clé** : dropbear-initramfs **n'accepte pas** de mot de passe (ni PAM ni
  `passwd` dans l'initramfs). Le déverrouillage distant **exige donc une paire de clés**, même si
  la connexion normale se fait par mot de passe. La clé publique est posée dans l'initramfs par
  la **brique 45** ; `dropbear_key_path` pointe la clé privée correspondante côté PC. → **point
  d'intégration 44↔45** : c'est la même clé (réutiliser `key_path`/`install_key_path` si déjà en
  place, sinon une clé dédiée générée par la 45).
- **Fake** : `FakeDeverrouillage` — `deverrouiller(...)` rend `(True, …)` sans réseau. Le mode
  `--fake` ne simule pas un vrai cycle initramfs (cf. §Fixtures).

### 3. Socle (`core/ssh.py`) — presque rien

La **reconnexion** finale réutilise `SshService.connect_to(...)` existant : rien à ajouter côté
exécution. Seuls ajouts éventuels, additifs et sans casser de contrat :

- un utilitaire de **sonde de port** non bloquant (TCP connect avec timeout court, dans un
  worker) pour savoir *quand* un port répond — sert à l'orchestration §5. S'il existe déjà un
  équivalent (`ssh_tunnel.find_free_local_port` ne convient pas), l'ajouter ici, testable à part.
- **Conserver de quoi se reconnecter** à travers la fenêtre de reboot. Aujourd'hui la déconnexion
  vide les secrets (`_oublier_sudo_si_deconnecte`, memo mémoire). En **auth par clé** : trivial
  (le chemin de clé est dans la config). En **auth par mot de passe** : la séquence doit **retenir
  le mot de passe SSH** le temps de l'aller-retour (ou le redemander au retour). À trancher à
  l'implémentation ; le documenter.

### 4. Page **Santé serveur** (`modules/sante.py`) — nouvelle carte « Redémarrer le serveur »

Une carte dédiée, en bas de la page, visuellement marquée comme sensible (bouton `danger`).

**Détection à l'ouverture** (lecture seule, **sans sudo**, donc jamais d'invite : via
`run_async`, comme les lectures existantes de la page) → adapte l'avertissement de la carte :

| État détecté | Message de la carte |
|---|---|
| Racine **non chiffrée** | « Le serveur redémarrera et reviendra seul. » (cas simple) |
| LUKS **+ dropbear prêt** | « Disque chiffré : tu devras **taper ta passphrase** ici après le redémarrage. Sois joignable : **même réseau local**, ou VPN sur **une autre machine** que ce serveur. » |
| LUKS **sans** dropbear | « ⚠ Le déverrouillage distant **n'est pas configuré** : après le redémarrage, le serveur attendra la passphrase et il faudra un **accès physique**. Mets-le en place d'abord → » **avec un renvoi** vers le parcours *Base saine* (chapitre optionnel de la brique 45). |
| Inconnu (détection illisible) | Traiter comme « LUKS sans dropbear » (le côté sûr : on prévient du risque d'accès physique). |

**Le clic « Redémarrer »** :

1. `confirm_action(..., danger=True)` montrant `sudo reboot` **et** un texte qui rappelle le
   prérequis réseau et, si dropbear manque, le **piège de l'accès physique**. (Une case
   « je confirme être joignable / le déverrouillage est en place » peut renforcer, à décider.)
2. `preparer_sudo(self, cmd, self._ssh)` — geste explicite, mot de passe réutilisé du SSH dans le
   cas nominal ; abandon si `None`.
3. envoi de `sudo reboot` ; la connexion tombe **normalement** (ne pas l'afficher comme une
   erreur) ; bascule en état **« Redémarrage en cours »**.

**Orchestration « Redémarrage en cours »** (la partie délicate — la loger près du propriétaire de
la connexion, `main_window`, ou dans un petit contrôleur qu'il possède ; la carte n'affiche que la
progression) :

1. attendre que le serveur **tombe** puis **revienne** (sonde de port, §3) ;
2. si LUKS+dropbear : quand le **port dropbear** répond → ouvrir un **dialogue passphrase**
   (masqué) → `core.deverrouillage.deverrouiller(passphrase)` → en cas d'échec (mauvaise
   passphrase), reproposer la saisie ;
3. quand le **port SSH normal** répond → `connect_to(...)` avec les identifiants retenus (§3) ;
4. retour à l'état « connecté » ; message de conclusion. **Rappeler à l'utilisateur d'aller
   vérifier lui-même que ses services répondent** (même esprit que la brique 20).

**Historique (brique 24)**, au moment où le résultat est connu, **sans commande brute ni secret** :
« Redémarrage demandé » (`info`), « Serveur déverrouillé et reconnecté » (`reussite`),
« Échec du déverrouillage à distance » / « Serveur injoignable après le redémarrage » (`probleme`).

### 5. Config (nouvelles clés — défauts de `core/config.py`, **par profil**)

| Clé | Défaut | Rôle |
|---|---|---|
| `dropbear_port` | `0` | Port du dropbear-initramfs (`0` = déverrouillage distant non configuré) |
| `dropbear_host` | `""` | Hôte du point d'entrée de déverrouillage (vide → même que `host`) |
| `dropbear_user` | `root` | Compte du dropbear-initramfs (root par convention) |
| `dropbear_key_path` | `""` | Clé privée SSH de la connexion de déverrouillage (publique posée dans l'initramfs par la brique 45) |

Ces clés sont **par profil** (comme le reste depuis la 16) : un profil peut viser un serveur non
chiffré (tout à `0`/vide → l'orchestration saute l'étape déverrouillage).

## Ce qu'on refuse — et qu'on explique

| Geste absent | Raison |
|---|---|
| `shutdown` / `poweroff` | laisserait le serveur éteint ; rien en SSH ne le rallume — accès physique requis, donc hors d'un bouton |
| Mémoriser la passphrase LUKS racine (coffre) | elle donne le serveur déchiffré ; tapée à la main à chaque fois, en RAM seule (cf. Décision n°2) |
| Redémarrage automatique (cron, routine, planificateur) | jamais : un reboot est toujours un geste humain explicite, comme la restauration (brique 20) |
| Déverrouillage par mot de passe sur dropbear | l'initramfs n'a pas de mot de passe ; auth **par clé** obligatoire (Décision §2 de la brique 45) |

## Fixtures (mode `--fake`)

- Détection : `redemarrage_detect_luks.txt` (racine chiffrée : `CRYPTTAB` + un `crypt`) et
  `redemarrage_detect_dropbear.txt` (`PRET`) — pour exercer le cas « LUKS + dropbear prêt ».
- `reboot` : entrée fake **no-op code 0** (rien n'est redémarré). Le `FakeSshService` ne coupe
  pas vraiment la connexion.
- **Portée du fake assumée** (règle « mode fake recentré », CLAUDE.md) : le `--fake --smoke`
  vérifie que **la carte se construit**, que la détection se parse et que le clic déclenche la
  confirmation — il **ne rejoue pas** un cycle chute→dropbear→déverrouillage→reboot (réseau réel,
  seconde connexion paramiko, clé d'hôte : non simulables utilement). Le service de déverrouillage
  utilise `FakeDeverrouillage` (succès immédiat). Comme la brique 23, l'interactivité de
  déverrouillage **renonce en partie au fake**, motivé ici. La séquence complète est **à valider
  sur le vrai serveur** (§dernier).

## Tests — `tests/test_redemarrage.py` (sans Qt)

- `parse_luks_racine` : `CRYPTTAB` → `True` ; chaîne avec `crypt` → `True` ; sortie vide → `False` ;
  illisible → `False` sans exception.
- `parse_dropbear_pret` : `PRET` → `True` ; absent → `False`.
- Constructeurs : `build_reboot_cmd()` == `sudo reboot` ; `build_cryptroot_unlock_cmd()` contient
  `cryptroot-unlock` et **ne contient pas** `sudo` ; **aucune** commande de ce module ne contient
  `shutdown`, `poweroff`, `rm -r`, ni `prune`.
- Choix du message d'avertissement (fonction pure `avertissement(luks: bool, dropbear: bool) ->
  cas`) : les 4 cas du tableau §4, dont « inconnu » traité comme « sans dropbear ».
- `core.deverrouillage` (partie pure/testable) : construction de la cible de connexion
  (hôte/port/user/clé) à partir de la config ; la passphrase **n'apparaît pas** dans la chaîne de
  commande (passée sur stdin). Le magasin de clé d'hôte de déverrouillage est **distinct** de
  celui du serveur normal.

## Critères d'acceptation

- `pytest` vert (**code de sortie 0**) ; `python main.py --fake --smoke` → code 0.
- En `--fake` : la carte « Redémarrer le serveur » apparaît sur Santé, affiche le bon avertissement
  (cas « LUKS + dropbear prêt » via les fixtures) ; le clic ouvre `confirm_action` avec `sudo
  reboot` exact.
- **Le mot de passe sudo et la passphrase LUKS n'apparaissent nulle part** (journal, console,
  commande affichée, historique).
- Sur un profil « racine non chiffrée » (clés dropbear à `0`/vide), la carte dit « reviendra seul »
  et l'orchestration ne cherche jamais à déverrouiller.
- Aucune commande `shutdown`/`poweroff` nulle part ; aucun déclenchement automatique de reboot.

## À valider sur le vrai serveur (comme les gestes LUKS de la brique 10)

Points qui **ne peuvent pas** être garantis en `--fake` et doivent être éprouvés avant de clore :

1. les commandes de détection (`build_detect_luks_cmd`, `build_detect_dropbear_cmd`) sur le vrai
   Ubuntu 26.04 — chemins `/etc/dropbear/initramfs/` vs `/etc/dropbear-initramfs/` ;
2. la **connexion transitoire** au dropbear : bon port, **auth par clé** acceptée, **clé d'hôte**
   mémorisée séparément sans percuter le TOFU normal ;
3. l'interaction avec **`cryptroot-unlock`** : format exact de l'invite, réception de la passphrase
   sur stdin, signal de succès, fermeture propre de la session ;
4. la **reconnexion** au retour (identifiants retenus, port normal).

Repli si un point coince : l'appli **redémarre + attend + reconnecte**, et le déverrouillage se
fait autrement cette fois-là — la carte reste utile, seule l'étape §4.2 est neutralisée.

## Hors périmètre

- La **mise en place** de dropbear-initramfs sur le serveur → **brique 45**.
- Déverrouillage automatique par serveur de clés (Tang/Clevis) ou TPM — écartés au profit de la
  passphrase tapée à la main (autre modèle de sécurité, cf. la discussion de conception).
- Extinction, Wake-on-LAN, IPMI/BMC, reboot planifié.
- Reconnexion automatique **générale** de l'appli (hors fenêtre de reboot) — reste « à la demande ».


## Révision du 27/09/2026 — détection de la racine chiffrée

`build_detect_luks_cmd` ne regarde plus `/etc/crypttab` : depuis la révision de la brique 10,
un disque de sauvegarde ouvert au démarrage y a sa ligne sans que la racine soit chiffrée — la
carte aurait attendu dropbear à tort. Seule compte la chaîne des périphériques de « / »,
parents compris : `lsblk -snlo TYPE "$(findmnt -nvo SOURCE /)"` (`-s` : une racine LVM sur
LUKS, l'installation chiffrée par défaut d'Ubuntu, donne bien `crypt` ; `-v` : sans le suffixe
`[/@]` d'un sous-volume btrfs). La condition shell équivalente,
`CONDITION_RACINE_CHIFFREE`, est partagée avec le chapitre dropbear (brique 45). À valider sur
le vrai serveur.
