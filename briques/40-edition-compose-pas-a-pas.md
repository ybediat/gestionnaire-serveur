# Brique 40 : Édition de fichiers et Mode Pas-à-Pas - Brique annulé 
On a fait autrement ce parcours est devenu manuel, ne pas tenir compte de ce fichier qui est un fichier de travail abandonné. 


## Le problème actuel
Dans le parcours "Héberger pour ses proches" (`parcours/heberger_proches.py`), l'étape GoToSocial demande à l'utilisateur de modifier le domaine `GTS_HOST` dans le fichier `compose.yaml`. Cependant, le moteur `DeroulementParcours` exécute toutes les `commandes` d'une même étape d'une seule traite (écriture du fichier suivie immédiatement de `docker compose up -d`). L'utilisateur n'a donc pas le temps d'éditer le fichier.

## Solution 1 : Édition "à la volée" dans l'interface
L'idée serait de rendre le champ de texte de la commande (dans `modules/installation.py`) éditable par l'utilisateur, et de transmettre ce texte modifié au moteur.
* **Avantage :** Rapide pour l'utilisateur.
* **Inconvénient :** Le moteur lit actuellement un modèle de `Parcours` immuable. Gérer des surcharges d'UI complexifie fortement `DeroulementParcours`. Surtout, d'un point de vue pédagogique, cela masque la réalité du serveur (éditer un vrai fichier manuellement).

## Solution 2 : Scission de l'étape et Mode Pas-à-Pas (Recommandée)
C'est la solution la plus fidèle à la philosophie pédagogique du projet. Elle se déroule en deux axes :

### 1. Scinder l'étape dans le parcours
Puisqu'une étape exécute toutes ses commandes d'un trait, il faut séparer l'écriture de l'exécution en insérant une **étape manuelle** au milieu. Le point fort, c'est que le bouton "Enchaîner" s'arrête *déjà* automatiquement dès qu'il rencontre une étape manuelle !

* **Étape 5a : GoToSocial (Fichiers)** → Crée le dossier et écrit le `compose.yaml` (avec un faux domaine).
* **Étape 5b : GoToSocial (Édition)** → *Type manuelle.* Explique à l'utilisateur comment se connecter au serveur (via le terminal ou la page Fichiers Locaux) et éditer le fichier avec `nano` pour changer le domaine.
* **Étape 5c : GoToSocial (Démarrage)** → Lance `docker compose up -d`.

### 2. Créer une option "Mode Pas-à-Pas" globale
Pour aller au bout de ton idée pédagogique sur le moteur lui-même, on peut ajouter une option pour forcer l'utilisateur à ralentir, même sur les étapes non manuelles.

* Ajouter une case à cocher `[ ] Mode Pas-à-pas (désactive l'enchaînement)` à côté du bouton "Enchaîner".
* Si elle est cochée, le bouton "Enchaîner" est grisé, ou bien l'enchaînement s'arrête de lui-même après chaque étape terminée.
* L'utilisateur est forcé de cliquer sur "Exécuter" pour chaque étape, l'obligeant à lire le bloc "Essentiel" et les commandes avant qu'elles ne soient lancées.

## Plan d'implémentation pour demain

**A. Dans `modules/installation.py` :**
1. Ajouter la `QCheckBox("Mode pas-à-pas")` dans `_build_barre_globale`.
2. Lier son état au moteur : par exemple dans `_avancer_enchainement()` ou `_on_etat_change()`, si la case est cochée, ne pas relancer la boucle d'enchaînement.

**B. Dans `parcours/heberger_proches.py` :**
1. Diviser l'étape `gotosocial` en `gotosocial_fichiers`, `gotosocial_edition` (manuelle), et `gotosocial_demarrage`.
2. Gérer les dépendances via le tuple `requiert` pour que le démarrage ne puisse pas se lancer si l'édition n'a pas été cochée "C'est fait".


