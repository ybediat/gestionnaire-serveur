"""core/coffre_rapatriement.py — rapatrier une version du coffre hors-site.

Phase 2 du coffre (restauration). Le coffre ne restaure RIEN lui-même : il
RAPATRIE une version choisie sous la forme d'une sauvegarde comme les autres :
UN fichier `<destination de sauvegarde>/coffre-rapatrie/<identifiant>_<date>.gsbackup`
(`core/backup_manifest.py`), que la page Restauration liste directement et lit
sur place. La restauration se fait là, avec toutes ses gardes (intégrité,
sauvegarde de sécurité, double confirmation, saisie de RESTAURER).

Le paquet porte l'identifiant `coffre-<élément>` et non celui de l'élément :
son ouverture REMPLACE la déclaration d'une source qui porte le même identifiant, et
l'archive du coffre n'a pas la même base de `tar` (elle part de `/`) que celle
de l'ancien système. Deux sources distinctes ne peuvent donc jamais se
confondre, et l'ancien système n'est pas modifié.

Fonctions PURES (aucun Qt, aucun SSH), comme `core/coffre_restic.py`. Rien ici
n'écrit dans le dépôt du coffre : `dump`, `stats` et `snapshots` seulement, et
chaque commande passe par la garde du principal (`verifier_commande_principal`).

Ce qu'une « version » veut dire. L'envoi de nuit crée plusieurs versions par
élément : une pour ses dossiers, une par base. Rapatrier « cette version »,
c'est prendre celle qu'on a choisie et, pour l'autre moitié de l'élément, la
version la plus PROCHE dans le temps (au plus `ECART_MAX`) : sans cela, un dump
de la veille serait rangé à côté des fichiers du jour. Au-delà (premier envoi
très long), l'utilisateur peut accepter l'écart, dates affichées.

Plusieurs bases : un paquet n'en porte qu'une. Les dossiers et chaque base se
rapatrient alors séparément, en paquets de sources distinctes ; `rappel_bases`
dit ce qu'il reste à rapatrier.
"""
from __future__ import annotations

import hashlib
import posixpath
import re
import shlex
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from core import avancement as av
from core import backup_manifest
from core import backup_sources
from core import coffre_restic as cr
from core import coffre_scripts as cs
from core import paquet_app

# ============================================================================
#                                CONSTANTES
# ============================================================================
# Sous-dossier de la destination de sauvegarde qui reçoit les versions
# rapatriées. Ce n'est le dossier d'aucune source ; la page Restauration liste
# ces fichiers directement et les lit sur place.
DOSSIER_RAPATRIE = "coffre-rapatrie"

# Écart maximal entre la version choisie et l'autre moitié de l'élément.
ECART_MAX = timedelta(hours=6)

SCRIPT_RAPATRIEMENT = "rapatriement.sh"
MANIFESTE_RAPATRIEMENT = "rapatriement.manifest.json"   # écrit par stdin, copié dans le paquet
JOURNAL_RAPATRIEMENT = "rapatriement-demande.log"
FICHIER_ETAT_RAPATRIEMENT = "dernier-rapatriement"      # `<code> <epoch> <identifiant>`
CODE_EN_COURS = -1                                     # écrit au départ du script

# Codes du script (hors codes de restic, qui restent 1 en cas d'échec).
CODE_PLACE_INSUFFISANTE = 20
CODE_DEJA_RAPATRIE = 21

# Marge sur la taille à restaurer pour le contrôle de place (5 %).
MARGE_PLACE_POURCENT = 105

_RE_VERSION = re.compile(r"[0-9a-f]{8,64}")
_RE_DESTINATION = re.compile(r"/[A-Za-z0-9._/+@-]*")


# ============================================================================
#                          CHOIX DES VERSIONS À LIRE
# ============================================================================
def identifiant_paquet(element: cr.ElementCoffre, chemins=None, base: cr.BaseCoffre | None = None) -> str:
    """Identifiant de la source du paquet : `coffre-<élément>`.

    Suivi d'une empreinte courte quand le paquet ne décrit pas la même chose
    que l'élément d'aujourd'hui : dossiers différents (`chemins` de la
    version), ou une seule base d'un élément qui en a plusieurs (`base`).
    L'import remplace une source de même identifiant : sans cette distinction,
    la déclaration de l'un servirait à restaurer les fichiers de l'autre."""
    ident = f"coffre-{element.id}"
    if base is not None:
        marque = f"{base.type}:{base.conteneur}"
        return f"{ident}-{base.type}-{hashlib.sha256(marque.encode()).hexdigest()[:6]}"
    if chemins is not None and set(chemins) != set(element.chemins):
        marque = "\n".join(sorted(chemins))
        return f"{ident}-{hashlib.sha256(marque.encode()).hexdigest()[:6]}"
    return ident


def chemin_dump_base(element: cr.ElementCoffre, base: cr.BaseCoffre) -> str:
    """Chemin sous lequel restic range le dump d'une base (`--stdin-filename`
    est ramené à un chemin absolu par restic)."""
    return "/" + cr.nom_fichier_dump(element, base)


def chemin_pile(element: cr.ElementCoffre) -> str:
    """Chemin sous lequel restic range l'archive de la pile (compose, .env)."""
    return "/" + cr.nom_fichier_pile(element)


def _chemins_compares(version: cr.Version) -> tuple[str, ...]:
    """Chemins de la version, toujours avec le `/` de tête (comparaison)."""
    return tuple("/" + c.lstrip("/") for c in version.chemins)


def base_de_version(version: cr.Version, element: cr.ElementCoffre) -> cr.BaseCoffre | None:
    """La base (actuelle) de l'élément dont cette version est le dump."""
    chemins = _chemins_compares(version)
    for base in element.bases:
        if chemins == (chemin_dump_base(element, base),):
            return base
    return None


def _est_version_base(version: cr.Version, element: cr.ElementCoffre) -> bool:
    return base_de_version(version, element) is not None


