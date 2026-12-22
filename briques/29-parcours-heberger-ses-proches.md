# Brique 29 — Parcours « Héberger pour ses proches » (discussion & fédiverse)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du moteur de parcours (**12**), du **14** (Docker + Dockge) et de la fiche NPM
> (**25**) : tous ces services ont besoin d'un nom de domaine et d'un certificat. Le parcours
> **27** (VPN) est une alternative crédible pour un usage strictement privé, et le parcours
> **28** partage sa règle de ton.
>
> Besoin : un serveur allumé en permanence peut héberger le salon de discussion d'un groupe
> d'amis, ou une petite instance du fédiverse. C'est le prolongement direct de l'idée du
> projet — un Internet plus horizontal, où l'on héberge soi-même plutôt que de louer une place
> chez un géant. Encore faut-il distinguer **héberger pour dix personnes qu'on connaît** et
> **ouvrir un service public**, qui est un autre métier.



## Décision structurante : privé par défaut, public jamais par défaut

Chaque service de ce parcours est déployé en **inscription fermée** (invitation ou compte créé
à la main). Ouvrir les inscriptions au public est un geste **manuel, hors parcours**, décrit
dans l'étape de bilan avec ce qu'il implique. Raison : entre « dix amis » et « tout le monde »,
ce n'est pas la charge qui change, c'est le **métier** — modération, signalements, obligations
légales, disponibilité attendue.

Corollaire technique : aucune commande du parcours n'active d'inscription ouverte, et un test
le vérifie (`registration_enabled: false`, `enable_registration: false`, `accounts-registration-open: false`
selon les logiciels).

## Ton — reprise de la règle de la brique 28

Les risques sont énoncés **une fois**, à leur place, factuellement, avec leur conséquence
concrète. Pas de répétition en tête de chaque étape, pas de majuscules, pas d'accumulation.
Un texte qui fait peur n'est pas prudent : il pousse à renoncer sans comprendre ou à tout
survoler. Objectif : qu'à la fin l'utilisateur sache dire ce dont il est responsable.

## Les logiciels retenus (`parcours/heberger_proches.py`, toutes étapes optionnelles)

Sélection courte et motivée. Pour chaque entrée, l'explication dit **à quoi ça sert, ce que ça remplace, ce que ça coûte en ressources, et pourquoi on pourrait ne pas le faire**.

### Discussion pour un groupe

| id       | Logiciel                       | Contenu                                                                                                                                                                                                                 
| `mumble` | **Mumble**                     | **La victoire rapide** : serveur vocal, un conteneur, très peu de RAM, pas de base de données, latence excellente. C'est le « Discord vocal » d'un groupe de joueurs, sans dépendre d'un service centralisé. Pour un petit groupe, il permet de commencer à héberger pour ses proches sans installer une infrastructure complexe. Contrepartie honnête : pas de texte persistant, pas de partage d'écran et moins de fonctionnalités qu'une plateforme moderne. À proposer en premier : un succès en dix minutes vaut mieux qu'un Matrix à moitié configuré.                                                                         |
| `matrix` | **Matrix (Synapse + Element)** | **Le salon de discussion complet** : salons texte persistants, fils, fichiers, appels, chiffrement de bout en bout et clients sur les principaux systèmes. Matrix permet surtout de découvrir la **fédération** : deux serveurs Matrix indépendants peuvent communiquer, comme deux serveurs de courrier électronique. Pour un groupe fermé, la fédération est désactivée par défaut afin de conserver un espace maîtrisé. Contrepartie : PostgreSQL, davantage de RAM et une configuration plus longue avec domaine, certificat et configuration spécifique du serveur. Pour un simple salon vocal, Mumble est beaucoup plus léger. |

### Fédiverse

