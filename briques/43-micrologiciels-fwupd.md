# Brique 43 — Micrologiciels (firmware, fwupd)

> **RÉALISÉE le 15/08/2026.** Schéma JSON figé sur la vraie sortie
> `fwupdmgr get-upgrades --json` du serveur de Yannis (3 bases Secure Boot UEFI :
> KEK CA, UEFI CA, UEFI dbx — toutes `needs-reboot`). Livré : `core/fwupd.py`,
> 3ᵉ cadre « Micrologiciels » dans `modules/updates.py`, clés de config
> `fwupd_check_enabled`/`fwupd_metadata_warn_days` (`core/profils.py`), fixtures
> `fwupd_etat*.txt` + `fwupd_refresh.txt` + `fwupd_update.txt`, entrées fake dans
> `core/fake_fixtures.py` (fake à état), `tests/test_fwupd.py`. `pytest` 1545 verts,
> `--fake --smoke` code 0, rendu du cadre vérifié en offscreen (3 appareils).
> Ligne Santé : laissée en **optionnel**, non faite (choix assumé). Les notes
> « à valider » ci-dessous sont désormais **confirmées** sur le vrai schéma.


> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (00) et de la brique **22** (mises à jour système), dont elle est la
> **jumelle** : même décision « lecture sans sudo, action avec sudo », même `preparer_sudo`,
> même `stream(input_data=…)`. Touche **une page existante** : **Mises à jour** (nouveau cadre).
>
> Besoin utilisateur : à la connexion SSH manuelle, le serveur affiche dans son MOTD « *Une mise
> à jour de micrologiciel est disponible pour 3 appareils. Run `fwupdmgr get-upgrades` for more
> information.* ». **L'appli n'en dit rien** : son cadre « Système » n'interroge qu'`apt-check`
> (paquets Ubuntu), qui ignore complètement les firmwares. `fwupd`/LVFS est un troisième canal
> de mise à jour, à part d'APT et des images Docker. « 0 paquet à mettre à jour » reste vrai
> pour APT alors que 3 appareils ont un firmware en attente : angle mort à combler.

## Décision structurante : lecture sans sudo, action avec sudo (comme la 22)

Le démon `fwupd` tourne en root et répond aux **lectures** sans authentification (polkit
autorise la consultation). Lister les mises à jour ne demande donc aucun mot de passe :
`fwupdmgr get-upgrades` est exécutable à tout moment. Seules l'**actualisation des métadonnées**
(`refresh`, qui écrit dans `/var/lib/fwupd`) et l'**application** (`update`) demandent root — via
`sudo`, car sur une session SSH sans agent polkit, une action privilégiée échoue sinon.

Comme pour l'index APT, les métadonnées LVFS peuvent **dater** (le `fwupd-refresh.timer` les
rafraîchit périodiquement). La fraîcheur des métadonnées est donc affichée à côté du nombre
d'appareils, et une actualisation trop ancienne (> `fwupd_metadata_warn_days`) est signalée.

**Le firmware n'est pas un paquet APT** — c'est le point de prudence de la brique. Un flash raté
(surtout un firmware système/UEFI) peut rendre la machine muette, et l'appli pilote un serveur
**distant** qu'elle ne peut pas rallumer. La conséquence est structurante (voir §Refus et §4) :
l'appli lit et applique sur geste explicite, mais **ne redémarre jamais** le serveur et
**n'active jamais** une mise à jour en attente toute seule.

## À livrer

### 1. `core/fwupd.py` — constructeurs et parsing (pur, sans Qt)

```python
@dataclass(frozen=True)
class Micrologiciel:
    nom: str                 # "System Firmware", "UEFI dbx", "Samsung SSD 980"…
    version_actuelle: str
    version_cible: str
    redemarrage: bool        # la mise à jour de CET appareil exige un redémarrage
    device_id: str = ""      # identifiant fwupd (mise à jour ciblée, optionnel §Optionnel)

@dataclass(frozen=True)
class EtatFwupd:
    appareils: tuple[Micrologiciel, ...] = ()
    metadata_epoch: int = 0  # date du dernier refresh LVFS réussi (0 = inconnue)
    outil_absent: bool = False   # fwupdmgr absent → cadre masqué, information neutre

    @property
    def total(self) -> int:
        return len(self.appareils)

    @property
    def redemarrage_requis(self) -> bool:
        return any(a.redemarrage for a in self.appareils)
```

**Commande de lecture** (aucun sudo, aucune écriture), composée et marquée comme la 22 :

