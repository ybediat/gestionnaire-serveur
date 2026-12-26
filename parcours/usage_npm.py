"""parcours/usage_npm.py — fiche d'usage « Publier un service avec NPM » (brique 25).

Une **fiche d'usage** est un parcours de catégorie « usage » : mêmes moteur et page
que les parcours d'installation (briques 12/34), mais ses étapes sont surtout
`manuelle` (« va dans l'interface web, clique ici »), ponctuellement `commandes`
(vérifier une résolution DNS, refermer un port). Voir `parcours/demo.py` pour le
format complet des champs.

NPM (Nginx Proxy Manager) est installé par le parcours 14 ; sans reverse proxy il
ne sert à rien. C'est la fiche la plus utile du lot.
"""
from __future__ import annotations

from core.parcours import Commande, Etape, Parcours, bloc_ouvrir_par_l_appli


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="usage_npm",
        titre="Publier un service sur Internet avec NPM",
        categorie="usage",
        description=(
            "### Publier un service avec NPM\n\n"
            "Vos applications tournent, mais aucune n'est encore joignable depuis "
            "Internet, et aucune ne parle HTTPS. Cette fiche vous fait mettre **Nginx "
            "Proxy Manager** (NPM) devant eux : un nom par service, un "
            "[certificat](lexique:certificat) automatique, un seul point d'entrée.\n\n"
            "Comptez cinq minutes de lecture. Les étapes « web » se font dans "
            "l'interface d'administration de NPM, que l'application ouvre pour "
            "vous par sa connexion SSH ; une étape propose deux commandes de "
            "vérification que vous pouvez lancer d'ici."
        ),
        etapes=(
            # ── 1 ──────────────────────────────────────────────────────────
            Etape(
                etape_id="pourquoi_proxy",
                titre="Pourquoi un reverse proxy ?",
                type="manuelle",
                section="Comprendre",
                essentiel=(
                    "Un [reverse proxy](lexique:reverse-proxy) est le portier de vos "
                    "services web : il reçoit toutes les connexions sur les ports 80 "
                    "et 443, et les aiguille vers le bon conteneur selon le nom de "
                    "domaine demandé."
                ),
                explication=(
                    "**Sans NPM**, chaque service vit sur un port qu'il faut retenir "
                    "(`:8080`, `:9000`…), sans HTTPS : tout circule en clair, et le "
                    "moindre partage de lien devient pénible.\n\n"
                    "**Avec NPM**, vous donnez un nom à chaque service "
                    "(`cloud.__DOMAINE__`, `photos.__DOMAINE__`), NPM obtient et "
                    "renouvelle seul le [certificat](lexique:certificat), et tout "
                    "entre par un point unique (80/443).\n\n"
                    "Le chemin d'une requête devient : "
                    "**navigateur → box → NPM → conteneur**. C'est ce schéma que les "
                    "étapes suivantes mettent en place, de la gauche vers la droite."
                ),
                aller_plus_loin=(
                    "NPM n'est qu'une interface web au-dessus de *nginx* et du client "
                    "*Let's Encrypt*. Tout ce qu'il fait, on pourrait l'écrire à la "
                    "main dans des fichiers de configuration ; l'intérêt est qu'il "
                    "rend les cas courants (un domaine → un conteneur, avec HTTPS) "
                    "faisables en trois champs, sans éditer un seul fichier."
                ),
            ),
            # ── 2 ──────────────────────────────────────────────────────────
            Etape(
                etape_id="nom_domaine",
                titre="Avoir un nom de domaine",
                type="manuelle",
                section="Comprendre",
                essentiel=(
                    "Il faut un [nom de domaine](lexique:nom-de-domaine) qui pointe "
                    "vers votre IP publique. Sans lui, aucun "
                    "[certificat](lexique:certificat) ne peut être délivré : c'est un "
                    "prérequis, pas une option."
                ),
                explication=(
                    "Un nom de domaine se loue quelques euros par an chez un "
                    "registrar. Chez lui, dans la section « DNS » ou « Zone DNS », "
                    "vous ajoutez un enregistrement de type **A** : dans le champ "
                    "« nom » / « hôte », le sous-domaine voulu (ou `@` pour le "
                    "domaine nu) ; dans « valeur » / « cible », l'**IP publique** de "
                    "votre box — celle que renvoie `curl https://api.ipify.org` "
                    "(étape suivante). Ajoutez un **AAAA** de la même façon si vous "
                    "disposez d'IPv6.\n\n"
                    "Problème : une IP résidentielle **change** avec le temps. La "
                    "réponse est le [DNS dynamique](lexique:ddns), traité dans la "
                    "fiche « accès depuis Internet ».\n\n"
                    "**Alternative gratuite :** de nombreux fournisseurs de DDNS "
                    "offrent un sous-domaine (`monserveur.duckdns.org` et "
                    "similaires) qui suit votre IP tout seul — parfait pour débuter."
                ),
            ),
            # ── 3 (commandes) ─────────────────────────────────────────────
            Etape(
                etape_id="verifier_dns",
                titre="Vérifier que le nom pointe bien ici",
                type="commandes",
                section="Vérifier avant de configurer",
                essentiel=(
                    "Avant de créer quoi que ce soit dans NPM, on s'assure que le nom "
                    "de domaine résout bien vers **votre** IP publique. Cette "
                    "vérification évite l'écrasante majorité des échecs de certificat."
                ),
                explication=(
                    "La première commande demande au [DNS](lexique:dns) vers quelle IP "
                    "pointe votre nom ; la seconde affiche l'IP publique réellement "
                    "vue depuis le serveur. **Les deux doivent être identiques.**\n\n"
                    "Si elles diffèrent : l'enregistrement DNS est faux, ou pas "
                    "encore *propagé* (patientez), ou vous êtes derrière un "
                    "[CGNAT](lexique:cgnat) (l'IP publique ne vous appartient pas). "
                    "Remplacez `votre-domaine.fr` par votre vrai nom avant de lancer."
                ),
                aide_echec=(
                    "Les deux IP diffèrent ? Vérifiez l'enregistrement A chez votre "
                    "registrar, laissez le temps à la propagation DNS, et confirmez "
                    "que vous n'êtes pas en [CGNAT](lexique:cgnat) "
                    "(IP en `100.64.x.x`)."
                ),
                bilan=(
                    "Le nom de domaine et l'IP publique concordent : le terrain est "
                    "prêt, Let's Encrypt pourra valider le certificat à l'étape 5."
                ),
                commandes=(
                    Commande(
                        "getent hosts votre-domaine.fr",
                        legende="Affiche l'IP vers laquelle pointe le nom de domaine",
                    ),
                    Commande(
                        "curl -s https://api.ipify.org",
                        legende="Affiche l'IP publique vue depuis le serveur",
                    ),
                ),
            ),
            # ── 4 ──────────────────────────────────────────────────────────
            Etape(
                etape_id="creer_hote_proxy",
                titre="Créer l'hôte proxy dans NPM",
                type="manuelle",
                section="Configurer NPM",
                essentiel=(
                    "Dans l'interface d'administration de NPM, un « Proxy Host » "
                    "relie un nom de domaine au conteneur qui répond derrière."
                ),
                explication=(
                    bloc_ouvrir_par_l_appli("nginx-proxy-manager", 81, "Nginx Proxy Manager")
                    + "\n\n"
                    "Ouvrez **Hosts → Proxy Hosts → Add Proxy Host** et remplissez :\n\n"
                    "- **Domain Names** : le nom voulu (`cloud.__DOMAINE__`) ;\n"
                    "- **Scheme** : `http` (NPM parle en clair au conteneur, sur le "
                    "réseau interne — le HTTPS s'arrête à NPM) ;\n"
                    "- **Forward Hostname** : le **nom du conteneur**, surtout pas "
                    "`localhost`. NPM et la cible doivent partager un réseau Docker ; "
                    "sur ce réseau, un conteneur s'atteint par son nom ;\n"
                    "- **Forward Port** : le port **interne** du conteneur — le "
                    "nombre de **droite** dans `hôte:conteneur` (`8080:80` → `80`), "
                    "ou la valeur unique d'un `expose:`. Surtout pas le port publié, "
                    "celui de **gauche**.\n\n"
                    "Cochez **Block Common Exploits** au passage, puis **Save**.\n\n"
                    "**Prérequis : NPM et le service sur le même réseau.** Pour que "
                    "*Forward Hostname* trouve le conteneur par son nom, les deux "
                    "doivent partager un même [réseau Docker](lexique:reseau-docker). "
                    "Ici, ce sont les **familles de réseaux** (`fichiers`, "
                    "`bureautique`, `medias`, `web`, `coffre`, `mail`, "
                    "`supervision`), créées au début du parcours Docker : NPM les "
                    "a toutes rejointes, chaque application rejoint la sienne. Les "
                    "applications installées par cette application y sont déjà. "
                    "Pour une autre, dans le `compose.yaml` du service à "
                    "publier, on **ajoute** ce réseau sous `networks:` **et** on le "
                    "déclare tout en bas comme `external: true` (« ce réseau existe "
                    "déjà, ne le recrée pas »), puis on redéploie. C'est ce réseau — "
                    "et non un port publié — qui permet à NPM d'atteindre le "
                    "conteneur."
                ),
                aller_plus_loin=(
                    "« Forward Hostname = nom du conteneur » surprend souvent. Docker "
                    "fournit un DNS interne : sur un réseau partagé, `nextcloud` "
                    "résout vers l'IP du conteneur Nextcloud. `localhost`, lui, "
                    "désignerait NPM lui-même — d'où l'erreur classique « 502 Bad "
                    "Gateway ». Si le service refuse la connexion, vérifiez d'abord "
                    "que les deux conteneurs sont bien sur le même réseau Docker "
                    "(`docker network inspect <famille>` doit lister les deux).\n\n"
                    "**Exception : un conteneur en `network_mode: host`** (rare ; "
                    "Glances ne l'est pas dans ce parcours) n'a pas de réseau à "
                    "lui — il ne peut donc **jamais** "
                    "rejoindre un réseau Docker partagé, quoi qu'on fasse dans son "
                    "compose. Viser son nom donne la même erreur « Could not resolve "
                    "host ». Dans ce cas, *Forward Hostname* doit être l'**IP locale "
                    "du serveur** (celle utilisée en SSH), ou `host.docker.internal` "
                    "si le compose de NPM déclare "
                    "`extra_hosts: [\"host.docker.internal:host-gateway\"]`."
                ),
            ),
            # ── 5 ──────────────────────────────────────────────────────────
            Etape(
                etape_id="certificat",
                titre="Demander le certificat HTTPS",
                type="manuelle",
                section="Configurer NPM",
                essentiel=(
                    "L'onglet **SSL** du même hôte obtient un "
                    "[certificat](lexique:certificat) Let's Encrypt gratuit et le "
                    "renouvelle tout seul."
                ),
                explication=(
                    "Dans l'hôte que vous venez de créer, onglet **SSL** :\n\n"
                    "- **SSL Certificate → Request a new SSL Certificate** ;\n"
                    "- cochez **Force SSL** (redirige le HTTP vers le HTTPS) et "
                    "**HTTP/2** ;\n"
                    "- acceptez les conditions de Let's Encrypt, puis **Save**.\n\n"
                    "Pour valider, Let's Encrypt vient **frapper le port 80 depuis "
                    "Internet**. Si ce port n'est pas redirigé par la box vers le "
                    "serveur, la demande échoue — c'est le point traité dans la fiche "
                    "« accès depuis Internet ». Le renouvellement, ensuite, est "
                    "automatique : vous n'y toucherez plus."
                ),
                aide_echec=(
                    "Échec de la demande de certificat ? Dans l'ordre : le "
                    "[DNS](lexique:dns) ne pointe pas ici (étape 3), le port 80 n'est "
                    "pas redirigé vers le serveur, ou le nom de domaine est mal "
                    "orthographié dans NPM."
                ),
            ),
            # ── 6 (manuelle, optionnelle) ─────────────────────────────────
            Etape(
                etape_id="refermer_port",
                titre="Ne plus publier le port direct (optionnel)",
                type="manuelle",
                section="Refermer derrière soi",
                optionnelle=True,
                essentiel=(
                    "Une fois le service joignable via NPM en HTTPS, son port direct "
                    "(`:8080`…) n'a plus de raison d'être publié. On le retire **dans "
                    "le `compose.yaml` du service** — pas dans le "
                    "[pare-feu](lexique:pare-feu), qui n'a aucune prise dessus."
                ),
                explication=(
                    "Laisser le port direct publié, c'est garder une porte sans "
                    "serrure à côté de la porte blindée : on pourrait joindre le "
                    "service en `http://IP:8080`, sans HTTPS, en contournant NPM.\n\n"
                    "**Pourquoi pas `ufw` ?** Un port publié par Docker "
                    "(`ports: 8080:80` dans le compose) est ouvert par Docker "
                    "**au-dessus d'[ufw](lexique:ufw)** : une règle de pare-feu ne le "
                    "referme pas — elle n'a d'ailleurs souvent jamais existé. Le seul "
                    "endroit qui commande ce port, c'est le **compose**.\n\n"
                    "**Le bon geste, dans Dockge :** ouvrez le `compose.yaml` du "
                    "service, **supprimez la ligne du port direct sous `ports:`** (ou "
                    "liez-la à la seule boucle locale : `127.0.0.1:8080:80`), puis "
                    "redéployez. NPM continue de joindre le "
                    "[conteneur](lexique:conteneur) **par son nom** sur le réseau "
                    "Docker partagé : il n'a jamais eu besoin d'un port publié sur "
                    "l'hôte.\n\n"
                    "Ne touchez pas à 80 ni 443 (ce sont eux qui font vivre NPM) : on "
                    "ne retire que le port **direct** du service."
                ),
                aller_plus_loin=(
                    "L'état vraiment propre, une fois NPM devant, c'est **plus aucun "
                    "port de service publié sur l'hôte** — seul NPM expose 80/443. Il "
                    "n'y a alors plus de port direct à « fermer » : il n'existe plus. "
                    "Pour contrôler, la colonne PORTS de `docker ps` ne doit plus "
                    "afficher de `0.0.0.0:8080->…` pour ce service."
                ),
                aide_echec=(
                    "Le service ne répond plus **du tout** après le retrait du "
                    "`ports:` ? Vérifiez que NPM et lui partagent bien le même réseau "
                    "Docker (étape « créer l'hôte proxy ») : c'est ce réseau, et non "
                    "le port publié, qui permet à NPM de l'atteindre."
                ),
                bilan=(
                    "Le port direct n'est plus publié : le service n'est joignable "
                    "qu'à travers NPM, en HTTPS. C'est exactement l'état recherché."
                ),
            ),
            # ── 7 ──────────────────────────────────────────────────────────
            Etape(
                etape_id="verifier_navigateur",
                titre="Vérifier dans le navigateur",
                type="manuelle",
                section="Refermer derrière soi",
                essentiel=(
                    "Ouvrez `https://votre-domaine.fr` : le service doit s'afficher, "
                    "avec le cadenas du HTTPS."
                ),
                explication=(
                    "Le cadenas confirme que le [certificat](lexique:certificat) est "
                    "en place et la connexion chiffrée. Bravo : votre service est "
                    "publié proprement.\n\n"
                    "**Si ça ne marche pas**, les trois causes par ordre de "
                    "fréquence :\n\n"
                    "1. le [DNS](lexique:dns) n'est pas encore propagé (patientez, "
                    "re-testez avec l'étape 3) ;\n"
                    "2. le port 80 n'est pas redirigé par la box vers le serveur "
                    "(fiche « accès depuis Internet ») ;\n"
                    "3. le **Forward Hostname** ou le **Forward Port** de NPM est "
                    "faux (étape 4)."
                ),
            ),
        ),
    )


# Fiche surtout manuelle : les seules commandes (getent, curl) ont
# une fixture dans `core/fake_fixtures.py`. Aucune n'a de `check`, donc aucun
# marqueur d'état à simuler — les étapes passent au vert par exécution (commandes)
# ou par « C'est fait » (manuelles).
FAKE_ETAT: list[tuple[str, str]] = []
FAKE_CHECKS: list[tuple[str, str]] = []