| id           | Logiciel       | Contenu                                                                                                                                                                                                                 
| `gotosocial` | **GoToSocial** | **Le petit serveur social** : une instance légère compatible avec l'écosystème ActivityPub et les clients Mastodon. Elle permet à quelques proches d'avoir leurs comptes sur leur propre serveur tout en découvrant le principe du fédiverse : votre serveur publie et échange avec d'autres serveurs indépendants. C'est une bonne première approche de la fédération parce que l'application reste relativement légère et peut convenir à une petite communauté. Contrepartie : ce n'est plus seulement un service de discussion, et la fédération introduit des échanges avec des serveurs que l'on ne contrôle pas. Pour un simple réseau social sans envie d'administrer une instance, utiliser un service existant reste beaucoup plus simple.                                                                       |
| `mastodon`   | **Mastodon**   | **Le grand modèle du fédiverse** : l'implémentation la plus connue d'ActivityPub et l'expérience complète du réseau social fédéré. L'étape permet de voir ce que devient le même concept lorsqu'on utilise une application beaucoup plus riche : PostgreSQL, Redis, traitements en arrière-plan et stockage important des médias. C'est la solution à choisir si l'on veut réellement expérimenter Mastodon, pas la solution rationnelle pour cinq comptes. Contrepartie : davantage de ressources, davantage de composants et davantage de maintenance. Le cache des médias distants peut également faire grossir rapidement le stockage : la surveillance du disque et la purge deviennent des opérations réelles d'administration. Pour une petite instance, GoToSocial constitue une alternative beaucoup plus légère. |

### Un autre univers : le serveur de jeu

| id          | Logiciel             | Contenu                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         
| `minecraft` | **Minecraft Server** | **Le serveur qui sert vraiment à jouer** : un monde Minecraft persistant hébergé sur le serveur, auquel les proches peuvent se connecter directement. C'est volontairement la dernière étape : après avoir vu les serveurs de discussion et les services fédérés, on change complètement d'univers. Elle permet de découvrir concrètement ce qu'implique l'hébergement d'un serveur de jeu : port réseau dédié, joueurs simultanés, monde persistant, consommation de ressources et sauvegarde des données produites par les joueurs. Contrepartie : la consommation CPU/RAM peut devenir importante selon le nombre de joueurs et la taille du monde, et le serveur doit rester disponible pour que le jeu soit accessible. Pour une partie occasionnelle, utiliser un serveur hébergé existant est évidemment plus simple. Mais ce n'est précisément pas le but de cette étape : ici, on veut voir ce que son propre serveur peut faire. |

## Ce dont on devient responsable (étape dédiée, `sensible`)

Une étape unique, factuelle, dont dépendent les installations (`requiert`) — même mécanique que
l'étape `risques` de la brique 28. Elle couvre, une phrase chacun :

- **Les données des autres.** Vos amis vous confient leurs messages. Une panne sans sauvegarde,
  ce sont **leurs** conversations perdues, pas seulement les vôtres → renvoi explicite vers les
  briques Sauvegardes (17) et Restauration (20). C'est le point le plus concret et le plus
  souvent négligé.
- **La disponibilité attendue.** Couper le serveur pour bricoler, c'est couper le salon de tout
  le monde. Prévenir avant, ou choisir ses horaires.
- **L'identité liée au domaine.** Sur Matrix comme sur le fédiverse, les comptes sont
  `@untel:mondomaine`. Abandonner le domaine ou arrêter le service, c'est faire disparaître des
  identités et leurs abonnements. Ce n'est pas réversible : ne pas ouvrir un service qu'on ne
  compte pas tenir un an.
- **La modération.** En cercle fermé, elle se règle entre amis. **Ouvert au public**, c'est
  autre chose : signalements, spam, contenus illicites à traiter — y compris des contenus dont
  la simple présence sur votre disque pose un problème sérieux. C'est précisément pourquoi ce
  parcours reste en inscription fermée : la modération d'inconnus est un métier, pas une option.
