"""core/etat_applications.py — une ligne par application, pour « Mes applications ».

Rassemble ce que quatre lectures disent séparément (applications déclarées,
fichiers de sauvegarde, conteneurs présents, envois vers le second serveur) et
répond à une seule question par application : est-elle protégée, et où ?

Fonctions pures : ni Qt ni SSH.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from core import fraicheur_sauvegarde as fs
from core.backup_sources import SourceSauvegarde, conteneurs_requis
from core.programme_serveur import decrire_contenu

# Genres de lignes.
DECLAREE = "declaree"        # sauvegardée par l'application
AU_COFFRE = "coffre"         # seulement envoyée au coffre hors-site
A_PROTEGER = "a_proteger"    # installée, recette de sauvegarde connue
INCONNUE = "inconnue"        # installée, contenu à préciser à la main
A_RATTACHER = "a_rattacher"  # déclarée, son conteneur a sans doute changé de nom
ORPHELINE = "orpheline"      # déclarée, mais plus aucun conteneur
ANCIENNE = "ancienne"        # des fichiers, mais plus de déclaration

CLE_IGNOREES = "sauvegarde_ignorees"

# Nom, projet Compose et image de chaque conteneur, arrêtés compris.
CMD_CONTENEURS = (
    "docker ps -a --format "
    "'{{.Names}}|{{.Label \"com.docker.compose.project\"}}|{{.Image}}'"
)

# Images sans donnée propre à sauvegarder (comparées au nom court de l'image).
_SANS_DONNEES = {
    "watchtower", "glances", "dozzle", "autoheal", "docker-socket-proxy", "socket-proxy",
    "flaresolverr", "gotenberg", "tika", "whoami", "hello-world", "rest-server",
}
_CACHES = {"redis", "valkey", "memcached", "dragonfly", "keydb"}
_BASES = {"postgres", "mariadb", "mysql", "mongo", "influxdb", "postgis", "pgvector",
          "pgautoupgrade", "timescaledb"}


# ============================================================================
#                              CONTENEURS
# ============================================================================
@dataclass(frozen=True)
class Conteneur:
    nom: str
    projet: str = ""
    image: str = ""

    @property
    def image_courte(self) -> str:
        """« ghcr.io/x/Redis:7@sha256… » → « redis »."""
        return self.image.split("@")[0].rsplit("/", 1)[-1].split(":")[0].lower()

    @property
    def service(self) -> str:
        """Nom du service Compose, déduit de « projet-service-1 »."""
        nom = re.sub(r"[-_]\d+$", "", self.nom)
        for separateur in "-_":
            if self.projet and nom.startswith(self.projet + separateur):
                return nom[len(self.projet) + 1:]
        return nom


def lire_conteneurs(sortie) -> list[Conteneur]:
    """Relit `CMD_CONTENEURS` (blancs, CRLF et espaces insécables tolérés)."""
    trouves = []
    for ligne in str(sortie or "").replace("\u00a0", " ").splitlines():
        champs = [c.strip() for c in ligne.split("|")]
        if champs[0]:
            champs += ["", ""]
            projet = "" if champs[1] == "<no value>" else champs[1]
            trouves.append(Conteneur(champs[0], projet, champs[2]))
    return trouves


def _cle(texte) -> str:
    return re.sub(r"[^a-z0-9]", "", str(texte or "").lower())


def _regrouper(libres: list[Conteneur], pris: set[str], tous: list[Conteneur],
               parents: dict[str, set[str]], proteges: set[str]) -> list[tuple[Conteneur, list[Conteneur]]]:
    """(conteneur principal, compagnons) des installations encore inconnues.

    Dans un même projet Compose, base, cache et conteneurs de même image
    accompagnent l'application. Les autres conteneurs d'un projet déjà protégé
    en font partie seulement si le projet porte le nom de l'application : un
    unique compose « maison » peut en réunir dix sans rapport. Une base que la
    sauvegarde de son application ne prend pas a TOUJOURS sa ligne : l'ignorer
    ferait dire « protégée » d'une application sans ses données (28/12/2026).
    `proteges` : conteneurs déjà couverts par une sauvegarde."""
    groupes: list[tuple[Conteneur, list[Conteneur]]] = []
    projets: dict[str, list[Conteneur]] = {}
    for c in libres:
        projets.setdefault(c.projet or f"\0{c.nom}", []).append(c)
    for projet, membres in projets.items():
        frere = [c for c in tous if c.nom in pris and c.projet and c.projet == projet]
        images = {c.image for c in frere if c.image}
        if any(c.nom in proteges for c in frere):
            groupes += [(c, []) for c in membres if c.image_courte in _BASES]
            membres = [c for c in membres if c.image_courte not in _BASES]
        if frere:
            lies = set().union(*(parents.get(c.nom, set()) | {_cle(c.service)} for c in frere))
            if _cle(projet) in lies:
                continue
        principaux = [c for c in membres
                      if c.image_courte not in _CACHES | _BASES and c.image not in images]
        secondaires = [c for c in membres if c not in principaux]
        if not principaux:
            # Une base ou un cache seul, sans application à côté.
            groupes += [(c, []) for c in secondaires if c.image_courte in _BASES and not frere]
            continue
        vues: dict[str, tuple[Conteneur, list[Conteneur]]] = {}
        for c in principaux:
            cle = c.image or c.nom
            if cle in vues:
                vues[cle][1].append(c)
            else:
                vues[cle] = (c, [])
        lot = list(vues.values())
        if len(lot) == 1:
            lot[0][1].extend(secondaires)
        groupes += lot
    return groupes


# ============================================================================
#                              APPLICATIONS
# ============================================================================
@dataclass
class Application:
    ident: str
    genre: str
    libelle: str
    contenu: str = ""
    local: tuple[str, str] = ("aucune copie", "danger")
    distant: tuple[str, str] = ("aucune copie", "info")
    protegee: bool = False
    compte: bool = True          # entre dans « N applications sur M »
    source: SourceSauvegarde | None = None
    conteneurs: tuple[str, ...] = ()
    avertissement: str = ""

    @property
    def cle(self) -> str:
        """Identifiant UNIQUE de la ligne : un conteneur inconnu peut porter le
        même nom qu'une application déclarée."""
        return f"{self.genre}:{self.ident}"


