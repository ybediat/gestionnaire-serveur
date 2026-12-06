# Brique 76 — Lisibilité des courbes de supervision

> Demandée par Yannis le 27/09/2026, juste après la 75 : « on a travaillé aux données de la
> page de supervision, est-ce qu'on pourrait travailler à la présentation ? »

## Pourquoi

Deux défauts remontés sur l'onglet Supervision du tableau de bord (brique 75) :

1. **Aucun axe de temps** : les courbes espaçaient leurs points par INDEX, à intervalle
   régulier — un trou (l'appli restée fermée plusieurs heures, cas même illustré par la
   fixture de la 75) s'affichait comme un court instant sans histoire, sans rien pour situer
   « quand » sur la courbe (ni heure, ni changement de jour).
2. **La courbe « Débit disque » ne se lisait pas** : lecture et écriture, superposées sur le
   même axe, se croisaient sans arrêt sur un disque qui fait des pointes brèves — une pointe
   de lecture recouvrait purement et simplement la ligne d'écriture, ce qui donnait
   l'impression trompeuse d'un aplat qui « déconne » (capture d'écran à l'appui). Le code
   n'avait pourtant PAS d'aplat (la brique 75/rédaction précédente l'avait justement retiré
   pour cette raison) : le vrai problème était le chevauchement de deux lignes opaques, pas un
   remplissage.

## Ce qui a été changé

**Axe de temps réel** (`ui/helpers.py`, logique pure testée sans Qt) :
- `_parser_horodatages`/`preparer_serie_temporelle` placent chaque point selon son heure
  RÉELLE (fraction du temps total), pas par index — un trou se voit comme un trou
  (`_segments_sans_trou` coupe la ligne plutôt que de relier deux points séparés d'heures).
- `graduations_temporelles` choisit un pas « rond » (`_pas_horaire_lisible`) et bascule le
  libellé en date (`JJ/MM`) au lieu de l'heure à chaque changement de jour — c'est ce qui fait
  « l'axe de changement de jour » demandé, sans avoir à lire chaque étiquette.
- `preparer_serie_temporelle` réduit aussi le nombre de points affichés au pixel disponible
  (moyenne par paquet, `_paquets_par_segment`) — un historique de plusieurs jours à 20 s
  d'écart (collecteur, brique 75) ne dessine plus des dizaines de milliers de points en dents
  de scie superposées.

**Mode `miroir` pour les paires de débits** (réception/émission, lecture/écriture) : la
1ʳᵉ série monte depuis une ligne centrale, la 2ᵉ descend en symétrie — les deux ne se
CROISENT jamais par construction, donc aucune ne peut plus en cacher une autre. Chacune
reçoit maintenant un aplat propre (jamais possible avant, justement à cause du croisement) :
contenu dans sa moitié, jamais mélangé à l'autre. Appliqué aux courbes Réseau et Disque ;
Charge et Température restent des lignes simples (une seule série, rien à mirroter).

**Fenêtre d'historique choisie** (`core/glances.filtrer_historique_recent`,
`FENETRES_HISTORIQUE` = 1 h / 12 h / 1 j / 3 j) : un `SegmentedSwitch` au-dessus des courbes
filtre l'historique déjà en mémoire par rapport au DERNIER point connu (pas à l'heure du PC —
sinon une coupure de plusieurs heures ferait disparaître tout l'historique reçu). Les segments
12 h/1 j/3 j se GRISENT (nouveau `SegmentedSwitch.set_segment_enabled`, `custom_widgets.py`)
tant que le collecteur serveur (brique 75) n'est pas détecté — sans lui, l'historique local ne
couvre qu'environ 50 min (`core.glances.MAX_POINTS`), donc rien au-delà de « 1 h » n'a de sens ;
grisé plutôt que caché, cohérent avec le reste de l'appli (carte fail2ban, page Disque sans
sudo…). Première détection du collecteur : bascule automatique sur « 1 j » (il y a déjà des
jours d'historique, autant les montrer) — jamais recalculé ensuite tant que l'utilisateur garde
la main.

## Décisions

- **Pas un simple correctif du disque** : le mode miroir est appliqué de façon cohérente à
  toute paire de débits opposés (réseau ET disque), pas comme un bricolage isolé sur un seul
  graphique.
- **`_points_serie` factorise le repli** : sans horodatages exploitables (longueur qui ne
  correspond pas aux séries, ou absents), la courbe retombe entièrement sur l'ancien
  espacement par index — aucun appelant existant ne peut casser.
- **Le filtrage de fenêtre se fait sur les données déjà en mémoire** (`filtrer_historique_recent`),
  jamais une nouvelle commande serveur : le fichier du collecteur est déjà relu en entier à
  chaque rafraîchissement (brique 75), la fenêtre ne fait que choisir combien en montrer.
- **Vérification visuelle** : ce PC n'a pas d'écran pour l'appli Qt réelle (pas de capture
  d'écran d'une fenêtre native) — le rendu a été vérifié en forçant `GraphiqueCourbe.paintEvent`
  hors Qt-app graphique (`QT_QPA_PLATFORM=offscreen`, `grab()` → PNG), avec des données
  reproduisant le bug signalé (pointes de lecture, historique de 3 jours à 20 s, trou de 2
  jours) — pas un test pytest (CLAUDE.md exclut les tests de widgets Qt), juste la façon dont
  la capture d'écran du bug a été confirmée corrigée avant de conclure.

