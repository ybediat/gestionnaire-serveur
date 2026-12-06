# Brique 28 — Parcours « Contribuer à Tor » (relais non-sortant / pont)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du moteur de parcours (**12**), suit le **27** (VPN) qui le mentionne en une ligne.
> **Entièrement optionnel** — c'est le seul parcours du projet qui ne sert pas à l'utilisateur
> lui-même, mais à d'autres.
>
> Besoin : un serveur domestique allumé en permanence, avec de la bande passante inutilisée,
> peut rendre un service public réel. C'est aussi un excellent support pédagogique : on
> comprend le routage en oignon en faisant tourner un maillon. Encore faut-il que le débutant
> comprenne **exactement** ce qu'il expose — d'où une brique entière plutôt qu'une entrée de
> catalogue.

## Décision structurante : **le nœud de sortie est refusé**

L'appli sait installer un **relais intermédiaire** (dit *middle relay*) ou un **pont**
(*bridge*). Elle **n'installe pas** de nœud de sortie, et ce refus est affiché, expliqué, et
garanti par la configuration produite **et par un test**.

Pourquoi, en clair dans le parcours :

- Le trafic qui sort d'un nœud de sortie vers l'Internet public **porte votre adresse IP**.
  Tout ce que des inconnus font passer par là vous est attribué en première approche.
- Conséquences documentées et courantes : plaintes pour abus, résiliation par le fournisseur
  d'accès, saisie de matériel, visite des forces de l'ordre. Ce n'est pas une menace théorique,
  c'est le quotidien des opérateurs de sortie — qui le font depuis des structures dédiées,
  avec un cadre juridique, une IP séparée et jamais depuis leur ligne personnelle.
- Un relais **non-sortant**, lui, ne parle qu'à d'autres nœuds Tor. Aucun trafic ne quitte le
  réseau Tor par chez vous. C'est le rôle utile, massivement nécessaire, et sans ce risque.

Traduction technique, à écrire explicitement dans le `torrc` généré :

```
ExitRelay 0
ExitPolicy reject *:*
IPv6Exit 0
```

Ces trois lignes sont **non négociables** : un test vérifie leur présence et l'absence de toute
directive `ExitPolicy accept` dans l'ensemble du parcours.

## Deux rôles proposés, dans cet ordre

1. **Pont obfs4** (*recommandé pour commencer*) — un point d'entrée **non publié** dans
   l'annuaire public, destiné aux personnes dont le pays bloque Tor. Avantages pour un
   débutant : l'IP n'apparaît pas dans le consensus public (donc aucun site ne se met à vous
   bloquer), faible bande passante, profil le plus discret. C'est l'usage le plus **utile par
   personne aidée** et le moins impliquant.
2. **Relais intermédiaire** — davantage de bande passante, IP **publiquement listée** dans le
   consensus. À expliquer, car c'est la vraie contrepartie : certains sites et services
   bloquent les IP de relais Tor, y compris pour votre propre usage. Sur une ligne domestique
   partagée avec la famille, ce détail se paie en incompréhension.

Le parcours présente les deux, recommande le pont, et laisse choisir. Une étape *condition*
n'est pas nécessaire : ce sont deux étapes optionnelles exclusives, la seconde expliquant
qu'installer les deux sur la même IP n'a pas de sens.

## Les étapes (`parcours/tor_relais.py`, `categorie="installation"`, **toutes optionnelles**)

| # | id | Type | Contenu |
|---|---|---|---|
| 1 | `comprendre` | manuelle | **Ce qu'est Tor**, en trois couches : le client chiffre pour trois nœuds successifs ; chacun ne connaît que son voisin ; le premier sait qui vous êtes mais pas où vous allez, le dernier l'inverse. À quoi ça sert vraiment (journalistes, opposants, victimes de violences, contournement de censure) — et ce que ça ne fait pas (ce n'est pas un anonymat magique ; se connecter à son compte habituel via Tor annule tout). |
| 2 | `vpn_vs_tor` | manuelle | **La différence avec la brique 27**, indispensable puisqu'on arrive de là : un VPN d'accès distant sert **à vous** ; Tor est un réseau public auquel vous **contribuez**. Faire tourner un relais **n'anonymise pas** votre propre trafic — beaucoup le croient. Pour naviguer anonymement, c'est le **Navigateur Tor** sur son PC, sans rapport avec le serveur. |
| 3 | `risques` | manuelle, **sensible** | La page « ce que vous acceptez » : bande passante consommée (et forfait éventuellement plafonné), IP publiée dans le consensus si relais, sites qui pourraient vous bloquer, conditions générales de votre fournisseur d'accès (à lire — certains l'interdisent), et le refus du nœud de sortie avec ses raisons. **Case à cocher explicite** avant de continuer : les étapes suivantes portent `requiert=("risques",)`. |
| 4 | `pont` | commandes, optionnelle | Stack `tor-bridge` : image Tor maintenue (**à vérifier à la réalisation**), `torrc` en heredoc avec `BridgeRelay 1`, `ServerTransportPlugin obfs4`, `ORPort`, `ExitRelay 0`, `ExitPolicy reject *:*`, `ContactInfo` (expliquer : une adresse de contact permet d'être prévenu d'un problème — mettre une adresse jetable, elle est publique), `Nickname`, et **limites de bande passante** (`RelayBandwidthRate` / `Burst`) réglées bas par défaut : mieux vaut un petit relais fiable qu'un gros qui sature la ligne de la maison. |
| 5 | `relais` | commandes, optionnelle | Même chose sans `BridgeRelay`, avec `ORPort` publié. Rappelle qu'un relais met **plusieurs jours à plusieurs semaines** à monter en charge (le réseau mesure sa fiabilité avant de lui confier du trafic) : sans ce paragraphe, l'utilisateur croit à un échec au bout d'une heure. |
| 6 | `pare_feu_box` | manuelle + commandes | `sudo ufw allow <ORPort>/tcp` puis redirection du port sur la box. Conseil : utiliser un `ORPort` **standard** (443 ou 9001) — sur un pont, un port courant passe mieux les pare-feux des pays censeurs, ce qui est tout l'intérêt. Renvoi vers la fiche `usage_box` (brique 25). |
| 7 | `verifier` | commandes | Lire les journaux du conteneur (`docker logs`) et y trouver « Self-testing indicates your ORPort is reachable ». Expliquer les deux causes d'échec (port non redirigé, mauvaise IP annoncée), et où consulter l'état d'un relais (Tor Metrics) — après plusieurs heures seulement. |
| 8 | `bilan` | manuelle | Ce que ça change concrètement pour les personnes aidées ; **entretenir** son relais (le tenir à jour compte plus que sa taille — page Mises à jour) ; comment **arrêter proprement** si on change d'avis, avec la mention qu'un relais qu'on éteint brutalement dégrade le réseau (préférer réduire la bande passante d'abord). |

