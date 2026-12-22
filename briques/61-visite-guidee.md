# Brique 61 — Visite guidée illustrée (premier lancement)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (**00** : `MainWindow`, menu Aide, chaînage « premier lancement » déjà en
> place dans `main.py`).
>
> Besoin, discuté avec Yannis le 26/08/2026 : les options principales sont posées (jusqu'aux
> briques 59/60), et l'appli va bientôt être mise en ligne pour une phase de test avec retours
> d'utilisateurs externes. Un premier tutoriel aiderait un nouvel arrivant à repérer, page par
> page, les outils les plus importants. Une visite interactive qui pointerait vers les vrais
> widgets a été écartée en discussion (aucun mécanisme de ce genre n'existe, coût de
> construction disproportionné pour le besoin) au profit d'un **diaporama d'images** : une
> diapositive par page, image + légende, navigable au clic. **À réaliser après la brique 60**
> (organisation de Yannis, pas une dépendance technique — rien dans cette brique ne touche à la
> réplication distante).

## Principe

Un dialogue modal, une diapositive par page principale : image + titre + 2-3 phrases sur ses
outils clés. Navigation Précédent/Suivant + repère de position (même réflexe que `FenetreFiche`,
brique 42 : une notion à la fois, jamais un pavé). Suivant devient **Terminer** sur la dernière.

Aucun nouveau mécanisme de déclenchement : la visite se **chaîne** devant l'existant.
Aujourd'hui, `main.py` ouvre directement `open_first_run_settings` (message « Bienvenue » +
Réglages) quand `config.get("host")` est vide. Elle est remplacée par une nouvelle méthode qui
affiche d'abord le diaporama, puis enchaîne sur `open_first_run_settings` **inchangée** — que
l'utilisateur aille jusqu'au bout du diaporama ou ferme la fenêtre en cours de route (Échap,
croix), l'enchaînement a lieu tout pareil. Pas de nouvelle clé de config, pas de migration : le
critère « hôte vide » suffit, exactement comme aujourd'hui.

