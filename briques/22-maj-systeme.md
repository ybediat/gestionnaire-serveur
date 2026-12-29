# Brique 22 — Mises à jour système (APT)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (00), et touche **deux pages existantes** : **06 Santé serveur** (affichage)
> et **05 Mises à jour** (nouveau cadre + action). Reprend le mécanisme `sudo -S` par stdin
> des briques **10/12** (`modules/console.py::_prepare_sudo`).
>
> Besoin utilisateur : savoir si le **système** (paquets Ubuntu) a des mises à jour en attente
> — dont des mises à jour de sécurité — et pouvoir les appliquer, sans quitter l'appli. Jusqu'ici
> l'appli ne parle que des **images Docker** : « tout est à jour » y signifie « les conteneurs
> sont à jour », ce qui est trompeur.

## Décision structurante : lecture sans sudo, action avec sudo

Rafraîchir l'index APT (`apt-get update`) demande root ; **le lire ne demande rien**. Toute la
partie **information** de cette brique est donc en lecture seule, exécutable à tout moment sans
mot de passe, et Ubuntu rafraîchit l'index tout seul (`apt-daily.timer`, ≈ 1×/jour).

Conséquence obligatoire : puisqu'on lit un index qui peut dater, **la fraîcheur de l'index est
affichée partout où le nombre de paquets l'est**. « 0 mise à jour » sur un index vieux de deux
semaines est un mensonge ; l'appli doit dire « d'après l'index du 21/07 ». Un index de plus de
`apt_index_warn_hours` heures affiche un chip d'avertissement et invite à « Actualiser l'index ».

Seuls **trois** gestes demandent sudo, tous déclenchés par un clic explicite : actualiser
l'index, appliquer les mises à jour, appliquer les mises à jour de sécurité seules.

## À livrer

### 1. `core/apt.py` — constructeurs et parsing (pur, sans Qt)

```python
@dataclass(frozen=True)
class EtatApt:
    total: int              # paquets pouvant être mis à jour (-1 = inconnu)
    securite: int           # dont mises à jour de sécurité (-1 = inconnu)
    index_epoch: int        # date du dernier `apt-get update` réussi (0 = inconnue)
    reboot: bool            # /var/run/reboot-required présent
    reboot_paquets: tuple[str, ...]
    outil_absent: bool      # apt-check indisponible (non-Ubuntu, ou update-notifier-common absent)

@dataclass(frozen=True)
class PaquetApt:
    nom: str
    version_actuelle: str
    version_cible: str
    depot: str              # ex. "noble-security" — sert à marquer les paquets de sécurité
```

**Commandes de lecture** (aucune sudo, aucune écriture) :

- `build_etat_cmd()` — une seule commande composée, chaque bloc préfixé par un marqueur pour un
  parsing sans ambiguïté :

  ```sh
  sh -c 'echo "@@CHECK"; /usr/lib/update-notifier/apt-check --human-readable 2>&1 || echo INDISPONIBLE;
         echo "@@STAMP"; stat -c %Y /var/lib/apt/periodic/update-success-stamp 2>/dev/null || stat -c %Y /var/cache/apt/pkgcache.bin 2>/dev/null;
         echo "@@REBOOT"; test -f /var/run/reboot-required && cat /var/run/reboot-required.pkgs 2>/dev/null; true'
  ```

  Le `|| echo INDISPONIBLE` et le `true` final garantissent un **code 0** même sur un système
  sans `update-notifier-common` : c'est le parsing qui décide, pas le code retour (sinon on
  afficherait « erreur SSH » pour une simple absence d'outil).

