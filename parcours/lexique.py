"""parcours/lexique.py — Données du lexique cliquable (brique 35).

Les définitions s'affichent dans un panneau de l'interface quand on clique
sur un lien de type `[mot](lexique:mot)`.
Les clés doivent être en minuscules, sans accents. C'est l'identifiant.
"""
from __future__ import annotations

LEXIQUE: dict[str, str] = {
    "pare-feu": (
        "Un **pare-feu** (ou *firewall*) est un système de sécurité réseau qui "
        "surveille et contrôle le trafic entrant et sortant. "
        "Sur ce serveur, c'est généralement `ufw` qui s'en charge. Il bloque "
        "tous les ports par défaut, sauf ceux explicitement ouverts (comme le 22 pour SSH "
        "ou le 80/443 pour le web)."
    ),
    "depot": (
        "Un **dépôt** (ou *repository* / *repo*) est un espace de stockage où "
        "sont conservés des paquets logiciels. "
        "Sous Ubuntu, la commande `apt` télécharge les programmes depuis des "
        "dépôts officiels ou des dépôts tiers (comme celui de Docker)."
    ),
    "demon": (
        "Un **démon** (ou *daemon*) est un programme qui tourne en arrière-plan, "
        "sans interaction directe avec l'utilisateur. "
        "Le démon Docker, par exemple, écoute les requêtes et gère les conteneurs "
        "en permanence."
    ),
    "reverse-proxy": (
        "Un **reverse proxy** (ou *proxy inverse*) est un serveur placé devant "
        "les applications web. Il reçoit toutes les requêtes (port 80/443) et les "
        "redirige vers la bonne application en fonction du nom de domaine demandé. "
        "Il s'occupe souvent du chiffrement HTTPS de manière centralisée."
    ),
    "reseau-docker": (
        "Un **réseau Docker** relie des conteneurs entre eux. Sur un même réseau, "
        "un conteneur en atteint un autre **par son nom** (ex. `nextcloud`), sans "
        "avoir besoin de publier de port sur la machine hôte. Ici, les "
        "applications sont rangées par **famille** (fichiers, bureautique, "
        "médias…), un réseau par famille : une application ne voit que sa "
        "famille, et seuls le [reverse proxy](lexique:reverse-proxy) et la "
        "supervision les rejoignent toutes, pour joindre chaque application "
        "tout en la gardant invisible depuis l'extérieur."
    ),
    "sso": (
        "Le **SSO** (*Single Sign-On*, authentification unique) permet de se "
        "connecter **une seule fois** pour accéder à plusieurs services, au lieu "
        "d'un mot de passe par application. Un portail SSO (comme Authelia) "
        "s'intercale devant le [reverse proxy](lexique:reverse-proxy) : c'est lui "
        "qui garde la porte. À ne pas confondre avec un simple annuaire de liens "
        "(une *homepage*), qui n'authentifie personne."
    ),
    "forward-auth": (
        "Le **forward-auth** (*authentification déléguée*) est le mécanisme par "
        "lequel un [reverse proxy](lexique:reverse-proxy) (NPM) demande à un portail "
        "[SSO](lexique:sso) « cet utilisateur a-t-il le droit d'accéder ? » **avant** "
        "de laisser passer la requête vers le service. Si le portail répond non, le "
        "visiteur est renvoyé vers l'écran de connexion ; s'il répond oui, la requête "
        "poursuit son chemin normalement."
    ),
    "pty": (
        "Un **pty** (pour *pseudo-terminal*) est une interface logicielle qui émule "
        "un terminal physique. Lors d'une connexion SSH, il permet aux programmes "
        "qui attendent une saisie utilisateur (comme l'invite de mot de passe `sudo`) "
        "de s'afficher correctement, mais nous l'évitons pour l'automatisation."
    ),
    "ssh": (
        "**SSH** (*Secure Shell*) est le protocole de communication sécurisé standard "
        "pour administrer des serveurs à distance. "
        "Toutes les commandes exécutées par cette application transitent par une "
        "connexion SSH chiffrée."
    ),
    "nom-de-domaine": (
        "Un **nom de domaine** est l'adresse lisible d'un service (`cloud.exemple.fr`) "
        "que le [DNS](lexique:dns) traduit en adresse IP. C'est lui qui remplace la "
        "suite « IP:port » impossible à retenir, et c'est aussi lui qui figure sur le "
        "[certificat](lexique:certificat) HTTPS. Sans nom de domaine, pas de "
        "certificat automatique : c'est le tout premier prérequis pour publier un "
        "service."
    ),
    "dns": (
        "Le **DNS** (*Domain Name System*) est l'annuaire d'Internet : il traduit un "
        "[nom de domaine](lexique:nom-de-domaine) en adresse IP. Un enregistrement "
        "**A** (IPv4) ou **AAAA** (IPv6) fait pointer votre nom vers l'IP publique de "
        "votre box. Une modification DNS peut mettre de quelques minutes à quelques "
        "heures à se *propager* : c'est la cause n°1 des échecs de certificat juste "
        "après la mise en place."
    ),
    "ddns": (
        "Le **DNS dynamique** (*DDNS*) répond à un problème des connexions "
        "résidentielles : l'IP publique de la box **change** régulièrement, ce qui "
        "casserait un enregistrement [DNS](lexique:dns) figé. Un client DDNS "
        "(sur la box ou sur le serveur) prévient le fournisseur à chaque changement "
        "d'IP et met le nom à jour tout seul. C'est ce qui permet à un "
        "[nom de domaine](lexique:nom-de-domaine) de continuer à pointer chez vous."
    ),
    "vpn": (
        "Un **VPN** (*Virtual Private Network*) est un tunnel chiffré entre deux "
        "points. Attention, deux usages très différents portent ce nom : le **VPN "
        "d'accès distant** (celui de ce parcours) sert à rejoindre **son propre "
        "réseau** depuis l'extérieur, sans exposer ses services sur Internet ; le "
        "**VPN commercial** (NordVPN, Proton VPN…) sert à faire sortir sa navigation "
        "par un fournisseur. Le premier ne change pas votre IP publique et n'apporte "
        "aucun anonymat : ce n'est pas son rôle."
    ),
    "wireguard": (
        "**WireGuard** est un protocole de [VPN](lexique:vpn) moderne, réputé pour "
        "sa simplicité et sa rapidité. Il fonctionne sur **un seul port en UDP** et "
        "chaque appareil possède sa propre paire de clés. Ici, on le pilote avec "
        "*wg-easy*, une interface web qui génère les clés et les configurations à "
        "votre place — vous n'avez aucune clé à manipuler à la main."
    ),
    "split-tunnel": (
        "Le **split tunnel** (« tunnel divisé ») fait passer par le "
        "[VPN](lexique:vpn) **seulement** le trafic destiné à votre réseau, et "
        "laisse le reste de votre navigation emprunter la connexion normale. "
        "L'inverse (« full tunnel ») envoie **tout** le trafic dans le tunnel — "
        "utile sur un Wi-Fi public pour tout chiffrer, mais inutile au quotidien. "
        "Pour un simple accès à ses services privés, le split tunnel est le "
        "réglage recommandé."
    ),
    "cgnat": (
        "Le **CGNAT** (*Carrier-Grade NAT*) est un partage d'une même IP publique "
        "entre plusieurs abonnés, pratiqué par certains opérateurs (souvent en 4G/5G "
        "ou en fibre d'entrée de gamme). Sa conséquence est nette : **aucune "
        "redirection de port ne peut fonctionner**, car vous ne possédez pas l'IP "
        "publique. On le repère quand l'IP « WAN » affichée par la box est en "
        "`100.64.x.x`. La solution : demander une vraie IP publique à l'opérateur, ou "
        "passer par un tunnel/VPN."
    ),
    "redirection-de-port": (
        "La **redirection de port** (*NAT/PAT*, « port forwarding », « virtual "
        "server » selon les marques) indique à la box quoi faire d'une connexion "
        "entrante : un `port externe` est renvoyé vers `IP locale:port interne` d'une "
        "machine du réseau. C'est ce qui rend un service du serveur joignable depuis "
        "Internet. Sans elle, la box bloque tout trafic entrant."
    ),
    "hairpinning": (
        "Le **hairpinning** (ou *NAT loopback*) est la capacité d'une box à "
        "renvoyer vers le réseau local une connexion qui vise sa propre IP "
        "**publique**. Beaucoup de box grand public en sont incapables : depuis "
        "la maison, `https://service.mondomaine.fr` échoue alors que le même "
        "lien fonctionne en 4G. Deux contournements : le fichier `hosts` de "
        "chaque appareil (rapide, une machine à la fois), ou un résolveur "
        "[DNS](lexique:dns) local qui répond l'adresse du réseau local pour vos "
        "domaines (réglé une fois, valable pour tout le réseau)."
    ),
    "certificat": (
        "Un **certificat** TLS/SSL est ce qui permet le **HTTPS** (le cadenas du "
        "navigateur) : il chiffre la connexion et prouve l'identité du "
        "[nom de domaine](lexique:nom-de-domaine). *Let's Encrypt* en délivre "
        "gratuitement ; le [reverse proxy](lexique:reverse-proxy) le demande et le "
        "renouvelle automatiquement. La validation se fait en frappant le port 80 "
        "**depuis Internet** : ce port doit donc être ouvert, même pour un service "
        "entièrement en HTTPS."
    ),
    "letsencrypt": (
        "**Let's Encrypt** est une autorité de certification **gratuite et "
        "automatisée** : elle délivre les [certificats](lexique:certificat) HTTPS "
        "qui affichent le cadenas du navigateur. Un [reverse proxy](lexique:reverse-proxy) "
        "comme Nginx Proxy Manager les demande et les **renouvelle tout seul** (ils "
        "durent 90 jours). La validation se fait en joignant votre "
        "[nom de domaine](lexique:nom-de-domaine) **depuis Internet** sur le port 80 : "
        "ce port doit donc rester accessible, même pour un service servi en HTTPS."
    ),
    "volume": (
        "Un **volume** Docker est l'espace où un conteneur **conserve ses données** "
        "(fichiers Nextcloud, base de données…) en dehors du conteneur lui-même. "
        "C'est ce qui fait qu'un conteneur peut être recréé sans rien perdre. Un "
        "volume survit à un `down` mais **pas** à un `down -v`, qui l'efface — d'où la "
        "règle : une sauvegarde à jour avant de toucher à une stack."
    ),
    "extension-postgresql": (
        "Une **extension** PostgreSQL ajoute des fonctionnalités à un cluster sans "
        "changer son cœur : `pgcrypto` (chiffrement), `pg_stat_statements` "
        "(statistiques de requêtes), `postgis` (données géographiques)… Elle s'active "
        "par base avec `CREATE EXTENSION`. Certaines, dont `pg_stat_statements`, "
        "doivent en plus figurer dans `shared_preload_libraries` — un réglage qui ne "
        "se recharge qu'au démarrage du cluster, d'où le redémarrage nécessaire pour "
        "qu'elles prennent effet."
    ),
    "docker-compose": (
        "**Docker Compose** est un outil permettant de décrire une application Docker "
        "dans un simple fichier texte (`compose.yaml`). Ce fichier indique notamment "
        "quels conteneurs lancer, quelles images utiliser, quels ports exposer et "
        "quels dossiers partager avec le serveur."
    ),
    "compose": (
        "Un **compose** est un fichier `compose.yaml` utilisé par Docker Compose pour "
        "décrire une application. Dans cette documentation, les termes *compose* et "
        "*fichier Compose* désignent ce même fichier."
    ),
    "stack": (
        "Une **stack** est une application complète gérée par Docker Compose. "
        "Elle peut contenir un ou plusieurs conteneurs, leurs volumes, leurs réseaux "
        "et leur configuration. Dans ce parcours, chaque stack possède son propre dossier."
    ),
    "conteneur": (
        "Un **conteneur** est un environnement isolé dans lequel une application "
        "s'exécute avec tout ce dont elle a besoin. Contrairement à une machine "
        "virtuelle, il partage le noyau du système d'exploitation de l'hôte, ce qui "
        "le rend beaucoup plus léger."
    ),
    "image": (
        "Une **image** Docker est un modèle à partir duquel un conteneur est créé. "
        "Elle contient le système de fichiers et les paramètres nécessaires pour "
        "exécuter une application. Les images sont stockées dans des dépôts (Docker "
        "Hub, GitHub Container Registry…) et peuvent être téléchargées ou mises à jour."
    ),
    "port": (
        "Un **port réseau** est un numéro permettant de diriger les connexions vers "
        "une application précise. Plusieurs applications peuvent fonctionner sur un "
        "même serveur à condition d'utiliser des ports différents."
    ),
    "socket-docker": (
        "Le **socket Docker** est l'interface de communication utilisée pour contrôler "
        "le moteur Docker. Une application qui y a accès peut créer, arrêter ou "
        "supprimer des conteneurs."
    ),
    "service": (
        "Dans Docker Compose, un **service** décrit un conteneur à exécuter. "
        "Une stack peut contenir un seul service (par exemple Glances) ou plusieurs "
        "services qui coopèrent (par exemple Nextcloud et sa base de données PostgreSQL)."
    ),
    "logs": (
        "Les **logs** (journaux) sont les messages produits par une application pendant "
        "son fonctionnement. Ils permettent de comprendre ce qu'elle fait et d'aider "
        "au diagnostic en cas de problème."
    ),
    "docker": (
        "**Docker** fait tourner des applications dans des "
        "[conteneurs](lexique:conteneur) : des environnements isolés, légers et "
        "reproductibles. Plutôt que d'installer un logiciel et ses dépendances "
        "directement sur le système, on récupère une [image](lexique:image) toute "
        "prête et on la lance. C'est la fondation de ce serveur : chaque application "
        "vit dans son conteneur. On l'installe ici depuis le [dépôt](lexique:depot) "
        "officiel, via [APT](lexique:apt)."
    ),
    "dockge": (
        "**Dockge** est une interface web légère pour gérer ses [stacks](lexique:stack) "
        "[Docker Compose](lexique:docker-compose). On y démarre, arrête, édite et "
        "surveille les applications depuis un navigateur, sans passer par le terminal. "
        "Chaque stack correspond à un dossier contenant un `compose.yaml`. Dockge et "
        "cette application sont complémentaires : l'un tourne **sur** le serveur, "
        "l'autre le pilote à distance en [SSH](lexique:ssh)."
    ),
    "npm": (
        "**Nginx Proxy Manager** (NPM) est un [reverse proxy](lexique:reverse-proxy) "
        "doté d'une interface web. Il reçoit les connexions HTTP/HTTPS et les redirige "
        "vers la bonne application selon le [nom de domaine](lexique:nom-de-domaine) "
        "demandé, et gère automatiquement les [certificats](lexique:certificat) HTTPS "
        "[Let's Encrypt](lexique:letsencrypt). C'est le point d'entrée idéal quand on "
        "héberge plusieurs services derrière un seul serveur. (À ne pas confondre avec "
        "le `npm` de Node.js, qui n'a rien à voir.)"
    ),
    "nextcloud": (
        "**Nextcloud** est une plateforme de *cloud* personnel auto-hébergée : "
        "fichiers, agenda, contacts, photos et applications, sur votre propre serveur. "
        "Techniquement, c'est une [stack](lexique:stack) complète — l'application web, "
        "une base de données et un cache — assemblée avec "
        "[Docker Compose](lexique:docker-compose). Elle illustre bien pourquoi les "
        "données importantes doivent vivre dans des [volumes](lexique:volume) "
        "persistants, hors des conteneurs."
    ),
    "tor": (
        "**Tor** (*The Onion Router*) est un réseau public qui protège une connexion "
        "en la faisant passer par **trois serveurs successifs** choisis au hasard : "
        "chacun ne connaît que son voisin, de sorte qu'aucun ne peut relier à lui "
        "seul votre identité à votre activité (le *routage en oignon*). Il sert à "
        "contourner la censure et à protéger des personnes exposées. Faire tourner un "
        "maillon (un [relais](lexique:relais-tor) ou un [pont](lexique:pont-tor)) "
        "**contribue** au réseau, mais **n'anonymise pas** votre propre trafic — pour "
        "cela, c'est le Navigateur Tor, sur son PC."
    ),
    "relais-tor": (
        "Un **relais** Tor est un maillon du réseau qui achemine le trafic d'inconnus "
        "**entre nœuds Tor**. Un relais **intermédiaire** ne parle qu'à d'autres "
        "nœuds : aucun trafic ne quitte le réseau par chez lui, il ne porte donc pas "
        "la responsabilité d'un [nœud de sortie](lexique:noeud-de-sortie). Son IP est "
        "toutefois **publiée** dans le [consensus](lexique:consensus-tor), ce qui "
        "peut amener certains sites à la bloquer."
    ),
    "pont-tor": (
        "Un **pont** (*bridge*) Tor est un point d'entrée **non publié** dans "
        "l'annuaire public, destiné aux personnes dont le pays bloque Tor. Comme son "
        "IP n'apparaît pas dans le [consensus](lexique:consensus-tor), aucun site ne "
        "se met à la bloquer ; avec le transport **obfs4**, son trafic est en plus "
        "déguisé pour passer les pare-feux censeurs. C'est le rôle le plus discret et "
        "le plus utile par personne aidée."
    ),
    "noeud-de-sortie": (
        "Un **nœud de sortie** (*exit node*) est le dernier maillon d'un circuit "
        "Tor : c'est par lui que le trafic **quitte** le réseau vers l'Internet "
        "public. Ce trafic **porte l'adresse IP du nœud de sortie** : tout ce que des "
        "inconnus y font passer lui est attribué en première approche (plaintes pour "
        "abus, ennuis juridiques). Cette application **n'en installe pas** — c'est "
        "hors de portée d'une ligne domestique."
    ),
    "consensus-tor": (
        "Le **consensus** est l'annuaire public du réseau Tor : la liste, signée et "
        "mise à jour régulièrement, des [relais](lexique:relais-tor) disponibles et "
        "de leurs adresses. Un relais intermédiaire y figure (son IP est donc "
        "publique) ; un [pont](lexique:pont-tor), volontairement, n'y figure pas."
    ),
    "snowflake-tor": (
        "**Snowflake** est un [pont](lexique:pont-tor) Tor d'un genre différent : "
        "au lieu d'écouter un port fixe, il relaie des connexions **WebRTC** "
        "éphémères — la technologie des appels vidéo dans le navigateur — entre "
        "une personne censurée et un serveur Snowflake du projet Tor. N'ayant pas "
        "de port fixe à publier, il ne figure pas non plus dans le "
        "[consensus](lexique:consensus-tor), et ne nécessite souvent aucune "
        "redirection de port sur la box."
    ),
    "fediverse": (
        "Le **fédiverse** (contraction de « fédération » et « univers ») est un "
        "ensemble de serveurs de réseaux sociaux **indépendants** qui communiquent "
        "entre eux grâce à un protocole commun, [ActivityPub](lexique:activitypub). "
        "Chacun héberge ses propres comptes mais peut suivre et échanger avec les "
        "comptes des autres serveurs — comme des serveurs de courrier électronique "
        "qui s'envoient des messages. Mastodon et GoToSocial en font partie. Il n'y "
        "a pas d'entreprise unique au centre : c'est un réseau de réseaux."
    ),
    "activitypub": (
        "**ActivityPub** est le **protocole** standard du "
        "[fédiverse](lexique:fediverse) : il définit comment des serveurs de réseaux "
        "sociaux indépendants s'échangent messages, abonnements et publications. "
        "C'est parce qu'ils parlent tous ActivityPub qu'une instance GoToSocial peut "
        "suivre un compte Mastodon, et inversement."
    ),
    "federation": (
        "La **fédération**, c'est la capacité de votre serveur à **échanger** avec "
        "d'autres serveurs du [fédiverse](lexique:fediverse) : vos comptes peuvent "
        "suivre des comptes ailleurs, et être suivis. La contrepartie : se fédérer "
        "revient à **recevoir et stocker** du contenu venu d'autres serveurs (même "
        "si vos inscriptions sont fermées), et à pouvoir être **défédéré** — coupé — "
        "par une autre instance. C'est une bonne raison de commencer en cercle fermé."
    ),
    # ── Bases de données & stockage (brique 39) ────────────────────────────
    "postgresql": (
        "**PostgreSQL** est un système de gestion de base de données relationnelle "
        "libre, réputé pour sa robustesse et son respect des standards SQL. Sur ce "
        "serveur, il tourne dans un [conteneur](lexique:conteneur) "
        "[Docker](lexique:docker), ses données rangées dans un [volume](lexique:volume) "
        "sur l'hôte. Il héberge les données des applications (Nextcloud, listmonk…) et "
        "peut être **répliqué** vers un second serveur pour la haute disponibilité."
    ),
    "mariadb": (
        "**MariaDB** est un système de gestion de base de données relationnelle "
        "libre, dérivé de MySQL et compatible avec lui. Comme "
        "[PostgreSQL](lexique:postgresql), il tourne dans un "
        "[conteneur](lexique:conteneur) [Docker](lexique:docker) et utilise SQL. "
        "C'est le SGBD attendu par de nombreuses applications auto-hébergées "
        "(WordPress, Nextcloud…), qui le proposent souvent comme base par défaut "
        "dans leur documentation."
    ),
    "redis": (
        "**Redis** est une base de données en mémoire, orientée clé-valeur. Sa "
        "force est la vitesse : lire ou écrire une petite donnée y est quasi "
        "instantané, ce qui en fait un choix courant pour le cache, les sessions "
        "ou les files d'attente internes d'une application — jamais un "
        "remplacement de [PostgreSQL](lexique:postgresql) ou "
        "[MariaDB](lexique:mariadb) pour des données relationnelles. Il peut "
        "conserver ses données sur disque (persistance activable), mais ce n'est "
        "pas systématiquement son rôle."
    ),
    "mongodb": (
        "**MongoDB** est une base de données orientée documents : au lieu de "
        "tables et de lignes, elle stocke des documents proches du JSON, dont la "
        "structure peut varier d'un document à l'autre. Elle convient à des "
        "données qui évoluent ou s'imbriquent naturellement, mais son modèle est "
        "différent de celui d'un SGBD relationnel comme "
        "[PostgreSQL](lexique:postgresql) — migrer une application de l'un vers "
        "l'autre n'est pas un simple changement d'image [Docker](lexique:docker)."
    ),
    "influxdb": (
        "**InfluxDB** est une base de données spécialisée dans les séries "
        "temporelles : des mesures associées à un instant précis (température, "
        "charge processeur, trafic réseau…). Elle est optimisée pour l'écriture "
        "continue de ces mesures et pour les requêtes qui portent sur une "
        "période. Ce n'est pas une alternative générale à "
        "[PostgreSQL](lexique:postgresql) : elle n'a d'intérêt que lorsque les "
        "données à stocker sont réellement de ce type."
    ),
    "sqlite": (
        "**SQLite** est une base de données relationnelle **sans serveur** : "
        "elle tient dans un simple fichier, ouvert directement par l'application "
        "qui l'utilise — pas de [conteneur](lexique:conteneur) ni de "
        "[port](lexique:port) dédiés. Elle convient bien à une application "
        "autonome avec peu d'écritures concurrentes ; au-delà, "
        "[PostgreSQL](lexique:postgresql) ou [MariaDB](lexique:mariadb) prennent "
        "le relais."
    ),
    "wal": (
        "Le **WAL** (*Write-Ahead Log*, journal des écritures anticipées) est le "
        "journal où PostgreSQL inscrit **chaque modification avant** de l'appliquer "
        "aux fichiers de données. Il garantit qu'aucune transaction validée n'est "
        "perdue en cas de coupure. C'est aussi le socle de la "
        "[réplication](lexique:replication) : le [réplica](lexique:replica) rejoue le "
        "flux WAL du [primaire](lexique:primary) pour rester à l'identique. Le réglage "
        "`wal_level=replica` prépare justement le primaire à cet usage."
    ),
    "replication": (
        "La **réplication** maintient une copie vivante d'une base sur un second "
        "serveur. En *réplication physique par streaming*, le "
        "[réplica](lexique:replica) reçoit en continu le flux [WAL](lexique:wal) du "
        "[primaire](lexique:primary) et rejoue chaque écriture, restant synchronisé "
        "en quasi temps réel. Le réplica reste en **lecture seule**. C'est la base de "
        "la haute disponibilité : si le primaire tombe, la copie existe déjà."
    ),
    "primary": (
        "Le **primaire** (*primary*) est le serveur PostgreSQL principal : celui qui "
        "accepte les **écritures**. Il produit un flux [WAL](lexique:wal) que ses "
        "[réplicas](lexique:replica) consomment pour se synchroniser. Dans une "
        "architecture répliquée, c'est le point d'entrée des modifications ; les "
        "copies, elles, ne servent qu'à lire."
    ),
    "replica": (
        "Un **réplica** (*replica* / *standby*) est une copie en **lecture seule** "
        "d'une base PostgreSQL, tenue à jour en rejouant le flux [WAL](lexique:wal) du "
        "[primaire](lexique:primary). Il sert à répartir les lectures et, surtout, à "
        "disposer d'une base prête si le primaire tombe. On le crée par un clone "
        "initial (`pg_basebackup`), puis il suit le primaire en continu (*streaming "
        "replication*)."
    ),
    "dump": (
        "Un **dump** est une sauvegarde **logique** d'une base : un fichier (souvent "
        "SQL) contenant de quoi **recréer** les données et leur structure. Sous "
        "PostgreSQL, `pg_dump` exporte une base et `pg_dumpall` tout le cluster. À la "
        "différence de la [réplication](lexique:replication), qui maintient une copie "
        "vivante, un dump est une **photo figée** à un instant donné — idéal pour "
        "l'archivage et la restauration."
    ),
    "luks": (
        "**LUKS** (*Linux Unified Key Setup*) est le standard de chiffrement de disque "
        "sous Linux. Il chiffre un périphérique entier (une partition, un disque "
        "externe de sauvegarde) : sans la phrase de passe, son contenu est illisible. "
        "C'est ce qui protège une sauvegarde **hors-site** en cas de vol ou de perte "
        "du support. On l'ouvre avec `cryptsetup`, la phrase de passe étant fournie "
        "sur l'entrée standard, jamais en argument."
    ),
    # ── Base saine : accès, système, paquets (brique 39) ───────────────────
    "sudo": (
        "**sudo** (*substitute user do*) exécute **une** commande avec les droits "
        "d'administrateur, sans avoir à ouvrir une session [root](lexique:root). Le "
        "compte autorisé tape **son propre** mot de passe, et seuls le temps et la "
        "commande demandés bénéficient des privilèges. C'est plus sûr que de "
        "travailler en permanence en root : chaque geste sensible est explicite. Dans "
        "cette application, le `sudo` est toujours écrit visiblement, jamais caché."
    ),
    "root": (
        "**root** est le compte administrateur suprême d'un système Linux : il peut "
        "tout faire, sans aucune restriction. Y rester connecté en permanence est "
        "risqué — une simple faute de frappe peut casser le système — et déconseillé. "
        "La bonne pratique est d'utiliser un compte normal et d'élever ses droits au "
        "coup par coup avec [sudo](lexique:sudo). C'est pourquoi ce parcours interdit "
        "la connexion [SSH](lexique:ssh) directe en root (`PermitRootLogin no`)."
    ),
    "cle-ssh": (
        "Une **clé SSH** remplace le mot de passe pour se connecter en "
        "[SSH](lexique:ssh). Elle va par paire : une **clé privée**, qui reste "
        "secrète sur votre ordinateur, et une **clé publique**, installée sur le "
        "serveur (`~/.ssh/authorized_keys`). Le serveur ne connaît que la partie "
        "publique et ne peut pas en déduire la privée. C'est bien plus robuste qu'un "
        "mot de passe : rien à deviner, donc rien à trouver par force brute."
    ),
    "ufw": (
        "**UFW** (*Uncomplicated Firewall*) est l'interface simplifiée d'Ubuntu pour "
        "piloter le [pare-feu](lexique:pare-feu). Il permet d'écrire des règles "
        "lisibles (`ufw allow OpenSSH`) sans manipuler directement `iptables` ou "
        "`nftables`. Par principe, tout le trafic entrant est bloqué et l'on ouvre "
        "seulement les services utiles. Règle d'or : autoriser SSH **avant** "
        "d'activer UFW, sous peine de se couper l'accès."
    ),
    "fail2ban": (
        "**Fail2ban** surveille les journaux du serveur et **bannit temporairement** "
        "les adresses IP qui multiplient les échecs de connexion, typiquement sur "
        "[SSH](lexique:ssh). Il complète le [pare-feu](lexique:pare-feu) : là où "
        "celui-ci ouvre ou ferme des [ports](lexique:port), fail2ban réagit au "
        "*comportement*. Un bannissement est réversible et ne condamne pas une erreur "
        "ponctuelle. On consulte une prison avec `fail2ban-client status sshd`."
    ),
    "apt": (
        "**APT** (*Advanced Package Tool*) est le gestionnaire de "
        "[paquets](lexique:paquet) d'Ubuntu et Debian. Il installe, met à jour et "
        "supprime les logiciels depuis des [dépôts](lexique:depot). Deux commandes "
        "reviennent sans cesse : `apt-get update` rafraîchit le catalogue des "
        "versions disponibles, `apt-get upgrade` installe les nouvelles. C'est "
        "l'outil standard pour garder le système à jour."
    ),
    "paquet": (
        "Un **paquet** est un logiciel prêt à installer, empaqueté avec ses fichiers "
        "et la liste de ses dépendances. Sur Ubuntu, les paquets `.deb` sont gérés "
        "par [APT](lexique:apt) et proviennent des [dépôts](lexique:depot). Installer "
        "un paquet installe automatiquement ce dont il a besoin pour fonctionner. "
        "C'est l'unité de base de la gestion logicielle du système."
    ),
    "systemd": (
        "**systemd** est le chef d'orchestre des services sous Ubuntu : il démarre, "
        "arrête et surveille les programmes qui tournent en arrière-plan (SSH, "
        "[fail2ban](lexique:fail2ban), Docker…). On le pilote avec `systemctl` "
        "(`systemctl restart ssh`, `systemctl enable --now fail2ban`). Il gère aussi "
        "des *cibles* comme la mise en veille (`sleep.target`), qu'on peut neutraliser "
        "avec `systemctl mask`."
    ),
    "cron": (
        "**cron** est le planificateur de tâches historique de Linux : il exécute des "
        "commandes à intervalles réguliers (chaque nuit, chaque heure…) d'après une "
        "table appelée *crontab*. Il sert par exemple à lancer une sauvegarde "
        "automatique. Ubuntu s'appuie aussi de plus en plus sur les *timers* de "
        "[systemd](lexique:systemd), qui remplissent le même rôle avec une meilleure "
        "intégration aux journaux."
    ),
    # ── Réplication vers un second serveur (brique 59) ─────────────────────
    "rsync": (
        "**rsync** est un outil de copie de fichiers qui ne transfère que ce qui a "
        "changé, par-dessus [SSH](lexique:ssh) le cas échéant. Il sert ici à "
        "pousser les sauvegardes déjà produites vers un second serveur : `rrsync` "
        "(fourni avec le paquet `rsync`) en est une version restreinte, forcée par "
        "`authorized_keys`, qui ne peut ni ouvrir de shell ni sortir d'un dossier "
        "précis — utile pour un compte qui ne doit savoir faire QUE ça."
    ),
    "restic": (
        "**restic** est un logiciel de sauvegarde qui découpe les fichiers en "
        "morceaux, ne stocke chaque morceau qu'une fois (**déduplication**) et "
        "chiffre tout avant l'envoi. Chaque passage crée une **version** complète "
        "consultable, mais seuls les morceaux nouveaux voyagent. Son récepteur, "
        "`rest-server`, peut fonctionner en **ajout seulement** : celui qui envoie "
        "ne peut pas effacer ce qui est déjà reçu."
    ),
    # ── Déverrouillage distant du disque chiffré (brique 45) ───────────────
    "initramfs": (
        "L'**initramfs** (*initial RAM filesystem*) est une image minimale, "
        "chargée en mémoire **avant** le vrai système, qui prépare le disque "
        "principal pour que Linux puisse démarrer dessus. C'est là qu'intervient, "
        "par exemple, le déverrouillage d'un disque [LUKS](lexique:luks) : le "
        "système normal ne peut pas encore démarrer tant que le disque qui le "
        "contient reste chiffré. Un mini-serveur SSH comme "
        "[dropbear](lexique:dropbear) peut y tourner pour permettre ce "
        "déverrouillage à distance."
    ),
    "dropbear": (
        "**dropbear** est un mini-serveur [SSH](lexique:ssh), beaucoup plus léger "
        "qu'OpenSSH, conçu pour tenir dans un espace de démarrage restreint. Le "
        "paquet `dropbear-initramfs` l'embarque dans l'"
        "[initramfs](lexique:initramfs) pour pouvoir déverrouiller un disque "
        "[LUKS](lexique:luks) à distance, avant que le système normal (et donc le "
        "SSH habituel) n'ait démarré. Comme l'initramfs n'a ni compte ni mot de "
        "passe, dropbear n'accepte qu'une authentification par "
        "[clé SSH](lexique:cle-ssh)."
    ),
    "hadopi": (
        "La **HADOPI** (Haute Autorité pour la diffusion des œuvres et la "
        "protection des droits sur Internet) est l'autorité française chargée de "
        "faire respecter le droit d'auteur en ligne — c'est elle qui envoie les "
        "avertissements en cas de téléchargement d'œuvres protégées sans "
        "autorisation (le fameux « e-mail HADOPI »). *Cette application informe, "
        "elle ne donne pas d'avis juridique* : ce que vous téléchargez reste "
        "votre responsabilité."
    ),
    # ── Base saine : notions de départ (relecture du 12/10/2026) ───────────
    "lts": (
        "**LTS** (*Long Term Support*, support à long terme) désigne une version "
        "d'Ubuntu qui reçoit des correctifs de sécurité pendant au moins **cinq "
        "ans**. Elle sort tous les deux ans, en avril des années paires (26.04 = "
        "avril 2026). C'est le bon choix pour un serveur : on l'installe et on la "
        "garde longtemps, sans changer de version tous les six mois."
    ),
    "adresse-ip": (
        "Une **adresse IP** est le numéro qui identifie une machine sur un réseau, "
        "comme une adresse postale : `192.168.1.20`, par exemple. Chez vous, c'est "
        "la box qui attribue ces adresses aux appareils, par [DHCP](lexique:dhcp). "
        "Pour qu'un serveur garde toujours la même, on la **réserve** dans la box."
    ),
    "dhcp": (
        "Le **DHCP** est le service qui distribue automatiquement les "
        "[adresses IP](lexique:adresse-ip) sur un réseau ; chez vous, c'est la box "
        "qui le rend. Une **réservation DHCP** (ou *bail statique*) demande à la box "
        "de donner toujours la même adresse à un appareil précis, reconnu par son "
        "[adresse MAC](lexique:adresse-mac)."
    ),
    "adresse-mac": (
        "Une **adresse MAC** est l'identifiant gravé dans chaque carte réseau, sous "
        "la forme `3c:52:82:1a:2b:4f`. Contrairement à l'[adresse IP](lexique:adresse-ip), "
        "elle ne change pas : c'est grâce à elle que la box reconnaît un appareil "
        "pour lui réserver toujours la même adresse."
    ),
    "passerelle": (
        "La **passerelle** est l'appareil par lequel une machine sort de son "
        "réseau local pour joindre Internet. Chez vous, c'est la box, souvent à "
        "l'adresse `192.168.1.1` ou `192.168.1.254`."
    ),
    "noyau": (
        "Le **noyau** (*kernel*) est le cœur du système Linux : le programme qui "
        "parle directement au matériel (processeur, mémoire, disques, réseau). Il "
        "est mis à jour comme le reste, mais une nouvelle version ne s'utilise "
        "qu'après un **redémarrage** du serveur."
    ),
    "journal": (
        "Le **journal** du système est le cahier où Linux note tout ce qui se "
        "passe : démarrages de services, connexions [SSH](lexique:ssh), erreurs… "
        "C'est [systemd](lexique:systemd) qui le tient (service `systemd-journald`) "
        "et on le lit avec la commande `journalctl`. C'est le premier endroit où "
        "chercher quand quelque chose ne marche pas."
    ),
    # ── Docker : notions partagées par plusieurs parcours (13/10/2026) ─────
    "adresse-ecoute": (
        "L'**adresse d'écoute** d'un port dit **qui** peut l'atteindre. Dans un "
        "`compose.yaml`, `127.0.0.1:5001:5001` n'ouvre le port que sur le serveur "
        "lui-même : ni le réseau local ni Internet ne le voient, et l'application "
        "l'atteint par sa connexion [SSH](lexique:ssh). Sans ce préfixe "
        "(`5001:5001`), le port est ouvert sur toutes les adresses du serveur. "
        "Attention : un port ouvert par Docker passe **au-dessus** du "
        "[pare-feu](lexique:pare-feu), qui ne le filtre pas. C'est donc l'adresse "
        "d'écoute, et non le pare-feu, qui protège un conteneur."
    ),
    "premier-compte": (
        "La **fenêtre du premier compte** : beaucoup d'applications (Dockge, "
        "Uptime Kuma, SFTPGo, wg-easy…) démarrent sans aucun compte, et le premier "
        "navigateur qui les ouvre devient leur administrateur, sans rien avoir à "
        "prouver. On crée donc ce compte **aussitôt l'application installée**. "
        "Même si l'interface n'écoute que sur le serveur, le compte est une "
        "seconde serrure, celle qui tient si un port est un jour ouvert par erreur."
    ),
}
