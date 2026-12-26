"""Étapes WireGuard intégrées au parcours visible `acces_services` (brique 27).

Ce parcours ne se contente pas d'installer un VPN : il apprend à **choisir le bon
mode d'accès pour chaque service** (public via un reverse proxy, privé via un VPN,
ou les deux). WireGuard, ici, sert à *ne pas* ouvrir de port plutôt qu'à en ouvrir
un de plus.

Ce module n'est plus enregistré comme parcours autonome. Il garde la recette
WireGuard isolée et testable pendant que `acces_services` compose l'expérience
utilisateur unique.
Voir `parcours/demo.py` pour l'anatomie du format et `parcours/GUIDE.md` pour les
règles de rédaction.

────────────────────────────────────────────────────────────────────────────────
DÉCISIONS PÉDAGOGIQUES ET TECHNIQUES
────────────────────────────────────────────────────────────────────────────────
• **Le message d'abord, l'outil ensuite.** Les deux premières étapes cassent l'idée
  reçue « il faut UNE bonne façon d'exposer son serveur » avant toute installation.
• **À quoi sert ce VPN (revu le 12/10/2026).** Les interfaces d'administration
  installées par l'appli n'écoutent que sur `127.0.0.1` et s'ouvrent par le tunnel
  SSH de l'appli : le VPN ne les rend PAS joignables. Sa valeur pour le débutant :
  piloter le serveur avec l'appli hors de chez soi sans ouvrir SSH sur Internet
  (le tunnel SSH passe alors dans le VPN), et rejoindre ce qui reste sur le réseau
  local (box, applis du catalogue publiées sur le LAN).
• **wg-easy sans secret dans un fichier.** On épingle wg-easy **v15+**, dont la
  configuration initiale (mot de passe d'admin *et* point de contact public) se fait
  dans le **navigateur**. Aucun mot de passe ni hash ne transite par l'appli ni ne
  s'écrit sur le disque — c'est la règle du projet.
• **Admin confinée au serveur (`127.0.0.1:51821`).** Même règle que Dockge : une
  interface qui crée des accès permanents au réseau ne s'expose pas. Ce n'est pas
  `ufw` qui le garantit (Docker publie au-dessus), c'est l'adresse d'écoute du
  compose. Seul `51820/udp`, le tunnel, est publié sur toutes les adresses.
• **HTTP en clair assumé (`INSECURE=true`).** wg-easy v15 **refuse le HTTP simple**
  par défaut (HTTPS auto-signé sinon). L'admin n'étant joignable que par le tunnel
  SSH de l'appli, qui chiffre déjà, le HTTP en clair n'expose rien et évite au
  débutant l'avertissement de certificat.
• **Détection CGNAT honnête.** Depuis le serveur (derrière la box) on ne voit pas
  l'IP WAN de la box : on ne peut donc pas *prétendre* auto-détecter un CGNAT. On
  récupère l'IP publique et on explique comment la comparer soi-même — pas de faux
  test qui passerait au vert à tort.
• **DDNS recommandé, IP en repli.** Le point de contact d'un VPN doit rester joignable
  malgré le changement d'IP résidentielle : on pousse le DNS dynamique (entrée `ddns`
  du catalogue), l'IP publique n'étant qu'un repli assumé.
• **On ne referme JAMAIS SSH.** L'étape « refermer_ports » est devenue un contrôle
  de la box (plus rien à refermer côté serveur, les admins étant confinées) ; elle
  rappelle qu'une redirection SSH existante est le cordon de survie si le VPN
  tombe. Aucune commande ne s'exécute (geste manuel réfléchi).
• **Image épinglée** (jamais `:latest` nu) ; tag `:15` à confirmer sur le vrai
  serveur au moment de la réalisation (convention des briques 14/26).
• **`SYS_MODULE` + `/lib/modules` montés — testé sans, ça ne suffit pas.** L'idée
  de départ était d'éviter ces deux droits (équivalents à un accès root complet
  à la machine) en chargeant le module `wireguard` sur l'HÔTE (étape
  *Prérequis*, `modprobe` + `/etc/modules-load.d/`) et de laisser le conteneur
  sur `NET_ADMIN` seul. Testé ainsi : `wg-quick up wg0` échouait au démarrage,
  iptables ne trouvant pas la table nat (« can't initialize iptables table
  'nat': Table does not exist (do you need to insmod?) »). Le conteneur a
  besoin de charger des modules du noyau lui-même — `NET_ADMIN` ne suffit pas.
  Le `modprobe` côté hôte reste fait (il ne coûte rien et ne peut pas nuire),
  mais le compose assume désormais `SYS_MODULE` + `/lib/modules`.
• **Compte admin créé AVANT d'ouvrir le pare-feu et la box.** Entre le
  déploiement et la création du compte, l'interface `51821` appartient au premier
  qui l'ouvre — et wg-easy y crée des pairs VPN, donc des accès permanents au
  réseau. Une étape manuelle bloquante (« Créer le compte administrateur »)
  s'intercale donc entre *Déployer* et *Ouvrir le pare-feu / la box*.
"""
from __future__ import annotations

from core.parcours import bloc_ouvrir_par_l_appli, Commande, Etape, Parcours, commande_ecrire_fichier_sudo, stack_en_marche