- `build_liste_cmd()` — la liste détaillée, forme **stable** (pas `apt list`, dont l'interface
  n'est pas garantie) :

  ```sh
  apt-get -s -o Debug::NoLocking=1 -o APT::Get::Show-User-Simulation-Note=0 dist-upgrade
  ```

  `-s` = simulation (donc pas de root), `NoLocking` évite l'échec si le timer APT tourne au même
  moment. Les lignes utiles sont les `Inst <nom> [<actuelle>] (<cible> <dépôt> …)`.

**Parsing** :

- Les callbacks vérifient le code retour SSH **avant** tout parsing : un échec de lecture est
  affiché comme tel, jamais comme « outil absent » ou « aucun paquet en attente ».
- `parse_etat(sortie) -> EtatApt` : découpe sur les marqueurs ; extrait les deux entiers de
  `apt-check --human-readable` (« *N packages can be updated.* » / « *M updates are security
  updates.* », et leurs variantes au singulier — les tester) ; `INDISPONIBLE` → `outil_absent`
  et compteurs à `-1`.
- `parse_liste(sortie) -> list[PaquetApt]` : lignes `Inst` ; `securite = "-security" in depot`.
- `index_age_heures(etat, maintenant) -> float | None` et `index_perime(etat, seuil) -> bool`.
- `resume_court(etat) -> str` : le texte de la tuile Santé (« 12 paquets, dont 4 de sécurité »,
  « à jour », « inconnu »).

**Commandes sudo** (une fonction par geste, aucune composition libre) :

- `build_update_cmd()` → `sudo apt-get update`
- `build_upgrade_cmd()` → `sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold --no-remove dist-upgrade` ;
  `--no-remove` fait échouer la commande plutôt que de laisser `dist-upgrade` supprimer un paquet.
- `build_upgrade_securite_cmd()` → installation **ciblée**, jamais `dist-upgrade` :
  `… --no-remove install <nom1>=<version1> …`. Les noms sont validés, les cibles passées par
  `shlex.quote`, les versions épinglées à celles de la simulation et chaque paquet doit provenir
  d'un dépôt `-security`. APT peut résoudre leurs dépendances, mais ne lance pas l'upgrade global.
- Sur une vraie connexion, ces deux constructeurs reçoivent `interactif=True` et remplacent
  `DEBIAN_FRONTEND=noninteractive` par `DEBIAN_FRONTEND=readline`. La commande conserve `-y`,
  mais les questions de configuration restantes apparaissent dans `ConsoleInteractive`. `sudo`
  n'est pas réécrit : comme dans un terminal manuel, l'utilisateur tape lui-même son mot de passe,
  masqué localement et par le pseudo-terminal. Le fake conserve le chemin non interactif.

`--force-confold` est un choix explicite : **ne jamais écraser un fichier de configuration
modifié**, et donc ne jamais poser de question bloquante à un shell non interactif. Le dire dans
l'infobulle du bouton. `autoremove` et `apt-get clean` sont **hors périmètre** (voir Refus).

### 2. Socle — entrée standard sur les flux (`core/ssh.py`)

Aujourd'hui `stream(cmd)` n'accepte pas d'entrée standard : impossible d'envoyer un mot de passe
sudo à une commande dont on veut la sortie **en direct**. Or `apt-get dist-upgrade` dure des
minutes : la faire passer par `run_async` afficherait une fenêtre figée. Modification minimale,
à faire proprement dans les deux services :

```python
def stream(self, cmd, input_data=None) -> StreamHandle
```

- Signature **rétrocompatible** (défaut `None`) : aucun appelant existant n'est touché.
- Quand `input_data` est fourni, la session est ouverte **sans pty** (`get_pty()` sauté), puis
  `channel.sendall(input_data)` et `channel.shutdown_write()`.
  **La raison est une raison de sécurité, à commenter dans le code** : avec un pty, le terminal
  ré-affiche ce qu'on lui écrit — le mot de passe sudo réapparaîtrait dans les lignes du flux,
  donc à l'écran. Sans pty, aucun écho ; APT détecte l'absence de terminal et produit une sortie
  ligne à ligne propre (pas de barres de progression réécrites), ce qui convient mieux à la
  console de l'appli.
- `FakeSshService.stream` accepte et **ignore** `input_data`, comme le fait déjà son `run`.
- Le journal continue de tracer la commande **sans** l'entrée standard (comportement actuel,
  qui est exactement ce qu'il faut ici).

### 3. Page **Santé serveur** (06) — nouvelle carte « Mises à jour système »

> **Révision du 08/11/2026 : carte retirée de Santé.** Elle doublait le résumé du cadre
> « Système » de la page Mises à jour, et la vignette d'accueil passait par Santé pour y
> arriver. Désormais la vignette « Système » (et « Firmware ») de l'Accueil ouvre
> directement le cadre concerné de Mises à jour, qui tient aussi la vignette à jour après
> une mise à jour. Santé garde la lecture en arrière-plan (vignette dès la connexion,
> historique) et affiche « redémarrage requis » dans sa carte « Redémarrer le serveur ».
> Le contenu ci-dessous vaut pour le résumé du cadre « Système ».

Une carte (`QGroupBox`) rafraîchie par le `refresh()` existant, via `build_etat_cmd()` :

- Chip principal : « **12 paquets à mettre à jour** », niveau `warn` si ≥ 1, `alert` si au moins
  une mise à jour de **sécurité**, `ok` si zéro. Réutiliser les chips de `ui/helpers.py`.
- Sous-ligne : « dont **4 de sécurité** ».
- Ligne de fraîcheur : « index APT du **21/07/2026 06:32** » + chip d'avertissement si périmé.
- Chip « **redémarrage requis** » si `/var/run/reboot-required`, avec les paquets en infobulle.
  L'appli **ne redémarre pas** le serveur (voir Refus) : c'est une information.
- Si `outil_absent` : « information indisponible (paquet `update-notifier-common` absent) »,
  en information neutre, pas en erreur.
- Bouton « **Gérer les mises à jour →** » qui ouvre la page Mises à jour sur le bon cadre.

**Le texte doit lever l'ambiguïté Docker/système** : la carte s'intitule « Mises à jour
**système** (paquets Ubuntu) » et porte la mention « les images Docker sont suivies séparément
dans la page Mises à jour ». C'est le point qui motive la brique — ne pas l'omettre.

> **Révision du 29/12/2026 : onglet au lieu de cadre.** Le « cadre Système » ci-dessous
> est désormais le premier onglet de la page Mises à jour (voir la révision du même jour dans
> la brique 05). « Mettre à jour (sécurité seulement) » s'appelle « Sécurité seulement » ;
> il est mis en avant (style d'alerte) quand `securite > 0`, discret sinon.

### 4. Page **Mises à jour** (05) — second cadre, clairement séparé

La page devient deux cadres visuellement distincts, chacun avec son titre et sa phrase
d'introduction (une ligne chacun, pour qu'on ne puisse pas les confondre) :

1. **« Conteneurs Docker »** — tout l'existant, **inchangé**. Ne rien modifier de son
   comportement : seul son emballage (titre + phrase) est ajouté.
2. **« Système (paquets Ubuntu) »** — nouveau :
   - résumé identique à celui de Santé (compteurs + fraîcheur de l'index + redémarrage requis) ;
   - **liste des paquets** (`build_liste_cmd()`) dans un `QTreeWidget` : nom, version actuelle,
     version cible, dépôt — les lignes de sécurité mises en évidence. Chargée à la demande
     (bouton « Voir la liste ») pour ne pas peser au premier affichage ;
   - trois boutons, chacun `confirm_action` affichant la commande exacte :
     **« Actualiser l'index »** (`apt-get update`),
     **« Mettre à jour (sécurité seulement) »** — actif seulement si `securite > 0` —,
     **« Tout mettre à jour »** ;
   - la sortie s'affiche en direct dans un `StreamConsole` (helpers existants), via le
     `stream(cmd, input_data=…)` du §2.

**Enchaînement d'un clic** (identique pour les trois boutons) :

1. `confirm_action` avec la commande **telle qu'un humain la taperait** (`sudo apt-get …`) ;
2. demande du mot de passe sudo — réutiliser `_prepare_sudo` de `modules/console.py` en le
   **déplaçant dans `ui/helpers.py`** (`preparer_sudo(parent, cmd)`), et en le réimportant depuis
   la console : un seul endroit qui sait transformer `sudo` en `sudo -S -p ''` et fabriquer le
   stdin. Comportement inchangé ;
3. flux avec `input_data` ; boutons désactivés pendant l'exécution ;
4. à la fin : relecture de l'état (les compteurs retombent à 0, le chip « redémarrage requis »
   peut apparaître), et message de conclusion. Si un redémarrage est requis, le rappeler
   explicitement **sans le proposer**.

Le mot de passe sudo n'est **jamais** mémorisé, ni proposé au coffre : il est redemandé à chaque
geste. C'est délibéré (trois gestes rares), et cohérent avec la brique 12.

## Ce qu'on refuse — et qu'on explique

| Geste absent | Raison affichée |
|---|---|
| `reboot` / `shutdown` | l'appli perdrait sa propre connexion et ne saurait pas dire si le serveur est revenu ; à faire en connaissance de cause |
| `apt-get autoremove` | supprime des paquets — l'appli ne supprime pas ; et le geste casse parfois des noyaux encore utilisés |
| `apt-get dist-upgrade` interactif (`--force-confnew`) | écraserait des fichiers de configuration modifiés à la main |
| mise à jour de release (`do-release-upgrade`) | opération à préparer, hors de portée d'un bouton |
| planification automatique des MAJ système | `unattended-upgrades` le fait déjà, mieux ; la page peut afficher son dernier passage (§Optionnel) |

## Config (nouvelles clés — ajouter aux défauts de `core/config.py`)

| Clé | Défaut | Rôle |
|---|---|---|
| `apt_index_warn_hours` | 48 | Au-delà, l'index APT est signalé comme périmé |
| `apt_check_enabled` | `true` | Permet d'éteindre la lecture APT (serveur non-Ubuntu) — carte masquée |

Clés de **profil** (comme le reste depuis la brique 16), pas globales : un profil peut viser un
serveur non-Ubuntu.

## Fixtures (mode `--fake`)

- `apt_etat.txt` — sortie composée avec ses marqueurs : 12 paquets dont 4 de sécurité, un stamp
  daté, un `reboot-required` avec `linux-image-generic`.
- `apt_etat_ajour.txt` — 0 paquet, pas de redémarrage (pour basculer la démo).
- `apt_liste.txt` — sortie `apt-get -s dist-upgrade` avec des lignes `Inst`, dont au moins deux
  `-security`, et du bruit avant/après (lignes `Conf`, `Reading package lists…`).
- `apt_upgrade.txt` — sortie longue et réaliste d'un `dist-upgrade` (plusieurs dizaines de
  lignes), pour que le flux en direct soit démontrable.
