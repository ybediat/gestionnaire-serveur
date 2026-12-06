# Brique 73 — Restaurer la bonne cible, derrière un vrai filet

**Origine** : Yannis, 06/09/2026. Après avoir déclaré WordPress par l'onglet Couverture (53),
puis réinstallé WordPress à neuf, il ouvre la page Restauration :

```
▶ Sauvegarde de sécurité de l'état actuel
bash: ligne 1: /mnt/sauvegardes/wordpress/securite_20260906-185357.tar.gz: Aucun fichier ou dossier de ce nom
✖ Restauration INTERROMPUE : Sauvegarde de sécurité de l'état actuel : code 1
```

et, sur le dump MariaDB de cette même application : « Déclare d'abord une source avec une base
MariaDB ». Verdict de Yannis : « on a un faux truc de sauvegarde ». Il a raison — **quatre** défauts
distincts (plus un piège d'usage), dont trois muets tant que rien n'échoue. Les deux derniers
ont été trouvés en cherchant la cause des premiers, dans la même session.

## Ce qui n'allait pas

**1. Le dossier de destination n'était jamais créé.** La sauvegarde de sécurité s'écrit dans
`<destination>/<id_source>/securite_<ts>.<ext>` par une simple redirection shell. Tous les autres
écrivains du projet font un `mkdir -p` de ce sous-dossier (page Sauvegardes, script cron de la
brique 15) ; cette page-là était la seule à ne pas le faire. Dossier absent = redirection en
échec = « Aucun fichier ou dossier de ce nom ».

**2. La cible d'une restauration de base ne venait pas du fichier choisi.** Pour une *archive*,
la source se déduit du nom du fichier (`<id>_<ts>.tar.gz`). Pour un *dump*, elle venait du menu
déroulant « Cible base de données » — sans aucun rapport avec le fichier sélectionné. Le refus
qu'a vu Yannis en est la face bénigne ; la face dangereuse est qu'un dump WordPress adressé à la
cible « MariaDB (base partagée) » aurait **écrasé l'autre instance**, la confirmation ne nommant
que le conteneur. Or le rangement dit déjà tout : `maria-all_<ts>.sql.gz` porte le même nom pour
toutes les sources, mais il est écrit dans `<destination>/<id>/`.

**3. La sauvegarde de sécurité pouvait « réussir » à vide.** `dump | gzip > fichier` rend le code
retour de **gzip**, jamais celui du dump (`pg_dumpall`, `mariadb-dump`). Mot de passe faux,
conteneur arrêté : fichier minuscule, étape verte, production écrasée derrière un filet vide. Le
script automatique de la brique 15 se protège déjà (code capturé dans un `.rc`, puis `gzip -t`) ;
la page Restauration ne faisait ni l'un ni l'autre, alors que c'est ELLE qui écrase la production.
Le contrat de la brique 20 — « échec ici = arrêt complet, rien n'est restauré » — était donc faux.

**4. (constat annexe, sans code)** Restaurer un dump sur une stack **réinstallée** remet les
anciens comptes de la base (le dump est toujours l'instance entière) face à un `.env` fraîchement
régénéré : l'application ne peut plus se connecter à sa propre base, et son message ne dit pas
pourquoi. C'est exactement le chemin qu'a suivi Yannis.

**5. La liste des sauvegardes pouvait être amputée EN SILENCE** — trouvé en cherchant la cause
du défaut n°1. Yannis avait copié ses deux archives depuis une clé USB dans
`<destination>/wordpress/` : la page ne les voyait pas ; remontées à la racine de la
destination, elle les a vues. Explication : `build_find_cmd` finissait par `| sort -rn`, et le
code retour d'un pipeline `sh` est celui du **dernier** maillon — `sort`, toujours 0. Un `find`
à qui l'on refuse un dossier (déposé en root depuis la clé USB, donc illisible par le compte
SSH) imprimait ce qu'il pouvait, sortait en 1… et le pipeline rendait 0. Les trois appelants
(`modules/backups.py`, `modules/restauration.py`, `modules/planificateur.py`) recevaient donc un
listing partiel qu'ils croyaient complet. Conséquences en chaîne : des sauvegardes invisibles
sans le moindre message, un âge « dernier exemplaire » calculé sur une liste trouée (donc un
chip vert possible alors que la sauvegarde du jour est là, juste illisible), une rotation qui
pouvait supprimer le mauvais exemplaire, et la règle d'audit `sauvegardes_recentes` (même
commande, copiée dans `regles_audit.py`) annonçant « AUCUNE archive trouvée » pour une source
qui en avait une.

## Ce qui est livré