@dataclass
class Inventaire:
    applications: list[Application] = field(default_factory=list)
    ecartees: list[str] = field(default_factory=list)       # « Pas besoin » de l'utilisateur
    sans_donnees: list[str] = field(default_factory=list)
    conteneurs_lus: bool = False

    @property
    def comptees(self) -> list[Application]:
        return [a for a in self.applications if a.compte]

    @property
    def protegees(self) -> list[Application]:
        return [a for a in self.comptees if a.protegee]

    @property
    def a_proteger(self) -> list[Application]:
        return [a for a in self.applications if a.genre in (A_PROTEGER, INCONNUE)]


def _etat_local(entrees, ident, complet, maintenant, seuil) -> tuple[str, str]:
    if complet is not None:
        frais = fs.age_days(complet, maintenant) < seuil
        return fs.format_age(complet, maintenant), "ok" if frais else "warning"
    dates = [e.mtime for e in entrees if e.category == ident]
    if dates:
        return f"incomplète ({fs.format_age(max(dates), maintenant)})", "warning"
    return "aucune copie", "danger"


def _etat_distant(source, ident, etat_coffre, copie, maintenant) -> tuple[str, str]:
    """Meilleure des deux copies possibles : coffre hors-site ou copie simple.

    `copie` : `None` si la copie simple n'est pas réglée, sinon le résultat de
    `backup_distant.lire_etat_envoi` (réussi ?, epoch), `()` si aucun envoi."""
    envoi = fs.envoi_coffre(source, ident, etat_coffre)
    if envoi is not None and envoi.mtime is not None:
        age = fs.age_days(envoi.mtime, maintenant)
        return (f"coffre, {fs.format_age(envoi.mtime, maintenant)}",
                "ok" if age < fs.SEUIL_COFFRE_JOURS else "warning")
    if copie is not None and getattr(source, "copie_distante", False):
        if not copie:
            return "copie prévue, jamais faite", "warning"
        reussi, quand = copie
        if reussi:
            return f"copiée {fs.format_age(quand, maintenant)}", "ok"
        return f"copie en échec {fs.format_age(quand, maintenant)}", "warning"
    if envoi is not None:
        return envoi.motif, "warning"
    return "aucune copie", "info"