Rejouable à tout moment : entrée **« Revoir la visite guidée… »** dans le menu Aide (à côté de
« À propos », [ui/main_window.py:2109-2112](../ui/main_window.py#L2109)) — ouvre le même
diaporama seul, sans rouvrir les Réglages ensuite.

## Ce qui est livré

- **`assets/visite_guidee/`** (nouveau dossier) : une image par diapositive. Première fois que
  le projet embarque des images bitmap (jusqu'ici : émojis + QSS uniquement) — voir la note
  « Résolution du chemin » ci-dessous, ce n'est pas neutre pour l'empaquetage.
- **`core/fichiers_proteges.py`** : nouvelle fonction `chemin_ressource(*segments) -> str`,
  jumelle en lecture seule de `dossier_donnees()` déjà présente dans ce module
  ([core/fichiers_proteges.py:87-108](../core/fichiers_proteges.py#L87)) — même bibliothèque de
  motif dev/gelé, mais pour une ressource **embarquée en lecture seule** (une image) et non pour
  un dossier de données **utilisateur** à écrire, d'où une fonction séparée plutôt qu'un
  paramètre de plus sur `dossier_donnees()` :
  - non gelé : `_RACINE_PROJET` (déjà défini ligne 47 du même fichier) + segments ;
  - gelé, `sys._MEIPASS` présent (onefile) : sous ce dossier temporaire ;
  - gelé sans `_MEIPASS` (onedir) : à côté de l'exécutable.
  C'est le motif `resource_path` déjà écrit dans
  [common_styles.py:912-926](../common_styles.py#L912) pour l'icône de fenêtre, jamais
  généralisé (la brique 09 le signalait déjà comme « à réutiliser » pour les fixtures, ce qui
  n'a en fait jamais eu lieu — `core/fake_fixtures.FIXTURES_DIR` est resté un chemin nu, sans
  incidence puisque le mode fake est dev/smoke seulement, jamais embarqué). Le tutoriel est le
  premier besoin de résolution de ressource en **usage réel empaqueté** : `set_window_icon`
  retouchée pour déléguer à cette fonction plutôt que garder deux implémentations qui peuvent
  diverger.
- **`ui/visite_guidee.py`** (nouveau) :
  - `Diapositive` (dataclass) : `titre: str`, `texte: str`, `image: str = ""` (nom de fichier
    sous `assets/visite_guidee/`, résolu via `chemin_ressource`), `emoji: str = ""` (repli visuel
    si `image` est vide ou introuvable sur disque — jamais d'exception, jamais de diapositive
    à moitié construite) ;
  - `DIAPOSITIVES: list[Diapositive]` — contenu, voir plus bas ;
  - `TutorielDialog(QDialog)` : reçoit `parent` et une liste de diapositives (défaut
    `DIAPOSITIVES`), affiche image (ou emoji en grand si l'image manque) + titre + texte,
    boutons Précédent/Suivant/Terminer + repère « 3 / 8 ». Taille dans les mêmes eaux que les
    dialogues existants (`SettingsDialog` 520×560, `HistoriqueDialog` 760×520).
- **`ui/main_window.py`** :
  - `MainWindow.open_first_run_tour()` : `TutorielDialog(self).exec()` (résultat ignoré,
    accepté ou rejeté ne change rien), puis `self.open_first_run_settings()` — celle-ci ne
    bouge pas ;
  - une `QAction` « Revoir la visite guidée… » dans `help_menu`, juste avant « À propos »
    ([ui/main_window.py:2109](../ui/main_window.py#L2109)), qui fait
    `TutorielDialog(self).exec()` seule.
- **`main.py`** : un seul changement, ligne 99 —
  `QTimer.singleShot(0, window.open_first_run_settings)` devient
  `QTimer.singleShot(0, window.open_first_run_tour)`. Reste sous `if not args.smoke` : le
  premier lancement continue de ne rien afficher en `--smoke`.

**Aucune commande serveur.** Le dialogue n'exécute rien en SSH — pas de fixture à ajouter dans
`fake_fixtures.py`, pas de nouvelle entrée `FakeSshService`. En `--fake`, la visite s'affiche
exactement dans les mêmes conditions qu'en usage réel (hôte vide dans `config.json`).

## Contenu initial (donnée — ajustable sans toucher au moteur)

Une diapositive par page de la barre latérale, indicatif — **rien n'oblige à couvrir les 13
pages dès cette brique** ; en ajouter, en retirer ou en réordonner ensuite est un changement de
donnée pure, comme les parcours (`parcours/*.py`) :

Accueil · Tableau de bord · App' (Nextcloud/Postgres/Mes services) · Sauvegardes · Restauration
· Mises à jour · Santé serveur · Dépannage · Audit · Sécurité · Installation & guides · Console
· Logs.

Pour la réalisation, un sous-ensemble cohérent (4 à 6 diapositives sur les pages les plus
utilisées — Accueil, Tableau de bord, App', Sauvegardes, Mises à jour par exemple) est un livrable
V1 acceptable ; le reste peut suivre plus tard, en pure donnée. Les images elles-mêmes (capture
en `--fake` ou schéma simple) sont un travail de contenu à part, à fournir au moment d'écrire
`DIAPOSITIVES` — tant qu'un fichier manque, `emoji` (repris des icônes déjà utilisées dans la
barre latérale, [ui/main_window.py:211-226](../ui/main_window.py#L211)) prend le relais, donc
rien n'empêche de livrer le moteur avant que toutes les images existent.

## Tests — `tests/test_visite_guidee.py` (données/logique, sans Qt)

- `DIAPOSITIVES` non vide, chaque diapositive a un `titre` et un `texte` non vides (une
  diapositive muette serait une régression silencieuse) ;
- `chemin_ressource` : non gelé → chemin sous la racine du projet (comme `_RACINE_PROJET`) ;
  gelé avec `_MEIPASS` simulé (monkeypatch, même recette que
  `test_dossier_donnees_gele_windows`, [tests/test_fichiers_proteges.py:121](../tests/test_fichiers_proteges.py#L121))
  → chemin sous ce dossier ; gelé sans `_MEIPASS` → à côté de l'exécutable simulé.

## Critères d'acceptation

- `pytest` vert (code 0) ; `python main.py --fake --smoke` → code 0 (chaînage premier lancement
  toujours sauté en `--smoke`, comme aujourd'hui).
- `--fake` manuel, `config.json` avec `host` vide : au lancement, le diaporama s'affiche AVANT
  le message « Bienvenue » ; Précédent désactivé sur la première diapositive, le bouton devient
  « Terminer » sur la dernière ; fermer la fenêtre en cours de route (croix ou Échap) enchaîne
  quand même sur « Bienvenue » puis les Réglages, sans rien bloquer.
- Menu Aide → « Revoir la visite guidée… » réaffiche le diaporama à tout moment (hôte déjà
  renseigné ou non), sans rouvrir les Réglages à la fin.
- Une diapositive dont l'image déclarée est absente du disque s'affiche quand même (emoji +
  titre + texte), sans exception.
- Commit « Brique 61 : visite guidée illustrée ».

## Hors périmètre

- Visite interactive qui pointerait vers les vrais widgets de chaque page (option écartée en
  discussion le 26/08/2026 — coût disproportionné, voir l'échange qui précède cette brique).
- Bouton « Aller à cette page » depuis une diapositive.
- Production exhaustive des images pour les 13 pages (voir « Contenu initial » — un sous-ensemble
  suffit pour cette brique).
- Détection automatique d'une diapositive devenue obsolète après un changement d'UI : risque
  connu et assumé, même famille que le piège des fixtures qui dérivent de la réalité (CLAUDE.md)
  — à la charge de qui change une page d'y repenser, pas d'un mécanisme.
- Empaquetage PyInstaller lui-même (`build.ps1`, `--add-data`) : non commencé dans ce projet à ce
  jour ; `chemin_ressource` le rend possible le moment venu, sans l'anticiper ici.
