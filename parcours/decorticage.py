"""parcours/decorticage.py — Le dictionnaire des mots de commande et des lignes de fichier.

Contenu pédagogique partagé par TOUS les parcours (12/10/2026), sur le modèle du
lexique (`parcours/lexique.py`) : un même mot est expliqué pareil partout, sans
que chaque parcours ait à le réécrire. La logique qui s'en sert vit dans
`core/decorticage.py`.

* `MOTS` : l'infobulle d'un mot de commande. Clé `"<mot>"` pour un mot qui a le
  même sens partout (un programme, un opérateur) ; clé `"<programme> <mot>"`
  pour une option, dont le sens dépend du programme (`"apt-get -y"`). Une
  sous-commande se déclare avec son programme (`"docker compose"`,
  `"docker compose up"`) ; ses options ensuite avec tout le chemin
  (`"docker compose up -d"`).
* `LIGNES` : l'explication d'une ligne de fichier écrit sur le serveur (un
  `compose.yaml`, un `jail.local`…), sous forme `(regex, texte)`. La regex est
  cherchée dans la ligne sans ses blancs de tête ; plusieurs règles peuvent
  s'additionner sur une même ligne.

Les textes sont du markdown court, une à deux phrases : ce que fait le mot, et
si besoin pourquoi on l'emploie ici. Un mot propre à UNE commande va plutôt
dans `Commande.decortique` ; une ligne propre à UN fichier dans
`Commande.annotations`.
"""
from __future__ import annotations

from core.reseaux import FAMILLES