```sh
sh -c 'command -v fwupdmgr >/dev/null 2>&1 || { echo "@@ABSENT"; exit 0; };
       echo "@@UPGRADES"; fwupdmgr get-upgrades --json 2>/dev/null || true;
       echo "@@META"; stat -c %Y /var/lib/fwupd/metadata/*/metadata.xml* 2>/dev/null | sort -n | tail -1;
       true'
```

- `command -v … || @@ABSENT` : sur un serveur **sans fwupd** (le cas fréquent), on le dit
  proprement au lieu d'afficher « erreur SSH ». Le cadre se masque alors (voir §4).
- `fwupdmgr get-upgrades` **retourne un code non nul (2) quand il n'y a rien à faire** :
  comme `apt-check`, on force `|| true` et **c'est le parsing qui décide**, jamais le code retour.
- `--json` : sortie **stable** entre versions, contrairement à l'affichage humain (localisé,
  décoré). **À valider sur le vrai serveur** (fwupd présent, cf. le MOTD) : confirmer que la
  version installée sait `get-upgrades --json` et fixer le schéma réel avant d'écrire le parseur
  (repli possible : `get-devices --json` filtré sur les appareils qui portent une `Release`
  marquée `is-upgrade`).
- `@@META` : mtime du fichier de métadonnées LVFS = date du dernier `refresh`. Le chemin exact
  (`lvfs`, `lvfs-testing`…) varie → glob + `tail -1`. **À valider** ; repli si le glob ne donne
  rien : lire `LastModified` dans `fwupdmgr get-remotes`.

