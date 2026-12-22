# Brique 38 — Page App' unifiée (onglets)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend des briques **03 Nextcloud**, **07 Mes services** et **21 Postgres**.
> Seconde refonte de simplification de la barre latérale (« une seule entrée par sujet »),
> dans la continuité de la brique 37.
>
> Problème constaté : trois entrées de la barre latérale (« Nextcloud », « Postgres », « Mes services »)
> traitent toutes de la gestion des programmes et bases de données hébergés sur le serveur,
> découpées selon l'ordre chronologique de construction des briques et non selon l'intention
> utilisateur. Pour un logiciel pédagogique : une entrée = un sujet.

## Principe

**Une seule entrée « App' »** dans la barre latérale, composée de trois onglets (le bandeau d'état applicatif a été retiré le 01/10/2026 : Nextcloud et Postgres ne sont plus que des options parmi d'autres) qui regroupent la gestion des logiciels. Les trois modules existants **ne bougent pas** : leurs pages, testées et éprouvées, sont simplement **montées comme onglets** par un module composite `modules/apps.py`.

```
App'
├─ [bandeau d'état : conteneurs cibles / santé globale / accès rapide]
├─ Onglet « Nextcloud »          ← page de la brique 03
├─ Onglet « Postgres »           ← page de la brique 21
└─ Onglet « Mes services »       ← page de la brique 07
```

Le bandeau synthétise l'état des applications en un coup d'œil :
- **Nextcloud** : état du conteneur et indicateur de mode maintenance (normal / ⚠ maintenance) ;
- **Postgres** : état du conteneur et indicateur de cluster (actif / déconnecté) ;
- **Mes services** : nombre de services personnalisés déclarés et actifs dans `services.json`.

Pour préserver la compatibilité avec le reste de l'application, l'API `open_page("nextcloud")`, `open_page("postgres")` et `open_page("services")` continue de fonctionner en redirigeant automatiquement vers la page `apps` avec le paramètre `onglet` approprié.

## À livrer

### 1. `modules/apps.py` — `get_page()` → `PageDef("apps", "App'", 30, …)`

1. **Composition** : construire les trois onglets à la création (pas de chargement paresseux pour garantir la couverture du smoke test) en appelant :
   - `modules.nextcloud.get_page().factory(services)`
   - `modules.postgres.get_page().factory(services)`
   - `modules.services.get_page().factory(services)`
   Import défensif : si un module est absent, l'onglet correspondant n'est pas monté.
2. **Bandeau d'état applicatif** (au-dessus des onglets) : trois résumés légers avec `pastille` de `ui/helpers.py`.
3. **`set_params(onglet=...)`** : sélectionne l'onglet désigné (`nextcloud`, `postgres`, `services` / `mes_services`).
4. **Rafraîchissement** : au changement d'onglet, appeler la méthode `refresh()` de la page montrée si elle en expose une (`getattr(widget, "refresh", None)`).

### 2. `ui/main_window.py` — registre et alias de navigation

1. **Registre `MODULE_IDS`** : remplacer `"nextcloud"`, `"postgres"` et `"services"` par `"apps"` (positionné à l'ancien emplacement de `"nextcloud"` pour préserver la cohérence de la barre latérale).
2. **Redirection d'alias `_open_page`** : intercepter les identifiants historiques (`"nextcloud"`, `"postgres"`, `"services"`) et rediriger vers `_open_page("apps", onglet=...)`.

## Fixtures (mode `--fake`)

Aucune nouvelle fixture nécessaire : les trois pages embarquées continuent d'utiliser leurs fixtures existantes (`occ_status.json`, `pg_apercu.txt`, `services.example.json`). Le smoke test valide mécaniquement l'assemblage complet des trois sous-pages.

## Tests — `tests/test_apps.py` (sans Qt)

- **Instanciation composite** : vérification que la page `apps` instancie et regroupe correctement ses sous-modules.
- **Support `set_params`** : sélection automatique de l'onglet selon la valeur passée (`nextcloud`, `postgres`, `services`).
- **Gestion des alias `open_page`** : redirection de `"nextcloud"`, `"postgres"` et `"services"` vers l'onglet correspondant.

## Critères d'acceptation

- `pytest` vert (code 0) ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel :
  - Une seule entrée « App' » dans la barre latérale à la place de Nextcloud, Postgres et Mes services.
  - Trois onglets peuplés et entièrement fonctionnels (« Nextcloud », « Postgres », « Mes services »).
  - La navigation directe vers un onglet spécifique via `open_page("apps", onglet="postgres")` fonctionne.
- Mettre à jour l'arborescence dans `CLAUDE.md` et ajouter la ligne Brique 38 dans `PLAN.md`.

## Hors périmètre

- Fusionner le code source de `modules/nextcloud.py`, `modules/postgres.py` et `modules/services.py` dans un seul fichier monolithique (la composition conserve l'isolation et les tests).
- Modifier le comportement interne ou les fonctionnalités des sous-pages Nextcloud, Postgres ou Mes services.
