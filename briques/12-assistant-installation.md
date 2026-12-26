# Brique 12 — Assistant d'installation (moteur de parcours)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (00) uniquement. Les briques **13** et **14** n'apporteront que du
> **contenu** (des parcours) : tout le mécanisme vit ici et doit donc être solide et fermé.
>
> Besoin : guider pas à pas l'installation d'un serveur en partant d'un Ubuntu vierge, en
> **expliquant chaque étape** (le pourquoi, puis la commande exacte). Public : débutant qui
> veut apprendre. Le projet a vocation à être open source : le contenu des parcours est de
> la **donnée**, contribuable sans toucher au moteur.

## Principe

Un **parcours** = une liste ordonnée d'**étapes**. Une étape porte : une explication
pédagogique (markdown), un test « déjà fait ? » (*check*), des commandes, une vérification
finale. Le moteur exécute tout via le service SSH (une **instance dédiée**, indépendante de
la connexion principale) et l'UI affiche chaque commande **avant** de l'exécuter.

Trois propriétés non négociables :

1. **Idempotence** : relancer un parcours est toujours sans danger — chaque étape re-teste
   son *check* avant d'agir. « Tout vérifier » fait office d'**audit** d'un serveur existant.
2. **Aucun secret en argv/journal** : `sudo` reçoit le mot de passe par stdin (`input_data`,
   mécanisme de la brique 10), jamais dans la ligne de commande.
3. **Démontrable en `--fake`** : un mécanisme de **fake à état** fait basculer les checks de
   « à faire » à « déjà fait » après exécution — le parcours entier se déroule sans serveur.

## À livrer

### 1. `core/parcours.py` — modèle (dataclasses, logique pure testable sans Qt)

```python
@dataclass(frozen=True)
class Commande:
    shell: str            # commande telle qu'un humain la taperait (sudo visible si besoin)
    timeout: int = 120    # apt upgrade & co : monter à 600

@dataclass(frozen=True)
class Etape:
    etape_id: str
    titre: str
    explication: str                  # markdown : le POURQUOI, puis le comment
    type: str = "commandes"           # "commandes" | "manuelle" | "speciale"
    condition: str | None = None      # cmd ; exit != 0 → étape NON_CONCERNEE (ex. pas de bureau)
    check: str | None = None          # cmd ; exit 0 → DEJA_FAIT (le test d'idempotence)
    commandes: tuple[Commande, ...] = ()
    verification: str | None = None   # cmd post-exécution ; exit != 0 → ECHOUEE malgré tout
    requiert: tuple[str, ...] = ()    # etape_ids devant être DEJA_FAIT/REUSSIE avant exécution
    sensible: bool = False            # confirm_action avant exécution
    optionnelle: bool = False         # bouton « Passer » mis en avant
    action_id: str = ""               # type "speciale" : id d'un callback fourni par la page

@dataclass(frozen=True)
class Parcours:
    parcours_id: str
    titre: str
    description: str                  # markdown, affiché en tête
    etapes: tuple[Etape, ...]
```

- **États d'une étape** (enum) : `NON_VERIFIEE`, `NON_CONCERNEE`, `DEJA_FAIT`, `A_FAIRE`,
  `EN_COURS`, `REUSSIE`, `ECHOUEE`, `PASSEE` (+ « cochée » pour les manuelles, tenu en
  mémoire de session, non persisté).
- `type="manuelle"` : pas de commande — instructions à suivre hors appli (checklist pré-SSH),
  avec case « C'est fait ». `type="speciale"` : la page exécute le callback `action_id`
  (registre `dict[str, Callable]` passé au moteur ; id inconnu → étape en erreur explicite).

**Substitutions.** Avant affichage ET exécution, `shell`, `check`, `condition`,
`verification` et `explication` subissent un remplacement de jetons :
`__USER__` (utilisateur de la connexion cible), `__HOST__`, `__STACKS_DIR__`,
`__BACKUP_DIR__` (config), et `__ALEA__` → aléa hexadécimal de 16 caractères généré au
premier rendu **de l'étape** puis stable pour la session (mots de passe de BDD des composes,
brique 14). Jetons `__X__` volontairement distincts des accolades pour ne jamais entrer en
collision avec les `{{.Names}}` de Docker. L'utilisateur voit toujours la commande **après**
substitution — celle qui sera réellement exécutée.

