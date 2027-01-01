# Brique 65 — Supervision : Uptime Kuma comme centrale d'alerte

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Étend le parcours **14** (`parcours/docker_apps.py`, qui installe déjà Uptime Kuma),
> la **15** (script cron, `modules/planificateur.py`) et la fiche **25**
> (`parcours/usage_uptime_kuma.py`). Ne crée **aucune** entrée de catalogue.
>
> Besoin né de la revue du 02/09/2026 : tout le filet de sécurité de l'appli est
> **en consultation**. Le script cron écrit son statut sur le serveur, l'Audit sait
> juger la fraîcheur des sauvegardes et l'expiration des certificats — mais rien de
> tout cela ne parle si personne n'ouvre l'appli. Un débutant l'ouvre quand c'est
> déjà cassé.

## Le vrai trou

| Ce qui existe | Ce qui manque |
|---|---|
| `generer_script` écrit `derniere.json` et un log sur le serveur | personne n'est prévenu de l'échec |
| Règle d'audit `sauvegardes_recentes` | ne dit rien tant qu'on ne clique pas |
| Règle `croissance_disque` | ne compare qu'avec le **précédent audit lancé à la main** |
| Uptime Kuma installé par la 14 | **vide** — l'utilisateur doit saisir chaque moniteur |

La réponse évidente — un envoi ntfy/mail depuis l'appli — a été **écartée** le
02/09/2026 (décision de Yannis) : ce serait une seconde branche de notification à
côté de celle que Kuma sait déjà faire, avec ses fournisseurs, sa déduplication,
ses fenêtres de maintenance et son historique. L'appli ne remplace ni Dockge ni
NPM ; elle ne remplacera pas Kuma non plus. **Elle le configure, puis s'efface.**

## Ce que la brique ajoute

### 1. Une section « Supervision automatique », en toute fin du parcours

Trois étapes nouvelles, **après la déclaration de sauvegarde de listmonk (dernière
application du parcours) et juste avant `bilan`** — pas juste après
`kuma_securiser`. Ce n'est pas un détail de rangement : `_avancer_enchainement`
(`modules/installation.py:2678`) parcourt `parcours.etapes` **dans l'ordre du
tuple** pour dérouler « Enchaîner », indépendamment de `requiert`. Placées ici, les
trois étapes s'exécutent **après** Glances, File Browser, NPM et listmonk — donc
l'inventaire que la dernière d'entre elles lit (`docker ps`) voit tout ce que
l'utilisateur a réellement choisi d'installer, optionnelles comprises, sans qu'on
ait à écrire une dépendance par application (voir « Décisions »).