**Parsing** (jamais d'exception — un JSON illisible reste « inconnu », pas « zéro ») :

- `parse_etat(sortie) -> EtatFwupd` : découpe sur les marqueurs ; `@@ABSENT` → `outil_absent=True`,
  aucun appareil ; sinon `json.loads` du bloc `@@UPGRADES` → liste de `Micrologiciel`
  (nom = `Name`, version actuelle = `Version`, cible = `Releases[0].Version`, `redemarrage` =
  présence d'un flag `reboot`/`NeedsReboot` sur l'appareil ou la release — **à confirmer sur le
  schéma réel**). Bloc vide / `{"Devices": []}` / code 2 → aucun appareil, `outil_absent=False`.
- `metadata_age_jours(etat, maintenant) -> float | None` et
  `metadata_perime(etat, seuil_jours) -> bool` (date inconnue → périmé, comme la 22).
- `resume_court(etat) -> str` : « 3 appareils à mettre à jour », « à jour », « inconnu ».
- `metadata_lisible(etat) -> str` : « JJ/MM/AAAA HH:MM » ou « inconnue ».

**Commandes sudo** (une fonction par geste, aucune composition libre) :

- `build_refresh_cmd()` → `sudo fwupdmgr refresh --force`
  (`--force` = actualiser même si récent ; c'est un geste explicite de l'utilisateur).
- `build_update_cmd()` → `sudo fwupdmgr update -y --no-reboot-check`
  - `-y` : aucune question interactive (pas de terminal utile derrière un flux sudo sans pty) ;
  - `--no-reboot-check` : **fwupd ne doit jamais tenter de redémarrer** ni le proposer. Les
    firmwares système sont mis en attente (capsule UEFI dans la partition EFI) et s'appliqueront
    **au prochain redémarrage décidé par l'utilisateur**. C'est le cœur de la garantie de la
    brique — le commenter dans le code.

Aucune commande interdite (`rm -r`, `prune`), aucun `reboot`/`shutdown`, aucun `activate`
(voir §Refus).

### 2. Socle — rien à ajouter

`stream(cmd, input_data=…)` **sans pty** existe depuis la brique 22, et `preparer_sudo` /
`sudo_si_disponible` gèrent déjà root, la réutilisation du mot de passe SSH et l'oubli au refus.
La brique 43 **consomme** ce socle, elle ne le modifie pas. Vérifier seulement que la fixture
fwupd est bien servie par `FakeSshService` (§Fixtures).

### 3. Config (nouvelles clés — défauts de `core/config.py`, **par profil**)

| Clé | Défaut | Rôle |
|---|---|---|
| `fwupd_check_enabled` | `true` | Lecture des firmwares ; `false` masque le cadre (serveur sans fwupd, ou choix) |
| `fwupd_metadata_warn_days` | 30 | Au-delà, les métadonnées LVFS sont signalées comme datant |

Clés de **profil** (comme le reste depuis la 16) : un profil peut viser un serveur sans fwupd.
Le cadre se masque tout seul si l'outil est absent (`@@ABSENT`) **ou** si la clé est `false` —
les deux voies, comme `apt_check_enabled` + `outil_absent` de la 22.

### 4. Page **Mises à jour** (05/22) — troisième cadre, clairement séparé

La page a déjà deux cadres (« Conteneurs Docker », « Système (paquets Ubuntu) »). On ajoute un
**troisième cadre distinct**, sous les deux autres, avec son titre et sa phrase d'introduction :

**« Micrologiciels (firmware) »** — « Firmwares des appareils du serveur (BIOS/UEFI, disques,
contrôleurs), gérés par `fwupd`/LVFS. Indépendants des paquets Ubuntu et des images Docker. »

- **Résumé** : « 3 appareils à mettre à jour » (chip `warning` si ≥ 1, `ok` si 0), + fraîcheur
  des métadonnées (« métadonnées LVFS du JJ/MM/AAAA » + chip d'avertissement si périmé), +
  mention « redémarrage requis » si au moins un appareil le demande.
- Si `outil_absent` : « fwupd n'est pas installé sur ce serveur » en information neutre (le cadre
  peut aussi être simplement masqué selon `fwupd_check_enabled`) — **jamais** une erreur.
- **Liste des appareils** dans un `QTreeWidget` : appareil, version actuelle, version cible, et
  une colonne « redémarrage » marquée pour les firmwares système. Remplie directement depuis
  l'état (les données sont légères, contrairement à la liste APT) — pas besoin d'un bouton
  « Voir la liste » séparé.
- **Bandeau de prudence, affiché une seule fois, factuel** (règle de ton des briques 28/29 :
  le risque est dit une fois, sans dramatiser) : « Un firmware raté, en particulier système/UEFI,
  peut empêcher le serveur de redémarrer, et l'application ne peut pas le rallumer à distance.
  Les mises à jour système s'appliquent au prochain redémarrage que **tu** déclencheras. »
- **Deux boutons**, chacun `confirm_action` montrant la commande exacte :
  - **« Actualiser les métadonnées »** (`sudo fwupdmgr refresh --force`) — équivalent
    d'« Actualiser l'index » côté APT ;
  - **« Mettre à jour les firmwares »** (`sudo fwupdmgr update -y --no-reboot-check`) —
    `danger=True`, actif seulement si `total > 0`.
- Sortie **en direct** dans un `StreamConsole`, via `stream(cmd, input_data=…)`.

**Enchaînement d'un clic** (identique aux gestes APT de la 22, mêmes helpers) :

1. `confirm_action` avec la commande telle qu'un humain la taperait ;
2. `preparer_sudo(self, cmd, self._ssh)` (mot de passe réutilisé du SSH dans le cas nominal,
   demandé une fois par session en auth par clé, abandon si `None`) ;
3. flux avec `input_data`, boutons désactivés pendant l'exécution ;
4. à la fin : relecture de l'état, message de conclusion. **Si un redémarrage est requis, le
   rappeler explicitement sans le proposer** (réutiliser le libellé de la 22) et tracer un
   événement `info` « Redémarrage requis pour appliquer un firmware ».

**Historique (brique 24)** : `services.evenement("firmware", …)` au moment où le résultat est
connu — « Firmwares mis à jour » / « Échec de la mise à jour firmware » / « Redémarrage requis
pour un firmware ». **Jamais** de commande brute ni de sortie serveur dans l'événement.

## Ce qu'on refuse — et qu'on explique

| Geste absent | Raison affichée |
|---|---|
| `reboot` / `shutdown` | l'appli perdrait sa connexion et ne pourrait pas rallumer un serveur distant — à faire en connaissance de cause, c'est aussi ce qui applique les firmwares système en attente |
| `fwupdmgr activate` automatique | applique une mise à jour déjà mise en attente ; toujours un geste humain, jamais déclenché par un rafraîchissement de page |
| downgrade (`--allow-older`) / réinstallation forcée | revenir en arrière sur un firmware est une opération de dépannage à part, dangereuse — hors d'un simple bouton |
| réglages BIOS/UEFI (`fwupdmgr get-bios-settings` / `set-bios-setting`) | modifier des réglages matériels à distance sort du périmètre |
| planification automatique | `fwupd-refresh.timer` rafraîchit déjà les métadonnées ; l'application n'automatise aucune **application** de firmware |

## Fixtures (mode `--fake`)

- `fwupd_upgrades.json` — sortie `get-upgrades --json` avec **3 appareils** (cohérent avec le
  MOTD réel), dont un « System Firmware » marqué redémarrage et un « UEFI dbx ».
- `fwupd_upgrades_vide.json` — `{"Devices": []}` (état « à jour », pour basculer la démo).
- `fwupd_absent.txt` — la sortie `@@ABSENT` (serveur sans fwupd), pour le cas neutre.
- `fwupd_refresh.txt` — sortie réaliste d'un `fwupdmgr refresh` (téléchargement LVFS).
- `fwupd_update.txt` — sortie réaliste et longue d'un `fwupdmgr update` (téléchargement, écriture,
  ligne finale « an update requires a reboot to complete »), pour un flux démontrable.