## Correctif après coup : le collecteur tournait en UTC

Signalé par Yannis le 27/09/2026, juste après avoir testé : le sélecteur ne semblait « rien
changer » — cliquer sur « 1 h » montrait toujours le même historique, qui commençait des heures
« avant maintenant ». Vérifié par un rejeu de la vraie `MainWindow` en `--fake` (clics simulés
sur chaque segment) : le filtrage fonctionnait correctement. La vraie cause n'était donc pas le
sélecteur, mais **la source des horodatages** : un conteneur Docker démarre en UTC par défaut,
quel que soit le fuseau réglé sur l'hôte (`timedatectl` ne change rien à l'intérieur d'un
conteneur) — `_SCRIPT_COLLECTE` (`datetime.now()`, `parcours/docker_apps.py`) écrivait donc des
horodatages UTC alors que tout le reste de l'appli suppose Europe/Paris (CLAUDE.md). Avec un
décalage de 1-2 h non visible avant cette brique (rien n'affichait d'heure précise), le nouvel
axe de temps l'a rendu visible et déroutant.

Correctif : `_SERVICE_HISTORIQUE` monte désormais `/etc/localtime:/etc/localtime:ro` — la
technique standard pour aligner l'heure d'un conteneur sur celle de l'hôte sans dépendre du
paquet `tzdata` (absent de `python:3-alpine`). Ne corrige que les **nouvelles** installations :
un `glances_historique` déjà déployé doit être recréé à la main (éditer son
`compose.yaml` — page Console, « Éditer un fichier… », brique 70 — pour ajouter cette ligne
sous ses volumes, puis `docker compose up -d` ou un redémarrage depuis Dockge). Les points déjà
écrits en UTC restent faux jusqu'à sortir de la fenêtre de rétention (~3 jours) ; rien ne les
corrige rétroactivement (pas de réécriture de données historiques).

## Mode fake

Aucune nouvelle commande serveur (le filtrage/l'axe de temps travaillent sur des données déjà
obtenues) : les fixtures de la brique 75 (`glances_historique_serveur.json`,
`docker_ps_dashboard.txt` avec `glances_historique`) suffisent à démontrer la fenêtre et le
mode miroir en `--fake`.

## Critères d'acceptation (vérifiés le 27/09/2026)

- `pytest` : **2562 passed**, code de sortie 0 (nouveaux tests : `tests/test_helpers_courbes.py`
  et ajouts à `tests/test_glances.py` pour `filtrer_historique_recent`) ;
- `python main.py --fake --smoke` : **code 0** ;
- Rendu hors-écran (`QT_QPA_PLATFORM=offscreen`) vérifié pour : miroir avec pointes de lecture
  (plus aucune ligne cachée), trou de 2 jours (ligne coupée + repères 25/09-27/09), fenêtre de
  3 jours à 20 s (~13 000 points réduits, rendu en < 0.1 s).

**Non vérifiable sur ce PC** : le rendu réel dans la fenêtre Qt (pas d'écran/pas de capture de
fenêtre native disponible ici) — à confirmer par Yannis au prochain lancement.
