"""core/fraicheur_sauvegarde.py — Une application est-elle à jour de sauvegarde ?

Règle unique, partagée par le bandeau du Tableau de bord (`modules/backups.py`)
et par l'Audit (`regles_audit.py`), décidée par Yannis le 21/12/2026 :

  * une application est à jour si sa sauvegarde LOCALE **ou** son dernier envoi
    au coffre hors site est récent et réussi ;
  * pour une source sauvegardée automatiquement, « récent » suit les jours
    programmés, avec un jour de marge : une sauvegarde par semaine n'est pas en
    retard au bout de 7 jours. Le réglage « Rappel sauvegarde (jours) » ne sert
    plus qu'aux sauvegardes manuelles ;
  * le coffre ne compte que s'il envoie TOUT ce que la source déclare (dossiers
    et bases) : une copie partielle ne remplace pas la sauvegarde locale.

Fonctions pures : ni Qt ni SSH.
"""
from __future__ import annotations

import posixpath
from dataclasses import dataclass

from core import coffre_etat as ce
from core import coffre_rapatriement as rap
from core import coffre_restic as cr
from core import coffre_scripts as cs

# Jours de marge ajoutés à l'intervalle prévu (durée variable, serveur éteint).
MARGE_JOURS = 1
# L'envoi au coffre part chaque nuit (`coffre_scripts.ligne_cron_envoi`).
SEUIL_COFFRE_JOURS = 1 + MARGE_JOURS


# ============================================================================
#                                   ÂGES
# ============================================================================
def age_days(mtime: float, now_epoch: float) -> float:
    """Âge en jours (jamais négatif)."""
    return max(0.0, (now_epoch - mtime) / 86400.0)


def format_age(mtime: float | None, now_epoch: float) -> str:
    """Ancienneté lisible : « il y a 3 j », « il y a 5 h », « jamais »…"""
    if mtime is None:
        return "jamais"
    secs = max(0.0, now_epoch - mtime)
    if secs >= 86400:
        return f"il y a {int(secs // 86400)} j"
    if secs >= 3600:
        return f"il y a {int(secs // 3600)} h"
    if secs >= 60:
        return f"il y a {int(secs // 60)} min"
    return "à l'instant"


# ============================================================================
#                                   SEUIL
# ============================================================================
def intervalle_max_jours(jours) -> int:
    """Plus long écart entre deux exécutions (« 1,4 » → 4 ; un seul jour → 7).

    Aucun jour lisible = tous les jours, comme `planificateur._jours_cron`."""
    morceaux = jours.split(",") if isinstance(jours, str) else (jours or ())
    nums = sorted({int(str(j).strip()) for j in morceaux
                   if str(j).strip() in {"0", "1", "2", "3", "4", "5", "6"}})
    if not nums:
        return 1
    return max((suivant - n) % 7 or 7 for n, suivant in zip(nums, nums[1:] + nums[:1]))


def seuil_jours(source, rappel_jours: int, jours_programmes=None) -> int:
    """Âge à partir duquel la sauvegarde locale est en retard.

    `jours_programmes` : jours de la planification ACTIVE, `None` si elle est
    désactivée. Une source non cochée « auto » (ou un dossier sans source
    déclarée) garde le réglage `rappel_jours`."""
    if jours_programmes is not None and getattr(source, "auto", False):
        return intervalle_max_jours(jours_programmes) + MARGE_JOURS
    return int(rappel_jours)


def jours_programmes(config):
    """Jours de la sauvegarde automatique, ou `None` si elle est désactivée."""
    if not config.get("auto_backup_enabled"):
        return None
    return config.get("auto_backup_days") or ""


