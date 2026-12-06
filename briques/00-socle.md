# Brique 00 — Socle applicatif

> Contexte : appli de bureau PySide6 qui pilote un serveur Docker via SSH (voir `PLAN.md` et
> `CLAUDE.md`). Cette brique fonde tout : les suivantes ne font qu'ajouter des pages. Elle doit
> être finie et solide avant toute autre.

## Objectif

Une appli qui se lance, affiche la fenêtre principale stylée GUSH avec barre latérale, sait se
connecter en SSH (ou en mode simulation `--fake`), trace tout dans un journal, et offre un
dialogue de réglages. Aucune fonctionnalité métier.

## À livrer

1. **Environnement** : `.venv/`, `requirements.txt` (PySide6, paramiko, pytest), `.gitignore`
   (.venv/, __pycache__/, config.json, services.json, *.enc, *.spec, build/, dist/), `git init` + commit final.
2. **`py_utils.py`** — stub requis par `custom_widgets.py` :
   ```python
   def is_empty(value) -> bool:
       """True si None, chaîne vide/blanche, 'nan'/'none', float NaN, ou collection vide."""
   ```
3. **`core/config.py`** — `config.json` à côté de `main.py`, jamais de secret dedans.
   ```python
   CONFIG_DEFAULTS = {"host": "", "alt_host": "", "port": 22, "user": "root", "key_path": "",
       "stacks_dir": "/opt/stacks", "backup_dir": "/srv/backups",
       "nextcloud_container": "nextcloud", "postgres_container": "postgres",
       "nextcloud_db": "", "backup_warn_days": 7, "refresh_seconds": 10}
   class Config:  # load auto, save explicite
       def get(self, key)            # KeyError si clé inconnue des défauts
       def set(self, key, value)     # + save()
   ```
4. **`core/journal.py`** — bus Qt des commandes exécutées.
   ```python
   class Journal(QObject):          # singleton module-level `journal`
       entry = Signal(str, str)     # (kind: "cmd"|"ok"|"err"|"info", texte)
       def log(self, kind, text)
   ```
5. **`core/ssh.py`** — cœur du projet. Contrats FERMES (les briques suivantes s'y accrochent) :
   ```python
   @dataclass
   class CommandResult: exit_code: int; stdout: str; stderr: str; duration: float

   class StreamHandle(QObject):
       line_received = Signal(str)   # ligne sans \n (pty → retirer aussi les \r)
       finished = Signal(int)        # exit code (-1 si stoppé/perdu)
       def stop(self)

   class SshService(QObject):
       state_changed = Signal(str)   # "déconnecté" | "connexion" | "connecté" | "erreur: …"
       def connect_to(self, host, port, user, key_path="", password=None)  # async
       def disconnect(self) ; def is_connected(self) -> bool
       def run(self, cmd, timeout=60) -> CommandResult   # BLOQUANT — workers uniquement
       def run_async(self, cmd, on_done, timeout=60)     # on_done(result) dans le thread UI
       def stream(self, cmd) -> StreamHandle             # pty, stdout+stderr fusionnés
       def sftp_get(self, remote, local, on_progress, on_done)  # on_progress(fait, total)
   ```
   - paramiko : une connexion persistante ; `run_async` via `QThreadPool` (callback re-routé
     thread UI par signal) ; un `QThread` par stream. Clé privée si `key_path`, sinon `password`.
   - Connexion robuste : tenter `host`, puis `alt_host` en repli s'il est défini (cas
     maison/bureau : IP LAN vs IP publique) ; `transport.set_keepalive(30)` ; l'appel bloquant
     `connect()` enveloppé dans un thread avec timeout — s'inspirer du motif
     `_start_tunnel_with_timeout` du projet RSRH (à consulter en LECTURE SEULE, ne rien y
     modifier) : `C:\Users\Zomb\Desktop\frankeisnteinsql\RSRH\core\database\connection_pool.py`.
     Ne PAS réutiliser `sshtunnel` : RSRH fait du transfert de port, nous de l'exécution.
   - Politique de clé d'hôte : accepter et mémoriser à la première connexion (TOFU) dans
     `known_hosts.json` local ; si la clé change → refuser + message clair.
   - Chaque `run`/`stream` trace dans le journal : `$ commande` puis code retour + durée.
