"""Fiche d'usage « Publier un service avec Pangolin ».

Pangolin réunit le reverse proxy HTTPS, l'authentification des ressources et
les tunnels d'accès privé. Il doit déjà avoir été installé, soit depuis le
parcours de mise en place des applications Docker, soit depuis le catalogue
avancé.

La fiche sépare volontairement les pages qui expliquent la logique technique
de celles qui décrivent les clics dans l'interface. Les libellés d'interface
sont ceux de la traduction française de Pangolin.
"""
from __future__ import annotations

from core.pangolin import BLUEPRINT_EXEMPLE
from core.parcours import BlocAColler, Commande, Etape, Parcours


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="usage_pangolin",
        titre="Publier un service sur Internet avec Pangolin",
        categorie="usage",
        description=(
            "### Publier un service avec Pangolin\n\n"
            "Vos conteneurs tournent, mais ils ne sont joignables qu'en "
            "`http://IP:port`, sans HTTPS et sans contrôle d'accès. "
            "**[Pangolin](lexique:reverse-proxy)** se place devant eux : un "
            "nom par service, un [certificat](lexique:certificat) automatique "
            "et, si vous le souhaitez, une authentification commune.\n\n"
            "La première partie explique **comment circulent les connexions**. "
            "La seconde donne le **parcours de clics**, avec les noms français "
            "affichés par Pangolin. L'exemple publie Glances, derrière "
            "l'authentification de Pangolin, mais la méthode est la même pour "
            "toute application web.\n\n"
            "Une seule exception : **Dockge ne se publie pas**. Il pilote tout le "
            "serveur, n'est dans aucune famille de réseau, et s'ouvre par "
            "l'application."
        ),
        etapes=(
            Etape(
                etape_id="comprendre_publication",
                titre="Comprendre ce que Pangolin publie",
                type="manuelle",
                section="Comprendre la logique technique",
                essentiel=(
                    "Une **ressource publique** associe une adresse web à un "
                    "service interne. Pangolin reçoit la connexion, termine le "
                    "HTTPS, vérifie éventuellement l'identité du visiteur, puis "
                    "transmet la requête au conteneur."
                ),
                explication=(
                    "Le trajet est : **navigateur → box → Traefik → contrôle "
                    "d'accès Pangolin → conteneur**. Traefik écoute sur 80 et "
                    "443, choisit la ressource grâce au nom demandé et gère son "
                    "[certificat](lexique:certificat). Pangolin décide si la "
                    "requête doit passer par une authentification.\n\n"
                    "Une ressource contient donc trois informations distinctes :\n\n"
                    "- son **adresse publique**, par exemple `glances.__DOMAINE__` ;\n"
                    "- sa **cible interne**, par exemple `glances:61208` ;\n"
                    "- sa **politique d'accès**, qui indique qui peut entrer.\n\n"
                    "Le nom public et la cible interne ne désignent pas le même "
                    "endroit. Le premier est résolu par le DNS sur Internet ; "
                    "la seconde est résolue dans le réseau Docker du serveur.\n\n"
                    "Dans cette installation, un **nœud local** indique que la "
                    "cible se trouve sur le même serveur que Pangolin. La cible "
                    "`glances:61208` utilise le nom du conteneur et son port interne. "
                    "Gerbil (qui porte Traefik) et Glances doivent donc partager un "
                    "réseau Docker : c'est la famille `supervision`. Gerbil rejoint "
                    "toutes les familles de réseaux, chaque application la sienne. "
                    "`localhost` désignerait Pangolin lui-même, et le port publié "
                    "sur l'hôte n'est pas utilisé."
                ),
                aller_plus_loin=(
                    "Pangolin assemble plusieurs composants : Traefik assure le "
                    "proxy et les certificats, le plugin Badger applique les "
                    "décisions d'accès, et Gerbil transporte les connexions des "
                    "tunnels. Cette intégration simplifie l'administration, mais "
                    "ces services deviennent aussi un même point de panne."
                ),
            ),
            Etape(
                etape_id="comprendre_authentification",
                titre="Comprendre la politique d'accès",
                type="manuelle",
                section="Comprendre la logique technique",
                essentiel=(
                    "La publication et l'autorisation sont deux réglages séparés. "
                    "Une ressource peut être publique, ou demander une connexion "
                    "Pangolin avant de laisser passer la requête."
                ),
                explication=(
                    "La **politique de ressource** regroupe les méthodes "
                    "d'authentification et les personnes autorisées. La méthode "
                    "**SSO de la plateforme** affiche la page de connexion de "
                    "Pangolin, puis contrôle les utilisateurs et les rôles.\n\n"
                    "Une politique **en ligne** appartient à une seule ressource. "
                    "Une politique **partagée** est réutilisable sur plusieurs "
                    "ressources : c'est le meilleur choix lorsque Glances, Uptime "
                    "Kuma et d'autres tableaux de bord doivent être réservés au "
                    "même groupe.\n\n"
                    "Le code confidentiel, le code PIN et la liste d'adresses "
                    "e-mail sont d'autres méthodes. Elles ne remplacent pas "
                    "automatiquement le SSO : plusieurs méthodes actives peuvent "
                    "offrir plusieurs façons de s'authentifier."
                ),
                aller_plus_loin=(
                    "Un service qui gère déjà correctement ses propres comptes "
                    "peut rester sans authentification Pangolin. Pour une interface "
                    "qui n'a **aucun** mot de passe, comme Glances, le SSO Pangolin "
                    "est obligatoire : sans lui, n'importe qui verrait l'état de "
                    "votre serveur. Pour une interface d'administration qui a ses "
                    "propres comptes (Uptime Kuma), il reste le choix prudent : "
                    "l'application n'est jamais présentée avant la connexion."
                ),
            ),
            Etape(
                etape_id="comprendre_acces_prive",
                titre="Distinguer un nœud d'un appareil utilisateur",
                type="manuelle",
                section="Comprendre la logique technique",
                optionnelle=True,
                essentiel=(
                    "Un **nœud** relie à Pangolin le réseau où vivent les services. "
                    "Un **client** relie l'ordinateur ou le téléphone d'une personne "
                    "aux ressources privées. Ce ne sont pas deux noms pour le même "
                    "tunnel."
                ),
                explication=(
                    "Installez **Newt** comme nœud lorsqu'un service tourne sur "
                    "une autre machine ou dans un autre réseau. Newt ouvre vers "
                    "Pangolin un tunnel sortant ; aucune nouvelle redirection de "
                    "port n'est nécessaire sur le routeur de ce réseau.\n\n"
                    "Installez un **client Pangolin** sur l'appareil d'une personne "
                    "lorsqu'elle doit atteindre des ressources privées. Le client "
                    "reçoit uniquement les routes autorisées par les rôles et les "
                    "politiques de l'organisation.\n\n"
                    "Une ressource publique comme `glances.__DOMAINE__` s'ouvre "
                    "directement dans le navigateur. Une ressource privée exige "
                    "d'abord la connexion du client."
                ),
            ),
            Etape(
                etape_id="prerequis_domaine",
                titre="Préparer le domaine et les entrées Internet",
                type="manuelle",
                section="Préparer la publication",
                essentiel=(
                    "Le nom public doit pointer vers l'IP publique du serveur, et "
                    "la box doit transmettre 80/TCP et 443/TCP vers celui-ci. Sans "
                    "ce chemin, Pangolin ne peut ni recevoir les visiteurs ni "
                    "obtenir le certificat."
                ),
                explication=(
                    "Chez votre registrar, dans **DNS** ou **Zone DNS**, créez "
                    "un enregistrement **A** pour le tableau de bord "
                    "(`pangolin.__DOMAINE__`) et pour le service "
                    "(`glances.__DOMAINE__`). Vous pouvez aussi utiliser un "
                    "enregistrement générique `*.__DOMAINE__`. Sa valeur est "
                    "l'IP publique de votre box. Ajoutez un **AAAA** si vous "
                    "publiez également en IPv6.\n\n"
                    "Sur la box, redirigez **80/TCP et 443/TCP** vers l'adresse "
                    "locale du serveur. Le port 80 sert notamment à la validation "
                    "Let's Encrypt ; le port 443 transporte les visites HTTPS.\n\n"
                    "Si votre IP résidentielle change, configurez un "
                    "[DNS dynamique](lexique:ddns). Si votre accès est derrière "
                    "un [CGNAT](lexique:cgnat), une redirection entrante classique "
                    "ne peut pas atteindre votre box."
                ),
                aller_plus_loin=(
                    "Le tableau de bord de Pangolin est lui-même publié par "
                    "Traefik. Vérifiez d'abord que "
                    "`https://pangolin.__DOMAINE__` s'ouvre avec un certificat "
                    "valide avant d'ajouter d'autres ressources."
                ),
            ),
            Etape(
                etape_id="verifier_dns",
                titre="Vérifier le DNS avant de cliquer",
                type="commandes",
                section="Préparer la publication",
                essentiel=(
                    "Le nom du service et l'IP publique réellement vue depuis le "
                    "serveur doivent désigner la même adresse. Cette vérification "
                    "écarte la cause la plus fréquente d'échec du certificat."
                ),
                explication=(
                    "Remplacez `glances.__DOMAINE__` par le nom que vous allez "
                    "publier. La première commande demande au DNS où pointe ce "
                    "nom ; la seconde affiche votre IP publique. Comparez les "
                    "deux résultats.\n\n"
                    "S'ils diffèrent, corrigez l'enregistrement DNS ou attendez sa "
                    "propagation avant de créer la ressource."
                ),
                aide_echec=(
                    "Vérifiez l'enregistrement A ou l'enregistrement générique "
                    "chez votre registrar. Si l'adresse WAN indiquée par la box "
                    "appartient à `100.64.0.0/10`, demandez à votre opérateur si "
                    "votre accès est placé derrière un CGNAT."
                ),
                bilan=(
                    "Le nom et l'IP publique concordent : Pangolin pourra recevoir "
                    "la demande et obtenir le certificat."
                ),
                commandes=(
                    Commande(
                        "getent hosts glances.__DOMAINE__",
                        legende="Affiche l'IP associée au nom du service",
                    ),
                    Commande(
                        "curl -s https://api.ipify.org",
                        legende="Affiche l'IP publique vue depuis le serveur",
                    ),
                ),
            ),
            Etape(
                etape_id="creer_ressource",
                titre="Créer le nœud local et la ressource Glances",
                type="manuelle",
                section="Cliquer dans Pangolin",
                essentiel=(
                    "Créez d'abord, si nécessaire, le nœud local qui représente "
                    "ce serveur. Créez ensuite une ressource publique HTTP vers "
                    "`glances:61208`."
                ),
                explication=(
                    "Ouvrez `https://pangolin.__DOMAINE__`. Si aucun nœud local "
                    "n'existe encore :\n\n"
                    "1. ouvrez **Nœuds → Ajouter un nœud** ;\n"
                    "2. saisissez le **Nom** `Serveur local` ;\n"
                    "3. choisissez **Locale**, décrit comme « Ressources locales "
                    "seulement. Pas de tunneling. » ;\n"
                    "4. cliquez sur **Créer un nœud**.\n\n"
                    "Créez maintenant la ressource :\n\n"
                    "1. ouvrez **Ressource → Publique** ;\n"
                    "2. cliquez sur **Ajouter une ressource** ;\n"
                    "3. dans **Général**, saisissez le **Nom** `Glances` et "
                    "choisissez le type web **HTTP** ;\n"
                    "4. dans les **Paramètres HTTPS**, saisissez le "
                    "**Sous-domaine** `glances` et choisissez votre **Domaine "
                    "racine** ;\n"
                    "5. sélectionnez le nœud `Serveur local`, puis terminez avec "
                    "**Créer une ressource**.\n\n"
                    "Sur la ressource créée, ouvrez **Configuration des cibles** "
                    "et cliquez sur **Ajouter une cible**. Remplissez :\n\n"
                    "- **Hôte** ou **Nom d'hôte/IP** : `glances` ;\n"
                    "- **Port** : `61208` ;\n"
                    "- **Méthode** : `http` ;\n"
                    "- **Nœud** : `Serveur local`, si ce choix est encore affiché.\n\n"
                    "Cliquez sur **Ajouter une cible**, puis sur **Enregistrer les "
                    "paramètres** si Pangolin présente un second bouton.\n\n"
                    "**Activez l'authentification avant de partir** (étape "
                    "suivante) : tant qu'elle n'est pas en place, Glances, qui n'a "
                    "pas de mot de passe, est visible de tous."
                ),
                aller_plus_loin=(
                    "Pour une autre application, le principe est le même : son "
                    "service doit être dans une famille de réseau (`networks:` "
                    "de son `compose.yaml`, déclarée en bas avec `external: "
                    "true`). Les applications installées par cette application y "
                    "sont déjà ; Gerbil les rejoint toutes."
                ),
                aide_echec=(
                    "Si le type local n'est pas proposé, vérifiez que le nœud "
                    "Pangolin auto-hébergé est connecté. Une erreur 502, 504 ou "
                    "« Gateway Timeout » signifie ensuite que l'hôte, le port "
                    "ou le réseau est faux. "
                    "`sudo docker network inspect supervision` doit lister "
                    "`gerbil` et `glances`. Pour une autre application, "
                    "inspectez sa famille de la même façon."
                ),
                bilan=(
                    "La ressource publique connaît maintenant son domaine et sa "
                    "cible interne."
                ),
            ),
            Etape(
                etape_id="proteger_ressource",
                titre="Activer l'authentification sur la ressource",
                type="manuelle",
                section="Cliquer dans Pangolin",
                requiert=("creer_ressource",),
                essentiel=(
                    "Activez le **SSO de la plateforme** et limitez l'accès aux "
                    "utilisateurs ou rôles qui doivent consulter Glances."
                ),
                explication=(
                    "Ouvrez la ressource `Glances`, puis :\n\n"
                    "1. ouvrez **Authentification** ;\n"
                    "2. dans **Politique d'accès à la ressource**, gardez une "
                    "**Politique de ressource en ligne** pour ce premier essai, "
                    "ou choisissez une politique partagée déjà créée ;\n"
                    "3. dans **Méthodes d'authentification**, ajoutez ou ouvrez "
                    "**SSO de la plateforme** ;\n"
                    "4. placez cette méthode sur **Actif** ;\n"
                    "5. dans **Utilisateurs** et **Rôles**, autorisez seulement "
                    "les comptes voulus ;\n"
                    "6. cliquez sur **Enregistrer les paramètres**.\n\n"
                    "Pour inviter quelqu'un, ouvrez **Contrôle d'accès → "
                    "Invitations** dans la barre latérale. L'inscription libre "
                    "reste fermée : la personne doit utiliser le lien d'invitation."
                ),
                aller_plus_loin=(
                    "Pour réutiliser exactement le même accès, ouvrez "
                    "**Ressource → Politiques partagées**, cliquez sur **Ajouter "
                    "une politique**, configurez le SSO, les utilisateurs et les "
                    "rôles, puis sélectionnez cette politique dans chaque ressource."
                ),
                aide_echec=(
                    "Si la connexion tourne en boucle, vérifiez d'abord le cadenas "
                    "sur `https://pangolin.__DOMAINE__` et sur l'adresse du "
                    "service. Un certificat invalide peut empêcher le navigateur "
                    "de conserver correctement la session."
                ),
                bilan="Glances exige maintenant une identité autorisée.",
            ),
            Etape(
                etape_id="appliquer_config",
                titre="Créer la même ressource avec une Config (optionnel)",
                type="manuelle",
                section="Cliquer dans Pangolin",
                optionnelle=True,
                essentiel=(
                    "Une **Config** décrit en YAML les mêmes réglages que les "
                    "formulaires. Utilisez-la pour reproduire plusieurs ressources "
                    "ou conserver un modèle lisible."
                ),
                explication=(
                    "Si vous avez déjà créé `Glances` à la main, ne réappliquez pas "
                    "l'exemple sans supprimer ou renommer la ressource : les deux "
                    "décrivent le même domaine.\n\n"
                    "Pour utiliser le bloc ci-dessous :\n\n"
                    "1. ouvrez **Gérer → Configs** ;\n"
                    "2. cliquez sur **Ajouter une Config** ;\n"
                    "3. remplacez `votre-identifiant-de-noeud` par l'identifiant "
                    "du nœud local, partout où vous décommentez une ressource ;\n"
                    "4. collez le YAML dans le champ de contenu ;\n"
                    "5. cliquez sur **Créer une Config** et contrôlez le résultat."
                ),
                aller_plus_loin=(
                    "Une Config appliquée depuis l'interface est une opération "
                    "ponctuelle. Si un fichier suivi par Newt devient ensuite la "
                    "source de vérité, ses applications futures peuvent écraser "
                    "des modifications faites dans le tableau de bord."
                ),
                aide_echec=(
                    "« Target site is required » signifie que l'identifiant du "
                    "nœud manque ou ne correspond pas. Une erreur de domaine peut "
                    "aussi signaler qu'une ressource portant déjà ce domaine existe."
                ),
                blocs=(
                    BlocAColler(
                        titre="config-glances.yml",
                        destination="Pangolin > Gérer > Configs > Ajouter une Config",
                        langage="yaml",
                        contenu=BLUEPRINT_EXEMPLE,
                        explication=(
                            "Publie `glances.__DOMAINE__` vers `glances:61208` et "
                            "active la connexion Pangolin. Les variantes commentées "
                            "servent de modèles pour d'autres applications."
                        ),
                    ),
                ),
            ),
            Etape(
                etape_id="configurer_acces_prive",
                titre="Configurer un accès privé (optionnel)",
                type="manuelle",
                section="Cliquer dans Pangolin",
                optionnelle=True,
                essentiel=(
                    "Créez un nœud Newt pour relier un autre réseau ; créez un "
                    "client pour relier l'appareil d'une personne."
                ),
                explication=(
                    "**Pour un service situé sur une autre machine ou dans un "
                    "autre réseau :** ouvrez **Nœuds → Ajouter un nœud**, donnez "
                    "un nom au nœud et choisissez **Site Newt (Recommandé)**. "
                    "Cliquez sur **Créer un nœud**, puis exécutez sur la machine "
                    "distante la commande d'installation Newt affichée par "
                    "Pangolin. Créez ensuite la ressource en sélectionnant ce nœud.\n\n"
                    "**Pour l'appareil d'une personne :** ouvrez **Clients → "
                    "Périphériques utilisateur**, puis cliquez sur **Créer un "
                    "client**. Associez-le à l'utilisateur concerné et suivez les "
                    "instructions d'installation affichées pour son système. "
                    "Attribuez enfin à cet utilisateur ou à son rôle les ressources "
                    "privées autorisées."
                ),
                aller_plus_loin=(
                    "Cet accès privé donne accès à vos propres ressources ; il ne "
                    "masque pas toute la navigation Internet comme le ferait un "
                    "service VPN commercial."
                ),
            ),
            Etape(
                etape_id="finaliser_publication",
                titre="Vérifier la publication",
                type="manuelle",
                section="Finaliser et vérifier",
                requiert=("creer_ressource",),
                essentiel=(
                    "Vérifiez dans une fenêtre privée que Pangolin protège bien "
                    "Glances. Il n'y a pas de port direct à retirer : celui de "
                    "Glances n'écoute que sur le serveur."
                ),
                explication=(
                    "Ouvrez `https://glances.__DOMAINE__` dans une fenêtre privée. "
                    "Le navigateur doit afficher un certificat valide, la page de "
                    "connexion Pangolin, puis Glances après la connexion d'un compte "
                    "autorisé. Vérifiez aussi qu'un compte non autorisé est refusé.\n\n"
                    "Si le domaine ne répond pas, revérifiez le DNS et les "
                    "redirections 80/443. Si Pangolin répond mais affiche 502 ou "
                    "504, revérifiez la cible et la famille de réseau. Si Glances "
                    "s'ouvre sans connexion, revérifiez la politique et l'état "
                    "**Actif** du SSO de la plateforme.\n\n"
                    "**Le port `127.0.0.1:61208` du compose reste en place** : "
                    "il n'écoute que sur le serveur, personne ne peut s'en servir "
                    "pour contourner Pangolin, et c'est par lui que l'application "
                    "ouvre Glances par SSH. Pour une application qui publierait "
                    "encore un port sur toutes les adresses (`- 8080:8080`), "
                    "retirez en revanche cette ligne sous `ports:` dans Dockge, "
                    "puis redéployez : sinon on pourrait contourner Pangolin.\n\n"
                    "Ne retirez pas les ports **80, 443, 51820 et 21820** de la "
                    "pile Pangolin : ils servent au proxy HTTPS et aux tunnels."
                ),
                aller_plus_loin=(
                    "Dans `sudo docker ps`, la colonne PORTS ne doit afficher "
                    "aucune liaison `0.0.0.0:…` pour une application publiée par "
                    "Pangolin : seulement `127.0.0.1:…`, ou rien. Le port interne "
                    "reste accessible aux conteneurs de sa famille de réseau, et "
                    "à Gerbil."
                ),
                aide_echec=(
                    "Si le service ne répond plus après un retrait de port, lancez "
                    "`sudo docker network inspect <famille>` (par exemple "
                    "`supervision`) et vérifiez que `gerbil` et l'application "
                    "sont tous les deux présents."
                ),
                bilan=(
                    "Glances est publié en HTTPS et protégé par la politique "
                    "choisie. Son port n'écoute que sur le serveur : les visiteurs "
                    "ne peuvent pas contourner Pangolin."
                ),
            ),
        ),
    )


# Les étapes passent au vert par exécution (commandes) ou par « C'est fait »
# (actions manuelles). Aucune vérification d'état supplémentaire n'est simulée.
FAKE_ETAT: list[tuple[str, str]] = []
FAKE_CHECKS: list[tuple[str, str]] = []