# ============================================================================
#                              COFFRE HORS SITE
# ============================================================================
def build_lire_envois_cmd() -> str:
    """Éléments envoyés et rapport de la dernière nuit (`ce.lire_etat` relit
    la sortie). Lecture seule, sans tunnel ni secret ; coffre absent → sections
    vides, code 0. `grep -s` plutôt que `cat 2>/dev/null` : l'Audit n'admet
    aucune redirection dans ses commandes."""
    morceaux = []
    for nom in (cr.FICHIER_ELEMENTS, cs.FICHIER_RAPPORT):
        morceaux.append(f"echo {ce._SECTION} {nom}; grep -sh '' {cr._shell(cr.chemin(nom))}; echo")
    return "; ".join(morceaux)


@dataclass(frozen=True)
class EnvoiCoffre:
    """Dernier envoi au coffre d'une application. `mtime` : fin de l'envoi s'il
    est complet et réussi, sinon `None` et `motif` dit pourquoi."""

    mtime: float | None
    motif: str = ""


def _bases_source(source) -> list[tuple[str, str]]:
    """(type, conteneur) des bases d'une source ; le coffre ne connaît que
    postgres et mariadb, les autres types ne seront donc jamais couverts."""
    bases = []
    for type_, attribut in (("postgres", "base"), ("mariadb", "base_maria"),
                            ("mongo", "base_mongo"), ("redis", "base_redis"),
                            ("influx", "base_influx")):
        spec = getattr(source, attribut, None)
        if spec is not None:
            bases.append((type_, spec.conteneur))
    return bases


def _elements_lies(source, ident: str, elements) -> list:
    conteneurs = {c for _t, c in _bases_source(source)}
    archive = getattr(source, "archive", None)
    if archive is not None:
        conteneurs.add(archive.conteneur)
    if source is None:
        conteneurs.add(ident)
    conteneurs.discard("")
    return [e for e in elements if e.actif and (
        e.id == ident or e.conteneur in conteneurs
        or any(b.conteneur in conteneurs for b in e.bases))]


def _contient(parent: str, chemin: str) -> bool:
    return chemin == parent or chemin.startswith(parent.rstrip("/") + "/")


def _couvre(source, elements) -> bool:
    """Les éléments envoient-ils tout ce que la source déclare ?"""
    if source is None:
        return True   # dossier sans source déclarée : rien à comparer
    if getattr(source, "archive_hote", None) is not None:
        return False  # fichiers du serveur lui-même : jamais au coffre
    envoyees = {(b.type, b.conteneur) for e in elements for b in e.bases}
    if any(base not in envoyees for base in _bases_source(source)):
        return False
    archive = getattr(source, "archive", None)
    if archive is None:
        return True
    dossiers = [c for e in elements if e.conteneur == archive.conteneur for c in e.chemins]
    for chemin in archive.chemins.split():
        absolu = posixpath.normpath(posixpath.join(archive.base or "/", chemin))
        if not any(_contient(d, absolu) for d in dossiers):
            return False
    return True


def _parties_attendues(element) -> list[str]:
    parties = ["dossiers"] if element.chemins else []
    parties += [cs._nom_partie_base(b) for b in element.bases]
    if element.pile:
        parties.append("pile")
    return parties


def envoi_coffre(source, ident: str, etat) -> EnvoiCoffre | None:
    """Dernier envoi de cette application, `None` si le coffre ne la connaît pas.

    Un conteneur de base partagé lie plusieurs applications : celle qui envoie
    à elle seule tout ce que la source déclare suffit, l'échec d'une voisine ne
    compte pas. Sinon, il faut que tous les éléments liés soient réussis."""
    if etat is None:
        return None
    elements = _elements_lies(source, ident, etat.elements)
    if not elements:
        return None
    if not _couvre(source, elements):
        return EnvoiCoffre(None, "le coffre n'en envoie qu'une partie")
    # L'élément du même nom d'abord : à défaut de réussite, c'est son motif qu'on dit.
    seuls = sorted((e for e in elements if _couvre(source, [e])), key=lambda e: e.id != ident)
    envois = [_envoi_elements(lot, etat) for lot in ([[e] for e in seuls] or [elements])]
    reussis = [e for e in envois if e is not None and e.mtime is not None]
    return max(reussis, key=lambda e: e.mtime) if reussis else envois[0]


