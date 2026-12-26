"""core/kuma.py — supervision Uptime Kuma via AutoKuma (brique 65).

Fonctions pures (aucun Qt, aucune commande exécutée ici) : construction des
fichiers de moniteurs statiques qu'AutoKuma lit dans son dossier `monitors/`
(mode `AUTOKUMA__FILES__ENABLED=true`, JAMAIS `AUTOKUMA__DOCKER__ENABLED` —
voir la brique 65, décision « Mode fichiers, jamais docker.sock ») et du bloc
de battement de cœur ajouté au script de sauvegarde automatique (brique 15,
`modules/planificateur.generer_script`).

**Pas d'association domaine NPM → conteneur.** `core.npm_domaines.
extraire_domaines` ne donne qu'une liste plate de `server_name`, sans lien
vers le conteneur d'origine (NPM ne l'expose pas dans ses fichiers de conf de
façon exploitable) : viser le domaine public depuis un moniteur, en plus,
retomberait dans le *NAT hairpinning* que la brique 65 écarte explicitement
(Kuma interroge depuis le serveur lui-même). Le nom affiché de chaque moniteur
est donc le nom du conteneur (`ContainerInfo.name`), déjà lisible (`dockge`,
`sftpgo`…) et toujours disponible sans dépendre de NPM.

**Un seul champ de config, `kuma_push_url`** (pas deux) : l'URL complète du
moniteur Push (`http://<hôte>:3001/api/push/<jeton>`), sans sa chaîne de
requête. Que cette valeur vienne de l'action `generer_moniteurs_kuma` ou d'un
copier-coller manuel depuis l'interface de Kuma (repli si `push_token` ne
s'avère pas réglable par un fichier statique — voir « À valider » de la
brique 65), le reste de l'appli n'a besoin de rien de plus.
"""
from __future__ import annotations

import ipaddress
import json
import os
import posixpath
import re
import shlex
from urllib.parse import urlsplit, urlunsplit

from core.docker_api import ContainerInfo, extract_web_ports
from core.reseaux import NOMS_FAMILLES

# Conteneurs jamais surveillés : AutoKuma lui-même (aucun port, rien à
# vérifier) et Uptime Kuma (se surveiller soi-même ne sert à rien — si Kuma
# est mort, aucun moniteur qu'il héberge ne peut de toute façon alerter).
CONTENEURS_EXCLUS = frozenset({"autokuma", "uptime-kuma"})

_SLUG_RE = re.compile(r"[^a-z0-9]+")

# Port d'Uptime Kuma sur le serveur, fixé par le compose du parcours Docker
# (`127.0.0.1:3001:3001`), et noms qui désignent « cette machine-ci » dans une
# URL collée depuis le navigateur (voir `normaliser_url_push`).
PORT_KUMA = 3001
_HOTES_LOCAUX = frozenset({"localhost", "127.0.0.1", "::1"})

# Publication liée à la boucle locale de l'HÔTE, dans un segment de la colonne
# `Ports` de `docker ps` : « 127.0.0.1:8081->80/tcp », « [::1]:8081->80/tcp ».
# Tout le bloc 127.0.0.0/8 compte (127.0.0.1 en pratique, mais rien n'oblige).
_RE_BOUCLE_LOCALE = re.compile(r"(?:^|\s)(?:127\.\d{1,3}\.\d{1,3}\.\d{1,3}|\[?::1\]?):\d")


def nom_fichier(identifiant: str) -> str:
    """Slug sûr pour un nom de fichier `.json` — c'est l'identifiant AutoKuma
    (`AUTOKUMA__STATIC_MONITORS` : le nom de fichier sans extension).

    Minuscules, non-alphanumérique → tiret, tirets de bord retirés. Jamais
    vide (`"moniteur"` par défaut) : un fichier sans nom casserait l'écriture.
    """
    base = _SLUG_RE.sub("-", (identifiant or "").lower()).strip("-")
    return base or "moniteur"


