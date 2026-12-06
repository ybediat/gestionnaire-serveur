# Brique 07 — Mes services (services personnalisés)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> S'appuie sur le socle (00) et `core/docker_api` (01) ; la brique 04 est utile avant (les
> sauvegardes déclarées ici apparaissent dans son historique) mais pas bloquante.
> Besoin utilisateur : quand un nouveau service est installé via Dockge, pouvoir le gérer
> **sans reprogrammer l'appli** — les pages génériques (tableau de bord, logs, mises à jour)
> le couvrent déjà ; cette brique rend déclaratif tout le reste : boutons de commandes,
> routines, recette de sauvegarde.

## Amendement du 27/07/2026 — compte non-root

Une commande déclarée peut légitimement commencer par `sudo` (geste système d'un service
maison). Boutons, étapes de routine et commande de sauvegarde passent donc par
`ui.helpers.preparer_sudo` (le flux s'ouvre alors **sans pty**, via `stream(input_data=…)`) ;
une routine appelle `amorcer_sudo` une fois avant sa première étape. Sans cela, la commande
restait bloquée sur une invite de mot de passe que personne ne pouvait remplir.

## Objectif

Une page « Mes services » où l'on déclare depuis l'interface : un service (nom + conteneur),
ses boutons de commandes, ses routines, et éventuellement sa recette de sauvegarde. Le tout
stocké dans `services.json` (à côté de `config.json`, gitignoré, copiable à la main).

## À livrer

1. **`core/services_perso.py`** — modèle + validation, pur et testable :
   ```python
   @dataclass
   class BoutonDef:   libelle: str; commande: str; danger: bool = False
   @dataclass
   class RoutineDef:  libelle: str; etapes: list[str]; etape_finale: str = ""  # toujours exécutée
   @dataclass
   class SauvegardeDef: commande: str; extension: str = ".tar.gz"   # commande contient {fichier}
   @dataclass
   class ServiceDef:  id: str; nom: str; conteneur: str
                      boutons: list[BoutonDef]; routines: list[RoutineDef]
                      sauvegarde: SauvegardeDef | None

   def charger(path) -> list[ServiceDef] ; def enregistrer(path, services)
   def valider(services) -> list[str]          # liste de messages d'erreur en français, vide si OK
   def render_command(template, contexte) -> str   # remplace les variables, lève si inconnue
   def chemin_sauvegarde(config, service, extension) -> str
       # → <backup_dir>/<id>/<id>_<AAAAMMJJ-HHMMSS><extension>
   ```
   - **Variables** disponibles dans les commandes : `{conteneur}`, `{backup_dir}`, `{date}`
     (AAAAMMJJ-HHMMSS) ; `{fichier}` uniquement dans `sauvegarde.commande` (obligatoire là).
   - **Validation** : id slug unique (`[a-z0-9-]+`), libellés/commandes non vides, variables
     inconnues refusées, et refus des motifs interdits de l'appli (`docker system prune`,
     `docker volume prune`, `rm -r`, `mkfs`, `dd if=`) avec message explicite.
2. **`modules/services.py`** — `get_page()` → PageDef("services", "Mes services", 55, …) :
   - Gauche : liste des services déclarés. Droite : panneau du service sélectionné —
     conteneur cible avec pastille d'état (via `docker ps` + `parse_docker_ps`), grille de
     boutons (style `danger` si marqué), routines, bouton « Sauvegarder maintenant » si
     recette définie. En bas : `StreamConsole` partagée.
   - **Exécution** : chaque bouton → `confirm_action` montrant la commande rendue (variante
     danger selon le drapeau) → `ssh.stream` vers la console. Routine : étapes en séquence,
     arrêt au premier échec, `etape_finale` TOUJOURS exécutée (même mécanique que la routine
     Nextcloud de la brique 03) + résumé ✔/✖.
   - **Sauvegarde** : `mkdir -p` du sous-dossier, commande rendue avec `{fichier}`, progression
     par `stat -c %s` toutes les 2 s, vérification finale exit 0 ET taille > 0 (sinon proposer
     la suppression du fichier raté). Réimplémentation locale légère — pas d'import depuis
     `modules.backups`. Le fichier atterrit dans `<backup_dir>/<id>/` → il apparaît de lui-même
     dans l'historique et les chips d'ancienneté de la brique 04.
   - **Éditeur** (Ajouter / Modifier / Supprimer) : dialogue avec nom, conteneur
     (`SafeComboBox` éditable alimentée par `docker ps -a`), tableau des boutons (libellé,
     commande, case danger), routines (libellé + une commande par ligne + champ « étape
     finale »), recette de sauvegarde (commande + extension). À l'enregistrement : `valider()`
     et affichage des erreurs ; rappel visible : « ces commandes s'exécutent en root sur le
     serveur ». Suppression d'un service → confirmation danger.
3. **Mode `--fake`** : livrer `services.example.json` (service de démonstration sur le
   conteneur `glance` : un bouton `echo bonjour depuis {conteneur}`, une routine de 2 échos
   avec étape finale, une recette `docker exec {conteneur} tar cf - /app | gzip > {fichier}`).
   En `--fake`, si `services.json` est absent, charger l'exemple. Ajouter les fixtures :
   regex `echo .*` → écho du texte, exit 0 (les regex tar/stat/mkdir existent déjà via 04 —
   sinon les ajouter ici).

## Tests

`tests/test_services_perso.py` : round-trip charger/enregistrer, `valider` (id dupliqué,
variable inconnue, commande interdite → messages), `render_command`, `chemin_sauvegarde`,
logique de routine « étape finale toujours exécutée » (fonction pure, échec au milieu).

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel : le service d'exemple s'affiche avec l'état du conteneur ; son bouton
  s'exécute (confirmation → sortie en console → journal) ; la routine déroule ses étapes ;
  l'éditeur refuse une commande contenant `docker system prune` avec un message clair ;
  un service créé est bien persisté dans `services.json` et survit au redémarrage.
- Commit « Brique 07 : services personnalisés ».

## Hors périmètre

Une page de barre latérale par service (tout vit dans « Mes services »), variables secrètes
dans les commandes, planification, import/export autre que le fichier JSON lui-même.