Ajouter les regex dans `FakeSshService`. **Garde-fou fixtures (CLAUDE.md)** : n'ayant **pas** de
serveur pour vérifier le format réel de `get-upgrades --json`, garder ces fixtures **courtes et
prudentes** et n'y mettre que les champs que le parseur lit (`Name`, `Version`,
`Releases[].Version`, flag de redémarrage). Une fixture longue et inventée qui divergerait du
vrai schéma ferait passer au vert ce qui échouera sur le serveur. **Le schéma est à figer sur le
vrai serveur** (le MOTD prouve que fwupd y est) avant de considérer la brique close.
Bonus (fake à état, comme la 12/22) : basculer `fwupd_upgrades.json` → `fwupd_upgrades_vide.json`
après un `update` simulé.

## Tests — `tests/test_fwupd.py` (sans Qt)

- `parse_etat` : 3 appareils correctement lus (noms, versions, cibles, drapeau redémarrage) ;
  `{"Devices": []}` → 0 appareil, `outil_absent=False` ; `@@ABSENT` → `outil_absent=True`, 0
  appareil ; **JSON malformé → 0 appareil sans exception** (illisible ≠ « à jour ») ;
  `@@META` absent → `metadata_epoch = 0`.
- `metadata_perime` autour du seuil ; `resume_court` dans les trois états.
- Constructeurs : `build_...get-upgrades...` (commande de lecture) **ne contient pas `sudo`** ;
  `build_refresh_cmd` contient `sudo` et `refresh` ; `build_update_cmd` contient `sudo`, `-y` et
  **`--no-reboot-check`** ; **aucune** commande ne contient `reboot`, `shutdown`, `activate`,
  `--allow-older`, `rm -r`, ni `prune`.
- Les tests existants d'`updates.py`/`apt.py` restent verts (on ajoute, on ne modifie pas).

## Critères d'acceptation

- `pytest` vert (**code de sortie 0**, pas seulement « N passed ») ; `python main.py --fake
  --smoke` → code 0.
- En `--fake` : le cadre « Micrologiciels (firmware) » affiche « 3 appareils à mettre à jour »,
  la date des métadonnées, la mention « redémarrage requis » et la liste des 3 appareils.
- Les **trois cadres** de la page Mises à jour sont nettement distincts ; les cadres Docker et
  Système se comportent exactement comme avant.
- « Mettre à jour les firmwares » demande confirmation avec la commande exacte, puis (au besoin)
  le mot de passe, puis déroule la sortie **en direct** ; l'état se recharge à la fin, et un
  redémarrage requis est **rappelé sans être proposé**.
- **Le mot de passe sudo n'apparaît nulle part** (console, journal, commande affichée).
- Un serveur **sans fwupd** (fixture `@@ABSENT`) affiche une information neutre / cadre masqué,
  jamais une erreur.

## Optionnel (seulement si le reste est terminé)

- **Mise à jour ciblée** d'un seul appareil (clic droit → `sudo fwupdmgr update <DeviceId> -y
  --no-reboot-check`), utile pour n'appliquer qu'un firmware de disque sans toucher à l'UEFI.
- **Ligne sur la page Santé serveur** (comme la carte APT de la 22) : « firmware : 3 appareils »
  avec renvoi « Gérer → » vers ce cadre, pour lever l'ambiguïté au même endroit que les paquets.
- Lecture de l'état du `fwupd-refresh.timer` pour afficher « dernier rafraîchissement automatique
  des métadonnées : … ».

## Hors périmètre

- Redémarrage du serveur ; activation d'une mise à jour en attente (`activate`) ; downgrade de
  firmware ; réglages BIOS/UEFI ; serveurs sans `fwupd` (cadre masqué via `fwupd_check_enabled`
  ou `@@ABSENT`) ; mises à jour APT (brique 22) et images Docker (existant).