def moniteur_http(nom: str, url: str, *, interval: int = 60) -> str:
    """Contenu JSON d'un moniteur HTTP statique AutoKuma."""
    donnees = {
        "type": "http",
        "name": nom,
        "url": url,
        "interval": interval,
        "max_retries": 3,
    }
    return json.dumps(donnees, indent=2, ensure_ascii=False) + "\n"


def moniteur_push(nom: str, token: str, *, interval: int = 3600) -> str:
    """Contenu JSON d'un moniteur Push statique AutoKuma (battement de cœur).

    `interval` (défaut 1 h) est la fenêtre de tolérance avant alerte — plus
    large qu'un moniteur HTTP : la sauvegarde ne pousse qu'une fois par jour,
    voir la fréquence réelle réglée dans `modules/planificateur.py`.
    """
    donnees = {
        "type": "push",
        "name": nom,
        "interval": interval,
        "max_retries": 0,
        "push_token": token,
    }
    return json.dumps(donnees, indent=2, ensure_ascii=False) + "\n"


def ports_joignables(ports_str: str) -> list[tuple[int, int]]:
    """`(port hôte, port conteneur)` publiés sur une adresse joignable depuis
    un AUTRE conteneur — les publications sur la seule boucle locale sautent.

    `core.docker_api.extract_web_ports` jette l'adresse de publication et ne
    garde que les numéros : `127.0.0.1:8081->80/tcp` y devient `(8081, 80)`,
    indiscernable d'un `0.0.0.0:8081->80/tcp`. La différence est pourtant
    entière ici — un port lié à la boucle locale de l'hôte n'est PAS joignable
    depuis le conteneur d'Uptime Kuma, et le moniteur serait rouge à vie.

    On filtre donc la chaîne AVANT de la confier à `extract_web_ports` :
    découpage sur les virgules (le séparateur de `docker ps`), rejet des
    segments liés à `127.x` / `[::1]`, puis recollage. Les plages de ports et
    les doublons IPv4/IPv6 restent traités par la fonction d'origine, déjà
    testée — on ne réécrit pas ce qui marche.
    """
    texte = (ports_str or "").strip()
    if not texte:
        return []
    gardes = [
        segment for segment in texte.split(",")
        if not _RE_BOUCLE_LOCALE.search(segment)
    ]
    return extract_web_ports(",".join(gardes))


def moniteurs_depuis_conteneurs(
    containers: list[ContainerInfo], *, hote: str
) -> dict[str, str]:
    """`{nom_de_fichier: contenu_json}` — un moniteur HTTP par conteneur qui
    publie un port, visant le SERVEUR sur son réseau local
    (`http://<hôte LAN>:<port publié>`), jamais l'URL publique.

    **Pourquoi l'IP LAN et pas le nom du conteneur.** La première version
    visait `http://<conteneur>:<port_interne>` — élégant, mais faux dès qu'on
    sort du parcours 14 : ce nom ne se résout que depuis un réseau Docker que
    Kuma PARTAGE. Kuma vit dans les familles de réseaux ; les entrées du Catalogue qui ne
    déclarent aucun bloc `networks:` (pgAdmin, Adminer…) atterrissent sur le
    bridge par défaut de leur propre stack. Le moniteur généré pour elles ne
    pouvait donc jamais répondre — et l'étape invite justement à se rejouer
    après une installation depuis le Catalogue. Un moniteur rouge à vie est
    pire que pas de moniteur : il apprend à ignorer les alertes.

    L'adresse LAN du serveur, elle, est joignable depuis n'importe quel
    conteneur, quel que soit son réseau, et ce n'est pas l'adresse publique :
    aucun *NAT hairpinning* en vue (la raison d'être du choix d'origine).

    Deux exclusions, pour la même raison de fond — mieux vaut aucun moniteur
    qu'un moniteur qui alerte en permanence :

      * un conteneur **sans port publié** (listmonk, ou tout service
        volontairement caché derrière NPM) : deviner un port serait pire ;
      * un port publié **sur la seule boucle locale** (`127.0.0.1:8081->80`),
        injoignable depuis un conteneur — voir `ports_joignables` — SAUF si le
        conteneur est dans une famille de réseau (core/reseaux.py).

    **Le cas famille + boucle locale (12/10/2026).** Plusieurs interfaces
    (SFTPGo, Glances, admin NPM) ne publient plus que sur `127.0.0.1`. Celles
    qui sont dans une famille de réseau partagent un réseau avec Kuma, qui les
    rejoint TOUTES : là, et là seulement, le nom du conteneur se résout
    sûrement. On vise alors `http://<conteneur>:<port interne>` — le seul cas
    où le reproche fait plus haut au nom de conteneur ne tient pas. Les outils
    d'administration hors famille (Dockge, pgAdmin…) restent sans moniteur :
    le Tableau de bord montre déjà s'ils tournent.

    **Au-delà des familles (15/11/2026).** Le critère réel est « partage un
    réseau avec Kuma » : quand `uptime-kuma` figure dans l'inventaire, ce sont
    SES réseaux qui comptent (`_reseaux_partages_avec_kuma`) — d'où les
    applications du parcours *arr, sur le réseau `arr` où l'utilisateur peut
    brancher Kuma.
    """
    fichiers: dict[str, str] = {}
    cible = (hote or "").strip()
    if not cible:
        return fichiers
    partages = _reseaux_partages_avec_kuma(containers or [])
    for conteneur in containers or []:
        nom = getattr(conteneur, "name", "") or ""
        if not nom or nom in CONTENEURS_EXCLUS or not getattr(conteneur, "running", False):
            continue
        ports = getattr(conteneur, "ports", "") or ""
        paires = ports_joignables(ports)
        if paires:
            port_hote, _port_interne = paires[0]
            url = f"http://{cible}:{port_hote}"
        elif _partage_un_reseau(conteneur, partages) and extract_web_ports(ports):
            _port_hote, port_interne = extract_web_ports(ports)[0]
            url = f"http://{nom}:{port_interne}"
        else:
            continue
        fichiers[f"{nom_fichier(nom)}.json"] = moniteur_http(nom, url)
    return fichiers


