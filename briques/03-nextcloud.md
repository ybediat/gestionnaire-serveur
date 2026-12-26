# Brique 03 — Panneau Nextcloud

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> S'appuie sur le socle (00). C'est LA brique qui a motivé le projet : après une mise à jour
> Nextcloud, il faut aujourd'hui se connecter en SSH pour passer en maintenance et lancer
> `occ db:add-missing-indices` — on veut ça en un clic.

## Objectif

Piloter Nextcloud via ses commandes `occ` exécutées dans le conteneur : statut, mode
maintenance, routine post-mise à jour, commandes courantes, champ libre.

## À livrer

**`modules/nextcloud.py`** — `get_page()` → PageDef("nextcloud", "Nextcloud", 30, …).

1. **Helper de commande** (contrat FERME — la brique 04 l'importe pour le mode maintenance
   pendant les sauvegardes) :
   ```python
   def build_occ_cmd(config, args: list[str]) -> str
       # → docker exec -u www-data <nextcloud_container> php occ <args…>
       # nom du conteneur depuis config, arguments quotés (shlex.quote)
   ```
2. **Carte Statut** (rafraîchie à l'ouverture de la page et après chaque action) :
   - `occ status --output=json` en `run_async` ; parser en cherchant le premier `{` (occ peut
     afficher des avertissements avant le JSON).
   - Affiche : version Nextcloud, installé oui/non, **mode maintenance** via un `ToggleSwitch`
     (custom_widgets). Basculer le toggle → confirmation → `occ maintenance:mode --on|--off`.
3. **Routine post-mise à jour** (bouton principal, style `primary`) — enchaîne dans une
   `StreamConsole` :
   1. `occ maintenance:mode --on`
   2. `occ db:add-missing-indices`
   3. `occ maintenance:mode --off`
   Chaque étape affiche son titre puis sa sortie en direct (`ssh.stream`). Si une étape échoue
   (exit ≠ 0) : arrêter la séquence MAIS toujours tenter `maintenance:mode --off` en dernier.
   Résumé final par étape (✔/✖, couleurs `success_log`/`danger`) + `show_error` si échec.
4. **Boutons commandes courantes** (chacun : confirmation montrant la commande, sortie dans la
   même StreamConsole) : `db:add-missing-indices` seul, `files:scan --all` (avertir : peut être
   long), `upgrade` (style warning — à utiliser après une montée de version de l'image),
   `app:update --all`.
5. **Champ occ libre** : QLineEdit (« ex. : config:list system ») + bouton Exécuter →
   confirmation systématique → `occ <saisie>` (découpage `shlex.split`). Refuser champ vide.
6. Bandeau d'aide en haut de page (2 lignes) rappelant le flux : mise à jour de l'image via la
   page Mises à jour (ou Dockge) → routine post-mise à jour ici.

## Fixtures à ajouter

- `occ_status.json` : statut réaliste (version 30.x, maintenance false), précédé d'une ligne
  d'avertissement pour tester le parsing tolérant.
- `occ_indices.txt` : sortie réaliste de `db:add-missing-indices` (quelques « Adding index… done »).
- `occ_maintenance_on.txt` / `occ_maintenance_off.txt` : messages officiels.
- Regex (ordre important, du plus spécifique au plus général) : `php occ status` → json ;
  `php occ maintenance:mode --on` / `--off` ; `php occ db:add-missing-indices` ;
  `php occ .*` → sortie générique exit 0.

## Tests

`tests/test_nextcloud.py` : `build_occ_cmd` (nom de conteneur depuis config, quoting d'un
argument avec espace), parsing du statut avec bruit avant le JSON, ordre des étapes de la
routine + « maintenance off toujours tenté » (logique de séquence testée sans Qt si possible —
extraire la construction de la liste d'étapes dans une fonction pure).

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel : la carte statut affiche version + maintenance ; la routine déroule ses
  3 étapes dans la console avec résumé ✔ ; le toggle maintenance demande confirmation ;
  le champ libre exécute après confirmation et trace au journal.
- Commit « Brique 03 : panneau Nextcloud ».

## Hors périmètre

Sauvegardes (brique 04), mise à jour de l'image Nextcloud elle-même (brique 05), gestion des
utilisateurs Nextcloud, API web Nextcloud.