- **Le cadre légal.** Héberger un service accessible à d'autres fait de vous un hébergeur, avec
  ce que cela implique (mentions, données personnelles, réponse aux signalements). En cercle
  privé le sujet reste léger ; en public il devient réel. Formuler sans alarmisme et **sans
  prétendre donner un avis juridique** : l'appli renvoie vers les ressources, elle ne conseille pas.
- **La fédération, si elle est activée.** Se fédérer, c'est recevoir et stocker du contenu venu
  d'ailleurs, et pouvoir être **défédéré** par d'autres instances. Deuxième raison de commencer
  fermé.

## Les étapes

## Les étapes

| #  | id                | Type                   | Contenu                                                                                                                                                                                                                                                                                                                                                                                                                                         
| 1  | `comprendre`      | manuelle               | Présenter l'idée du parcours : héberger un service pour quelques proches n'est pas la même chose qu'héberger un service public. Partir d'un besoin concret : discuter, jouer, partager un espace commun. Présenter les trois familles du parcours : **communication**, **fédiverse** et **serveur de jeu**. Introduire brièvement la différence entre un service fermé, un service fédéré et un service public.                                                                                                                                                                             |
| 2  | `prerequis`       | commandes              | Vérifier les conditions nécessaires avant toute installation : nom de domaine résolvant vers l'IP du serveur (`getent hosts`), NPM en place, certificat HTTPS et ports 80/443 accessibles. Rappeler que certains services utilisent toutefois leur propre protocole et leur propre port : Mumble et Minecraft ne passent pas simplement par HTTP/HTTPS. Renvoi vers les fiches correspondantes de la brique 25.                                                                                                                                                                             |
| 3  | `responsabilites` | manuelle, **sensible** | Présenter une seule fois ce qui change lorsque le serveur héberge les données ou les activités d'autres personnes : données des proches, disponibilité du service, identité liée au domaine, sauvegardes, modération et conséquences de la fédération. Expliquer que le parcours reste volontairement en inscription fermée et que l'ouverture au public est hors parcours. Cette étape est requise par toutes les installations.                                                                                                                                                           |
| 4  | `mumble`          | commandes, optionnelle | Déployer un serveur Mumble minimal. Configurer le mot de passe nécessaire et ouvrir le port UDP utilisé par le serveur. Vérifier que le service fonctionne. L'étape doit constituer la **première victoire rapide** du parcours : peu de composants, peu de ressources et un résultat immédiatement utilisable avec des proches.                                                                                                                                                                                                                                                            |
| 5  | `matrix`          | commandes, optionnelle | Déployer Synapse avec PostgreSQL et publier le service derrière NPM. Désactiver les inscriptions publiques (`enable_registration: false`) et permettre la création contrôlée des comptes. Configurer le domaine et le premier compte administrateur. La fédération reste **désactivée par défaut**. L'étape explique ensuite ce qu'elle apporte, pourquoi elle n'est pas nécessaire pour un groupe fermé et ce qu'il faudrait prendre en compte avant de l'activer.                                                                                                                         |
| 6  | `gotosocial`      | commandes, optionnelle | Déployer une petite instance GoToSocial avec inscriptions fermées et publication derrière NPM. Présenter ActivityPub et montrer qu'une instance peut faire partie d'un réseau de serveurs indépendants. Insister sur la différence entre une inscription fermée et une instance réellement isolée : la fédération peut faire entrer et sortir des données même lorsque personne ne peut créer librement de compte. Rappeler que le domaine fait partie de l'identité des comptes et qu'un changement ultérieur constitue une migration.                                                     |
| 7  | `mastodon`        | commandes, optionnelle | Déployer une instance Mastodon complète avec ses différents composants. Montrer concrètement la différence entre une application légère et un service composé de plusieurs briques : application, PostgreSQL, Redis, traitements asynchrones et stockage des médias. Vérifier le fonctionnement puis renvoyer vers la page Santé pour la surveillance du stockage. Mentionner la croissance potentiellement importante du cache des médias distants et la nécessité d'une stratégie de purge et de sauvegarde.                                                                              |
| 8  | `minecraft`       | commandes, optionnelle | **Changer complètement d'univers.** Déployer un serveur Minecraft et permettre à quelques proches de rejoindre un monde persistant. Configurer le port dédié et, si le logiciel le permet dans la configuration retenue, une liste blanche des joueurs autorisés. Vérifier que le monde est créé et que les données persistantes sont bien stockées dans le volume prévu. Faire constater concrètement la consommation de ressources et rappeler que le monde constitue une donnée à sauvegarder : les constructions des joueurs sont désormais sous la responsabilité de l'administrateur. |
| 9  | `sauvegardes`     | manuelle               | **Étape non optionnelle en esprit** : déclarer les nouvelles sources de données dans la page Sauvegardes (brique 17), en distinguant les bases de données, configurations, médias et données persistantes des serveurs de jeu. Vérifier par un test de restauration (brique 20). Relier explicitement cette étape à la responsabilité acceptée au début du parcours : héberger pour ses proches signifie pouvoir récupérer leurs données après une panne.                                                                                                                                   |
| 10 | `bilan`           | manuelle               | Faire le point sur les services effectivement installés, leur adresse, leurs données, leurs ports et la manière d'inviter un proche. Faire apparaître les différences entre les solutions : service vocal léger, messagerie complète, réseau social fédéré et serveur de jeu. Terminer par la distinction entre **héberger pour quelques personnes** et **ouvrir un service public** : cette dernière évolution implique modération, gestion des signalements, cadre légal, disponibilité attendue et montée en charge, et reste volontairement hors parcours.                              |


