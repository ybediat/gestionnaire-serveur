# Brique 32 — Module « Audit & bonnes pratiques »

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (00). Voisin du **Dépannage** (31) mais distinct : le dépannage traite un
> serveur **en panne**, l'audit examine un serveur **qui marche** pour trouver ce qui le fera
> tomber plus tard. Partage avec lui le code couleur de la brique **24**.
>
> **Pourquoi une brique et pas des ajouts à la 06** : la page Santé est terminée et déjà dense
> (système, sauvegardes, disques, espace Docker, fail2ban, ménage, et bientôt les MAJ système de
> la brique 22). Y empiler des contrôles de configuration en ferait un fourre-tout. Santé répond
> à « comment va le serveur **maintenant** ? » ; l'audit répond à « qu'est-ce qui est **mal
> réglé** ? ». Deux questions, deux pages.

## Découpage en lots (arrêté le 25/07/2026)

Troisième brique de la phase 3, **écrite juste après la 31 et sur son socle**. Le lot F de la
brique 31 (`core/diagnostic.py` : moteur de verdict et parseurs partagés ; `ui/helpers.py` :
pastille, bandeau de verdict, bouton « copier le rapport » ; fixtures « serveur mal réglé »)
est un prérequis de fait : cette brique le **consomme**, elle ne le réécrit pas.

| Lot | Livrable |
|---|---|
| I | `regles_audit.py` : les 12 règles des quatre domaines + `tests/test_audit.py` (verdict calculé sur chaque fixture). |
| J | `modules/audit.py`, `MODULE_IDS`, synthèse, rapport, événement d'historique. |

**Deux points à trancher au début du lot I, absents de la spec :**

1. **Où vivent les données locales de la page.** `croissance_disque` mémorise l'occupation du
   précédent audit, et la liste des domaines de `certificats` est saisie dans la page : ce sont
   des données **par profil**. Elles passent par `core/fichiers_proteges.ecrire_json` et le
   dossier du profil actif (`config.chemin_donnees_profil()`), exactement comme
   `core/evenements.py` — jamais un `open()` direct.
2. **Comment lire le travail des autres briques.** `sauvegardes_recentes`, `restauration_testee`
   et `images_a_jour` s'appuient sur les briques 17, 20 et 05. Les lire **par les modules
   `core/`** (`core/backup_sources.py`, `core/updates.py`) et non par `modules/*`, pour ne pas
   coupler deux pages. Seule inconnue restante du chantier : localiser où est stockée la date du
   dernier test de restauration (brique 20).

**Ordre de la page** : `order=66` (numérotation de la phase arrêtée dans
`briques/21-postgres.md` : postgres 62, depannage 64, audit 66).

**Écriture distante sûre** : la correction de `daemon.json` réutilise le motif déjà écrit dans
`core/fail2ban.py` — sauvegarde `.bak`, temporaire `.tmp`, `mv` atomique, validation, rollback
si invalide. Ne pas en inventer un autre.

## Principe : des règles, un verdict, une explication, un geste

Chaque **règle** vérifie un réglage, rend un verdict (`conforme` / `à améliorer` / `problème` /
`non applicable`), explique **pourquoi ça compte** et propose un geste correctif quand il en
existe un sûr. La page affiche un score global honnête (« 9 règles conformes, 3 à améliorer »)
sans gamification ni badge : ce n'est pas un jeu, et un serveur à « 100 % » n'existe pas.

Toutes les vérifications sont en **lecture seule** ; toute correction passe par
`confirm_action`. Un audit complet doit pouvoir se lancer sans réfléchir.

## Les règles à écrire (`regles_audit.py`, contenu en donnée)

### Résistance aux redémarrages — *le point qui provoque les pannes du samedi soir*

