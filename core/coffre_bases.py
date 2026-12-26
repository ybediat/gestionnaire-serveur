"""core/coffre_bases.py — Trouver la base d'une application, et vérifier
qu'elle se laisse lire, pour la page « Coffre hors-site ».

Fonctions pures (ni Qt ni SSH). Avant, l'utilisateur devait connaître le type
de la base, son conteneur, son compte et le NOM de la variable du mot de
passe ; une erreur ne se voyait qu'au moment de restaurer (WordPress,
21/12/2026). Tout cela se lit sur les conteneurs.

Aucun secret : `build_reperer_bases_cmd` ne fait sortir du serveur que le NOM
des variables d'environnement, coupé côté Docker avant l'affichage.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

from core import coffre_restic as cr

# Du plus au moins prioritaire : l'image MariaDB préfère `MARIADB_…`.
_MDP_MARIA = ("MARIADB_ROOT_PASSWORD", "MYSQL_ROOT_PASSWORD")
_SANS_MDP_MARIA = ("MARIADB_ALLOW_EMPTY_ROOT_PASSWORD", "MYSQL_ALLOW_EMPTY_PASSWORD",
                   "MYSQL_ALLOW_EMPTY_ROOT_PASSWORD")
# Outils AUTOUR d'une base, qui n'en contiennent pas.
_RE_OUTIL = re.compile(r"exporter|backup|admin|postgrest|operator|pgbouncer|proxy")
_NON_GERES = {"mysql": "MySQL", "percona": "MySQL", "mongo": "MongoDB", "influxdb": "InfluxDB"}


@dataclass(frozen=True)
class Conteneur:
    nom: str
    image: str
    projet: str                     # projet Compose, "" sans Compose
    en_marche: bool
    reseaux: frozenset[str]
    variables: frozenset[str]       # NOMS seulement


@dataclass(frozen=True)
class Reperage:
    bases: tuple[cr.BaseCoffre, ...] = ()
    remarques: tuple[str, ...] = ()     # phrases rédigées, pour l'utilisateur


def build_reperer_bases_cmd() -> str:
    """Une ligne par conteneur : `nom|image|projet|marche|réseaux|variables`."""
    fmt = ('{{.Name}}|{{.Config.Image}}|{{index .Config.Labels "com.docker.compose.project"}}|'
           '{{.State.Running}}|{{range $r, $v := .NetworkSettings.Networks}}{{$r}} {{end}}|'
           '{{range .Config.Env}}{{index (split . "=") 0}} {{end}}')
    return f"docker ps -aq | xargs -r docker inspect -f {shlex.quote(fmt)}"


def lire_conteneurs(sortie) -> list[Conteneur]:
    lus = []
    for ligne in cr._nettoyer_sortie(sortie).split("\n"):
        champs = ligne.strip().split("|")
        if len(champs) != 6:
            continue
        try:
            nom = cr.valider_conteneur(champs[0].lstrip("/"))
        except ValueError:
            continue
        lus.append(Conteneur(nom, champs[1].strip(), champs[2].strip().replace("<no value>", ""),
                             champs[3].strip() == "true", frozenset(champs[4].split()),
                             frozenset(champs[5].split())))
    return lus


def moteur(image: str) -> str:
    """`postgres`, `mariadb`, un moteur non géré (`mysql`, `mongo`…), ou ""."""
    chemin = str(image or "").lower().split("@")[0]
    nom = chemin.rsplit("/", 1)[-1].split(":")[0]
    if _RE_OUTIL.search(nom):
        return ""
    # pgvecto-rs / VectorChord (tensorchord) : bases PostgreSQL d'Immich,
    # sans « postgres » dans leur nom (relecture bêta F5).
    if re.search(r"postgres|pgvector|pgvecto-rs|vchord|vectorchord|postgis|timescale", nom):
        return "postgres"
    if "mariadb" in nom:
        return "mariadb"
    return next((cle for cle in _NON_GERES if nom.startswith(cle)), "")


def _base(c: Conteneur) -> tuple[cr.BaseCoffre, str]:
    """(réglages de la base, remarque)."""
    if moteur(c.image) == "postgres":
        # Compte vide = `POSTGRES_USER` du conteneur ; connexion locale en
        # confiance dans les images officielles, donc pas de mot de passe.
        return cr.BaseCoffre(type="postgres", conteneur=c.nom), ""
    variable = next((v for v in _MDP_MARIA if v in c.variables), "")
    base = cr.BaseCoffre(type="mariadb", conteneur=c.nom, utilisateur="root", mdp_env=variable)
    if variable or any(v in c.variables for v in _SANS_MDP_MARIA):
        return base, ""
    return base, (f"« {c.nom} » n'indique pas où trouver son mot de passe administrateur : sa "
                  "lecture sera sans doute refusée.")


def reperer(conteneurs: list[Conteneur], application: str) -> Reperage:
    """Les bases de l'application : celles de SON projet Compose. Une base
    d'un autre projet, sur un réseau commun, est signalée et jamais prise
    d'office : partagée, sa restauration toucherait d'autres applications."""
    app = next((c for c in conteneurs if c.nom == application), None)
    if app is None:
        return Reperage(remarques=("Ce conteneur n'existe pas sur le serveur.",))
    autres = [c for c in conteneurs if c.nom != app.nom and moteur(c.image)]
    proches = [c for c in autres if app.projet and c.projet == app.projet]
    bases, remarques = [], []
    for c in proches:
        if moteur(c.image) in _NON_GERES:
            remarques.append(f"« {c.nom} » est une base {_NON_GERES[moteur(c.image)]} : le coffre "
                             "ne sait pas encore la copier, seulement PostgreSQL et MariaDB.")
            continue
        base, remarque = _base(c)
        bases.append(base)
        if remarque:
            remarques.append(remarque)
    if not proches:
        voisins = [c.nom for c in autres if c.reseaux & app.reseaux
                   and moteur(c.image) not in _NON_GERES]
        if voisins:
            remarques.append(
                "L'application partage toutefois un réseau avec : "
                f"{', '.join(voisins)}. Si l'une d'elles est sa base, ajoutez-la à la main.")
    return Reperage(tuple(bases), tuple(remarques))


def resume(reperage: Reperage) -> str:
    """Ce que la fenêtre dit sous le champ des bases."""
    if reperage.bases:
        noms = ", ".join(f"« {b.conteneur} » ({'PostgreSQL' if b.type == 'postgres' else 'MariaDB'})"
                         for b in reperage.bases)
        debut = f"Trouvé : {noms}."
    else:
        debut = "Aucune base à copier trouvée dans la stack de cette application."
    return " ".join((debut, *reperage.remarques))


# ============================================================================
#                          LA BASE SE LAISSE-T-ELLE LIRE ?
# ============================================================================
def build_essai_base_cmd(base: cr.BaseCoffre) -> str:
    """La commande de l'envoi elle-même, sans les données : même outil, même
    compte, même mot de passe. Rien n'est écrit, rien ne sort du serveur."""
    return f"{cr.commande_dump(base, sans_donnees=True)} > /dev/null"


