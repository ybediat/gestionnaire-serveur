# Cartographie du projet

> **À qui ça s'adresse.** À quelqu'un qui découvre le dépôt et veut savoir *où toucher*
> pour modifier une fonction. Ce fichier ne remplace ni [`PLAN.md`](PLAN.md) (la vision et
> l'historique des briques), ni [`CLAUDE.md`](CLAUDE.md) (les règles à ne pas casser), ni
> [`parcours/GUIDE.md`](parcours/GUIDE.md) (comment écrire un parcours). Il donne la carte :
> « pour cette fonction, ces fichiers-là ».

---

## 1. En une minute

Application de bureau **PySide6 (Windows)** qui pilote un serveur Linux/Docker **par SSH**.
Rien n'est installé sur le serveur : l'appli tape les mêmes commandes qu'un administrateur
taperait à la main, les montre avant de les lancer, et les trace.

```
PC (appli PySide6)  ──── SSH (paramiko) ────►  Serveur Ubuntu + Docker
   config, coffre,            docker / psql / tar / df / apt …      /opt/stacks (Dockge)
   profils, clés                                                    /srv/backups
```

Deux publics dans un seul programme, et c'est la clé de lecture du dépôt :

| Intention | Où ça vit |
|---|---|
| **Exploiter** un serveur déjà en place (voir, sauvegarder, mettre à jour, dépanner) | `modules/` + `core/` |
| **Apprendre / installer** pas à pas (d'un Ubuntu vierge à un serveur complet) | `parcours/` + `core/parcours.py` + `modules/installation.py` |

### Lancer et vérifier

```bash
.venv\Scripts\python main.py --fake
```

```bash
.venv\Scripts\python main.py --fake --smoke
```

```bash
.venv\Scripts\python -m pytest
```

`--fake` remplace le SSH par `FakeSshService` (table regex → fixture) : aucun serveur requis.
`--smoke` quitte seul au bout de 3 s — **code 0 attendu**. C'est le seul dispositif qui
construit réellement les widgets Qt (pytest n'en instancie aucun, par convention) : les deux
vérifications sont complémentaires, et toutes deux doivent être vertes.

---

## 2. Les quatre couches

```
main.py                  point d'entrée (--fake / --smoke), coffre, fenêtre
│
├── core/                LOGIQUE PURE + accès serveur. Aucun Qt visuel, testable.
├── ui/                  fenêtre, navigation, briques d'interface partagées
├── modules/             UNE page = un fichier. N'y mettre que de l'interface.
└── contenu en donnée    parcours/, diagnostics.py, regles_audit.py, postgres_fiches.py…
```

**La règle structurante du projet** : ce qui se *dit* à l'utilisateur (textes, étapes, règles,
symptômes, requêtes SQL) est de la **donnée** dans un fichier séparé ; ce qui se *décide* est
une **fonction pure** dans `core/` ; ce qui s'*affiche* est un module d'interface. On peut donc
ajouter une règle d'audit, un symptôme de dépannage ou un logiciel au catalogue **sans toucher
au moteur ni à l'interface**.

---

## 3. Carte par fonction

### 3.1 Socle — connexion, exécution, traçabilité

| Fonction | Fichiers |
|---|---|
| Connexion SSH, exécution, flux, sudo, SFTP, mode fake | `core/ssh.py` (le fichier central), `core/fake_fixtures.py`, `fixtures/` |
| Confirmations, mot de passe sudo, console de flux, cartes/pastilles partagées | `ui/helpers.py` |
| Fenêtre, barre latérale, registre des pages, Accueil, Réglages, profils | `ui/main_window.py` |
| Journal technique des commandes (dock, vidé à chaque lancement) | `core/journal.py`, `dev_hook.py` |
| Historique persistant des faits marquants (par profil) | `core/evenements.py` |
| Configuration (`config.json`, jamais de secret) | `core/config.py` |
| Coffre chiffré + verrou maître | `core/vault.py`, `ui/unlock_dialog.py`, `modules/securite.py` |
| Multi-serveurs (profils) | `core/profils.py`, `ProfilsDialog` dans `ui/main_window.py` |
| Emplacement et protection (trousseau du système, DPAPI en repli) des fichiers locaux, export en clair | `core/fichiers_proteges.py` |
| Tunnel SSH (accès Postgres sans ouvrir 5432) | `core/ssh_tunnel.py` |

**Tests** : `test_ssh_*.py` (6 fichiers), `test_sudo.py`, `test_config.py`, `test_vault.py`,
`test_profils.py`, `test_fichiers_proteges.py`, `test_evenements.py`, `test_fake_ssh.py`.

### 3.2 Voir et piloter les conteneurs

| Fonction | Fichiers |
|---|---|
| Tableau de bord (conteneurs par stack, CPU/RAM, start/stop/restart, volumes orphelins) | `modules/dashboard.py` |
| Parsing des sorties Docker → dataclasses | `core/docker_api.py` |
| Logs en direct d'un conteneur | `modules/logs.py` |
| Console : commande libre, mode interactif (pty, Ctrl-C, invites) | `modules/console.py`, `core/console_history.py` |
| Éditer un fichier texte du serveur (le remplaçant de `nano`, que la console ne peut pas afficher) | `core/edition_fichier.py`, `ui/editeur_fichier.py` |
| Accès local malgré le NAT hairpinning (fichier `hosts` du PC) | `core/hosts_local.py`, `core/elevation.py`, `ui/dialogue_hosts.py` |

**Tests** : `test_docker_api.py`, `test_logs.py`, `test_console_history.py`,
`test_flux_interactif.py`, `test_hosts_local.py`, `test_edition_fichier.py`.

### 3.3 Applications hébergées

| Fonction | Fichiers |
|---|---|
| Page « App' » (composite à onglets) | `modules/apps.py` |
| Nextcloud : `occ`, maintenance, routine post-mise-à-jour | `modules/nextcloud.py` |
| Postgres : bases, activité, entretien, création de rôle/base, assistant base métier | `modules/postgres.py`, `core/postgres_admin.py`, `core/pg_accounts.py`, `postgres_fiches.py` |
| Autres moteurs (MariaDB, MongoDB, Redis, InfluxDB) | `core/maria_admin.py`, `core/mongo_admin.py`, `core/redis_admin.py`, `core/influx_admin.py` |
| « Mes services » : boutons, routines et recettes déclarés sans coder | `modules/services.py`, `core/services_perso.py`, `core/services_exemples.py` |
| Domaines déclarés dans Nginx Proxy Manager (lecture des confs) | `core/npm_domaines.py` |

**Tests** : `test_apps.py`, `test_nextcloud.py`, `test_postgres_admin.py`, `test_postgres_page.py`,
`test_pg_accounts.py`, `test_services_perso.py`, `test_services_exemples.py`, `test_npm_domaines.py`.

### 3.4 Sauvegarder et restaurer

C'est le domaine le plus gros du dépôt (~500 Ko de code) — normal, c'est le sujet où une
erreur coûte le plus cher.

| Fonction | Fichiers |
|---|---|
| Page « Sauvegardes » (composite à onglets) | `modules/sauvegardes.py` |
| Sauvegarder maintenant, historique, téléchargement | `modules/backups.py` |
| Registre des sources par application | `core/backup_sources.py` |
| Sauvegarde de la configuration (`/opt/stacks`, fichiers système, inventaire) | `core/backup_config.py` |
| Automatisation (cron généré côté serveur), rotation | `modules/planificateur.py` |
| Où vont les copies : choix de l'emplacement, disque de sauvegarde | `modules/disque.py`, `modules/emplacements_ui.py`, `core/emplacements_sauvegarde.py` |
| Mes applications : ce qui est protégé, ce qui ne l'est pas | `modules/mes_applications.py`, `core/etat_applications.py`, `couverture_sauvegarde.py` (racine, logique pure) |
| Ce qui est programmé sur le serveur (lecture seule) | `modules/fiche_programme.py`, `core/programme_serveur.py` |
| Le serveur fait foi : réglages repris de son programme | `core/reprise_programme.py` |
| Réplication vers un second serveur | `core/backup_distant.py`, `parcours/sauvegarde_distante.py` |
| **Restauration** (test isolé + restauration réelle très gardée) | `modules/restauration.py` |
| Test complet : copie de l'application démarrée avec une sauvegarde, puis supprimée | `modules/restauration_essai.py`, `core/essai_restauration.py` |

**Tests** : `test_backups.py`, `test_backups_progression.py`, `test_backup_sources.py`,
`test_backup_config.py`, `test_backup_distant.py`, `test_planificateur*.py`, `test_disque.py`,
`test_couverture_sauvegarde.py`, `test_restauration.py`, `test_sauvegardes.py`,
`test_etat_applications.py`, `test_programme_serveur.py`, `test_planning_saisie.py`,
`test_reprise_programme.py`, `test_emplacements_sauvegarde.py`.

> ⚠️ `modules/restauration.py` porte le point le plus dangereux de l'appli : le
> `docker compose down -v` du test de restauration. La garde `est_projet_test` (préfixe de
> projet dédié) est ce qui empêche de détruire des volumes de production. Ne pas y toucher
> sans lire la règle « Restauration » de `CLAUDE.md`.

### 3.5 Mettre à jour

| Fonction | Fichiers |
|---|---|
| Page à trois cadres (conteneurs / système / micrologiciels) | `modules/updates.py` |
| Images Docker : inventaire, digests, détection « MAJ dispo » | `core/updates.py` |
| Paquets Ubuntu (lecture sans sudo, 3 gestes avec sudo) | `core/apt.py` |
| Firmware (fwupd / LVFS) | `core/fwupd.py` |

**Tests** : `test_updates.py`, `test_apt.py`, `test_fwupd.py`.

### 3.6 Santé, dépannage, audit

Trois pages, trois questions différentes — c'est volontaire :

| Page | Question | Fichiers |
|---|---|---|
| **Santé** | « comment va la machine *maintenant* ? » | `modules/sante.py`, `core/fail2ban.py` |
| **Dépannage** | « ça marchait, ça ne marche plus » | `modules/depannage.py` + contenu dans `diagnostics.py` |
| **Audit** | « ça marche, qu'est-ce qui tombera plus tard ? » | `modules/audit.py` + contenu dans `regles_audit.py`, données locales `core/audit_local.py` |

Le **moteur de verdict et les parseurs sont partagés** par les deux dernières :
`core/diagnostic.py` (df, `du -sb` par service, `docker inspect`, `openssl x509`,
`ufw status`, ports…).

Deux règles d'audit lisent le disque à deux grains : `croissance_disque` dit qu'il se
remplit, `taille_des_services` dit par quoi (classement + tendance par dossier de stack,
seuils déclarés dans `audit.json` du profil). Aucune ne borne quoi que ce soit : elles
préviennent — voir `briques/71-taille-des-services.md` pour pourquoi un plafond dur a été
écarté.

Redémarrage du serveur et déverrouillage LUKS distant (dropbear-initramfs), pilotés depuis
la page Santé : `core/redemarrage.py`, `core/deverrouillage.py`, `ui/redemarrage_controleur.py`.

**Tests** : `test_sante.py`, `test_diagnostic.py` (moteur), `test_diagnostics.py` (contenu),
`test_audit.py`, `test_fail2ban.py`, `test_redemarrage.py`, `test_docker_health.py`.

### 3.7 Sécurité

| Fonction | Fichiers |
|---|---|
| Verrou maître, coffre, export en clair | `modules/securite.py`, `core/vault.py`, `core/fichiers_proteges.py` |
| Clés SSH autorisées, **par cible** (compte de session / tunnel pgtunnel / dropbear) | `core/cles_ssh.py` (toute la logique + gardes anti-verrouillage), `modules/securite.py` (interface seule) |
| Empreintes d'hôte (TOFU), y compris celle du dropbear | `core/ssh.py`, `known_hosts.json`, `known_hosts_unlock.json` |
| Mot de passe sudo : mémoire vive, semis, oubli sur refus | `ui/helpers.py`, `core/ssh.py` (`est_refus_sudo`), `ui/main_window.py` |

**Tests** : `test_cles_ssh.py`, `test_cles_cibles.py`, `test_known_hosts.py`, `test_vault.py`,
`test_sudo.py`, `test_unlock_dialog.py`.

### 3.8 Le volet pédagogique — parcours, fiches, lexique

C'est la moitié « montée en compétence » du projet, et elle est presque entièrement **en
donnée**. Lire [`parcours/GUIDE.md`](parcours/GUIDE.md) avant d'y écrire quoi que ce soit.

| Fonction | Fichiers |
|---|---|
| Moteur : étapes idempotentes, `verifier()`, jetons, sudo, enchaînement | `core/parcours.py` |
| Page qui déroule un parcours (connexion SSH dédiée, actions spéciales) | `modules/installation.py` |
| Catalogue de logiciels : rayons, recherche, fiches (parcours en présentation « catalogue ») | `core/catalogue_logiciels.py`, `ui/catalogue_logiciels.py`, `modules/catalogue_parcours.py` |
| Simulation à état des parcours | `core/parcours_fake.py` (+ `FAKE_ETAT` / `FAKE_CHECKS` dans chaque parcours) |
| Registre des parcours | `parcours/__init__.py` (`PARCOURS_IDS`) |
| Modèle commenté à copier | `parcours/demo.py` |
| Lexique cliquable (`lexique:terme`) | `parcours/lexique.py`, `core/lexique.py` |
| Fiches ouvrables à côté d'un parcours (`fiche:<id>`) | `modules/installation.py` (`FenetreFiche`) |
| Ouvrir une interface web depuis un parcours (`tunnel:<conteneur>/<port>`) | `core/parcours.py` (`bloc_ouvrir_a_distance`), `modules/installation.py` (`_ouvrir_par_tunnel`) |
| Diaporama de premier lancement | `ui/visite_guidee.py`, `assets/visite_guidee/` |

**Parcours d'installation** : `base_saine` (SSH par clé, UFW, fail2ban, MAJ auto, dropbear),
`docker_apps`, `postgresql` (dont réplication par tunnel), `vpn_wireguard`, `acces_services`,
`tor_relais`, `heberger_proches`, `arr_stack`, `bases_de_donnees`, `sauvegarde_distante`,
`catalogue` (logiciels à la carte).
**Fiches d'usage** : `usage_npm`, `usage_box`, `usage_nextcloud`, `usage_uptime_kuma`,
`usage_dockge`, `usage_compose_internet`, `reprise_sinistre`.

**Tests** : `test_parcours.py`, `test_base_saine.py`, `test_docker_apps.py`,
`test_postgresql_*.py`, `test_catalogue.py`, `test_fiches_usage.py`, `test_lexique.py`,
`test_liens_fiches.py`, `test_vpn.py`, `test_tor.py`, `test_heberger_proches.py`,
`test_installation_navigation.py`, `test_visite_guidee.py`.

### 3.9 Apparence

`common_styles.py` (palette `COLORS`, jetons `RADIUS`/`PAD_*`/`GAP`/`FONT_PT`, feuille de
style Qt globale) et `custom_widgets.py` (ToggleSwitch, SegmentedSwitch, SafeComboBox…) —
copies autonomes empruntées au projet GUSH, **non synchronisées** avec lui. Jamais de
couleur en dur : passer par `COLORS` ; jamais de valeur d'espacement en dur dans un
`get_*_style()` : passer par les jetons.

Le thème est posé en un seul appel : `common_styles.appliquer_theme_application(app)`
(depuis `main.py`) — style **Fusion** (supprime le chrome en relief de Windows, rend tout
pilotable en QSS), police d'interface trouvée dans `assets/fonts/` — « Faune Text » —
(repli Segoe UI si le dossier est vide), `QPalette` dérivée de `COLORS`, puis
`get_complete_stylesheet()`.

`ui/icones.py` — icônes SVG de la barre latérale (`assets/icons/<page_id>.svg`), recolorées
et mises en cache ; repli automatique sur l'emoji historique si un fichier manque.
`ui/helpers.carte()` porte une ombre portée douce (drapeau `OMBRES_CARTES`).

---

## 4. Où sont les données locales

Tout est **portable** : à côté de l'exécutable une fois compilé (Nuitka, `build_nuitka.bat`),
à la racine du projet en développement. Rien dans `%APPDATA%`.

| Fichier | Contenu | Protégé ? |
|---|---|---|
| `config.json` | connexion, chemins, seuils — **jamais de secret** | trousseau |
| `profils/<id>/*.json` | par serveur : `backup_sources`, `services`, `pg_accounts`, `evenements`, `audit` | trousseau |
| `vault.enc` / `vault.meta` | coffre chiffré par le mot de passe maître (secrets) | chiffré |
| `known_hosts.json`, `known_hosts_unlock.json` | empreintes d'hôte (TOFU) | trousseau |
| `cles/` | paires Ed25519 générées par la page Sécurité | fichier 0600 |
| `~/.ssh/id_gestionnaire` | paire générée par le parcours « base saine » | fichier 0600 |

Une clé rangée dans le trousseau du système (Gestionnaire d'identifiants Windows, Secret
Service sous Linux ; DPAPI en repli sous Windows) protège contre la lecture opportuniste
d'un fichier récupéré ailleurs — pas contre quelqu'un qui a déjà la session. Les vrais secrets sont dans
le coffre.

---

## 5. Ajouter quelque chose

| Je veux ajouter… | Je touche à… |
|---|---|
| **une page** | `modules/<nom>.py` exposant `get_page() -> PageDef` + son id dans `MODULE_IDS` (`ui/main_window.py`) |
| **un parcours ou une fiche** | `parcours/<id>.py` + son id dans `PARCOURS_IDS` — lire `parcours/GUIDE.md`, copier `demo.py` |
| **un logiciel au catalogue** | `parcours/catalogue.py` (son étape + sa fiche `Logiciel`, cf. `parcours/GUIDE.md`) |
| **une règle d'audit** | `regles_audit.py` (donnée) ; un parseur nouveau va dans `core/diagnostic.py` |
| **un symptôme de dépannage** | `diagnostics.py` (donnée) |
| **une requête SQL expliquée** | `postgres_fiches.py` |
| **un terme de lexique** | `parcours/lexique.py` |
| **une commande serveur, quelle qu'elle soit** | + une fixture dans `fixtures/` et son entrée regex dans `core/fake_fixtures.py` — **obligatoire**, sinon `--fake --smoke` casse |

---

## 6. Les invariants à ne pas casser

Détaillés dans [`CLAUDE.md`](CLAUDE.md) ; en voici la liste courte, parce que les enfreindre
ne se voit pas tout de suite :

1. **L'interface ne bloque jamais** : `ssh.run_async` / `ssh.stream`, jamais `run()` dans le
   thread UI, jamais de `time.sleep`.
2. **Hors boucle d'événements, un flux se joint** (`handle.attendre_fin()`). Sinon Qt tue le
   processus (0xC0000409) *après* la fin des tests : « N passed » et code de sortie non nul.
3. **Les secrets passent par l'entrée standard**, jamais en argument. Un seul fabricant du
   couple commande/stdin : `ui.helpers.preparer_sudo`.
4. **Le compte SSH n'est pas forcément root.** Toute écriture hors Docker prend `sudo` en
   tête ; une lecture automatique utilise `sudo_si_disponible` (qui n'ouvre aucun dialogue).
5. **Toute action sensible passe par `confirm_action`**, qui affiche la commande exacte.
   `docker system prune` et `rm -r` sont interdits partout.
6. **La restauration n'est jamais automatique** : un clic explicite, sur sa page, et rien d'autre.
7. **Un événement d'historique ne contient jamais de commande brute ni de sortie serveur** —
   c'est ce qui garantit qu'aucun mot de passe n'atterrit dans un fichier persistant.
8. **Une fixture qui dérive de la réalité est pire que pas de fixture** : elle fait passer au
   vert ce qui échouera sur le vrai serveur.

---

## 7. Repères de lecture

- `PLAN.md` — la vision, le tableau des 64 briques et leur statut (il fait foi).
- `briques/NN-*.md` — la spécification de chaque brique, écrite avant de la coder.
- `CLAUDE.md` — les conventions obligatoires, avec le *pourquoi* de chacune.
- `parcours/GUIDE.md` — le format complet d'un parcours, autosuffisant.

Un fichier à ignorer : `recherchefunc.py` (petit outil tkinter de développement, sans lien
avec l'appli).