**sudo.** Les commandes des parcours écrivent `sudo` **explicitement** (c'est la vraie
commande qu'un utilisateur non-root taperait — pédagogique et honnête). Le moteur :

- si `user != "root"` : réécrit `sudo ` → `sudo -S -p '' ` et fournit le mot de passe sudo
  via `input_data=` (demandé une fois par session — dialogue masqué —, gardé en mémoire
  seulement ; c'est le mot de passe de connexion si la connexion est par mot de passe).
  Le journal trace la commande **réellement exécutée** (avec `-S -p ''`) — le mot de passe,
  lui, n'apparaît **nulle part**.
- si `user == "root"` : commande inchangée (`sudo` fonctionne aussi pour root, sans mot de
  passe).
- **Règle de rédaction des parcours : au plus UN `sudo` par commande** (un pipe avec deux
  `sudo -S` se disputerait le stdin). Besoin de plusieurs ? → `sudo sh -c '…'`. Cette règle
  est **testée automatiquement** sur tous les parcours chargés (voir Tests).
- Le même traitement s'applique aux `check` / `condition` / `verification` (certains checks
  ont besoin de root, ex. `sudo sshd -T`).

### 2. `core/parcours.py` — moteur `DeroulementParcours(QObject)`

- Signaux : `etat_change(etape_id: str, etat)`, `sortie(etape_id: str, texte: str)`
  (sortie d'une commande, à afficher dans la console), `progression(fait: int, total: int)`.
- Méthodes : `verifier_tout()` (condition + check de chaque étape, séquentiel, async),
  `executer(etape_id)`, `passer(etape_id)`, `cocher_manuelle(etape_id)`.
- `executer` : condition → check (déjà fait ? on s'arrête là) → contrôle `requiert` (étape
  prérequise pas en place → refus avec message clair) → commandes **en séquence** via
  `run_async` (arrêt au premier exit ≠ 0) → `verification` → état final. La sortie
  (stdout+stderr) de chaque commande est émise via `sortie` à la fin de la commande.
  Tout passe par `run_async` — **jamais** `stream()` sur une commande sudo (le pty pourrait
  faire écho au mot de passe).
- La **confirmation** des étapes `sensible` est du ressort de la **page** (le moteur reste
  sans UI) : `confirm_action(...)` affichant **toutes** les commandes de l'étape, avant
  d'appeler `executer`.
- Le moteur reçoit le service SSH cible + la config + le registre d'actions spéciales à la
  construction. Aucun accès au service SSH global de l'appli.

### 3. Registre des parcours — `parcours/`

Même philosophie que `MODULE_IDS` : `parcours/__init__.py` expose
`PARCOURS_IDS = ["demo"]` (13 et 14 ajouteront les leurs) ; chaque `parcours/<id>.py`
expose :

```python
def get_parcours() -> Parcours
FAKE_ETAT:   list[tuple[str, str]]  # (regex de commande d'action, marqueur posé si succès)
FAKE_CHECKS: list[tuple[str, str]]  # (regex de check/condition, marqueur requis pour exit 0)
```

Chargement par `importlib`, module absent ou en erreur → ignoré silencieusement (comme
`main_window`). Un parcours est donc **un seul fichier autonome** : contenu + données fake.

### 4. Fake à état — `FakeParcoursSsh`

Enveloppe de `FakeSshService` (composition, **aucune modification du socle**) utilisée par
la page en mode fake : elle tient un `set` de marqueurs ; une commande qui matche
`FAKE_ETAT` (et réussit) pose son marqueur ; un `check`/`condition` qui matche `FAKE_CHECKS`
renvoie exit 0 si le marqueur est posé, exit 1 sinon. Tout le reste (corps des sorties,
commandes hors parcours) est **délégué** au `FakeSshService` standard et à sa table
`FIXTURES`. C'est ce qui rend la démo vivante : les pastilles passent d'orange à vert au fil
de l'exécution, et « Tout vérifier » relancé confirme.

### 5. `modules/installation.py` — `get_page()` → `PageDef("installation", "Installation serveur", 80, …)`

Ajouter `"installation"` à `MODULE_IDS` (`ui/main_window.py`).

- **Bandeau « Serveur cible »** : hôte / port / utilisateur / clé (sélecteur) ou mot de passe
  (demandé à la connexion, mémoire seulement), boutons **Se connecter** / **Tester**.
  Instance SSH **dédiée** créée par la page (`make_ssh_service(fake)` ; en fake →
  enveloppée dans `FakeParcoursSsh`). La connexion principale de l'appli n'est jamais
  touchée : on peut installer un serveur neuf pendant que l'appli reste branchée sur
  l'ancien. Nouvelles clés config (défauts) : `install_host=""`, `install_port=22`,
  `install_user=""`, `install_key_path=""` — jamais de secret.
- **Sélecteur de parcours** (ceux de `PARCOURS_IDS`), description markdown en tête.
- **Colonne des étapes** : titre + pastille d'état (couleurs via `COLORS` : vert = fait/réussi,
  orange = à faire, gris = non concernée/passée, rouge = échec, bleu = en cours) +
  progression « X/N en place ».
- **Détail de l'étape sélectionnée** : explication (`QTextBrowser` en markdown, liens
  cliquables), bloc **commandes en monospace** (celles qui seront exécutées), boutons
  **Vérifier** / **Exécuter** / **Passer** (ou la case « C'est fait » pour les manuelles),
  sortie dans une `StreamConsole` réutilisée.
- Boutons globaux : **Tout vérifier** (l'audit) et **Enchaîner** (exécute les étapes
  restantes dans l'ordre, s'arrête sur : étape sensible → confirmation, étape manuelle,
  échec, ou prérequis manquant).
- Les étapes `sensible` passent par `confirm_action(...)` avec les commandes exactes,
  `danger=True` si l'étape peut couper l'accès (le parcours le sait : `sensible=True`).

### 6. Parcours de démonstration — `parcours/demo.py`

Sans autre but que d'exercer le moteur, de servir de **documentation vivante du format**
(commentaires généreux) et de démo. 5 étapes :

1. *manuelle* — « Bienvenue » : explique ce qu'est un parcours, case à cocher.
2. *commandes* — « Installer htop » : check `command -v htop`, action
   `sudo apt-get install -y htop`, vérification `command -v htop`. Exerce le chemin sudo.
3. *commandes, conditionnelle* — condition volontairement fausse en fake → `NON_CONCERNEE`.
4. *commandes, sensible + optionnelle* — `sudo systemctl restart cron` : exerce
   `confirm_action` + « Passer ».
5. *speciale* — action `demo_locale` fournie par la page (affiche un message) : exerce le
   registre de callbacks.

## Fixtures à ajouter (mode `--fake`)

- `apt_install_htop.txt` (sortie apt réaliste) ; regex `apt-get install -y htop` → fichier,
  exit 0. `command -v htop` et la condition de l'étape 3 passent par `FAKE_CHECKS` /
  `FAKE_ETAT` de `demo.py` (c'est la démonstration du fake à état).
- `systemctl restart cron` → "", 0.
- Prudence avec les regex existantes de `FIXTURES` (`\bmkdir -p\b`, `^rm `…) : placer les
  nouvelles entrées **avant** les génériques si besoin, comme le veut la table.

## Tests — `tests/test_parcours.py` (sans Qt)

- **sudo** : réécriture `sudo ` → `sudo -S -p '' ` pour user ≠ root ; inchangé pour root ;
  le mot de passe est dans `input_data` et **n'apparaît jamais** dans la chaîne de commande ;
  checks/conditions traités pareil.
- **Substitutions** : `__USER__`/`__HOST__`/`__STACKS_DIR__`/`__BACKUP_DIR__` remplacés ;
  `__ALEA__` stable pour une même étape, différent entre étapes ; `{{.Names}}` intact.
- **États** : condition fausse → NON_CONCERNEE ; check 0 → DEJA_FAIT ; échec d'une commande
  → ECHOUEE + arrêt de la séquence ; vérification ≠ 0 → ECHOUEE ; `requiert` non satisfait
  → refus.
- **Registre** : parcours chargés, module absent/en erreur ignoré.
- **Garde-fous globaux, appliqués à TOUS les parcours chargés** (ces tests protégeront
  aussi les briques 13/14 et toute contribution future) :
  - au plus un `sudo` par commande ;
  - aucune commande interdite (`docker system prune`, `docker volume prune`, `rm -r`,
    `mkfs`, `dd `…) dans `commandes`/`check`/`condition`/`verification` ;
  - chaque commande d'un parcours trouve une réponse en fake (`FIXTURES`, `FAKE_ETAT` ou
    `FAKE_CHECKS`) — test de complétude anti-oubli.
- **Fake à état** : le check répond 1, l'action pose le marqueur, le check répond 0.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel : la page Installation apparaît ; « Se connecter » réussit ; le parcours
  Démonstration se déroule de bout en bout : « Tout vérifier » colore les pastilles,
  l'étape 2 affiche sa commande, s'exécute, sa sortie apt s'affiche, re-vérifier la passe
  en vert ; l'étape 3 est « non concernée » ; l'étape 4 exige la confirmation avec la
  commande exacte ; « Enchaîner » s'arrête au bon endroit ; le journal trace tout.

## Hors périmètre

- Le contenu réel des parcours d'installation : **13** (base saine) et **14** (Docker+applis).
- Sortie en direct (`stream`) des commandes non-sudo — idée future notée au PLAN.
- Persistance de l'avancement sur disque : l'état vient des checks (idempotence réelle),
  c'est voulu ; seules les cases des étapes manuelles vivent en mémoire de session.
- Génération/installation de clé SSH (action spéciale livrée par la 13).
