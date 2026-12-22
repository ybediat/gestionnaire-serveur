# Brique 11 — Console

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> S'appuie sur le socle (00) et le coffre (08). Demandé par l'utilisateur : un mode console
> pour lancer n'importe quelle commande sans ouvrir de session SSH à côté du programme, avec
> un historique des 100 dernières commandes chiffré via l'infra du coffre.
>
> Brique déjà réalisée avant rédaction de cette fiche — document a posteriori, à titre de
> mémoire du projet (voir CLAUDE.md, « une brique = un fichier »).

## Objectif

Une page « Console » : champ de saisie + exécution de n'importe quelle commande sur le
serveur (zéro restriction, zéro confirmation — décision explicite de l'utilisateur), sortie
affichée dans une `StreamConsole`, historique chiffré rappelable aux flèches ↑/↓.

## Livré

1. **`core/console_history.py`** (pur, testable) — `ConsoleHistory(vault)` :
   - `add(commande, code=None)`, `set_last_code(code)`, `commands()`, `items()`, `reload()`,
     `clear()`, `is_persistent()`.
   - Persiste via `vault.set_secret("console_history", json)` — même mécanisme que les autres
     secrets, aucune crypto nouvelle. Plafond glissant à 100 entrées.
   - Repli mémoire-seule (session courante, non écrit sur disque) si le coffre est absent ou
     verrouillé — cas normal en `--fake` ou sans mot de passe maître configuré.
2. **`modules/console.py`** — `get_page()` → `PageDef("console", "Console", 25, …)` :
   - Exécution via `ssh.run_async` (une commande → un résultat, jamais de blocage UI).
   - Portillon : si `vault.is_enabled()`, redemande le mot de passe maître une fois par
     session avant d'autoriser l'accès (3 essais, comme le verrou de `main.py`). Sans mot de
     passe maître configuré : accès direct.
   - `sudo` détecté par regex → mot de passe demandé puis injecté par l'entrée standard
     (`sudo -S -p ''`, paramètre `input_data` de `SshService.run`) : jamais en argument, donc
     absent du journal et de `ps`.
   - Rappel d'historique aux flèches ↑/↓ (`_CommandEdit`).
3. **`ui/main_window.py`** : ajout de `"console"` à `MODULE_IDS` + icône ⌨️. `main.py` non
   modifié (découverte automatique par le registre des pages).
4. **Fixture** : `fixtures/whoami.txt` + entrée dans `core/fake_fixtures.py` (démo d'une
   commande arbitraire en `--fake`).

## Tests

`tests/test_console_history.py` : persistance/relecture, ordre ancien→récent, plafond à 100,
code retour différé, entrées vides ignorées, repli mémoire sans coffre ou coffre verrouillé,
rechargement après déverrouillage tardif, effacement, JSON corrompu.

## Critères d'acceptation

- `pytest` vert (210 tests, dont les 14 de cette brique) ; `python main.py --fake --smoke` →
  code 0.
- Manuel (`--fake`) : page Console visible, `whoami` / `docker ps` / `uptime` renvoient une
  sortie, ↑/↓ rappellent les commandes tapées.
- Commit « Brique 11 : console ».

## Hors périmètre

Confirmation ou blocage de commandes sensibles (refusé explicitement par l'utilisateur) ;
mode flux/interactif (`ssh.stream`) pour les commandes qui redemandent une saisie en cours de
route ; historique partagé entre plusieurs postes.
