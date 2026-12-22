# Gestionnaire Serveur — instructions pour Claude

Appli de bureau **PySide6** (Windows) qui pilote un serveur Docker distant **via SSH** :
tableau de bord des conteneurs, commandes `occ` Nextcloud, sauvegardes Postgres/Nextcloud,
mises à jour des stacks Dockge. `PLAN.md` donne la vision d'ensemble.

**Langue : tout en français** — interface, commentaires, réponses à l'utilisateur.
**Git : ne jamais commiter** — c'est Yannis qui fait les commits.

## Cadre de travail

- La construction par briques est **terminée**. `briques/NN-nom.md` reste la référence des
  contrats et critères d'acceptation : la lire avant de modifier un module. Rester dans le
  périmètre demandé. `PLAN.md` est un historique : ne le toucher que si une évolution rend
  faux ce qu'il affirme.
- **Parcours d'installation / fiche d'usage** (`parcours/<id>.py`) : lire `parcours/GUIDE.md`
  (format complet) ; modèle exécutable `parcours/demo.py`.
- **Règles détaillées : `docs/regles-detaillees.md`.** Les règles ci-dessous n'en sont que le
  résumé ; lire la section concernée **avant de toucher** aux flux SSH, à sudo/secrets, à
  l'historique, aux commandes destructrices, aux disques, à la restauration ou au mode fake.
- Ce PC n'a **ni Docker ni accès au serveur** : développer avec `--fake` (SSH factice +
  fixtures). Ne jamais se connecter au vrai serveur.
- Python : venv `.venv/` (si `pip install PySide6` échoue, utiliser un Python 3.12/3.13).

```powershell
.venv\Scripts\python main.py --fake          # lancer l'appli en simulation
.venv\Scripts\python main.py --fake --smoke  # test fumée : quitte seul après 3 s, code 0 attendu
.venv\Scripts\python -m pytest               # tests unitaires
```

## Arborescence

```
main.py            # point d'entrée (--fake, --smoke)
core/              # logique sans Qt widgets : ssh.py (SshService + FakeSshService), config.py
                   # (JAMAIS de secret), docker_api.py, journal.py, evenements.py, apt.py,
                   # montages.py, postgres_admin.py, diagnostic.py, cles_ssh.py, vault.py, profils.py…
ui/                # main_window.py (fenêtre, pages, Réglages), helpers.py (confirm_action,
                   # preparer_sudo, carte/texte_carte/BlocFiche…), icones.py,
                   # reglages_application.py
modules/           # une page par module ; composites à onglets : apps.py, sauvegardes.py,
                   # stockage.py (Disques, Docker, FTP / SFTP)
                   # (applications_v1.py, stockage_disques.py : voir leurs docstrings)
parcours/          # parcours d'installation, en donnée (cf. GUIDE.md)
postgres_fiches.py, diagnostics.py, regles_audit.py   # contenu pédagogique / règles
fixtures/          # sorties de commandes factices pour --fake
assets/            # icons/, fonts/ (Faune Text ; repli Segoe UI), visite_guidee/
tests/
common_styles.py   # COLORS + jetons (RADIUS, PAD_*, GAP, FONT_PT), thème Qt ; copie autonome de GUSH Master-30000
custom_widgets.py  # widgets réutilisables (ToggleSwitch, SegmentedSwitch, SafeComboBox…)
```

## Conventions obligatoires

**Threads / SSH.** L'interface ne bloque JAMAIS sur le réseau : `ssh.run_async(cmd, on_done)`
ou `ssh.stream(cmd)`. `ssh.run()` (bloquant) seulement dans les workers. Pas de `time.sleep`
dans le thread UI.

**Joindre les flux hors boucle Qt.** Dans l'UI, `handle.stop()`. Partout ailleurs (tests,
sortie du programme) : `handle.attendre_fin()` / `ssh.attendre_fin_des_flux()`, dans un
`finally`. Sinon plantage 0xC0000409 *après* « N passed ». Ne jamais forcer un code de sortie :
chercher le thread.

**Journal.** Toute commande serveur est tracée par `core/journal.py`, automatiquement dans
SshService — ne pas le contourner.

**Secrets.** Un mot de passe (sudo, LUKS) ne passe JAMAIS en argument : stdin via
`run(input_data=…)` / `stream(input_data=…)`. Un seul fabricant du couple commande/stdin :
`ui.helpers.preparer_sudo`. Aucun secret dans `config.json`, ni dans l'historique.