| id | Règle |
|---|---|
| `restart_policy` | **Chaque conteneur a une politique de redémarrage.** `docker inspect --format '{{.Name}} {{.HostConfig.RestartPolicy.Name}}' $(docker ps -aq)` : un conteneur en `no` ne reviendra **pas** après une coupure de courant ou un redémarrage du démon — et personne ne le découvre avant la panne. Explication : la différence entre `no`, `always` et `unless-stopped`, et pourquoi `unless-stopped` est le bon défaut (il respecte un arrêt volontaire). Geste : aucun automatique — la correction se fait dans le `compose.yaml` (Dockge), l'appli affiche **la ligne exacte à ajouter**. Modifier un compose à la place de l'utilisateur serait une écriture silencieuse dans un fichier qu'il maintient. |
| `docker_enabled` | **Le démon Docker démarre-t-il au boot ?** (`systemctl is-enabled docker`). Une évidence… qui manque sur les serveurs installés à la main. Geste : `sudo systemctl enable docker`. |
| `stacks_au_boot` | Les stacks présentes dans `__STACKS_DIR__` sont-elles **toutes** lancées ? Compare les dossiers de compose aux projets actifs (`docker compose ls`). Une stack arrêtée depuis un redémarrage passe inaperçue pendant des mois. |

### Hygiène du disque — *la cause n°1 de disque plein sur un serveur domestique*

| id | Règle |
|---|---|
| `log_rotation` | **Rotation des logs Docker.** Sans `log-opts` dans `/etc/docker/daemon.json`, un conteneur bavard écrit un `-json.log` qui grossit **sans limite** : quelques mois suffisent à remplir un disque. Vérification : lecture de `daemon.json` + taille réelle des fichiers de log (`du`). Explication : trois lignes de configuration règlent le problème définitivement. Geste **sensible** : écrire/compléter `daemon.json` (`max-size: 10m`, `max-file: 3`) — avec l'avertissement que **cela ne s'applique qu'aux conteneurs recréés ensuite**, et que redémarrer le démon coupe les conteneurs sans politique de redémarrage adéquate (lien vers `restart_policy` : l'ordre des deux corrections n'est pas indifférent). |
| `logs_volumineux` | Liste les fichiers de log de conteneurs de plus de 100 Mo. Geste : `truncate -s 0` sur un fichier précis (pas de `rm` : le fichier doit rester, Docker écrit dedans). |
| `croissance_disque` | Compare l'occupation du disque à la valeur du **précédent audit** (mémorisée localement, comme l'historique de la 24) et affiche la tendance : « +4 Go depuis le 12/07 ». Une tendance vaut mieux qu'un pourcentage instantané pour anticiper. |
| `journal_systemd` | Taille du journal systemd (`journalctl --disk-usage`) et présence d'un `SystemMaxUse` dans `journald.conf`. Même piège que les logs Docker, en moins connu. |

### Certificats et exposition

| id | Règle |
|---|---|
| `certificats` | **Expiration des certificats TLS.** NPM renouvelle seul — mais si le renouvellement échoue (port 80 refermé, DNS changé), on l'apprend par un navigateur qui hurle. Pour chaque domaine déclaré : `echo | openssl s_client -connect <d>:443 -servername <d> | openssl x509 -noout -enddate`. Verdict : `problème` à moins de 7 jours, `à améliorer` à moins de 21. Les domaines sont déclarés dans la page (liste locale, données du profil, protégée brique 18) ; **aucune découverte automatique** (pas d'API NPM : hors périmètre, cf. PLAN). |
| `ports_exposes` | Croise les ports publiés par Docker (`docker ps --format`) avec les règles UFW : signale un port **ouvert dans UFW sans conteneur derrière** (règle oubliée) et un port publié sur `0.0.0.0` alors qu'il pourrait l'être sur `127.0.0.1` quand un reverse proxy est en place. Explication reliée à la fiche NPM (brique 25). |
| `ssh_durci` | Relit les points clés de `sshd_config` (`PermitRootLogin`, `PasswordAuthentication`, `Port`) — **lecture seule, aucun geste** : modifier sshd depuis l'appli est le meilleur moyen de perdre l'accès. Renvoie vers le parcours 13, qui le fait dans le bon ordre avec ses gardes. |

### Sauvegardes et mises à jour