def partie_version(version: cr.Version, element: cr.ElementCoffre) -> str:
    """`base`, `pile`, `donnees` (les dossiers), ou `ancienne_base` : un dump
    dont le conteneur n'est plus dans les réglages de l'élément.

    Les dumps et la pile se reconnaissent à leur nom (`/<élément>/…`), que les
    réglages actuels les citent encore ou non : ils ne doivent jamais passer
    pour les dossiers de l'application."""
    if _est_version_base(version, element):
        return "base"
    chemins = _chemins_compares(version)
    if chemins == (chemin_pile(element),):
        return "pile"
    motif = rf"/{re.escape(element.id)}/(?:{'|'.join(cr.TYPES_BASE)})-[^/]+\.sql"
    if not chemins or any(re.fullmatch(motif, c) for c in chemins):
        return "ancienne_base"
    return "donnees"


def _ecart(a: datetime | None, b: datetime | None) -> timedelta | None:
    if a is None or b is None or (a.tzinfo is None) != (b.tzinfo is None):
        return None
    return abs(a - b)


# Ajouté au refus quand AUCUN envoi, même ancien, ne contient la partie.
JAMAIS_AU_COFFRE = (
    " Le coffre n'en contient aucune, même ancienne. Page « Coffre hors-site » : ouvrez "
    "l'application (« Modifier… »), validez pour vérifier ses réglages, faites un envoi, puis "
    "reprenez avec la nouvelle version.")