def construire(*, sources, entrees, conteneurs, etat_coffre=None, copie=None, ignorees=(),
               maintenant: float, rappel_jours: int, jours_programmes=None,
               derniere_complete, calculer_couverture, sources_orphelines,
               conteneur_reel, specs=()) -> Inventaire:
    """L'inventaire complet.

    `conteneurs` : `None` si la lecture a échoué ; aucune absence n'en est
    alors déduite. Les fonctions de la couverture sont reçues en paramètre :
    elles tirent tous les parcours, que `core` n'importe pas."""
    inv = Inventaire(conteneurs_lus=conteneurs is not None)
    conteneurs = list(conteneurs or [])
    noms = "\n".join(c.nom for c in conteneurs)
    actifs = {c.nom for c in conteneurs}
    orphelines = ({s.id for s in sources_orphelines(noms, sources)}
                  if inv.conteneurs_lus else set())
    elements = [e for e in getattr(etat_coffre, "elements", []) if e.actif]
    pris: set[str] = set()
    parents: dict[str, set[str]] = {}

    def prendre(requis, *etiquettes):
        for requis_nom in requis:
            reel = conteneur_reel(requis_nom, actifs)
            if reel:
                pris.add(reel)
                parents.setdefault(reel, set()).update(_cle(e) for e in etiquettes if e)

    # 1. Ce qui est déclaré.
    lies_au_coffre: set[str] = set()
    for source in sources:
        if not fs.a_juger(source.id, source):
            continue
        requis = conteneurs_requis(source)
        prendre(requis, source.id, *requis)
        complet = derniere_complete(entrees, source.id)
        seuil = fs.seuil_jours(source, rappel_jours, jours_programmes)
        verdict = fs.juger(source, source.id, complet, maintenant, seuil, etat_coffre)
        app = Application(
            source.id, DECLAREE, source.libelle or source.id, decrire_contenu(source),
            local=_etat_local(entrees, source.id, complet, maintenant, seuil),
            distant=_etat_distant(source, source.id, etat_coffre, copie, maintenant),
            protegee=verdict.niveau == "ok", source=source, conteneurs=tuple(requis),
            # La configuration du serveur lui-même n'est pas une application.
            compte=bool(requis),
        )
        if source.id in orphelines:
            app.genre, app.protegee, app.compte = ORPHELINE, False, False
            app.avertissement = "Application introuvable sur le serveur"
        elif app.distant[1] != "ok" and (jours_programmes is None or not source.auto):
            app.avertissement = (
                "Pas dans le planning automatique" if jours_programmes is not None
                else "Aucun planning : copies faites à la main seulement")
        lies_au_coffre.update(e.id for e in fs._elements_lies(source, source.id, elements))
        inv.applications.append(app)

    # 2. Ce que seul le coffre hors-site envoie.
    for element in elements:
        prendre([element.conteneur, *(b.conteneur for b in element.bases)],
                element.id, element.conteneur)
        if element.id in lies_au_coffre:
            continue
        distant = _etat_distant(None, element.id, etat_coffre, None, maintenant)
        inv.applications.append(Application(
            element.id, AU_COFFRE, element.libelle or element.id,
            " et ".join((["fichiers"] if element.chemins else [])
                        + (["base de données"] if element.bases else [])),
            local=("pas de copie locale", "info"), distant=distant,
            protegee=distant[1] == "ok", conteneurs=(element.conteneur,),
        ))

    # 3. Ce qui tourne sans être protégé.
    ignorees = set(ignorees)
    par_image = {}
    for spec in specs:
        requis = conteneurs_requis(spec)
        if len(requis) == 1:        # une base à côté ne se devine pas par l'image
            par_image.setdefault(requis[0].lower(), spec)
    declares = {s.id for s in sources}
    proteges = set(pris)        # avant les recettes seulement proposées
    if inv.conteneurs_lus:
        manques, _couvertes = calculer_couverture(noms, sources)
        for spec in manques:
            requis = conteneurs_requis(spec)
            reels = {conteneur_reel(n, actifs) for n in requis} - {None}
            if reels and reels <= pris:
                continue        # déjà protégée sous un autre nom, ou par le coffre
            prendre(requis, spec.id, *requis)
            app = Application(
                spec.id, A_PROTEGER, spec.libelle or spec.id, decrire_contenu(spec),
                source=spec, conteneurs=tuple(requis))
            absents = [n for n in requis if conteneur_reel(n, actifs) is None]
            if absents:
                # La recette ne suffit pas : à compléter dans le formulaire.
                app.genre = INCONNUE
                app.avertissement = "Conteneur introuvable : " + ", ".join(absents)
            _ranger(inv, ignorees, app)
        libres = []
        for c in conteneurs:
            if c.nom in pris:
                continue
            if c.image_courte in _SANS_DONNEES or (not c.image and c.nom in _SANS_DONNEES):
                inv.sans_donnees.append(c.nom)
            else:
                libres.append(c)
        for principal, compagnons in _regrouper(
                libres, pris, conteneurs, parents, proteges):
            # Reconnue par son image quand son nom ne dit rien (« npm-app-1 »).
            spec = par_image.get(principal.image_courte)
            perdue = _application_perdue(inv, principal, spec)
            if perdue is not None and principal.nom not in ignorees:
                perdue.genre, perdue.compte = A_RATTACHER, True
                perdue.conteneurs = tuple(c.nom for c in (principal, *compagnons))
                perdue.source = _rattacher(perdue.source, principal, compagnons)
                perdue.avertissement = (f"Son conteneur a disparu, mais « {principal.nom} » "
                                        "lui ressemble : à rattacher")
                continue
            if spec is not None and spec.id not in declares:
                declares.add(spec.id)
                spec = _renommer(spec, principal.nom)
                _ranger(inv, ignorees, Application(
                    spec.id, A_PROTEGER, spec.libelle or spec.id, decrire_contenu(spec),
                    source=spec, conteneurs=(principal.nom,)))
                continue
            _ranger(inv, ignorees, Application(
                principal.nom, INCONNUE,
                principal.projet if principal.projet and compagnons
                else principal.nom if principal.image_courte in _BASES
                else _nom_lisible(principal),
                "base de données" if principal.image_courte in _BASES else "contenu à préciser",
                conteneurs=tuple(c.nom for c in (principal, *compagnons))))

    # 4. Des fichiers sans déclaration : on les montre, sans les compter.
    connus = {a.ident for a in inv.applications} | {s.id for s in sources}
    for ident in sorted({e.category for e in entrees} - connus):
        inv.applications.append(Application(
            ident, ANCIENNE, ident if fs.a_juger(ident, None) else "Versions rapatriées du coffre",
            "fichiers de sauvegarde conservés",
            compte=False))
        dernier = max(e.mtime for e in entrees if e.category == ident)
        inv.applications[-1].local = (fs.format_age(dernier, maintenant), "info")
    ordre = {A_PROTEGER: 0, INCONNUE: 0, A_RATTACHER: 0, DECLAREE: 1, AU_COFFRE: 1, ORPHELINE: 2, ANCIENNE: 3}
    inv.applications.sort(key=lambda a: (
        ordre[a.genre], a.protegee, not a.compte, a.libelle.lower()))
    return inv


