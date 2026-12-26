# Brique 75 — Historique serveur Glances (combler le trou entre deux connexions)

> Cadrée en mode plan avec Yannis (27/09/2026), même forme que la 70/71 : le travail a été
> discuté puis planifié avant d'être écrit, cette fiche garde ce qui compte pour la suite.
>
> Livré : conteneur optionnel `glances_historique` (stack Glances, `parcours/docker_apps.py`),
> `core/glances.py` étendu (détection, schéma de point + « dernier » instantané, parseur du
> fichier serveur), `modules/dashboard.py` (courbe Température en plus, tuiles/arbres/courbes
> nourris par une seule source selon ce qui est détecté), fixtures `--fake`, 12 tests.

## Pourquoi

Le tableau de bord n'a jamais montré que « maintenant » : les 3 courbes (charge, réseau,
disque) et les tuiles (température, processus, S.M.A.R.T.) dépendaient d'un sondage direct de
Glances par le client, uniquement pendant que l'appli était ouverte, avec un historique local
de ~50 min. Fermer l'appli, même cinq minutes, effaçait toute trace de ce qui s'était passé sur
le serveur pendant ce temps — exactement la question de Yannis : « avoir un truc pour pouvoir
retracer les évènements entre deux connexions ».

Discuté et écarté : un **cron serveur**. Il a un plancher à la minute et doit relire/tronquer
son fichier à chaque tic sans rien garder en mémoire — pire, à cadence égale, qu'un petit
processus qui boucle.

## Ce qui a été choisi

**Un conteneur optionnel** (`glances_historique`, `python:3-alpine`, même stack que Glances,
réseau `proxy`) qui interroge Glances en HTTP interne toutes les 20 s — jamais
`/var/run/docker.sock` (même principe qu'AutoKuma, brique 65) — et écrit
`<stacks_dir>/glances/historique/historique.json`.

**Une seule source, pas deux sondages parallèles.** Proposition de Yannis en cours de
discussion : plutôt que le client accumule sa propre copie EN PLUS du conteneur, il doit relire
ce que le conteneur écrit — pour les courbes ET pour les tuiles (température, processus,
S.M.A.R.T.), pas seulement pour l'historique. Conséquence : dès que ce conteneur est détecté,
`modules/dashboard.py` **arrête complètement** de sonder Glances lui-même.

**Facultatif, assumé.** Absent, l'appli garde exactement son comportement d'avant cette brique
— sondage direct, accumulation locale (~50 min), aucune invite, aucune dégradation visible.

## Le format du fichier

Un seul fichier, deux sections — pour ne pas gonfler l'historique avec des listes qui n'ont pas
besoin d'être conservées point par point :

```json
{
  "points": [ {"horodatage": ..., "charge_pct": ..., "temperature_max": ..., ...}, ... ],
  "dernier": {"horodatage": ..., "processus": [...], "disques_smart": [...]}
}
```

`points` (scalaires horodatés : charge, réseau, disque, température) alimente les 4 courbes et
se tronque à `MAX_POINTS_SERVEUR` (~3 jours à 20 s). `dernier` (processus les plus gourmands,
état S.M.A.R.T.) est **toujours remplacé en entier**, jamais historisé — une liste de 5 noms
qui changent d'un tic à l'autre ne se prête pas à une courbe.

> **Révision du 16/11/2026 (brique 79)** : la clé `disques_smart` est abandonnée. Elle est
> toujours restée vide — le Glances posé par le parcours n'a ni le plugin `smart` ni accès
> aux disques. Le script ne l'écrit plus ; un collecteur installé avant cette date l'écrit
> encore (vide) et l'appli l'ignore.

> **Révision du 08/12/2026 (RAM, Glances 5, coût disque)** : le fichier unique réécrit
> toutes les 20 s (~4 Mo, soit ~18 Go écrits par jour) est remplacé par `historique.jsonl`
> (un point par ligne, AJOUTÉ à chaque tour, compactage à `MAX_POINTS` une fois par jour,
> choix de Yannis : ~25 Mo écrits par jour)
> et `dernier.json` (processus). Le collecteur reprend une fois les points de l'ancien
> `historique.json` puis le retire. L'appli lit une fois les 3 derniers jours (`tail`), puis seulement les
> `LIGNES_INCREMENT` dernières lignes (`core.glances.commande_lecture_historique_serveur`,
> `fusionner_points`) ; elle sait encore lire l'ancien fichier. Chaque point gagne
> `memoire_pct` et `swap_pct` (absent sans swap), d'où la courbe « Mémoire vive ». Glances 5
> (image `latest` depuis le 05/12/2026) répond sous `/api/5` : appli et collecteur ne lisent
> plus que l'API 5 (choix de Yannis, ses serveurs passent en v5), plugin par plugin (plus de
> `/all`). Débits = moyenne sur l'intervalle (compteurs `_cumul`), sans interfaces Docker/VPN ni
> partitions/volumes chiffrés (doublons). Le check de l'étape exige `swap_pct` dans
> `collecte.py` et la dernière commande recrée le seul collecteur : rejouer l'étape suffit.
> Fixture `--fake` : `fixtures/glances_historique_serveur_jsonl.txt`.