**`autokuma`** — déployer [AutoKuma](https://github.com/BigBoot/AutoKuma) en mode
**fichiers seuls** : il lit des `.json` dans un dossier et crée les moniteurs
correspondants dans Kuma par son API. Stack `__STACKS_DIR__/autokuma/`, sur le
réseau `proxy` (il joint Kuma par son nom de conteneur), **aucun port publié**,
donc **aucune règle ufw**. `requiert=("kuma_securiser",)` — sa seule vraie
dépendance technique (Kuma doit exister et avoir un compte).

Image sur le tag majeur `2` (AutoKuma 2.0.0, compatible `louislam/uptime-kuma:2`
ci-dessus ; mise à jour du 31/12/2026, l'appli étant passée en Kuma 2). Depuis
AutoKuma 2.0.0, les tags sans préfixe visent Kuma 2 ; les tags `uptime-kuma-v1-*`
restent pour Kuma 1. À l'origine, l'image était épinglée sur
`uptime-kuma-v1-master`, faute de tag majeur flottant à l'époque.

```yaml
services:
  autokuma:
    container_name: autokuma
    image: ghcr.io/bigboot/autokuma:2
    restart: unless-stopped
    environment:
      - AUTOKUMA__KUMA__URL=http://uptime-kuma:3001
      - AUTOKUMA__KUMA__USERNAME=${KUMA_USER}
      - AUTOKUMA__KUMA__PASSWORD=${KUMA_PASSWORD}
      - AUTOKUMA__DOCKER__ENABLED=false
      - AUTOKUMA__FILES__ENABLED=true
      - AUTOKUMA__STATIC_MONITORS=/monitors
      - AUTOKUMA__ON_DELETE=keep
      - AUTOKUMA__TAG_NAME=autokuma
    volumes:
      - ./data:/data
      - ./monitors:/monitors
    networks:
      - proxy

networks:
  proxy:
    external: true
```

`check` : `test -f __STACKS_DIR__/autokuma/compose.yaml`. Pas de `verification`
HTTP — AutoKuma n'a pas d'interface ; la preuve qu'il marche est l'apparition des
moniteurs dans Kuma, constatée après l'étape suivante.

**`autokuma_identifiants`** — étape **manuelle**, et c'est un choix, pas un
pis-aller (voir « Décisions »). `requiert=("autokuma",)`. L'utilisateur crée
`__STACKS_DIR__/autokuma/.env` avec les identifiants du compte Kuma créé à
`kuma_securiser`, puis relance la stack. L'étape donne la commande exacte à taper
(`sudo nano …`), rappelle `sudo chmod 600 .env`, et pointe la page **Console** pour
ceux qui préfèrent rester dans l'appli.

**`generer_moniteurs_kuma`** — `type="speciale"`, `action_id="generer_moniteurs_kuma"`,
dans `modules/installation.py` (méthode `_action_generer_moniteurs_kuma`) sur le
modèle de `_action_verifier_liaison_backup_distant` (elle aussi doit lire une
sortie serveur dynamique avant d'agir, ce que le système de jetons `__X__`,
volontairement fermé, ne peut pas fournir). `requiert=("autokuma_identifiants",)`.
Elle lit **l'inventaire que l'appli détient déjà** :

| Source | Ce qu'on en tire |
|---|---|
| `docker ps` (`core/docker_api.parse_docker_ps`) | un moniteur `http` par conteneur qui publie un port (`core.kuma.moniteurs_depuis_conteneurs`) |
| config du profil (`kuma_push_url`) | **un moniteur `push`** pour la sauvegarde nocturne, écrit une seule fois |

**Correction en cours d'écriture : pas de lien domaine NPM → conteneur.** Le
plan initial prévoyait de nommer chaque moniteur d'après le domaine NPM
correspondant (`core/npm_domaines.py`). Vérifié à l'implémentation : cette
fonction ne rend qu'une liste PLATE de `server_name`, sans association vers le
conteneur d'origine — l'utiliser aurait obligé à deviner. Le nom affiché de
chaque moniteur est donc simplement le nom du conteneur (`dockge`,
`filebrowser`…), déjà lisible et toujours disponible.

Écrit tous les fichiers en **une seule commande** (`core.kuma.
build_ecriture_moniteurs_cmd` : `mkdir -p` + un heredoc par moniteur, un seul
`sudo sh -c`), qui termine par `docker restart autokuma` — AutoKuma poll son
dossier à intervalle propre, un redémarrage force une lecture immédiate ; sans
ce geste, l'utilisateur clique « Enchaîner », arrive au bilan, ouvre Kuma et ne
voit rien pendant un délai indéterminé. Rejouable : les relances suivantes ne
réécrivent QUE les moniteurs HTTP (inventaire à jour) — le moniteur `push` n'est
écrit qu'à la première génération, pour ne jamais écraser une URL déjà connue
(auto-générée ou collée à la main, voir plus bas).

C'est là qu'est la vraie valeur : ces saisies répétitives dans une interface web,
l'appli les connaît déjà, et les connaît **complètes** parce que l'étape tourne
après le reste du parcours, pas au milieu.

### 2. Le battement de cœur de la sauvegarde (`modules/planificateur.py`)

Un champ « URL de supervision (Uptime Kuma) » dans l'onglet *Automatisation*,
alimenté par l'étape ci-dessus ou collé à la main. `generer_script` ajoute, **juste
avant** `log "== Fin (code $CODE) =="` :

```sh
# --- Battement de cœur vers Uptime Kuma (facultatif) ---
if [ "$CODE" = 0 ] && [ "${REPLI:-0}" = 0 ]; then
    curl -fsS -m 10 -o /dev/null "$KUMA_PUSH?status=up&msg=OK" || \
        log "AVERTISSEMENT : battement de cœur non transmis"
elif [ "$CODE" = 0 ]; then
    # Copie vers le second serveur en échec (brique 59, ajout du 11/12/2026)
    curl -fsS -m 10 -o /dev/null "$KUMA_PUSH?status=down&msg=copie-hors-site-en-echec" || \
        log "AVERTISSEMENT : battement de cœur non transmis"
else
    curl -fsS -m 10 -o /dev/null "$KUMA_PUSH?status=down&msg=echec" || \
        log "AVERTISSEMENT : battement de cœur non transmis"
fi
```

### 3. La fiche `usage_uptime_kuma.py` gagne une étape

`ce_que_l_appli_a_pose` : ce que la brique a créé (les moniteurs étiquetés
`autokuma`), ce qui reste à la main (**le canal de notification**), et pourquoi
c'est réparti ainsi. Placée avant l'étape `notification` existante, qui devient sa
suite naturelle.

## Décisions de conception

**La section vient après toutes les applications du parcours, pas juste après
Kuma.** Deux raisons, pas une seule question de goût :

1. **L'inventaire doit voir ce qui a réellement été installé.** Glances, File
   Browser, NPM et listmonk sont tous `optionnelle=True`. Si `generer_moniteurs_kuma`
   tournait juste après `kuma_securiser`, elle ne verrait dans `docker ps` que
   Dockge et Kuma — et il faudrait la rejouer manuellement après chaque appli
   installée pour rester à jour.
2. **On ne peut PAS exprimer ça avec `requiert`.** `_EN_PLACE` ne contient que
   `DEJA_FAIT`/`REUSSIE`/`COCHEE` — jamais `PASSEE` (`core/parcours.py:141`). Si
   `generer_moniteurs_kuma.requiert` incluait `filebrowser`/`npm`/`listmonk`, un
   utilisateur qui saute l'une d'elles (le geste normal d'une étape optionnelle)
   bloquerait la génération **pour toujours** — un piège classique du moteur, déjà
   documenté ailleurs (une étape optionnelle sautée ne doit jamais être le
   prérequis de rien). La position dans le tuple `etapes` est le seul levier
   correct ici : `_avancer_enchainement` (`modules/installation.py:2678`) suit cet
   ordre pour « Enchaîner », indépendamment de `requiert`. `autokuma` garde donc
   `requiert=("kuma_securiser",)` — sa seule vraie dépendance — et c'est
   **l'emplacement**, pas une dépendance supplémentaire, qui la fait tourner en
   dernier.

**Mode fichiers, jamais `docker.sock`.** AutoKuma est d'abord fait pour lire des
*labels* de conteneurs, ce qui exige de monter `/var/run/docker.sock`. C'est
l'équivalent de root sur l'hôte, confié à un conteneur tiers — injustifiable dans
une appli qui enseigne la sécurité. `AUTOKUMA__DOCKER__ENABLED=false` +
`AUTOKUMA__FILES__ENABLED=true` le réduisent à « un programme qui lit du JSON et
appelle une API ». **C'est la condition sans laquelle cette brique n'existe pas.**

**`ON_DELETE=keep` + `TAG_NAME` : la frontière.** AutoKuma étiquette ce qu'il gère.
L'appli pose la base, l'utilisateur fait le reste dans l'interface de Kuma, et les
deux ne se marchent pas dessus : rien de ce que l'humain crée ne porte l'étiquette,
et `keep` garantit qu'un fichier supprimé ne détruit jamais un moniteur — au pire il
cesse d'être suivi.

**Le mot de passe de Kuma est saisi par l'humain, sur le serveur.** L'appli ne
l'écrit pas, et ce n'est pas de la timidité : `commande_ecrire_fichier_sudo` place le
contenu **dans la commande**, donc dans le journal — exactement ce que CLAUDE.md
interdit (« un mot de passe ne passe JAMAIS en argument »). Le contourner par stdin
est impossible ici, `sudo -S` l'occupe déjà. Le précédent `POSTGRES_PASSWORD=__ALEA__`
de listmonk **ne s'applique pas** : là, l'appli fabrique un secret que personne ne
connaît ; ici, c'est le mot de passe que l'humain utilise pour se connecter à Kuma.
Une étape manuelle est la réponse honnête.

**Un seul champ de config, `kuma_push_url`** (pas deux, ni un jeton séparé).
`__ALEA__` est stable *par étape et par session* (`DeroulementParcours._aleas`) :
rejouer le parcours demain donnerait une autre valeur, alors que le jeton du
moniteur Push doit être **le même** dans le fichier du moniteur et dans le
script cron — écrits par deux pages différentes à deux moments différents.
`kuma_push_url` porte l'URL COMPLÈTE (`http://<hôte>:3001/api/push/<jeton>`,
sans chaîne de requête), sur le modèle des clés `backup_remote_*` de la
brique 59, écrite une fois par `generer_moniteurs_kuma` (ou collée à la main
depuis l'interface de Kuma — le champ du Planificateur reste éditable, c'est le
repli si le jeton ne s'avère pas réglable par fichier statique). Un champ
unique plutôt que URL de base + jeton séparés : plus simple à coller à la main
dans ce cas de repli, et rien d'autre n'a besoin du jeton isolément.
`core.kuma.url_push(config)` tolère une config qui ne connaît pas encore cette
clé (`try/except KeyError`, même principe que `core.backup_distant.
cible_distante` pour la brique 59) — un profil créé avant cette brique ne doit
jamais faire planter `generer_script`.

**`status=up` / `status=down`, pas seulement un ping en cas de succès.** Les deux
pannes ne se ressemblent pas : un `status=down` alerte **immédiatement** quand la
sauvegarde a échoué ; l'**absence** de signal alerte après le délai de grâce quand le
script n'a pas tourné du tout (cron cassé, serveur éteint). Ne garder que le ping de
succès perdrait la première, qui est la plus fréquente.

**Le battement de cœur ne touche jamais `$CODE`.** Précédent explicite de la brique
59 (réplication) : une sauvegarde locale réussie ne doit pas être déclarée en échec
parce qu'une requête réseau n'est pas passée. Échec du `curl` → une ligne de log, rien
d'autre.

**Les moniteurs générés visent l'intérieur, pas l'URL publique.** Tentant de
surveiller `https://cloud.exemple.fr` — ce serait tester toute la chaîne. Mais Kuma
interroge depuis le serveur lui-même, donc depuis l'intérieur du réseau : c'est
précisément le *NAT hairpinning* que l'appli combat déjà côté PC
(`core/hosts_local.py`). Le moniteur tomberait en rouge alors que le service va très
bien. On vise donc `http://<conteneur>:<port interne>` sur le réseau `proxy` — ce que
Kuma atteint de façon fiable. Surveiller la chaîne publique est le travail d'un
moniteur **externe**, et la fiche le dit déjà.

**Aucun nouveau bouton dans l'appli pour régénérer — et la position en fin de
parcours ne fige rien.** Une étape de parcours est idempotente et rejouable — c'est
la propriété centrale du moteur de la brique 12. Installer une application
supplémentaire plus tard (Catalogue de logiciels, brique 26) ne rend pas
l'inventaire périmé pour de bon : on rouvre le parcours 14 et on rejoue
`generer_moniteurs_kuma`, qui relit `docker ps` et réécrit les fichiers. La placer en
dernier maximise seulement ce que le **premier passage** capture ; ce n'est pas une
condition de correction.

**Ce que ça ne couvre pas, et qu'on ne prétendra pas couvrir.** Kuma tourne sur le
serveur : si le serveur meurt, l'alerte ne part pas. La fiche
`usage_uptime_kuma.py` enseigne déjà exactement cette limite (étape
`piege_auto_surveillance`, avec ses deux réponses : moniteur externe ou heartbeat).
Rien à réécrire — mais l'étape 3 doit y renvoyer explicitement, sans quoi la brique
laisserait croire que le trou est bouché à 100 %.

## Mode fake

Une seule entrée : le parcours pose des fichiers et lance une stack, ce que la
table de `FakeSshService` couvre déjà génériquement.

```python
# FAKE_ETAT
(r"autokuma/compose\.yaml up -d", "autokuma_ok"),
# FAKE_CHECKS
(r"test -f \S+/autokuma/compose\.yaml", "autokuma_ok"),
```

`autokuma_identifiants` (manuelle, aucune commande) et `generer_moniteurs_kuma`
(spéciale) n'ont besoin d'AUCUNE entrée : une étape `speciale` court-circuite
`--fake` dans sa propre action Python (`_action_generer_moniteurs_kuma`, comme
toutes les actions spéciales existantes qui écrivent sur le serveur) — en
`--fake`, elle pose directement `kuma_push_url` dans la config et se marque
réussie, sans jamais toucher `FakeSshService`. L'étape `speciale` n'exécute de
toute façon rien d'observable via un `check` : le moteur l'ignore pour ce type
(`core/parcours.py`), donc `generer_moniteurs_kuma` n'en porte pas.

## Tests

**`tests/test_kuma.py`** (nouveau) — tout ce qui compte est pur, dans
`core/kuma.py` :

- `url_push(config)` → `None` tant que `kuma_push_url` est vide, absente
  (config d'avant la brique) ou sans `.get` (une URL incomplète ne doit jamais
  atterrir dans le script) ;
- `bloc_heartbeat(url)` → chaîne vide si `url is None` ; sinon un bloc qui contient
  `status=up` **et** `status=down`, et qui **ne contient jamais** `CODE=` (garantit
  l'invariant « ne touche pas `$CODE` ») ;
- `moniteur_http(...)` / `moniteur_push(...)` → JSON valide, `type` correct,
  `push_token` présent pour le second ;
- `moniteurs_depuis_conteneurs(...)` → un moniteur par conteneur qui publie un
  port, `autokuma`/`uptime-kuma` et les conteneurs sans port ou arrêtés exclus ;
- `nom_fichier(id)` → slug sûr (le nom de fichier **est** l'identifiant AutoKuma) ;
- `build_ecriture_moniteurs_cmd(...)` → un seul `sudo sh -c`, `docker restart
  autokuma` en dernier.

**`tests/test_planificateur.py`** (étendu) — le battement de cœur dans
`generer_script` : absent par défaut (non-régression : script **identique**
sans `kuma_push_url` configurée), présent et positionné après la sauvegarde
(et une éventuelle réplication) mais avant la ligne finale quand il est réglé,
et ne touchant jamais `$CODE` en cas d'échec du `curl`.

**`tests/test_docker_apps.py`** (étendu) :

- les trois nouvelles étapes existent, dans cet ordre, **après** `listmonk_backup`
  et **avant** `bilan` (assertion sur l'index dans `parcours.etapes`, pas seulement
  sur leur présence) ;
- `autokuma.requiert == ("kuma_securiser",)`, et aucune des trois étapes ne
  requiert une étape `optionnelle=True` du parcours (test qui aurait attrapé le
  piège `PASSEE` s'il avait été écrit avant) ;
- le compose ne monte **pas** `docker.sock` et ne publie aucun port ;
- `autokuma_identifiants` ne porte aucune `Commande` (étape manuelle) ;
- `generer_moniteurs_kuma` est `speciale`, sans `check`, `requiert=
  ("autokuma_identifiants",)`.

## Ce qu'on continue de refuser

- **Générer le fournisseur de notification.** La déclaration de notifications par
  AutoKuma est marquée *experimental* dans sa propre documentation. Le canal (ntfy,
  mail, Gotify…) reste un geste manuel dans l'interface de Kuma — un endroit, une
  fois, par l'utilisateur.
- **Une branche de notification dans l'appli.** Décision du 02/09/2026 ; cette brique
  n'existe que pour ne pas avoir à l'écrire.
- **Une entrée de catalogue.** Kuma est installé par le parcours 14 ; AutoKuma sans
  Kuma n'a aucun sens. Il appartient donc au même parcours, pas à la carte.
- **Lire ou écrire dans la base de Kuma.** Tout passe par AutoKuma et par l'API.
- **Un port publié pour AutoKuma.** Il n'a pas d'interface : rien à exposer.

## À valider sur le vrai serveur (ne bloque pas l'écriture)

1. **`push_token` réglable ?** La doc le liste comme propriété du type `push` mais le
   décrit comme « auto-generated ». S'il est acceptée à la création, le jeton généré
   par l'appli suffit et il n'y a **aucun copier-coller**. Sinon, repli prévu : le
   champ du Planificateur accepte l'URL collée depuis l'interface de Kuma — un
   collage, une fois. L'architecture ne change pas, l'ergonomie oui.
2. **`docker restart autokuma` suffit-il à forcer une lecture immédiate du
   dossier `monitors/` ?** Si le mécanisme de sync d'AutoKuma est un watcher et non
   un scan au démarrage, le redémarrage ne change rien au délai — à constater, et
   remplacer au besoin par une commande qui attend explicitement (même principe que
   `_verif_http`, boucle courte côté serveur).
3. **Le quirk `msg`** ([louislam/uptime-kuma#4261](https://github.com/louislam/uptime-kuma/issues/4261)) :
   le message d'un push n'est enregistré que si le statut **change**. Deux échecs de
   suite n'affichent donc que le message du premier. À constater, puis à mentionner
   dans la fiche si c'est toujours le cas.
4. `AUTOKUMA__KUMA__AUTH_TOKEN` (JWT) comme remplacement du mot de passe dans le
   `.env` : supprimerait l'étape manuelle. Reporté — obtenir ce jeton n'est pas
   documenté côté interface de Kuma, et une étape manuelle honnête vaut mieux qu'un
   contournement fragile.
5. **Le tag `uptime-kuma-v1-master` reste-t-il maintenu ?** Réglé le 31/12/2026 :
   AutoKuma publie maintenant un tag majeur `2` (2.0.0, prévu pour Kuma 2), que
   l'appli utilise avec `louislam/uptime-kuma:2`. Les tags `uptime-kuma-v1-*` ne
   servent plus qu'aux serveurs restés en Kuma 1. L'étape `autokuma` vérifie que
   les deux sont de la même version majeure (sa première commande et son `check`)
   et s'arrête avec un message clair sinon, sans jamais convertir Kuma elle-même :
   cette conversion est irréversible.

## Critères d'acceptation

- [x] `pytest` vert (**code de sortie 0**, pas seulement « N passed » — 2097 passed)
      et `python main.py --fake --smoke` code 0.
- [x] Le parcours 14 se déroule entièrement en `--fake`, nouvelles étapes comprises,
      « Enchaîner » les exécute bien EN DERNIER (après les applis optionnelles).
- [x] Sans configuration Kuma, le script cron généré est **inchangé** (test dédié,
      `test_generer_script_sans_reglage_kuma_est_inchange`).
- [x] Le compose d'AutoKuma ne monte pas `/var/run/docker.sock` (test dédié).
- [x] Aucun secret n'est écrit par l'appli : la seule commande qui touche le `.env`
      est celle que l'humain tape lui-même.
- [x] `autokuma.requiert` ne cite aucune étape `optionnelle=True` (test dédié — le
      piège `PASSEE` documenté ci-dessus).
- [x] La fiche `usage_uptime_kuma.py` renvoie à `piege_auto_surveillance` depuis la
      nouvelle étape.
- [x] `PLAN.md` : ligne 65 ajoutée au tableau et passée à « ✅ faite ».

## Écarts entre la spec et l'implémentation (découverts en écrivant le code)

- **Un seul champ `kuma_push_url`**, pas `kuma_url` + `kuma_push_token` séparés —
  plus simple à coller à la main dans le cas de repli, et rien d'autre n'a besoin
  du jeton isolément (voir « Décisions »).
- **Pas d'association domaine NPM → conteneur.** `core.npm_domaines.
  extraire_domaines` ne rend qu'une liste plate de `server_name`, sans lien vers
  le conteneur d'origine : impossible à exploiter sans deviner. Le nom affiché de
  chaque moniteur est le nom du conteneur, pas un domaine.
- **`core.kuma.url_push` est défensif** (`try/except KeyError`), pas une lecture
  directe : même principe que `core.backup_distant.cible_distante` (brique 59),
  pour qu'un profil créé avant cette brique ne fasse jamais planter
  `generer_script`. Ça a aussi évité d'élargir le stub `_FakeConfig`, partagé par
  48 tests existants de `tests/test_planificateur.py`.
- **Image AutoKuma** : `uptime-kuma-v1-master` à l'époque (tag de compatibilité,
  pas de tag majeur flottant publié par le projet) plutôt que `latest`. Depuis le
  31/12/2026 : tag `2`, voir le point 5 ci-dessus.

## Note — travail concurrent découvert pendant l'implémentation (02-03/09/2026)

Une session sœur (`gestionnaire-serveur-f1`) a implémenté, EN PARALLÈLE et dans
le même dossier de travail, deux briques numérotées **66** (`briques/
66-porte-de-secours.md`, « Ne pas perdre l'accès en même temps que le PC ») et
**67** (`briques/67-retirer-un-service.md`, « Retirer un service proprement »).
Vérifié pendant cette session : aucun recouvrement de fichier avec la présente
brique (`git diff` ligne par ligne sur chaque fichier commun), la suite complète
(2097 tests) reste verte. Reste à faire, PAR YANNIS, avant de committer l'un ou
l'autre : relire les deux briques ensemble et consolider `PLAN.md` (une seule
numérotation finale) — cette session n'a touché `PLAN.md` que pour SA propre
ligne 65.
