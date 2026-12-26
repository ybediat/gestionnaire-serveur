# Brique 24 — Historique & événements (Accueil)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (00), de la brique **16** (données par profil) et de la **18** (fichiers
> protégés). S'alimente auprès des pages existantes (04/05/06/15/17/20/21/22) **sans les
> réécrire** : chacune gagne un appel d'une ligne.
>
> Besoin : l'appli trace déjà beaucoup, mais en vrac et sans mémoire. Le **journal** (dock)
> est un flux technique vidé à chaque lancement ; `derniere.json` ne retient qu'une seule
> exécution ; une mise à jour de stack ne laisse **aucune** trace. Résultat : impossible de
> répondre à « quand ai-je mis le système à jour pour la dernière fois ? » ou « la sauvegarde
> de mardi est-elle passée ? ».

## Principe

Un **événement** est un fait marquant, court, daté, **écrit sur ce PC** — pas une ligne de log.
Là où le journal dit *« $ docker compose pull »*, l'historique dit *« Stack nextcloud mise à
jour »*. Trois différences avec le journal, qui justifient un module séparé :

| | Journal (dock, socle) | Historique (cette brique) |
|---|---|---|
| Durée de vie | la session | **persistant** (fichier, par profil) |
| Granularité | chaque commande | les faits marquants seulement |
| Public | technique, pour comprendre | synthétique, pour se rassurer |

**L'historique est purement informatif** : aucun bouton d'action, aucune commande envoyée au
serveur, aucune écriture distante. C'est le module le moins risqué de l'appli et il doit le
rester — la seule interaction est « ouvrir la page concernée ».

## Code couleur (validé)

Trois niveaux, et trois seulement, avec les couleurs GUSH (`COLORS`, jamais de valeur en dur) :

| Niveau | Couleur | Emploi |
|---|---|---|
| `info` | `COLORS["text_secondary"]` — gris neutre | fait notable sans notion de réussite : « 3 mises à jour d'images disponibles », « connecté au serveur » |
| `reussite` | `COLORS["success_log"]` (`#006826`) | l'opération a abouti |
| `probleme` | `COLORS["danger"]` (`#c0504d`) | échec ou avertissement |

`success_log` plutôt que `success` : le vert pastel `#9bbb59` est fait pour des fonds de bouton,
pas pour du texte — il est illisible sur fond blanc. `danger` (`#c0504d`) est déjà un rouge
brique, volontairement peu criard : c'est celui demandé, ne pas le remplacer par un rouge vif.