- `apt_update_index.txt` — sortie d'`apt-get update` (`Hit:`/`Get:`).

Ajouter les regex correspondantes à `core/fake_fixtures.py`. **Attention** aux regex `apt`
existantes (`apt_update.txt`, `apt_upgrade.txt`, `apt_install_*` des parcours 13/14) : placer les
nouvelles de façon à ne pas les capter, et vérifier que les parcours continuent de fonctionner
en `--fake`.
Bonus fortement conseillé : à la manière du **fake à état** de la brique 12, faire basculer
`apt_etat.txt` → `apt_etat_ajour.txt` après un `dist-upgrade` simulé, pour que la démo soit
cohérente de bout en bout.

## Tests — `tests/test_apt.py` (sans Qt)

- `parse_etat` : cas nominal ; **singulier** (« 1 package can be updated. » / « 1 update is a
  security update. ») ; zéro paquet ; `INDISPONIBLE` → `outil_absent` et `-1` ; stamp absent →
  `index_epoch = 0` ; `reboot-required` sans fichier `.pkgs`.
- `index_perime` autour du seuil ; `resume_court` dans les quatre états.
- `parse_liste` : lignes `Inst` correctement découpées, bruit ignoré, drapeau sécurité, sortie
  vide → liste vide.
- Constructeurs : `build_liste_cmd` ne contient **pas** `sudo` (garantie de la décision
  structurante) ; `build_upgrade_cmd` contient `-y`, `--force-confold`, `--no-remove`,
  `noninteractive` ; `build_upgrade_securite_cmd` utilise `install` avec les versions épinglées,
  refuse un paquet hors dépôt de sécurité et un nom malveillant (`foo; rm -r /`) → **rejeté**
  par la validation, et jamais concaténé ; aucune commande interdite produite (`rm -r`, `prune`),
  aucun `reboot`, aucun `autoremove`.
