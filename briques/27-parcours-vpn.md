# Brique 27 — Choisir comment accéder à son serveur

> Contexte : application PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
>
> Cette brique remplace l'ancien parcours uniquement consacré à WireGuard.
>
> Son objectif n'est plus seulement d'installer un VPN, mais **d'apprendre à choisir le bon mode d'accès à chaque service**.
>
> Beaucoup de débutants cherchent **la** bonne solution pour exposer leur serveur sur Internet. En réalité, il n'existe pas de réponse universelle. Selon les usages, on peut :
>
> - publier un service sur Internet ;
> - le réserver à un VPN ;
> - combiner les deux.
>
> Ce parcours aide l'utilisateur à comprendre cette différence avant toute installation.

---

# Le message pédagogique principal

Avant de parler de WireGuard, il faut casser une idée reçue :

> **Tous les services n'ont pas vocation à être accessibles de la même manière.**

Un Nextcloud est souvent destiné à être utilisé depuis n'importe où.

Une interface d'administration comme Dockge ou Portainer, au contraire, ne devrait pratiquement jamais être directement accessible depuis Internet.

Dans la plupart des installations personnelles, **la meilleure architecture consiste à combiner plusieurs méthodes d'accès**.

Exemple :

```text
                Internet
                    │
                    ▼
          Nginx Proxy Manager
                    │
        ┌───────────┴───────────┐
        │                       │
        ▼                       ▼
 cloud.mondomaine.fr      site.mondomaine.fr
     Nextcloud                 Blog

────────────────────────────────────────────

            VPN WireGuard
                    │
                    ▼
              Réseau local
                    │
     ┌──────────────┼──────────────┐
     ▼              ▼              ▼
   Dockge        Glances         SSH
```

L'idée essentielle est la suivante :

- **NPM sert à publier les services destinés au public.**
- **WireGuard sert à accéder aux services privés sans les exposer.**

Le VPN n'est donc **pas une autre façon d'ouvrir un port**.

C'est précisément une façon **d'éviter de l'ouvrir**.

---

# Les étapes du parcours (`parcours/vpn_wireguard.py`)

| # | id | Type | Contenu |
|---|---|---|---|
| 1 | `choisir_exposition` | manuelle | Comprendre les trois modes d'accès : service public (NPM), service privé (VPN), architecture mixte (recommandée). Exemples concrets (Nextcloud, Dockge, SSH...). |
| 2 | `comprendre_vpn` | manuelle | Différence entre VPN d'accès distant et VPN commercial (NordVPN, Proton VPN...). Expliquer clairement que WireGuard ne fournit ni anonymat ni changement d'IP publique. |
| 3 | `prerequis` | commandes | Vérifier Docker, récupérer l'IP publique, détecter un éventuel CGNAT. Si le fournisseur utilise un CGNAT, expliquer immédiatement que la redirection UDP ne pourra pas fonctionner et annoncer les alternatives. |
| 4 | `deployer` | commandes | Déployer `wg-easy`. Présentation détaillée du Compose : `cap_add`, `sysctls`, volume de configuration, ports UDP/TCP, variables d'environnement. |
| 5 | `pare_feu` | commandes | Autoriser uniquement `51820/udp` dans UFW. Expliquer pourquoi l'interface d'administration (`51821`) reste volontairement inaccessible depuis Internet. |
| 6 | `box` | manuelle | Configurer la redirection de port UDP sur la box Internet. Insister sur le fait qu'il s'agit bien d'UDP et non de TCP. Renvoi vers la fiche `usage_box`. |
| 7 | `premier_client` | manuelle | Créer un premier appareil dans `wg-easy`, scanner le QR Code, expliquer les modes "tout le trafic" et "split tunnel". Recommandation : split tunnel par défaut. |
| 8 | `verification` | manuelle | Tester impérativement depuis la 4G (Wi-Fi désactivé), accéder à Dockge ou SSH via l'adresse privée. Expliquer qu'un test depuis le réseau local ne valide rien. |
| 9 | `refermer_ports` | manuelle, sensible | Une fois le VPN opérationnel, montrer quels services peuvent désormais être retirés d'Internet (Dockge, Glances, SSH...) et proposer les commandes `ufw delete allow ...`. Expliquer que Nextcloud ou un site web restent, eux, accessibles via NPM. |
| 10 | `alternatives` | manuelle, optionnelle | Présenter rapidement Tailscale et Headscale pour les utilisateurs bloqués par un CGNAT ou ne souhaitant ouvrir aucun port. Aucun déploiement automatique. |
| 11 | `bilan` | manuelle | Résumer les acquis : savoir choisir entre NPM, VPN ou une architecture mixte selon les besoins de chaque service. |

---

# Distinction fondamentale : les deux types de VPN

Cette explication apparaît dans l'étape 2.

| | **VPN d'accès distant** | **VPN commercial** |
|---|---|---|
| But | rejoindre **son propre réseau** | faire sortir son trafic par un fournisseur |
| Serveur | le vôtre | celui du fournisseur |
| IP publique | inchangée | remplacée |
| Anonymat | aucun | limité et dépendant du fournisseur |
| Utilisation | accéder à ses services privés | confidentialité de la navigation |

Cette distinction est indispensable : beaucoup de débutants installent WireGuard en pensant obtenir un service comparable à NordVPN.

---

# Le message de sécurité

Ce parcours ne cherche pas à convaincre que **tout** doit passer par un VPN.

Il explique au contraire que :

- un service destiné au public doit rester accessible publiquement ;
- un outil d'administration n'a généralement aucune raison d'être visible sur Internet.

L'utilisateur comprend ainsi qu'un serveur moderne utilise souvent **les deux approches simultanément**.

---

# Règles de sûreté

- Aucun mot de passe ni aucune clé privée ne transitent par l'application.
- Les clés WireGuard sont générées directement par `wg-easy`.
- Le journal de l'application ne contient jamais les secrets.
- Le parcours ne modifie jamais la configuration SSH.
- Aucun `ufw deny` n'est exécuté automatiquement.
- Les éventuelles suppressions de règles UFW sont proposées comme actions sensibles et confirmées par l'utilisateur.

---

# Fixtures (`--fake`)

- `curl_ip_publique.txt`
- `docker_version.txt`
- `compose_up_generique.txt`
- `ufw_allow_port.txt`
- `ufw_delete.txt`

Mise à jour de `FAKE_ETAT` et `FAKE_CHECKS` pour chaque étape.

---

# Tests (`tests/test_vpn.py`)

- Chargement du parcours.
- Identifiants d'étapes uniques.
- Explications suffisamment développées.
- Présence de la distinction entre VPN d'accès distant et VPN commercial.
- Vérification que seul `51820/udp` est ouvert.
- Vérification que `51821` n'est jamais publié par UFW.
- Aucune commande ne modifie SSH.
- Aucun `ufw deny`.
- Aucun secret codé en dur.
- Les commandes de fermeture de ports apparaissent uniquement dans l'étape dédiée.
- L'entrée `wireguard` a disparu du catalogue logiciel au profit de ce parcours.

---

# Critères d'acceptation

- `pytest` vert.
- `python main.py --fake --smoke` retourne un code 0.
- Le parcours se déroule intégralement en mode `--fake`.
- La détection du CGNAT est correctement expliquée.
- Le catalogue ne propose plus WireGuard comme simple logiciel.
- À la fin du parcours, l'utilisateur comprend qu'il n'existe pas une seule bonne manière d'exposer un serveur : **chaque service possède son propre niveau d'exposition adapté à son usage.**