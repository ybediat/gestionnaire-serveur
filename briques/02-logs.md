# Brique 02 — Visionneuse de logs

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> S'appuie sur le socle (00 : `SshService.stream`, `StreamConsole`) et sur la brique 01
> (`core/docker_api.parse_docker_ps` pour lister les conteneurs).

## Objectif

Suivre les logs d'un conteneur en direct sans ouvrir de session SSH, depuis une page dédiée
accessible aussi d'un clic depuis le tableau de bord.

## À livrer

**`modules/logs.py`** — `get_page()` → PageDef("logs", "Logs", 20, …).

- Barre du haut : `SafeComboBox` des conteneurs (remplie via
  `docker ps -a --no-trunc --format '{{json .}}'` + `parse_docker_ps`, rafraîchie à l'ouverture
  de la page), choix du tail (200 / 1000 / 5000), case « Horodatage » (ajoute `--timestamps`),
  boutons Suivre / Stop.
- Corps : `StreamConsole` (helper du socle). Le bouton Stop de la console et le bouton Stop de
  la barre font la même chose (`StreamHandle.stop()`).
- Commande : `docker logs --tail <n> [--timestamps] -f <nom>`. Les lignes reçues sont
  nettoyées des séquences ANSI (regex `\x1b\[[0-9;]*[A-Za-z]`) avant affichage.
- Changement de conteneur ou relance → stopper le stream précédent proprement (jamais deux
  streams actifs). Quitter la page ne stoppe pas le suivi (on peut laisser tourner), mais
  fermer l'appli si.
- **Contrat `set_params`** (appelé par `services.open_page("logs", container=...)` depuis le
  tableau de bord) : sélectionne le conteneur et démarre le suivi immédiatement.
- Fin de stream (conteneur arrêté, connexion perdue) → ligne d'état dans la console
  (« — flux terminé (code N) — ») + `set_running(False)`.

## Fixtures à ajouter

- `docker_logs.txt` : ~50 lignes réalistes (mix accès web Nextcloud, php warnings, une ligne
  avec séquences ANSI pour vérifier le nettoyage).
- Regex : `docker logs .*` → fichier, exit 0. Le FakeSshService du socle égrène déjà les lignes
  et maintient le flux ouvert si ` -f` est présent — vérifier que c'est bien le cas ici.

## Tests

`tests/test_logs.py` : construction de la commande (tail/timestamps/nom quotés), nettoyage ANSI.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel : choisir un conteneur → Suivre → les lignes défilent progressivement,
  Stop fonctionne, relancer fonctionne ; depuis le tableau de bord, « Voir les logs » arrive
  sur la page préremplie et déjà en train de suivre.
- Commit « Brique 02 : visionneuse de logs ».

## Hors périmètre

Recherche/filtrage dans les logs, export de fichiers de logs, logs de plusieurs conteneurs
en parallèle.
