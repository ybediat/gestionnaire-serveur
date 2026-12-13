# Brique 59 — Sauvegarde vers un second serveur (réplication hors-site automatique)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (00), de la brique **04 Sauvegardes**, de la brique **12** (moteur de
> parcours) et de sa fusion avec la **19** (connexions multi-cibles, `cible`/`definir_ssh`
> dans `core/parcours.py`), de la **15** (script cron) et de la **16** (profils/config).
> S'appuie sur l'abstraction `Destination` de la brique **10** (`modules/disque.py`).
>
> Besoin utilisateur : Yannis veut une **deuxième copie** de ses sauvegardes critiques
> (notamment son logiciel métier) sur un **second serveur physique**, en plus — jamais à
> la place — de la destination locale (Interne ou Disque externe). Décidé en discussion :
> le serveur A (celui que l'appli pilote) **pousse** vers le serveur B, plutôt que B ne
> vienne tirer — ça reste dans la même mécanique que le script cron existant (brique
> 15/36), qui régénère tout depuis un seul endroit à chaque changement de réglage. Un
> pull demanderait un second script indépendant, avec sa propre crontab sur B, à tenir
> synchronisé séparément à chaque évolution des réglages : plus de surface, pour un gain
> qui n'a de sens que si on redoutait spécifiquement une clé de push volée — couvert plus
> bas par la rétention indépendante sur B.
>
> **Périmètre de cette brique (marche 1)** : un réglage **global**, qui réplique TOUTES
> les sauvegardes produites. Le choix **par source** (ex. : seulement le logiciel métier,
> pas Nextcloud) est la brique **60**, volontairement séparée.

## Principe

1. Un parcours pédagogique (nouveau fichier, catégorie `installation`) prépare la liaison :
   génère une clé dédiée sur A, se connecte une fois à B (moteur multi-cibles de la 19)
   pour y créer un compte **restreint** et y autoriser cette clé, vérifie que le lien
   fonctionne, puis active le réglage.
2. Une fois activée, la réplication est **transparente** pour tout le reste de l'appli :
   le script cron (15/36) pousse la destination active (`destination_sauvegarde(config).dir`
   — Interne ou Disque externe, brique 10, inchangée) vers B après l'avoir produite ; un
   bouton manuel fait la même chose à la demande.
3. **Aucune commande de dump n'est modifiée.** Le point d'intégration est unique : un
   `rsync` ajouté en bout de chaîne, après que la sauvegarde locale existe déjà.

## Pourquoi un parcours, et pas une page comme la brique 10

La brique 10 (disque local) est une page ordinaire parce qu'elle ne parle qu'à **une**
connexion SSH, celle déjà ouverte par l'appli. Ici, la mise en place a besoin d'une
**seconde** connexion SSH vivante (vers B) pendant l'installation — et la seule pièce du
projet qui sait déjà faire ça proprement est le moteur multi-cibles du parcours
(`cible="primaire"|"replica"|...`, `DeroulementParcours.definir_ssh`, garde-fou paresseux
`_verifier_cible_prete`), construit et validé pour la réplication PostgreSQL (brique 19,
fusionnée dans `parcours/postgresql.py`). Une page normale n'a aucun mécanisme pour ouvrir
une connexion SSH secondaire ; le réinventer serait dupliquer ce que le parcours sait déjà
faire. Une fois la liaison posée, plus aucune double connexion n'est nécessaire — comme
pour la réplication, où c'est ensuite Postgres qui tourne seul ; ici c'est le cron de A qui
tourne seul.

## Sécurité — règles non négociables

- **Compte dédié restreint sur B**, jamais un compte existant. `authorized_keys` de ce
  compte force la commande (`command="rrsync <chemin>",no-pty,no-agent-forwarding,` `
  no-X11-forwarding,no-port-forwarding <clé>`) : la clé ne permet **ni shell, ni lecture/
  écriture hors du dossier confié**.
  **À valider sur le vrai serveur** : l'emplacement exact du script `rrsync` fourni par
  le paquet `rsync` sur Ubuntu (`/usr/share/rsync/scripts/rrsync`, parfois livré compressé
  selon la version — prévoir un repli `gunzip` si besoin, comme les autres gestes LUKS de
  la brique 10 restent à valider en vrai).
- **La commande de push ne contient JAMAIS `--delete` ni `--remove-source-files`** (règle
  testée, au même titre que les commandes interdites de `CLAUDE.md`). Ça ne suffit
  pas : une clé volée choisit ses propres options. **La garde est côté B** (11/12/2026) :
  `rrsync -no-del` (rsync ≥ 3.2.4) refuse toute suppression, `-no-overwrite` (versions
  plus récentes) tout écrasement ; options détectées dans `rrsync -help` (une option
  inconnue ferait échouer rrsync), rsync trop ancien → l'étape `compte_distant`
  prévient (marqueur `RRSYNC_SANS_NO_DEL`). Ça marche sans effort particulier ici : tous les noms de fichiers produits par
  l'appli portent déjà un horodatage (`maria-all_*.sql.gz`, `mongo-all_*.archive.gz`,
  l'archive Nextcloud, etc.) donc rien n'est jamais écrasé par une repousse.
- **La rétention sur B est un job indépendant**, une entrée crontab posée **une fois** à
  l'installation dans le crontab du compte restreint lui-même (`crontab -u <compte> -`,
  même mécanique que la brique 15 note déjà pour A), **jamais accessible via la clé
  poussée depuis A**. Elle garde **toujours** les `GARDER_MIN_DISTANT` (3) fichiers les
  plus récents de chaque dossier, quel que soit leur âge : un envoi en panne plus long
  que la rétention, ou un A perdu et reconstruit lentement, ne vide jamais B.