| id | Règle |
|---|---|
| `sauvegardes_recentes` | Chaque source (brique 17) est-elle à jour (même règle que le bandeau : `core/fraicheur_sauvegarde.py`) ? Complète le chip global de Santé par le **détail par source** : c'est toujours *une* source qui est oubliée, pas toutes. |
| `restauration_testee` | Date du dernier test de restauration (brique 20). Au-delà de 6 mois : « à améliorer ». La règle qui rappelle qu'une sauvegarde jamais testée n'est qu'une intention. |
| `images_a_jour` | Nombre d'images avec une mise à jour disponible (réutilise la détection de la brique 05, sans la refaire). |

## `modules/audit.py` — la page

`PageDef("audit", "Audit", ordre après `depannage`)`, ajouté à `MODULE_IDS`.

- Liste des règles groupées par domaine, chacune : pastille, libellé, verdict, détail repliable
  (ce qu'on a vérifié, la commande, la sortie, **pourquoi ça compte**, le geste s'il existe).
- Bouton **« Lancer l'audit »** (toutes les règles, en `run_async`, sans bloquer) et audit d'un
  seul domaine.
- Synthèse en tête, code couleur de la brique 24. **Pas de note sur 100** : chaque règle
  compte pour ce qu'elle est, et pondérer serait arbitraire.
- Un audit complet écrit **un** événement dans l'historique (24), avec le décompte.
- « Copier le rapport », comme le Dépannage (31) — et le même avertissement de relecture avant
  publication.

## Fixtures — pour `pytest` d'abord, pour la démo ensuite

**Cadrage du 24/07/2026** (voir `CLAUDE.md`, §Mode fake) : comme pour la 31, ces sorties valent
surtout comme **données de test**. Elles sont écrites une fois et consommées par `pytest` pour
vérifier le calcul de chaque verdict — c'est là qu'est la valeur durable, pas dans une démo.

Jeu « serveur mal réglé » : deux conteneurs en `restart: no`, pas de `log-opts` dans
`daemon.json`, un `-json.log` de 2,4 Go, un certificat à 5 jours, un port UFW ouvert sans
conteneur. Fixtures : `docker_inspect_restart.txt`, `daemon_json.txt`, `du_docker_logs.txt`,
`openssl_enddate.txt` (**partagée avec la 31** — l'écrire une seule fois),
`systemctl_is_enabled.txt`, `journalctl_disk_usage.txt`, `compose_ls.txt`. Toutes branchées dans
`FakeSshService` pour que `--fake --smoke` passe et qu'aucune règle n'explose au parsing.

## Tests — `tests/test_audit.py` (sans Qt)

- Toutes les commandes de vérification sont en **lecture seule** (même liste noire que la 31) ;
  les gestes sont tous `sensible`.
- Chaque règle a un id unique, une explication > 200 caractères contenant le **pourquoi**, et un
  verdict calculable pour chaque sortie de fixture. **Chaque fixture du jeu « serveur mal
  réglé » est lue par au moins un test** et produit le verdict attendu : c'est ce qui justifie
  de les écrire.
- Parsing : `RestartPolicy` (`no`/`always`/`unless-stopped`/`on-failure`), `daemon.json` absent /
  vide / sans `log-opts` / correct, date d'expiration OpenSSL (formats et fuseau — le calcul du
  nombre de jours restants est le point à tester sérieusement, avec un certificat déjà expiré),
  `journalctl --disk-usage`.
- `certificats` sans domaine déclaré → `non applicable`, jamais une erreur.
- Aucun geste ne modifie `sshd_config` ni un `compose.yaml`.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- En `--fake` : l'audit remonte les conteneurs sans politique de redémarrage, l'absence de
  rotation des logs, le fichier de 2,4 Go et le certificat à 5 jours ; la synthèse est juste.
- La correction de `daemon.json` affiche son avertissement sur l'ordre des opérations.
- La règle `restart_policy` **affiche** la ligne à ajouter au compose sans modifier de fichier.
- Aucune règle ne modifie le serveur pendant l'audit.

## Hors périmètre

- Audit de sécurité approfondi (CIS Benchmark, Lynis, scan de vulnérabilités des images).
- Correction automatique en lot (« tout réparer ») : chaque geste se décide un par un.
- Modification des `compose.yaml` par l'appli (Dockge est là pour ça).
- Découverte automatique des domaines via l'API NPM (hors périmètre du projet).
- Notifications et audit planifié.