# Réseaux où un nom de conteneur ne se résout PAS (bridge par défaut de Docker)
# ou qui n'en sont pas vraiment : les partager avec Kuma ne prouve rien.
_RESEAUX_SANS_NOMS = frozenset({"bridge", "host", "none"})


def _reseaux(conteneur: ContainerInfo) -> set[str]:
    """Réseaux d'un conteneur, lus dans `networks` (« a,b »), sans les vides."""
    brut = getattr(conteneur, "networks", "") or ""
    return {r.strip() for r in brut.split(",") if r.strip()}


def _reseaux_partages_avec_kuma(containers: list[ContainerInfo]) -> set[str]:
    """Réseaux où Uptime Kuma résout un nom de conteneur (15/11/2026).

    Les réseaux RÉELS du conteneur `uptime-kuma` quand il est dans la liste :
    c'est ce qui couvre le réseau `arr` du parcours *arr, où Kuma n'entre que
    si l'utilisateur l'y branche (ce n'est pas une famille). À défaut (Kuma
    absent de l'inventaire), les familles, qu'il rejoint toutes à
    l'installation — le comportement d'avant."""
    for conteneur in containers:
        if (getattr(conteneur, "name", "") or "") == "uptime-kuma":
            reseaux = _reseaux(conteneur) - _RESEAUX_SANS_NOMS
            if reseaux:
                return reseaux
    return set(NOMS_FAMILLES)


def _partage_un_reseau(conteneur: ContainerInfo, partages: set[str]) -> bool:
    """Vrai si le conteneur partage avec Kuma un réseau où son nom se résout."""
    return bool(_reseaux(conteneur) & partages)