## Ce que la brique refuse

| Refus | Raison affichée |
|---|---|
| Nœud de **sortie** | responsabilité juridique et opérationnelle sans commune mesure ; hors de portée d'un bouton dans une appli grand public |
| Faire passer le trafic **du serveur** par Tor | ce n'est pas ce que fait un relais ; pour naviguer anonymement, c'est le Navigateur Tor sur son PC |
| Héberger un **service en `.onion`** | sujet distinct et à part entière (candidat pour plus tard) |
| Installer Tor **par défaut** ou le suggérer ailleurs dans l'appli | contribuer est un choix militant, pas une case à cocher — le parcours ne s'atteint que volontairement |

## Ton de rédaction — contrainte explicite

Le parcours doit être **factuel et non militant**. Il explique à quoi sert Tor, à qui, et ce que
ça coûte ; il ne fait pas la morale, ne promet pas l'anonymat, et ne minimise aucun risque.
La mention en fin de brique 27 se limite à une ligne neutre — c'est une porte, pas une réclame.

**Et sans en faire des tonnes.** Chaque risque est énoncé **une fois**, à sa place (l'étape
`risques`), en une phrase factuelle avec sa conséquence concrète — pas répété en tête de
chaque étape, pas en majuscules, pas d'accumulation d'avertissements. Un texte qui fait peur
n'est pas un texte prudent : il pousse soit à renoncer sans comprendre, soit à tout survoler.
Le but est qu'à la fin l'utilisateur puisse dire ce qu'il expose et ce qu'il n'expose pas.
Cette règle de ton vaut pour toutes les briques de parcours qui touchent à un risque réel
(28, 29).

## Fixtures (mode `--fake`)

`tor_logs.txt` (dont la ligne « Self-testing indicates your ORPort is reachable »),
`compose_up_generique.txt`, `ufw_allow_port.txt`. `FAKE_ETAT` / `FAKE_CHECKS` par étape, pour
que le parcours se déroule sans serveur comme les autres.

## Tests — `tests/test_tor.py` (données, sans Qt)

- **Le test central** : tout `torrc` produit par le parcours contient `ExitRelay 0` **et**
  `ExitPolicy reject *:*` ; aucune occurrence de `ExitPolicy accept` nulle part dans le fichier
  du parcours. C'est la garantie mécanique de la décision structurante.
- Toutes les étapes sont `optionnelle=True` ; les étapes 4 à 8 portent `requiert=("risques",)`.
- L'étape `risques` est `sensible=True` et son explication mentionne : bande passante, IP
  publique, conditions du fournisseur d'accès, refus du nœud de sortie.
- L'étape `vpn_vs_tor` contient la phrase-clé « n'anonymise pas votre propre trafic » (test de
  mots-clés : c'est le contresens le plus fréquent, il ne doit pas disparaître).
- `ContactInfo` présent ; `RelayBandwidthRate` présent (pas de relais sans limite par défaut).
- Au plus un `sudo` par commande ; aucune commande interdite.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- En `--fake` : le parcours se déroule ; tant que `risques` n'est pas cochée, les étapes
  suivantes refusent de s'exécuter avec un message clair (mécanisme `requiert` de la 12).
- Le parcours n'est atteignable que depuis le sélecteur : rien ailleurs dans l'appli n'y pousse.
- Relecture : aucune phrase ne laisse croire qu'un relais protège l'utilisateur lui-même, ni que
  le nœud de sortie serait « juste un réglage de plus ».

## Hors périmètre

- Nœud de sortie (refus définitif), services `.onion`, Snowflake, ponts `webtunnel`.
- Navigateur Tor sur le PC (mentionné, hors périmètre d'une appli qui pilote un serveur).
- Statistiques d'usage du relais dans l'appli — Tor Metrics le fait déjà.