## Fixtures (mode `--fake`)

Réutiliser `compose_up_generique.txt`, `ufw_allow_port.txt`, `getent_hosts.txt` (brique 25).
Ajouter seulement ce qui est vraiment spécifique. `FAKE_ETAT` / `FAKE_CHECKS` par étape.

## Tests — `tests/test_heberger_proches.py` (données, sans Qt)

- Chargement, ids uniques, toutes les étapes d'installation `optionnelle=True` et
  `requiert=("responsabilites",)`.
- **Inscription fermée garantie** : aucun compose/config du parcours ne contient d'inscription
  ouverte ; présence des directives de fermeture attendues par logiciel.
- L'étape `responsabilites` est `sensible=True` et mentionne : données des autres, sauvegardes,
  identité liée au domaine, modération, fédération.
- L'étape 1 contient bien le point sur Discord (« ne s'auto-héberge pas »).
- L'étape `mastodon` mentionne la purge des médias ; l'étape `gotosocial` mentionne le caractère
  définitif du domaine.
- Aucun mot de passe en dur (`__ALEA__`) ; au plus un `sudo` par commande ; aucune commande
  interdite.
- **Test de ton** : aucune étape autre que `responsabilites` ne contient de mise en garde
  dupliquée (chercher les mots-clés de risque hors de l'étape dédiée) — c'est ce qui empêche la
  dérive vers le texte anxiogène.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- En `--fake` : parcours déroulable ; tant que `responsabilites` n'est pas cochée, les
  installations refusent de partir avec un message clair.
- Chaque explication répond aux quatre questions (à quoi ça sert / ce que ça remplace / ce que
  ça coûte / pourquoi s'en passer).
- Relecture à voix haute : les risques sont dits une fois, calmement, et on ressort en sachant
  de quoi on est responsable — pas en ayant peur.

## Hors périmètre

- Ouvrir les inscriptions au public, modération outillée, mentions légales, conformité RGPD.
- Passerelles Matrix ↔ Discord/WhatsApp (les *bridges* : sujet à part entière, et souvent
  fragile).
- Migration d'une instance existante, changement de nom de domaine après coup.
- Courriel sortant (inscriptions, réinitialisation de mot de passe) : sujet difficile à part
  entière — les étapes utilisent la création de comptes en ligne de commande pour l'éviter.
- Conseil juridique : l'appli informe, ne conseille pas.
