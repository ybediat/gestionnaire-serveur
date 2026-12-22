# Brique 45 — Déverrouillage distant du disque chiffré (étapes du parcours « Base saine »)

> **RÉALISÉE le 16/08/2026.** Livré : chapitre optionnel + conditionnel (7 étapes,
> `condition="test -s /etc/crypttab"`) ajouté EN FIN de `parcours/base_saine.py` (après
> `bilan`, donc 18 étapes au total) ; action spéciale `poser_cle_dropbear` + fonction pure
> `construire_depot_cle_dropbear` dans `modules/installation.py` (enregistrée dans le
> registre d'actions, sur le modèle de `installer_cle_ssh`) ; constantes partagées
> `PORT_DROPBEAR` (2222), `DROPBEAR_DOSSIER`, `DROPBEAR_AUTHORIZED_KEYS` exportées par
> `parcours/base_saine.py` et importées par `modules/installation.py` (une seule vérité,
> comme `COMPTE_TUNNEL`/`OPTIONS_CLE_TUNNEL` pour la brique du tunnel Postgres) ; entrées
> `parcours/lexique.py` (`dropbear`, `initramfs`) ; fixtures `fixtures/apt_install_dropbear.txt`
> + `fixtures/update_initramfs.txt` et entrées `core/fake_fixtures.py` ; la condition commune
> du chapitre réutilise TELLE QUELLE la fixture fixe de la brique 44
> (`redemarrage_detect_luks.txt`), jamais dupliquée. 16 tests ajoutés dans
> `tests/test_base_saine.py` (28 au total dans ce fichier), dont un déroulement complet du
> parcours entier (18 étapes) contre le fake à état et une vérification, via la VRAIE page
> `InstallationPage`, que l'action réelle écrit bien les 4 clés `dropbear_*` et que
> `core.deverrouillage.deverrouillage_configure` bascule à `True`. `pytest` : 1604 verts
> (code 0). `python main.py --fake --smoke` : code 0.
>
> Contexte : appli PySide6 pilotant un serveur via SSH (`PLAN.md`, `CLAUDE.md`). Dépend du moteur
> de parcours (**12**) et du parcours **Base saine** (**13**) qu'elle **enrichit** — cette brique
> n'ajoute **que du contenu** : un **chapitre optionnel** dans `parcours/base_saine.py`, une action
> spéciale, des entrées de lexique, des fixtures, des tests. Le moteur n'est pas modifié. **Jumelle
> appli : brique 44**, qui exécute le redémarrage et le déverrouillage ; sans ces étapes-ci, la 44
> détecte « déverrouillage non configuré » et renvoie ici.
>
> Besoin utilisateur : mettre en place, **de façon optionnelle**, le déverrouillage LUKS **à
> distance** (via `dropbear-initramfs`) — pour pouvoir redémarrer le serveur chiffré depuis l'appli
> (brique 44) sans aller au clavier. Formulation voulue : *« si vous avez choisi un disque chiffré,
> vous avez cette possibilité, ce n'est pas obligatoire, c'est juste plus pratique »*.

## Décision n°1 — optionnel ET conditionnel, portés par le moteur (donnée pure)

Le moteur (brique 12, cf. `parcours/GUIDE.md`) porte **déjà** exactement les deux notions
demandées — **aucun code moteur à écrire** :

- **`optionnelle=True`** sur chaque étape → bouton **« Passer »** mis en avant = *« pas
  obligatoire »* ;
- **`condition`** = *« le disque racine est-il chiffré ? »* → sinon l'étape s'affiche **« non
  concernée »** = *« si vous avez choisi un disque chiffré »*. Commande proposée (**à valider**) :
  `test -s /etc/crypttab` (exit 0 = racine chiffrée = concernée).

S'y ajoutent, comme partout : `check` d'idempotence (« déjà fait ? »), `sensible=True` sur les
gestes qui touchent l'initramfs, pédagogie à 3 niveaux (`essentiel` / `explication` /
`aller_plus_loin`), `aide_echec`, `bilan`, et un titre de `section` pour le chapitre.

## Décision n°2 — auth **par clé** obligatoire, port **dédié** pour lever l'ambiguïté

Deux contraintes techniques structurent le contenu (elles viennent de dropbear-initramfs, pas d'un
choix) :

- **Par clé, jamais par mot de passe** : l'initramfs n'a ni PAM ni `passwd`. Le déverrouillage
  distant **exige une paire de clés**, même si la connexion normale au serveur se fait par mot de
  passe. On **réutilise la clé du PC** déjà posée par l'étape `cle_ssh` de la 13 (`install_key_path`)
  — d'où `requiert=("cle_ssh",)` sur l'étape qui pose la clé dropbear.