def expliquer_echec_base(base: cr.BaseCoffre, sortie) -> str:
    """Phrase rédigée d'après les messages connus ; jamais la sortie brute."""
    texte = cr._nettoyer_sortie(sortie).lower()
    nom = f"« {base.conteneur} »"
    if "no such container" in texte:
        return f"Le conteneur {nom} n'existe pas sur le serveur."
    if "is not running" in texte or "is restarting" in texte or "is paused" in texte:
        return f"Le conteneur {nom} n'est pas en marche : démarrez-le, puis réessayez."
    if re.search(r"(mariadb-dump|pg_dumpall)\S*:? .*not found", texte):
        return (f"{nom} ne contient pas l'outil de copie attendu : ce n'est sans doute pas une "
                f"base {'PostgreSQL' if base.type == 'postgres' else 'MariaDB'}.")
    if "access denied" in texte or "authentication failed" in texte or "no password supplied" in texte:
        if base.type == "mariadb" and not base.mdp_env:
            return (f"{nom} refuse la connexion : indiquez le nom de la variable qui porte son mot "
                    "de passe (« Trouver la base » le fait pour vous).")
        cause = (f" Vérifiez le nom de la variable « {base.mdp_env} ». S'il est bon, le mot de passe "
                 "a changé depuis la création de la base." if base.mdp_env else "")
        return f"{nom} refuse le compte ou le mot de passe.{cause}"
    if re.search(r'role ".*" does not exist', texte):
        return (f"Le compte indiqué n'existe pas dans {nom}. Laissez-le vide pour prendre celui "
                "du conteneur.")
    if "can't connect" in texte or "connection to server" in texte:
        return f"{nom} ne répond pas encore : attendez qu'elle ait fini de démarrer, puis réessayez."
    return f"{nom} n'a pas pu être lue, sans raison connue."