def choisir_versions(
    versions: list[cr.Version], choisie: cr.Version, element: cr.ElementCoffre,
    accepter_ecart: bool = False,
) -> tuple[dict, list[str]]:
    """({partie: version}, erreurs rédigées). Les parties sont `donnees`
    (dossiers), `base` et `pile` (compose et .env).

    `choisie` est une version de la liste ; chaque autre partie de l'élément
    est la version la plus proche dans le temps, à `ECART_MAX` près (sans
    limite si `accepter_ecart`, choix explicite de l'utilisateur). Les
    dossiers et la base sont OBLIGATOIRES quand l'élément en a (jamais « la
    moitié » d'un élément en silence). La pile est facultative : un élément
    qui n'en a envoyé qu'après coup, ou dont la version est trop ancienne,
    donne un paquet sans pile (l'import le dit).

    Plusieurs bases : la ligne d'une base donne un paquet de cette base
    seule, les autres lignes un paquet des dossiers (voir `rappel_bases`).
    """
    nom = f"« {element.libelle} »"
    if choisie.element_id != element.id:
        return {}, ["Cette version n'appartient pas à cet élément du coffre."]
    if choisie.date is None:
        return {}, ["Cette version n'a pas de date lisible : elle n'est pas rapatriée."]

    if choisie.filet == "brut":
        return {}, ["Cette version contient les fichiers bruts d'une base qui ne répondait plus : "
                    "elle ne se rapatrie pas en paquet."]

    partie_choisie = partie_version(choisie, element)
    if partie_choisie == "ancienne_base":
        return {}, [
            f"Cette version vient d'une base qui n'est plus dans les réglages de {nom}. "
            "Remettez son conteneur dans « Bases » (bouton « Modifier… »), puis réessayez."
        ]
    if partie_choisie == "pile" and not element.pile:
        return {}, [
            f"Cette version contient compose et .env, mais leur dossier n'est plus indiqué pour "
            f"{nom}. Remettez-le (bouton « Modifier… »), puis réessayez."
        ]
    if partie_choisie == "donnees" and not element.chemins:
        return {}, [
            f"Cette version contient des dossiers, mais {nom} n'en a plus dans ses réglages. "
            "Remettez le conteneur et ses dossiers (bouton « Modifier… »), puis réessayez."
        ]
    plusieurs = len(element.bases) > 1
    attendues = []
    if element.chemins and not (plusieurs and partie_choisie == "base"):
        attendues.append("donnees")
    if element.bases and not (plusieurs and partie_choisie != "base"):
        attendues.append("base")
    if element.pile and not (plusieurs and partie_choisie == "base" and element.chemins):
        attendues.append("pile")
    if not {"donnees", "base"} & set(attendues):
        return {}, [f"{nom} a plusieurs bases : choisissez la ligne de l'une d'elles."]

    candidates = [v for v in versions if v.element_id == element.id and v.date is not None
                  and v.filet == choisie.filet]
    heures = int(ECART_MAX.total_seconds() // 3600)
    retenues = {partie_choisie: choisie}
    libelles = {"donnees": "des dossiers", "base": "de la base"}
    erreurs: list[str] = []
    for partie in attendues:
        if partie in retenues:
            continue
        mesurees = [(e, v) for v in candidates if partie_version(v, element) == partie
                    and (e := _ecart(v.date, choisie.date)) is not None]
        proche = min(mesurees, key=lambda x: x[0]) if mesurees else None
        if proche and (proche[0] <= ECART_MAX or (accepter_ecart and partie != "pile")):
            retenues[partie] = proche[1]
        elif partie != "pile":
            fin = (f" La plus proche est du {cr.formater_date(proche[1].date)}."
                   if proche else JAMAIS_AU_COFFRE)
            erreurs.append(
                f"Aucune version {libelles[partie]} de {nom} à moins de {heures} h de "
                f"celle-ci ({cr.formater_date(choisie.date)}).{fin}"
            )
    if erreurs:
        return {}, erreurs
    return retenues, []


@dataclass(frozen=True)
class Envoi:
    """Une ligne de la liste des versions : tout ce qui est parti ensemble
    pour UNE application. Restic en fait plusieurs versions (dossiers, base,
    compose), ce qui n'a pas à se voir dans l'interface."""
    choisie: cr.Version                 # celle qui part au rapatriement
    versions: tuple[cr.Version, ...]    # toutes, la choisie en tête
    contenu: str                        # rédigé, pour l'utilisateur
    complet: bool                       # rien à chercher dans un autre envoi


def grouper_versions(versions, elements) -> list[Envoi]:
    """Versions du coffre → une ligne par application et par envoi, la plus
    récente d'abord.

    Chaque base ou compose rejoint les dossiers les plus PROCHES dans le temps
    (même mesure que `choisir_versions`), et non les précédents : après un
    envoi raté relancé à la main, la base irait sinon avec le mauvais envoi.
    Ce qui reste sans dossiers se regroupe autour de la base. Plusieurs bases :
    chacune garde sa ligne, puisqu'elle se rapatrie à part.
    """
    connus = {e.id: e for e in elements}
    groupes: dict[tuple, list[tuple[str, cr.Version]]] = {}
    envois: list[Envoi] = []
    for version in versions:
        element = connus.get(version.element_id)
        if version.element_id == cr.ELEMENT_LISTE:
            envois.append(Envoi(version, (version,), "Ce que le coffre envoie", True))
        elif version.filet == "brut":
            envois.append(Envoi(version, (version,), "Fichiers bruts d'une base qui ne répondait "
                                "plus (restauration directe seulement)", False))
        else:
            # Application retirée des réglages : ses parties se reconnaissent
            # encore à leur nom.
            repere = element or cr.ElementCoffre(
                id=version.element_id, libelle=version.element_id, conteneur="",
                chemins=(), mode="arret", bases=())
            partie = partie_version(version, repere)
            if partie == "ancienne_base" and element is None:
                partie = "base"
            if partie == "ancienne_base" or version.date is None:
                texte = ("Base qui n'est plus dans les réglages" if partie == "ancienne_base"
                         else "Date illisible")
                envois.append(Envoi(version, (version,), texte, False))
            else:
                groupes.setdefault((version.element_id, version.filet), []).append((partie, version))
    for (ident, _filet), membres in groupes.items():
        element = connus.get(ident)
        plusieurs = element is not None and len(element.bases) > 1
        restants = list(membres)
        for pivot in ("donnees", "base", "pile"):
            lots = [{pivot: v} for p, v in restants if p == pivot]
            restants = [(p, v) for p, v in restants if p != pivot]
            # Les paires les plus proches d'abord : une partie ne va qu'à un lot.
            paires = sorted(
                ((e, i, j) for i, (p, v) in enumerate(restants)
                 if not (plusieurs and p == "base")
                 for j, lot in enumerate(lots)
                 if (e := _ecart(v.date, lot[pivot].date)) is not None and e <= ECART_MAX),
                key=lambda x: x[0])
            pris: set[int] = set()
            for _e, i, j in paires:
                partie, version = restants[i]
                if i not in pris and partie not in lots[j]:
                    lots[j][partie] = version
                    pris.add(i)
            restants = [r for i, r in enumerate(restants) if i not in pris]
            envois += [_envoi(lot, pivot, element, plusieurs) for lot in lots]
    epoque = datetime.min.replace(tzinfo=timezone.utc)
    envois.sort(key=lambda e: e.choisie.date.astimezone(timezone.utc)
                if e.choisie.date else epoque, reverse=True)
    return envois


def _envoi(lot: dict, pivot: str, element: cr.ElementCoffre | None, plusieurs: bool) -> Envoi:
    morceaux = []
    if "donnees" in lot:
        morceaux.append("fichiers")
    if "base" in lot:
        base = base_de_version(lot["base"], element) if plusieurs else None
        morceaux.append(f"base « {base.conteneur} »" if base else "base de données")
    if "pile" in lot:
        morceaux.append("compose et .env")
    texte = " + ".join(morceaux)
    manque = []
    if element is not None and not plusieurs:
        if element.chemins and "donnees" not in lot:
            manque.append("fichiers")
        if element.bases and "base" not in lot:
            manque.append("base de données")
        if element.pile and "pile" not in lot:
            manque.append("compose et .env")
    if manque:
        texte += f" (absent de cet envoi : {', '.join(manque)})"
    elif plusieurs:
        texte += (" (se rapatrie à part)" if pivot == "base" else " (chaque base a sa ligne)")
    autres = tuple(v for p, v in lot.items() if p != pivot)
    return Envoi(lot[pivot], (lot[pivot], *autres), texte[0].upper() + texte[1:],
                 element is not None and not plusieurs and not manque)


def rappel_bases(element: cr.ElementCoffre) -> str:
    """Ce qu'il reste à rapatrier quand l'élément a plusieurs bases, "" sinon."""
    if len(element.bases) < 2:
        return ""
    noms = ", ".join(b.conteneur for b in element.bases)
    return (
        f"« {element.libelle} » a {len(element.bases)} bases ({noms}) : chacune se rapatrie "
        "à part. Rapatriez la ligne des dossiers ET la ligne de chaque base de la même nuit, "
        "sinon l'application restaurée serait incomplète. Avant de restaurer une de ces "
        "bases, arrêtez l'application qui s'en sert."
    )


# ============================================================================
#                          LE PAQUET ET SA SOURCE
# ============================================================================
def horodatage(date: datetime) -> str:
    """`AAAAMMJJ-HHMMSS` à l'heure de ce PC : le nommage de toutes les
    sauvegardes (`<id>_<ts>.tar.gz`)."""
    local = date.astimezone() if date.tzinfo else date
    return local.strftime("%Y%m%d-%H%M%S")


def date_horodatage(ts: str) -> str:
    """JJ/MM/AAAA à HH:MM d'un `AAAAMMJJ-HHMMSS`, "" s'il est illisible."""
    try:
        return datetime.strptime(ts, "%Y%m%d-%H%M%S").strftime("%d/%m/%Y à %H:%M")
    except ValueError:
        return ""


def nom_fichier_base(base: cr.BaseCoffre, ts: str) -> str:
    """Nommage de la page Sauvegardes : la page Restauration en déduit le type
    (`all_…` Postgres, `maria-all_…` MariaDB) et la cible vient du dossier."""
    return f"{'maria-all' if base.type == 'mariadb' else 'all'}_{ts}.sql.gz"


def source_depuis_element(
    element: cr.ElementCoffre, chemins=None, base: cr.BaseCoffre | None = None,
    ident: str = "",
) -> backup_sources.SourceSauvegarde:
    """La source déclarée par le paquet. Aucun secret : des noms de variables
    d'environnement du conteneur, jamais leurs valeurs.

    * dossiers → archive de `/` : les chemins du coffre sont des chemins DANS
      le conteneur, restic les range sans le `/` de tête dans le tar ;
    * Postgres → compte par défaut du conteneur (`compte` vide) : le compte
      du coffre n'est pas un compte du registre de cette appli ;
    * MariaDB → utilisateur et variable de mot de passe du coffre.

    `chemins` : ceux DE LA VERSION rapatriée, pas ceux des réglages actuels.
    La sauvegarde de sécurité d'une restauration copie les chemins déclarés :
    des chemins d'aujourd'hui laisseraient écraser sans filet un dossier que
    seule l'ancienne version contient. `base` : celle du paquet. Sans
    arguments : l'élément tel qu'il est réglé.
    """
    if chemins is None and base is None:
        chemins = element.chemins
        base = element.bases[0] if element.bases else None
    archive = None
    if chemins:
        relatifs = " ".join(shlex.quote(c.lstrip("/")) for c in chemins)
        archive = backup_sources.ArchiveSpec(
            conteneur=element.conteneur,
            chemins=relatifs,
            base="/",
            mode="arret" if element.mode == "arret" else "exec",
        )
    base_pg = None
    base_maria = None
    if base is not None:
        if base.type == "postgres":
            base_pg = backup_sources.BaseSpec(conteneur=base.conteneur)
        elif base.type == "mariadb":
            base_maria = backup_sources.BaseMariaSpec(
                conteneur=base.conteneur,
                user=base.utilisateur or "root",
                mdp_env=base.mdp_env or "MYSQL_ROOT_PASSWORD",
            )
    detail = f", base {base.conteneur}" if base is not None and len(element.bases) > 1 else ""
    return backup_sources.SourceSauvegarde(
        id=ident or identifiant_paquet(element),
        libelle=f"{element.libelle} (coffre{detail})",
        maintenance=("nextcloud_occ"
                     if element.mode == "maintenance_nextcloud" and archive is not None else ""),
        archive=archive,
        base=base_pg,
        base_maria=base_maria,
    )


def est_source_rapatriee(source) -> bool:
    """Source déclarée par l'ouverture d'une version du coffre : elle sert à
    restaurer, rien n'est à sauvegarder sous ce nom. Le libellé compte autant que
    l'identifiant (une application peut s'appeler `coffre-fort`), et une source
    que l'utilisateur a passée en automatique redevient ordinaire."""
    return (source is not None and source.id.startswith("coffre-") and not source.auto
            and re.search(r" \(coffre(, base [^()]+)?\)$", source.libelle or "") is not None)


@dataclass(frozen=True)
class PlanRapatriement:
    """Tout ce qu'il faut pour rapatrier UNE version d'un élément."""

    element: cr.ElementCoffre
    ts: str
    donnees: cr.Version | None
    base_version: cr.Version | None
    paquet: str                   # <destination>/coffre-rapatrie/<id>_<ts>.gsbackup
    fichiers: dict                # rôle (donnees, base, stack) → nom de fichier
    pile_version: cr.Version | None = None
    base: cr.BaseCoffre | None = None   # la base du paquet

    @property
    def id(self) -> str:
        if self.donnees is None and len(self.element.bases) > 1:
            return identifiant_paquet(self.element, base=self.base)
        return identifiant_paquet(
            self.element, self.donnees.chemins if self.donnees is not None else None)

    @property
    def source(self) -> backup_sources.SourceSauvegarde:
        return source_depuis_element(
            self.element, self.donnees.chemins if self.donnees is not None else (),
            self.base, self.id)

    @property
    def nom_manifeste(self) -> str:
        return backup_manifest.nom_manifeste(self.id, self.ts)

    @property
    def nom_empreintes(self) -> str:
        return backup_manifest.nom_empreintes(self.id, self.ts)

    @property
    def dossier_partiel(self) -> str:
        """Dossier de travail : la sauvegarde n'apparaît sous son vrai nom
        qu'une fois COMPLÈTE (renommage)."""
        return posixpath.join(posixpath.dirname(self.paquet),
                              f".{self.id}_{self.ts}.rapatrie-part")


def dossier_support(destination_dir: str) -> str:
    """Dossier des versions rapatriées. Son nom n'est celui d'aucune source :
    la rotation automatique, qui range par source, n'y touche donc jamais."""
    return posixpath.join(posixpath.normpath(destination_dir), DOSSIER_RAPATRIE)


def construire_plan(
    versions: list[cr.Version],
    choisie: cr.Version,
    element: cr.ElementCoffre,
    destination_dir: str,
    accepter_ecart: bool = False,
) -> tuple[PlanRapatriement | None, list[str]]:
    """Plan prêt à lancer, ou (None, erreurs rédigées)."""
    destination = posixpath.normpath(str(destination_dir or ""))
    if not _RE_DESTINATION.fullmatch(destination) or destination == "/":
        return None, ["Le dossier de sauvegarde de ce serveur n'est pas utilisable."]
    retenues, erreurs = choisir_versions(versions, choisie, element, accepter_ecart)
    if erreurs:
        return None, erreurs
    donnees, version_base, pile = (retenues.get(p) for p in ("donnees", "base", "pile"))
    for version in (donnees, version_base, pile):
        if version is not None and not _RE_VERSION.fullmatch(version.id):
            return None, ["Identifiant de version illisible : rien n'est rapatrié."]
    if donnees is not None:
        # Ces chemins viennent du coffre et finissent dans une déclaration.
        try:
            for valeur in donnees.chemins:
                cr.valider_chemin_conteneur(valeur)
        except ValueError:
            return None, ["Les dossiers de cette version ont un nom inattendu : rien n'est rapatrié."]
    ts = horodatage(choisie.date)
    base = base_de_version(version_base, element) if version_base is not None else None
    provisoire = PlanRapatriement(element, ts, donnees, version_base, "", {}, pile, base)
    ident = provisoire.id
    fichiers: dict = {}
    if donnees is not None:
        fichiers["donnees"] = f"{ident}_{ts}.tar.gz"
    if base is not None:
        fichiers["base"] = nom_fichier_base(base, ts)
    if pile is not None:
        fichiers["stack"] = paquet_app.nom_stack_archive(ident, ts)
    return replace(
        provisoire, fichiers=fichiers,
        paquet=posixpath.join(dossier_support(destination),
                              backup_manifest.nom_paquet(ident, ts)),
    ), []


def contenu_du_plan(plan: PlanRapatriement) -> str:
    """Ce que le paquet contiendra, dit à l'utilisateur avant de lancer."""
    morceaux = []
    if plan.donnees is not None:
        morceaux.append(f"les dossiers (version du {cr.formater_date(plan.donnees.date)})")
    if plan.base_version is not None:
        morceaux.append(f"la base {plan.base.conteneur} (version du "
                        f"{cr.formater_date(plan.base_version.date)})")
    if plan.pile_version is not None:
        morceaux.append(f"compose et .env (version du {cr.formater_date(plan.pile_version.date)})")
    return ", ".join(morceaux)


def libelle_paquet(chemin_manifeste: str) -> str:
    """« app — 20/12/2026 à 04:30 » d'après le nom du `.gsbackup` (ou du
    manifeste, ancien format) ; le chemin tel quel s'il ne suit pas le nommage."""
    nom = posixpath.basename(chemin_manifeste)
    if nom.endswith(backup_manifest.SUFFIXE_PAQUET):
        ident, _, ts = nom.removesuffix(backup_manifest.SUFFIXE_PAQUET).rpartition("_")
    else:
        ident, ts = paquet_app.id_et_ts_depuis_manifeste(nom)
    date = date_horodatage(ts)
    if not ident or not date:
        return chemin_manifeste
    return f"{ident.removeprefix('coffre-')} — {date}"


def manifeste_du_plan(plan: PlanRapatriement, serveur: str = "Coffre hors-site") -> str:
    """Contenu JSON du manifeste (écrit par stdin, voir `build_ecrire_manifeste_cmd`) :
    celui des autres sauvegardes `.gsbackup`. Le rôle `stack` (compose et .env)
    et `dossier_stack` s'y ajoutent quand la version les contient."""
    formats = {"donnees": ("fichiers", "tar.gz"), "stack": (backup_manifest.ROLE_STACK, "tar.gz"),
               "base": ("base", "mariadb-sql.gz" if plan.base is not None
                        and plan.base.type == "mariadb" else "postgres-sql.gz")}
    manifeste = backup_manifest.construire(
        plan.source, horodatage=plan.ts, serveur=serveur, empreintes=plan.nom_empreintes,
        artefacts=[{"role": formats[role][0], "format": formats[role][1], "fichier": nom}
                   for role, nom in plan.fichiers.items()])
    if "stack" in plan.fichiers:
        manifeste["dossier_stack"] = plan.element.pile
    return backup_manifest.en_json(manifeste)


# ============================================================================
#                              COMMANDES RESTIC
# ============================================================================
def _debut(args: list[str]) -> list[str]:
    # Même attente de verrou que l'envoi : un nettoyage en cours sur le second
    # serveur retarde la lecture au lieu de la faire échouer.
    return ["--retry-lock", cr.ATTENTE_VERROU, *args]


def commande_dump_dossiers(version: cr.Version) -> str:
    """Tar de TOUTE la version (`/`), chemins relatifs à `/` : c'est la base
    `/` de la source du paquet. Les attributs étendus (métadonnées
    d'OpenCloud) sont dans l'archive, propriétaires et droits aussi."""
    return cr.commande_restic_hote(_debut(["dump", "--archive", "tar", version.id, "/"]))


def commande_dump_base(version: cr.Version, element: cr.ElementCoffre,
                       base: cr.BaseCoffre | None = None) -> str:
    """Le dump d'une base, tel qu'il a été envoyé (non compressé)."""
    return cr.commande_restic_hote(
        _debut(["dump", version.id, chemin_dump_base(element, base or element.bases[0])])
    )


def commande_dump_pile(version: cr.Version, element: cr.ElementCoffre) -> str:
    """L'archive de la pile (tar.gz), telle qu'elle a été envoyée : déjà
    compressée, donc écrite sans passer par gzip."""
    return cr.commande_restic_hote(_debut(["dump", version.id, chemin_pile(element)]))


def commande_taille(version: cr.Version) -> str:
    """Taille que prendra la version une fois restaurée (`total_size`)."""
    return cr.commande_restic_hote(
        _debut(["--json", "stats", "--mode", "restore-size", version.id])
    )


# ============================================================================
#                        SCRIPT DE RAPATRIEMENT (PRINCIPAL)
# ============================================================================
def build_ecrire_manifeste_cmd() -> str:
    """Dépose le manifeste du plan sur le principal (par stdin)."""
    return cr.build_ecrire_fichier_cmd(MANIFESTE_RAPATRIEMENT)


def build_ecrire_script_cmd() -> str:
    return cr.build_ecrire_fichier_cmd(SCRIPT_RAPATRIEMENT)


def build_lancer_cmd() -> str:
    """Lance le script DÉTACHÉ de la connexion (comme « Envoyer maintenant ») :
    une version de plusieurs Go se rapatrie en plusieurs minutes, fermer
    l'application ne doit pas la couper. L'appli suit le journal ; `setsid -w`
    rend le code du script."""
    script = cr._shell(cr.chemin(SCRIPT_RAPATRIEMENT))
    journal = cr._shell(cr.chemin(JOURNAL_RAPATRIEMENT))
    corps = (
        "umask 077\n"
        f": > {journal} || exit 1\n"
        f"setsid -w nohup sh {script} > {journal} 2>&1 < /dev/null &\n"
        "P=$!\n"
        f"tail -n +1 --pid=\"$P\" -f {journal}\n"
        'wait "$P"'
    )
    return f"sh -c {shlex.quote(corps)}"


def build_lire_etat_cmd() -> str:
    return cr.build_lire_fichier_cmd(FICHIER_ETAT_RAPATRIEMENT)


# Écriture directe du tar, sans passer par des fichiers séparés : les assembler
# ensuite demanderait deux fois la place. La taille d'un membre n'est connue
# qu'après coup, donc son en-tête (512 octets réservés) est écrit à la fin. C'est
# `tar` qui le fabrique, d'après un fichier creux de la même taille. Le paquet
# fini est relu par `tar` avant d'être rangé.
_FONCTIONS_TAR = """\
membre_debut() { DEBUT=$(stat -c %s "$PAQUET") && head -c 512 /dev/zero >> "$PAQUET"; }
membre_fin() {
    TAILLE=$(( $(stat -c %s "$PAQUET") - DEBUT - 512 ))
    [ "$TAILLE" -ge 0 ] || return 1
    mkdir -p "$COFFRE/.entete" && truncate -s "$TAILLE" "$COFFRE/.entete/$1" || return 1
    tar --format=gnu --mode=600 --owner=0 --group=0 --numeric-owner -C "$COFFRE/.entete" -cf - -- "$1" 2>/dev/null \\
        | head -c 512 | dd of="$PAQUET" bs=512 count=1 seek=$((DEBUT / 512)) iflag=fullblock conv=notrunc 2>/dev/null \\
        || return 1
    rm -f -- "$COFFRE/.entete/$1"; rmdir "$COFFRE/.entete" 2>/dev/null
    R=$((TAILLE % 512))
    [ "$R" = 0 ] || head -c $((512 - R)) /dev/zero >> "$PAQUET"
}
relire() { tar --occurrence=1 -xOf "$PAQUET" -- "$1"; echo $? > "$COFFRE/.rc"; }
relu() { [ "$(cat "$COFFRE/.rc" 2>/dev/null)" = 0 ]; }"""


def generer_script_rapatriement(cible: cr.CibleCoffre, plan: PlanRapatriement) -> str:
    """Script `sh` du rapatriement d'UN plan (à poser dans
    `~/.coffre-hors-site/rapatriement.sh`, lancé par `build_lancer_cmd`).

    Sûreté :
      * un seul accès au coffre à la fois, le même verrou que l'envoi de nuit
        (code 75) : jamais de lecture croisée avec une maintenance de l'envoi ;
      * rien n'est écrit dans le dépôt, et le tunnel est refermé en sortie ;
      * la sauvegarde est construite dans un dossier caché puis RENOMMÉE : elle
        n'apparaît jamais à moitié écrite ; ce qui reste d'un échec est retiré
        fichier par fichier (jamais de `rm -r`) ;
      * jamais d'écrasement : la même version déjà rapatriée (code 21) est
        laissée telle quelle ; une autre date a son propre dossier, donc les
        restes d'un essai coupé net ne la gênent pas ;
      * une seule copie sur le disque : le `.gsbackup` est écrit au fil de la
        lecture (`_FONCTIONS_TAR`) ;
      * place contrôlée avant d'écrire (code 20), puis chaque archive relue
        (`gzip -t`) et chaque dump vérifié non vide : un dump qui échoue ne
        laisse JAMAIS un fichier « réussi » ;
      * empreintes SHA-256 calculées en relisant le fichier final, vérifiées à
        l'ouverture par la page Restauration.

    Code de sortie : 0 réussi, 1 échec, 20 place insuffisante, 21 déjà
    rapatrié, 75 coffre occupé.
    """
    if not plan.fichiers:
        raise ValueError("Rien à rapatrier.")
    partiel = plan.dossier_partiel
    final = plan.paquet
    parent = posixpath.dirname(final)
    destination = posixpath.dirname(parent)
    q = shlex.quote
    noms = list(plan.fichiers.values())
    nom_paquet = posixpath.basename(final)

    lignes: list[str] = []
    add = lignes.append
    barre = "# " + "=" * 62
    add("#!/bin/sh")
    add(barre)
    add("#  Coffre hors-site : rapatriement d'une version — Gestionnaire Serveur")
    add("#  Fichier GÉNÉRÉ AUTOMATIQUEMENT — NE PAS ÉDITER À LA MAIN.")
    add("#  Lecture seule du dépôt : rien n'est écrit ni effacé dans le coffre.")
    add(barre)
    add("set -u")
    add("umask 077")
    add(f"mkdir -p {cr._shell(cr.DOSSIER)} || exit 1")
    add(cr.debut_script_verrou())
    add("")
    add('COFFRE="$HOME/.coffre-hors-site"')
    add("CODE=1")
    add("log() { echo \"[$(date '+%d/%m/%Y %H:%M:%S')] $*\"; }")
    add("sortir() { CODE=$1; exit \"$1\"; }")
    add("")
    add("# Retire ce que ce script a pu laisser dans le dossier de travail.")
    add("nettoyer_partiel() {")
    add(f"    [ -d {q(partiel)} ] || return 0")
    add(f"    rm -f -- {q(posixpath.join(partiel, nom_paquet))}")
    add(f"    rmdir {q(partiel)} 2>/dev/null || true")
    add("}")
    add("")
    add(av.fonctions_sh())
    add(f"PAQUET={q(posixpath.join(partiel, nom_paquet))}")
    add(_FONCTIONS_TAR)
    add("")
    add("fin() {")
    add("    fin_suivi")
    add("    nettoyer_partiel")
    membres = noms + [plan.nom_empreintes, plan.nom_manifeste]
    add("    rm -f -- " + " ".join(f'"$COFFRE/.entete/{n}"' for n in membres) + ' "$COFFRE/.sommes"')
    add('    rmdir "$COFFRE/.entete" 2>/dev/null')
    add(f"    {cr.build_fermer_tunnel_cmd(cible)}")
    add('    rm -f -- "$COFFRE/.rc"')
    add(f'    echo "$CODE $(date +%s) {plan.id}" > "$COFFRE/{FICHIER_ETAT_RAPATRIEMENT}" 2>/dev/null || true')
    add('    log "Fin du rapatriement, code $CODE"')
    add('    exit "$CODE"')
    add("}")
    add("trap fin EXIT")
    add("trap 'CODE=1; exit 130' INT TERM HUP")
    add("# Lu par la page : un rapatriement tourne (remplacé par le code à la fin).")
    add(f'echo "{CODE_EN_COURS} $(date +%s) {plan.id}" > "$COFFRE/{FICHIER_ETAT_RAPATRIEMENT}" || sortir 1')
    add("")
    add(f'log "Rapatriement de la version du {date_horodatage(plan.ts)} ({_commentaire(plan.element.libelle)})"')
    add(f"[ -d {q(destination)} ] || {{ log \"ERREUR : le dossier de sauvegarde est absent (disque débranché ?)\"; sortir 1; }}")
    add(f"[ ! -e {q(final)} ] || {{ log \"Cette version est déjà rapatriée : rien n'est écrasé\"; sortir {CODE_DEJA_RAPATRIE}; }}")
    add(f"if ! {{ {cr.build_ouvrir_tunnel_cmd(cible)}; }}; then")
    add('    log "ERREUR : impossible d\'ouvrir le tunnel vers le second serveur"')
    add("    sortir 1")
    add("fi")
    add("")

    # --- Place nécessaire, lue dans le dépôt avant d'écrire quoi que ce soit ---
    add("# Place : la taille restaurée de chaque version (marge 5 %).")
    versions = [v for v in (plan.donnees, plan.base_version, plan.pile_version) if v is not None]
    for n, version in enumerate(versions, 1):
        # Espace après `$(` : la commande commence par `(`, et `$((` serait lu comme un calcul.
        add(f"T{n}=$( {commande_taille(version)} 2>/dev/null | "
            "sed -n 's/.*\"total_size\":\\([0-9][0-9]*\\).*/\\1/p' | head -n 1)")
        add(f"[ -n \"$T{n}\" ] || {{ T{n}=0; log \"Taille inconnue (version {n}) : place non vérifiée\"; }}")
    somme = " + ".join(f"T{n}" for n in range(1, len(versions) + 1))
    add(f"BESOIN=$(( (({somme}) / 1024 + 1) * {MARGE_PLACE_POURCENT} / 100 ))")
    add(f"LIBRE=$(df -Pk {q(destination)} 2>/dev/null | awk 'NR==2 {{print $4}}')")
    add(f"if [ -n \"$LIBRE\" ] && [ \"$LIBRE\" -lt \"$BESOIN\" ]; then")
    add('    log "ERREUR : place insuffisante ($LIBRE Kio libres, $BESOIN Kio nécessaires)"')
    add(f"    sortir {CODE_PLACE_INSUFFISANTE}")
    add("fi")
    add("")
    add("nettoyer_partiel")
    add(f"if ! {{ mkdir -p {q(parent)} && mkdir {q(partiel)}; }}; then")
    add('    log "ERREUR : dossier de travail impossible à créer (droits, ou reste d\'un essai coupé)"')
    add("    sortir 1")
    add("fi")
    add("")

    add(': > "$PAQUET" && : > "$COFFRE/.sommes" || { log "ERREUR : écriture impossible"; sortir 1; }')
    # Étapes montrées à l'écran : lecture, contrôle et empreinte de chaque
    # partie. La pile (quelques Ko) ne compte pas.
    etapes = 3 * ((plan.donnees is not None) + (plan.base_version is not None))
    rang = 0

    def verifier_dump(nom: str, libelle: str, commande: str, base: bool,
                      deja_compresse: bool = False) -> None:
        nonlocal rang
        objet = "de la base" if base else "des fichiers"
        n = rang // 3 + 1

        def suivre(action: str, total: str) -> str:
            """Lance le suivi de l'étape ; rend le préfixe du programme mesuré."""
            nonlocal rang
            if deja_compresse:
                return ""
            rang += 1
            add(f'suivre {rang} {etapes} "{total}" "{action} {objet}"')
            return "avec_pid "

        add(f'log "Lecture : {libelle}"')
        add('membre_debut || { log "ERREUR : écriture impossible"; sortir 1; }')
        mesure = suivre("lecture", f"$T{n}")
        sortie = "cat" if deja_compresse else f"{mesure}gzip"
        add(f'{{ {commande} 2>"$COFFRE/rapatriement.err"; echo $? > "$COFFRE/.rc"; }} | {sortie} >> "$PAQUET"')
        add("GZ=$?")
        add("fin_suivi")
        add('RC=$(cat "$COFFRE/.rc" 2>/dev/null || echo 1)')
        add('if [ "$RC" != 0 ] || [ "$GZ" != 0 ]; then')
        add(f'    log "ERREUR : {libelle} illisible (restic $RC, écriture $GZ)"')
        add('    tail -n 3 "$COFFRE/rapatriement.err" 2>/dev/null | while IFS= read -r l; do log "  $l"; done')
        add("    sortir 1")
        add("fi")
        add(f'membre_fin {q(nom)} || {{ log "ERREUR : écriture impossible ({nom})"; sortir 1; }}')
        mesure = suivre("contrôle", "$TAILLE")
        add(f"relire {q(nom)} | {mesure}gzip -t")
        add("GZ=$?; fin_suivi")
        add(f'[ "$GZ" = 0 ] && relu || {{ log "ERREUR : archive illisible ({nom})"; sortir 1; }}')
        if base:
            # Un dump qui échoue en route ne laisse qu'un fichier presque vide.
            add(f'[ "$(relire {q(nom)} 2>/dev/null | gzip -dc 2>/dev/null | head -c 16 | wc -c)" -gt 0 ] || '
                '{ log "ERREUR : le dump est vide"; sortir 1; }')
        mesure = suivre("empreinte", "$TAILLE")
        add(f"SOMME=$(relire {q(nom)} | {mesure}sha256sum | cut -c 1-64)")
        add("fin_suivi")
        add('relu && [ "${#SOMME}" = 64 ] || { log "ERREUR : empreinte non calculée"; sortir 1; }')
        add(f"printf '%s  %s\\n' \"$SOMME\" {q(nom)} >> \"$COFFRE/.sommes\" || sortir 1")
        add(f'log "{libelle} : lu"')

    if plan.donnees is not None:
        verifier_dump(plan.fichiers["donnees"], "dossiers", commande_dump_dossiers(plan.donnees), False)
    if plan.base_version is not None:
        verifier_dump(plan.fichiers["base"], "base de données",
                      commande_dump_base(plan.base_version, plan.element, plan.base), True)

    if plan.pile_version is not None:
        verifier_dump(plan.fichiers["stack"], "compose et .env",
                      commande_dump_pile(plan.pile_version, plan.element), False,
                      deja_compresse=True)

    add("")
    add("# Empreintes et carte d'identité (écrite par l'application), puis fin du tar.")
    for source, nom in ((".sommes", plan.nom_empreintes), (MANIFESTE_RAPATRIEMENT, plan.nom_manifeste)):
        add(f'membre_debut && cat "$COFFRE/{source}" >> "$PAQUET" && membre_fin {q(nom)} '
            f'|| {{ log "ERREUR : {nom} non écrit"; sortir 1; }}')
    add('head -c 1024 /dev/zero >> "$PAQUET" || sortir 1')
    add("# Le tar entier est relu : exactement les fichiers attendus, dans l'ordre.")
    add(f"ATTENDU=$(printf '%s\\n' {' '.join(q(n) for n in membres)})")
    add('[ "$(tar -tf "$PAQUET" 2>/dev/null)" = "$ATTENDU" ] '
        '|| { log "ERREUR : sauvegarde mal formée"; sortir 1; }')
    # Date de la version, pas du rapatriement : c'est elle qu'affichent les listes.
    date = (plan.donnees or plan.base_version).date
    if date is not None:
        add(f'touch -d "@{int(date.timestamp())}" "$PAQUET" 2>/dev/null || true')
    add(f'mv -- "$PAQUET" {q(final)} || {{ log "ERREUR : sauvegarde non rangée"; sortir 1; }}')
    add('log "Sauvegarde prête : elle est dans la liste de la page Restauration"')
    add("sortir 0")
    script = "\n".join(lignes) + "\n"
    cs.verifier_script_principal(script)
    return script


def _commentaire(texte) -> str:
    """Texte sûr pour un message du script : pas de guillemet, pas de `$`."""
    return re.sub(r"[^\w .,()'-]", " ", str(texte or ""), flags=re.UNICODE).replace("'", " ").replace('"', " ").strip()


# ============================================================================
#                              RÉSULTAT AFFICHÉ
# ============================================================================
@dataclass(frozen=True)
class EtatRapatriement:
    code: int
    epoch: int
    identifiant: str


def lire_etat_rapatriement(texte) -> EtatRapatriement | None:
    """`<code> <epoch> <identifiant>` ; None si absent ou illisible."""
    correspondance = re.match(r"\s*(-?\d+)\s+(\d+)\s*([a-z0-9-]*)", cr._normaliser(texte))
    if not correspondance:
        return None
    return EtatRapatriement(int(correspondance.group(1)), int(correspondance.group(2)),
                            correspondance.group(3))


def build_lire_avance_cmd() -> str:
    """Dernière mesure écrite au journal (page rouverte en cours de route)."""
    journal = cr._shell(cr.chemin(JOURNAL_RAPATRIEMENT))
    return f"tail -n 40 {journal} 2>/dev/null | grep '^{av.MARQUE} ' | tail -n 1"


def phrase_rapatriement(etat: EtatRapatriement | None, verrou_pris: bool) -> tuple[str, str]:
    """(phrase, niveau) du dernier rapatriement pour la page, ("", "") si
    aucun. « En cours » demande que le verrou du coffre soit tenu : un script
    tué net laisse sa marque de départ derrière lui."""
    if etat is None:
        return "", ""
    nom = etat.identifiant.removeprefix("coffre-") or "version"
    try:
        quand = datetime.fromtimestamp(etat.epoch).strftime("%d/%m/%Y à %H:%M")
    except (OverflowError, OSError, ValueError):
        quand = "à une date illisible"
    if etat.code == CODE_EN_COURS:
        if verrou_pris:
            return f"Rapatriement de « {nom} » en cours sur le serveur, lancé le {quand}.", "info"
        return (f"Rapatriement de « {nom} » lancé le {quand} : coupé avant la fin. Relancez-le.",
                "probleme")
    message, niveau = message_fin_rapatriement(etat.code)
    return f"Dernier rapatriement, « {nom} », le {quand} : {message}", niveau


def message_fin_rapatriement(code) -> tuple[str, str]:
    """(phrase, niveau d'historique) à la fin d'un rapatriement."""
    try:
        valeur = int(code)
    except (TypeError, ValueError):
        return "Rapatriement interrompu.", "probleme"
    if valeur < 0:
        return (
            "Suivi arrêté : le rapatriement continue sur le serveur, son résultat "
            "s'affichera sur cette page à la fin.",
            "info",
        )
    if valeur == 0:
        return ("Version rapatriée : elle est dans la liste de la page Restauration.", "reussite")
    if valeur == CODE_PLACE_INSUFFISANTE:
        return ("Pas assez de place sur le disque de sauvegarde : rien n'a été écrit.", "probleme")
    if valeur == CODE_DEJA_RAPATRIE:
        return ("Cette version est déjà rapatriée : rien n'a été écrasé. Elle est "
                "dans la liste de la page Restauration.", "info")
    if valeur == cr.CODE_DEJA_EN_COURS:
        return ("Le coffre est occupé (envoi ou autre rapatriement en cours) : "
                "réessayez plus tard.", "probleme")
    return f"Rapatriement en échec (code {valeur}) : voir le détail ci-dessous.", "probleme"

