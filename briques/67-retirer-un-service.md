# Brique 67 — Retirer un service proprement

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Étend la fiche **25** (`parcours/usage_dockge.py`), le **catalogue 26**
> (`parcours/catalogue.py`) et la **couverture 53** (`couverture_sauvegarde.py`,
> `modules/couverture_sauvegarde.py`, règle `couverture_sauvegardes` de
> `regles_audit.py`). Ne crée aucune page.
>
> Besoin relevé le 02/09/2026, puis cadré par Yannis : « qui dit bidouiller pour
> apprendre dit casser ». L'appli sait installer une quinzaine de logiciels à la
> carte ; elle ne sait rien retirer, et surtout elle n'apprend pas à le faire. Au
> bout de six mois, un débutant a des stacks qu'il n'utilise plus, des ports
> ouverts vers rien, des hôtes NPM morts et des sauvegardes qui échouent chaque
> nuit sur des conteneurs disparus.

## Le point de départ : l'appli ne PEUT PAS automatiser ça

Et c'est ce qui décide de la forme de la brique. `CLAUDE.md` interdit `rm -r`
partout (donc pas de suppression du dossier de stack), et `docker compose down -v`
n'est autorisé que sur le projet temporaire du test de restauration, derrière la
garde de préfixe `est_projet_test`. Dans un parcours pédagogique, les trois
commandes restent interdites sans exception.

Le retrait d'une application est donc **nécessairement une checklist**, pas un
bouton. Ce n'est pas une limitation à contourner : la liste des traces à nettoyer
EST la leçon, et elle vaut mieux qu'un bouton qui la cacherait.

Une seule trace fait exception, parce qu'elle vit sur le PC et pas sur le
serveur : la **source de sauvegarde déclarée**. Celle-là, l'appli peut la retirer.

## Ce que la brique livre

### Lot 1 — `parcours/usage_dockge.py` : l'étape `retirer_une_stack`

Nouvelle étape manuelle dans la section « Opérations à risque », placée entre
`down_vs_down_v` (qui pose le vocabulaire `down` / `down -v`) et `regle_d_or`
(qui clôt la section). La fiche passe de 6 à 7 étapes — dans les bornes de
`test_fiches_courtes` (3 à 10).

Contenu : ce que Dockge supprime (conteneurs + dossier de la stack, `.env`
compris), ce qu'il conserve volontairement (les volumes — le filet), et surtout
la liste de ce qu'il **ne peut pas savoir**, en trois groupes :

* *sur le serveur* — volumes, image, réseau Docker partagé ;
* *les accès* — hôte NPM et son certificat, règle de pare-feu et redirection de
  port sur la box, enregistrement DNS ;
* *ce qui le surveillait* — moniteur Uptime Kuma, source de sauvegarde déclarée,
  entrée « Mes services ».

Puis l'ordre qui évite les mauvaises surprises : débrancher les accès **d'abord**
(on découvre ainsi qui utilisait encore le service pendant qu'il est là), vérifier
la sauvegarde, supprimer la stack, retirer déclaration et moniteur, **les volumes
en dernier** — nommément (`docker volume rm <nom>`), jamais en masse.

Un `BlocAColler` d'inventaire en lecture seule (`docker volume ls`,
`docker images`, `docker network ls`) : constater, jamais supprimer.

### Lot 2 — `parcours/catalogue.py` : l'étape `menage`

Étape de **documentation** qui ferme le catalogue, section « Faire le ménage » :
`optionnelle=True`, `type="manuelle"`, **ni `check` ni `verification`** (elle
n'installe rien, ne laisse aucune trace observable, et n'est jamais « déjà
faite »). Elle porte ce qui est propre au catalogue — plusieurs entrées déclarent
une source de sauvegarde à l'installation (brique 47) — et renvoie le reste vers
la fiche par un lien `fiche:usage_dockge` (brique 42), plutôt que de dupliquer la
matière.

La description du catalogue est corrigée au passage : elle promettait que le geste
manuel était « expliqué dans chaque fiche », ce qui n'était pas vrai.

