"""core/programme_serveur.py — Que sauvegarde VRAIMENT le serveur chaque nuit ?

Le script installé sur le serveur est la seule vérité : il a pu être posé
depuis un autre PC, ou avant un changement de réglage. Ce module le relit et en
tire une fiche (applications, contenu, versions gardées, destination, copie vers
le second serveur), puis la compare à ce que l'application écrirait
aujourd'hui.

Avant le 28/12/2026, la comparaison portait sur le texte brut : l'adresse par
laquelle CE PC se connecte est écrite dans le script (origine de la
sauvegarde). Un second PC passant par une autre adresse annonçait donc à tort
une planification à refaire.

Fonctions pures : ni Qt ni SSH.
"""
from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field

from core import backup_sources
from core.backup_sources import SourceSauvegarde
from core.backup_storage import build_dossier_interne_check_cmd

# Verdicts de `comparer`.
IDENTIQUE = "identique"      # même programme
AUTRE_VERSION = "version"    # écrit par une version PLUS RÉCENTE de l'appli que celle-ci
DIFFERENT = "different"      # le serveur ne fait pas ce que l'appli prévoit

# Version du programme écrit par `modules.planificateur.generer_script`, inscrite
# en commentaire dans le script. À augmenter à chaque changement du générateur
# (un test le rappelle) : c'est elle qui dit lequel de deux PC est en retard.
# 0 = script d'avant ce numéro (28/12/2026).
VERSION_PROGRAMME = 1
LIGNE_VERSION = f"#  Version du programme : {VERSION_PROGRAMME}"

ECART_GARDE = ("Avant de copier, le serveur ne vérifie pas encore que le bon disque est "
               "branché : disque absent, la copie pourrait s'écrire sur le disque système.")
# Sens inverse, sans danger pour le disque système.
ECART_DISQUE_ATTENDU = ("Le serveur attend encore un disque de sauvegarde, alors que la "
                        "destination est devenue un simple dossier : sans ce disque, il ne "
                        "sauvegarde rien.")
ECART_PROGRAMME = ("Le programme du serveur est à remettre à jour (compte de base de données, "
                   "conteneur Nextcloud ou correction de l'application).")
ECART_INCONNU = ("Le programme installé n'est pas reconnu (écrit à la main ou très ancien) : "
                 "impossible de dire ce qu'il sauvegarde.")

# Le manifeste de chaque source est écrit dans le script, cité par le shell :
#   printf %s '<json>' | sed "s/__GS_TS__/$TS/g"
_RE_MANIFESTE = re.compile(r"printf %s ('.*?') \| sed \"s/__GS_TS__/", re.S)
_RE_BLOC = re.compile(r'^DIR_(\d+)="\$DEST/([^"\n]+)"$', re.M)
_RE_ENTETE = re.compile(r"^#  Source « (.*) » \(id ([^()\s]+)\)$", re.M)
_RE_GARDER = re.compile(r'^\s*retention "\$DIR_(\d+)" "[^"\n]*" (\d+)\s*$', re.M)
_RE_VERSION = re.compile(r"^#  Version du programme : (\d+)\s*$", re.M)
# La garde est la condition juste avant le message d'erreur sur la destination ;
# elle peut tenir sur plusieurs lignes, mais n'en contient jamais une autre.
_RE_GARDE = re.compile(
    r'^if ! ((?:(?!^if ! ).)+?); then\n\s*log "ERREUR : destination', re.M | re.S)
_RE_NOM = re.compile(r"^NOM_\d+=")
_RE_DEST = re.compile(r"^DEST=(.+)$", re.M)
_RE_COPIE = re.compile(r'log "Réplication vers ([^"\s]+) : OK"')
_RE_COMMANDE_COPIE = re.compile(r"^if (\( cd .*rsync .*\)); then$", re.M)
_RE_KUMA = re.compile(r"https?://[^\s'\"?]+/api/push/[^\s'\"?&]+")
_RE_DOSSIERS_COPIE = re.compile(r"\[ -d ('[^'\n]+'|[^\s\]]+) \]")


