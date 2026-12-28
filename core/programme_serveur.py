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

# Verdicts de `comparer`.
IDENTIQUE = "identique"      # même programme
AUTRE_VERSION = "version"    # mêmes choix, texte écrit par une autre version de l'appli
DIFFERENT = "different"      # le serveur ne fait pas ce que l'appli prévoit

# Le manifeste de chaque source est écrit dans le script, cité par le shell :
#   printf %s '<json>' | sed "s/__GS_TS__/$TS/g"
_RE_MANIFESTE = re.compile(r"printf %s ('.*?') \| sed \"s/__GS_TS__/", re.S)
_RE_BLOC = re.compile(r'^DIR_(\d+)="\$DEST/([^"\n]+)"$', re.M)
_RE_ENTETE = re.compile(r"^#  Source « (.*) » \(id ([^()\s]+)\)$", re.M)
_RE_GARDER = re.compile(r'^\s*retention "\$DIR_(\d+)" "[^"\n]*" (\d+)\s*$', re.M)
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
    return Programme(
        destination=destination,
        sources=sources,
        copie_vers=copie.group(1) if copie else "",
        copie_de=copie_de,
        commande_copie=commande.group(1) if copie and commande else "",
        alerte_kuma=kuma.group(0) if kuma else "",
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


def _neutraliser(texte) -> str:
    """Le script sans ses commentaires, ni ce qui dépend du PC qui l'a écrit."""
    def sans_pc(trouve):
        donnees = _decoder(trouve.group(1))
        if donnees is None:
            return trouve.group(0)
        donnees["serveur_origine"] = ""
        if isinstance(donnees.get("source"), dict):
            donnees["source"] = {c: v for c, v in donnees["source"].items()
                                 if c not in ("auto", "copie_distante")}
        propre = shlex.quote(json.dumps(donnees, ensure_ascii=False, sort_keys=True))
        return f'printf %s {propre} | sed "s/__GS_TS__/'

    script = _RE_MANIFESTE.sub(sans_pc, _normaliser(texte))
    lignes = (ligne.rstrip() for ligne in script.split("\n"))
    return "\n".join(l for l in lignes if l and not l.lstrip().startswith("#"))


def comparer(installe, attendu) -> tuple[str, list[str]] | None:
    """(verdict, écarts en français) entre le script du serveur et celui que
    l'application écrirait. `None` si l'un des deux est illisible."""
    ici, serveur = lire_script(attendu), lire_script(installe)
    if ici is None or serveur is None:
        return None
    if _neutraliser(installe) == _neutraliser(attendu):
        return IDENTIQUE, []
    ecarts: list[str] = []
    prevues = {s.id: s for s in ici.sources}
    faites = {s.id: s for s in serveur.sources}
    for ident, s in prevues.items():
        if ident not in faites:
            ecarts.append(f"« {s.libelle} » est prévue ici, mais le serveur ne la sauvegarde pas.")
    for ident, s in faites.items():
        if ident not in prevues:
            ecarts.append(f"Le serveur sauvegarde « {s.libelle} », qui n'est pas prévue ici.")
    for ident in (i for i in prevues if i in faites):
        p, f = prevues[ident], faites[ident]
        if f.brut and _utile(p.brut) != _utile(f.brut):
            ecarts.append(f"« {p.libelle} » : ce qui est copié sur le serveur n'est pas "
                          "ce qui est réglé ici.")
        if p.garder != f.garder and None not in (p.garder, f.garder):
            ecarts.append(f"« {p.libelle} » : le serveur garde {f.garder} versions, "
                          f"{p.garder} sont prévues ici.")
    if ici.destination != serveur.destination:
        ecarts.append(f"Le serveur écrit dans {serveur.destination}, "
                      f"alors qu'ici la destination est {ici.destination}.")
    if ((ici.copie_vers, set(ici.copie_de), ici.commande_copie)
            != (serveur.copie_vers, set(serveur.copie_de), serveur.commande_copie)):
        ecarts.append("La copie vers le second serveur n'est pas réglée de la même façon.")
    if ici.alerte_kuma != serveur.alerte_kuma:
        ecarts.append("L'alerte Uptime Kuma est " + (
            "réglée ici, mais absente du serveur." if not serveur.alerte_kuma
            else "active sur le serveur, mais pas réglée ici." if not ici.alerte_kuma
            else "réglée avec une autre adresse sur le serveur."))
    return (DIFFERENT, ecarts) if ecarts else (AUTRE_VERSION, [])
