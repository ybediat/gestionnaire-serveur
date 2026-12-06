# Brique 23 — Console interactive (flux + saisie en cours de route)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Reprend le point laissé « hors périmètre » de la brique **11 Console** : *« mode
> flux/interactif (`ssh.stream`) pour les commandes qui redemandent une saisie en cours de
> route »*. Dépend de la brique **22**, qui a déjà ajouté `stream(cmd, input_data=…)` et le
> chemin **sans pty** : ne pas refaire ce travail, s'appuyer dessus.
>
> Besoin : aujourd'hui la Console exécute via `run_async` — une commande qui pose une question
> (`Continue? [Y/n]`, `apt` en mode interactif, `ssh-keygen`, `psql` demandant un mot de passe)
> **fige la page sans rien afficher**, jusqu'au timeout. Et une commande longue ne montre sa
> sortie qu'à la fin.

## Décision actée : **pas de mode `--fake` pour l'interactivité**

Simuler une commande qui dialogue demanderait des fixtures **scénarisées** (sortir un bout,
attendre une saisie, réagir selon la réponse) : un mini-moteur de scénario, pour un bénéfice de
démonstration faible. **On ne le fait pas.** C'est une entorse assumée à la règle « toute page
doit être démontrable en `--fake` » de `CLAUDE.md`, limitée à cette brique.

Ce que cela implique, à respecter strictement :

- En `--fake`, la Console garde **exactement** son comportement actuel : la commande s'exécute
  contre les fixtures, la sortie s'affiche d'un bloc, la zone de saisie interactive est
  **masquée** avec une mention « saisie interactive indisponible en simulation ». Aucune
  régression, aucun plantage, `--smoke` toujours à 0.
- La bascule est décidée par une capacité déclarée par le service SSH — `ssh.supporte_interactif`
  (`True` dans `SshService`, `False` dans `FakeSshService`) — jamais par un test du genre
  `isinstance(...)` ou une lecture de l'option `--fake` dans la page.
- **La logique reste testée** : le morceau délicat (découpage des lignes et vidage du tampon
  partiel) est extrait en **fonction pure**, testée sans Qt et sans serveur (§Tests). L'absence
  de fake ne dispense pas de tests, elle dispense d'une démo.

## Deux chemins, à ne surtout pas fusionner

La brique 22 a introduit un flux **sans pty** ; celle-ci ajoute un flux **avec pty**. Les deux
coexistent, pour une raison de sécurité qui doit être **commentée dans le code** :

| | Brique 22 — `input_data` | Brique 23 — interactif |
|---|---|---|
| pty | **non** | **oui** |
| Saisie | connue d'avance, envoyée puis `shutdown_write()` | envoyée au fil de l'eau par l'utilisateur |
| Écho | l'appli écrit avant que quiconque coupe l'écho → **le pty ré-afficherait le secret**, d'où l'absence de pty | c'est le **programme distant** qui coupe l'écho quand il demande un mot de passe (`sudo`, `passwd`) : rien ne fuit |

Quiconque « simplifierait » en unifiant les deux réintroduirait la fuite de mot de passe de la
brique 22. Le dire dans la docstring de `stream`.

## À livrer

### 1. `core/ssh.py` — flux interactif

**Signature** (rétrocompatible, `stream(cmd, input_data=None)` de la 22 conservé tel quel) :

```python
def stream(self, cmd, input_data=None, interactif=False) -> StreamHandle
```

- `interactif=True` → `channel.get_pty(term="dumb", width=200, height=50)`. `dumb` limite les
  séquences de couleur et de repositionnement (voir §Limites) ; la largeur généreuse évite que
  les programmes coupent leurs lignes.
- `interactif=True` et `input_data` non nul en même temps → **erreur de programmation** :
  lever `ValueError` (les deux modes s'excluent, cf. tableau ci-dessus).

**`StreamHandle`** gagne :

- `send(texte: str)` — écrit sur le canal (`sendall`, `\n` ajouté si absent). Sans effet si le
  flux est terminé. **Le contenu n'est jamais journalisé** : `journal.info("↳ saisie envoyée
  (12 caractères)")` — c'est peut-être un mot de passe.
- `send_ctrl_c()` — envoie `\x03`. Indispensable dès qu'on ouvre cette porte : sans lui, une
  commande qui attend une réponse qu'on ne sait pas donner ne se quitte plus. `stop()` (fermeture
  du canal) reste le recours brutal.
