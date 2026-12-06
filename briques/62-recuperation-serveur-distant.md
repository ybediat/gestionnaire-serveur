# Brique 62 — Récupération depuis le second serveur

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend des briques **59** et **60** (réalisées le 26 et le 27/08/2026 — réplication
> hors-site vers un second serveur B, globale puis par source), et de la **20**
> (Restauration, dont cette brique ne touche **aucune** des garde-fous).
>
> Besoin : une fois la réplication (59/60) en place, comment **récupérer** ce qui a été
> poussé sur B ? Décidé en discussion avec Yannis : pas un « comment faire à la main »
> écrit à la fin du parcours — deux cas très différents, deux réponses différentes.

## Les deux cas, et pourquoi ils ne se traitent pas pareil

**A est vivant** (copie locale perdue ou corrompue, ou simple vérification que B a bien
ce qu'il faut) : le compte restreint créé par la 59 doit déjà pouvoir **écrire** sur B
pour recevoir le push (`rrsync` sans l'option `-ro`, lecture seule, qui interdirait
justement le push) — un compte qui peut écrire dans un dossier peut, avec la même clé,
**le lire**. Aucun nouveau secret, aucune nouvelle clé, aucun nouveau réglage : juste la
commande inverse de `build_push_cmd`, avec la même `CibleDistante`.

**A est mort et reconstruit de zéro** : la clé qui vivait dans `~/.backup-distant/` sur
l'ancien A a disparu avec lui. Rien à inventer ici non plus : `compte_distant` (parcours
`sauvegarde_distante`) est déjà rejouable — sa description le dit explicitement,
« l'écriture de `authorized_keys` REMPLACE plutôt qu'elle n'ajoute ». Rejouer le parcours
sur le serveur reconstruit régénère une clé et la réautorise sur B, **sans toucher au
compte ni au contenu déjà reçu**. Le geste qui manque n'est donc pas une commande à taper
à la main, c'est un **rappel au bon moment** dans les deux endroits qui orchestrent déjà
une reconstruction (fiche 51, reconstruction automatique 52) — voir §"Sinistre".

Dans les deux cas, **cette brique ne restaure rien** : elle ne fait que rapatrier des
fichiers dans la destination locale. La Restauration proprement dite (brique 20 et ses
jumelles 49/50/58) reste strictement inchangée, avec toutes ses garde-fous (clic explicite,
sauvegarde de sécurité, double confirmation) — une fois les fichiers rapatriés, elle ne
sait même pas d'où ils viennent.

## `core/backup_distant.py` — deux fonctions pures de plus

```python
def build_list_cmd(cible: CibleDistante) -> str:
    """rsync -e "ssh -i <clé> -p <port> ..." --list-only <user>@<host>:<dir>/
    Lecture seule : aucun fichier ne bouge. Confirmé par `rrsync` sans -ro
    (même confinement que le push, juste un autre verbe rsync)."""

def build_pull_cmd(cible: CibleDistante, dest_dir: str, sous_dossier: str | None = None) -> str:
    """rsync -e "ssh -i <clé> -p <port> ..." -az --no-perms --ignore-existing \
       <user>@<host>:<dir>[/<sous_dossier>]/ <dest_dir>[/<sous_dossier>]/
    JAMAIS --delete (comme le push). `--ignore-existing` EN PLUS, spécifique
    au sens pull : ne jamais écraser un fichier déjà présent en local — le pull
    est aussi strictement additif que le push l'est déjà côté B."""
```

`sous_dossier` correspond à un `source.id` (même arborescence que `dossiers_a_repliquer`
de la 60, `<dir>/<id>/`) : `None` récupère tout ce que B a reçu, y compris l'historique
de sources dont la case « Répliquer aussi » a depuis été décochée — le push et le pull ne
répondent pas à la même question (« quoi répliquer à l'avenir » contre « qu'est-ce qui
existe pour de vrai »), donc le pull ne filtre jamais par `copie_distante` actuel.

## `modules/disque.py` — carte « Copie hors-site », deux contrôles de plus

À côté de « Pousser maintenant » (59) :

- **« Voir le contenu du second serveur »** : lance `build_list_cmd`, affiche le résultat
  (une `StreamConsole` ou une simple boîte de texte). **Pas de `confirm_action`** — lecture
  seule, comme le Scanner de la brique 10 ne demande pas de confirmation.