- **Un envoi raté se voit** (11/12/2026) : le script cron note `<code> <epoch>` dans
  `~/.backup-distant/dernier-envoi` (carte « Copie hors-site »), et `$REPLI` passe le
  battement de cœur Kuma en `down` (`msg=copie-hors-site-en-echec`), sans toucher `$CODE`.
- **Le push n'envoie que les fichiers de moins de `retention_jours`** (`find -mtime -N`
  + `--files-from`) : sinon un paquet local plus vieux que la rétention de B faisait
  l'aller-retour chaque nuit (A garde un nombre de paquets, B un nombre de jours).
- **Script de nuit figé** : la commande de push est écrite dans le script à « Installer /
  mettre à jour la planification ». La page Sauvegardes auto et la carte « Copie
  hors-site » comparent le script installé aux réglages (`script_a_jour`) et demandent la
  mise à jour quand ils diffèrent.
- **La clé privée n'est PAS root** : le script cron de la brique 15 tourne sous le compte
  SSH normal (pas de sudo possible dans un cron sans terminal — limite déjà actée dans
  `PLAN.md`). La clé dédiée vit donc dans le dossier personnel de ce compte
  (`~/.backup-distant/id_backup`), jamais sous `/etc`.
  **Piège de quoting** : `~` ne s'étend **pas** entre guillemets (`"~/x"` reste littéral en
  shell). Résoudre le chemin absolu **une fois**, à la génération de la clé (`ssh-keygen`
  écrit avec un `~` non quoté dans la commande figée du parcours), puis **relire** ce
  chemin résolu (`readlink -f ~/.backup-distant/id_backup` ou équivalent) pour le stocker
  tel quel dans la config — `core/backup_distant.py` ne manipule ensuite qu'un chemin
  absolu déjà résolu, toujours passé à `shlex.quote`.
- Le mot de passe/la passphrase ne sont jamais en jeu ici (clé sans passphrase, comme les
  autres clés dédiées du projet — pgtunnel, dropbear) : rien de nouveau à protéger côté
  secrets, mais la clé privée elle-même doit rester `chmod 600`.

## Config — nouvelles clés (`core/profils.py`, `PROFIL_DEFAULTS`)

| Clé | Défaut | Rôle |
|---|---|---|
| `backup_remote_enabled` | `False` | Bascule globale : réplication vers un second serveur active |
| `backup_remote_host` | `""` | Hôte SSH du second serveur tel qu'il est joignable depuis le serveur principal |
| `backup_remote_port` | `22` | Port SSH correspondant, éventuellement différent du port utilisé sur le réseau local |
| `backup_remote_user` | `"backupdrop"` | Compte restreint créé sur B par le parcours |
| `backup_remote_dir` | `"/srv/sauvegardes-recues"` | Chemin choisi sur B ; cette valeur est proposée par défaut |
| `backup_remote_key_path` | `""` | Chemin absolu résolu de la clé privée dédiée sur A (rempli par le parcours, jamais tapé à la main) |
| `backup_remote_retention_jours` | `30` | Purge côté B, appliquée par le job local à B, indépendant de A ; réglable dans le parcours (étape `retention_distante`, ajoutée le 11/09/2026) et rejouable seule à tout moment |

## Emplacement sur B — pas de gestion de disque distant