- **Port dédié** : la brique 44 sait « c'est l'heure de déverrouiller » parce que le **dropbear**
  répond sur un port **distinct** du SSH normal. On configure donc dropbear sur un port choisi
  (proposition : le même numéro que le SSH normal serait ambigu ; prendre un port dédié, ex.
  `2222`), et on **écrit ce port dans la config** de l'appli — **point d'intégration 45↔44**
  (`dropbear_port`, `dropbear_key_path` = `install_key_path`).

## Le chapitre à ajouter (`parcours/base_saine.py`)

Un chapitre **en fin de parcours** (après `maj_auto`, avant `bilan` — ou juste après `bilan`, à
décider), `section="Déverrouiller le disque chiffré à distance (optionnel)"`. Toutes les étapes :
`optionnelle=True`, `condition="test -s /etc/crypttab"`, `sudo` explicite (hors Docker), un seul
`sudo` par commande, heredocs en `… | sudo tee … >/dev/null`.

| # | etape_id | Type | Contenu (ids, commandes exactes à affiner) |
|---|---|---|---|
| A | `dropbear_intro` | manuelle | **Pourquoi/quand** : disque chiffré = passphrase au démarrage ; sans écran, on veut la taper à distance. Sécurité **inchangée** (la passphrase reste obligatoire, tapée par toi). Prérequis rappelé : tu devras être **sur le même réseau local**, ou avoir le **VPN sur une autre machine** que ce serveur. Case « J'ai compris, continuer ». |
| B | `dropbear_installer` | commandes | check `dpkg-query -W -f=. dropbear-initramfs 2>/dev/null`. Action `sudo apt-get install -y dropbear-initramfs` (timeout 300). Explication : ce qu'est un mini-SSH dans l'[initramfs](lexique:initramfs). |
| C | `dropbear_reseau` | manuelle **ou** commandes | Le point **le moins « un clic »** : le réseau doit monter dans l'initramfs. Souvent le **DHCP suffit** (pilote réseau déjà embarqué) ; sinon, **IP statique** via `IP=` (kernel cmdline / `/etc/initramfs-tools/initramfs.conf`). Étape rédigée pour **vérifier d'abord**, ne configurer que si nécessaire. **À valider sur le vrai serveur** (cf. §À valider). |
| D | `dropbear_port` | commandes | check : le port dédié est déjà dans `dropbear.conf`. Action : écrire `DROPBEAR_OPTIONS="-p <port>"` (ou `/etc/dropbear/initramfs/dropbear.conf` selon version) via `… | sudo tee`. **Écrit aussi `dropbear_port` dans la config de l'appli** (via l'action spéciale E ou une écriture dédiée). |
| E | `dropbear_cle` | **speciale** `poser_cle_dropbear`, `requiert=("cle_ssh",)` | check : la clé publique du PC est dans `/etc/dropbear/initramfs/authorized_keys`. Action spéciale (page) : lire `id_gestionnaire.pub` (posée par `cle_ssh`), l'écrire côté serveur (`… | sudo tee /etc/dropbear/initramfs/authorized_keys`), et **renseigner `dropbear_key_path = install_key_path`** + `dropbear_port` + `dropbear_host`/`dropbear_user`. Repli si pas d'action : étape `manuelle` avec un `BlocAColler` (la clé publique à coller). |
| F | `dropbear_initramfs` | commandes, **sensible** | check : difficile à tester proprement → laisser `verification` légère. Action `sudo update-initramfs -u` (timeout 300). Explication : reconstruit l'image de démarrage pour y **inclure** dropbear + la clé. `sensible` : ça touche le démarrage. |
| G | `dropbear_essai` | manuelle | **Comment tester** — sans redémarrer ici : va dans **Santé → Redémarrer le serveur** (brique 44), l'appli te demandera la passphrase après le reboot. `bilan` : ce qui est en place, et le rappel réseau. **Aucune commande** (le parcours ne redémarre jamais — cf. brique 44 §Décision n°3). |

Chemins `/etc/dropbear/initramfs/` **à confirmer** (variante `/etc/dropbear-initramfs/` sur
certaines versions) — voir §À valider.

## Action spéciale `poser_cle_dropbear` (fournie par `modules/installation.py`)

Sur le modèle de `installer_cle_ssh` (brique 13), enregistrée dans le registre d'actions de la page :

