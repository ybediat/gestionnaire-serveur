# Brique 37 — Page Sauvegardes unifiée (onglets)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend des briques **04**, **10**, **15** et de la **36 Rotation unique** (le panneau
> Rotation doit déjà vivre sur la page Sauvegardes auto pour que le rangement ait un sens).
> Seconde moitié de la refonte « une seule histoire de sauvegardes ».
>
> Problème constaté : trois entrées de la barre latérale (« Sauvegardes », « Disque de
> sauvegarde », « Sauvegardes auto ») racontent le même sujet, découpé selon l'ordre de
> construction des briques et non selon les questions de l'utilisateur. Pour un logiciel
> pédagogique : une entrée = un sujet.

## Principe

**Une seule entrée « Sauvegardes »**, composée d'un bandeau d'état et de trois onglets qui
suivent le récit. Les trois modules existants **ne bougent pas** : leurs pages, testées et
éprouvées, sont simplement **montées comme onglets** par un module composite. La
**Restauration reste une page séparée** — c'est un choix de sûreté de la brique 20, on n'y
touche pas.

```
Sauvegardes
├─ [bandeau d'état : où / dernier exemplaire / automatisation]
├─ Onglet « Sauvegarder & historique »      ← page de la brique 04 (+17, +30)
├─ Onglet « Automatisation & rotation »     ← page de la brique 15 (+36)
└─ Onglet « Destination (disque) »          ← page de la brique 10
```

Le bandeau répond d'un coup d'œil aux trois questions :

- **Où ?** — via `destination_sauvegarde(config)` (fonction pure de la brique 10) :
  « Interne (/mnt/backup) » / « Disque externe chiffré » / « ⚠ Disque externe NON
  CHIFFRÉ » (niveau `warning` dans ce dernier cas) ;
- **Dernier exemplaire ?** — le texte déjà poussé sur le chip d'accueil `backups` ;
- **Automatisation ?** — le texte déjà poussé sur le chip `auto_backup`.

Pour les deux derniers, **aucune nouvelle plomberie** : le composite passe aux pages un
`AppServices` décoré (`dataclasses.replace(services, set_status_chip=…)`) qui intercepte
les chips `backups` et `auto_backup` pour mettre à jour le bandeau, **puis transmet** au
vrai `set_status_chip` — l'accueil ne change pas d'un pixel.

## À livrer

### `modules/sauvegardes.py` — `get_page()` → `PageDef("sauvegardes", "Sauvegardes", 40, …)`

1. **Composition** : construire les trois onglets **à la création** (pas de chargement
   paresseux : le smoke test doit tout construire) en appelant
   `modules.backups.get_page().factory(services_decores)`, idem `planificateur` et
   `disque`. Import défensif : un module absent → onglet absent, la page vit avec ce
   qu'elle a (même esprit que le registre de `main_window`).
2. **Bandeau d'état** (au-dessus des onglets) : trois lignes avec `pastille` de
   `ui/helpers.py` (couleurs GUSH, jamais en dur). La ligne « Où ? » se recalcule à
   l'affichage de la page et à chaque changement d'onglet — `destination_sauvegarde` lit
   la config, aucun SSH. Ajouter un lien discret « Restaurer une sauvegarde → » qui appelle
   `services.open_page("restauration")` (`page_exists` d'abord), pour fermer le récit.
3. **Fonctions pures** (testables) : `ligne_destination(destination) -> tuple[str, str]`
   (texte, niveau) et le petit état du bandeau (dernier texte reçu par chip, valeurs par
   défaut « pas encore d'information » tant qu'aucun chip n'est passé).
4. **`set_params(onglet=...)`** : sélectionne l'onglet nommé (`historique` /
   `automatisation` / `destination`) — le mécanisme `open_page(page_id, **params)` de
   `main_window` l'appelle déjà si présent. Personne ne s'en sert aujourd'hui : c'est la
   porte pour plus tard (parcours, dépannage).
5. **Rafraîchissement** : au changement d'onglet, appeler la méthode de rafraîchissement
   de la page montrée si elle en expose une (`getattr` défensif) — vérifier d'abord si les
   pages se rafraîchissent déjà via leur `showEvent`, auquel cas ne rien ajouter.

### `ui/main_window.py` — registre

Dans `MODULE_IDS`, remplacer `"backups"`, `"disque"`, `"planificateur"` par
`"sauvegardes"` (à la place de `"backups"`, pour garder l'ordre de la barre). Les trois
modules conservent leur `get_page` — inoffensif hors registre, et les tests continuent de
les importer. C'est la **seule** retouche hors du nouveau module.

### Événements et chips — rien à faire, à vérifier

Les pages embarquées continuent d'émettre leurs événements (brique 24) et leurs chips avec
leurs identifiants historiques (`backups`, `auto_backup`) : l'historique et l'accueil
restent cohérents avec le passé. Le composite n'émet rien lui-même.

## Fixtures (mode `--fake`)

Aucune nouvelle : les trois pages embarquées consomment leurs fixtures existantes. La
valeur du smoke **augmente** mécaniquement — les trois pages sont désormais construites
dans une seule, avec le bandeau et les services décorés par-dessus.

## Tests — `tests/test_sauvegardes.py` (sans Qt)

- `ligne_destination` : interne / externe chiffré / externe clair → texte et niveau
  attendus (le ⚠ n'apparaît que pour le clair).
- État du bandeau : valeurs par défaut avant tout chip ; un chip `backups` puis
  `auto_backup` mettent à jour la bonne ligne ; un chip inconnu (`sante`…) passe au
  travers sans effet sur le bandeau.
- Le décorateur de services **transmet toujours** au `set_status_chip` d'origine
  (interceptés ou non) et laisse les autres champs (`ssh`, `evenement`…) intacts.

## Critères d'acceptation

- `pytest` vert (code 0) ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel : une seule entrée « Sauvegardes » dans la barre ; trois onglets
  peuplés et fonctionnels (historique, installation de la planification, scan des
  disques) ; le bandeau reflète la destination et se met à jour après un listing ;
  les chips de l'accueil sont identiques à avant la brique ; « Restaurer une
  sauvegarde → » ouvre la page Restauration.
- Mettre à jour l'arborescence de `CLAUDE.md` (nouveau module) et passer la ligne 37 de
  `PLAN.md` à « ✅ faite ».

## Hors périmètre

- Fusionner le code des trois modules en un fichier (la composition suffit ; on garde
  l'historique et les tests tels quels).
- Toucher à la page Restauration ou l'intégrer aux onglets (refus : brique 20).
- Déplacer d'autres panneaux entre pages (la rotation l'a été par la brique 36).
- Un bandeau « temps réel » (SSH dédié) : il reflète ce que les pages savent déjà.