`backup_remote_dir` est un **chemin configurable**, avec une valeur conventionnelle par défaut, exactement comme `backup_dir`
(brique 04) ou `crypt_mount` (brique 10) : l'appli écrit dessus sans savoir ni se soucier
de ce qu'il y a dessous. Construire un vrai sélecteur de disque sur B rejouerait toute la
mécanique de la brique 10 (scan, LUKS, montage) mais pointée sur un second serveur — hors
de proportion avec le besoin. À la place, une étape **manuelle et optionnelle**, avant la
création du compte, explique que monter un disque dédié à cet endroit sur B est une
opération `mount`/`fstab` ordinaire, à faire soi-même hors de l'appli, avant ou après avoir
suivi le parcours ; si personne ne monte rien, le dossier vit sur le disque système de B —
ni plus ni moins exposé que `/srv/backups` ne l'est sur A aujourd'hui.

## Nouveau module `core/backup_distant.py` (fonctions pures, sans Qt)

```python
@dataclass
class CibleDistante:
    host: str
    port: int
    user: str
    dir: str
    key_path: str

def cible_distante(config) -> CibleDistante | None:
    """None si backup_remote_enabled est faux ou host vide (réplication non configurée)."""

def build_push_cmd(cible: CibleDistante, source_dir: str) -> str:
    """( cd <destination> && find <id>… -type f ! -name '.*' -mtime -<jours> -print0 |
       rsync -e "ssh … -o StrictHostKeyChecking=yes" -az --no-perms --from0
       --files-from=- . <user>@<host>: )
    JAMAIS --delete ni --remove-source-files (garde testée)."""
```

**Identité du second serveur (11/12/2026).** `ssh` utilise un known_hosts **dédié**
(`~/.backup-distant/known_hosts`, à côté de la clé) sous un alias fixe
(`HostKeyAlias`), jamais le `~/.ssh/known_hosts` du compte. L'étape `compte_distant`
l'écrit avec les clés d'hôte lues par la connexion de l'appli au second serveur
(`cat /etc/ssh/ssh_host_*_key.pub`) ; tout envoi tourne en
`StrictHostKeyChecking=yes` (plus d'`accept-new` depuis le 11/12/2026 : sans ce
fichier, rejouer `compte_distant`). Les échecs SSH connus sont traduits par
`expliquer_echec_ssh`. Cause : un second serveur réinstallé laissait une ancienne clé
dans le known_hosts personnel et la liaison échouait sur le message brut d'OpenSSH.

```python

def build_retention_distante_cmd(remote_dir: str, jours: int) -> str:
    """Ligne crontab pour B, posée UNE FOIS par le parcours :
    par dossier (racine et <id>/) : au-delà des 3 plus récents, supprime ce qui a
    plus de <jours> jours ; fichiers cachés trop vieux supprimés aussi"""
```

Consommé par le parcours (étape de vérification), par `modules/planificateur.py` (script
cron) et par `modules/backups.py`/`modules/disque.py` (bouton manuel) — un seul endroit
qui sait construire la commande de push, comme `destination_sauvegarde` est le seul
endroit qui sait construire un chemin de destination.

## Nouveau parcours `parcours/sauvegarde_distante.py` (catégorie `installation`)