def jeton_push(longueur: int = 32) -> str:
    """Jeton hexadécimal pour le moniteur Push (utilisé aussi dans l'URL)."""
    return os.urandom((longueur + 1) // 2).hex()[:longueur]


def normaliser_url_push(brut) -> str:
    """URL Push réduite à `schéma://hôte/chemin` — chaîne vide si inexploitable.

    **Pourquoi couper la chaîne de requête.** Uptime Kuma affiche l'URL de son
    moniteur Push AVEC un exemple d'appel :
    `http://hôte:3001/api/push/JETON?status=up&msg=OK&ping=`. C'est cette
    valeur-là que l'utilisateur copie, et le panneau de la page Sauvegardes
    l'y invite. Collée telle quelle, `bloc_heartbeat` accolait sa propre chaîne
    derrière (`…?status=up&msg=OK&ping=?status=down&msg=echec`) : le PREMIER
    `status` l'emporte, donc **une sauvegarde en échec était enregistrée comme
    réussie**. Exactement l'alerte que la brique 65 existe pour lever.

    On garde donc le tronc et on jette query + fragment, sans rien demander à
    l'utilisateur : ce qu'il a collé reste ce qu'il voulait dire.

    **Pourquoi réécrire `localhost:<port>` (12/10/2026).** Kuma n'écoute plus
    que sur le serveur (`127.0.0.1:3001`) ; l'utilisateur l'ouvre par le tunnel
    SSH de l'appli, et Kuma affiche alors l'URL telle que la voit le navigateur
    du PC : `http://localhost:<port local du tunnel>/api/push/…`. Ce port-là
    n'existe que sur le PC, le temps du tunnel. Or l'appel part du script de
    sauvegarde, SUR le serveur : on vise donc `127.0.0.1:3001`, le port fixé
    par le compose du parcours Docker. Une adresse non locale (Kuma sur une
    autre machine) est gardée telle quelle.
    """
    texte = str(brut or "").strip()
    if not texte:
        return ""
    parts = urlsplit(texte)
    if not parts.scheme or not parts.netloc:
        return ""     # « 192.168.1.50:3001/api/push/x » sans schéma : inexploitable
    netloc = parts.netloc
    if (parts.hostname or "").lower() in _HOTES_LOCAUX:
        netloc = f"127.0.0.1:{PORT_KUMA}"
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def url_push(config) -> str | None:
    """URL du battement de cœur, NORMALISÉE, ou `None` si non configurée.

    `None` tant que `kuma_push_url` est vide, absente (`KeyError` — un profil
    créé avant cette brique, même principe que `core.backup_distant.
    cible_distante`) ou que `config` n'a pas de `.get` : une URL incomplète ne
    doit jamais atterrir dans le script de sauvegarde.

    La normalisation est faite ICI et pas seulement à la saisie : un profil
    enregistré avant ce correctif porte peut-être déjà une URL avec sa chaîne
    de requête, et il ne doit pas continuer à mentir sur ses échecs.
    """
    try:
        url = normaliser_url_push(config.get("kuma_push_url"))
    except (KeyError, AttributeError):
        return None
    return url or None


def url_push_repli_local(url: str | None) -> str:
    """URL de repli sur `127.0.0.1:3001` pour un ancien profil, ou "" (12/10/2026).

    Avant que Kuma n'écoute plus que sur le serveur, l'URL du battement de cœur
    visait son IP LAN (`http://192.168.1.50:3001/api/push/…`). Un profil
    enregistré à cette époque la garde, et elle ne répond plus une fois Kuma
    republié sur `127.0.0.1`. On ne peut pas la réécrire d'office : rien ne dit
    que cette IP privée est bien celle du serveur (Kuma peut tourner sur une
    autre machine du réseau). Le script de sauvegarde essaie donc l'URL
    enregistrée, puis ce repli. Sans risque : le jeton est le même, et seul le
    Kuma qui le connaît accepte l'appel.

    Repli seulement pour une IP **privée**, non locale, sur le port de Kuma
    (`PORT_KUMA`) : tout autre cas est une configuration voulue, laissée telle
    quelle."""
    tronc = normaliser_url_push(url)
    if not tronc:
        return ""
    parts = urlsplit(tronc)
    try:
        ip = ipaddress.ip_address(parts.hostname or "")
        port = parts.port
    except ValueError:
        return ""          # nom d'hôte (pas une IP) ou port illisible : voulu
    if port != PORT_KUMA or not ip.is_private or ip.is_loopback:
        return ""
    return urlunsplit((parts.scheme, f"127.0.0.1:{PORT_KUMA}", parts.path, "", ""))


def bloc_heartbeat(url: str | None) -> str:
    """Bloc shell du battement de cœur, ou chaîne vide si `url` est `None`.

    Ne touche JAMAIS `$CODE` (décision de la brique 65, même principe que la
    réplication hors-site de la brique 59) : un battement de cœur non transmis
    est un avertissement journalisé, pas un échec de sauvegarde. `status=up`/
    `status=down` selon `$CODE` — l'ABSENCE de signal (cron mort, serveur
    éteint) reste couverte par le délai de grâce du moniteur Push lui-même,
    pas par ce bloc.

    Deux précautions sur l'URL, toutes deux indispensables :

      * elle repasse par `normaliser_url_push` même si l'appelant l'a déjà
        fait — une URL portant sa propre chaîne de requête produirait un
        `status=up` prioritaire sur le nôtre, et l'échec passerait pour un
        succès (voir le « pourquoi » de cette fonction) ;
      * elle est **citée par `shlex.quote`**. C'est une valeur libre, tapée ou
        collée par l'utilisateur, qui finit dans un script que cron exécute en
        root : sans citation, un `"`, un `$` ou une apostrophe inverse y
        seraient interprétés par le shell. C'est aussi ce qui protège les `&`
        de notre propre chaîne de requête.
    """
    tronc = normaliser_url_push(url)
    if not tronc:
        return ""
    repli = url_push_repli_local(tronc)

    def appel(suffixe: str) -> str:
        # Un `curl` par URL, sur la même ligne : le repli local (ancien profil
        # qui vise encore l'IP LAN) ne part que si le premier appel échoue.
        urls = [tronc] + ([repli] if repli else [])
        return " || ".join(
            f"curl -fsS -m 10 -o /dev/null {shlex.quote(u + suffixe)}" for u in urls
        )

    # `${REPLI:-0}` : code du dernier envoi vers le second serveur (bloc de
    # réplication, brique 59), 0 s'il n'y en a pas. Une copie hors-site en
    # échec passe le moniteur en « down » avec son propre message : sans ça,
    # elle pouvait échouer des semaines sans alerte pendant que le second
    # serveur purgeait ses anciennes copies.
    return (
        "# --- Battement de cœur vers Uptime Kuma (facultatif) ---\n"
        'if [ "$CODE" = 0 ] && [ "${REPLI:-0}" = 0 ]; then\n'
        f"    {appel('?status=up&msg=OK')} || \\\n"
        '        log "AVERTISSEMENT : battement de cœur non transmis"\n'
        'elif [ "$CODE" = 0 ]; then\n'
        f"    {appel('?status=down&msg=copie-hors-site-en-echec')} || \\\n"
        '        log "AVERTISSEMENT : battement de cœur non transmis"\n'
        "else\n"
        f"    {appel('?status=down&msg=echec')} || \\\n"
        '        log "AVERTISSEMENT : battement de cœur non transmis"\n'
        "fi\n"
    )


def build_ecriture_moniteurs_cmd(dossier: str, fichiers: dict[str, str]) -> str:
    """Une seule commande `sudo sh -c` qui (re)crée `dossier`, écrit chaque
    moniteur en heredoc puis redémarre AutoKuma pour qu'il les découvre tout de
    suite (`AUTOKUMA__ON_DELETE=keep` : rejouer cette commande ne supprime
    jamais un moniteur créé à la main dans Kuma — au pire il cesse d'être géré
    si son fichier disparaît).

    Un seul `sudo sh -c` pour toute la série (CLAUDE.md : jamais un `sudo` par
    ligne dans un script multi-lignes) ; réécrit en `sudo -S -p ''` par
    l'appelant si le compte n'est pas root (voir `core.parcours.reecrire_sudo`).
    """
    lignes = [f"mkdir -p {shlex.quote(dossier)}"]
    for nom, contenu in sorted(fichiers.items()):
        chemin = shlex.quote(posixpath.join(dossier, nom))
        lignes.append(f"cat > {chemin} <<'EOF'\n{contenu}EOF")
    lignes.append("docker restart autokuma")
    script = "\n".join(lignes)
    return f"sudo sh -c {shlex.quote(script)}"
