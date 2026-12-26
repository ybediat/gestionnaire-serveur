# Brique 60 — Réplication distante par source

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend de la **59** (mécanisme de réplication vers un second serveur, réglage global) et
> de la **17** (registre `backup_sources.json`, `SourceSauvegarde`).
>
> Besoin utilisateur : la brique 59 réplique **tout ou rien**. Yannis veut pouvoir ne
> doubler que ce qui compte vraiment (son logiciel métier) sans forcément répliquer
> Nextcloud ou listmonk — décidé en discussion comme une **marche volontairement séparée**
> de la 59, pour livrer le mécanisme de base d'abord.

## Principe

Une case supplémentaire par source, au même niveau que celles qui existent déjà
(maintenance ?, archive ?, base ?) sur `SourceSauvegarde`. Le push (cron et bouton manuel)
ne réplique plus la destination entière, mais seulement les fichiers produits par les
sources cochées.

## Modèle (`core/backup_sources.py`)

```python
@dataclass
class SourceSauvegarde:
    ...
    copie_distante: bool = False   # nouveau champ, même famille que `auto`
```

## Migration

Un profil qui avait déjà `backup_remote_enabled=True` (brique 59) répliquait tout : pour
ne rien changer silencieusement à ce qui part déjà chez B, la migration de
`backup_sources.json` initialise `copie_distante=True` sur **toutes les sources
existantes** au premier chargement après cette brique (même esprit que les migrations déjà
faites par ce registre depuis la 17). Les sources créées **après** repartent à `False` —
désormais un choix explicite, plus un défaut hérité.

## Retouches

- `modules/backups.py`, `_SourceForm` : case à cocher « Répliquer aussi vers le second
  serveur », visible seulement si `backup_remote_enabled` (sinon la case n'a pas de sens —
  cohérent avec le principe de la 59 : le réglage global reste le seul interrupteur
  général, ceci n'est qu'un filtre en dessous).
- `core/backup_distant.py` (brique 59) : `build_push_cmd` prend désormais une **liste de
  fichiers** (ceux des sources avec `copie_distante=True` déjà produits dans la destination
  active) plutôt que le dossier entier — `rsync --files-from=-` ou une liste d'arguments,
  au choix de l'implémentation, tant que les fichiers hors périmètre ne sont jamais lus.
- `modules/planificateur.py` : le bloc de push du script cron (posé par la 59) résout la
  liste à partir de `backup_sources.json` au lieu de la destination entière.

## Tests

- Migration : sources existantes → `copie_distante=True` après upgrade si le réglage
  global était actif ; nouvelle source → `False`.
- Construction de la liste de fichiers à pousser : ne retient que les sources cochées,
  ignore les fichiers d'une source non cochée même s'ils sont dans le même dossier.

## Critères d'acceptation

- `pytest` vert, `--fake --smoke` code 0.
- `--fake` manuel : décocher la réplication distante sur une source retire ses fichiers du
  prochain push (cron simulé et bouton manuel), sans toucher aux autres sources ni à la
  destination locale.

## Hors périmètre

- Tout ce qui est déjà hors périmètre de la 59 (disque distant, plusieurs seconds
  serveurs, pull, alerte Audit dédiée).
