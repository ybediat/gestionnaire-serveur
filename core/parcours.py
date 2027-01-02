"""core/parcours.py — moteur d'assistant d'installation (brique 12).

Un **parcours** est une liste ordonnée d'**étapes** (voir `PLAN.md` § assistant).
Ce fichier tient le modèle (dataclasses pures, testables sans Qt), la logique de
substitution/réécriture de commandes, et le moteur `DeroulementParcours`.

Trois propriétés non négociables (brique 12) :

1. **Idempotence** : chaque étape re-teste son *check* avant d'agir ; relancer un
   parcours est sans danger, « Tout vérifier » fait office d'audit. Exception
   volontaire : une étape **spéciale** (`type="speciale"`) ignore son `check` au
   moment d'agir (`executer`) — son action peut avoir un effet local (écrire le
   profil, ex. la clé/l'hôte dropbear) qu'un check purement distant ne peut pas
   attester ; un check y sert seulement à l'affichage « déjà en place » côté
   audit (`verifier`/`verifier_tout`), jamais à sauter l'action sur « Lancer »
   (constaté le 19/08/2026 : ce raccourci laissait le profil dropbear pointer
   vers une clé jamais réellement redéposée si le fichier serveur contenait déjà
   quelque chose).
2. **Aucun secret en argv/journal** : `sudo` reçoit le mot de passe par stdin
   (`input_data`), jamais dans la ligne de commande.
3. **Démontrable en `--fake`** : voir `core/parcours_fake.py` (fake à état).

Le contenu réel des parcours vit dans `parcours/*.py` (briques 13/14) — c'est de la
**donnée**. Le moteur, lui, est fermé : il ne connaît aucun parcours en particulier.
"""
from __future__ import annotations

import enum
import os
import posixpath
import re
import shlex
from dataclasses import dataclass
from typing import Callable, Iterable

from PySide6.QtCore import QObject, QTimer, Signal

from core.backup_storage import destination_sauvegarde


def normaliser_chemin_donnees_hote(valeur: str, repli: str) -> str:
    """Valide un chemin Linux injecté dans une commande et dans un Compose.

    Les espaces, `:`, caractères de contrôle et métacaractères shell sont
    volontairement refusés : le même jeton sert à la fois de source d'un bind
    mount YAML et d'argument aux commandes `mkdir`/`chown` du parcours.
    Une valeur vide conserve le rangement historique donné par ``repli``.

    Socle de la règle unique (core/chemins_serveur.py, 22/12/2026). Une valeur
    CHOISIE par l'utilisateur passe en plus par l'usage « racine des données »
    (voir `chemin_donnees_application`) ; le repli, construit par l'appli à
    partir du dossier des stacks, n'a besoin que du socle.
    """
    from core import chemins_serveur

    return chemins_serveur.valider_socle(
        str(valeur or "").strip() or str(repli or "").strip())


def chemin_donnees_application(
    actif: bool, racine: str, application: str, repli: str
) -> str:
    """Chemin d'une application sous la racine choisie, sinon chemin historique.

    La case peut rester cochée avec un champ vide sans rendre tout l'assistant
    inutilisable : une racine vide signifie simplement que l'option n'est pas
    active, donc les données restent dans la stack comme auparavant.
    """
    if not actif or not str(racine or "").strip():
        return normaliser_chemin_donnees_hote("", repli)
    from core import chemins_serveur

    # Racine choisie par l'utilisateur : ni dossier du système (/etc, /usr…)
    # ni /home lui-même (règle unique du 22/12/2026).
    base = chemins_serveur.valider(racine, chemins_serveur.DONNEES)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", application or ""):
        raise ValueError("nom d'application invalide")
    return posixpath.join(base, application)


# ============================================================================
#                                  MODÈLE
# ============================================================================
@dataclass(frozen=True)
class Commande:
    """Une commande d'une étape, telle qu'un humain la taperait.

    `shell` porte le `sudo` visible si besoin (pédagogique et honnête) : le moteur
    le réécrit en `sudo -S -p ''` au moment d'exécuter (voir `reecrire_sudo`).
    """

    shell: str
    timeout: int = 120            # apt upgrade & co : monter à 600
    legende: str = ""             # une ligne, « ce que fait cette commande »
    # ── Outils d'explication (12/10/2026, `core/decorticage.py`) ──────────
    # Mots propres à CETTE commande, en plus du dictionnaire partagé
    # (`parcours/decorticage.py`) : couples (mot exact, explication markdown).
    decortique: tuple[tuple[str, str], ...] = ()
    # Version lisible d'une commande-script (`sudo sh -c '…'`) : le même script
    # réécrit ligne par ligne, avec un commentaire `#` par geste. Affichée à la
    # place du mot à mot, qui n'aurait pas de sens pour un script.
    lisible: str = ""
    # Écriture d'un fichier (posés par `commande_ecrire_fichier_sudo`) : la page
    # montre alors le fichier en clair, et la commande technique repliée.
    fichier: str = ""
    contenu_fichier: str = ""
    # Lignes propres à ce fichier : couples (fragment de ligne, explication),
    # en plus des règles partagées `LIGNES`.
    annotations: tuple[tuple[str, str], ...] = ()
    # Données envoyées sur l'ENTRÉE STANDARD du programme (13/10/2026) : un
    # secret (mot de passe généré, requête SQL qui en contient un) n'apparaît
    # ainsi ni dans la commande, ni au journal, ni dans `ps`. Jetons substitués.
    # Avec `sudo`, le mot de passe sudo passe d'abord, sur sa propre ligne :
    # voir `DeroulementParcours._preparer`. Jamais affiché par la page.
    entree: str = ""


@dataclass(frozen=True)
class BlocAColler:
    """Bloc de texte qu'une étape manuelle demande de coller ailleurs.

    Cas typique : un `compose.yaml` ou un `.env` à copier dans Dockge. Le moteur
    applique les mêmes jetons que pour les commandes, mais n'exécute rien.

    `chemin_serveur` (brique 70) est le seul champ qui ne s'affiche pas : quand
    il est renseigné, la page ajoute un bouton « Écrire ce fichier sur le
    serveur… » qui ouvre l'éditeur intégré, pré-rempli avec ce bloc. C'est
    facultatif et sans effet ailleurs — `destination`, elle, reste une phrase
    pour l'humain (« Dockge > stack authelia > compose.yaml »), pas un chemin.
    """

    titre: str
    contenu: str
    destination: str = ""
    langage: str = ""
    explication: str = ""
    chemin_serveur: str = ""
    # Lignes propres à ce bloc (comme `Commande.annotations`) : expliquées au
    # survol, en plus des règles partagées de `parcours/decorticage.py`.
    annotations: tuple[tuple[str, str], ...] = ()


# Valeur du jeton `__CLE_PC__` quand ce PC n'a aucune clé : un mot qui ne peut
# apparaître dans aucune ligne d'authorized_keys (ni espace ni base64 valide).
VALEUR_SANS_CLE_PC = "aucune-cle-sur-ce-pc"

# Programme awk partagé : vrai (exit 0) seulement si `docker port` a répondu au
# moins une ligne ET que TOUTES commencent par 127.0.0.1 ou [::1]. L'ancien
# `grep -q '^127.0.0.1:'` passait aussi quand le port était publié À LA FOIS sur
# 127.0.0.1 et sur 0.0.0.0 (revue sécurité du 10/11/2026).
_AWK_ECOUTE_LOCALE = (
    "awk 'BEGIN{n=0;ko=0} {n++} !/^(127[.]0[.]0[.]1|[[]::1[]]):/{ko=1} "
    "END{exit (n==0||ko)}'"
)


def port_publie_en_local(conteneur: str, port_interne: int) -> str:
    """Commande SANS sudo : exit 0 si le port du conteneur n'est publié que sur
    l'adresse locale du serveur (127.0.0.1 / ::1), exit 1 s'il l'est sur une
    autre adresse (0.0.0.0, [::], IP du réseau…) ou s'il n'est pas publié.

    `docker port` liste une ligne par adresse publiée. À placer derrière `sudo`
    (ou dans un `sudo sh -c`) : la règle « un seul sudo par commande » interdit
    de l'ajouter ici."""
    return f"docker port {shlex.quote(conteneur)} {int(port_interne)}/tcp | {_AWK_ECOUTE_LOCALE}"


def stack_en_marche_confinee(dossier: str, conteneur: str, port_interne: int) -> str:
    """`check` d'une interface d'administration : comme `stack_en_marche`, mais
    exige AUSSI que son port n'écoute que sur le serveur (revue du 10/11/2026).

    Le compose de ces stacks n'est jamais réécrit s'il existe déjà
    (`ecraser=False`) : un port ouvert à tout le réseau par une modification
    manuelle restait au vert. Un seul `sudo sh -c` pour les deux tests (règle :
    un sudo par commande)."""
    test_marche = (
        f"test \"$(docker inspect -f '{{{{.State.Running}}}}' {shlex.quote(conteneur)} "
        "2>/dev/null | grep -cx true)\" -eq 1"
    )
    script = f"{test_marche} && {port_publie_en_local(conteneur, port_interne)}"
    return (
        f"test -f __STACKS_DIR__/{dossier}/compose.yaml && "
        f"sudo sh -c {shlex.quote(script)}"
    )


# Numéros du compte de la connexion SSH, calculés SUR le serveur (15/11/2026),
# dans `$u`/`$g`. Compte root (0) ou introuvable → 1000 : les applications qui
# écrivent dans la médiathèque partagée (parcours *arr, Jellyfin) ne tournent
# jamais en root. Fragment de script, sans sudo : l'appelant l'enrobe dans un
# seul `sudo sh -c` (règle : un sudo par commande).
IDS_COMPTE_SSH = (
    'u=$(id -u __USER__ 2>/dev/null || echo 1000); '
    'g=$(id -g __USER__ 2>/dev/null || echo 1000); '
    'if [ "$u" = 0 ]; then u=1000; g=1000; fi'
)

# Le même fragment, commenté pour l'onglet « Ce que l'appli va faire »
# (`Commande.lisible`, 31/12/2026) : les commandes qui commencent par
# `IDS_COMPTE_SSH` mettent ces lignes en tête de leur version lisible.
IDS_COMPTE_SSH_LISIBLE = (
    "# Les numéros de votre compte SSH et de son groupe (1000 si introuvables)\n"
    "u=$(id -u __USER__)\n"
    "g=$(id -g __USER__)\n"
    "# Connecté en root (numéro 0) ? Les applications ne tournent jamais en\n"
    "# root : on prend alors le compte 1000.\n"
    'if [ "$u" = 0 ]; then u=1000; g=1000; fi\n'
)


def stack_en_marche(dossier: str, *conteneurs: str) -> str:
    """`check` d'une étape qui déploie une stack : compose présent ET conteneurs
    EN MARCHE (12/10/2026).

    L'ancien check se contentait de `test -f …/compose.yaml` : un `up -d` raté,
    un conteneur qui redémarre en boucle ou une stack arrêtée restaient au vert
    à chaque « Tout vérifier ». On compte ici les conteneurs dont
    `.State.Running` vaut `true` : tous doivent l'être (une base de données
    arrêtée casse l'application aussi sûrement que l'application elle-même).

    Va de pair avec une écriture du compose SANS écrasement
    (`commande_ecrire_fichier_sudo(…, ecraser=False)`) : relancer l'étape d'une
    stack arrêtée la redémarre, sans remplacer un compose modifié depuis."""
    noms = " ".join(shlex.quote(n) for n in conteneurs)
    return (
        f"test -f __STACKS_DIR__/{dossier}/compose.yaml && "
        f"test \"$(sudo docker inspect -f '{{{{.State.Running}}}}' {noms} 2>/dev/null "
        f"| grep -cx true)\" -eq {len(conteneurs)}"
    )