- `id_source_depuis_chemin(chemin, destination_dir)` — la source d'un dump, lue dans son
  **dossier**. Rend `""` pour un fichier posé directement dans la destination (rangement
  d'avant la brique 17), où rien ne dit d'où il vient.
- `_cible_base(composante)` remplace les cinq `_cible_*` : la cible vient du dossier du fichier,
  le menu n'est plus qu'un **repli** pour un fichier hors dossier de source. Les refus disent le
  vrai problème (« ce fichier est rangé dans `wordpress/`, mais cette source n'a pas de base
  MariaDB déclarée — complète-la, on ne restaure pas dans le conteneur d'une AUTRE application »),
  et ces mêmes refus remontent désormais dans les tests en bac à sable.
- Le menu « Cible base de données » s'aligne sur le fichier sélectionné et se **verrouille**
  (`_maj_cible_verrouillee`) dès que le rangement décide : un menu qu'on peut changer sans effet
  laisserait croire le contraire.
- `build_securite_cmd(commande, dest, flux=False)` — `mkdir -p` du dossier, code retour du dump
  capturé quand un `| gzip` le masquerait (`flux=True`, patron de la brique 15), `gzip -t` du
  fichier produit, et **suppression** du fichier douteux : les `securite_*` échappent à la
  rétention, un fichier tronqué resterait sinon là pour toujours à se faire passer pour un retour
  en arrière possible.
- `build_find_cmd` **sans pipe** : le tri était de toute façon refait par `parse_find_listing`,
  et son absence rend le code retour de `find` de nouveau lisible. Les appelants affichent alors
  ce qui a pu être lu **et** disent que c'est partiel — jamais l'un sans l'autre : bandeau rouge
  sur la page Restauration (avec la sortie d'erreur et le geste qui répare), chip
  « listing INCOMPLET » sur la page Sauvegardes (les anciennetés ne sont alors plus fiables,
  donc jamais vertes), **refus** de la rotation (geste destructeur : on ne supprime pas sur une
  liste trouée), et « indéterminé » plutôt qu'un faux « aucune archive » pour la règle d'audit.
- Une ligne de plus dans `checklist_verification` pour les restaurations de base : le piège du
  `.env` régénéré, avec ses deux remèdes (remettre l'ancien `.env` depuis la sauvegarde
  « Configuration », ou changer le mot de passe applicatif dans la base).

**5. Retombée signalée dans la foulée** (Yannis, même jour) : une source déclarée par
« Déclarer automatiquement » (onglet Couverture) n'apparaissait pas dans l'onglet
« Sauvegarder & historique » juste à côté — « je comprends pas à quel moment elle finit par
apparaître » : au prochain lancement de l'appli. `modules/backups.py` était le SEUL à garder
en mémoire la liste chargée à sa construction (le planificateur, la page Disque et la
Couverture relisent le disque à chaque besoin ; la Restauration recharge dans son
`showEvent`). Son `showEvent` recharge désormais comptes et sources depuis le disque avant
de rafraîchir la liste — le passage d'un onglet à l'autre suffit.

## Contrats respectés

- Aucune commande nouvelle vers le serveur : les commandes existantes sont **enveloppées**, donc
  aucune fixture `--fake` nouvelle (les motifs `pg_dumpall`, `mariadb-dump`, `tar czf -`,
  `mkdir -p` couvrent déjà la commande composée, `re.search` matchant n'importe où).
- Restauration toujours interdite en automatique, double confirmation et saisie de `RESTAURER`
  inchangées, `docker compose down -v` toujours réservé au projet de test.
- La commande exacte reste affichée par `confirm_action` — `mkdir -p` et `gzip -t` compris : ce
  qu'on fait au serveur reste lisible avant de le faire.

## Critères d'acceptation

- `pytest` vert (code 0) et `python main.py --fake --smoke` code 0.
- Une restauration dont le dossier de destination n'existe pas le crée au lieu d'échouer.
- Un dump rangé dans `<destination>/<id>/` ne peut être restauré que dans la source `<id>`.
- Un dump de sécurité qui échoue arrête la séquence ET ne laisse aucun fichier derrière lui.

## Reste ouvert

- La sortie d'erreur des commandes de l'Audit n'est pas conservée (`modules/audit.py` ne garde
  que `stdout` dans `ra.Sortie`) : la règle dira « n'a pas pu être listé » sans montrer le
  « Permission denied » qui l'explique. Hors périmètre ici — le geste correctif est le même,
  et la page Restauration, elle, le montre.
- Un fichier déposé en root reste illisible à la restauration elle-même (`gzip -t`,
  `gunzip -c`) : l'appli le dit désormais pour le LISTING, pas encore pour la lecture d'un
  fichier précis. À revoir si le cas se représente.
- `gzip -t` relit l'archive de sécurité en entier : sur une grosse archive, c'est du temps en
  plus. Assumé — le script de la brique 15 fait déjà exactement cela toutes les nuits.