MOTS: dict[str, str] = {
    # ── Enchaîner des commandes ──────────────────────────────────────────
    "&&": "Enchaîne : la commande suivante ne s'exécute **que si** celle-ci a réussi.",
    "||": "Sinon : la commande suivante ne s'exécute **que si** celle-ci a échoué.",
    "|": "Le *tube* : la sortie de la commande de gauche devient l'entrée de celle de droite.",
    ";": "Sépare deux commandes : la seconde s'exécute quoi qu'il arrive à la première.",
    ">": "Écrit la sortie de la commande dans le fichier qui suit, en remplaçant son contenu.",
    "2>/dev/null": "Jette les messages d'erreur, pour ne garder que le résultat utile.",
    ">/dev/null": "Jette la sortie normale : seul compte le code de réussite ou d'échec.",
    # ── Droits ───────────────────────────────────────────────────────────
    "sudo": (
        "Exécute la commande avec les droits d'administrateur. L'application "
        "fournit votre mot de passe en toute discrétion, jamais dans la commande."
    ),
    "sh": "Le *shell* : le programme qui lit et exécute des commandes.",
    "sh -c": "Exécute le texte qui suit comme un petit script.",
    "cd": "Se place dans un dossier : les commandes suivantes y travaillent.",
    # ── Paquets (APT) ────────────────────────────────────────────────────
    "apt-get": "Le gestionnaire de logiciels (paquets) d'Ubuntu.",
    "apt-get update": "Télécharge la liste à jour des logiciels disponibles. Rien n'est encore installé.",
    "apt-get upgrade": "Installe les nouvelles versions des logiciels déjà présents.",
    "apt-get install": "Installe les logiciels nommés ensuite, et ce dont ils ont besoin.",
    "apt-get -y": "Répond « oui » d'avance à la question « Voulez-vous continuer ? ».",
    "DEBIAN_FRONTEND=noninteractive": (
        "Interdit toute question pendant l'installation : personne n'est là pour y "
        "répondre, l'exécution resterait bloquée."
    ),
    "update-initramfs": "Reconstruit l'image de démarrage chargée avant le système.",
    "update-initramfs -u": "Met à jour l'image du noyau actuellement utilisé.",
    # ── Services (systemd) ───────────────────────────────────────────────
    "systemctl": "Pilote les services du système (systemd) : démarrer, arrêter, activer…",
    "systemctl enable": "Fait démarrer le service à chaque allumage du serveur.",
    "systemctl enable --now": "… et le démarre aussi tout de suite.",
    "systemctl reload": "Demande au service de relire sa configuration, sans couper ce qui est en cours.",
    "systemctl restart": "Arrête puis relance le service, pour qu'il applique sa nouvelle configuration.",
    "systemctl mask": "« Débranche » ce qui suit : impossible à démarrer, même sur demande d'un programme.",
    "sshd": "Le programme serveur de SSH (le *d* final : un démon, qui tourne en arrière-plan).",
    "sshd -t": "*Test* : vérifie la configuration sans rien appliquer.",
    "timedatectl": "Règle l'heure et le fuseau horaire du système.",
    "timedatectl set-timezone": "Change le fuseau horaire.",
    # ── Pare-feu ─────────────────────────────────────────────────────────
    "ufw": "Le pare-feu d'Ubuntu (*Uncomplicated Firewall*).",
    "ufw allow": "Ajoute une règle qui autorise les connexions entrantes décrites ensuite.",
    "ufw enable": "Active le pare-feu, et le réactive à chaque démarrage.",
    "ufw --force": "Répond « oui » d'avance à l'avertissement « cela peut couper SSH ».",
    "ufw allow comment": "Une note libre, affichée avec la règle pour se souvenir de son rôle.",
    "OpenSSH": "Le nom de la règle toute prête d'Ubuntu pour SSH (port 22).",
    # ── Fichiers et dossiers ─────────────────────────────────────────────
    "mkdir": "Crée un dossier.",
    "mkdir -p": "Crée aussi les dossiers parents manquants, et ne se plaint pas si le dossier existe.",
    "install": "Ici, crée un dossier en réglant ses droits d'un coup.",
    "install -m": "Fixe les droits du dossier créé (le nombre qui suit).",
    "install -d": "Crée un dossier (*directory*), pas un fichier.",
    "0755": "Droits : tout le monde peut lire et traverser, seul le propriétaire peut écrire.",
    "chmod": "Change les droits d'accès d'un fichier.",
    "a+r": "Ajoute (`+`) le droit de lecture (`r`) pour tous (`a`).",
    "chown": "Change le propriétaire d'un fichier ou d'un dossier.",
    "chown -R": "Aussi pour tout ce que le dossier contient (*récursif*).",
    "chgrp": "Change le groupe propriétaire d'un fichier : ici `docker`, pour que le "
             "groupe Docker puisse le lire sans le rendre lisible par tous.",
    "umask": "Règle les droits des fichiers créés ensuite ; `077` : lisibles par votre "
             "seul compte.",
    "1000:1000": "Utilisateur 1000, groupe 1000 : le compte sous lequel tourne le conteneur.",
    "1001:1001": "Utilisateur 1001, groupe 1001 : le compte sous lequel tourne le serveur SFTP.",
    "usermod": "Modifie un compte utilisateur.",
    "usermod -aG": "Ajoute (`-a`) le compte au groupe (`-G`) qui suit, sans le retirer des autres.",
    '"$USER"': "Votre nom d'utilisateur sur le serveur.",
    # ── Réseau et téléchargement ─────────────────────────────────────────
    "curl": "Télécharge une adresse web.",
    "curl -fsSL": (
        "`-f` échoue sur une erreur du site, `-s` sans barre de progression, `-S` "
        "en montrant quand même les erreurs, `-L` en suivant les redirections."
    ),
    "curl -s": "Sans barre de progression : n'affiche que la réponse.",
    "curl -o": "Enregistre le téléchargement dans le fichier qui suit.",
    "modprobe": "Charge un module du noyau Linux (un pilote, ici celui de WireGuard).",
    # ── Docker ───────────────────────────────────────────────────────────
    "docker": "Le programme qui pilote les conteneurs.",
    "docker --version": "Affiche la version installée : la preuve que Docker est là.",
    "docker compose": "Lit un fichier `compose.yaml` et gère tous les conteneurs qu'il décrit.",
    "docker compose -f": "Le fichier `compose.yaml` à utiliser (chemin qui suit).",
    "docker compose up": "Crée et démarre les conteneurs (télécharge les images si besoin).",
    "docker compose up -d": "En arrière-plan (*detached*) : la commande rend la main aussitôt.",
    "docker compose up --force-recreate": (
        "Recrée le conteneur même si son réglage n'a pas changé : il repart de "
        "zéro et relit ses fichiers."
    ),
    "docker ps": "Liste les conteneurs.",
    "docker ps --format": "Choisit les colonnes affichées pour chaque conteneur (gabarit qui suit).",
    "docker compose stop": "Arrête les conteneurs, sans rien supprimer.",
    "docker network": "Gère les réseaux Docker.",
    "docker exec": "Lance une commande **à l'intérieur** d'un conteneur qui tourne déjà.",
    "docker exec -i": "Transmet l'entrée standard à la commande du conteneur.",
    "docker exec --env-file": (
        "Donne à la commande du conteneur les variables du fichier qui suit : un mot "
        "de passe n'apparaît ainsi ni dans la commande, ni au journal."
    ),
    "docker run": "Crée et lance un conteneur.",
    "docker run --rm": "Le conteneur est supprimé dès qu'il a fini : un outil d'un seul usage.",
    "docker run --network": "Le réseau du conteneur : `host` lui fait partager celui du serveur.",
    "docker run -e": "Donne une variable d'environnement au conteneur.",
    "docker run -v": "Prête un dossier du serveur au conteneur (`serveur:conteneur`).",
    "docker restart": "Arrête puis relance un conteneur.",
    # ── PostgreSQL ───────────────────────────────────────────────────────
    "psql": "Le client en ligne de commande de PostgreSQL.",
    "psql -U": "Le rôle (l'utilisateur PostgreSQL) sous lequel se connecter.",
    "psql -d": "La base à laquelle se connecter.",
    "psql -c": "La requête SQL à exécuter (entre guillemets).",
    "psql -tAc": "Exécute la requête et n'affiche que la valeur brute, sans titres ni cadre.",
    "psql -v": "Règle une option de psql pour cette exécution.",
    "ON_ERROR_STOP=1": "S'arrête à la première erreur SQL au lieu de continuer.",
    "pg_isready": "Demande à PostgreSQL s'il accepte les connexions.",
    "pg_basebackup": "Copie l'intégralité d'un serveur PostgreSQL, pour en faire un réplica.",
    "pg_basebackup -h": "L'adresse du serveur à copier (ici, l'entrée du tunnel).",
    "pg_basebackup -p": "Son port.",
    "pg_basebackup -U": "Le rôle de réplication utilisé pour la copie.",
    "pg_basebackup -D": "Le dossier où écrire la copie.",
    "pg_basebackup -Fp": "Copie « à plat » : les fichiers tels quels, prêts à démarrer.",
    "pg_basebackup -Xs": "Récupère aussi les journaux (WAL) écrits pendant la copie.",
    "pg_basebackup -P": "Affiche la progression.",
    "pg_basebackup -R": "Prépare le démarrage en réplica (standby) qui suit le primaire.",
    # ── Comptes et SSH ───────────────────────────────────────────────────
    "useradd": "Crée un compte système.",
    "useradd --create-home": "Lui crée un dossier personnel.",
    "useradd --shell": "Le programme lancé à la connexion : `nologin` refuse toute session.",
    "useradd --comment": "Une description du compte.",
    "passwd": "Gère le mot de passe d'un compte.",
    "passwd --lock": "Verrouille le mot de passe : impossible d'entrer avec.",
    "install -o": "Le propriétaire du dossier créé.",
    "install -g": "Son groupe.",
    "id": "Affiche les informations d'un compte ; échoue s'il n'existe pas.",
    "id -u": "Le numéro du compte : sert ici à tester qu'il existe.",
    "ssh-keygen": "Crée une paire de clés SSH.",
    "ssh-keygen -t": "Le type de clé (`ed25519`, le format recommandé).",
    "ssh-keygen -N": "La phrase de passe de la clé (vide : un service doit pouvoir s'en servir seul).",
    "ssh-keygen -C": "Un commentaire, pour reconnaître la clé.",
    "ssh-keygen -f": "Le fichier où ranger la clé.",
    "ssh": "Ouvre une connexion SSH.",
    "ssh -o": "Une option de connexion, écrite `Nom=valeur`.",
    "ssh -i": "La clé privée à présenter.",
    "ssh -p": "Le port SSH du serveur.",
    "ssh -W": "Ouvre une seule redirection vers l'adresse qui suit, sans session.",
    "ssh -N": "Aucune commande : seulement le tunnel.",
    "ssh -L": "Le tunnel : `port local` → `adresse et port` vus depuis le serveur.",
    "BatchMode=yes": "Ne pose jamais de question : un refus de clé est dit tel quel.",
    "ConnectTimeout=10": "Abandonne après 10 secondes sans réponse.",
    "StrictHostKeyChecking=accept-new": (
        "Mémorise l'empreinte du serveur au premier contact, puis refuse toute "
        "empreinte différente."
    ),
    "systemctl daemon-reload": "Fait relire à systemd ses fichiers de service.",
    "getent": "Lit une entrée des annuaires du système (comptes, groupes…).",
    "getent passwd": "Cherche un compte.",
    "test": "Vérifie une condition ; réussit ou échoue sans rien afficher.",
    "test -f": "Le fichier existe-t-il ?",
    "test -d": "Le dossier existe-t-il ?",
    "grep": "Cherche un texte.",
    "grep -q": "Sans rien afficher : seul compte « trouvé » ou « pas trouvé ».",
    "echo": "Affiche le texte qui suit.",
    ">>": "Ajoute la sortie à la fin du fichier qui suit, sans effacer ce qu'il contient.",
    # ── Arguments qui ne s'expliquent qu'avec leur commande ──────────────
    "usermod docker": "Le groupe `docker` : ses membres pilotent Docker sans `sudo`.",
    "modprobe wireguard": "Le module WireGuard, qui fait fonctionner le VPN.",
    "curl https://api.ipify.org": "Un site qui répond simplement l'adresse IP publique de qui l'interroge.",
    "timedatectl set-timezone Europe/Paris": "Le fuseau de la France (heure d'été comprise).",
    "timedatectl set-timezone __FUSEAU__": "Le fuseau horaire de ce PC (heure d'été comprise).",
    # Services nommés après `systemctl` (clé « service <nom> »).
    "service ssh": "Le service SSH, celui par lequel l'application se connecte.",
    "service docker": "Le service Docker, qui fait tourner tous les conteneurs.",
    "service fail2ban": "Le service fail2ban.",
    "service systemd-journald": "Le service qui tient le journal du système.",
    "service sleep.target": "La mise en veille, toutes formes confondues.",
    "service suspend.target": "La veille en mémoire.",
    "service hibernate.target": "La veille sur disque (hibernation).",
    "service hybrid-sleep.target": "La veille en mémoire et sur disque à la fois.",
    # Logiciels installés par `apt-get install` (clé « paquet <nom> »).
    "paquet ca-certificates": "Les certificats qui permettent de vérifier les sites en HTTPS.",
    "paquet curl": "L'outil de téléchargement en ligne de commande.",
    "paquet docker-ce": "Le moteur Docker lui-même (édition communautaire).",
    "paquet docker-ce-cli": "La commande `docker`, pour piloter le moteur.",
    "paquet containerd.io": "Le composant qui exécute réellement les conteneurs, sous Docker.",
    "paquet docker-buildx-plugin": "Le module qui fabrique des images.",
    "paquet docker-compose-plugin": "Le module `docker compose`, qui lit les fichiers `compose.yaml`.",
    "paquet fail2ban": "Le vigile qui bloque les adresses qui s'acharnent.",
    "paquet python3-systemd": "Ce qu'il faut à fail2ban pour lire le journal du système.",
    "paquet unattended-upgrades": "Le service qui installe seul les correctifs de sécurité.",
    "paquet dropbear-initramfs": "Le mini-serveur SSH qui tourne avant le démarrage du système.",
}

