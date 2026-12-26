# Brique 34 — Support pédagogique de l'assistant d'installation

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend de la brique **12** (moteur de parcours) et retouche `modules/installation.py`
> et `core/parcours.py`. Les parcours existants (`parcours/*.py`) continuent de
> fonctionner **sans aucune modification** : la compatibilité ascendante est un critère
> d'acceptation, pas un vœu.
>
> Besoin : l'assistant fonctionne, mais son support est austère — l'explication d'une
> étape est un bloc markdown unique où tout est au même niveau. Le débutant lit un mur
> de texte, l'averti saute tout. Cette brique donne au moteur et à la page les **champs
> et l'affichage** d'une pédagogie par couches (« l'essentiel », « en détail », « pour
> aller plus loin »), sans toucher au **contenu** des parcours : le contenu migrera
> parcours par parcours, plus tard, dans ce nouveau format.

## Principe

Quatre moments pédagogiques, chacun porté par un champ **optionnel** du modèle :

1. **Avant d'agir** : une explication à trois niveaux — l'essentiel toujours visible,
   le détail repliable, le « pour aller plus loin » replié par défaut.
2. **La commande elle-même** : chaque commande peut porter une légende d'une ligne
   (« ce qu'elle fait »), et un bouton copier invite à la taper soi-même dans un
   terminal — l'appli sait exécuter, mais la pédagogie active consiste à proposer
   de le faire à la main.
3. **Après un échec** : un texte « si ça échoue » (causes fréquentes, comment
   vérifier) affiché **uniquement** quand l'étape passe en rouge — le pire moment
   pour un débutant devient un moment d'apprentissage.
4. **Après une réussite** : un court « ce qui vient de se passer » affiché quand
   l'étape passe au vert — le moment où l'attention est disponible pour ancrer.

Règle de ton (déjà arrêtée pour la brique 29, généralisée ici) : les risques sont
dits **une fois, sans dramatiser**.

## À livrer

### 1. `core/parcours.py` — extension du modèle (compatible)

```python
@dataclass(frozen=True)
class Commande:
    shell: str
    timeout: int = 120
    legende: str = ""            # NOUVEAU : une ligne, « ce que fait cette commande »

@dataclass(frozen=True)
class Etape:
    # ... champs existants inchangés ...
    explication: str             # devient « le détail » (niveau 2) — sens inchangé
    essentiel: str = ""          # NOUVEAU : 2-4 phrases, le pourquoi, toujours visible
    aller_plus_loin: str = ""    # NOUVEAU : markdown replié par défaut
    aide_echec: str = ""         # NOUVEAU : markdown, affiché seulement sur ECHOUEE
    bilan: str = ""              # NOUVEAU : markdown, affiché sur REUSSIE/DEJA_FAIT
    section: str = ""            # NOUVEAU : titre de chapitre dans la liste des étapes
```

- **Compatibilité** : tous les nouveaux champs ont un défaut vide. Un parcours
  existant, sans aucun de ces champs, s'affiche **exactement comme aujourd'hui**
  (voir §3). Ne pas migrer le contenu des parcours dans cette brique.
- **Substitutions** : les jetons `__USER__`, `__HOST__`, `__STACKS_DIR__`,
  `__BACKUP_DIR__`, `__ALEA__` s'appliquent aux nouveaux champs texte
  (`essentiel`, `aller_plus_loin`, `aide_echec`, `bilan`, `legende`) comme ils
  s'appliquent déjà à `explication` — même mécanisme, même moment.
- `section` est purement décoratif : il ne participe ni aux états, ni aux
  `requiert`, ni à l'enchaînement. Une étape sans `section` appartient au
  chapitre de l'étape précédente (ou à aucun).

### 2. `modules/installation.py` — colonne de détail par cartes

Remplacer le `QTextBrowser` unique de l'explication par un empilement **dans une
zone défilante** (l'ensemble peut dépasser l'écran une fois tout déplié) :

- **L'essentiel** : texte toujours visible, en tête, jamais repliable. Si
  `essentiel` est vide → ne rien afficher (pas de carte vide).
- **En détail** : `CarteRepliable` (elle existe dans `ui/helpers.py` — ne pas en
  créer une autre) contenant `explication`, **dépliée** par défaut. Si `essentiel`
  est vide (parcours non migré), `explication` s'affiche directement, sans carte
  repliable : c'est l'affichage actuel, conservé à l'identique.
- **Pour aller plus loin** : `CarteRepliable` **repliée** par défaut. Absente si
  le champ est vide.
- **Commandes** : conserver le bloc monospace, mais chaque commande dont la
  `legende` est non vide affiche sa légende dessous (couleur
  `COLORS["text_secondary"]`, jamais en monospace — on distingue d'un coup d'œil
  ce qui s'exécute de ce qui se lit). Ajouter un `bouton_copier` (`ui/helpers.py`)
  qui copie **les commandes seules** (telles qu'affichées, après substitution,
  sans les légendes) — jamais de mot de passe dedans par construction : le `-S`
  réécrit n'y figure pas, on copie la forme « humaine » avec `sudo` simple.
- **Si ça échoue** : carte visible **uniquement** quand l'état de l'étape est
  `ECHOUEE` et que `aide_echec` est non vide (couleur d'accent `COLORS["danger"]`
  pour la bordure ou le titre, pas pour le texte).
- **Ce qui s'est passé** : carte visible quand l'état est `REUSSIE` ou
  `DEJA_FAIT` et que `bilan` est non vide. Sur `DEJA_FAIT`, préfixer d'une ligne
  du genre « Déjà en place sur ce serveur — pour mémoire : ».

Les deux cartes d'état (échec/bilan) suivent `etat_change` : elles apparaissent
et disparaissent quand l'état change, y compris pendant un enchaînement.

### 3. `modules/installation.py` — liste des étapes par chapitres

Dans la colonne de gauche, insérer avant chaque étape dont `section` est non vide
un **item d'en-tête** : non sélectionnable (`Qt.NoItemFlags`), style discret
(`COLORS["text_secondary"]`, petites capitales ou gras léger). Adapter les
correspondances ligne ↔ étape (`_etape_par_ligne`, `_selectionner`) qui supposent
aujourd'hui `row == index de l'étape` — c'est le vrai travail de ce point, le
rendu est trivial.

### 4. `modules/installation.py` — replier la zone haute après connexion

La zone « connexion cible + sélecteur de parcours » occupe 210 px en permanence
alors qu'elle ne sert qu'au début. Une fois **toutes les cibles requises
connectées** (`is_connected()`), la remplacer par une ligne de résumé :
« Connecté à `user@host` — parcours : *Titre* », avec un bouton « Modifier… » qui
ré-affiche la zone complète. Toute la place gagnée revient à la colonne
pédagogique. Points d'attention :

- la zone se ré-affiche d'elle-même si la connexion tombe (`state_changed`) ;
- en multicible (réplica), le résumé mentionne les deux serveurs ;
- aucun état n'est perdu : replier/déplier ne reconstruit ni le moteur ni la liste.

## Mode `--fake`

Aucune nouvelle commande serveur : rien à ajouter aux fixtures. Pour que la page
reste **pleinement démontrable**, enrichir le parcours `demo.py` — c'est sa raison
d'être (documentation vivante du format) et il n'est **pas** un « contenu » gelé :

- étape 1 : ajouter `essentiel` et `aller_plus_loin` (qui expliquent… le principe
  des trois niveaux — le format se documente lui-même) ;
- étape 2 (htop) : `legende` sur la commande, `aide_echec` (« pas de réseau ?
  dépôt indisponible ? »), `bilan` ;
- étapes 2 et suivantes : deux `section` pour montrer les chapitres.

Le `--fake --smoke` couvre ainsi la construction des cartes, des en-têtes de
chapitre et du résumé de connexion.

## Tests — compléter `tests/test_parcours.py` (sans Qt)

- **Compatibilité** : une `Etape` construite avec les seuls champs de la brique 12
  se crée sans erreur, tous les nouveaux champs vides.
- **Substitutions** : les jetons sont remplacés dans `essentiel`,
  `aller_plus_loin`, `aide_echec`, `bilan` et `legende` ; `__ALEA__` y est le
  même que dans `shell` pour une même étape.
- **Garde-fous globaux étendus à tous les parcours chargés** :
  - les nouveaux champs texte ne contiennent aucune commande interdite (mêmes
    motifs que le garde-fou existant — un « pour aller plus loin » qui suggère
    `rm -r` serait pire qu'une commande, puisqu'il invite à la taper) ;
  - une `legende` tient sur une ligne (pas de `\n`).
- Pas de test de widgets Qt (convention du projet) : le rendu des cartes est
  couvert par `--fake --smoke` et l'œil.

## Critères d'acceptation

- `pytest` vert (code 0) ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel : le parcours Démonstration montre les trois niveaux (essentiel
  visible, détail déplié, « pour aller plus loin » replié) ; la légende s'affiche
  sous la commande de l'étape 2 ; le bouton copier copie la commande « humaine » ;
  les chapitres apparaissent dans la liste ; après « Se connecter », la zone haute
  se replie en résumé et « Modifier… » la rouvre.
- Un parcours **non migré** (`base_saine`, `docker_apps`, `postgresql`…)
  s'affiche à l'identique d'avant la brique : aucune carte vide, aucune régression.
- La carte « Si ça échoue » n'apparaît que sur une étape `ECHOUEE` ; « Ce qui
  s'est passé » que sur `REUSSIE`/`DEJA_FAIT`.
- `PLAN.md` : ligne 34 passée à « ✅ faite ».

## Hors périmètre

- La **migration du contenu** des parcours 13/14/19 (et futurs 27-29) vers les
  nouveaux champs : elle se fera parcours par parcours, avec un vrai travail
  d'écriture, hors de cette brique.
- Le **lexique cliquable** (termes techniques → définitions) : brique **35**.
- Toute modification du séquencement du moteur (états, enchaînement, sudo) : cette
  brique n'ajoute que de l'affichage et des champs de texte.