- **« Récupérer depuis le second serveur »** : `confirm_action` (même niveau que
  « Pousser maintenant », pas plus — ce n'est pas une restauration, voir §"Les deux cas"),
  `run_async(build_pull_cmd(...))`, puis `services.evenement("sauvegarde_distante", …)` —
  même contrat que la poussée manuelle (le push du cron, lui, ne trace toujours rien côté
  appli, note déjà actée par la 59 : pas de callback vivant pour un cron).
- Les deux sont actifs dès que `cible_distante(config)` n'est pas `None` — **indépendamment**
  de `_dossiers_hors_site()` : contrairement au bouton « Pousser », qui n'a de sens que s'il
  existe au moins une source cochée, récupérer doit rester possible même si plus aucune
  source n'est cochée aujourd'hui (l'historique sur B, lui, ne disparaît jamais).

## `modules/restauration.py` — un pointeur, pas une logique nouvelle

Quand le fichier attendu par une restauration est absent localement **et** que
`cible_distante(config)` est configurée : un texte (pas un bouton, cohérent avec la ligne
déjà tracée par la 53 pour `couverture_sauvegardes` — un rappel textuel suffit) renvoie
vers l'onglet Destination. Aucune anticipation automatique du pull depuis la page
Restauration : le rapatriement reste un geste **à part**, avant, jamais fondu dans le
clic de restauration lui-même.

## Sinistre — brancher, ne pas dupliquer

- **`parcours/reprise_sinistre.py`** (fiche 51) : un paragraphe, à l'endroit où la fiche
  parle déjà de reconnecter le disque de sauvegarde — « si vous aviez une réplication vers
  un second serveur (brique 59), rejouez le parcours *Sauvegarde vers un second serveur* :
  il régénère une clé et la réautorise sur B sans rien perdre de ce qui y est déjà, puis
  utilisez *Récupérer depuis le second serveur* (page Sauvegardes → Destination) ». Aucune
  nouvelle commande dans ce fichier : un lien vers un parcours et un bouton qui existent déjà.
- **Reconstruction automatique (brique 52)** : garde supplémentaire dans
  `verifier_serveur_vide`/l'écran de préparation — si `backup_remote_host` est rempli
  (un lien existait sur l'ancien serveur) mais que la clé locale
  (`backup_remote_key_path`, ou `~/.backup-distant/id_backup` si ce réglage est vide) est
  absente sur LE SERVEUR ACTUEL, afficher un message dirigeant vers le parcours **avant**
  de continuer — jamais de tentative silencieuse de pull avec une clé qui n'existe plus.
  Cohérent avec le principe déjà en place de la 52 : une garde qui **refuse et explique**,
  elle n'avertit pas après coup.

## Fixtures (mode `--fake`)

`rsync -e .*--list-only` (sortie : une poignée de noms de fichiers factices, `fichier:`
dans `fixtures/`) ; `rsync -e .*--ignore-existing` (exit 0). Aucune nouvelle commande
destructive, donc aucun nouveau garde-fou de complétude à part ceux déjà couverts par la 59.

## Tests — extension de `tests/test_backup_distant.py`

- `build_list_cmd`/`build_pull_cmd` : jamais `--delete` ni `--remove-source-files` ;
  `build_pull_cmd` contient toujours `--ignore-existing` ; bon sens (remote → local, pas
  l'inverse) ; `sous_dossier` correctement ajouté des deux côtés ou absent des deux quand
  `None`.
- `modules/disque.py` (script Qt hors-écran, comme la 56) : les deux boutons désactivés si
  `cible_distante` est `None` ; « Récupérer » actif même sans source cochée pour le push.
- Reconstruction (52) : la garde se déclenche quand `backup_remote_host` est rempli et la
  clé absente sur le serveur courant ; absente/passive sinon.

## Critères d'acceptation

- `pytest` vert, `python main.py --fake --smoke` code 0.
- `--fake` manuel : « Voir le contenu » affiche une sortie sans rien demander à confirmer ;
  « Récupérer » demande confirmation puis rapatrie (fake) sans jamais proposer `--delete` ;
  décocher toutes les sources de la page Sources laisse « Récupérer » actif alors que
  « Pousser maintenant » se grise.

## Hors périmètre

- Toute automatisation de la récupération (cron, déclenchement à la connexion…) — le
  rapatriement suit la même règle que la restauration elle-même : clic explicite, jamais
  un déclenchement caché.
- Reconstruire `backup_sources.json` à partir du contenu observé sur B (utile si le
  registre local a lui aussi disparu) — piste future, hors périmètre ici : la liste
  (`build_list_cmd`) donne déjà de quoi le faire à l'œil en attendant.
- Interface de navigation fichier par fichier sur B (choisir une date précise à récupérer) —
  le pull reste volontairement grossier (tout, ou un dossier de source entier).
