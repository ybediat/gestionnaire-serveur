"""parcours/usage_box.py — fiche d'usage « Accès depuis Internet » (brique 25).

Fiche **entièrement manuelle** (l'appli ne pilote pas une box), sauf une commande
de vérification depuis l'extérieur. C'est la fiche qui demande le plus de prudence
rédactionnelle : elle expose un serveur, et l'encadré « SSH sur un port non
standard » ne doit jamais laisser croire qu'un port exotique protège.
"""
from __future__ import annotations

from core.parcours import Commande, Etape, Parcours


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="usage_box",
        titre="Rendre son serveur accessible depuis Internet",
        categorie="usage",
        description=(
            "### Accès depuis Internet\n\n"
            "Par défaut, votre box bloque tout ce qui vient de l'extérieur. Cette "
            "fiche configure la box pour laisser passer le web vers votre serveur — "
            "prérequis de la fiche NPM et de tout service publié.\n\n"
            "Tout se fait dans l'interface de votre box (l'appli ne peut pas la "
            "piloter). Les écrans varient selon les marques ; les principes, non."
        ),
        etapes=(
            # ── 1 ──────────────────────────────────────────────────────────
            Etape(
                etape_id="ip_fixe_locale",
                titre="Réserver l'IP locale du serveur",
                type="manuelle",
                section="Préparer la box",
                essentiel=(
                    "Dans la box, attribuez une **IP locale fixe** au serveur (bail "
                    "DHCP statique par adresse MAC). À faire en premier : sans elle, "
                    "les redirections tomberont le jour où l'IP change."
                ),
                explication=(
                    "La box distribue les adresses locales (`192.168.x.x`) "
                    "automatiquement, et rien ne garantit que le serveur garde la "
                    "même. Or les redirections de port pointent vers une IP locale "
                    "précise : si elle bouge, tout casse silencieusement.\n\n"
                    "Cherchez dans la box une section « DHCP », « baux statiques » ou "
                    "« réservation d'adresse », repérez le serveur par son **adresse "
                    "MAC**, et fixez son IP. C'est le socle de tout le reste."
                ),
            ),
            # ── 2 (fusion : le concept + l'ouverture 80/443, même sujet) ────
            Etape(
                etape_id="rediriger_le_web",
                titre="Rediriger le web (80 et 443) vers le serveur",
                type="manuelle",
                section="Préparer la box",
                essentiel=(
                    "La box a une seule IP publique pour tout le foyer. Une "
                    "[redirection de port](lexique:redirection-de-port) dit quoi "
                    "faire d'une connexion entrante : `port externe → IP "
                    "locale:port interne`. Créez-en **deux**, vers l'IP fixe de "
                    "l'étape 1 : le port **80** et le port **443** — les deux, "
                    "même si tout votre trafic est en HTTPS."
                ),
                explication=(
                    "**Le principe.** Une connexion arrive sur l'IP publique de "
                    "la box ; la redirection l'aiguille vers une machine précise "
                    "du réseau local. Le vocabulaire change selon les marques — "
                    "« NAT/PAT », « redirection de ports », « virtual server », "
                    "« gestion des ports » — le mécanisme est partout le même. "
                    "Trois exemples vers l'IP fixe de l'étape 1 :\n\n"
                    "- `80 → 192.168.1.50:80` (web en clair, requis pour les "
                    "[certificats](lexique:certificat)) ;\n"
                    "- `443 → 192.168.1.50:443` (web sécurisé, HTTPS) ;\n"
                    "- `25565 → 192.168.1.50:25565` (un serveur de jeu, par "
                    "exemple).\n\n"
                    "**Pourquoi 80 ET 443.** Le port **443** porte le HTTPS, "
                    "c'est attendu. Le port **80** reste nécessaire pour deux "
                    "raisons : *Let's Encrypt* l'utilise pour valider les "
                    "[certificats](lexique:certificat) (il frappe le 80 depuis "
                    "Internet), et il permet la redirection automatique des "
                    "visiteurs qui tapent `http://` vers `https://`. Fermer le "
                    "80 « pour faire plus sûr » est une fausse bonne idée : vous "
                    "perdriez le renouvellement automatique des certificats."
                ),
            ),
            # ── 2bis (manuelle) — l'exception au NAT ─────────────────────
            Etape(
                etape_id="verifier_ipv6",
                titre="IPv6 : le cas à part",
                type="manuelle",
                section="Préparer la box",
                essentiel=(
                    "Tout ce qui précède suppose une box qui fait de la "
                    "traduction d'adresses (NAT) : c'est elle qui bloque tout "
                    "par défaut. **En IPv6, il n'y a pas de NAT** — mais "
                    "rassurez-vous, la plupart des box bloquent quand même tout "
                    "l'entrant IPv6 par défaut, via un pare-feu séparé. Dans la "
                    "grande majorité des cas, rien à faire ici ; cette étape "
                    "sert juste à vous en assurer."
                ),
                explication=(
                    "**Pourquoi cette différence ne change rien, la plupart du "
                    "temps.** En IPv4, c'est le NAT qui bloque tout par défaut. "
                    "En IPv6, une adresse est en général directement routable — "
                    "mais les box ne laissent pas pour autant n'importe qui "
                    "entrer : elles ont un **pare-feu IPv6 séparé**, réglé par "
                    "défaut sur « tout bloquer en entrée », exactement le même "
                    "principe que le NAT en pratique.\n\n"
                    "**Comment en avoir le cœur net :** cherchez dans "
                    "l'interface de la box une section **« Pare-feu IPv6 »** "
                    "ou **« Firewall IPv6 »** — souvent séparée du pare-feu "
                    "IPv4/NAT. Chez les opérateurs français : sur Freebox, "
                    "*Freebox OS > Paramètres de la Freebox > Mode avancé > "
                    "Pare-feu IPv6* ; sur Livebox et Bbox, un intitulé proche "
                    "se trouve dans les réglages avancés / sécurité. **Si "
                    "l'entrant y est bloqué par défaut** (le cas le plus "
                    "courant), il n'y a rien d'autre à faire. Si vous "
                    "l'ouvrez un jour pour un service précis, n'ouvrez que "
                    "les ports que vous ouvrez déjà en IPv4 (80/443 à l'étape "
                    "suivante) — mêmes principes, écran séparé.\n\n"
                    "**Curieux de savoir si vous avez de l'IPv6 routé du "
                    "tout ?** Depuis la page Console : "
                    "`ip -6 addr show scope global`. Une ligne qui commence "
                    "par `2` ou `3` (souvent plusieurs, à cause des adresses "
                    "temporaires qui tournent — normal, pas un signe "
                    "d'exposition) : vous en avez. Rien, ou seulement une "
                    "ligne `fe80::...` (purement locale) : non. Dans les deux "
                    "cas, ça ne dit rien sur ce que le pare-feu de la box "
                    "laisse entrer — seul le réglage ci-dessus le dit "
                    "vraiment."
                ),
                bilan=(
                    "Vous savez où se trouve le pare-feu IPv6 de votre box. "
                    "S'il bloque déjà tout par défaut — le cas le plus "
                    "fréquent — cette page ne demande rien de plus."
                ),
            ),
            # ── 3 ──────────────────────────────────────────────────────────
            Etape(
                etape_id="dns_dynamique",
                titre="DNS dynamique et CGNAT",
                type="manuelle",
                section="Ouvrir le web",
                essentiel=(
                    "L'IP publique résidentielle change : un client "
                    "[DNS dynamique](lexique:ddns) maintient votre nom à jour. Et "
                    "vérifiez d'abord que vous n'êtes pas en "
                    "[CGNAT](lexique:cgnat), auquel cas rien de tout ceci ne peut "
                    "marcher."
                ),
                explication=(
                    "**DNS dynamique :** activez soit le service DDNS intégré à la "
                    "box, soit un client sur le serveur. Il prévient le fournisseur à "
                    "chaque changement d'IP pour que votre "
                    "[nom de domaine](lexique:nom-de-domaine) continue de pointer "
                    "chez vous.\n\n"
                    "**CGNAT — à vérifier avant de s'acharner :** certains opérateurs "
                    "(souvent 4G/5G, ou fibre d'entrée de gamme) partagent une IP "
                    "publique entre plusieurs abonnés. Dans ce cas, **aucune "
                    "redirection de port ne fonctionnera**, quoi que vous fassiez. On "
                    "le repère quand l'IP « WAN » affichée par la box est en "
                    "`100.64.x.x`. La solution : demander une vraie IP publique à "
                    "l'opérateur, ou passer par un tunnel/VPN. Ne cherchez pas "
                    "pendant deux heures une redirection qui ne peut pas marcher."
                ),
            ),
            # ── 5 (commandes, optionnelle) — ddclient, déplacé du catalogue ──
            Etape(
                etape_id="installer_ddclient",
                titre="Installer le client DNS dynamique côté serveur (optionnel)",
                type="commandes",
                section="Ouvrir le web",
                optionnelle=True,
                essentiel=(
                    "Si votre box ne propose pas de [DNS dynamique](lexique:ddns) — ou "
                    "pas pour votre fournisseur — installez **ddclient** sur le "
                    "serveur : il tient votre nom à jour à chaque changement d'IP."
                ),
                explication=(
                    "C'est la deuxième option évoquée à l'étape précédente : plutôt que "
                    "le DDNS intégré à la box, un petit service sur le serveur. Le "
                    "paquet est minuscule et ne consomme rien au repos.\n\n"
                    "**Cette étape installe seulement le paquet.** La configuration "
                    "(fournisseur, identifiants, domaine) est **propre à chaque "
                    "fournisseur** et s'écrit à la main dans `/etc/ddclient.conf`, en "
                    "SSH — **jamais dans cette appli**, qui ne connaît aucun de ces "
                    "identifiants.\n\n"
                    "**Exemple concret avec DuckDNS** (gratuit, le plus simple pour "
                    "débuter) — le contenu de `/etc/ddclient.conf` ressemble à :\n\n"
                    "```text\n"
                    "protocol=duckdns\n"
                    "use=web\n"
                    "server=www.duckdns.org\n"
                    "login=votre-sous-domaine\n"
                    "password=VOTRE-JETON-DUCKDNS\n"
                    "votre-sous-domaine\n"
                    "```\n\n"
                    "Remplacez `votre-sous-domaine` et `VOTRE-JETON-DUCKDNS` par les "
                    "vôtres (le jeton se trouve sur votre compte DuckDNS). Pour un "
                    "autre fournisseur (OVH, Cloudflare…), suivez sa documentation : "
                    "seuls la ligne `protocol=` et les identifiants changent."
                ),
                aller_plus_loin=(
                    "`DEBIAN_FRONTEND=noninteractive` évite que l'installation ne "
                    "bloque sur l'assistant de configuration que le paquet Ubuntu "
                    "propose au premier `apt install` : on préfère éditer "
                    "`/etc/ddclient.conf` soi-même, en connaissance de cause, plutôt "
                    "que répondre à l'aveugle."
                ),
                aide_echec=(
                    "L'installation échoue ? Vérifiez la connexion Internet du serveur "
                    "et relancez. Une fois `ddclient` installé, un échec de mise à jour "
                    "vient presque toujours de `/etc/ddclient.conf` (fournisseur ou "
                    "jeton faux) : `sudo ddclient -daemon=0 -debug` (page Console) en "
                    "affiche la raison."
                ),
                bilan=(
                    "`ddclient` est installé. Écrivez maintenant `/etc/ddclient.conf` "
                    "avec les identifiants de votre fournisseur, en SSH — puis testez "
                    "avec `sudo ddclient -daemon=0 -debug`."
                ),
                check="command -v ddclient",
                commandes=(
                    Commande(
                        "sudo DEBIAN_FRONTEND=noninteractive apt-get install -y ddclient",
                        timeout=180,
                        legende="Installe le paquet ddclient (sa configuration reste à écrire à la main)",
                    ),
                ),
                verification="command -v ddclient",
            ),
            # ── 6 (encadré SSH — rédaction honnête, ne pas édulcorer) ──────
            Etape(
                etape_id="ssh_port_non_standard",
                titre="SSH sur un port non standard (optionnel)",
                type="manuelle",
                section="Aller plus loin",
                optionnelle=True,
                essentiel=(
                    "Vous pouvez rediriger un port externe quelconque (ex. `1312`) "
                    "vers le `22` interne pour calmer le bruit des scans. À bien "
                    "comprendre : **ce n'est pas une protection**, seulement du "
                    "confort de journal."
                ),
                explication=(
                    "**Ce que ça fait :** les scans automatisés balayent le port 22 "
                    "en masse ; sur un autre port, votre journal d'authentification "
                    "devient nettement plus calme.\n\n"
                    "**Ce que ça ne fait pas :** ce n'est **pas une protection**. Un "
                    "scan complet retrouve le port en quelques secondes. C'est du "
                    "confort de journal, pas de la sécurité.\n\n"
                    "**Ce qui protège vraiment**, et qui est déjà en place si vous "
                    "avez suivi le parcours « base saine » : l'authentification "
                    "**par clé** avec mot de passe désactivé, **fail2ban**, et le "
                    "[pare-feu](lexique:pare-feu) **UFW**.\n\n"
                    "**Pourquoi côté box et pas côté serveur :** rediriger `1312 → "
                    "22` sur la box ne touche ni `sshd_config`, ni UFW, ni la "
                    "configuration de l'appli. Aucun risque de se verrouiller dehors, "
                    "et le port 22 reste utilisable normalement depuis chez vous. "
                    "Changer le `Port` dans la configuration de [SSH](lexique:ssh), "
                    "au contraire, obligerait à modifier UFW dans le bon ordre et à "
                    "recharger le service — une belle occasion de perdre l'accès. "
                    "L'appli refuse d'apprendre ce geste-là."
                ),
                aller_plus_loin=(
                    "**Conséquence pratique :** de l'extérieur, la connexion devient "
                    "`ssh -p 1312 …`. Le **profil** de l'appli doit alors utiliser "
                    "`port = 1312` (ou mieux, `alt_host`, prévu pour distinguer "
                    "l'accès local de l'accès distant).\n\n"
                    "**La vraie alternative :** ne pas exposer SSH du tout, et passer "
                    "par un VPN (WireGuard, Tailscale). C'est plus sûr que n'importe "
                    "quel changement de port — mais cela dépasse le cadre de cette "
                    "fiche."
                ),
            ),
            # ── 7 · Joindre ses services depuis chez soi (le hairpinning) ──
            Etape(
                etape_id="hairpin_comprendre",
                titre="Joindre ses services depuis la maison (le cas du « salon »)",
                type="manuelle",
                section="Joindre ses services depuis chez soi",
                optionnelle=True,
                essentiel=(
                    "Une fois vos services publiés, un piège fréquent : ils "
                    "répondent en 4G mais **pas depuis le Wi-Fi de la maison**. "
                    "Cause : la box ne sait pas renvoyer vers le réseau local une "
                    "requête qui vise sa propre IP publique "
                    "([hairpinning](lexique:hairpinning))."
                ),
                explication=(
                    "**Ce qui se passe.** Depuis la maison, "
                    "`https://cloud.mondomaine.fr` est résolu par le "
                    "[DNS](lexique:dns) vers votre IP **publique**. La requête "
                    "part vers la box… qui devrait faire demi-tour vers le "
                    "serveur, juste à côté. Beaucoup de box grand public en sont "
                    "incapables : la connexion tombe. En 4G, le trajet passe "
                    "vraiment par Internet, donc tout marche — d'où la "
                    "confusion.\n\n"
                    "**Trois parades, de la plus rapide à la plus propre :**\n\n"
                    "1. **Le fichier `hosts` de chaque appareil.** Cette appli le "
                    "fait pour vous : Tableau de bord → bouton **Accès local "
                    "(hosts)**. Il inscrit `cloud.mondomaine.fr → IP locale du "
                    "serveur` sur *ce* PC. Rapide, mais **une machine à la "
                    "fois**, et rien pour les téléphones.\n\n"
                    "2. **Un résolveur DNS local** (étapes suivantes) : un petit "
                    "serveur DNS sur le réseau qui répond l'adresse **locale** du "
                    "serveur pour vos domaines, et laisse tout le reste au DNS "
                    "public. Réglé une fois, il vaut pour **tous** les appareils "
                    "— PC, téléphones, tablettes.\n\n"
                    "3. **Certaines box et routeurs le font nativement** (voir "
                    "« pour aller plus loin »).\n\n"
                    "**La contrepartie de la parade 2**, dite une fois : un "
                    "résolveur DNS pour tout le foyer devient une pièce "
                    "critique. S'il tombe, plus personne n'a Internet à la "
                    "maison — on garde donc un DNS public en secours (étape "
                    "« pointer les appareils »)."
                ),
                aller_plus_loin=(
                    "**Routeurs qui gèrent ça sans logiciel en plus :** OpenWrt, "
                    "pfSense et OPNsense savent tous réécrire un domaine vers une "
                    "IP locale (« DNS override », « host override »). Certaines "
                    "box opérateur aussi, en partie. Si c'est votre cas, la "
                    "parade 2 est déjà dans votre routeur — inutile d'installer "
                    "AdGuard Home pour cela (il garde son intérêt comme filtre "
                    "anti-pub / anti-pisteurs). **Pi-hole** est l'autre "
                    "résolveur local courant, équivalent pour cet usage."
                ),
            ),
            # ── 8 ─────────────────────────────────────────────────────────
            Etape(
                etape_id="adguard_reecriture",
                titre="Installer AdGuard Home et réécrire vos domaines",
                type="manuelle",
                section="Joindre ses services depuis chez soi",
                optionnelle=True,
                essentiel=(
                    "Installez **AdGuard Home** (résolveur DNS local, aussi "
                    "filtre anti-pub) depuis le **Catalogue de logiciels**, puis "
                    "ajoutez-y une **réécriture DNS** : `*.mondomaine.fr` → l'IP "
                    "locale de votre serveur."
                ),
                explication=(
                    "**1. L'installer.** Ouvrez le parcours [Catalogue de "
                    "logiciels](fiche:catalogue), section « Filtrage DNS / accès "
                    "local », entrée **AdGuard Home**. Elle écrit le "
                    "`compose.yaml`, démarre le conteneur et ouvre son assistant "
                    "sur `http://<IP locale du serveur>:3000` — créez-y le compte "
                    "administrateur.\n\n"
                    "**2. Ajouter la réécriture.** Dans AdGuard Home : "
                    "**Filtres → Réécritures DNS → Ajouter une réécriture**.\n\n"
                    "- *Domaine* : `*.mondomaine.fr` (le joker couvre tous vos "
                    "sous-domaines d'un coup) ;\n"
                    "- *Adresse IP* : l'**IP locale** du serveur (celle de "
                    "l'étape 1, ex. `192.168.1.50`).\n\n"
                    "Répétez pour le domaine nu `mondomaine.fr` si vous "
                    "l'utilisez.\n\n"
                    "**3. Vérifier.** Depuis un autre appareil, en interrogeant "
                    "directement AdGuard Home :\n\n"
                    "```\n"
                    "dig @192.168.1.50 cloud.mondomaine.fr +short\n"
                    "```\n\n"
                    "La réponse doit être l'IP **locale** du serveur, pas votre "
                    "IP publique.\n\n"
                    "**La contrepartie** est celle déjà dite : tant que les "
                    "appareils n'utilisent pas AdGuard Home comme DNS (étape "
                    "suivante), cette réécriture ne change rien. Et une fois "
                    "qu'ils l'utilisent, ils dépendent de lui pour *toute* "
                    "résolution — d'où le DNS de secours."
                ),
                aide_echec=(
                    "`dig` répond votre IP publique ? La réécriture n'est pas "
                    "prise en compte : vérifiez le motif (`*.mondomaine.fr`, pas "
                    "`mondomaine.fr` seul) et que vous interrogez bien AdGuard "
                    "Home (`@<IP du serveur>`). `dig` absent sur votre PC ? "
                    "`nslookup cloud.mondomaine.fr 192.168.1.50` fait la même "
                    "chose."
                ),
            ),
            # ── 9 ─────────────────────────────────────────────────────────
            Etape(
                etape_id="adguard_clients",
                titre="Pointer les appareils vers AdGuard Home",
                type="manuelle",
                section="Joindre ses services depuis chez soi",
                optionnelle=True,
                essentiel=(
                    "Dernière pièce : dire aux appareils d'utiliser AdGuard Home "
                    "comme [DNS](lexique:dns). Deux voies — sur chaque appareil, "
                    "ou une fois pour toutes sur la box."
                ),
                explication=(
                    "**Voie 1 — sur ce PC (testable tout de suite).** Réglages "
                    "réseau de la carte active → *DNS* → passez en manuel et "
                    "mettez l'**IP locale du serveur** comme DNS principal. "
                    "Gardez un DNS public en secondaire (`1.1.1.1` ou `9.9.9.9`) "
                    ": si AdGuard Home est arrêté, le PC bascule dessus. "
                    "Rechargez la page : `cloud.mondomaine.fr` doit maintenant "
                    "s'ouvrir depuis la maison.\n\n"
                    "**Voie 2 — sur la box (tous les appareils d'un coup).** Dans "
                    "l'interface de la box, section **DHCP / DNS**, remplacez le "
                    "**serveur DNS distribué** par l'IP locale du serveur. Chaque "
                    "appareil qui renouvelle son bail l'utilisera alors sans "
                    "rien configurer. Là encore, renseignez un **DNS secondaire "
                    "public**.\n\n"
                    "> **À savoir :** toutes les box ne permettent pas de "
                    "changer le DNS du DHCP. Si la vôtre ne le propose pas, "
                    "restez en voie 1 (ou voyez si elle fait la réécriture "
                    "elle-même, étape « le cas du salon »). Cette voie 2 est "
                    "**à confirmer sur votre matériel** : elle n'a pas pu être "
                    "vérifiée sur la box de référence de ce projet.\n\n"
                    "**La contrepartie**, pour clore le sujet : avec la voie 2, "
                    "AdGuard Home devient le DNS de toute la maison. Surveillez "
                    "sa mise à jour (page « Mises à jour ») et sa sauvegarde "
                    "(dossier `./conf`), au même titre qu'un service exposé."
                ),
                bilan=(
                    "Vos appareils résolvent vos domaines vers l'adresse locale "
                    "du serveur quand vous êtes à la maison, et vers l'IP "
                    "publique ailleurs — sans toucher au fichier `hosts`. Pensez "
                    "au DNS de secours, et à sauvegarder la configuration "
                    "d'AdGuard Home."
                ),
            ),
            # ── 10 (fusion : tester depuis dehors + vivre avec l'exposition) ─
            Etape(
                etape_id="verifier_et_exposition",
                titre="Vérifier depuis l'extérieur — et vivre avec l'exposition",
                type="commandes",
                section="Vérifier",
                essentiel=(
                    "Affichez votre IP publique, puis testez vos services "
                    "**depuis un réseau extérieur** (les données mobiles du "
                    "téléphone) — pas depuis le réseau local. Un serveur "
                    "joignable depuis Internet est ensuite scanné en continu : "
                    "c'est un fait, pas une menace, et trois réflexes suffisent."
                ),
                explication=(
                    "**Tester depuis dehors.** La commande affiche l'IP publique "
                    "vue depuis le serveur : c'est elle que le monde extérieur "
                    "voit, et vers laquelle votre "
                    "[nom de domaine](lexique:nom-de-domaine) doit pointer. **Un "
                    "test depuis le réseau local ne prouve rien** : beaucoup de "
                    "box ne « bouclent » pas sur elles-mêmes "
                    "([hairpinning](lexique:hairpinning)), d'où le fameux « ça "
                    "marche depuis mon téléphone en 4G mais pas depuis le "
                    "salon ». Pour tester une redirection, coupez le Wi-Fi du "
                    "téléphone et utilisez les données mobiles. (Pour *corriger* "
                    "ce cas du salon, voir la section « Joindre ses services "
                    "depuis chez soi » plus haut.)\n\n"
                    "**Ce que vous venez d'exposer.** Maintenant que des services "
                    "sont joignables depuis Internet :\n\n"
                    "1. **Mots de passe solides** sur toutes les interfaces web "
                    "(admin Nextcloud, NPM…) — c'est la première porte qu'on "
                    "essaie ;\n"
                    "2. **Mises à jour suivies** : gardez un œil sur la page "
                    "« Mises à jour » de l'appli ;\n"
                    "3. **Sauvegardes vérifiées** : un test de restauration de "
                    "temps en temps (page « Restauration »).\n\n"
                    "Rien d'anxiogène : ce sont les mêmes gestes que pour "
                    "n'importe quel service en ligne, appliqués chez vous."
                ),
                bilan=(
                    "Vous connaissez votre IP publique et savez tester depuis "
                    "l'extérieur. Si vos services répondent en 4G, la box est "
                    "bien configurée — et les trois réflexes ci-dessus suffisent "
                    "à vivre sereinement avec un serveur exposé."
                ),
                commandes=(
                    Commande(
                        "curl -s https://api.ipify.org",
                        legende="Affiche l'IP publique vue depuis le serveur",
                    ),
                ),
            ),
        ),
    )


# Fiche presque entièrement manuelle : la commande `curl` a sa fixture générique et
# aucun `check`, donc passe au vert par exécution. Seule l'étape ddclient a un état :
# `command -v ddclient` échoue tant que le paquet n'est pas « installé » (orange),
# puis réussit une fois l'action jouée (vert) — même « fake à état » que le catalogue.
FAKE_ETAT: list[tuple[str, str]] = [
    (r"apt-get install -y ddclient", "ddclient_ok"),
]
FAKE_CHECKS: list[tuple[str, str]] = [
    (r"command -v ddclient", "ddclient_ok"),
]
