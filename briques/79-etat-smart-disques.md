# Brique 79 — État physique des disques (S.M.A.R.T., `smartctl`)

> **RÉALISÉE le 17/11/2026** (sauf l'§Optionnel) : `core/smart.py`, carte « Disques (état
> physique) » de Santé, vignette d'accueil `etat_disques`, règle d'audit `disques_sains`,
> clé `smart_check_enabled`, renvoi dans l'onglet Supervision, `tests/test_smart.py`.
> Écarts assumés par rapport au texte ci-dessous :
> - le script n'a **aucune redirection** (`>`) : la commande est partagée mot pour mot avec
>   la règle d'audit, dont les commandes ne doivent pas contenir `>` (`tests/test_audit.py`).
>   `smartctl -j` écrit ses erreurs dans le JSON, rien n'est perdu ; le chemin imprimé par
>   `command -v smartctl` précède `@@VIRT` et le parsing l'ignore ;
> - le marqueur porte aussi la colonne `TRAN` de lsblk (`@@DISQUE sdb usb`) : c'est elle qui
>   permet d'écrire « non lisible à travers ce boîtier USB » ; `zram*`/`ram*` sont exclus ;
> - `DisqueSmart` a trois champs d'affichage en plus (`nvme`, `transport`, `raison`) ;
> - **ajout du 17/11/2026, demandé par Yannis** : le détail dépliable montre aussi « sa vie »
>   (allumages, données écrites et réserve de secours d'un NVMe) et les **autotests déjà faits**
>   (lecture du journal, `-l selftest` ajouté à la commande ; l'appli n'en lance toujours
>   aucun). Affichage seulement, jamais dans le verdict. Chaque ligne a une infobulle
>   (`smart.INFOBULLES`). Valeurs des fixtures (`power_cycle_count`, journaux d'autotests,
>   `data_units_written`) à recaler sur des captures réelles comme le reste ;
> - historique : le niveau précédent vit **en mémoire**, comme le disque plein de Santé
>   (`_seuils_connus`) — la première lecture d'une session n'est pas un franchissement ;
> - **fixtures** : les captures réelles du 17/11/2026 n'étaient pas sous la main au moment de
>   coder ; les blocs JSON reprennent les chemins et faits constatés (Toshiba sans 187/197/198,
>   attribut 194 empaqueté, message « Permission denied », `ACTIVE or IDLE`) mais leurs
>   valeurs sont à recaler sur les captures. Le format de `-n standby` reste **à valider**
>   (le parseur accepte le message « STANDBY/SLEEP » ou `power_mode.name`).

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (00), de la page **Santé** (06, qu'elle enrichit d'une carte) et de
> l'**Audit** (32, une règle de plus). Lecture seule. Modèle de construction : la brique
> **43** (fwupd) — un module `core/` pur, des marqueurs `@@…`, le parsing qui décide et jamais
> le code retour, « outil absent » traité comme une information neutre.
>
> Besoin : l'appli surveille le **remplissage** des disques (Santé, Audit, brique 77) mais pas
> leur **usure**. Un disque plein se vide ; un disque qui meurt emporte les données — et le
> disque de sauvegarde vieillit comme les autres. Le disque prévient souvent avant de lâcher
> (secteurs réalloués, erreurs de lecture) : encore faut-il lui poser la question.

## Ce qui existe déjà, et pourquoi ça ne suffit pas

L'onglet Supervision du tableau de bord affiche déjà un tableau « État S.M.A.R.T. des
disques » (`modules/dashboard.py`, alimenté par `core/glances.py`). **Il n'a jamais rien
affiché**, et ne le peut pas — constaté le 16/11/2026 sur le serveur de Yannis, où le reste
de l'onglet (tuiles, courbes, processus) fonctionne :

| Constat | Conséquence |
|---|---|
| `/api/4/smart` répond `400 Bad Request` : le plugin n'est pas chargé dans l'image `nicolargo/glances:latest` posée par le parcours | la clé `smart` est absente de `/api/4/all` → tableau vide |
| le compose du parcours (`_COMPOSE_GLANCES`) ne donne au conteneur **aucun accès aux disques** (ni `privileged`, ni `/dev/sdX`) | même avec le plugin, aucune lecture possible |
| verdict par heuristique textuelle (« FAIL »/« PASS »), schéma « non stabilisé » d'après la docstring de `core/glances.py` | jamais validé, et pour cause |

Le réparer demanderait `privileged: true` sur le conteneur Glances, à rebours d'un compose
écrit pour lui donner le moins de droits possible (socket Docker en lecture seule, pas de
réseau hôte). **Décision de Yannis (16/11/2026) : on le retire** (§5). La brique 79 lit
`smartctl` **directement** sur l'hôte (sortie JSON documentée), sans dépendre de Glances, et
devient la seule source.

## Décisions structurantes

**1. La lecture demande root — donc `sudo_si_disponible`, jamais de dialogue surprise.**
`smartctl` ouvre le périphérique bloc : root obligatoire, contrairement à `fwupdmgr`. Même
motif que fail2ban et la taille des journaux dans `SantePage` : `sudo_si_disponible` en
lecture automatique (la carte dit « indisponible » si le mot de passe n'a pas encore été
donné, **jamais** un état faux), `preparer_sudo` sur le clic « Rafraîchir ».

**2. Une lecture par connexion, pas à chaque rafraîchissement automatique.** L'usure d'un
disque n'évolue pas à la minute, et interroger un disque externe peut le réveiller. La lecture
part à la connexion (Santé est préchargée) et sur un clic explicite. `-n standby` demande en
plus à `smartctl` de ne pas réveiller un disque en veille : il est alors affiché « en veille,
non lu », ce qui n'est pas une erreur.

**3. Machine virtuelle = information neutre.** Sur un VPS ou une VM (le serveur Oracle de la
brique 77), les disques sont virtuels et ne répondent pas à S.M.A.R.T. La carte l'explique
une fois : « Machine virtuelle : l'état physique des disques n'est pas lisible d'ici, c'est
l'hébergeur qui les surveille. » Jamais d'alerte, jamais d'« inconnu » inquiétant.

**4. Peu d'indicateurs, mais sûrs.** Les valeurs brutes de nombreux attributs ATA sont
propres à chaque fabricant (les compteurs 1 et 7 d'un Seagate sont énormes sur un disque
sain). On ne juge que sur ce qui se lit de la même façon partout — liste fermée au §1.

**5. « OK » ne promet rien.** Un disque peut tomber sans prévenir. La carte le dit une fois,
sans dramatiser (règle de ton des briques 28/29) : « Un disque sain peut tomber en panne sans
signe avant-coureur : cet état ne remplace pas les sauvegardes. »

## Préalable — figer le schéma sur une vraie machine

Avant tout code, capturer sur le serveur domestique (physique) la sortie réelle de :

```sh
sudo smartctl -j -i -H -A -n standby /dev/<disque>     # un SATA, un NVMe, un USB si possible
```

et vérifier les points **à valider** ci-dessous. Les fixtures en sont des extraits réduits aux
champs lus. Sans cette capture, la brique ne se ferme pas (règle fixtures de `CLAUDE.md`).

**État des captures (serveur de Yannis : `sda` SATA Toshiba, `sdb` USB WD Elements,
`nvme0n1` NVMe) :**

| Cas | État | Ce que la capture a montré |
|---|---|---|
| disque USB (`sdb`), avec sudo | ✅ capturé le 17/11/2026 | smartctl 7.5 ; `device.type` = `sat` détecté seul, **sans `-d sat`** ; tous les champs SATA/USB du tableau ci-dessous présents aux chemins prévus |
| lecture **sans** sudo | ✅ capturé le 17/11/2026 | JSON valide quand même : `smartctl.exit_status` = 2, et `smartctl.messages[]` porte `{"string": "… Permission denied", "severity": "error"}` ; aucune clé `smart_status` |
| disque SATA interne (`sda`) | ✅ capturé le 17/11/2026 | mêmes chemins que l'USB ; table d'attributs **différente** (voir ci-dessous) ; `in_smartctl_database` = `false` |
| NVMe (`nvme0n1`) | ✅ capturé le 17/11/2026 | toute la colonne NVMe du tableau présente aux chemins prévus ; `-n standby` accepté sans erreur ; pas de clé `power_mode` |
| disque en veille (`-n standby`) | à capturer si possible | la capture éveillée montre `power_mode.name` = « ACTIVE or IDLE » : c'est sans doute ce champ qui change |

**Ce que la comparaison des deux disques ATA enseigne** — c'est elle qui justifie la décision 4
(« peu d'indicateurs, mais sûrs ») et qui rend la brique valable au-delà de ce serveur :

| Constat | Conséquence pour le code |
|---|---|
| le WD n'a pas l'attribut 187 ; le Toshiba n'a **ni 187, ni 197, ni 198** | un compteur manquant vaut `None`, jamais 0, et ne compte pas dans le verdict ; le Toshiba est jugé sur `smart_status` + attribut 5 |
| attribut 194 du Toshiba : `raw.value` = 292058759209 pour 41 °C (plusieurs valeurs empaquetées) | la température vient **uniquement** de `temperature.current` |
| attributs 199 et 200 du Toshiba : valeurs brutes de centaines de millions sur un disque sain | **aucun** attribut hors 5 / 187 / 197 / 198 ne sert à juger — l'idée d'un compteur « erreurs de câble » (199) est abandonnée |

**Portée.** Le format JSON est celui de `smartctl`, pas celui du disque : les clés lues
(`smart_status`, `temperature`, `power_on_time`, table d'attributs, journal NVMe) sont les
mêmes sur toute machine. Ce qui varie d'un disque à l'autre — attributs présents, sens des
valeurs brutes — est précisément ce que la liste fermée évite. Un matériel hors des trois
familles capturées (SAS/SCSI, RAID matériel, boîtier USB muet) n'a pas ces clés : il sort
« non lisible », jamais « sain ».

## À livrer

### 1. `core/smart.py` — constructeur et parsing (pur, sans Qt)

```python
@dataclass(frozen=True)
class DisqueSmart:
    nom: str                    # "sda", "nvme0n1" (nom lsblk, sans /dev/)
    modele: str = ""
    lisible: bool = False       # False : S.M.A.R.T. non pris en charge / boîtier USB muet
    en_veille: bool = False     # disque endormi, volontairement non réveillé
    sante_ok: bool | None = None        # verdict global du disque lui-même
    temperature_c: int | None = None
    heures: int | None = None           # heures de fonctionnement
    secteurs_realloues: int | None = None    # ATA 5
    secteurs_en_attente: int | None = None   # ATA 197
    secteurs_illisibles: int | None = None   # ATA 198
    erreurs_signalees: int | None = None     # ATA 187 / NVMe media_errors
    usure_pct: int | None = None             # NVMe percentage_used
    alerte_critique_nvme: bool = False       # NVMe critical_warning != 0

@dataclass(frozen=True)
class EtatSmart:
    disques: tuple[DisqueSmart, ...] = ()
    outil_absent: bool = False      # smartctl non installé
    virtualise: bool = False        # systemd-detect-virt ≠ "none"
```

Nom à ne pas confondre avec `core.glances.DisqueSmart` (autre module, autre forme) : importer
par module (`smart.DisqueSmart`), jamais par `from … import`.

**Commande de lecture** — une seule, `sudo sh -c '<script>'` (script multi-lignes, pas de
here-document : règle sudo), composée avec des marqueurs comme la 43 :

```sh
command -v smartctl >/dev/null 2>&1 || { echo "@@ABSENT"; exit 0; }
echo "@@VIRT"; systemd-detect-virt 2>/dev/null || true
for d in $(lsblk -dno NAME,TYPE | awk '$2=="disk"{print $1}'); do
  echo "@@DISQUE $d"
  smartctl -j -i -H -A -n standby "/dev/$d" 2>/dev/null || true
done
true
```

- Le code retour de `smartctl` est un **masque de bits** (bit 3 = disque en panne, bit 1 =
  ouverture impossible…) : non nul ne veut pas dire « commande ratée ». On force `|| true` et
  **le parsing décide**, comme pour `fwupdmgr` et `apt-check`.
- `-j` : JSON, stable entre versions (smartmontools ≥ 7.0). **Validé** : Ubuntu livre la 7.5.
- Un disque non lisible se reconnaît à l'**absence de `smart_status`** (et à un message de
  sévérité `error`), jamais au seul code retour.
- `-n standby` : **à valider** — forme exacte de la sortie JSON quand le disque dort.
- Disques USB : **validé** sur le WD Elements réel, lu directement (smartctl choisit `sat`
  seul). **Pas de second essai `-d sat`** dans le script : on ne code pas un repli qu'aucune
  capture ne justifie. Un boîtier qui ne relaie pas S.M.A.R.T. donne `lisible=False`, affiché
  « non lisible à travers ce boîtier USB » — neutre.
- Aucune commande d'écriture : ni `-s on`, ni `-t`, ni `-o` (voir §Refus).

**Champs JSON lus** (liste fermée — les deux colonnes **validées** le 17/11/2026 sur trois
disques réels) :

| Donnée | SATA / USB | NVMe |
|---|---|---|
| verdict du disque | `smart_status.passed` | `smart_status.passed` |
| modèle | `model_name` | `model_name` |
| température | `temperature.current` | `temperature.current` |
| heures | `power_on_time.hours` | `power_on_time.hours` |
| secteurs réalloués / en attente / illisibles | `ata_smart_attributes.table[]`, `id` 5 / 197 / 198, `raw.value` | — |
| erreurs signalées | `id` 187, `raw.value` | `nvme_smart_health_information_log.media_errors` |
| usure | — | `…_log.percentage_used` |
| alerte critique | — | `…_log.critical_warning` ≠ 0 |

La température vient de `temperature.current` et **jamais** de la valeur brute de l'attribut
194 (plusieurs températures y sont empaquetées chez certains fabricants).

**Parsing** (jamais d'exception ; illisible reste « inconnu », jamais « sain ») :

- `parse_etat(sortie) -> EtatSmart` : découpe sur les marqueurs ; un bloc JSON vide ou
  malformé donne un `DisqueSmart(lisible=False)`.
- `niveau_disque(d) -> str`, dans le vocabulaire de Santé (`ok` / `warning` / `danger`) plus
  `inconnu` :

| Niveau | Condition | Verdict rédigé |
|---|---|---|
| `danger` | `sante_ok is False`, ou `alerte_critique_nvme` | « Ce disque annonce lui-même une panne. Vérifiez vos sauvegardes maintenant et prévoyez son remplacement. » |
| `warning` | un compteur de secteurs ou d'erreurs > 0 | « Ce disque a commencé à mettre de côté des zones abîmées (N). Il fonctionne, mais c'est le signe habituel d'une fin de vie : à remplacer sans urgence, sauvegardes à jour. » |
| `warning` | `usure_pct` ≥ 80 | « Ce SSD a consommé N % de sa durée de vie prévue. » |
| `warning` | température ≥ seuil (55 °C SATA/USB, 70 °C NVMe — constantes du module) | « Ce disque chauffe (N °C) : vérifiez l'aération du boîtier. » |
| `ok` | `sante_ok is True` et rien ci-dessus | « Aucun signe d'usure anormale. » |
| `inconnu` | `lisible=False` ou `en_veille` | « État non lisible » + la raison |

- `niveau_global(etat) -> str` : le pire des disques **lisibles** ; `inconnu` n'aggrave rien.
- `resume_court(etat) -> str` : « 3 disques sains », « 1 disque à surveiller », « non lisible
  (machine virtuelle) », « smartmontools non installé ».
- `age_lisible(heures) -> str` : « 3 ans et 2 mois de fonctionnement ».

### 2. Config — une clé de profil

| Clé | Défaut | Rôle |
|---|---|---|
| `smart_check_enabled` | `true` | `false` masque la carte et la règle d'audit (choix, ou VM) |

À côté de `fwupd_check_enabled` dans `core/profils.py` (défauts **et** liste des clés de
profil). Pas de seuil réglable : ce sont des constantes commentées dans `core/smart.py`.

### 3. Page **Santé** — carte « Disques (état physique) »

Placée sous la carte d'espace disque. Contenu :

- une ligne par disque : nom + modèle, pastille de niveau, verdict rédigé, puis en texte
  secondaire « 41 °C · 3 ans et 2 mois de fonctionnement » ;
- un détail dépliable (`CarteRepliable`) avec les compteurs lus, chacun expliqué en une
  phrase (« secteurs réalloués : zones abîmées remplacées par des zones de réserve ») ;
- la phrase de la décision 5, une seule fois, en bas de carte ;
- états neutres : `outil_absent` → « smartmontools n'est pas installé » + la commande à
  taper, **affichée et non exécutée** (`sudo apt-get install --no-install-recommends
  smartmontools` — sans les paquets recommandés, qui tirent un serveur de courriel ; **à
  valider**) ; `virtualise` sans aucun disque lisible → phrase de la décision 3 ; pas de
  sudo → « indisponible : cliquez sur Rafraîchir pour donner le mot de passe ».

Le niveau global entre dans le `worst_level` de la page. Widgets parentés avant d'être rendus
visibles, couleurs par `COLORS`, espacements par jetons.

**Historique (brique 24)** : un événement par disque, au **franchissement** seulement
(fonction `franchissement` existante) — « Le disque sdb commence à montrer des signes
d'usure », « Le disque sdb annonce une panne ». Libellé rédigé, jamais de sortie `smartctl`.
Le niveau précédent est conservé par profil, sinon chaque lancement de l'appli vaut « première
mesure » et rien n'est jamais tracé — **à vérifier** : comment Santé le fait pour le disque
plein, et s'aligner.

### 4. **Audit** — règle `disques_sains`

Dans `regles_audit.py`, domaine « Hygiène du disque », commande = `smart.build_etat_cmd()`
(déjà préfixée `sudo`, comme `CMD_GREP_SSHD`), aucun geste associé.

| Situation | Verdict |
|---|---|
| tous les disques lisibles sont `ok` | `CONFORME` |
| au moins un `warning` | `A_AMELIORER` |
| au moins un `danger` | `PROBLEME` |
| outil absent, VM, aucun disque lisible, clé à `false` | `NON_APPLICABLE` (avec la raison) |

Le `pourquoi` dépasse 200 caractères et dit ce qui arrive si on ne fait rien (contrat du
module, vérifié par `tests/test_audit.py`).

### 5. Retrait du tableau S.M.A.R.T. de Glances

> **FAIT le 16/11/2026** (avant le reste de la brique, il n'en dépend pas) : `pytest` code 0,
> `--fake --smoke` code 0. **Reste à faire** avec la carte Santé : la ligne de renvoi dans
> l'onglet Supervision — elle pointerait aujourd'hui vers une carte qui n'existe pas encore.
> Le script du collecteur a pu être modifié : le `check` de l'étape ne regarde que le
> compose, les serveurs déjà installés gardent simplement l'ancien script.

Une seule source de vérité : tout ce qui touchait à S.M.A.R.T. côté Glances disparaît. Le
reste de l'onglet Supervision ne change pas.

| Fichier | À retirer |
|---|---|
| `modules/dashboard.py` | le titre « État S.M.A.R.T. des disques », `_smart_tree`, et son remplissage dans `_appliquer_dernier` |
| `core/glances.py` | `DisqueSmart`, `_parser_smart`, le champ `disques_smart` de `GlancesSnapshot` et de `dernier_depuis_snapshot`, le paragraphe de docstring sur le plugin `smart` |
| `parcours/docker_apps.py` | `_etat_smart` et la clé `disques_smart` du script du collecteur (`_SCRIPT_COLLECTE`), le renvoi à `_parser_smart` dans le commentaire de duplication |
| `tests/test_glances.py` | les assertions et le test sur `disques_smart` |
| `fixtures/glances_api_all.txt`, `glances_historique_serveur.json` | la clé `smart` / `disques_smart` |

À la place du tableau, une ligne de renvoi dans l'onglet Supervision : « L'état physique des
disques se lit dans Santé. »

**Compatibilité avec les serveurs déjà installés.** Le collecteur déployé (brique 75) continue
d'écrire une clé `disques_smart` (vide) tant que son script n'est pas reposé : l'appli
l'**ignore**, sans erreur — vérifié par un test sur un fichier d'historique à l'ancien format.
**À vérifier avant de toucher au script** : si l'étape du parcours compare le script en place
au script attendu pour se dire « déjà faite », le modifier ferait repasser les installations
existantes en « à refaire ». Dans ce cas, laisser le script tel quel (la clé morte ne coûte
rien) et ne retirer que la lecture côté appli.

## Ce qu'on refuse — et qu'on explique

| Geste absent | Raison |
|---|---|
| lancer un autotest (`smartctl -t short/long`) | charge le disque pendant des heures pour le test long ; hors d'une simple lecture — voir §Optionnel |
| activer S.M.A.R.T. ou changer un réglage (`-s on`, `-o`, `-S`) | écriture dans la configuration du disque |
| installer `smartmontools` d'un clic | une installation de paquet appartient à un parcours, pas à une carte de Santé |
| configurer `smartd` et ses alertes | relève du canal d'alerte (briques 65/68), pas de cette brique |
| « réparer » (`badblocks`, `fsck`, `hdparm`) | un disque qui s'use ne se répare pas : la seule réponse est sauvegarde + remplacement |
| RAID matériel (`-d megaraid`…), `mdadm`, disques SAS/SCSI | hors du public visé, et aucune capture réelle pour en fixer le format ; ces disques apparaissent « non lisibles » |

## Fixtures (mode `--fake`)

- `smart_etat.txt` — sortie composée **avec ses marqueurs** (comme `fwupd_etat.txt`), pour les
  disques de `lsblk_disques.txt` : `sda` (SSD SATA, sain), `sdb` (USB, 8 secteurs réalloués →
  `warning`, pour que la carte montre quelque chose), `sdc` (USB, non lisible), `sdd` (SATA,
  sain). Chaque bloc JSON est un **extrait de la capture réelle**, réduit aux champs lus,
  numéro de série remplacé par une valeur factice. Le bloc « 8 secteurs réalloués » est la
  capture du WD Elements dont on change **une seule valeur** (`raw.value` de l'attribut 5) ;
  le bloc « non lisible » est la capture sans sudo.
- `smart_etat_absent.txt` (`@@ABSENT`), `smart_etat_vm.txt` (virtualisé, aucun disque
  lisible), `smart_etat_nvme.txt` — consommés par les tests seulement.

Entrée dans `core/fake_fixtures.py` : `SUDO + r"sh -c .*smartctl "`, placée **en tête de
table** — la commande contient `lsblk` et `echo`, que les motifs génériques capteraient.

## Tests — `tests/test_smart.py` (sans Qt)

- `parse_etat` : les quatre disques de la fixture (niveaux, compteurs, modèle) ; `@@ABSENT` ;
  VM ; NVMe (usure, alerte critique) ; JSON malformé → `lisible=False` **sans exception** ;
  sortie vide → aucun disque, pas « sain ».
- `niveau_disque` : chaque ligne du tableau, plus les bornes (usure 79/80, température au
  seuil) ; `sante_ok=None` ne donne jamais `ok`.
- `niveau_global` : un `inconnu` n'aggrave pas ; un `danger` l'emporte.
- `build_etat_cmd` : commence par `sudo sh -c`, contient `-n standby` et `-j` ; ne contient
  **ni** `-t`, **ni** `-s on`, ni `rm`, ni here-document.
- Règle d'audit : les quatre verdicts du §4.
- `tests/test_glances.py` : un fichier d'historique à l'ancien format (clé `disques_smart`
  présente) se lit sans erreur, la clé est ignorée ; plus aucun symbole `smart` dans
  `core/glances.py`.
- Les tests existants de Santé et de l'Audit restent verts ; ceux de Glances aussi, hors
  S.M.A.R.T. (§5).

## Critères d'acceptation

- `pytest` vert (**code de sortie 0**) ; `python main.py --fake --smoke` → code 0, **sans
  aucun dialogue** au lancement.
- En `--fake` : la carte affiche quatre disques, dont un « à surveiller » avec son verdict
  rédigé et un « non lisible » neutre ; la règle `disques_sains` de l'Audit rend « à
  améliorer ».
- Sans mot de passe sudo en mémoire, la carte dit « indisponible », jamais « sain ».
- L'onglet Supervision n'a plus de tableau S.M.A.R.T., seulement le renvoi vers Santé ; ses
  tuiles, courbes et processus se comportent exactement comme avant.
- Aucun événement d'historique ne contient de sortie brute ; aucun n'est tracé sans
  franchissement.
- Le schéma JSON et les points « à valider » ont été confrontés à une capture réelle.

## Optionnel (seulement si le reste est terminé)

- Rappel du verdict sur chaque carte de « Disques et montages » (brique 77), en réutilisant
  l'état déjà lu par Santé — aucune commande nouvelle.
- Autotest court sur geste explicite (`sudo smartctl -t short`, `confirm_action`), et lecture
  de son résultat.
- Chapitre optionnel du parcours « Base saine » qui installe `smartmontools`.

## Hors périmètre

Autotests planifiés, `smartd`, RAID, réparation de disque, courbes de température dans le
temps (le relevé Glances de la 75 s'en charge quand il existe), remplacement guidé d'un disque.

## À la réalisation

Ajouter la ligne 79 au tableau de `PLAN.md`, et corriger le « Hors périmètre » de
`briques/06-sante-serveur.md`, qui range encore S.M.A.R.T. hors de la page Santé. Noter
aussi dans `briques/75-historique-serveur-glances.md` que la clé `disques_smart` du fichier
d'historique est abandonnée (§5).
