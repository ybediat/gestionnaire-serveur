# Brique 71 — Taille de chaque service

> Écrite **après** réalisation (06/09/2026), même forme que la 70 : le travail a été cadré
> en mode plan, cette fiche garde ce qui compte pour la suite.
>
> Livré : `build_du_services_cmd` + `parse_du_octets` (`core/diagnostic.py`), trois champs et
> trois fonctions dans `core/audit_local.py`, la règle d'audit `taille_des_services`
> (`regles_audit.py`), la carte « Taille des services » de `modules/audit.py`, une fixture
> `--fake`, 20 tests.

## Pourquoi : la question posée, et la réponse honnête

Après la brique 70 (`uploads.ini`, limite **par fichier** à 128 Mo), Yannis a demandé si on
pouvait aussi borner la taille **totale** des fichiers envoyés — « comme pour SFTPGo ».

**Non, pas de plafond dur ici**, et il faut le dire clairement plutôt que de bricoler :

- SFTPGo comptait les octets **lui-même** : le quota était dans le logiciel. C'est ce qui
  avait clos le débat en brique 69 ;
- PHP ne limite que **par requête**, jamais en cumulé ; WordPress n'a de quota de médiathèque
  qu'en **multisite**. Il n'y a aucune ligne à ajouter dans `uploads.ini` pour ça ;
- un vrai plafond descend donc au système de fichiers, et les trois voies sont mauvaises pour
  un serveur domestique piloté à distance :

| Voie | Coût réel |
| --- | --- |
| Quota projet ext4 / XFS | Features à activer **hors ligne** (`tune2fs` + `fsck` sur la racine) et option de montage dans `/etc/fstab` — le fichier dont notre propre éditeur dit « une erreur ici peut empêcher le serveur de redémarrer » |
| Volume dédié (LVM, ou image + boucle) | Vrai plafond, mais `mkfs` — interdit dans les parcours (`_INTERDITS`, `tests/test_parcours.py`) — et il faut de l'espace libre dans le VG |
| `docker run --storage-opt size=` | Seulement overlay2 + XFS `pquota`, ou devicemapper. Pas sur un Ubuntu ext4 standard |

Ce qui manque réellement et coûte peu : **voir grossir avant de manquer de place**, service par
service. `croissance_disque` (brique 32) juge déjà la *pente* du disque entier ; il manquait le
grain du dessous — « par quoi ».

## Ce que fait la règle

Une commande, `sudo du -sb --max-depth=1 <stacks_dir>`, et deux informations :

- le **classement** (qui est gros aujourd'hui), avec le total ;
- la **tendance** (qui grossit d'un audit à l'autre), dès la deuxième mesure.

Verdict `A_AMELIORER` **uniquement** si un seuil déclaré est dépassé — sans seuil, la règle
informe et ne juge pas. Aucun `geste_id` : les trois issues (faire le ménage dans le service,
relever le seuil, agrandir le disque) sont des décisions humaines, aucune n'est automatisable
sans risque.

## Décisions

- **Pas d'alerte Kuma.** `core/kuma.py` pose noir sur blanc « un seul champ de config,
  `kuma_push_url` (pas deux) » (brique 65). Un second moniteur rouvrirait cette décision, et
  pousser « down » sur le moniteur de **sauvegarde** parce qu'un dossier est gros serait un
  mensonge. Rien ne touche le script cron. On juge à l'usage — c'est le choix de Yannis.
- **On mesure les dossiers de stacks**, pas les volumes Docker nommés : le patron dominant du
  projet est le bind `./data` sous `__STACKS_DIR__`. Les volumes nommés restent une suite
  possible (`docker_api.parse_docker_volumes_size` existe déjà).
- **Le seuil est une intention, pas un fait du serveur** : rien à découvrir automatiquement,
  d'où une saisie, rangée dans `audit.json` **par profil** — comme les domaines de la 32.

## Points techniques à retenir

- **`-sb` et non `-sh`.** Un seuil se compare à un nombre ; repasser par les multiplicateurs de
  `taille_en_octets` pour retrouver ce que `du` savait déjà n'ajouterait que des arrondis.
  L'affichage, lui, repasse par `taille_lisible` — personne ne lit des octets bruts.
- **On juge sur les LIGNES, pas sur le code retour.** `du` sort en code 1 dès qu'un
  sous-dossier lui est refusé, **après avoir imprimé tout le reste**. C'est exactement ce qui
  arrive quand l'audit retombe sans sudo (`sans_sudo`) : exiger un code 0 n'afficherait jamais
  rien sur un compte non-root. `_memoriser_tailles` suit la même règle, à la différence de son
  jumeau `_memoriser_occupation`.
- **La ligne racine est écartée** (`parse_du_octets(sortie, racine)`) : `--max-depth=1` imprime
  aussi le total du dossier de stacks, qui trônerait éternellement en tête du classement.
- **Séparateur : une tabulation.** `du` sépare taille et chemin par un `\t`, jamais par un
  espace — c'est ce qui permet à un dossier nommé « mon site » de fonctionner.
- **`sudo` assumé** : les dossiers de stacks sont créés en root par les parcours
  (`sudo mkdir -p`). La règle est donc inscrite dans `_REGLES_AVEC_SUDO` de
  `tests/test_audit.py`, avec sa justification.
- **Fixture `du_stacks.txt` cohérente** : un test vérifie que la ligne racine couvre bien la
  somme de ses enfants — une fixture qui dérive du réel est pire que pas de fixture.

## Critères d'acceptation (vérifiés le 06/09/2026)

- `pytest` : **2200 passed, code de sortie 0** ;
- `python main.py --fake --smoke` : **code 0** ;
- déroulé manuel de la carte (script jetable) : état vide annoncé, lignes formatées
  « service — taille (seuil …) », sélection relue correctement y compris pour un nom à espace,
  retrait de seuil effectif.

**Reste à valider sur le vrai serveur** : le `du -sb` sur un `/opt/stacks` réel (durée sur un
gros dossier, et comportement du repli sans sudo).

## Suites possibles

- Les **volumes Docker nommés**, via `docker system df -v` déjà parsé.
- Une **alerte** sans ouvrir l'appli, si le manque se fait sentir — ce serait alors la
  discussion « second moniteur Push » que cette brique a volontairement laissée fermée.