- `interactif: bool` (lecture seule), pour que l'UI sache s'il faut montrer la zone de saisie.

**Le point dur — les invites sans saut de ligne.** `Continue? [Y/n] ` est écrit **sans `\n`** :
le lecteur actuel, qui découpe sur `\n`, ne l'émettrait jamais. L'utilisateur verrait un flux
figé sans savoir qu'on l'attend. `_StreamReader` doit donc, **en mode interactif uniquement**,
émettre le tampon partiel après un court silence.

Logique extraite en **fonction pure** (c'est elle qu'on teste) :

```python
def decouper_flux(tampon: str, morceau: str, silence: bool) -> tuple[list[str], str, bool]
    """Retourne (lignes complètes à émettre, nouveau tampon, tampon_est_une_invite)."""
```

- Les lignes complètes (terminées par `\n`) sortent normalement, `\r\n` et `\r` seuls normalisés.
- `silence=True` (aucune donnée reçue depuis `_DELAI_INVITE = 0.2 s`) et tampon non vide →
  le tampon est émis comme **invite** (troisième valeur `True`), et vidé.
- Une invite déjà émise ne doit pas être ré-émise à chaque tour de boucle : c'est le rôle du
  vidage du tampon, à vérifier par un test dédié.

Côté `StreamHandle`, un signal distinct : `invite_recue = Signal(str)` — l'UI l'affiche
autrement qu'une ligne ordinaire (voir §2). Ne pas réutiliser `line_received` : les pages
existantes (Logs, occ) recevraient des demi-lignes.

`FakeSshService.stream` accepte les deux paramètres, **ignore** `interactif` et se comporte
comme aujourd'hui (`supporte_interactif = False`).

### 2. `ui/console_interactive.py` et `modules/console.py` — composant partagé et page

La sortie et la zone de réponse vivent dans `ConsoleInteractive`, composant sans
commande métier extrait de la page Console. La page l'attache à son `StreamHandle` ;
les autres pages, notamment les mises à jour système semi-automatiques, peuvent
réutiliser le même affichage et les mêmes garde-fous sur les secrets.

- L'exécution passe de `run_async` à `stream(cmd, interactif=True)` quand
  `ssh.supporte_interactif`, sinon **comportement actuel inchangé** (fake, ou service dégradé).
  Bénéfice immédiat même sans interaction : la sortie des commandes longues s'affiche **au fil
  de l'eau** au lieu d'arriver d'un bloc à la fin.
- Sous la console, une **zone de réponse** (champ + bouton « Envoyer »), visible seulement en
  mode interactif, **activée seulement** quand une invite a été reçue ou que le flux tourne.
  `Entrée` envoie. Un bouton **« Interrompre (Ctrl-C) »** et le bouton « Arrêter » existant.
- Une invite s'affiche **en évidence** (couleur `COLORS` dédiée, jamais en dur) et sur la même
  ligne que la réponse envoyée, pour relire l'échange comme un vrai terminal.
- **Case « Masquer ma saisie »** à côté du champ (`QLineEdit.Password`) : quand une commande
  demande un mot de passe, le programme distant coupe l'écho côté serveur (donc rien ne revient
  dans le flux), mais **ce que l'utilisateur tape reste visible à l'écran de son PC**. La case
  règle ce cas. La cocher automatiquement si l'invite contient, sans tenir compte de la casse,
  `password`, `mot de passe`, `passphrase` — puis la décocher à l'invite suivante.
- Ce qui est envoyé est ré-affiché dans la console en `••••` si la case est cochée, en clair
  sinon. **Jamais** dans le journal, ni dans l'historique de commandes (`core/console_history.py`
  ne mémorise que les **commandes**, pas les réponses — vérifier que c'est bien le cas).