## Décisions

- **Détection par nom de conteneur, pas par image** (`core.glances.detecter_collecteur`) :
  contrairement à `nicolargo/glances`, l'image du collecteur (`python:3-alpine`) est trop
  générique pour servir de signature — n'importe quel autre conteneur pourrait la partager.
- **Le compose étendu DÉRIVE de `_COMPOSE_GLANCES`** (`_compose_glances_avec_historique`,
  insertion du nouveau service avant `networks:`) plutôt qu'une deuxième constante qui aurait
  dupliqué le service `glances` — évite toute divergence si celui-ci change plus tard.
- **Duplication assumée du calcul dans le script embarqué** (`_SCRIPT_COLLECTE`,
  `parcours/docker_apps.py`) : le conteneur n'a pas accès à `core/`, donc les mêmes formules
  (`_debit_kbps`, température max, tri des processus, heuristique S.M.A.R.T.) sont réécrites en
  stdlib pur, avec un commentaire de renvoi dans les deux fichiers — pas un oubli, un point à
  surveiller si le schéma `/api/4/all` change.
- **`point_depuis_snapshot` gagne `temperature_max`/`temperature_label`**, inconditionnellement
  (donc aussi pour l'ancien historique local, sans collecteur) : champ additif, un fichier écrit
  avant cette brique reste lisible (`dict.get(...)`). Résultat : la 4ᵉ courbe (Température)
  fonctionne dans les deux chemins, pas seulement avec le collecteur.
- **Rendu unifié via deux fonctions pures partagées** (`_appliquer_point`/`_appliquer_dernier`
  dans `dashboard.py`) : mêmes widgets remplis de la même façon, que la donnée vienne d'un
  sondage direct (`point_depuis_snapshot`/`dernier_depuis_snapshot` sur un `GlancesSnapshot`
  frais) ou du fichier serveur (`parser_fichier_historique_serveur`) — aucune duplication de
  logique de rendu entre les deux chemins.

## Points techniques à retenir

- **Lecture sans sudo.** Le dossier est créé en `sudo mkdir -p` (root, mode 755) et le fichier
  écrit par le conteneur (root, 644 par défaut) : un `cat` simple suffit côté client — pas
  d'invite sudo pour une lecture, cohérent avec `sudo_si_disponible` ailleurs dans l'appli.
- **Marqueur `--fake` posé sur l'écriture du script, pas sur le `up -d`.** La dernière commande
  de l'étape (`docker compose ... up -d`) est **textuellement identique** à celle de l'étape
  `glances` de base (même fichier compose) : aucune regex ne peut les distinguer. Le marqueur
  `glances_historique_ok` est donc posé sur l'écriture de `collecte.py` (nom de fichier unique),
  même écart documenté que `rotation_logs_ok` dans le même fichier.
- **Regex de fixture sans le `<<'EOF'`** : le heredoc de `commande_ecrire_fichier_sudo` est
  lui-même requoté par `shlex.quote` autour du `sh -c` englobant, ce qui éclate les apostrophes
  du délimiteur — seul le nom de fichier survit intact dans le texte final envoyé en SSH.
- **Écriture atomique côté serveur** (`fichier.tmp` puis `os.replace`) : un `cat` du client ne
  peut jamais tomber sur un fichier à moitié écrit.

## Mode fake

- `fixtures/docker_ps_dashboard.txt` : conteneur `glances_historique` ajouté (running,
  `python:3-alpine`).
- `fixtures/glances_historique_serveur.json` : petit jeu `points`/`dernier` avec un écart
  d'horodatage volontaire (25/09 → 27/09) pour illustrer un trou couvert.
- `core/fake_fixtures.py` : écriture du script (`cat > .../collecte.py`), lecture du fichier
  serveur (`cat .../historique.json` → la fixture ci-dessus) ; `mkdir -p`, réécriture du
  compose et `up -d` retombent sur les entrées génériques déjà en place.

## Critères d'acceptation (vérifiés le 27/09/2026)

- `pytest` : **2539 passed**, code de sortie 0 ;
- `python main.py --fake --smoke` : **code 0** ;
- `python main.py --fake` : Tableau de bord → onglet Supervision affiche les 4 courbes, la
  tuile Température, les arbres Processus/S.M.A.R.T. et le libellé de période, tous nourris par
  `fixtures/glances_historique_serveur.json` — aucun sondage direct de Glances déclenché tant
  que `glances_historique` est présent dans `docker ps`.

**Non vérifiable sur ce PC** (pas de Docker/serveur réel) : le comportement RÉEL du conteneur
`glances_historique` — boucle, écriture atomique, reprise après redémarrage, lisibilité du
fichier sans sudo. À valider sur le vrai serveur de Yannis après déploiement.

## Suites possibles

- Détecter et annoncer une coupure (écart anormal entre deux horodatages consécutifs) plutôt
  que de se contenter du libellé « du … au … ».
- Étendre `dernier` à d'autres plugins Glances (RAM, disques) si le besoin se confirme à
  l'usage — volontairement hors périmètre ici (le tableau de bord les couvre déjà par ailleurs
  via `df`/`free`, brique 06).