_RE_SECRET = re.compile(r"__ALEA|PASSWORD|PASSWD|SECRET|TOKEN|requirepass", re.IGNORECASE)
# Fichiers lus seulement par `docker compose` (jamais montés dans un conteneur,
# qui tourne parfois sous un autre compte et ne pourrait plus les lire).
_FICHIERS_COMPOSE = ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")


def contient_un_secret(chemin: str, contenu: str) -> bool:
    """Fichier de stack qui porte un secret (mot de passe, jeton…) ?

    Un `.env`, ou un compose qui cite un aléa du moteur ou une variable
    secrète. Sert à ne pas le laisser lisible par tous (umask 022 par défaut).
    Les fichiers montés dans un conteneur gardent leurs droits (et leur propre
    `chmod` éventuel) : leur compte de lecture n'est pas forcément root."""
    nom = posixpath.basename(chemin or "")
    if nom == ".env" or nom.endswith(".env"):
        return True
    return nom in _FICHIERS_COMPOSE and bool(_RE_SECRET.search(contenu or ""))


def commande_ecrire_fichier_sudo(
    chemin: str,
    contenu: str,
    *,
    legende: str = "",
    ecraser: bool = True,
    annotations: tuple[tuple[str, str], ...] = (),
) -> Commande:
    """Construit une écriture root compatible avec `sudo -S`.

    Le heredoc vit dans le `sh -c` lancé par sudo. Ainsi, l'entrée standard reste
    disponible pour le mot de passe que le moteur fournit à `sudo -S`.

    Le chemin et le contenu sont aussi gardés à part (`fichier`,
    `contenu_fichier`) : la page affiche le fichier en clair, lignes expliquées,
    plutôt que noyé dans la commande qui l'écrit.
    """
    cible = shlex.quote(chemin)
    lignes = []
    if not ecraser:
        # Préserve aussi un lien symbolique cassé : `-e` seul ne le détecte pas.
        lignes.append(f"if [ -e {cible} ] || [ -L {cible} ]; then exit 0; fi")
    secret = contient_un_secret(chemin, contenu)
    if secret:
        # Mots de passe dedans (relecture sécurité du 21/12/2026) : jamais
        # lisible par tous les comptes du serveur. Créé en 640, puis confié au
        # groupe docker, qui lance `docker compose` sans sudo (le groupe docker
        # équivaut déjà à root : il ne gagne rien).
        lignes.append("umask 027")
    lignes.extend((
        f"if [ -d {cible} ]; then rmdir {cible}; fi",
        f"cat > {cible} <<'EOF'\n{contenu}EOF",
    ))
    if secret:
        lignes.append(
            f"chmod 640 {cible} && "
            f"if getent group docker >/dev/null; then chgrp docker {cible}; fi"
        )
    script = "\n".join(lignes)
    if not legende:
        legende = (
            "Écrit ce fichier, sauf s'il existe déjà." if not ecraser
            else "Écrit ce fichier (le remplace s'il existe)."
        )
    return Commande(
        f"sudo sh -c {shlex.quote(script)}", legende=legende,
        fichier=chemin, contenu_fichier=contenu, annotations=annotations,
    )


# ============================================================================
#       LIEN « OUVRIR ICI » : tunnel:<cle>/<port> (06/09/2026)
# ============================================================================
# Un parcours dit très souvent « ouvrez http://__HOST_LAN__:5001 ». Cette
# adresse n'existe QUE sur le réseau local du serveur : qui pilote son serveur
# depuis ailleurs tombe sur une page qui ne répond pas. La sortie existait déjà
# — Tableau de bord, clic droit sur le conteneur, « Ouvrir dans le navigateur
# (Tunnel SSH) » — mais elle oblige à quitter le parcours, retrouver le
# conteneur, puis revenir.
#
# D'où un troisième schéma de lien, jumeau de `lexique:` et `fiche:` :
# `[texte](tunnel:dockge/5001)`. La page d'installation l'intercepte, ouvre une
# redirection 127.0.0.1:<port libre> → serveur par la connexion SSH déjà
# établie, et lance le navigateur dessus. Le moteur, lui, ne fait rien de plus
# que d'habitude : ce n'est que du markdown dans une explication.
#
# La `cle` est le nom du conteneur : elle ne sert PAS à router le tunnel (côté
# serveur c'est toujours 127.0.0.1:<port>), seulement à nommer la redirection
# dans le registre des tunnels — donc à la retrouver dans le Tableau de bord.

_RE_LIEN_TUNNEL = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)/([0-9]{1,5})$")


def lien_tunnel(cle: str, port: int, texte: str) -> str:
    """Rend le lien markdown `[texte](tunnel:<cle>/<port>)`."""
    return f"[{texte}](tunnel:{cle}/{int(port)})"


def analyser_lien_tunnel(chemin: str) -> tuple[str, int] | None:
    """Lit le `<cle>/<port>` d'un lien `tunnel:` → `(cle, port)`, `None` si invalide.

    Fonction pure, testée sans Qt : la page ne fait qu'appliquer son résultat.
    Un lien mal formé (port absent, non numérique, hors bornes) rend `None` — la
    page l'ignore proprement plutôt que d'ouvrir n'importe quoi.
    """
    m = _RE_LIEN_TUNNEL.match((chemin or "").strip().strip("/"))
    if m is None:
        return None
    port = int(m.group(2))
    if not 1 <= port <= 65535:
        return None
    return m.group(1), port


def bloc_ouvrir_a_distance(cle: str, port: int, nom: str) -> str:
    """Le paragraphe standard « pas sur le réseau local ? ouvrez-le ici ».

    Rédigé **une seule fois** ici : il se répète dans une quinzaine d'étapes, et
    on veut pouvoir le corriger partout d'un coup. Il donne les deux chemins —
    le lien immédiat, et le geste du Tableau de bord — parce qu'un parcours doit
    apprendre le « comment », pas seulement faire à la place.
    """
    return (
        "> **Pas sur le réseau local du serveur ?** Cette adresse ne répond que "
        f"depuis chez vous. Ouvrez {nom} par la connexion SSH déjà en place : "
        f"**{lien_tunnel(cle, port, 'ouvrir ' + nom + ' maintenant')}**. "
        "Le même geste existe dans le **Tableau de bord** : choisissez "
        f"l'application `{cle}`, puis « Ouvrir l'interface web ». "
        "L'application redirige alors votre "
        f"`127.0.0.1:{int(port)}` vers le serveur, puis ouvre votre navigateur "
        "dessus : rien n'est exposé sur Internet, et la redirection se ferme "
        "avec la connexion."
    )


def bloc_ouvrir_par_l_appli(cle: str, port: int, nom: str) -> str:
    """Le paragraphe standard pour une interface qui n'écoute QUE sur le serveur.

    Pendant de `bloc_ouvrir_a_distance` pour les interfaces d'administration
    publiées en `127.0.0.1:<port>:<port>` (Dockge, Uptime Kuma, admin NPM,
    SFTPGo) : aucune adresse réseau ne les atteint, même depuis chez soi. Le
    tunnel SSH de l'application n'est donc pas un repli mais LE chemin — le
    texte le dit, et dit pourquoi, pour que l'utilisateur ne soit pas tenté de
    « simplifier » en republiant le port sur toutes les adresses.
    """
    return (
        f"> **Ouvrir {nom}.** {nom} n'écoute que sur le serveur lui-même : aucune "
        "autre machine ne peut l'atteindre, pas même un ordinateur de votre "
        "réseau local. C'est voulu — une interface d'administration ne s'expose "
        "pas, on va jusqu'à elle. On l'ouvre par la connexion SSH de "
        f"l'application : **{lien_tunnel(cle, port, 'ouvrir ' + nom + ' maintenant')}**. "
        "Le même geste existe dans le **Tableau de bord** : choisissez "
        f"l'application `{cle}`, puis « Ouvrir l'interface web ». "
        f"L'application redirige alors votre `127.0.0.1:{int(port)}` vers le "
        "serveur puis ouvre votre navigateur dessus ; la redirection se ferme "
        "avec la connexion."
    )


def choisir_service_tunnel(
    app_connectee: bool, ip_app: str, parcours_connectee: bool, ip_parcours: str
) -> str | None:
    """Par quelle connexion SSH ouvrir un tunnel : `"app"`, `"parcours"` ou `None`.

    Deux connexions coexistent pendant un parcours : celle de l'application
    (barre du haut, la même que le Tableau de bord) et celle, **dédiée**, de la
    page Installation. On préfère celle de l'application : elle survit à la
    fermeture du parcours, et sa redirection apparaît dans le Tableau de bord
    (menu « Plus » → « Arrêter la redirection »), donc l'utilisateur peut la refermer.

    **Sauf** si les deux pointent visiblement vers des serveurs différents — cas
    normal d'une installation neuve : l'appli est sur le serveur A, le parcours
    monte le serveur B, et « ouvrir Dockge » doit joindre B. L'IP LAN détectée à
    la connexion (`ip_lan`) sert d'empreinte ; inconnue d'un côté, on ne conclut
    rien et on garde la préférence pour l'application.
    """
    differents = bool(ip_app) and bool(ip_parcours) and ip_app != ip_parcours
    if parcours_connectee and app_connectee and differents:
        return "parcours"
    if app_connectee:
        return "app"
    if parcours_connectee:
        return "parcours"
    return None


@dataclass(frozen=True)
class Voie:
    """Une des voies d'un parcours à embranchement (12/10/2026).

    Un parcours peut proposer, au début, un CHOIX entre plusieurs façons
    d'arriver au même but (ex. accéder à ses services : VPN seul, Pangolin,
    NPM + VPN + Authelia). Seules les étapes de la voie choisie s'affichent,
    plus le tronc commun (étapes sans `voie`).
    """

    voie_id: str
    titre: str
    resume: str = ""                  # texte court affiché sous le bouton : pour qui, ce que ça demande
    # Commande SANS sudo (lecture automatique, rien n'est demandé) ; exit 0 →
    # cette voie est déjà en place sur le serveur : la page la met en avant.
    detection: str | None = None
    # Repérage par les conteneurs EN MARCHE (26/12/2026) : un nom exact, ou une
    # image (`nom_image` : sans registre, ni tag, ni casse). Plus sûr que le nom
    # seul : un NPM installé à la main s'appelle souvent `npm-app-1`. Lu en une
    # seule commande (`CMD_CONTENEURS_IMAGES`) ; `detection` reste le repli.
    conteneurs: tuple[str, ...] = ()
    images: tuple[str, ...] = ()


# Une ligne par conteneur en marche : « nom image ». Lecture seule, sans sudo.
CMD_CONTENEURS_IMAGES = "docker ps --format '{{.Names}} {{.Image}}'"


def nom_image(image: str) -> str:
    """Image comparable : sans registre, tag, empreinte ni « library/ », en
    minuscules. « GHCR.io/wg-easy/wg-easy:15 » → « wg-easy/wg-easy » ;
    « docker.io/jc21/nginx-proxy-manager:latest » → « jc21/nginx-proxy-manager »."""
    texte = str(image or "").strip().casefold().split("@", 1)[0]
    parties = texte.split("/")
    if len(parties) > 1 and ("." in parties[0] or ":" in parties[0] or parties[0] == "localhost"):
        parties = parties[1:]
    if parties and ":" in parties[-1]:
        parties[-1] = parties[-1].split(":", 1)[0]
    if len(parties) > 1 and parties[0] == "library":
        parties = parties[1:]
    return "/".join(p for p in parties if p)