Un **quatrième niveau est explicitement refusé** (pas d'« avertissement » ambre) : trois niveaux
se lisent d'un coup d'œil, quatre se discutent à chaque appel.

## À livrer

### 1. `core/evenements.py` — le registre (pur, sans Qt)

```python
NIVEAUX = ("info", "reussite", "probleme")
MAX_EVENEMENTS = 200          # au-delà, les plus anciens tombent

@dataclass(frozen=True)
class Evenement:
    horodatage: str      # ISO 8601 local (Europe/Paris), ex. "2026-07-23T14:30:05"
    source: str          # page_id d'origine : "backups", "updates", "apt", "restauration"…
    titre: str           # une ligne, ≤ 120 caractères : « Sauvegarde nextcloud réussie »
    niveau: str          # "info" | "reussite" | "probleme"
    detail: str = ""     # facultatif, ≤ 500 caractères : « 2,3 Go en 4 min »
```

- `evenements_json_path(config)` — `<config.chemin_donnees_profil()>/evenements.json`, calqué
  sur `pg_accounts_json_path` : **un historique par serveur**, ce qui est le seul choix sensé
  (les événements du serveur A n'ont rien à faire dans la vue du serveur B).
- `charger(chemin) -> list[Evenement]` / `enregistrer(chemin, evts)` via
  `core/fichiers_proteges` (**jamais** `open()` direct — brique 18). Tolérant : fichier absent
  → liste vide ; JSON corrompu → liste vide **sans lever** (un historique perdu ne doit jamais
  empêcher l'appli de démarrer — c'est une commodité, pas une donnée critique).
- `ajouter(evts, evt) -> list[Evenement]` : insertion en tête, troncature à `MAX_EVENEMENTS`,
  **normalisation** (niveau inconnu → `"info"`, titre tronqué à 120, detail à 500).
- `filtrer(evts, *, niveaux=None, sources=None, depuis=None, jusqu_a=None)`.
- `resume(evts, depuis) -> tuple[int, int, int]` : (info, réussites, problèmes) sur la période —
  alimente la ligne de synthèse de l'Accueil.
- `date_lisible(horodatage, maintenant)` : « il y a 5 min », « hier 14:30 », puis
  **JJ/MM/AAAA HH:MM** au-delà de 7 jours (format imposé par `CLAUDE.md`).

**Règle de sûreté, à tester** : un événement ne contient **jamais** de commande brute ni de
sortie serveur — seulement un libellé rédigé par la page appelante. C'est ce qui garantit qu'un
mot de passe (sudo, LUKS, Postgres) ne peut pas s'y retrouver par accident, alors que le fichier
est persistant. `ajouter` ne fait aucun filtrage magique : la responsabilité est à l'appelant,
et la règle est écrite dans la docstring du module **et** dans `CLAUDE.md` (§Conventions).

### 2. Socle — un point d'entrée unique (`ui/main_window.py`)

`AppServices` gagne un champ, à côté de `set_status_chip` dont il est le jumeau :

```python
evenement: Callable[..., None]   # evenement(source, titre, niveau="info", detail="")
```

- Implémenté par la fenêtre : normalise, `ajouter`, enregistre, et émet un signal Qt pour que
  l'Accueil se rafraîchisse s'il est visible.
- **Écriture immédiate** (le fichier est minuscule) : si l'appli se ferme brutalement, on veut
  quand même la trace de ce qui vient d'échouer.
- L'enregistrement ne doit **jamais** faire échouer l'action en cours : tout est enveloppé, une
  erreur d'écriture part au journal et rien de plus.
- Sur bascule de profil (brique 16), l'historique est rechargé depuis le nouveau profil.

### 3. Accueil — bloc « Derniers événements »

Sous la zone de chips existante (avant le `addStretch` final) :

- Une ligne de synthèse : « **7 jours** : 5 réussites · 1 problème » (pastilles colorées).
- Les **10 derniers** événements : pastille ronde de couleur, date lisible, titre, détail en
  gris clair. Un clic ouvre la page d'origine (`open_page(source)` — déjà dans `AppServices`,
  et `page_exists` protège du cas où le module n'existe pas).
- État vide explicite : « Aucun événement pour l'instant. Les sauvegardes, mises à jour et
  incidents apparaîtront ici. » — pas un cadre vide sans explication.
- Bouton « **Tout l'historique…** » → dialogue (§4).
- **Échapper le texte** (`html.escape`) si l'affichage passe par du HTML riche, comme le fait
  déjà le dock du journal : un nom de conteneur exotique ne doit pas casser le rendu.

L'Accueil restant dans le socle, tout ce bloc vit dans `ui/main_window.py` — c'est l'exception
au registre des pages, déjà assumée pour l'Accueil.

### 4. Dialogue « Historique complet »

Liste complète (`QTreeWidget` : date, source, titre, détail), avec filtres simples : cases par
niveau, combo de source, période (7 / 30 / 90 jours / tout). Deux boutons :

- « **Exporter…** » → fichier texte ou CSV sur le PC (pratique pour coller dans une note) ;
- « **Effacer l'historique** » → `confirm_action` avec la mention `_ACTION_LOCALE` (action
  purement locale, aucune commande envoyée — le motif existe déjà pour la brique 16).

### 5. Les pages qui émettent (une ligne chacune, aucune refonte)

Ajouter l'appel **au moment où le résultat est connu**, jamais au lancement :

| Page | Événements |
|---|---|
| Sauvegardes (04/17) | fin de sauvegarde d'une source : `reussite` / `probleme`, détail = taille et durée |
| Sauvegardes auto (15) | résultat du dernier run lu sur le serveur (voir §6) |
| Mises à jour (05) | stack mise à jour (`reussite`/`probleme`) ; « N images ont une mise à jour disponible » (`info`) |
| MAJ système (22) | index actualisé, mises à jour appliquées, **redémarrage requis** (`info`) |
| Restauration (20) | test de restauration et restauration réelle — les deux, toujours |
| Postgres (21) | opérations d'entretien et créations (base, rôle) |
| Santé (06) | franchissement d'un seuil disque/RAM — **une fois** par franchissement, pas à chaque rafraîchissement (garder le dernier niveau connu en mémoire, sinon l'historique se remplit tout seul) |
| Socle | échec de connexion SSH, bascule de profil |

