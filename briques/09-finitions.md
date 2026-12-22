# Brique 09 — Réglages complets, packaging et finitions

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dernière brique : elle suppose toutes les autres présentes (00 à 08). Elle transforme le
> prototype en application finie qu'on lance d'un double-clic.

## À livrer

1. **Réglages complets** : étendre le dialogue du socle avec TOUTES les clés de config
   restantes (`nextcloud_db`, `nextcloud_backup_paths`, `backup_warn_days`, `refresh_seconds`),
   organisées en sections (Connexion / Chemins serveur / Conteneurs / Comportement), avec
   validation (port entier, chemins absolus commençant par `/`). « Tester la connexion »
   enrichi : affiche `uname -a` + `docker --version` + vérifie l'existence de `stacks_dir` et
   `backup_dir` (croix/coche par élément).
2. **Premier lancement** : si `config.host` est vide → message d'accueil et ouverture
   automatique des Réglages.
3. **Ergonomie** :
   - Icônes texte/émoji sur les boutons de la barre latérale.
   - `F5` : rafraîchit la page courante (contrat : appeler `widget.refresh()` si la page
     expose cette méthode). `Ctrl+J` : affiche/masque le journal.
   - Fenêtre : taille/position mémorisées (QSettings), titre « Gestionnaire Serveur — <host> ».
   - Dialogue « À propos » : versions appli/PySide6/Python, rappel du dépôt de briques.
4. **Packaging PyInstaller** :
   - `build.ps1` : nettoie `build/ dist/`, lance PyInstaller (mode onefile, `--noconsole`,
     nom `GestionnaireServeur`, icône `icon.ico` si présente, `--add-data fixtures` pour que
     `--fake` marche aussi en exe de démo).
   - Vérifier que l'exe produit se lance (`dist\GestionnaireServeur.exe --fake --smoke`,
     code 0). Attention aux chemins : réutiliser le motif `resource_path` de
     `common_styles.set_window_icon` pour les fixtures ; `config.json`/`services.json`/coffre
     à côté de l'exe (pas dans le bundle temporaire).
5. **`README.md`** utilisateur (en français) : présentation, capture des prérequis serveur
   (accès SSH root restreint par IP, `mkdir -p /srv/backups`, chemin des stacks Dockge),
   conseil clé SSH plutôt que mot de passe, premier lancement, build de l'exe, mode `--fake`.
6. **Passe de cohérence** : styles GUSH partout (aucune couleur en dur hors `COLORS`),
   confirmations sur toutes les actions serveur, chips accueil OK, aucun blocage UI constaté
   en navigant pendant une commande longue (test manuel : lancer la routine Nextcloud en fake
   puis changer de page).

## Tests

Compléter les manques signalés par `pytest -q` ; pas de nouveaux modules de test obligatoires,
mais tout doit rester vert. Le smoke test doit passer aussi via l'exe packagé.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0 ;
  `dist\GestionnaireServeur.exe --fake --smoke` → code 0.
- `--fake` manuel : premier lancement (config.json supprimé) → Réglages s'ouvrent seuls ;
  F5 rafraîchit ; README à jour et exact.
- Commit « Brique 09 : finitions et packaging ».

## Hors périmètre

Auto-updater de l'appli, installeur MSI, signature de code, traductions.