def _image_correspond(image: str, attendue: str) -> bool:
    """`attendue` avec « / » : le dépôt complet ; sans : son dernier élément."""
    nom, attendu = nom_image(image), nom_image(attendue)
    if not nom or not attendu:
        return False
    if "/" in attendu:
        return nom == attendu
    return nom.rsplit("/", 1)[-1] == attendu


def voie_installee(sortie: str, voies) -> str:
    """Première voie (dans l'ordre) dont un conteneur en marche porte un des
    noms ou une des images attendus ; "" si aucune. `sortie` : celle de
    `CMD_CONTENEURS_IMAGES`."""
    lignes = []
    for ligne in str(sortie or "").splitlines():
        champs = ligne.split()
        if champs:
            lignes.append((champs[0].casefold(), champs[1] if len(champs) > 1 else ""))
    for voie in voies:
        noms = {n.casefold() for n in voie.conteneurs}
        for nom, image in lignes:
            if nom in noms or any(_image_correspond(image, i) for i in voie.images):
                return voie.voie_id
    return ""


@dataclass(frozen=True)
class Embranchement:
    """Le choix proposé en tête d'un parcours à voies."""

    question: str                     # markdown : les questions qui aident à choisir
    voies: tuple[Voie, ...]
    recommandee: str = ""             # voie_id mise en avant par défaut

    def voie(self, voie_id: str) -> Voie | None:
        return next((v for v in self.voies if v.voie_id == voie_id), None)


@dataclass(frozen=True)
class Etape:
    """Une étape d'un parcours. Voir la doc de format dans `parcours/demo.py`."""

    etape_id: str
    titre: str

    explication: str                      # markdown : le POURQUOI, puis le comment
    sous_titre: str = ""
    essentiel: str = ""                   # 2-4 phrases, le pourquoi, toujours visible
    aller_plus_loin: str = ""             # markdown replié par défaut
    aide_echec: str = ""                  # markdown, affiché seulement sur ECHOUEE
    bilan: str = ""                       # markdown, affiché sur REUSSIE/DEJA_FAIT
    section: str = ""                     # titre de chapitre dans la liste des étapes
    type: str = "commandes"               # "commandes" | "manuelle" | "speciale"
    cible: str = "primaire"               # "primaire" | "replica" | "locale"
    condition: str | None = None          # cmd ; exit != 0 → étape NON_CONCERNEE
    check: str | None = None              # cmd ; exit 0 → DEJA_FAIT (test d'idempotence)
    commandes: tuple[Commande, ...] = ()
    blocs: tuple[BlocAColler, ...] = ()   # type "manuelle" : textes à copier/coller
    verification: str | None = None       # cmd post-exécution ; exit != 0 → ECHOUEE
    requiert: tuple[str, ...] = ()        # etape_ids devant être en place avant d'agir
    # Fenêtre de confirmation avant d'exécuter, réservée aux VRAIS risques
    # (02/01/2027) : l'étape peut vous couper l'accès au serveur, interrompre un
    # service, ou se rattrape mal. Une étape simplement « qui écrit » n'en a pas :
    # ses commandes se lisent avant, dans « Ce que l'appli va faire ». Une étape
    # sensible DOIT remplir `consequence` et `retour` (testé) : c'est ce que la
    # fenêtre dit, la commande n'y est que repliée.
    sensible: bool = False
    consequence: str = ""                 # sensible : ce qui arrive si ça tourne mal, une phrase
    retour: str = ""                      # sensible : comment revenir en arrière, une phrase
    optionnelle: bool = False             # bouton « Passer » mis en avant
    action_id: str = ""                   # type "speciale" : id d'un callback de la page
    # Avant / après (02/01/2027) : une commande de LECTURE (sudo permis), jouée
    # juste avant les commandes puis après la vérification. Le bilan montre les
    # deux sorties, côte à côte : on voit le serveur changer, et on apprend la
    # commande qui permettra de le revoir seul. N'influe jamais sur l'état de
    # l'étape (une lecture ratée n'affiche simplement rien).
    constat: str | None = None
    constat_lecture: str = ""            # markdown : comment lire la différence, 1-2 phrases
    # Parcours à embranchement : "" = tronc commun ; sinon un identifiant de voie,
    # ou plusieurs séparés par des virgules ("vpn,modulaire") pour une étape
    # partagée par plusieurs voies — écrite une fois, affichée dans chacune.
    voie: str = ""
    # Parcours présenté en catalogue : fiche (`Logiciel.logiciel_id`) à laquelle
    # l'étape appartient. "" : étape commune, montrée par les fiches qui l'exigent.
    logiciel: str = ""


@dataclass(frozen=True)
class Logiciel:
    """Une fiche du catalogue de logiciels (25/12/2026) : ce qu'on lit avant
    d'installer. L'installation elle-même reste dans les étapes du parcours,
    qui disent à quelle fiche elles appartiennent (`Etape.logiciel`).

    Un `guide` n'installe rien : ses étapes se lisent à la suite, et le
    catalogue le montre en lien à côté du titre du rayon."""

    logiciel_id: str
    nom: str
    accroche: str = ""                # une phrase, sur la carte
    rayon: str = ""                   # nom libre : un nouveau nom crée le rayon ; "" → « Autres »
    remplace: str = ""                # ce qu'on n'aura plus besoin d'utiliser
    besoins: str = ""                 # ce qu'il faut avant, ou ce que ça demande
    acces: str = ""                   # comment on l'ouvre une fois installé
    mention: str = ""                 # rappel court en bas de la carte
    mots: str = ""                    # mots de recherche en plus (besoins, équivalents)
    etape: str = ""                   # étape principale ("" : celle nommée `logiciel_id`)
    presentation: str = ""            # étape de présentation, fondue dans la fiche
    avec: tuple[str, ...] = ()        # étapes communes à proposer après l'installation
    foulee: str = ""                  # complément lancé avec l'installation si la case est cochée
    a_installer: bool = True          # faux : rien à installer ici, la fiche se lit
    parcours: str = ""                # parcours dédié à ouvrir à la place d'installer
    temoin: str = ""                  # « parcours/etape » qui dit « installé » ("" : étape principale)
    guide: bool = False

    @property
    def etape_principale(self) -> str:
        return self.etape or self.logiciel_id


@dataclass(frozen=True)
class Parcours:
    """Un parcours = titre + description (markdown) + étapes ordonnées.

    `categorie` sépare les parcours d'**installation** (mener un Ubuntu vierge à un
    serveur, briques 13/14) des **fiches d'usage** (« maintenant, comment je m'en
    sers ? », brique 25). Le sélecteur de la page les groupe sous deux sous-titres.
    Défaut « installation » : les parcours existants restent inchangés.
    """

    parcours_id: str
    titre: str
    description: str
    etapes: tuple[Etape, ...]
    categorie: str = "installation"   # "installation" | "usage"
    embranchement: Embranchement | None = None  # choix de voie en tête (facultatif)
    # "etapes" : le déroulé habituel. "catalogue" : ses logiciels rejoignent
    # l'unique catalogue de la bibliothèque, une fiche chacun.
    presentation: str = "etapes"
    logiciels: tuple[Logiciel, ...] = ()


# ============================================================================
#                              ÉTATS D'UNE ÉTAPE
# ============================================================================
class Etat(enum.Enum):
    """État courant d'une étape (jamais persisté : il vient des checks)."""

    NON_VERIFIEE = "non_verifiee"   # pas encore testée
    NON_CONCERNEE = "non_concernee"  # condition fausse (ex. pas de bureau)
    DEJA_FAIT = "deja_fait"          # le check répond 0 (idempotence)
    A_FAIRE = "a_faire"              # à exécuter
    EN_COURS = "en_cours"            # exécution en cours
    REUSSIE = "reussie"              # commandes + vérification OK
    ECHOUEE = "echouee"              # une commande / la vérification a échoué
    PASSEE = "passee"                # « Ignorer » (étape optionnelle)
    COCHEE = "cochee"                # étape manuelle cochée « C'est fait »


# États comptés comme « en place » (progression, satisfaction des `requiert`).
_EN_PLACE = frozenset({Etat.DEJA_FAIT, Etat.REUSSIE, Etat.COCHEE})


def est_en_place(etat: Etat | None) -> bool:
    """Vrai si l'étape est considérée réalisée (fait, réussie ou cochée)."""
    return etat in _EN_PLACE


# ============================================================================
#                       SUBSTITUTION DE JETONS & SUDO
# ============================================================================
# Jetons volontairement en __X__ pour ne jamais entrer en collision avec les
# accolades des templates Docker (`{{.Names}}`).
def substituer_jetons(texte: str, jetons: dict[str, str]) -> str:
    """Remplace les jetons `__X__` par leur valeur. `{{.Names}}` reste intact.

    Fonction pure (testée telle quelle). `jetons` doit déjà contenir la valeur
    résolue de `__ALEA__` pour l'étape considérée (voir `DeroulementParcours`).
    """
    for jeton, valeur in jetons.items():
        texte = texte.replace(jeton, str(valeur))
    return texte