@dataclass
class SourceProgrammee:
    """Une application telle que le script installé la sauvegarde."""

    id: str
    libelle: str
    garder: int | None = None
    # `None` : script d'une ancienne version, qui ne détaille pas le contenu.
    source: SourceSauvegarde | None = None
    brut: dict = field(default_factory=dict)


@dataclass
class Programme:
    destination: str
    sources: list[SourceProgrammee]
    copie_vers: str = ""                     # « compte@hote », "" si aucune copie
    copie_de: tuple[str, ...] = ()           # identifiants envoyés au second serveur
    commande_copie: str = ""                 # ligne exacte de l'envoi (comparaison)
    alerte_kuma: str = ""                    # adresse prévenue, "" si aucune
    garde: str = ""                          # vérification de la destination, "" si aucune
    version: int = 0                         # `VERSION_PROGRAMME` de l'appli qui l'a écrit


# ============================================================================
#                                LECTURE
# ============================================================================
def _normaliser(texte) -> str:
    return str(texte or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def _decoder(cite: str) -> dict | None:
    """JSON d'un manifeste cité par `shlex.quote`, `None` si illisible."""
    try:
        morceaux = shlex.split(cite)
        donnees = json.loads(morceaux[0]) if len(morceaux) == 1 else None
    except ValueError:
        return None
    return donnees if isinstance(donnees, dict) else None


def version_script(texte) -> int:
    """`VERSION_PROGRAMME` de l'appli qui a écrit ce script, 0 si non précisée."""
    version = _RE_VERSION.search(_normaliser(texte))
    return int(version.group(1)) if version else 0


def ordre_du_script(texte) -> dict[str, int]:
    """Rang de chaque application dans le script installé."""
    return {ident: rang for rang, (_n, ident)
            in enumerate(_RE_BLOC.findall(_normaliser(texte)))}


def lire_script(texte) -> Programme | None:
    """Fiche tirée du script, `None` s'il est absent ou n'est pas le nôtre."""
    script = _normaliser(texte)
    dest = _RE_DEST.search(script)
    if not script or dest is None:
        return None
    try:
        destination = " ".join(shlex.split(dest.group(1)))
    except ValueError:
        return None
    libelles = {ident: nom for nom, ident in _RE_ENTETE.findall(script)}
    garder: dict[str, int] = {}
    for numero, nombre in _RE_GARDER.findall(script):
        garder.setdefault(numero, int(nombre))
    manifestes: dict[str, dict] = {}
    for cite in _RE_MANIFESTE.findall(script):
        donnees = _decoder(cite)
        brut = donnees.get("source") if donnees else None
        if isinstance(brut, dict):
            manifestes[str(brut.get("id") or "")] = brut
    sources = []
    for numero, ident in _RE_BLOC.findall(script):
        brut = manifestes.get(ident, {})
        sources.append(SourceProgrammee(
            id=ident,
            libelle=libelles.get(ident) or str(brut.get("libelle") or "") or ident,
            garder=garder.get(numero),
            source=backup_sources.depuis_dict(brut) if brut else None,
            brut=brut,
        ))
    copie = _RE_COPIE.search(script)
    copie_de: tuple[str, ...] = ()
    if copie is not None:
        connus = {s.id for s in sources}
        debut = script.rfind("# --- Réplication", 0, copie.start())
        noms = _RE_DOSSIERS_COPIE.findall(script[max(debut, 0):copie.start()])
        # Un dossier coché « copier » sans être planifié part aussi : on garde tout.
        copie_de = tuple(dict.fromkeys(n.strip("'") for n in noms)) or tuple(sorted(connus))
    commande = _RE_COMMANDE_COPIE.search(script)
    kuma = _RE_KUMA.search(script)
    garde = _RE_GARDE.search(script)
    return Programme(
        destination=destination,
        sources=sources,
        copie_vers=copie.group(1) if copie else "",
        copie_de=copie_de,
        commande_copie=commande.group(1) if copie and commande else "",
        alerte_kuma=kuma.group(0) if kuma else "",
        garde=garde.group(1).strip() if garde else "",
        version=version_script(script),
    )


def decrire_contenu(source: SourceSauvegarde | None) -> str:
    """« fichiers et base de données », sans jargon."""
    if source is None:
        return "contenu non détaillé (ancien programme)"
    morceaux = []
    if source.archive_hote is not None:
        morceaux.append("réglages du serveur")
    if source.archive is not None:
        morceaux.append("fichiers")
    if any((source.base, source.base_maria, source.base_mongo,
            source.base_redis, source.base_influx)):
        morceaux.append("base de données")
    return " et ".join(morceaux) or "rien"


def detail_contenu(source: SourceSauvegarde | None) -> str:
    """Dossiers et conteneurs exacts, pour l'infobulle de la fiche."""
    if source is None:
        return ""
    lignes = []
    if source.archive is not None:
        arret = ", application arrêtée pendant la copie" if source.archive.mode == "arret" else ""
        lignes.append(f"Fichiers : {source.archive.chemins} (dans {source.archive.base}, "
                      f"conteneur {source.archive.conteneur}{arret})")
    if source.archive_hote is not None:
        lignes.append("Fichiers du serveur : " + ", ".join(source.archive_hote.chemins))
        if source.archive_hote.stacks_dir:
            lignes.append(f"Fichiers compose et .env sous {source.archive_hote.stacks_dir}")
    for nom, base in (("PostgreSQL", source.base), ("MariaDB", source.base_maria),
                      ("MongoDB", source.base_mongo), ("Redis", source.base_redis),
                      ("InfluxDB", source.base_influx)):
        if base is not None:
            lignes.append(f"Base {nom} : conteneur {base.conteneur}")
    if source.maintenance:
        lignes.append("Nextcloud mis en maintenance pendant la copie")
    return "\n".join(lignes)


# ============================================================================
#                              COMPARAISON
# ============================================================================
def _utile(brut: dict) -> dict:
    """Description d'une source, sans ce qui ne change rien à la sauvegarde :
    cases « auto » et « copier » (lues ailleurs dans le script), nom affiché."""
    return {cle: valeur for cle, valeur in brut.items()
            if cle not in ("auto", "copie_distante", "libelle",
                           "retention_archive", "retention_base")}


def neutraliser(texte) -> str:
    """Le script sans ses commentaires, ni l'adresse du PC qui l'a écrit, ni les
    noms affichés. Tout le reste compte : c'est ce qui s'exécute la nuit."""
    def sans_pc(trouve):
        donnees = _decoder(trouve.group(1))
        if donnees is None:
            return trouve.group(0)
        donnees["serveur_origine"] = ""
        if isinstance(donnees.get("source"), dict):
            donnees["source"] = {c: v for c, v in donnees["source"].items()
                                 if c not in ("auto", "copie_distante", "libelle")}
        propre = shlex.quote(json.dumps(donnees, ensure_ascii=False, sort_keys=True))
        return f'printf %s {propre} | sed "s/__GS_TS__/'

    script = _RE_MANIFESTE.sub(sans_pc, _normaliser(texte))
    lignes = (ligne.rstrip() for ligne in script.split("\n"))
    return "\n".join(l for l in lignes if l and not l.lstrip().startswith("#")
                     and not _RE_NOM.match(l))


class Ecart(str):
    """Phrase d'un écart, avec de quoi le reconnaître sans relire la phrase."""

    cle: tuple[str, ...] = ()

    @classmethod
    def de(cls, texte: str, *cle: str) -> "Ecart":
        ecart = cls(texte)
        ecart.cle = cle
        return ecart


def _ecart_copie(ici: Programme, serveur: Programme) -> str:
    """Ce qui change dans la copie vers le second serveur."""
    debut = "Copie vers le second serveur : "
    if not serveur.copie_vers:
        return debut + "activée."
    if not ici.copie_vers:
        return debut + "arrêtée."
    noms = {s.id: s.libelle for s in serveur.sources + ici.sources}
    ajouts = [noms.get(i, i) for i in ici.copie_de if i not in serveur.copie_de]
    retraits = [noms.get(i, i) for i in serveur.copie_de if i not in ici.copie_de]
    morceaux = []
    if ajouts:
        morceaux.append("ajout de " + ", ".join(f"« {n} »" for n in ajouts))
    if retraits:
        morceaux.append("retrait de " + ", ".join(f"« {n} »" for n in retraits))
    return debut + (" ; ".join(morceaux) or "réglages modifiés") + "."


def comparer(installe, attendu) -> tuple[str, list[str]] | None:
    """(verdict, écarts en français) entre le script du serveur et celui que
    l'application écrirait. `None` si l'un des deux est absent.

    Un écart dit ce que `attendu` change par rapport à `installe` : la même
    phrase sert donc dans les deux sens (à appliquer, ou repris du serveur).

    Seul ce qui dépend du PC est ignoré. Tout autre écart est à réinstaller,
    même sans explication précise, sauf si le serveur a été programmé par une
    version plus récente : c'est alors ce PC qui est en retard."""
    ici, serveur = lire_script(attendu), lire_script(installe)
    if ici is None or not _normaliser(installe):
        return None
    if serveur is None:
        return DIFFERENT, [ECART_INCONNU]
    if neutraliser(installe) == neutraliser(attendu):
        return IDENTIQUE, []
    ecarts: list[str] = []
    prevues = {s.id: s for s in ici.sources}
    faites = {s.id: s for s in serveur.sources}
    for ident, s in prevues.items():
        if ident not in faites:
            ecarts.append(f"« {s.libelle} » : ajoutée aux sauvegardes.")
    for ident, s in faites.items():
        if ident not in prevues:
            ecarts.append(Ecart.de(f"« {s.libelle} » : retirée des sauvegardes.",
                                   "retiree", ident))
    for ident in (i for i in prevues if i in faites):
        p, f = prevues[ident], faites[ident]
        if f.brut and _utile(p.brut) != _utile(f.brut):
            ecarts.append(Ecart.de(
                f"« {p.libelle} » : les fichiers ou la base à copier changent.",
                "contenu", ident))
        if p.garder != f.garder and None not in (p.garder, f.garder):
            ecarts.append(f"« {p.libelle} » : {p.garder} versions gardées "
                          f"au lieu de {f.garder}.")
    if ici.destination != serveur.destination:
        ecarts.append(Ecart.de(f"Copies rangées dans {ici.destination} "
                               f"au lieu de {serveur.destination}.", "destination"))
    elif ici.garde != serveur.garde:
        simple_dossier = ici.garde == build_dossier_interne_check_cmd(ici.destination)
        ecarts.append(ECART_DISQUE_ATTENDU if simple_dossier else ECART_GARDE)
    if ((ici.copie_vers, set(ici.copie_de), ici.commande_copie)
            != (serveur.copie_vers, set(serveur.copie_de), serveur.commande_copie)):
        ecarts.append(_ecart_copie(ici, serveur))
    if ici.alerte_kuma != serveur.alerte_kuma:
        ecarts.append("Alerte Uptime Kuma : " + (
            "ajoutée." if not serveur.alerte_kuma
            else "retirée." if not ici.alerte_kuma else "nouvelle adresse."))
    if ecarts:
        return DIFFERENT, ecarts
    if serveur.version > ici.version:
        return AUTRE_VERSION, []
    return DIFFERENT, [ECART_PROGRAMME]