1. lire la **clé publique** du PC (`id_gestionnaire.pub`, celle de `cle_ssh`) ;
2. l'**écrire** dans l'initramfs côté serveur : `cat >> /etc/dropbear/initramfs/authorized_keys`
   enveloppé pour root (`… | sudo tee -a …`), la clé passant par le contenu (jamais un secret ici,
   c'est une clé **publique**) ;
3. **renseigner la config** du profil : `dropbear_key_path = install_key_path`, `dropbear_port`
   (celui de l'étape D), `dropbear_host` (= `host`), `dropbear_user = root` — c'est **ce qui rend
   la brique 44 opérationnelle**.

En `--fake` : aucune écriture réelle, marqueur fake posé, config de profil factice renseignée.

## Scénario fake (fixtures + `FAKE_ETAT`/`FAKE_CHECKS`)

Décision : dans le scénario fake de la 13 (Kubuntu fraîchement installé), **rendre la `condition`
`test -s /etc/crypttab` vraie** (marqueur fixe « racine chiffrée ») pour que le chapitre soit
**concerné** et donc pleinement exercé/testé — sinon toutes ces étapes seraient « non concernées »
et le fake ne verrait passer aucune de leurs commandes (la complétude fake les exige de toute façon).

- `FAKE_CHECKS` : `crypttab_present`, `dropbear_installe`, `dropbear_port_ok`, `dropbear_cle_ok`
  (+ le check de reconstruction si présent). `test -s /etc/crypttab` → exit 0 fixe.
- `FAKE_ETAT` : la dernière commande de chaque étape pose son marqueur (`apt-get install -y
  dropbear-initramfs` → `dropbear_installe`, `update-initramfs -u` → marqueur, etc.).
- Fixtures (`fixtures/`) : `apt_install_dropbear.txt`, `update_initramfs.txt` (sortie réaliste et
  **courte** « Generating /boot/initrd.img-… »), et les `tee`/`dpkg-query` couverts par les regex
  génériques ou une entrée dédiée. **Garde-fou fixtures (CLAUDE.md)** : n'ayant pas de serveur,
  garder ces sorties **courtes et sûres** ; la fidélité réelle est validée à part (§À valider).

## Tests — `tests/test_base_saine.py` (compléments, sans Qt, tests de DONNÉES)

Les garde-fous globaux de la 12 (un `sudo`/commande, commandes interdites, complétude fake, liens
lexique valides) couvrent déjà ces étapes. En plus :

- chaque étape du chapitre a `optionnelle is True` et une `condition` non vide ;
- `dropbear_cle.requiert` contient `cle_ssh` ;
- **aucune** commande du chapitre ne contient `reboot`/`shutdown`/`poweroff` (le parcours ne
  redémarre jamais), ni `mkfs`/`dd`/`rm -r` ;
- `dropbear_initramfs.sensible is True` ;
- les nouveaux termes `initramfs` / `dropbear` existent dans `parcours/lexique.py` (le test
  anti-lien-mort de la brique 35 l'impose déjà si on les référence).

## Critères d'acceptation

- `pytest` vert (**code 0**) ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel, parcours « Base saine » : le chapitre « Déverrouiller le disque chiffré à
  distance (optionnel) » apparaît ; ses étapes ont un bouton **« Passer »** visible ; avec la
  `condition` fake vraie, « Tout vérifier » les montre **orange** (à faire), et « Exécuter » les
  déroule jusqu'au vert (sorties `apt`/`update-initramfs` visibles, clé simulée posée) ; l'action
  spéciale renseigne bien `dropbear_port`/`dropbear_key_path` dans le profil (vérifiable).
- Sur un profil **non chiffré** (condition fausse), les étapes s'affichent **« non concernée »**
  avec l'explication, et rien ne s'exécute.
- Le journal trace chaque commande, **jamais** aucun secret ; aucune étape ne redémarre le serveur.

## À valider sur le vrai serveur (Ubuntu 26.04 chiffré)

- chemins de config dropbear : `/etc/dropbear/initramfs/` vs `/etc/dropbear-initramfs/`, et la
  bonne façon d'y fixer le **port** (`dropbear.conf` / `DROPBEAR_OPTIONS`) ;
- **le réseau dans l'initramfs** (étape C) : DHCP suffit-il, ou faut-il une IP statique via `IP=` ?
  C'est le point le plus dépendant du matériel/réseau — prévoir le repli manuel guidé ;
- que la clé **Ed25519** de `cle_ssh` est acceptée par le dropbear de cette version ;
- que `update-initramfs -u` embarque bien dropbear + la clé, et que l'ensemble présente ensuite le
  port dédié attendu par la brique 44.

## Hors périmètre

- L'**exécution** du redémarrage et du déverrouillage → **brique 44**.
- Déverrouillage **automatique** (Tang/Clevis, TPM) — autre modèle de sécurité, écarté.
- Changement du port SSH **normal** (refus assumé de la 13 inchangé) ; le port **dropbear** est un
  réglage distinct, sans incidence sur l'accès normal.
- Chiffrement d'un disque déjà installé, choix du chiffrement à l'installation d'Ubuntu (fait par
  l'utilisateur dans l'installateur, hors appli).


## Révision du 27/09/2026 — condition du chapitre

La condition commune n'est plus `test -s /etc/crypttab` mais
`core.redemarrage.CONDITION_RACINE_CHIFFREE` (chaîne `lsblk -s` de « / ») : un disque de
sauvegarde ouvert au démarrage (brique 10 révisée) ajoute une ligne à crypttab sur un système
qui peut être en clair — le chapitre dropbear s'y serait affiché « concerné » à tort.
