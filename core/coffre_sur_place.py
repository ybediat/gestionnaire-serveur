"""core/coffre_sur_place.py — restaurer une application directement depuis le
coffre hors-site, sans copie intermédiaire sur le serveur.

Le rapatriement (`core/coffre_rapatriement.py`) fabrique un paquet, l'importe,
puis le restaure : il faut plusieurs fois la place de l'application. Ici, les
dossiers sont ramenés SUR PLACE à l'état d'une version (`restic restore
--overwrite … --delete` : seuls les fichiers différents sont réécrits, ceux qui
n'existaient pas dans la version sont supprimés) et chaque base est rechargée
en flux. Même geste pour un serveur vide, une fois compose et .env remis et les
conteneurs créés (sans être démarrés).

Déclenché uniquement par un clic sur la page Restauration, avec aperçu, double
confirmation et saisie. Fonctions PURES (ni Qt ni SSH).

Déroulé du script (détaché de la connexion, sous le verrou du coffre ET celui
de la sauvegarde automatique locale, qui pourrait relancer l'application) :
  1. relire en entier chaque dump dans le coffre, AVANT d'arrêter quoi que ce
     soit ;
  2. arrêter l'application telle qu'elle est À CE MOMENT (pas ses bases) ;
  3. envoyer l'état actuel au coffre : le retour arrière. Un échec ici arrête
     tout et relance l'application. Une base qui ne répond plus, ou dont le
     dump échoue, part en fichiers bruts ; son dossier n'est vidé que si
     l'utilisateur l'a autorisé, sinon rien n'est restauré ;
  4. ramener les dossiers, recharger les bases (ou remettre leurs fichiers
     bruts, pour revenir à un état « avant » pris de cette façon) ;
  5. relancer l'application.
Coupé pendant l'étape 4, l'application RESTE ARRÊTÉE (données à moitié
restaurées) et une marque le note : l'envoi de nuit la saute, et la relance ne
refait pas d'état « avant », puisque le bon est déjà au coffre. Cette marque
ne vaut que tant que l'application n'a pas redémarré : sinon elle a pu servir,
et son état repart au coffre (`lire_situation`). Seule exception à l'envoi
préalable : une application réinstallée dont TOUS les dossiers et toutes les
bases sont vides (`envoi_prealable`).

La garde du principal refuse tout `--delete`. L'exception est ici, et elle est
étroite : seules les commandes exactes fabriquées par
`commande_restaurer_dossiers` et `commande_restaurer_brut` (ou l'essai à
blanc) sont admises, bornées par `--include` aux dossiers de la version ou au
dossier de données d'une base ; tout le reste du script repasse par la garde.
"""
from __future__ import annotations

import json
import posixpath
import re
import shlex
from dataclasses import dataclass, field

from core import coffre_installation as ci
from core import coffre_rapatriement as rap
from core import coffre_restic as cr
from core import coffre_scripts as cs
from core import paquet_app
from core import restauration_suivi as rsuivi
from core.maria_admin import maria_exec
from core.postgres_admin import pg_exec, pg_user_flag
from core.recharge_bases import commande_recharge_maria, commandes_recharge_postgres

# ============================================================================
#                                CONSTANTES
# ============================================================================
SCRIPT = "sur-place.sh"
JOURNAL = "sur-place-demande.log"
FICHIER_ETAT = cs.FICHIER_ETAT_SUR_PLACE          # `<code> <epoch> <élément>`
# + <élément> : `vide <epoch>` (serveur vide, données attendues) ou
# `coupee <epoch> <conteneur>…` (restauration coupée, conteneurs à relancer).
PREFIXE_INACHEVE = cs.PREFIXE_INACHEVE
# + <élément> : conteneurs passés de `restart: always` à `unless-stopped` le
# temps de la restauration (remis à `always` à la fin).
PREFIXE_FIGES = "sur-place-redemarrage-"

# Verrou de la sauvegarde automatique locale (`modules/planificateur.py`,
# `SERVER_BASE_REL` + `sauvegarde.lock`) : copiée « à froid », elle arrête
# puis RELANCE l'application ; elle ne doit pas tourner pendant la restauration.
VERROU_SAUVEGARDE_LOCALE = ".local/share/gestionnaire-serveur/sauvegarde.lock"

CODE_EN_COURS = -1
CODE_ECHEC = 1          # échec avant toute modification (application relancée)
CODE_INACHEVE = 40      # coupé pendant la restauration : application arrêtée
CODE_FILET = 41         # état actuel non envoyé : rien n'a été restauré
CODE_NON_RELANCE = 42   # tout est restauré, mais l'application n'a pas redémarré
CODE_DUMP = 43          # un dump du coffre est illisible ou incomplet
CODE_BASE = 44          # base en fichiers bruts, vidage non autorisé : rien restauré
CODE_SAUVEGARDE = 45    # la sauvegarde automatique locale tourne : rien touché

# Secondes laissées à une base pour répondre ; prolongées jusqu'à la seconde
# valeur tant qu'elle dit démarrer (reprise après un arrêt brutal).
ATTENTE_BASE_S = 120
ATTENTE_DEMARRAGE_S = 900
# Arrêt laissé aux applications (comme la sauvegarde à froid : OpenCloud vide
# ses files en s'éteignant, les 10 s par défaut le couperaient).
ARRET_S = 60

# Dossier de données des images officielles : les SEULS qu'on accepte de vider
# ou de remettre en fichiers bruts.
DOSSIERS_BASE = {
    "postgres": ("/var/lib/postgresql/data", "/var/lib/postgresql"),
    "mariadb": ("/var/lib/mysql",),
}
# Ligne de fin d'un dump complet (écrite par l'outil lui-même, suivie au plus
# de quelques lignes : `\unrestrict` des Postgres récents).
_FIN_DUMP = {
    "postgres": "PostgreSQL database cluster dump complete",
    "mariadb": "Dump completed",
}
_LIGNES_APRES_FIN = 50
# Bases système de MariaDB, jamais supprimées avant un rechargement.
_BASES_SYSTEME_MARIA = ("mysql", "sys", "information_schema", "performance_schema")
_BASES_SYSTEME_PG = ("postgres",)
_RE_NOM_BASE = re.compile(r"[A-Za-z0-9_$.-]{1,64}")

_SECTION = "@@@SUR-PLACE"
_RE_MONTAGE = re.compile(r"/[A-Za-z0-9._/+@-]*")


# ============================================================================
#                         LA VERSION À RESTAURER
# ============================================================================
@dataclass(frozen=True)
class PlanSurPlace:
    element: cr.ElementCoffre
    choisie: cr.Version
    donnees: cr.Version | None
    # Chaque base avec sa version : un dump, ou des fichiers bruts (`filet`
    # « brut ») pour revenir à un état « avant » pris quand elle ne répondait pas.
    bases: tuple[tuple[cr.BaseCoffre, cr.Version], ...] = ()
    pile: cr.Version | None = None
    # Relire le contenu de chaque fichier au lieu de se fier à sa taille et à
    # sa date : plus long, mais voit un fichier abîmé par le disque.
    tout_comparer: bool = False


def _famille(filet: str) -> str:
    """Envois normaux d'un côté, états « avant restauration » (dumps ou
    fichiers bruts) de l'autre : on ne mélange jamais les deux."""
    return "avant" if filet in ("etat", "brut") else ""


def dossier_brut(version: cr.Version, base: cr.BaseCoffre,
                 element: cr.ElementCoffre) -> str:
    """Dossier de données que contient cette version de fichiers bruts de
    `base`, "" si elle n'en est pas une."""
    if version.filet != "brut" or version.element_id != element.id:
        return ""
    if version.base:
        if version.base != base.conteneur:
            return ""
    elif sum(1 for b in element.bases if b.type == base.type) != 1:
        return ""      # ancienne version sans étiquette : ambiguë
    chemins = rap._chemins_compares(version)
    if len(chemins) == 1 and chemins[0] in DOSSIERS_BASE[base.type]:
        return chemins[0]
    return ""


def versions_proposables(element: cr.ElementCoffre, versions) -> list[cr.Version]:
    """Une ligne par envoi : les versions des dossiers, ou celles de la
    première base (dump, ou fichiers bruts d'un état « avant ») quand
    l'élément n'a pas de dossier."""
    retenues = []
    for version in versions:
        if version.element_id != element.id or version.date is None:
            continue
        if element.chemins:
            if version.filet != "brut" and rap.partie_version(version, element) == "donnees":
                retenues.append(version)
        elif element.bases:
            premiere = element.bases[0]
            if version.filet == "brut":
                if dossier_brut(version, premiere, element):
                    retenues.append(version)
            elif rap.base_de_version(version, element) == premiere:
                retenues.append(version)
    return retenues


def libelle_version(version: cr.Version) -> str:
    date = cr.formater_date(version.date)
    if version.filet == "brut":
        return f"{date} (état avant une restauration, fichiers bruts de la base)"
    return f"{date} (état avant une restauration)" if version.filet else date