def _envoi_elements(elements, etat) -> EnvoiCoffre | None:
    if any(ligne.element == "tunnel" for ligne in etat.rapport):
        return EnvoiCoffre(None, "dernier envoi au coffre en échec")
    fins = []
    for element in elements:
        lignes = {l.partie: l for l in etat.rapport if l.element == element.id}
        if not lignes:
            return EnvoiCoffre(None, "pas encore envoyé au coffre")
        for partie in _parties_attendues(element):
            ligne = lignes.get(partie)
            if ligne is not None and ligne.code == cr.CODE_INCOMPLET:
                return EnvoiCoffre(None, "dernier envoi au coffre incomplet")
            if ligne is None or ligne.code != cr.CODE_REUSSI:
                return EnvoiCoffre(None, "dernier envoi au coffre en échec")
            fins.append(ligne.fin)
    return EnvoiCoffre(float(min(fins))) if fins else None


# ============================================================================
#                                  VERDICT
# ============================================================================
@dataclass(frozen=True)
class Fraicheur:
    niveau: str     # "ok" | "warning" (en retard) | "danger" (aucune sauvegarde)
    detail: str     # « il y a 5 j », « coffre hors site, il y a 8 h »…
    # Très en retard (deux fois le seuil) ou aucune copie connue : un problème
    # pour l'Audit, pas un simple retard.
    grave: bool = False
    coffre: bool = False    # le coffre envoie (ou devrait envoyer) cette application


def a_juger(ident: str, source) -> bool:
    """Faux pour ce qui vient du coffre et ne sert qu'à restaurer : les versions
    rapatriées et les sources déclarées en les ouvrant."""
    return ident != rap.DOSSIER_RAPATRIE and not rap.est_source_rapatriee(source)


def juger(source, ident: str, mtime: float | None, maintenant: float,
          seuil: int, etat_coffre=None) -> Fraicheur:
    """`mtime` : sauvegarde locale la plus récente (`None` si aucune)."""
    if mtime is not None and age_days(mtime, maintenant) < seuil:
        return Fraicheur("ok", format_age(mtime, maintenant))
    local_grave = mtime is None or age_days(mtime, maintenant) > seuil * 2
    envoi = envoi_coffre(source, ident, etat_coffre)
    if envoi is None:
        return Fraicheur("danger" if mtime is None else "warning", format_age(mtime, maintenant),
                         grave=local_grave)
    if envoi.mtime is not None:
        age = age_days(envoi.mtime, maintenant)
        texte = f"coffre hors-site, {format_age(envoi.mtime, maintenant)}"
        if age < SEUIL_COFFRE_JOURS:
            return Fraicheur("ok", texte, coffre=True)
        # Les deux sont en retard : on cite la copie la plus récente.
        if mtime is not None and mtime > envoi.mtime:
            texte = format_age(mtime, maintenant)
        return Fraicheur("warning", texte, coffre=True,
                         grave=local_grave and age > SEUIL_COFFRE_JOURS * 2)
    local = "aucune sauvegarde locale" if mtime is None else format_age(mtime, maintenant)
    return Fraicheur("warning", f"{local} ({envoi.motif})", grave=local_grave, coffre=True)


def resumer(verdicts: list[tuple[str, Fraicheur]]) -> tuple[str, str]:
    """(texte, niveau) du bandeau. En retard : seules les applications
    concernées sont citées ; sinon, l'état de chacune."""
    retards = [(nom, f) for nom, f in verdicts if f.niveau != "ok"]
    cites = " · ".join(f"{nom} : {f.detail}" for nom, f in retards or verdicts)
    if not retards:
        return (f"Sauvegardes à jour — {cites}" if cites else "Sauvegardes — aucune source déclarée"), "ok"
    niveau = "danger" if any(f.niveau == "danger" for _n, f in retards) else "warning"
    return f"Sauvegardes en retard — {cites}", niveau