# Les familles de réseaux sont décrites une seule fois, dans `core/reseaux.py`.
_FAMILLES = "|".join(nom for nom, _ in FAMILLES)
_DESCRIPTION_FAMILLE = {nom: contenu for nom, contenu in FAMILLES}

LIGNES: list[tuple[str, str]] = [
    # ── compose.yaml ─────────────────────────────────────────────────────
    (r"^services:$", "La liste des conteneurs de cette stack, un bloc par conteneur."),
    (r"^image:", "L'image à télécharger, et sa version après les deux-points."),
    (
        r"^container_name:",
        "Le nom du conteneur : celui du Tableau de bord, et celui par lequel les "
        "autres conteneurs de son réseau le joignent.",
    ),
    (
        r"^restart: unless-stopped",
        "Redémarre tout seul après une panne ou un redémarrage du serveur, sauf "
        "si vous l'avez arrêté vous-même.",
    ),
    (r"^ports:$", "Les ports du serveur reliés à ceux du conteneur (`serveur:conteneur`)."),
    (
        r"^- \"?127\.0\.0\.1:",
        "N'ouvre ce port **que sur le serveur lui-même** : ni le réseau local ni "
        "Internet ne le voient. L'application vous l'ouvre par SSH.",
    ),
    (
        r"^- \"?\d+:\d+",
        "Ouvre ce port sur **toutes** les adresses du serveur. Docker passe "
        "au-dessus du pare-feu : c'est la box qui décide s'il arrive jusqu'à Internet.",
    ),
    (
        r"^- \"?(?!127\.)\d+\.\d+\.\d+\.\d+:",
        "N'ouvre ce port que sur cette adresse du serveur, celle du réseau local : "
        "les appareils de la maison l'atteignent, pas le reste d'Internet.",
    ),
    (r"/udp\"?$", "En UDP, pas en TCP."),
    (
        r"^volumes:$",
        "Les dossiers partagés entre le serveur et le conteneur "
        "(`serveur:conteneur`) : ce qui y est écrit survit au conteneur.",
    ),
    (r"^- \./", "Un dossier rangé à côté de ce `compose.yaml`, dans le dossier de la stack."),
    (
        r"/var/run/docker\.sock",
        "Le *socket Docker* : il donne à ce conteneur la main sur Docker, donc sur "
        "tout le serveur.",
    ),
    (r":ro\"?$", "`:ro` : en lecture seule, le conteneur ne peut rien y modifier."),
    (r"^- /etc/localtime", "Donne au conteneur l'heure du serveur (sinon il vit à l'heure UTC)."),
    (r"^networks:$", "Les réseaux Docker que rejoint ce conteneur, ou que la stack utilise."),
    (
        r"^external: true",
        "Ce réseau existe en dehors de la stack (créé par le parcours Docker) : "
        "Docker ne le crée ni ne le supprime avec elle.",
    ),
    (r"^environment:$", "Les réglages passés au programme du conteneur, sous la forme `NOM=valeur`."),
    (r"\$\{\w+\}", "`${…}` : valeur lue dans le fichier `.env`, à côté du `compose.yaml`."),
    # Stacks à plusieurs conteneurs (application + base de données).
    (r"^db:$", "La base de données de l'application, dans la même stack."),
    (r"^redis:$", "Un cache en mémoire, qui accélère l'application."),
    (r"^- (db|redis)$", "Un autre service de la même stack."),
    (
        r"(?i)host[:=] ?(db|redis)$",
        "L'application joint ce service par son nom, sur le réseau privé de la stack.",
    ),
    (
        r"(?i)(POSTGRES_(DB|USER)|MYSQL_(DATABASE|USER)|DB_(NAME|USER)|db__(user|database))",
        "Le nom de la base, ou de son utilisateur, propre à cette application.",
    ),
    (
        r"^healthcheck:$",
        "Comment Docker vérifie que ce conteneur va bien (une base qui répond, "
        "une page web qui s'affiche…).",
    ),
    (r"^test: \[", "La commande de cette vérification de santé."),
    (r"^(interval|timeout|retries|start_period):", "Le rythme de la vérification de santé."),
    (
        r"^condition: service_healthy",
        "Attend que ce service soit en bonne santé avant de démarrer celui-ci.",
    ),
    (r"^- default$|^default:$", "Le réseau privé de la stack : seuls ses conteneurs le voient."),
    (r"^name: \S+_network$", "Le nom donné à ce réseau privé."),
    (r"^env_file:$", "Lit des réglages dans un fichier à part, souvent celui des secrets."),
    (r"^- \.env$", "Le fichier `.env` de la stack, rangé à côté du `compose.yaml`."),
    (r"^-? ?TZ=", "Le fuseau horaire du conteneur."),
    (r'^user: "?\d+:\d+', "Le compte (`utilisateur:groupe`) sous lequel tourne le programme."),
    (r"^entrypoint:", "Le programme lancé au démarrage, à la place de celui prévu par l'image."),
    (r"^extra_hosts:$", "Des noms ajoutés à l'annuaire du conteneur."),
    (r"host-gateway", "`host-gateway` : le serveur lui-même, vu depuis le conteneur."),
    (
        r"^- /(?!var/run|etc/localtime|lib/modules)[^:]*:/",
        "Un dossier du serveur prêté au conteneur (`serveur:conteneur`) : c'est là "
        "que vivent ses données.",
    ),
    (
        r"^-? ?\w*(PASSWORD|SECRET|TOKEN)\w*=(?!\$\{)\S",
        "Un mot de passe ou un secret généré par l'application, propre à ce "
        "serveur : personne d'autre ne le connaît.",
    ),
    (r"^command:", "Le programme lancé au démarrage, à la place de celui prévu par l'image."),
    (r"^pid: host", "Laisse le conteneur voir les programmes du serveur, pour les surveiller."),
    (r"^cap_add:", "Accorde au conteneur des droits supplémentaires sur le noyau Linux."),
    (r"NET_ADMIN", "`NET_ADMIN` : le droit de régler le réseau du serveur."),
    (r"SYS_MODULE", "`SYS_MODULE` : le droit de charger des modules du noyau."),
    (r"^sysctls:", "Des réglages du noyau propres à ce conteneur."),
    (r"ip_forward=1|forwarding=1", "Autorise le passage du trafic d'un réseau à l'autre (routage)."),
    (r"^depends_on:", "Démarre ce conteneur après ceux qui sont cités en dessous."),
] + [
    (
        rf"^-? ?{nom}:?$",
        f"La famille de réseau « {nom} » ({_DESCRIPTION_FAMILLE[nom]}).",
    )
    for nom in _DESCRIPTION_FAMILLE
] + [
    # ── fail2ban (jail.local) ────────────────────────────────────────────
    (r"^\[sshd\]$", "Le bloc qui règle la surveillance de SSH."),
    (r"^enabled = true$", "Allume cette surveillance."),
    (r"^backend = systemd$", "Lit les tentatives de connexion dans le journal du système."),
    # ── mises à jour automatiques (20auto-upgrades) ──────────────────────
    (
        r"^APT::Periodic::Update-Package-Lists \"1\";",
        "Rafraîchit la liste des logiciels disponibles tous les jours (« 1 » = chaque jour).",
    ),
    (
        r"^APT::Periodic::Unattended-Upgrade \"1\";",
        "Installe chaque jour les correctifs de sécurité trouvés.",
    ),
    # ── journald ─────────────────────────────────────────────────────────
    (r"^\[Journal\]$", "Le bloc des réglages du journal du système."),
    (r"^SystemMaxUse=", "La place maximale que le journal peut prendre sur le disque."),
    # ── dropbear ─────────────────────────────────────────────────────────
    (r"^DROPBEAR_OPTIONS=.*-p \d+", "`-p` : le port sur lequel le mini-serveur SSH de démarrage écoute."),
    # ── modules du noyau ─────────────────────────────────────────────────
    (r"^wireguard$", "Le module du noyau à charger à chaque démarrage."),
]