def _renommer(spec: SourceSauvegarde, nom: str) -> SourceSauvegarde:
    """La recette, visant le conteneur `nom` (recettes à un seul conteneur)."""
    composantes = {}
    for champ in ("archive", "base", "base_maria", "base_mongo", "base_redis", "base_influx"):
        partie = getattr(spec, champ)
        if partie is not None:
            composantes[champ] = replace(partie, conteneur=nom)
    return replace(spec, **composantes)


def _application_perdue(inv: Inventaire, principal: Conteneur, spec) -> Application | None:
    """L'application déclarée, sans conteneur, à qui `principal` ressemble : même
    nom, même service, même projet, ou image de la même recette."""
    noms = {_cle(principal.nom), _cle(principal.service), _cle(principal.projet)} - {""}
    if spec is not None:
        noms.add(_cle(spec.id))
    return next((a for a in inv.applications
                 if a.genre == ORPHELINE and _cle(a.ident) in noms), None)


# Composante d'une source → images de base qui peuvent la porter.
_IMAGES_PAR_BASE = {
    "base": {"postgres", "postgis", "pgvector", "pgautoupgrade", "timescaledb"},
    "base_maria": {"mariadb", "mysql"},
    "base_mongo": {"mongo"},
    "base_redis": {"redis", "valkey", "keydb", "dragonfly"},
    "base_influx": {"influxdb"},
}