Étapes (`cible="primaire"` = A, déjà connecté ; `cible="distant"` = B, connexion demandée
à l'exécution de la première étape qui la cible, comme pour le réplica) :

| section | étape | cible | type | rôle |
|---|---|---|---|---|
| Clé et stockage | `cle_locale` | primaire | commandes | `ssh-keygen -t ed25519 -f ~/.backup-distant/id_backup -N ""` puis résolution du chemin absolu (voir piège de quoting ci-dessus) |
| | `choisir_dossier` | distant | **speciale** | propose le chemin enregistré ou `/srv/sauvegardes-recues`, valide puis enregistre le choix |
| | `stockage_disque` | distant | manuelle, `optionnelle=True` | pure pédagogie : comment monter un disque dédié sur B si on veut, sans aucune commande |
| Connexion entre les serveurs | `choisir_adresse` | distant | **speciale** | si la connexion à B utilise une adresse privée, demande l'adresse et le port SSH joignables depuis A |
| Compte sur le second serveur | `compte_distant` | **distant** | **speciale**, `sensible=True` | lit la clé sur A puis exécute un `sudo sh -c '…'` unique sur B : crée le compte, le dossier, la clé forcée et la rétention |
| Vérification | `verifier_liaison` | primaire | **speciale** | rejoue `build_push_cmd` avec un fichier de test ; l'échec de `rsync` suffit comme vérification, pas besoin de rouvrir B |
| | `activer_bascule` | primaire | **speciale** (`action_id="activer_backup_distant"`) | écrit `backup_remote_enabled=True` (état local pur, pas de commande serveur — même famille que `declarer_backup_*` de la brique 47) |

**À vérifier avant d'écrire le code** : la clé publique générée sur A doit être **lue** sur
la première connexion (`cat ~/.backup-distant/id_backup.pub`) puis **injectée** dans le
script exécuté sur la seconde (B) — `parcours/postgresql.py` résout déjà exactement ce
problème pour la clé du tunnel de réplication ; regarder comment avant d'écrire un nouveau
mécanisme. `installer_cle_tunnel` (action de `modules/installation.py`) ne convient pas
tel quel : son chemin normal cherche une clé **sur ce PC Windows**, alors qu'ici la clé
vient du serveur A — s'inspirer de son câblage plutôt que l'appeler directement.

`FAKE_ETAT`/`FAKE_CHECKS` : marqueurs pour la génération de clé, la création du compte et
la rétention, sur le modèle de ceux déjà posés pour `pg-replica-tunnel` dans
`core/fake_fixtures.py`.

## Intégration (retouches limitées, comme la brique 10 avec la 04)

- `modules/planificateur.py`, `generer_script(...)` : si `backup_remote_enabled`, ajouter
  **un bloc en fin de script** qui appelle `build_push_cmd` sur `destination_sauvegarde(
  config).dir` — un échec du push est loggé mais **ne fait pas échouer** la sauvegarde
  locale déjà réussie (même logique que « une appli en échec n'arrête pas les suivantes »,
  brique 52).
- `modules/disque.py` (onglet Destination, brique 37) : nouvelle section « Copie hors-site »
  sous les contrôles Interne/Externe existants — état (configuré/non), hôte, bouton
  « Pousser maintenant » (appelle `build_push_cmd`, `run_async`), et un raccourci vers le
  parcours si non configuré.
- Historique (brique 24) : `services.evenement("sauvegarde_distante", …, "reussite"|
  "probleme", …)` à chaque push, cron comme manuel — même contrat que toutes les pages
  depuis la 24, accès défensif (`getattr(self._services, "evenement", None)`).

## Fixtures à ajouter (mode `--fake`)

`ssh-keygen -t ed25519 -f .*backup-distant` · `readlink -f .*id_backup` · création de
compte (`useradd`/`adduser`, no-op 0) · `mkdir -p .*sauvegardes-recues` · écriture de
`authorized_keys` · `crontab -u .* -` · `rsync -e .*ssh.* --` (test et réel, exit 0 en
fake) — **jamais** de fixture qui masquerait un `--delete` : le test de non-régression
(ci-dessous) doit rester la vraie garde, pas la fixture.

## Tests — `tests/test_backup_distant.py` (sans Qt)

- `cible_distante` : `None` si désactivé ou hôte vide ; peuplé sinon.
- `build_push_cmd` : ne contient **jamais** `--delete` ni `--remove-source-files` ; bon
  hôte/port/utilisateur/dossier ; la clé est passée par `-i` avec le chemin résolu, jamais
  un `~` littéral.
- `build_retention_distante_cmd` : bon dossier, bonne ancienneté.
- Script cron (`planificateur.py`) : le bloc de push est présent **seulement** si
  `backup_remote_enabled` ; absent sinon (pas de régression pour qui n'active rien).
- Parcours : garde-fous génériques de `parcours/GUIDE.md` §9 (un seul `sudo` par
  commande, aucune commande interdite, complétude fake, liens `lexique:` valides).

## Critères d'acceptation

- `pytest` vert (code 0) et `python main.py --fake --smoke` code 0.
- `--fake` manuel : le parcours se déroule entièrement (clé générée, connexion au second
  profil demandée puis établie, compte créé, liaison vérifiée, bascule activée) ; l'onglet
  Destination affiche l'état et propose « Pousser maintenant » une fois configuré ; le
  script généré par la page Automatisation contient le bloc de push quand la case est
  active, ne le contient pas sinon.

## Hors périmètre (renvoyé plus loin)

- Choix de la réplication **par source** (ex. : seulement le logiciel métier) → **brique 60**.
- Gestion d'un disque dédié sur B depuis l'appli (scan/LUKS/montage distant) — délibérément
  laissée à la main de l'utilisateur (voir §"Emplacement sur B").
- Plusieurs seconds serveurs, ou second serveur lui-même piloté comme un profil complet.
- Alerte Audit (brique 32) sur l'ancienneté de la dernière réplication réussie — jumelle
  naturelle de `sauvegardes_recentes`/`couverture_sauvegardes`, à faire si le besoin se
  confirme une fois la brique en usage réel.
- Pull (B tire depuis A) — écarté par le raisonnement du §"Principe", pas juste reporté.