# ── Compose wg-easy (affiché intégralement à l'utilisateur avant écriture) ────
# Pas de mot de passe ni de WG_HOST en variable : la v15+ demande les deux dans
# son assistant web, au premier accès depuis le réseau local (voir l'étape
# « Créer le compte administrateur »).
# INSECURE=true : la v15 refuse le HTTP simple par défaut ; l'admin (51821) n'écoutant
# que sur 127.0.0.1 (ouverte par le tunnel SSH de l'appli, qui chiffre déjà), on
# assume le HTTP en clair plutôt qu'un HTTPS auto-signé (voir étape 4).
# SYS_MODULE + /lib/modules montés : testé sans (le module `wireguard` était
# pourtant chargé côté HÔTE, étape Prérequis) et `wg-quick up wg0` échouait au
# démarrage — iptables ne trouvait pas la table nat (« can't initialize
# iptables table 'nat': Table does not exist (do you need to insmod?) »). Le
# conteneur a besoin d'accéder aux modules du noyau lui-même, NET_ADMIN seul
# ne suffit pas. Les sysctls IPv6 alignent le compose sur l'officiel v15.
_COMPOSE_WG = """\
services:
  wg-easy:
    image: ghcr.io/wg-easy/wg-easy:15
    container_name: wg-easy
    restart: unless-stopped

    ports:
      - "51820:51820/udp"
      - "127.0.0.1:51821:51821/tcp"

    volumes:
      - ./config:/etc/wireguard
      - /lib/modules:/lib/modules:ro

    cap_add:
      - NET_ADMIN
      - SYS_MODULE

    sysctls:
      - net.ipv4.ip_forward=1
      - net.ipv4.conf.all.src_valid_mark=1
      - net.ipv6.conf.all.disable_ipv6=0
      - net.ipv6.conf.all.forwarding=1
      - net.ipv6.conf.default.forwarding=1

    environment:
      - INSECURE=true
"""


def _ecrire(
    chemin: str,
    contenu: str,
    *,
    legende: str = "",
    ecraser: bool = True,
    annotations: tuple[tuple[str, str], ...] = (),
) -> Commande:
    """Heredoc exécuté sous `sudo sh -c`, compatible avec `sudo -S`.

    `annotations` : lignes propres à ce fichier, expliquées au survol."""
    return commande_ecrire_fichier_sudo(
        chemin, contenu, legende=legende, ecraser=ecraser, annotations=annotations,
    )