def _rattacher(source: SourceSauvegarde, principal: Conteneur,
               compagnons: list[Conteneur]) -> SourceSauvegarde:
    """La source, visant les conteneurs d'aujourd'hui. Une base introuvable garde
    son ancien nom : l'utilisateur la corrige dans le formulaire."""
    composantes = {}
    if source.archive is not None:
        composantes["archive"] = replace(source.archive, conteneur=principal.nom)
    for champ, images in _IMAGES_PAR_BASE.items():
        partie = getattr(source, champ)
        if partie is None:
            continue
        reel = next((c.nom for c in (*compagnons, principal) if c.image_courte in images), None)
        if reel is not None:
            composantes[champ] = replace(partie, conteneur=reel)
    return replace(source, **composantes)


def _nom_lisible(conteneur: Conteneur) -> str:
    """« listmonk-app-1 » → « listmonk » ; un service propre garde son nom."""
    if conteneur.projet and conteneur.service in ("app", "web", "server", "main", "db"):
        return conteneur.projet
    return conteneur.service or conteneur.nom


def _ranger(inv: Inventaire, ignorees: set[str], app: Application) -> None:
    if app.ident in ignorees:
        inv.ecartees.append(app.libelle)
    else:
        inv.applications.append(app)


def phrase(inv: Inventaire) -> tuple[str, str]:
    """(phrase d'en-tête, niveau)."""
    total, ok = len(inv.comptees), len(inv.protegees)
    sans = len(inv.a_proteger)
    retard = total - ok - sans
    if not inv.conteneurs_lus:
        texte = f"{ok} sur {total} à jour" if total else "Aucune application déclarée"
        return f"{texte} (applications installées non lues)", "warning"
    if not total:
        return "Aucune application trouvée sur ce serveur", "info"
    s = "s" if ok > 1 else ""
    texte = f"{ok} application{s} protégée{s} sur {total}"
    suites = []
    if sans:
        suites.append(f"{sans} sans sauvegarde")
    if retard:
        suites.append(f"{retard} à vérifier")
    if suites:
        texte += " : " + ", ".join(suites)
    return texte, "danger" if sans else "warning" if retard else "ok"