**Root et sudo.** Le compte SSH n'est pas forcément root.
- Écriture hors Docker (`/etc`, systemd, ufw…) ou périphérique bloc (`mkfs`, `mount`,
  `cryptsetup`) : `sudo` en tête. Script multi-lignes : `sudo sh -c '<script>'`.
- `sudo -S` occupe stdin : pas de here-document, programmes embarqués en argument.
- Une lecture automatique ne demande jamais rien : `sudo_si_disponible`. Le mot de passe se
  demande sur un geste explicite ; une série de gestes appelle `amorcer_sudo` d'abord.
- Mot de passe sudo en mémoire vive uniquement (`oublier_mot_de_passe_sudo` depuis
  `main_window` seulement) ; refusé → oublié automatiquement. Ne pas toucher à la logique
  « SSH = sudo » sans lire sa section.

**Modes de `stream`.** Pty simple (défaut) ; `input_data` sans pty ; `interactif=True` avec
pty. Les deux derniers s'excluent. Ne pas les fusionner.

**Historique.** `services.evenement(source, titre, niveau, detail)`, niveaux `info` /
`reussite` / `probleme`, accès par `getattr`. **Jamais de commande brute ni de sortie
serveur** dans un événement : un libellé rédigé seulement.

**Actions sensibles.** Tout ce qui modifie le serveur passe par `ui.helpers.confirm_action`
(commande exacte affichée). **Interdits** : `docker system prune`, `rm -r`. Exception :
`docker volume prune` seul, côté appli seulement — jamais dans les boutons personnalisés ni
les parcours. Les exceptions suivantes sont **étroitement bornées**, détail obligatoire dans
`docs/regles-detaillees.md` :
- `rm -rf` : seulement dans le dossier d'une stack, jamais si un conteneur en marche le monte,
  gardes rejouées côté serveur ;
- `mkfs` / `wipefs -a` / `luksFormat` : page Sauvegardes → Destination et onglet Disques de la
  page Stockage seulement ; jamais le disque système, jamais un disque monté, ouvert ou encore
  déclaré au démarrage, garde rejouée côté serveur ; jamais `-F` ni `dd` ; `/etc/fstab` et
  `/etc/crypttab` uniquement par l'éditeur (une ligne n'est jamais supprimée, seulement
  commentée) ;
- fichier-clé LUKS : seulement sur un système lui-même chiffré ;
- **restauration** : jamais automatique, uniquement depuis la page Restauration (intégrité,
  sauvegarde de sécurité, double confirmation, saisie), puis rappeler à l'utilisateur de
  vérifier lui-même le service. Directement depuis le coffre (`core/coffre_sur_place.py`) : la
  sauvegarde de sécurité est un envoi au coffre, et `restic restore --delete` n'est admis que
  là, borné aux dossiers de l'application. `docker compose down -v` : projet temporaire de test seulement.

**Styles.** Thème posé par `common_styles.appliquer_theme_application(app)`. Couleurs via
`COLORS`, espacements via les jetons — **jamais de valeur en dur** dans un `get_*_style()`.
Regarder `custom_widgets.py` avant de créer un widget. Icônes : `ui/icones.icone(...)`.
Dates JJ/MM/AAAA, fuseau Europe/Paris.

**Parentage.** Tout widget qui n'est pas une fenêtre voulue (fenêtre principale, dialogue) a un
parent — via `addWidget`/layout ou `parent=` — **avant** d'être rendu visible. Un widget sans
parent qu'on affiche (`show()`, `setVisible(True)`) devient une fenêtre indépendante qui clignote.
Ajouter au layout d'abord, régler la visibilité ensuite.

**Registre des pages.** Chaque module expose `get_page() -> PageDef(page_id, title, order,
factory)` ; `main_window` importe `MODULE_IDS` et ignore les modules absents.

**Mode fake.** Il sert à faire tourner l'appli automatiquement (seul moyen de construire les
widgets avec de vraies données). **Toute nouvelle commande serveur a une réponse factice** :
fichier dans `fixtures/` + entrée dans la table de `FakeSshService`. Une fixture inventée qui
dérive de la réalité est pire que pas de fixture : la préférer courte et sûre.

**Tests.** pytest sur la logique sans Qt, pas de tests de widgets. Avant de conclure :
`pytest` vert **et** `main.py --fake --smoke` code 0 — « vert » = code de sortie 0, pas
seulement « N passed ».