- La commande `_prepare_sudo` / `preparer_sudo` (déplacée en `ui/helpers.py` par la brique 22)
  reste utilisée pour le chemin non interactif ; en mode interactif, `sudo` demande son mot de
  passe **lui-même** via le pty : ne pas empiler les deux mécanismes. Règle simple à coder :
  si `interactif`, on n'ajoute **pas** `-S` et on ne demande **pas** le mot de passe d'avance.
- Le composant accepte une garde d'interruption optionnelle. Une page sensible comme APT peut
  ainsi confirmer séparément `Ctrl-C` et la fermeture brutale du canal, puis être avertie qu'une
  interruption a réellement été envoyée. Sans garde, la Console générale conserve son
  comportement direct.

### 3. Journal

- La commande est tracée comme aujourd'hui.
- Les saisies : `↳ saisie envoyée (n caractères)`, jamais le contenu.
- `Ctrl-C` : `↳ interruption demandée (Ctrl-C)`.

## Limites — à afficher, pas à subir

- **Programmes plein écran** (`htop`, `top`, `nano`, `vim`, `less`) : ils pilotent l'écran par
  séquences ANSI de repositionnement, qu'un `QTextEdit` ne sait pas rendre — le résultat serait
  illisible. Détecter la commande (liste de noms connus, premier mot de la ligne) et **prévenir
  avant de lancer** : « cette commande a besoin d'un vrai terminal ; utilisez un client SSH ».
  Ne pas bloquer (la brique 11 refuse explicitement le blocage de commandes) : avertir.
- Les séquences de **couleur** ANSI restantes sont filtrées à l'affichage
  (`re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", ligne)`) — sinon on voit `[0;32m` partout.
- Pas d'historique des réponses, pas de complétion, pas de redimensionnement du pty.

## Tests — `tests/test_flux_interactif.py` (sans Qt, sans serveur)

C'est ici que se joue la qualité de la brique, puisqu'il n'y a pas de démo `--fake`.

- `decouper_flux` : une ligne complète ; deux lignes en un morceau ; ligne coupée en deux
  morceaux ; `\r\n` et `\r` seuls ; morceau vide ; tampon partiel **sans** silence → rien
  n'est émis, tampon conservé ; tampon partiel **avec** silence → émis comme invite et vidé ;
  invite suivie de la suite de la sortie ; **une même invite n'est jamais émise deux fois**.
- Filtrage ANSI : couleurs retirées, texte préservé.
- Détection « plein écran » : `htop`, `sudo nano /etc/hosts`, `less /var/log/x` détectés ;
  `ls -l`, `docker ps`, `cat fichier` **non** détectés (pas de faux positifs).
- Détection d'invite de mot de passe : `Password:`, `[sudo] mot de passe de yannis :`,
  `Enter passphrase:` → oui ; `Continue? [Y/n]` → non.
- `stream(cmd, input_data=…, interactif=True)` lève `ValueError`.
- `FakeSshService.stream` accepte les deux paramètres sans lever, et
  `supporte_interactif is False`.
- Les tests existants de la brique 11 et de la 22 restent verts (ajout, pas modification).

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- En `--fake` : la page Console fonctionne **comme avant**, la zone de saisie est masquée et la
  mention « saisie interactive indisponible en simulation » est visible.
- **Vérification sur le vrai serveur** (la seule possible ici, à faire par Yannis) :
  `sudo apt-get update` demande son mot de passe **dans la console de l'appli**, la frappe n'est
  pas ré-affichée par le serveur, et le journal ne contient aucun mot de passe ;
  `apt-get dist-upgrade` (sans `-y`) affiche sa question et attend la réponse ;
  Ctrl-C interrompt une commande longue.
- Aucune régression sur les autres flux (Logs `-f`, occ verbeux, brique 22) : ils passent
  toujours par le chemin non interactif.

## Hors périmètre

- Fixtures scénarisées / démo `--fake` de l'interactivité (décision ci-dessus).
- Émulateur de terminal complet (curses, `htop` & co), couleurs rendues, redimensionnement.
- Mémorisation des réponses, complétion, coller multi-lignes.
- Application du mode interactif aux autres pages : la Console seule en bénéficie. Les autres
  pages construisent des commandes non interactives par conception — et doivent le rester.
