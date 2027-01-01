# Brique 14 — Parcours « Docker + applis » (Dockge, Uptime Kuma, NPM, Nextcloud, listmonk)

> Contexte : appli PySide6 pilotant un serveur via SSH (`PLAN.md`, `CLAUDE.md`). Dépend de
> la brique **12** (moteur) ; la **13** (base saine) est fortement conseillée avant, mais pas
> imposée techniquement (`requiert` ne porte que sur des étapes du même parcours — si UFW
> n'est pas actif, les `ufw allow` passent sans effet nuisible). Cette brique n'ajoute que du
> **contenu** : `parcours/docker_apps.py`, fixtures, tests.
>
> Besoin : sur une base saine, installer Docker proprement, l'interface Dockge, puis
> déployer les premières applis — chaque compose étant **affiché intégralement avant
> écriture** : on apprend à lire un `compose.yaml` en installant.

## Décisions pédagogiques et techniques

- **Docker via le dépôt apt officiel**, pas `curl | sh` : l'explication de l'étape en fait
  une leçon (« ne versez jamais un script téléchargé directement dans un shell root sans
  l'avoir lu ; en passant par apt, les mises à jour de Docker suivent celles du système »).
- **`sudo docker …` partout** dans le parcours. L'ajout au groupe `docker` n'est optionnel
  que pour *ce parcours* — ses commandes utilisent `sudo` partout, donc rien ici n'en dépend.
  Mais le reste de l'appli (Tableau de bord, Logs, Santé) lit Docker **sans sudo**, en tâche
  de fond : l'étape est donc présentée comme **requise**, avec l'explication honnête (membre
  du groupe docker ≈ root) et l'instruction de se déconnecter/reconnecter depuis l'Accueil
  pour que le nouveau groupe prenne effet (revu le 18/08/2026). Les groupes d'une session
  SSH paramiko sont figés au login du transport, `sudo` marche
  toujours.
- **Un déploiement = un dossier `__STACKS_DIR__/<nom>/compose.yaml`** écrit par heredoc
  (`cat <<'EOF' | sudo tee … >/dev/null`) : la stack apparaît ensuite dans **Dockge** ET
  dans le **Tableau de bord / Mises à jour** de l'appli — la boucle est bouclée avec
  l'existant.
- **Uptime Kuma d'abord** : un conteneur, pas de base, résultat visible en 30 secondes —
  la victoire rapide qui met en confiance avant Nextcloud.
- **Images épinglées** (jamais `:latest` nu) : `louislam/dockge:1`, `louislam/uptime-kuma:2`
  (Kuma 1 à l'origine, passé en 2 le 31/12/2026), `jc21/nginx-proxy-manager:2`,
  `postgres:17-alpine`, `nextcloud:35-apache` (31 à l'origine),
  `listmonk/listmonk:<tag stable courant>` — **vérifier les tags du moment à la
  réalisation** de la brique, le principe (majeure épinglée) étant, lui, testé.
- **Ports ouverts au moment du besoin** : chaque appli embarque son `sudo ufw allow <port>`
  avec l'explication réseau (« accessible depuis votre réseau local ; depuis Internet
  seulement si votre box redirige ce port — ne le faites pas pour les interfaces
  d'administration »).
- **Secrets de BDD** : jeton `__ALEA__` (brique 12) — même valeur dans les deux services
  d'une stack (un aléa **par étape**), visible dans le compose affiché et écrit sur le
  serveur (pratique compose standard, fichier root) ; l'explication le dit clairement.

## Les étapes (`parcours/docker_apps.py`)

| # | etape_id | Type | Contenu |
|---|---|---|---|
| 1 | `installer_docker` | commandes | check `command -v docker`. Actions (une `Commande` par ligne, un `sudo` chacune) : `sudo apt-get install -y ca-certificates curl` · `sudo install -m 0755 -d /etc/apt/keyrings` · `sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc` · `sudo chmod a+r /etc/apt/keyrings/docker.asc` · `echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \| sudo tee /etc/apt/sources.list.d/docker.list >/dev/null` · `sudo apt-get update` · `sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin` (timeout 900). Vérification : `sudo docker run --rm hello-world`. |
| 2 | `groupe_docker` | commandes, `requiert=("installer_docker",)` | check `id -nG \| grep -qw docker`. Action `sudo usermod -aG docker "$USER"` (`$USER` est développé par le shell **distant avant** sudo — détail expliqué dans la fiche). Étape non optionnelle : requise par le reste de l'appli (lectures Docker sans sudo), même si les commandes du parcours n'en dépendent pas ; la fiche demande de se déconnecter/reconnecter depuis l'Accueil pour que le groupe prenne effet. |
| 3 | `dossier_stacks` | commandes | check `test -d __STACKS_DIR__`. Action `sudo mkdir -p __STACKS_DIR__`. Pourquoi : un dossier par stack, la convention que Dockge et l'appli partagent. |
| 4 | `dockge` | commandes, `requiert=("installer_docker", "dossier_stacks")` | check `sudo docker ps --format '{{.Names}}' \| grep -qx dockge`. Actions : `sudo mkdir -p /opt/dockge`, heredoc → `sudo tee /opt/dockge/compose.yaml` (voir compose ci-dessous), `cd /opt/dockge && sudo docker compose up -d` (timeout 600). Vérification `curl -fsS -o /dev/null http://localhost:5001`. Fiche : à quoi sert Dockge, **http://__HOST__:5001**, création du compte admin au premier accès navigateur, complémentarité avec l'appli (interface web sur le serveur vs pilote SSH indépendant). |
| 5 | `ouvrir_dockge` | commandes, **sensible**, `requiert=("dockge",)` | check `sudo ufw status \| grep -q 5001`. Action `sudo ufw allow 5001/tcp comment 'Dockge'`. |
| 6 | `uptime_kuma` | commandes, `requiert=("dockge",)` | check `test -f __STACKS_DIR__/uptime-kuma/compose.yaml`. Actions : mkdir, heredoc compose, `sudo docker compose -f __STACKS_DIR__/uptime-kuma/compose.yaml up -d`, `sudo ufw allow 3001/tcp comment 'Uptime Kuma'`. Fiche = **anatomie d'un compose ligne par ligne** (image, ports, volumes, restart) + « retrouvez-le dans Dockge et le Tableau de bord » + http://__HOST__:3001. |
| 7 | `npm` | commandes, **optionnelle**, `requiert=("dockge",)` | Même gabarit (stack `npm`, ports 80/443/81, volumes data+letsencrypt). `ufw allow` 80 et 443 ; 81 avec l'avertissement « admin : réseau local uniquement, jamais de redirection box ». Fiche : le reverse proxy expliqué — la pièce centrale, un seul point d'entrée, les certificats plus tard. |
| 8 | `nextcloud` | commandes, **optionnelle**, `requiert=("dockge",)` | Stack `nextcloud` : services `db` (`postgres:17-alpine`, volume `./db`, `POSTGRES_PASSWORD=__ALEA__`) + `nextcloud` (`nextcloud:31-apache`, port 8080:80, volume `./html`, variables `POSTGRES_HOST=db` etc., `depends_on: db`). `ufw allow 8080` (« accès LAN direct en attendant NPM + nom de domaine »). Fiche : gros téléchargement, first-run navigateur, et **renseigner ensuite les Réglages** (`nextcloud_container`, `postgres_container`) pour brancher les pages Nextcloud/Sauvegardes. |
| 9 | `listmonk` | commandes, **optionnelle**, `requiert=("dockge",)` | Stack `listmonk` : `db` postgres + `listmonk` (port 9000), init par `sudo docker compose -f … run --rm listmonk ./listmonk --install --idempotent --yes` avant le `up -d`, `ufw allow 9000`. **Vérifier la procédure d'installation courante de listmonk à la réalisation** (config par variables d'environnement) — le squelette de l'étape, lui, est fixé. |
| 10 | `bilan` | manuelle | Récap des URLs (**http://__HOST__:5001 / 3001 / 81 / 8080 / 9000**), ce que Dockge affiche, renseigner les **Réglages principaux** de l'appli → Tableau de bord, Logs, Mises à jour et Sauvegardes pilotent maintenant ce serveur. Suite (hors parcours) : comptes admin des interfaces web, nom de domaine + certificats via NPM. |

Compose Dockge (heredoc de l'étape 4 — les autres suivent le même gabarit) :

```yaml
services:
  dockge:
    image: louislam/dockge:1
    restart: unless-stopped
    ports:
      - 5001:5001
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - ./data:/app/data
      - __STACKS_DIR__:__STACKS_DIR__
    environment:
      - DOCKGE_STACKS_DIR=__STACKS_DIR__
```

## Scénario fake (fixtures + `FAKE_ETAT`/`FAKE_CHECKS`)

Continuité avec la 13 : même serveur simulé (`yannis`, non-root, base saine faite ou non —
les deux parcours sont indépendants).

- `FAKE_CHECKS` : un marqueur par étape (`docker_ok`, `groupe_ok`, `stacks_ok`, `dockge_ok`,
  `ufw_dockge_ok`, `kuma_ok`, `npm_ok`, `nextcloud_ok`, `listmonk_ok`) ; `FAKE_ETAT` posé
  par la dernière commande de chaque étape.
- Fixtures : `apt_install_docker.txt`, `docker_hello_world.txt` (la sortie célèbre —
  pédagogique même en démo), `compose_up_dockge.txt`, `compose_up_generique.txt`
  (Pulling/Created/Started), `ufw_allow_port.txt`, `listmonk_install.txt`.
  `curl -fsS` → "", 0. **Ordre** dans `FIXTURES` : les entrées `docker compose`/`docker ps`
  de ce parcours AVANT les regex existantes du tableau de bord et des mises à jour
  (`docker compose -f`, `\bdocker ps\b`) — vérifier finement, c'est le point piégeux.

## Tests — `tests/test_docker_apps.py` (sans Qt, tests de DONNÉES)

Les garde-fous globaux de la 12 s'appliquent d'office (un sudo/commande, interdits,
complétude fake). En plus :

- aucun heredoc ne contient `:latest` ni d'image sans tag ; tous contiennent
  `restart: unless-stopped` ;
- chaque étape qui publie un port a son `ufw allow` du **même** port ;
- `__ALEA__` présent dans les `POSTGRES_PASSWORD` des deux services de `nextcloud` et de
  `listmonk` ; aucun mot de passe en dur ;
- `requiert` : 4→1+3, 5→4, 6/7/8/9→4 ; l'étape 1 place bien `apt-get update` **après**
  l'écriture du dépôt ; `--install --idempotent` avant `up -d` dans `listmonk` ;
- les jetons `{{.Names}}` survivent à la substitution (test déjà en 12, redoublé ici sur
  le check réel de l'étape 4).

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel, parcours « Docker + applis » : « Tout vérifier » → tout orange ;
  « Enchaîner » installe Docker (sorties apt + hello-world visibles), s'arrête sur la 5
  (sensible), déroule la 6 ; les composes s'affichent **intégralement** avant écriture ;
  les étapes 7-9 se « Passer » proprement ; après coup, la stack `uptime-kuma` factice
  n'interfère pas avec les fixtures du Tableau de bord (pages existantes intactes en fake).
- Relire chaque fiche d'explication : un débutant doit comprendre **pourquoi** avant
  **comment** — c'est un critère au même titre que pytest.

## Hors périmètre

- Catalogue d'applis générique (v1 : une appli = une étape de ce fichier ; un contributeur
  copie le gabarit — idée « catalogue » notée au PLAN).
- Configuration DANS les applis déployées : comptes admin, hôtes proxy NPM, domaines,
  certificats, SMTP listmonk — les fiches pointent vers les interfaces web.
- Sauvegardes des nouvelles stacks (la page Sauvegardes et « Mes services » existent pour ça).
- Toute mise à jour d'appli (page Mises à jour) ; tout retrait/désinstallation.