def _verif_http(port: int) -> str:
    """Vérification HTTP avec nouvelle tentative (15 x 1 s) — voir docker_apps.py.

    Un `curl` unique lancé juste après `docker compose up -d` échoue parfois
    (« Connection reset », « Failed to connect ») : le conteneur vient de
    démarrer et n'écoute pas encore. La boucle tourne côté serveur (dans la
    commande SSH), donc aucun `time.sleep` côté interface.
    """
    return (
        f"for i in $(seq 1 15); do "
        f"curl -fsS -o /dev/null http://localhost:{port} && exit 0; "
        f"sleep 1; done; exit 1"
    )


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="_wireguard_interne",
        titre="Accès privé avec WireGuard — voie modulaire",
        categorie="installation",
        description=(
            "### Le volet privé de la voie modulaire\n\n"
            "Le parcours [Ouvrir ses services](fiche:acces_services) porte désormais "
            "le choix général entre services privés, publics et publics protégés, "
            "ainsi qu'entre la voie NPM modulaire et la voie Pangolin intégrée.\n\n"
            "Ce parcours installe uniquement le volet privé de la voie modulaire : un "
            "**VPN d'accès distant** ([WireGuard](lexique:wireguard) via *wg-easy*) "
            "pour joindre vos services privés **sans ouvrir de port** pour eux. "
            "Le VPN n'est pas une autre façon d'ouvrir un port : c'est une façon "
            "de **ne pas** l'ouvrir."
        ),
        etapes=(
            # ══ 1. Choisir l'exposition (manuelle) ═════════════════════════════
            Etape(
                etape_id="choisir_exposition",
                titre="Confirmer que le service doit rester privé",
                sous_titre="Rappel du choix fait dans Ouvrir ses services",
                section="Comprendre avant d'installer",
                type="manuelle",
                essentiel=(
                    "Il n'existe pas une bonne manière d'exposer un serveur. Un "
                    "service destiné au public se publie ; un outil d'administration "
                    "reste privé. La plupart des installations combinent les deux."
                ),
                explication=(
                    "**Ce choix se fait dans le parcours "
                    "[Ouvrir ses services](fiche:acces_services).** Avant de déployer "
                    "WireGuard, vérifiez simplement que vous suivez bien la voie "
                    "modulaire : avec Pangolin, les tunnels intégrés remplissent déjà "
                    "ce rôle et il ne faut pas empiler un second VPN.\n\n"
                    "Le principe reste le même : "
                    "**tous les services n'ont pas vocation à être accessibles de la "
                    "même manière.** On dispose de trois modes :\n\n"
                    "1. **Public** — le service est joignable depuis Internet, "
                    "typiquement derrière un [reverse proxy](lexique:reverse-proxy) "
                    "comme Nginx Proxy Manager (NPM) ou Pangolin, qui gère les noms de domaine et "
                    "le HTTPS. C'est le bon choix pour un Nextcloud, un blog, un site "
                    "que d'autres doivent atteindre.\n"
                    "2. **Privé (VPN)** — le service n'est **pas** exposé ; on rejoint "
                    "d'abord son réseau par un VPN, puis on l'utilise comme si on était "
                    "à la maison. C'est le bon choix pour l'accès [SSH](lexique:ssh) "
                    "de l'application, une base de données, un partage de fichiers… "
                    "(Les interfaces d'administration, elles, n'écoutent que sur le "
                    "serveur : l'application les ouvre par SSH, VPN ou pas.)\n"
                    "3. **Mixte** — la plupart des serveurs font **les deux à la "
                    "fois** : le reverse proxy publie ce qui doit l'être et un tunnel "
                    "protège le reste. Dans la voie modulaire, ce tunnel est le "
                    "WireGuard installé ici.\n\n"
                    "```text\n"
                    "                Internet\n"
                    "                    |\n"
                    "          Nginx Proxy Manager        <-- ce qui est PUBLIC\n"
                    "        cloud.mondomaine.fr / site.mondomaine.fr\n"
                    "  ------------------------------------------------------\n"
                    "            VPN WireGuard             <-- ce qui est PRIVÉ\n"
                    "     SSH de l'appli / base de données / box\n"
                    "```\n\n"
                    "La question n'est donc pas « faut-il un VPN ? » mais « **ce "
                    "service-ci, qui doit pouvoir l'atteindre ?** »."
                ),
                aller_plus_loin=(
                    "Le [pare-feu](lexique:pare-feu) du serveur et la "
                    "[redirection de port](lexique:redirection-de-port) de la box "
                    "sont deux verrous distincts : un service n'est réellement "
                    "exposé sur Internet que si **les deux** le laissent passer. "
                    "Ouvrir un port dans `ufw` ne suffit pas à publier ; c'est la "
                    "box qui décide ce qui entre depuis l'extérieur."
                ),
                bilan=(
                    "Vous savez distinguer public, privé et mixte. La suite installe "
                    "le volet « privé » : un VPN d'accès distant."
                ),
            ),
            # ══ 2. Comprendre le VPN (manuelle) ════════════════════════════════
            Etape(
                etape_id="comprendre_vpn",
                titre="VPN d'accès distant ≠ VPN commercial",
                sous_titre="Ce que WireGuard fait, et ne fait pas",
                type="manuelle",
                essentiel=(
                    "On distingue deux sortes de VPN avant d'installer le nôtre. Celui-ci "
                    "est un VPN d'**accès distant** : il vous ramène sur **votre** "
                    "réseau. Ce n'est pas un NordVPN : il ne change pas votre adresse "
                    "IP publique et n'apporte aucun anonymat."
                ),
                explication=(
                    "**Pourquoi cette étape ?**\n\n"
                    "Beaucoup installent WireGuard en croyant obtenir l'équivalent "
                    "d'un NordVPN ou d'un Proton VPN. Ce sont deux choses "
                    "**différentes** :\n\n"
                    "| | **VPN d'accès distant** (ce parcours) | **VPN commercial** |\n"
                    "|---|---|---|\n"
                    "| But | rejoindre **son propre réseau** | faire sortir son "
                    "trafic par un fournisseur |\n"
                    "| Serveur | **le vôtre** | celui du fournisseur |\n"
                    "| IP publique | **inchangée** | remplacée |\n"
                    "| Anonymat | **aucun** | limité, dépend du fournisseur |\n"
                    "| Sert à | atteindre ses services privés | confidentialité de "
                    "la navigation |\n\n"
                    "Autrement dit : ce [VPN](lexique:vpn) est un **tunnel vers "
                    "chez vous**. Une fois connecté depuis l'extérieur, votre "
                    "téléphone ou votre PC se comporte comme s'il était sur votre "
                    "réseau domestique.\n\n"
                    "**Ce que ça vous apporte concrètement :**\n\n"
                    "- **piloter le serveur avec cette application depuis n'importe "
                    "où**, sans ouvrir SSH sur Internet : en déplacement, activez le "
                    "VPN sur votre PC, et l'application se connecte comme à la "
                    "maison. Dockge, Uptime Kuma et les autres interfaces "
                    "d'administration s'ouvrent alors comme d'habitude, par "
                    "l'application ;\n"
                    "- **joindre ce qui reste sur votre réseau local** : la box, une "
                    "application du Catalogue publiée sur le réseau local, un partage "
                    "de fichiers.\n\n"
                    "**Ce qu'il ne fait pas :** il ne rend pas Dockge ou Uptime Kuma "
                    "visibles sur votre téléphone. Ces interfaces n'écoutent que sur "
                    "le serveur lui-même ; pour les consulter depuis un téléphone, il "
                    "faut les publier derrière NPM ou Pangolin, avec un contrôle "
                    "d'accès.\n\n"
                    "**La contrepartie à connaître :** ce VPN ne masque ni votre "
                    "adresse ni votre activité vis-à-vis des sites que vous visitez. "
                    "Si c'est de l'anonymat ou du contournement géographique que "
                    "vous cherchez, ce n'est pas le bon outil."
                ),
                bilan=(
                    "Vous ne confondrez plus les deux. On peut passer à "
                    "l'installation du VPN d'accès distant."
                ),
            ),
            # ══ 3. Prérequis (commandes) ═══════════════════════════════════════
            Etape(
                etape_id="prerequis",
                titre="Prérequis : Docker, IP publique, CGNAT, module WireGuard",
                section="Installer le VPN",
                essentiel=(
                    "On vérifie ce dont le VPN a besoin : Docker, votre adresse IP "
                    "publique, et le module WireGuard du noyau, que l'on charge pour "
                    "de bon. On apprend aussi à repérer un CGNAT, qui empêcherait "
                    "tout accès depuis l'extérieur."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Un VPN d'accès distant a besoin de trois choses : **Docker** (pour "
                    "faire tourner wg-easy), une **adresse IP publique joignable** "
                    "(pour que vos appareils sachent où se connecter) et le **module "
                    "WireGuard** du [noyau](lexique:noyau), chargé sur le serveur. Les "
                    "commandes vérifient les deux premiers, puis chargent le module et "
                    "le rendent permanent (le petit fichier "
                    "`/etc/modules-load.d/wireguard.conf`, affiché en clair).\n\n"
                    "### Le piège du [CGNAT](lexique:cgnat)\n\n"
                    "Certains opérateurs (souvent en 4G/5G, ou sur des offres fibre "
                    "d'entrée de gamme) partagent une même adresse publique entre "
                    "plusieurs abonnés. Dans ce cas, **aucune redirection de port ne "
                    "peut fonctionner** et le VPN restera injoignable de l'extérieur. "
                    "Le serveur ne peut pas le détecter seul : à vous de comparer. "
                    "Ouvrez l'interface de votre box et regardez l'**IP WAN** qu'elle "
                    "affiche :\n\n"
                    "- **identique** à l'adresse affichée par la commande → pas de "
                    "CGNAT, tout va bien ;\n"
                    "- **différente**, ou commençant par `100.64.` à `100.127.` → vous "
                    "êtes probablement derrière un CGNAT. Voyez l'étape "
                    "*Alternatives* (Tailscale) ou demandez une vraie adresse publique "
                    "à votre opérateur."
                ),
                aller_plus_loin=(
                    "### Charger le module ici, alors que le conteneur le peut aussi ?\n\n"
                    "Le conteneur de wg-easy garde le droit de charger des modules du "
                    "noyau : sans lui, il ne démarre pas (essai fait). Charger "
                    "`wireguard` ici, au démarrage du serveur, ne coûte rien et "
                    "garantit qu'il est là avant même que Docker ne lance le conteneur."
                ),
                aide_echec=(
                    "`docker --version` échoue ? Docker n'est pas installé : faites "
                    "d'abord le parcours « 2 - Débuter un serveur avec Docker ».\n\n"
                    "Aucune adresse renvoyée par `curl` ? Vérifiez l'accès Internet du "
                    "serveur (`ping 1.1.1.1`).\n\n"
                    "`modprobe wireguard` échoue avec « module introuvable » ? Le "
                    "noyau installé est minimal : "
                    "`sudo apt-get install -y linux-modules-extra-$(uname -r)` puis "
                    "relancez cette étape."
                ),
                bilan=(
                    "Docker est prêt, le module WireGuard est chargé (et le restera "
                    "au prochain redémarrage), et vous connaissez votre IP publique "
                    "— vous savez aussi vérifier si un CGNAT vous bloque."
                ),
                commandes=(
                    Commande(
                        "docker --version",
                        legende="Vérifie que Docker est installé.",
                    ),
                    Commande(
                        "curl -s https://api.ipify.org",
                        legende="Affiche l'IP publique vue depuis Internet.",
                    ),
                    Commande(
                        "sudo modprobe wireguard",
                        legende="Charge le module noyau WireGuard sur l'hôte.",
                    ),
                    _ecrire(
                        "/etc/modules-load.d/wireguard.conf",
                        "wireguard\n",
                        legende="Rend le chargement du module permanent (survit à un redémarrage).",
                    ),
                ),
                check="docker --version && lsmod | grep -q '^wireguard '",
                verification="docker --version && lsmod | grep -q '^wireguard '",
            ),
            # ══ 4. Déployer wg-easy (commandes) ════════════════════════════════
            Etape(
                etape_id="deployer",
                titre="Déployer wg-easy",
                essentiel=(
                    "On installe **wg-easy**, une interface web qui fait tourner le "
                    "VPN [WireGuard](lexique:wireguard) et fabrique pour vous la "
                    "configuration de chaque appareil. Comme les autres applications, "
                    "il s'installe avec un `compose.yaml`, affiché en clair."
                ),
                explication=(
                    "### Pourquoi wg-easy ?\n\n"
                    "WireGuard à la main demande de générer des clés et d'écrire des "
                    "fichiers pour chaque appareil. wg-easy le fait pour vous : vous "
                    "ajoutez un appareil dans son interface, il donne un fichier ou un "
                    "QR code à importer.\n\n"
                    "### Ce que montre son `compose.yaml`\n\n"
                    "Survolez ses lignes dans « Ce qui va se passer ». Trois points "
                    "comptent :\n\n"
                    "- **Deux ports, deux régimes.** `51820/udp`, le tunnel, est ouvert "
                    "à tout le réseau : c'est par lui que vos appareils se "
                    "connecteront. `51821`, l'interface d'administration, n'écoute "
                    "**que sur le serveur** ([adresse "
                    "d'écoute](lexique:adresse-ecoute)) : l'application vous l'ouvre.\n"
                    "- **Des droits élevés.** `NET_ADMIN` et `SYS_MODULE` permettent au "
                    "conteneur de régler le réseau et de charger des modules du noyau : "
                    "c'est presque un accès d'administrateur au serveur. Un VPN en a "
                    "besoin ; c'est aussi pourquoi son interface ne doit jamais "
                    "s'ouvrir au réseau.\n"
                    "- **Aucun mot de passe dans le fichier.** wg-easy demande son "
                    "mot de passe dans le navigateur, au premier accès (étape "
                    "suivante) : rien de secret ne passe par cette application.\n\n"
                    "Un VPN est une porte d'entrée : gardez wg-easy à jour (page "
                    "**Mises à jour**)."
                ),
                aller_plus_loin=(
                    "### Pourquoi `INSECURE=true` ?\n\n"
                    "Par défaut, wg-easy refuse d'afficher son interface sans HTTPS. Ici, "
                    "elle ne s'ouvre que par la connexion SSH de l'application, déjà "
                    "chiffrée : on accepte le HTTP simple plutôt qu'un certificat "
                    "fait maison et son avertissement.\n\n"
                    "### La version\n\n"
                    "L'image est fixée sur la version majeure `15` (jamais `latest`) : "
                    "la page **Mises à jour** signale ses correctifs."
                ),
                aide_echec=(
                    "Le conteneur ne démarre pas ? Lisez ses journaux (page **Logs**, "
                    "conteneur `wg-easy`). Cause fréquente : l'étape *Prérequis* n'a "
                    "pas été faite, et le module `wireguard` n'est pas chargé.\n\n"
                    "Message « can't initialize iptables table 'nat' » dans les "
                    "journaux ? Le compose doit garder `SYS_MODULE` et le montage de "
                    "`/lib/modules` : ne les retirez pas en copiant un compose "
                    "« minimal » trouvé ailleurs."
                ),
                bilan=(
                    "wg-easy tourne. Son interface d'administration n'écoute que sur "
                    "le serveur ; vous l'ouvrez depuis l'application pour la "
                    "sécuriser, juste après."
                ),
                check=stack_en_marche("wg-easy", "wg-easy"),
                commandes=(
                    Commande(
                        "sudo mkdir -p __STACKS_DIR__/wg-easy",
                        legende="Crée le dossier dédié à la stack wg-easy.",
                    ),
                    _ecrire(
                        "__STACKS_DIR__/wg-easy/compose.yaml",
                        _COMPOSE_WG,
                        legende="Écrit la recette de wg-easy, sauf si elle existe déjà.",
                        ecraser=False,
                        annotations=(
                            ('"51820:51820/udp"',
                             "Le tunnel VPN, ouvert à tout le réseau en UDP : c'est par "
                             "lui que vos appareils se connectent."),
                            ('"127.0.0.1:51821:51821/tcp"',
                             "L'interface d'administration : seulement sur le serveur, "
                             "l'application vous l'ouvre par SSH."),
                            ("- ./config:/etc/wireguard",
                             "La configuration et les clés du VPN, gardées dans le "
                             "dossier de la stack."),
                            ("- /lib/modules:/lib/modules:ro",
                             "Les modules du noyau du serveur, prêtés en lecture seule "
                             "pour que le conteneur charge ceux du VPN."),
                            ("src_valid_mark",
                             "Un réglage du routage nécessaire à WireGuard."),
                            ("disable_ipv6=0", "Garde l'IPv6 actif dans le conteneur."),
                            ("INSECURE=true",
                             "Accepte une interface en HTTP simple : elle ne s'ouvre que "
                             "par la connexion SSH de l'application, déjà chiffrée."),
                        ),
                    ),
                    Commande(
                        "sudo docker compose -f __STACKS_DIR__/wg-easy/compose.yaml up -d",
                        timeout=600,
                        legende="Télécharge l'image et démarre wg-easy.",
                    ),
                ),
                verification=_verif_http(51821),
            ),
            # ══ 4bis. Créer le compte admin AVANT d'ouvrir le pare-feu (manuelle) ═
            Etape(
                etape_id="securiser_admin",
                titre="Créer le compte administrateur de wg-easy",
                type="manuelle",
                requiert=("deployer",),
                essentiel=(
                    "On crée tout de suite le compte administrateur de wg-easy, "
                    "**avant** d'ouvrir le tunnel sur le pare-feu et la box. Tant "
                    "qu'il n'existe pas, le premier venu pourrait s'y ajouter un "
                    "appareil, donc un accès permanent à votre réseau."
                ),
                explication=(
                    "### Pourquoi avant d'ouvrir le pare-feu et la box ?\n\n"
                    "wg-easy démarre sans compte ([fenêtre du premier "
                    "compte](lexique:premier-compte)). Quiconque atteint son interface "
                    "peut y créer un appareil : un accès permanent à votre réseau, qui "
                    "aurait l'air parfaitement normal dans la liste. Son port n'écoute "
                    "que sur le serveur, ce qui ferme déjà la porte ; le compte est la "
                    "seconde serrure, à poser avant que le tunnel ne soit joignable.\n\n"
                    "### Ce qu'il faut faire\n\n"
                    "1. ouvrez wg-easy avec le lien ci-dessous ;\n"
                    "2. choisissez le **mot de passe d'administration**, dans le "
                    "navigateur : il ne passe jamais par cette application ;\n"
                    "3. indiquez l'**adresse publique** que vos appareils viseront. "
                    "**Préférez un nom [DDNS](lexique:ddns)** (par exemple "
                    "`vpn.mondomaine.fr`) : l'adresse IP d'une box change parfois, et "
                    "un appareil réglé sur l'ancienne ne se connecte plus. À défaut, "
                    "mettez votre adresse IP publique (étape *Prérequis*), en sachant "
                    "qu'il faudra la corriger quand elle changera. L'entrée *Client DNS "
                    "dynamique* du **Catalogue de logiciels** automatise le DDNS ;\n"
                    "4. cochez la case ci-dessous une fois le compte créé : "
                    "l'application ne peut pas le vérifier à votre place.\n\n"
                    + bloc_ouvrir_par_l_appli("wg-easy", 51821, "wg-easy")
                ),
                aide_echec=(
                    "Si la page n'affiche plus l'assistant de configuration "
                    "initiale, c'est qu'un compte existe déjà — vous, plus tôt, ou "
                    "quelqu'un d'autre. Si vous pouvez vous connecter, changez le "
                    "mot de passe immédiatement. Si vous ne le pouvez pas, "
                    "quelqu'un vous a précédé : supprimez la stack wg-easy depuis "
                    "Dockge (données comprises) et reprenez l'étape *Déployer "
                    "wg-easy* — de nouvelles clés seront générées, et tout appareil "
                    "déjà configuré avec les anciennes cessera de fonctionner."
                ),
                bilan=(
                    "Le compte administrateur de wg-easy existe. Vous pouvez "
                    "maintenant ouvrir le tunnel sur le pare-feu et la box en toute "
                    "confiance."
                ),
            ),
            # ══ 5. Pare-feu (commandes) ════════════════════════════════════════
            Etape(
                etape_id="pare_feu",
                titre="Ouvrir uniquement 51820/udp",
                essentiel=(
                    "On autorise le port du tunnel, `51820/udp`, dans le pare-feu du "
                    "serveur, et rien d'autre. Le geste documente surtout "
                    "l'intention : c'est la box, à l'étape suivante, qui laissera "
                    "vraiment entrer le tunnel."
                ),
                explication=(
                    "**Pourquoi ?**\n\n"
                    "Le tunnel WireGuard passe par **un seul port, en UDP** : "
                    "`51820/udp`. On l'autorise dans le [pare-feu](lexique:pare-feu) "
                    "`ufw` par hygiène — pour que le serveur affiche clairement ce "
                    "qui est censé entrer.\n\n"
                    "**Mais soyons exacts sur qui protège quoi.** Ce n'est pas `ufw` "
                    "qui décide ce qui est joignable depuis Internet :\n\n"
                    "- les ports publiés par Docker (ici `51820`) passent "
                    "**au-dessus** d'`ufw` : le pare-feu du serveur ne les filtre "
                    "pas ;\n"
                    "- ce qui décide réellement de l'exposition sur Internet, c'est "
                    "la **box** — elle ne laisse entrer que ce que vous y redirigez "
                    "explicitement.\n\n"
                    "**Et l'admin (`51821`) ?** Rien à faire ici : elle n'écoute que "
                    "sur le serveur (`127.0.0.1` dans le compose), ni `ufw` ni la box "
                    "n'ont à s'en occuper. C'est tout l'intérêt d'un VPN : **ne pas** "
                    "multiplier les portes ouvertes.\n\n"
                    "**Contrepartie :** ce geste ne suffit pas à rendre le tunnel "
                    "joignable de l'extérieur. Pour cela il faut **rediriger "
                    "`51820/udp` sur la box** (étape suivante) : c'est elle, la vraie "
                    "porte d'entrée."
                ),
                aide_echec=(
                    "Le pare-feu est inactif ? Activez-le d'abord (parcours « 1 - Base "
                    "saine », étape « Activer le pare-feu réseau »). Vérifiez ensuite "
                    "la règle avec `sudo ufw status`."
                ),
                bilan=(
                    "Le port du tunnel est ouvert sur le serveur ; l'interface "
                    "d'admin reste confinée au serveur. Reste à faire entrer le "
                    "trafic par la box."
                ),
                check="sudo ufw status | grep -q 51820",
                commandes=(
                    Commande(
                        "sudo ufw allow 51820/udp comment 'WireGuard VPN'",
                        legende="Autorise le seul port du tunnel WireGuard (UDP).",
                    ),
                ),
                verification="sudo ufw status | grep -q 51820",
            ),
            # ══ 6. Redirection sur la box (manuelle) ═══════════════════════════
            Etape(
                etape_id="box",
                titre="Rediriger 51820/udp sur la box",
                type="manuelle",
                essentiel=(
                    "On demande à la box d'envoyer vers le serveur ce qui arrive sur le "
                    "port 51820, en **UDP** (pas en TCP). Sans cette redirection, la "
                    "box bloque le tunnel, même si le serveur l'attend."
                ),
                explication=(
                    "**Pourquoi ?**\n\n"
                    "Le pare-feu du serveur autorise `51820/udp`, mais par défaut la "
                    "box **bloque tout trafic entrant**. Il faut lui dire d'envoyer "
                    "les connexions du port 51820 vers votre serveur : c'est une "
                    "[redirection de port](lexique:redirection-de-port).\n\n"
                    "**Dans l'interface de votre box**, créez une règle :\n\n"
                    "- **port externe** : `51820`\n"
                    "- **protocole** : **UDP** (⚠️ pas TCP — WireGuard n'écoute "
                    "qu'en UDP ; une règle TCP ne servirait à rien)\n"
                    "- **destination** : l'IP locale de votre serveur, port `51820`.\n\n"
                    "Les libellés varient selon les marques (« redirection de port », "
                    "« NAT/PAT », « serveur virtuel »). La fiche [Rendre son serveur "
                    "accessible depuis Internet](fiche:usage_box) montre où trouver ce "
                    "réglage, et comment réserver l'adresse locale du serveur.\n\n"
                    "**Contrepartie / piège :** si vous êtes derrière un "
                    "[CGNAT](lexique:cgnat) (étape *Prérequis*), cette redirection "
                    "**ne pourra pas fonctionner** — passez alors par l'étape "
                    "*Alternatives*."
                ),
                aller_plus_loin=(
                    "Pour que la règle ne casse pas au prochain redémarrage, le "
                    "serveur doit garder la **même IP locale** : réservez-la dans la "
                    "box (bail DHCP statique) ou fixez-la sur le serveur."
                ),
                bilan=(
                    "La box laisse désormais entrer le tunnel. Le VPN est prêt à "
                    "accueillir son premier appareil."
                ),
            ),
            # ══ 7. Premier appareil (manuelle) ═════════════════════════════════
            Etape(
                etape_id="premier_client",
                titre="Ajouter votre premier appareil",
                section="Utiliser et vérifier",
                type="manuelle",
                essentiel=(
                    "On enregistre un premier appareil dans le VPN : wg-easy fabrique "
                    "sa configuration, que l'on importe dans l'application WireGuard "
                    "de l'appareil. Commencez par le PC sur lequel tourne cette "
                    "application."
                ),
                explication=(
                    "**Pourquoi ?**\n\n"
                    "Le compte administrateur existe déjà (étape précédente) : il "
                    "ne reste plus qu'à enregistrer les appareils qui doivent "
                    "rejoindre le VPN.\n\n"
                    "**1. Créer un appareil.** Ouvrez wg-easy depuis l'application "
                    "(lien ci-dessous) et ajoutez un client : wg-easy génère sa "
                    "configuration. **Commencez par le PC portable** sur lequel "
                    "tourne cette application : c'est lui qui vous servira à piloter "
                    "le serveur en déplacement. Installez WireGuard pour Windows, "
                    "puis importez le fichier de configuration téléchargé. Pour un "
                    "téléphone, installez l'application WireGuard et scannez le "
                    "**QR Code** affiché.\n\n"
                    "**2. Tout le trafic, ou juste le serveur ?** Un client peut "
                    "router :\n\n"
                    "- **tout son trafic** par le VPN (utile sur un Wi-Fi public "
                    "pour chiffrer la liaison) ;\n"
                    "- ou seulement le trafic vers votre réseau — c'est le "
                    "**[split tunnel](lexique:split-tunnel)**, **recommandé par "
                    "défaut** : votre navigation habituelle ne fait pas de détour "
                    "par la maison, seul l'accès à vos services privés passe par le "
                    "tunnel.\n\n"
                    + bloc_ouvrir_par_l_appli("wg-easy", 51821, "wg-easy")
                ),
                aller_plus_loin=(
                    "Le split tunnel se règle par les *AllowedIPs* du client : le "
                    "sous-réseau de votre LAN (et celui du VPN) plutôt que "
                    "`0.0.0.0/0`. wg-easy propose les deux options à la création."
                ),
                aide_echec=(
                    "L'interface ne s'ouvre pas ? Vérifiez que l'application est "
                    "connectée au serveur (barre du haut), puis que le conteneur "
                    "`wg-easy` tourne dans le **Tableau de bord**. Une adresse "
                    "`http://<IP du serveur>:51821` ne répondra jamais : c'est voulu, "
                    "l'interface n'écoute que sur le serveur."
                ),
                bilan=(
                    "Un premier appareil est enregistré. Il reste l'étape la plus "
                    "importante : vérifier que le tunnel marche **depuis "
                    "l'extérieur**."
                ),
            ),
            # ══ 8. Vérification depuis l'extérieur (manuelle) ══════════════════
            Etape(
                etape_id="verification",
                titre="Tester depuis l'extérieur (impératif)",
                type="manuelle",
                essentiel=(
                    "On vérifie que le VPN marche **depuis l'extérieur** : PC branché "
                    "sur le partage de connexion 4G du téléphone, VPN activé, "
                    "l'application doit se connecter au serveur. Un test depuis chez "
                    "vous ne prouve rien."
                ),
                explication=(
                    "**Pourquoi cette étape est capitale ?**\n\n"
                    "Un test **depuis chez vous ne valide rien** : vous joignez déjà "
                    "vos services par le réseau local, VPN ou pas. La seule preuve "
                    "qui compte, c'est un accès **depuis l'extérieur**.\n\n"
                    "**La marche à suivre :**\n\n"
                    "1. sur votre téléphone, activez le **partage de connexion** et "
                    "branchez-y votre PC (en Wi-Fi ou en USB) : votre PC sort alors "
                    "par la 4G/5G, il est vraiment « à l'extérieur » ;\n"
                    "2. sur le PC, **activez le VPN** WireGuard ;\n"
                    "3. dans cette application, **testez la connexion** au serveur "
                    "(barre du haut), puis ouvrez Dockge depuis le Tableau de bord.\n\n"
                    "Si la connexion passe, **le tunnel fonctionne** : vous pilotez "
                    "votre serveur depuis l'extérieur sans qu'aucun port SSH ne soit "
                    "ouvert sur Internet. Sinon, reprenez la redirection de la box "
                    "(bon port, bon protocole UDP, bonne IP locale) et vérifiez le "
                    "CGNAT.\n\n"
                    "**Sans PC sous la main ?** Le même test se fait avec le "
                    "téléphone seul : Wi-Fi coupé, VPN activé, ouvrez l'interface de "
                    "votre box à son adresse locale. Si elle s'affiche, le tunnel "
                    "fonctionne.\n\n"
                    "**Contrepartie :** tant que ce test n'est pas concluant, ne "
                    "comptez pas sur le VPN pour reprendre la main à distance."
                ),
                aide_echec=(
                    "Ça ne marche qu'à la maison mais pas en 4G ? Le problème est "
                    "**entre Internet et votre serveur** : redirection de port "
                    "absente ou en TCP au lieu d'UDP, IP publique erronée, ou "
                    "[CGNAT](lexique:cgnat)."
                ),
                bilan=(
                    "Le VPN est opérationnel de bout en bout : vous pouvez piloter "
                    "votre serveur depuis n'importe où. Reste à vérifier que la box "
                    "n'expose rien d'autre."
                ),
            ),
            # ══ 9. Contrôler la box (manuelle, optionnelle) ════════════════════
            # Ancienne étape « Retirer les interfaces d'admin d'Internet » (ufw
            # allow from / ufw delete allow, republication sur 10.8.0.1). Depuis le
            # 12/10/2026, les interfaces d'administration n'écoutent que sur
            # 127.0.0.1 : il n'y a plus rien à refermer côté serveur. Le seul
            # endroit où une exposition peut encore traîner est la box ; l'étape
            # devient ce contrôle. Identifiant conservé (tests, fixtures).
            # Manuelle À DESSEIN : aucune commande ne touche à la box ni à SSH.
            Etape(
                etape_id="refermer_ports",
                titre="Vérifier que la box n'expose rien d'autre",
                type="manuelle",
                optionnelle=True,
                requiert=("verification",),
                essentiel=(
                    "On passe en revue les redirections de la box : c'est le seul "
                    "endroit où une porte vers Internet peut encore rester ouverte. "
                    "Côté serveur, il n'y a plus rien à refermer, et on ne touche pas "
                    "à SSH."
                ),
                explication=(
                    "**Pourquoi ?**\n\n"
                    "Ce qui décide vraiment de ce qui arrive depuis Internet, ce "
                    "n'est pas le [pare-feu](lexique:pare-feu) du serveur mais la "
                    "**box** : elle ne laisse entrer que ce que vous y avez "
                    "redirigé. Une vieille règle oubliée (un essai, un tutoriel "
                    "suivi un jour) peut laisser une porte ouverte sans que rien, "
                    "sur le serveur, ne le montre.\n\n"
                    "**Ce qui a une raison d'y figurer :**\n\n"
                    "- `51820/udp` vers le serveur : le tunnel VPN (et, avec "
                    "Pangolin, `21820/udp` pour ses clients) ;\n"
                    "- `80/tcp` et `443/tcp` vers le serveur, **seulement** si vous "
                    "publiez des services avec NPM ou Pangolin.\n\n"
                    "**Ce qui ne doit jamais y figurer :** les ports d'une interface "
                    "d'administration — 5001 (Dockge), 3001 (Uptime Kuma), 81 (NPM), "
                    "8082 (SFTPGo), 51821 (wg-easy), 61208 (Glances). De toute façon, "
                    "elles n'écoutent que sur le serveur : une telle redirection ne "
                    "mènerait nulle part, mais elle signale une configuration à "
                    "nettoyer.\n\n"
                    "**Ce qu'il faut faire :** ouvrez l'interface de votre box, "
                    "rubrique « redirection de ports » (ou « NAT/PAT », « serveur "
                    "virtuel »), et supprimez toute règle qui n'est pas dans la "
                    "première liste. La fiche [Rendre son serveur accessible depuis "
                    "Internet](fiche:usage_box) montre où trouver ce réglage.\n\n"
                    "**⚠️ Une redirection SSH existante, on n'y touche pas ici.** Si "
                    "vous en aviez créé une, elle est votre **cordon de survie** : le "
                    "jour où le VPN tombe, c'est par elle que vous reprendrez la "
                    "main. La retirer pour passer « par le VPN uniquement » est le "
                    "piège classique qui verrouille dehors. Gardez toujours un accès "
                    "de secours (SSH, ou au minimum l'accès physique au serveur)."
                ),
                aller_plus_loin=(
                    "**Et IPv6 ?** Sans traduction d'adresses, une box peut laisser "
                    "passer de l'IPv6 entrant si son pare-feu IPv6 est désactivé. "
                    "La fiche [Rendre son serveur accessible depuis "
                    "Internet](fiche:usage_box), étape « IPv6 : le cas à part », "
                    "montre où vérifier ce réglage."
                ),
                bilan=(
                    "La box ne laisse entrer que le tunnel VPN, et le web public si "
                    "vous en publiez. Vos interfaces d'administration restent sur le "
                    "serveur, SSH reste votre secours : l'architecture mixte est en "
                    "place."
                ),
            ),
            # ══ 10. Alternatives (manuelle, optionnelle) ═══════════════════════
            Etape(
                etape_id="alternatives",
                titre="Bloqué par un CGNAT ? Tailscale / Headscale",
                type="manuelle",
                optionnelle=True,
                essentiel=(
                    "Si un [CGNAT](lexique:cgnat) empêche la redirection de port, on "
                    "se tourne vers un VPN maillé : Tailscale, ou Headscale, son "
                    "serveur libre. Il relie vos appareils sans ouvrir aucun port. "
                    "Rien n'est installé automatiquement ici."
                ),
                explication=(
                    "**Pourquoi ?**\n\n"
                    "La solution WireGuard + redirection de port de ce parcours "
                    "suppose que vous **possédez** une IP publique joignable. "
                    "Derrière un [CGNAT](lexique:cgnat), ce n'est pas le cas : "
                    "aucune redirection ne fonctionnera, quoi que vous fassiez sur "
                    "la box.\n\n"
                    "Dans ce cas, un **VPN maillé** contourne le problème : les "
                    "appareils se rejoignent via un service de coordination, **sans "
                    "aucun port à ouvrir**.\n\n"
                    "- **Tailscale** — le plus simple : installation en quelques "
                    "minutes, gratuit pour un usage personnel. Contrepartie : la "
                    "coordination passe par les serveurs de l'éditeur (le trafic, "
                    "lui, reste chiffré de bout en bout).\n"
                    "- **Headscale** — le serveur de coordination **libre**, à "
                    "auto-héberger : tout reste chez vous, au prix d'une mise en "
                    "place plus technique.\n\n"
                    "Ce parcours ne les installe pas automatiquement : ce sont des "
                    "pistes à explorer si le VPN classique est hors de portée. Une "
                    "fois en place, la logique « public / privé / mixte » des "
                    "premières étapes reste exactement la même."
                ),
                bilan=(
                    "Vous savez vers quoi vous tourner si un CGNAT bloque la voie "
                    "classique."
                ),
            ),
            # ══ 11. Bilan (manuelle) ═══════════════════════════════════════════
            Etape(
                etape_id="bilan",
                titre="Bilan : chaque service, son exposition",
                type="manuelle",
                explication=(
                    "**Ce que vous retenez de ce parcours :**\n\n"
                    "- il n'existe pas **une** bonne façon d'exposer un serveur — "
                    "**chaque service a la sienne** ;\n"
                    "- un service **public** (Nextcloud, site) se publie derrière un "
                    "[reverse proxy](lexique:reverse-proxy) (NPM) ;\n"
                    "- un service **privé** (base de données, partage de fichiers, "
                    "l'accès [SSH](lexique:ssh) de l'application) se rejoint par le "
                    "**VPN**, sans être exposé ;\n"
                    "- une **interface d'administration** (Dockge, Uptime Kuma, "
                    "wg-easy…) n'écoute que sur le serveur : l'application l'ouvre "
                    "par SSH, chez vous comme à distance via le VPN ;\n"
                    "- la plupart des serveurs combinent les deux — c'est "
                    "l'architecture **mixte**.\n\n"
                    "Vous avez installé un **VPN d'accès distant** (WireGuard via "
                    "wg-easy), ouvert le seul port nécessaire (`51820/udp`), gardé "
                    "son interface d'admin sur le serveur, vérifié le tunnel depuis "
                    "l'extérieur, puis contrôlé que la box n'expose rien d'autre, "
                    "**sans jamais sacrifier SSH**.\n\n"
                    "**Ensuite (hors parcours) :** wg-easy apparaît désormais dans "
                    "le **Tableau de bord**, les **Logs** et les **Mises à jour** de "
                    "cette application — pensez à garder son image à jour, c'est un "
                    "point d'entrée sensible."
                ),
            ),
        ),
    )


# ── FAKE À ÉTAT ────────────────────────────────────────────────────────────
# Serveur simulé : Docker présent, UFW actif. Seules les étapes 3, 4 et 5 ont des
# commandes ; les autres sont manuelles (rien à simuler). Le marqueur de chaque
# étape à commandes est posé par sa DERNIÈRE commande.
FAKE_ETAT = [
    (r"wg-easy/compose\.yaml up -d", "wg_deploye"),   # étape 4 : déploiement
    (r"ufw allow 51820/udp", "ufw_wg_ok"),            # étape 5 : port du tunnel
]

# Chaque regex ne vise QUE le check/vérification (ancrée sur `test -f …` ou
# `grep -q …`), jamais une commande d'action qui serait alors court-circuitée.
FAKE_CHECKS = [
    (r"test -f \S+/wg-easy/compose\.yaml", "wg_deploye"),
    (r"grep -q 51820", "ufw_wg_ok"),
]