Les modules absents ne posent aucun problème (le registre les ignore déjà). Chaque page doit
fonctionner **si `services.evenement` est `None`** : utiliser un accès défensif, pour que les
tests et un socle plus ancien ne cassent pas.

### 6. Réconciliation au démarrage (le seul vrai piège)

Les sauvegardes **automatiques** (cron, brique 15) tournent **sans l'appli** : leurs résultats
n'existent que dans `derniere.json` côté serveur. À la connexion, la page correspondante le lit
déjà — il faut en créer un événement, **sans doublon** au fil des lancements.

Déduplication par **clé stable** `(source, horodatage)` : avant d'ajouter, vérifier qu'aucun
événement de même source et même horodatage n'existe. `ajouter` reste bête ; c'est
`ajouter_si_absent(evts, evt)` qui porte cette logique, et c'est elle qu'on teste (relancer
l'appli dix fois ne doit pas créer dix lignes).

## Config

Aucune clé serveur. Une préférence **globale** (pas par profil) : `historique_jours_affiches`
(défaut 7) pour la ligne de synthèse de l'Accueil.

## Mode `--fake`

Entièrement fonctionnel — l'historique est local, il ne dépend d'aucune fixture. Pour que
l'Accueil ne soit pas vide à la première démo, **ne pas** pré-remplir un faux fichier :
laisser les actions de la session le remplir (sauvegarder en `--fake` crée un vrai événement).
L'état vide fait partie de ce qu'on doit pouvoir montrer.

## Tests — `tests/test_evenements.py` (sans Qt)

- Round-trip JSON ; fichier absent, JSON corrompu, champ manquant → aucune exception.
- `ajouter` : insertion en tête, troncature à `MAX_EVENEMENTS` (en ajouter 250, vérifier qu'il
  en reste 200 **et que ce sont les plus récents**), niveau inconnu → `info`, titre trop long
  tronqué.
- `ajouter_si_absent` : même (source, horodatage) → une seule entrée après dix appels.
- `filtrer` sur chaque critère et combinés ; `resume` sur une période.
- `date_lisible` : minutes, hier, > 7 jours au format **JJ/MM/AAAA HH:MM**.
- Cloisonnement par profil : deux profils → deux fichiers, aucun mélange.
- Un événement dont le titre contient `<b>` ressort tel quel du module (l'échappement est la
  responsabilité de l'affichage) — le test documente la frontière.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- En `--fake` : l'Accueil montre l'état vide au premier lancement ; lancer une sauvegarde puis
  une mise à jour de stack fait apparaître deux événements colorés ; un échec provoqué apparaît
  en rouge brique ; cliquer sur une ligne ouvre la page d'origine.
- Fermer et relancer l'appli : l'historique est toujours là. Basculer de profil : il change.
- « Tout l'historique » filtre correctement, exporte, et l'effacement demande confirmation.
- **Aucun secret ni commande brute** dans `evenements.json` après une session complète
  (à vérifier en ouvrant le fichier exporté en clair).

## Hors périmètre

- Notifications (ntfy, mail) — l'historique est passif, c'est justement ce qui le rend sûr.
- Agrégation multi-serveurs sur l'Accueil (c'est le « multi-serveurs niveau 3 » du PLAN).
- Graphiques, statistiques, export automatique.
- Remplacement du journal technique : les deux coexistent et ne se recouvrent pas.