Conséquence côté tests : `tests/test_catalogue.py` gagne un ensemble
`_DOCUMENTATION = {"menage"}`, exempté des deux tests qui exigent un check et une
vérification — même forme que l'exemption `type == "speciale"` déjà en place pour
les étapes de déclaration de sauvegarde (47).

### Lot 3 — les sources orphelines (le seul code)

`calculer_couverture` ne boucle que sur `specs_connues()` : une source déclarée
dont l'application a été retirée y était **invisible** — ni manque, ni couverte.
L'onglet restait vert pendant que la sauvegarde échouait chaque nuit, et
`sauvegardes_recentes` virait au rouge sans jamais pouvoir être satisfaite.

* `couverture_sauvegarde.sources_orphelines(docker_ps_out, sources_declarees)` —
  le sens inverse. Boucle sur le **registre**, pas sur les recettes : elle voit
  donc aussi les sources déclarées à la main. Deux exclusions, toutes deux par
  construction : une source sans aucun conteneur (la source « configuration » de
  la brique 30) n'est jamais orpheline, et une application dont **au moins un**
  conteneur répond non plus (à moitié retirée = le pire moment pour cesser de la
  sauvegarder). Même repli `_conteneur_reel` que sa jumelle, sans quoi tout nom de
  convention passerait pour orphelin.
* `conteneurs_requis` couvre désormais les **six** composantes à conteneur, et
  plus seulement `archive`/`base`/`base_maria` : une source portant un dump
  Mongo/Redis/Influx (54/55) rendait une liste vide, donc était traitée comme la
  source « configuration » — jamais orpheline, même son conteneur disparu.
  Aucun changement de comportement pour `specs_connues()`, dont aucune recette ne
  porte ces composantes.
* `core.backup_sources.retirer_source(config, comptes, source_id)` — symétrique de
  `declarer_source` : local, idempotent, aucune commande serveur. Ne touche à
  **aucun fichier de sauvegarde** déjà produit.
* `modules/couverture_sauvegarde.py` — carte dédiée pour chaque orpheline (jamais
  mélangée aux manques), avec « Ouvrir l'éditeur de sources » et « Retirer la
  déclaration » derrière `confirm_action`, comme la suppression de l'éditeur.
* `regles_audit.py` — la règle `couverture_sauvegardes` regarde dans les deux
  sens. Un manque reste **prioritaire** (des données non sauvegardées passent
  avant une sauvegarde inutile) : les orphelines s'ajoutent alors au détail. Seules,
  elles donnent `A_AMELIORER`. Le libellé de la règle change en conséquence.

## Critères d'acceptation

* `pytest` vert **et** `python main.py --fake --smoke` code 0 (les deux, code de
  sortie compris).
* La fiche `usage_dockge` nomme les huit traces ; son bloc à coller ne contient
  que des commandes de lecture (`tests/test_fiches_usage.py`).
* Aucune commande de désinstallation n'est exécutable par l'appli : l'étape
  `menage` du catalogue n'a aucune commande, et
  `test_aucun_down_v_ni_desinstallation_automatisee` reste vert.
* `sources_orphelines` ne signale ni la source « configuration », ni une
  application à moitié retirée, ni un nom de convention résolu par le nommage
  Compose par défaut (`tests/test_couverture_sauvegarde.py`).
* La règle d'audit rend `A_AMELIORER` sur une orpheline seule, et garde
  `PROBLEME` quand un manque coexiste (`tests/test_audit.py`).

## Hors périmètre

* Aucun bouton « désinstaller » — voir plus haut, c'est la décision structurante.
* Aucun nettoyage automatique des volumes, images ou réseaux : la page Santé
  possède déjà son ménage ciblé, et `docker volume rm` reste un geste nommé.
* Aucune action sur NPM, le pare-feu, le DNS ou Uptime Kuma : l'appli ne pilote
  pas ces outils (pas d'API NPM, décision de `PLAN.md`), elle apprend à y aller.