def construire_plan(versions, choisie: cr.Version, element: cr.ElementCoffre,
                    accepter_ecart: bool = False,
                    tout_comparer: bool = False) -> tuple[PlanSurPlace | None, list[str]]:
    """(plan, erreurs rédigées). Contrairement au rapatriement, TOUTES les
    bases de l'élément sont prises ensemble : sur place, une application à
    moitié ramenée en arrière n'aurait pas de sens."""
    nom = f"« {element.libelle} »"
    if choisie.element_id != element.id or choisie.date is None:
        return None, ["Cette version n'est pas utilisable pour cette application."]
    for base in element.bases:
        if element.chemins and base.conteneur == element.conteneur:
            return None, [f"{nom} a sa base et ses dossiers dans le même conteneur : la "
                          "restauration directe ne sait pas faire. Passez par « Rapatrier "
                          "cette version »."]
    famille = _famille(choisie.filet)
    candidates = [v for v in versions if v.element_id == element.id and v.date is not None
                  and _famille(v.filet) == famille]
    erreurs: list[str] = []
    heures = int(rap.ECART_MAX.total_seconds() // 3600)

    def proche(condition, libelle, facultative=False):
        mesurees = [(ecart, v) for v in candidates if condition(v)
                    and (ecart := rap._ecart(v.date, choisie.date)) is not None]
        meilleure = min(mesurees, key=lambda x: x[0]) if mesurees else None
        if meilleure and (meilleure[0] <= rap.ECART_MAX or (accepter_ecart and not facultative)):
            return meilleure[1]
        if not facultative:
            fin = (f" La plus proche est du {cr.formater_date(meilleure[1].date)}."
                   if meilleure else rap.JAMAIS_AU_COFFRE)
            erreurs.append(f"Aucune version {libelle} de {nom} à moins de {heures} h du "
                           f"{cr.formater_date(choisie.date)}.{fin}")
        return None

    donnees = None
    if element.chemins:
        donnees = proche(lambda v: v.filet != "brut"
                         and rap.partie_version(v, element) == "donnees", "des dossiers")
    bases = []
    for base in element.bases:
        # Un état « avant » a, pour chaque base, soit un dump, soit ses
        # fichiers bruts (dump impossible ce jour-là) : l'un ou l'autre.
        version = proche(
            lambda v, b=base: (rap.base_de_version(v, element) == b and v.filet != "brut")
            or bool(dossier_brut(v, b, element)),
            f"de la base {base.conteneur}")
        if version is not None:
            bases.append((base, version))
    pile = proche(lambda v: v.filet != "brut" and rap.partie_version(v, element) == "pile",
                  "", facultative=True) if element.pile else None
    if erreurs:
        return None, erreurs
    if donnees is not None and set(rap._chemins_compares(donnees)) != set(element.chemins):
        return None, [f"Les dossiers de cette version ne sont pas ceux réglés aujourd'hui pour {nom}. "
                      "Passez par « Rapatrier cette version », sur la page « Coffre hors-site »."]
    for version in (donnees, pile, *(v for _b, v in bases)):
        if version is not None and not rap._RE_VERSION.fullmatch(version.id):
            return None, ["Identifiant de version illisible : rien n'est restauré."]
    return PlanSurPlace(element, choisie, donnees, tuple(bases), pile, tout_comparer), []


def contenu_du_plan(plan: PlanSurPlace) -> str:
    morceaux = []
    if plan.donnees is not None:
        morceaux.append(f"les dossiers ({cr.formater_date(plan.donnees.date)})")
    for b, v in plan.bases:
        brut = ", fichiers bruts" if v.filet == "brut" else ""
        morceaux.append(f"la base {b.conteneur} ({cr.formater_date(v.date)}{brut})")
    return ", ".join(morceaux)


# ============================================================================
#                 1re LECTURE : CE QUI EXISTE SUR LE SERVEUR
# ============================================================================
def _conteneurs(element: cr.ElementCoffre) -> list[str]:
    noms = [element.conteneur] if element.conteneur else []
    return list(dict.fromkeys(noms + [b.conteneur for b in element.bases]))


def dossier_pile(element: cr.ElementCoffre, stacks_dir: str) -> str:
    """Où remettre compose et .env sur CE serveur : même nom de dossier qu'à
    l'origine, sous le dossier des stacks d'ici. "" sans pile."""
    if not element.pile:
        return ""
    return posixpath.join(posixpath.normpath(stacks_dir), posixpath.basename(element.pile))


def nom_projet_compose(dossier: str) -> str:
    """Nom de projet que Docker Compose tire d'un dossier : minuscules, seuls
    a-z 0-9 _ - gardés, sans tiret ni souligné en tête."""
    nom = re.sub(r"[^a-z0-9_-]", "", posixpath.basename(dossier).lower())
    return nom.lstrip("_-")


def _commande_lister_bases(base: cr.BaseCoffre) -> str:
    """Noms des bases que contient ce serveur de bases (lecture seule)."""
    if base.type == "postgres":
        inner = (f"psql {pg_user_flag(base.utilisateur)} "
                 f"-d {shlex.quote(base.base_connexion or 'postgres')} -Atq -c "
                 + shlex.quote("SELECT datname FROM pg_database WHERE NOT datistemplate"))
        return pg_exec(base.conteneur, inner, False, base.mdp_env)
    inner = f"mariadb -u{shlex.quote(base.utilisateur or 'root')} -N -B -e 'SHOW DATABASES'"
    return maria_exec(base.conteneur, inner, base.mdp_env)


NOMS_COMPOSE = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")


def _script_compose_absent(element: cr.ElementCoffre, dossier: str) -> str:
    """Écrit « absent » si aucun fichier compose n'existe, ni là où il serait
    remis, ni à son emplacement d'origine. Un dossier que le compte SSH ne peut
    pas lire ne permet pas de conclure : rien n'est écrit."""
    dossiers = " ".join(shlex.quote(d) for d in dict.fromkeys(
        (dossier, posixpath.normpath(element.pile))))
    return (
        f'A=1; for d in {dossiers}; do\n'
        '    if [ -e "$d" ]; then\n'
        '        if [ -r "$d" ] && [ -x "$d" ]; then\n'
        f'            for f in {" ".join(NOMS_COMPOSE)}; do [ ! -e "$d/$f" ] || A=; done\n'
        '        else A=; fi\n'
        '    elif [ -e "${d%/*}" ] && [ ! -x "${d%/*}" ]; then A=; fi\n'
        'done; [ -z "$A" ] || echo absent'
    )


def build_reconnaissance_cmd(element: cr.ElementCoffre, stacks_dir: str) -> str:
    """Lecture seule, sans tunnel ni secret : conteneurs et leurs démarrages,
    montages, bases contenues, dossier de la stack, volumes d'une ancienne
    installation, marque d'une restauration inachevée."""
    q = shlex.quote
    format_ps = '{{.Names}}|{{.State}}|{{.Label "com.docker.compose.project"}}'
    format_montages = '{{range .Mounts}}{{.Destination}}|{{.RW}}|{{.Source}}{{"\\n"}}{{end}}'
    lignes = [f"echo {_SECTION} conteneurs", f"docker ps -a --format {q(format_ps)} || exit 1"]
    # Dernier démarrage de chaque conteneur : une marque plus ancienne qu'un
    # démarrage de l'application ne vaut plus (elle a pu servir depuis).
    lignes.append(f"echo {_SECTION} demarrages")
    lignes.append("docker ps -aq | xargs -r docker inspect -f "
                  f"{q('{{.Name}}|{{.State.StartedAt}}')} 2>/dev/null")
    for nom in _conteneurs(element):
        lignes.append(f"echo {_SECTION} montages {q(nom)}")
        lignes.append(f"docker inspect -f {q(format_montages)} {q(nom)} 2>/dev/null")
    for n, base in enumerate(element.bases, 1):
        lignes.append(f"echo {_SECTION} bases {n}")
        lignes.append(f"{_commande_lister_bases(base)} 2>/dev/null")
    dossier = dossier_pile(element, stacks_dir)
    if dossier:
        lignes.append(f"echo {_SECTION} stack")
        lignes.append(f"[ ! -e {q(dossier)} ] || echo oui")
        lignes.append(f"echo {_SECTION} compose")
        lignes.append(_script_compose_absent(element, dossier))
        lignes.append(f"echo {_SECTION} volumes")
        lignes.append("docker volume ls -q --filter "
                      f"{q('label=com.docker.compose.project=' + nom_projet_compose(dossier))} "
                      "|| exit 1")
    lignes.append(f"echo {_SECTION} inacheve")
    lignes.append(f"cat {cr._shell(cr.chemin(PREFIXE_INACHEVE + element.id))} 2>/dev/null")
    lignes.append("exit 0")
    return f"sh -c {q(chr(10).join(lignes))}"


@dataclass(frozen=True)
class Montage:
    destination: str
    inscriptible: bool
    source: str


@dataclass
class Situation:
    """Ce que le serveur permet pour cette application."""

    # "presente" : restauration sur place ; "absente" : rien d'elle n'existe,
    # compose et .env à remettre ; "a_creer" : compose et .env déjà remis par
    # un essai précédent, conteneurs à créer.
    cas: str = "presente"
    refus: list[str] = field(default_factory=list)
    # Conteneurs présents mais compose disparu (dossier de la stack supprimé
    # ou déplacé sans retirer les conteneurs) : à remettre avant les données.
    compose_absent: bool = False
    # Une restauration attend (marque VALIDE) : "vide" (application
    # réinstallée) ou "coupee" (restauration coupée en route).
    reprise: bool = False
    marque: str = ""
    # Une marque existait, mais l'application a redémarré depuis : ignorée.
    marque_perimee: bool = False
    membres: tuple[str, ...] = ()            # conteneurs de l'application, hors bases
    arreter: tuple[str, ...] = ()            # ceux en marche à la lecture
    relancer: tuple[str, ...] = ()           # ceux qu'une reprise relance à la fin
    montages: dict = field(default_factory=dict)       # conteneur → [Montage]
    imbriques: tuple[str, ...] = ()          # montages À L'INTÉRIEUR d'un dossier
    dossiers_base: dict = field(default_factory=dict)  # conteneur → dossier de données
    bases_contenues: dict = field(default_factory=dict)  # conteneur → [nom de base]


def _couvre(parent: str, chemin: str) -> bool:
    return chemin == parent or chemin.startswith(parent.rstrip("/") + "/")


def _lire_sections(sortie) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    courante = None
    for ligne in cr._nettoyer_sortie(sortie).split("\n"):
        if ligne.startswith(_SECTION + " "):
            courante = ligne[len(_SECTION) + 1:].strip()
            sections[courante] = []
        elif courante is not None and ligne.strip():
            sections[courante].append(ligne.strip())
    return sections


def lire_marque(lignes) -> tuple[str, int | None, list[str]]:
    """(type, epoch, conteneurs notés) de la marque d'inachèvement ; type ""
    si absente. Forme ancienne (`<epoch> [conteneurs]`) encore lue."""
    mots = " ".join(lignes).split()
    if not mots:
        return "", None, []
    if mots[0] in ("vide", "coupee"):
        genre, mots = mots[0], mots[1:]
    else:
        genre = "coupee" if len(mots) > 1 else "vide"
    try:
        epoch = int(mots[0]) if mots else None
    except ValueError:
        epoch = None
    return genre, epoch, mots[1:]


def _demarrages(lignes) -> dict[str, float]:
    """Conteneur → epoch de son dernier démarrage (0001-01-01 : jamais)."""
    resultat = {}
    for ligne in lignes:
        nom, _, quand = ligne.partition("|")
        date = cr._date_restic(quand)
        if date is not None and date.tzinfo is not None:
            try:
                resultat[nom.lstrip("/")] = date.timestamp()
            except (OverflowError, OSError, ValueError):
                resultat[nom.lstrip("/")] = 0.0
    return resultat


def lire_situation(sortie, plan: PlanSurPlace, elements) -> Situation:
    """Analyse de `build_reconnaissance_cmd`. Tout doute devient un refus
    rédigé : la suite supprime des fichiers."""
    element = plan.element
    nom = f"« {element.libelle} »"
    sections = _lire_sections(sortie)
    situation = Situation()
    if "conteneurs" not in sections or "inacheve" not in sections:
        situation.refus.append("L'état des conteneurs n'a pas pu être lu : rien n'a été modifié.")
        return situation
    genre, epoch_marque, notes = lire_marque(sections["inacheve"])

    # Une base partagée ramènerait aussi l'autre application en arrière.
    for base in element.bases:
        autres = [e.libelle for e in elements if e.id != element.id
                  and any(b.conteneur == base.conteneur for b in e.bases)]
        if autres:
            situation.refus.append(
                f"La base {base.conteneur} sert aussi à {', '.join(autres)} : la restaurer "
                "ramènerait aussi ces applications en arrière.")

    etats: dict[str, tuple[str, str]] = {}
    for ligne in sections["conteneurs"]:
        morceaux = ligne.split("|")
        if len(morceaux) == 3:
            etats[morceaux[0]] = (morceaux[1], morceaux[2])
    attendus = _conteneurs(element)
    presents = [c for c in attendus if c in etats]
    situation.compose_absent = bool(sections.get("compose"))
    if not presents:
        situation.reprise = bool(genre)
        situation.marque = genre
        situation.cas = "absente"
        # Un dossier sans compose (restes de configuration) ne compte pas comme
        # une installation : son compose est remis, ses fichiers restent.
        if sections.get("stack") and not situation.compose_absent:
            if situation.reprise:
                situation.cas = "a_creer"
            else:
                situation.refus.append(
                    f"Le dossier de compose de {nom} existe déjà, mais pas ses conteneurs. "
                    "Démarrez l'application depuis Dockge, puis recommencez.")
        elif not element.pile or plan.pile is None:
            situation.refus.append(
                f"{nom} n'est pas installée sur ce serveur, et cette version ne contient pas son "
                "compose ni son .env. Réinstallez l'application, puis recommencez.")
        if sections.get("volumes") and not situation.reprise:
            situation.refus.append(
                f"Des volumes d'une ancienne installation de {nom} existent encore : ce n'est pas "
                "une application absente. Remettez son compose dans Dockge, puis recommencez.")
        return situation
    if len(presents) < len(attendus):
        manquants = ", ".join(c for c in attendus if c not in etats)
        situation.refus.append(f"Conteneur introuvable : {manquants}. Recréez-le depuis Dockge, "
                               "puis recommencez.")
        return situation

    # Montages : un dossier qui n'est pas dans un volume serait écrit dans le
    # conteneur jetable, donc perdu sans aucun message.
    for conteneur in attendus:
        montages = []
        for ligne in sections.get(f"montages {conteneur}", []):
            morceaux = ligne.split("|", 2)
            if len(morceaux) == 3:
                montages.append(Montage(morceaux[0], morceaux[1] == "true", morceaux[2]))
        situation.montages[conteneur] = montages
    imbriques = []
    for chemin in (element.chemins if plan.donnees is not None else ()):
        montages = situation.montages[element.conteneur]
        porteurs = [m for m in montages if _couvre(m.destination, chemin)]
        if not porteurs:
            situation.refus.append(f"Le dossier {chemin} n'est plus rangé dans un volume de "
                                   f"{element.conteneur} : y écrire serait sans effet.")
        elif not max(porteurs, key=lambda m: len(m.destination)).inscriptible:
            situation.refus.append(f"Le dossier {chemin} est monté en lecture seule.")
        for montage in montages:
            if montage.destination != chemin and _couvre(chemin, montage.destination):
                if not montage.inscriptible:
                    situation.refus.append(f"{montage.destination}, à l'intérieur de {chemin}, est "
                                           "monté en lecture seule.")
                elif not _RE_MONTAGE.fullmatch(montage.destination):
                    situation.refus.append(f"Un montage à l'intérieur de {chemin} a un nom inattendu.")
                else:
                    imbriques.append(montage.destination)
    situation.imbriques = tuple(dict.fromkeys(imbriques))
    for n, base in enumerate(element.bases, 1):
        destinations = {m.destination for m in situation.montages[base.conteneur] if m.inscriptible}
        situation.dossiers_base[base.conteneur] = next(
            (d for d in DOSSIERS_BASE[base.type] if d in destinations), "")
        noms = [b for b in sections.get(f"bases {n}", []) if _RE_NOM_BASE.fullmatch(b)]
        systeme = _BASES_SYSTEME_PG if base.type == "postgres" else _BASES_SYSTEME_MARIA
        situation.bases_contenues[base.conteneur] = [b for b in noms if b not in systeme]
    # Fichiers bruts à remettre : seulement là où la base range ses données
    # aujourd'hui.
    for base, version in plan.bases:
        brut = dossier_brut(version, base, element)
        if version.filet == "brut" and brut != situation.dossiers_base.get(base.conteneur):
            situation.refus.append(
                f"Les fichiers bruts de {base.conteneur} viennent de {brut or 'un dossier inconnu'}, "
                "mais sa base ne range plus ses données à cet endroit.")

    # Membres : tout le projet compose sauf les bases (tâches de fond
    # comprises, elles écrivent aussi).
    projets = {etats[c][1] for c in attendus if etats[c][1]}
    bases = {b.conteneur for b in element.bases}
    membres = [c for c, (_etat, projet) in etats.items()
               if c not in bases and (c == element.conteneur or projet in projets)]
    if any(not cr._RE_CONTENEUR.fullmatch(c) for c in membres):
        situation.refus.append("Un conteneur de cette application a un nom inattendu.")
        return situation
    situation.membres = tuple(sorted(membres))
    en_marche = [c for c in membres if etats[c][0] not in ("exited", "created", "dead")]
    situation.arreter = tuple(sorted(en_marche))

    # La marque ne vaut que si l'application n'a pas redémarré depuis : sinon
    # elle a pu servir, et ses données d'aujourd'hui doivent partir au coffre.
    if genre:
        demarrages = _demarrages(sections.get("demarrages", []))
        connus = all(c in demarrages for c in membres)
        redemarree = bool(en_marche) or not connus or epoch_marque is None or any(
            demarrages[c] > epoch_marque for c in membres)
        if redemarree:
            situation.marque_perimee = True
        else:
            situation.reprise = True
            situation.marque = genre
    if situation.reprise:
        # Les conteneurs notés à la coupure ; aucun (serveur vide) = tous.
        notes = [c for c in notes if c in membres]
        situation.relancer = tuple(sorted(notes or membres))
    else:
        situation.relancer = situation.arreter
    return situation


# ============================================================================
#                 RESTIC : RAMENER LES DOSSIERS (SUR PLACE)
# ============================================================================
def _commande_restore(plan: PlanSurPlace, essai: bool) -> str:
    element = plan.element
    version = plan.donnees
    if version is None or not element.chemins or not rap._RE_VERSION.fullmatch(version.id):
        raise ValueError("Aucun dossier à restaurer.")
    arguments = ["--retry-lock", cr.ATTENTE_VERROU]
    if essai:
        arguments += ["--json", "--verbose=2"]
    arguments += ["restore", version.id, "--target", "/"]
    for chemin in element.chemins:
        if cr.valider_chemin_conteneur(chemin) != chemin or chemin == "/":
            raise ValueError("Dossier à restaurer invalide.")
        arguments += ["--include", chemin]
    arguments += ["--overwrite", "always" if plan.tout_comparer else "if-changed", "--delete"]
    if essai:
        arguments.append("--dry-run")
    # L'essai à blanc monte les volumes en lecture seule : il ne PEUT rien écrire.
    droits = "ro" if essai else "rw"
    volumes = f"--volumes-from {shlex.quote(cr.valider_conteneur(element.conteneur) + ':' + droits)} "
    return cr._conteneur_restic(volumes, " ".join(shlex.quote(a) for a in arguments))


def commande_restaurer_dossiers(plan: PlanSurPlace) -> str:
    return _commande_restore(plan, essai=False)


def commande_essai_dossiers(plan: PlanSurPlace) -> str:
    return _commande_restore(plan, essai=True)


def commande_restaurer_brut(plan: PlanSurPlace, base: cr.BaseCoffre,
                            version: cr.Version) -> str:
    """Remet les fichiers bruts d'une base (état « avant » pris quand elle ne
    se laissait pas sauvegarder), bornés à son seul dossier de données. La
    base est arrêtée par le script avant."""
    dossier = dossier_brut(version, base, plan.element)
    if not dossier or not rap._RE_VERSION.fullmatch(version.id):
        raise ValueError("Fichiers bruts de base inattendus : rien n'est restauré.")
    arguments = ["--retry-lock", cr.ATTENTE_VERROU, "restore", version.id, "--target", "/",
                 "--include", dossier, "--overwrite", "always", "--delete"]
    volumes = f"--volumes-from {shlex.quote(cr.valider_conteneur(base.conteneur) + ':rw')} "
    return cr._conteneur_restic(volumes, " ".join(shlex.quote(a) for a in arguments))


def verifier_script(script: str, admises=()) -> str:
    """Garde du principal sur le script entier, les seules commandes
    `--delete` admises étant retirées d'abord, au caractère près et chacune
    une seule fois."""
    if isinstance(admises, str):
        admises = (admises,) if admises else ()
    reste = script
    for admise in admises:
        if reste.count(admise) != 1:
            raise ValueError("Script de restauration inattendu.")
        reste = reste.replace(admise, ":")
    cs.verifier_script_principal(reste)
    return script


# ============================================================================
#              2e LECTURE : ESSAI À BLANC ET PLACE DISPONIBLE
# ============================================================================
def build_essai_cmd(cible: cr.CibleCoffre, plan: PlanSurPlace, situation: Situation) -> str:
    """Compare l'application à la version sans rien écrire, et lit la place
    libre et ce que contiennent les dossiers. Finit toujours par
    `@@@SUR-PLACE code <n>` (code 0 de la commande) : l'appelant explique le
    code."""
    q = shlex.quote
    corps = []
    if plan.donnees is not None:
        chemins = plan.element.chemins
        # Une ligne par fichier : on ne renvoie que des sommes. Le nom du
        # fichier est en avant-dernier, la taille en dernier (restic 0.20.0).
        extraire = (r's/^{"message_type":"verbose_status","action":"\([a-z]*\)",'
                    r'"item":"\(.*\)","size":\([0-9]*\)}$/\1 \3 \2/p')
        programme = (
            'BEGIN { nc = split(C, c, ":"); nm = split(M, m, ":") } '
            '{ a = $1; t = $2; f = substr($0, length(a) + length(t) + 3); '
            'if (a == "deleted") { d++; if (d <= 10) print "exemple " f; '
            'for (i = 1; i <= nm; i++) if (f == m[i] || index(f, m[i] "/") == 1) x[i]++ } '
            'else if (t > 0) { n[a]++; s[a] += t; '
            'if (a == "restored") for (i = 1; i <= nc; i++) '
            'if (f == c[i] || index(f, c[i] "/") == 1) { o[i] += t; break } } } '
            'END { printf "nouveaux %d %.0f\\n", n["restored"], s["restored"]; '
            'printf "modifies %d %.0f\\n", n["updated"], s["updated"]; '
            'printf "supprimes %d 0\\n", d; '
            'for (i = 1; i <= nc; i++) printf "besoin %d %.0f\\n", i, o[i]; '
            'for (i = 1; i <= nm; i++) if (x[i]) printf "imbrique %d\\n", i }'
        )
        corps += [
            f"echo {_SECTION} essai",
            f'{{ {commande_essai_dossiers(plan)} 2>/dev/null; echo $? > "$COFFRE/.rc"; }} | '
            f"sed -n {q(extraire)} | "
            f"awk -v C={q(':'.join(chemins))} -v M={q(':'.join(situation.imbriques))} {q(programme)}",
            'RC=$(cat "$COFFRE/.rc" 2>/dev/null || echo 1); rm -f -- "$COFFRE/.rc"',
            '[ "$RC" = 0 ] || exit "$RC"',
        ]
        # Une ligne par dossier : place libre, disque, et état (plein, vide,
        # absent). Un dossier absent est mesuré sur son premier parent existant.
        boucle = ('for p in "$@"; do V=plein; r="$p"; '
                  'if [ ! -e "$p" ]; then V=absent; '
                  'while [ ! -e "$r" ]; do r=$(dirname "$r"); done; '
                  'elif [ -d "$p" ] && [ -z "$(ls -A "$p" 2>/dev/null | head -n 1)" ]; then V=vide; fi; '
                  'df -Pk "$r" | awk -v v="$V" \'NR==2 { print $4, $1, v }\'; done')
        corps += [f"echo {_SECTION} place", _dans_volumes(plan.element.conteneur, boucle, chemins)]
    for n, (base, version) in enumerate(plan.bases, 1):
        corps.append(f"echo {_SECTION} base {n}")
        corps.append(f"{rap.commande_taille(version)} 2>/dev/null | "
                     "sed -n 's/.*\"total_size\":\\([0-9][0-9]*\\).*/taille \\1/p' | head -n 1")
        dossier = situation.dossiers_base.get(base.conteneur, "")
        if dossier:
            corps.append(_dans_volumes(
                base.conteneur,
                'df -Pk "$1" | awk \'NR==2 { print "libre", $4 }\'; '
                'if [ -n "$(ls -A "$1" 2>/dev/null | head -n 1)" ]; then echo "donnees plein"; '
                'else echo "donnees vide"; fi', [dossier]))
    encadre = ci._encadrer_tunnel(cible, "\n".join(corps))
    script = ('COFFRE="$HOME/.coffre-hors-site"\n'
              f"(\n{encadre}\n)\n"
              f"echo {_SECTION} code $?")
    verifier_script(script, commande_essai_dossiers(plan) if plan.donnees is not None else "")
    return f"sh -c {q(script)}"


def _dans_volumes(conteneur: str, programme: str, arguments, droits: str = "ro") -> str:
    """Petit programme `sh` dans un conteneur jetable, sans réseau, qui voit les
    volumes de `conteneur` (en lecture seule par défaut)."""
    volumes = shlex.quote(f"{cr.valider_conteneur(conteneur)}:{droits}")
    suite = " ".join(shlex.quote(a) for a in arguments)
    return (f"docker run --rm --network none --volumes-from {volumes} --entrypoint '' "
            f"{cr.IMAGE_RESTIC} sh -c {shlex.quote(programme)} sh {suite}")


@dataclass
class Essai:
    refus: list[str] = field(default_factory=list)
    avertissements: list[str] = field(default_factory=list)
    nouveaux: tuple[int, int] = (0, 0)       # (fichiers, octets)
    modifies: tuple[int, int] = (0, 0)
    supprimes: int = 0
    exemples: list[str] = field(default_factory=list)
    # État de chaque dossier ici, dans l'ordre des chemins : plein, vide, absent.
    etats: tuple[str, ...] = ()
    # Dossiers vides ou absents ici alors que la version y a des fichiers :
    # disque débranché ? (phrases rédigées, à faire confirmer).
    douteux: list[str] = field(default_factory=list)
    # Dossier de données de chaque base : vide ou non (inconnu = absent).
    bases_vides: dict = field(default_factory=dict)


def lire_essai(sortie, plan: PlanSurPlace, situation: Situation) -> Essai:
    essai = Essai()
    texte = cr._nettoyer_sortie(sortie)
    trouve = re.search(rf"^{_SECTION} code (\d+)$", texte, re.MULTILINE)
    code = int(trouve.group(1)) if trouve else -1
    if ci.MARQUE_TUNNEL_KO in texte.split("\n"):
        essai.refus.append("Le tunnel vers le second serveur ne s'ouvre pas.")
        return essai
    if code == cr.CODE_DEJA_EN_COURS:
        essai.refus.append("Le coffre est occupé (envoi, rapatriement ou autre restauration) : "
                           "réessayez plus tard.")
        return essai
    if code != 0:
        message, _niveau = cr.expliquer_code(code)
        essai.refus.append(f"La comparaison avec le coffre a échoué : {message}")
        return essai
    sections = _lire_sections(texte)
    besoins: dict[int, int] = {}
    sommes = {}
    for ligne in sections.get("essai", []):
        mots = ligne.split()
        if mots[0] == "exemple":
            essai.exemples.append(_nom_json(ligne[len("exemple "):]))
        elif mots[0] in ("nouveaux", "modifies", "supprimes") and len(mots) == 3:
            sommes[mots[0]] = (int(mots[1]), int(mots[2]))
        elif mots[0] == "besoin" and len(mots) == 3:
            besoins[int(mots[1])] = int(mots[2])
        elif mots[0] == "imbrique" and len(mots) == 2:
            essai.refus.append(
                f"{situation.imbriques[int(mots[1]) - 1]} est un autre disque ou volume, monté à "
                "l'intérieur d'un dossier à restaurer, et des fichiers y seraient supprimés. "
                "Passez par « Rapatrier cette version ».")
    if plan.donnees is not None:
        places = [l.split() for l in sections.get("place", [])]
        chemins = plan.element.chemins
        if (len(sommes) != 3 or len(places) != len(chemins)
                or any(len(m) != 3 or m[2] not in ("plein", "vide", "absent") for m in places)):
            essai.refus.append("La comparaison avec le coffre est incomplète : rien n'a été modifié.")
            return essai
        essai.nouveaux, essai.modifies = sommes["nouveaux"], sommes["modifies"]
        essai.supprimes = sommes["supprimes"][0]
        essai.etats = tuple(m[2] for m in places)
        # Un disque débranché laisse un dossier vide : tout serait écrit sur
        # le disque qui porte le point de montage. Normal aussi après une
        # réinstallation, ou si le dossier a été vidé : on demande.
        for n, (mots, chemin) in enumerate(zip(places, chemins), 1):
            if mots[2] != "plein" and besoins.get(n, 0) > 0:
                essai.douteux.append(
                    f"{chemin} est {'vide' if mots[2] == 'vide' else 'absent'} ici, et la version "
                    f"y remet {cr.taille_lisible(besoins[n])} (disque {mots[1]})")
        # Place : les fichiers absents d'ici, disque par disque. Les
        # suppressions ne viennent qu'APRÈS l'écriture : elles ne comptent pas.
        libres: dict[str, int] = {}
        requis: dict[str, int] = {}
        for n, mots in enumerate(places, 1):
            libres[mots[1]] = int(mots[0]) * 1024
            requis[mots[1]] = requis.get(mots[1], 0) + besoins.get(n, 0)
        for disque, besoin in requis.items():
            if besoin * rap.MARGE_PLACE_POURCENT // 100 > libres[disque]:
                essai.refus.append(
                    f"Pas assez de place : {cr.taille_lisible(besoin)} à remettre, "
                    f"{cr.taille_lisible(libres[disque])} libres. Libérez de la place, puis "
                    "recommencez. Rien n'a été modifié.")
            elif besoin + essai.modifies[1] > libres[disque]:
                essai.avertissements.append(
                    "Le disque pourrait être juste : les fichiers modifiés sont réécrits sur place, "
                    "mais certains peuvent grossir.")
    for n, (base, _version) in enumerate(plan.bases, 1):
        lignes = sections.get(f"base {n}", [])
        valeurs = dict(l.split()[:2] for l in lignes if len(l.split()) >= 2)
        if "donnees" in valeurs:
            essai.bases_vides[base.conteneur] = valeurs["donnees"] == "vide"
        if "taille" in valeurs and "libre" in valeurs \
                and valeurs["taille"].isdigit() and valeurs["libre"].isdigit() \
                and int(valeurs["taille"]) > int(valeurs["libre"]) * 1024:
            essai.avertissements.append(
                f"La base {base.conteneur} pourrait manquer de place pendant son rechargement "
                f"({cr.taille_lisible(int(valeurs['taille']))} à recharger).")
    essai.refus = list(dict.fromkeys(essai.refus))
    essai.avertissements = list(dict.fromkeys(essai.avertissements))
    return essai


def _nom_json(texte: str) -> str:
    try:
        return str(json.loads(f'"{texte}"'))
    except ValueError:
        return texte


def resume_essai(essai: Essai) -> str:
    return (f"{essai.nouveaux[0]} fichier(s) à remettre ({cr.taille_lisible(essai.nouveaux[1])}), "
            f"{essai.modifies[0]} à ramener à leur ancien contenu, "
            f"{essai.supprimes} élément(s) apparus depuis à supprimer")


def envoi_prealable(situation: Situation, essai: Essai | None) -> bool:
    """L'état actuel part-il au coffre avant la restauration ?

    Toujours, sauf :
      * restauration coupée en route, l'application n'ayant pas redémarré
        depuis : le bon état « avant » est déjà au coffre ;
      * application réinstallée (serveur vide) dont TOUS les dossiers et
        toutes les bases sont vides ou absents. Un disque de données qui a
        survécu à la réinstallation doit, lui, partir au coffre.
    Dans le doute (essai inconnu, dossier de base inconnu), on envoie."""
    if not situation.reprise:
        return True
    if situation.marque == "coupee":
        return False
    if essai is None:
        return True
    if any(etat == "plein" for etat in essai.etats):
        return True
    for conteneur, dossier in situation.dossiers_base.items():
        if not dossier or essai.bases_vides.get(conteneur) is not True:
            return True
    return False


def chemins_a_envoyer(plan: PlanSurPlace, essai: Essai | None) -> list[str]:
    """Dossiers qui existent ici (un absent ferait échouer l'envoi : il n'y a
    rien à protéger dedans)."""
    chemins = list(plan.element.chemins)
    if essai is None or len(essai.etats) != len(chemins):
        return chemins
    return [c for c, etat in zip(chemins, essai.etats) if etat != "absent"]


# ============================================================================
#              SERVEUR VIDE : COMPOSE, .ENV, PUIS CONTENEURS CRÉÉS
# ============================================================================
def archive_pile(home: str, element: cr.ElementCoffre) -> str:
    return posixpath.join(home, cr.DOSSIER[2:], f"pile-{element.id}.tar.gz")


def build_lire_pile_cmd(cible: cr.CibleCoffre, plan: PlanSurPlace, home: str) -> str:
    """Lit l'archive de compose et .env dans le coffre, vers un fichier privé
    du compte SSH (retiré après usage : il contient des mots de passe)."""
    archive = shlex.quote(archive_pile(home, plan.element))
    corps = (f"umask 077\n{rap.commande_dump_pile(plan.pile, plan.element)} > {archive}"
             f" || {{ RC=$?; rm -f -- {archive}; exit \"$RC\"; }}")
    script = ci._encadrer_tunnel(cible, corps)
    cs.verifier_script_principal(script)
    return f"sh -c {shlex.quote(script)}"


def build_verifier_pile_cmd(plan: PlanSurPlace, home: str) -> str:
    """Aucun lien, aucun chemin hors du dossier de la stack."""
    archive = archive_pile(home, plan.element)
    return paquet_app.build_verifier_paquet_cmd(
        [archive], archive, posixpath.basename(plan.element.pile))


def build_verifier_compose_cmd(element: cr.ElementCoffre, home: str) -> str:
    """Échoue, avec une phrase, si l'archive n'a pas de compose rempli."""
    noms = "|".join(n.replace(".", "[.]") for n in NOMS_COMPOSE)
    script = (
        f"tar tvzf {shlex.quote(archive_pile(home, element))} | "
        f"awk '$3 > 0 && $NF ~ /^[^\\/]+\\/({noms})$/ {{ ok=1 }} END {{ exit !ok }}' || {{ "
        "echo 'Cette version du coffre ne contient aucun compose, ou un compose vide.' >&2; exit 1; }"
    )
    return f"sh -c {shlex.quote(script)}"


def build_deplier_pile_cmd(plan: PlanSurPlace, home: str, stacks_dir: str, ts: str) -> str:
    return paquet_app.build_deplier_stack_cmd(
        archive_pile(home, plan.element), stacks_dir, posixpath.basename(plan.element.pile), ts)


def build_retirer_pile_cmd(element: cr.ElementCoffre, home: str) -> str:
    return f"rm -f -- {shlex.quote(archive_pile(home, element))}"


def build_marquer_inacheve_cmd(element: cr.ElementCoffre) -> str:
    """Note que l'application attend ses données : l'envoi de nuit la saute.
    La restauration n'enverra son état au coffre que s'il n'est pas vide."""
    return (f'umask 077 && echo "vide $(date +%s)" > '
            f"{cr._shell(cr.chemin(PREFIXE_INACHEVE + element.id))}")


def build_creer_conteneurs_cmd(element: cr.ElementCoffre, stacks_dir: str) -> str:
    """Crée réseaux, volumes et conteneurs SANS rien démarrer : l'application
    ne doit pas remplir ses volumes avant la restauration. Un réseau partagé
    (« external ») absent est créé. En root : un `.env` n'est lisible que par
    root."""
    motif = (r's/.*network "\{0,1\}\([A-Za-z0-9][A-Za-z0-9_.-]*\)"\{0,1\} declared as external, '
             r'but could not be found.*/\1/p')
    script = (
        f"cd {shlex.quote(dossier_pile(element, stacks_dir))} || exit 1\n"
        "n=0\n"
        "while [ $n -lt 10 ]; do\n"
        "    n=$((n+1))\n"
        "    S=$(docker compose up --no-start 2>&1) && { echo \"Conteneurs créés.\"; exit 0; }\n"
        f"    R=$(printf '%s\\n' \"$S\" | sed -n {shlex.quote(motif)} | head -n 1)\n"
        "    [ -n \"$R\" ] || { printf '%s\\n' \"$S\" | tail -n 15; exit 1; }\n"
        "    echo \"Création du réseau partagé $R\"\n"
        "    docker network create \"$R\" >/dev/null || exit 1\n"
        "done\n"
        "exit 1"
    )
    return f"sudo sh -c {shlex.quote(script)}"


# ============================================================================
#                    SCRIPT DE RESTAURATION (PRINCIPAL)
# ============================================================================
def build_ecrire_script_cmd() -> str:
    return cr.build_ecrire_fichier_cmd(SCRIPT)


def build_lancer_cmd() -> str:
    """Lance le script DÉTACHÉ : fermer l'application ou perdre la connexion ne
    doit pas couper une restauration au milieu."""
    script = cr._shell(cr.chemin(SCRIPT))
    journal = cr._shell(cr.chemin(JOURNAL))
    corps = (
        "umask 077\n"
        f": > {journal} || exit 1\n"
        f"setsid -w nohup sh {script} > {journal} 2>&1 < /dev/null &\n"
        "P=$!\n"
        f"tail -n +1 --pid=\"$P\" -f {journal}\n"
        'wait "$P"'
    )
    return f"sh -c {shlex.quote(corps)}"


def _debut_filet(element: cr.ElementCoffre, base: cr.BaseCoffre | None = None) -> list[str]:
    """Étiquettes d'un état « avant » ; `base` : fichiers bruts de cette base."""
    tags = ["--tag", cr.TAG_FILET]
    if base is not None:
        tags += ["--tag", cr.TAG_BRUT, "--tag", cr.TAG_BASE + cr.valider_conteneur(base.conteneur)]
    return cr._debut_backup(element.id) + tags


def _filet_base(element: cr.ElementCoffre, base: cr.BaseCoffre) -> str:
    return cr.commande_restic_hote(_debut_filet(element) + [
        "--stdin-filename", cr.nom_fichier_dump(element, base),
        "--stdin-from-command", "--", "sh", "-c", cr.commande_dump(base)])


def _exec_base(base: cr.BaseCoffre, interne: str) -> str:
    return f"docker exec {shlex.quote(base.conteneur)} sh -c {shlex.quote(interne)} >/dev/null 2>&1"


def _base_prete(base: cr.BaseCoffre) -> str:
    """La base accepte-t-elle des connexions RÉSEAU ? Après un vidage : pendant
    sa première initialisation, l'image lance un serveur provisoire qui
    n'écoute que sur sa socket, et qu'elle arrête ensuite."""
    if base.type == "postgres":
        interne = 'pg_isready -q -h 127.0.0.1 -U "${POSTGRES_USER:-postgres}"'
    else:
        interne = ('A=$(command -v mariadb-admin || command -v mysqladmin) && '
                   '"$A" ping --silent -h 127.0.0.1 --protocol=tcp')
    return _exec_base(base, interne)


def _base_repond(base: cr.BaseCoffre) -> str:
    """La base répond-elle, par le réseau OU par sa socket (port changé,
    écoute réseau coupée) ? Sert à juger si elle est vivante."""
    if base.type == "postgres":
        interne = ('pg_isready -q -h 127.0.0.1 -U "${POSTGRES_USER:-postgres}" || '
                   'pg_isready -q -U "${POSTGRES_USER:-postgres}"')
    else:
        interne = ('A=$(command -v mariadb-admin || command -v mysqladmin) && '
                   '{ "$A" ping --silent -h 127.0.0.1 --protocol=tcp || "$A" ping --silent; }')
    return _exec_base(base, interne)


def _base_demarre(base: cr.BaseCoffre) -> str:
    """La base est-elle en train de démarrer (reprise après un arrêt brutal) ?
    Si oui, on l'attend plus longtemps au lieu de la croire morte."""
    if base.type == "postgres":
        # Code 1 de pg_isready : le serveur répond, mais refuse encore.
        interne = ('pg_isready -q -h 127.0.0.1 -U "${POSTGRES_USER:-postgres}"; a=$?; '
                   'pg_isready -q -U "${POSTGRES_USER:-postgres}"; b=$?; '
                   '[ "$a" = 1 ] || [ "$b" = 1 ]')
        return _exec_base(base, interne)
    return (f"[ \"$(docker inspect -f '{{{{.State.Running}}}}' {shlex.quote(base.conteneur)} "
            '2>/dev/null)" = true ]')


def _commande_vider(base: cr.BaseCoffre, dossier: str) -> str:
    """Vide le dossier de données d'une base qui ne démarre plus, pour que son
    image le recrée. Jamais un autre dossier que ceux des images officielles."""
    if dossier not in DOSSIERS_BASE[base.type]:
        raise ValueError("Dossier de base inattendu : il ne sera pas vidé.")
    return _dans_volumes(base.conteneur, 'find "$1" -mindepth 1 -delete', [dossier], droits="rw")


def _recharge(base: cr.BaseCoffre) -> tuple[str, str]:
    """(commande préalable, commande qui lit le dump sur stdin)."""
    if base.type == "postgres":
        return commandes_recharge_postgres(base.conteneur, base.utilisateur, base.mdp_env)
    return ":", commande_recharge_maria(base.conteneur, base.utilisateur or "root", base.mdp_env)


def _controle_dump(base: cr.BaseCoffre, n: int) -> str:
    """Programme awk qui lit tout le dump : code 0 si la ligne de fin est
    dans les dernières lignes. Pour MariaDB, note aussi les bases que le dump
    recrée (`.bases-<n>`) : elles sont supprimées avant le rechargement, pour
    que les tables apparues depuis ne restent pas."""
    fin = shlex.quote(_FIN_DUMP[base.type])
    noter = (f'/^CREATE DATABASE / {{ print > F }} ' if base.type == "mariadb" else "")
    programme = (f"{noter}index($0, FIN) {{ v = NR }} "
                 f"END {{ exit !(v > 0 && NR - v < {_LIGNES_APRES_FIN}) }}")
    return f'awk -v FIN={fin} -v F="$COFFRE/.bases-{n}" {shlex.quote(programme)}'


def _supprimer_bases_maria(base: cr.BaseCoffre, n: int) -> str:
    """Supprime, avant rechargement, les bases (non système) que le dump
    recrée. Celles qu'il ne contient pas ne sont pas touchées."""
    systeme = "|".join(_BASES_SYSTEME_MARIA)
    return (
        f"sed -n 's/^CREATE DATABASE[^`]*`\\([^`]*\\)`.*/\\1/p' \"$COFFRE/.bases-{n}\" | "
        f"grep -vxE '{systeme}' | grep -xE '[A-Za-z0-9_$.-]+' | "
        "sed 's/.*/DROP DATABASE IF EXISTS `&`;/' | "
        f"{commande_recharge_maria(base.conteneur, base.utilisateur or 'root', base.mdp_env)}"
    )


def generer_script(cible: cr.CibleCoffre, plan: PlanSurPlace, situation: Situation,
                   essai: Essai | None = None, vider_bases: bool = False) -> str:
    """Script `sh` complet (voir le déroulé en tête de module).

    `essai` : résultat de l'essai à blanc (dossiers absents, application vide) ;
    `vider_bases` : l'utilisateur autorise à vider le dossier d'une base qui
    ne se laisse pas sauvegarder normalement (ses fichiers bruts partent
    d'abord au coffre). Sans cette autorisation, rien n'est restauré dans ce cas.

    Codes : 0 réussi ; 1 échec avant toute modification (application relancée) ;
    40 coupé en pleine restauration (application laissée arrêtée) ; 41 état
    actuel non envoyé ; 42 restauré mais non relancé ; 43 dump du coffre
    illisible ; 44 base non sauvegardable, vidage non autorisé ; 45 sauvegarde
    automatique locale en cours ; 75 coffre occupé."""
    if situation.refus or situation.cas != "presente":
        raise ValueError("Cette application ne peut pas être restaurée sur place.")
    if plan.donnees is None and not plan.bases:
        raise ValueError("Rien à restaurer.")
    element = plan.element
    q = shlex.quote
    nom = rap._commentaire(element.libelle)
    marque = f'"$COFFRE/{PREFIXE_INACHEVE}{element.id}"'
    figes = f'"$COFFRE/{PREFIXE_FIGES}{element.id}"'
    filet = envoi_prealable(situation, essai)
    membres = " ".join(q(cr.valider_conteneur(c)) for c in situation.membres)
    relancer_reprise = " ".join(cr.valider_conteneur(c) for c in situation.relancer)
    verrou_local = '"$HOME"/' + q(VERROU_SAUVEGARDE_LOCALE)
    dossier_local = '"$HOME"/' + q(posixpath.dirname(VERROU_SAUVEGARDE_LOCALE))

    lignes: list[str] = []
    add = lignes.append
    barre = "# " + "=" * 62
    add("#!/bin/sh")
    add(barre)
    add("#  Coffre hors-site : restauration sur place — Gestionnaire Serveur")
    add("#  Fichier GÉNÉRÉ pour UNE restauration demandée à la main.")
    add("#  Ne jamais le planifier ni le relancer tel quel.")
    add(barre)
    add("set -u")
    add("umask 077")
    add(f"mkdir -p {cr._shell(cr.DOSSIER)} || exit 1")
    add(cr.debut_script_verrou())
    add("# La sauvegarde automatique locale ne doit pas relancer l'application en route.")
    add(f"if [ -d {dossier_local} ]; then")
    add(f"    exec 8>{verrou_local} && flock -n 8 || exit {CODE_SAUVEGARDE}")
    add("fi")
    add('COFFRE="$HOME/.coffre-hors-site"')
    add("CODE=1; ENTAME=0; ARRETE=0; ARRETES=; LANCEES=; RELANCER=")
    add("log() { echo \"[$(date '+%d/%m/%Y %H:%M:%S')] $*\"; }")
    add("sortir() { CODE=$1; exit \"$1\"; }")
    add("")
    add("# `restart: always` relancerait l'application au redémarrage du serveur,")
    add("# même au milieu de la restauration : passé à `unless-stopped` le temps de")
    add("# celle-ci, remis à la fin (laissé ainsi si elle reste inachevée).")
    add("figer() {")
    add('    for c in "$@"; do')
    add("        if [ \"$(docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' \"$c\" "
        '2>/dev/null)" = always ]; then')
    add(f'            docker update --restart unless-stopped "$c" >/dev/null 2>&1 && echo "$c" >> {figes}')
    add("        fi")
    add("    done")
    add("}")
    add("retablir_redemarrage() {")
    add(f"    [ -s {figes} ] || return 0")
    add(f"    docker update --restart always $(cat {figes}) >/dev/null 2>&1 "
        '|| log "AVERTISSEMENT : redémarrage automatique non rétabli"')
    add(f"    rm -f -- {figes}")
    add("}")
    add("")
    add("fin() {")
    add('    if [ "$CODE" != 0 ] && [ "$CODE" != 42 ]; then')
    add('        if [ "$ENTAME" = 1 ]; then')
    add(f"            CODE={CODE_INACHEVE}")
    add(f'            log "{nom} : restauration INACHEVÉE, application laissée arrêtée"')
    add("        else")
    add('            [ "$ARRETE" = 0 ] || docker start $ARRETES >/dev/null 2>&1 '
        f'|| log "ERREUR : {nom} n\'a pas redémarré"')
    add('            [ -z "$LANCEES" ] || docker stop -t 60 $LANCEES >/dev/null 2>&1')
    if filet:
        add('            log "Aucune donnée n\'a été restaurée"')
    else:
        add('            log "Rien n\'a été modifié cette fois : la restauration reste à terminer"')
    add("        fi")
    add("    fi")
    add(f'    [ "$CODE" = {CODE_INACHEVE} ] || retablir_redemarrage')
    add(f"    {cr.build_fermer_tunnel_cmd(cible)}")
    add('    rm -f -- "$COFFRE/.rc" "$COFFRE"/.bases-*')
    add(f'    echo "$CODE $(date +%s) {element.id}" > "$COFFRE/{FICHIER_ETAT}" 2>/dev/null || true')
    add('    log "Fin, code $CODE"')
    add('    exit "$CODE"')
    add("}")
    add("trap fin EXIT")
    add("trap 'CODE=1; exit 130' INT TERM HUP")
    add(f'echo "{CODE_EN_COURS} $(date +%s) {element.id}" > "$COFFRE/{FICHIER_ETAT}" || sortir 1')
    add("")
    add("# Attend que la base réponde ($1) ; plus longtemps tant qu'elle démarre ($2).")
    add("attendre() {")
    add("    n=0")
    add('    until "$1"; do')
    add("        n=$((n+2))")
    add(f'        if [ $n -ge {ATTENTE_BASE_S} ]; then [ $n -lt {ATTENTE_DEMARRAGE_S} ] && "$2" '
        "|| return 1; fi")
    add("        sleep 2")
    add("    done")
    add("}")
    for n, (base, _v) in enumerate(plan.bases, 1):
        add(f"prete_{n}() {{ {_base_prete(base)}; }}")
        add(f"repond_{n}() {{ {_base_repond(base)}; }}")
        add(f"demarre_{n}() {{ {_base_demarre(base)}; }}")
    add("")
    add(f'log "{nom} : retour à la version du {cr.formater_date(plan.choisie.date)}"')
    if not filet:
        add(f'[ -e {marque} ] || {{ log "ERREUR : la restauration en attente n\'est plus notée"; '
            "sortir 1; }")
    # Les descripteurs 8 et 9 (verrous) ne sont pas laissés au tunnel.
    add(f"if ! {{ {cr.build_ouvrir_tunnel_cmd(cible)}; }} 8>&-; then")
    add('    log "ERREUR : impossible d\'ouvrir le tunnel vers le second serveur"')
    add("    sortir 1")
    add("fi")
    add("")

    dumps = [(n, b, v) for n, (b, v) in enumerate(plan.bases, 1) if v.filet != "brut"]
    if dumps:
        add("# 1. Chaque dump est relu en entier avant d'arrêter quoi que ce soit.")
    for n, base, version in dumps:
        add(f'log "Contrôle du dump de {base.conteneur} dans le coffre"')
        add(f': > "$COFFRE/.bases-{n}"')
        add(f'{{ {rap.commande_dump_base(version, element, base)} 2>"$COFFRE/sur-place.err"; '
            f'echo $? > "$COFFRE/.rc"; }} | {_controle_dump(base, n)}')
        add("FIN=$?")
        add('RC=$(cat "$COFFRE/.rc" 2>/dev/null || echo 1)')
        add(f'[ "$RC" = 0 ] && [ "$FIN" = 0 ] || {{ log "ERREUR : dump illisible ou incomplet '
            f'(restic $RC)"; sortir {CODE_DUMP}; }}')
    add("")
    add("# 2. L'application s'arrête telle qu'elle est maintenant ; ses bases restent en marche.")
    add(f"for c in {membres}; do" if membres else "for c in; do")
    add("    [ \"$(docker inspect -f '{{.State.Running}}' \"$c\" 2>/dev/null)\" != true ] "
        '|| ARRETES="$ARRETES $c"')
    add("done")
    if not filet:
        # Reprise sans nouvel état « avant » : l'application ne doit pas avoir
        # redémarré depuis la lecture, sinon elle a pu servir.
        add('[ -z "$ARRETES" ] || { log "ERREUR : l\'application a redémarré depuis la lecture. '
            'Relancez le geste : son état actuel partira d\'abord au coffre"; ARRETES=; sortir 1; }')
        add(f"RELANCER={q(relancer_reprise)}")
    else:
        add('RELANCER="$ARRETES"')
    add('if [ -n "$ARRETES" ]; then')
    add("    ARRETE=1")
    add("    figer $ARRETES")
    add(f'    docker stop -t {ARRET_S} $ARRETES >/dev/null || {{ log "ERREUR : arrêt impossible"; sortir 1; }}')
    add(f'    log "{nom} : arrêtée"')
    add("fi")
    for n, (base, _v) in enumerate(plan.bases, 1):
        c = q(base.conteneur)
        add(f"if [ \"$(docker inspect -f '{{{{.State.Running}}}}' {c} 2>/dev/null)\" != true ]; then")
        add(f"    docker start {c} >/dev/null && LANCEES=\"$LANCEES {base.conteneur}\"")
        add("fi")
        add(f"PRETE_{n}=1; attendre repond_{n} demarre_{n} || {{ PRETE_{n}=0; "
            f'log "La base {base.conteneur} ne répond pas"; }}')
    add("")

    def envoyer(commande: str, libelle: str, retrait: str = "    ") -> None:
        add(f'{retrait}log "Envoi au coffre avant restauration : {libelle}"')
        add(f'{retrait}{commande} >/dev/null 2>"$COFFRE/sur-place.err"')
        add(f"{retrait}RC=$?")

    echec_filet = (f'{{ log "ERREUR : état actuel non envoyé (restic $RC), rien n\'est restauré"; '
                   f"sortir {CODE_FILET}; }}")
    if filet:
        add("# 3. Le retour arrière : l'état actuel part au coffre, ou rien n'est restauré.")
        if plan.donnees is not None:
            existants = chemins_a_envoyer(plan, essai)
            if existants:
                envoyer(cr.commande_restic_conteneur(
                    _debut_filet(element) + existants, volumes_from=element.conteneur),
                    "dossiers", "")
                add(f'[ "$RC" = 0 ] || {echec_filet}')
            else:
                add('log "Aucun dossier de l\'application n\'existe ici : rien à envoyer"')
    else:
        add("# 3. Reprise : l'état d'avant est déjà au coffre (ou l'application était vide).")
    for n, (base, version) in enumerate(plan.bases, 1):
        c = q(base.conteneur)
        dossier = situation.dossiers_base.get(base.conteneur, "")
        brut_prevu = version.filet == "brut"
        add(f"BRUT_{n}=0")
        add(f'if [ "$PRETE_{n}" = 1 ]; then')
        if filet:
            envoyer(_filet_base(element, base), f"base {base.conteneur}")
            add(f'    [ "$RC" = 0 ] || BRUT_{n}=1')
        else:
            add("    :")
        add("else")
        add(f"    BRUT_{n}=1")
        add("fi")
        add(f'if [ "$BRUT_{n}" = 1 ]; then')
        if dossier and not filet:
            # Reprise (M6) : l'état d'avant la PREMIÈRE tentative est déjà au
            # coffre. Envoyer maintenant ces fichiers à moitié rechargés les
            # ferait passer pour « l'état avant » le plus récent.
            if vider_bases or brut_prevu:
                add(f"    figer {c}")
                add(f"    docker stop -t {ARRET_S} {c} >/dev/null 2>&1")
                add(f'    log "{base.conteneur} : reprise, fichiers actuels non envoyés '
                    '(l\'état d\'avant est déjà au coffre)"')
            else:
                add(f'    log "ERREUR : la base {base.conteneur} ne répond pas et vider son '
                    'dossier n\'est pas autorisé. Rien n\'est restauré"')
                add(f"    sortir {CODE_BASE}")
        elif dossier:
            add(f"    figer {c}")
            add(f"    docker stop -t {ARRET_S} {c} >/dev/null 2>&1")
            envoyer(cr.commande_restic_conteneur(
                _debut_filet(element, base) + [dossier], volumes_from=base.conteneur),
                f"fichiers bruts de {base.conteneur}")
            add(f'    [ "$RC" = 0 ] || {{ docker start {c} >/dev/null 2>&1; {echec_filet}; }}')
            if not (vider_bases or brut_prevu):
                add(f"    docker start {c} >/dev/null 2>&1")
                add(f'    log "ERREUR : la base {base.conteneur} ne se laisse pas sauvegarder ; ses '
                    'fichiers bruts sont au coffre, mais vider son dossier n\'est pas autorisé. '
                    'Rien n\'est restauré"')
                add(f"    sortir {CODE_BASE}")
        else:
            add(f'    log "ERREUR : le dossier de données de {base.conteneur} est inconnu"')
            add(f"    RC=1; {echec_filet}")
        add("fi")
    add("")
    add("# 4. Restauration. À partir d'ici, une coupure laisse l'application arrêtée.")
    add(f'echo "coupee $(date +%s) $RELANCER" > {marque} || sortir 1')
    # Une marque par conteneur touché : la sauvegarde automatique locale ne
    # copie pas des données à moitié restaurées (M8). Retirées à l'étape 5.
    touches = sorted(set(situation.membres) | {b.conteneur for b, _v in plan.bases})
    marques_conteneurs = " ".join(
        '"$HOME"/' + q(f"{rsuivi.DOSSIER_CONTENEURS}/{cr.valider_conteneur(c)}") for c in touches)
    if touches:
        add(f'mkdir -p "$HOME"/{q(rsuivi.DOSSIER_CONTENEURS)} && '
            f"for f in {marques_conteneurs}; do : > \"$f\" || sortir 1; done")
    add("ENTAME=1")
    admises: list[str] = []
    if plan.donnees is not None:
        admise = commande_restaurer_dossiers(plan)
        admises.append(admise)
        add('log "Restauration des dossiers"')
        add(f'{admise} > "$COFFRE/sur-place.err" 2>&1')
        add("RC=$?")
        add('tail -n 3 "$COFFRE/sur-place.err" | while IFS= read -r l; do log "  $l"; done')
        add('[ "$RC" = 0 ] || { log "ERREUR : dossiers (restic $RC)"; sortir 1; }')
    for n, (base, version) in enumerate(plan.bases, 1):
        c = q(base.conteneur)
        dossier = situation.dossiers_base.get(base.conteneur, "")
        if version.filet == "brut":
            admise = commande_restaurer_brut(plan, base, version)
            admises.append(admise)
            add(f'log "Base {base.conteneur} : remise de ses fichiers bruts"')
            add(f"figer {c}")
            add(f"docker stop -t {ARRET_S} {c} >/dev/null 2>&1")
            add(f'{admise} > "$COFFRE/sur-place.err" 2>&1')
            add(f'[ "$?" = 0 ] || {{ log "ERREUR : fichiers bruts de {base.conteneur}"; sortir 1; }}')
            add(f"docker start {c} >/dev/null && attendre prete_{n} demarre_{n} "
                f"|| {{ log \"ERREUR : {base.conteneur} ne redémarre pas\"; sortir 1; }}")
            add(f'log "Base {base.conteneur} remise"')
            continue
        avant, rejouer = _recharge(base)
        if dossier:
            add(f'if [ "$BRUT_{n}" = 1 ]; then')
            add(f'    log "{base.conteneur} : dossier recréé (ses fichiers bruts sont au coffre)"')
            add(f"    {_commande_vider(base, dossier)} || sortir 1")
            add(f"    docker start {c} >/dev/null && attendre prete_{n} demarre_{n} "
                f"|| {{ log \"ERREUR : {base.conteneur} ne redémarre pas\"; sortir 1; }}")
            add("fi")
        add(f'log "Rechargement de la base {base.conteneur}"')
        add(f'{avant} >/dev/null 2>"$COFFRE/sur-place.err" || '
            '{ log "ERREUR : la base refuse la connexion"; sortir 1; }')
        if base.type == "mariadb":
            add(f'{_supprimer_bases_maria(base, n)} >/dev/null 2>"$COFFRE/sur-place.err" || '
                '{ log "ERREUR : anciennes bases non supprimées"; sortir 1; }')
        add(f'{{ {rap.commande_dump_base(version, element, base)} 2>/dev/null; '
            f'echo $? > "$COFFRE/.rc"; }} | {rejouer} >/dev/null 2>"$COFFRE/sur-place.err"')
        add("CHARGE=$?")
        add('RC=$(cat "$COFFRE/.rc" 2>/dev/null || echo 1)')
        add('if [ "$RC" != 0 ] || [ "$CHARGE" != 0 ]; then')
        add(f'    log "ERREUR : base {base.conteneur} (restic $RC, rechargement $CHARGE)"')
        add("    sortir 1")
        add("fi")
        if base.type == "mariadb":
            # Les comptes rechargés ne comptent qu'au démarrage suivant.
            add(f"docker restart {c} >/dev/null && attendre prete_{n} demarre_{n} || sortir 1")
        add(f'log "Base {base.conteneur} rechargée"')
    add("")
    add("# 5. Tout est restauré : la marque part, l'application redémarre.")
    add(f"rm -f -- {marque}" + (f" {marques_conteneurs}" if touches else ""))
    add("ENTAME=0; CODE=42")
    add('if [ -n "$RELANCER" ]; then')
    add(f'    docker start $RELANCER >/dev/null || {{ log "ERREUR : redémarrage impossible"; '
        f"sortir {CODE_NON_RELANCE}; }}")
    add("fi")
    if element.mode == "maintenance_nextcloud" and element.conteneur:
        # La version a été prise en maintenance : sa configuration peut le dire.
        add(f'case " $RELANCER " in *" {element.conteneur} "*)')
        add("    n=0")
        add(f"    until {cs._commande_occ(element.conteneur, 'off')} >/dev/null 2>&1; do")
        add(f'        n=$((n+2)); [ $n -lt {ATTENTE_BASE_S} ] || {{ '
            f'log "ERREUR : Nextcloud reste en maintenance"; sortir {CODE_NON_RELANCE}; }}')
        add("        sleep 2")
        add("    done ;;")
        add("esac")
    add(f'log "{nom} : restaurée"')
    add("sortir 0")
    return verifier_script("\n".join(lignes) + "\n", admises)


# ============================================================================
#                              RÉSULTAT AFFICHÉ
# ============================================================================
_CODES_CONNUS = {0, CODE_ECHEC, CODE_INACHEVE, CODE_FILET, CODE_NON_RELANCE, CODE_DUMP,
                 CODE_BASE, CODE_SAUVEGARDE, cr.CODE_DEJA_EN_COURS}


def message_fin(code, reprise: bool = False) -> tuple[str, str]:
    """(phrase, niveau d'historique). `reprise` : une restauration attendait
    déjà d'être terminée (rien n'est restauré, elle attend toujours)."""
    try:
        valeur = int(code)
    except (TypeError, ValueError):
        valeur = 9999
    if valeur < 0:
        return ("Suivi arrêté : la restauration continue sur le serveur. Rouvrez « Restaurer "
                "directement depuis le coffre » pour connaître son résultat.", "info")
    if valeur not in _CODES_CONNUS:
        return (f"La restauration s'est arrêtée de façon inattendue (code {valeur}) : l'état de "
                "l'application est incertain. Rouvrez « Restaurer directement depuis le "
                "coffre » : une restauration inachevée y apparaît en premier.", "probleme")
    attente = (" La restauration précédente reste à terminer : relancez-la."
               if reprise and valeur not in (0, CODE_INACHEVE, CODE_NON_RELANCE) else "")
    messages = {
        0: ("Restauration terminée sans erreur technique.", "reussite"),
        CODE_ECHEC: ("Échec avant la restauration : aucune donnée n'a été modifiée.", "probleme"),
        CODE_INACHEVE: ("Restauration INACHEVÉE : l'application est restée arrêtée, car ses données "
                        "sont à moitié restaurées. Relancez la même restauration. Pour revenir en "
                        "arrière, choisissez la version « état avant une restauration ».", "probleme"),
        CODE_FILET: ("L'état actuel n'a pas pu être envoyé au coffre : rien n'a été restauré, "
                     "l'application est relancée.", "probleme"),
        CODE_NON_RELANCE: ("Les données sont restaurées, mais l'application n'a pas redémarré "
                           "correctement : regardez-la dans Dockge.", "probleme"),
        CODE_DUMP: ("La sauvegarde de la base est illisible ou incomplète dans cette version : "
                    "rien n'a été touché. Choisissez une autre date.", "probleme"),
        CODE_BASE: ("Une base ne s'est pas laissé sauvegarder normalement : ses fichiers bruts sont "
                    "au coffre, mais vous n'avez pas autorisé à vider son dossier. Rien n'a été "
                    "restauré, l'application est relancée.", "probleme"),
        CODE_SAUVEGARDE: ("La sauvegarde automatique locale est en cours : rien n'a été touché. "
                          "Réessayez quand elle sera finie.", "probleme"),
        cr.CODE_DEJA_EN_COURS: ("Le coffre est occupé (envoi, rapatriement ou autre restauration) : "
                                "rien n'a été touché. Réessayez plus tard.", "probleme"),
    }
    message, niveau = messages[valeur]
    return message + attente, niveau