- `tests/test_ssh_stream.py` (ou complément d'un test existant) : `stream()` accepte
  `input_data` et reste rétrocompatible sans ; `FakeSshService.stream(cmd, input_data=…)` ne
  lève pas.
- Les tests existants de `sante.py` et `updates.py` doivent rester verts (aucune régression
  attendue : on ajoute, on ne modifie pas).

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- En `--fake` : le cadre « Système » de Mises à jour affiche « 12 paquets, dont 4 de
  sécurité », la date de l'index et « redémarrage requis » (révision du 08/11/2026 : plus
  de carte dans Santé, voir § 3).
- La page Mises à jour montre **deux cadres nettement distincts** ; le cadre Docker se comporte
  exactement comme avant.
- « Voir la liste » remplit le tableau, les paquets de sécurité ressortent ; « Tout mettre à
  jour » demande confirmation avec la commande exacte, puis le mot de passe, puis déroule la
  sortie **en direct** ; l'état se recharge à la fin.
- **Le mot de passe sudo n'apparaît nulle part** : ni dans la console de la page, ni dans le
  journal, ni dans une commande affichée. À vérifier explicitement (c'est le point dur du §2).
- Un serveur sans `update-notifier-common` (fixture dédiée) affiche une information neutre, pas
  une erreur.

## Extension — interruption et reprise sûres

La console APT demande confirmation avant d'envoyer `Ctrl-C`, et avertit plus fortement avant
la fermeture brutale du canal SSH. Après une installation, une réparation ou leur interruption,
la page exécute `dpkg --audit` en lecture seule avant de rendre les actions disponibles.

- Une sortie vide confirme qu'aucun paquet n'est resté incomplet.
- Une sortie non vide bloque les nouvelles installations et fait apparaître **« Réparer dpkg »**.
  Ce second geste est explicite, confirmé, interactif, et exécute
  `sudo DEBIAN_FRONTEND=readline dpkg --force-confdef --force-confold --configure -a`.
- Si le diagnostic échoue, les installations restent bloquées et **« Revérifier dpkg »** permet
  de retenter uniquement la lecture. Aucune réparation ne part automatiquement.

Le simple `apt-get update` ne configure aucun paquet : il ne déclenche pas cet audit.

La console APT dispose d'une hauteur minimale de 280 px et reçoit la plus grande part du
séparateur vertical. Lorsqu'une commande démarre, la liste de simulation est masquée : elle
serait de toute façon périmée après l'opération et ne doit pas écraser le flux interactif.

## Optionnel (à faire seulement si le reste est terminé)

- Lecture de `/var/log/unattended-upgrades/unattended-upgrades.log` (lisible sans sudo) pour
  afficher « dernière mise à jour automatique : … » — utile puisque la brique refuse de
  planifier quoi que ce soit elle-même.

## Hors périmètre

- Mises à jour des images Docker (existant, cadre 1) ; redémarrage du serveur ; `autoremove` ;
  montée de version d'Ubuntu ; configuration d'`unattended-upgrades` (c'est une étape du
  parcours 13) ; distributions non-Debian (`dnf`, `apk`) — la carte se masque via
  `apt_check_enabled`.
