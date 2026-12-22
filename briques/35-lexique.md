# Brique 35 — Lexique cliquable

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend de la brique **34** (le support pédagogique par cartes, qu'elle complète).
>
> Besoin : les explications des parcours emploient des termes techniques (pare-feu,
> dépôt, démon, reverse proxy, pty…) qu'un débutant ne connaît pas. Les définir en
> place alourdirait chaque étape — et la même définition serait recopiée dans dix
> parcours. Un **lexique partagé** : le terme est un lien dans le texte, cliquer
> affiche la définition, une seule vérité par terme.

## Principe

- Les définitions vivent dans **un seul fichier de donnée**, `parcours/lexique.py`
  (même philosophie que les parcours : contribuable sans toucher au moteur).
- Dans n'importe quel markdown pédagogique (explication, essentiel, aller plus
  loin, aide d'échec, bilan — mais aussi la description d'un parcours), un terme
  se lie par `[pare-feu](lexique:pare-feu)`. Le schéma `lexique:` est volontaire :
  un lien interne ne doit **jamais** ressembler à un lien web, ni partir vers un
  navigateur.
- Cliquer n'ouvre pas de dialogue modal (on est en train de lire) : la définition
  s'affiche dans un panneau discret de la page, refermable, avec le terme en titre.

## À livrer

### 1. `parcours/lexique.py` — la donnée

```python
LEXIQUE: dict[str, str] = {
    "pare-feu": "…markdown court : 3-6 phrases, éventuels liens web sortants…",
    ...
}
```

- Clés en minuscules, sans accents obligatoires mais **stables** : c'est l'identifiant.
- Une définition peut elle-même contenir des liens `lexique:` (renvois) et des
  liens web classiques.
- Amorcer avec les **termes déjà employés** par les parcours existants (les
  relever en les relisant : une dizaine suffit pour commencer) — mais aucun
  parcours n'est modifié pour l'occasion : poser les liens dans le contenu fait
  partie de la migration du contenu (hors périmètre de la 34 comme de la 35).
  Seul `parcours/demo.py` reçoit un ou deux liens, pour la démonstration.

### 2. `core/parcours.py` (ou module dédié) — logique pure

- `definition(terme: str) -> str | None` : recherche insensible à la casse.
- Terme inconnu → `None`, et l'UI affiche « définition à écrire » sans erreur :
  un lien mort est un appel à contribution, pas un plantage (même esprit que les
  `[[liens]]` d'un wiki).

### 3. `modules/installation.py` — le panneau

- Les `QTextBrowser` de la page passent en `setOpenLinks(False)` +
  branchement sur `anchorClicked` : un lien `lexique:` ouvre le panneau ; tout
  autre lien (http/https) garde le comportement actuel (navigateur externe).
- Le panneau : une carte refermable en bas de la colonne de détail, titre = le
  terme, corps = la définition en markdown (les renvois `lexique:` y fonctionnent
  aussi). Un seul panneau, réutilisé : cliquer un autre terme remplace le contenu.

### 4. Réutilisation ailleurs (minimale)

Les fiches d'usage (brique 25) et le catalogue (26) pourront pointer le même
lexique — prévoir la fonction `definition()` hors de la page Installation pour ne
rien avoir à déplacer ce jour-là, mais **ne brancher que la page Installation**
dans cette brique.

## Mode `--fake`

Aucune commande serveur. La démonstration passe par `demo.py` (§1) : en `--fake`,
cliquer un terme de l'étape 1 ouvre le panneau. Le `--smoke` couvre la
construction du panneau.

## Tests — `tests/test_lexique.py` (sans Qt)

- `definition()` : terme présent, insensible à la casse, inconnu → `None`.
- **Garde-fous sur la donnée** : clés uniques (dict le garantit, mais vérifier
  qu'aucune ne diffère seulement par la casse), définitions non vides, aucune
  commande interdite dans les définitions (mêmes motifs que les parcours).
- **Liens cohérents** : tous les liens `lexique:` présents dans les parcours
  chargés **et** dans les définitions elles-mêmes pointent vers une clé existante
  — le test anti-lien-mort, c'est lui qui protège les contributions futures.

## Critères d'acceptation

- `pytest` vert (code 0) ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel : dans le parcours Démonstration, cliquer un terme lié affiche
  sa définition dans le panneau ; un renvoi dans la définition fonctionne ; un
  lien web externe ouvre toujours le navigateur.
- Aucun parcours de contenu (13/14/19) modifié.
- `PLAN.md` : ligne 35 passée à « ✅ faite ».

## Hors périmètre

- Poser les liens `lexique:` dans le contenu des parcours réels (migration de
  contenu, avec la 34).
- Brancher les pages Fiches d'usage / Catalogue (25/26) sur le lexique.
- Toute forme d'infobulle au survol : le clic suffit, une infobulle sur du
  markdown Qt est un chantier disproportionné.
