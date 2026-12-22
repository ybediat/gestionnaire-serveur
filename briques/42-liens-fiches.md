# Brique 42 — Liens `fiche:` (lire un guide à côté de l'installation)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du moteur de parcours (**12**), des fiches d'usage (**25**) et réutilise le
> mécanisme du lexique (**35**).
>
> Besoin : les parcours d'installation **renvoient en toutes lettres** vers les fiches
> d'usage (« → fiche *Accès depuis Internet* ») sans pouvoir les ouvrir : changer de
> parcours dans le sélecteur fait **perdre sa place** dans l'installation. On veut
> faire l'installation **en parallèle** de son explication.

## Principe

Jumeau du lexique (35), à l'échelle d'une fiche entière. Dans n'importe quel markdown
pédagogique d'un parcours, un lien `[texte](fiche:<parcours_id>)` ouvre ce parcours en
**lecture seule** dans une **fenêtre compagnon non-modale** : déplaçable (2ᵉ écran
possible), elle reste ouverte pendant qu'on agit dans la fenêtre principale. Une seule
instance réutilisée — un nouveau lien remplace son contenu et la ramène au premier plan.

La fiche se lit **page par page** — **une étape = une page**, plus une page
d'introduction (titre + description) — avec des boutons **Précédent / Suivant** et un
repère de position (« Introduction », « Étape 3 / 7 ») : un pavé de texte entier
décourage, une page à la fois avance sans peser.

Non négociable : **lecture seule**. Aucun moteur, aucune connexion SSH, aucune commande
exécutable depuis la fenêtre. On lit, on ne déroule pas. Le mécanisme est agnostique de
la catégorie : `fiche:` peut viser une fiche d'*usage* comme un parcours d'*installation*
(ex. `vpn_wireguard`), toujours en lecture.

## Ce qui est livré

- `core.parcours.pages_fiche(parcours, jetons=None) -> list[tuple[str, str]]` : **fonction
  pure** (testable sans Qt) qui découpe un `Parcours` en **pages** `(titre, markdown)` —
  page 0 = introduction (titre + description), puis une page par étape (sous-titre,
  `essentiel`, `explication`, commandes en bloc `code`, blocs à coller, `aller_plus_loin` ;
  `aide_echec`/`bilan` **omis**, ils dépendent d'un état absent en lecture). Les jetons
  `__HOST__`/`__USER__`/`__STACKS_DIR__`/… sont substitués si `jetons` est fourni.
- `core.parcours.fiche_en_markdown(parcours, jetons=None) -> str` : rendu **complet** en un
  bloc = simple `join` des pages (conservé pour un export éventuel et les tests ; une seule
  vérité de rendu).
- `modules.installation.FenetreFiche(QWidget)` : la fenêtre compagnon (`Qt.Window` parentée
  à la page). Affiche **une page à la fois** avec boutons Précédent / Suivant et repère de
  position ; autonome pour le lexique (un `lexique:` cliqué dans la fiche s'affiche dans sa
  propre carte) et pour les renvois `fiche:` (elle bascule de fiche).
- `InstallationPage._on_lien_clique` route le schéma `fiche:` vers `_ouvrir_fiche`, qui
  retrouve le parcours chargé, construit les jetons de lecture (`_jetons_lecture`, à partir
  du bandeau + config) et affiche/ramène la fenêtre. Id inconnu → ignoré proprement.
- Câblage initial (preuve vivante) : les trois renvois de `parcours/acces_services.py`
  (`usage_box`, `usage_npm`, `vpn_wireguard`), description **et** étape « décider ».

## Convertir un parcours existant (le geste, à répéter)

C'est de la **donnée** : rien à toucher côté moteur ni page.

1. Repérer dans le markdown d'un parcours une mention en prose d'un autre parcours
   (« voir la fiche NPM », « → parcours VPN d'accès distant »).
2. La transformer en lien : `[texte affiché](fiche:<parcours_id>)`, où `<parcours_id>`
   est l'identifiant du fichier cible (= son nom sans `.py`, cf. `parcours/__init__.py`).
   Exemple : `[Publier un service avec NPM](fiche:usage_npm)`.
3. Le lien fonctionne dans **toutes** les zones affichées : `description` du parcours,
   `essentiel`, `explication`, `aller_plus_loin`, `aide_echec`, `bilan`, et la `legende`
   d'une commande — exactement comme `lexique:`.
4. Ne pas créer de doublon de chemin : si un sujet a déjà sa fiche, on **renvoie** vers
   elle (`fiche:`), on ne recopie pas son contenu (même règle que le lexique et que
   l'en-tête d'`acces_services.py`).

Le test anti-lien-mort (ci-dessous) refuse tout `fiche:` qui ne pointe pas vers un
parcours chargé — un id fautif casse les tests, comme un lien `lexique:` mort.

## Tests — `tests/test_liens_fiches.py` (données, sans Qt)

- `pages_fiche` : page 0 = « Introduction » (titre présent), puis une page par étape,
  dans l'ordre, chaque page portant le titre de son étape ;
- jetons substitués dans chaque page quand ils sont fournis (aucun `__HOST__` résiduel) ;
- `fiche_en_markdown` reste exactement le `join` des pages (une seule vérité de rendu),
  reprend le titre du parcours et de chaque étape, et est pure (deux rendus identiques) ;
- **anti-lien-mort** : tout `fiche:` des parcours chargés pointe vers un `parcours_id`
  existant (mêmes zones balayées que le test lexique).

## Critères d'acceptation

- `pytest` vert (code 0) ; `python main.py --fake --smoke` → code 0.
- En `--fake`, cliquer un renvoi d'`acces_services` ouvre la fenêtre compagnon sur la
  bonne fiche (page d'introduction), sans quitter le parcours d'installation ; un second
  renvoi y bascule.
- Précédent / Suivant font défiler les étapes une à une ; Précédent est désactivé sur
  l'introduction, Suivant sur la dernière étape.
- La fenêtre n'exécute rien : ni bouton d'action, ni connexion.

## Hors périmètre (candidats pour la suite)

- Balayer les autres parcours (13/14…) pour y semer des liens `fiche:` — c'est le geste
  ci-dessus, à faire fiche par fiche.
- Liens **retour** fiche → parcours d'installation.
- Affordance déclarative « Guides liés » (un champ `guides` sur `Etape`/`Parcours`) si les
  liens inline ne suffisent pas à la découverte.
- Rendre la fiche réellement **exécutable** depuis la fenêtre (second moteur/SSH) : lourd
  et risqué, non retenu — la fenêtre reste un lecteur.