def alea_hex(longueur: int = 16) -> str:
    """Aléa hexadécimal (mots de passe de BDD des composes, brique 14)."""
    return os.urandom((longueur + 1) // 2).hex()[:longueur]


def _corps_etape_md(etape: Etape, s: Callable[[str], str]) -> str:
    """Rend UNE étape en markdown de lecture (le corps d'une page de fiche).

    On reprend les textes pédagogiques (essentiel, explication, aller plus loin),
    les commandes en bloc `code` **non exécutable ici** et les blocs à coller.
    `aide_echec`/`bilan` sont omis : ils dépendent d'un état (échec / réussite) qui
    n'existe pas en simple lecture.
    """
    parties: list[str] = [f"# {s(etape.titre)}"]
    if etape.sous_titre:
        parties.append(f"*{s(etape.sous_titre)}*")
    if etape.essentiel:
        parties.append(s(etape.essentiel))
    if etape.explication:
        parties.append(s(etape.explication))
    # Les commandes, groupées ; un fichier écrit s'affiche en clair, à part.
    lignes: list[str] = []
    for c in etape.commandes:
        if c.fichier:
            if lignes:
                parties.append("```\n" + "\n".join(lignes) + "\n```")
                lignes = []
            parties.append(f"**Fichier écrit : `{s(c.fichier)}`**")
            parties.append(f"```\n{s(c.contenu_fichier).rstrip()}\n```")
        else:
            lignes.append(s(c.shell))
    if lignes:
        parties.append("```\n" + "\n".join(lignes) + "\n```")
    for bloc in etape.blocs:
        entete = s(bloc.titre)
        if bloc.destination:
            entete += f" — {s(bloc.destination)}"
        parties.append(f"**{entete}**")
        if bloc.explication:
            parties.append(s(bloc.explication))
        parties.append(f"```{bloc.langage}\n{s(bloc.contenu)}\n```")
    if etape.aller_plus_loin:
        parties.append(s(etape.aller_plus_loin))
    return "\n\n".join(p for p in parties if p and p.strip())


def pages_fiche(
    parcours: Parcours, jetons: dict[str, str] | None = None
) -> list[tuple[str, str]]:
    """Découpe une fiche en PAGES de lecture — **une étape = une page**.

    Sert la fenêtre compagnon « Guide » (liens `fiche:<id>`) : plutôt qu'un long
    pavé décourageant, on lit page par page (boutons Précédent / Suivant). La
    page 0 est l'**introduction** (titre + description de la fiche), puis vient une
    page par étape, dans l'ordre. Retourne des couples `(titre_page, markdown)`.

    Fonction **pure** → testable sans Qt. Les jetons `__HOST__`/`__USER__`/… sont
    substitués si `jetons` est fourni, pour que la fiche se lise naturellement.
    """
    def s(texte: str) -> str:
        if not texte:
            return ""
        return substituer_jetons(texte, jetons) if jetons else texte

    intro = f"# {s(parcours.titre)}"
    if parcours.description and parcours.description.strip():
        intro += "\n\n" + s(parcours.description)
    emb = parcours.embranchement
    if emb is not None:
        # En lecture, toutes les voies sont montrées : on annonce le choix ici,
        # et chaque page d'une voie porte son nom.
        intro += "\n\n## Choisir sa voie\n\n" + s(emb.question) + "\n\n" + "\n".join(
            f"- **{s(v.titre)}** — {s(v.resume)}" for v in emb.voies
        )
    pages: list[tuple[str, str]] = [("Introduction", intro)]
    for etape in parcours.etapes:
        titre = s(etape.titre)
        voies = [v for v in (emb.voies if emb else ()) if v.voie_id in voies_de(etape)]
        corps = _corps_etape_md(etape, s)
        if voies:
            noms = " / ".join(s(v.titre) for v in voies)
            titre = f"{titre} ({noms})"
            corps = f"*Voie : {noms}*\n\n" + corps
        pages.append((titre, corps))
    return pages


def fiche_en_markdown(parcours: Parcours, jetons: dict[str, str] | None = None) -> str:
    """Rendu COMPLET d'une fiche en un seul document (join des pages).

    Conservé comme rendu « tout d'un bloc » (export éventuel, tests). La fenêtre
    compagnon, elle, lit page par page via `pages_fiche`.
    """
    return "\n\n".join(corps for _titre, corps in pages_fiche(parcours, jetons))


def voies_de(etape: Etape) -> frozenset[str]:
    """Voies d'une étape (vide = tronc commun). « a, b » → {"a", "b"}."""
    return frozenset(v.strip() for v in (etape.voie or "").split(",") if v.strip())


def etape_dans_voie(parcours: Parcours, etape: Etape, voie: str) -> bool:
    """LA règle de visibilité d'un parcours à voies, écrite une seule fois.

    Tronc commun toujours ; étape d'une voie seulement si `voie` en fait
    partie ; sans embranchement, tout est visible. Partagée par le moteur
    (`DeroulementParcours.etape_visible`) et par la page Installation, qui
    affiche la liste AVANT que le moteur n'existe (pas encore connecté)."""
    voies = voies_de(etape)
    if parcours.embranchement is None or not voies:
        return True
    return voie in voies


def etapes_de_la_voie(parcours: Parcours, voie: str) -> list[Etape]:
    """Étapes affichées pour `voie`, dans l'ordre du parcours."""
    return [e for e in parcours.etapes if etape_dans_voie(parcours, e, voie)]


def voie_memorisee(config, parcours: Parcours) -> str:
    """Voie choisie pour ce parcours dans le profil actif, ou "" si aucune.

    Normalise ce qui est lu : une valeur absente, d'un autre type ou désignant
    une voie qui n'existe plus (parcours modifié depuis) vaut « pas de choix »."""
    if parcours.embranchement is None:
        return ""
    try:
        choix = config.get("voies_parcours")
    except KeyError:
        return ""
    if not isinstance(choix, dict):
        return ""
    voie = str(choix.get(parcours.parcours_id) or "").strip()
    return voie if parcours.embranchement.voie(voie) else ""


def memoriser_voie(config, parcours: Parcours, voie_id: str) -> None:
    """Enregistre (ou efface, avec "") le choix de voie dans le profil actif.

    Toujours un NOUVEAU dict : la valeur par défaut du profil est partagée et ne
    doit jamais être modifiée en place. Aucun secret : un simple identifiant."""
    try:
        actuel = config.get("voies_parcours")
    except KeyError:
        actuel = {}
    choix = dict(actuel) if isinstance(actuel, dict) else {}
    if voie_id:
        choix[parcours.parcours_id] = voie_id
    else:
        choix.pop(parcours.parcours_id, None)
    config.set("voies_parcours", choix)
    if hasattr(config, "save"):
        config.save()


def _sans_slash_final(chemin: str) -> str:
    """Chemin de config utilisable avant `/nom`, sans transformer `/` en vide."""
    chemin = str(chemin or "")
    nettoye = chemin.rstrip("/")
    return nettoye or chemin


# `sudo ` non encore réécrit (pas déjà suivi de `-S`). Au plus UN `sudo` par
# commande (règle de rédaction des parcours, testée) : un seul remplacement.
_SUDO_A_REECRIRE = re.compile(r"\bsudo (?!-S\b)")
_SUDO_PRESENT = re.compile(r"\bsudo\b")


def nom_conteneur_postgres(config) -> str:
    """Le conteneur PostgreSQL visé par les parcours (jeton `__POSTGRES_CONTAINER__`).

    Le réglage `postgres_container` s'il est renseigné ; sinon `postgres-metier`,
    le nom que donne le parcours « PostgreSQL via Docker » (13/10/2026 : l'étape
    pg_stat_statements du catalogue visait `postgres` en dur, et échouait sur un
    serveur installé par l'application). Défensif : les doubles de config des
    tests n'exposent pas forcément cette clé.
    """
    try:
        nom = str(config.get("postgres_container") or "").strip()
    except Exception:  # noqa: BLE001 — double de test minimal
        nom = ""
    return nom or "postgres-metier"


def contient_sudo(cmd: str) -> bool:
    """Vrai si la commande invoque `sudo` (déjà réécrit ou non)."""
    return bool(_SUDO_PRESENT.search(cmd))


def reecrire_sudo(cmd: str) -> str:
    """Réécrit `sudo ` → `sudo -S -p '' ` (lecture du mot de passe sur stdin).

    Le `-p ''` supprime l'invite ; le mot de passe arrive par `input_data` (stdin),
    donc jamais en argument ni au journal. À n'appeler que pour un utilisateur
    non-root (root n'a pas besoin de mot de passe).
    """
    return _SUDO_A_REECRIRE.sub("sudo -S -p '' ", cmd)


def _premiere_ligne(texte: str, limite: int = 300) -> str:
    """Première ligne exploitable d'une sortie (pour un message concis)."""
    for ligne in (texte or "").splitlines():
        ligne = ligne.strip()
        if ligne:
            return ligne if len(ligne) <= limite else ligne[:limite].rstrip() + "…"
    return ""


# ============================================================================
#                      MOTEUR — DÉROULEMENT D'UN PARCOURS
# ============================================================================
class DeroulementParcours(QObject):
    """Exécute un parcours via un service SSH **dédié**, sans aucune UI.

    Le moteur ne fait jamais de dialogue : la confirmation des étapes `sensible`
    et les actions `speciale` (génération de clé, etc.) sont du ressort de la page,
    qui les branche via le registre `actions` et les méthodes publiques
    `marquer_reussie` / `marquer_echouee` / `emettre_sortie`.

    Les commandes d'une étape (`etape.commandes`) passent par `ssh.stream()` :
    leur sortie arrive dans la console AU FIL DE L'EAU (une commande longue —
    mise à jour, `pull` d'image — ne laisse plus la console silencieuse puis
    déversée d'un coup à la fin, voir `_exec_commandes`). `check`, `condition` et
    `verification` restent sur `run_async` : ce sont des sondes courtes, à
    résultat binaire, sans intérêt à streamer. Le mode `input_data` de
    `stream()` n'ouvre aucun pty : le mot de passe sudo ne peut donc pas y être
    ré-affiché — c'est justement pour ça qu'il existe (brique 22).
    """

    # (etape_id, Etat) — objet pour transporter l'enum tel quel.
    etat_change = Signal(str, object)
    # (etape_id, texte) — sortie d'une commande, à afficher dans la console.
    sortie = Signal(str, str)
    # (fait, total) — progression « X/N en place » (hors étapes non concernées).
    progression = Signal(int, int)
    # voie_id (ou "") — la voie affichée a changé (parcours à embranchement).
    voie_change = Signal(str)
    # (etape_id, Etat) — comme `etat_change`, mais seulement quand l'état vient
    # d'un CONSTAT (condition, check, exécution, geste de la personne) : c'est
    # lui que l'état rangé sur le serveur retient (`core/etat_parcours.py`).
    # Un « à faire » posé faute de mot de passe sudo ou de connexion n'est pas
    # un constat : il ne doit pas effacer un « en place » rangé.
    etat_constate = Signal(str, object)
    # « Tout vérifier » est allé au bout de la liste (message de bilan).
    verification_terminee = Signal()
    # « Tout vérifier » s'est arrêté sur une panne (connexion perdue, délai,
    # mot de passe sudo refusé) : le motif. Rien n'a été constaté pour les
    # étapes qui restaient, ni pour celle où la panne a eu lieu.
    verification_interrompue = Signal(str)
    # (etape_id, rang, total, légende) — commande `rang` sur `total` de l'étape
    # qui démarre (« Commande 2 sur 3 · Installe Docker »). Légende substituée,
    # "" si la commande n'en a pas.
    commande_progression = Signal(str, int, int, str)
    # (etape_id, phase) — l'exécution change de phase (« sondes », « commandes »,
    # « verification ») : la page regrise ou réactive « Arrêter ».
    phase_change = Signal(str, str)

    def __init__(
        self,
        parcours: Parcours,
        ssh,
        config,
        *,
        user: str | dict[str, str] = "root",
        host: str | dict[str, str] = "",
        actions: dict[str, Callable] | None = None,
        demander_sudo: Callable | None = None,
        voie: str = "",
        apercus: dict[str, Callable] | None = None,
    ):
        super().__init__()
        self._parcours = parcours
        emb = parcours.embranchement
        self._voie = voie if (emb is not None and emb.voie(voie)) else ""
        self._ssh_multicible = isinstance(ssh, dict)
        if isinstance(ssh, dict):
            self._ssh_dict = ssh
            self._ssh = ssh.get("primaire") or next(iter(ssh.values()))
        else:
            self._ssh_dict = {"primaire": ssh}
            self._ssh = ssh

        self._config = config

        if isinstance(user, dict):
            self._users = dict(user)
        else:
            self._users = {"primaire": user or "root"}

        if isinstance(host, dict):
            self._hosts = dict(host)
        else:
            self._hosts = {"primaire": host or ""}

        self._actions = dict(actions or {})
        # Aperçu des commandes d'une action `speciale` (même clé que `actions`) :
        # `fournisseur(etape, rappel)`, qui appelle `rappel(texte)` — voir
        # `preparer_apercu` et `core/apercu_speciales.py`.
        self._apercus = dict(apercus or {})
        self._demander_sudo = demander_sudo

        self._map: dict[str, Etape] = {e.etape_id: e for e in parcours.etapes}
        self._etats: dict[str, Etat] = {e.etape_id: Etat.NON_VERIFIEE for e in parcours.etapes}
        self._aleas: dict[str, str] = {}         # __ALEA__ stable par étape (session)
        self._sudo_pws: dict[str, str] = {}      # mot de passe sudo par cible (mémoire)
        self._replica_password = alea_hex(24)    # secret de réplication partagé
        self._jetons_dyn: dict[str, str] = {}    # jetons produits par une action `speciale`
        self._constats: dict[str, dict] = {}     # avant / après de chaque étape exécutée
        # Exécution en cours (une étape à la fois) : son id, le flux de la
        # commande qui tourne, et « Arrêter » demandé ou non.
        self._execution_id: str | None = None
        self._flux_en_cours = None
        self._arret_demande = False
        # Phase de l'exécution en cours : "sondes" (condition, check,
        # prérequis), "commandes" ou "verification" (contrôle final).
        self._phase = ""
        # La commande qui tourne reçoit-elle des données sur stdin (sans pty) ?
        self._commande_sur_stdin = False

    # ------------------------------------------------------------ accès état & cible
    @property
    def parcours(self) -> Parcours:
        return self._parcours

    def definir_ssh(self, cible: str, service, *, user: str | None = None, host: str | None = None) -> None:
        """Branche (ou remplace) le service SSH d'une cible sans réinitialiser l'état.

        Sert quand une **seconde connexion** (le réplica) arrive APRÈS la
        construction du moteur : on met à jour le service — et au besoin l'hôte et
        l'utilisateur — sans perdre la progression déjà affichée. Reconstruire le
        moteur, à l'inverse, remettrait toutes les pastilles à « non vérifiée ».
        """
        self._ssh_dict[cible] = service
        if cible == "primaire":
            self._ssh = service
        if user is not None:
            self._users[cible] = user
        if host is not None:
            self._hosts[cible] = host
        # Nouvelle connexion pour cette cible → l'ancien mot de passe sudo mémorisé
        # ne vaut plus (compte peut-être différent, ou saisie précédente erronée).
        self._sudo_pws.pop(cible, None)

    def retirer_ssh(self, cible: str) -> None:
        """Débranche une cible devenue indisponible sans toucher à la progression.

        Une cible secondaire absente ne doit surtout pas retomber implicitement
        sur le primaire : les deux machines peuvent recevoir des commandes
        destructrices très différentes.
        """
        if cible != "primaire":
            self._ssh_dict.pop(cible, None)
        self._sudo_pws.pop(cible, None)

    def oublier_sudo(self, cible: str) -> None:
        """Oublie le secret sudo d'une cible après un refus du serveur."""
        self._sudo_pws.pop(cible, None)
    def _service_pour_etape(self, etape: Etape):
        cible = getattr(etape, "cible", "primaire")
        if cible == "primaire":
            return self._ssh_dict.get("primaire", self._ssh)
        # Compatibilité du moteur mono-service (tests, anciens appelants) : un
        # service simple pilote volontairement toutes les étapes. En revanche,
        # un dictionnaire signifie que les cibles sont explicites ; une entrée
        # absente ne doit alors jamais retomber sur le primaire.
        if not self._ssh_multicible:
            return self._ssh
        return self._ssh_dict.get(cible)
    def _signaler_cible_indisponible(self, etape: Etape, suite: Callable[[], None] | None = None) -> None:
        cible = getattr(etape, "cible", "primaire")
        self.sortie.emit(
            etape.etape_id,
            f"Cible « {cible} » non connectée — opération annulée.",
        )
        self._set(etape.etape_id, Etat.A_FAIRE, constate=False)
        if suite is not None:
            suite()

    def _user_pour_etape(self, etape: Etape | None) -> str:
        cible = getattr(etape, "cible", "primaire") if etape else "primaire"
        return self._users.get(cible, self._users.get("primaire", "root"))

    def _host_pour_etape(self, etape: Etape | None) -> str:
        cible = getattr(etape, "cible", "primaire") if etape else "primaire"
        return self._hosts.get(cible, self._hosts.get("primaire", ""))

    def _host_lan_pour_etape(self, etape: Etape | None) -> str:
        """IP LAN réelle du serveur (jeton `__HOST_LAN__`), détectée à la connexion
        (`core.ssh._detecter_ip_lan`). Retombe sur `__HOST__` si inconnue — service
        sans l'attribut (double de test), détection échouée, ou pas encore connecté.

        `__HOST__` est l'hôte de CONNEXION (VPN, DDNS, IP distante…) : pour un
        service en réseau LAN-only (ex. Glances, `network_mode: host`), ce n'est
        pas forcément une adresse à laquelle ce service répond.
        """
        service = self._service_pour_etape(etape)
        ip_lan = getattr(service, "ip_lan", "") if service is not None else ""
        return ip_lan or self._host_pour_etape(etape)

    def etat(self, etape_id: str) -> Etat:
        return self._etats.get(etape_id, Etat.NON_VERIFIEE)

    # ------------------------------------------------------------ voies
    @property
    def voie(self) -> str:
        """Voie choisie ("" : aucune, ou parcours sans embranchement)."""
        return self._voie

    def choisir_voie(self, voie_id: str) -> None:
        """Change la voie affichée ("" = revenir au choix). Ne touche à RIEN sur le
        serveur : quitter une voie installée est une étape du parcours, pas un
        effet de bord du bouton."""
        emb = self._parcours.embranchement
        if emb is None:
            return
        voie_id = voie_id if emb.voie(voie_id) else ""
        if voie_id == self._voie:
            return
        self._voie = voie_id
        self.voie_change.emit(voie_id)
        self._emettre_progression()

    def etape_visible(self, etape: Etape | str) -> bool:
        """Tronc commun toujours ; étape d'une voie seulement si c'est la voie
        choisie. Sans embranchement, tout est visible."""
        if isinstance(etape, str):
            etape = self._map.get(etape)
            if etape is None:
                return False
        return etape_dans_voie(self._parcours, etape, self._voie)

    def etapes_visibles(self) -> list[Etape]:
        return etapes_de_la_voie(self._parcours, self._voie)

    def detecter_voie(self, rappel: Callable[[str], None]) -> None:
        """Cherche, dans l'ordre, une voie déjà en place sur le serveur (sa
        `detection` répond 0) et appelle `rappel(voie_id)` — ou `rappel("")`.
        Lecture seule et sans sudo : rien n'est demandé à l'utilisateur."""
        emb = self._parcours.embranchement
        toutes = list(emb.voies if emb else ())
        par_liste = [v for v in toutes if v.conteneurs or v.images]
        voies = [v for v in toutes if v.detection]
        if not (voies or par_liste) or self._ssh is None:
            return rappel("")

        def apres_liste(res) -> None:
            nonlocal voies
            if res.exit_code == 0:
                trouvee = voie_installee(res.stdout, par_liste)
                if trouvee:
                    return rappel(trouvee)
                # Liste lue : ces voies-là sont tranchées, pas besoin de leur repli.
                voies = [v for v in voies if v not in par_liste]
            essayer(0)

        def essayer(i: int) -> None:
            if i >= len(voies):
                return rappel("")
            cmd = substituer_jetons(voies[i].detection, self._jetons(""))
            self._ssh.run_async(
                cmd,
                lambda res: rappel(voies[i].voie_id) if res.exit_code == 0 else essayer(i + 1),
            )

        if par_liste:
            return self._ssh.run_async(CMD_CONTENEURS_IMAGES, apres_liste)
        essayer(0)

    def _set(self, etape_id: str, etat: Etat, constate: bool = True) -> None:
        if etat != Etat.EN_COURS and etape_id == self._execution_id:
            self._execution_id = None
            self._phase = ""
        self._etats[etape_id] = etat
        self.etat_change.emit(etape_id, etat)
        if constate:
            self.etat_constate.emit(etape_id, etat)
        self._emettre_progression()

    def amorcer(self, etats: dict[str, Etat]) -> None:
        """Reprend des états DÉCLARÉS par la personne lors d'une session
        précédente (étape manuelle cochée, étape passée), lus dans l'état rangé
        sur le serveur. Seulement sur une étape encore « non vérifiée », sans
        signal d'état (ce n'est pas un nouveau constat) ; la progression suit.
        Les autres souvenirs (« en place », « à faire ») ne sont jamais repris :
        ils se revérifient. Une étape manuelle qui a un check non plus : pour
        elle, c'est le check qui fait foi (le « C'est fait » rangé ne sert que
        d'affichage jusqu'à la vérification)."""
        change = False
        for etape_id, etat in etats.items():
            if etat not in (Etat.COCHEE, Etat.PASSEE):
                continue
            etape = self._map.get(etape_id)
            if etat == Etat.COCHEE and (etape is None or etape.check):
                continue
            if self._etats.get(etape_id) != Etat.NON_VERIFIEE:
                continue
            self._etats[etape_id] = etat
            change = True
        if change:
            self._emettre_progression()

    def _emettre_progression(self) -> None:
        # Les étapes d'une autre voie ne comptent pas : elles ne sont pas affichées.
        etats = [self._etats[e.etape_id] for e in self.etapes_visibles()]
        total = sum(1 for e in etats if e != Etat.NON_CONCERNEE)
        fait = sum(1 for e in etats if est_en_place(e))
        self.progression.emit(fait, total)

    # ------------------------------------------------------ API publique page
    def emettre_sortie(self, etape_id: str, texte: str) -> None:
        """Émet du texte de sortie (utilisable par une action spéciale)."""
        if texte:
            self.sortie.emit(etape_id, texte)

    def definir_jeton(self, nom: str, valeur: str) -> None:
        """Mémorise un jeton produit par une action `speciale`, pour les étapes
        suivantes (ex. le chemin de la clé privée choisie à l'étape « autoriser
        la clé », réutilisé dans l'étape d'essai du tunnel). `nom` inclut les
        `__` d'encadrement ; une valeur vide est ignorée (le défaut reste)."""
        if valeur:
            self._jetons_dyn[nom] = str(valeur)

    def marquer_reussie(self, etape_id: str) -> None:
        """Fin de succès d'une action `speciale` (fournie par la page).

        Si l'étape a une `verification`, elle est jouée maintenant, comme
        après des commandes ordinaires : l'action dit « j'ai fini », la
        vérification constate le résultat sur le serveur (02/01/2027, à la
        place d'une fenêtre de confirmation pour les étapes du coffre). Un
        échec y est donc vu tout de suite, pas des jours plus tard."""
        etape = self._map.get(etape_id)
        if etape is not None and etape.type == "speciale" and etape.verification:
            self._exec_verification(etape)
            return
        self._set(etape_id, Etat.REUSSIE)

    def marquer_echouee(self, etape_id: str, message: str = "") -> None:
        """Fin d'échec d'une action `speciale`."""
        if message:
            self.sortie.emit(etape_id, message)
        self._set(etape_id, Etat.ECHOUEE)

    def passer(self, etape_id: str) -> None:
        """Marque l'étape comme volontairement ignorée (« Ignorer », optionnelle)."""
        self._set(etape_id, Etat.PASSEE)

    def ne_plus_ignorer(self, etape_id: str) -> None:
        """« Ne plus ignorer » : l'étape ignorée redevient « non vérifiée »
        (elle compte de nouveau comme à faire). Sans effet sur un autre état."""
        if self._etats.get(etape_id) == Etat.PASSEE:
            self._set(etape_id, Etat.NON_VERIFIEE)

    def cocher_manuelle(self, etape_id: str, coche: bool = True) -> None:
        """Coche/décoche une étape manuelle (« C'est fait »)."""
        self._set(etape_id, Etat.COCHEE if coche else Etat.NON_VERIFIEE)

    def commandes_affichees(self, etape: Etape) -> list[str]:
        """Commandes de l'étape APRÈS substitution — celles montrées à l'écran."""
        jetons = self._jetons(etape.etape_id)
        return [substituer_jetons(c.shell, jetons) for c in etape.commandes]

    def preparer_apercu(self, etape: Etape, rappel: Callable) -> None:
        """Appelle `rappel(texte)` avec ce que l'étape enverra au serveur,
        `rappel(None)` si on ne sait pas le dire à l'avance.

        Étape ordinaire : ses commandes substituées, tout de suite. Étape
        `speciale` : son fournisseur d'aperçu, qui peut d'abord LIRE sur le
        serveur (réglages, clé publique) — le rappel est alors asynchrone.
        Avant le 31/12/2026, une étape spéciale n'avait rien à montrer et la
        fenêtre affirmait à tort qu'aucune commande n'était envoyée."""
        if etape.type == "speciale":
            fournisseur = self._apercus.get(etape.action_id)
            if fournisseur is None:
                rappel(None)
                return
            fournisseur(etape, rappel)
            return
        rappel("\n".join(self.commandes_affichees(etape)))

    def blocs_affiches(self, etape: Etape) -> list[BlocAColler]:
        """Blocs à coller APRÈS substitution des jetons de l'étape."""
        jetons = self._jetons(etape.etape_id)
        return [
            BlocAColler(
                titre=substituer_jetons(b.titre, jetons),
                contenu=substituer_jetons(b.contenu, jetons),
                destination=substituer_jetons(b.destination, jetons),
                langage=substituer_jetons(b.langage, jetons),
                explication=substituer_jetons(b.explication, jetons),
                chemin_serveur=substituer_jetons(b.chemin_serveur, jetons),
                annotations=tuple(
                    (substituer_jetons(f, jetons), substituer_jetons(t, jetons))
                    for f, t in b.annotations
                ),
            )
            for b in etape.blocs
        ]

    def texte_substitue(self, etape: Etape, texte: str) -> str:
        """Applique la substitution de jetons de l'étape à un texte (explication…)."""
        return substituer_jetons(texte, self._jetons(etape.etape_id))

    # ------------------------------------------------------------ jetons/sudo
    def _jetons(self, etape_id: str) -> dict[str, str]:
        if etape_id not in self._aleas:
            self._aleas[etape_id] = alea_hex()
        etape = self._map.get(etape_id)
        user = self._user_pour_etape(etape)
        host = self._host_pour_etape(etape)
        host_lan = self._host_lan_pour_etape(etape)

        p_host = self._hosts.get("primaire", host)
        r_host = self._hosts.get("replica", "")
        r_user = "replicator"

        # Port SSH du primaire (config du profil). Sert au tunnel de réplication
        # (partie réplica du parcours postgresql) : si l'utilisateur a déplacé SSH derrière
        # un autre port, le tunnel le suit tout seul. Défensif : les doubles de
        # config des tests n'exposent pas cette clé.
        try:
            port_primaire = self._config.get("install_port")
        except Exception:  # noqa: BLE001 — double de test minimal
            port_primaire = None
        port_primaire = str(port_primaire) if port_primaire else "22"

        # Port SSH de la connexion CIBLE de l'étape (jeton `__PORT__`) : celui
        # saisi dans la méthode de connexion de la page Installation — primaire
        # (`install_port`) ou second serveur (`install_second_port`). Sert aux
        # commandes `ssh` MONTRÉES à l'utilisateur (essai du tunnel) : sans lui,
        # elles viseraient le port 22 alors que l'appli s'est connectée ailleurs.
        cible = getattr(etape, "cible", "primaire") if etape else "primaire"
        cle_port = "install_port" if cible in ("primaire", "locale", "") else "install_second_port"
        try:
            port_cible = self._config.get(cle_port)
        except Exception:  # noqa: BLE001 — double de test minimal
            port_cible = None
        port_cible = str(port_cible) if port_cible else "22"

        # Domaine racine déclaré sur l'écran de connexion (optionnel — brique
        # « domaine d'installation ») : les recettes qui en ont besoin (le
        # blueprint Pangolin pour l'instant) le reprennent tel quel ; à défaut,
        # le placeholder historique « exemple.fr » ne change aucun comportement.
        try:
            domaine = str(self._config.get("install_domaine") or "").strip()
        except Exception:  # noqa: BLE001 — double de test minimal
            domaine = ""

        stacks_dir = _sans_slash_final(self._config.get("stacks_dir"))
        try:
            data_externe = bool(self._config.get("install_apps_data_external"))
            data_racine = str(self._config.get("install_apps_data_root") or "")
        except Exception:  # doubles de test et anciens fournisseurs de config
            data_externe, data_racine = False, ""

        def donnees(application: str, sous_dossier: str) -> str:
            return chemin_donnees_application(
                data_externe,
                data_racine,
                application,
                f"{stacks_dir}/{application}/{sous_dossier}",
            )

        from core.fuseau import fuseau_du_pc
        from core.mediatheque import mediatheque_deplacee

        base = {
            "__USER__": user,
            "__HOST__": host,
            "__HOST_LAN__": host_lan,
            "__PORT__": port_cible,
            "__DOMAINE__": domaine or "exemple.fr",
            # Fuseau horaire de CE PC (07/12/2026) : Base saine règle le serveur
            # dessus. Nom IANA contrôlé, Europe/Paris à défaut (core/fuseau.py).
            "__FUSEAU__": fuseau_du_pc(),
            "__PRIMARY_HOST__": p_host,
            "__PRIMARY_SSH_PORT__": port_primaire,
            "__REPLICA_HOST__": r_host,
            "__REPLICA_USER__": r_user,
            "__REPLICA_PASSWORD__": self._replica_password,
            "__STACKS_DIR__": stacks_dir,
            # Dossier des sauvegardes EFFECTIF (disque externe compris), pas le
            # réglage interne brut (12/12/2026).
            "__BACKUP_DIR__": _sans_slash_final(destination_sauvegarde(self._config).dir),
            "__OPENCLOUD_DATA_DIR__": donnees("opencloud", "data"),
            "__NEXTCLOUD_DATA_DIR__": donnees("nextcloud", "data"),
            "__SFTPGO_DATA_DIR__": donnees("sftpgo", "donnees"),
            "__SFTP_DATA_DIR__": donnees("sftp", "data"),
            "__NAVIDROME_MUSIC_DIR__": donnees("navidrome", "music"),
            # Médiathèque partagée du parcours *arr (15/11/2026) : suit, elle aussi,
            # l'option « données des applications sur un autre disque » — c'est le
            # plus gros dossier de tous. Sans l'option : l'emplacement historique,
            # à côté des stacks.
            # Déplacée depuis la page Stockage (26/11/2026) : son nouveau chemin.
            "__MEDIATHEQUE_DIR__": mediatheque_deplacee(self._config) or chemin_donnees_application(
                data_externe, data_racine, "mediatheque", f"{stacks_dir}/mediatheque"
            ),
            "__MARIADB_DATA_DIR__": donnees("mariadb", "data"),
            "__REDIS_DATA_DIR__": donnees("redis", "data"),
            "__MONGODB_DATA_DIR__": donnees("mongodb", "data"),
            "__INFLUXDB_DATA_DIR__": donnees("influxdb", "data"),
            "__ALEA__": self._aleas[etape_id],
            # Second aléa de l'étape, distinct du premier (14/10/2026) : quand une
            # même recette a besoin de DEUX secrets (mot de passe root et mot de
            # passe applicatif, mot de passe et jeton), ils ne doivent pas être
            # identiques — connaître l'un ne doit pas livrer l'autre.
            "__ALEA_2__": self._aleas.setdefault(f"{etape_id}#2", alea_hex()),
            # Défaut lisible tant qu'aucune action n'a renseigné la vraie clé.
            "__CLE_TUNNEL_CLIENT__": "~/.ssh/VOTRE_CLE",
            # Clé publique de CE PC (« type corps-base64 »), posée par la page
            # (`definir_jeton`). Par défaut, une valeur qui ne figure dans aucun
            # authorized_keys : sans clé sur ce PC, le check « clé déjà posée »
            # du parcours Base saine doit répondre NON (revue du 10/11/2026).
            "__CLE_PC__": VALEUR_SANS_CLE_PC,
            "__POSTGRES_CONTAINER__": nom_conteneur_postgres(self._config),
        }
        # Les jetons produits par une action (`definir_jeton`) priment sur les défauts.
        base.update(self._jetons_dyn)
        return base

    def _preparer(
        self, texte: str, etape_id: str, entree: str = ""
    ) -> tuple[str, str | None]:
        """Substitue les jetons puis réécrit `sudo`. Retourne (cmd, input_data).

        `entree` (`Commande.entree`) est destinée au PROGRAMME lancé. Avec un
        `sudo` réécrit, elle suit le mot de passe sudo sur le même stdin, après
        un saut de ligne : `sudo -S` lit sa ligne octet par octet et laisse la
        suite au programme (même mécanique que `preparer_sudo`, entrée LUKS).
        `-k` force alors sudo à lire ce mot de passe même s'il en a un en cache :
        sans lui, la ligne du mot de passe partirait au programme.
        """
        jetons = self._jetons(etape_id)
        cmd = substituer_jetons(texte, jetons)
        donnees = substituer_jetons(entree, jetons) if entree else ""
        etape = self._map.get(etape_id)
        user = self._user_pour_etape(etape)
        cible = etape.cible if etape else "primaire"
        sudo_pw = self._sudo_pws.get(cible)
        if user != "root" and contient_sudo(cmd):
            cmd = reecrire_sudo(cmd)
            if not donnees:
                return cmd, sudo_pw
            cmd = cmd.replace("sudo -S -p '' ", "sudo -S -k -p '' ", 1)
            return cmd, (sudo_pw or "").rstrip("\n") + "\n" + donnees
        return cmd, (donnees or None)

    def _etape_a_besoin_sudo(self, etape: Etape) -> bool:
        """Vrai si un check/condition/commande/vérification invoque `sudo`."""
        user = self._user_pour_etape(etape)
        if user == "root":
            return False
        textes = [etape.condition, etape.check, etape.verification, etape.constat]
        textes += [c.shell for c in etape.commandes]
        return any(t and contient_sudo(t) for t in textes)

    def _assurer_sudo(self, etape: Etape | None = None) -> bool:
        """Obtient le mot de passe sudo pour la cible de l'étape."""
        cible = etape.cible if etape else "primaire"
        if cible in self._sudo_pws:
            return True
        if self._demander_sudo is None:
            return False
        import inspect
        sig = inspect.signature(self._demander_sudo)
        if len(sig.parameters) > 0:
            pw = self._demander_sudo(cible)
        else:
            pw = self._demander_sudo()
        if pw is None:
            return False
        self._sudo_pws[cible] = pw
        return True

    # ------------------------------------------------------------ vérification
    def verifier_tout(self, etape_ids: Iterable[str] | None = None) -> None:
        """Condition + check de chaque étape VISIBLE, en séquence (audit du serveur).

        `etape_ids` : seulement celles-là (témoin d'un logiciel du catalogue
        pris dans un autre parcours), avec les mêmes signaux de fin et de panne."""
        etapes = self.etapes_visibles()
        if etape_ids is not None:
            voulues = set(etape_ids)
            etapes = [e for e in etapes if e.etape_id in voulues]
        for e in etapes:
            if self._etape_a_besoin_sudo(e):
                self._assurer_sudo(e)
        self._verifier_suite(etapes, 0)

    def verifier(self, etape_id: str) -> None:
        """Vérifie une seule étape (condition + check) — bouton « Vérifier »."""
        etape = self._map.get(etape_id)
        if etape is None or (etape.type == "manuelle" and not (etape.condition or etape.check)):
            return
        if self._etape_a_besoin_sudo(etape):
            self._assurer_sudo(etape)
        self._verifier_condition(etape, lambda: None)

    def _verifier_suite(self, etapes: list[Etape], i: int) -> None:
        if i >= len(etapes):
            self.verification_terminee.emit()
            return
        etape = etapes[i]
        suite = lambda: self._verifier_suite(etapes, i + 1)  # noqa: E731
        if etape.type == "manuelle" and not (etape.condition or etape.check):
            return suite()
        # Une panne arrête tout : les étapes suivantes ne sont pas vérifiées.
        self._verifier_condition(etape, suite, panne=self.verification_interrompue.emit)

    # ------------------------------------------------------------ pannes
    @staticmethod
    def motif_technique(res, cmd: str) -> str:
        """Le résultat dit-il quelque chose du SERVEUR, ou seulement de la
        liaison ? "" pour un vrai constat (code 0 ou code d'échec ordinaire) ;
        sinon le motif d'une panne, qui ne doit JAMAIS être pris pour un constat
        (« non concernée », « à faire ») ni rangé sur le serveur :
        - code -1 : connexion perdue, délai dépassé, erreur locale (SshService) ;
        - code 255 : celui de ssh quand la liaison elle-même a échoué ;
        - mot de passe sudo refusé ou absent (`est_refus_sudo`)."""
        from core.ssh import est_refus_sudo  # import local : pas de cycle au chargement

        texte = f"{res.stderr or ''}\n{res.stdout or ''}"
        if res.exit_code in (-1, 255):
            if "pas de réponse du serveur" in texte.casefold():
                return "pas de réponse du serveur dans le délai"
            return "connexion au serveur perdue"
        if est_refus_sudo(cmd, texte):
            return "mot de passe sudo refusé ou non fourni"
        return ""

    def _verification_impossible(self, etape: Etape, motif: str,
                                 panne: Callable[[str], None] | None) -> None:
        """Panne pendant une vérification : l'état de l'étape ne change pas."""
        self.sortie.emit(etape.etape_id, f"Vérification impossible : {motif}.")
        if panne is not None:
            panne(motif)

    def _echec_technique(self, etape_id: str, motif: str) -> None:
        """Panne pendant une exécution : échec affiché, rien de constaté."""
        self.sortie.emit(etape_id, motif)
        self._set(etape_id, Etat.ECHOUEE, constate=False)

    def _verifier_condition(self, etape: Etape, suite: Callable[[], None],
                            panne: Callable[[str], None] | None = None) -> None:
        if not etape.condition:
            return self._verifier_check(etape, suite, panne)
        cmd, inp = self._preparer(etape.condition, etape.etape_id)

        def apres(res):
            motif = self.motif_technique(res, cmd)
            if motif:
                return self._verification_impossible(etape, motif, panne)
            if res.exit_code != 0:
                self._set(etape.etape_id, Etat.NON_CONCERNEE)
                return suite()
            self._verifier_check(etape, suite, panne)

        ssh = self._service_pour_etape(etape)
        if ssh is None:
            return self._signaler_cible_indisponible(etape, suite)
        ssh.run_async(cmd, apres, input_data=inp)

    def _verifier_check(self, etape: Etape, suite: Callable[[], None],
                        panne: Callable[[str], None] | None = None) -> None:
        passee = self._etats.get(etape.etape_id) == Etat.PASSEE
        if not etape.check:
            # Sans check, rien ne prouve que l'étape est faite. Une étape
            # passée le reste : « Passer » est un choix, pas un constat.
            if not passee:
                self._set(etape.etape_id, Etat.A_FAIRE)
            return suite()
        cmd, inp = self._preparer(etape.check, etape.etape_id)

        def apres(res):
            motif = self.motif_technique(res, cmd)
            if motif:
                return self._verification_impossible(etape, motif, panne)
            if res.exit_code == 0:
                self._set(etape.etape_id, Etat.DEJA_FAIT)
            elif not passee:
                # Un check négatif ne change pas une étape passée en « à faire ».
                self._set(etape.etape_id, Etat.A_FAIRE)
            suite()

        ssh = self._service_pour_etape(etape)
        if ssh is None:
            return self._signaler_cible_indisponible(etape, suite)
        ssh.run_async(cmd, apres, input_data=inp)

    # ------------------------------------------------------------ exécution
    def executer(self, etape_id: str) -> None:
        etape = self._map.get(etape_id)
        if etape is None or etape.type == "manuelle":
            return
        if not self.etape_visible(etape):
            # Garde-fou : une étape d'une autre voie ne s'exécute jamais.
            self.sortie.emit(etape_id, "Cette étape appartient à une autre voie : choisissez-la d'abord.")
            return
        if self._etape_a_besoin_sudo(etape) and not self._assurer_sudo(etape):
            self.sortie.emit(etape_id, "Mot de passe sudo requis — action annulée.")
            self._set(etape_id, Etat.A_FAIRE, constate=False)
            return
        self._execution_id = etape_id
        self._arret_demande = False
        self._constats.pop(etape_id, None)    # l'avant/après d'une autre fois
        self._changer_phase(etape_id, "sondes")
        self._set(etape_id, Etat.EN_COURS)
        self._exec_condition(etape)

    # ------------------------------------------------------------ arrêt
    MOTIF_ARRET = "Arrêtée à votre demande."

    def _changer_phase(self, etape_id: str, phase: str) -> None:
        if phase != self._phase:
            self._phase = phase
            self.phase_change.emit(etape_id, phase)

    def parcours_etape_titre(self, etape_id: str) -> str:
        etape = self._map.get(etape_id)
        return etape.titre if etape is not None else ""

    def etape_en_execution(self) -> str | None:
        """L'étape qui s'exécute (une à la fois), quelle que soit celle affichée."""
        if self._execution_id and self._etats.get(self._execution_id) == Etat.EN_COURS:
            return self._execution_id
        return None

    # Ce que peut « Arrêter », pour la barre d'action (`etat_arret`).
    ARRET_POSSIBLE = "possible"              # commande sous pty : interrompue
    ARRET_SANS_COUPURE = "sans_coupure"      # commande sur stdin : peut finir
    ARRET_VERIFICATION = "verification"      # sondes / contrôle final : attendre
    ARRET_IMPOSSIBLE = "impossible"          # étape spéciale

    def etat_arret(self, etape_id: str) -> str:
        """"" si l'étape ne s'exécute pas ; sinon ce que ferait « Arrêter »."""
        etape = self._map.get(etape_id)
        if etape is None or self.etape_en_execution() != etape_id:
            return ""
        if etape.type != "commandes":
            return self.ARRET_IMPOSSIBLE
        if self._phase != "commandes" or self._arret_demande:
            return self.ARRET_VERIFICATION
        # Sans pty (données sur stdin : mot de passe sudo, entrée), fermer le
        # canal n'interrompt pas forcément le programme distant.
        return self.ARRET_SANS_COUPURE if self._commande_sur_stdin else self.ARRET_POSSIBLE

    def peut_arreter(self, etape_id: str) -> bool:
        """« Arrêter » est-il possible pour cette étape, là, maintenant ?

        Seulement pendant ses COMMANDES : pas pendant les sondes (condition,
        check, prérequis) ni le contrôle final, qui durent quelques secondes ;
        jamais pour une étape `speciale`, dont l'action (clé, dialogue, envoi…)
        ne sait pas s'interrompre proprement."""
        return self.etat_arret(etape_id) in (self.ARRET_POSSIBLE, self.ARRET_SANS_COUPURE)

    def arreter(self, etape_id: str) -> bool:
        """Demande l'arrêt de l'étape en cours (bouton « Arrêter »).

        On n'enchaîne plus la commande suivante ; la commande qui tourne est
        arrêtée proprement par son flux (`handle.stop()`, fermeture du canal :
        aucune commande de plus n'est envoyée au serveur). L'étape passe en
        ÉCHOUÉE avec le motif « Arrêtée à votre demande » ; le prochain
        « Vérifier » dira où en est vraiment le serveur. Faux si rien à arrêter.
        """
        if not self.peut_arreter(etape_id):
            return False
        self._arret_demande = True
        flux = self._flux_en_cours
        if flux is not None:
            flux.stop()      # `finished` suivra : `on_done` conclut l'arrêt
        return True

    def _conclure_arret(self, etape_id: str) -> None:
        self._arret_demande = False
        self.sortie.emit(etape_id, self.MOTIF_ARRET)
        self._set(etape_id, Etat.ECHOUEE)

    def _exec_condition(self, etape: Etape) -> None:
        if not etape.condition:
            return self._exec_check(etape)
        cmd, inp = self._preparer(etape.condition, etape.etape_id)

        def apres(res):
            motif = self.motif_technique(res, cmd)
            if motif:
                return self._echec_technique(etape.etape_id, f"Vérification impossible : {motif}.")
            if res.exit_code != 0:
                self._set(etape.etape_id, Etat.NON_CONCERNEE)
                return
            self._exec_check(etape)

        ssh = self._service_pour_etape(etape)
        if ssh is None:
            return self._signaler_cible_indisponible(etape)
        ssh.run_async(cmd, apres, input_data=inp)

    def _exec_check(self, etape: Etape) -> None:
        # Une étape spéciale ignore son check ici : voir la note d'exception en
        # tête de fichier — son action peut avoir un effet local (profil) que le
        # check, purement distant, ne peut pas garantir déjà à jour.
        if not etape.check or etape.type == "speciale":
            return self._exec_requiert(etape)
        cmd, inp = self._preparer(etape.check, etape.etape_id)

        def apres(res):
            motif = self.motif_technique(res, cmd)
            if motif:
                return self._echec_technique(etape.etape_id, f"Vérification impossible : {motif}.")
            if res.exit_code == 0:
                self._set(etape.etape_id, Etat.DEJA_FAIT)
                return
            self._exec_requiert(etape)

        ssh = self._service_pour_etape(etape)
        if ssh is None:
            return self._signaler_cible_indisponible(etape)
        ssh.run_async(cmd, apres, input_data=inp)

    def _exec_requiert(self, etape: Etape) -> None:
        manquants = [r for r in etape.requiert if not est_en_place(self._etats.get(r))]
        # Avant de bloquer, on revérifie chaque prérequis qui n'est pas marqué
        # « en place » : l'état mémorisé peut être faux (parcours ouvert sans
        # « Tout vérifier », étape faite à la main sur le serveur, ancien échec
        # corrigé depuis…). On rejoue simplement sa condition + son check, comme
        # le bouton « Vérifier » : s'il passe, le prérequis devient « déjà en
        # place » et l'étape demandée continue ; sinon il reste rouge et on bloque.
        # Le prérequis n'est jamais EXÉCUTÉ ici, seulement sondé.
        a_sonder = [
            prerequis
            for etape_id in manquants
            if (prerequis := self._map.get(etape_id)) is not None
            and self._est_prerequis_reverifiable(prerequis, self._etats.get(etape_id))
        ]
        if a_sonder:
            return self._verifier_prerequis(etape, a_sonder)
        self._refuser_requiert(etape, manquants)

    @staticmethod
    def _est_prerequis_reverifiable(prerequis: Etape | None, etat: Etat | None) -> bool:
        """Indique si un prérequis peut être sondé automatiquement avant de bloquer.

        Il faut un `check` (sans lui, rien ne prouve que l'étape est faite : une
        étape manuelle sans check reste à cocher par la personne). Une étape en
        cours d'exécution n'est pas sondée : on attend sa fin.
        """
        return bool(
            prerequis
            and prerequis.check
            and etat != Etat.EN_COURS
        )

    def _verifier_prerequis(self, etape: Etape, a_sonder: list[Etape]) -> None:
        """Sonde les prérequis manquants, un à un, avant l'étape demandée."""
        prerequis = a_sonder.pop(0)
        self.sortie.emit(
            etape.etape_id,
            f"Vérification automatique du prérequis : {prerequis.titre}.",
        )

        def suite() -> None:
            if a_sonder:
                return self._verifier_prerequis(etape, a_sonder)
            manquants = [
                requiert for requiert in etape.requiert
                if not est_en_place(self._etats.get(requiert))
            ]
            self._refuser_requiert(etape, manquants)

        # Le check du prérequis peut demander sudo (autre commande, voire autre
        # serveur que l'étape demandée) : on le demande ici, sur le geste
        # « Exécuter » de la personne. Refusé → le check échouera et on bloquera.
        if self._etape_a_besoin_sudo(prerequis):
            self._assurer_sudo(prerequis)
        self._verifier_condition(
            prerequis, suite,
            panne=lambda motif: self._echec_technique(
                etape.etape_id, f"Prérequis non vérifié ({prerequis.titre}) : {motif}."),
        )

    def _refuser_requiert(self, etape: Etape, manquants: list[str]) -> None:
        """Bloque l'étape ou poursuit une fois ses prérequis tous en place."""
        if manquants:
            # Titres lisibles plutôt que les identifiants internes des étapes.
            titres = [
                self._map[r].titre if r in self._map else r for r in manquants
            ]
            self.sortie.emit(
                etape.etape_id,
                "Prérequis manquant(s) : "
                + ", ".join(titres)
                + ". Réalisez d'abord ces étapes.",
            )
            self._set(etape.etape_id, Etat.A_FAIRE)
            return
        self._exec_constat(etape, "avant", lambda: self._exec_action(etape))

    # ------------------------------------------------------------ avant / après
    # Lignes gardées de chaque lecture : le bilan doit tenir sur un 13 pouces.
    CONSTAT_LIGNES_MAX = 12

    def constat(self, etape_id: str) -> dict:
        """{"avant": Lecture | None, "apres": Lecture | None} de la dernière
        exécution de l'étape dans cette session ({} si aucune). Une lecture
        est un couple (code de sortie, texte) ; None = lecture impossible."""
        return dict(self._constats.get(etape_id, {}))

    def constat_affiche(self, etape: Etape) -> str:
        """La commande de lecture telle qu'un humain la tape (jetons remplacés)."""
        return substituer_jetons(etape.constat or "", self._jetons(etape.etape_id))

    def _exec_constat(self, etape: Etape, moment: str, suite: Callable) -> None:
        """Joue la lecture `constat` (moment « avant » ou « apres »), range sa
        sortie, puis appelle `suite()` quoi qu'il arrive : un constat raté ne
        fait jamais échouer l'étape, il n'est juste pas montré."""
        if not etape.constat or etape.type != "commandes":
            return suite()
        ssh = self._service_pour_etape(etape)
        if ssh is None:
            return suite()
        cmd, inp = self._preparer(etape.constat, etape.etape_id)
        etape_id = etape.etape_id

        def apres(res):
            if self.motif_technique(res, cmd):
                lecture = None
            else:
                texte = ((res.stdout or "") + (res.stderr or "")).strip("\n")
                lignes = texte.splitlines()
                if len(lignes) > self.CONSTAT_LIGNES_MAX:
                    lignes = lignes[:self.CONSTAT_LIGNES_MAX] + ["…"]
                lecture = (res.exit_code, "\n".join(l.rstrip() for l in lignes))
            self._constats.setdefault(etape_id, {})[moment] = lecture
            suite()

        try:
            ssh.run_async(cmd, apres, input_data=inp)
        except Exception:  # noqa: BLE001 — une lecture en plus ne bloque jamais
            suite()

    def _reussir(self, etape: Etape) -> None:
        """Étape réussie : lecture « après » d'abord (le bilan la montre dès
        que l'état change), puis REUSSIE."""
        self._exec_constat(etape, "apres", lambda: self._set(etape.etape_id, Etat.REUSSIE))

    def _exec_action(self, etape: Etape) -> None:
        if etape.type == "speciale":
            action = self._actions.get(etape.action_id)
            if action is None:
                self.sortie.emit(
                    etape.etape_id, f"Action spéciale inconnue : {etape.action_id!r}."
                )
                self._set(etape.etape_id, Etat.ECHOUEE)
                return
            try:
                action(self, etape)
            except Exception as exc:  # noqa: BLE001
                self.marquer_echouee(etape.etape_id, f"Erreur dans l'action : {exc}")
            return
        self._exec_commandes(etape, list(etape.commandes))

    def _exec_commandes(self, etape: Etape, restantes: list[Commande]) -> None:
        if self._arret_demande and self._execution_id == etape.etape_id:
            # Arrêt demandé avant la commande suivante (ou pendant les sondes
            # qui précèdent la première) : on n'en lance plus aucune.
            return self._conclure_arret(etape.etape_id)
        if not restantes:
            return self._exec_verification(etape)
        self._changer_phase(etape.etape_id, "commandes")
        commande = restantes.pop(0)
        total = len(etape.commandes)
        self.commande_progression.emit(
            etape.etape_id, total - len(restantes), total,
            self.texte_substitue(etape, commande.legende) if commande.legende else "",
        )
        cmd, inp = self._preparer(commande.shell, etape.etape_id, commande.entree)
        self._commande_sur_stdin = inp is not None
        ssh = self._service_pour_etape(etape)
        if ssh is None:
            return self._signaler_cible_indisponible(etape)
        etape_id = etape.etape_id
        delai_ms = max(int(commande.timeout), 1) * 1000
        # Dernières lignes reçues : un refus du mot de passe sudo s'y lit.
        dernieres: list[str] = []

        # `stream()` n'a pas l'équivalent du timeout de `run()` (settimeout du
        # canal côté paramiko) : sans ce filet, une commande qui ne répond plus
        # laisserait l'étape « en cours » indéfiniment, faute de réponse. Le
        # délai se réarme à chaque ligne reçue (silence, pas durée totale),
        # comme le comportement qu'il remplace. « Arrêter » (`arreter`) est
        # l'autre sortie, à la main.
        delai = QTimer(self)
        delai.setSingleShot(True)

        def _detacher():
            delai.stop()
            delai.deleteLater()
            handle.line_received.disconnect(on_line)
            handle.finished.disconnect(on_done)
            if self._flux_en_cours is handle:
                self._flux_en_cours = None

        def on_line(ligne):
            self.sortie.emit(etape_id, ligne)
            dernieres.append(ligne)
            del dernieres[:-20]
            delai.start(delai_ms)

        def on_delai():
            _detacher()
            handle.stop()
            # Panne de liaison, pas un constat : l'état rangé ne bouge pas.
            self._echec_technique(etape_id, "Délai dépassé sans réponse du serveur.")

        def on_done(code):
            _detacher()
            if self._arret_demande and self._execution_id == etape_id:
                # Fin du flux arrêté (code -1), ou commande finie juste au
                # moment de l'arrêt : dans les deux cas, on s'arrête là.
                return self._conclure_arret(etape_id)
            if code != 0:
                from core.ssh import CommandResult  # import local : pas de cycle
                motif = self.motif_technique(
                    CommandResult(code, "\n".join(dernieres), "", 0.0), cmd)
                if motif:
                    return self._echec_technique(etape_id, f"Interrompue : {motif}.")
                self._set(etape_id, Etat.ECHOUEE)
                return
            self._exec_commandes(etape, restantes)

        delai.timeout.connect(on_delai)
        delai.start(delai_ms)
        handle = ssh.stream(cmd, input_data=inp)
        self._flux_en_cours = handle
        handle.line_received.connect(on_line)
        handle.finished.connect(on_done)

    def _exec_verification(self, etape: Etape) -> None:
        if not etape.verification:
            self._reussir(etape)
            return
        self._changer_phase(etape.etape_id, "verification")
        cmd, inp = self._preparer(etape.verification, etape.etape_id)

        def apres(res):
            motif = self.motif_technique(res, cmd)
            if motif:
                # Les commandes ont tourné, mais on ne sait pas si elles ont
                # abouti : échec affiché, rien de rangé ; « Vérifier » dira.
                return self._echec_technique(etape.etape_id, f"Vérification impossible : {motif}.")
            texte = (res.stdout or "") + (res.stderr or "")
            if texte.strip():
                self.sortie.emit(etape.etape_id, texte.rstrip())
            if res.exit_code == 0:
                self._reussir(etape)
                return
            detail = _premiere_ligne(res.stderr or res.stdout)
            if detail:
                self.sortie.emit(etape.etape_id, f"Vérification échouée : {detail}")
            self._set(etape.etape_id, Etat.ECHOUEE)

        ssh = self._service_pour_etape(etape)
        if ssh is None:
            return self._signaler_cible_indisponible(etape)
        ssh.run_async(cmd, apres, input_data=inp)


# ============================================================================
#                       CHARGEMENT DU REGISTRE DE PARCOURS
# ============================================================================
def charger_parcours(parcours_id: str):
    """Charge `parcours/<id>.py` → (Parcours, FAKE_ETAT, FAKE_CHECKS).

    Module absent ou en erreur → None (ignoré silencieusement, comme les modules
    de pages). Chaque fichier de parcours est ainsi autonome.
    """
    import importlib

    try:
        module = importlib.import_module(f"parcours.{parcours_id}")
        parcours = module.get_parcours()
        fake_etat = list(getattr(module, "FAKE_ETAT", []))
        fake_checks = list(getattr(module, "FAKE_CHECKS", []))
    except Exception:  # noqa: BLE001 — parcours contribué invalide → ignoré
        return None
    if not isinstance(parcours, Parcours):
        return None
    return parcours, fake_etat, fake_checks


def charger_fake_constats() -> list:
    """Réponses factices des lectures avant / après (`Etape.constat`) de tous
    les parcours : `FAKE_CONSTATS` de chaque fichier, liste de
    (regex, marqueur, sortie sans le marqueur, sortie avec le marqueur).
    La sortie suit donc l'état simulé : l'« avant » montre le serveur tel
    qu'il était, l'« après » tel que l'étape l'a laissé."""
    import importlib

    try:
        from parcours import PARCOURS_IDS
    except Exception:  # noqa: BLE001
        return []
    reponses = []
    for pid in PARCOURS_IDS:
        try:
            module = importlib.import_module(f"parcours.{pid}")
        except Exception:  # noqa: BLE001 — parcours invalide : ignoré, comme ailleurs
            continue
        reponses += list(getattr(module, "FAKE_CONSTATS", []))
    return reponses


def charger_tous_les_parcours() -> list:
    """Charge tous les parcours de `PARCOURS_IDS` (ceux qui se chargent bien)."""
    try:
        from parcours import PARCOURS_IDS
    except Exception:  # noqa: BLE001
        return []
    resultats = []
    for pid in PARCOURS_IDS:
        charge = charger_parcours(pid)
        if charge is not None:
            resultats.append(charge)
    return resultats