6. **`core/ssh.py` : `FakeSshService`** — même API exacte. Table dans `core/fake_fixtures.py` :
   ```python
   FIXTURES: list[tuple[str, str, int]]  # (regex, "fichier:xx.txt" ou texte littéral, exit code)
   ```
   Commande sans correspondance → exit 127 + stderr `commande sans fixture: <cmd>` + journal.
   `stream()` factice : émet les lignes du fichier à ~30 ms d'intervalle puis, si la commande
   contient ` -f`, reste « en cours » jusqu'à `stop()`. `connect_to` réussit toujours.
   `sftp_get` : crée un fichier local factice avec progression simulée.
   Fabrique : `make_ssh_service(fake: bool)`. Fixtures de départ : `uname.txt`, `echo_ok.txt`.
7. **`ui/helpers.py`** :
   ```python
   def confirm_action(parent, titre, description, commande, danger=False) -> bool
       # QMessageBox stylée affichant la commande exacte en monospace
   def show_error(parent, titre, detail)
   class StreamConsole(QWidget):     # console monospace réutilisable (logs, occ, updates…)
       stop_requested = Signal()
       def append_line(self, text)   # cap 5000 lignes
       def clear(self) ; def set_running(self, running: bool)  # bouton Stop + libellé état
   ```
8. **`ui/main_window.py`** :
   - Barre latérale (boutons pages, style GUSH), `QStackedWidget`, barre de statut avec état
     SSH (pastille couleur + host), dock « Journal » (togglable) affichant `journal.entry`
     coloré (`success_log` / `danger`).
   - **Registre des pages** :
     ```python
     @dataclass
     class PageDef: page_id: str; title: str; order: int; factory: Callable[[AppServices], QWidget]
     @dataclass
     class AppServices:
         ssh; config; journal
         set_status_chip: Callable[[str, str, str], None]  # (chip_id, texte, "ok"|"warning"|"danger")
         open_page: Callable[..., bool]   # open_page(page_id, **params) → widget.set_params(**params)
         page_exists: Callable[[str], bool]
     MODULE_IDS = ["dashboard", "logs", "nextcloud", "backups", "updates", "sante", "services", "securite"]
     ```
     Import via `importlib` de `modules.<id>` → `get_page()` ; module absent = ignoré sans erreur.
   - **Page Accueil** (intégrée au socle) : état de connexion, bouton Se connecter/Déconnecter,
     zone de « chips » de statut alimentée par `set_status_chip` (les briques 04/06 s'en servent).
   - **Dialogue Réglages** (menu ou bouton) : champs host/port/user/key_path (sélecteur de
     fichier), stacks_dir, backup_dir, noms des conteneurs ; bouton « Tester la connexion »
     (async, affiche le retour de `uname -a`). Sauvegarde dans config.json.
   - Connexion : si pas de clé → mot de passe demandé (QInputDialog masqué), gardé en mémoire.
9. **`main.py`** : `--fake` (service factice + connexion auto), `--smoke` (QTimer 3 s → quit,
   code 0 si aucune exception). Applique `common_styles.get_complete_stylesheet()` sur l'app.
10. **`tests/`** : config (défauts, set/save/reload), fake ssh (matching regex, exit 127 inconnu),
    parsing d'une CommandResult. Pas de test de widgets.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel : fenêtre stylée, Accueil + Réglages fonctionnels, journal qui trace le
  « Tester la connexion », aucune page métier (modules absents → pas de bouton).
- `git init` fait, `.gitignore` en place, un commit « Brique 00 : socle applicatif ».

## Hors périmètre

Toute commande docker réelle, pages métier, parsing docker (brique 01), mot de passe maître (07).
